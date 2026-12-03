"""Historical TEST-ONLY scripted protocol; never real F00-F04 or task quality."""

import httpx
import pytest
from fastapi.testclient import TestClient

from techresearch.support.diagnostic_mcp import DiagnosticMCPClient

from .supportlab_protocol_fixture import CONTROL_TOKEN, MCP_TOKEN, create_supportlab_app


@pytest.mark.parametrize("scenario", ["F00", "F01", "F02", "F03", "F04"])
def test_each_fault_scenario_has_control_verify_and_reset(scenario):
    app = create_supportlab_app()
    with TestClient(app) as client:
        headers = {"X-Supportlab-Control-Token": CONTROL_TOKEN}
        assert client.post("/control/setup", headers=headers, json={"scenario": scenario}).status_code == 200
        assert client.get("/control/verify", headers=headers, params={"scenario": scenario}).json()["ok"]
        assert client.post("/control/reset", headers=headers).json()["scenario"] == "F00"


def test_control_plane_is_token_protected_and_resettable():
    app = create_supportlab_app()
    with TestClient(app) as client:
        assert client.post("/control/setup", json={"scenario": "F01"}).status_code == 401
        headers = {"X-Supportlab-Control-Token": CONTROL_TOKEN}
        setup = client.post("/control/setup", headers=headers, json={"scenario": "F01"})
        assert setup.status_code == 200
        assert client.get("/control/verify", headers=headers, params={"scenario": "F01"}).json()["ok"]
        reset = client.post("/control/reset", headers=headers)
        assert reset.status_code == 200
        assert client.get("/control/verify", headers=headers, params={"scenario": "F00"}).json()["ok"]


def test_b03_mcp_credential_is_separate_from_fault_control(monkeypatch):
    """TC-S3-03/06: an Agent's read-only credential cannot inject faults."""
    from . import supportlab_protocol_fixture as supportlab_app

    monkeypatch.setattr(supportlab_app, "MCP_TOKEN", "test-read-only-credential", raising=False)
    request = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
        "protocolVersion": "2025-03-26", "capabilities": {},
        "clientInfo": {"name": "test", "version": "1"},
    }}
    with TestClient(create_supportlab_app(), base_url="http://localhost") as client:
        accepted = client.post("/mcp", json=request, headers={
            "Authorization": "Bearer test-read-only-credential", "Accept": "application/json, text/event-stream",
        })
        assert accepted.status_code == 200
        assert client.post("/control/setup", json={"scenario": "F01"}, headers={
            "Authorization": "Bearer test-read-only-credential",
        }).status_code == 401


def test_b03_control_credential_cannot_authenticate_mcp():
    with TestClient(create_supportlab_app(), base_url="http://localhost") as client:
        response = client.post("/mcp", headers={"X-Supportlab-Control-Token": CONTROL_TOKEN, "Accept": "application/json, text/event-stream"}, json={
            "jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
                "protocolVersion": "2025-03-26", "capabilities": {},
                "clientInfo": {"name": "test", "version": "1"},
            },
        })
        assert response.status_code == 401


@pytest.mark.parametrize("token", ["", CONTROL_TOKEN])
def test_b03_mcp_server_rejects_empty_or_shared_control_credentials(monkeypatch, token):
    from . import supportlab_protocol_fixture as supportlab_app

    monkeypatch.setattr(supportlab_app, "MCP_TOKEN", token)
    with pytest.raises(ValueError, match="MCP"):
        create_supportlab_app()


@pytest.mark.asyncio
async def test_streamable_http_mcp_observes_fault_without_fault_oracle():
    app = create_supportlab_app()
    transport = httpx.ASGITransport(app=app)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://localhost",
            headers={"Authorization": f"Bearer {MCP_TOKEN}"},
        ) as http_client:
            control = await http_client.post("/control/setup", json={"scenario": "F01"}, headers={"X-Supportlab-Control-Token": CONTROL_TOKEN})
            assert control.status_code == 200
            mcp = DiagnosticMCPClient("http://localhost/mcp", http_client=http_client)
            tools = await mcp.connect()
            assert DiagnosticMCPClient.REQUIRED_TOOLS <= tools
            result = await mcp.call("get_worker_status", {"environment_id": "supportlab"})
            serialized = str(result)
            assert "fault_id" not in serialized
            assert "oracle" not in serialized
            assert result["reachable"] is False
            await mcp.aclose()


def test_supportlab_compose_is_separate_from_agent_services():
    from pathlib import Path

    compose = Path("lab/compose.yaml").read_text(encoding="utf-8")
    for service in ("supportlab-api", "supportlab-worker", "supportlab-redis", "supportlab-postgres", "supportlab-downstream"):
        assert service in compose
    assert "\n  techresearch:" not in compose


def test_historical_protocol_control_verifies_without_exposing_fixture_token(monkeypatch, capsys):
    from argparse import Namespace

    from . import supportlab_protocol_fixture as protocol

    class Response:
        def raise_for_status(self):
            return None

        def json(self):
            return {"environment_id": "supportlab", "scenario": "F01", "ok": True}

    class FakeClient:
        def __init__(self, **kwargs):
            assert kwargs["headers"]["X-Supportlab-Control-Token"] == "secret"

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return None

        def get(self, path, params):
            assert path == "/control/verify"
            assert params == {"scenario": "F01"}
            return Response()

    monkeypatch.setattr(protocol.httpx, "Client", FakeClient)
    protocol.protocol_control(
        Namespace(action="verify", scenario="F01", base_url="http://lab", token="secret")
    )
    output = capsys.readouterr().out
    assert '"ok": true' in output
    assert "secret" not in output
