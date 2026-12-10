"""Assembler owns every money string; the AI text is sanitised first."""
from __future__ import annotations

import pytest

from app.services.assembler import Assembler, FeeItem, fee_sentence, format_fen


@pytest.mark.parametrize(
    "fen,expected",
    [(0, "¥0.00"), (1, "¥0.01"), (99, "¥0.99"), (100, "¥1.00"), (10440, "¥104.40"), (123456789, "¥1,234,567.89")],
)
def test_format_fen(fen, expected):
    assert format_fen(fen) == expected


@pytest.mark.parametrize("bad", [1.5, "100", True, -1])
def test_amount_must_be_non_negative_int_fen(bad):
    with pytest.raises((TypeError, ValueError)):
        format_fen(bad)


def test_fee_sentence_is_assembler_output():
    sentence = fee_sentence([FeeItem("会员场地使用费", 120000), FeeItem("茶歇", 3500)])
    assert sentence == "费用说明：会员场地使用费 ¥1,200.00、茶歇 ¥35.00。最终以对账单为准。"


def test_ai_invented_amount_is_stripped():
    assembler = Assembler()
    cleaned, stripped = assembler.strip_ai_money("本次活动收费 500 元，须缴 ¥200，性价比高")
    assert stripped is True
    assert "500 元" not in cleaned and "¥200" not in cleaned


def test_assembler_body_contains_only_assembler_fee():
    assembler = Assembler()
    out = assembler.assemble(
        channel="community",
        tone="friendly",
        title="冬季沙龙",
        ai_text="现场交流 300 元一位",
        highlights=["一", "二", "三"],
        fees=[FeeItem("会员场地使用费", 10440)],
    )
    assert "300 元" not in out["body"]
    assert "费用说明：会员场地使用费 ¥104.40" in out["body"]
    assert out["ai_money_stripped"] == "true"


def test_assembler_has_no_fee_line_when_no_fee_given():
    assembler = Assembler()
    out = assembler.assemble(
        channel="xiaohongshu", tone="friendly", title="t", ai_text="a", highlights=["一", "二", "三"]
    )
    assert "费用说明" not in out["body"]
