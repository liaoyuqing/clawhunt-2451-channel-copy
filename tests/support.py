from __future__ import annotations

import asyncio
import uuid
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient

from app.main import create_app
from app.services.gateway import StubModelGateway

EVIDENCE = Path(__file__).resolve().parent.parent / "evidence"


class FrozenClock:
    """Injected clock: tests freeze or advance 'now' without waiting on wall time."""

    def __init__(self, frozen):
        self.frozen = frozen

    def __call__(self):
        return self.frozen

    def advance(self, delta):
        self.frozen = self.frozen + delta


def make_app(tmp_path, *, gateway=None, daily_limit=200, clock=None):
    url = f"sqlite+aiosqlite:///{(tmp_path / 'ops.db').as_posix()}"
    return create_app(database_url=url, gateway=gateway or StubModelGateway(), daily_limit=daily_limit, clock=clock)


@pytest.fixture
async def client_factory(tmp_path):
    opened = []

    async def _factory(**kwargs):
        app = make_app(tmp_path, **kwargs)
        client = AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver")
        await client.__aenter__()
        opened.append((app, client))
        return app, client

    yield _factory
    for app, client in opened:
        await client.__aexit__(None, None, None)
        await app.state.database.dispose()


@pytest.fixture
async def client(client_factory):
    return await client_factory()


def base_payload(**overrides):
    payload = {
        "manual_inputs": {
            "title": "会员空间冬季产业对接沙龙",
            "summary": "三场分主题对接，现场配 1 对 1 洽谈位。",
            "location": "示例产业园 A 栋 2 层共享空间",
        },
        "channels": ["wechat_article", "xiaohongshu", "community", "notice"],
        "highlights": ["现场 1 对 1 洽谈位 20 个", "三场分主题对接沙龙", "会员企业专属资料包"],
        "tone": "formal",
        "notice_type": "event_reminder",
    }
    payload.update(overrides)
    return payload


async def wait_until(client, parent_id, predicate, timeout=8.0, interval=0.02):
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    last = None
    while loop.time() < deadline:
        response = await client.get(f"/api/ops/jobs/{parent_id}")
        last = response.json()
        if predicate(last):
            return last
        await asyncio.sleep(interval)
    raise AssertionError(f"condition not met within {timeout}s: {last}")


def write_evidence(name: str, text: str) -> Path:
    EVIDENCE.mkdir(parents=True, exist_ok=True)
    path = EVIDENCE / name
    path.write_text(text, encoding="utf-8")
    return path


def new_uuid() -> uuid.UUID:
    return uuid.uuid4()