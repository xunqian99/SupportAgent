"""D3 safety/cancellation/crash boundaries, with explicit test suppliers only."""

import asyncio
import os
import subprocess
import sys

import pytest
from sqlalchemy import event
from sqlalchemy.exc import OperationalError

from techresearch.providers import ProviderError
from techresearch.storage import (
    SupportCallReservation,
    SupportGraphOperation,
    SupportRun,
    SupportRunEvent,
)
from techresearch.support.agent import AgentAction, SupportReActEngine
from techresearch.support.calls import SupportCallBudget
from techresearch.support.checkpoints import SupportGraphPersistence
from techresearch.support.errors import CallStorageUnavailable
from techresearch.support.events import EventConflict

from .recovery_fixture import expire_run
from .test_s4_worker_integration import binding as binding
from .test_s5_dispatch_budget import ledger, prepared


@pytest.mark.parametrize("kind", ["io", "sql"])
async def test_scope_storage_failure_is_safe_before_any_connection(binding, monkeypatch, kind):
    def fail(_arguments):
        if kind == "sql":
            raise OperationalError("SELECT private_scope", {}, OSError("private DSN password"))
        raise OSError("private DSN password")

    monkeypatch.setattr(binding["tools"], "_before_attempt", fail)
    with pytest.raises(CallStorageUnavailable) as caught:
        await binding["tools"].call_bounded("get_worker_status", {"environment_id": "demo"}, max_attempts=2)
    assert "private" not in str(caught.value) and "SELECT" not in str(caught.value)
    assert not binding["opened"] and not binding["calls"]
    assert ledger(binding["runtime"].sessions, binding["claim"].run_id)[1] == []


@pytest.mark.parametrize("cancel_source", ["external", "user"])
async def test_inflight_model_cancellation_keeps_uncertain_reservation_and_closes_work(session_factory, users, support_sizing_counter, cancel_source):
    runtime, store, claim, _, _, factory = prepared(session_factory, users, support_sizing_counter)
    runtime.poll_seconds = .02
    engine = factory(claim)
    entered, release, closed = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def wait(*_args):
        entered.set()
        try:
            await release.wait()
            return AgentAction(kind="finish", answer="不得发布的迟到结果")
        finally:
            closed.set()

    engine.provider.generate = wait
    task = asyncio.create_task(runtime.execute(claim, engine, "检查任务"))
    try:
        await asyncio.wait_for(entered.wait(), 3)
        if cancel_source == "external":
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(task, 3)
        else:
            store.cancel(claim.owner_id, claim.run_id)
            with pytest.raises(EventConflict):
                await asyncio.wait_for(task, 3)
        assert closed.is_set() and not release.is_set()
        run, rows = ledger(session_factory, claim.run_id)
        assert len(rows) == 1 and rows[0]["status"] == "reserved" and rows[0]["finished_at"] is None
        assert run.decision_calls == 1 and run.status == ("running" if cancel_source == "external" else "cancelled")
        kinds = [row["type"] for row in store.events_after(claim.owner_id, claim.run_id)]
        assert "run.completed" not in kinds and "run.failed" not in kinds
        assert not any(claim.run_id in item.get_name() and item.get_name().startswith("support-")
                       for item in asyncio.all_tasks() if not item.done() and item is not asyncio.current_task())
    finally:
        release.set()
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_provider_failure_finishes_its_reservation_without_faking_success(session_factory, users, support_sizing_counter):
    runtime, store, claim, _, _, factory = prepared(session_factory, users, support_sizing_counter)
    engine = factory(claim)

    async def fail(*_args):
        raise ProviderError("explicit supplier failure fixture")

    engine.provider.generate = fail
    with pytest.raises(ProviderError):
        await runtime.execute(claim, engine, "检查任务")
    run, rows = ledger(session_factory, claim.run_id)
    assert run.status == "failed" and run.decision_calls == 1
    assert len(rows) == 1 and rows[0]["status"] == "failed" and rows[0]["finished_at"] is not None
    kinds = [row["type"] for row in store.events_after(claim.owner_id, claim.run_id)]
    assert kinds.count("run.failed") == 1 and "run.completed" not in kinds


async def test_completion_write_failure_does_not_commit_the_logical_result(session_factory, users, support_sizing_counter):
    runtime, store, claim, _, trace, factory = prepared(session_factory, users, support_sizing_counter)

    def fail(_mapper, _connection, row):
        if row.run_id == claim.run_id:
            raise OSError("private completion storage fixture")

    event.listen(SupportCallReservation, "before_update", fail)
    try:
        with pytest.raises(CallStorageUnavailable):
            await runtime.execute(claim, factory(claim), "检查任务")
    finally:
        event.remove(SupportCallReservation, "before_update", fail)
    run, rows = ledger(session_factory, claim.run_id)
    assert trace == ["decide"] and run.status == "failed"
    assert len(rows) == 1 and rows[0]["status"] == "reserved" and rows[0]["finished_at"] is None
    with session_factory() as session:
        assert session.get(SupportGraphOperation, (claim.run_id, "decide:1")) is None
    terminal = store.events_after(claim.owner_id, claim.run_id)[-1]
    assert terminal["type"] == "run.failed" and terminal["payload"]["code"] == "call_storage_unavailable"
    assert "private" not in str(terminal)


async def test_quota_terminal_write_failure_rolls_back_without_a_second_failure_terminal(session_factory, users, support_sizing_counter):
    runtime, store, claim, _, trace, factory = prepared(session_factory, users, support_sizing_counter)
    with session_factory.begin() as session:
        session.get(SupportRun, claim.run_id).max_decisions = 1
    SupportCallBudget(runtime).reserve(claim, category="decide", operation_key="earlier:1", invocation_key="earlier:1", request_fingerprint="a" * 64)
    before, rows_before = ledger(session_factory, claim.run_id)
    events_before = store.events_after(claim.owner_id, claim.run_id)

    def fail(_mapper, _connection, row):
        if row.run_id == claim.run_id and row.type == "run.timed_out":
            raise OSError("private quota terminal fixture")

    event.listen(SupportRunEvent, "before_insert", fail)
    try:
        with pytest.raises(CallStorageUnavailable):
            await runtime.execute(claim, factory(claim), "检查任务")
    finally:
        event.remove(SupportRunEvent, "before_insert", fail)
    after, rows_after = ledger(session_factory, claim.run_id)
    assert not trace and rows_after == rows_before
    assert after.status == "running" and after.active_ms == before.active_ms and after.lease_token == before.lease_token
    assert not any(row["type"] in {"run.failed", "run.timed_out"} for row in store.events_after(claim.owner_id, claim.run_id))
    assert store.events_after(claim.owner_id, claim.run_id)[:len(events_before)] == events_before


async def test_real_process_exit_after_tool_execution_retries_with_new_identity_and_old_charge(session_factory, users, support_sizing_counter, tmp_path):
    runtime, store, claim, _, _, _ = prepared(session_factory, users, support_sizing_counter)
    url = session_factory.kw["bind"].url
    assert url.database == "research_test"
    log = tmp_path / "unknown-result-tool-calls.jsonl"
    script = """
import asyncio,importlib.util,os,sys
from pathlib import Path
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from techresearch.support.agent import SupportReActEngine
from techresearch.support.checkpoints import SupportGraphPersistence
from techresearch.support.runtime import SupportRunRuntime,SupportClaim
spec=importlib.util.spec_from_file_location('d3_crash_fixture','tests/live/support_graph_crash_worker.py')
fixture=importlib.util.module_from_spec(spec)
spec.loader.exec_module(fixture)
url=os.environ['RESEARCH_TEST_DATABASE_URL']
assert url.endswith('/research_test')
sessions=sessionmaker(create_engine(url),expire_on_commit=False)
runtime=SupportRunRuntime(sessions)
claim=SupportClaim(sys.argv[1],sys.argv[2],1,os.environ['SUPPORT_TEST_LEASE_TOKEN'])
class LostTool(fixture.Tool):
 async def call(self,name,arguments):
  await super().call(name,arguments)
  os._exit(76)
question,messages=runtime.load_question(claim.owner_id,claim.run_id,include_history=True)
engine=SupportReActEngine(fixture.Model(),fixture.Retrieval(),LostTool(Path(sys.argv[3])),owner_id=claim.owner_id,allowed_tools={'get_worker_status'},counter=fixture.Counter(),persistence=SupportGraphPersistence(sessions,claim))
asyncio.run(runtime.execute(claim,engine,question,messages=messages))
"""
    env = {**os.environ, "RESEARCH_TEST_DATABASE_URL": url.render_as_string(hide_password=False), "SUPPORT_TEST_LEASE_TOKEN": claim.lease_token}
    child = await asyncio.to_thread(subprocess.run,
        [sys.executable, "-X", "utf8", "-c", script, claim.owner_id, claim.run_id, str(log)],
        env=env, capture_output=True, text=True, timeout=20)
    assert child.returncode == 76, child.stderr[-1000:]
    first, first_rows = ledger(session_factory, claim.run_id)
    assert first.decision_calls == first.tool_calls == 1
    assert [(row["category"], row["status"]) for row in first_rows] == [("decide", "succeeded"), ("mcp", "reserved")]
    assert len(log.read_text(encoding="utf-8").splitlines()) == 1
    expire_run(session_factory, claim.run_id)  # Explicit synthetic expiry; actual process exit is above.
    replacement = runtime.claim(claim.owner_id, claim.run_id)

    class Provider:
        async def generate(self, _system, _prompt, schema):
            return schema.model_validate({"kind": "finish", "answer": "explicit crash-test completion"})

        async def stream_text(self, _system, _prompt):
            yield "[进程故障测试夹具] 重做未提交只读查询。"

    class Tool:
        async def call(self, _name, _arguments):
            with log.open("a", encoding="utf-8") as stream:
                stream.write('{"source":"replacement explicit test tool"}\n')
            return {"status": "ok", "observed_at": "2026-11-22T00:00:00Z"}

    engine = SupportReActEngine(Provider(), object(), Tool(), owner_id=claim.owner_id,
        allowed_tools={"get_worker_status"}, counter=support_sizing_counter,
        persistence=SupportGraphPersistence(session_factory, replacement))
    question, messages = runtime.load_question(claim.owner_id, claim.run_id, include_history=True)
    await runtime.execute(replacement, engine, question, messages=messages)
    run, rows = ledger(session_factory, claim.run_id)
    tool_rows = [row for row in rows if row["category"] == "mcp"]
    assert replacement.attempt == 2 and run.tool_calls == 2 and run.decision_calls == 2
    assert len(tool_rows) == 2 and len({row["invocation_key"] for row in tool_rows}) == 2
    assert [row["status"] for row in tool_rows] == ["reserved", "succeeded"]
    assert len(log.read_text(encoding="utf-8").splitlines()) == 2
    assert len([row for row in store.events_after(claim.owner_id, claim.run_id) if row["type"] == "observation.recorded"]) == 1
