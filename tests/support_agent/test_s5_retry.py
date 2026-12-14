"""B05-E1 / R10,R14,R15 / TC-S5-04/05/06/07.

Real research_test transactions and concurrency; scripted worker is explicitly
test-only. No real model request or broker delivery is part of this suite.
"""

import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier, Event
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event, select
from sqlalchemy.exc import OperationalError

from techresearch.api import create_app
from techresearch.config import Settings
from techresearch.storage import (
    SessionToken,
    SupportCallReservation,
    SupportConversation,
    SupportGraphOperation,
    SupportMessage,
    SupportReport,
    SupportRun,
    SupportRunAttempt,
    SupportRunEvent,
    SupportRunOutbox,
    now,
)
from techresearch.support.context import ContextError, EnvironmentCatalog
from techresearch.support.events import EventConflict, SupportEventStore
from techresearch.support.recovery import RecoveryUnavailable, SupportRunRecovery
from techresearch.support.reports import SupportReportService
from techresearch.support.runtime import SupportRunRuntime


def prepared(sessions, users, *, status="failed", catalog=None, context=None):
    owner = users[0]
    store = SupportEventStore(sessions, catalog=catalog)
    chat = store.create_conversation(owner, uuid4().hex)
    changes = {"context_patch": context, "expected_context_revision": 0} if context else {}
    created = store.append_user_message(owner, "", "任务一直没有结果🙂", str(uuid4()), chat["id"], **changes)
    runtime = SupportRunRuntime(sessions, catalog=catalog)
    if status != "queued":
        claim = runtime.claim(owner, created["run_id"])
        if status != "running":
            draft = store.ensure_assistant_message(owner, claim.run_id, expected_attempt=1, lease_token=claim.lease_token)
            store.append_message_delta(owner, claim.run_id, draft["id"], "已保存的旧回答", expected_attempt=1, lease_token=claim.lease_token)
            store.append_event(owner, claim.run_id, "run." + status, {"error": "TestFailure", "message": "显式测试故障"}, expected_attempt=1, lease_token=claim.lease_token)
    return owner, store, runtime, created, SupportRunRecovery(sessions, catalog=catalog)


def rows(sessions, conversation_id):
    with sessions() as session:
        runs = list(session.scalars(select(SupportRun).where(SupportRun.conversation_id == conversation_id).order_by(SupportRun.created_at, SupportRun.id)))
        ids = [r.id for r in runs]
        result = {}
        for cls in (SupportRun, SupportMessage, SupportRunEvent, SupportRunOutbox, SupportRunAttempt, SupportCallReservation, SupportGraphOperation, SupportReport):
            field = cls.id if cls is SupportRun else cls.run_id
            result[cls.__tablename__] = sorted(
                [{col.name: getattr(row, col.name) for col in cls.__table__.columns} for row in session.scalars(select(cls).where(field.in_(ids)))],
                key=lambda row: json.dumps(row, default=str, sort_keys=True),
            )
        return result


def retry(service, owner, created, key=None):
    return service.retry(owner, created["run_id"], str(uuid4()) if key is None else key)


@pytest.mark.parametrize("status", ["completed", "partial", "failed", "cancelled", "timed_out", "awaiting_input"])
def test_retry_terminal_creates_one_fresh_run_with_atomic_message_event_outbox(session_factory, users, status):
    owner, store, runtime, created, service = prepared(session_factory, users, status=status)
    before = rows(session_factory, created["conversation_id"])
    key = str(uuid4())
    result = retry(service, owner, created, key)
    assert result is not None, "a terminal retry must return its committed acceptance"
    assert result["run_id"] != created["run_id"]
    assert result["parent_run_id"] == created["run_id"] and result["client_request_id"] == key
    assert result["conversation_id"] == created["conversation_id"]
    assert result["message"]["content"] == created["message"]["content"]
    assert result["message"]["id"] != created["message"]["id"]
    with session_factory() as session:
        child = session.get(SupportRun, result["run_id"])
        assert child.status == "queued" and child.attempt == child.next_seq == 1
        assert child.parent_run_id == created["run_id"] and child.retry_request_id == key
        assert child.retry_fingerprint and child.request_fingerprint
        assert child.tool_calls == child.decision_calls == child.active_ms == 0
        assert child.first_started_at is child.lease_token is child.lease_until is None
        assert child.graph_thread_id is child.graph_checkpoint_id is child.graph_version is None
        assert child.budget_state == child.call_budget_state == "tracked"
        assert session.scalar(select(SupportRunOutbox).where(SupportRunOutbox.run_id == child.id)).published_at is None
    events = store.events_after(owner, result["run_id"])
    assert len(events) == 1 and events[0]["type"] == "run.queued"
    assert events[0]["payload"]["message_id"] == result["message"]["id"]
    assert events[0]["payload"]["parent_run_id"] == created["run_id"]
    after = rows(session_factory, created["conversation_id"])
    for table, old_rows in before.items():
        assert all(row in after[table] for row in old_rows), table
    assert runtime.claim(owner, result["run_id"]).attempt == 1, "retry must satisfy the strict first-claim proof"


@pytest.mark.parametrize("status", ["queued", "running"])
def test_retry_rejects_active_parent_without_writes(session_factory, users, status):
    owner, _, _, created, service = prepared(session_factory, users, status=status)
    before = rows(session_factory, created["conversation_id"])
    with pytest.raises(EventConflict) as caught:
        retry(service, owner, created)
    assert caught.value.code == "invalid_transition"
    assert rows(session_factory, created["conversation_id"]) == before


def test_retry_preserves_accepted_context_limits_and_all_original_artifacts(session_factory, users):
    catalog = EnvironmentCatalog([{"id": "old", "title": "旧环境", "owner_ids": [users[0]], "service_ids": ["worker"]}])
    owner, store, _, created, service = prepared(session_factory, users, catalog=catalog, context={"environment_id": "old", "service_id": "worker"})
    SupportReportService(session_factory).create(owner, created["run_id"], "e1-before")
    report = SupportReportService(session_factory).get(owner, created["run_id"], 1)
    with session_factory.begin() as session:
        parent = session.get(SupportRun, created["run_id"])
        parent.tool_calls, parent.decision_calls, parent.active_ms = 5, 4, 6000
        parent.max_attempts, parent.max_active_ms, parent.max_wall_ms, parent.max_decisions, parent.max_tool_calls = 1, 70000, 100000, 7, 9
        parent.graph_thread_id, parent.graph_checkpoint_id, parent.graph_version = "historical-thread", "historical-pointer", "historical-version"
        conversation = session.get(SupportConversation, created["conversation_id"])
        conversation.confirmed_context, conversation.context_revision = {}, 2
    before = rows(session_factory, created["conversation_id"])
    result = retry(service, owner, created)
    assert result is not None
    assert result["context_snapshot"] == created["context_snapshot"] and result["context_revision"] == 1
    with session_factory() as session:
        child = session.get(SupportRun, result["run_id"])
        assert (child.max_attempts, child.max_active_ms, child.max_wall_ms, child.max_decisions, child.max_tool_calls) == (1, 70000, 100000, 7, 9)
        assert session.get(SupportConversation, created["conversation_id"]).confirmed_context == {}
        assert session.get(SupportConversation, created["conversation_id"]).context_revision == 2
        assert child.tool_calls == child.decision_calls == child.active_ms == 0
    for table, old in before.items():
        assert all(row in rows(session_factory, created["conversation_id"])[table] for row in old)
    assert SupportReportService(session_factory).get(owner, created["run_id"], 1) == report
    assert store.snapshot(owner, created["conversation_id"])["messages"][-1]["role"] == "user"


def test_retry_known_and_unknown_history_do_not_reuse_old_budget_or_graph(session_factory, users):
    owner, _, runtime, created, service = prepared(session_factory, users)
    with session_factory.begin() as session:
        row = session.get(SupportRun, created["run_id"])
        row.budget_state = row.call_budget_state = "legacy_unknown"
        row.first_started_at = None
    result = retry(service, owner, created)
    assert result is not None and runtime.claim(owner, result["run_id"]) is not None
    with session_factory() as session:
        assert session.get(SupportRun, created["run_id"]).budget_state == "legacy_unknown"


def test_same_request_replays_after_child_finishes_without_new_send_or_write(session_factory, users):
    owner, store, runtime, created, service = prepared(session_factory, users)
    key = str(uuid4())
    accepted = retry(service, owner, created, key)
    assert accepted is not None
    assert retry(service, owner, created, key.upper().replace("-", "")) == accepted
    claim = runtime.claim(owner, accepted["run_id"])
    store.append_event(owner, claim.run_id, "run.completed", {}, expected_attempt=claim.attempt, lease_token=claim.lease_token)
    before = rows(session_factory, created["conversation_id"])
    assert retry(service, owner, created, key) == accepted
    assert rows(session_factory, created["conversation_id"]) == before


def test_retry_key_conflict_checks_parent_before_active_child(session_factory, users):
    owner, store, runtime, first, service = prepared(session_factory, users)
    second = store.append_user_message(owner, "", "第二个问题", str(uuid4()), first["conversation_id"])
    claim = runtime.claim(owner, second["run_id"])
    store.append_event(owner, claim.run_id, "run.failed", {}, expected_attempt=1, lease_token=claim.lease_token)
    key = str(uuid4())
    assert retry(service, owner, first, key) is not None
    before = rows(session_factory, first["conversation_id"])
    with pytest.raises(EventConflict) as caught:
        retry(service, owner, second, key)
    assert caught.value.code == "idempotency_conflict"
    assert rows(session_factory, first["conversation_id"]) == before


def test_same_key_is_independent_between_conversations(session_factory, users):
    owner, _, _, first, service = prepared(session_factory, users)
    _, _, _, second, _ = prepared(session_factory, users)
    key = str(uuid4())
    one, two = retry(service, owner, first, key), retry(service, owner, second, key)
    assert one is not None and two is not None and one["run_id"] != two["run_id"]


@pytest.mark.parametrize("invalid", ["", " ", "not-a-uuid", "x" * 101, None, True, 42])
def test_service_validates_request_identity_before_writing(session_factory, users, invalid):
    owner, _, _, created, service = prepared(session_factory, users)
    before = rows(session_factory, created["conversation_id"])
    with pytest.raises(ValueError):
        service.retry(owner, created["run_id"], invalid)
    assert rows(session_factory, created["conversation_id"]) == before


@pytest.mark.parametrize("missing", [False, True])
def test_foreign_and_nonexistent_run_are_indistinguishable(session_factory, users, missing):
    _, _, _, created, service = prepared(session_factory, users)
    with pytest.raises(EventConflict) as caught:
        service.retry(users[1], str(uuid4()) if missing else created["run_id"], str(uuid4()))
    assert caught.value.code == "not_found"


def test_revoked_environment_cannot_create_a_retry(session_factory, users):
    catalog = EnvironmentCatalog([{"id": "old", "title": "旧环境", "owner_ids": [users[0]]}])
    owner, _, _, created, _ = prepared(session_factory, users, catalog=catalog, context={"environment_id": "old"})
    service = SupportRunRecovery(session_factory, catalog=EnvironmentCatalog())
    before = rows(session_factory, created["conversation_id"])
    with pytest.raises(ContextError) as caught:
        retry(service, owner, created)
    assert caught.value.code == "not_found"
    assert rows(session_factory, created["conversation_id"]) == before


@pytest.mark.parametrize("damage", ["missing", "multiple", "foreign_conversation"])
def test_invalid_parent_user_message_cannot_be_silently_selected(session_factory, users, damage):
    owner, store, _, created, service = prepared(session_factory, users)
    with session_factory.begin() as session:
        message = session.get(SupportMessage, created["message"]["id"])
        if damage == "missing":
            session.delete(message)
        elif damage == "multiple":
            session.add(SupportMessage(conversation_id=created["conversation_id"], run_id=created["run_id"], role="user", content="歧义问题", client_message_id=str(uuid4())))
        else:
            other = store.create_conversation(owner, uuid4().hex)
            message.conversation_id = other["id"]
    before = rows(session_factory, created["conversation_id"])
    with pytest.raises(EventConflict) as caught:
        retry(service, owner, created)
    assert caught.value.code == "history_inconsistent"
    assert rows(session_factory, created["conversation_id"]) == before


@pytest.mark.parametrize("stage", ["support_runs", "support_messages", "support_run_events", "support_run_outbox"])
def test_retry_insert_failure_rolls_back_the_whole_acceptance_and_is_safe(session_factory, users, stage):
    owner, _, _, created, service = prepared(session_factory, users)
    before = rows(session_factory, created["conversation_id"])
    engine = session_factory.kw["bind"]
    def fail(connection, cursor, statement, parameters, context, many):
        if statement.startswith("INSERT INTO " + stage + " "):
            raise OperationalError("PRIVATE_SQL", {}, Exception("PRIVATE_DSN secret"))
    event.listen(engine, "before_cursor_execute", fail)
    try:
        with pytest.raises(RecoveryUnavailable) as caught:
            retry(service, owner, created)
        assert "PRIVATE" not in str(caught.value)
    finally:
        event.remove(engine, "before_cursor_execute", fail)
    assert rows(session_factory, created["conversation_id"]) == before


@pytest.mark.parametrize("mode", ["same_key", "different_key", "normal_message"])
def test_concurrent_acceptance_allows_only_one_active_run(session_factory, users, mode):
    owner, store, _, created, service = prepared(session_factory, users)
    barrier = Barrier(2)
    key = str(uuid4())
    def request(index):
        barrier.wait(timeout=4)
        try:
            if mode == "normal_message" and index:
                return store.append_user_message(owner, "", "并发新消息", str(uuid4()), created["conversation_id"])
            return retry(service, owner, created, str(uuid4()) if mode == "different_key" and index else key)
        except EventConflict as exc:
            return exc
    with ThreadPoolExecutor(max_workers=2) as pool:
        tasks = [pool.submit(request, i) for i in range(2)]
        results = [task.result(timeout=8) for task in tasks]
    good = [r for r in results if isinstance(r, dict)]
    assert len(good) == (2 if mode == "same_key" else 1), results
    if mode == "same_key":
        assert good[0] == good[1]
    state = rows(session_factory, created["conversation_id"])
    assert len(state["support_runs"]) == 2
    assert sum(row["status"] in {"queued", "running"} for row in state["support_runs"]) == 1
    assert len(state["support_run_outbox"]) == 2


@pytest.fixture
def retry_api(session_factory, users, tmp_path):
    owner, _, _, created, _ = prepared(session_factory, users)
    token = uuid4().hex
    with session_factory.begin() as session:
        session.add(SessionToken(token_hash=hashlib.sha256(token.encode()).hexdigest(), user_id=owner, expires_at=now() + timedelta(hours=1)))
    app = create_app(Settings(_env_file=None, data_dir=str(tmp_path)), session_factory)
    with TestClient(app, headers={"Authorization": "Bearer " + token}) as client:
        yield client, app, owner, created


def test_api_retry_returns_202_and_replays_same_acceptance(retry_api):
    client, _, _, created = retry_api
    url = f"/api/v2/runs/{created['run_id']}/retry"
    body = {"client_request_id": str(uuid4())}
    result = client.post(url, json=body)
    assert result.status_code == 202, result.text
    assert result.json()["parent_run_id"] == created["run_id"]
    assert client.post(url, json=body).json() == result.json()
    snapshot = client.get(f"/api/v2/conversations/{created['conversation_id']}/snapshot").json()
    child = next(run for run in snapshot["runs"] if run["id"] == result.json()["run_id"])
    assert child["parent_run_id"] == created["run_id"] and child["status"] == "queued"


@pytest.mark.parametrize("body", [{}, {"client_request_id": "bad"}, {"client_request_id": None}, {"client_request_id": True}, {"client_request_id": 12}, {"client_request_id": str(uuid4()), "max_tool_calls": 999}, {"client_request_id": str(uuid4()), "context_snapshot": {}}])
def test_api_rejects_invalid_identity_and_budget_or_scope_overrides(retry_api, body):
    client, _, _, created = retry_api
    response = client.post(f"/api/v2/runs/{created['run_id']}/retry", json=body)
    assert response.status_code == 422, response.text


def test_api_auth_foreign_missing_and_active_conflicts(retry_api, session_factory, users):
    client, _, _, created = retry_api
    url = f"/api/v2/runs/{created['run_id']}/retry"
    body = {"client_request_id": str(uuid4())}
    assert client.post(url, json=body, headers={"Authorization": ""}).status_code == 401
    _, _, _, foreign, _ = prepared(session_factory, users[::-1])
    for run_id in (foreign["run_id"], str(uuid4())):
        response = client.post(f"/api/v2/runs/{run_id}/retry", json=body)
        assert response.status_code == 404 and response.json()["code"] == "not_found"
    first = client.post(url, json=body)
    assert first.status_code == 202
    conflict = client.post(url, json={"client_request_id": str(uuid4())})
    assert conflict.status_code == 409 and conflict.json()["code"] == "active_run"


def test_api_storage_failure_has_safe_503(retry_api, monkeypatch):
    client, app, _, created = retry_api
    service = getattr(app.state, "support_recovery", None)
    assert service is not None, "the API must bind its configured recovery service"
    def unavailable(*args):
        raise RecoveryUnavailable()
    monkeypatch.setattr(service, "retry", unavailable)
    result = client.post(f"/api/v2/runs/{created['run_id']}/retry", json={"client_request_id": str(uuid4())})
    assert result.status_code == 503 and result.json()["code"] == "recovery_unavailable"


def test_formal_worker_uses_retry_question_context_and_separate_answer(session_factory, users, monkeypatch, support_worker_sizing_counter):
    from techresearch import worker
    owner, store, _, created, service = prepared(session_factory, users)
    accepted = retry(service, owner, created)
    assert accepted is not None
    prompts = []
    class Provider:
        async def generate(self, system, prompt, schema):
            prompts.append(json.loads(prompt))
            return schema.model_validate({"kind": "finish", "answer": "显式测试意图"})
        async def stream_text(self, system, prompt):
            yield "显式测试供应商的新回答"
    config = worker.settings().model_copy(update={"support_grounded_answers": False})
    monkeypatch.setattr(worker, "settings", lambda: config)
    monkeypatch.setattr(worker, "make_sessions", lambda config: session_factory)
    monkeypatch.setattr(worker, "Bailian", lambda config: Provider())
    result = worker.support_run.run(accepted["run_id"])
    assert result["status"] == "completed" and result["attempt"] == 1
    assert prompts[0]["question"] == created["message"]["content"]
    assert prompts[0]["observations"] == []
    snapshot = store.snapshot(owner, created["conversation_id"])
    assistants = [m for m in snapshot["messages"] if m["role"] == "assistant"]
    assert [m["content"] for m in assistants] == ["已保存的旧回答", "显式测试供应商的新回答"]
    assert assistants[0]["run_id"] == created["run_id"] and assistants[1]["run_id"] == accepted["run_id"]


@pytest.mark.parametrize("content", ["", "  \n", "x" * 8001])
def test_retry_refuses_invalid_historical_question_instead_of_bypassing_message_limits(session_factory, users, content):
    owner, _, _, created, service = prepared(session_factory, users)
    with session_factory.begin() as session:
        session.get(SupportMessage, created["message"]["id"]).content = content
    before = rows(session_factory, created["conversation_id"])
    with pytest.raises(EventConflict) as caught:
        retry(service, owner, created)
    assert caught.value.code == "history_inconsistent"
    assert rows(session_factory, created["conversation_id"]) == before


@pytest.mark.parametrize("zero_tools", [False, True])
def test_retry_can_reset_exhausted_usage_but_preserves_maximums(session_factory, users, zero_tools):
    owner, _, runtime, created, service = prepared(session_factory, users, status="timed_out")
    with session_factory.begin() as session:
        parent = session.get(SupportRun, created["run_id"])
        if zero_tools:
            parent.max_tool_calls = 0
        parent.tool_calls = parent.max_tool_calls
        parent.decision_calls = parent.max_decisions
        parent.active_ms = parent.max_active_ms
        parent.first_started_at = now() - timedelta(hours=1)
    accepted = retry(service, owner, created)
    assert accepted is not None and runtime.claim(owner, accepted["run_id"]) is not None
    with session_factory() as session:
        child = session.get(SupportRun, accepted["run_id"])
        assert child.max_tool_calls == (0 if zero_tools else 20)
        assert child.tool_calls == child.decision_calls == child.active_ms == 0
        assert child.first_started_at > now() - timedelta(seconds=30)


def test_retry_commit_error_returns_safe_failure_and_leaves_no_rows(session_factory, users):
    owner, _, _, created, service = prepared(session_factory, users)
    before = rows(session_factory, created["conversation_id"])
    engine = session_factory.kw["bind"]
    def fail(connection):
        raise OSError("PRIVATE_COMMIT_DSN secret")
    event.listen(engine, "commit", fail)
    try:
        with pytest.raises(RecoveryUnavailable) as caught:
            retry(service, owner, created)
        assert "PRIVATE" not in str(caught.value)
    finally:
        event.remove(engine, "commit", fail)
    assert rows(session_factory, created["conversation_id"]) == before


def test_retry_storage_read_error_is_safe_without_any_acceptance(session_factory, users):
    owner, _, _, created, service = prepared(session_factory, users)
    before = rows(session_factory, created["conversation_id"])
    engine = session_factory.kw["bind"]
    def fail(connection, cursor, statement, parameters, context, many):
        if statement.startswith("SELECT"):
            raise OSError("PRIVATE_READ_DSN secret")
    event.listen(engine, "before_cursor_execute", fail)
    try:
        with pytest.raises(RecoveryUnavailable) as caught:
            retry(service, owner, created)
        assert "PRIVATE" not in str(caught.value)
    finally:
        event.remove(engine, "before_cursor_execute", fail)
    assert rows(session_factory, created["conversation_id"]) == before


def test_conversation_lock_wait_times_out_safely_without_half_acceptance(session_factory, users):
    owner, _, _, created, service = prepared(session_factory, users)
    before = rows(session_factory, created["conversation_id"])
    engine = session_factory.kw["bind"]
    entered = Event()
    def waiting(connection, cursor, statement, parameters, context, many):
        if "FOR UPDATE" in statement and "support_conversations" in statement:
            entered.set()
    with session_factory.begin() as holder:
        holder.scalar(select(SupportConversation).where(SupportConversation.id == created["conversation_id"]).with_for_update())
        event.listen(engine, "before_cursor_execute", waiting)
        try:
            with ThreadPoolExecutor(max_workers=1) as pool:
                task = pool.submit(retry, service, owner, created)
                assert entered.wait(timeout=4)
                with pytest.raises(RecoveryUnavailable):
                    task.result(timeout=5)
        finally:
            event.remove(engine, "before_cursor_execute", waiting)
    assert rows(session_factory, created["conversation_id"]) == before


def test_retry_is_accepted_with_broker_offline_then_uses_existing_outbox_dispatch(session_factory, users, monkeypatch):
    from techresearch import worker
    from techresearch.support.publication import PublicationUnavailable
    owner, _, _, created, service = prepared(session_factory, users)
    # Initial execution in this fixture bypassed the broker; mark only its old
    # outbox published so the explicit dispatcher observes precisely the retry.
    with session_factory.begin() as session:
        session.scalar(select(SupportRunOutbox).where(SupportRunOutbox.run_id == created["run_id"])).published_at = now()
    monkeypatch.setattr(worker, "make_sessions", lambda config: session_factory)
    monkeypatch.setattr(worker.support_run, "apply_async", lambda **kwargs: None)
    # Earlier cases own legitimate pending outboxes. Drain their finite fixture
    # through the normal dispatcher before measuring this case's exact sends.
    with session_factory() as session:
        pending = session.query(SupportRunOutbox).filter_by(published_at=None).count()
    for _ in range(pending + 1):
        if worker.support_run_dispatch.run() == 0:
            break
    else:
        pytest.fail("unrelated finite test outboxes did not drain")
    def broker_offline(*args, **kwargs):
        raise OSError("TEST broker offline")
    monkeypatch.setattr(worker.support_run, "apply_async", broker_offline)
    accepted = retry(service, owner, created)
    assert accepted is not None
    # The dispatcher is global: another user's valid pending task may become
    # eligible between the initial drain and the retry's eventual publication.
    unrelated = SupportEventStore(session_factory).append_user_message(
        users[1], "其他用例", "显式的无关排队任务", str(uuid4())
    )
    with pytest.raises(PublicationUnavailable) as caught:
        worker.support_run_dispatch.run()
    assert caught.value.cause_type == "OSError"
    assert "broker offline" not in str(caught.value)
    with session_factory() as session:
        outbox = session.scalar(select(SupportRunOutbox).where(SupportRunOutbox.run_id == accepted["run_id"]))
        assert outbox.published_at is None
        outbox_id = outbox.id
        unrelated_outbox_id = session.scalar(select(SupportRunOutbox).where(
            SupportRunOutbox.run_id == unrelated["run_id"]
        )).id
        pending_bound = session.query(SupportRunOutbox).filter_by(published_at=None).count()
    sends = []
    def send(*, args, task_id, **options):
        assert options["retry"] is False
        assert options["connection"] is not None
        sends.append({"args": args, "task_id": task_id})
    monkeypatch.setattr(worker.support_run, "apply_async", send)
    expected_ids = {accepted["run_id"], unrelated["run_id"]}
    for _ in range(pending_bound + 1):
        before_count = len(sends)
        assert worker.support_run_dispatch.run() == len(sends) - before_count
        if expected_ids <= {item["args"][0] for item in sends}:
            break
        if len(sends) == before_count:
            pytest.fail("本例已接受的queued任务未由既有派发器投递")
    else:
        pytest.fail("本例待投递任务没有在有界批次内被派发")
    before_count = len(sends)
    assert worker.support_run_dispatch.run() == len(sends) - before_count
    assert [item for item in sends if item["args"] == [accepted["run_id"]]] == [
        {"args": [accepted["run_id"]], "task_id": outbox_id}
    ]
    assert [item for item in sends if item["args"] == [unrelated["run_id"]]] == [
        {"args": [unrelated["run_id"]], "task_id": unrelated_outbox_id}
    ]


def test_retry_message_has_independent_idempotency_identity(session_factory, users):
    owner, store, _, created, service = prepared(session_factory, users)
    accepted = retry(service, owner, created, created["message"]["client_message_id"])
    assert accepted is not None
    assert accepted["message"]["client_message_id"] != created["message"]["client_message_id"]
    replay = store.append_user_message(owner, "", accepted["message"]["content"], accepted["message"]["client_message_id"], accepted["conversation_id"])
    assert replay["run_id"] == accepted["run_id"]


def test_retried_run_can_itself_be_retried_without_altering_ancestry(session_factory, users):
    owner, store, runtime, created, service = prepared(session_factory, users)
    one = retry(service, owner, created)
    assert one is not None
    claim = runtime.claim(owner, one["run_id"])
    store.append_event(owner, claim.run_id, "run.failed", {}, expected_attempt=1, lease_token=claim.lease_token)
    two = retry(service, owner, one)
    assert two is not None and two["parent_run_id"] == one["run_id"]
    with session_factory() as session:
        assert session.get(SupportRun, one["run_id"]).parent_run_id == created["run_id"]


def test_lost_acceptance_after_commit_replays_the_committed_run(session_factory, users):
    owner, _, _, created, service = prepared(session_factory, users)
    key = str(uuid4())
    def lost_reply(session):
        raise OSError("PRIVATE_AFTER_COMMIT transport lost")
    event.listen(session_factory.class_, "after_commit", lost_reply)
    try:
        with pytest.raises(RecoveryUnavailable):
            retry(service, owner, created, key)
    finally:
        event.remove(session_factory.class_, "after_commit", lost_reply)
    committed = rows(session_factory, created["conversation_id"])
    assert len(committed["support_runs"]) == len(committed["support_run_outbox"]) == 2
    accepted = retry(service, owner, created, key)
    assert accepted is not None
    assert accepted["run_id"] == next(row["id"] for row in committed["support_runs"] if row["parent_run_id"])
    assert rows(session_factory, created["conversation_id"]) == committed
