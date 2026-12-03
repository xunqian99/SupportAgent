"""S3 contracts: registered read-only diagnostic MCP tools and bounded output."""

from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from mcp.types import CallToolResult, TextContent, Tool

from techresearch.support.diagnostic_mcp import (
    DiagnosticError,
    DiagnosticMCPClient,
    DiagnosticRegistry,
    build_mcp_server,
)


@pytest.fixture
def registry():
    async def health(_service):
        return {"service": _service, "component_version": "demo-1.0", "reachable": True}

    async def logs(_service, _since, _until):
        return {"logs": [{"message": "worker ready", "level": "INFO"}]}

    async def queue():
        return {"depth": 2}

    async def dependency():
        return {"reachable": True}

    async def database():
        return {"reachable": True, "latency_ms": 2}

    async def worker():
        return {"reachable": True, "queues": ["default"]}

    return DiagnosticRegistry(
        environments={
            "demo": {
                "owners": {"owner-a"},
                "services": {"api": health},
                "queues": {"default": queue},
                "dependencies": {"downstream": dependency},
                "logs": {"api": logs},
                "database": database,
                "worker": worker,
            }
        }
    )


@pytest.mark.asyncio
async def test_registered_health_has_observation_and_rejects_unscoped_targets(registry):
    result = await registry.get_service_health("owner-a", "demo", "api")
    assert result["status"] == "ok"
    assert result["observed_at"].endswith("+00:00")
    assert result["component_version"] == "demo-1.0"

    with pytest.raises(DiagnosticError, match="环境"):
        await registry.get_service_health("owner-b", "demo", "api")
    with pytest.raises(DiagnosticError, match="服务"):
        await registry.get_service_health("owner-a", "demo", "arbitrary-url")


@pytest.mark.asyncio
async def test_logs_are_bounded_and_time_window_is_validated(registry):
    now = datetime.now(UTC)
    result = await registry.get_recent_logs(
        "owner-a", "demo", "api", now - timedelta(minutes=5), now, limit=200
    )
    assert result["status"] == "ok"
    assert result["logs"] == [{"message": "worker ready", "level": "INFO"}]
    assert result["truncated"] is False

    with pytest.raises(DiagnosticError, match="时间窗"):
        await registry.get_recent_logs(
            "owner-a", "demo", "api", now - timedelta(hours=2), now, limit=10
        )
    with pytest.raises(DiagnosticError, match="数量"):
        await registry.get_recent_logs("owner-a", "demo", "api", now, now, limit=201)


@pytest.mark.asyncio
async def test_mcp_server_contains_only_registered_read_tools(registry):
    server = build_mcp_server(registry, owner_id="owner-a")
    names = {tool.name for tool in await server.list_tools()}
    assert names == {
        "get_service_health",
        "get_queue_status",
        "get_worker_status",
        "check_database_connection",
        "get_recent_logs",
        "get_dependency_status",
    }
    assert not names & {"execute_sql", "run_shell", "restart_service", "fetch_url"}


@pytest.mark.asyncio
async def test_mcp_client_handshakes_checks_schema_and_blocks_write_tool(monkeypatch, registry):
    tool_list = await build_mcp_server(registry, owner_id="owner-a").list_tools()
    class FakeSession:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return None

        async def initialize(self):
            return None

        async def list_tools(self):
            return SimpleNamespace(
                tools=tool_list
            )

        async def call_tool(self, name, arguments):
            return CallToolResult(content=[], structuredContent={"status": "ok", "observed_at": "2026-11-22T00:00:00Z"})

    @asynccontextmanager
    async def fake_transport(url, *, http_client=None):
        yield object(), object(), lambda: None

    class FakeStack:
        def __init__(self):
            self.session = FakeSession()

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return None

    monkeypatch.setattr("techresearch.support.diagnostic_mcp.streamable_http_client", fake_transport)
    monkeypatch.setattr(
        "techresearch.support.diagnostic_mcp.ClientSession",
        lambda read, write, **kwargs: FakeSession(),
    )
    client = DiagnosticMCPClient("http://diagnostic.test/mcp")
    assert len(await client.connect()) == 6
    assert await client.call("get_worker_status", {"environment_id": "demo"}) == {
        "status": "ok", "observed_at": "2026-11-22T00:00:00Z"
    }
    with pytest.raises(DiagnosticError, match="只允许"):
        await client.call("run_shell", {})
    await client.aclose()


@pytest.fixture
async def protocol_client(monkeypatch, registry):
    """Deterministic protocol envelopes; this fixture never opens a network."""
    listed = await build_mcp_server(registry, owner_id="owner-a").list_tools()
    state = {"tools": listed, "closed": 0, "calls": 0, "result": CallToolResult(
        content=[], structuredContent={"status": "ok", "observed_at": "2026-11-22T00:00:00Z", "reachable": False},
    )}

    @asynccontextmanager
    async def transport(url, *, http_client=None):
        try:
            yield object(), object(), lambda: None
        finally:
            state["closed"] += 1

    class Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return None

        async def initialize(self):
            return None

        async def list_tools(self):
            return SimpleNamespace(tools=state["tools"])

        async def call_tool(self, name, arguments, **kwargs):
            state["calls"] += 1
            return state["result"]

    monkeypatch.setattr("techresearch.support.diagnostic_mcp.streamable_http_client", transport)
    monkeypatch.setattr("techresearch.support.diagnostic_mcp.ClientSession", lambda *args, **kwargs: Session())
    client = DiagnosticMCPClient("http://diagnostic.test/mcp")
    yield client, state
    await client.aclose()


async def test_b03_structured_observation_is_not_the_protocol_envelope(protocol_client):
    """TC-S3-02: the next model needs observed facts, not content wrappers."""
    client, state = protocol_client
    result = await client.call("get_worker_status", {"environment_id": "demo"})
    assert result == {"status": "ok", "observed_at": "2026-11-22T00:00:00Z", "reachable": False}
    assert state["calls"] == 1


async def test_b03_json_text_observation_fallback(protocol_client):
    client, state = protocol_client
    state["result"] = CallToolResult(content=[TextContent(type="text", text='{"status":"error","observed_at":"2026-11-22T00:00:00+00:00","error_code":"probe_unavailable"}')])
    result = await client.call("get_worker_status", {"environment_id": "demo"})
    assert result["status"] == "error" and result["error_code"] == "probe_unavailable"


@pytest.mark.parametrize("payload", [
    {}, {"status": "ok"}, {"status": "ok", "observed_at": "yesterday"},
    {"status": "ok", "observed_at": "2026-11-22T00:00:00"},
    {"status": "healthy", "observed_at": "2026-11-22T00:00:00Z"},
])
async def test_b03_invalid_observation_never_becomes_success(protocol_client, payload):
    client, state = protocol_client
    state["result"] = CallToolResult(content=[], structuredContent=payload)
    with pytest.raises(DiagnosticError) as captured:
        await client.call("get_worker_status", {"environment_id": "demo"})
    assert captured.value.code == "mcp_invalid_result"


async def test_b03_extra_server_tool_is_not_advertised(protocol_client):
    client, state = protocol_client
    state["tools"] = [*state["tools"], Tool(name="run_shell", inputSchema={"type": "object"})]
    assert await client.connect() == DiagnosticMCPClient.REQUIRED_TOOLS


@pytest.mark.parametrize("defect", ["missing_tool", "missing_argument", "wrong_type", "extra_required"])
async def test_b03_incompatible_tool_schema_closes_connection(protocol_client, defect):
    client, state = protocol_client
    rows = [row.model_copy(deep=True) for row in state["tools"]]
    target = next(row for row in rows if row.name == "get_worker_status")
    if defect == "missing_tool":
        rows.remove(target)
    elif defect == "missing_argument":
        target.inputSchema["properties"].pop("environment_id")
    elif defect == "wrong_type":
        target.inputSchema["properties"]["environment_id"]["type"] = "integer"
    else:
        target.inputSchema["required"].append("shell_command")
    state["tools"] = rows
    with pytest.raises(DiagnosticError) as captured:
        await client.connect()
    assert captured.value.code == "mcp_schema_mismatch"
    assert client.session is None and state["closed"] == 1


@pytest.mark.parametrize("text", ["not json", "[]", "null"])
async def test_b03_non_object_text_result_is_rejected(protocol_client, text):
    client, state = protocol_client
    state["result"] = CallToolResult(content=[TextContent(type="text", text=text)])
    with pytest.raises(DiagnosticError) as captured:
        await client.call("get_worker_status", {"environment_id": "demo"})
    assert captured.value.code == "mcp_invalid_result"
