"""B05-E2b: same-run admission, durable claim and real graph continuation.

research_test only. Providers and process-loss exceptions are explicit fixtures;
the graph, official PostgreSQL saver, API and transactions are product paths.
"""

import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from uuid import uuid4

import pytest
from sqlalchemy import event, select
from sqlalchemy.exc import OperationalError

from techresearch.storage import (
    SupportCallReservation,
    SupportConversation,
    SupportResumeRequest,
    SupportRun,
    SupportRunAttempt,
    SupportRunEvent,
    SupportRunOutbox,
)
from techresearch.support.agent import SupportReActEngine
from techresearch.support.checkpoints import SupportGraphPersistence
from techresearch.support.context import ContextError, EnvironmentCatalog
from techresearch.support.events import EventConflict
from techresearch.support.recovery import RecoveryUnavailable
from techresearch.support.reports import SupportReportService
from techresearch.support.runtime import SupportClaim

from .test_s5_retry import prepared, rows
from .test_s5_retry import retry_api as retry_api


def resume(service, owner, created, key=None, attempt=1):
    return service.resume(owner, created["run_id"], str(uuid4()) if key is None else key, attempt)


def facts(sessions, created):
    with sessions() as session:
        grants = list(
            session.scalars(
                select(SupportResumeRequest).where(SupportResumeRequest.run_id == created["run_id"])
            )
        )
        values = [{c.name: getattr(row, c.name) for c in row.__table__.columns} for row in grants]
    return rows(sessions, created["conversation_id"]), values


def claim_for_fixture(sessions, owner, created):
    with sessions() as session:
        audit = session.get(SupportRunAttempt, (created["run_id"], 1))
        return SupportClaim(owner, created["run_id"], 1, audit.lease_token)


@pytest.mark.parametrize("status", ["failed", "partial", "timed_out"])
def test_resume_persists_one_authorization_and_claims_new_attempt_without_reset(
    session_factory, users, status
):
    owner, store, runtime, created, service = prepared(session_factory, users, status=status)
    before = facts(session_factory, created)
    key = str(uuid4())
    receipt = resume(service, owner, created, key)
    assert receipt is not None, "a known unfinished run must receive a durable resume acceptance"
    assert receipt["run_id"] == created["run_id"] and receipt["client_request_id"] == key
    assert (receipt["from_attempt"], receipt["target_attempt"]) == (1, 2)
    state, grants = facts(session_factory, created)
    assert len(grants) == 1 and grants[0]["id"] == receipt["id"]
    assert len(state["support_runs"]) == 1 and len(state["support_run_attempts"]) == 1
    old, queued = before[0]["support_runs"][0], state["support_runs"][0]
    assert queued["status"] == "queued" and queued["attempt"] == 1
    for field in (
        "first_started_at",
        "active_ms",
        "decision_calls",
        "tool_calls",
        "context_snapshot",
        "context_revision",
        "max_attempts",
        "max_active_ms",
        "max_wall_ms",
        "max_decisions",
        "max_tool_calls",
    ):
        assert queued[field] == old[field], field
    assert state["support_run_attempts"] == before[0]["support_run_attempts"]
    assert state["support_messages"] == before[0]["support_messages"]
    tail = store.events_after(owner, created["run_id"])
    assert tail[-1]["type"] == "run.resume_requested"
    assert tail[-1]["seq"] == receipt["accepted_seq"] == old["next_seq"] + 1
    assert tail[-1]["payload"]["request_id"] == receipt["id"]
    claim = runtime.claim(owner, created["run_id"])
    assert claim is not None and claim.attempt == 2
    assert claim.lease_token != before[0]["support_run_attempts"][0]["lease_token"]
    state, _ = facts(session_factory, created)
    assert state["support_runs"][0]["first_started_at"] == old["first_started_at"]
    assert sorted(row["attempt"] for row in state["support_run_attempts"]) == [1, 2]
    assert runtime.claim(owner, claim.run_id) is None


@pytest.mark.parametrize(
    "status", ["queued", "running", "completed", "cancelled", "awaiting_input"]
)
def test_resume_rejects_nonresumable_state_without_writes(session_factory, users, status):
    owner, _, _, created, service = prepared(session_factory, users, status=status)
    before = facts(session_factory, created)
    with pytest.raises(EventConflict) as caught:
        resume(service, owner, created)
    assert caught.value.code == "invalid_transition"
    assert facts(session_factory, created) == before


def test_resume_same_key_replays_after_claim_completion_and_cancel_without_requeue(
    session_factory, users
):
    owner, store, runtime, created, service = prepared(session_factory, users)
    key = str(uuid4())
    accepted = resume(service, owner, created, key)
    assert accepted is not None
    assert resume(service, owner, created, key.upper().replace("-", "")) == accepted
    with pytest.raises(EventConflict) as caught:
        resume(service, owner, created, key, attempt=2)
    assert caught.value.code == "idempotency_conflict"
    claim = runtime.claim(owner, created["run_id"])
    store.append_event(
        owner, claim.run_id, "run.completed", {}, expected_attempt=2, lease_token=claim.lease_token
    )
    before = facts(session_factory, created)
    assert resume(service, owner, created, key) == accepted
    assert facts(session_factory, created) == before


@pytest.mark.parametrize("invalid", [None, True, "1", 0, 3])
def test_service_requires_strict_attempt_identity(session_factory, users, invalid):
    owner, _, _, created, service = prepared(session_factory, users)
    with pytest.raises(ValueError):
        resume(service, owner, created, attempt=invalid)


@pytest.mark.parametrize(
    "damage",
    [
        "time_unknown",
        "calls_unknown",
        "missing_start",
        "unclosed_audit",
        "running_audit",
        "active_mismatch",
        "call_mismatch",
        "terminal_type",
        "terminal_attempt",
    ],
)
def test_resume_does_not_turn_untrusted_history_into_new_budget(session_factory, users, damage):
    owner, _, _, created, service = prepared(session_factory, users)
    with session_factory.begin() as session:
        run = session.get(SupportRun, created["run_id"])
        audit = session.get(SupportRunAttempt, (run.id, 1))
        if damage == "time_unknown":
            run.budget_state = "legacy_unknown"
        elif damage == "calls_unknown":
            run.call_budget_state = "legacy_unknown"
        elif damage == "missing_start":
            run.first_started_at = None
        elif damage == "unclosed_audit":
            audit.ended_at = None
        elif damage == "running_audit":
            audit.status, audit.ended_at = "running", None
        elif damage == "active_mismatch":
            run.active_ms += 1
        elif damage == "call_mismatch":
            run.decision_calls += 1
        else:
            terminal = session.scalar(
                select(SupportRunEvent).where(
                    SupportRunEvent.run_id == run.id, SupportRunEvent.seq == run.next_seq
                )
            )
            if damage == "terminal_type":
                terminal.type = "tool.completed"
            else:
                terminal.attempt = 2
    before = facts(session_factory, created)
    with pytest.raises(EventConflict):
        resume(service, owner, created)
    assert facts(session_factory, created) == before


@pytest.mark.parametrize("limit", ["attempt", "active", "wall"])
def test_resume_refuses_exhausted_cumulative_budget_without_mutating_terminal(
    session_factory, users, limit
):
    owner, _, _, created, service = prepared(session_factory, users)
    with session_factory.begin() as session:
        run = session.get(SupportRun, created["run_id"])
        if limit == "attempt":
            run.max_attempts = 1
        elif limit == "active":
            run.active_ms = run.max_active_ms
            session.get(SupportRunAttempt, (run.id, 1)).active_ms = run.active_ms
        else:
            service.clock = lambda: run.first_started_at + timedelta(milliseconds=run.max_wall_ms)
    before = facts(session_factory, created)
    with pytest.raises(EventConflict) as caught:
        resume(service, owner, created)
    assert (
        caught.value.code
        == {
            "attempt": "attempt_budget_exceeded",
            "active": "active_budget_exceeded",
            "wall": "wall_budget_exceeded",
        }[limit]
    )
    assert facts(session_factory, created) == before


def test_resume_keeps_exact_call_limits_and_ambiguous_reservations(session_factory, users):
    owner, _, runtime, created, service = prepared(session_factory, users)
    with session_factory.begin() as session:
        run = session.get(SupportRun, created["run_id"])
        run.max_decisions = run.decision_calls = 1
        run.max_tool_calls = run.tool_calls = 1
        for category in ("decide", "mcp"):
            session.add(
                SupportCallReservation(
                    run_id=run.id,
                    attempt=1,
                    invocation_key=category + ":old",
                    operation_key=category + ":1",
                    request_fingerprint="a" * 64,
                    category=category,
                    reserved_at=run.first_started_at,
                )
            )
    accepted = resume(service, owner, created)
    assert accepted is not None and runtime.claim(owner, created["run_id"]).attempt == 2
    state, _ = facts(session_factory, created)
    assert state["support_runs"][0]["decision_calls"] == state["support_runs"][0]["tool_calls"] == 1
    assert all(
        row["status"] == "reserved" and row["attempt"] == 1
        for row in state["support_call_reservations"]
    )


@pytest.mark.parametrize("when", ["accept", "claim"])
def test_resume_revalidates_original_environment_and_keeps_context_snapshot(
    session_factory, users, when
):
    catalog = EnvironmentCatalog(
        [{"id": "demo", "title": "原环境", "owner_ids": [users[0]], "service_ids": ["worker"]}]
    )
    owner, store, runtime, created, service = prepared(
        session_factory,
        users,
        catalog=catalog,
        context={"environment_id": "demo", "service_id": "worker"},
    )
    with session_factory.begin() as session:
        conversation = session.get(SupportConversation, created["conversation_id"])
        conversation.confirmed_context, conversation.context_revision = {}, 2
    if when == "accept":
        service.catalog = EnvironmentCatalog()
        with pytest.raises(ContextError):
            resume(service, owner, created)
    else:
        assert resume(service, owner, created) is not None
        runtime.catalog = EnvironmentCatalog()
        assert runtime.claim(owner, created["run_id"]) is None
        snapshot = store.snapshot(owner, created["conversation_id"])
        assert snapshot["runs"][0]["status"] == "failed"
        assert snapshot["runs"][0]["context_snapshot"] == created["context_snapshot"]
        assert len(facts(session_factory, created)[0]["support_run_attempts"]) == 1


@pytest.mark.parametrize("reason", ["cancel", "wall"])
def test_pending_resume_cancel_or_wall_timeout_preserves_closed_audit(
    session_factory, users, reason
):
    owner, store, runtime, created, service = prepared(session_factory, users)
    assert resume(service, owner, created) is not None
    before = facts(session_factory, created)
    if reason == "cancel":
        store.cancel(owner, created["run_id"])
    else:
        old = before[0]["support_runs"][0]
        runtime.clock = lambda: old["first_started_at"] + timedelta(milliseconds=old["max_wall_ms"])
        assert runtime.claim(owner, created["run_id"]) is None
    state, grants = facts(session_factory, created)
    assert state["support_runs"][0]["status"] == (
        "cancelled" if reason == "cancel" else "timed_out"
    )
    assert state["support_runs"][0]["budget_state"] == "tracked"
    assert state["support_run_attempts"] == before[0]["support_run_attempts"]
    assert grants == before[1]
    assert runtime.claim(owner, created["run_id"]) is None


def test_resume_does_not_reuse_old_worker_token_or_show_old_error(session_factory, users):
    owner, store, runtime, created, service = prepared(session_factory, users)
    old_claim = claim_for_fixture(session_factory, owner, created)
    old_report = SupportReportService(session_factory).create(owner, created["run_id"], "old")
    assert resume(service, owner, created) is not None
    assert "error" not in store.snapshot(owner, created["conversation_id"])["runs"][0]
    claim = runtime.claim(owner, created["run_id"])
    with pytest.raises(EventConflict):
        store.append_event(
            owner,
            created["run_id"],
            "tool.completed",
            {},
            expected_attempt=1,
            lease_token=old_claim.lease_token,
        )
    # Fail before a new draft exists: a new report must not reuse old partial.
    store.append_event(
        owner,
        created["run_id"],
        "run.failed",
        {"error": "NewFailure", "message": "new failure"},
        expected_attempt=2,
        lease_token=claim.lease_token,
    )
    report = SupportReportService(session_factory).create(owner, created["run_id"], "new")
    assert report["data"]["answer"] == ""
    assert report["data"]["error"]["type"] == "NewFailure"
    assert (
        SupportReportService(session_factory).get(owner, created["run_id"], 1)["markdown"]
        == old_report["markdown"]
    )


@pytest.mark.parametrize("mode", ["same", "different", "message", "retry"])
def test_concurrent_resume_uses_one_conversation_slot(session_factory, users, mode):
    owner, store, _, created, service = prepared(session_factory, users)
    key, barrier = str(uuid4()), Barrier(2)

    def request(index):
        barrier.wait(timeout=4)
        try:
            if index and mode == "message":
                return store.append_user_message(
                    owner, "", "新消息", str(uuid4()), created["conversation_id"]
                )
            if index and mode == "retry":
                return service.retry(owner, created["run_id"], str(uuid4()))
            return resume(
                service, owner, created, str(uuid4()) if index and mode == "different" else key
            )
        except EventConflict as exc:
            return exc

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = [task.result(timeout=8) for task in [pool.submit(request, i) for i in (0, 1)]]
    good = [row for row in results if isinstance(row, dict)]
    assert len(good) == (2 if mode == "same" else 1), results
    if mode == "same":
        assert good[0] == good[1]
    assert (
        sum(
            row["status"] in {"running", "queued"}
            for row in facts(session_factory, created)[0]["support_runs"]
        )
        == 1
    )


@pytest.mark.parametrize("stage", ["event", "grant", "outbox", "commit"])
def test_resume_transaction_failure_is_safe_and_atomic(session_factory, users, stage):
    owner, _, _, created, service = prepared(session_factory, users)
    with session_factory.begin() as session:
        session.scalar(
            select(SupportRunOutbox).where(SupportRunOutbox.run_id == created["run_id"])
        ).published_at = session.get(SupportRun, created["run_id"]).updated_at
    before = facts(session_factory, created)
    engine = session_factory.kw["bind"]

    def fail(*args):
        if stage == "commit":
            raise OSError("PRIVATE_COMMIT secret")
        sql = args[2]
        if (
            (stage == "event" and sql.startswith("INSERT INTO support_run_events "))
            or (stage == "grant" and sql.startswith("INSERT INTO support_resume_requests "))
            or (stage == "outbox" and sql.startswith("UPDATE support_run_outbox "))
        ):
            raise OperationalError("PRIVATE_SQL", {}, Exception("PRIVATE_DSN secret"))

    kind = "commit" if stage == "commit" else "before_cursor_execute"
    event.listen(engine, kind, fail)
    try:
        with pytest.raises(RecoveryUnavailable) as caught:
            resume(service, owner, created)
        assert "PRIVATE" not in str(caught.value)
    finally:
        event.remove(engine, kind, fail)
    assert facts(session_factory, created) == before


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"client_request_id": "bad", "expected_attempt": 1},
        {"client_request_id": str(uuid4()), "expected_attempt": True},
        {"client_request_id": str(uuid4()), "expected_attempt": "1"},
        {"client_request_id": str(uuid4()), "expected_attempt": 0},
        {"client_request_id": str(uuid4()), "expected_attempt": 1, "max_tool_calls": 99},
    ],
)
def test_resume_api_input_rejects_implicit_identity_or_overrides(retry_api, body):
    client, _, _, created = retry_api
    assert client.post(f"/api/v2/runs/{created['run_id']}/resume", json=body).status_code == 422


def test_resume_api_accepts_and_replays_and_preserves_auth(retry_api, session_factory, users):
    client, _, _, created = retry_api
    path = f"/api/v2/runs/{created['run_id']}/resume"
    body = {"client_request_id": str(uuid4()), "expected_attempt": 1}
    assert client.post(path, json=body, headers={"Authorization": ""}).status_code == 401
    first = client.post(path, json=body)
    assert first.status_code == 202, first.text
    assert client.post(path, json=body).json() == first.json()
    _, _, _, foreign, _ = prepared(session_factory, users[::-1])
    for run_id in (foreign["run_id"], str(uuid4())):
        response = client.post(f"/api/v2/runs/{run_id}/resume", json=body)
        assert response.status_code == 404 and response.json()["code"] == "not_found"


class EmptyRetrieval:
    async def search(self, *args, **kwargs):
        return []


def formal_failure(sessions, users, counter, *, mode="decide", max_decisions=None):
    owner, store, runtime, created, service = prepared(sessions, users, status="running")
    claim = claim_for_fixture(sessions, owner, created)
    if max_decisions is not None:
        with sessions.begin() as session:
            session.get(SupportRun, created["run_id"]).max_decisions = max_decisions
    observations = []

    class ProcessLoss(BaseException):
        pass

    class Provider:
        async def generate(self, system, prompt, schema):
            data = json.loads(prompt)
            observations.append(data["observations"])
            if mode == "decide" or (mode == "after_retrieve" and data["observations"]):
                raise RuntimeError("scripted decision failure")
            return schema.model_validate(
                {"kind": "retrieve", "query": "队列"}
                if mode == "after_retrieve"
                else {"kind": "finish", "answer": "scripted intent"}
            )

        async def stream_text(self, system, prompt):
            yield "旧尝试已提交正文"
            if mode == "stream_loss":
                raise ProcessLoss()
            raise RuntimeError("scripted incomplete answer")

    engine = SupportReActEngine(
        Provider(),
        EmptyRetrieval(),
        object(),
        owner_id=owner,
        counter=counter,
        persistence=SupportGraphPersistence(sessions, claim),
    )
    question, messages = runtime.load_question(owner, created["run_id"], include_history=True)
    if mode == "ended":
        result = asyncio.run(runtime.execute(claim, engine, question, messages=messages))
        assert result.status == "partial"
    else:
        with pytest.raises(ProcessLoss if mode == "stream_loss" else RuntimeError):
            asyncio.run(runtime.execute(claim, engine, question, messages=messages))
        if mode == "stream_loss":
            # Explicit controlled closure after a synthetic process-loss exception;
            # this fixture does not claim a real worker process/broker failure.
            store.append_event(
                owner,
                claim.run_id,
                "run.failed",
                {"error": "FixtureProcessLoss"},
                expected_attempt=1,
                lease_token=claim.lease_token,
            )
    return owner, store, runtime, created, service, observations


@pytest.mark.parametrize("mode", ["decide", "after_retrieve", "stream_loss"])
def test_resume_formal_worker_continues_official_checkpoint_and_keeps_attempt_body_separate(
    session_factory, users, monkeypatch, support_worker_sizing_counter, mode
):
    from techresearch import worker

    owner, store, _, created, service, _ = formal_failure(
        session_factory, users, support_worker_sizing_counter, mode=mode
    )
    old = facts(session_factory, created)
    receipt = resume(service, owner, created)
    assert receipt is not None
    prompts = []

    class Provider:
        async def generate(self, system, prompt, schema):
            prompts.append(json.loads(prompt))
            return schema.model_validate({"kind": "finish", "answer": "scripted new intent"})

        async def stream_text(self, system, prompt):
            yield "新尝试独立正文"

    monkeypatch.setattr(worker, "make_sessions", lambda config: session_factory)
    monkeypatch.setattr(worker, "Bailian", lambda config: Provider())
    result = worker.support_run.run(created["run_id"])
    assert result["status"] == "completed" and result["attempt"] == 2
    snapshot = store.snapshot(owner, created["conversation_id"])
    assert "error" not in snapshot["runs"][0]
    report = SupportReportService(session_factory).create(
        owner, created["run_id"], "resumed-report"
    )
    assert report["data"]["answer"] == "新尝试独立正文" and "error" not in report["data"]
    state, _ = facts(session_factory, created)
    assert (
        state["support_runs"][0]["first_started_at"]
        == old[0]["support_runs"][0]["first_started_at"]
    )
    if mode == "after_retrieve":
        assert prompts[0]["observations"]
        assert sum(e["type"] == "observation.recorded" for e in state["support_run_events"]) == 1
        assert sum(c["category"] == "retrieve" for c in state["support_call_reservations"]) == 1
    if mode == "stream_loss":
        assert prompts == [], "resume pending compose without repeating a committed decision"
        assistants = [m for m in snapshot["messages"] if m["role"] == "assistant"]
        assert [m["content"] for m in assistants] == ["旧尝试已提交正文", "新尝试独立正文"]
        assert any(e["type"] == "message.superseded" for e in state["support_run_events"])


@pytest.mark.parametrize("damage", ["ended", "version", "thread", "missing", "partial_pointer"])
def test_resume_uses_actual_graph_state_and_refuses_ended_or_invalid_pointer(
    session_factory, users, support_sizing_counter, damage
):
    owner, _, _, created, service, _ = formal_failure(
        session_factory,
        users,
        support_sizing_counter,
        mode="ended" if damage == "ended" else "decide",
    )
    if damage != "ended":
        with session_factory.begin() as session:
            run = session.get(SupportRun, created["run_id"])
            if damage == "version":
                run.graph_version = "incompatible-version"
            elif damage == "thread":
                run.graph_thread_id = "support:foreign:foreign:1"
            elif damage == "missing":
                run.graph_checkpoint_id = str(uuid4())
            else:
                run.graph_thread_id = None
    before = facts(session_factory, created)
    with pytest.raises(EventConflict) as caught:
        resume(service, owner, created)
    assert caught.value.code == (
        "checkpoint_complete" if damage == "ended" else "checkpoint_incompatible"
    )
    assert facts(session_factory, created) == before
