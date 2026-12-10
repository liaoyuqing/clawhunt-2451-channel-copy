"""End-to-end run against a real uvicorn process (real HTTP, real BackgroundTasks).

Usage:  python scripts/run_e2e.py  (from the repository root, server started separately)
It starts its own uvicorn server on a random free port to keep the command self-contained.
Results are written to evidence/e2e-*.json and printed to stdout.
"""
from __future__ import annotations

import asyncio
import json
import os
import socket
import sys
import tempfile
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import uvicorn  # noqa: E402

from app.main import create_app  # noqa: E402
from app.services.gateway import StubModelGateway  # noqa: E402

EVIDENCE = ROOT / "evidence"
DELAY = 0.30


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def payload(**overrides):
    body = {
        "manual_inputs": {
            "title": "会员空间冬季产业对接沙龙",
            "summary": "三场分主题对接，现场配 1 对 1 洽谈位。",
        },
        "channels": ["wechat_article", "xiaohongshu", "community", "notice"],
        "highlights": ["现场 1 对 1 洽谈位 20 个", "三场分主题对接沙龙", "会员企业专属资料包"],
        "tone": "friendly",
        "notice_type": "event_reminder",
    }
    body.update(overrides)
    return body


async def wait_settled(client, parent_id, timeout=15.0):
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        body = (await client.get(f"/api/ops/jobs/{parent_id}")).json()
        if body["status"] in ("done", "failed") and all(
            c["status"] in ("drafted", "failed") for c in body["children"]
        ):
            return body
        await asyncio.sleep(0.01)
    raise SystemExit(f"job {parent_id} did not settle in {timeout}s")


async def scenario_parallel(base: str) -> dict:
    gateway = StubModelGateway(latency_seconds=DELAY)
    app = create_app(database_url=f"sqlite+aiosqlite:///{tempfile.mkdtemp()}/e2e.db", gateway=gateway, daily_limit=50)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=free_port(), log_level="warning"))
    task = asyncio.create_task(server.serve())
    while not server.started:
        await asyncio.sleep(0.02)
    port = server.servers[0].sockets[0].getsockname()[1]
    async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}") as client:
        started = time.perf_counter()
        response = await client.post("/api/ops/channel-copy/generate", json=payload())
        accepted = response.json()
        body = await wait_settled(client, accepted["parent_job_id"])
        elapsed = time.perf_counter() - started
        drafts = [await client.get(f"/api/ops/drafts/{c['draft_id']}") for c in body["children"]]
    server.should_exit = True
    await task
    return {
        "scenario": "parallel-4-channels",
        "http_status": response.status_code,
        "children": len(accepted["children"]),
        "child_status": [c["status"] for c in body["children"]],
        "drafts": [{"channel": d.json()["channel"], "review_status": d.json()["review_status"]} for d in drafts],
        "gateway_fixed_delay_s": DELAY,
        "serial_sum_s": round(4 * DELAY, 3),
        "e2e_elapsed_s": round(elapsed, 3),
        "gateway_elapsed_s": round(gateway.max_end - gateway.min_start, 3),
        "gateway_max_in_flight": gateway.max_in_flight,
        "start_offsets_s": gateway.start_deltas(),
    }


async def scenario_failure(base: str) -> dict:
    gateway = StubModelGateway(latency_seconds=0.05, always_fail={"xiaohongshu"})
    app = create_app(database_url=f"sqlite+aiosqlite:///{tempfile.mkdtemp()}/e2e.db", gateway=gateway)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=free_port(), log_level="warning"))
    task = asyncio.create_task(server.serve())
    while not server.started:
        await asyncio.sleep(0.02)
    port = server.servers[0].sockets[0].getsockname()[1]
    async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}") as client:
        response = await client.post("/api/ops/channel-copy/generate", json=payload())
        body = await wait_settled(client, response.json()["parent_job_id"])
    server.should_exit = True
    await task
    return {
        "scenario": "xiaohongshu-fails",
        "http_status": response.status_code,
        "parent_status": body["status"],
        "child_status": {c["channel"]: c["status"] for c in body["children"]},
        "child_error": {c["channel"]: c["error_code"] for c in body["children"] if c["status"] == "failed"},
        "drafted": sum(1 for c in body["children"] if c["status"] == "drafted"),
    }


async def scenario_validation(base: str) -> dict:
    app = create_app(database_url=f"sqlite+aiosqlite:///{tempfile.mkdtemp()}/e2e.db", gateway=StubModelGateway())
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=free_port(), log_level="warning"))
    task = asyncio.create_task(server.serve())
    while not server.started:
        await asyncio.sleep(0.02)
    port = server.servers[0].sockets[0].getsockname()[1]
    results = {}
    async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}") as client:
        no_notice_type = payload()
        no_notice_type.pop("notice_type")
        cases = {
            "notice_without_notice_type": no_notice_type,
            "duplicate_channels": payload(channels=["community", "community"]),
            "duplicate_notice": payload(channels=["notice", "notice"]),
            "valid_control": payload(channels=["community"], notice_type=None),
        }
        for name, body in cases.items():
            r = await client.post("/api/ops/channel-copy/generate", json=body)
            results[name] = {"http_status": r.status_code, "detail": r.json().get("detail") if r.status_code != 202 else None}
    server.should_exit = True
    await task
    return {"scenario": "validation", "cases": results}


async def amain() -> int:
    EVIDENCE.mkdir(exist_ok=True)
    report = {
        "parallel": await scenario_parallel(""),
        "failure": await scenario_failure(""),
        "validation": await scenario_validation(""),
    }
    ok = (
        report["parallel"]["http_status"] == 202
        and report["parallel"]["child_status"] == ["drafted"] * 4
        and report["parallel"]["gateway_max_in_flight"] == 4
        and report["parallel"]["e2e_elapsed_s"] < report["parallel"]["serial_sum_s"]
        and report["failure"]["child_status"]["xiaohongshu"] == "failed"
        and report["failure"]["drafted"] == 3
        and report["validation"]["cases"]["notice_without_notice_type"]["http_status"] == 422
        and report["validation"]["cases"]["duplicate_channels"]["http_status"] == 422
        and report["validation"]["cases"]["valid_control"]["http_status"] == 202
    )
    (EVIDENCE / "e2e-run.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    print("E2E_RESULT:", "PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(amain()))
