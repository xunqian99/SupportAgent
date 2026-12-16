"""Candidate claims require separate confirmation and a verified source."""

import pytest

from .test_s4_section_scope import packet, publish

VERSION = "support-grounded-v23"
PASSAGE = "A value of zero disables all downloads."
CLAIM = "值为 0 时禁用全部下载"
LINE = CLAIM + " [D1.1]"


async def render(line=LINE, draft=LINE, passage=PASSAGE, *, forged=False, version=VERSION):
    data, entries = packet(passage, question="取值怎样影响下载？")
    if forged:
        entries[0]["citation"]["position_verified"] = False
    data["limits"] = {"brief": {"facts": [line]}}
    return await publish(data, entries, draft + "\nEND", version=version)


async def test_confirmed_word_number_only_in_the_selected_passage():
    answer, quotes = await render()
    assert CLAIM in answer
    assert quotes["D1"][0]["quote"] == PASSAGE
    assert CLAIM not in (await render(version="support-grounded-v22"))[0]


@pytest.mark.parametrize(
    "kwargs",
    [
        dict(draft=""),
        dict(passage="One disables downloads."),
        dict(line=CLAIM + " [D2.1]"),
        dict(line=LINE.replace("全部", "部分")),
        dict(forged=True),
        dict(draft="F1"),
        dict(passage="A value of zero enables downloads."),
        dict(passage="Retry after zero seconds. A value of two disables downloads."),
    ],
)
async def test_reject_unconfirmed_or_contradictory_word_numbers(kwargs):
    text, _ = await render(**kwargs)
    assert CLAIM not in text


@pytest.mark.parametrize(
    "claim,quote",
    [
        ("proxy_cache 默认启用", "proxy_cache ¶\n\nDefault: Disabled."),
        ("photo_size 默认为 23", "photo_size ¶\n\nDefault: 21."),
        ("纸张最大支持 300 秒", "The limit is 300 milliseconds."),
        ("free_space 支持 file_trim", "free_space does not support file_trim."),
        ("订阅方式见 http://bad.invalid", "Subscribe to the service."),
        ("本次已经宕机", "Service downtime."),
    ],
)
async def test_agreement_cannot_override_hard_conflicts(claim, quote):
    line = claim + " [D1.1]"
    text, _ = await render(line, line, quote)
    assert claim not in text


@pytest.mark.parametrize(
    "question,needed",
    [
        ("只有说明，过去一周哪台设备平均每次运行时间最长？", ("平均", "次数", "重置")),
        ("只有说明，昨天哪些设备实际重试后最终仍失败？", ("实际", "失败", "标识")),
        ("只有指南，今天哪些快件从寄出到收到超过两小时？", ("时钟", "阈值", "标识")),
    ],
)
async def test_missing_data_sources_and_calculations(question, needed):
    data, entries = packet("An unrelated manual.", question=question)
    data["limits"] = {"needs_observations": True}
    text, quotes = await publish(
        data, entries, "无法判断 [LIMIT]\n核对时间 [CHECK]\nEND", version=VERSION
    )
    assert not quotes and "无法" in text and all(word in text for word in needed)
