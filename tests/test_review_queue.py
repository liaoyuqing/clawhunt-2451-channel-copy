"""Drafts only enter the review queue; no publish/send surface exists in the API schema."""
from __future__ import annotations

from app.main import create_app


def test_no_publish_or_send_route_in_openapi():
    schema = create_app(database_url=None).openapi()
    paths = set(schema["paths"])
    assert "/api/ops/channel-copy/generate" in paths
    assert "/api/ops/jobs/{parent_job_id}" in paths
    for path in paths:
        lowered = path.lower()
        assert "publish" not in lowered and "send" not in lowered, path
    request_schema = schema["components"]["schemas"]["GenerateRequest"]
    assert set(request_schema["properties"]) == {
        "event_id", "manual_inputs", "channels", "highlights", "tone", "notice_type"
    }


def test_openapi_is_complete():
    schema = create_app(database_url=None).openapi()
    generate = schema["paths"]["/api/ops/channel-copy/generate"]["post"]
    assert "202" in generate["responses"] and "422" in generate["responses"]
    assert schema["components"]["schemas"]["GenerateAccepted"]["properties"].keys() == {"parent_job_id", "children"}
