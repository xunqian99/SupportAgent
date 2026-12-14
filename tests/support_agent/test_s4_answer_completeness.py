"""Coverage of related technical facts under the same citation and message budget."""

import pytest
from langgraph.checkpoint.memory import InMemorySaver

from techresearch.support.graph import build_support_graph

from .test_s4_grounded_answer import CLAIM, QUESTION, deltas, make

HEADING = "📡 task_timeout controls how long the consumer may wait for a reply.\n\n"
VALUE = "The default is 5 seconds. The value can be configured separately for each consumer."
SEPARATE = "retry_interval controls the frequency of requests. Its default is 5 seconds."


def split_claim(statement=CLAIM, labels="[D1.1][D1.2]", *, text=HEADING + VALUE):
    agent, events = make([statement + " " + labels, "END"])
    hit = agent.retrieval.hits["manual"][0]
    hit["text"] = text
    hit["citation"].update(quote=text, end=51 + len(text))
    return agent, events


@pytest.mark.parametrize("labels", ["[D1.1][D1.2]", "[D1.1] [D1.2]", "[D1.1][D1.2]。"])
async def test_technical_heading_and_next_definition_form_a_single_exact_span(labels):
    agent, events = split_claim(labels=labels)
    result = await agent.run(QUESTION)
    assert result.status == "completed" and result.answer == CLAIM + " [D1]。"
    assert result.answer == deltas(events)
    text = HEADING + VALUE
    assert result.citations[0]["supporting_quotes"] == [
        {"quote": text, "start": 51, "end": 51 + len(text)}
    ]


@pytest.mark.parametrize("labels", ["[D1.2][D1.1]", "[D1.1][D1.3]", "[D1.1][D2.2]", "[D1.1]"])
async def test_never_infer_an_adjacent_source_or_bridge_a_gap(labels):
    agent, _ = split_claim(labels=labels)
    result = await agent.run(QUESTION)
    assert result.status == "partial" and CLAIM not in result.answer and not result.citations


@pytest.mark.parametrize(
    "statement",
    ["task_timeout 默认是 5 小时", "task_timeout 默认为 50 秒", "other_key 默认为 5 秒"],
)
async def test_both_parts_still_require_exact_parameters_units_and_values(statement):
    agent, _ = split_claim(statement)
    result = await agent.run(QUESTION)
    assert statement not in result.answer and not result.citations and result.gaps


async def test_adjacent_options_do_not_inherit_one_anothers_defaults():
    agent, _ = split_claim(text=HEADING + SEPARATE)
    result = await agent.run(QUESTION)
    assert CLAIM not in result.answer and not result.citations


async def test_recovered_v41_must_not_reinterpret_source_pairs():
    old, _ = split_claim()
    saver = InMemorySaver()
    conf = {"configurable": {"thread_id": "coverage-v41-test"}}
    graph = build_support_graph(old, checkpointer=saver)
    await graph.ainvoke({"question": QUESTION}, conf, interrupt_before=["compose_stream"])
    await graph.aupdate_state(conf, {"grounded_format": "support-grounded-v4.1"})
    recovered = await build_support_graph(old, checkpointer=saver).ainvoke(None, conf)
    assert CLAIM not in recovered["composed"]["content"]
    fresh, events = split_claim()
    new = await fresh.run(QUESTION)
    assert CLAIM in new.answer
    assert any(
        v.get("compose_format") == "support-grounded-v5" for k, v in events if k == "context.built"
    )


@pytest.mark.parametrize("diagnostic", [False, True])
async def test_new_coverage_instructions_are_delivered_without_hidden_reference_answers(diagnostic):
    engine, _ = make(["O1" if diagnostic else CLAIM + " [D1.1]", "END"], tool=diagnostic)
    engine.query_planning = True
    decisions, final = [], []
    generate = engine.provider.generate
    stream = engine.provider.stream_text

    async def record(system, prompt, schema):
        decisions.append(system)
        return await generate(system, prompt, schema)

    async def compose(system, prompt):
        final.append(system)
        async for piece in stream(system, prompt):
            yield piece

    engine.provider.generate = record
    engine.provider.stream_text = compose
    await engine.run(
        "如何核对 worker 的消费者和进程？" if diagnostic else QUESTION,
        confirmed_context={"environment_id": "imaging"} if diagnostic else {},
    )
    assert ("同一任务" if diagnostic else "互补") in decisions[0]
    assert "不得返回数组" in decisions[0]
    if diagnostic:
        assert "get_worker_status" in decisions[0]
        assert "get_queue_status" not in decisions[0]
        assert "get_worker_status" not in decisions[-1]
    assert ("用户原始记录" if diagnostic else "相邻两段") in final[0]
    assert "逐项" in final[0]
    assert "required_points" not in final[0] and "reference_sources" not in decisions[0]


async def test_long_manual_keeps_definitions_near_their_heading_and_exact_offsets():
    text = HEADING + VALUE + "\n\n" + "More about this configuration.\n\n" * 25
    agent, _ = split_claim(labels="[D1.1]", text=text)
    result = await agent.run(QUESTION)
    assert result.status == "completed" and CLAIM in result.answer
    parts = agent.provider.composed[0]["evidence_catalog"][0]["citation"]["passages"]
    assert "".join(parts.values()) == text
    assert parts["D1.1"].startswith(HEADING + VALUE)
    assert all(len(value) <= 600 for value in parts.values())
    (witness,) = result.citations[0]["supporting_quotes"]
    assert witness == {"quote": parts["D1.1"], "start": 51, "end": 51 + len(parts["D1.1"])}


async def test_two_long_sections_cannot_widen_the_selected_text_beyond_the_limit():
    a = "task_timeout is used for this connection. " + "Notes. " * 60 + "\n\n"
    b = "The default is 5 seconds. " + "Other notes. " * 32
    agent, _ = split_claim(text=a + b)
    result = await agent.run(QUESTION)
    assert CLAIM not in result.answer and result.gaps


async def test_long_manual_replay_retains_original_numbered_breaks():
    text = HEADING + VALUE + "\n\n" + "Additional details. " * 40
    agent, _ = split_claim(labels="[D1.1]", text=text)
    graph = build_support_graph(agent, checkpointer=InMemorySaver())
    conf = {"configurable": {"thread_id": "old-document-profile"}}
    await graph.ainvoke({"question": QUESTION}, conf, interrupt_before=["compose_stream"])
    await graph.aupdate_state(conf, {"grounded_format": "support-grounded-v4.1"})
    result = await graph.ainvoke(None, conf)
    assert CLAIM not in result["composed"]["content"]
    parts = agent.provider.composed[0]["evidence_catalog"][0]["citation"]["passages"]
    assert parts["D1.1"] == HEADING and max(map(len, parts.values())) <= 300


@pytest.mark.parametrize("suffix", ["¶", "#"])
async def test_setting_heading_can_bind_its_own_definition_with_separate_proof(suffix):
    header = f"task_timeout {suffix}"
    text = header + "\n\n" + ("Important considerations for this parameter. " * 12)
    text += "\n\n" + VALUE
    agent, _ = split_claim(labels="[D1.2]", text=text)
    result = await agent.run(QUESTION)
    assert result.status == "completed" and CLAIM in result.answer
    spans = result.citations[0]["supporting_quotes"]
    assert [s["quote"].strip() for s in spans] == [header, VALUE]
    for s in spans:
        assert text[s["start"] - 51 : s["end"] - 51] == s["quote"]


@pytest.mark.parametrize(
    "heading, extra",
    [
        ("task_timeout ¶", "other_setting ¶\n\n"),
        ("task_timeout ¶", "Producer settings ¶\n\n"),
        ("task_timeout example", ""),
        ("other_setting ¶", ""),
        ("task_timeout ¶", "retry_delay = 5\n\n"),
    ],
)
async def test_heading_cannot_cover_another_setting_or_section(heading, extra):
    text = heading + "\n\n" + "Important considerations for this parameter. " * 12
    text += "\n\n" + extra + VALUE
    agent, _ = split_claim(labels="[D1.2]", text=text)
    result = await agent.run(QUESTION)
    assert CLAIM not in result.answer and not result.citations


async def test_bare_scheme_reference_is_distinguished_from_a_connection_target():
    text = "The redis:// and rediss:// schemes accept a database index in the URL path."
    statement = "redis:// 与 rediss:// 可用路径提供数据库编号"
    agent, _ = split_claim(statement, "[D1.1]", text=text)
    good = await agent.run(QUESTION)
    assert "数据库编号" in good.answer and "://" not in good.answer
    assert good.citations[0]["supporting_quotes"][0]["quote"] == text
    for unsafe in ("redis://host", "rediss://alice@host", "unknown://", "https://"):
        bad, _ = split_claim(unsafe + " 的数据库编号", "[D1.1]", text=text)
        result = await bad.run(QUESTION)
        assert "数据库编号" not in result.answer and not result.citations


async def test_scheme_name_needs_an_explicit_reference_in_the_selected_passage():
    statement = "rediss:// 可用路径提供数据库编号"
    agent, _ = split_claim(statement, "[D1.1]", text="The database is encoded in the path.")
    result = await agent.run(QUESTION)
    assert "数据库编号" not in result.answer and not result.citations


@pytest.mark.parametrize(
    "line",
    [
        "核对生产端的路由与默认队列设置 [CHECK]",
        "无法仅凭一次落入默认队列判定出现投递错误 [LIMIT]",
        "无法确定未写主机和端口时的默认取值 [LIMIT]",
        "无法判断本次故障由谁上线引起 [LIMIT]",
        "无法确认当前故障原因 [LIMIT]",
    ],
)
async def test_uncertain_defaults_and_responsibility_are_not_positive_claims(line):
    agent, _ = make([CLAIM + " [D1.1]", line, "END"])
    result = await agent.run(QUESTION)
    assert line.split(" [")[0] in result.answer


@pytest.mark.parametrize(
    "line",
    [
        "核对默认队列为一号 [CHECK]",
        "无法判断默认值为 5 秒时的情况 [LIMIT]",
        "核对默认端口是 5 [CHECK]",
        "无法判断本次故障由网络导致 [LIMIT]",
        "无法判断当前故障根因是消息代理 [LIMIT]",
        "核对队列探针超时与工作进程探针不可用的具体原因 [CHECK]",
    ],
)
async def test_question_format_cannot_smuggle_a_new_default_or_unseen_failure(line):
    agent, _ = make([CLAIM + " [D1.1]", line, "END"])
    result = await agent.run(QUESTION)
    assert result.answer == CLAIM + " [D1]。" and result.gaps


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("核对请向维护者补充执行记录", "建议向维护者补充执行记录"),
        ("核对先确认目标再比较时点", "建议先确认目标再比较时点"),
        ("核对按同一编号比较记录", "建议按同一编号比较记录"),
        ("核对实际生效配置", "建议核对实际生效配置"),
    ],
)
async def test_no_duplicate_advice_introductions(line, expected):
    agent, _ = make([CLAIM + " [D1.1]", line + " [CHECK]", "END"])
    result = await agent.run(QUESTION)
    assert result.answer.endswith(expected + "。")
