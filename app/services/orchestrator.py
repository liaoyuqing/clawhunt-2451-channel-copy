"""Parent job + per-channel child jobs, executed concurrently with asyncio.gather.

Failure isolation contract: every child wraps its own exceptions into a child status, so gather
never sees an exception and one failing channel cannot cancel or fail its siblings.
"""
from __future__ import annotations

import asyncio
import uuid
from collections.abc import Callable
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models.base import utcnow
from app.models.jobs import OpsChannelJob, OpsCopyDraft, OpsDailyChannelUsage, OpsGenerationJob
from app.services.assembler import FeeItem
from app.services.gateway import CopySpec, GatewayError, ModelGateway
from app.services.pipeline import CopyPipeline

QUOTA_EXCEEDED = "daily_quota_exceeded"
PARENT_FAILED = "all_channels_failed"


def local_day_bounds(day: date, tz_name: str) -> tuple[datetime, datetime, datetime]:
    tz = ZoneInfo(tz_name)
    start = datetime(day.year, day.month, day.day, tzinfo=tz)
    end = start + timedelta(days=1)
    return start.astimezone(timezone.utc), end.astimezone(timezone.utc), start


class ChannelCopyOrchestrator:
    def __init__(
        self,
        sessionmaker: async_sessionmaker[AsyncSession] | Callable[[], async_sessionmaker[AsyncSession]],
        gateway: ModelGateway,
        *,
        daily_limit: int,
        tz_name: str = "Asia/Shanghai",
        org_id: uuid.UUID,
        site_id: uuid.UUID,
        created_by: uuid.UUID,
        clock=utcnow,
    ) -> None:
        # a factory closure keeps the lazily created engine out of import time
        self._sessionmaker_ref = sessionmaker if callable(sessionmaker) else (lambda: sessionmaker)
        self.pipeline = CopyPipeline(gateway)
        self.daily_limit = daily_limit
        self.tz_name = tz_name
        self.org_id = org_id
        self.site_id = site_id
        self.created_by = created_by
        self.clock = clock

    # ---------------------------------------------------------------- quota
    async def _reserve_quota(self, session: AsyncSession, count: int) -> bool:
        """Daily cap counted in channels. Atomic: increments only if used + count <= limit."""
        now = self.clock()
        start, _end, day_start = local_day_bounds(now.astimezone(ZoneInfo(self.tz_name)).date(), self.tz_name)
        row = (
            await session.execute(
                select(OpsDailyChannelUsage).where(
                    OpsDailyChannelUsage.org_id == self.org_id,
                    OpsDailyChannelUsage.usage_date == start,
                )
            )
        ).scalar_one_or_none()
        if row is None:
            session.add(
                OpsDailyChannelUsage(
                    org_id=self.org_id, site_id=self.site_id, created_by=self.created_by,
                    usage_date=start, used=0, limit=self.daily_limit,
                )
            )
            try:
                await session.flush()
            except IntegrityError:
                await session.rollback()
        result = await session.execute(
            update(OpsDailyChannelUsage)
            .where(
                OpsDailyChannelUsage.org_id == self.org_id,
                OpsDailyChannelUsage.usage_date == start,
                OpsDailyChannelUsage.used + count <= OpsDailyChannelUsage.limit,
            )
            .values(used=OpsDailyChannelUsage.used + count, limit=self.daily_limit)
        )
        await session.flush()
        return (result.rowcount or 0) == 1

    async def remaining_quota(self) -> tuple[int, int, str]:
        now = self.clock()
        start, _end, _ds = local_day_bounds(now.astimezone(ZoneInfo(self.tz_name)).date(), self.tz_name)
        async with self._sessionmaker_ref()() as session:
            row = (
                await session.execute(
                    select(OpsDailyChannelUsage).where(
                        OpsDailyChannelUsage.org_id == self.org_id,
                        OpsDailyChannelUsage.usage_date == start,
                    )
                )
            ).scalar_one_or_none()
        used = row.used if row else 0
        return used, self.daily_limit, max(0, self.daily_limit - used)

    # ---------------------------------------------------------------- create
    async def create_job(
        self,
        *,
        channels: list[str],
        highlights: list[str],
        tone: str,
        title: str,
        summary: str,
        notice_type: str | None,
        start_at: datetime | None,
        location: str | None,
        fees: list[FeeItem] | None = None,
    ) -> tuple[OpsGenerationJob, list[OpsChannelJob]]:
        async with self._sessionmaker_ref()() as session:
            reserved = await self._reserve_quota(session, len(channels))
            parent = OpsGenerationJob(
                org_id=self.org_id, site_id=self.site_id, created_by=self.created_by,
                status="queued" if reserved else "failed",
                channel_count=len(channels),
                error_code=None if reserved else QUOTA_EXCEEDED,
                request_snapshot={
                    "channels": list(channels), "highlights": list(highlights), "tone": tone,
                    "title": title, "summary": summary, "notice_type": notice_type,
                    "start_at": start_at.isoformat() if start_at else None, "location": location,
                },
            )
            session.add(parent)
            await session.flush()
            children: list[OpsChannelJob] = []
            for channel in channels:
                child = OpsChannelJob(
                    org_id=self.org_id, site_id=self.site_id, created_by=self.created_by,
                    parent_job_id=parent.id, channel=channel,
                    status="queued" if reserved else "failed",
                    error_code=None if reserved else QUOTA_EXCEEDED,
                )
                session.add(child)
                children.append(child)
            await session.commit()
            return parent, children

    # ---------------------------------------------------------------- run
    async def run_parent(self, parent_id: uuid.UUID) -> None:
        async with self._sessionmaker_ref()() as session:
            parent = await session.get(OpsGenerationJob, parent_id)
            if parent is None or parent.status in ("done", "failed"):
                return
            parent.status = "running"
            parent.started_at = self.clock()
            await session.commit()
            children = (
                await session.execute(
                    select(OpsChannelJob).where(OpsChannelJob.parent_job_id == parent_id).order_by(OpsChannelJob.created_at)
                )
            ).scalars().all()
            snapshot = dict(parent.request_snapshot)

        results = await asyncio.gather(
            *(self._run_child(snapshot, child.id, child.channel) for child in children),
            return_exceptions=True,
        )

        async with self._sessionmaker_ref()() as session:
            parent = await session.get(OpsGenerationJob, parent_id)
            statuses = []
            for child, outcome in zip(children, results):
                if isinstance(outcome, BaseException):
                    statuses.append("failed")
                else:
                    statuses.append(outcome)
            parent.status = "failed" if all(s == "failed" for s in statuses) else "done"
            if parent.status == "failed":
                parent.error_code = PARENT_FAILED
            parent.finished_at = self.clock()
            await session.commit()

    async def _run_child(self, snapshot: dict, child_id: uuid.UUID, channel: str) -> str:
        """One channel: pipeline + draft insert. Never raises — returns the child status."""
        spec = CopySpec(
            channel=channel,
            tone=snapshot["tone"],
            highlights=list(snapshot["highlights"]),
            title=snapshot["title"],
            summary=snapshot["summary"],
            notice_type=snapshot.get("notice_type"),
            start_at=snapshot.get("start_at"),
            location=snapshot.get("location"),
        )
        output = None
        error_code = None
        try:
            output = await self.pipeline.run(spec)
        except GatewayError as exc:
            error_code = exc.code
        except Exception:  # pragma: no cover - isolation belt
            error_code = "pipeline_error"
        # Single write per child (status + draft), so a child costs one round trip after the wait.
        try:
            async with self._sessionmaker_ref()() as session:
                child = await session.get(OpsChannelJob, child_id)
                child.started_at = self.clock()
                if output is None:
                    child.status = "failed"
                    child.error_code = error_code
                else:
                    draft = OpsCopyDraft(
                        org_id=self.org_id, site_id=self.site_id, created_by=self.created_by,
                        channel_job_id=child.id, channel=channel,
                        title=output.title, body=output.body, tone=spec.tone,
                        review_status="pending_review",
                        generation_meta={
                            "model": output.model, "gateway_latency_ms": output.latency_ms,
                            "ai_money_stripped": output.ai_money_stripped, "char_count": output.char_count,
                        },
                    )
                    session.add(draft)
                    await session.flush()
                    child.status = "drafted"
                    child.draft_id = draft.id
                child.finished_at = self.clock()
                await session.commit()
            return "drafted" if output is not None else "failed"
        except Exception:  # pragma: no cover - isolation belt
            await self._mark_failed(child_id, "draft_persist_error")
            return "failed"

    async def _mark_failed(self, child_id: uuid.UUID, code: str) -> None:
        async with self._sessionmaker_ref()() as session:
            child = await session.get(OpsChannelJob, child_id)
            child.status = "failed"
            child.error_code = code
            child.finished_at = self.clock()
            await session.commit()

    # ---------------------------------------------------------------- read
    async def get_parent(self, parent_id: uuid.UUID) -> tuple[OpsGenerationJob, list[OpsChannelJob]] | None:
        async with self._sessionmaker_ref()() as session:
            parent = await session.get(OpsGenerationJob, parent_id)
            if parent is None or parent.deleted_at is not None:
                return None
            children = (
                await session.execute(
                    select(OpsChannelJob)
                    .where(OpsChannelJob.parent_job_id == parent_id, OpsChannelJob.deleted_at.is_(None))
                    .order_by(OpsChannelJob.created_at)
                )
            ).scalars().all()
            return parent, list(children)

    async def get_draft(self, draft_id: uuid.UUID) -> OpsCopyDraft | None:
        async with self._sessionmaker_ref()() as session:
            draft = await session.get(OpsCopyDraft, draft_id)
            if draft is None or draft.deleted_at is not None:
                return None
            return draft


__all__ = ["ChannelCopyOrchestrator", "QUOTA_EXCEEDED", "local_day_bounds"]