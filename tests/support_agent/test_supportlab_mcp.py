"""L2 real SDK factory contracts with explicitly injected async observations."""

import json
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from mcp.types import CallToolResult

from techresearch import supportlab_app
from techresearch.support.diagnostic_mcp import DiagnosticMCPClient, DiagnosticRegistry
from techresearch.supportlab_config import SupportLabBootstrapSettings, SupportLabProbeSettings

TOKEN = "read-only-fixture-token-123456789"
BROKER = "redis://:fixture-broker-password@redis:6379/0"
DATABASE = "postgresql+psycopg://supportlab_probe:fixture-probe-password@postgres:5432/supportlab"


def config(**changes):
    values = {"owner_id": str(uuid4()), "mcp_token": TOKEN, "api_url": "http://api:8000/health",
              "broker_probe_url": BROKER, "database_probe_url": DATABASE, "dependency_url": "http://downstream:8000/probe"}
    return SupportLabProbeSettings(_env_file=None, **(values | changes))


@pytest.mark.parametrize(("field", "bad"), [
    ("owner_id", "demo-owner"), ("environment_id", "../environment"), ("mcp_token", ""), ("mcp_token", "secret\nvalue"),
    ("api_url", "http://user:password@api/health"), ("api_url", "http://api/tasks"),
    ("dependency_url", "http://downstream/work"), ("dependency_url", "http://downstream/probe?delay=99"),
    ("database_probe_url", "postgresql+psycopg://probe@pg/research"), ("database_probe_url", "not-a-url"),
    ("database_probe_url", DATABASE + "?options=override"), ("broker_probe_url", BROKER + "?retry=99"),
    ("queue", "celery"), ("worker_name", "supportlab@%h"),
    ("network_timeout_seconds", 0), ("network_timeout_seconds", 4),
    ("probe_timeout_seconds", float("nan")), ("probe_timeout_seconds", 11),
    ("network_timeout_seconds", True), ("allowed_hosts", ["*"]), ("allowed_hosts", []),
])
def test_probe_configuration_has_fixed_targets_and_finite_budgets(field, bad):
    with pytest.raises(ValueError) as exc:
        config(**{field: bad})
    assert "fixture-probe-password" not in str(exc.value) and "secret\nvalue" not in str(exc.value)


def test_probe_configuration_never_publicly_dumps_credentials_or_writer_fields():
    value = config()
    public = json.dumps(value.model_dump(mode="json")) + repr(value)
    for private in (TOKEN, "fixture-probe-password", "fixture-broker-password"):
        assert private not in public
    assert "database_url" not in value.model_dump() and "broker_url" not in value.model_dump()
    assert value.worker_name == "supportlab@worker" and value.probe_timeout_seconds == 5


@pytest.mark.parametrize("password", ["", "short", "private\npassword-long-123456"])
def test_bootstrap_password_must_be_separate_nonempty_single_line_secret(password):
    with pytest.raises(ValueError) as exc:
        SupportLabBootstrapSettings(_env_file=None, probe_database_password=password)
    assert password == "" or password not in str(exc.value)


class Probes:
    def __init__(self, config):
        self.config, self.closed, self.calls = config, False, []

    async def worker(self):
        self.calls.append("worker")
        return {"reachable": False, "response_state": "no_response"}

    async def logs(self, service, since, until):
        self.calls.append("logs")
        return {"logs": []}

    def registry(self):
        return DiagnosticRegistry({self.config.environment_id: {"owners": {self.config.owner_id}, "worker": self.worker,
                                                               "logs": {"worker": self.logs}}})

    async def aclose(self):
        self.closed = True


def rpc(client, method, params=None, *, token=TOKEN, host=None):
    headers = {"Accept": "application/json, text/event-stream"}
    if token is not None:
        headers["Authorization"] = "Bearer " + token
    if host is not None:
        headers["Host"] = host
    return client.post("/mcp", headers=headers, json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}})


def payload(response):
    if response.headers.get("content-type", "").startswith("application/json"):
        return response.json()
    return json.loads(next(line[6:] for line in response.text.splitlines() if line.startswith("data: ")))


def test_mcp_factory_uses_real_sdk_async_probes_and_owns_cleanup(monkeypatch):
    monkeypatch.delenv("SUPPORTLAB_CONTROL_TOKEN", raising=False)
    value = config()
    probes = Probes(value)
    app = supportlab_app.create_mcp_app(config=value, probes=probes)
    with TestClient(app, base_url="http://localhost") as client:
        assert client.get("/health").json() == {"status": "alive", "service": "supportlab-mcp"}
        listed = rpc(client, "tools/list")
        assert listed.status_code == 200
        names = {tool["name"] for tool in payload(listed)["result"]["tools"]}
        assert names == {"get_service_health", "get_queue_status", "get_worker_status", "check_database_connection",
                         "get_recent_logs", "get_dependency_status"}
        called = rpc(client, "tools/call", {"name": "get_worker_status", "arguments": {"environment_id": value.environment_id}})
        wire = payload(called)["result"]
        assert wire["isError"] is False
        result = DiagnosticMCPClient._observation(CallToolResult.model_validate(wire))
        assert result["status"] == "ok" and result["reachable"] is False and result["response_state"] == "no_response"
        assert not probes.closed
    assert probes.closed


@pytest.mark.parametrize("token", [None, "incorrect-token"])
def test_mcp_rejects_missing_or_wrong_read_credential(monkeypatch, token):
    monkeypatch.delenv("SUPPORTLAB_CONTROL_TOKEN", raising=False)
    value = config()
    with TestClient(supportlab_app.create_mcp_app(config=value, probes=Probes(value))) as client:
        assert rpc(client, "tools/list", token=token).status_code == 401


def test_mcp_rejects_unknown_host_and_has_no_business_or_control_routes(monkeypatch):
    monkeypatch.delenv("SUPPORTLAB_CONTROL_TOKEN", raising=False)
    value = config()
    with TestClient(supportlab_app.create_mcp_app(config=value, probes=Probes(value)), base_url="http://localhost") as client:
        assert rpc(client, "tools/list", host="unregistered.invalid").status_code == 421
        assert client.post("/control/setup", json={"scenario": "F01"}).status_code == 404
        assert client.get("/control/verify").status_code == 404
        assert client.post("/tasks", json={"text": "input"}).status_code == 404


def test_control_credential_is_not_accepted_in_mcp_process_configuration(monkeypatch):
    monkeypatch.setenv("SUPPORTLAB_CONTROL_TOKEN", "private-control-fixture")
    value = config()
    with pytest.raises(ValueError) as exc:
        supportlab_app.create_mcp_app(config=value, probes=Probes(value))
    assert "private-control-fixture" not in str(exc.value)


def test_product_entry_has_no_implicit_app_or_scenario_fallback():
    assert not hasattr(supportlab_app, "app")
    assert not hasattr(supportlab_app, "LabState")
    assert not hasattr(supportlab_app, "create_supportlab_app")


@pytest.mark.parametrize("bad_limit", [True, "1", 1.0])
def test_server_rejects_raw_noninteger_limit_before_sdk_can_coerce_it(monkeypatch, bad_limit):
    monkeypatch.delenv("SUPPORTLAB_CONTROL_TOKEN", raising=False)
    value = config()
    probes = Probes(value)
    now = datetime.now(UTC).isoformat()
    with TestClient(supportlab_app.create_mcp_app(config=value, probes=probes), base_url="http://localhost") as client:
        response = rpc(client, "tools/call", {"name": "get_recent_logs", "arguments": {
            "environment_id": value.environment_id, "service_id": "worker", "since": now, "until": now, "limit": bad_limit}})
        assert payload(response)["result"]["isError"] is True
    assert probes.calls == []


@pytest.mark.parametrize("extra", ["url", "sql", "path"])
def test_server_rejects_undeclared_raw_arguments_before_probe(monkeypatch, extra):
    monkeypatch.delenv("SUPPORTLAB_CONTROL_TOKEN", raising=False)
    value = config()
    probes = Probes(value)
    with TestClient(supportlab_app.create_mcp_app(config=value, probes=probes), base_url="http://localhost") as client:
        response = rpc(client, "tools/call", {"name": "get_worker_status", "arguments": {
            "environment_id": value.environment_id, extra: "private-extra-value"}})
        wire = payload(response)["result"]
        assert wire["isError"] is True and "private-extra-value" not in json.dumps(wire)
    assert probes.calls == []
