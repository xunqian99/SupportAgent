"""B05-C1 / TC-S5-04/05/06/07: durable claim and explicit lease renewal.

The clock is an explicit test fixture, not a product time fallback. These cases
do not claim that writers, checkpoints or independent heartbeats are wired yet.
"""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta
from threading import Barrier
from uuid import uuid4

import pytest
from sqlalchemy import event, func, select

from techresearch.storage import (
    SupportGraphOperation,
    SupportMessage,
    SupportRun,
    SupportRunAttempt,
    SupportRunEvent,
)
from techresearch.support.events import SupportEventStore
from techresearch.support.runtime import RuntimeConflict, SupportRunRuntime


class Clock:
    def __init__(self, instant):
        self.instant = instant

    def __call__(self):
        return self.instant

    def advance(self, seconds):
        self.instant += timedelta(seconds=seconds)


def prepared(sessions, users, *, lease_seconds=60):
    owner, _ = users
    store = SupportEventStore(sessions)
    created = store.append_user_message(owner, "租约", "检查任务", uuid4().hex)
    with sessions() as session:
        clock = Clock(session.scalar(select(func.clock_timestamp())))
    runtime = SupportRunRuntime(sessions, lease_seconds=lease_seconds)
    runtime.clock = clock
    store.clock = clock
    return owner, store, created, runtime, clock


def saved(sessions, run_id):
    with sessions() as session:
        run = session.get(SupportRun, run_id)
        attempts = list(session.scalars(select(SupportRunAttempt).where(SupportRunAttempt.run_id == run_id).order_by(SupportRunAttempt.attempt)))
        return (
            {column.name: getattr(run, column.name) for column in SupportRun.__table__.columns},
            [{column.name: getattr(row, column.name) for column in SupportRunAttempt.__table__.columns} for row in attempts],
        )


def test_first_claim_persists_token_first_start_and_attempt_in_one_run(session_factory, users):
    owner, store, created, runtime, clock = prepared(session_factory, users)
    claim = runtime.claim(owner, created["run_id"])
    assert isinstance(getattr(claim, "lease_token", None), str) and len(claim.lease_token) >= 32
    run, attempts = saved(session_factory, claim.run_id)
    assert run["first_started_at"] == clock.instant
    assert run["lease_token"] == claim.lease_token
    assert run["lease_until"] == clock.instant + timedelta(seconds=60)
    assert len(attempts) == 1 and attempts[0] == {
        "run_id": claim.run_id, "attempt": 1, "lease_token": claim.lease_token, "status": "running",
        "started_at": clock.instant, "heartbeat_at": clock.instant,
        "lease_until": run["lease_until"], "ended_at": None, "active_ms": 0,
    }
    assert [row["type"] for row in store.events_after(owner, claim.run_id)] == ["run.queued", "run.started"]
    assert runtime.claim(owner, claim.run_id) is None
    assert saved(session_factory, claim.run_id) == (run, attempts)


def test_old_business_timestamp_cannot_make_live_lease_claimable(session_factory, users):
    owner, _, created, runtime, clock = prepared(session_factory, users)
    first = runtime.claim(owner, created["run_id"])
    with session_factory.begin() as session:
        session.get(SupportRun, first.run_id).updated_at = clock.instant - timedelta(seconds=120)
    assert runtime.claim(owner, first.run_id) is None, "updated_at is not a lease"


@pytest.mark.parametrize("offset", [-0.000001, 0, 0.000001])
def test_exact_expiry_controls_takeover_and_old_audit_ends_at_expiry(session_factory, users, offset):
    owner, _, created, runtime, clock = prepared(session_factory, users)
    first = runtime.claim(owner, created["run_id"])
    first_started = clock.instant
    clock.advance(60 + offset)
    second = runtime.claim(owner, first.run_id)
    if offset < 0:
        assert second is None
        return
    assert second is not None and second.attempt == 2
    assert second.lease_token != first.lease_token
    run, attempts = saved(session_factory, first.run_id)
    assert run["first_started_at"] == first_started
    assert run["active_ms"] == attempts[0]["active_ms"] == 60000
    assert attempts[0]["status"] == "expired"
    assert attempts[0]["heartbeat_at"] == first_started, "expiry is not a fabricated heartbeat"
    assert attempts[0]["ended_at"] == first_started + timedelta(seconds=60)
    assert attempts[1]["active_ms"] == 0 and attempts[1]["started_at"] == clock.instant


def test_takeover_retains_counters_budget_snapshot_and_initial_start(session_factory, users):
    owner, _, created, runtime, clock = prepared(session_factory, users)
    first = runtime.claim(owner, created["run_id"])
    started = clock.instant
    with session_factory.begin() as session:
        run = session.get(SupportRun, first.run_id)
        run.active_ms, run.decision_calls, run.tool_calls = 120, 3, 7
        run.max_active_ms, run.max_tool_calls = 150000, 10
        session.get(SupportRunAttempt, (first.run_id, 1)).active_ms = 120
    clock.advance(61)
    second = runtime.claim(owner, first.run_id)
    assert second is not None and second.attempt == 2
    run, attempts = saved(session_factory, first.run_id)
    assert (run["active_ms"], run["decision_calls"], run["tool_calls"]) == (60120, 3, 7)
    assert (run["max_active_ms"], run["max_tool_calls"], run["first_started_at"]) == (150000, 10, started)
    assert attempts[0]["active_ms"] == 60120


@pytest.mark.parametrize("limit", [1, 2])
def test_exhausted_attempt_limit_commits_failure_and_saved_partial_without_extra_attempt(session_factory, users, limit):
    owner, store, created, runtime, clock = prepared(session_factory, users)
    with session_factory.begin() as session:
        session.get(SupportRun, created["run_id"]).max_attempts = limit
    claim = None
    for expected in range(1, limit + 1):
        claim = runtime.claim(owner, created["run_id"])
        assert claim is not None and claim.attempt == expected
        draft = store.ensure_assistant_message(owner, claim.run_id, expected_attempt=claim.attempt, lease_token=claim.lease_token)
        store.append_message_delta(owner, claim.run_id, draft["id"], "已提交正文", expected_attempt=claim.attempt, lease_token=claim.lease_token)
        clock.advance(60)
    assert runtime.claim(owner, claim.run_id) is None, "attempt limit includes the first execution"
    run, attempts = saved(session_factory, claim.run_id)
    assert run["status"] == "failed" and run["attempt"] == len(attempts) == limit
    assert run["lease_token"] is run["lease_until"] is None
    assert run["active_ms"] == limit * 60000
    assert all(row["status"] == "expired" for row in attempts)
    tail = store.events_after(owner, claim.run_id)
    assert [row["type"] for row in tail][-2:] == ["message.partial", "run.failed"]
    assert tail[-1]["payload"]["code"] == "attempt_budget_exceeded"
    snapshot = store.snapshot(owner, created["conversation_id"])
    assert snapshot["messages"][-1]["content"] == "已提交正文"
    assert snapshot["messages"][-1]["status"] == "partial"
    assert runtime.claim(owner, claim.run_id) is None


def test_concurrent_claims_publish_only_one_started_event_and_audit(session_factory, users):
    owner, store, created, runtime, _ = prepared(session_factory, users)
    barrier = Barrier(2)

    def claim():
        barrier.wait(timeout=3)
        return runtime.claim(owner, created["run_id"])

    with ThreadPoolExecutor(max_workers=2) as pool:
        tasks = [pool.submit(claim) for _ in range(2)]
        results = [task.result(timeout=5) for task in tasks]
    assert sum(value is not None for value in results) == 1
    assert len(saved(session_factory, created["run_id"])[1]) == 1
    assert sum(row["type"] == "run.started" for row in store.events_after(owner, created["run_id"])) == 1


@pytest.mark.parametrize("marker", ["legacy_unknown", "tracked"])
def test_started_history_without_trustworthy_audit_is_failed_instead_of_reset(session_factory, users, marker):
    owner, store, created, runtime, clock = prepared(session_factory, users)
    with session_factory.begin() as session:
        run = session.get(SupportRun, created["run_id"])
        run.status, run.budget_state = "running", marker
        run.updated_at = clock.instant - timedelta(seconds=120)
        run.tool_calls = 7
    with pytest.raises(RuntimeConflict, match="历史"):
        runtime.claim(owner, created["run_id"])
    run, attempts = saved(session_factory, created["run_id"])
    assert run["status"] == "failed" and run["budget_state"] == "legacy_unknown"
    assert run["tool_calls"] == 7 and run["first_started_at"] is None and attempts == []
    assert store.events_after(owner, created["run_id"])[-1]["payload"]["code"] == "legacy_usage_unknown"


def test_virgin_legacy_queue_can_be_adopted_without_fabricated_history(session_factory, users):
    owner, _, created, runtime, clock = prepared(session_factory, users)
    with session_factory.begin() as session:
        session.get(SupportRun, created["run_id"]).budget_state = "legacy_unknown"
    claim = runtime.claim(owner, created["run_id"])
    run, attempts = saved(session_factory, created["run_id"])
    assert claim is not None and run["budget_state"] == "tracked"
    assert run["first_started_at"] == attempts[0]["started_at"] == clock.instant
    assert run["active_ms"] == 0


@pytest.mark.parametrize("history", ["attempt", "tool", "decision", "active", "started", "lease", "pointer", "graph_op", "assistant", "audit", "extra_event", "extra_user"])
def test_legacy_queue_with_any_prior_execution_evidence_is_not_adopted(session_factory, users, history):
    owner, store, created, runtime, clock = prepared(session_factory, users)
    with session_factory.begin() as session:
        run = session.get(SupportRun, created["run_id"])
        run.budget_state = "legacy_unknown"
        if history == "attempt":
            run.attempt = 2
        elif history in {"tool", "decision", "active"}:
            setattr(run, {"tool": "tool_calls", "decision": "decision_calls", "active": "active_ms"}[history], 1)
        elif history == "started":
            run.first_started_at = clock.instant
        elif history == "lease":
            run.lease_token, run.lease_until = uuid4().hex, clock.instant + timedelta(seconds=60)
        elif history == "pointer":
            run.graph_thread_id = "legacy-thread"
        elif history == "graph_op":
            session.add(SupportGraphOperation(run_id=run.id, operation_key="legacy:1", request_fingerprint="a" * 64, result={}, attempt=1))
        elif history in {"assistant", "extra_user"}:
            session.add(SupportMessage(conversation_id=run.conversation_id, run_id=run.id, role="assistant" if history == "assistant" else "user", content="历史正文", client_message_id=uuid4().hex, status="streaming"))
        elif history == "audit":
            session.add(SupportRunAttempt(run_id=run.id, attempt=1, lease_token=uuid4().hex, status="running", started_at=clock.instant, heartbeat_at=clock.instant, lease_until=clock.instant + timedelta(seconds=60)))
        elif history == "extra_event":
            run.next_seq += 1
            session.add(SupportRunEvent(run_id=run.id, attempt=1, seq=run.next_seq, type="decision", payload={"purpose":"prior execution"}))
    with pytest.raises(RuntimeConflict, match="历史"):
        runtime.claim(owner, created["run_id"])
    assert saved(session_factory, created["run_id"])[0]["status"] == "failed"


def test_renewal_accounts_once_extends_lease_and_preserves_start_without_events(session_factory, users):
    owner, store, created, runtime, clock = prepared(session_factory, users)
    claim = runtime.claim(owner, created["run_id"])
    started = clock.instant
    cursor = store.snapshot(owner, created["conversation_id"])["runs"][0]["last_seq"]
    clock.advance(15)
    first = runtime.renew(claim)
    second = runtime.renew(claim)
    assert first == second
    run, attempts = saved(session_factory, claim.run_id)
    assert run["lease_until"] == started + timedelta(seconds=75)
    assert run["active_ms"] == attempts[0]["active_ms"] == 15000
    assert attempts[0]["heartbeat_at"] == clock.instant
    assert run["first_started_at"] == started
    assert run["next_seq"] == cursor and store.events_after(owner, claim.run_id, cursor) == []


def test_renewal_cannot_shorten_an_existing_lease(session_factory, users):
    owner, _, created, runtime, clock = prepared(session_factory, users)
    claim = runtime.claim(owner, created["run_id"])
    expiry = clock.instant + timedelta(seconds=60)
    runtime.lease_seconds = 1
    clock.advance(1)
    runtime.renew(claim)
    run, attempts = saved(session_factory, claim.run_id)
    assert run["lease_until"] == attempts[0]["lease_until"] == expiry


@pytest.mark.parametrize("invalid", ["owner", "token", "attempt", "expired", "completed", "audit_missing", "audit_token", "audit_expiry", "audit_status", "unknown"])
def test_invalid_renewal_is_rejected_without_mutating_audit_or_events(session_factory, users, invalid):
    owner, store, created, runtime, clock = prepared(session_factory, users)
    claim = runtime.claim(owner, created["run_id"])
    attempted = claim
    if invalid == "owner":
        attempted = replace(claim, owner_id=users[1])
    elif invalid == "token":
        attempted = replace(claim, lease_token="wrong-worker-token")
    elif invalid == "attempt":
        attempted = replace(claim, attempt=2)
    elif invalid == "expired":
        clock.advance(60)
    else:
        with session_factory.begin() as session:
            run = session.get(SupportRun, claim.run_id)
            audit = session.get(SupportRunAttempt, (claim.run_id, claim.attempt))
            if invalid == "completed":
                run.status = "completed"
            elif invalid == "audit_missing":
                session.delete(audit)
            elif invalid == "audit_token":
                audit.lease_token = uuid4().hex
            elif invalid == "audit_expiry":
                audit.lease_until -= timedelta(seconds=1)
            elif invalid == "audit_status":
                audit.status = "expired"
            elif invalid == "unknown":
                run.budget_state = "legacy_unknown"
    before = saved(session_factory, claim.run_id)
    rows = store.events_after(owner, claim.run_id)
    with pytest.raises(RuntimeConflict):
        runtime.renew(attempted)
    assert saved(session_factory, claim.run_id) == before
    assert store.events_after(owner, claim.run_id) == rows


@pytest.mark.parametrize("duration", [0, -1, True, 1.5])
def test_lease_duration_requires_a_positive_integer(session_factory, duration):
    with pytest.raises(ValueError):
        SupportRunRuntime(session_factory, lease_seconds=duration)


def test_default_claim_clock_is_bounded_by_database_wall_time(session_factory, users):
    owner, _, created, runtime, _ = prepared(session_factory, users)
    runtime.clock = None
    with session_factory() as session:
        before = session.scalar(select(func.clock_timestamp()))
    claim = runtime.claim(owner, created["run_id"])
    with session_factory() as session:
        after = session.scalar(select(func.clock_timestamp()))
    run, attempts = saved(session_factory, claim.run_id)
    assert before <= run["first_started_at"] <= after
    assert attempts[0]["started_at"] == run["first_started_at"]
    assert run["lease_until"] - run["first_started_at"] == timedelta(seconds=60)


def test_renewal_rounds_up_microseconds_and_expiry_accounts_remaining_interval(session_factory, users):
    owner, _, created, runtime, clock = prepared(session_factory, users)
    first = runtime.claim(owner, created["run_id"])
    clock.advance(0.000001)
    runtime.renew(first)
    assert saved(session_factory, first.run_id)[0]["active_ms"] == 1
    clock.advance(60)
    second = runtime.claim(owner, first.run_id)
    assert second.attempt == 2
    run, attempts = saved(session_factory, first.run_id)
    assert run["active_ms"] == attempts[0]["active_ms"] == 60001


def test_takeover_obeys_renewed_expiry_and_rejects_old_renewal(session_factory, users):
    owner, _, created, runtime, clock = prepared(session_factory, users)
    first = runtime.claim(owner, created["run_id"])
    clock.advance(15)
    runtime.renew(first)
    clock.advance(45)
    assert runtime.claim(owner, first.run_id) is None
    clock.advance(15)
    second = runtime.claim(owner, first.run_id)
    assert second.attempt == 2 and saved(session_factory, first.run_id)[0]["active_ms"] == 75000
    before = saved(session_factory, first.run_id)
    with pytest.raises(RuntimeConflict):
        runtime.renew(first)
    assert saved(session_factory, first.run_id) == before


@pytest.mark.parametrize("token", [None, "", "错误的凭证🙂"])
def test_renewal_rejects_missing_empty_and_non_ascii_caller_tokens(session_factory, users, token):
    owner, store, created, runtime, _ = prepared(session_factory, users)
    claim = runtime.claim(owner, created["run_id"])
    before, rows = saved(session_factory, claim.run_id), store.events_after(owner, claim.run_id)
    with pytest.raises(RuntimeConflict):
        runtime.renew(replace(claim, lease_token=token))
    assert saved(session_factory, claim.run_id) == before
    assert store.events_after(owner, claim.run_id) == rows


@pytest.mark.parametrize("invalid", ["token", "expiry", "status", "ended", "first_start", "clock_back"])
def test_claim_rejects_inconsistent_audit_without_charging_or_replacing_it(session_factory, users, invalid):
    owner, store, created, runtime, clock = prepared(session_factory, users)
    claim = runtime.claim(owner, created["run_id"])
    if invalid == "clock_back":
        clock.advance(-1)
    else:
        with session_factory.begin() as session:
            run = session.get(SupportRun, claim.run_id)
            audit = session.get(SupportRunAttempt, (claim.run_id, 1))
            if invalid == "token":
                audit.lease_token = uuid4().hex
            elif invalid == "expiry":
                audit.lease_until += timedelta(seconds=1)
            elif invalid == "status":
                audit.status = "expired"
            elif invalid == "ended":
                audit.ended_at = clock.instant
            else:
                run.first_started_at += timedelta(seconds=1)
    before, rows = saved(session_factory, claim.run_id), store.events_after(owner, claim.run_id)
    with pytest.raises(RuntimeConflict):
        runtime.claim(owner, claim.run_id)
    assert saved(session_factory, claim.run_id) == before
    assert store.events_after(owner, claim.run_id) == rows


@pytest.mark.parametrize("failure", ["unknown", "exhausted"])
def test_claim_failure_event_error_rolls_back_draft_lease_and_attempt_accounting(session_factory, users, failure):
    owner, store, created, runtime, clock = prepared(session_factory, users)
    claim = runtime.claim(owner, created["run_id"])
    draft = store.ensure_assistant_message(owner, claim.run_id, expected_attempt=1, lease_token=claim.lease_token)
    store.append_message_delta(owner, claim.run_id, draft["id"], "已保存内容", expected_attempt=1, lease_token=claim.lease_token)
    with session_factory.begin() as session:
        run = session.get(SupportRun, claim.run_id)
        if failure == "unknown":
            run.budget_state = "legacy_unknown"
        else:
            run.max_attempts = 1
    clock.advance(60)
    before = saved(session_factory, claim.run_id)
    snapshot = store.snapshot(owner, created["conversation_id"])
    rows = store.events_after(owner, claim.run_id)

    def reject_failure(_mapper, _connection, target):
        if target.run_id == claim.run_id and target.type == "run.failed":
            raise RuntimeError("fixture terminal insert failed")

    event.listen(SupportRunEvent, "before_insert", reject_failure)
    try:
        with pytest.raises(RuntimeError, match="fixture terminal insert failed"):
            runtime.claim(owner, claim.run_id)
    finally:
        event.remove(SupportRunEvent, "before_insert", reject_failure)
    assert saved(session_factory, claim.run_id) == before
    assert store.snapshot(owner, created["conversation_id"]) == snapshot
    assert store.events_after(owner, claim.run_id) == rows
