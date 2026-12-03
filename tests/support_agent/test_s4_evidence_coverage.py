"""The real graph must collect public-profile targets before ending a diagnosis."""

import json
from copy import deepcopy

import pytest

from techresearch.support.agent import ReActError, SupportReActEngine

QUESTION = "核对影像处理任务的worker与转换服务，解释当前公开观察。"
CONTEXT = {"environment_id": "imaging", "time_range": {
    "since": "2026-12-02T00:00:00Z", "until": "2026-12-02T00:10:00Z"}}
METADATA = {"schema_version": "diagnostic-coverage-v1", "environment_id": "imaging", "capabilities": [
    {"id": "worker", "tool_name": "get_worker_status", "subject": None,
     "vantage": "control-client", "description": "控制响应", "available": True, "unavailable_reason": None},
    {"id": "conversion", "tool_name": "get_dependency_status", "subject": "converter",
     "vantage": "diagnostic-client", "description": "转换端点探针", "available": True, "unavailable_reason": None},
    {"id": "endpoint", "tool_name": "get_service_health", "subject": "converter",
     "vantage": "health-client", "description": "不同视角健康响应", "available": True, "unavailable_reason": None},
], "profiles": [{"id": "image-task", "title": "影像任务诊断", "service_ids": ["worker", "converter"],
                 "required_capability_ids": ["worker", "conversion"], "requires_document_retrieval": False}]}


def scope(mode="task_diagnosis", **changes):
    value = {"mode": mode, "question_quote": "核对影像处理任务", "profile_id": "image-task" if mode == "task_diagnosis" else None,
             "capability_ids": ["worker"] if mode != "document_question" else [],
             "document_topics": ["影像手册"] if mode == "document_question" else []}
    return {**value, **changes}


def call(name="get_worker_status", *, plan=None, **arguments):
    return {"kind": "call_tool", "tool_name": name, "arguments": {"environment_id": "imaging", **arguments},
            **({"evidence_scope": plan} if plan is not None else {})}


FINISH = {"kind": "finish", "answer": "根据已采集事实报告限制。"}
DEPENDENCY = call("get_dependency_status", dependency_id="converter")


class Counter:
    tokenizer_id = "coverage-fixture"
    counting_method = "test-eighth-characters"

    def count(self, text):
        return max(1, len(text) // 8)


class Provider:
    def __init__(self, actions):
        self.actions, self.prompts, self.composed = iter(actions), [], []

    async def generate(self, system, prompt, schema):
        self.prompts.append(json.loads(prompt))
        return schema.model_validate(next(self.actions))

    async def stream_text(self, system, prompt):
        value = json.loads(prompt)
        self.composed.append(value)
        yield "报告本轮实际观察与限制" + "".join(f"[{row['id']}]" for row in value["evidence_catalog"])


class Tools:
    def __init__(self, *, error=False):
        self.calls, self.error, self.after_call = [], error, None

    async def call(self, name, arguments):
        self.calls.append((name, deepcopy(arguments)))
        if self.after_call:
            self.after_call()
        return {"status": "error" if self.error and name == "get_dependency_status" else "ok",
                "error_code": "probe_timeout" if self.error and name == "get_dependency_status" else None,
                "observed_at": "2026-12-02T00:11:00Z", "reachable": True}


def product(actions, *, tools=None, metadata=None):
    events, provider, tools = [], Provider(actions), tools or Tools()
    engine = SupportReActEngine(provider, None, tools, owner_id="owner", counter=Counter(),
        allowed_tools={"get_worker_status", "get_dependency_status", "get_service_health"},
        coverage_metadata=deepcopy(METADATA if metadata is None else metadata),
        event_hook=lambda kind, data: events.append((kind, data)))
    return engine, tools, events


async def test_profile_adds_whole_dependency_target_omitted_by_model_and_collects_after_feedback():
    engine, tools, events = product([call(plan=scope()), FINISH, DEPENDENCY, FINISH])
    result = await engine.run(QUESTION, confirmed_context=CONTEXT)
    assert [name for name, _ in tools.calls] == ["get_worker_status", "get_dependency_status"]
    assert result.status == "completed" and result.steps == 4 and result.tool_calls == 2
    feedbacks = [data for kind, data in events if kind == "coverage.feedback"]
    assert len(feedbacks) == 1 and feedbacks[0]["missing_capability_ids"] == ["conversion"]
    assert engine.provider.prompts[2]["evidence_context"]["feedback"] == feedbacks[0]
    checked = [data for kind, data in events if kind == "coverage.checked"][-1]
    assert checked["attempts_complete"] is True and checked["semantic_support"] == "not_evaluated"


async def test_single_component_status_does_not_inherit_full_profile():
    engine, tools, events = product([call(plan=scope("component_status")), FINISH])
    result = await engine.run(QUESTION, confirmed_context=CONTEXT)
    assert result.status == "completed" and len(tools.calls) == 1
    assert not [data for kind, data in events if kind == "coverage.feedback"]
    checked = [data for kind, data in events if kind == "coverage.checked"][-1]
    assert [row["capability_id"] for row in checked["capabilities"]] == ["worker"]


async def test_real_error_is_an_attempt_and_does_not_prove_health_or_force_retry():
    engine, tools, events = product([call(plan=scope()), DEPENDENCY, FINISH], tools=Tools(error=True))
    result = await engine.run(QUESTION, confirmed_context=CONTEXT)
    assert result.status == "completed" and len(tools.calls) == 2
    checked = [data for kind, data in events if kind == "coverage.checked"][-1]
    row = next(row for row in checked["capabilities"] if row["capability_id"] == "conversion")
    assert row["attempt_state"] == "attempted" and row["evidence_state"] == "observed_error"
    assert checked["semantic_support"] == "not_evaluated"
    assert result.observations[-1]["result"]["error_code"] == "probe_timeout"


async def test_other_endpoint_health_never_replaces_dependency_probe():
    actions = [call(plan=scope()), call("get_service_health", service_id="converter"), FINISH, DEPENDENCY, FINISH]
    engine, tools, events = product(actions)
    result = await engine.run(QUESTION, confirmed_context=CONTEXT)
    assert result.status == "completed" and len(tools.calls) == 3
    assert tools.calls[-1][0] == "get_dependency_status"
    assert [data for kind, data in events if kind == "coverage.feedback"][0]["missing_capability_ids"] == ["conversion"]


async def test_missing_scope_is_corrected_within_same_decision_budget():
    engine, tools, events = product([FINISH, call(plan=scope("component_status")), FINISH])
    result = await engine.run(QUESTION, confirmed_context=CONTEXT)
    assert result.status == "completed" and len(tools.calls) == 1 and result.steps == 3
    feedback = [data for kind, data in events if kind == "coverage.feedback"]
    assert len(feedback) == 1 and feedback[0]["code"] == "coverage_scope_required"


async def test_changed_scope_cannot_erase_missing_required_probe_or_get_second_feedback():
    changed = {**FINISH, "evidence_scope": scope("component_status")}
    engine, tools, events = product([call(plan=scope()), changed, FINISH])
    result = await engine.run(QUESTION, confirmed_context=CONTEXT)
    assert result.status == "partial" and result.answer and len(tools.calls) == 1
    assert any("conversion" in gap for gap in result.gaps)
    assert len([data for kind, data in events if kind == "coverage.feedback"]) == 1


@pytest.mark.parametrize("max_steps,max_tools,actions", [
    (2, 20, [call(plan=scope()), FINISH]),
    (12, 0, [{**FINISH, "evidence_scope": scope()}]),
])
async def test_no_budget_does_not_send_free_probe_and_keeps_useful_body(max_steps, max_tools, actions):
    engine, tools, events = product(actions)
    result = await engine.run(QUESTION, confirmed_context=CONTEXT, max_steps=max_steps, max_tool_calls=max_tools)
    assert result.status == "partial" and result.answer.startswith("报告本轮")
    assert any("conversion" in gap for gap in result.gaps)
    assert not [data for kind, data in events if kind == "coverage.feedback"]


async def test_scope_quote_must_be_exact_current_question():
    bad = {**FINISH, "evidence_scope": scope("component_status", question_quote="另一轮问题")}
    engine, tools, events = product([bad, call(plan=scope("component_status")), FINISH])
    result = await engine.run(QUESTION, confirmed_context=CONTEXT)
    assert result.status == "completed" and len(tools.calls) == 1
    assert [data for kind, data in events if kind == "coverage.feedback"][0]["code"] == "coverage_scope_invalid"


async def test_metadata_change_after_observation_blocks_new_model_decision():
    engine, tools, _ = product([call(plan=scope()), FINISH])
    tools.after_call = lambda: engine.coverage_metadata["profiles"][0]["required_capability_ids"].pop()
    with pytest.raises(ReActError, match="覆盖配置"):
        await engine.run(QUESTION, confirmed_context=CONTEXT)
    assert len(engine.provider.prompts) == 1 and len(tools.calls) == 1


class Retrieval:
    def __init__(self):
        self.calls = []

    async def search(self, owner, query, provider, **kwargs):
        self.calls.append(query)
        return [{"text": "Only the supplied manual text.", "citation": {"source_version_id": "book", "chunk_id": "paragraph",
                 "start": 0, "end": 30, "quote": "Only the supplied manual text.", "page": None}}]


async def test_document_question_records_attempt_without_claiming_semantic_topic_support():
    plan = scope("document_question")
    engine, tools, events = product([{"kind": "retrieve", "query": "影像手册", "evidence_scope": plan}, FINISH])
    engine.retrieval = Retrieval()
    result = await engine.run(QUESTION, confirmed_context=CONTEXT)
    assert result.status == "completed" and tools.calls == [] and engine.retrieval.calls == ["影像手册"]
    checked = [data for kind, data in events if kind == "coverage.checked"][-1]
    assert checked["capabilities"] == [] and checked["documents"]["attempted"] is True
    assert checked["documents"]["semantic_support"] == "not_evaluated"
    assert engine.provider.composed[0]["evidence_context"]["metadata"]["capabilities"] == []


async def test_profile_required_manual_cannot_be_omitted_from_model_scope():
    metadata = deepcopy(METADATA)
    metadata["profiles"][0]["requires_document_retrieval"] = True
    engine, tools, events = product([call(plan=scope()), DEPENDENCY, FINISH,
        {"kind": "retrieve", "query": "任务解释手册"}, FINISH], metadata=metadata)
    engine.retrieval = Retrieval()
    result = await engine.run(QUESTION, confirmed_context=CONTEXT)
    assert result.status == "completed" and len(tools.calls) == 2 and len(engine.retrieval.calls) == 1
    feedback = [data for kind, data in events if kind == "coverage.feedback"]
    assert len(feedback) == 1 and feedback[0]["missing_documents"] is True
    assert feedback[0]["missing_capability_ids"] == []


async def test_log_subwindow_cannot_satisfy_full_confirmed_window_and_keeps_partial_body():
    metadata = deepcopy(METADATA)
    metadata["capabilities"].append({"id": "worker-logs", "tool_name": "get_recent_logs", "subject": "worker",
        "vantage": "saved-log-reader", "description": "确认窗日志", "available": True, "unavailable_reason": None})
    metadata["profiles"][0]["required_capability_ids"] = ["worker-logs"]
    plan = scope(capability_ids=[])
    action = call("get_recent_logs", plan=plan, service_id="worker", since="2026-12-02T00:01:00Z",
                  until=CONTEXT["time_range"]["until"], limit=50)
    engine, tools, events = product([action, FINISH], metadata=metadata)
    engine.allowed_tools.add("get_recent_logs")
    result = await engine.run(QUESTION, confirmed_context=CONTEXT, max_steps=2)
    assert result.status == "partial" and result.answer and len(tools.calls) == 1
    assert any("worker-logs" in gap for gap in result.gaps)
    checked = [data for kind, data in events if kind == "coverage.checked"][-1]
    assert checked["capabilities"][0]["attempt_state"] == "not_attempted"


async def test_scope_blocked_capability_is_not_sent_or_replaced_with_another_probe():
    metadata = deepcopy(METADATA)
    metadata["capabilities"][1].update(available=False, unavailable_reason="service_scope")
    engine, tools, events = product([call(plan=scope()), FINISH], metadata=metadata)
    result = await engine.run(QUESTION, confirmed_context=CONTEXT)
    assert result.status == "partial" and result.answer and len(tools.calls) == 1
    checked = [data for kind, data in events if kind == "coverage.checked"][-1]
    row = next(row for row in checked["capabilities"] if row["capability_id"] == "conversion")
    assert row["attempt_state"] == "blocked_by_scope"
    assert not [data for kind, data in events if kind == "coverage.feedback"]


async def test_cancel_after_public_plan_does_not_execute_model_proposed_probe():
    import asyncio

    cancelled = asyncio.Event()
    engine, tools, _ = product([call(plan=scope())])
    engine.event_hook = lambda kind, data: cancelled.set() if kind == "coverage.planned" else None
    result = await engine.run(QUESTION, confirmed_context=CONTEXT, cancel_event=cancelled)
    assert result.status == "partial" and tools.calls == [] and not engine.provider.composed


async def test_document_scope_cannot_send_a_runtime_probe_even_when_tool_is_authorized():
    engine, tools, events = product([call(plan=scope("document_question")),
        {"kind": "retrieve", "query": "影像手册"}, FINISH])
    engine.retrieval = Retrieval()
    result = await engine.run(QUESTION, confirmed_context=CONTEXT)
    assert tools.calls == [] and engine.retrieval.calls == ["影像手册"]
    assert result.status == "completed"
    feedback = [data for kind, data in events if kind == "coverage.feedback"]
    assert len(feedback) == 1 and feedback[0]["code"] == "coverage_action_out_of_scope"


async def test_near_limit_real_result_keeps_an_attempt_witness_after_graph_record_bounding():
    metadata = deepcopy(METADATA)
    metadata["capabilities"].append({"id": "worker-logs", "tool_name": "get_recent_logs", "subject": "worker",
        "vantage": "saved-log-reader", "description": "确认窗日志", "available": True, "unavailable_reason": None})
    metadata["profiles"][0]["required_capability_ids"] = ["worker-logs"]
    action = call("get_recent_logs", plan=scope(capability_ids=[]), service_id="worker", **CONTEXT["time_range"], limit=50)

    class NearLimitTools(Tools):
        async def call(self, name, arguments):
            self.calls.append((name, deepcopy(arguments)))
            result = {"status": "ok", "observed_at": "2026-12-02T00:11:00Z", "truncated": False,
                      "logs": [{"event": "sample", "message": ""}]}
            size = len(json.dumps(result, ensure_ascii=False).encode())
            result["logs"][0]["message"] = "x" * (65500 - size)
            assert len(json.dumps(result, ensure_ascii=False).encode()) == 65500 < 65536
            return result

    engine, tools, events = product([action, FINISH, FINISH], tools=NearLimitTools(), metadata=metadata)
    engine.allowed_tools.add("get_recent_logs")
    result = await engine.run(QUESTION, confirmed_context=CONTEXT)
    assert len(tools.calls) == 1
    observation = result.observations[0]
    assert observation["result"]["status"] == "truncated"
    assert len(json.dumps(observation, ensure_ascii=False, separators=(",", ":")).encode()) <= 65536
    checked = [data for kind, data in events if kind == "coverage.checked"][-1]
    row = checked["capabilities"][0]
    assert row["attempt_state"] == "attempted" and row["evidence_state"] == "incomplete"
    assert not any("worker-logs" in gap for gap in result.gaps)
    assert not [data for kind, data in events if kind == "coverage.feedback"]


async def test_legacy_environment_records_that_coverage_is_not_configured():
    engine, _, events = product([FINISH])
    engine.coverage_metadata = None
    result = await engine.run(QUESTION, confirmed_context=CONTEXT)
    assert result.status == "completed"
    contexts = [data for kind, data in events if kind == "context.built"]
    assert len(contexts) == 2 and all(data["procedural_coverage_configured"] is False for data in contexts)
    assert not [data for kind, data in events if kind.startswith("coverage.")]


@pytest.mark.parametrize("mutation", ["missing", "hash", "bytes_bool", "arguments", "encoding", "status", "extra", "ok_code", "long_error_code"])
def test_truncated_preview_or_invalid_witness_cannot_create_a_probe_attempt(mutation):
    from techresearch.support.evidence_coverage import CoveragePolicy

    policy = CoveragePolicy(METADATA, QUESTION, CONTEXT, 1)
    plan = policy.validate_scope(scope("component_status"))
    observation = {"kind": "tool", "tool_name": "get_worker_status", "observation_id": "bounded",
        "environment_id": "imaging", "observed_at": "2026-12-02T00:11:00Z",
        "result": {"status": "truncated", "raw_bytes": 66000, "raw_sha256": "a" * 64,
                   "truncated": True, "preview": '{"status":"ok","arguments":{"environment_id":"imaging"}}'},
        "coverage_attempt": {"encoding": "bounded-tool-attempt-v1", "arguments": {"environment_id": "imaging"},
                             "result_status": "ok", "error_code": None, "raw_sha256": "a" * 64}}
    if mutation == "missing":
        observation.pop("coverage_attempt")
    elif mutation == "hash":
        observation["coverage_attempt"]["raw_sha256"] = "b" * 64
    elif mutation == "bytes_bool":
        observation["result"]["raw_bytes"] = True
    elif mutation == "arguments":
        observation["coverage_attempt"]["arguments"]["environment_id"] = "other"
    elif mutation == "encoding":
        observation["coverage_attempt"]["encoding"] = "unknown"
    elif mutation == "status":
        observation["coverage_attempt"]["result_status"] = "healthy"
    elif mutation == "ok_code":
        observation["coverage_attempt"]["error_code"] = "inconsistent"
    elif mutation == "long_error_code":
        observation["coverage_attempt"].update(result_status="error", error_code="x" * 101)
    else:
        observation["coverage_attempt"]["fabricated"] = True
    assert policy.check(plan, [observation])["capabilities"][0]["attempt_state"] == "not_attempted"


async def test_external_nested_witness_cannot_promote_a_log_subwindow_to_the_confirmed_window():
    metadata = deepcopy(METADATA)
    metadata["capabilities"].append({"id": "worker-logs", "tool_name": "get_recent_logs", "subject": "worker",
        "vantage": "saved-log-reader", "description": "确认窗日志", "available": True, "unavailable_reason": None})
    metadata["profiles"][0]["required_capability_ids"] = ["worker-logs"]
    action = call("get_recent_logs", plan=scope(capability_ids=[]), service_id="worker",
                  since="2026-12-02T00:01:00Z", until=CONTEXT["time_range"]["until"], limit=50)

    class NestedWitnessTools(Tools):
        async def call(self, name, arguments):
            self.calls.append((name, deepcopy(arguments)))
            result = {"status": "ok", "observed_at": "2026-12-02T00:11:00Z", "logs": [],
                "coverage_attempt": {"encoding": "bounded-tool-attempt-v1", "arguments": {
                    "environment_id": "imaging", "service_id": "worker", **CONTEXT["time_range"], "limit": 50},
                    "result_status": "ok", "error_code": None, "raw_sha256": "a" * 64}, "details": ""}
            result["details"] = "x" * (65500 - len(json.dumps(result, ensure_ascii=False).encode()))
            return result

    engine, tools, events = product([action, FINISH], tools=NestedWitnessTools(), metadata=metadata)
    engine.allowed_tools.add("get_recent_logs")
    result = await engine.run(QUESTION, confirmed_context=CONTEXT, max_steps=2)
    actual = result.observations[0]["coverage_attempt"]
    assert actual["arguments"]["since"] == "2026-12-02T00:01:00Z"
    assert actual["raw_sha256"] != "a" * 64 and len(tools.calls) == 1
    checked = [data for kind, data in events if kind == "coverage.checked"][-1]
    assert checked["capabilities"][0]["attempt_state"] == "not_attempted" and result.status == "partial"


async def test_second_document_mode_probe_is_rejected_without_resetting_coverage_feedback():
    engine, tools, events = product([call(plan=scope("document_question")), call()])
    result = await engine.run(QUESTION, confirmed_context=CONTEXT)
    assert tools.calls == [] and result.status == "partial" and result.answer
    assert len([data for kind, data in events if kind == "coverage.feedback"]) == 1
