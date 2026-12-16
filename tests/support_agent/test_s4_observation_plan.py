"""Test that the measurement route receives no misleading example documents."""

import pytest

from techresearch.support import evidence_brief

from .test_s4_quality_mode import quality, with_catalog
from .test_s4_section_scope import packet, publish

VERSION = "support-grounded-v25"


@pytest.mark.parametrize(
    "question",
    [
        "只有质检手册，上周退货占比是多少，怎么算？",
        "只拿到指南，能列出本周实际读到错误值的是哪些终端吗？需要如何复核？",
        "手上只有说明，昨天哪些货物是在取消申请后送达的？怎么验证？",
    ],
)
async def test_measurement_has_one_model_call_without_documents(question):
    agent, _ = quality(
        [
            "虚构记录 [D1.1]",
            "无法确定 [LIMIT]",
            "核对原始记录与对象标识及时间窗 [CHECK]",
            "核对事件发生顺序和最终结果，排除重复记录 [CHECK]",
            "END",
        ]
    )
    with_catalog(agent)
    result = await agent.run(question)
    assert agent.retrieval.calls == []
    assert result.tool_calls == 0 and len(agent.provider.composed) == 1
    assert not result.citations and "虚构" not in result.answer
    assert "原始记录" in result.answer and "发生顺序" in result.answer
    assert "无法" in result.answer and "实际数值" not in result.answer


@pytest.mark.parametrize(
    "q",
    [
        "只有指南，折扣率如何计算，今天实际有多少件？",
        "今天退货占比是多少？如何设置退款策略？",
        "只有教程，今天卖出 65 件，退回 3 件，比例是多少？",
    ],
)
def test_do_not_route_mixed_or_observed_request(q):
    assert (
        evidence_brief.document_system(VERSION, {"question": q}) != evidence_brief.OBSERVATION_PLAN
    )


@pytest.mark.parametrize(
    "claim,valid",
    [
        ("纸张大小限制只用于没有自定义大小的打印作业", True),
        ("纸张大小限制只用于有自定义大小的打印作业", False),
    ],
)
async def test_negative_scope_pair(claim, valid):
    data, entries = packet(
        "Paper size limit ¶\n\nDefault: no limit.\n\nThe paper size limit for print jobs.\n\n"
        "This value is used for jobs that do not have a custom paper size.",
        question="纸张大小限制对自定义作业也生效吗？",
    )
    answer, _ = await publish(data, entries, claim + " [D1.1][D1.2]\nEND", version=VERSION)
    assert (claim in answer) == valid


@pytest.mark.parametrize("wrong", [False, True])
async def test_typed_heading_links_to_its_own_description(wrong):
    header = "print_color\n\n(\n\nboolean\n\n)\n\n#"
    definition = "This parameter determines whether to print pictures in color."
    data, entries = packet(header, definition, question="print_color 控制什么？")
    claim = ("print_size" if wrong else "print_color") + " 决定是否以彩色打印图片"
    answer, quotes = await publish(
        data,
        entries,
        claim + " [D1.1][D2.1]\nEND",
        boundaries=[("ver", "file", len(header), len(header) + 2)],
        version=VERSION,
    )
    assert (claim in answer) != wrong
    if not wrong:
        assert set(quotes) == {"D1", "D2"}
