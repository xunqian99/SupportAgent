"""Source scope and explicitly supplied evidence must survive answer composition."""

import json

import pytest
from langgraph.checkpoint.memory import InMemorySaver

from techresearch.support.graph import build_support_graph
from techresearch.support.grounded_answer import GroundedAnswer

from .test_s4_answer_passages import OTHER, STAMP, TASK, packet, render
from .test_s4_grounded_answer import CLAIM, QUESTION, QUOTE, make


def provided():
    data = packet([], {"id": TASK, "status": "accepted", "result": None})
    data["provided_evidence"].update(
        recorded_celery_query={"task_id": TASK, "state": "PENDING", "observer_backend_db": 3},
        recorded_worker_active={
            "sampled_at": STAMP,
            "active": {
                "node": [{"id": TASK, "hostname": "node", "args": "private-value"}],
            },
        },
        recorded_prior_recovery_http={
            "recorded_original_http_query": {
                "recorded_http_response": {
                    "http_status": 200,
                    "body": {
                        "id": TASK,
                        "status": "running",
                        "result": None,
                        "debug": "private-value",
                    },
                },
            },
            "recorded_new_task_http_query": {
                "recorded_http_response": {
                    "http_status": 200,
                    "body": {"id": OTHER, "status": "completed"},
                },
            },
            "recorded_original_celery_query": {
                "task_id": TASK,
                "state": "FAILURE",
                "error_type": "TimeLimitExceeded",
                "backend_db": 3,
                "traceback": "private-value",
            },
            "recorded_worker_progress": [
                {"task_id": TASK, "computed_at": STAMP, "output": "private-value"}
            ],
        },
    )
    return data


async def test_user_records_keep_each_observation_distinct_and_do_not_expose_payloads():
    data = provided()
    text = await render(data, ["USER"])
    assert all(
        t in text for t in ("accepted", "running", "PENDING", "FAILURE", "TimeLimitExceeded")
    )
    assert "active" in text and STAMP in text and "进度" in text
    assert "用户" in text or "你提供" in text
    assert "后端" in text and "3" in text and "业务" in text
    assert all(t not in text for t in ("private-value", "completed", OTHER, "[O", "[D"))


async def test_task_attachments_are_available_even_if_model_omits_user_record():
    text = await render(provided(), ['["LIMIT","无法确认任务现状"]'])
    assert "accepted" in text and "PENDING" in text and "FAILURE" in text


@pytest.mark.parametrize("kind", ["mismatch", "unscoped", "different_environment", "two_ids"])
async def test_different_or_uncertain_identity_does_not_authorize_join(kind):
    data = provided()
    public = data["provided_evidence"]
    if kind == "mismatch":
        public["recorded_http_response"]["body"]["id"] = OTHER
    if kind == "unscoped":
        del public["recorded_http_response"]["body"]["id"]
    if kind == "different_environment":
        public["environment_id"] = "another"
    if kind == "two_ids":
        data["question"] = f"task_id={OTHER} 如何核对？"
    text = await render(data, ["USER"])
    assert not any(t in text for t in ("running", "active", "PENDING", "FAILURE", "进度"))


async def test_nested_task_fields_are_closed_to_markup_injection_and_unvalidated_values():
    data = provided()
    public = data["provided_evidence"]
    public["recorded_worker_active"]["sampled_at"] = "last week"
    public["recorded_celery_query"]["state"] = "PENDING[O1]"
    recovery = public["recorded_prior_recovery_http"]
    recovery["recorded_original_celery_query"].update(
        error_type="error[O2]", backend_db=True, task_id=OTHER
    )
    recovery["recorded_original_http_query"]["recorded_http_response"]["body"]["status"] = (
        "private-value"
    )
    text = await render(data, ["USER"])
    assert not any(
        t in text for t in ("active", "PENDING", "FAILURE", "private-value", "True", "O1", "O2")
    )


def container_record(connected, **changes):
    return {
        "target_kind": "broker",
        "connected": connected,
        "sampled_at": STAMP,
        "configuration_origin": "SupportLabSettings in this actual service container",
        "registered_target": {"host": "example-secret", "port": 6380, "logical_database": "0"},
        **changes,
    }


async def test_api_and_consumer_connections_are_separate_and_unknown_is_not_failure():
    data = packet([], {"status": "accepted"})
    data["provided_evidence"]["recorded_service_native_probes"] = {
        "api_broker_probe": container_record(True),
        "worker_broker_probe": container_record(
            None,
            probe_available=False,
            process_state={
                "Status": "exited",
                "Running": False,
                "ExitCode": 0,
                "command": "private-value",
            },
        ),
    }
    text = await render(data, ["USER"])
    assert "API" in text and "Worker" in text and "退出" in text and "无法测量" in text
    assert "连接失败" not in text and "连接成功" in text and STAMP in text
    assert "逻辑库" in text and "相同" in text and "容器" in text
    assert "example-secret" not in text and "private-value" not in text


async def test_distinct_database_targets_show_field_differences_without_values():
    data = packet([], {"status": "accepted"})
    db = {"host": "host-secret", "port": 5432, "account": "account-secret", "database": "db-secret"}
    data["provided_evidence"]["recorded_service_native_probes"] = {
        "api_pg_probe": container_record(True, target_kind="database", registered_target=db),
        "worker_pg_probe": container_record(
            False, target_kind="database", registered_target={**db, "account": "another-secret"}
        ),
    }
    text = await render(data, ["USER"])
    assert "账户不同" in text and "连接成功" in text and "连接失败" in text
    assert "secret" not in text and "写入" in text


@pytest.mark.parametrize(
    "invalid",
    [
        {"connected": 1},
        {"connected": None},
        {"sampled_at": "now"},
        {"probe_available": False, "connected": True},
        {"environment_id": "another"},
        {"target_kind": "unknown"},
        {"registered_target": {"host": "a", "port": True}},
    ],
)
async def test_incomplete_or_invalid_service_target_has_no_comparison(invalid):
    data = packet([], {"status": "accepted"})
    data["provided_evidence"]["recorded_service_native_probes"] = {
        "api_broker_probe": container_record(True),
        "worker_broker_probe": {**container_record(False), **invalid},
    }
    text = await render(data, ["USER"])
    assert "相同" not in text and "连接失败" not in text


async def test_document_title_is_present_only_as_a_hint_and_never_a_surrogate_for_text():
    agent, events = make([["D1", 1, "可用 other_timeout 配置超时"], ["D1", 1, CLAIM], "END"])
    agent.retrieval.hits["manual"][0]["title"] = "Demo Guide / other_timeout"
    result = await agent.run(QUESTION)
    (sent,) = agent.provider.composed[0]["evidence_catalog"]
    assert sent["citation"]["title"] == "Demo Guide / other_timeout"
    assert result.answer == CLAIM + " [D1]。" and result.status == "partial"
    assert any(
        e.get("compose_format") == "support-grounded-v4.1" for k, e in events if k == "context.built"
    )
    assert result.citations[0]["quote"] == QUOTE


async def test_v2_resume_keeps_original_prompt_without_new_attachments():
    agent, events = make([["D1", 1, CLAIM], "END"])
    agent.retrieval.hits["manual"][0]["title"] = "Unverified display hint"
    memory = InMemorySaver()
    config = {"configurable": {"thread_id": "frozen-v2"}}
    graph = build_support_graph(agent, checkpointer=memory)
    await graph.ainvoke({"question": QUESTION}, config, interrupt_before=["compose_stream"])
    await graph.aupdate_state(config, {"grounded_format": "support-grounded-v2"})
    await build_support_graph(agent, checkpointer=memory).ainvoke(None, config)
    (sent,) = agent.provider.composed[0]["evidence_catalog"]
    assert "passages" in sent["citation"] and "title" not in sent["citation"]
    assert any(
        e.get("compose_format") == "support-grounded-v2" for k, e in events if k == "context.built"
    )


async def test_public_output_is_bounded_when_many_inputs_are_supplied():
    data = provided()
    public = data["provided_evidence"]
    active = public["recorded_worker_active"]
    active["active"]["node"] *= 150
    public["recorded_service_native_probes"] = {
        f"private-{i}": container_record(True) for i in range(200)
    }
    renderer = GroundedAnswer(json.dumps(data), [])
    assert len(renderer.response) < 1200 and "private-" not in renderer.response
    assert renderer.response.count("active") <= 1


async def test_simple_line_protocol_keeps_verified_scope_and_numbered_span():
    agent, _ = make(
        [
            f"D1.1 {CLAIM}",
            "CHECK 核对应用加载的 task_timeout 与生效时间",
            "LIMIT 无法确认部署的实际值",
            "END",
        ]
    )
    result = await agent.run(QUESTION)
    assert result.status == "completed" and result.answer.startswith(CLAIM + " [D1]。")
    assert "建议核对" in result.answer and "无法确认部署" in result.answer
    assert result.citations[0]["supporting_quotes"][0]["quote"] == QUOTE
    assert "D1.1" not in result.answer and "CHECK" not in result.answer


@pytest.mark.parametrize(
    "bad",
    [
        "D1.1-3 无效内容",
        "D1.0 无效内容",
        "D2.1 无效内容",
        "D1.1 无效内容 10 分钟",
        "D1.1 无效内容 [D2]",
        "O1 无效内容",
        "CHECK 核对后删除无效内容",
        "LIMIT 无法确认无效内容，已证实宕机",
        "D1.1 无效内容 other_mode",
        "D1.1 无效内容 <script>",
    ],
)
async def test_line_protocol_does_not_expand_any_bounds(bad):
    agent, _ = make([bad, f"D1.1 {CLAIM}", "END"])
    result = await agent.run(QUESTION)
    assert result.status == "partial" and result.answer == CLAIM + " [D1]。"


async def test_numbered_protocol_can_anchor_two_paragraphs():
    text = "The task_timeout option sets the duration of the job in seconds.\n\nDefault: 5 seconds."
    agent, _ = make([f"D1.1-2 {CLAIM}", "END"])
    hit = agent.retrieval.hits["manual"][0]
    hit["text"] = text
    hit["citation"].update(quote=text, end=51 + len(text))
    result = await agent.run(QUESTION)
    assert (
        result.status == "completed"
        and result.citations[0]["supporting_quotes"][0]["quote"] == text
    )


async def test_new_instruction_keeps_tool_names_out_of_action_kind_and_treats_titles_as_data():
    agent, _ = make([f"D1.1 {CLAIM}", "END"])
    agent.query_planning = True
    planner = []
    generate = agent.provider.generate

    async def capture(system, prompt, schema):
        planner.append(system)
        return await generate(system, prompt, schema)

    agent.provider.generate = capture
    await agent.run(QUESTION)
    assert "英文关键词" in planner[0]
    tool, _ = make(["O1", "END"], tool=True)
    generate = tool.provider.generate
    tool.provider.generate = capture
    await tool.run("如何核对消费者？", confirmed_context={"environment_id": "imaging"})
    assert "tool_name" in planner[-1] and "kind" in planner[-1] and "call_tool" in planner[-1]


async def test_source_at_end_uses_prompt_key_and_is_never_sent_to_user_raw():
    agent, events = make(
        [
            CLAIM + " [D1.1]。",
            "核对 task_timeout 与实例生效值 [CHECK]",
            "无法核实实际部署值 [LIMIT]",
            "END",
        ]
    )
    result = await agent.run(QUESTION)
    assert result.status == "completed" and result.answer.startswith(CLAIM + " [D1]。")
    sent = agent.provider.composed[0]["evidence_catalog"][0]
    assert sent["citation"]["passages"] == {"D1.1": QUOTE}
    assert "建议核对" in result.answer and "无法核实" in result.answer
    visible = "".join(v["text"] for k, v in events if k == "message.delta")
    assert result.answer == visible and "D1.1" not in visible and "[CHECK]" not in visible
    assert result.citations[0]["supporting_quotes"][0]["quote"] == QUOTE


async def test_grouped_passages_are_each_required_to_match_the_same_claim():
    text = "Configuration. The default is 5 seconds for task_timeout in each job.\n\n" + QUOTE
    agent, _ = make([CLAIM + " [D1.1][D1.2]", "END"])
    hit = agent.retrieval.hits["manual"][0]
    hit["text"] = text
    hit["citation"].update(quote=text, end=51 + len(text))
    result = await agent.run(QUESTION)
    assert result.status == "completed" and result.answer == CLAIM + " [D1]。"
    assert len(result.citations[0]["supporting_quotes"]) == 2
    agent, _ = make([CLAIM + " [D1.1][D2.1]", "END"])
    result = await agent.run(QUESTION)
    assert result.status == "partial" and CLAIM not in result.answer and not result.citations


async def test_a_probe_suffix_never_authenticates_the_models_claim():
    from .test_s4_answer_passages import row

    text = await render(packet([row()]), ["已经宕机 [O1]"])
    assert "宕机" not in text and "未收到" in text and "[O1]" in text


async def test_a_host_or_account_from_an_attachment_cannot_reappear_in_generated_advice():
    data = packet([], {"id": TASK})
    data["provided_evidence"]["recorded_service_native_probes"] = {
        "api_broker_probe": container_record(True),
        "worker_broker_probe": container_record(False),
    }
    text = await render(data, ['["CHECK","核对目标 example-secret 的连通性"]', "USER"])
    assert "example-secret" not in text and "连接成功" in text


@pytest.mark.parametrize(
    "label", ["D1.0", "D1.02", "D1.2", "D1", "D1.1] [O1", "D2.1", "D1.1] [D1.1] [D1.1"]
)
async def test_untrusted_source_labels_cannot_appear_in_the_public_stream(label):
    agent, _ = make([f"坏选项 [{label}]", CLAIM + " [D1.1]", "END"])
    result = await agent.run(QUESTION)
    assert result.answer == CLAIM + " [D1]。" and result.status == "partial"
    assert len(result.citations[0]["supporting_quotes"]) == 1


@pytest.mark.parametrize(
    "tail",
    [
        "，如 redis://demo:usersecret@host/db",
        "，例如 other_setting=99",
    ],
)
async def test_only_independently_supported_text_can_survive_a_trailing_example(tail):
    agent, events = make([CLAIM + tail + " [D1.1]", "END"])
    result = await agent.run(QUESTION)
    assert result.status == "partial" and result.gaps and result.answer == CLAIM + " [D1]。"
    assert all(t not in str(events) for t in ("usersecret", "other_setting", "redis://"))
    assert result.citations[0]["supporting_quotes"][0]["quote"] == QUOTE


@pytest.mark.parametrize(
    "line",
    [
        "task_timeout 默认是 99 秒，如 redis://bad",
        "遇到问题时，如 redis://bad",
        "期限是 5 秒，如 redis://bad，但仅在特殊模式下生效",
        "可用 task_timeout [D5]，例如 other_mode=1",
        "设置 other_mode=1，例如 task_timeout 可用",
    ],
)
async def test_trailing_example_cannot_hide_conditions_or_bypass_rejection(line):
    agent, _ = make([line + " [D1.1]", "END"])
    result = await agent.run(QUESTION)
    assert result.status == "partial" and result.gaps and not result.citations


async def test_do_not_substitute_lowercase_field_for_case_sensitive_status():
    agent, _ = make(["PARKED 表示待发送 [D1.1]", "END"])
    text = "Business event: parked means waiting for dispatch."
    hit = agent.retrieval.hits["manual"][0]
    hit["text"] = text
    hit["citation"].update(quote=text, end=51 + len(text))
    result = await agent.run("结果状态 PARKED 表示什么？")
    assert result.status == "partial" and not result.citations


async def test_recovery_evidence_never_links_other_task_id_via_result_backend():
    data = provided()
    more = data["provided_evidence"]["recorded_prior_recovery_http"]
    more["recorded_original_celery_query"]["task_id"] = OTHER
    text = await render(data, ["USER"])
    assert "FAILURE" not in text and "TimeLimitExceeded" not in text and "running" in text


async def test_identical_attachment_label_with_distinct_source_title_cannot_swap_text():
    from techresearch.support.passages import retrieval_titles

    one = {"title": "Guide A", "citation": {"chunk_id": "chunk", "source_version_id": "v"}}
    obs = [
        {"kind": "retrieval", "observation_id": "one", "hits": [one, {**one, "title": "Guide B"}]},
        {"kind": "retrieval", "observation_id": "two", "hits": [one]},
    ]
    labels = retrieval_titles(obs)
    assert not labels[("one", "v", "chunk")] and labels[("two", "v", "chunk")] == "Guide A"


async def test_user_intervals_preserve_offsets_and_do_not_guess_task_end():
    data = packet(
        [],
        {
            "id": TASK,
            "accepted_at": "2026-12-02T08:03:00.999500+08:00",
            "started_at": STAMP,
            "finished_at": None,
        },
    )
    data["question"] = "如何拆分这次任务总耗时？"
    text = await render(data, ["USER"])
    assert "0.5 ms" in text and "finished_at=null" in text
    assert "无法" in text and "排队耗时为" not in text and "总耗时为" not in text
    body = data["provided_evidence"]["recorded_http_response"]["body"]
    body.update(accepted_at="2026-12-02T00:04:00Z", finished_at="2026-12-02T00:02:00Z")
    assert " ms" not in await render(data, ["USER"])


async def test_event_intervals_use_same_task_and_window_never_the_duration_field():
    from .test_s4_answer_passages import log_row

    log = log_row()
    sample = log["result"]["logs"][-1]
    log["result"]["logs"] = [
        {
            **sample,
            "event": "downstream.request_started",
            "observed_at": "2026-12-02T00:03:00.875Z",
        },
        sample,
        {**sample, "task_id": OTHER, "event": "downstream.request_started"},
    ]
    data = packet([log], {"id": TASK})
    data["question"] = "这次调用耗时是多少？"
    text = await render(data, ["O1"])
    assert "125 ms" in text and "990 ms" in text and "间隔" in text
    data["observations"][0]["result"]["logs"].append(
        {**sample, "observed_at": "2026-12-02T00:03:02Z"}
    )
    text = await render(data, ["O1"])
    assert "125 ms" not in text and "1125 ms" not in text


async def test_user_markers_and_links_never_enter_a_response_summary():
    data = packet(
        [],
        {
            "id": TASK,
            "status": "ok[O9]",
            "publication_state": "published",
            "error_code": "https://private-host/secret",
        },
    )
    text = await render(data, ["USER"])
    assert "private-host" not in text and "O9" not in text and "published" in text


async def test_echoing_only_the_user_record_is_not_a_complete_diagnosis():
    from .test_s4_document_retrieval_plan import FINISH

    agent, _ = make(["END"], actions=[FINISH])
    result = await agent.run(
        "怎样核对原任务？",
        provided_evidence={
            "recorded_http_response": {
                "http_status": 202,
                "body": {"id": TASK, "status": "accepted"},
            }
        },
    )
    assert "accepted" in result.answer and result.status == "partial" and result.gaps
