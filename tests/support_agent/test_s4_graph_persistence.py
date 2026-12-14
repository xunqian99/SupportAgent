"""B02-B/C: real research_test PG, operation replay and fenced checkpoints."""

from uuid import uuid4

import pytest
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from langgraph.checkpoint.base import empty_checkpoint
from langgraph.checkpoint.postgres import PostgresSaver
from sqlalchemy import event, inspect, text

from techresearch.storage import SupportRun, SupportRunEvent
from techresearch.support.checkpoints import (
    CheckpointCompatibilityError,
    SupportGraphJournal,
    SupportGraphPersistence,
    SupportGraphSaver,
)
from techresearch.support.events import EventConflict, SupportEventStore
from techresearch.support.graph import build_support_graph
from techresearch.support.runtime import SupportClaim, SupportRunRuntime

from .recovery_fixture import expire_run
from .stream_fixture import scripted_stream
from .test_s4_graph import Tools, engine, state


@pytest.fixture
def graph_run(session_factory, users):
    owner, other = users
    store = SupportEventStore(session_factory)
    created = store.append_user_message(owner, "图恢复", "任务没有结果", uuid4().hex)
    runtime = SupportRunRuntime(session_factory)
    claim = runtime.claim(owner, created["run_id"])
    uri = session_factory.kw["bind"].url.render_as_string(hide_password=False).replace("postgresql+psycopg", "postgresql", 1)
    # Explicit infrastructure preparation in a test fixture, never a worker fallback.
    with PostgresSaver.from_conn_string(uri) as saver:
        saver.setup()
    return claim, other, store, runtime


def next_claim(sessions, runtime, claim):
    expire_run(sessions, claim.run_id)
    replacement = runtime.claim(claim.owner_id, claim.run_id)
    assert replacement.attempt == claim.attempt + 1
    return replacement


def checkpoint():
    saved = empty_checkpoint()
    saved["channel_values"] = {"question": "保存的问题"}
    saved["channel_versions"] = {"question": 1}
    return saved


def test_graph_migration_preserves_old_run_and_adds_recovery_schema(session_factory):
    """Upgrade the actual c4 schema/data in a rolled-back temporary PG schema."""
    scripts = ScriptDirectory.from_config(Config("alembic.ini"))
    previous = "c4d5e6f7a8b9"
    schema = "graph_migration_" + uuid4().hex
    with session_factory.kw["bind"].connect() as connection:
        transaction = connection.begin()
        try:
            connection.exec_driver_sql(f'CREATE SCHEMA "{schema}"')
            connection.exec_driver_sql(f'SET LOCAL search_path TO "{schema}", public')
            with Operations.context(MigrationContext.configure(connection)):
                for revision in reversed(list(scripts.walk_revisions(base="base", head=previous))):
                    revision.module.upgrade()
            connection.execute(text("""
                INSERT INTO users(id,username,password_hash) VALUES ('graph-old-owner','graph-old-owner','fixture');
                INSERT INTO support_conversations(id,owner_id,title,created_at) VALUES ('graph-old-chat','graph-old-owner','旧图会话',now());
                INSERT INTO support_runs(id,conversation_id,status,attempt,next_seq,tool_calls,created_at,updated_at)
                VALUES ('graph-old-run','graph-old-chat','completed',1,0,0,now(),now());
            """))
            before = dict(connection.execute(text("SELECT * FROM support_runs WHERE id='graph-old-run'")).mappings().one())
            with Operations.context(MigrationContext.configure(connection)):
                for revision in reversed(list(scripts.iterate_revisions(scripts.get_current_head(), previous))):
                    revision.module.upgrade()
            columns = {item["name"] for item in inspect(connection).get_columns("support_runs", schema=schema)}
            assert {"graph_thread_id", "graph_checkpoint_id", "graph_version"} <= columns
            assert "support_graph_operations" in inspect(connection).get_table_names(schema=schema)
            after = dict(connection.execute(text("SELECT * FROM support_runs WHERE id='graph-old-run'")).mappings().one())
            assert all(after[key] == value for key, value in before.items())
            assert all(after[key] is None for key in ("graph_thread_id", "graph_checkpoint_id", "graph_version"))
        finally:
            transaction.rollback()


def test_journal_replays_original_result_without_duplicate_events(session_factory, graph_run):
    claim, _, store, _ = graph_run
    journal = SupportGraphJournal(session_factory, claim)
    original = {"observation_id": "immutable-sample", "status": "ok"}
    request = {"action": "worker", "step": 1}
    events = [("observation.recorded", original), ("tool.completed", {"status": "ok"})]
    first = journal.commit("observation:1", request, original, events)
    assert journal.load("observation:1", request) == original
    second = journal.commit("observation:1", request, {"status": "different"}, events)
    assert second == first == original
    tail = store.events_after(claim.owner_id, claim.run_id)
    assert [item["type"] for item in tail].count("observation.recorded") == 1
    assert [item["type"] for item in tail].count("tool.completed") == 1


def test_journal_does_not_reuse_a_key_with_different_request(session_factory, graph_run):
    claim, _, _, _ = graph_run
    journal = SupportGraphJournal(session_factory, claim)
    journal.commit("decide:1", {"request": "A"}, {"answer": "A"}, [])
    with pytest.raises(EventConflict, match="指纹"):
        journal.load("decide:1", {"request": "B"})
    with pytest.raises(EventConflict, match="指纹"):
        journal.commit("decide:1", {"request": "B"}, {"answer": "B"}, [])


def test_observation_and_public_events_roll_back_together(session_factory, graph_run):
    claim, _, store, _ = graph_run
    journal = SupportGraphJournal(session_factory, claim)

    def reject_second(mapper, connection, target):
        if target.type == "tool.completed":
            raise RuntimeError("injected second event failure")

    event.listen(SupportRunEvent, "before_insert", reject_second)
    try:
        with pytest.raises(RuntimeError, match="second event"):
            journal.commit("observation:1", {"step": 1}, {"sample": "saved"}, [
                ("observation.recorded", {"sample": "saved"}), ("tool.completed", {}),
            ])
    finally:
        event.remove(SupportRunEvent, "before_insert", reject_second)
    assert journal.load("observation:1", {"step": 1}) is None
    assert not any(item["type"] == "observation.recorded" for item in store.events_after(claim.owner_id, claim.run_id))


@pytest.mark.parametrize("invalid", ["foreign", "stale", "cancelled"])
def test_journal_rejects_invalid_claim_on_reads_and_writes(session_factory, graph_run, invalid):
    claim, other, store, runtime = graph_run
    if invalid == "foreign":
        claim = SupportClaim(other, claim.run_id, claim.attempt)
    elif invalid == "stale":
        next_claim(session_factory, runtime, claim)
    else:
        store.cancel(claim.owner_id, claim.run_id)
    journal = SupportGraphJournal(session_factory, claim)
    with pytest.raises(EventConflict):
        journal.load("observation:1", {})
    with pytest.raises(EventConflict):
        journal.commit("observation:1", {}, {}, [("observation.recorded", {})])


@pytest.mark.asyncio
async def test_checkpoint_and_accepted_pointer_survive_new_connection(session_factory, graph_run):
    claim, _, _, _ = graph_run
    saved = checkpoint()
    with SupportGraphSaver(session_factory, claim) as saver:
        cfg = await saver.prepare()
        await saver.aput(cfg, saved, {"source": "input", "step": 0}, saved["channel_versions"])
    with SupportGraphSaver(session_factory, claim) as reopened:
        cfg = await reopened.prepare()
        recovered = await reopened.aget_tuple(cfg)
        assert recovered.checkpoint["channel_values"]["question"] == "保存的问题"
    with session_factory() as session:
        row = session.get(SupportRun, claim.run_id)
        assert getattr(row, "graph_checkpoint_id", None) == saved["id"]
        assert str(claim.attempt) == getattr(row, "graph_thread_id", "").rsplit(":", 1)[-1]


@pytest.mark.asyncio
@pytest.mark.parametrize("write_kind", ["checkpoint", "pending_writes"])
async def test_old_attempt_cannot_write_checkpoint_or_pending_writes(session_factory, graph_run, write_kind):
    claim, _, _, runtime = graph_run
    saved = checkpoint()
    with SupportGraphSaver(session_factory, claim) as saver:
        cfg = await saver.prepare()
        stored = await saver.aput(cfg, saved, {"source": "input", "step": 0}, saved["channel_versions"])
        next_claim(session_factory, runtime, claim)
        with pytest.raises(EventConflict, match="attempt"):
            if write_kind == "checkpoint":
                await saver.aput(stored, checkpoint(), {"source": "loop", "step": 1}, {})
            else:
                await saver.aput_writes(stored, [("question", "迟到改写")], "late-task")


@pytest.mark.asyncio
async def test_checkpoint_rejects_cancel_and_foreign_thread(session_factory, graph_run):
    claim, _, store, _ = graph_run
    with SupportGraphSaver(session_factory, claim) as saver:
        await saver.prepare()
        with pytest.raises(EventConflict, match="thread"):
            await saver.aget_tuple({"configurable": {"thread_id": "another-user-run", "checkpoint_ns": ""}})
        store.cancel(claim.owner_id, claim.run_id)
        with pytest.raises(EventConflict):
            await saver.aput(saver.config, checkpoint(), {"source": "input", "step": 0}, {})


@pytest.mark.asyncio
async def test_new_attempt_restores_saved_graph_with_no_repeated_tool(session_factory, graph_run, support_sizing_counter):
    claim, _, _, runtime = graph_run
    tools = Tools()
    first = engine(support_sizing_counter, [
        {"kind": "call_tool", "tool_name": "get_worker_status", "arguments": {}},
        {"kind": "finish", "answer": "不应提前完成。"},
    ], tools=tools)
    with SupportGraphSaver(session_factory, claim) as saver:
        cfg = await saver.prepare()
        graph = build_support_graph(first, checkpointer=saver, journal=SupportGraphJournal(session_factory, claim))
        await graph.ainvoke(state(), cfg, interrupt_after=["persist_observation"], durability="sync")
        original = (await graph.aget_state(cfg)).values["observations"][0]
    replacement = next_claim(session_factory, runtime, claim)
    second = engine(support_sizing_counter, [{"kind": "finish", "answer": "已恢复。"}], tools=tools)
    with SupportGraphSaver(session_factory, replacement) as saver:
        cfg = await saver.prepare()
        graph = build_support_graph(second, checkpointer=saver, journal=SupportGraphJournal(session_factory, replacement))
        saved = await graph.aget_state(cfg)
        assert saved.next == ("decide",)
        assert saved.values["observations"][0] == original
        result = await graph.ainvoke(None, cfg, durability="sync")
    assert result["result"]["status"] == "completed"
    assert result["result"]["tool_calls"] == 1
    assert result["result"]["steps"] == 2
    assert len(tools.calls) == 1


@pytest.mark.asyncio
async def test_observation_commit_before_node_checkpoint_is_replayed_once(session_factory, graph_run, support_sizing_counter):
    """Crash exactly after operation/events commit, before returning node state."""
    claim, _, store, runtime = graph_run
    tools, journal = Tools(), SupportGraphJournal(session_factory, claim)
    commit = journal.commit

    class ProcessStopped(BaseException):
        pass

    def crash_after_commit(key, request, result, events):
        saved = commit(key, request, result, events)
        if key == "observation:1":
            raise ProcessStopped("after observation commit, before node checkpoint")
        return saved

    journal.commit = crash_after_commit
    first = engine(support_sizing_counter, [
        {"kind": "call_tool", "tool_name": "get_worker_status", "arguments": {}},
        {"kind": "finish", "answer": "不应走到这里。"},
    ], tools=tools)
    with SupportGraphSaver(session_factory, claim) as saver:
        cfg = await saver.prepare()
        graph = build_support_graph(first, checkpointer=saver, journal=journal)
        with pytest.raises(ProcessStopped):
            await graph.ainvoke(state(), cfg, durability="sync")
    original = [item for item in store.events_after(claim.owner_id, claim.run_id) if item["type"] == "observation.recorded"]
    assert len(original) == 1
    replacement = next_claim(session_factory, runtime, claim)
    second = engine(support_sizing_counter, [{"kind": "finish", "answer": "恢复后结果。"}], tools=tools)
    with SupportGraphSaver(session_factory, replacement) as saver:
        cfg = await saver.prepare()
        graph = build_support_graph(second, checkpointer=saver, journal=SupportGraphJournal(session_factory, replacement))
        result = await graph.ainvoke(None, cfg, durability="sync")
    observations = [item for item in store.events_after(claim.owner_id, claim.run_id) if item["type"] == "observation.recorded"]
    assert observations == original
    assert len(tools.calls) == 1
    assert result["result"]["observations"][0]["observation_id"] == original[0]["payload"]["observation_id"]


@pytest.mark.asyncio
async def test_checkpoint_pointer_rollback_does_not_publish_unaccepted_state(session_factory, graph_run):
    claim, _, _, _ = graph_run
    saved = checkpoint()
    with SupportGraphSaver(session_factory, claim) as saver:
        cfg = await saver.prepare()

        # The saver exposes its own psycopg connection. Inject at the public
        # saver delegate instead of intercepting unrelated SQLAlchemy sessions.
        original_put = saver.delegate.put

        def failed_put(*args, **kwargs):
            original_put(*args, **kwargs)
            raise RuntimeError("injected checkpoint transaction failure")

        saver.delegate.put = failed_put
        with pytest.raises(RuntimeError, match="transaction failure"):
            await saver.aput(cfg, saved, {"source": "input", "step": 0}, saved["channel_versions"])
        saver.delegate.put = original_put
        assert await saver.aget_tuple(cfg) is None
    with session_factory() as session:
        assert getattr(session.get(SupportRun, claim.run_id), "graph_checkpoint_id", None) is None


@pytest.mark.asyncio
async def test_formal_worker_publishes_accepted_postgres_checkpoint(session_factory, users, monkeypatch, support_worker_sizing_counter):
    """Exercise the product worker constructor with only the provider replaced."""
    import asyncio

    from techresearch import worker

    owner, _ = users
    store = SupportEventStore(session_factory)
    created = store.append_user_message(owner, "正式图路径", "worker 怎么配置", uuid4().hex)
    uri = session_factory.kw["bind"].url.render_as_string(hide_password=False).replace("postgresql+psycopg", "postgresql", 1)
    with PostgresSaver.from_conn_string(uri) as saver:
        saver.setup()

    @scripted_stream
    class Model:
        async def generate(self, system, prompt, schema):
            return schema.model_validate({"kind": "finish", "answer": "[图验收夹具] 请核对配置。"})

    monkeypatch.setattr(worker, "make_sessions", lambda _: session_factory)
    monkeypatch.setattr(worker, "Bailian", lambda _: Model())
    # The checkpoint acceptance fixture supplies only plain text.
    config = worker.settings().model_copy(update={"support_grounded_answers": False})
    monkeypatch.setattr(worker, "settings", lambda: config)
    outcome = await asyncio.to_thread(worker.support_run.run, created["run_id"])
    assert outcome["status"] == "completed"
    with session_factory() as session:
        run = session.get(SupportRun, created["run_id"])
        assert run.graph_checkpoint_id is not None
        assert run.graph_version == "support-graph-v15"
        assert run.graph_thread_id == f"support:{owner}:{run.id}:1"


@pytest.mark.asyncio
async def test_resume_rejects_changed_inputs_without_calling_model(session_factory, graph_run, support_sizing_counter):
    claim, _, _, _ = graph_run
    first = engine(support_sizing_counter, [{"kind": "finish", "answer": "原回答。"}])
    first.owner_id = claim.owner_id
    first.persistence = SupportGraphPersistence(session_factory, claim)
    await first.run("原问题", confirmed_context={"environment_id": "demo-a"}, context_revision=1)
    second = engine(support_sizing_counter, [{"kind": "finish", "answer": "错误地重算。"}])
    second.owner_id = claim.owner_id
    second.persistence = SupportGraphPersistence(session_factory, claim)
    with pytest.raises(CheckpointCompatibilityError, match="输入"):
        await second.run("后来问题", confirmed_context={"environment_id": "demo-b"}, context_revision=2)
    assert second.provider.prompts == []


@pytest.mark.asyncio
async def test_missing_accepted_checkpoint_fails_instead_of_restarting(session_factory, graph_run, support_sizing_counter):
    claim, _, _, _ = graph_run
    with SupportGraphSaver(session_factory, claim) as saver:
        cfg = await saver.prepare()
        saved = checkpoint()
        await saver.aput(cfg, saved, {"source": "input", "step": 0}, saved["channel_versions"])
    with session_factory.begin() as session:
        session.get(SupportRun, claim.run_id).graph_checkpoint_id = str(uuid4())
    second = engine(support_sizing_counter, [{"kind": "finish", "answer": "不能静默从头来。"}])
    second.owner_id = claim.owner_id
    second.persistence = SupportGraphPersistence(session_factory, claim)
    with pytest.raises(CheckpointCompatibilityError, match="不存在"):
        await second.run("原问题")
    assert second.provider.prompts == []


@pytest.mark.asyncio
@pytest.mark.parametrize("saved_version", ["incompatible-future-version", "support-graph-v4", "support-graph-v5", "support-graph-v6", "support-graph-v7", "support-graph-v14"])
async def test_incompatible_graph_version_does_not_reset_state(session_factory, graph_run, saved_version):
    claim, _, _, _ = graph_run
    with session_factory.begin() as session:
        session.get(SupportRun, claim.run_id).graph_version = saved_version
    with SupportGraphSaver(session_factory, claim) as saver:
        with pytest.raises(CheckpointCompatibilityError, match="版本"):
            await saver.prepare()
    with session_factory() as session:
        run = session.get(SupportRun, claim.run_id)
        assert run.graph_version == saved_version and run.status == "running"
        assert run.graph_checkpoint_id is None, "rejecting an old graph must not reset or invent a checkpoint"


@pytest.mark.asyncio
async def test_checkpoint_foreign_owner_cannot_read_or_write(session_factory, graph_run):
    claim, other, _, _ = graph_run
    foreign = SupportClaim(other, claim.run_id, claim.attempt)
    with SupportGraphSaver(session_factory, foreign) as saver:
        with pytest.raises(EventConflict, match="不存在"):
            await saver.prepare()
        with pytest.raises(EventConflict, match="不存在"):
            await saver.aget_tuple(saver.config)
        with pytest.raises(EventConflict, match="不存在"):
            await saver.aput(saver.config, checkpoint(), {}, {})


def test_concurrent_operation_replay_commits_one_result_and_event(session_factory, graph_run):
    from concurrent.futures import ThreadPoolExecutor

    claim, _, store, _ = graph_run
    def one(number):
        return SupportGraphJournal(session_factory, claim).commit("observation:1", {"step": 1}, {"winner": number}, [("observation.recorded", {"winner": number})])

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(one, [1, 2]))
    assert outcomes[0] == outcomes[1]
    observations = [item for item in store.events_after(claim.owner_id, claim.run_id) if item["type"] == "observation.recorded"]
    assert len(observations) == 1
    assert observations[0]["payload"] == outcomes[0]


def test_process_exit_after_committed_observation_resumes_in_formal_worker(session_factory, graph_run, monkeypatch, tmp_path, support_worker_sizing_counter):
    """A real child exits without finally; product worker claims attempt 2."""
    import json
    import os
    import subprocess
    import sys

    from techresearch import worker

    claim, _, store, _ = graph_run
    calls_path = tmp_path / "external-calls.jsonl"
    child_env = dict(os.environ)
    child_env["RESEARCH_TEST_DATABASE_URL"] = session_factory.kw["bind"].url.render_as_string(hide_password=False)
    child_env["SUPPORT_TEST_LEASE_TOKEN"] = claim.lease_token
    child = subprocess.run(
        [sys.executable, "-X", "utf8", "tests/live/support_graph_crash_worker.py",
         "--run-id", claim.run_id, "--attempt", str(claim.attempt), "--call-log", str(calls_path)],
        env=child_env, capture_output=True, text=True, timeout=30,
    )
    assert child.returncode == 79, f"fixture did not reach its intended exit: {child.returncode}: {child.stderr[-1000:]}"
    assert len(calls_path.read_text(encoding="utf-8").splitlines()) == 1
    original = [item for item in store.events_after(claim.owner_id, claim.run_id) if item["type"] == "observation.recorded"]
    assert len(original) == 1
    with session_factory() as session:
        run = session.get(SupportRun, claim.run_id)
        assert run.status == "running" and run.attempt == 1 and run.graph_checkpoint_id
    expire_run(session_factory, claim.run_id)

    prompts = []
    @scripted_stream
    class Model:
        async def generate(self, system, prompt, schema):
            prompts.append(json.loads(prompt))
            return schema.model_validate({"kind": "finish", "answer": "[进程崩溃验收夹具] 复用已提交观察。"})

    monkeypatch.setattr(worker, "make_sessions", lambda _: session_factory)
    monkeypatch.setattr(worker, "Bailian", lambda _: Model())
    result = worker.support_run.run(claim.run_id)
    assert result["status"] == "completed" and result["attempt"] == 2
    observations = [item for item in store.events_after(claim.owner_id, claim.run_id) if item["type"] == "observation.recorded"]
    assert observations == original
    assert len(calls_path.read_text(encoding="utf-8").splitlines()) == 1
    assert prompts[0]["observations"][0]["observation_id"] == original[0]["payload"]["observation_id"]
    with session_factory() as session:
        run = session.get(SupportRun, claim.run_id)
        assert run.graph_thread_id.endswith(":2")
        completed = store.snapshot(claim.owner_id, run.conversation_id)
    assert completed["messages"][-1]["content"].startswith("[进程崩溃验收夹具]")
    print(json.dumps({
        "scope": "research_test real child-process exit, scripted provider/tool/counter",
        "child_exit_code": child.returncode, "resumed_attempt": result["attempt"],
        "external_call_count": len(calls_path.read_text(encoding="utf-8").splitlines()),
        "observation_count": len(observations),
        "observation_id": original[0]["payload"]["observation_id"],
        "run_id": claim.run_id, "status": result["status"],
        "messages": len(completed["messages"]), "real_model": False, "real_mcp": False,
        "broker_delivery": False,
    }, ensure_ascii=False))
