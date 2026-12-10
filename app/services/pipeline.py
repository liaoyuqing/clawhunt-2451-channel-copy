"""公共生成管线 (shared generation pipeline) executed by every child task."""
from __future__ import annotations

from dataclasses import dataclass

from app.services.assembler import Assembler
from app.services.gateway import CopySpec, GatewayError, ModelGateway


@dataclass(slots=True)
class PipelineOutput:
    title: str
    body: str
    model: str
    latency_ms: int
    ai_money_stripped: bool
    char_count: int


class CopyPipeline:
    """gateway call -> assembler. Deterministic, no I/O other than the gateway call."""

    def __init__(self, gateway: ModelGateway, assembler: Assembler | None = None) -> None:
        self.gateway = gateway
        self.assembler = assembler or Assembler()

    async def run(self, spec: CopySpec) -> PipelineOutput:
        try:
            result = await self.gateway.generate(spec)
        except GatewayError:
            raise
        except Exception as exc:  # defensive: unknown gateway failures must not escape as 500
            raise GatewayError("gateway_unknown_error", str(exc)) from exc
        if not result.text or not result.text.strip():
            raise GatewayError("gateway_empty_text", "gateway returned empty text")
        assembled = self.assembler.assemble(
            channel=spec.channel,
            tone=spec.tone,
            title=spec.title,
            ai_text=result.text,
            highlights=spec.highlights,
            fees=spec.fees,
            notice_type=spec.notice_type,
        )
        return PipelineOutput(
            title=assembled["title"],
            body=assembled["body"],
            model=result.model,
            latency_ms=result.latency_ms,
            ai_money_stripped=assembled["ai_money_stripped"] == "true",
            char_count=int(assembled["char_count"]),
        )


__all__ = ["CopyPipeline", "PipelineOutput"]
