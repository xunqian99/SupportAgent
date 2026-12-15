"""End-to-end tests with a deterministic provider and the production graph."""

import pytest

from .test_s4_claim_binding import show


@pytest.mark.parametrize("value", ["27", "806", "None", "False"])
async def test_default_coverage_is_per_subject_even_if_both_names_appear(value):
    result = await show(
        "job_limit 默认为 9，可与 batch_limit 对照 [D1.1]",
        "job_limit ¶\n\nDefault: 9.\n\nSee also batch_limit.",
        f"batch_limit ¶\n\nDefault: {value}.",
        question="job_limit 和 batch_limit 的默认值分别是多少？",
    )
    assert "job_limit 默认为 9" in result.answer
    assert f"batch_limit 的默认值为 {value} [D2]" in result.answer
    assert result.citations[-1]["supporting_quotes"][0]["start"] == 51


@pytest.mark.parametrize("wrong", ["9", "True", "None"])
async def test_value_elsewhere_in_same_quote_cannot_prove_a_default(wrong):
    result = await show(
        f"jobs_pending 默认为 {wrong} [D1.1]",
        f"jobs_pending ¶\n\nDefault: False.\n\njobs_batch ¶\n\nDefault: {wrong}.",
    )
    assert f"默认为 {wrong}" not in result.answer


@pytest.mark.parametrize(
    "second",
    [
        "Default: 8 when using threads.",
        "Example: Default: 8.",
        "Default: 8.\n\nDefault: 9.",
        "Default: 8 milliseconds.",
        "Default: 8.25 seconds.",
        "Default: 8. [D2]",
        "Default: not 8.",
    ],
)
async def test_dont_complete_ambiguous_or_partial_values(second):
    result = await show(
        "手册列出了相关选项 [D1.1]",
        "List of options.",
        "batch_limit ¶\n\n" + second,
        question="batch_limit 的默认值？",
    )
    assert "8" not in result.answer


async def test_disagreement_between_delivered_documents_blocks_completion():
    result = await show(
        "手册列出了选项 [D1.1]",
        "List of options.",
        "batch_limit ¶\n\nDefault: 8.",
        "batch_limit ¶\n\nDefault: 9.",
        question="batch_limit 的默认值？",
    )
    assert "8" not in result.answer and "9" not in result.answer


@pytest.mark.parametrize("strong", ["是运行的前提", "是必要条件", "不可或缺"])
async def test_examples_do_not_satisfy_necessity_even_if_another_subject_is_required(strong):
    result = await show(
        f"collector {strong} [D1.1]",
        "A collector can be used to group metrics. The registry is required.",
    )
    assert strong not in result.answer


async def test_explicit_requirement_is_preserved():
    assert (
        "必要条件"
        in (
            await show(
                "collector 是必要条件 [D1.1]",
                "A collector is required for processing.",
            )
        ).answer
    )


@pytest.mark.parametrize("wrong", ["any server has", "some servers have", "all servers have not"])
async def test_until_cannot_borrow_all_from_a_later_sentence(wrong):
    text = f"A transaction is not considered committed until {wrong} committed the transaction. All servers must log."
    result = await show("事务须所有服务器都提交后才视为已提交 [D1.1]", text)
    assert "所有服务器" not in result.answer


async def test_only_after_and_not_until_represent_same_condition():
    source = "A transaction is not considered committed until all servers have committed the transaction."
    result = await show("事务须所有服务器都提交后才视为已提交 [D1.1]", source)
    assert "所有服务器" in result.answer and "提交" in result.answer


async def test_one_header_and_local_measurement_can_fill_missing_comparison_axis():
    source = (
        "process_cap ¶\n\nDefault: No limit.\nType: int (megabytes)\n\n"
        "Maximum amount of resident memory, in megabytes (1048576 bytes), "
        "that may be consumed by a worker before it will be replaced by a new worker."
    )
    result = await show(
        "process_cap 默认无上限 [D1.1]",
        source,
        question="process_cap 根据什么轮换进程，默认有上限吗？",
    )
    assert "常驻内存" in result.answer and "兆字节" in result.answer and "1048576" in result.answer
    assert any(
        "Maximum" in q["quote"] and "process_cap" in q["quote"]
        for q in result.citations[0]["supporting_quotes"]
    )


async def test_no_measurement_for_unrelated_subject():
    result = await show(
        "process_cap 默认无上限 [D1.1]",
        "process_cap ¶\n\nDefault: No limit.",
        "memory_cap ¶\n\nMaximum amount of resident memory, in kilobytes (1024 bytes), "
        "that may be consumed by a worker before it will be replaced by a new worker.",
        question="process_cap 根据什么轮换进程，默认有上限吗？",
    )
    assert "常驻内存" not in result.answer


async def test_command_record_must_include_the_description():
    intro = (
        "List entries ¶\n\nYou can get a list of queues that a worker consumes from by using "
        "the show_targets control command:\n\n"
    )
    example = "$ app show_targets\n\nThis command also supports the --region argument."
    result = await show("show_targets 列出消费队列，支持 --region [D1.2]", intro + example)
    assert result.citations[0]["supporting_quotes"][0]["quote"] == intro + example


async def test_advice_cannot_presuppose_an_archive():
    result = await show("核对该失败归档的创建时刻 [CHECK]", "Manual only.")
    assert "该失败归档" not in result.answer


async def test_comparison_coverage_is_independent_of_automatic_creation():
    result = await show(
        "命名队列会自动创建 [D1.1]",
        "Named queues are created automatically.",
        question="自定义队列名怎样核对生产者和消费端是否一致？",
    )
    assert "绑定" in result.answer and "交换机" in result.answer


async def test_missing_client_side_of_comparison():
    result = await show(
        "服务端监听指定端口 [D1.1]",
        "Server listens on the specified port.",
        question="远程连接时如何比对监听端口和部署配置？",
    )
    assert "客户端" in result.answer and "端口" in result.answer


async def test_attribution_needs_observations_and_a_change_history():
    result = await show(
        "无法判断变慢的具体原因 [LIMIT]",
        "No data.",
        question="用户说响应慢，能否归因于管理员的操作？",
    )
    assert "样本" in result.answer and "操作记录" in result.answer


async def test_fallback_assignment_must_bind_each_named_field():
    result = await show(
        "请求的 color 与 label_key 未设置时取 default_color [D1.1]",
        "If you don't set the color, it will be taken from the default_color setting. "
        "Use label_key to identify the request.",
    )
    assert "未设置时取" not in result.answer


@pytest.mark.parametrize(
    "default,actual", [("Enabled", "开启"), ("Disabled", "禁用"), ("False", "关闭")]
)
async def test_boolean_defaults_and_flipped_polarity(default, actual):
    source = f"import_jobs ¶\n\nDefault: {default}."
    result = await show(f"import_jobs 默认{actual} [D1.1]", source)
    assert actual in result.answer
    wrong = "关闭" if actual == "开启" else "开启"
    assert wrong not in (await show(f"import_jobs 默认{wrong} [D1.1]", source)).answer


@pytest.mark.parametrize(
    "source",
    [
        "Default: 8\nseconds.",
        "Example:\nDefault: 8.",
        "Default: 8.\nOnly for older versions.",
        "Default: 8.\n\nDefault: 8 if enabled, otherwise 7.",
    ],
)
async def test_partial_sections_are_not_standalone_defaults(source):
    result = await show(
        "手册列出了选项 [D1.1]",
        "List of options.",
        "batch_limit ¶\n\n" + source,
        question="batch_limit 的默认值？",
    )
    assert "8" not in result.answer


async def test_defaults_for_different_properties_cannot_be_swapped():
    source = "If you don't set the color or layout, these will be taken from the base_color and base_layout settings."
    assert "base_color" in (await show("color 未设置时取 base_color [D1.1]", source)).answer
    assert "base_color" not in (await show("layout 未设置时取 base_color [D1.1]", source)).answer


async def test_units_cannot_be_transferred_from_another_sentence():
    source = (
        "memory_cap ¶\n\nMaximum amount of resident memory, in megabytes (1000000 bytes), "
        "that may be consumed by a process before it is replaced. Logs use kilobytes (1024 bytes)."
    )
    result = await show("memory_cap 的常驻内存上限按千字节（1024 字节）计算 [D1.1]", source)
    assert "千字节" not in result.answer


async def test_wait_guarantee_must_be_separately_supported():
    source = (
        "A transaction is not considered committed until all nodes have committed the transaction."
    )
    result = await show("事务须全部节点都提交后才视为已提交，切换不丢数据 [D1.1]", source)
    assert "不丢数据" not in result.answer


async def test_wrong_command_does_not_gain_an_output_definition_from_example_alone():
    intro = (
        "List entries ¶\n\nYou can get a list of queues that a worker consumes from by using "
        "the other_targets control command:\n\n"
    )
    example = "$ app show_targets\n\nThis command also supports the --region argument."
    result = await show("show_targets 列出消费队列，支持 --region [D1.2]", intro + example)
    assert "列出消费队列" not in result.answer


async def test_no_new_definition_when_draft_interrupted_or_version_changed():
    import json

    from techresearch.support.grounded_answer import (
        DEFINITION_FORMAT,
        SEMANTIC_FORMAT,
        GroundedAnswer,
    )
    from techresearch.support.passages import numbered_entry

    quote = "batch_limit ¶\n\nDefault: 27."
    item = dict(
        id="D1",
        kind="document",
        observation_id="obs",
        citation=dict(quote=quote, start=0, end=len(quote), source_version_id="v", chunk_id="c"),
    )

    async def run(version, complete=True, delivered_version="v"):
        delivered = numbered_entry(item, titles={}, grouped=True)
        delivered["citation"]["source_version_id"] = delivered_version
        prompt = json.dumps({"question": "batch_limit 的默认值？", "evidence_catalog": [delivered]})
        renderer = GroundedAnswer.from_format(prompt, [item], version)

        async def chunks():
            yield "手册列出选项 [D1.1]\n"
            if complete:
                yield "END"

        return "".join([chunk async for chunk in renderer.stream(chunks())])

    assert "27" in await run(SEMANTIC_FORMAT)
    assert "27" not in await run(SEMANTIC_FORMAT, complete=False)
    assert "27" not in await run(SEMANTIC_FORMAT, delivered_version="v2")
    assert "27" not in await run(DEFINITION_FORMAT)


@pytest.mark.parametrize(
    "assertion,retain",
    [
        ("codec_a 支持 mode_alpha", True),
        ("codec_a 不支持 mode_beta", True),
        ("codec_a 不支持 mode_alpha", False),
        ("codec_a 支持 mode_beta", False),
        ("codec_b 支持 mode_alpha", False),
        ("codec_a 支持 mode_gamma", False),
    ],
)
async def test_named_relations_keep_both_arguments_and_polarity(assertion, retain):
    source = (
        "codec_a supports mode_alpha. codec_a does not support mode_beta. "
        "codec_b supports mode_beta. codec_b may support mode_gamma."
    )
    result = await show(assertion + " [D1.1]", source)
    assert (assertion in result.answer) is retain


@pytest.mark.parametrize("value,retain", [("7 秒", True), ("7 毫秒", False), ("3 秒", False)])
async def test_numeric_unit_belongs_to_its_own_subject(value, retain):
    source = "job_timeout defaults to 7 seconds. io_timeout defaults to 7 milliseconds. Another operation took 3 seconds."
    statement = "job_timeout 默认为 " + value
    result = await show(statement + " [D1.1]", source)
    assert (statement in result.answer) is retain


async def test_untasked_extras_do_not_escape_from_a_different_section():
    result = await show(
        "手册列出选项 [D1.1]",
        "Options.",
        "stream_cap ¶\n\nDefault: 137.\n\nsecret_token ¶\n\nDefault: 7.",
        question="secret_token 默认值？",
    )
    assert "137" not in result.answer and "7" not in result.answer


async def test_an_existing_default_is_not_supplemented_twice():
    result = await show(
        "job_limit 默认值为 17 [D1.1]",
        "job_limit ¶\n\nDefault: 17.",
        question="job_limit 的默认值？",
    )
    assert result.answer.count("17") == 1


@pytest.mark.parametrize("word,retain", [("Expire after", True), ("Do not expire after", False)])
async def test_duration_in_section_is_bound_to_header(word, retain):
    result = await show("cache_ttl 默认4天 [D1.1]", f"cache_ttl ¶\n\nDefault: {word} 4 days.")
    assert ("默认4天" in result.answer) is retain
