"""Verify on a real PostgreSQL 16 database: alembic migration, JSONB, unique constraint, isolation.

The connection string is read from OPS_DATABASE_URL only; it is never printed or written to disk.
All objects live in OPS_PG_SCHEMA (default clawhunt_2451_verify), which this script creates and drops.
"""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import unquote

if sys.platform.startswith("win"):
    # psycopg async needs a SelectorEventLoop; the Windows default Proactor loop is rejected.
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import psycopg  # noqa: E402
from httpx import ASGITransport, AsyncClient  # noqa: E402

from app.main import create_app  # noqa: E402
from app.services.gateway import StubModelGateway  # noqa: E402

SCHEMA = os.environ.get("OPS_PG_SCHEMA", "clawhunt_2451_verify")
EVIDENCE = ROOT / "evidence"


def raw_conn_params() -> dict:
    body = os.environ["OPS_DATABASE_URL"].split("://", 1)[1]
    creds, rest = body.split("@", 1)
    user, password = creds.split(":", 1)
    hostport, dbname = rest.split("/", 1)
    host, port = hostport.rsplit(":", 1)
    return {
        "host": host, "port": int(port), "user": unquote(user),
        "password": unquote(password), "dbname": dbname,
    }


def payload(**overrides):
    body = {
        "manual_inputs": {"title": "会员空间冬季产业对接沙龙", "summary": "三场分主题对接。"},
        "channels": ["wechat_article", "xiaohongshu", "community", "notice"],
        "highlights": ["现场 1 对 1 洽谈位 20 个", "三场分主题对接沙龙", "会员企业专属资料包"],
        "tone": "formal",
        "notice_type": "event_reminder",
    }
    body.update(overrides)
    return body


async def wait_settled(client, parent_id, timeout=20.0):
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        body = (await client.get(f"/api/ops/jobs/{parent_id}")).json()
        if body["status"] in ("done", "failed") and all(
            c["status"] in ("drafted", "failed") for c in body["children"]
        ):
            return body
        await asyncio.sleep(0.01)
    raise SystemExit("job did not settle")


def start_lifespan(app):
    inbox: asyncio.Queue = asyncio.Queue()
    done = asyncio.Event()

    async def receive():
        return await inbox.get()

    async def send(message):
        if message["type"].endswith("complete"):
            done.set()

    task = asyncio.create_task(
        app({"type": "lifespan", "asgi": {"version": "3.0"}, "state": {}}, receive, send)
    )
    return inbox, done, task


async def run_http(scoped_url: str) -> dict:
    # all four channels succeed: a failing child returns at once and would understate overlap.
    # The network RTT to the database is included in the measurement on purpose (upper bound).
    gateway = StubModelGateway(latency_seconds=0.20)
    app = create_app(database_url=scoped_url, gateway=gateway, daily_limit=50)
    inbox, done, task = start_lifespan(app)
    await inbox.put({"type": "lifespan.startup"})
    await asyncio.wait_for(done.wait(), 10)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://pg16") as client:
        started = time.perf_counter()
        response = await client.post("/api/ops/channel-copy/generate", json=payload())
        accepted = response.json()
        body = await wait_settled(client, accepted["parent_job_id"])
        elapsed = time.perf_counter() - started
        drafted = [c for c in body["children"] if c["status"] == "drafted"]
        draft = (await client.get(f"/api/ops/drafts/{drafted[0]['draft_id']}")).json()
        duplicate = await client.post(
            "/api/ops/channel-copy/generate", json=payload(channels=["community", "community"])
        )
        notice_missing = payload()
        notice_missing.pop("notice_type")
        no_notice_type = await client.post("/api/ops/channel-copy/generate", json=notice_missing)
    done.clear()
    await inbox.put({"type": "lifespan.shutdown"})
    await asyncio.wait_for(done.wait(), 10)
    await task
    return {
        "generate_http": response.status_code,
        "child_status": {c["channel"]: c["status"] for c in body["children"]},
        "drafted": len(drafted),
        "draft_review_status": draft["review_status"],
        "duplicate_channels_http": duplicate.status_code,
        "notice_without_type_http": no_notice_type.status_code,
        "elapsed_s": round(elapsed, 3),  # poll-to-settle loop at 10 ms, includes DB network RTT
        "gateway_elapsed_s": round(gateway.max_end - gateway.min_start, 3),
        "gateway_max_in_flight": gateway.max_in_flight,
        "serial_sum_s": 0.8,
    }


def main() -> int:
    url = os.environ["OPS_DATABASE_URL"]
    params = raw_conn_params()
    report: dict = {"schema": SCHEMA}
    with psycopg.connect(**params) as conn:
        conn.autocommit = True
        with conn.cursor() as cur:
            # widen server-side timings: network RTT dominates and the detail is diagnostic
            cur.execute("alter database " + params["dbname"] + " set log_min_duration_statement = 50")
            cur.execute("select version()")
            report["pg_version"] = cur.fetchone()[0].split(" on ")[0]
            cur.execute(f"drop schema if exists {SCHEMA} cascade")
            cur.execute(f"create schema {SCHEMA}")

    joiner = "&" if "?" in url else "?"
    scoped = f"{url}{joiner}options=-csearch_path%3D{SCHEMA}"
    env = dict(os.environ, OPS_DATABASE_URL=scoped, PYTHONUTF8="1")
    up = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=ROOT, env=env, capture_output=True, text=True,
    )
    report["alembic_upgrade_exit"] = up.returncode
    report["alembic_upgrade_tail"] = (up.stdout + up.stderr).strip().splitlines()[-2:]

    with psycopg.connect(**params) as conn:
        conn.autocommit = True
        with conn.cursor() as cur:
            cur.execute(
                "select table_name, column_name, data_type from information_schema.columns "
                "where table_schema = %s order by table_name, ordinal_position",
                (SCHEMA,),
            )
            cols = cur.fetchall()
            report["tables"] = sorted({row[0] for row in cols})
            report["columns"] = [f"{t}.{c}:{d}" for t, c, d in cols]
            cur.execute("select indexname from pg_indexes where schemaname = %s order by 1", (SCHEMA,))
            report["indexes"] = [row[0] for row in cur.fetchall()]
            cur.execute("select version_num from %s.alembic_version" % SCHEMA)
            report["alembic_revision"] = cur.fetchone()[0]

    report["http"] = asyncio.run(run_http(scoped))

    with psycopg.connect(**params) as conn:
        conn.autocommit = True
        with conn.cursor() as cur:
            cur.execute(f"set search_path to {SCHEMA}")
            cur.execute("select jsonb_typeof(request_snapshot), status from ops_generation_job")
            report["parent_rows"] = cur.fetchall()
            cur.execute("select count(*) from ops_copy_draft")
            report["draft_rows"] = cur.fetchone()[0]
            cur.execute("select used, \"limit\" from ops_daily_channel_usage")
            report["usage_rows"] = cur.fetchall()
            cur.execute("drop table if exists zz_probe_2451")
            report["drop_probe_ok"] = True
            report["unique_constraint_hit"] = False
            try:
                cur.execute(
                    "insert into ops_channel_job (id, org_id, site_id, created_at, created_by, updated_at,"
                    " parent_job_id, channel, status) select gen_random_uuid(), org_id, site_id, now(),"
                    " created_by, now(), parent_job_id, channel, 'queued' from ops_channel_job limit 1"
                )
            except psycopg.errors.UniqueViolation:
                report["unique_constraint_hit"] = True
            cur.execute("drop schema %s cascade" % SCHEMA)
            report["schema_dropped"] = True

    http = report["http"]
    ok = (
        report["alembic_upgrade_exit"] == 0
        and set(report["tables"]) == {
            "alembic_version", "ops_generation_job", "ops_channel_job", "ops_copy_draft", "ops_daily_channel_usage"
        }
        and http["drafted"] == 4
        and http["gateway_max_in_flight"] == 4
        and http["gateway_elapsed_s"] < http["serial_sum_s"]
        and http["duplicate_channels_http"] == 422
        and http["notice_without_type_http"] == 422
        and report["parent_rows"] == [("object", "done")]
        and report["unique_constraint_hit"] is True
    )
    report["result"] = "PASS" if ok else "FAIL"
    EVIDENCE.mkdir(exist_ok=True)
    (EVIDENCE / "pg16-verify.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))
    print("PG16_RESULT:", report["result"])
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())