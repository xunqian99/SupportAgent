"""TC-S4-07/08/10: confirmed context, immutable run scope and compatibility."""

from uuid import uuid4

import pytest
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from sqlalchemy import inspect, text

from techresearch.api import MessageInput
from techresearch.support.runtime import SupportRunRuntime

from .stream_fixture import scripted_stream


def test_context_migration_preserves_legacy_records_and_defaults(session_factory):
    """TC-S4-10/B01-B1: migrate actual old schema/data without recreating its tables."""
    engine = session_factory.kw["bind"]
    assert engine.url.database == "research_test"
    scripts = ScriptDirectory.from_config(Config("alembic.ini"))
    previous = "b3c4d5e6f7a8"
    schema = "context_migration_" + uuid4().hex
    with engine.connect() as connection:
        transaction = connection.begin()
        try:
            connection.exec_driver_sql(f'CREATE SCHEMA "{schema}"')
            connection.exec_driver_sql(f'SET LOCAL search_path TO "{schema}", public')
            with Operations.context(MigrationContext.configure(connection)):
                for revision in reversed(list(scripts.walk_revisions(base="base", head=previous))):
                    revision.module.upgrade()
            # Fixed raw INSERTs intentionally exercise the old schema, not current ORM defaults.
            connection.execute(text("""
                INSERT INTO users (id, username, password_hash)
                VALUES ('legacy-owner', 'legacy-context-owner', 'fixture');
                INSERT INTO support_conversations (id, owner_id, title, created_at)
                VALUES ('legacy-chat', 'legacy-owner', '旧会话', now());
                INSERT INTO support_runs
                    (id, conversation_id, status, attempt, next_seq, tool_calls, created_at, updated_at)
                VALUES ('legacy-run', 'legacy-chat', 'completed', 1, 1, 0, now(), now());
                INSERT INTO support_messages
                    (id, conversation_id, run_id, role, content, client_message_id, status, revision, created_at)
                VALUES ('legacy-message', 'legacy-chat', 'legacy-run', 'user', '旧问题', 'legacy-key', 'accepted', 1, now());
                INSERT INTO support_run_events (id, run_id, attempt, seq, type, payload, created_at)
                VALUES ('legacy-event', 'legacy-run', 1, 1, 'run.completed', '{"answer":"旧回答"}', now());
                INSERT INTO support_reports
                    (id, run_id, conversation_id, version, operation_key, data, markdown, html, created_at)
                VALUES ('legacy-report', 'legacy-run', 'legacy-chat', 1, 'legacy-export', '{}', '旧报告', '<p>旧报告</p>', now());
            """))
            before = {
                table: list(connection.execute(text(f'SELECT * FROM "{schema}"."{table}"')).mappings())
                for table in ("users", "support_messages", "support_run_events", "support_reports")
            }
            with Operations.context(MigrationContext.configure(connection)):
                for revision in reversed(list(scripts.iterate_revisions(scripts.get_current_head(), previous))):
                    revision.module.upgrade()

            inspector = inspect(connection)
            conversation_columns = {column["name"] for column in inspector.get_columns("support_conversations", schema=schema)}
            run_columns = {column["name"] for column in inspector.get_columns("support_runs", schema=schema)}
            assert {"confirmed_context", "context_revision"} <= conversation_columns, "迁移未保存会话确认条件"
            assert {"context_snapshot", "context_revision", "request_fingerprint"} <= run_columns, "迁移未保存运行条件快照"
            assert connection.execute(text("SELECT confirmed_context, context_revision FROM support_conversations WHERE id='legacy-chat'")).one() == ({}, 0)
            assert connection.execute(text("SELECT context_snapshot, context_revision, request_fingerprint FROM support_runs WHERE id='legacy-run'")).one() == ({}, 0, None)
            for table, rows in before.items():
                assert list(connection.execute(text(f'SELECT * FROM "{schema}"."{table}"')).mappings()) == rows
            # Old inserts omitting new fields must remain compatible through server defaults.
            connection.execute(text("INSERT INTO support_conversations (id, owner_id, title, created_at) VALUES ('after-chat', 'legacy-owner', '兼容写入', now())"))
            assert connection.execute(text("SELECT confirmed_context, context_revision FROM support_conversations WHERE id='after-chat'")).one() == ({}, 0)
        finally:
            # PostgreSQL transactional DDL rolls back only this temporary schema and its data.
            transaction.rollback()


@pytest.mark.parametrize("patch", [
    {}, {"time_range": None}, {"environment_id": " demo-a ", "service_id": " worker "},
    {"component_version": "5.5.3"},
])
def test_message_input_preserves_explicit_patch_fields(patch):
    """TC-S4-07: a valid patch must reach persistence instead of being silently ignored."""
    body = MessageInput.model_validate({
        "content": "检查任务", "client_message_id": "context-schema",
        "context_patch": patch, "expected_context_revision": 0,
    })
    normalized = {key: value.strip() if isinstance(value, str) else value for key, value in patch.items()}
    assert body.model_dump(mode="json", exclude_unset=True).get("context_patch") == normalized


@pytest.mark.parametrize("extra", [
    {"context_patch": None},
    {"context_patch": {"environment_id": ""}, "expected_context_revision": 0},
    {"context_patch": {"environment_id": "  "}, "expected_context_revision": 0},
    {"context_patch": {"service_id": 42}, "expected_context_revision": 0},
    {"context_patch": {"component_version": "v" * 101}, "expected_context_revision": 0},
    {"context_patch": {"tool_budget": 9999}, "expected_context_revision": 0},
    {"context_patch": {"environment_id": "demo-a"}},
    {"context_patch": {"time_range": None}, "expected_context_revision": -1},
    {"context_patch": {"time_range": None}, "expected_context_revision": True},
    {"context_patch": {"time_range": None}, "expected_context_revision": "0"},
    {"unexpected": "do not silently accept"},
    {"context_patch": {"time_range": {"since": "2026-11-22T00:00:00", "until": "2026-11-22T01:00:00"}}, "expected_context_revision": 0},
    {"context_patch": {"time_range": {"since": "2026-11-22T00:00:00Z", "until": "2026-11-22T00:00:00Z"}}, "expected_context_revision": 0},
    {"context_patch": {"time_range": {"since": "2026-11-22T01:00:00Z", "until": "2026-11-22T00:00:00Z"}}, "expected_context_revision": 0},
    {"context_patch": {"time_range": {"since": "2026-11-22T00:00:00Z", "until": "2026-11-22T01:00:01Z"}}, "expected_context_revision": 0},
    {"context_patch": {"time_range": {"since": "2026-11-22T00:00:00Z", "until": "2026-11-22T00:10:00Z", "extra": "bad"}}, "expected_context_revision": 0},
])
def test_message_input_rejects_invalid_context_before_acceptance(extra):
    """TC-S4-07/10: malformed or unversioned changes may not be accepted as no-ops."""
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        MessageInput.model_validate({
            "content": "检查任务", "client_message_id": "context-invalid", **extra,
        })


def test_message_input_normalizes_timezone_and_distinguishes_omission():
    """TC-S4-07: normalize timestamps without turning missing fields into explicit nulls."""
    body = MessageInput.model_validate({
        "content": "查日志", "client_message_id": "context-time",
        "expected_context_revision": 3,
        "context_patch": {"time_range": {
            "since": "2026-11-22T08:00:00+08:00", "until": "2026-11-22T09:00:00+08:00",
        }},
    })
    serialized = body.model_dump(mode="json", exclude_unset=True)
    assert serialized.get("context_patch") == {"time_range": {
        "since": "2026-11-22T00:00:00Z", "until": "2026-11-22T01:00:00Z",
    }}
    unchanged = MessageInput.model_validate({"content": "继续", "client_message_id": "context-unchanged"})
    assert "context_patch" not in unchanged.model_dump(exclude_unset=True)


@pytest.fixture
def context_api(session_factory, users, tmp_path):
    import hashlib
    from datetime import timedelta

    from fastapi.testclient import TestClient

    from techresearch.api import create_app
    from techresearch.config import Settings
    from techresearch.storage import SessionToken, now

    owner, other = users
    token = uuid4().hex
    with session_factory.begin() as session:
        session.add(SessionToken(
            token_hash=hashlib.sha256(token.encode()).hexdigest(), user_id=owner,
            expires_at=now() + timedelta(hours=1),
        ))
    config = Settings(data_dir=str(tmp_path), support_environments=[
        {"id": "demo-a", "title": "环境A", "owner_ids": [owner], "service_ids": ["worker", "api"]},
        {"id": "demo-b", "title": "环境B", "owner_ids": [owner], "service_ids": ["worker"]},
        {"id": "foreign", "title": "不可见", "owner_ids": [other], "service_ids": ["worker"]},
    ])
    app = create_app(config, session_factory)
    with TestClient(app, headers={"Authorization": "Bearer " + token}) as client:
        response = client.post("/api/v2/conversations", json={"title": "条件确认"})
        assert response.status_code == 201
        yield {
            "client": client, "conversation_id": response.json()["id"],
            "store": app.state.support_events, "owner": owner, "other": other, "config": config,
        }


_OMITTED = object()
_WINDOW = {"since": "2026-11-22T00:00:00Z", "until": "2026-11-22T01:00:00Z"}
_INITIAL = {"environment_id": "demo-a", "service_id": "worker", "component_version": "5.5.3", "time_range": _WINDOW}


def _send(api, key, patch=_OMITTED, revision=0, *, content="检查任务"):
    payload = {"content": content, "client_message_id": key}
    if patch is not _OMITTED:
        payload.update(context_patch=patch, expected_context_revision=revision)
    return api["client"].post(f'/api/v2/conversations/{api["conversation_id"]}/messages', json=payload)


def _snapshot(api):
    response = api["client"].get(f'/api/v2/conversations/{api["conversation_id"]}/snapshot')
    assert response.status_code == 200, response.text
    return response.json()


def _end(api, response):
    assert response.status_code == 202, response.text
    claim = SupportRunRuntime(api["store"].sessions).claim(api["owner"], response.json()["run_id"])
    api["store"].append_event(api["owner"], claim.run_id, "run.completed", {}, expected_attempt=claim.attempt, lease_token=claim.lease_token)


def test_context_api_saves_updates_clears_and_preserves_omitted_fields(context_api):
    """TC-S4-07: real API/PG, including refresh and accepted-run snapshots."""
    first = _send(context_api, "context-1", _INITIAL)
    assert first.status_code == 202, first.text
    state = _snapshot(context_api)
    assert state["conversation"].get("confirmed_context") == _INITIAL
    assert state["conversation"].get("context_revision") == 1
    assert state["runs"][0].get("context_snapshot") == _INITIAL
    _end(context_api, first)
    second = _send(context_api, "context-2", {"component_version": "5.5.4", "time_range": None}, 1)
    _end(context_api, second)
    expected = {"environment_id": "demo-a", "service_id": "worker", "component_version": "5.5.4"}
    assert _snapshot(context_api)["conversation"]["confirmed_context"] == expected
    third = _send(context_api, "context-3")
    _end(context_api, third)
    assert _snapshot(context_api)["conversation"]["confirmed_context"] == expected
    assert _snapshot(context_api)["conversation"]["context_revision"] == 2
    cleared = _send(context_api, "context-4", {"environment_id": None}, 2)
    assert cleared.status_code == 202
    state = _snapshot(context_api)
    assert state["conversation"]["confirmed_context"] == {}
    assert state["conversation"]["context_revision"] == 3
    assert state["runs"][0]["context_snapshot"] == _INITIAL


@pytest.mark.parametrize(("patch", "expected", "revision"), [
    ({"environment_id": "demo-a"}, _INITIAL, 1),
    ({}, _INITIAL, 1),
    ({"environment_id": "demo-b"}, {"environment_id": "demo-b"}, 2),
    ({"environment_id": "demo-b", "service_id": "worker", "component_version": "6.0"}, {"environment_id": "demo-b", "service_id": "worker", "component_version": "6.0"}, 2),
    ({"service_id": "api"}, {"environment_id": "demo-a", "service_id": "api", "time_range": _WINDOW}, 2),
    ({"service_id": None}, {"environment_id": "demo-a", "time_range": _WINDOW}, 2),
    ({"environment_id": None}, {}, 2),
])
def test_context_scope_change_clears_only_dependent_conditions(context_api, patch, expected, revision):
    """TC-S4-08: omitted fields persist unless their environment/service scope changed."""
    _end(context_api, _send(context_api, "scope-first", _INITIAL))
    changed = _send(context_api, "scope-second", patch, 1)
    assert changed.status_code == 202, changed.text
    state = _snapshot(context_api)
    assert state["conversation"].get("confirmed_context") == expected
    assert state["conversation"].get("context_revision") == revision


def test_context_idempotency_checks_payload_and_preserves_original_snapshot(context_api):
    """TC-S4-07/10: a replay wins before current revision, but a changed body conflicts."""
    first = _send(context_api, "replay-first", _INITIAL)
    assert first.status_code == 202
    assert _send(context_api, "replay-first", _INITIAL).json() == first.json()
    assert _send(context_api, "replay-first", _INITIAL, content="不同正文").status_code == 409
    assert _send(context_api, "replay-first", {"environment_id": "demo-b"}).status_code == 409
    _end(context_api, first)
    _end(context_api, _send(context_api, "replay-second", {"environment_id": "demo-b"}, 1))
    replayed = _send(context_api, "replay-first", _INITIAL)
    assert replayed.status_code == 202
    assert replayed.json() == first.json()
    assert _snapshot(context_api)["conversation"]["confirmed_context"] == {"environment_id": "demo-b"}
    before = _snapshot(context_api)
    assert _send(context_api, "stale-revision", {"time_range": None}, 0).status_code == 409
    assert _snapshot(context_api) == before


@pytest.mark.parametrize(("patch", "status"), [
    ({"environment_id": "foreign"}, 404),
    ({"environment_id": "missing"}, 404),
    ({"environment_id": "demo-a", "service_id": "not-registered"}, 422),
    ({"environment_id": None, "service_id": "worker"}, 422),
    ({"component_version": "5.5.3"}, 422),
])
def test_context_rejects_unauthorized_or_inconsistent_scope_without_writes(context_api, patch, status):
    """TC-S4-08/10: bad targets cannot create a message/run or mutate conditions."""
    before = _snapshot(context_api)
    response = _send(context_api, "context-forbidden", patch)
    assert response.status_code == status, response.text
    assert _snapshot(context_api) == before


def test_context_environment_list_is_filtered_to_the_authenticated_owner(context_api):
    """TC-S4-08/R14: other users' registry metadata is not public."""
    response = context_api["client"].get("/api/v2/environments")
    assert response.status_code == 200, response.text
    assert {row["id"] for row in response.json()} == {"demo-a", "demo-b"}
    assert "owner_ids" not in response.text


def test_context_active_run_and_outbox_failure_leave_conditions_unchanged(context_api):
    """TC-S4-10: a conflicting/rolled-back message may not half-update context."""
    from sqlalchemy import event

    from techresearch.storage import SupportRunOutbox

    first = _send(context_api, "atomic-first", _INITIAL)
    assert first.status_code == 202
    before = _snapshot(context_api)
    assert _send(context_api, "atomic-active", {"environment_id": "demo-b"}, 1).status_code == 409
    assert _snapshot(context_api) == before
    _end(context_api, first)
    before = _snapshot(context_api)

    def reject_outbox(mapper, connection, target):
        raise RuntimeError("injected outbox insert failure")

    event.listen(SupportRunOutbox, "before_insert", reject_outbox)
    try:
        with pytest.raises(RuntimeError, match="injected outbox"):
            _send(context_api, "atomic-failed", {"environment_id": "demo-b"}, 1)
    finally:
        event.remove(SupportRunOutbox, "before_insert", reject_outbox)
    assert _snapshot(context_api) == before


def test_context_two_concurrent_submissions_accept_exactly_one_patch(context_api):
    """TC-S4-10: exercise real PostgreSQL row locks with two competing revisions."""
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    start = Barrier(2)

    def submit(environment):
        start.wait(timeout=10)
        return _send(context_api, "parallel-" + environment, {"environment_id": environment})

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(submit, ("demo-a", "demo-b")))
    assert sorted(result.status_code for result in results) == [202, 409]
    state = _snapshot(context_api)
    assert len(state["messages"]) == len(state["runs"]) == 1
    assert state["conversation"].get("context_revision") == 1
    winner = "demo-a" if results[0].status_code == 202 else "demo-b"
    assert state["conversation"].get("confirmed_context") == {"environment_id": winner}


def test_context_configuration_rejects_duplicate_environment_ids():
    """TC-S4-08: a duplicate registry ID must not silently overwrite another grant."""
    from pydantic import ValidationError

    from techresearch.config import Settings

    registration = {"id": "duplicate", "title": "重复", "owner_ids": ["owner"], "service_ids": ["worker"]}
    with pytest.raises(ValidationError):
        Settings(support_environments=[registration, registration])


def test_context_worker_uses_accepted_snapshot_instead_of_later_conversation_state(context_api, session_factory, monkeypatch, support_worker_sizing_counter):
    """TC-S4-10/B01-B5: the actual worker/provider prompt must use the saved run scope."""
    import json

    from techresearch import worker
    from techresearch.storage import SupportConversation

    first = _send(context_api, "worker-context", _INITIAL)
    assert first.status_code == 202
    # Simulate a conversation edited after this run's original acceptance, as can
    # occur when recovering an older execution. The run's input stays immutable.
    with session_factory.begin() as session:
        conversation = session.get(SupportConversation, context_api["conversation_id"])
        conversation.confirmed_context = {"environment_id": "demo-b"}
        conversation.context_revision = 99
    prompts = []

    @scripted_stream
    class RecordingProvider:
        async def generate(self, system, prompt, schema):
            prompts.append(json.loads(prompt))
            return schema.model_validate({"kind": "finish", "answer": "依据已确认条件查询。"})

    # This scoped-context fixture streams its scripted plain-text action.
    config = context_api["config"].model_copy(update={"support_grounded_answers": False})
    monkeypatch.setattr(worker, "settings", lambda: config)
    monkeypatch.setattr(worker, "make_sessions", lambda _: session_factory)
    monkeypatch.setattr(worker, "Bailian", lambda _: RecordingProvider())
    result = worker.support_run.run(first.json()["run_id"])
    assert result["status"] == "completed"
    assert prompts[0].get("confirmed_context") == _INITIAL
    assert prompts[0].get("context_revision") == 1


def test_context_worker_rechecks_revoked_authorization_before_model_call(context_api, session_factory, monkeypatch):
    """TC-S4-10: saved scope is never a grant when operator permissions changed."""
    from techresearch import worker
    from techresearch.support.context import ContextError

    first = _send(context_api, "worker-revoked", _INITIAL)
    assert first.status_code == 202
    config = context_api["config"].model_copy(update={"support_environments": []})
    calls = []

    @scripted_stream
    class RecordingProvider:
        async def generate(self, system, prompt, schema):
            calls.append(prompt)
            return schema.model_validate({"kind": "finish", "answer": "不应调用"})

    monkeypatch.setattr(worker, "settings", lambda: config)
    monkeypatch.setattr(worker, "make_sessions", lambda _: session_factory)
    monkeypatch.setattr(worker, "Bailian", lambda _: RecordingProvider())
    with pytest.raises(ContextError, match="环境不存在"):
        worker.support_run.run(first.json()["run_id"])
    assert calls == []
    assert _snapshot(context_api)["runs"][0]["status"] == "failed"


def test_context_foreign_conversation_is_not_disclosed(context_api):
    """TC-S4-10/R14: even a reused client key cannot target someone else's chat."""
    foreign = context_api["store"].create_conversation(context_api["other"], "别人的会话")
    response = context_api["client"].post(
        f'/api/v2/conversations/{foreign["id"]}/messages',
        json={"content": "越权", "client_message_id": "foreign-context"},
    )
    assert response.status_code == 404
