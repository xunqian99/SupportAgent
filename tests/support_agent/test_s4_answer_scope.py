"""Independent treatment of the evidence shown to a support user."""

import json

import pytest
from langgraph.checkpoint.memory import InMemorySaver

from techresearch.support.graph import build_support_graph
from techresearch.support.grounded_answer import GroundedAnswer

from .test_s4_answer_passages import OTHER, STAMP, TASK, log_row, packet, render, row
from .test_s4_answer_sources import container_record, provided
from .test_s4_grounded_answer import CLAIM, QUESTION, deltas, make

EARLIER = "2026-12-02T00:02:00Z"
LATER = "2026-12-02T00:04:00Z"


def recovery():
    data = provided()
    public = data["provided_evidence"]
    public["recorded_prior_recovery_http"] = {
        "recorded_worker_active": public.pop("recorded_worker_active"),
        "recorded_http_response": {
            "http_status": 200,
            "body": {
                "id": TASK,
                "status": "completed",
                "result": "private-output",
                "started_at": EARLIER,
                "finished_at": LATER,
            },
        },
    }
    return data


async def test_embedded_recovery_keeps_original_identity_and_concrete_active_window():
    data = recovery()
    text = await render(data, ["USER"])
    assert all(word in text for word in ("active", "completed", "accepted", EARLIER, STAMP, LATER))
    assert "私有" not in text and "private" not in text and "PENDING" in text
    assert "[O" not in text and "[D" not in text


@pytest.mark.parametrize("target", ["group", "response", "body", "different-task", "ambiguous"])
async def test_ambiguous_group_is_not_treated_as_an_original_task_lookup(target):
    data = recovery()
    group = data["provided_evidence"]["recorded_prior_recovery_http"]
    response = group["recorded_http_response"]
    body = response["body"]
    if target == "different-task":
        body["id"] = OTHER
    elif target == "ambiguous":
        group["recorded_original_http_query"] = {
            "recorded_http_response": {**response, "http_status": 409}
        }
    else:
        {"group": group, "response": response, "body": body}[target]["environment_id"] = "other"
    text = await render(data, ["USER"])
    assert "completed" not in text and "active" not in text and "private" not in text
    assert "accepted" in text and OTHER not in text


@pytest.mark.parametrize(
    "stamp", ["tomorrow", "2026-12-02T00:04:01Z", LATER, "2026-12-02T00:01:59Z"]
)
async def test_active_outside_a_known_interval_is_not_used_as_corroboration(stamp):
    data = recovery()
    data["provided_evidence"]["recorded_prior_recovery_http"]["recorded_worker_active"][
        "sampled_at"
    ] = stamp
    text = await render(data, ["USER"])
    assert "active" not in text and "completed" in text


async def test_recovery_and_old_client_probes_are_kept_apart():
    data = provided()
    public = data["provided_evidence"]
    public["recorded_service_native_probes"] = {
        "worker_broker_probe_before": container_record(True, sampled_at=EARLIER),
        "api_broker_probe": container_record(False),
        "worker_broker_probe": container_record(None, probe_available=False),
    }
    public["recorded_prior_recovery_http"]["recorded_service_native_probes"] = {
        "api_broker_probe": container_record(True, sampled_at=LATER),
        "worker_broker_probe": container_record(True, sampled_at=LATER),
    }
    text = await render(data, ["USER"])
    assert "无法测量" in text and "连接失败" in text
    assert EARLIER in text and LATER in text and text.count("连接成功") == 3
    assert "恢复后" in text and "原任务" in text
    assert OTHER not in text and "private" not in text and "secret" not in text


@pytest.mark.parametrize("kind", ["too-late", "other-host", "environment", "kind", "no-stamp"])
async def test_mismatched_or_unordered_probe_is_not_presented_as_a_previous_result(kind):
    data = provided()
    old = container_record(True, sampled_at=EARLIER)
    if kind == "too-late":
        old["sampled_at"] = LATER
    elif kind == "other-host":
        old["registered_target"]["host"] = "different"
    elif kind == "kind":
        old["target_kind"] = "database"
    elif kind == "environment":
        old["environment_id"] = "different"
    else:
        del old["sampled_at"]
    data["provided_evidence"]["recorded_service_native_probes"] = {
        "worker_broker_probe_before": old,
        "api_broker_probe": container_record(False),
        "worker_broker_probe": container_record(None, probe_available=False),
    }
    text = await render(data, ["USER"])
    assert "连接成功" not in text and "无法测量" in text and "连接失败" in text


async def test_recovery_probes_cannot_leak_values_via_user_or_advice():
    data = recovery()
    record = {
        "api_broker_probe": container_record(True),
        "worker_broker_probe": container_record(False),
    }
    data["provided_evidence"]["recorded_prior_recovery_http"]["recorded_service_native_probes"] = (
        record
    )
    text = await render(data, ["核对 example-secret 是否在线 [CHECK]", "USER"])
    assert "example-secret" not in text and "连接失败" in text


def queue():
    return row(
        "get_queue_status",
        arguments={"environment_id": "imaging", "queue_name": "thumbnail"},
        result={"status": "ok", "depth": 2, "reachable": True},
    )


async def test_component_explicitly_asked_about_is_kept_with_selected_reading():
    data = packet([row(), queue(), row(), log_row()], {"id": TASK})
    data["question"] = "Worker 仍然有响应吗，怎样核对队列和下游调用？"
    text = await render(data, ["O2"])
    assert all(word in text for word in ("[O1]", "[O2]", "[O4]", "未收到", "深度为 2", "可达"))
    assert "[O3]" not in text and "downstream.request_timeout" in text


async def test_no_unsolicited_unrelated_or_mismatched_worker_samples():
    data = packet([row(), queue()], {"id": TASK})
    data["question"] = "队列深度？"
    assert "[O1]" not in await render(data, ["O2"])
    data["question"] = "Worker 和队列的状态？"
    data["observations"][0]["environment_id"] = "different"
    assert "[O1]" not in await render(data, ["O2"])


async def test_dequeue_without_a_readability_field_does_not_claim_connectivity():
    sample = queue()
    del sample["result"]["reachable"]
    text = await render(packet([sample]), ["O1"])
    assert "可达" not in text and "深度为 2" in text


async def test_retry_question_retains_missing_side_effect_and_original_record_checks():
    data = packet([row(), queue()], {"id": TASK, "status": "running"})
    data["question"] = "可以立即重试这次业务请求吗？"
    text = await render(data, ["O1", "O2"])
    assert all(k in text for k in ("原任务", "副作用", "幂等", "只读"))
    assert "已重试" not in text and "保证安全" not in text


@pytest.mark.parametrize(
    "line",
    [
        "核对 HTTP 请求用的 task_timeout 以及 Redis 设置 [CHECK]",
        "核对已取得的资料，当前必定存在该配置 [CHECK]",
        "无法判断部署是否生效，因全部资料均为预设归档 [LIMIT]",
        "不能通过现有材料判断，网络波动会让读取变慢 [LIMIT]",
        "无法确认 task_timeout，因当前未重新查询 [D1.1]",
        "核对 Redis 组件的连接参数 [D1.1]",
        "无法确认服务，因实际已经停止 [LIMIT]",
        "无法确认是否成功，原因是业务方拒绝入库 [LIMIT]",
        "核对 task_timeout 是否符合默认的全部运行规范 [CHECK]",
    ],
)
async def test_advice_and_limit_are_not_an_escape_hatch_for_unverified_facts(line):
    engine, events = make([line, CLAIM + " [D1.1]", "END"])
    result = await engine.run(QUESTION)
    assert result.answer == CLAIM + " [D1]。" and result.answer == deltas(events)
    assert result.status == "partial" and result.gaps


async def test_valid_scope_statement_and_factual_options_coexist():
    agent, _ = make(
        [
            "D1.1 " + CLAIM,
            "核对 task_timeout 配置和实际值 [CHECK]",
            "无法仅凭手册确认部署状态 [LIMIT]",
            "END",
        ]
    )
    answer = await agent.run(QUESTION)
    assert answer.status == "completed" and answer.answer.count("task_timeout") == 2
    assert "无法仅凭" in answer.answer and answer.citations[0]["id"] == "D1"


async def test_v3_resume_retains_original_format_and_projection():
    agent, events = make([CLAIM + " [D1.1]", "END"])
    memory = InMemorySaver()
    config = {"configurable": {"thread_id": "resume-v3"}}
    graph = build_support_graph(agent, checkpointer=memory)
    await graph.ainvoke({"question": QUESTION}, config, interrupt_before=["compose_stream"])
    await graph.aupdate_state(config, {"grounded_format": "support-grounded-v3"})
    await build_support_graph(agent, checkpointer=memory).ainvoke(None, config)
    assert "句末附方括号" in agent.provider.composed[0]["answer_format"]
    assert [
        v["compose_format"] for k, v in events if k == "context.built" and "compose_format" in v
    ] == ["support-grounded-v3"]
    assert CLAIM in deltas(events)
    assert "completed" not in GroundedAnswer(json.dumps(recovery()), [], scoped=False).response


@pytest.mark.parametrize(
    "copy",
    [
        "D1.1 A list of routers.",
        r"D1.1 Use -Q to select queues.\n\n选择消费队列",
        "D1.1 task_timeout ¶",
        "D1.1 >>> app.client()",
    ],
)
async def test_raw_passage_or_code_cannot_stand_in_for_a_chinese_explanation(copy):
    engine, events = make([copy, CLAIM + " [D1.1]", "END"])
    result = await engine.run(QUESTION)
    assert result.answer == deltas(events) == CLAIM + " [D1]。"
    assert result.status == "partial"


async def test_an_english_question_can_still_receive_a_grounded_answer():
    agent, _ = make(["A list of routers [D1.1]", "END"])
    result = await agent.run("What is this list?")
    assert "A list of routers" in result.answer


async def test_standalone_uncertainty_can_survive_a_rejected_reason_but_stays_partial():
    agent, events = make(
        [
            "无法判断这次操作是否生效，因后台服务异常 [LIMIT]",
            CLAIM + " [D1.1]",
            "END",
        ]
    )
    result = await agent.run(QUESTION)
    assert result.status == "partial" and result.gaps
    assert result.answer == deltas(events) == "无法判断这次操作是否生效。\n\n" + CLAIM + " [D1]。"


@pytest.mark.parametrize(
    "item",
    [
        "无法完成，因材料缺失 [LIMIT]",
        "无法确认其他信息，因历史记录缺失，但当前情况例外 [LIMIT]",
        "无法核实新参数 job_name，因版本未知 [LIMIT]",
        "无法确认请求，因运行未结束时，查询看不到记录 [LIMIT]",
        "无法按计划启动，因未部署 [LIMIT]",
        "无法确认业务写入，因无权限 [D1.1]",
        "无法确认系统状态，因有条件限制 [LIMIT]",
    ],
)
async def test_qualification_or_unrecognized_term_is_not_trimmed(item):
    agent, _ = make([item, CLAIM + " [D1.1]", "END"])
    result = await agent.run(QUESTION)
    assert result.answer == CLAIM + " [D1]。" and result.status == "partial"


async def test_only_the_matching_reference_intro_can_be_removed_without_losing_a_fact():
    agent, _ = make(
        [
            "参见 D2.1 段落了解错误选择 [D1.1]",
            "应查阅 D1.1 段落了解" + CLAIM + " [D1.1]",
            "END",
        ]
    )
    result = await agent.run(QUESTION)
    assert result.answer == CLAIM + " [D1]。" and result.status == "partial"
    assert result.citations[0]["supporting_quotes"]


async def test_document_referencing_an_unrelated_chinese_source_cannot_pass():
    agent, events = make(["系统更新导致备份数据永久消失 [D1.1]", "END"])
    text = "阅读报表时请务必注意本次采样窗口及应用组件、实际版本，避免把多个时间范围合并。"
    hit = agent.retrieval.hits["manual"][0]
    hit["text"] = text
    hit["citation"].update(quote=text, end=51 + len(text))
    result = await agent.run("请按使用说明解释备份。")
    assert "永久消失" not in deltas(events) and not result.citations


async def test_valid_explicit_terms_in_already_shown_runtime_evidence_allow_readonly_checks():
    data = packet([log_row()], {"id": TASK})
    text = await render(
        data,
        [
            "O1",
            "核对 downstream.request_timeout 对应的调用时点 [CHECK]",
            "核对 downstream.request_completed 是否出现 [CHECK]",
        ],
    )
    assert "建议核对 downstream.request_timeout" in text
    assert "downstream.request_completed" not in text


@pytest.mark.parametrize(
    "change",
    ["accepted", "no-time", "no-log-tool", "unscoped", "collision", "no-task", "already-read"],
)
def test_task_log_hint_only_applies_to_one_identified_request_in_scope(change):
    from techresearch.support.query_plan import task_log_hint

    data = packet([], {"id": TASK})
    tools = {"get_recent_logs", "get_queue_status"}
    question = "这个任务下游请求超时后，怎么复核保存结果？"
    if change == "no-time":
        data["confirmed_context"] = {"environment_id": "imaging"}
    elif change == "no-log-tool":
        tools.remove("get_recent_logs")
    elif change == "unscoped":
        data["confirmed_context"] = {}
    elif change == "collision":
        question += " task_id=" + OTHER
    elif change == "no-task":
        data["provided_evidence"] = {}
    elif change == "already-read":
        data["observations"].append(log_row())
    assert bool(task_log_hint({**data, "question": question}, tools)) == (change == "accepted")


@pytest.mark.parametrize("target", ["root", "response", "body", "conflict"])
async def test_foreign_response_does_not_link_same_task_logs_or_suggest_new_reads(target):
    from techresearch.support.query_plan import task_log_hint

    data = packet([log_row()], {"id": TASK, "status": "running"})
    root = data["provided_evidence"]
    response = root["recorded_http_response"]
    if target == "conflict":
        data["question"] = f"task_id={OTHER} 执行到什么阶段？"
    else:
        {"root": root, "response": response, "body": response["body"]}[target]["environment_id"] = (
            "elsewhere"
        )
    text = await render(data, ["USER", "O1"])
    assert TASK not in text and "running" not in text and "downstream.request_timeout" not in text
    assert not task_log_hint({**data, "observations": []}, {"get_recent_logs"})


async def test_followup_does_not_upgrade_a_user_echo_to_independently_verified():
    data = packet([], {"id": TASK, "status": "running"})
    renderer = GroundedAnswer(json.dumps(data), [])

    async def source():
        yield "USER\n核对同一任务的编号和时间 [CHECK]\nEND"

    text = "".join([piece async for piece in renderer.stream(source())])
    assert "核对同一任务" in text and "running" in text
    assert renderer.gaps and any("独立" in gap for gap in renderer.gaps)
