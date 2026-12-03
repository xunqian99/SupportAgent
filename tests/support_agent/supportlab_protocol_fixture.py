"""TEST-ONLY scripted state and control transport; never real diagnostic evidence.

The control endpoints are for the demonstrator only and are protected by a
separate token.  The mounted MCP server receives observations from registered
callbacks and never receives the scenario label or the control oracle.
"""

from __future__ import annotations

import json
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import httpx
from fastapi import FastAPI, Header, HTTPException, Query
from fastapi.responses import JSONResponse
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import BaseModel, Field

from techresearch.support.diagnostic_mcp import DiagnosticRegistry, build_mcp_server

CONTROL_TOKEN = "fixture-control-token"
MCP_TOKEN = "fixture-read-only-token"
ENVIRONMENT_ID = "supportlab"
OWNER_ID = "demo-owner"


@dataclass
class LabState:
    scenario: str = "F00"
    logs: list[dict[str, Any]] = field(default_factory=list)

    @property
    def faults(self) -> set[str]:
        return set() if self.scenario == "F00" else {self.scenario}

    def reset(self) -> None:
        self.scenario = "F00"
        self.logs.clear()
        self.logs.append(self._log("supportlab ready"))

    def setup(self, scenario: str) -> None:
        if scenario not in {"F00", "F01", "F02", "F03", "F04"}:
            raise ValueError("scenario 必须是 F00 到 F04")
        self.scenario = scenario
        self.logs.append(self._log("supportlab scenario applied"))

    @staticmethod
    def _log(message: str, level: str = "INFO") -> dict[str, Any]:
        return {"observed_at": datetime.now(UTC).isoformat(), "level": level, "message": message}

    def service(self, service_id: str) -> dict[str, Any]:
        if service_id == "worker":
            return {"status": "error", "reachable": False} if "F01" in self.faults else {"reachable": True}
        if service_id == "redis":
            return {"status": "error", "reachable": False} if "F02" in self.faults else {"reachable": True}
        if service_id == "api":
            return {"status": "error", "reachable": False} if "F03" in self.faults else {"reachable": True}
        return {"reachable": True}

    def queue(self) -> dict[str, Any]:
        if "F02" in self.faults:
            return {"status": "error", "reachable": False}
        return {"depth": 1 if "F01" in self.faults else 0, "reachable": True}

    def worker(self) -> dict[str, Any]:
        if "F02" in self.faults:
            return {"status": "error", "reachable": False, "queues": []}
        if "F01" in self.faults:
            return {"reachable": False, "queues": ["default"]}
        return {"reachable": True, "queues": ["default"]}

    def database(self) -> dict[str, Any]:
        return {"status": "error", "reachable": False} if "F03" in self.faults else {"reachable": True, "latency_ms": 3}

    def logs_for(self, service_id: str, since: datetime, until: datetime) -> dict[str, Any]:
        del service_id
        rows = []
        for row in self.logs:
            observed = datetime.fromisoformat(row["observed_at"])
            if since <= observed <= until:
                rows.append(row)
        return {"logs": rows}

    def dependency(self, dependency_id: str) -> dict[str, Any]:
        if dependency_id != "downstream":
            return {"reachable": True}
        if "F04" in self.faults:
            return {"status": "error", "reachable": False, "latency_ms": 5000}
        return {"reachable": True, "latency_ms": 4}


class ScenarioInput(BaseModel):
    scenario: str = Field(pattern=r"^F0[0-4]$")


def _registry(state: LabState) -> DiagnosticRegistry:
    async def service(service_id):
        value = state.service(service_id)
        value.pop("status", None)
        return value

    async def queue():
        value = state.queue()
        value.pop("status", None)
        return value

    async def worker():
        value = state.worker()
        value.pop("status", None)
        return value

    async def database():
        value = state.database()
        value.pop("status", None)
        return value

    async def logs(service_id, since, until):
        return state.logs_for(service_id, since, until)

    async def dependency():
        value = state.dependency("downstream")
        value.pop("status", None)
        return value

    return DiagnosticRegistry({ENVIRONMENT_ID: {"owners": {OWNER_ID},
        "services": {name: service for name in ("api", "worker", "redis")},
        "queues": {"default": queue}, "worker": worker, "database": database,
        "logs": {"api": logs, "worker": logs}, "dependencies": {"downstream": dependency}}})


def create_supportlab_app(state: LabState | None = None) -> FastAPI:
    if not MCP_TOKEN.strip() or MCP_TOKEN == CONTROL_TOKEN:
        raise ValueError("MCP 凭据必须非空且独立于故障控制凭据")
    state = state or LabState()
    state.reset()
    registry = _registry(state)
    mcp = build_mcp_server(
        registry,
        owner_id=OWNER_ID,
        transport_security=TransportSecuritySettings(
            allowed_hosts=[
                "localhost",
                "localhost:*",
                "127.0.0.1",
                "127.0.0.1:*",
                "supportlab.test",
                "supportlab.test:*",
            ],
        ),
    )
    mcp_app = mcp.streamable_http_app()

    @asynccontextmanager
    async def lifespan(_app):
        async with mcp_app.router.lifespan_context(mcp_app):
            yield

    app = FastAPI(title="SupportAgent isolated supportlab", lifespan=lifespan)
    app.state.lab_state = state

    @app.middleware("http")
    async def protect_mcp(request, call_next):
        if request.url.path.startswith("/mcp") and request.headers.get("Authorization") != f"Bearer {MCP_TOKEN}":
            return JSONResponse({"detail": "supportlab MCP token required"}, status_code=401)
        return await call_next(request)

    @app.get("/health")
    def health():
        return {"status": "ok", "environment_id": ENVIRONMENT_ID}

    def require_control(token: str | None):
        if token != CONTROL_TOKEN:
            raise HTTPException(status_code=401, detail="supportlab control token required")

    @app.post("/control/setup")
    def setup(body: ScenarioInput, x_supportlab_control_token: str | None = Header(default=None)):
        require_control(x_supportlab_control_token)
        state.setup(body.scenario)
        return {"environment_id": ENVIRONMENT_ID, "status": "ready", "scenario": body.scenario}

    @app.get("/control/verify")
    def verify(
        scenario: str = Query(pattern=r"^F0[0-4]$"),
        x_supportlab_control_token: str | None = Header(default=None),
    ):
        require_control(x_supportlab_control_token)
        expected = {
            "F00": state.scenario == "F00",
            "F01": state.scenario == "F01" and not state.worker()["reachable"],
            "F02": state.scenario == "F02" and not state.queue()["reachable"],
            "F03": state.scenario == "F03" and not state.database()["reachable"],
            "F04": state.scenario == "F04" and not state.dependency("downstream")["reachable"],
        }[scenario]
        return {"environment_id": ENVIRONMENT_ID, "scenario": scenario, "ok": expected}

    @app.post("/control/reset")
    def reset(x_supportlab_control_token: str | None = Header(default=None)):
        require_control(x_supportlab_control_token)
        state.reset()
        return {"environment_id": ENVIRONMENT_ID, "scenario": "F00", "status": "ready"}

    # FastMCP's ASGI app already exposes the `/mcp` route. Mounting it at `/`
    # avoids producing the accidental `/mcp/mcp` path.
    app.mount("/", mcp_app)
    return app



def protocol_control(args):
    """Run an authenticated supportlab setup/verify/reset command."""
    base_url = args.base_url.rstrip("/")
    headers = {"X-Supportlab-Control-Token": args.token}
    try:
        with httpx.Client(base_url=base_url, headers=headers, timeout=10) as client:
            if args.action == "setup":
                response = client.post("/control/setup", json={"scenario": args.scenario})
                response.raise_for_status()
                result = response.json()
            elif args.action == "reset":
                response = client.post("/control/reset")
                response.raise_for_status()
                result = response.json()
            else:
                scenarios = [args.scenario] if args.scenario != "all" else [f"F0{i}" for i in range(5)]
                results = []
                for scenario in scenarios:
                    response = client.get("/control/verify", params={"scenario": scenario})
                    response.raise_for_status()
                    results.append(response.json())
                result = results[0] if len(results) == 1 else {"results": results}
                if not any(item.get("ok") for item in results):
                    raise RuntimeError("supportlab verify 未通过")
    except httpx.HTTPError as exc:
        raise RuntimeError("supportlab 控制端不可用") from exc
    print(json.dumps(result, ensure_ascii=False, indent=2))
