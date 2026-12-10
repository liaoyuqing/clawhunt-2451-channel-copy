"""Daily cap counted per channel + injected (frozen) clock for the day boundary."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from tests.support import FrozenClock, base_payload, wait_until


def _settled(body):
    return body["status"] in ("done", "failed") and all(c["status"] in ("drafted", "failed") for c in body["children"])


async def test_daily_limit_counts_channels_not_requests(client_factory):
    clock = FrozenClock(datetime(2026, 12, 10, 2, 0, tzinfo=timezone.utc))  # 10:00 in Asia/Shanghai
    _app, client = await client_factory(daily_limit=6, clock=clock)

    first = await client.post("/api/ops/channel-copy/generate", json=base_payload())
    assert first.status_code == 202
    second_payload = base_payload(channels=["wechat_article", "community"], notice_type=None)
    second = await client.post("/api/ops/channel-copy/generate", json=second_payload)
    assert second.status_code == 202
    usage = (await client.get("/api/ops/channel-copy/usage")).json()
    assert usage["used"] == 6 and usage["remaining"] == 0

    third = await client.post(
        "/api/ops/channel-copy/generate", json=base_payload(channels=["community"], notice_type=None)
    )
    assert third.status_code == 429, third.text
    assert third.json()["detail"]["code"] == "daily_quota_exceeded"


async def test_partial_batch_over_limit_is_rejected_atomically(client_factory):
    clock = FrozenClock(datetime(2026, 12, 10, 2, 0, tzinfo=timezone.utc))
    _app, client = await client_factory(daily_limit=3, clock=clock)
    ok = await client.post("/api/ops/channel-copy/generate", json=base_payload(channels=["community"], notice_type=None))
    assert ok.status_code == 202
    over = await client.post("/api/ops/channel-copy/generate", json=base_payload())  # 4 channels > 2 left
    assert over.status_code == 429
    usage = (await client.get("/api/ops/channel-copy/usage")).json()
    assert usage["used"] == 1, usage  # nothing was consumed by the rejected batch


async def test_quota_resets_on_next_local_day(client_factory):
    clock = FrozenClock(datetime(2026, 12, 10, 15, 59, tzinfo=timezone.utc))  # 23:59 Asia/Shanghai
    _app, client = await client_factory(daily_limit=2, clock=clock)
    payload = base_payload(channels=["community", "notice"])
    assert (await client.post("/api/ops/channel-copy/generate", json=payload)).status_code == 202
    assert (await client.post("/api/ops/channel-copy/generate", json=payload)).status_code == 429

    clock.advance(timedelta(minutes=2))  # 00:01 next local day
    assert (await client.post("/api/ops/channel-copy/generate", json=payload)).status_code == 202
    usage = (await client.get("/api/ops/channel-copy/usage")).json()
    assert usage["used"] == 2


async def test_job_polling_returns_draft_ids(client_factory):
    clock = FrozenClock(datetime(2026, 12, 10, 2, 0, tzinfo=timezone.utc))
    _app, client = await client_factory(clock=clock)
    accepted = (await client.post("/api/ops/channel-copy/generate", json=base_payload(channels=["wechat_article"]))).json()
    body = await wait_until(client, accepted["parent_job_id"], _settled)
    child = body["children"][0]
    assert child["status"] == "drafted" and child["draft_id"]
    assert body["status"] == "done"
