"""Fenced real-PG graph coverage survives the event/checkpoint crash window."""

from uuid import uuid4

import pytest
from sqlalchemy import select

from techresearch.storage import SupportCallReservation, SupportGraphOperation, SupportRun
from techresearch.support.checkpoints import (
    SupportGraphJournal,
    SupportGraphPersistence,
    SupportGraphSaver,
)
from techresearch.support.context import EnvironmentCatalog
from techresearch.support.events import SupportEventStore
from techresearch.support.runtime import SupportRunRuntime

from .recovery_fixture import expire_run
from .test_s4_evidence_coverage import CONTEXT, DEPENDENCY, FINISH, QUESTION, call, product, scope


def setup_run(session_factory, owner):
    catalog = EnvironmentCatalog([{"id": "imaging", "title": "影像环境", "owner_ids": [owner],
                                   "service_ids": ["worker", "converter"]}])
    store = SupportEventStore(session_factory, catalog=catalog)
    created = store.append_user_message(owner, QUESTION, QUESTION, uuid4().hex,
                                       context_patch=CONTEXT, expected_context_revision=0)
    runtime = SupportRunRuntime(session_factory, catalog=catalog)
    claim = runtime.claim(owner, created["run_id"])
    with SupportGraphSaver(session_factory, claim) as saver:
        saver.delegate.setup()
    return store, runtime, claim, created


def durable(sessions, claim, actions):
    engine, tools, _ = product(actions)
    engine.owner_id = claim.owner_id
    engine.event_hook = None
    engine.persistence = SupportGraphPersistence(sessions, claim)
    return engine, tools


async def test_committed_coverage_feedback_is_not_reset_or_republished_after_takeover(
    session_factory, users, monkeypatch,
):
    store, runtime, claim, accepted = setup_run(session_factory, users[0])
    first, tools = durable(session_factory, claim, [call(plan=scope()), FINISH])

    class WindowCrash(BaseException):
        pass

    original = SupportGraphJournal.commit

    def crash(self, key, *args):
        value = original(self, key, *args)
        if key == "coverage.feedback":
            raise WindowCrash()
        return value

    monkeypatch.setattr(SupportGraphJournal, "commit", crash)
    with pytest.raises(WindowCrash):
        await first.run(QUESTION, confirmed_context=accepted["context_snapshot"],
                        context_revision=accepted["context_revision"])
    assert len(tools.calls) == 1 and len(first.provider.prompts) == 2
    before = store.events_after(claim.owner_id, claim.run_id)
    assert len([event for event in before if event["type"] == "coverage.feedback"]) == 1
    assert not [event for event in before if event["type"] == "message.delta"]
    monkeypatch.setattr(SupportGraphJournal, "commit", original)
    expire_run(session_factory, claim.run_id)
    replacement = runtime.claim(claim.owner_id, claim.run_id)
    second, tools2 = durable(session_factory, replacement, [DEPENDENCY, FINISH])
    result = await second.run(QUESTION, confirmed_context=accepted["context_snapshot"],
                              context_revision=accepted["context_revision"])
    assert result.status == "completed" and result.steps == 4 and result.tool_calls == 2
    assert len(second.provider.prompts) == 2 and tools2.calls[0][0] == "get_dependency_status"
    assert second.provider.prompts[0]["evidence_context"]["feedback"]["missing_capability_ids"] == ["conversion"]
    events = store.events_after(claim.owner_id, claim.run_id)
    assert len([event for event in events if event["type"] == "coverage.feedback"]) == 1
    assert len([event for event in events if event["type"] == "coverage.planned"]) == 1
    assert len([event for event in events if event["type"] == "observation.recorded"]) == 2
    with session_factory() as session:
        run = session.get(SupportRun, claim.run_id)
        assert run.decision_calls == 4 and run.tool_calls == 2
        calls = list(session.scalars(select(SupportCallReservation).where(SupportCallReservation.run_id == claim.run_id)))
        assert len(calls) == 7  # Four decisions, two probes, one compose.
        operation = session.get(SupportGraphOperation, (claim.run_id, "coverage.scope"))
        assert operation.result["scope"]["mode"] == "task_diagnosis"


async def test_scope_commit_before_checkpoint_does_not_repeat_decision_or_plan(
    session_factory, users, monkeypatch,
):
    store, runtime, claim, accepted = setup_run(session_factory, users[0])
    first, tools = durable(session_factory, claim, [call(plan=scope("component_status"))])

    class WindowCrash(BaseException):
        pass

    original = SupportGraphJournal.commit

    def crash(self, key, *args):
        value = original(self, key, *args)
        if key == "coverage.scope":
            raise WindowCrash()
        return value

    monkeypatch.setattr(SupportGraphJournal, "commit", crash)
    with pytest.raises(WindowCrash):
        await first.run(QUESTION, confirmed_context=accepted["context_snapshot"], context_revision=1)
    assert tools.calls == [] and len(first.provider.prompts) == 1
    monkeypatch.setattr(SupportGraphJournal, "commit", original)
    expire_run(session_factory, claim.run_id)
    replacement = runtime.claim(claim.owner_id, claim.run_id)
    second, tools2 = durable(session_factory, replacement, [FINISH])
    result = await second.run(QUESTION, confirmed_context=accepted["context_snapshot"], context_revision=1)
    assert result.status == "completed" and result.steps == 2 and result.tool_calls == 1
    assert len(second.provider.prompts) == 1 and len(tools2.calls) == 1
    assert len([event for event in store.events_after(claim.owner_id, claim.run_id) if event["type"] == "coverage.planned"]) == 1
    with session_factory() as session:
        run = session.get(SupportRun, claim.run_id)
        assert run.decision_calls == 2 and run.tool_calls == 1


async def test_cancel_after_feedback_commit_fences_next_decision_and_stream(
    session_factory, users, monkeypatch,
):
    from techresearch.support.events import EventConflict

    store, _, claim, accepted = setup_run(session_factory, users[0])
    first, tools = durable(session_factory, claim, [call(plan=scope()), FINISH, DEPENDENCY])
    original = SupportGraphJournal.commit

    def cancel(self, key, *args):
        value = original(self, key, *args)
        if key == "coverage.feedback":
            store.cancel(claim.owner_id, claim.run_id)
        return value

    monkeypatch.setattr(SupportGraphJournal, "commit", cancel)
    with pytest.raises(EventConflict):
        await first.run(QUESTION, confirmed_context=accepted["context_snapshot"], context_revision=1)
    assert len(first.provider.prompts) == 2 and len(tools.calls) == 1
    events = store.events_after(claim.owner_id, claim.run_id)
    assert len([event for event in events if event["type"] == "coverage.feedback"]) == 1
    assert events[-1]["type"] == "run.cancelled" and not any(event["type"] == "message.delta" for event in events)
