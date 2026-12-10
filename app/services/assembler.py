"""Deterministic assembler: composes the final copy and the fee sentence.

Money rule: the AI never computes an amount. Fee amounts arrive as integer fen from the caller and
are only formatted here, by the assembler, with thousand separators and a fixed two decimals.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

_CHANNEL_RULES: dict[str, dict[str, str | int]] = {
    "wechat_article": {"label": "公众号长文", "max_chars": 20000, "prefix": "", "suffix": ""},
    "xiaohongshu": {"label": "小红书笔记", "max_chars": 1000, "prefix": "", "suffix": ""},
    "community": {"label": "社区群公告", "max_chars": 600, "prefix": "", "suffix": ""},
    "notice": {"label": "正式通知", "max_chars": 800, "prefix": "【通知】", "suffix": ""},
}

TONE_STYLE = {
    "formal": {"opening": "各位会员：", "closing": "敬请周知。"},
    "friendly": {"opening": "大家好～", "closing": "等你来参加！"},
}

_CURRENCY = re.compile(r"[¥￥$]|\d+(\.\d+)?\s*(元|块|元整)")


@dataclass(slots=True)
class FeeItem:
    label: str
    amount_fen: int

    def __post_init__(self) -> None:
        if isinstance(self.amount_fen, bool) or not isinstance(self.amount_fen, int):
            raise TypeError("amount_fen must be an int (fen)")
        if self.amount_fen < 0:
            raise ValueError("amount_fen must be >= 0")


def format_fen(amount_fen: int) -> str:
    if isinstance(amount_fen, bool) or not isinstance(amount_fen, int):
        raise TypeError("amount_fen must be an int (fen)")
    if amount_fen < 0:
        raise ValueError("amount_fen must be >= 0")
    yuan, fen = divmod(amount_fen, 100)
    return f"¥{yuan:,}.{fen:02d}"


def fee_sentence(fees: list[FeeItem]) -> str:
    if not fees:
        return ""
    parts = "、".join(f"{fee.label} {format_fen(fee.amount_fen)}" for fee in fees)
    return f"费用说明：{parts}。最终以对账单为准。"


class Assembler:
    def strip_ai_money(self, text: str) -> tuple[str, bool]:
        """Remove any amount the model may have invented; only the assembler may state fees."""
        cleaned, hits = _CURRENCY.subn("", text)
        return cleaned.strip(), hits > 0

    def assemble(
        self,
        *,
        channel: str,
        tone: str,
        title: str,
        ai_text: str,
        highlights: list[str],
        fees: list[FeeItem] | None = None,
        notice_type: str | None = None,
    ) -> dict[str, str]:
        rule = _CHANNEL_RULES[channel]
        style = TONE_STYLE[tone]
        body, stripped = self.strip_ai_money(ai_text)
        lines = [f"{rule['prefix']}{title}"] if rule["prefix"] else [title]
        lines.append(f"{style['opening']}{body}")
        if channel == "xiaohongshu":
            lines.append(" · ".join(f"✅{h}" for h in highlights))
        sentence = fee_sentence(fees or [])
        if sentence:
            lines.append(sentence)
        if channel == "notice" and notice_type:
            lines.append(f"（类型：{notice_type}）")
        lines.append(style["closing"])
        assembled = "\n".join(line for line in lines if line)
        return {
            "title": title,
            "body": assembled,
            "ai_money_stripped": "true" if stripped else "false",
            "char_count": str(len(assembled)),
        }


__all__ = ["Assembler", "FeeItem", "fee_sentence", "format_fen"]
