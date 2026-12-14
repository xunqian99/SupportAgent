"""End-to-end evidence selection and bounded context regressions."""

import json
from copy import deepcopy

import pytest

from techresearch.support.context_budget import ContextBuilder
from techresearch.support.grounded_answer import GroundedAnswer

from .test_s4_evidence_coverage import CONTEXT, Counter
from .test_s4_grounded_answer import CLAIM, QUESTION, QUOTE, deltas, make

TASK = "aaaabbbb-1111-2222-3333-123456789012"
OTHER = "ffffeeee-1111-2222-3333-123456789012"
STAMP = "2026-12-02T00:03:01Z"


async def test_numbered_claim_uses_the_actual_prompt_and_preserves_complete_citation():
    engine, events = make([["D1", 1, CLAIM], "END"])
    result = await engine.run(QUESTION)
    assert result.status == "completed" and result.answer == CLAIM + " [D1]。"
    assert deltas(events) == result.answer
    (packet,) = engine.provider.composed
    sent = packet["evidence_catalog"][0]["citation"]
    assert sent["passages"] == {"D1.1": QUOTE} and "quote" not in sent
    (citation,) = result.citations
    assert citation["quote"] == QUOTE
    assert citation["supporting_quotes"] == [{"quote": QUOTE, "start": 51, "end": 51 + len(QUOTE)}]
    (meta,) = [v for k, v in events if k == "context.built" and v.get("phase") == "compose"]
    assert meta["compose_format"] == "support-grounded-v4.1"


async def test_adjacent_paragraphs_keep_the_exact_code_unicode_and_breaks():
    lead = "📗 " + "使用说明，" * 27 + "。\r\n\r\n"
    a = "Setting task_timeout for a job controls the duration of the local check.\n\n"
    b = "The default is 5 seconds. It can be overridden for particular jobs."
    text = lead + a + b
    engine, _ = make([["D1", 2, 3, CLAIM], "END"])
    hit = engine.retrieval.hits["manual"][0]
    hit["text"] = text
    hit["citation"].update(quote=text, end=51 + len(text))
    result = await engine.run(QUESTION)
    assert result.status == "completed" and CLAIM in result.answer
    assert result.citations[0]["supporting_quotes"] == [
        {
            "start": 51 + len(lead),
            "end": 51 + len(text),
            "quote": a + b,
        }
    ]


@pytest.mark.parametrize(
    "bounds", [[True], [1.0], [0], [-1], [2], [1, 2], [1, None], [1, 0], ["1"], [1, "2"]]
)
async def test_invalid_numbers_do_not_override_the_next_good_claim(bounds):
    agent, events = make([["D1", *bounds, "坏编号"], ["D1", 1, CLAIM], "END"])
    result = await agent.run(QUESTION)
    assert result.status == "partial" and result.gaps
    assert deltas(events) == CLAIM + " [D1]。"


def row(tool="get_worker_status", **overrides):
    return {
        "kind": "tool",
        "environment_id": "imaging",
        "observed_at": STAMP,
        "tool_name": tool,
        "arguments": {"environment_id": "imaging"},
        "result": {
            "status": "ok",
            "ping_responded": False,
            "queues_responded": False,
            "response_state": "no_response",
            "queue_subscribed": None,
            "reachable": False,
        },
        **overrides,
    }


def packet(rows, body=None):
    observations, catalog = [], []
    for i, item in enumerate(rows, 1):
        sample = {**item, "observation_id": f"observation-{i}"}
        observations.append(sample)
        catalog.append(
            {k: v for k, v in sample.items() if k not in ("result", "arguments")}
            | {"kind": "runtime", "id": f"O{i}"}
        )
    data = {
        "question": "怎样核对原任务是否处理？",
        "confirmed_context": CONTEXT,
        "observations": observations,
        "evidence_catalog": catalog,
    }
    if body:
        data["provided_evidence"] = {
            "recorded_http_response": {"http_status": 202, "body": body},
            "recorded_prior_recovery_http": {"id": OTHER},
        }
    return data


async def render(data, records):
    async def source():
        yield "\n".join([*records, "END"])

    renderer = GroundedAnswer(json.dumps(data), data["evidence_catalog"])
    return "".join([chunk async for chunk in renderer.stream(source())])


async def test_identical_readings_collapse_but_later_measurements_remain():
    data = packet([row(), row(), row(observed_at="2026-12-02T00:03:02Z")])
    text = await render(data, ["O1", "O2", "O3"])
    assert text.count("未收到") == 2 and "[O1]" in text and "[O2]" not in text and "[O3]" in text
    assert text.count(STAMP) == 1


async def test_historical_response_retains_explicit_nulls_never_infers_missing_fields():
    body = {"id": TASK, "status": "accepted", "result": None, "finished_at": None}
    text = await render(packet([], body), ["USER"])
    assert "result=null" in text and "finished_at=null" in text
    assert "started_at" not in text and "失败" not in text
    body.update(result={"private": "payload"}, finished_at="yesterday")
    text = await render(packet([], body), ["USER"])
    assert all(word not in text for word in ("private", "result=", "finished_at", "yesterday"))


def log_row():
    logs = [
        {
            "service": "worker",
            "task_id": OTHER,
            "event": "result.write_committed",
            "observed_at": STAMP,
            "details": str(index) * 1700,
        }
        for index in range(8)
    ]
    logs.append(
        {
            "service": "worker",
            "task_id": TASK,
            "event": "downstream.request_timeout",
            "observed_at": STAMP,
            "duration_ms": 990,
            "details": "t" * 1700,
        }
    )
    return row(
        "get_recent_logs",
        arguments={
            **CONTEXT["time_range"],
            "environment_id": "imaging",
            "service_id": "worker",
        },
        result={"status": "ok", "logs": logs},
    )


async def test_recovery_attachment_must_not_crowd_out_original_task_in_bounded_log_context():
    data = packet([log_row()], {"id": TASK, "status": "accepted"})
    before = deepcopy(data)
    built = ContextBuilder(Counter()).build_compose(
        system="Answer.",
        messages=[],
        allowed_tools=[],
        step=2,
        limits={},
        context_revision=1,
        **data,
    )
    assert data == before
    prompt = json.loads(built.prompt)
    (sample,) = prompt["observations"]
    assert sample["omitted_log_count"] > 0
    assert any(entry["index"] == 8 for entry in sample["log_entries"])
    assert prompt["evidence_policy"]["task_log_association"]["matched_task_ids"] == [TASK]
    text = await render(prompt, ["USER", "O1"])
    assert "downstream.request_timeout" in text and "990 ms" in text
    assert OTHER not in text and "result.write_committed" not in text


async def test_same_task_visible_log_gets_priority_when_model_only_chose_control_probe():
    data = packet([row(), log_row()], {"id": TASK})
    text = await render(data, ["O1"])
    assert TASK in text and "downstream.request_timeout" in text and "[O2]" in text
    assert "result.write_committed" not in text and OTHER not in text
    data["observations"][1]["arguments"]["until"] = "2026-12-02T00:03:59Z"
    assert "downstream.request_timeout" not in await render(data, ["O1"])


@pytest.mark.parametrize(
    "forged",
    [
        ["D1", 1, "连接超时从 TCP 三次握手开始计算"],
        ["D1", 1, "PostgreSQL 的 task_timeout 默认为 5 秒"],
        ["D1", 1, "这是唯一能保证执行的配置方式"],
        ["D1", 1, "默认会自动投递到 Redis"],
        ["CHECK", "核对连接是否覆盖默认 5 秒的超时"],
        ["CHECK", "核对 D1 中的 queue 参数和 O1 的读数"],
        ["LIMIT", "无法确认 recorded_http_response 的状态"],
        ["CHECK", "检查这个参数，因为它一定是唯一原因"],
    ],
)
async def test_claims_cannot_introduce_unmentioned_components_or_hidden_assertions(forged):
    engine, events = make([forged, ["D1", 1, CLAIM], "END"])
    result = await engine.run(QUESTION)
    assert result.status == "partial" and result.answer == CLAIM + " [D1]。"
    assert deltas(events) == result.answer


async def test_attested_fields_and_negated_questions_stay_available_in_followups():
    data = packet([log_row()], {"id": TASK, "finished_at": None})
    text = await render(
        data,
        [
            '["USER"]',
            '["O1"]',
            '["CHECK","核对原任务的 finished_at 与客户端查询时间"]',
            '["LIMIT","无法判断该次请求是否已经完成"]',
        ],
    )
    assert "建议核对原任务的 finished_at" in text
    assert "无法判断该次请求是否已经完成" in text
    assert "result.write_committed" not in text


@pytest.mark.parametrize("change", ["source", "missing", "extra", "wrong", "offset", "observation"])
async def test_mismatched_prompt_and_catalog_are_not_used_for_numbered_statements(change):
    source = {
        "id": "D1",
        "kind": "document",
        "observation_id": "obs1",
        "citation": {"source_version_id": "v", "quote": QUOTE, "start": 7, "end": 7 + len(QUOTE)},
    }
    sent = {**source, "citation": {"source_version_id": "v", "passages": {"1": QUOTE}}}
    if change == "source":
        sent["citation"]["source_version_id"] = "v0"
    if change == "missing":
        del sent["citation"]["passages"]["1"]
    if change == "extra":
        sent["citation"]["passages"]["2"] = "Other"
    if change == "wrong":
        sent["citation"]["passages"]["1"] += "different"
    if change == "offset":
        source["citation"]["start"] = -1
    if change == "observation":
        sent["observation_id"] = "obs2"
    renderer = GroundedAnswer(
        json.dumps({"question": QUESTION, "evidence_catalog": [sent]}), [source]
    )
    assert not renderer._accept(json.dumps(["D1", 1, CLAIM]))
    assert renderer.gaps


async def test_unverified_environment_and_ambiguous_observation_never_become_runtime_facts():
    data = packet([row(environment_id="other")])
    assert "[O1]" not in await render(data, ["O1"])
    data = packet([row(), row()])
    data["observations"][1]["observation_id"] = "observation-1"
    assert "[O1]" not in await render(data, ["O1"])


async def test_duplicate_suppression_keeps_distinct_targets_values_and_timestamps():
    def queue(target, depth):
        return row(
            "get_queue_status",
            arguments={"environment_id": "imaging", "queue_name": target},
            result={"status": "ok", "queue": target, "depth": depth},
        )

    data = packet([queue("x", 0), queue("y", 0), queue("x", 1), queue("x", 0)])
    text = await render(data, ["O1", "O2", "O3", "O4"])
    assert text.count("深度为") == 3 and "[O4]" not in text
    assert "x 队列深度为 1" in text and "y 队列深度为 0" in text


async def test_legacy_checkpoint_still_sends_its_unlabelled_prompt():
    from langgraph.checkpoint.memory import InMemorySaver

    from techresearch.support.graph import build_support_graph

    from .test_s4_grounded_answer import DOC

    mem = InMemorySaver()
    config = {"configurable": {"thread_id": "frozen-v1"}}
    engine, events = make([DOC, "END"])
    graph = build_support_graph(engine, checkpointer=mem)
    await graph.ainvoke({"question": QUESTION}, config, interrupt_before=["compose_stream"])
    await graph.aupdate_state(config, {"grounded_format": "support-grounded-v1"})
    resumed = await build_support_graph(engine, checkpointer=mem).ainvoke(None, config)
    assert CLAIM in resumed["result"]["answer"]
    entry = engine.provider.composed[0]["evidence_catalog"][0]["citation"]
    assert entry["quote"] == QUOTE and "passages" not in entry
    assert any(
        v.get("compose_format") == "support-grounded-v1" for k, v in events if k == "context.built"
    )


async def test_probe_id_group_keeps_distinct_verified_samples_without_trusting_prose():
    data = packet(
        [row(), row(observed_at="2026-12-02T00:03:02Z"), row(observed_at="2026-12-02T00:03:03Z")]
    )
    text = await render(data, ['["O1","O2","O3"]'])
    assert text.count("未收到") == 3 and text.count("[O2]") == 1 and "[O3]" in text
    assert "已停机" not in await render(data, ['["O1",1,"已停机"]'])
    assert "O99" not in await render(data, ['["O99","O2"]'])


async def test_task_log_time_is_unambiguous_for_different_dates_and_time_zones():
    logs = log_row()
    logs["result"]["logs"] = [
        {**logs["result"]["logs"][-1], "observed_at": stamp}
        for stamp in (
            "2026-12-02T00:04:02Z",
            "2026-12-02T08:04:01+08:00",
            "2026-12-02T00:04:03Z",
            "2026-12-02T00:04:00Z",
        )
    ]
    data = packet([logs], {"id": TASK})
    text = await render(data, ["O1"])
    assert "2026-12-02T08:04:01+08:00" in text
    assert "00:04:02Z" in text and "00:04:03Z" in text
    assert text.count("2026-12-02T") < 5


async def test_repeated_relative_pronouns_are_labelled_from_the_selected_heading():
    question = "监控里的 feeding 和 pulling 各是什么？"
    description = "inspect feeding : List tasks currently being served one by one by the worker."
    engine, _ = make([["D1", 1, "这些是正在逐个处理的任务"], "END"])
    hit = engine.retrieval.hits["manual"][0]
    hit["text"] = description
    hit["citation"].update(quote=description, end=51 + len(description))
    result = await engine.run(question)
    assert "feeding" in result.answer and "pulling" not in result.answer
    assert "正在逐个处理" in result.answer and "[D1]" in result.answer


def test_long_passages_roundtrip_and_keep_bounded_assignment():
    from techresearch.support.passages import numbered_passages, passage_span

    original = ("📕功能. 部署说明。\n\r\n" * 66) + ("a" * 3300) + " cuối\n"
    parts = numbered_passages(original)
    assert len(parts) > 10 and "".join(parts.values()) == original
    assert all(0 < len(value) <= 300 for value in parts.values())
    source = {
        "id": "D1",
        "kind": "document",
        "observation_id": "obs",
        "citation": {"source_version_id": "v", "quote": original},
    }
    shuffled = {
        **source,
        "citation": {"source_version_id": "v", "passages": dict(sorted(parts.items()))},
    }
    assert passage_span(source, shuffled, 1, 3) is None
    assert passage_span(source, shuffled, 5, 3) is None
    a, b = passage_span(source, shuffled, 9, 10)
    assert original[a:b] == parts["9"] + parts["10"]


async def test_terminal_attached_to_an_array_can_be_verified_but_never_fabricated():
    rec = json.dumps(["D1", 1, CLAIM])
    for last in (rec + "END", rec + " END"):
        agent, _ = make([last])
        result = await agent.run(QUESTION)
        assert result.status == "completed" and result.answer == CLAIM + " [D1]。"
    for bad in (rec, rec + "ENDtail", rec + "ENDEND", rec[:-1] + "END"):
        agent, _ = make([bad])
        result = await agent.run(QUESTION)
        assert result.status == "partial" and result.gaps and "END" not in result.answer


async def test_bounded_followup_is_selected_from_shown_readings_only():
    data = packet(
        [
            row(),
            row(
                "get_queue_status",
                arguments={"queue_name": "q"},
                result={"depth": 7, "status": "ok"},
            ),
        ]
    )
    text = await render(data, ["O1", '["CHECK","核对O2中的命令"]'])
    assert "建议" in text and "进程" in text and "订阅" in text
    assert "队列深度" not in text and "7" not in text
    assert "建议" not in await render({**data, "question": "Worker 当前状态"}, ["O1"])
    text = await render(data, ["O1", '["CHECK","核对时间窗和实例"]'])
    assert text.count("建议") == 1 and "实例" in text
    text = await render(packet([log_row()], {"id": TASK}), ["O1"])
    assert "建议" in text and "查询" in text and "同一" in text


async def test_fallback_cannot_claim_evidence_or_clear_an_existing_gap():
    agent, events = make(["O1", '["CHECK","执行命令后重启"]', "END"], tool=True)
    result = await agent.run("如何核对消费者？", confirmed_context=CONTEXT)
    assert result.status == "partial" and result.gaps
    assert "建议" in result.answer == deltas(events)
    assert len(result.citations) == 1 and "重启" not in result.answer
