"""B05-E2a: persisted authorization for one bounded same-run continuation.

Actual research_test ORM and incremental old-schema upgrades; no API/worker
resume behavior or real model acceptance is established by these cases.
"""

from datetime import UTC, datetime
from uuid import uuid4

import pytest
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from sqlalchemy import inspect, text
from sqlalchemy.exc import DBAPIError, IntegrityError

from techresearch.storage import Base

from .test_s5_recovery_schema import insert_attempt, new_run

TABLE = "support_resume_requests"
FIELDS = {"id", "run_id", "client_request_id", "from_attempt", "target_attempt",
          "request_fingerprint", "source_status", "source_event_seq", "queued_event_seq", "accepted_at"}
INSTANT = datetime(2026, 11, 23, tzinfo=UTC)


def require_resume(connection):
    schema = connection.scalar(text("SELECT current_schema()"))
    inspector = inspect(connection)
    assert TABLE in inspector.get_table_names(schema=schema), "resume needs durable request authorization"
    assert {c["name"] for c in inspector.get_columns(TABLE, schema=schema)} == FIELDS


def snapshot(connection, tables):
    return {name: sorted([dict(row) for row in connection.execute(text(f'SELECT * FROM "{name}"')).mappings()], key=repr) for name in tables}


@pytest.fixture(scope="module")
def resume_migration(session_factory):
    engine = session_factory.kw["bind"]
    assert engine.url.database == "research_test"
    scripts = ScriptDirectory.from_config(Config("alembic.ini"))
    schema = "resume_migration_" + uuid4().hex
    with engine.connect() as connection:
        transaction = connection.begin()
        try:
            connection.exec_driver_sql(f'CREATE SCHEMA "{schema}"')
            connection.exec_driver_sql(f'SET LOCAL search_path TO "{schema}", public')
            with Operations.context(MigrationContext.configure(connection)):
                for revision in reversed(list(scripts.walk_revisions(base="base", head="7a9c2e4f6b81"))):
                    revision.module.upgrade()
            for status in ("queued", "running", "failed", "partial", "timed_out", "completed", "cancelled", "awaiting_input"):
                run_id, chat = new_run(connection)
                connection.execute(text("UPDATE support_runs SET status=:status,next_seq=2 WHERE id=:id"), {"status": status, "id": run_id})
                if status != "queued":
                    audit = insert_attempt(connection, run_id, changes={
                        "status": status, "ended_at": None if status == "running" else INSTANT,
                    })
                    connection.execute(text("""UPDATE support_runs SET first_started_at=:started,
                        active_ms=15000,decision_calls=3,tool_calls=2,graph_thread_id='old-thread',
                        graph_checkpoint_id='old-pointer',graph_version='support-graph-v2',
                        lease_token=:token,lease_until=:expiry WHERE id=:id"""), {
                            "id": run_id, "started": audit["started_at"],
                            "token": audit["lease_token"] if status == "running" else None,
                            "expiry": audit["lease_until"] if status == "running" else None,
                        })
                    connection.execute(text("""INSERT INTO support_call_reservations
                        (id,run_id,attempt,invocation_key,operation_key,request_fingerprint,category,status,reserved_at,finished_at)
                        VALUES (:id,:run,1,'old-invoke','decide:1',:hash,'decide','reserved',:at,NULL)"""),
                        {"id": str(uuid4()), "run": run_id, "hash": "a" * 64, "at": INSTANT})
                connection.execute(text("""INSERT INTO support_messages
                    (id,conversation_id,run_id,role,content,client_message_id,status,revision,created_at)
                    VALUES (:id,:chat,:run,'user','旧问题🙂',:key,'accepted',3,:at)"""),
                    {"id": str(uuid4()), "chat": chat, "run": run_id, "key": str(uuid4()), "at": INSTANT})
                for seq, kind in ((1, "run.queued"), (2, "run." + status)):
                    connection.execute(text("""INSERT INTO support_run_events
                        (id,run_id,attempt,seq,type,payload,created_at) VALUES (:id,:run,1,:seq,:kind,'{}',:at)"""),
                        {"id": str(uuid4()), "run": run_id, "seq": seq, "kind": kind, "at": INSTANT})
                connection.execute(text("""INSERT INTO support_run_outbox (id,run_id,event_type,published_at,created_at)
                    VALUES (:id,:run,'run.requested',:at,:at)"""), {"id": str(uuid4()), "run": run_id, "at": INSTANT})
                connection.execute(text("""INSERT INTO support_graph_operations
                    (run_id,operation_key,request_fingerprint,result,attempt,created_at)
                    VALUES (:run,'decide:1','old-fingerprint','{"kind":"finish"}',1,:at)"""), {"run": run_id, "at": INSTANT})
                connection.execute(text("""INSERT INTO support_reports
                    (id,run_id,conversation_id,version,operation_key,data,markdown,html,created_at)
                    VALUES (:id,:run,:chat,1,'old-report','{}','旧报告🙂','<p>旧报告🙂</p>',:at)"""),
                    {"id": str(uuid4()), "run": run_id, "chat": chat, "at": INSTANT})
            old_tables = inspect(connection).get_table_names(schema=schema)
            before = snapshot(connection, old_tables)
            with Operations.context(MigrationContext.configure(connection)):
                for revision in reversed(list(scripts.iterate_revisions(scripts.get_current_head(), "7a9c2e4f6b81"))):
                    revision.module.upgrade()
            yield connection, before
        finally:
            transaction.rollback()


@pytest.fixture(params=["orm", "migrated"])
def resume_db(request, session_factory, resume_migration):
    if request.param == "migrated":
        connection, _ = resume_migration
        savepoint = connection.begin_nested()
        try:
            yield connection
        finally:
            savepoint.rollback()
    else:
        with session_factory.kw["bind"].connect() as connection:
            transaction = connection.begin()
            try:
                yield connection
            finally:
                transaction.rollback()


def prepared_request(connection, **changes):
    require_resume(connection)
    run_id, _ = new_run(connection)
    insert_attempt(connection, run_id, changes={"status": "failed", "ended_at": INSTANT})
    for seq, kind in ((2, "run.failed"), (3, "run.resume_requested")):
        connection.execute(text("""INSERT INTO support_run_events
            (id,run_id,attempt,seq,type,payload,created_at) VALUES (:id,:run,1,:seq,:kind,'{}',:at)"""),
            {"id": str(uuid4()), "run": run_id, "seq": seq, "kind": kind, "at": INSTANT})
    return {"id": str(uuid4()), "run_id": run_id, "client_request_id": str(uuid4()),
            "from_attempt": 1, "target_attempt": 2, "request_fingerprint": "a" * 64,
            "source_status": "failed", "source_event_seq": 2, "queued_event_seq": 3, "accepted_at": INSTANT, **changes}


def insert_request(connection, values):
    fields = ",".join(values)
    params = ",".join(":" + field for field in values)
    connection.execute(text(f"INSERT INTO {TABLE} ({fields}) VALUES ({params})"), values)


def test_metadata_has_resume_request_and_composite_ownership_proofs():
    table = Base.metadata.tables.get(TABLE)
    assert table is not None, "resume permission must survive API/worker restarts"
    assert set(table.columns.keys()) == FIELDS
    targets = [tuple(element.target_fullname for element in fk.elements) for fk in table.foreign_key_constraints]
    assert targets.count(("support_run_attempts.run_id", "support_run_attempts.attempt")) == 1
    assert targets.count(("support_run_events.run_id", "support_run_events.seq")) == 2


def test_incremental_resume_upgrade_preserves_all_old_rows_and_creates_no_authorizations(resume_migration):
    connection, before = resume_migration
    require_resume(connection)
    assert snapshot(connection, before) == before
    assert connection.scalar(text(f"SELECT count(*) FROM {TABLE}")) == 0
    assert connection.scalar(text("SELECT max(attempt) FROM support_run_attempts")) == 1


def test_incremental_resume_schema_matches_orm(resume_migration):
    connection, _ = resume_migration
    require_resume(connection)
    context = MigrationContext.configure(connection, opts={
        "include_object": lambda obj, name, kind, reflected, compare: kind != "table" or name in Base.metadata.tables,
        "compare_server_default": True,
    })
    assert compare_metadata(context, Base.metadata) == []


@pytest.mark.parametrize("status", ["failed", "partial", "timed_out"])
def test_resume_request_preserves_exact_acceptance_without_creating_future_attempt(resume_db, status):
    row = prepared_request(resume_db, source_status=status)
    insert_request(resume_db, row)
    stored = dict(resume_db.execute(text(f"SELECT * FROM {TABLE} WHERE id=:id"), {"id": row["id"]}).mappings().one())
    assert stored == row
    assert resume_db.scalar(text("SELECT count(*) FROM support_run_attempts WHERE run_id=:id"), {"id": row["run_id"]}) == 1
    assert resume_db.scalar(text("SELECT first_started_at FROM support_runs WHERE id=:id"), {"id": row["run_id"]}) is None, "saving authorization must not fabricate run accounting"


def test_resume_acceptance_time_defaults_to_actual_database_time(resume_db):
    row = prepared_request(resume_db)
    row.pop("accepted_at")
    before = resume_db.scalar(text("SELECT clock_timestamp()"))
    insert_request(resume_db, row)
    after = resume_db.scalar(text("SELECT clock_timestamp()"))
    actual = resume_db.scalar(text(f"SELECT accepted_at FROM {TABLE} WHERE id=:id"), {"id": row["id"]})
    assert before <= actual <= after and actual.tzinfo is not None


@pytest.mark.parametrize("collision", ["request", "target"])
def test_same_run_cannot_get_a_second_resume_grant(resume_db, collision):
    row = prepared_request(resume_db)
    insert_request(resume_db, row)
    second = {**row, "id": str(uuid4()), "client_request_id": row["client_request_id"] if collision == "request" else str(uuid4())}
    with pytest.raises(IntegrityError), resume_db.begin_nested():
        insert_request(resume_db, second)
    assert resume_db.scalar(text(f"SELECT count(*) FROM {TABLE} WHERE run_id=:id"), {"id": row["run_id"]}) == 1


def test_request_identity_is_scoped_to_its_run(resume_db):
    one = prepared_request(resume_db)
    two = prepared_request(resume_db, client_request_id=one["client_request_id"])
    insert_request(resume_db, one)
    insert_request(resume_db, two)
    assert one["run_id"] != two["run_id"]


def test_resume_request_and_target_have_separate_database_uniqueness(resume_db):
    require_resume(resume_db)
    schema = resume_db.scalar(text("SELECT current_schema()"))
    unique_columns = {tuple(item["column_names"]) for item in inspect(resume_db).get_unique_constraints(TABLE, schema=schema)}
    assert ("run_id", "client_request_id") in unique_columns
    assert ("run_id", "target_attempt") in unique_columns


@pytest.mark.parametrize("proof", ["attempt", "source_event", "queued_event"])
def test_accepted_grant_cannot_lose_its_original_audit_or_events(resume_db, proof):
    row = prepared_request(resume_db)
    insert_request(resume_db, row)
    with pytest.raises(IntegrityError), resume_db.begin_nested():
        if proof == "attempt":
            resume_db.execute(text("DELETE FROM support_run_attempts WHERE run_id=:id"), {"id": row["run_id"]})
        else:
            seq = row["source_event_seq"] if proof == "source_event" else row["queued_event_seq"]
            resume_db.execute(text("DELETE FROM support_run_events WHERE run_id=:id AND seq=:seq"), {"id": row["run_id"], "seq": seq})
    assert resume_db.scalar(text(f"SELECT count(*) FROM {TABLE} WHERE run_id=:id"), {"id": row["run_id"]}) == 1
    assert resume_db.scalar(text("SELECT count(*) FROM support_run_attempts WHERE run_id=:id"), {"id": row["run_id"]}) == 1
    assert resume_db.scalar(text("SELECT count(*) FROM support_run_events WHERE run_id=:id"), {"id": row["run_id"]}) == 2


@pytest.mark.parametrize("proof", ["attempt", "source_event", "queued_event"])
def test_resume_cannot_borrow_another_runs_ownership_evidence(resume_db, proof):
    row = prepared_request(resume_db)
    other = prepared_request(resume_db)
    if proof == "attempt":
        resume_db.execute(text("DELETE FROM support_run_attempts WHERE run_id=:id"), {"id": row["run_id"]})
    else:
        seq = row["source_event_seq"] if proof == "source_event" else row["queued_event_seq"]
        resume_db.execute(text("DELETE FROM support_run_events WHERE run_id=:id AND seq=:seq"), {"id": row["run_id"], "seq": seq})
    assert resume_db.scalar(text("SELECT count(*) FROM support_run_events WHERE run_id=:id"), {"id": other["run_id"]}) == 2
    with pytest.raises(IntegrityError), resume_db.begin_nested():
        insert_request(resume_db, row)


@pytest.mark.parametrize("changes", [
    {"from_attempt": 0, "target_attempt": 1},
    {"from_attempt": 1, "target_attempt": 1},
    {"from_attempt": 1, "target_attempt": 3},
    {"from_attempt": 2, "target_attempt": 3},
    {"source_status": "completed"}, {"source_status": "cancelled"},
    {"source_status": "awaiting_input"}, {"source_status": "running"},
    {"client_request_id": "not-a-uuid"}, {"client_request_id": "A" * 36},
    {"client_request_id": "00000000000000000000000000000000"},
    {"request_fingerprint": "a" * 63}, {"request_fingerprint": "A" * 64},
    {"request_fingerprint": "g" * 64}, {"request_fingerprint": "a" * 63 + "\n"},
    {"source_event_seq": 0, "queued_event_seq": 1},
    {"source_event_seq": 2, "queued_event_seq": 2},
    {"source_event_seq": 2, "queued_event_seq": 4},
    {"accepted_at": None},
])
def test_invalid_resume_authorization_is_rejected_atomically(resume_db, changes):
    row = prepared_request(resume_db)
    if changes.get("from_attempt") == 2:
        insert_attempt(resume_db, row["run_id"], changes={"attempt": 2})
    # Provide event FKs even for invalid ordering, so success/failure depends
    # on ordering constraints instead of an accidentally missing fixture row.
    for seq in {changes.get("source_event_seq", 2), changes.get("queued_event_seq", 3)} - {2, 3}:
        resume_db.execute(text("""INSERT INTO support_run_events
            (id,run_id,attempt,seq,type,payload,created_at) VALUES (:id,:run,1,:seq,'fixture.event','{}',:at)"""),
            {"id": str(uuid4()), "run": row["run_id"], "seq": seq, "at": INSTANT})
    with pytest.raises(DBAPIError), resume_db.begin_nested():
        insert_request(resume_db, {**row, **changes})
    assert resume_db.scalar(text(f"SELECT count(*) FROM {TABLE} WHERE run_id=:id"), {"id": row["run_id"]}) == 0
