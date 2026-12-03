"""B07-L1a: durable lab admission/results in a fresh research_test schema.

The product LabBase stays separate from Agent metadata. Direct valid fixtures
keep transition/constraint assertions independent of the admission operation.
"""

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from threading import Barrier
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from sqlalchemy import event, func, inspect, select
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import sessionmaker

from techresearch import supportlab_storage as storage
from techresearch.supportlab_api import LabTaskService
from techresearch.supportlab_storage import LabBase, LabTask, LabTaskError, LabTaskStore

FIELDS = {
    "id", "request_id", "input_hash", "input_text", "status", "publication_state",
    "accepted_at", "started_at", "finished_at", "worker_id", "result", "error_code",
    "downstream_elapsed_ms",
}
INSTANT = datetime(2026, 11, 24, tzinfo=UTC)
TEXT = "  Lab Straße 中文🙂\n"
WORKER = "supportlab@worker-1"
FAILURES = ("downstream_timeout", "downstream_unavailable", "downstream_invalid_response")


@pytest.fixture
def lab_sessions(session_factory, request):
    engine = session_factory.kw["bind"]
    assert engine.url.database == "research_test"
    schema = "lab_l1_" + uuid4().hex
    request.node.user_properties.append(("supportlab_schema", schema))
    scoped = engine.execution_options(schema_translate_map={None: schema})

    def safe_database_diagnostic(context):
        original = context.original_exception
        diagnostic = getattr(original, "diag", None)
        constraint = getattr(diagnostic, "constraint_name", None)
        if constraint is not None:
            print({
                "supportlab_constraint": constraint,
                "sqlstate": getattr(original, "sqlstate", None),
            })

    with engine.begin() as connection:
        connection.exec_driver_sql(f'CREATE SCHEMA "{schema}"')
    try:
        LabBase.metadata.create_all(scoped)
        event.listen(engine, "handle_error", safe_database_diagnostic)
        yield sessionmaker(scoped, expire_on_commit=False)
    finally:
        if event.contains(engine, "handle_error", safe_database_diagnostic):
            event.remove(engine, "handle_error", safe_database_diagnostic)
        LabBase.metadata.drop_all(scoped)
        with engine.begin() as connection:
            connection.exec_driver_sql(f'DROP SCHEMA "{schema}"')


@pytest.fixture
def store(lab_sessions):
    return LabTaskStore(lab_sessions)


def values(**changes):
    return {
        "id": str(uuid4()), "request_id": str(uuid4()),
        "input_hash": sha256(TEXT.encode("utf-8")).hexdigest(), "input_text": TEXT,
        "status": "accepted", "publication_state": "pending", "accepted_at": INSTANT,
        "started_at": None, "finished_at": None, "worker_id": None, "result": None,
        "error_code": None, "downstream_elapsed_ms": None, **changes,
    }


def persisted(sessions, **changes):
    row = values(**changes)
    with sessions.begin() as session:
        session.execute(LabTask.__table__.insert().values(**row))
    return row


def running(sessions):
    return persisted(sessions, status="running", started_at=INSTANT, worker_id=WORKER)


def result_for(row):
    return {
        "task_id": row["id"], "processed_text": row["input_text"].upper(),
        "input_sha256": row["input_hash"],
    }


def view(row):
    return {
        key: value.isoformat() if isinstance(value, datetime) else value
        for key, value in row.items()
    }


def raw(sessions, task_id):
    with sessions() as session:
        row = session.execute(select(LabTask.__table__).where(LabTask.id == task_id)).mappings().one()
        return dict(row)


def assert_failure(code, operation):
    with pytest.raises(LabTaskError) as caught:
        operation()
    assert caught.value.code == code
    assert isinstance(caught.value.message, str) and caught.value.message
    assert str(caught.value) == caught.value.message
    return caught.value


def test_lab_metadata_is_independent_and_has_only_its_own_table():
    from techresearch.storage import Base

    assert LabBase.metadata is not Base.metadata
    assert set(LabBase.metadata.tables) == {"supportlab_tasks"}
    assert "supportlab_tasks" not in Base.metadata.tables
    assert set(LabTask.__table__.columns.keys()) == FIELDS
    assert not LabTask.__table__.foreign_keys


def test_table_has_unique_request_identity_and_task_primary_key(lab_sessions):
    first = persisted(lab_sessions)
    for change in ({"request_id": first["request_id"]}, {"id": first["id"]}):
        with pytest.raises(IntegrityError), lab_sessions.begin() as session:
            session.execute(LabTask.__table__.insert().values(**values(**change)))


@pytest.mark.parametrize("changes", [
    {"id": "not-a-uuid"},
    {"request_id": str(uuid4()).upper()},
    {"input_hash": "A" * 64},
    {"input_hash": "a" * 63},
    {"status": "queued"},
    {"publication_state": "delivered"},
    {"accepted_at": None},
    {"started_at": INSTANT - timedelta(microseconds=1)},
    {"worker_id": WORKER},
    {"result": {}},
    {"error_code": "downstream_timeout"},
    {"downstream_elapsed_ms": 0},
    {"finished_at": INSTANT},
    {"status": "running", "started_at": INSTANT},
    {"status": "running", "started_at": INSTANT, "worker_id": " "},
    {"status": "running", "started_at": INSTANT, "worker_id": WORKER, "finished_at": INSTANT},
    {"status": "completed", "started_at": INSTANT, "worker_id": WORKER,
     "finished_at": INSTANT, "downstream_elapsed_ms": 1},
    {"status": "completed", "started_at": INSTANT, "worker_id": WORKER,
     "finished_at": INSTANT, "downstream_elapsed_ms": 1, "result": []},
    {"status": "failed", "started_at": INSTANT, "worker_id": WORKER,
     "finished_at": INSTANT, "downstream_elapsed_ms": 1},
    {"status": "failed", "started_at": INSTANT, "worker_id": WORKER,
     "finished_at": INSTANT, "downstream_elapsed_ms": -1, "error_code": "downstream_timeout"},
    {"status": "failed", "started_at": INSTANT, "worker_id": WORKER,
     "finished_at": INSTANT, "downstream_elapsed_ms": 1, "error_code": "password=private"},
    {"status": "failed", "started_at": INSTANT, "worker_id": WORKER,
     "finished_at": INSTANT - timedelta(microseconds=1),
     "downstream_elapsed_ms": 1, "error_code": "downstream_timeout"},
])
def test_database_rejects_inconsistent_lab_facts(lab_sessions, changes):
    with pytest.raises(IntegrityError), lab_sessions.begin() as session:
        session.execute(LabTask.__table__.insert().values(**values(**changes)))


def test_admission_preserves_original_text_and_returns_all_iso_fields(store, lab_sessions):
    request_id = str(uuid4())
    admitted = store.admit(request_id, TEXT)
    assert set(admitted) == FIELDS, "admission must expose the durable task view"
    assert str(UUID(admitted["id"])) == admitted["id"]
    assert admitted["request_id"] == request_id
    assert admitted["input_text"] == TEXT
    assert admitted["input_hash"] == sha256(TEXT.encode("utf-8")).hexdigest()
    assert admitted["status"] == "accepted" and admitted["publication_state"] == "pending"
    assert datetime.fromisoformat(admitted["accepted_at"]).utcoffset() == timedelta(0)
    assert all(admitted[key] is None for key in (
        "started_at", "finished_at", "worker_id", "result", "error_code", "downstream_elapsed_ms",
    ))
    assert view(raw(lab_sessions, admitted["id"])) == admitted


def test_admission_reuses_exact_input_identity_without_mutating_facts(store, lab_sessions):
    first = persisted(lab_sessions, publication_state="published")
    assert store.admit(first["request_id"], first["input_text"]) == view(first)
    assert raw(lab_sessions, first["id"]) == first


def test_admission_conflicting_original_text_rolls_back(store, lab_sessions):
    first = persisted(lab_sessions)
    assert_failure("request_conflict", lambda: store.admit(first["request_id"], TEXT.strip()))
    assert raw(lab_sessions, first["id"]) == first


def test_concurrent_same_admission_returns_one_committed_task(store, lab_sessions):
    request_id = str(uuid4())
    barrier = Barrier(2)

    def submit():
        barrier.wait(timeout=5)
        return store.admit(request_id, TEXT)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = [future.result(timeout=15) for future in [pool.submit(submit), pool.submit(submit)]]
    assert results[0] == results[1]
    assert set(results[0]) == FIELDS
    with lab_sessions() as session:
        assert session.scalar(select(func.count()).select_from(LabTask)) == 1


def test_concurrent_conflicting_admission_commits_exactly_one_input(store, lab_sessions):
    request_id = str(uuid4())
    barrier = Barrier(2)

    def submit(text):
        barrier.wait(timeout=5)
        try:
            return store.admit(request_id, text)
        except LabTaskError as error:
            return error.code

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = [future.result(timeout=15) for future in (
            pool.submit(submit, TEXT), pool.submit(submit, TEXT + "different"),
        )]
    assert results.count("request_conflict") == 1
    admitted = next(item for item in results if isinstance(item, dict))
    assert set(admitted) == FIELDS
    assert admitted["input_text"] in {TEXT, TEXT + "different"}
    assert view(raw(lab_sessions, admitted["id"])) == admitted


def test_get_returns_only_committed_lab_view(store, lab_sessions):
    first = persisted(lab_sessions)
    assert store.get(first["id"]) == view(first)


@pytest.mark.parametrize("method", ["get", "mark_publication", "start", "succeed", "fail"])
def test_missing_tasks_have_fixed_not_found_error(store, method):
    task_id = str(uuid4())
    arguments = {
        "get": (), "mark_publication": ("published",), "start": (WORKER,),
        "succeed": (WORKER, {}, 1), "fail": (WORKER, "downstream_timeout", 1),
    }
    assert_failure("not_found", lambda: getattr(store, method)(task_id, *arguments[method]))


def test_start_claims_once_and_preserves_admission(store, lab_sessions):
    first = persisted(lab_sessions)
    started = store.start(first["id"], WORKER)
    assert isinstance(started, dict), "an accepted task must be claimed before remote work"
    assert set(started) == FIELDS
    assert started["status"] == "running" and started["worker_id"] == WORKER
    assert datetime.fromisoformat(started["started_at"]) >= INSTANT
    assert started["finished_at"] is None and started["result"] is None
    for key in ("id", "request_id", "input_text", "input_hash", "accepted_at", "publication_state"):
        assert started[key] == view(first)[key]
    assert store.start(first["id"], WORKER) is None
    assert store.start(first["id"], "supportlab@worker-2") is None
    assert view(raw(lab_sessions, first["id"])) == started


def test_concurrent_start_grants_one_worker(store, lab_sessions):
    first = persisted(lab_sessions)
    barrier = Barrier(2)

    def claim(worker_id):
        barrier.wait(timeout=5)
        return store.start(first["id"], worker_id)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = [future.result(timeout=15) for future in (
            pool.submit(claim, WORKER), pool.submit(claim, "supportlab@worker-2"),
        )]
    assert sum(item is not None for item in results) == 1
    granted = next(item for item in results if item is not None)
    assert view(raw(lab_sessions, first["id"])) == granted


def test_success_commits_result_elapsed_and_finish_time(store, lab_sessions):
    first = running(lab_sessions)
    result = result_for(first)
    assert store.succeed(first["id"], WORKER, result, 17) is True
    saved = raw(lab_sessions, first["id"])
    assert saved["status"] == "completed" and saved["result"] == result
    assert saved["error_code"] is None and saved["downstream_elapsed_ms"] == 17
    assert saved["finished_at"] >= saved["started_at"]
    assert store.get(first["id"]) == view(saved)
    result["processed_text"] = "caller mutated"
    assert raw(lab_sessions, first["id"])["result"]["processed_text"] == TEXT.upper()


@pytest.mark.parametrize("error_code", FAILURES)
def test_failure_commits_only_fixed_code_and_real_elapsed(store, lab_sessions, error_code):
    first = running(lab_sessions)
    assert store.fail(first["id"], WORKER, error_code, 23) is True
    saved = raw(lab_sessions, first["id"])
    assert saved["status"] == "failed" and saved["result"] is None
    assert saved["error_code"] == error_code and saved["downstream_elapsed_ms"] == 23
    assert saved["finished_at"] >= saved["started_at"]


@pytest.mark.parametrize("terminal", ["completed", "failed"])
def test_terminal_task_is_immutable_for_duplicate_or_late_messages(store, lab_sessions, terminal):
    first = values(status=terminal, worker_id=WORKER, started_at=INSTANT,
                   finished_at=INSTANT, downstream_elapsed_ms=5)
    if terminal == "completed":
        first["result"] = result_for(first)
    else:
        first["error_code"] = "downstream_timeout"
    with lab_sessions.begin() as session:
        session.execute(LabTask.__table__.insert().values(**first))
    assert store.start(first["id"], "supportlab@other-worker") is None
    assert store.succeed(first["id"], "supportlab@other-worker", result_for(first), 999) is False
    assert store.fail(first["id"], "supportlab@other-worker", "downstream_unavailable", 999) is False
    assert raw(lab_sessions, first["id"]) == first


@pytest.mark.parametrize("method", ["succeed", "fail"])
def test_wrong_running_worker_cannot_commit_a_terminal_result(store, lab_sessions, method):
    first = running(lab_sessions)
    payload = result_for(first) if method == "succeed" else "downstream_timeout"
    assert_failure("worker_conflict", lambda: getattr(store, method)(
        first["id"], "supportlab@other-worker", payload, 1,
    ))
    assert raw(lab_sessions, first["id"]) == first


@pytest.mark.parametrize("method", ["succeed", "fail"])
def test_unstarted_task_cannot_be_falsely_completed(store, lab_sessions, method):
    first = persisted(lab_sessions)
    payload = result_for(first) if method == "succeed" else "downstream_timeout"
    with pytest.raises(LabTaskError):
        getattr(store, method)(first["id"], WORKER, payload, 1)
    assert raw(lab_sessions, first["id"]) == first


@pytest.mark.parametrize("change", [
    {"task_id": str(uuid4())}, {"input_sha256": "a" * 64},
    {"processed_text": "invented"}, {"processed_text": 12}, {"extra": "instruction"},
])
def test_success_rejects_unverified_downstream_result(store, lab_sessions, change):
    first = running(lab_sessions)
    with pytest.raises(LabTaskError):
        store.succeed(first["id"], WORKER, {**result_for(first), **change}, 1)
    assert raw(lab_sessions, first["id"]) == first


@pytest.mark.parametrize("elapsed", [-1, True, 1.5, "1", None])
def test_terminal_elapsed_must_be_nonnegative_integer(store, lab_sessions, elapsed):
    first = running(lab_sessions)
    with pytest.raises(LabTaskError):
        store.succeed(first["id"], WORKER, result_for(first), elapsed)
    with pytest.raises(LabTaskError):
        store.fail(first["id"], WORKER, "downstream_timeout", elapsed)
    assert raw(lab_sessions, first["id"]) == first


def test_arbitrary_error_cannot_be_persisted_or_exposed(store, lab_sessions):
    first = running(lab_sessions)
    secret = "postgresql://secret:password@host/private"
    with pytest.raises(LabTaskError) as caught:
        store.fail(first["id"], WORKER, secret, 1)
    assert secret not in str(caught.value)
    assert raw(lab_sessions, first["id"]) == first


@pytest.mark.parametrize("status", ["accepted", "running", "completed", "failed"])
def test_publication_updates_never_rewrite_execution_state(store, lab_sessions, status):
    first = values(status=status)
    if status != "accepted":
        first.update(started_at=INSTANT, worker_id=WORKER)
    if status in {"completed", "failed"}:
        first.update(finished_at=INSTANT, downstream_elapsed_ms=3)
        if status == "completed":
            first["result"] = result_for(first)
        else:
            first["error_code"] = "downstream_timeout"
    with lab_sessions.begin() as session:
        session.execute(LabTask.__table__.insert().values(**first))
    marked = store.mark_publication(first["id"], "published")
    expected = {**first, "publication_state": "published"}
    assert marked == view(expected)
    assert raw(lab_sessions, first["id"]) == expected
    assert store.mark_publication(first["id"], "unknown") == marked
    assert store.mark_publication(first["id"], "pending") == marked
    assert raw(lab_sessions, first["id"]) == expected


def test_unknown_publication_can_later_be_confirmed(store, lab_sessions):
    first = persisted(lab_sessions)
    unknown = store.mark_publication(first["id"], "unknown")
    assert unknown == view({**first, "publication_state": "unknown"})
    assert store.mark_publication(first["id"], "published") == view({**first, "publication_state": "published"})


@pytest.mark.parametrize("text", ["", " \n\t", "\x00", "x" * 2001, None, 42])
def test_invalid_input_is_rejected_before_admission(store, lab_sessions, text):
    with pytest.raises(LabTaskError):
        store.admit(str(uuid4()), text)
    with lab_sessions() as session:
        assert session.scalar(select(func.count()).select_from(LabTask)) == 0


@pytest.mark.parametrize("request_id", ["not-a-uuid", uuid4().hex, str(uuid4()).upper(), None])
def test_noncanonical_request_identity_is_rejected(store, lab_sessions, request_id):
    with pytest.raises(LabTaskError):
        store.admit(request_id, TEXT)
    with lab_sessions() as session:
        assert session.scalar(select(func.count()).select_from(LabTask)) == 0


def test_constructor_and_operations_do_not_attempt_ddl(store, lab_sessions, monkeypatch):
    first = persisted(lab_sessions)

    def forbidden(*args, **kwargs):
        pytest.fail("business paths must never create or drop tables")

    with monkeypatch.context() as patch:
        patch.setattr(LabBase.metadata, "create_all", forbidden)
        patch.setattr(LabBase.metadata, "drop_all", forbidden)
        other = LabTaskStore(lab_sessions)
        assert other.get(first["id"]) == view(first)
        assert other.admit(first["request_id"], TEXT) == view(first)


def test_admission_transaction_failure_rolls_back_and_masks_database_details(store, lab_sessions):
    engine = lab_sessions.kw["bind"]

    def fail_insert(connection, cursor, statement, parameters, context, executemany):
        if statement.lstrip().upper().startswith("INSERT"):
            raise OperationalError(statement, parameters, Exception("password=do-not-leak"))

    event.listen(engine, "before_cursor_execute", fail_insert)
    try:
        error = assert_failure("storage_unavailable", lambda: store.admit(str(uuid4()), TEXT))
        assert "do-not-leak" not in str(error)
    finally:
        event.remove(engine, "before_cursor_execute", fail_insert)
    with lab_sessions() as session:
        assert session.scalar(select(func.count()).select_from(LabTask)) == 0


def test_terminal_transaction_failure_keeps_task_running(store, lab_sessions):
    first = running(lab_sessions)
    engine = lab_sessions.kw["bind"]

    def fail_update(connection, cursor, statement, parameters, context, executemany):
        if statement.lstrip().upper().startswith("UPDATE"):
            raise OperationalError(statement, parameters, Exception("password=do-not-leak"))

    event.listen(engine, "before_cursor_execute", fail_update)
    try:
        error = assert_failure("storage_unavailable", lambda: store.succeed(
            first["id"], WORKER, result_for(first), 1,
        ))
        assert "do-not-leak" not in str(error)
    finally:
        event.remove(engine, "before_cursor_execute", fail_update)
    assert raw(lab_sessions, first["id"]) == first


def test_make_sessions_constructs_engine_without_connecting_or_creating_tables(monkeypatch):
    calls = []
    engine = object()
    factory = object()
    config = SimpleNamespace(
        database_url="postgresql+psycopg://lab:fixture@127.0.0.1/supportlab",
        db_connect_timeout_seconds=3,
    )

    def create_engine(url, **kwargs):
        calls.append((url, kwargs))
        return engine

    def session_factory(bind, **kwargs):
        assert bind is engine and kwargs == {"expire_on_commit": False}
        return factory

    def forbidden(*args, **kwargs):
        pytest.fail("session factory construction must not execute DDL")

    monkeypatch.setattr(storage, "create_engine", create_engine)
    monkeypatch.setattr(storage, "sessionmaker", session_factory)
    monkeypatch.setattr(LabBase.metadata, "create_all", forbidden)
    assert storage.make_lab_sessions(config) is factory
    assert calls == [(config.database_url, {
        "pool_pre_ping": True, "connect_args": {"connect_timeout": 3},
    })]


def test_explicit_bootstrap_creates_only_lab_tables_and_disposes_engine(monkeypatch):
    calls = []

    class Engine:
        def dispose(self):
            calls.append("dispose")

    engine = Engine()
    config = object()

    def make_sessions(received):
        assert received is config
        return SimpleNamespace(kw={"bind": engine})

    monkeypatch.setattr(storage, "make_lab_sessions", make_sessions)
    monkeypatch.setattr(LabBase.metadata, "create_all", lambda bind: calls.append(bind))
    monkeypatch.setattr(LabBase.metadata, "drop_all", lambda *a, **k: pytest.fail("no DROP"))
    storage.bootstrap_lab_database(config)
    assert calls == [engine, "dispose"]


def test_private_fixture_contains_no_agent_tables(lab_sessions):
    engine = lab_sessions.kw["bind"]
    schema = engine.get_execution_options()["schema_translate_map"][None]
    assert inspect(engine).get_table_names(schema=schema) == ["supportlab_tasks"]


def test_real_pg_worker_completion_before_publication_marker_is_preserved(store):
    """New integration regression; callback publication is not real-broker evidence."""
    published_ids = []
    completed_before_marker = []

    class Publisher:
        def publish(self, task_id):
            published_ids.append(task_id)
            claimed = store.start(task_id, WORKER)
            assert isinstance(claimed, dict)
            assert store.succeed(task_id, WORKER, result_for(claimed), 7) is True
            completed_before_marker.append(store.get(task_id))

    request_id = str(uuid4())
    service = LabTaskService(store, Publisher())
    response = service.submit(request_id, TEXT)
    assert len(published_ids) == 1 and len(completed_before_marker) == 1
    completed = completed_before_marker[0]
    assert completed["publication_state"] == "pending"
    assert completed["status"] == "completed" and completed["result"] == result_for(completed)
    assert completed["request_id"] == request_id and completed["downstream_elapsed_ms"] == 7
    assert completed["started_at"] is not None and completed["finished_at"] is not None
    assert response == {**completed, "publication_state": "published"}
    assert store.get(published_ids[0]) == response


def test_real_pg_completed_publish_response_loss_retries_without_republishing(store):
    """New integration regression for an uncertain publish after committed work."""
    published_ids = []

    class Publisher:
        def publish(self, task_id):
            published_ids.append(task_id)
            claimed = store.start(task_id, WORKER)
            assert isinstance(claimed, dict)
            assert store.succeed(task_id, WORKER, result_for(claimed), 11) is True
            raise RuntimeError("private broker response was lost")

    request_id = str(uuid4())
    service = LabTaskService(store, Publisher())
    error = assert_failure("broker_publish_unknown", lambda: service.submit(request_id, TEXT))
    assert "private" not in str(error)
    assert len(published_ids) == 1
    completed = store.get(published_ids[0])
    assert set(completed) == FIELDS
    assert completed["status"] == "completed" and completed["publication_state"] == "unknown"
    assert completed["request_id"] == request_id and completed["result"] == result_for(completed)
    assert completed["downstream_elapsed_ms"] == 11
    assert completed["started_at"] is not None and completed["finished_at"] is not None
    assert service.submit(request_id, TEXT) == completed
    assert published_ids == [completed["id"]]
    assert store.get(completed["id"]) == completed
