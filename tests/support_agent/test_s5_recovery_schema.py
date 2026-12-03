"""B05-B / TC-S5-04/05/06/07: recovery data, real incremental migration.

All DDL/data stay in research_test transactions. The migrated schema starts at
the real d5 revision; the second backend uses production ORM-created tables.
"""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError

from techresearch.storage import Base

RUN_FIELDS = {
    "lease_token", "lease_until", "first_started_at", "active_ms", "decision_calls",
    "budget_state", "max_attempts", "max_active_ms", "max_wall_ms", "max_decisions",
    "max_tool_calls", "parent_run_id", "retry_request_id", "retry_fingerprint",
}
ATTEMPT_FIELDS = {
    "run_id", "attempt", "lease_token", "status", "started_at", "heartbeat_at",
    "lease_until", "ended_at", "active_ms",
}
LIMITS = {
    "max_attempts": 2, "max_active_ms": 300000, "max_wall_ms": 900000,
    "max_decisions": 12, "max_tool_calls": 20,
}


def require_schema(connection):
    schema = connection.scalar(text("SELECT current_schema()"))
    inspector = inspect(connection)
    columns = {column["name"] for column in inspector.get_columns("support_runs", schema=schema)}
    assert RUN_FIELDS <= columns, "run recovery fields must be durably represented"
    assert "support_run_attempts" in inspector.get_table_names(schema=schema), "execution attempts must be durable"
    attempt_columns = {column["name"] for column in inspector.get_columns("support_run_attempts", schema=schema)}
    assert ATTEMPT_FIELDS == attempt_columns


@pytest.fixture(scope="module")
def migrated_schema(session_factory):
    engine = session_factory.kw["bind"]
    assert engine.url.database == "research_test"
    scripts = ScriptDirectory.from_config(Config("alembic.ini"))
    schema = "recovery_migration_" + uuid4().hex
    with engine.connect() as connection:
        transaction = connection.begin()
        try:
            connection.exec_driver_sql(f'CREATE SCHEMA "{schema}"')
            connection.exec_driver_sql(f'SET LOCAL search_path TO "{schema}", public')
            with Operations.context(MigrationContext.configure(connection)):
                for revision in reversed(list(scripts.walk_revisions(base="base", head="d5e6f7a8b9c0"))):
                    revision.module.upgrade()
            connection.execute(text("""
                INSERT INTO users(id,username,password_hash) VALUES ('recovery-old-owner','recovery-old-owner','fixture');
                INSERT INTO support_conversations(id,owner_id,title,created_at)
                VALUES ('recovery-old-chat','recovery-old-owner','旧恢复会话',now());
            """))
            statuses = ["queued", "running", "completed", "partial", "failed", "cancelled", "timed_out", "awaiting_input"]
            for status in statuses:
                connection.execute(text("""
                    INSERT INTO support_runs(id,conversation_id,status,attempt,next_seq,tool_calls,created_at,updated_at,
                        context_snapshot,context_revision,request_fingerprint,graph_thread_id,graph_checkpoint_id,graph_version)
                    VALUES (:id,'recovery-old-chat',:status,2,4,7,'2026-11-01T00:00:00Z','2026-11-01T00:01:00Z',
                        '{"environment_id":"legacy-env"}',3,:fingerprint,'old-thread','old-pointer','support-graph-v2')
                """), {"id": "recovery-old-" + status, "status": status, "fingerprint": "a" * 64})
            connection.execute(text("""
                INSERT INTO support_messages(id,conversation_id,run_id,role,content,client_message_id,status,revision,created_at)
                VALUES ('recovery-old-message','recovery-old-chat','recovery-old-running','assistant','已保存的旧正文🙂','legacy-assistant','streaming',5,now());
                INSERT INTO support_run_events(id,run_id,attempt,seq,type,payload,created_at)
                VALUES ('recovery-old-event','recovery-old-running',2,4,'message.delta','{"text":"已保存的旧正文🙂"}',now());
                INSERT INTO support_reports(id,run_id,conversation_id,version,operation_key,data,markdown,html,created_at)
                VALUES ('recovery-old-report','recovery-old-completed','recovery-old-chat',1,'legacy-export','{}','旧报告','<p>旧报告</p>',now());
                INSERT INTO support_run_outbox(id,run_id,event_type,published_at,created_at)
                VALUES ('recovery-old-outbox','recovery-old-queued','run.requested',NULL,now());
                INSERT INTO support_graph_operations(run_id,operation_key,request_fingerprint,result,attempt,created_at)
                VALUES ('recovery-old-running','observation:1','legacy-fingerprint','{"observation_id":"saved-observation"}',2,now());
            """))
            tables = ["users", "support_conversations", "support_runs", "support_messages", "support_run_events", "support_reports", "support_run_outbox", "support_graph_operations"]
            before = {table: [dict(row) for row in connection.execute(text(f'SELECT * FROM "{schema}"."{table}" ORDER BY 1')).mappings()] for table in tables}
            with Operations.context(MigrationContext.configure(connection)):
                for revision in reversed(list(scripts.iterate_revisions(scripts.get_current_head(), "d5e6f7a8b9c0"))):
                    revision.module.upgrade()
            yield {"connection": connection, "schema": schema, "before": before}
        finally:
            transaction.rollback()


@pytest.fixture(params=["orm", "migrated"])
def recovery_db(request, session_factory, migrated_schema):
    if request.param == "migrated":
        connection = migrated_schema["connection"]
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


def new_run(connection, *, conversation_id=None):
    marker = uuid4().hex
    if conversation_id is None:
        connection.execute(text("INSERT INTO users(id,username,password_hash) VALUES (:id,:id,'fixture')"), {"id": marker})
        conversation_id = uuid4().hex
        connection.execute(text("INSERT INTO support_conversations(id,owner_id,title,created_at) VALUES (:chat,:owner,'new recovery chat',now())"), {"chat": conversation_id, "owner": marker})
    run_id = uuid4().hex
    connection.execute(text("""
        INSERT INTO support_runs(id,conversation_id,status,attempt,next_seq,tool_calls,created_at,updated_at)
        VALUES (:id,:chat,'queued',1,1,0,now(),now())
    """), {"id": run_id, "chat": conversation_id})
    return run_id, conversation_id


def change_run(connection, run_id, changes):
    assignments = ", ".join(f'"{field}" = :{field}' for field in changes)
    connection.execute(text(f"UPDATE support_runs SET {assignments} WHERE id=:id"), {"id": run_id, **changes})


def insert_attempt(connection, run_id, *, changes=None):
    started = datetime(2026, 11, 22, 0, 0, tzinfo=UTC)
    values = {
        "run_id": run_id, "attempt": 1, "lease_token": uuid4().hex, "status": "running",
        "started_at": started, "heartbeat_at": started + timedelta(seconds=15),
        "lease_until": started + timedelta(seconds=75), "ended_at": None, "active_ms": 15000,
        **(changes or {}),
    }
    connection.execute(text("""
        INSERT INTO support_run_attempts(run_id,attempt,lease_token,status,started_at,heartbeat_at,lease_until,ended_at,active_ms)
        VALUES (:run_id,:attempt,:lease_token,:status,:started_at,:heartbeat_at,:lease_until,:ended_at,:active_ms)
    """), values)
    return values


def test_migration_preserves_old_data_and_marks_unknown_without_fabricating_history(migrated_schema):
    connection = migrated_schema["connection"]
    require_schema(connection)
    for table, before in migrated_schema["before"].items():
        after = [dict(row) for row in connection.execute(text(f'SELECT * FROM "{migrated_schema["schema"]}"."{table}" ORDER BY 1')).mappings()]
        assert len(after) == len(before)
        for old, current in zip(before, after, strict=True):
            assert {key: current[key] for key in old} == old, f"legacy {table} content changed"
            if table == "support_runs":
                assert current["budget_state"] == "legacy_unknown"
                assert current["active_ms"] == current["decision_calls"] == 0
                assert all(current[field] is None for field in ("lease_token", "lease_until", "first_started_at", "parent_run_id", "retry_request_id", "retry_fingerprint"))
                assert {key: current[key] for key in LIMITS} == LIMITS
    assert connection.scalar(text("SELECT count(*) FROM support_run_attempts")) == 0


def test_metadata_exposes_durable_recovery_contract():
    assert RUN_FIELDS <= set(Base.metadata.tables["support_runs"].columns.keys())
    attempts = Base.metadata.tables.get("support_run_attempts")
    assert attempts is not None, "production ORM must persist each execution attempt"
    assert set(attempts.columns.keys()) == ATTEMPT_FIELDS


def test_full_incremental_schema_matches_current_metadata(migrated_schema):
    connection = migrated_schema["connection"]
    context = MigrationContext.configure(connection, opts={
        "target_metadata": Base.metadata,
        "include_object": lambda obj, name, type_, reflected, compare_to: type_ != "table" or name in Base.metadata.tables,
        "compare_server_default": True,
    })
    assert compare_metadata(context, Base.metadata) == []


def test_recovery_scan_has_status_and_lease_expiry_index(recovery_db):
    schema = recovery_db.scalar(text("SELECT current_schema()"))
    indexes = inspect(recovery_db).get_indexes("support_runs", schema=schema)
    assert any(index["column_names"] == ["status", "lease_until"] for index in indexes), "expiry scans need the persisted lease index"


def test_new_run_defaults_are_tracked_and_limits_can_only_be_lowered(recovery_db):
    require_schema(recovery_db)
    run_id, _ = new_run(recovery_db)
    row = recovery_db.execute(text("SELECT * FROM support_runs WHERE id=:id"), {"id": run_id}).mappings().one()
    assert row["budget_state"] == "tracked"
    assert row["active_ms"] == row["decision_calls"] == 0
    assert row["lease_token"] is row["lease_until"] is row["first_started_at"] is None
    assert {key: row[key] for key in LIMITS} == LIMITS
    change_run(recovery_db, run_id, dict(max_attempts=1, max_active_ms=1000, max_wall_ms=2000, max_decisions=1, max_tool_calls=0))
    assert recovery_db.scalar(text("SELECT max_tool_calls FROM support_runs WHERE id=:id"), {"id": run_id}) == 0


def test_valid_attempt_and_lease_are_persisted_with_timezone(recovery_db):
    require_schema(recovery_db)
    run_id, _ = new_run(recovery_db)
    attempt = insert_attempt(recovery_db, run_id)
    change_run(recovery_db, run_id, {
        "lease_token": attempt["lease_token"], "lease_until": attempt["lease_until"],
        "first_started_at": attempt["started_at"], "active_ms": 15000, "decision_calls": 3,
    })
    stored = dict(recovery_db.execute(text("SELECT * FROM support_run_attempts WHERE run_id=:id"), {"id": run_id}).mappings().one())
    assert stored == attempt
    assert stored["started_at"].tzinfo is not None
    assert recovery_db.scalar(text("SELECT active_ms FROM support_runs WHERE id=:id"), {"id": run_id}) == 15000
    insert_attempt(recovery_db, run_id, changes={"attempt": 2, "status": "expired", "ended_at": attempt["lease_until"]})


def test_actual_counters_can_record_exhaustion_without_clamping_or_integer_overflow(recovery_db):
    require_schema(recovery_db)
    run_id, _ = new_run(recovery_db)
    consumed = 2**31 + 1
    change_run(recovery_db, run_id, {"active_ms": consumed, "decision_calls": 13, "tool_calls": 21})
    insert_attempt(recovery_db, run_id, changes={"active_ms": consumed, "status": "timed_out"})
    assert recovery_db.execute(text("SELECT active_ms,decision_calls,tool_calls FROM support_runs WHERE id=:id"), {"id": run_id}).one() == (consumed, 13, 21)
    assert recovery_db.scalar(text("SELECT active_ms FROM support_run_attempts WHERE run_id=:id"), {"id": run_id}) == consumed


@pytest.mark.parametrize("changes", [
    {"active_ms": -1}, {"decision_calls": -1}, {"budget_state": "invented-zero"},
    {"lease_token": "half-lease"}, {"lease_until": datetime(2026, 11, 22, tzinfo=UTC)},
    {"retry_request_id": "half-retry"},
])
def test_invalid_run_budget_and_partial_identity_are_rejected(recovery_db, changes):
    require_schema(recovery_db)
    run_id, _ = new_run(recovery_db)
    with pytest.raises(IntegrityError), recovery_db.begin_nested():
        change_run(recovery_db, run_id, changes)


@pytest.mark.parametrize("field,value", [
    (field, value)
    for field, ceiling in LIMITS.items()
    for value in ((-1 if field == "max_tool_calls" else 0), ceiling + 1)
])
def test_run_budget_snapshot_rejects_zero_negative_and_above_ceiling(recovery_db, field, value):
    require_schema(recovery_db)
    run_id, _ = new_run(recovery_db)
    with pytest.raises(IntegrityError), recovery_db.begin_nested():
        change_run(recovery_db, run_id, {field: value})


@pytest.mark.parametrize("changes", [
    {"attempt": 0}, {"status": "unknown"}, {"active_ms": -1},
    {"heartbeat_at": datetime(2026, 11, 21, tzinfo=UTC)},
    {"lease_until": datetime(2026, 11, 22, tzinfo=UTC)},
    {"ended_at": datetime(2026, 11, 21, tzinfo=UTC)},
    {"ended_at": datetime(2026, 11, 22, 0, 0, 1, tzinfo=UTC)},
])
def test_invalid_attempt_state_budget_and_clock_ranges_are_rejected(recovery_db, changes):
    require_schema(recovery_db)
    run_id, _ = new_run(recovery_db)
    with pytest.raises(IntegrityError), recovery_db.begin_nested():
        insert_attempt(recovery_db, run_id, changes=changes)


@pytest.mark.parametrize("duplicate", ["attempt", "lease_token"])
def test_attempt_number_and_lease_token_cannot_be_reused(recovery_db, duplicate):
    require_schema(recovery_db)
    run_id, _ = new_run(recovery_db)
    first = insert_attempt(recovery_db, run_id)
    changes = {"attempt": 1} if duplicate == "attempt" else {"attempt": 2, "lease_token": first["lease_token"]}
    with pytest.raises(IntegrityError), recovery_db.begin_nested():
        insert_attempt(recovery_db, run_id, changes=changes)


def test_retry_request_key_is_unique_per_conversation_and_normal_runs_allow_null(recovery_db):
    require_schema(recovery_db)
    parent, chat = new_run(recovery_db)
    first, _ = new_run(recovery_db, conversation_id=chat)
    second, _ = new_run(recovery_db, conversation_id=chat)
    retry_fields = {"parent_run_id": parent, "retry_request_id": "client-retry-1", "retry_fingerprint": "b" * 64}
    change_run(recovery_db, first, retry_fields)
    with pytest.raises(IntegrityError), recovery_db.begin_nested():
        change_run(recovery_db, second, retry_fields)
    third_parent, other_chat = new_run(recovery_db)
    third, _ = new_run(recovery_db, conversation_id=other_chat)
    change_run(recovery_db, third, {**retry_fields, "parent_run_id": third_parent})


def test_retry_cannot_reference_itself(recovery_db):
    require_schema(recovery_db)
    run_id, _ = new_run(recovery_db)
    with pytest.raises(IntegrityError), recovery_db.begin_nested():
        change_run(recovery_db, run_id, {"parent_run_id": run_id, "retry_request_id": "self-retry", "retry_fingerprint": "c" * 64})
