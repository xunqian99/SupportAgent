"""Single scoped reads run through the graph's normal observation and evidence path."""

import asyncio

import pytest
from langgraph.checkpoint.memory import InMemorySaver

from techresearch.config import Settings
from techresearch.support.agent import ReActError, SupportReActEngine
from techresearch.support.diagnostic_contracts import tool_schemas
from techresearch.support.graph import build_support_graph

from .test_s4_evidence_coverage import CONTEXT, METADATA, Counter, Provider
from .test_s4_status_query import API, SERVICE, STAMP, WORKER

QUESTION = "检查当前服务健康状态"
CLARIFY = {"kind": "clarify", "question": "请核对环境。"}


class Probe:
    def __init__(self, **changes):
        self.schemas = tool_schemas()
        self.calls = []
        self.result = {"status": "ok", "observed_at": STAMP, "reachable": True, "attempts": 1, **changes}

    async def call_bounded(self, name, arguments, *, max_attempts):
        self.calls.append((name, arguments, max_attempts))
        return self.result


def product(**changes):
    agent = SupportReActEngine(Provider([CLARIFY]), None, Probe(**changes), counter=Counter(),
                               owner_id="owner", allowed_tools={SERVICE, WORKER})
    agent.status_shortcut = True
    return agent


async def test_authorized_single_check_charges_one_attempt_no_model_and_preserves_evidence():
    agent, events = product(), []
    result = await agent.run(QUESTION, confirmed_context=API, max_steps=1,
                             event_hook=lambda kind, payload: events.append(kind))
    assert result.status == "completed" and not result.gaps
    assert agent.tools.calls == [(SERVICE, API, 1)]
    assert not agent.provider.prompts and not agent.provider.composed
    assert result.tool_calls == 1 and result.steps == 0
    assert STAMP in result.answer and "API 服务可达 [O1]" in result.answer
    assert result.citations[0]["observation_id"] == result.observations[0]["observation_id"]
    assert events == ["observation.recorded", "tool.completed", "evidence.checked"]


async def test_error_and_invalid_time_cannot_certify_service_health():
    for changes, cited in [
        ({"status": "error", "error_code": "probe_timeout"}, True),
        ({"observed_at": "invalid"}, False),
        ({"reachable": None}, True),
    ]:
        agent = product(**changes)
        result = await agent.run(QUESTION, confirmed_context=API)
        assert result.status == "partial" and result.gaps
        assert "可达" not in result.answer and bool(result.citations) == cited
        assert len(agent.tools.calls) == 1 and not agent.provider.prompts


async def test_ambiguous_scope_policy_history_and_no_budget_stay_with_planner():
    for changes in [
        {"question": "服务现在的健康状态如何，为什么超时？"},
        {"confirmed_context": {}}, {"provided_evidence": {"note": "历史采样"}}, {"max_tool_calls": 0},
        {"question": "检查 worker 当前状态", "confirmed_context": CONTEXT},
        {"disabled": True}, {"revoked": True}, {"schema_changed": True},
    ]:
        agent = product()
        if changes.pop("disabled", False):
            agent.status_shortcut = False
        if changes.pop("revoked", False):
            agent.allowed_tools.remove(SERVICE)
        if changes.pop("schema_changed", False):
            agent.tools.schemas.pop(SERVICE)
        if changes.get("confirmed_context") == CONTEXT:
            agent.coverage_metadata = METADATA
        result = await agent.run(**{"question": QUESTION, "confirmed_context": API, **changes})
        assert result.status == "awaiting_input" and not agent.tools.calls
        assert len(agent.provider.prompts) == 1


async def test_cancelled_status_never_publishes_an_answer():
    agent = product()
    cancelled = asyncio.Event()
    cancelled.set()
    result = await agent.run(QUESTION, confirmed_context=API, cancel_event=cancelled)
    assert result.answer is None and not agent.tools.calls and not agent.provider.prompts
    cancelled.clear()
    result = await agent.run(QUESTION, confirmed_context=API, cancel_event=cancelled,
                             event_hook=lambda kind, data: cancelled.set() if kind == "tool.completed" else None)
    assert len(agent.tools.calls) == 1 and result.answer is None


async def test_recovery_keeps_the_selected_route_and_observation_but_rechecks_tool_access():
    for revoke in (True, False):
        agent, memory = product(), InMemorySaver()
        config = {"configurable": {"thread_id": "status-test"}}
        graph = build_support_graph(agent, checkpointer=memory)
        first = await graph.ainvoke({"question": QUESTION, "confirmed_context": API}, config,
                                    interrupt_after=["validate_action" if revoke else "persist_observation"])
        assert first["status_action"]["tool_name"] == SERVICE
        agent.status_shortcut = False
        resumed = build_support_graph(agent, checkpointer=memory)
        if revoke:
            agent.allowed_tools.remove(SERVICE)
            with pytest.raises(ReActError):
                await resumed.ainvoke(None, config)
            assert not agent.tools.calls
        else:
            final = (await resumed.ainvoke(None, config))["result"]
            assert final["status"] == "completed" and len(agent.tools.calls) == 1
            assert final["observations"] == first["observations"]
        assert not agent.provider.prompts and not agent.provider.composed


async def test_reserved_status_read_without_saved_observation_is_not_sent_again():
    class Dispatcher:
        async def snapshot(self):
            return {"max_decisions": 12, "max_tool_calls": 20, "tool_calls": 1, "decision_calls": 0}

        async def invoke(self, *args, **kwargs):
            raise AssertionError("a previous attempt may already have dispatched this read")

    agent = product()
    agent.dispatcher = Dispatcher()
    result = await agent.run(QUESTION, confirmed_context=API)
    assert result.status == "partial" and result.tool_calls == 1
    assert not result.citations and not result.observations and not agent.tools.calls
    assert "未重复" in result.answer and result.gaps


def test_worker_default_and_legacy_engine_opt_in(monkeypatch):
    monkeypatch.delenv("SUPPORT_STATUS_SHORTCUT", raising=False)
    assert Settings(_env_file=None).support_status_shortcut is True
    assert not SupportReActEngine(None, None, None, owner_id="owner").status_shortcut
    monkeypatch.setenv("SUPPORT_STATUS_SHORTCUT", "false")
    assert not Settings(_env_file=None).support_status_shortcut
