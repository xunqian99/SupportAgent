"""B05-D2a / TC-S5-04/06/07: call identity, uncertainty and old-data safety.

Only the isolated research_test database is used. This validates data contracts,
not the future reservation service or formal worker's remote-call enforcement.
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
from sqlalchemy.exc import DBAPIError, IntegrityError

from techresearch.storage import Base

from .test_s5_recovery_schema import insert_attempt, new_run

TABLE = "support_call_reservations"
FIELDS = {
    "id", "run_id", "attempt", "invocation_key", "operation_key",
    "request_fingerprint", "category", "status", "reserved_at", "finished_at",
}
INSTANT = datetime(2026, 11, 23, tzinfo=UTC)


def require_calls(connection):
    schema = connection.scalar(text("SELECT current_schema()"))
    inspector = inspect(connection)
    assert TABLE in inspector.get_table_names(schema=schema), "call attempts need a durable ledger"
    assert {c["name"] for c in inspector.get_columns(TABLE, schema=schema)} == FIELDS
    assert "call_budget_state" in {
        c["name"] for c in inspector.get_columns("support_runs", schema=schema)
    }, "call history cannot be inferred from time-budget state"


@pytest.fixture(scope="module")
def call_migration(session_factory):
    engine = session_factory.kw["bind"]
    assert engine.url.database == "research_test"
    scripts = ScriptDirectory.from_config(Config("alembic.ini"))
    schema = "call_migration_" + uuid4().hex
    with engine.connect() as connection:
        transaction = connection.begin()
        try:
            connection.exec_driver_sql(f'CREATE SCHEMA "{schema}"')
            connection.exec_driver_sql(f'SET LOCAL search_path TO "{schema}", public')
            with Operations.context(MigrationContext.configure(connection)):
                for revision in reversed(list(scripts.walk_revisions(base="base", head="e6f7a8b9c0d1"))):
                    revision.module.upgrade()
            runs = []
            for status in ("queued", "running", "completed"):
                run_id, _ = new_run(connection)
                runs.append(run_id)
                if status != "queued":
                    audit = insert_attempt(connection, run_id)
                    connection.execute(text("""
                        UPDATE support_runs SET status=:status, first_started_at=:start,
                          lease_token=:token, lease_until=:expiry, active_ms=15000,
                          decision_calls=3, tool_calls=7, graph_thread_id='saved-thread',
                          graph_checkpoint_id='saved-pointer', graph_version='support-graph-v2'
                        WHERE id=:id
                    """), {"id": run_id, "status": status, "start": audit["started_at"],
                          "token": audit["lease_token"], "expiry": audit["lease_until"]})
            for statement in (
                """INSERT INTO support_messages(id,conversation_id,run_id,role,content,
                    client_message_id,status,revision,created_at)
                SELECT 'call-old-message',conversation_id,id,'assistant','旧正文🙂',
                    'call-old-assistant','streaming',4,now() FROM support_runs WHERE id=:id""",
                """INSERT INTO support_run_events(id,run_id,attempt,seq,type,payload,created_at)
                VALUES ('call-old-event',:id,1,2,'message.delta','{"text":"旧正文🙂"}',now())""",
                """INSERT INTO support_graph_operations(run_id,operation_key,request_fingerprint,result,attempt,created_at)
                VALUES (:id,'decide:1','old-fingerprint','{"kind":"finish"}',1,now())""",
                """INSERT INTO support_reports(id,run_id,conversation_id,version,operation_key,data,markdown,html,created_at)
                SELECT 'call-old-report',id,conversation_id,1,'old-export','{}','旧报告','<p>旧报告</p>',now()
                FROM support_runs WHERE id=:id""",
            ):
                connection.execute(text(statement), {"id": runs[1]})
            tables = (
                "users", "support_conversations", "support_runs", "support_run_attempts",
                "support_messages", "support_run_events", "support_graph_operations", "support_reports",
            )
            before = {
                table: [dict(row) for row in connection.execute(text(f'SELECT * FROM "{table}" ORDER BY 1')).mappings()]
                for table in tables
            }
            with Operations.context(MigrationContext.configure(connection)):
                for revision in reversed(list(scripts.iterate_revisions(scripts.get_current_head(), "e6f7a8b9c0d1"))):
                    revision.module.upgrade()
            yield connection, before
        finally:
            transaction.rollback()


@pytest.fixture(params=["orm", "migrated"])
def call_db(request, session_factory, call_migration):
    if request.param == "migrated":
        connection, _ = call_migration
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


def prepared_call(connection, **changes):
    require_calls(connection)
    run_id, _ = new_run(connection)
    insert_attempt(connection, run_id)
    return {
        "id": str(uuid4()), "run_id": run_id, "attempt": 1,
        "invocation_key": "invoke:" + uuid4().hex, "operation_key": "observation:1",
        "request_fingerprint": "a" * 64, "category": "mcp", "status": "reserved",
        "reserved_at": INSTANT, "finished_at": None, **changes,
    }


def insert_call(connection, values):
    fields = ",".join(values)
    parameters = ",".join(":" + field for field in values)
    connection.execute(text(f"INSERT INTO {TABLE} ({fields}) VALUES ({parameters})"), values)


def test_metadata_represents_call_history_and_attempt_ownership():
    table = Base.metadata.tables.get(TABLE)
    assert table is not None, "a remote attempt needs durable identity before dispatch"
    assert set(table.columns.keys()) == FIELDS
    assert "call_budget_state" in Base.metadata.tables["support_runs"].columns
    assert any(
        {element.target_fullname for element in constraint.elements}
        == {"support_run_attempts.run_id", "support_run_attempts.attempt"}
        for constraint in table.foreign_key_constraints
    )


def test_incremental_upgrade_preserves_every_old_column_and_marks_unknown(call_migration):
    connection, before = call_migration
    require_calls(connection)
    for table, rows in before.items():
        after = list(connection.execute(text(f'SELECT * FROM "{table}" ORDER BY 1')).mappings())
        assert len(after) == len(rows)
        for old, current in zip(rows, after, strict=True):
            assert {key: current[key] for key in old} == old, table
            if table == "support_runs":
                assert current["call_budget_state"] == "legacy_unknown"
                assert current["budget_state"] == old["budget_state"]
    assert connection.scalar(text(f"SELECT count(*) FROM {TABLE}")) == 0


def test_migrated_call_schema_matches_orm_without_rebuilding_old_data(call_migration):
    connection, _ = call_migration
    require_calls(connection)
    context = MigrationContext.configure(connection, opts={
        "include_object": lambda obj, name, kind, reflected, compare: kind != "table" or name in Base.metadata.tables,
        "compare_server_default": True,
    })
    assert compare_metadata(context, Base.metadata) == []


def test_new_run_has_known_call_history_and_reserved_call_defaults(call_db):
    row = prepared_call(call_db)
    assert call_db.scalar(text("SELECT call_budget_state FROM support_runs WHERE id=:id"), {"id": row["run_id"]}) == "tracked"
    row.pop("status")
    insert_call(call_db, row)
    stored = call_db.execute(text(f"SELECT * FROM {TABLE} WHERE id=:id"), {"id": row["id"]}).mappings().one()
    assert stored["status"] == "reserved" and stored["finished_at"] is None
    assert stored["reserved_at"] == INSTANT


@pytest.mark.parametrize("category", ["decide", "compose", "retrieve", "mcp"])
def test_call_categories_preserve_uncertain_and_completed_attempts(call_db, category):
    row = prepared_call(call_db, category=category)
    insert_call(call_db, row)
    call_db.execute(text(f"UPDATE {TABLE} SET status='succeeded',finished_at=:at WHERE id=:id"), {"id": row["id"], "at": INSTANT})
    stored = call_db.execute(text(f"SELECT status,finished_at FROM {TABLE} WHERE id=:id"), {"id": row["id"]}).one()
    assert stored == ("succeeded", INSTANT)


def test_same_logical_operation_allows_new_identity_but_duplicate_invocation_is_rejected(call_db):
    first = prepared_call(call_db)
    insert_call(call_db, first)
    second = {**first, "id": str(uuid4()), "invocation_key": "retry:2", "status": "failed", "finished_at": INSTANT + timedelta(seconds=1)}
    insert_call(call_db, second)
    with pytest.raises(IntegrityError), call_db.begin_nested():
        insert_call(call_db, {**second, "id": str(uuid4()), "operation_key": "different:operation"})
    rows = call_db.execute(text(f"SELECT invocation_key,status FROM {TABLE} WHERE run_id=:id ORDER BY reserved_at,invocation_key"), {"id": first["run_id"]}).all()
    assert set(rows) == {(first["invocation_key"], "reserved"), (second["invocation_key"], "failed")}
    other = prepared_call(call_db, invocation_key=first["invocation_key"])
    insert_call(call_db, other)


@pytest.mark.parametrize("status", ["reserved", "failed", "succeeded"])
def test_compose_limit_is_per_attempt_and_does_not_restrict_other_categories(call_db, status):
    first = prepared_call(call_db, category="compose", status=status,
                          finished_at=None if status == "reserved" else INSTANT)
    insert_call(call_db, first)
    with pytest.raises(IntegrityError), call_db.begin_nested():
        insert_call(call_db, {**first, "id": str(uuid4()), "invocation_key": "compose:duplicate"})
    insert_attempt(call_db, first["run_id"], changes={"attempt": 2})
    insert_call(call_db, {**first, "id": str(uuid4()), "attempt": 2, "invocation_key": "compose:attempt2"})
    for number in (1, 2):
        insert_call(call_db, {**first, "id": str(uuid4()), "category": "decide", "invocation_key": f"decide:{number}"})


def test_composite_foreign_key_cannot_borrow_another_runs_attempt(call_db):
    first = prepared_call(call_db)
    other = prepared_call(call_db)
    insert_attempt(call_db, other["run_id"], changes={"attempt": 2})
    with pytest.raises(IntegrityError), call_db.begin_nested():
        insert_call(call_db, {**first, "attempt": 2})
    assert call_db.scalar(text(f"SELECT count(*) FROM {TABLE} WHERE run_id=:id"), {"id": first["run_id"]}) == 0


@pytest.mark.parametrize("changes", [
    {"category": "shell"}, {"status": "sent"}, {"status": "succeeded"},
    {"status": "failed"}, {"finished_at": INSTANT},
    {"status": "failed", "finished_at": INSTANT - timedelta(microseconds=1)},
    {"invocation_key": ""}, {"invocation_key": " "}, {"invocation_key": "a" * 101},
    {"operation_key": ""}, {"operation_key": "决定:1"}, {"operation_key": "bad key"},
    {"operation_key": "a" * 101}, {"request_fingerprint": "A" * 64},
    {"request_fingerprint": "a" * 63}, {"request_fingerprint": "g" * 64},
    {"invocation_key": "valid\n"}, {"request_fingerprint": "a" * 63 + "\n"},
])
def test_invalid_call_identity_state_and_time_are_rejected_without_partial_insert(call_db, changes):
    row = prepared_call(call_db, **changes)
    with pytest.raises(DBAPIError), call_db.begin_nested():
        insert_call(call_db, row)
    assert call_db.scalar(text(f"SELECT count(*) FROM {TABLE} WHERE run_id=:id"), {"id": row["run_id"]}) == 0


def test_call_history_state_rejects_invented_known_zero(call_db):
    row = prepared_call(call_db)
    with pytest.raises(IntegrityError), call_db.begin_nested():
        call_db.execute(text("UPDATE support_runs SET call_budget_state='assume-zero' WHERE id=:id"), {"id": row["run_id"]})


def test_exact_maximum_identity_length_and_all_allowed_punctuation_are_preserved(call_db):
    row = prepared_call(call_db, invocation_key="1:._-" + "a" * 95, operation_key="a" * 100)
    insert_call(call_db, row)
    stored = dict(call_db.execute(text(f"SELECT * FROM {TABLE} WHERE id=:id"), {"id": row["id"]}).mappings().one())
    assert stored == row


def test_call_lookup_index_and_compose_partial_index_are_persisted(call_db):
    require_calls(call_db)
    schema = call_db.scalar(text("SELECT current_schema()"))
    indexes = inspect(call_db).get_indexes(TABLE, schema=schema)
    assert any(index["column_names"] == ["run_id", "operation_key"] for index in indexes)
    assert any(index["unique"] and index["column_names"] == ["run_id", "attempt"]
               and "compose" in str(index["dialect_options"].get("postgresql_where")) for index in indexes)
