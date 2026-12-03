"""B05-E2b boundary faults: queue proof, late admission and decoded state."""

import time
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4

import pytest
from sqlalchemy import event, select, text

from techresearch.storage import (
    SupportResumeRequest,
    SupportRun,
    SupportRunAttempt,
    SupportRunEvent,
)
from techresearch.support.checkpoints import SupportGraphJournal, SupportGraphSaver
from techresearch.support.errors import RunBudgetExceeded
from techresearch.support.events import EventConflict
from techresearch.support.recovery import RecoveryUnavailable
from techresearch.support.runtime import RuntimeConflict

from .test_s5_resume import claim_for_fixture, facts, formal_failure, prepared, resume


def set_near_wall_limit(sessions, run_id):
    with sessions.begin() as session:
        run = session.get(SupportRun, run_id)
        instant = session.scalar(text("SELECT clock_timestamp()"))
        age_ms = int((instant - run.first_started_at).total_seconds() * 1000)
        run.max_wall_ms = age_ms + 180


def test_resume_rechecks_budget_after_bounded_graph_inspection(session_factory, users, monkeypatch):
    from techresearch.support import recovery

    owner, _, _, created, service = prepared(session_factory, users)
    original = recovery.inspect_graph
    entered = []

    def slow_inspection(*args):
        entered.append(True)
        original(*args)
        time.sleep(0.3)  # Explicit local fault; no synthetic successful graph state.

    monkeypatch.setattr(recovery, "inspect_graph", slow_inspection)
    set_near_wall_limit(session_factory, created["run_id"])
    before = facts(session_factory, created)
    with pytest.raises(EventConflict) as caught:
        resume(service, owner, created)
    assert caught.value.code == "wall_budget_exceeded" and entered
    assert facts(session_factory, created) == before


def test_claim_rechecks_budget_after_scope_refresh_before_creating_target_attempt(
    session_factory, users
):
    owner, _, runtime, created, service = prepared(session_factory, users)
    assert resume(service, owner, created) is not None

    def slow_scope_refresh():
        time.sleep(0.3)
        return runtime.catalog

    runtime.catalog_loader = slow_scope_refresh
    set_near_wall_limit(session_factory, created["run_id"])
    before = facts(session_factory, created)
    assert runtime.claim(owner, created["run_id"]) is None
    after = facts(session_factory, created)
    assert after[0]["support_runs"][0]["status"] == "timed_out"
    assert after[0]["support_run_attempts"] == before[0]["support_run_attempts"]


def test_corrupt_real_checkpoint_blob_is_a_safe_explainable_conflict(
    session_factory, users, support_sizing_counter
):
    owner, _, _, created, service, _ = formal_failure(
        session_factory, users, support_sizing_counter
    )
    with session_factory.begin() as session:
        run = session.get(SupportRun, created["run_id"])
        changed = session.execute(
            text("""UPDATE checkpoint_blobs SET type='PRIVATE_SERIALIZED_KEY'
            WHERE thread_id=:thread AND channel='messages'"""),
            {"thread": run.graph_thread_id},
        )
        assert changed.rowcount > 0, "fixture must corrupt an actually saved graph channel"
    before = facts(session_factory, created)
    with pytest.raises(EventConflict) as caught:
        resume(service, owner, created)
    assert caught.value.code == "checkpoint_incompatible" and "PRIVATE" not in str(caught.value)
    assert facts(session_factory, created) == before


@pytest.mark.parametrize(
    "damage", ["fingerprint", "payload", "source_type", "queue_type", "queue_attempt"]
)
def test_claim_refuses_a_tampered_queue_authorization_without_new_lease(
    session_factory, users, damage
):
    owner, _, runtime, created, service = prepared(session_factory, users)
    assert resume(service, owner, created) is not None
    with session_factory.begin() as session:
        run = session.get(SupportRun, created["run_id"])
        grant = session.scalar(
            select(SupportResumeRequest).where(SupportResumeRequest.run_id == run.id)
        )
        queued = session.scalar(
            select(SupportRunEvent).where(
                SupportRunEvent.run_id == run.id, SupportRunEvent.seq == grant.queued_event_seq
            )
        )
        source = session.scalar(
            select(SupportRunEvent).where(
                SupportRunEvent.run_id == run.id, SupportRunEvent.seq == grant.source_event_seq
            )
        )
        if damage == "fingerprint":
            grant.request_fingerprint = "f" * 64
        elif damage == "payload":
            queued.payload = {**queued.payload, "target_attempt": 1}
        elif damage == "source_type":
            source.type = "tool.completed"
        elif damage == "queue_type":
            queued.type = "run.queued"
        else:
            queued.attempt = 2
    before = facts(session_factory, created)
    with pytest.raises(RuntimeConflict):
        runtime.claim(owner, created["run_id"])
    after = facts(session_factory, created)
    assert after[0]["support_run_attempts"] == before[0]["support_run_attempts"]
    assert after[0]["support_runs"][0]["status"] == "failed"
    assert after[0]["support_runs"][0]["lease_token"] is None


def test_concurrent_claim_consumes_the_resume_grant_once(session_factory, users):
    owner, _, runtime, created, service = prepared(session_factory, users)
    assert resume(service, owner, created) is not None
    barrier = Barrier(2)

    def claim():
        barrier.wait(timeout=3)
        return runtime.claim(owner, created["run_id"])

    with ThreadPoolExecutor(max_workers=2) as pool:
        tasks = [pool.submit(claim) for _ in range(2)]
        results = [task.result(timeout=5) for task in tasks]
    assert sum(value is not None for value in results) == 1
    state, _ = facts(session_factory, created)
    assert len(state["support_run_attempts"]) == 2
    assert (
        sum(
            row["type"] == "run.started" and row["attempt"] == 2
            for row in state["support_run_events"]
        )
        == 1
    )


def test_resume_old_claim_cannot_read_journal_or_write_official_checkpoint(session_factory, users):
    owner, _, runtime, created, service = prepared(session_factory, users)
    old = claim_for_fixture(session_factory, owner, created)
    assert resume(service, owner, created) is not None
    assert runtime.claim(owner, created["run_id"]).attempt == 2
    before = facts(session_factory, created)
    with pytest.raises(EventConflict):
        SupportGraphJournal(session_factory, old).load("decide:1", {})
    with SupportGraphSaver(session_factory, old) as saver:
        with pytest.raises(EventConflict):
            saver._prepare()
    assert facts(session_factory, created) == before


def test_commit_succeeded_but_receipt_lost_replays_without_requeue(session_factory, users):
    owner, _, runtime, created, service = prepared(session_factory, users)
    key = str(uuid4())

    def lost_response(session):
        raise OSError("PRIVATE_RESPONSE_LOST")

    event.listen(session_factory.class_, "after_commit", lost_response)
    try:
        with pytest.raises(RecoveryUnavailable):
            resume(service, owner, created, key)
    finally:
        event.remove(session_factory.class_, "after_commit", lost_response)
    before = facts(session_factory, created)
    accepted = resume(service, owner, created, key)
    assert accepted is not None
    assert facts(session_factory, created) == before
    assert runtime.claim(owner, created["run_id"]).attempt == 2


def test_resume_exact_decision_quota_still_prevents_another_supplier_send(
    session_factory, users, monkeypatch, support_worker_sizing_counter
):
    from techresearch import worker

    owner, _, _, created, service, _ = formal_failure(
        session_factory, users, support_worker_sizing_counter, max_decisions=1
    )
    with session_factory.begin() as session:
        run = session.get(SupportRun, created["run_id"])
        assert run.decision_calls == 1
        assert run.max_decisions == 1
    assert resume(service, owner, created) is not None
    calls = []

    class Provider:
        async def generate(self, *args):
            calls.append("unexpected")
            raise AssertionError("exhausted decision must not reach supplier")

    monkeypatch.setattr(worker, "make_sessions", lambda config: session_factory)
    monkeypatch.setattr(worker, "Bailian", lambda config: Provider())
    with pytest.raises(RunBudgetExceeded):
        worker.support_run.run(created["run_id"])
    assert calls == []
    state, _ = facts(session_factory, created)
    assert state["support_runs"][0]["status"] == "timed_out"
    assert state["support_runs"][0]["decision_calls"] == 1


@pytest.mark.parametrize("phase", ["accept", "claim"])
def test_closed_audit_status_must_agree_with_source_terminal_event(session_factory, users, phase):
    owner, _, runtime, created, service = prepared(session_factory, users)
    if phase == "claim":
        assert resume(service, owner, created) is not None
    with session_factory.begin() as session:
        # All time/count facts remain unchanged; only the closed status is
        # inconsistent with the saved run.failed event and request source.
        session.get(SupportRunAttempt, (created["run_id"], 1)).status = "partial"
    before = facts(session_factory, created)
    if phase == "accept":
        with pytest.raises(EventConflict) as caught:
            resume(service, owner, created)
        assert caught.value.code == "history_inconsistent"
        assert facts(session_factory, created) == before
    else:
        with pytest.raises(RuntimeConflict) as caught:
            runtime.claim(owner, created["run_id"])
        assert caught.value.code == "history_inconsistent"
        assert facts(session_factory, created)[0]["support_run_attempts"] == before[0]["support_run_attempts"]
