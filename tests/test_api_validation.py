"""AC3 / AC4 + request-shape contract (interface tests, status codes only)."""
from __future__ import annotations

import pytest

from tests.support import base_payload


async def _post(client, payload):
    return await client.post("/api/ops/channel-copy/generate", json=payload)


async def test_ac3_notice_without_notice_type_returns_422(client):
    _app, client = client
    payload = base_payload(channels=["community", "notice"])
    payload.pop("notice_type")
    response = await _post(client, payload)
    assert response.status_code == 422, response.text
    body = response.json()
    assert any("notice_type is required" in item["msg"] for item in body["detail"]), body


async def test_ac3_notice_type_null_is_also_422(client):
    _app, client = client
    response = await _post(client, base_payload(channels=["notice"], notice_type=None))
    assert response.status_code == 422, response.text


async def test_ac3_notice_type_not_needed_without_notice_channel(client):
    _app, client = client
    payload = base_payload(channels=["wechat_article", "community"])
    payload.pop("notice_type")
    response = await _post(client, payload)
    assert response.status_code == 202, response.text


@pytest.mark.parametrize(
    "channels",
    [
        ["xiaohongshu", "xiaohongshu"],
        ["wechat_article", "community", "community"],
        ["notice", "notice"],
        ["wechat_article", "xiaohongshu", "community", "community"],
    ],
)
async def test_ac4_duplicate_channels_return_422(client, channels):
    _app, client = client
    payload = base_payload(channels=channels)
    if "notice" not in channels:
        payload.pop("notice_type")
    response = await _post(client, payload)
    assert response.status_code == 422, response.text
    assert any("duplicates" in item["msg"] for item in response.json()["detail"])


async def test_ac4_three_same_channels_still_422(client):
    _app, client = client
    response = await _post(client, base_payload(channels=["community", "community", "community"], notice_type=None))
    assert response.status_code == 422


@pytest.mark.parametrize(
    "overrides",
    [
        {"channels": []},
        {"channels": ["wechat_article", "xiaohongshu", "community", "notice", "community"]},
        {"highlights": ["只有两条", "没有第三条"]},
        {"highlights": ["一", "二", "三", "四"]},
        {"highlights": ["一是" + "长" * 49, "二", "三"]},
    ],
)
async def test_other_request_shape_violations_return_422(client, overrides):
    _app, client = client
    response = await _post(client, base_payload(**overrides))
    assert response.status_code == 422, (overrides, response.text)


async def test_fifty_char_highlight_is_accepted(client):
    _app, client = client
    payload = base_payload(channels=["community"], highlights=["一" * 50, "二", "三"], notice_type=None)
    response = await _post(client, payload)
    assert response.status_code == 202, response.text


async def test_generate_response_shape_and_no_publish_parameter(client):
    _app, client = client
    response = await _post(client, base_payload())
    assert response.status_code == 202, response.text
    body = response.json()
    assert set(body) == {"parent_job_id", "children"}
    assert len(body["children"]) == 4
    assert {child["channel"] for child in body["children"]} == {
        "wechat_article", "xiaohongshu", "community", "notice"
    }
    assert all(child["job_id"] for child in body["children"])
    # A publish flag is not part of the contract: it must be rejected instead of silently ignored.
    bad = await _post(client, base_payload(publish=True))
    assert bad.status_code == 422


async def test_unknown_parent_job_returns_404(client):
    _app, client = client
    response = await client.get("/api/ops/jobs/00000000-0000-0000-0000-000000000000")
    assert response.status_code == 404
