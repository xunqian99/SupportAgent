"""B03 / TC-S3-02/03/04, TC-S4-03/08/10: formal diagnostic binding."""

import asyncio
import json
import os
import subprocess
import sys
import time
from uuid import uuid4

import pytest
from pydantic import ValidationError

from techresearch.config import Settings
from techresearch.storage import SupportRun
from techresearch.support.context import ContextError, EnvironmentCatalog
from techresearch.support.diagnostic_mcp import DiagnosticError, DiagnosticMCPClient
from techresearch.support.events import EventConflict, SupportEventStore
from techresearch.support.runtime import SupportRunRuntime

from .recovery_fixture import expire_run


def configuration(owner="owner", **changes):
    data = {
        "support_environments": [{"id": "demo", "title": "演示", "owner_ids": [owner], "service_ids": ["worker", "api"]}],
        "support_mcp_connections": [{"environment_id": "demo", "url": "http://diagnostic.test/mcp", "token": "test-read-only-secret"}],
        **changes,
    }
    return Settings(_env_file=None, **data)


def test_b03_connection_configuration_is_private_and_visible_only_as_readiness():
    config = configuration()
    assert hasattr(config, "support_mcp_connections")
    assert len(config.support_mcp_connections) == 1
    connection = config.support_mcp_connections[0]
    assert connection.environment_id == "demo"
    assert connection.token.get_secret_value() == "test-read-only-secret"
    assert "test-read-only-secret" not in repr(config)
    assert "test-read-only-secret" not in config.model_dump_json()
    assert config.public_config()["configured"]["diagnostic_mcp"] is True


@pytest.mark.parametrize("connections", [
    [{"environment_id": "foreign", "url": "http://diagnostic.test/mcp", "token": "x"}],
    [{"environment_id": "demo", "url": "http://diagnostic.test/mcp", "token": "x"}] * 2,
    [{"environment_id": "demo", "url": "file:///tmp/mcp", "token": "x"}],
    [{"environment_id": "demo", "url": "http://user:password@diagnostic.test/mcp", "token": "x"}],
    [{"environment_id": "demo", "url": "http://diagnostic.test/mcp?token=secret", "token": "x"}],
    [{"environment_id": "demo", "url": "http://diagnostic.test/mcp#secret", "token": "x"}],
    [{"environment_id": "demo", "url": "http://diagnostic.test/mcp", "token": ""}],
])
def test_b03_invalid_or_ambiguous_connection_configuration_is_rejected(connections):
    with pytest.raises(ValidationError):
        configuration(support_mcp_connections=connections)


WINDOW = {"since": "2026-11-22T00:00:00Z", "until": "2026-11-22T00:10:00Z"}


@pytest.fixture
def binding(session_factory, users):
    from techresearch.support.mcp_client import ScopedDiagnosticTools

    owner, other = users
    config = configuration(owner)
    store = SupportEventStore(session_factory, catalog=EnvironmentCatalog(config.support_environments))
    context = {"environment_id": "demo", "service_id": "worker", "time_range": WINDOW}
    created = store.append_user_message(owner, "诊断", "检查任务", uuid4().hex, context_patch=context, expected_context_revision=0)
    runtime = SupportRunRuntime(session_factory, catalog=store.catalog)
    claim = runtime.claim(owner, created["run_id"])
    state = {"config": config, "calls": [], "opened": [], "closed": [], "failures": 0, "after_call": None}

    class Client:
        def __init__(self, url, *, http_client, **kwargs):
            state["opened"].append({"url": str(url), "authorization": http_client.headers.get("Authorization"), "task": asyncio.current_task()})

        async def connect(self):
            return set(DiagnosticMCPClient.REQUIRED_TOOLS)

        async def call(self, name, arguments):
            state["calls"].append((name, arguments))
            if state["after_call"]:
                state["after_call"]()
            if state["failures"]:
                state["failures"] -= 1
                raise DiagnosticError("mcp_unavailable", "safe transport failure", retryable=True)
            return {"status": "ok", "observed_at": "2026-11-22T00:00:00Z", "reachable": False}

        async def aclose(self):
            state["closed"].append(asyncio.current_task())

    tools = ScopedDiagnosticTools(session_factory, claim, context, settings_loader=lambda: state["config"], client_factory=Client)
    state.update(tools=tools, claim=claim, store=store, runtime=runtime, context=context, owner=owner, other=other)
    return state


async def test_b03_scope_binds_credential_and_observation_to_accepted_environment(binding):
    result = await binding["tools"].call_bounded("get_worker_status", {"environment_id": "demo"}, max_attempts=2)
    assert result["environment_id"] == "demo" and result["attempts"] == 1
    assert result["reachable"] is False
    assert binding["opened"][0]["authorization"] == "Bearer test-read-only-secret"
    assert binding["opened"][0]["task"] is binding["closed"][0]


@pytest.mark.parametrize("name,arguments", [
    ("get_worker_status", {"environment_id": "foreign"}),
    ("get_service_health", {"environment_id": "demo", "service_id": "api"}),
    ("get_service_health", {"environment_id": "demo", "service_id": "unregistered"}),
    ("get_worker_status", {"environment_id": "demo", "url": "http://private/"}),
    ("run_shell", {"environment_id": "demo", "command": "restart"}),
    ("get_recent_logs", {"environment_id": "demo", "service_id": "worker", "since": "2026-11-21T23:59:00Z", "until": WINDOW["until"]}),
    ("get_recent_logs", {"environment_id": "demo", "service_id": "worker", "since": WINDOW["until"], "until": WINDOW["since"]}),
    ("get_recent_logs", {"environment_id": "demo", "service_id": "worker", **WINDOW, "limit": 201}),
])
async def test_b03_scope_rejects_untrusted_arguments_before_network(binding, name, arguments):
    with pytest.raises(DiagnosticError):
        await binding["tools"].call(name, arguments)
    assert binding["opened"] == []


async def test_b03_logs_accept_a_confirmed_subwindow(binding):
    result = await binding["tools"].call("get_recent_logs", {"environment_id": "demo", "service_id": "worker", "since": "2026-11-22T00:01:00Z", "until": "2026-11-22T00:09:00Z"})
    assert result["status"] == "ok"
    assert binding["calls"][0][1]["limit"] == 50


def test_registered_services_are_explicit_in_model_tool_schemas(binding):
    tools = binding["tools"]
    tools.context.pop("service_id")
    schemas = tools.schemas
    for name in ("get_recent_logs", "get_service_health"):
        assert schemas[name]["properties"]["service_id"]["enum"] == ["api", "worker"]
    tools.context["service_id"] = "worker"
    assert tools.schemas["get_recent_logs"]["properties"]["service_id"]["enum"] == ["worker"]
    assert "test-read-only-secret" not in json.dumps(schemas) and "diagnostic.test" not in json.dumps(schemas)


async def test_unregistered_model_service_uses_local_scope_feedback_code_without_transport(binding):
    tools = binding["tools"]
    tools.context.pop("service_id")
    with pytest.raises(DiagnosticError) as caught:
        await tools.call("get_recent_logs", {"environment_id": "demo", "service_id": "postgres", **WINDOW})
    assert caught.value.code == "mcp_scope_mismatch"
    assert binding["opened"] == [] and binding["calls"] == []
    from techresearch.support.calls import SupportCallBudget

    assert SupportCallBudget(binding["runtime"]).snapshot(binding["claim"])["tool_calls"] == 0


async def test_revoked_owner_cannot_obtain_schema_or_a_recoverable_parameter_error(binding):
    tools = binding["tools"]
    tools.context.pop("service_id")
    binding["config"] = configuration(binding["other"])
    with pytest.raises(ContextError) as denied_schema:
        _ = tools.schemas
    with pytest.raises(ContextError) as denied_call:
        await tools.call("get_recent_logs", {"environment_id": "demo", "service_id": "postgres", **WINDOW})
    assert denied_schema.value.code == denied_call.value.code == "not_found"
    assert binding["opened"] == [] and binding["calls"] == []


@pytest.mark.parametrize("change", ["no_environment", "no_time_window"])
async def test_b03_unconfirmed_scope_is_not_inferred_from_model_arguments(binding, change):
    from techresearch.support.mcp_client import ScopedDiagnosticTools

    context = {} if change == "no_environment" else {"environment_id": "demo", "service_id": "worker"}
    tools = ScopedDiagnosticTools(binding["tools"].sessions, binding["claim"], context, settings_loader=lambda: binding["config"], client_factory=binding["tools"].client_factory)
    with pytest.raises(DiagnosticError):
        await tools.call("get_recent_logs", {"environment_id": "demo", "service_id": "worker", **WINDOW})
    assert binding["opened"] == []


@pytest.mark.parametrize("reason", ["revoked", "cancelled", "stale"])
async def test_b03_rechecks_permissions_and_running_attempt_before_call(binding, session_factory, reason):
    if reason == "revoked":
        binding["config"] = binding["config"].model_copy(update={"support_environments": []})
    elif reason == "cancelled":
        binding["store"].cancel(binding["owner"], binding["claim"].run_id)
    else:
        with session_factory.begin() as session:
            session.get(SupportRun, binding["claim"].run_id).attempt += 1
    with pytest.raises((ContextError, DiagnosticError, EventConflict)):
        await binding["tools"].call("get_worker_status", {"environment_id": "demo"})
    assert binding["opened"] == []


async def test_b03_one_reconnect_is_counted_and_closed_in_its_own_task(binding):
    binding["failures"] = 1
    result = await binding["tools"].call_bounded("get_worker_status", {"environment_id": "demo"}, max_attempts=2)
    assert result["status"] == "ok" and result["attempts"] == 2
    assert len(binding["calls"]) == len(binding["closed"]) == 2
    assert [entry["task"] for entry in binding["opened"]] == binding["closed"]


@pytest.mark.parametrize("budget", [1, 2])
async def test_b03_connection_failure_is_an_observation_with_bounded_attempts(binding, budget):
    binding["failures"] = 9
    result = await binding["tools"].call_bounded("get_worker_status", {"environment_id": "demo"}, max_attempts=budget)
    assert result["status"] == "error" and result["error_code"] == "mcp_unavailable"
    assert result["attempts"] == len(binding["calls"]) == budget
    assert result["observed_at"] and "test-read-only-secret" not in json.dumps(result)


async def test_b03_cancel_between_attempts_prevents_reconnect(binding):
    binding["failures"] = 1
    binding["after_call"] = lambda: binding["store"].cancel(binding["owner"], binding["claim"].run_id)
    with pytest.raises(EventConflict):
        await binding["tools"].call_bounded("get_worker_status", {"environment_id": "demo"}, max_attempts=2)
    assert len(binding["opened"]) == len(binding["closed"]) == 1


async def test_b03_zero_remaining_attempts_never_starts_connection(binding):
    with pytest.raises(DiagnosticError):
        await binding["tools"].call_bounded("get_worker_status", {"environment_id": "demo"}, max_attempts=0)
    assert binding["opened"] == []


async def test_b03_graph_counts_transport_retries_as_tool_attempts(binding, support_sizing_counter):
    from techresearch.support.agent import SupportReActEngine

    from .test_s4_graph import Provider, Retrieval

    binding["failures"] = 1
    provider = Provider([{"kind": "call_tool", "tool_name": "get_worker_status", "arguments": {"environment_id": "demo"}}, {"kind": "finish", "answer": "只有采样事实，尚不能唯一确定原因。"}])
    engine = SupportReActEngine(provider, Retrieval(), binding["tools"], owner_id=binding["owner"], allowed_tools=set(DiagnosticMCPClient.REQUIRED_TOOLS), counter=support_sizing_counter)
    outcome = await engine.run("任务没有结果", confirmed_context=binding["context"])
    assert outcome.tool_calls == 2
    assert len(binding["calls"]) == 2


async def test_b03_tool_schemas_are_part_of_each_decision_budget(binding, support_sizing_counter):
    from techresearch.providers import structured_chat_messages
    from techresearch.support.agent import AgentAction, SupportReActEngine

    from .test_s4_graph import Provider, Retrieval

    provider = Provider([{"kind": "finish", "answer": "无需检查环境。"}])
    engine = SupportReActEngine(provider, Retrieval(), binding["tools"], owner_id=binding["owner"], allowed_tools=set(DiagnosticMCPClient.REQUIRED_TOOLS), counter=support_sizing_counter)
    events = []
    await engine.run("查询说明", confirmed_context=binding["context"], event_hook=lambda kind, payload: events.append((kind,payload)))
    prompt = provider.prompts[0]
    assert prompt.get("tool_schemas") == binding["tools"].schemas
    assert set(prompt["tool_schemas"]) == DiagnosticMCPClient.REQUIRED_TOOLS
    built = next(payload for kind, payload in events if kind == "context.built")
    from techresearch.support.graph import SYSTEM
    sent = structured_chat_messages(SYSTEM, json.dumps(prompt, ensure_ascii=False, separators=(",", ":")), AgentAction)
    assert support_sizing_counter.count(json.dumps(sent, ensure_ascii=False, separators=(",", ":"))) == built["total_sizing_tokens"] <= 12000


@pytest.mark.parametrize("code", ["mcp_unauthorized", "mcp_schema_mismatch", "mcp_invalid_result"])
async def test_b03_non_transient_protocol_errors_are_not_retried(binding, code):
    class Client:
        def __init__(self, *args, **kwargs):
            binding["opened"].append("attempt")

        async def connect(self):
            raise DiagnosticError(code, "must not copy test-read-only-secret to observation")

        async def aclose(self):
            binding["closed"].append("closed")

    binding["tools"].client_factory = Client
    result = await binding["tools"].call("get_worker_status", {"environment_id": "demo"})
    assert result["status"] == "error" and result["error_code"] == code
    assert result["attempts"] == len(binding["opened"]) == len(binding["closed"]) == 1
    assert "test-read-only-secret" not in json.dumps(result)


async def test_b03_timeout_closes_and_returns_a_failure_observation(binding):
    class Client:
        def __init__(self, *args, **kwargs):
            pass

        async def connect(self):
            return None

        async def call(self, *args):
            await asyncio.Event().wait()

        async def aclose(self):
            binding["closed"].append("closed")

    binding["tools"].client_factory = Client
    binding["tools"].timeout_seconds = 0.1
    result = await binding["tools"].call_bounded("get_worker_status", {"environment_id": "demo"}, max_attempts=1)
    assert result["error_code"] == "mcp_unavailable" and result["attempts"] == 1
    assert len(binding["closed"]) == 1


async def test_b03_graph_with_one_remaining_attempt_does_not_reconnect(binding, support_sizing_counter):
    from techresearch.support.agent import SupportReActEngine

    from .test_s4_graph import Provider, Retrieval

    binding["failures"] = 9
    provider = Provider([{"kind": "call_tool", "tool_name": "get_worker_status", "arguments": {"environment_id": "demo"}}, {"kind": "finish", "answer": "诊断不可用，无法判断原因。"}])
    engine = SupportReActEngine(provider, Retrieval(), binding["tools"], owner_id=binding["owner"], allowed_tools=set(DiagnosticMCPClient.REQUIRED_TOOLS), counter=support_sizing_counter)
    result = await engine.run("检查", confirmed_context=binding["context"], max_tool_calls=1)
    assert result.tool_calls == len(binding["calls"]) == 1
    assert result.observations[0]["result"]["status"] == "error"


async def test_b03_credentials_and_sensitive_fields_are_removed_from_observations(binding):
    class Client:
        def __init__(self, *args, **kwargs):
            pass

        async def connect(self):
            return None

        async def call(self, *args):
            return {"status": "ok", "observed_at": "2026-11-22T00:00:00Z", "logs": [
                {"message": "echo test-read-only-secret", "password": "database-secret", "token_count": 7},
            ]}

        async def aclose(self):
            pass

    binding["tools"].client_factory = Client
    result = await binding["tools"].call("get_worker_status", {"environment_id": "demo"})
    assert "test-read-only-secret" not in json.dumps(result)
    assert "database-secret" not in json.dumps(result)
    assert result["logs"][0]["token_count"] == 7


@pytest.fixture
def real_mcp_process(tmp_path):
    """A new actual HTTP MCP child, separate from all demo services."""
    state_path, requests_path, ready_path = [tmp_path/name for name in ("state.json", "requests.jsonl", "ready.json")]
    state_path.write_text(json.dumps({"reachable": True}), encoding="utf-8")
    token = uuid4().hex
    env = dict(os.environ, SUPPORT_TEST_MCP_TOKEN=token)
    with (tmp_path/"server.log").open("w", encoding="utf-8") as log:
        process = subprocess.Popen([sys.executable, "-X", "utf8", "tests/live/support_diagnostic_mcp_fixture.py", "--state", str(state_path), "--requests", str(requests_path), "--ready", str(ready_path)], env=env, stdout=log, stderr=log)
        try:
            deadline = time.monotonic() + 15
            while not ready_path.exists() and process.poll() is None and time.monotonic() < deadline:
                time.sleep(0.05)
            assert ready_path.exists(), "test MCP process did not start; inspect its server.log"
            yield {"url": json.loads(ready_path.read_text(encoding="utf-8"))["url"], "token": token, "state": state_path, "requests": requests_path, "process": process}
        finally:
            if process.poll() is None:
                process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)


def formal_run(session_factory, users, real_mcp_process, monkeypatch, provider, *, context=None, wrong_token=False):
    from techresearch import worker

    owner, _ = users
    # The scripted branch provider speaks the legacy plain-text protocol.
    config = configuration(owner, support_status_shortcut=False, support_grounded_answers=False, support_mcp_connections=[{
        "environment_id": "demo", "url": real_mcp_process["url"],
        "token": "wrong-test-only-credential" if wrong_token else real_mcp_process["token"],
    }])
    store = SupportEventStore(session_factory, catalog=EnvironmentCatalog(config.support_environments))
    params = {"context_patch": context, "expected_context_revision": 0} if context else {}
    created = store.append_user_message(owner, "正式MCP", "检查 worker 当前状态", uuid4().hex, **params)
    monkeypatch.setattr(worker, "settings", lambda: config)
    monkeypatch.setattr(worker, "make_sessions", lambda _: session_factory)
    monkeypatch.setattr(worker, "Bailian", lambda _: provider)
    result = worker.support_run.run(created["run_id"])
    return result, store.events_after(owner, created["run_id"])


def test_single_status_http_mcp_and_sql_snapshot_without_model(session_factory, users, real_mcp_process, monkeypatch):
    from sqlalchemy import select

    from techresearch import worker
    from techresearch.storage import SupportCallReservation

    owner = users[0]
    config = configuration(owner, support_status_shortcut=True, support_answer_review="model", support_mcp_connections=[{
        "environment_id": "demo", "url": real_mcp_process["url"], "token": real_mcp_process["token"],
    }])
    store = SupportEventStore(session_factory, catalog=EnvironmentCatalog(config.support_environments))
    created = store.append_user_message(owner, "单项状态", "API 现在健康吗？", uuid4().hex,
                                        context_patch={"environment_id": "demo", "service_id": "api"},
                                        expected_context_revision=0)
    monkeypatch.setattr(worker, "settings", lambda: config)
    monkeypatch.setattr(worker, "make_sessions", lambda _: session_factory)
    monkeypatch.setattr(worker, "Bailian", lambda _: object())
    run_id = created["run_id"]
    assert worker.support_run.run(run_id)["status"] == "completed"
    with session_factory() as session:
        run = session.get(SupportRun, run_id)
        assert run.decision_calls == 0 and run.tool_calls == 1
        assert session.scalars(select(SupportCallReservation.category).where(
            SupportCallReservation.run_id == run_id)).all() == ["mcp"]
    events = store.events_after(owner, run_id)
    assert [event["type"] for event in events][-2:] == ["message.finalized", "run.completed"]
    assert events[-1]["payload"]["metrics"]["model_calls"] == 0
    message = store.snapshot(owner, created["conversation_id"])["messages"][-1]
    assert "API 服务可达 [O1]" in message["content"]
    assert message["citations"] == events[-2]["payload"]["citations"] == events[-1]["payload"]["citations"]
    sample = next(event["payload"] for event in events if event["type"] == "observation.recorded")
    assert message["citations"][0]["observation_id"] == sample["observation_id"]
    requests = [json.loads(line)["method"] for line in real_mcp_process["requests"].read_text(encoding="utf-8").splitlines()]
    assert requests.count("tools/call") == 1


@pytest.mark.parametrize("reachable", [True, False])
def test_b03_formal_worker_observes_real_http_mcp_and_branches(session_factory, users, real_mcp_process, monkeypatch, support_worker_sizing_counter, reachable):
    """Real protocol/PG/worker; model and probe are labelled test fixtures."""
    from .test_s4_graph import Provider

    real_mcp_process["state"].write_text(json.dumps({"reachable": reachable}), encoding="utf-8")
    def decide(prompt):
        observed = prompt["observations"][-1]["result"]
        assert observed["fixture"] == "scripted-read-only-probe"
        return {"kind": "finish", "answer": "本次采样 worker 可达。"} if observed["reachable"] else {"kind": "clarify", "question": "worker 未响应，请补充部署情况。"}

    provider = Provider([{"kind": "call_tool", "tool_name": "get_worker_status", "arguments": {"environment_id": "demo"}}, decide])
    result, events = formal_run(session_factory, users, real_mcp_process, monkeypatch, provider, context={"environment_id": "demo", "service_id": "worker"})
    assert result["status"] == ("completed" if reachable else "awaiting_input")
    observations = [item for item in events if item["type"] == "observation.recorded"]
    assert len(observations) == 1
    observation = observations[0]["payload"]
    assert observation["result"]["reachable"] is reachable
    assert observation["environment_id"] == "demo" and observation["observed_at"]
    requests = [json.loads(line)["method"] for line in real_mcp_process["requests"].read_text(encoding="utf-8").splitlines()]
    assert requests.count("initialize") == requests.count("tools/list") == requests.count("tools/call") == 1
    assert real_mcp_process["token"] not in json.dumps(events)
    print(json.dumps({"scope": "real HTTP MCP + PostgreSQL + formal worker; scripted model/probe/counter", "reachable": reachable, "status": result["status"], "initialize": requests.count("initialize"), "tools_call": requests.count("tools/call"), "observations": len(observations), "real_model": False, "real_mcp": True, "real_environment_probe": False, "broker_delivery": False}))


def test_b03_formal_knowledge_question_opens_no_mcp_connection(session_factory, users, real_mcp_process, monkeypatch, support_worker_sizing_counter):
    from .test_s4_graph import Provider

    result, _ = formal_run(session_factory, users, real_mcp_process, monkeypatch, Provider([{"kind": "finish", "answer": "普通文档问题无需探测运行环境。"}]))
    assert result["status"] == "completed"
    assert not real_mcp_process["requests"].exists()


def test_b03_formal_auth_failure_is_a_single_attempt_observation(session_factory, users, real_mcp_process, monkeypatch, support_worker_sizing_counter, caplog):
    from .test_s4_graph import Provider

    def decide(prompt):
        observation = prompt["observations"][-1]["result"]
        assert observation["status"] == "error" and observation["error_code"] == "mcp_unauthorized"
        assert observation["attempts"] == 1
        return {"kind": "clarify", "question": "诊断凭据无效，请检查登记连接。"}

    provider = Provider([{"kind": "call_tool", "tool_name": "get_worker_status", "arguments": {"environment_id": "demo"}}, decide])
    result, _ = formal_run(session_factory, users, real_mcp_process, monkeypatch, provider, context={"environment_id": "demo"}, wrong_token=True)
    assert result["status"] == "awaiting_input"
    requests = [json.loads(line)["method"] for line in real_mcp_process["requests"].read_text(encoding="utf-8").splitlines()]
    assert requests == ["initialize"]
    assert not any("asynchronous generator" in record.getMessage() or "different task" in record.getMessage() for record in caplog.records)


def test_b03_formal_http_disconnect_reconnects_once_and_saves_one_observation(session_factory, users, real_mcp_process, monkeypatch, support_worker_sizing_counter):
    from .test_s4_graph import Provider

    real_mcp_process["state"].write_text(json.dumps({"reachable": True, "disconnect_once": True}), encoding="utf-8")
    def decide(prompt):
        observed = prompt["observations"][-1]["result"]
        assert observed["status"] == "ok" and observed["attempts"] == 2
        return {"kind": "finish", "answer": "连接中断后重新采样成功。"}

    provider = Provider([{"kind": "call_tool", "tool_name": "get_worker_status", "arguments": {"environment_id": "demo"}}, decide])
    result, events = formal_run(session_factory, users, real_mcp_process, monkeypatch, provider, context={"environment_id": "demo"})
    requests = [json.loads(line)["method"] for line in real_mcp_process["requests"].read_text(encoding="utf-8").splitlines()]
    observations = [event for event in events if event["type"] == "observation.recorded"]
    assert result["status"] == "completed"
    assert requests.count("initialize") == requests.count("tools/call") == 2
    assert len(observations) == 1
    assert events[-1]["payload"]["tool_calls"] == 2
    print(json.dumps({"scope": "actual interrupted HTTP stream and fresh MCP connection; scripted model/probe/counter", "status": result["status"], "initialize": 2, "tools_call": 2, "observations": 1, "actual_attempts": 2, "real_mcp": True, "real_model": False, "real_environment_probe": False, "broker_delivery": False}))


async def test_b03_actual_mcp_timeout_cleans_sdk_context(binding, real_mcp_process, caplog):
    from techresearch.support.mcp_client import ScopedDiagnosticTools

    real_mcp_process["state"].write_text(json.dumps({"reachable": True, "delay": 2}), encoding="utf-8")
    config = configuration(binding["owner"], support_mcp_connections=[{"environment_id": "demo", "url": real_mcp_process["url"], "token": real_mcp_process["token"]}])
    tools = ScopedDiagnosticTools(binding["tools"].sessions, binding["claim"], binding["context"], settings_loader=lambda: config, timeout_seconds=0.8)
    result = await tools.call_bounded("get_worker_status", {"environment_id": "demo"}, max_attempts=1)
    assert result["status"] == "error" and result["error_code"] == "mcp_unavailable"
    assert result["attempts"] == 1
    requests = [json.loads(line)["method"] for line in real_mcp_process["requests"].read_text(encoding="utf-8").splitlines()]
    assert requests.count("tools/call") == 1
    assert not any("asynchronous generator" in record.getMessage() or "different task" in record.getMessage() for record in caplog.records)


async def test_b03_external_task_cancellation_is_not_retried(binding):
    started = asyncio.Event()
    class Client:
        def __init__(self, *args, **kwargs):
            binding["opened"].append("opened")

        async def connect(self):
            return None

        async def call(self, *args):
            started.set()
            await asyncio.Event().wait()

        async def aclose(self):
            binding["closed"].append("closed")

    binding["tools"].client_factory = Client
    task = asyncio.create_task(binding["tools"].call("get_worker_status", {"environment_id": "demo"}))
    await asyncio.wait_for(started.wait(), timeout=1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert len(binding["opened"]) == len(binding["closed"]) == 1


async def test_b03_oversized_tool_contract_fails_before_model(binding, support_sizing_counter, monkeypatch):
    from techresearch.support.agent import SupportReActEngine
    from techresearch.support.context_budget import ContextBudgetError

    from .test_s4_graph import Provider, Retrieval

    monkeypatch.setattr("techresearch.support.mcp_client.tool_schemas", lambda: {"get_worker_status": {"description": "x" * 14000}})
    provider = Provider([{"kind": "finish", "answer": "must not run"}])
    engine = SupportReActEngine(provider, Retrieval(), binding["tools"], owner_id=binding["owner"], allowed_tools=set(DiagnosticMCPClient.REQUIRED_TOOLS), counter=support_sizing_counter)
    with pytest.raises(ContextBudgetError):
        await engine.run("检查", confirmed_context=binding["context"])
    assert provider.prompts == []


def test_b03_process_exit_after_real_mcp_observation_resumes_without_second_query(session_factory, users, real_mcp_process, monkeypatch, support_worker_sizing_counter):
    """B02 + B03 combined, with real TCP MCP and actual process exit."""
    from techresearch import worker

    from .test_s4_graph import Provider

    # Exercise the original model decision before and after the child exits.
    monkeypatch.setenv("SUPPORT_STATUS_SHORTCUT", "false")
    monkeypatch.setenv("SUPPORT_GROUNDED_ANSWERS", "false")
    owner, _ = users
    config = configuration(owner, support_mcp_connections=[{"environment_id": "demo", "url": real_mcp_process["url"], "token": real_mcp_process["token"]}])
    store = SupportEventStore(session_factory, catalog=EnvironmentCatalog(config.support_environments))
    created = store.append_user_message(owner, "MCP恢复", "查询worker状态", uuid4().hex, context_patch={"environment_id": "demo"}, expected_context_revision=0)
    env = dict(os.environ)
    env["RESEARCH_TEST_DATABASE_URL"] = session_factory.kw["bind"].url.render_as_string(hide_password=False)
    env["SUPPORT_TEST_ENVIRONMENTS"] = json.dumps([{"id": "demo", "title": "演示", "owner_ids": [owner], "service_ids": ["worker", "api"]}])
    env["SUPPORT_TEST_CONNECTIONS"] = json.dumps([{"environment_id": "demo", "url": real_mcp_process["url"], "token": real_mcp_process["token"]}])
    child = subprocess.run([sys.executable, "-X", "utf8", "tests/live/support_mcp_crash_worker.py", "--run-id", created["run_id"]], env=env, capture_output=True, text=True, timeout=30)
    assert child.returncode == 78, f"child did not reach its real-MCP crash point; exit={child.returncode}"
    before = [event for event in store.events_after(owner, created["run_id"]) if event["type"] == "observation.recorded"]
    assert len(before) == 1
    expire_run(session_factory, created["run_id"])
    provider = Provider([{"kind": "finish", "answer": "恢复后复用先前已保存采样，保留原时间。"}])
    monkeypatch.setattr(worker, "settings", lambda: config)
    monkeypatch.setattr(worker, "make_sessions", lambda _: session_factory)
    monkeypatch.setattr(worker, "Bailian", lambda _: provider)
    result = worker.support_run.run(created["run_id"])
    assert result["status"] == "completed" and result["attempt"] == 2
    after = [event for event in store.events_after(owner, created["run_id"]) if event["type"] == "observation.recorded"]
    assert after == before
    assert provider.prompts[0]["observations"][0]["observation_id"] == before[0]["payload"]["observation_id"]
    requests = [json.loads(line)["method"] for line in real_mcp_process["requests"].read_text(encoding="utf-8").splitlines()]
    assert requests.count("tools/call") == requests.count("initialize") == 1
    print(json.dumps({"scope": "formal worker real child exit after real MCP observation commit", "child_exit_code": 78, "resumed_attempt": 2, "status": result["status"], "initialize": 1, "tools_call": 1, "observations": len(after), "original_observation_id": before[0]["payload"]["observation_id"], "real_mcp": True, "real_model": False, "real_environment_probe": False, "broker_delivery": False}))
