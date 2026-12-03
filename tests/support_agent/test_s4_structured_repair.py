"""One explicit, budgeted structured-response correction in the real graph.

Providers below are controlled fixtures. The PG cases exercise only the existing
research_test journal/checkpoint/ledger boundary; they never contact a model.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from copy import deepcopy
from uuid import uuid4

import pytest
from langgraph.checkpoint.base import empty_checkpoint
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.errors import NodeCancelledError
from sqlalchemy import select

from techresearch.providers import (
    ProviderError,
    StructuredResponseError,
    parse_json_response,
    structured_chat_messages,
)
from techresearch.storage import SupportCallReservation, SupportGraphOperation, SupportRun
from techresearch.support.agent import AgentAction, ReActError, SupportReActEngine
from techresearch.support.checkpoints import (
    CheckpointCompatibilityError,
    SupportGraphJournal,
    SupportGraphPersistence,
    SupportGraphSaver,
)
from techresearch.support.errors import CallStorageUnavailable, StructuredRepairOutcomeUnknown
from techresearch.support.events import EventConflict, SupportEventStore
from techresearch.support.graph import build_support_graph
from techresearch.support.runtime import SupportRunRuntime

from .recovery_fixture import expire_run

PRIVATE_OUTPUT = "private-invalid-answer-never-replayed-or-persisted"
QUESTION = "任务没有结果，请检查当前状态。"
CLARIFY = {"kind": "clarify", "question": "请提供任务 ID。"}
FINISH = {"kind": "finish", "answer": "目前证据不足以确定唯一原因。"}


def structured_error():
    try:
        parse_json_response(PRIVATE_OUTPUT, AgentAction)
    except StructuredResponseError as error:
        return error
    raise AssertionError("the malformed fixture must fail schema parsing")


class Provider:
    def __init__(self, outcomes):
        self.outcomes = iter(outcomes)
        self.requests = []
        self.stream_requests = []

    async def generate(self, system, prompt, schema):
        self.requests.append(structured_chat_messages(system, prompt, schema))
        outcome = next(self.outcomes)
        if isinstance(outcome, BaseException):
            raise outcome
        return schema.model_validate(outcome)

    async def stream_text(self, system, prompt):
        self.stream_requests.append(json.loads(prompt))
        yield "明确标记的测试回答。"


class Retrieval:
    def __init__(self):
        self.calls = []

    async def search(self, owner, query, provider, **kwargs):
        self.calls.append((owner, query))
        return []


class Tools:
    schemas = {"get_worker_status": {"type": "object", "properties": {}}}

    def __init__(self):
        self.calls = []

    async def call(self, name, arguments):
        self.calls.append((name, arguments))
        return {"status": "ok", "observed_at": "2026-11-30T00:00:00Z"}


class Dispatcher:
    """Component-only call accounting, not a substitute for PG admission tests."""

    def __init__(self, *, repair_error=None):
        self.calls = []
        self.repair_error = repair_error

    async def snapshot(self):
        return {
            "decision_calls": sum(row["category"] == "decide" for row in self.calls),
            "tool_calls": sum(row["category"] in {"mcp", "retrieve"} for row in self.calls),
            "max_decisions": 12,
            "max_tool_calls": 20,
        }

    async def _call(self, category, key, request, work, *, repair=False, result_status=None):
        row = {"category": category, "key": key, "request": deepcopy(request),
               "repair": repair, "status": "reserved"}
        self.calls.append(row)
        if repair and self.repair_error is not None:
            raise self.repair_error
        try:
            result = await work()
        except Exception:
            row["status"] = "failed"
            raise
        row["status"] = result_status(result) if result_status is not None else "succeeded"
        return result

    async def invoke(self, category, key, request, work, *, cancel_event=None, result_status=None):
        return await self._call(category, key, request, work, result_status=result_status)

    async def invoke_repair(self, key, request, work, *, cancel_event=None):
        return await self._call("decide", key, request, work, repair=True)


def initial(**changes):
    return {
        "question": QUESTION,
        "messages": [{"role": "user", "content": "此前任务一直等待。", "message_id": "previous-user"}],
        "confirmed_context": {"environment_id": "test-lab", "service_id": "worker"},
        "context_revision": 3,
        "max_steps": 12,
        "max_tool_calls": 20,
        **changes,
    }


def graph_config():
    return {"configurable": {"thread_id": "structured-repair"}, "recursion_limit": 150}


def product(counter, outcomes, *, owner="owner", persistence=None, dispatcher=None):
    provider, retrieval, tools = Provider(outcomes), Retrieval(), Tools()
    engine = SupportReActEngine(
        provider, retrieval, tools, owner_id=owner,
        allowed_tools={"get_worker_status"}, counter=counter, persistence=persistence,
    )
    engine.dispatcher = dispatcher
    return engine


def prompt(request):
    return json.loads(request[1]["content"])


def fingerprint(messages):
    content = json.dumps(messages, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


@pytest.mark.asyncio
async def test_structured_error_gets_one_new_budgeted_decision_and_exact_context_hash(support_sizing_counter):
    error, dispatcher, events = structured_error(), Dispatcher(), []
    engine = product(support_sizing_counter, [error, FINISH], dispatcher=dispatcher)
    result = await build_support_graph(engine, event_hook=lambda kind, data: events.append((kind, data))).ainvoke(initial())

    assert result["result"]["status"] == "completed"
    assert result["result"]["steps"] == 2 and result["result"]["tool_calls"] == 0
    assert result["repair_used"] is True and result["decision_error"] is None
    assert [(row["category"], row["key"], row["repair"], row["status"]) for row in dispatcher.calls] == [
        ("decide", "decide:1", False, "failed"),
        ("decide", "decide:2", True, "succeeded"),
        ("compose", "compose.result:2", False, "succeeded"),
    ]
    first, second = map(prompt, engine.provider.requests)
    assert not first.get("correction")
    assert second["correction"] == {
        "code": "structured_response_invalid", "failed_step": 1,
        "failed_request_sha256": fingerprint(engine.provider.requests[0]),
        "diagnostics": error.diagnostics,
    }
    for key in ("question", "confirmed_context", "context_revision", "messages", "history_summary", "observations", "limits"):
        assert first[key] == second[key]
    assert [first["step"], second["step"]] == [1, 2]
    contexts = [data for kind, data in events if kind == "context.built"]
    assert [row["request_sha256"] for row in contexts[:2]] == [fingerprint(row) for row in engine.provider.requests]
    assert contexts[0]["request_sha256"] != contexts[1]["request_sha256"]
    errors = [data for kind, data in events if kind == "decision.structured_error"]
    assert errors == [{"step": 1, "request_sha256": fingerprint(engine.provider.requests[0]), "diagnostics": error.diagnostics}]
    assert [data["kind"] for kind, data in events if kind == "decision"] == ["finish"]
    assert len(engine.provider.stream_requests) == 1
    assert not engine.retrieval.calls and not engine.tools.calls
    assert PRIVATE_OUTPUT not in json.dumps([result, events, engine.provider.requests], ensure_ascii=False)


@pytest.mark.asyncio
async def test_structured_error_at_last_step_stops_without_repair_or_compose(support_sizing_counter):
    dispatcher = Dispatcher()
    engine = product(support_sizing_counter, [structured_error()], dispatcher=dispatcher)
    result = await build_support_graph(engine).ainvoke(initial(max_steps=1))
    assert result["result"]["status"] == "partial" and result["result"]["steps"] == 1
    assert result.get("action") is None
    assert len(engine.provider.requests) == 1 and not engine.provider.stream_requests
    assert not any(row["repair"] for row in dispatcher.calls)
    assert any("结构化" in gap for gap in result["result"]["gaps"])


@pytest.mark.asyncio
async def test_second_structured_error_stops_instead_of_starting_a_third_decision(support_sizing_counter):
    dispatcher, events = Dispatcher(), []
    engine = product(support_sizing_counter, [structured_error(), structured_error()], dispatcher=dispatcher)
    result = await build_support_graph(engine, event_hook=lambda kind, data: events.append((kind, data))).ainvoke(initial())
    assert result["result"]["status"] == "partial" and result["result"]["steps"] == 2
    assert result["repair_used"] is True and result.get("action") is None
    assert len(engine.provider.requests) == 2 and not engine.provider.stream_requests
    assert [row["repair"] for row in dispatcher.calls] == [False, True]
    assert [row["status"] for row in dispatcher.calls] == ["failed", "failed"]
    assert len([1 for kind, _ in events if kind == "decision.structured_error"]) == 2
    assert any("结构化" in gap for gap in result["result"]["gaps"])


@pytest.mark.asyncio
async def test_repair_can_use_the_last_available_step_and_finish(support_sizing_counter):
    engine = product(support_sizing_counter, [structured_error(), FINISH])
    result = await build_support_graph(engine).ainvoke(initial(max_steps=2))
    assert result["result"]["status"] == "completed" and result["result"]["steps"] == 2
    assert len(engine.provider.requests) == 2 and len(engine.provider.stream_requests) == 1


@pytest.mark.asyncio
async def test_repair_can_clarify_without_entering_answer_stream(support_sizing_counter):
    engine = product(support_sizing_counter, [structured_error(), CLARIFY])
    result = await build_support_graph(engine).ainvoke(initial())
    assert result["result"]["status"] == "awaiting_input"
    assert result["result"]["question"] == CLARIFY["question"]
    assert result["result"]["steps"] == 2 and not engine.provider.stream_requests


@pytest.mark.asyncio
async def test_repair_preserves_observations_already_collected(support_sizing_counter):
    engine = product(support_sizing_counter, [
        {"kind": "call_tool", "tool_name": "get_worker_status", "arguments": {}},
        structured_error(), CLARIFY,
    ])
    result = await build_support_graph(engine).ainvoke(initial())
    before, repaired = map(prompt, engine.provider.requests[1:])
    assert before["observations"] == repaired["observations"]
    assert before["observations"][0]["tool_name"] == "get_worker_status"
    assert len(engine.tools.calls) == result["result"]["tool_calls"] == 1
    assert repaired["correction"]["failed_step"] == 2


@pytest.mark.asyncio
async def test_successful_repair_stays_used_after_checkpoint_resume(support_sizing_counter):
    saver = InMemorySaver()
    first = product(support_sizing_counter, [structured_error(), {"kind": "retrieve", "query": "worker 手册"}])
    graph = build_support_graph(first, checkpointer=saver)
    await graph.ainvoke(initial(), graph_config(), interrupt_after=["persist_observation"], durability="sync")
    saved = await graph.aget_state(graph_config())
    assert saved.values["repair_used"] is True and saved.values["decision_error"] is None
    assert saved.values["steps"] == 2

    second = product(support_sizing_counter, [structured_error()])
    result = await build_support_graph(second, checkpointer=saver).ainvoke(None, graph_config(), durability="sync")
    assert result["result"]["status"] == "partial" and result["result"]["steps"] == 3
    assert result["repair_used"] is True and len(second.provider.requests) == 1
    assert not prompt(second.provider.requests[0]).get("correction")
    assert any("结构化" in gap for gap in result["result"]["gaps"])


@pytest.mark.asyncio
@pytest.mark.parametrize("at_repair", [False, True])
@pytest.mark.parametrize("failure", [ProviderError, asyncio.CancelledError, EventConflict, CallStorageUnavailable])
async def test_non_structured_failures_propagate_without_another_correction(support_sizing_counter, at_repair, failure):
    error = failure() if failure is CallStorageUnavailable else failure("explicit non-structured fixture")
    outcomes = [structured_error(), error] if at_repair else [error]
    engine = product(support_sizing_counter, outcomes)
    expected = NodeCancelledError if failure is asyncio.CancelledError else failure
    with pytest.raises(expected) as caught:
        await build_support_graph(engine).ainvoke(initial())
    if failure is asyncio.CancelledError:
        assert caught.value.__cause__ is error
        assert caught.value.__cause__.args == ("explicit non-structured fixture",)
    else:
        assert caught.value is error
    assert len(engine.provider.requests) == (2 if at_repair else 1)
    assert not engine.provider.stream_requests and not engine.tools.calls


@pytest.mark.asyncio
async def test_unknown_repair_outcome_is_partial_and_does_not_send_a_provider_request(support_sizing_counter):
    dispatcher = Dispatcher(repair_error=StructuredRepairOutcomeUnknown())
    engine = product(support_sizing_counter, [structured_error()], dispatcher=dispatcher)
    result = await build_support_graph(engine).ainvoke(initial())
    assert result["result"]["status"] == "partial"
    assert len(engine.provider.requests) == 1 and not engine.provider.stream_requests
    gaps = " ".join(result["result"]["gaps"])
    assert "纠错" in gaps and "未知" in gaps


@pytest.mark.asyncio
async def test_valid_but_unauthorized_action_never_gets_a_structured_correction(support_sizing_counter):
    dispatcher = Dispatcher()
    engine = product(support_sizing_counter, [
        {"kind": "call_tool", "tool_name": "check_database_connection", "arguments": {}},
    ], dispatcher=dispatcher)
    with pytest.raises(ReActError, match="只允许"):
        await build_support_graph(engine).ainvoke(initial())
    assert len(engine.provider.requests) == 1 and not engine.tools.calls
    assert not any(row["repair"] for row in dispatcher.calls)


class CheckpointWindowCrash(BaseException):
    """A controlled process-loss boundary, never caught as a product failure."""


@pytest.fixture
def repair_run(session_factory, users):
    store = SupportEventStore(session_factory)
    created = store.append_user_message(users[0], "结构化纠错恢复", QUESTION, uuid4().hex)
    runtime = SupportRunRuntime(session_factory)
    claim = runtime.claim(users[0], created["run_id"])
    return runtime, store, claim


def durable_product(sessions, claim, counter, outcomes):
    return product(counter, outcomes, owner=claim.owner_id,
                   persistence=SupportGraphPersistence(sessions, claim))


def persisted(sessions, run_id):
    with sessions() as session:
        run = session.get(SupportRun, run_id)
        rows = list(session.scalars(select(SupportCallReservation).where(
            SupportCallReservation.run_id == run_id,
        ).order_by(SupportCallReservation.reserved_at, SupportCallReservation.id)))
        operations = list(session.scalars(select(SupportGraphOperation).where(
            SupportGraphOperation.run_id == run_id,
        )))
        return run, rows, {row.operation_key: deepcopy(row.result) for row in operations}


@pytest.mark.parametrize("old_version", ["support-graph-v2", "support-graph-v3"])
def test_old_checkpoint_is_rejected_without_resetting_its_saved_state(session_factory, repair_run, old_version):
    _, store, claim = repair_run
    checkpoint = empty_checkpoint()
    checkpoint["channel_values"] = {"question": QUESTION, "steps": 1}
    checkpoint["channel_versions"] = {"question": 1, "steps": 1}
    with SupportGraphSaver(session_factory, claim) as saver:
        saver.put(saver.config, checkpoint, {"source": "input", "step": 0}, checkpoint["channel_versions"])
    with session_factory.begin() as session:
        run = session.get(SupportRun, claim.run_id)
        run.graph_version = old_version
        original = (run.graph_thread_id, run.graph_checkpoint_id, run.graph_version, run.status)
    events_before = store.events_after(claim.owner_id, claim.run_id)

    with SupportGraphSaver(session_factory, claim) as saver:
        with pytest.raises(CheckpointCompatibilityError):
            saver.get_tuple(saver.config)

    with session_factory() as session:
        run = session.get(SupportRun, claim.run_id)
        assert (run.graph_thread_id, run.graph_checkpoint_id, run.graph_version, run.status) == original
    assert store.events_after(claim.owner_id, claim.run_id) == events_before


@pytest.mark.asyncio
@pytest.mark.parametrize("crash_key", ["decide:1", "decide:2"])
async def test_pg_committed_error_or_repair_replays_before_checkpoint_without_resending(
    session_factory, repair_run, support_sizing_counter, monkeypatch, crash_key,
):
    runtime, store, claim = repair_run
    first = durable_product(session_factory, claim, support_sizing_counter, [structured_error(), CLARIFY])
    original = SupportGraphJournal.commit

    def committed_then_crash(self, key, *args):
        accepted = original(self, key, *args)
        if key == crash_key:
            raise CheckpointWindowCrash()
        return accepted

    monkeypatch.setattr(SupportGraphJournal, "commit", committed_then_crash)
    with pytest.raises(CheckpointWindowCrash):
        await first.run(QUESTION)
    before, calls_before, operations_before = persisted(session_factory, claim.run_id)
    assert before.status == "running"
    assert operations_before["decide:1"]["outcome"] == "structured_error"
    assert operations_before["decide:1"]["error"] == structured_error().diagnostics
    assert len(first.provider.requests) == (1 if crash_key == "decide:1" else 2)
    assert [row.status for row in calls_before] == (["failed"] if crash_key == "decide:1" else ["failed", "succeeded"])

    monkeypatch.setattr(SupportGraphJournal, "commit", original)
    expire_run(session_factory, claim.run_id)
    replacement = runtime.claim(claim.owner_id, claim.run_id)
    second = durable_product(session_factory, replacement, support_sizing_counter,
                             [CLARIFY] if crash_key == "decide:1" else [])
    result = await runtime.execute(replacement, second, QUESTION)
    run, calls, operations = persisted(session_factory, claim.run_id)
    assert replacement.attempt == 2 and result.status == "awaiting_input" and result.steps == 2
    assert run.decision_calls == 2 and run.tool_calls == 0
    assert [row.status for row in calls] == ["failed", "succeeded"]
    assert len(second.provider.requests) == (1 if crash_key == "decide:1" else 0)
    assert operations["decide:2"] == AgentAction.model_validate(CLARIFY).model_dump()
    events = store.events_after(claim.owner_id, claim.run_id)
    assert [row["type"] for row in events].count("decision.structured_error") == 1
    assert [row["type"] for row in events].count("decision") == 1
    assert [row["type"] for row in events].count("context.built") == 2
    assert PRIVATE_OUTPUT not in json.dumps([operations, events], ensure_ascii=False)


@pytest.mark.asyncio
async def test_pg_sent_repair_without_committed_result_stops_unknown_across_attempts(
    session_factory, repair_run, support_sizing_counter, monkeypatch,
):
    runtime, store, claim = repair_run
    first = durable_product(session_factory, claim, support_sizing_counter, [structured_error(), CLARIFY])
    original = SupportGraphJournal.commit

    def crash_before_repair_commit(self, key, *args):
        if key == "decide:2":
            raise CheckpointWindowCrash()
        return original(self, key, *args)

    monkeypatch.setattr(SupportGraphJournal, "commit", crash_before_repair_commit)
    with pytest.raises(CheckpointWindowCrash):
        await first.run(QUESTION)
    _, calls_before, operations_before = persisted(session_factory, claim.run_id)
    assert len(first.provider.requests) == 2
    assert [row.status for row in calls_before] == ["failed", "succeeded"]
    assert "decide:2" not in operations_before

    monkeypatch.setattr(SupportGraphJournal, "commit", original)
    expire_run(session_factory, claim.run_id)
    replacement = runtime.claim(claim.owner_id, claim.run_id)
    second = durable_product(session_factory, replacement, support_sizing_counter, [])
    result = await runtime.execute(replacement, second, QUESTION)
    run, calls, _ = persisted(session_factory, claim.run_id)
    assert result.status == run.status == "partial"
    assert not second.provider.requests and not second.provider.stream_requests
    assert len(calls) == run.decision_calls == 2 and run.tool_calls == 0
    gaps = " ".join(result.gaps)
    assert "纠错" in gaps and "未知" in gaps
    events = store.events_after(claim.owner_id, claim.run_id)
    assert [row["type"] for row in events].count("decision.structured_error") == 1
    assert not any(row["type"] == "decision" for row in events)

