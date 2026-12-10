"""S5-GW model gateway client: a protocol plus a real HTTP client and an in-repo stub.

Integration point with S5-GW: `ModelGateway.generate` is the only call the pipeline makes.
The production adapter posts to S5-GW's `POST /v1/generate` and normalises its answer into
`GatewayResult`; every failure (network, timeout, upstream error, bad payload) is raised as
`GatewayError` so the child task can fail alone without touching its siblings.
Set `OPS_GATEWAY_BASE_URL` to the real gateway to switch from stub to HTTP client.
"""
from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass, field
from typing import Any, Protocol

import httpx


class GatewayError(RuntimeError):
    """Raised for any gateway-side failure. `code` is stored on the child job."""

    def __init__(self, code: str, message: str = "") -> None:
        super().__init__(message or code)
        self.code = code


@dataclass(slots=True)
class CopySpec:
    """What the AI is asked to draft for one channel (never a price)."""

    channel: str
    tone: str
    highlights: list[str]
    title: str
    summary: str
    notice_type: str | None = None
    start_at: str | None = None
    location: str | None = None
    fees: list[Any] = field(default_factory=list)


@dataclass(slots=True)
class GatewayResult:
    text: str
    model: str
    latency_ms: int
    raw: dict[str, Any] = field(default_factory=dict)


class ModelGateway(Protocol):
    async def generate(self, spec: CopySpec) -> GatewayResult: ...


class HttpModelGateway:
    """Client for S5-GW. Endpoint and key come from environment variables only."""

    def __init__(self, base_url: str, api_key: str | None = None, timeout: float = 20.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.timeout = timeout

    async def generate(self, spec: CopySpec) -> GatewayResult:
        payload = {
            "task": "channel_copy",
            "channel": spec.channel,
            "tone": spec.tone,
            "highlights": spec.highlights,
            "source": {
                "title": spec.title,
                "summary": spec.summary,
                "start_at": spec.start_at,
                "location": spec.location,
                "notice_type": spec.notice_type,
            },
        }
        headers = {"X-Request-Id": str(uuid.uuid4())}
        if self.api_key:
            headers["X-Api-Key"] = self.api_key
        try:
            async with httpx.AsyncClient(base_url=self.base_url, timeout=self.timeout) as client:
                response = await client.post("/v1/generate", json=payload, headers=headers)
        except httpx.TimeoutException as exc:  # pragma: no cover - covered via stub faults
            raise GatewayError("gateway_timeout", str(exc)) from exc
        except httpx.HTTPError as exc:  # pragma: no cover
            raise GatewayError("gateway_unreachable", str(exc)) from exc
        if response.status_code >= 500:
            raise GatewayError("gateway_upstream_error", f"status {response.status_code}")
        if response.status_code >= 400:
            raise GatewayError("gateway_rejected", f"status {response.status_code}")
        try:
            data = response.json()
            return GatewayResult(
                text=str(data["text"]),
                model=str(data.get("model", "s5-gw")),
                latency_ms=int(data.get("latency_ms", 0)),
                raw=data,
            )
        except (ValueError, KeyError, TypeError) as exc:
            raise GatewayError("gateway_bad_payload", str(exc)) from exc


class StubModelGateway:
    """Deterministic stand-in for S5-GW used by tests and local runs.

    `latency_seconds` emulates the fixed gateway delay; `faults` maps a channel to the number
    of times it should fail (then it succeeds), `always_fail` makes a channel fail every time.
    """

    def __init__(
        self,
        latency_seconds: float = 0.0,
        faults: dict[str, int] | None = None,
        always_fail: set[str] | None = None,
        error_code: str = "gateway_upstream_error",
    ) -> None:
        self.latency_seconds = latency_seconds
        self.faults = dict(faults or {})
        self.always_fail = set(always_fail or set())
        self.error_code = error_code
        self.calls: list[CopySpec] = []
        self.spans: list[tuple[float, float]] = []
        self.min_start = float("inf")
        self.max_end = 0.0
        self.in_flight = 0
        self.max_in_flight = 0
        self._lock = asyncio.Lock()

    def start_deltas(self) -> list[float]:
        """Seconds between the first call start and each call start."""
        if not self.spans:
            return []
        base = min(start for start, _end in self.spans)
        return [round(start - base, 4) for start, _end in sorted(self.spans)]

    async def generate(self, spec: CopySpec) -> GatewayResult:
        self.calls.append(spec)
        async with self._lock:
            self.in_flight += 1
            self.max_in_flight = max(self.max_in_flight, self.in_flight)
        try:
            loop = asyncio.get_running_loop()
            started = loop.time()
            self.min_start = min(self.min_start, started)
            if self.latency_seconds:
                await asyncio.sleep(self.latency_seconds)
            if spec.channel in self.always_fail:
                raise GatewayError(self.error_code, f"stub fault for {spec.channel}")
            remaining = self.faults.get(spec.channel, 0)
            if remaining > 0:
                self.faults[spec.channel] = remaining - 1
                raise GatewayError(self.error_code, f"stub transient fault for {spec.channel}")
            latency_ms = int((loop.time() - started) * 1000)
            self.spans.append((started, loop.time()))
            self.max_end = max(self.max_end, loop.time())
            return GatewayResult(
                text=_stub_text(spec),
                model="stub-s5-gw",
                latency_ms=latency_ms,
                raw={"stub": True, "channel": spec.channel},
            )
        finally:
            async with self._lock:
                self.in_flight -= 1


def _stub_text(spec: CopySpec) -> str:
    points = "; ".join(spec.highlights)
    if spec.channel == "wechat_article":
        return f"[{spec.title}] {spec.summary} 关键看点：{points}"
    if spec.channel == "xiaohongshu":
        return f"{spec.title} | 3 个理由值得来：{points} #{spec.tone}"
    if spec.channel == "community":
        return f"社区通告：{spec.title}。{points}。{spec.summary}"
    return f"【{spec.notice_type}】{spec.title}：{points}"


def build_gateway(base_url: str, api_key: str | None, timeout: float) -> ModelGateway:
    """Factory used by the app factory; tests inject `StubModelGateway` directly."""
    if base_url.startswith("stub://"):
        # stub://latency=0.2&fail=xiaohongshu&fail_always=notice
        params = dict(part.split("=", 1) for part in base_url[len("stub://"):].split("&") if "=" in part)
        return StubModelGateway(
            latency_seconds=float(params.get("latency", "0")),
            always_fail={c for c in ("wechat_article", "xiaohongshu", "community", "notice")
                         if c in params.get("fail", params.get("fail_always", ""))},
        )
    return HttpModelGateway(base_url, api_key=api_key, timeout=timeout)


__all__ = [
    "CopySpec", "GatewayError", "GatewayResult", "HttpModelGateway", "ModelGateway",
    "StubModelGateway", "build_gateway",
]