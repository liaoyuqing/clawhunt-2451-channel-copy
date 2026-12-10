from __future__ import annotations

import uuid
from contextlib import asynccontextmanager
from collections.abc import Callable
from datetime import datetime, timezone

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app.api.channel_copy import router as channel_copy_router
from app.core.config import settings
from app.db import Database
from app.models.base import utcnow
from app.services.gateway import ModelGateway, build_gateway
from app.services.orchestrator import ChannelCopyOrchestrator


def create_app(
    *,
    database_url: str | None = None,
    gateway: ModelGateway | None = None,
    daily_limit: int | None = None,
    clock: Callable[[], datetime] | None = None,
) -> FastAPI:
    clock = clock or utcnow
    database = Database(database_url or settings.database_url)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if app.state.create_schema:
            await database.create_all()
            # SQLite lazily opens the file: force a connection so the schema lands on disk.
            async with database.engine.connect() as conn:
                await conn.close()
        yield
        await database.dispose()

    app = FastAPI(
        title="会员空间平台 · 运营辅助 · 渠道文案生成接口",
        version="1.0.0",
        lifespan=lifespan,
        description="POST /api/ops/channel-copy/generate 创建父任务与每渠道子任务并并行生成 L2 草稿。",
    )
    app.state.database = database
    app.state.create_schema = database_url is not None
    app.state.orchestrator = ChannelCopyOrchestrator(
        (lambda: database.sessionmaker),
        gateway or build_gateway(settings.gateway_base_url, settings.gateway_api_key, settings.gateway_timeout_seconds),
        daily_limit=daily_limit if daily_limit is not None else settings.daily_channel_limit,
        tz_name=settings.daily_limit_timezone,
        org_id=uuid.UUID(settings.default_org_id),
        site_id=uuid.UUID(settings.default_site_id),
        created_by=uuid.UUID(settings.default_created_by),
        clock=clock,
    )
    app.state.clock = clock

    @app.exception_handler(RequestValidationError)
    async def _validation_error(request: Request, exc: RequestValidationError):
        return JSONResponse(
            status_code=422,
            content={
                "detail": [
                    {
                        "loc": [str(part) for part in err.get("loc", ())],
                        "msg": err.get("msg", "invalid"),
                        "type": err.get("type", "value_error"),
                    }
                    for err in exc.errors()
                ]
            },
        )

    app.include_router(channel_copy_router)

    @app.get("/healthz", include_in_schema=False)
    async def healthz() -> dict[str, str]:
        now = app.state.clock()
        return {"status": "ok", "time": now.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")}

    return app


app = create_app()

if __name__ == "__main__":  # pragma: no cover - manual run helper
    import asyncio
    import sys
    import uvicorn

    if sys.platform.startswith("win"):
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    uvicorn.run("app.main:app", host="127.0.0.1", port=8000)


__all__ = ["app", "create_app"]
