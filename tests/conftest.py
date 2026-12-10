from __future__ import annotations

import asyncio

import pytest
from httpx import ASGITransport, AsyncClient

from tests.support import make_app


async def _asgi_lifespan(app):
    """httpx's ASGITransport does not run lifespan events, so start/shutdown them explicitly."""
    inbox: asyncio.Queue = asyncio.Queue()
    await inbox.put({"type": "lifespan.startup"})
    done = asyncio.Event()

    async def receive():
        return await inbox.get()

    async def send(message):
        if message["type"].startswith("lifespan.startup.failed"):
            raise RuntimeError(message.get("message", "startup failed"))
        if message["type"] in ("lifespan.startup.complete", "lifespan.shutdown.complete"):
            done.set()

    task = asyncio.create_task(app({"type": "lifespan", "asgi": {"version": "3.0"}, "state": {}}, receive, send))
    await asyncio.wait_for(done.wait(), 10)
    return inbox, done, task


@pytest.fixture
async def client_factory(tmp_path):
    opened = []

    async def _factory(**kwargs):
        app = make_app(tmp_path, **kwargs)
        inbox, done, task = await _asgi_lifespan(app)
        client = AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver")
        await client.__aenter__()
        opened.append((app, client, inbox, done, task))
        return app, client

    yield _factory
    for app, client, inbox, done, task in opened:
        await client.__aexit__(None, None, None)
        done.clear()
        await inbox.put({"type": "lifespan.shutdown"})
        await asyncio.wait_for(done.wait(), 10)
        await task


@pytest.fixture
async def client(client_factory):
    return await client_factory()