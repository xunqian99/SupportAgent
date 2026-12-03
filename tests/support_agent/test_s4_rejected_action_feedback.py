"""The model sees a rejected action once, within the original decision budget."""

from copy import deepcopy

import pytest
from langgraph.checkpoint.memory import InMemorySaver

from techresearch.support.agent import ReActError
from techresearch.support.context_budget import ContextBuilder
from techresearch.support.graph import build_support_graph

from .test_s4_research_progress import QUERY, Retrieval, initial, invocation, product


async def test_model_can_choose_finish_after_rejected_query_without_second_search(support_sizing_counter):
    retrieval, events = Retrieval(), []
    engine = product(support_sizing_counter, [
        {"kind": "retrieve", "query": QUERY}, {"kind": "retrieve", "query": QUERY},
        {"kind": "finish", "answer": "根据已保存的资料说明检查方法和局限。"},
    ], retrieval=retrieval)
    result = await build_support_graph(engine, event_hook=lambda name, value: events.append((name, deepcopy(value)))).ainvoke(initial(), invocation("rejected"))
    assert result["result"]["status"] == "completed"
    assert len(retrieval.calls) == 1 and len(engine.provider.prompts) == 3
    feedback = engine.provider.prompts[2]["action_feedback"]
    assert feedback == {"code": "repeated_retrieval", "failed_step": 2, "query": QUERY,
                        "observation_id": result["result"]["observations"][0]["observation_id"]}
    assert [value for name, value in events if name == "decision.rejected"] == [feedback]
    assert result["repeat_feedback_used"] is True and result["action_feedback"] is None
    for prompt in engine.provider.prompts:
        assert prompt["limits"]["max_steps"] == 12
        assert prompt["limits"]["max_tool_calls"] == 20
    assert [prompt["limits"]["document_retrieval"]["returned_candidate_count"]
            for prompt in engine.provider.prompts] == [0, 1, 1]


async def test_rejection_checkpoint_keeps_once_only_feedback_and_cannot_requery(support_sizing_counter):
    saver, retrieval = InMemorySaver(), Retrieval()
    engine = product(support_sizing_counter, [{"kind": "retrieve", "query": QUERY}], retrieval=retrieval, repeat_last=True)
    graph = build_support_graph(engine, checkpointer=saver)
    config = invocation("feedback-replay")
    await graph.ainvoke(initial(), config, interrupt_after=["validate_action"], durability="sync")
    paused = await graph.ainvoke(None, config, interrupt_after=["validate_action"], durability="sync")
    assert paused.get("repeat_feedback_used") is True and paused.get("action_feedback")
    engine2 = product(support_sizing_counter, [{"kind": "retrieve", "query": QUERY}], retrieval=retrieval, repeat_last=True)
    result = await build_support_graph(engine2, checkpointer=saver).ainvoke(None, config, durability="sync")
    assert result["result"]["status"] == "partial" and result["result"]["steps"] == 3
    assert len(retrieval.calls) == 1 and len(engine2.provider.prompts) == 1


async def test_exhausted_decision_budget_stops_without_feedback_call(support_sizing_counter):
    engine = product(support_sizing_counter, [{"kind": "retrieve", "query": QUERY}], repeat_last=True)
    state = {**initial(), "max_steps": 2}
    result = await build_support_graph(engine).ainvoke(state, invocation("budget"))
    assert result["result"]["status"] == "partial" and result["result"]["steps"] == 2
    assert len(engine.provider.prompts) == 2 and not result.get("repeat_feedback_used")


async def test_feedback_cannot_authorize_an_unregistered_tool(support_sizing_counter):
    engine = product(support_sizing_counter, [
        {"kind": "retrieve", "query": QUERY}, {"kind": "retrieve", "query": QUERY},
        {"kind": "call_tool", "tool_name": "check_database_connection", "arguments": {}},
    ])
    with pytest.raises(ReActError, match="只允许"):
        await build_support_graph(engine).ainvoke(initial(), invocation("permission"))
    assert engine.tools.calls == [] and len(engine.retrieval.calls) == 1


@pytest.mark.parametrize("changed", [{"query": "another"}, {"observation_id": "unknown"},
                                    {"failed_step": 3}, {"extra": "private error body"}])
def test_feedback_must_bind_a_previous_saved_retrieval(support_sizing_counter, changed):
    feedback = {"code": "repeated_retrieval", "failed_step": 2, "query": QUERY, "observation_id": "saved"}
    feedback.update(changed)
    with pytest.raises(ValueError, match="invalid_action_feedback"):
        ContextBuilder(support_sizing_counter).build_compose(system="test", question="q", messages=[],
            confirmed_context={}, context_revision=0, observations=[
                {"kind": "retrieval", "observation_id": "saved", "query": QUERY, "hits": []}],
            allowed_tools=[], step=3, limits={}, action_feedback=feedback)


async def test_pg_rejection_commit_before_checkpoint_replays_once_without_searching_again(
    session_factory, users, support_sizing_counter, monkeypatch,
):
    from uuid import uuid4

    from sqlalchemy import select

    from techresearch.storage import SupportCallReservation
    from techresearch.support.checkpoints import SupportGraphJournal, SupportGraphPersistence
    from techresearch.support.events import SupportEventStore
    from techresearch.support.runtime import SupportRunRuntime

    from .recovery_fixture import expire_run

    store, runtime = SupportEventStore(session_factory), SupportRunRuntime(session_factory)
    question = "资料查询反馈恢复"
    created = store.append_user_message(users[0], question, question, uuid4().hex)
    claim = runtime.claim(users[0], created["run_id"])

    def durable(selected):
        engine = product(support_sizing_counter, [{"kind": "retrieve", "query": QUERY}], repeat_last=True)
        engine.owner_id = selected.owner_id
        engine.persistence = SupportGraphPersistence(session_factory, selected)
        return engine

    class WindowCrash(BaseException):
        pass

    first = durable(claim)
    original = SupportGraphJournal.commit

    def crash_after_commit(self, key, *args):
        value = original(self, key, *args)
        if key == "decision.rejected:2":
            raise WindowCrash()
        return value

    monkeypatch.setattr(SupportGraphJournal, "commit", crash_after_commit)
    with pytest.raises(WindowCrash):
        await first.run(question)
    assert len(first.retrieval.calls) == 1 and len(first.provider.prompts) == 2
    monkeypatch.setattr(SupportGraphJournal, "commit", original)
    expire_run(session_factory, claim.run_id)
    replacement = runtime.claim(claim.owner_id, claim.run_id)
    second = durable(replacement)
    result = await runtime.execute(replacement, second, question)
    assert result.status == "partial" and len(second.provider.prompts) == 1 and second.retrieval.calls == []
    events = store.events_after(claim.owner_id, claim.run_id)
    assert len([e for e in events if e["type"] == "decision.rejected"]) == 1
    with session_factory() as session:
        rows = list(session.scalars(select(SupportCallReservation).where(SupportCallReservation.run_id == claim.run_id)))
    assert len([r for r in rows if r.category == "decide"]) == 3
    assert len([r for r in rows if r.category == "retrieve"]) == 1
