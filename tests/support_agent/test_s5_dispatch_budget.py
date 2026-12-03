"""B05-D3: formal dispatch, actual TCP/SDK/MCP and persisted quotas.

Suppliers/probes/counters are explicit fixtures, not actual Bailian quality tests.
"""

from collections import Counter
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from sqlalchemy import select

from techresearch.providers import Bailian, ProviderError
from techresearch.storage import SupportCallReservation, SupportRun
from techresearch.support.agent import AgentAction, SupportReActEngine
from techresearch.support.calls import SupportCallBudget
from techresearch.support.checkpoints import SupportGraphJournal, SupportGraphPersistence
from techresearch.support.errors import RunBudgetExceeded
from techresearch.support.events import EventConflict, SupportEventStore
from techresearch.support.runtime import SupportRunRuntime

from .recovery_fixture import expire_run
from .test_s4_worker_integration import binding as binding
from .test_s4_worker_integration import configuration
from .test_s5_worker_stream_http import http_case as http_case
from .test_s5_worker_stream_http import real_mcp_process as real_mcp_process
from .test_s5_worker_stream_http import tcp_server


def ledger(sessions, run_id):
    with sessions() as session:
        run = session.get(SupportRun, run_id)
        rows = list(session.scalars(select(SupportCallReservation).where(
            SupportCallReservation.run_id == run_id,
        ).order_by(SupportCallReservation.reserved_at, SupportCallReservation.id)))
        return run, [{column.name: getattr(row, column.name) for column in row.__table__.columns} for row in rows]


def prepared(sessions, users, counter, *, checked=None, retrieve=False):
    store = SupportEventStore(sessions)
    created = store.append_user_message(users[0], uuid4().hex, "检查任务", uuid4().hex)
    runtime = SupportRunRuntime(sessions)
    claim = runtime.claim(users[0], created["run_id"])
    trace = []

    def entering(category):
        trace.append(category)
        if category == checked:
            run, rows = ledger(sessions, claim.run_id)
            assert any(row["category"] == category and row["status"] == "reserved" for row in rows), "dispatch must have a committed reserved row before supplier/tool entry"
            if category == "decide":
                assert run.decision_calls >= 1
            elif category == "retrieve":
                assert run.tool_calls >= 1

    class Provider:
        async def generate(self, system, prompt, schema):
            import json

            entering("decide")
            data = json.loads(prompt)
            return AgentAction(kind="retrieve", query="任务队列") if retrieve and not data["observations"] else AgentAction(kind="finish", answer="只用于测试的决策意图")

        async def stream_text(self, system, prompt):
            entering("compose")
            yield "明确标记的测试供应商正文"

    class Retrieval:
        async def search(self, *args, **kwargs):
            entering("retrieve")
            return []

    def engine(current_claim):
        return SupportReActEngine(Provider(), Retrieval(), object(), owner_id=users[0], counter=counter,
                                  persistence=SupportGraphPersistence(sessions, current_claim))

    return runtime, store, claim, created, trace, engine


@pytest.mark.parametrize("category", ["decide", "retrieve", "compose"])
async def test_d3_formal_graph_has_a_committed_permission_before_each_dispatch(session_factory, users, support_sizing_counter, category):
    runtime, _, claim, _, trace, engine = prepared(session_factory, users, support_sizing_counter, checked=category, retrieve=category == "retrieve")
    result = await runtime.execute(claim, engine(claim), "检查任务")
    run, rows = ledger(session_factory, claim.run_id)
    assert Counter(row["category"] for row in rows) == Counter(trace)
    assert all(row["status"] == "succeeded" for row in rows)
    assert run.decision_calls == trace.count("decide")
    assert run.tool_calls == result.tool_calls == trace.count("retrieve")


@pytest.mark.parametrize("payload_count", [0, 999])
def test_d3_final_payload_cannot_replace_persisted_tool_usage(session_factory, users, support_sizing_counter, payload_count):
    runtime, store, claim, _, _, _ = prepared(session_factory, users, support_sizing_counter)
    budget = SupportCallBudget(runtime)
    for index in range(3):
        budget.reserve(claim, category="mcp", operation_key="observation:1", invocation_key=f"prior:{index}", request_fingerprint="a" * 64)
    store.finish_run(claim.owner_id, claim.run_id, "completed", "明确的测试正文", {"tool_calls": payload_count}, expected_attempt=1, lease_token=claim.lease_token)
    run, _ = ledger(session_factory, claim.run_id)
    assert run.tool_calls == 3, "terminal publication must preserve persisted reservations"
    assert store.events_after(claim.owner_id, claim.run_id)[-1]["payload"]["tool_calls"] == 3


@pytest.mark.parametrize("category,quota", [("decide", 12), ("retrieve", 20), ("compose", 1)])
async def test_d3_exhausted_persisted_quota_stops_before_another_remote_dispatch(session_factory, users, support_sizing_counter, category, quota):
    runtime, store, claim, _, trace, engine = prepared(session_factory, users, support_sizing_counter, retrieve=category == "retrieve")
    budget = SupportCallBudget(runtime)
    for index in range(quota):
        budget.reserve(claim, category=category, operation_key="earlier:1", invocation_key=f"earlier:{index}", request_fingerprint="b" * 64)
    with pytest.raises(RunBudgetExceeded) as caught:
        await runtime.execute(claim, engine(claim), "检查任务")
    expected = "decision" if category == "decide" else "tool" if category == "retrieve" else "compose"
    assert caught.value.code == f"{expected}_budget_exceeded"
    assert category not in trace
    run, _ = ledger(session_factory, claim.run_id)
    assert run.status == "timed_out"
    assert store.events_after(claim.owner_id, claim.run_id)[-1]["type"] == "run.timed_out"


async def test_d3_sdk_cannot_retry_a_single_decision_behind_the_budget():
    calls = []
    app = FastAPI()

    @app.post("/v1/chat/completions")
    async def fail_once():
        calls.append("http")
        return JSONResponse({"error": {"message": "explicit transient test fixture", "type": "test_failure"}}, status_code=503)

    with tcp_server(app) as url:
        config = configuration(dashscope_api_key="test-d3-sdk-only", model_base_url=url + "/v1", langfuse_public_key="", langfuse_secret_key="")
        with pytest.raises(ProviderError):
            await Bailian(config).generate("测试", "只返回JSON", AgentAction)
    assert calls == ["http"], "one reservation cannot hide a second SDK HTTP request"


async def test_d3_cancel_after_reservation_prevents_provider_entry(session_factory, users, support_sizing_counter, monkeypatch):
    runtime, store, claim, _, trace, engine = prepared(session_factory, users, support_sizing_counter)
    original = SupportCallBudget.reserve

    def cancel_after_commit(self, caller, **kwargs):
        permit = original(self, caller, **kwargs)
        store.cancel(claim.owner_id, claim.run_id)
        return permit

    monkeypatch.setattr(SupportCallBudget, "reserve", cancel_after_commit)
    with pytest.raises(EventConflict):
        await runtime.execute(claim, engine(claim), "检查任务")
    assert not trace
    run, rows = ledger(session_factory, claim.run_id)
    assert run.status == "cancelled" and len(rows) == 1 and rows[0]["status"] == "reserved"


@pytest.mark.parametrize("key", ["decide:1", "observation:1", "compose.result:1"])
async def test_d3_committed_logical_result_is_reused_after_checkpoint_failure(session_factory, users, support_sizing_counter, monkeypatch, key):
    runtime, _, claim, _, trace, engine = prepared(session_factory, users, support_sizing_counter, retrieve=key == "observation:1")
    original = SupportGraphJournal.commit

    def committed_then_crash(self, current_key, *args):
        result = original(self, current_key, *args)
        if current_key == key:
            raise OSError("explicit checkpoint-window fixture")
        return result

    monkeypatch.setattr(SupportGraphJournal, "commit", committed_then_crash)
    with pytest.raises(OSError, match="checkpoint-window"):
        await engine(claim).run("检查任务")
    first_trace = list(trace)
    monkeypatch.setattr(SupportGraphJournal, "commit", original)
    expire_run(session_factory, claim.run_id)
    replacement = runtime.claim(claim.owner_id, claim.run_id)
    await runtime.execute(replacement, engine(replacement), "检查任务")
    run, rows = ledger(session_factory, claim.run_id)
    assert Counter(row["category"] for row in rows) == Counter(trace)
    assert run.decision_calls == trace.count("decide") and run.tool_calls == trace.count("retrieve")
    if key == "compose.result:1":
        assert trace == first_trace
    elif key == "decide:1":
        assert trace.count("decide") == 1
    else:
        assert trace.count("retrieve") == 1


async def test_d3_mcp_reconnect_reserves_each_actual_tool_call_before_sending(binding):
    binding["failures"] = 1

    def before_remote_result():
        run, rows = ledger(binding["runtime"].sessions, binding["claim"].run_id)
        assert len(rows) == run.tool_calls == len(binding["calls"]), "each actual tools/call needs its own prior reservation"
        assert rows[-1]["status"] == "reserved" and rows[-1]["category"] == "mcp"

    binding["after_call"] = before_remote_result
    result = await binding["tools"].call_bounded("get_worker_status", {"environment_id": "demo"}, max_attempts=2)
    run, rows = ledger(binding["runtime"].sessions, binding["claim"].run_id)
    assert result["attempts"] == run.tool_calls == 2
    assert [row["status"] for row in rows] == ["failed", "succeeded"]
    assert len(binding["opened"]) == len(binding["closed"]) == 2


async def test_d3_zero_tool_quota_does_not_open_an_mcp_connection(binding):
    with binding["runtime"].sessions.begin() as session:
        session.get(SupportRun, binding["claim"].run_id).max_tool_calls = 0
    with pytest.raises(RuntimeError) as caught:
        await binding["tools"].call_bounded("get_worker_status", {"environment_id": "demo"}, max_attempts=2)
    assert caught.value.code == "tool_budget_exceeded" and binding["opened"] == []


async def test_d3_permission_revoked_during_handshake_prevents_tool_dispatch(binding, monkeypatch):
    factory = binding["tools"].client_factory

    async def revoke(self):
        binding["config"] = configuration(binding["other"])
        return set()

    monkeypatch.setattr(factory, "connect", revoke)
    with pytest.raises(ValueError):
        await binding["tools"].call_bounded("get_worker_status", {"environment_id": "demo"}, max_attempts=2)
    assert not binding["calls"]
    assert len(binding["opened"]) == len(binding["closed"]) == 1
    assert ledger(binding["runtime"].sessions, binding["claim"].run_id)[1] == []


def test_d3_formal_worker_actual_tcp_sdk_mcp_and_ledger_agree(http_case):
    case = http_case
    assert case["state"]["first_sent"].wait(timeout=12), "actual TCP supplier must enter compose"
    run, rows = ledger(case["sessions"], case["run_id"])
    assert Counter(row["category"] for row in rows) == {"decide": 2, "mcp": 1, "compose": 1}
    assert run.decision_calls == 2 and run.tool_calls == 1
    assert next(row for row in rows if row["category"] == "compose")["status"] == "reserved"
    case["state"]["release"].set()
    result = case["future"].result(timeout=15)
    assert result["status"] in {"completed", "partial"}
    run, rows = ledger(case["sessions"], case["run_id"])
    assert all(row["status"] == "succeeded" for row in rows)
    assert len(case["state"]["requests"]) == 3
    assert run.tool_calls == 1
