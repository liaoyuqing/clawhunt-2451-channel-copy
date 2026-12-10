from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

Channel = Literal["wechat_article", "xiaohongshu", "community", "notice"]
Tone = Literal["formal", "friendly"]
NoticeType = Literal["membership_open", "event_reminder", "policy_change", "closing_notice"]

_CHANNEL_ORDER = ("wechat_article", "xiaohongshu", "community", "notice")


class ManualInputs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=120)
    summary: str = Field(min_length=1, max_length=600)
    start_at: datetime | None = None
    location: str | None = Field(default=None, max_length=120)


class GenerateRequest(BaseModel):
    """Request body of POST /api/ops/channel-copy/generate.

    Every rejection here is a 422 produced by FastAPI's RequestValidationError handler.
    """

    model_config = ConfigDict(extra="forbid")

    event_id: uuid.UUID | None = None
    manual_inputs: ManualInputs | None = None
    channels: list[Channel] = Field(min_length=1, max_length=4)
    highlights: list[str] = Field(min_length=3, max_length=3)
    tone: Tone
    notice_type: NoticeType | None = None

    @field_validator("highlights")
    @classmethod
    def _highlight_length(cls, value: list[str]) -> list[str]:
        for item in value:
            if not item or len(item.strip()) == 0:
                raise ValueError("highlight must not be blank")
            if len(item) > 50:
                raise ValueError("highlight must be at most 50 characters")
        return value

    @field_validator("channels")
    @classmethod
    def _channels_unique(cls, value: list[str]) -> list[str]:
        if len(set(value)) != len(value):
            raise ValueError("channels must not contain duplicates")
        return list(value)

    @model_validator(mode="after")
    def _notice_and_source(self) -> "GenerateRequest":
        if "notice" in self.channels and self.notice_type is None:
            raise ValueError("notice_type is required when channels contains notice")
        if (self.event_id is None) == (self.manual_inputs is None):
            raise ValueError("exactly one of event_id or manual_inputs must be provided")
        return self


class ChildJobRef(BaseModel):
    channel: Channel
    job_id: uuid.UUID


class GenerateAccepted(BaseModel):
    parent_job_id: uuid.UUID
    children: list[ChildJobRef]


class ChildJobStatus(BaseModel):
    channel: Channel
    job_id: uuid.UUID
    status: Literal["queued", "running", "drafted", "failed"]
    draft_id: uuid.UUID | None = None
    error_code: str | None = None


class ParentJobStatus(BaseModel):
    parent_job_id: uuid.UUID
    status: Literal["queued", "running", "done", "failed"]
    tone: Tone
    children: list[ChildJobStatus]


class DraftOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    draft_id: uuid.UUID
    channel: Channel
    title: str
    body: str
    tone: Tone
    review_status: str
    created_at: datetime


class DailyUsageOut(BaseModel):
    usage_date: str
    used: int
    limit: int
    remaining: int


__all__ = [
    "Channel", "ChildJobRef", "ChildJobStatus", "DailyUsageOut", "DraftOut", "GenerateAccepted",
    "GenerateRequest", "ManualInputs", "ParentJobStatus", "Tone",
]