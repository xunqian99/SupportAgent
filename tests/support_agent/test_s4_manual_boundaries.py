"""Manual-only estimates, condition direction and separate definition witnesses."""

import pytest

from .test_s4_section_scope import packet, publish

VERSION = "support-grounded-v18"


@pytest.mark.parametrize(
    "question",
    [
        "只有印刷操作手册，能确定昨晚实际印了多少册吗？怎样验证？",
        "没有采样数据，今天的实际合格率是多少？要查哪些数？",
        "仅凭指南能列出上周哪些货物被退回了吗？",
        "只知道开了这个功能，昨日实际降低了多少成本？",
    ],
)
async def test_measurement_gap_has_one_boundary_and_only_valid_checks(question):
    data, entries = packet("A manual describes the setting.", question=question)
    draft = (
        "设置见操作手册 [D1.1]\n无法仅凭说明确定具体清单 [LIMIT]\n"
        "核对同一时段的实际流水和原始清单 [CHECK]\n核对已经成功的原因 [CHECK]\nEND"
    )
    answer, quotes = await publish(data, entries, draft, version=VERSION)
    assert answer.count("无法") == 1 and "实际流水" in answer
    assert "已经成功" not in answer and not quotes and "[D" not in answer
    assert (await publish(data, entries, draft, version="support-grounded-v17"))[1]


@pytest.mark.parametrize(
    "question",
    [
        "只有手册，缓存上限默认是多少？",
        "只有手册，说明进程池的作用，再判断昨天实际用了多少个？",
        "没有采样记录时，请解释统计字段代表什么，昨天的峰值能确认吗？",
        "归档里上周的记录显示进程池怎样？",
        "这份文档列出哪些参数？",
    ],
)
async def test_general_or_mixed_requests_keep_document_facts(question):
    data, entries = packet("This option controls the size of a pool.", question=question)
    answer, quotes = await publish(data, entries, "该选项控制池大小 [D1.1]\nEND", version=VERSION)
    assert "池大小" in answer and quotes


@pytest.mark.parametrize(
    "source,keep",
    [
        ("A message is sent when publish_event is enabled. Only JSON is supported.", False),
        ("A message is sent only when publish_event is enabled.", True),
    ],
)
async def test_only_in_a_different_clause_does_not_prove_exclusivity(source, keep):
    data, entries = packet(source, question="什么时候发送消息？")
    answer, _ = await publish(
        data, entries, "只有开启 publish_event 才发送消息 [D1.1]\nEND", version=VERSION
    )
    assert ("publish_event" in answer) == keep


@pytest.mark.parametrize("name,allowed", [("color_filter", True), ("other_filter", False)])
async def test_typed_attribute_at_verified_chunk_boundary(name, allowed):
    header = "Optional flags\n\nImage.\n\n" + name + "\n\n¶"
    body = "A boolean. If this option is set to True, the filter removes colors."
    data, entries = packet(header, body, question="color_filter 如何生效？")
    draft = "color_filter=True 时过滤颜色 [D2.1]\nEND"
    out, quotes = await publish(
        data,
        entries,
        draft,
        boundaries=[("ver", "file", len(header), len(header) + 2)],
        version=VERSION,
    )
    assert ("color_filter" in out) == allowed
    if allowed:
        assert quotes["D1"][0]["quote"].endswith("color_filter\n\n¶")
        assert quotes["D2"][0]["quote"] == body
        assert "color_filter" not in (await publish(data, entries, draft, version=VERSION))[0]


@pytest.mark.parametrize(
    "arg,allowed",
    [
        ("120 秒（即 2 分钟）", True),
        ("120 分钟（即 2 分钟）", False),
        ("121 秒（即 2 分钟）", False),
    ],
)
async def test_numeric_unit_requires_same_definition_and_exact_conversion(arg, allowed):
    source = (
        "Some unrelated guide. " * 22 + "\n\nRenderer.\n\nsleep_limit\n\n¶\n\n"
        "A number. If pause_mode is enabled, this option sets the maximum wait in seconds. "
        "By default, this option is set to 120, which is 2 minutes."
    )
    data, entries = packet(source, question="启用 pause_mode 后 sleep_limit 如何设置？")
    assert data["evidence_catalog"][0]["citation"]["passages"]["D1.2"].startswith("A number.")
    out, quotes = await publish(
        data,
        entries,
        f"启用 pause_mode 时，sleep_limit 默认 {arg}，表示等待上限 [D1.2]\nEND",
        version=VERSION,
    )
    assert ("sleep_limit" in out) == allowed
    if allowed:
        assert len(quotes["D1"]) == 2
        assert all("unrelated" not in s["quote"] for s in quotes["D1"])


@pytest.mark.parametrize(
    "question",
    [
        "只知道原来有 120 个，实际减少了 30 个，现在还有多少个？",
        "只给一份手册，如何启用这个选项？昨晚实际运行了多少次？",
        "只给操作指南，统计的是哪些对象，昨天实际有多少条？",
    ],
)
async def test_do_not_replace_calculations_or_mixed_questions(question):
    from techresearch.support.question_coverage import operational_gap

    assert not operational_gap(question)


async def test_a_conceptual_delay_is_not_a_percentile():
    data, entries = packet(
        "The delay is calculated from the size of the job.", question="任务延迟是如何计算的？"
    )
    answer, _ = await publish(data, entries, "延迟根据任务大小计算 [D1.1]\nEND", version=VERSION)
    assert "任务大小" in answer and "样本量" not in answer


async def test_an_incomplete_declaration_cannot_release_a_boolean():
    head = "Controller.\n\nuse_cache\n\n¶"
    body = "A boolean. If this option is set to True, the filter caches results."
    data, entries = packet(head, body, question="use_cache 如何生效？")
    for state in ["False", "True"]:
        entries[0]["citation"]["position_verified"] = state == "False"
        out, _ = await publish(
            data,
            entries,
            f"use_cache={state} 时缓存结果 [D2.1]\nEND",
            boundaries=[("ver", "file", len(head), len(head) + 2)],
            version=VERSION,
        )
        assert "use_cache" not in out


@pytest.mark.parametrize("flag,ok", [("--rough", True), ("--wrong", False)])
async def test_selected_label_and_body_fit_separately_even_if_join_is_too_large(flag, ok):
    source = (
        "Description of an unrelated option. " * 10 + "\n\n-R\n\n--rough\n\n"
        "The estimate can vary by 5% because the input size changes. "
        + "The amount is approximate. " * 9
        + "\n\n-S\n\n--speed\n\n"
    )
    data, entries = packet(source, question=f"为什么 {flag} 显示的值会变化？")
    draft = f"{flag} 可能因输入大小变化而有 5% 的差异 [D1.1][D1.2]\nEND"
    out, quotes = await publish(data, entries, draft, version=VERSION)
    assert ("5%" in out) == ok
    if ok:
        assert all(
            "unrelated" not in s["quote"] and "--speed" not in s["quote"] for s in quotes["D1"]
        )
        assert len(quotes["D1"]) == 2
