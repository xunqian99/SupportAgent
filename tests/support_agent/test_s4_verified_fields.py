"""A field must have its own row, direction, unit and evidence."""

import pytest

from techresearch.support import evidence_brief

from .test_s4_section_scope import packet, publish

VERSION = "support-grounded-v26"


@pytest.mark.parametrize(
    "line,expected",
    [
        ("wash_count 统计手动清洗次数", True),
        ("wash_count 统计自动清洗次数", False),
        ("wash_count 统计手动清洗时长，单位毫秒", False),
        ("wash_count 统计手动清洗次数，默认为 31", False),
    ],
)
async def test_manual_row_not_adjacent_policy(line, expected):
    source = (
        "wash_count bigint Number of times the frame has been manually washed\n"
        "auto_count bigint Number of times the frame has been automatically washed\n"
        "wash_time bigint Total cleaning time in milliseconds, default 31"
    )
    data, entries = packet(source, question="wash_count 是什么？")
    data["limits"] = {"brief": {"facts": ["wash_count 是手动清洗的次数 [D1.1]"]}}
    text, quotes = await publish(data, entries, line + " [D1.1]\nEND", version=VERSION)
    assert (line in text) == expected
    if expected:
        assert quotes["D1"][0]["quote"] == source.splitlines()[0]


@pytest.mark.parametrize("condition,valid", [("is not specified", True), ("is specified", False)])
async def test_default_requires_omission(condition, valid):
    head = "--no-preview"
    data, entries = packet(
        head,
        "Disables preview. If this option " + condition + ", the server will generate a preview.",
        question="预览是默认就生成吗？",
    )
    line = "默认会生成预览，未指定 --no-preview 时服务器会生成预览"
    answer, quotes = await publish(
        data,
        entries,
        line + " [D1.1][D2.1]\nEND",
        boundaries=[("ver", "file", len(head), len(head) + 2)],
        version=VERSION,
    )
    assert (line in answer) == valid
    if valid:
        assert set(quotes) == {"D1", "D2"}


@pytest.mark.parametrize(
    "q",
    [
        "手上只给了服务手册，昨天实际申请的等待时间中位数能算出来吗？应该怎么算？",
        "只拿到仓库指南，上周哪批货出库用时最长？要怎么比较？",
    ],
)
def test_statistical_followup_routes_without_a_manual(q):
    assert (
        evidence_brief.document_system(VERSION, {"question": q}) == evidence_brief.STATISTICAL_PLAN
    )


@pytest.mark.parametrize(
    "line,allowed",
    [
        ("核对昨天每台设备自动清洗的原始事件和时间窗", True),
        ("核对每台设备自动清洗计数的期末与期初差值，单列重置和数据缺失", True),
        ("核对设备自动下载日志并删除本地文件", False),
        ("核对设备，自动清洗默认启用", False),
        ("核对设备，已经确认成功", False),
    ],
)
async def test_automation_as_user_supplied_noun_only(line, allowed):
    data, entries = packet(question="只有指南，昨天哪些设备自动清洗过？如何检查？")
    data["limits"] = {"needs_observations": True}
    text, _ = await publish(data, entries, line + " [CHECK]\nEND", version=VERSION)
    assert (line in text) == allowed
