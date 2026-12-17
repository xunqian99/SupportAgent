"""Offline, cross-domain publication checks on the actual delivered passage format."""

import json
from uuid import uuid4

import pytest
from langgraph.checkpoint.memory import InMemorySaver

from techresearch.support import grounded_answer
from techresearch.support.graph import build_support_graph
from techresearch.support.passages import numbered_entry

from .test_s4_rag_v2 import plan
from .test_s4_semantic_rag import make


async def publish(line, *texts, versions=None, damage=None, version=None, end=True):
    entries = []
    for i, text in enumerate(texts):
        offset = 10 + i * 250
        entries.append({
            "id": f"D{i+1}", "kind": "document", "observation_id": "obs",
            "citation": {
                "source_version_id": versions[i] if versions else "manual", "chunk_id": f"c{i}",
                "quote": text, "start": offset, "end": offset + len(text), "position_verified": True,
            },
        })
    delivered = [numbered_entry(e, {}) for e in entries]
    if damage:
        damage(delivered)
    prompt = json.dumps({"question": "手册如何说明？", "evidence_catalog": delivered, "observations": []})
    renderer = grounded_answer.GroundedAnswer.from_format(
        prompt, entries, version or grounded_answer.RAG_FORMATS[-1],
    )

    async def stream():
        for i in range(0, len(line), 3):
            yield line[i:i+3]
        if end:
            yield "\nEND"

    text = "".join([chunk async for chunk in renderer.stream(stream())])
    quotes = renderer.quotes_for(text)
    for key, spans in quotes.items():
        c = entries[int(key[1:])-1]["citation"]
        for span in spans:
            assert span["quote"] == c["quote"][span["start"] - c["start"]:span["end"] - c["start"]]
    return text, quotes


@pytest.mark.parametrize("statement,source", [
    ("井号 # 代表注释", "Insert # before a comment."),
    ("CSV 文件按列写入", "The csv file is written column by column."),
    ("批次以 SYNC 信号结束", "The sync signal ends a batch."),
    ("用 roll_back 撤销本次导入", "Use session.roll_back(batch) to undo an import."),
    ("调用 take_sample() 记录读数", "Run sensor.take_sample() to read the current value."),
    ("可用 -v 显示详情", "For example: tool -v"),
    ("必须使用 -v 记录详情", "You must use -v to record details."),
])
async def test_form_variations_do_not_lose_the_original_coordinates(statement, source):
    text, quotes = await publish(f"{statement} [D1.1]", source)
    assert statement in text
    assert quotes["D1"][0]["quote"] == source


@pytest.mark.parametrize("statement,source", [
    ("# 伪标题", "The # denotes comments."),
    ("表格 ### 代表注释", "The ### denotes comments."),
    ("井号 # 代表注释", "Use a comma before a comment."),
    ("CSV 文件按列写入", "The csvx file is written column by column."),
    ("设为 \x60FAST\x60", "Set the mode to fast."),
    ("命令使用 --LEVEL", "Use --level to choose a mode."),
    ("使用 roll_back 恢复", "See session.roll_backwards()."),
    ("使用 app.roll_back 恢复", "Use session.roll_back()."),
    ("使用 roll_back 恢复", "Read settings.roll_back for more information."),
    ("运行时仍需用 -v 启动", "For example: tool -v"),
    ("执行时需要使用 --dry-run", "A sample call is run --dry-run."),
    ("必须使用 --no-wait", "You must not use --no-wait."),
    ("缓存最长 5 秒", "The cache is kept for 5 days."),
    ("读取密码 password:abc", "This line does not contain any credentials."),
])
async def test_invalid_variants_and_unsupported_obligations_stay_out_of_stream(statement, source):
    text, quotes = await publish(f"{statement} [D1.1]", source)
    assert statement not in text and not quotes


async def test_two_partial_definitions_of_the_same_interface_can_be_combined():
    text, quotes = await publish(
        "sync_event 由 on_change 接收，并通过 batch_read 提取 [D1.1][D2.1]",
        "Register on_change to receive sync_event notifications.",
        "Use batch_read to read sync_event data.",
    )
    assert "batch_read" in text and list(quotes) == ["D1", "D2"]


async def test_dependent_paragraph_can_supplement_a_primary_passage_in_the_same_excerpt():
    source = ("Register on_change for sync_event notifications in the local session.\n\n"
              "Use meter.fetch_all() to get sync_event data.")
    text, quotes = await publish("sync_event 可通过 on_change 监听和 fetch_all 读取 [D1.1][D1.2]", source)
    assert "fetch_all" in text
    assert len(quotes["D1"]) == 2 and text.count("[D1]") == 1


async def test_unnecessary_second_label_does_not_cancel_a_valid_first_reference():
    text, quotes = await publish("batch_limit 默认为 7 [D1.1][D2.1]", "The default batch_limit is 7.", "Other topics.")
    assert "batch_limit" in text and "[D2]" not in text and list(quotes) == ["D1"]


@pytest.mark.parametrize("statement,first,second,versions", [
    ("scan_rate 是 12 秒", "Set scan_rate here.", "The retry delay is 12 seconds.", None),
    ("scan_rate 是 12 秒", "Set scan_rate here.", "The scan_rate is 12 seconds.", None),
    ("scan_rate 默认是 12 秒", "The scan_rate is 12 seconds.", "The default concerns a different mode.", None),
    ("on_start 调用 take_sample", "Use on_start with meter_id.", "Call take_sample using sample_id.", None),
    ("meter_id 使用 on_start 和 take_sample", "Use on_start with meter_id.", "Call take_sample using meter_id.",
     ("old", "current")),
    ("cache_key 的超时时间为 6 秒", "cache_key expires after 6 minutes.", "task_key expires after 6 seconds.", None),
])
async def test_unrelated_values_or_sources_cannot_be_joined(statement, first, second, versions):
    text, quotes = await publish(f"{statement} [D1.1][D2.1]", first, second, versions=versions)
    assert statement not in text and not quotes


@pytest.mark.parametrize("tag", ["D2.4", "D9.1", "D2.1"])
async def test_invalid_extra_reference_blocks_the_line_even_when_first_is_enough(tag):
    def change(sent):
        sent[1]["citation"]["passages"]["D2.1"] = "replacement"

    text, quotes = await publish(f"hold_time 是 30 秒 [D1.1][{tag}]", "hold_time is 30 seconds.", "More.", damage=change)
    assert "hold_time" not in text and not quotes


async def test_one_planning_request_can_ask_for_the_specific_fields_needed_to_reconcile(session_factory, users):
    request = plan("脱敏包裹编号", "每次签收时间", "password:bad", intent="missing", missing=["签收记录"])
    agent, provider, events = make(session_factory, users[0], request)
    result = await agent.run("上周一下午有多少包裹被重复签收？")
    assert all(t in result.question for t in ("签收记录", "脱敏包裹编号", "每次签收时间"))
    assert "password" not in str(events) + result.question
    assert result.status == "awaiting_input" and result.tool_calls == 0
    assert len(provider.plans) == 1 and not provider.streams and not provider.embed_calls


async def test_resumed_v2_keeps_its_original_planning_and_rendering_contract(session_factory, users):
    agent, provider, _ = make(session_factory, users[0], plan("包裹编号", intent="missing", missing=["签收记录"]),
                              support_rag_pipeline="semantic_v2")
    saver = InMemorySaver()
    config = {"configurable": {"thread_id": uuid4().hex}}
    initial = await build_support_graph(agent, checkpointer=saver).ainvoke(
        {"question": "上周一有多少包裹重复签收？"}, config, interrupt_before=["decide"],
    )
    assert initial["grounded_format"] == "support-rag-v2"
    provider.config.support_rag_pipeline = "semantic"
    result = await build_support_graph(agent, checkpointer=saver).ainvoke(None, config)
    assert "包裹编号" not in result["result"]["question"]
    text, quotes = await publish("CSV 文件按列写入 [D1.1]", "A csv file is written by column.",
                                 version=initial["grounded_format"])
    assert not quotes and "CSV" not in text


async def test_overflow_cannot_displace_a_high_ranked_conclusion_with_secondary_details():
    lines = [f"补充说明第{n}项 [D2.1]" for n in range(1, 9)]
    lines.append("首要依据的结论 [D1.1]")
    text, quotes = await publish("\n".join(lines), "首要依据的结论。", "补充说明第1项到第8项。1 2 3 4 5 6 7 8。")
    assert "首要依据的结论" in text and len(text.split("\n\n")) == 8
    assert set(quotes) == {"D1", "D2"}


@pytest.mark.parametrize("claim,body", [
    ("开关 \x60level\x60 对应值为 15", "level is set to 150."),
    ("开关 \x60LEVEL\x60 对应值为 15", "level is set to 15."),
    ("等待 60 秒", "Wait 60 minutes. Time left was 6 seconds."),
    ("等待 8 秒", "Wait -8 seconds."),
    ("延迟是 5 秒", "delay_time is 5 milliseconds."),
    ("调用 send_item() 提交任务", "A field named send_item records the date."),
    ("使用 transmit() 提交任务", "Use transmitters to forward readings."),
    ("此操作必须使用 -f", "The export must finish. Option -f can be used for an example."),
    ("重试需使用 --force", "Usage example only: tool --force"),
    ("模式是 \"WAITING\"", "The waiting list is empty."),
])
async def test_literals_numbers_and_obligations_cannot_be_invented(claim, body):
    text, quotes = await publish(f"{claim} [D1.1]", body)
    assert claim not in text and not quotes


async def test_complementary_sources_cannot_merge_disconnected_numeric_assertions():
    text, quotes = await publish("当 sensor_id 是 3 时 open_channel 等待 9 秒 [D1.1][D2.1]",
                                 "With sensor_id 3 call open_channel.", "With sensor_id 6 wait 9 seconds.")
    assert "open_channel" not in text and not quotes


async def test_standalone_method_label_and_definition_retain_independent_offsets():
    body = "A description of the previous method entry.\n\nhas_more_items()\n\nReturn True when there is another item."
    text, quotes = await publish("has_more_items() 在仍有项目时返回 True [D1.2]", body)
    assert "has_more_items()" in text
    assert [p["quote"] for p in quotes["D1"]] == ["has_more_items()", "Return True when there is another item."]


@pytest.mark.parametrize("prefix", ["Example: has_more_items()", "has_more_items()\n\nnew_subject()", "has_more_items(42)"])
async def test_method_hint_must_be_an_immediately_preceding_signature(prefix):
    source = "Description " * 4 + "\n\n" + prefix + "\n\nReturn True when there is another item."
    text, quotes = await publish("has_more_items() 在仍有项目时返回 True [D1.2]", source)
    assert "has_more_items()" not in text and not quotes


async def test_non_sensitive_missing_fields_are_the_only_ones_in_the_public_followup(session_factory, users):
    request = plan("脱敏资产编号", "身份证号", "银行卡号", "手机号", intent="missing", missing=["交接记录"])
    agent, _, events = make(session_factory, users[0], request)
    result = await agent.run("哪些资产被重复交接了？")
    assert "脱敏资产编号" in result.question
    assert all(name not in str(events) + result.question for name in ["身份证号", "银行卡号", "手机号"])


async def test_safe_symbol_variants_survive_planning_without_becoming_clarification_markup(session_factory, users):
    from .test_s2_keyword_fallback import QUERY_VECTOR, seed
    from .test_s4_semantic_rag import PROFILE

    requirements = ["* 的含义", "# 的含义", "生效范围", "[D99]"]
    seed(session_factory, users[0], [("The menu syntax includes * and #.", QUERY_VECTOR)], profile=PROFILE)
    agent, provider, _ = make(session_factory, users[0], plan(*requirements))
    await agent.run("菜单有哪几种符号？")
    assert provider.streams[0][1]["limits"]["evidence_requirements"] == requirements[:3]
    agent, _, _ = make(session_factory, users[0], plan(intent="clarify", missing=requirements))
    result = await agent.run("菜单如何设置？")
    assert all(t not in result.question for t in ("*", "#", "D99"))


async def test_missing_terminator_does_not_lose_the_last_complete_citation():
    line = "\n".join(f"读取第{n}项 [D1.1]" for n in range(1, 9))
    text, quotes = await publish(line, "Read items 1 2 3 4 5 6 7 8.", end=False)
    assert "读取第8项" in text and len(text.split("\n\n")) == 8 and set(quotes) == {"D1"}


async def test_untrusted_heading_cannot_lend_a_requirement_or_default():
    source = ("Default ¶\n\n" + "Reference material introduces the settings used by the system." + "\n\n"
              "The interval in this example is 10 seconds.")
    text, quotes = await publish("默认间隔为 10 秒 [D1.2]", source)
    assert "默认间隔" not in text and not quotes


async def test_provider_prompt_limits_scope_and_missing_labels_dont_request_known_time_again(session_factory, users):
    engine, provider, _ = make(session_factory, users[0], plan(intent="missing"))
    response = await engine.run("昨天上午实际卖了几台？")
    assert "时间范围" not in response.question
    assert "关联标识" in provider.plans[0][0]
    assert not provider.streams and not provider.embed_calls
