"""Contrasts for independent source bindings, not tied to any measured question."""

import pytest

from techresearch.support import grounded_answer as ga

from .test_s4_quality_mode import quality, with_catalog
from .test_s4_section_scope import packet, publish

NEW = "support-grounded-v20"


async def answer(question, sources, line, *, border=True, version=NEW):
    data, entries = packet(*sources, question=question)
    boundaries = [("ver", "file", len(sources[0]), len(sources[0]) + 2)] if border else []
    return await publish(data, entries, line + "\nEND", version=version, boundaries=boundaries)


HEAD = "paper_selection ¶\n\nDefault: {'matte'} (set, list, or tuple of supported media).\n\n"
DESCRIPTION = "A list of paper types. If the paper is not listed, the printer reports an error.\n\n"
EXAMPLE = "Example:\n\npaper_selection = ['silk']"
PAPER = "paper_selection 表示纸张列表，未列出的纸张会报错 [D1.2]"


async def test_a_later_assignment_cannot_invalidate_an_earlier_declaration():
    q = "paper_selection 的作用是什么？"
    sources = [HEAD + DESCRIPTION + EXAMPLE]
    text, quotes = await answer(q, sources, PAPER)
    assert "报错" in text and quotes["D1"][0]["quote"] == "paper_selection ¶"
    assert quotes["D1"][1]["quote"].strip() == DESCRIPTION.strip()
    assert "报错" not in (await answer(q, sources, PAPER, version=ga.CONTEXT_FORMAT))[0]


@pytest.mark.parametrize(
    "other", ["finish_type ¶\n\n", "finish_type = 'linen'\n\n", "Example:\n\n"]
)
async def test_next_topic_or_example_cannot_inherit_a_heading(other):
    sources = [HEAD + other + DESCRIPTION + EXAMPLE]
    text, _ = await answer("paper_selection 的作用是什么？", sources, PAPER)
    assert "报错" not in text


TYPED = "Previous setting.\n\nalarm_delay\n\n(\n\ninteger\n\n)\n\n#"
BODY = "Specifies the time before an alarm sounds.\n\nother_delay\n\n(\n\ninteger\n\n)\n\n#"
ALARM = "alarm_delay 约束告警响起前的时间 [D2.1]"


@pytest.mark.parametrize("defect", ["", "unverified", "other", "value", "nonadjacent", "forged"])
async def test_typed_heading_only_establishes_identity(defect):
    data, entries = packet(TYPED, BODY, question="alarm_delay 有什么作用？")
    edge = ("ver", "file", len(TYPED), len(TYPED) + 2)
    if defect == "unverified":
        entries[0]["citation"]["position_verified"] = False
    if defect == "forged":
        data["evidence_catalog"][0]["citation"]["passages"]["D1.1"] = "alarm_delay"
    line = ALARM.replace("alarm_delay", "fake_delay") if defect == "other" else ALARM
    if defect == "value":
        line = "alarm_delay 默认为 22 [D2.1]"
    text, citations = await publish(
        data,
        entries,
        line + "\nEND",
        version=NEW,
        boundaries=[] if defect == "nonadjacent" else [edge],
    )
    if defect:
        assert not citations
    else:
        assert "[D1][D2]" in text
        assert citations["D1"][0]["quote"].startswith("alarm_delay")
        assert citations["D2"][0]["quote"] == BODY.split("\n\n")[0]


FIELD = (
    "Exposure Policy ¶\n\nAn exposure policy can contain the following keys:\n\n"
    "frame_count\n\nSets the number of frames. The default is to capture 8 times.\n\n"
    "flash_delay\n\nDefines the number of milliseconds between flashes. Default is 12.\n\n"
    "extra_delay\n\nDefines the number of seconds to wait. Default is 42."
    "\n\nNotes:\n\n" + "An unrelated paragraph. " * 16
)
REQUEST = "exposure_policy 的 frame_count 和 flash_delay 默认是什么？"


@pytest.mark.parametrize(
    "claim,expected",
    [
        ("exposure_policy 的 frame_count 默认拍摄 8 次", "8"),
        ("flash_delay 默认 12 毫秒", "12 毫秒"),
        ("other_policy 的 frame_count 默认拍摄 8 次", ""),
        ("exposure_policy 的 frame_count 默认拍摄 12 次", ""),
        ("flash_delay 默认 12 秒", ""),
        ("flash_delay 默认 42 秒", ""),
    ],
)
async def test_numeric_defaults_match_local_owner_and_dimension(claim, expected):
    data, _ = packet(FIELD)
    assert "extra_delay" in data["evidence_catalog"][0]["citation"]["passages"]["D1.1"]
    text, quotes = await answer(REQUEST, [FIELD], claim + " [D1.1]")
    if not expected:
        assert not quotes
    else:
        assert expected in text and "D1" in quotes
        assert "extra_delay" not in quotes["D1"][0]["quote"]


@pytest.mark.parametrize("change", ["", "optional", "different", "negative", "example"])
async def test_only_when_and_must_are_tied_to_the_same_action(change):
    body = "The job runs only when triggered and must be triggered."
    if change == "optional":
        body = body.replace("must", "may")
    if change == "different":
        body = body.replace("triggered", "saved")
    if change == "negative":
        body = body.replace("must be", "must not be")
    if change == "example":
        body = "For example, " + body
    line = "任务必须 trigger，只有被 trigger 才执行 [D1.1]"
    text, _ = await answer("任务要 trigger 吗？", [body], line)
    assert ("必须" in text) == (not change)


@pytest.mark.parametrize(
    "question,draft,must,avoid",
    [
        (
            "仅凭指南，能列出今天用过期报价的订单清单吗？怎么确认？",
            "核对下单时间，晚于调价者判为过期",
            ["同一", "版本", "时点"],
            ["判为过期"],
        ),
        (
            "只有操作说明，上周有几次作业因超时而中止？怎么核验？",
            "核对所有作业，以作业总量为分母计算占比",
            ["超时", "次数"],
            ["分母", "占比"],
        ),
        (
            "只有使用手册，昨日有多少个包裹是重发后才签收的？",
            "核对昨日日志",
            ["重发", "去重", "标识"],
            [],
        ),
        (
            "仅凭说明，昨天实际返工率是多少？",
            "核对昨日各车间的返工量和总产量，按相同范围计算占比",
            ["占比"],
            ["去重"],
        ),
    ],
)
async def test_measurement_keeps_object_and_operation(question, draft, must, avoid):
    agent, events = quality(["无法确认 [LIMIT]", draft + " [CHECK]", "END"])
    with_catalog(agent)
    result = await agent.run(question)
    assert all(x in result.answer for x in must) and all(x not in result.answer for x in avoid)
    assert len(result.answer.split("\n\n")) <= 3
    assert not result.citations
    assert all(v["total_sizing_tokens"] <= 12000 for k, v in events if k == "context.built")


@pytest.mark.parametrize(
    "question,needed,forbidden",
    [
        ("仅凭指南，今天有多少个过期订单？", "失效日期", "读取时点"),
        ("只有说明，上周重试没有成功的请求有多少个？", "失败明细", "最终成功确认"),
        ("只有指南，今天哪些机器超时但没有中止？", "机器清单", "终止原因"),
        ("只有操作手册，昨日重试后成功的比例是多少？", "分母", "去重计数"),
        ("只有手册，今天哪些请求读了旧值？", "采集端读日志", "按时间判为"),
    ],
)
async def test_different_measures_and_useful_check_sources_survive(question, needed, forbidden):
    data, entries = packet("Read this manual.", question=question)
    data["limits"] = {"needs_observations": True}
    line = f"核对{needed}与事件时段 [CHECK]\nEND"
    text, _ = await publish(data, entries, line, version=NEW)
    assert needed in text and forbidden not in text


@pytest.mark.parametrize(
    "bad",
    [
        "exposure_policy 的 frame_count 默认不拍摄 8 次",
        "exposure_policy 的 frame_count 默认删除 8 次",
        "flash_delay 默认至少 12 毫秒",
        "flash_delay 默认 12 毫秒，超过后自动清除历史",
    ],
)
async def test_local_proof_does_not_authorize_an_arbitrary_action(bad):
    text, quotes = await answer(REQUEST, [FIELD], bad + " [D1.1]")
    assert bad not in text and not quotes


async def test_verified_count_cannot_license_an_unverified_consequence():
    claim = "exposure_policy 的 frame_count 默认拍摄 8 次"
    text, _ = await answer(REQUEST, [FIELD], claim + "，任务完成后清空相册 [D1.1]")
    assert claim in text and "清空" not in text
    text, _ = await answer(REQUEST, [FIELD], claim + "，但仅限室外拍摄 [D1.1]")
    assert claim not in text


@pytest.mark.parametrize("separator", ["\n\n", "\r\n\r\n"])
async def test_both_parts_of_a_declared_unit_can_be_checked_within_two_adjacent_labels(separator):
    short = FIELD.split("\n\nNotes:")[0].replace("\n\n", separator)
    data, _ = packet(short)
    labels = data["evidence_catalog"][0]["citation"]["passages"]
    assert "frame_count" in labels["D1.2"]
    for label in ("[D1.2]", "[D1.1][D1.2]"):
        line = f"exposure_policy 的 frame_count 默认拍摄 8 次 {label}"
        text, quotes = await answer(REQUEST, [short], line)
        assert "8 次" in text and "Exposure Policy" in quotes["D1"][0]["quote"]
    text, quotes = await answer(REQUEST, [short], "flash_delay 默认 12 毫秒 [D1.3]")
    assert "12 毫秒" in text and "extra_delay" not in quotes["D1"][0]["quote"]
