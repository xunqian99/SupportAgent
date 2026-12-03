"""B05-D2b / TC-S5-04/06/07: durable permission before remote dispatch.

No provider is called. Concurrency/crash cases use the actual research_test PG;
only the explicitly injected clock and ungraceful child process are fixtures.
"""

import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta
from threading import Barrier, Event
from uuid import uuid4

import pytest
from sqlalchemy import event, func, select, text

from techresearch.storage import (
    SupportCallReservation,
    SupportRun,
    SupportRunAttempt,
    SupportRunEvent,
)
from techresearch.support.calls import SupportCallBudget
from techresearch.support.events import SupportEventStore
from techresearch.support.runtime import SupportRunRuntime

from .recovery_fixture import expire_run
from .test_s5_leases import Clock, saved


def prepare(sessions, users, *, decisions=12, tools=20):
    store = SupportEventStore(sessions)
    created = store.append_user_message(users[0], "调用预算 " + uuid4().hex, "检查任务", uuid4().hex)
    runtime = SupportRunRuntime(sessions)
    claim = runtime.claim(users[0], created["run_id"])
    with sessions.begin() as session:
        run = session.get(SupportRun, claim.run_id)
        run.max_decisions, run.max_tool_calls = decisions, tools
        clock = Clock(run.first_started_at)
    runtime.clock = store.clock = clock
    return SupportCallBudget(runtime), runtime, store, claim, clock, created


def reserve(budget, claim, *, category="mcp", invocation="invoke:1", operation="observation:1", fingerprint="a" * 64, **kwargs):
    return budget.reserve(claim, category=category, invocation_key=invocation,
                          operation_key=operation, request_fingerprint=fingerprint, **kwargs)


def facts(sessions, store, claim):
    with sessions() as session:
        rows = list(session.scalars(select(SupportCallReservation).where(
            SupportCallReservation.run_id == claim.run_id,
        ).order_by(SupportCallReservation.invocation_key)))
        calls = [{column.name: getattr(row, column.name) for column in row.__table__.columns} for row in rows]
    return saved(sessions, claim.run_id), calls, store.events_after(claim.owner_id, claim.run_id)


def assert_permit(value):
    assert value is not None, "a committed reservation must return its dispatch permission"
    assert value.fresh is True and value.status == "reserved" and value.finished_at is None


@pytest.mark.parametrize("category,expected", [
    ("decide", (1, 0)), ("compose", (0, 0)), ("retrieve", (0, 1)), ("mcp", (0, 1)),
])
def test_reservation_commits_before_returning_one_fresh_permission(session_factory, users, category, expected):
    budget, _, store, claim, clock, _ = prepare(session_factory, users)
    before = facts(session_factory, store, claim)
    permit = reserve(budget, claim, category=category)
    assert_permit(permit)
    state, rows, events = facts(session_factory, store, claim)
    assert (state[0]["decision_calls"], state[0]["tool_calls"]) == expected
    assert state[0]["active_ms"] == before[0][0]["active_ms"]
    assert state[1] == before[0][1] and events == before[2]
    assert len(rows) == 1 and rows[0]["id"] == permit.id
    assert rows[0]["reserved_at"] == permit.reserved_at == clock.instant
    assert rows[0]["attempt"] == claim.attempt and rows[0]["request_fingerprint"] == "a" * 64


@pytest.mark.parametrize("category", ["decide", "retrieve", "mcp", "compose"])
def test_last_slot_duplicate_and_failed_call_never_refund_or_reauthorize(session_factory, users, category):
    budget, _, store, claim, _, _ = prepare(session_factory, users, decisions=1, tools=1)
    first = reserve(budget, claim, category=category)
    assert_permit(first)
    budget.finish(claim, first.id, status="failed")
    before = facts(session_factory, store, claim)
    old = reserve(budget, claim, category=category)
    assert old.id == first.id and old.fresh is False and old.status == "failed"
    assert facts(session_factory, store, claim) == before
    with pytest.raises(RuntimeError) as caught:
        reserve(budget, claim, category=category, invocation="retry:2")
    expected = "decision" if category == "decide" else "compose" if category == "compose" else "tool"
    assert caught.value.code == f"{expected}_budget_exceeded"
    assert facts(session_factory, store, claim) == before
    assert before[0][0]["status"] == "running", "denial cannot invalidate an already permitted inflight request"


@pytest.mark.parametrize("change", [
    {"category": "decide"}, {"operation": "observation:2"}, {"fingerprint": "b" * 64},
])
def test_same_identity_with_conflicting_request_is_rejected_without_mutation(session_factory, users, change):
    budget, _, store, claim, _, _ = prepare(session_factory, users)
    assert_permit(reserve(budget, claim))
    before = facts(session_factory, store, claim)
    with pytest.raises(ValueError) as caught:
        reserve(budget, claim, **change)
    assert caught.value.code == "call_identity_conflict"
    assert facts(session_factory, store, claim) == before


@pytest.mark.parametrize("change", [
    {"invocation": ""}, {"invocation": "a" * 101}, {"invocation": "valid\n"},
    {"operation": "包含中文"}, {"fingerprint": "A" * 64}, {"fingerprint": "a" * 63},
    {"category": "shell"}, {"category": []}, {"invocation": None},
])
def test_bad_input_is_rejected_before_it_changes_any_durable_fact(session_factory, users, change):
    budget, _, store, claim, _, _ = prepare(session_factory, users)
    before = facts(session_factory, store, claim)
    with pytest.raises(ValueError):
        reserve(budget, claim, **change)
    assert facts(session_factory, store, claim) == before


@pytest.mark.parametrize("mode", ["wrong_owner", "missing_token", "bad_token", "unicode_token", "bool_attempt", "old_attempt", "expired", "unknown_time", "closed"])
def test_invalid_claim_cannot_reserve_or_finish_even_an_existing_identity(session_factory, users, mode):
    budget, _, store, claim, clock, _ = prepare(session_factory, users)
    permit = reserve(budget, claim)
    assert_permit(permit)
    bad = claim
    if mode == "wrong_owner":
        bad = replace(claim, owner_id=users[1])
    elif mode == "missing_token":
        bad = replace(claim, lease_token=None)
    elif mode == "bad_token":
        bad = replace(claim, lease_token="wrong")
    elif mode == "unicode_token":
        bad = replace(claim, lease_token="凭证")
    elif mode == "bool_attempt":
        bad = replace(claim, attempt=True)
    elif mode == "old_attempt":
        bad = replace(claim, attempt=2)
    elif mode == "expired":
        clock.advance(60)
    elif mode == "unknown_time":
        with session_factory.begin() as session:
            session.get(SupportRun, claim.run_id).budget_state = "legacy_unknown"
    else:
        store.cancel(claim.owner_id, claim.run_id)
    before = facts(session_factory, store, claim)
    with pytest.raises(ValueError):
        reserve(budget, bad)
    with pytest.raises(ValueError):
        budget.finish(bad, permit.id, status="succeeded")
    assert facts(session_factory, store, claim) == before


@pytest.mark.parametrize("status", ["succeeded", "failed"])
def test_completion_is_current_claim_only_idempotent_and_does_not_refund(session_factory, users, status):
    budget, _, store, claim, clock, _ = prepare(session_factory, users)
    permit = reserve(budget, claim)
    assert_permit(permit)
    clock.advance(.001)
    result = budget.finish(claim, permit.id, status=status)
    assert result is not None and result.status == status and result.fresh is False
    state, rows, _ = facts(session_factory, store, claim)
    assert rows[0]["finished_at"] == clock.instant and rows[0]["reserved_at"] == permit.reserved_at
    assert state[0]["tool_calls"] == 1
    before = facts(session_factory, store, claim)
    clock.advance(.001)
    assert budget.finish(claim, permit.id, status=status).finished_at == rows[0]["finished_at"]
    with pytest.raises(ValueError):
        budget.finish(claim, permit.id, status="failed" if status == "succeeded" else "succeeded")
    with pytest.raises(ValueError):
        budget.finish(claim, permit.id, status="reserved")
    assert facts(session_factory, store, claim) == before


def test_completion_cannot_target_another_run_or_an_unknown_reservation(session_factory, users):
    budget, _, store, claim, _, _ = prepare(session_factory, users)
    other_budget, _, _, other, _, _ = prepare(session_factory, users)
    permit = reserve(other_budget, other)
    assert_permit(permit)
    before = facts(session_factory, store, claim)
    for target in (permit.id, str(uuid4())):
        with pytest.raises(ValueError):
            budget.finish(claim, target, status="succeeded")
    assert facts(session_factory, store, claim) == before


@pytest.mark.parametrize("mode", ["last_tool", "last_decision", "same_identity", "compose"])
def test_concurrent_reservations_authorize_exactly_one_dispatch(session_factory, users, mode):
    budget, _, store, claim, _, _ = prepare(session_factory, users, decisions=1, tools=1)
    gate = Barrier(2)
    category = "decide" if mode == "last_decision" else "compose" if mode == "compose" else "mcp"

    def call(index):
        gate.wait(timeout=5)
        try:
            return reserve(budget, claim, category=category,
                           invocation="shared:1" if mode == "same_identity" else f"dispatch:{index}")
        except RuntimeError as exc:
            return exc

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(call, [1, 2]))
    permits = [result for result in results if not isinstance(result, Exception)]
    assert all(permit is not None for permit in permits), "concurrent requests need explicit permission outcomes"
    assert sum(permit.fresh for permit in permits) == 1
    state, rows, _ = facts(session_factory, store, claim)
    assert len(rows) == 1 and state[0]["status"] == "running"
    winner = next(permit for permit in permits if permit.fresh)
    assert budget.finish(claim, winner.id, status="succeeded").status == "succeeded"
    if mode == "same_identity":
        assert len(permits) == 2 and permits[0].id == permits[1].id
    else:
        assert len(permits) == 1 and len(results) == 2


@pytest.mark.parametrize("operation", ["reserve", "finish"])
def test_time_limit_commits_partial_before_raising_and_never_changes_call_facts(session_factory, users, operation):
    budget, _, store, claim, clock, created = prepare(session_factory, users)
    permit = reserve(budget, claim)
    assert_permit(permit)
    draft = store.ensure_assistant_message(claim.owner_id, claim.run_id, expected_attempt=1, lease_token=claim.lease_token)
    store.append_message_delta(claim.owner_id, claim.run_id, draft["id"], "已保存阶段正文", expected_attempt=1, lease_token=claim.lease_token)
    with session_factory.begin() as session:
        session.get(SupportRun, claim.run_id).max_active_ms = 100
    before = facts(session_factory, store, claim)[1]
    clock.advance(.1)
    with pytest.raises(RuntimeError) as caught:
        if operation == "reserve":
            reserve(budget, claim, invocation="blocked:2")
        else:
            budget.finish(claim, permit.id, status="succeeded")
    assert caught.value.code == "active_budget_exceeded"
    state, rows, events = facts(session_factory, store, claim)
    assert rows == before and state[0]["tool_calls"] == 1 and state[0]["status"] == "timed_out"
    assert events[-1]["type"] == "run.timed_out"
    message = store.snapshot(claim.owner_id, created["conversation_id"])["messages"][-1]
    assert message["content"] == "已保存阶段正文" and message["status"] == "partial"


@pytest.mark.parametrize("entry", ["claim", "reserve"])
def test_started_unknown_call_history_is_failed_without_erasing_known_time(session_factory, users, entry):
    budget, runtime, store, claim, clock, created = prepare(session_factory, users)
    draft = store.ensure_assistant_message(claim.owner_id, claim.run_id, expected_attempt=1, lease_token=claim.lease_token)
    store.append_message_delta(claim.owner_id, claim.run_id, draft["id"], "已知正文", expected_attempt=1, lease_token=claim.lease_token)
    with session_factory.begin() as session:
        session.get(SupportRun, claim.run_id).call_budget_state = "legacy_unknown"
    clock.advance(.001)
    with pytest.raises(RuntimeError) as caught:
        if entry == "claim":
            runtime.claim(claim.owner_id, claim.run_id)
        else:
            reserve(budget, claim)
    assert caught.value.code == "legacy_call_usage_unknown"
    state, rows, events = facts(session_factory, store, claim)
    assert not rows and state[0]["status"] == "failed" and state[0]["budget_state"] == "tracked"
    assert state[0]["call_budget_state"] == "legacy_unknown" and state[0]["active_ms"] == 1
    assert state[1][0]["ended_at"] == clock.instant
    assert events[-1]["type"] == "run.failed" and events[-1]["payload"]["code"] == "legacy_call_usage_unknown"
    assert store.snapshot(claim.owner_id, created["conversation_id"])["messages"][-1]["status"] == "partial"


def test_only_complete_virgin_queue_proof_can_upgrade_unknown_call_history(session_factory, users):
    store = SupportEventStore(session_factory)
    created = store.append_user_message(users[0], "旧排队", "检查任务", uuid4().hex)
    with session_factory.begin() as session:
        session.get(SupportRun, created["run_id"]).call_budget_state = "legacy_unknown"
    claim = SupportRunRuntime(session_factory).claim(users[0], created["run_id"])
    state, audits = saved(session_factory, claim.run_id)
    assert state["call_budget_state"] == "tracked" and len(audits) == 1


def test_takeover_preserves_reserved_calls_and_cannot_borrow_old_invocation(session_factory, users):
    budget, runtime, store, first, clock, _ = prepare(session_factory, users, tools=2)
    old = reserve(budget, first)
    assert_permit(old)
    clock.advance(60)
    second = runtime.claim(first.owner_id, first.run_id)
    assert second.attempt == 2
    before = facts(session_factory, store, second)
    for caller in (first, second):
        with pytest.raises(ValueError):
            budget.finish(caller, old.id, status="succeeded")
    with pytest.raises(ValueError) as caught:
        reserve(budget, second)
    assert caught.value.code == "call_identity_conflict"
    assert facts(session_factory, store, second) == before
    fresh = reserve(budget, second, invocation="retry:attempt2")
    assert_permit(fresh)
    state, rows, _ = facts(session_factory, store, second)
    assert state[0]["tool_calls"] == 2 and len(rows) == 2 and rows[0]["status"] == "reserved"


@pytest.mark.parametrize("operation", ["insert", "finish"])
def test_persistence_failure_rolls_back_counter_and_ledger_and_returns_no_permission(session_factory, users, operation):
    budget, _, store, claim, _, _ = prepare(session_factory, users)
    permit = reserve(budget, claim) if operation == "finish" else None
    if permit is not None:
        assert_permit(permit)
    before = facts(session_factory, store, claim)

    def fail(_mapper, _connection, target):
        if target.run_id == claim.run_id:
            raise OSError("private fixture DSN password must not escape")

    hook = "before_insert" if operation == "insert" else "before_update"
    event.listen(SupportCallReservation, hook, fail)
    try:
        with pytest.raises(RuntimeError) as caught:
            if operation == "insert":
                reserve(budget, claim)
            else:
                budget.finish(claim, permit.id, status="succeeded")
        assert caught.value.code == "call_storage_unavailable"
        assert "password" not in str(caught.value) and "DSN" not in str(caught.value)
    finally:
        event.remove(SupportCallReservation, hook, fail)
    assert facts(session_factory, store, claim) == before


def test_reservation_reads_database_time_after_waiting_for_run_lock(session_factory, users):
    budget, runtime, store, claim, _, _ = prepare(session_factory, users)
    runtime.clock = None
    waiting = Event()
    engine = session_factory.kw["bind"]

    def entered_query(_connection, _cursor, statement, _parameters, _context, _executemany):
        if "FOR UPDATE OF support_runs" in statement:
            waiting.set()

    event.listen(engine, "before_cursor_execute", entered_query)
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            with session_factory.begin() as locker:
                run = locker.scalar(select(SupportRun).where(SupportRun.id == claim.run_id).with_for_update())
                expiry = locker.scalar(select(func.clock_timestamp())) + timedelta(milliseconds=500)
                run.lease_until = expiry
                locker.get(SupportRunAttempt, (claim.run_id, 1)).lease_until = expiry
                locker.flush()
                future = pool.submit(reserve, budget, claim)
                assert waiting.wait(timeout=2), "worker must actually enter the blocked run-lock query"
                assert locker.scalar(select(func.clock_timestamp())) < expiry
                time.sleep(.55)  # Bounded real lock wait; expiry occurs while the query is waiting.
            with pytest.raises(ValueError):
                future.result(timeout=5)
    finally:
        event.remove(engine, "before_cursor_execute", entered_query)
    assert facts(session_factory, store, claim)[1] == []


def test_locked_store_timeout_is_bounded_safe_and_transaction_local(session_factory, users):
    budget, _, store, claim, _, _ = prepare(session_factory, users)
    before = facts(session_factory, store, claim)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with session_factory.begin() as locker:
            locker.scalar(select(SupportRun).where(SupportRun.id == claim.run_id).with_for_update())
            future = pool.submit(reserve, budget, claim, timeout_ms=50)
            with pytest.raises(RuntimeError) as caught:
                future.result(timeout=3)
            assert caught.value.code == "call_storage_unavailable"
            assert "SELECT" not in str(caught.value)
    assert facts(session_factory, store, claim) == before
    with session_factory() as session:
        assert session.scalar(text("SHOW lock_timeout")) == "0"


def test_real_child_exit_after_reservation_keeps_uncertain_send_and_consumed_quota(session_factory, users):
    budget, runtime, store, claim, _, _ = prepare(session_factory, users)
    engine = session_factory.kw["bind"]
    assert engine.url.database == "research_test"
    script = """
import os,sys
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from techresearch.support.runtime import SupportRunRuntime,SupportClaim
from techresearch.support.calls import SupportCallBudget
url=os.environ['RESEARCH_TEST_DATABASE_URL']
assert url.endswith('/research_test')
runtime=SupportRunRuntime(sessionmaker(create_engine(url),expire_on_commit=False))
claim=SupportClaim(sys.argv[1],sys.argv[2],int(sys.argv[3]),os.environ['SUPPORT_TEST_LEASE_TOKEN'])
permit=SupportCallBudget(runtime).reserve(claim,category='mcp',operation_key='observation:1',invocation_key='child:1',request_fingerprint='a'*64)
assert permit is not None and permit.fresh
os._exit(77)
"""
    env = {**os.environ, "RESEARCH_TEST_DATABASE_URL": engine.url.render_as_string(hide_password=False),
           "SUPPORT_TEST_LEASE_TOKEN": claim.lease_token}
    child = subprocess.run([sys.executable, "-X", "utf8", "-c", script, claim.owner_id, claim.run_id, "1"],
                           env=env, capture_output=True, text=True, timeout=20)
    assert child.returncode == 77, child.stderr[-1000:]
    state, rows, _ = facts(session_factory, store, claim)
    assert len(rows) == 1 and rows[0]["status"] == "reserved" and rows[0]["finished_at"] is None
    assert state[0]["tool_calls"] == 1
    runtime.clock = None
    expire_run(session_factory, claim.run_id)  # Explicit synthetic expiry, not a measured outage.
    replacement = runtime.claim(claim.owner_id, claim.run_id)
    assert replacement.attempt == 2
    second = reserve(budget, replacement, invocation="parent:retry")
    assert_permit(second)
    state, rows, _ = facts(session_factory, store, replacement)
    assert state[0]["tool_calls"] == 2 and len(rows) == 2
    assert rows[0]["attempt"] == 1 and rows[0]["status"] == "reserved"


@pytest.mark.parametrize("category", ["retrieve", "mcp"])
def test_zero_tool_budget_rejects_the_first_dispatch_without_mutation(session_factory, users, category):
    budget, _, store, claim, _, _ = prepare(session_factory, users, tools=0)
    before = facts(session_factory, store, claim)
    with pytest.raises(RuntimeError) as caught:
        reserve(budget, claim, category=category)
    assert caught.value.code == "tool_budget_exceeded"
    assert facts(session_factory, store, claim) == before


def test_retrieval_and_mcp_share_one_cumulative_tool_budget(session_factory, users):
    budget, _, store, claim, _, _ = prepare(session_factory, users, tools=2)
    assert_permit(reserve(budget, claim, category="retrieve"))
    assert_permit(reserve(budget, claim, category="mcp", invocation="mcp:2"))
    before = facts(session_factory, store, claim)
    with pytest.raises(RuntimeError) as caught:
        reserve(budget, claim, category="retrieve", invocation="retrieve:3")
    assert caught.value.code == "tool_budget_exceeded" and before[0][0]["tool_calls"] == 2
    assert facts(session_factory, store, claim) == before


def test_completion_clock_cannot_move_before_the_reservation(session_factory, users):
    budget, _, store, claim, clock, _ = prepare(session_factory, users)
    clock.advance(.001)
    permit = reserve(budget, claim)
    assert_permit(permit)
    before = facts(session_factory, store, claim)
    clock.advance(-.001)
    with pytest.raises(ValueError):
        budget.finish(claim, permit.id, status="succeeded")
    assert facts(session_factory, store, claim) == before


def test_completion_does_not_relabel_uncertain_call_history_as_success(session_factory, users):
    budget, _, store, claim, _, _ = prepare(session_factory, users)
    permit = reserve(budget, claim)
    assert_permit(permit)
    with session_factory.begin() as session:
        session.get(SupportRun, claim.run_id).call_budget_state = "legacy_unknown"
    before = facts(session_factory, store, claim)
    with pytest.raises(RuntimeError) as caught:
        budget.finish(claim, permit.id, status="succeeded")
    assert caught.value.code == "legacy_call_usage_unknown"
    after = facts(session_factory, store, claim)
    assert after[1] == before[1] and after[0][0]["tool_calls"] == 1 and after[0][0]["status"] == "failed"


@pytest.mark.parametrize("trace", ["event", "graph", "counter"])
def test_unknown_queue_with_execution_trace_cannot_gain_fresh_call_history(session_factory, users, trace):
    store = SupportEventStore(session_factory)
    created = store.append_user_message(users[0], "有痕迹旧排队", "检查任务", uuid4().hex)
    with session_factory.begin() as session:
        run = session.get(SupportRun, created["run_id"])
        run.call_budget_state = "legacy_unknown"
        if trace == "event":
            run.next_seq = 2
            session.add(SupportRunEvent(run_id=run.id, attempt=1, seq=2, type="decision", payload={}))
        elif trace == "graph":
            run.graph_checkpoint_id = "old-pointer"
        else:
            run.tool_calls = 1
    with pytest.raises(ValueError):
        SupportRunRuntime(session_factory).claim(users[0], created["run_id"])
    state, audits = saved(session_factory, created["run_id"])
    assert state["call_budget_state"] == "legacy_unknown" and state["status"] == "failed" and not audits


def test_expired_unknown_history_closes_only_known_lease_time_without_new_attempt(session_factory, users):
    _, runtime, store, claim, clock, _ = prepare(session_factory, users)
    with session_factory.begin() as session:
        session.get(SupportRun, claim.run_id).call_budget_state = "legacy_unknown"
    clock.advance(61)
    with pytest.raises(RuntimeError) as caught:
        runtime.claim(claim.owner_id, claim.run_id)
    assert caught.value.code == "legacy_call_usage_unknown"
    (run, audits), rows, _ = facts(session_factory, store, claim)
    assert run["active_ms"] == audits[0]["active_ms"] == 60000
    assert len(audits) == 1 and audits[0]["status"] == "expired" and not rows


def test_unknown_history_failure_event_error_rolls_back_the_whole_closure(session_factory, users):
    budget, _, store, claim, _, created = prepare(session_factory, users)
    draft = store.ensure_assistant_message(claim.owner_id, claim.run_id, expected_attempt=1, lease_token=claim.lease_token)
    store.append_message_delta(claim.owner_id, claim.run_id, draft["id"], "保留正文", expected_attempt=1, lease_token=claim.lease_token)
    with session_factory.begin() as session:
        session.get(SupportRun, claim.run_id).call_budget_state = "legacy_unknown"
    before = facts(session_factory, store, claim)
    snapshot = store.snapshot(claim.owner_id, created["conversation_id"])

    def fail(_mapper, _connection, target):
        if target.run_id == claim.run_id and target.type == "run.failed":
            raise OSError("private history failure fixture")

    event.listen(SupportRunEvent, "before_insert", fail)
    try:
        with pytest.raises(RuntimeError) as caught:
            reserve(budget, claim)
        assert caught.value.code == "call_storage_unavailable"
    finally:
        event.remove(SupportRunEvent, "before_insert", fail)
    assert facts(session_factory, store, claim) == before
    assert store.snapshot(claim.owner_id, created["conversation_id"]) == snapshot


@pytest.mark.parametrize("timeout", [0, -1, True])
def test_invalid_storage_timeout_is_rejected_without_ledger_side_effects(session_factory, users, timeout):
    budget, _, store, claim, _, _ = prepare(session_factory, users)
    before = facts(session_factory, store, claim)
    with pytest.raises(ValueError):
        reserve(budget, claim, timeout_ms=timeout)
    assert facts(session_factory, store, claim) == before


async def test_runtime_preserves_the_history_failure_already_committed_by_call_service(session_factory, users):
    budget, runtime, store, claim, _, _ = prepare(session_factory, users)

    class Engine:
        async def run(self, *args, **kwargs):
            with session_factory.begin() as session:
                session.get(SupportRun, claim.run_id).call_budget_state = "legacy_unknown"
            reserve(budget, claim)

    with pytest.raises(RuntimeError) as caught:
        await runtime.execute(claim, Engine(), "检查任务")
    assert caught.value.code == "legacy_call_usage_unknown"
    events = store.events_after(claim.owner_id, claim.run_id)
    assert [item["type"] for item in events].count("run.failed") == 1
    assert events[-1]["payload"]["error"] == "CallHistoryUnknown"
