from __future__ import annotations

import uuid

from fastapi import Depends, Request

from app.core.config import settings


def get_orchestrator(request: Request):
    return request.app.state.orchestrator


def get_org_context(request: Request) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID]:
    """Auth boundary stub: a real deployment resolves these from the verified session/JWT."""
    header_org = request.headers.get("X-Org-Id")
    header_site = request.headers.get("X-Site-Id")
    header_user = request.headers.get("X-User-Id")
    return (
        uuid.UUID(header_org) if header_org else uuid.UUID(settings.default_org_id),
        uuid.UUID(header_site) if header_site else uuid.UUID(settings.default_site_id),
        uuid.UUID(header_user) if header_user else uuid.UUID(settings.default_created_by),
    )


__all__ = ["get_orchestrator", "get_org_context"]
