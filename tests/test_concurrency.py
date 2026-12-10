"""AC1 / AC2: real asyncio concurrency with a mock gateway that has a fixed delay."""
from __future__ import annotations

import asyncio
import json
import time

import pytest

from app.services.gateway import StubModelGateway
from tests.support import base_payload, wait_until, write_evidence

DELAY = 0.30  # fixed gateway latency per channel


def _all_settled(body):
    return body["status"] in ("done", "failed") and all(
        child["status"] in ("drafted", "failed") for child in body["children"]
    )


async def test_ac1_four_channels_are_concurrent_and_produce_four_drafts(client_factory):
    gateway = StubModelGateway(latency_seconds=DELAY)
    _app, client = await client_factory(gateway=gateway)

    # Gateway-side measurement: the stub records per-call start/end, so the result is platform
    # independent (no polling overhead, no HTTP client noise).
    started = time.perf_counter()
    response = await client.post("/api/ops/channel-copy/generate", json=base_payload())
    accepted = response.json()
    assert response.status_code == 202, response.text
    parent_id = accepted["parent_job_id"]
    body = await wait_until(client, parent_id, _all_settled, interval=0.005)
    wall_seconds = time.perf_counter() - started
    serial_total = len(accepted["children"]) * DELAY
    gateway_span = gateway.max_end - gateway.min_start
    deltas = gateway.start_deltas()
    serial_matrix = [[DELAY] * len(accepted["children"])] * len(accepted["children"])

    assert len(accepted["children"]) == 4
    assert [child["status"] for child in body["children"]] == ["drafted"] * 4
    draft_ids = {child["draft_id"] for child in body["children"]}
    assert None not in draft_ids and len(draft_ids) == 4, body

    drafts = []
    for child in body["children"]:
        draft = (await client.get(f"/api/ops/drafts/{child['draft_id']}")).json()
        drafts.append(draft)
    assert {d["channel"] for d in drafts} == {"wechat_article", "xiaohongshu", "community", "notice"}
    assert all(d["review_status"] == "pending_review" for d in drafts)

    # The gateway observed all four calls in flight at the same time.
    assert gateway.max_in_flight == 4
    assert len(gateway.calls) == 4
    # Every channel call was launched inside the same window (max start offset << one delay).
    assert max(deltas) < DELAY / 2, deltas
    # Gateway-side elapsed time for all four channels stays below the sum of four serial delays.
    assert gateway_span < serial_total, (gateway_span, serial_total)
    assert wall_seconds < serial_total, (wall_seconds, serial_total)

    record = {
        "ac": "AC1",
        "channels": [c["channel"] for c in accepted["children"]],
        "children": len(accepted["children"]),
        "drafts": len(drafts),
        "gateway_fixed_delay_s": DELAY,
        "gateway_elapsed_s": round(gateway_span, 3),
        "max_start_offset_s": round(max(deltas), 4),
        "measured_end_to_end_s": round(wall_seconds, 3),
        "serial_sum_s": round(serial_total, 3),
        "speedup_vs_serial": round(serial_total / wall_seconds, 2),
        "gateway_max_in_flight": gateway.max_in_flight,
        "child_status": [c["status"] for c in body["children"]],
        "draft_review_status": sorted({d["review_status"] for d in drafts}),
    }
    write_evidence("ac1-concurrency.json", json.dumps(record, ensure_ascii=False, indent=2) + "\n")


async def test_ac1_serial_control_run_is_slower(client_factory):
    """Control experiment: running the same four pipelines one after another takes ~4x longer."""
    from app.services.gateway import CopySpec
    from app.services.pipeline import CopyPipeline

    gateway = StubModelGateway(latency_seconds=DELAY)
    pipeline = CopyPipeline(gateway)
    specs = [
        CopySpec(channel=channel, tone="formal", highlights=["一", "二", "三"], title="t", summary="s")
        for channel in ("wechat_article", "xiaohongshu", "community", "notice")
    ]
    started = time.perf_counter()
    for spec in specs:
        await pipeline.run(spec)
    serial_seconds = time.perf_counter() - started

    gateway_parallel = StubModelGateway(latency_seconds=DELAY)
    pipeline_parallel = CopyPipeline(gateway_parallel)
    started = time.perf_counter()
    await asyncio.gather(*(pipeline_parallel.run(spec) for spec in specs))
    parallel_seconds = time.perf_counter() - started

    assert parallel_seconds * 2 < serial_seconds, (parallel_seconds, serial_seconds)


async def test_ac2_xiaohongshu_failure_isolated(client_factory):
    gateway = StubModelGateway(latency_seconds=0.05, always_fail={"xiaohongshu"})
    _app, client = await client_factory(gateway=gateway)
    response = await client.post("/api/ops/channel-copy/generate", json=base_payload())
    accepted = response.json()
    assert response.status_code == 202, response.text
    body = await wait_until(client, accepted["parent_job_id"], _all_settled)

    statuses = {child["channel"]: child["status"] for child in body["children"]}
    assert statuses == {
        "wechat_article": "drafted",
        "xiaohongshu": "failed",
        "community": "drafted",
        "notice": "drafted",
    }, body
    failed = [c for c in body["children"] if c["channel"] == "xiaohongshu"][0]
    assert failed["draft_id"] is None
    assert failed["error_code"] == "gateway_upstream_error"
    assert body["status"] == "done"
    drafted = [c for c in body["children"] if c["status"] == "drafted"]
    assert len({c["draft_id"] for c in drafted}) == 3

    write_evidence(
        "ac2-failure-isolation.json",
        json.dumps(
            {
                "ac": "AC2",
                "mock_fault": "xiaohongshu always fails",
                "child_status": statuses,
                "failed_child_error_code": failed["error_code"],
                "drafted_count": len(drafted),
                "parent_status": body["status"],
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
    )


async def test_single_notice_channel_works_alone(client_factory):
    gateway = StubModelGateway(latency_seconds=0.0)
    _app, client = await client_factory(gateway=gateway)
    payload = base_payload(channels=["notice"], notice_type="policy_change")
    response = await client.post("/api/ops/channel-copy/generate", json=payload)
    accepted = response.json()
    body = await wait_until(client, accepted["parent_job_id"], _all_settled)
    assert body["children"][0]["status"] == "drafted"
    draft = (await client.get(f"/api/ops/drafts/{body['children'][0]['draft_id']}")).json()
    assert "【通知】" in draft["body"]
    assert gateway.calls[0].notice_type == "policy_change"


async def test_transient_gateway_fault_on_one_channel(client_factory):
    """Failure isolation is about the failing channel, not the job: the others never stall."""
    gateway = StubModelGateway(latency_seconds=0.02, faults={"community": 1})
    _app, client = await client_factory(gateway=gateway)
    response = await client.post("/api/ops/channel-copy/generate", json=base_payload())
    body = await wait_until(client, response.json()["parent_job_id"], _all_settled)
    statuses = {c["channel"]: c["status"] for c in body["children"]}
    assert statuses["community"] == "failed"
    assert statuses["wechat_article"] == statuses["notice"] == "drafted"