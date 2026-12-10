from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.types import JSON

from app.models.base import Base, CommonColumns, GUID, utcnow

JSONType = JSON().with_variant(JSONB(), "postgresql")

PARENT_STATUSES = ("queued", "running", "done", "failed")  # done = aggregated, per-child outcome in children[]
CHILD_STATUSES = ("queued", "running", "drafted", "failed")
CHANNELS = ("wechat_article", "xiaohongshu", "community", "notice")
TONES = ("formal", "friendly")
NOTICE_TYPES = ("membership_open", "event_reminder", "policy_change", "closing_notice")


class OpsGenerationJob(Base, CommonColumns):
    """Parent job: one per POST /api/ops/channel-copy/generate call."""

    __tablename__ = "ops_generation_job"

    status: Mapped[str] = mapped_column(String(16), default="queued", nullable=False)
    request_snapshot: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict, nullable=False)
    channel_count: Mapped[int] = mapped_column(Integer, nullable=False)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class OpsChannelJob(Base, CommonColumns):
    """Child job: one per channel of a parent job."""

    __tablename__ = "ops_channel_job"
    __table_args__ = (UniqueConstraint("parent_job_id", "channel", name="uq_ops_channel_job_parent_channel"),)

    parent_job_id: Mapped[uuid.UUID] = mapped_column(
        GUID(), ForeignKey("ops_generation_job.id", ondelete="CASCADE"), nullable=False, index=True
    )
    channel: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(String(16), default="queued", nullable=False)
    draft_id: Mapped[uuid.UUID | None] = mapped_column(GUID(), nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class OpsCopyDraft(Base, CommonColumns):
    """L2 draft. Always lands in the review queue; this table has no publish/send state on purpose."""

    __tablename__ = "ops_copy_draft"

    channel_job_id: Mapped[uuid.UUID] = mapped_column(
        GUID(), ForeignKey("ops_channel_job.id", ondelete="CASCADE"), nullable=False, index=True
    )
    channel: Mapped[str] = mapped_column(String(32), nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    tone: Mapped[str] = mapped_column(String(16), nullable=False)
    review_status: Mapped[str] = mapped_column(String(16), default="pending_review", nullable=False)
    generation_meta: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict, nullable=False)


class OpsDailyChannelUsage(Base, CommonColumns):
    """Daily budget ledger counted in channels (each child job consumes 1)."""

    __tablename__ = "ops_daily_channel_usage"
    __table_args__ = (UniqueConstraint("org_id", "usage_date", name="uq_ops_daily_channel_usage_org_date"),)

    usage_date: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    used: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    limit: Mapped[int] = mapped_column(Integer, nullable=False)


def new_id() -> uuid.UUID:
    return uuid.uuid4()


__all__ = [
    "CHANNELS", "CHILD_STATUSES", "NOTICE_TYPES", "PARENT_STATUSES", "TONES",
    "OpsChannelJob", "OpsCopyDraft", "OpsDailyChannelUsage", "OpsGenerationJob",
    "new_id", "utcnow",
]