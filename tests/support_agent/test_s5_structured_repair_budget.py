"""One durable structured repair permission per run, before any resend.

Actual PostgreSQL tests use the existing isolated research_test fixture; clocks,
remote operations and error bodies are explicit test fixtures. Root alone runs
these tests. No model, HTTP provider, MCP, Docker or live history is accessed.
"""

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from threading import Barrier

import pytest
from sqlalchemy import event

from techresearch.providers import ProviderError
from techresearch.storage import SupportCallReservation
from techresearch.support.calls import CallReservationConflict
from techresearch.support.checkpoints import request_hash
from techresearch.support.dispatch import CallDispatcher
from techresearch.support.errors import CallStorageUnavailable, StructuredRepairOutcomeUnknown
from techresearch.support.events import EventConflict

from .test_s5_call_budget import facts, prepare

INVOCATION = "structured-repair:1"
OPERATION = "decide.repair:1"
FINGERPRINT = "a" * 64
REQUEST = {"request_sha256": "b" * 64, "repair": "structured-output-only"}


def repair(budget, claim, **changes):
    return budget.reserve_repair(
        claim, operation_key=changes.get("operation_key", OPERATION),
        request_fingerprint=changes.get("request_fingerprint", FINGERPRINT),
    )


def test_repair_permission_is_fixed_run_identity_and_consumes_existing_decision_quota(session_factory, users):
    budget, _, store, claim, _, _ = prepare(session_factory, users)
    permit = repair(budget, claim)
    assert permit.fresh is True and permit.status == "reserved"
    state, rows, _ = facts(session_factory, store, claim)
    assert len(rows) == 1 and rows[0]["invocation_key"] == INVOCATION
    assert rows[0]["operation_key"] == OPERATION and rows[0]["request_fingerprint"] == FINGERPRINT
    assert rows[0]["category"] == "decide" and rows[0]["attempt"] == claim.attempt
    assert state[0]["decision_calls"] == 1 and state[0]["tool_calls"] == 0
    assert state[0]["max_decisions"] == 12 and state[0]["max_tool_calls"] == 20


@pytest.mark.parametrize("status", ["reserved", "succeeded", "failed"])
@pytest.mark.parametrize("takeover", [False, True])
def test_same_repair_identity_never_reauthorizes_any_status_or_attempt(session_factory, users, status, takeover):
    budget, runtime, store, first, clock, _ = prepare(session_factory, users)
    permit = repair(budget, first)
    if status != "reserved":
        budget.finish(first, permit.id, status=status)
    claim = first
    if takeover:
        clock.advance(60)
        claim = runtime.claim(first.owner_id, first.run_id)
        assert claim.attempt == 2
    before = facts(session_factory, store, claim)
    repeated = repair(budget, claim)
    assert repeated.id == permit.id and repeated.fresh is False and repeated.status == status
    assert facts(session_factory, store, claim) == before
    assert before[0][0]["decision_calls"] == 1 and len(before[1]) == 1
    assert before[1][0]["attempt"] == first.attempt


@pytest.mark.parametrize("change", [{"operation_key": "decide.repair:2"},
                                     {"request_fingerprint": "c" * 64}])
@pytest.mark.parametrize("takeover", [False, True])
def test_other_operation_or_request_cannot_borrow_the_run_repair_permission(session_factory, users, change, takeover):
    budget, runtime, store, claim, clock, _ = prepare(session_factory, users)
    repair(budget, claim)
    if takeover:
        clock.advance(60)
        claim = runtime.claim(claim.owner_id, claim.run_id)
    before = facts(session_factory, store, claim)
    with pytest.raises(CallReservationConflict):
        repair(budget, claim, **change)
    assert facts(session_factory, store, claim) == before


@pytest.mark.parametrize("category", ["decide", "mcp", "retrieve", "compose"])
def test_ordinary_reservation_cannot_claim_reserved_repair_identity(session_factory, users, category):
    budget, _, store, claim, _, _ = prepare(session_factory, users)
    before = facts(session_factory, store, claim)
    with pytest.raises(ValueError):
        budget.reserve(claim, category=category, invocation_key=INVOCATION,
                       operation_key=OPERATION, request_fingerprint=FINGERPRINT)
    assert facts(session_factory, store, claim) == before


def test_repair_has_no_separate_extra_decision_allowance(session_factory, users):
    budget, _, store, claim, _, _ = prepare(session_factory, users, decisions=1)
    budget.reserve(claim, category="decide", invocation_key="ordinary-decision:1",
                   operation_key="decide:1", request_fingerprint="d" * 64)
    before = facts(session_factory, store, claim)
    with pytest.raises(RuntimeError) as caught:
        repair(budget, claim)
    assert caught.value.code == "decision_budget_exceeded"
    assert facts(session_factory, store, claim) == before


def test_concurrent_repair_callers_receive_one_fresh_permission_and_one_nonfresh(session_factory, users):
    budget, _, store, claim, _, _ = prepare(session_factory, users)
    barrier = Barrier(2)

    def reserve_one(_):
        barrier.wait(timeout=5)
        return repair(budget, claim)

    with ThreadPoolExecutor(max_workers=2) as pool:
        permits = list(pool.map(reserve_one, range(2)))
    assert sum(permit.fresh for permit in permits) == 1
    assert permits[0].id == permits[1].id
    state, rows, _ = facts(session_factory, store, claim)
    assert len(rows) == 1 and rows[0]["invocation_key"] == INVOCATION
    assert state[0]["decision_calls"] == 1


@pytest.mark.asyncio
async def test_repair_dispatch_uses_durable_repair_reservation_before_remote_entry(session_factory, users, monkeypatch):
    budget, _, store, claim, _, _ = prepare(session_factory, users)
    calls, external = [], []
    original = budget.reserve_repair

    def record(caller, **kwargs):
        calls.append((caller, deepcopy(kwargs)))
        return original(caller, **kwargs)

    async def work():
        state, rows, _ = facts(session_factory, store, claim)
        assert len(rows) == 1 and rows[0]["invocation_key"] == INVOCATION
        assert rows[0]["status"] == "reserved" and state[0]["decision_calls"] == 1
        external.append("called")
        return {"kind": "finish", "answer": "Explicit structured-repair fixture result"}

    monkeypatch.setattr(budget, "reserve_repair", record)
    result = await CallDispatcher(budget, claim).invoke_repair(OPERATION, REQUEST, work)
    assert result["kind"] == "finish" and external == ["called"]
    assert len(calls) == 1 and calls[0][0] == claim
    assert calls[0][1]["operation_key"] == OPERATION
    assert calls[0][1]["request_fingerprint"] == request_hash({"category": "decide", "request": REQUEST})
    assert facts(session_factory, store, claim)[1][0]["status"] == "succeeded"


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["reserved", "succeeded", "failed"])
async def test_repair_dispatch_nonfresh_is_unknown_and_never_calls_remote_work(session_factory, users, status):
    budget, _, store, claim, _, _ = prepare(session_factory, users)
    permit = repair(budget, claim, request_fingerprint=request_hash({"category": "decide", "request": REQUEST}))
    if status != "reserved":
        budget.finish(claim, permit.id, status=status)
    before, external = facts(session_factory, store, claim), []

    async def work():
        external.append("must-not-send")

    with pytest.raises(StructuredRepairOutcomeUnknown) as caught:
        await CallDispatcher(budget, claim).invoke_repair(OPERATION, REQUEST, work)
    assert caught.value.code == "structured_repair_outcome_unknown"
    assert external == [] and facts(session_factory, store, claim) == before


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [ProviderError("controlled HTTP error"), ValueError("controlled schema error")])
async def test_remote_http_or_schema_failure_finishes_repair_failed_without_refunding(session_factory, users, error):
    budget, _, store, claim, _, _ = prepare(session_factory, users)

    async def work():
        raise error

    with pytest.raises(type(error)) as caught:
        await CallDispatcher(budget, claim).invoke_repair(OPERATION, REQUEST, work)
    assert caught.value is error
    state, rows, _ = facts(session_factory, store, claim)
    assert len(rows) == 1 and rows[0]["invocation_key"] == INVOCATION
    assert rows[0]["status"] == "failed" and state[0]["decision_calls"] == 1


@pytest.mark.asyncio
async def test_cancelled_remote_wait_keeps_repair_reserved_and_never_reauthorizes(session_factory, users):
    budget, _, store, claim, _, _ = prepare(session_factory, users)

    async def work():
        raise asyncio.CancelledError()

    with pytest.raises(asyncio.CancelledError):
        await CallDispatcher(budget, claim).invoke_repair(OPERATION, REQUEST, work)
    state, rows, _ = facts(session_factory, store, claim)
    assert len(rows) == 1 and rows[0]["invocation_key"] == INVOCATION
    assert rows[0]["status"] == "reserved" and state[0]["decision_calls"] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("when", ["before", "after-reserve"])
async def test_cancel_before_or_after_repair_reservation_blocks_remote_entry(session_factory, users, monkeypatch, when):
    budget, _, store, claim, _, _ = prepare(session_factory, users)
    cancelled, external = asyncio.Event(), []
    if when == "before":
        cancelled.set()
    else:
        original = budget.reserve_repair

        def cancel_after_commit(caller, **kwargs):
            permit = original(caller, **kwargs)
            cancelled.set()
            return permit

        monkeypatch.setattr(budget, "reserve_repair", cancel_after_commit)

    async def work():
        external.append("must-not-send")
        return {}

    with pytest.raises(EventConflict):
        await CallDispatcher(budget, claim).invoke_repair(OPERATION, REQUEST, work, cancel_event=cancelled)
    _, rows, _ = facts(session_factory, store, claim)
    assert external == []
    assert len(rows) == (0 if when == "before" else 1)
    if rows:
        assert rows[0]["invocation_key"] == INVOCATION and rows[0]["status"] == "reserved"


@pytest.mark.asyncio
async def test_repair_database_failure_returns_no_remote_permission_or_private_error(session_factory, users):
    budget, _, store, claim, _, _ = prepare(session_factory, users)
    before, external = facts(session_factory, store, claim), []
    private = "controlled-private-DSN-password"

    def fail_insert(_mapper, _connection, row):
        if row.run_id == claim.run_id:
            raise OSError(private)

    async def work():
        external.append("must-not-send")

    event.listen(SupportCallReservation, "before_insert", fail_insert)
    try:
        with pytest.raises(CallStorageUnavailable) as caught:
            await CallDispatcher(budget, claim).invoke_repair(OPERATION, REQUEST, work)
        assert private not in str(caught.value)
    finally:
        event.remove(SupportCallReservation, "before_insert", fail_insert)
    assert external == [] and facts(session_factory, store, claim) == before
