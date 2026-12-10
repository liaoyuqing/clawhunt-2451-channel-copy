"""POST /api/ops/channel-copy/generate and its job/draft read endpoints.

Deliberate design point: no route here accepts a publish, send or schedule parameter. Generated
copy only ever lands in the review queue (draft.review_status = pending_review).
"""
from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, status

from app.api.deps import get_orchestrator
from app.models.jobs import CHANNELS
from app.schemas.channel_copy import (
    ChildJobRef,
    ChildJobStatus,
    DailyUsageOut,
    DraftOut,
    GenerateAccepted,
    GenerateRequest,
    ParentJobStatus,
)

router = APIRouter(prefix="/api/ops", tags=["ops-channel-copy"])

Orchestrator = Annotated[object, Depends(get_orchestrator)]

_CHANNEL_RANK = {name: index for index, name in enumerate(CHANNELS)}


async def _create_from_request(orchestrator, payload: GenerateRequest):
    source = payload.manual_inputs
    title = source.title
    summary = source.summary
    start_at = source.start_at
    location = source.location
    if payload.event_id is not None:
        # Event data lives in the event module owned by another work order (mock boundary, see README).
        title = f"事件 {str(payload.event_id)[:8]}"
        summary = "活动信息来自事件中心的接口桩：本单只消费 title / summary / start_at / location。"
    return await orchestrator.create_job(
        channels=list(payload.channels),
        highlights=list(payload.highlights),
        tone=payload.tone,
        title=title,
        summary=summary,
        notice_type=payload.notice_type,
        start_at=start_at,
        location=location,
    )


@router.post(
    "/channel-copy/generate",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=GenerateAccepted,
    summary="创建一稿多渠道生成任务（单渠道或多渠道并行）",
    responses={
        202: {"description": "父任务与每渠道子任务已创建"},
        422: {"description": "请求体校验失败（渠道重复 / notice 缺 notice_type / 字段越界）"},
        429: {"description": "当日生成上限（按渠道数计）已用尽"},
    },
)
async def generate_copy(
    payload: GenerateRequest,
    background: BackgroundTasks,
    orchestrator: Orchestrator,
) -> GenerateAccepted:
    parent, children = await _create_from_request(orchestrator, payload)
    if parent.status == "failed":
        raise HTTPException(
            status_code=429,
            detail={"code": parent.error_code, "message": "daily channel quota exhausted"},
        )
    background.add_task(orchestrator.run_parent, parent.id)
    ordered = sorted(children, key=lambda child: _CHANNEL_RANK[child.channel])
    return GenerateAccepted(
        parent_job_id=parent.id,
        children=[ChildJobRef(channel=child.channel, job_id=child.id) for child in ordered],
    )


@router.get(
    "/jobs/{parent_job_id}",
    response_model=ParentJobStatus,
    summary="聚合查询父任务与各渠道子任务状态",
    responses={404: {"description": "父任务不存在"}},
)
async def get_job(parent_job_id: uuid.UUID, orchestrator: Orchestrator) -> ParentJobStatus:
    found = await orchestrator.get_parent(parent_job_id)
    if found is None:
        raise HTTPException(status_code=404, detail={"code": "job_not_found"})
    parent, children = found
    return ParentJobStatus(
        parent_job_id=parent.id,
        status=parent.status,
        tone=parent.request_snapshot.get("tone", "formal"),
        children=[
            ChildJobStatus(
                channel=child.channel,
                job_id=child.id,
                status=child.status,
                draft_id=child.draft_id,
                error_code=child.error_code,
            )
            for child in sorted(children, key=lambda c: _CHANNEL_RANK[c.channel])
        ],
    )


@router.get(
    "/drafts/{draft_id}",
    response_model=DraftOut,
    summary="读取一份 L2 草稿（只读，仍处于复核队列）",
    responses={404: {"description": "草稿不存在"}},
)
async def get_draft(draft_id: uuid.UUID, orchestrator: Orchestrator) -> DraftOut:
    draft = await orchestrator.get_draft(draft_id)
    if draft is None:
        raise HTTPException(status_code=404, detail={"code": "draft_not_found"})
    return DraftOut(
        draft_id=draft.id, channel=draft.channel, title=draft.title, body=draft.body,
        tone=draft.tone, review_status=draft.review_status, created_at=draft.created_at,
    )


@router.get("/channel-copy/usage", response_model=DailyUsageOut, summary="当日按渠道计的生成用量")
async def usage(orchestrator: Orchestrator) -> DailyUsageOut:
    used, limit, remaining = await orchestrator.remaining_quota()
    return DailyUsageOut(usage_date="local", used=used, limit=limit, remaining=remaining)


__all__ = ["router"]
