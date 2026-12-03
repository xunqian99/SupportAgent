"""Real TCP MCP test process with explicitly scripted, read-only probes.

No real model, production environment, fault controls or broker are involved.
Credentials are random test-only values supplied through the child environment.
"""

import argparse
import asyncio
import json
import os
from contextlib import asynccontextmanager
from pathlib import Path

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse
from mcp.server.transport_security import TransportSecuritySettings

from techresearch.support.diagnostic_mcp import DiagnosticRegistry, build_mcp_server


def main(args):
    state_path, requests_path, ready_path = map(Path, (args.state, args.requests, args.ready))
    token = os.environ["SUPPORT_TEST_MCP_TOKEN"]

    async def worker():
        state = json.loads(state_path.read_text(encoding="utf-8"))
        await asyncio.sleep(state.get("delay", 0))
        return {"reachable": state["reachable"], "fixture": "scripted-read-only-probe"}

    async def reachable():
        return {"reachable": True}

    async def worker_health(name):
        return await worker()

    async def api_health(name):
        return {"reachable": True}

    async def queue():
        return {"depth": 0}

    async def logs(*args):
        return {"logs": []}

    registry = DiagnosticRegistry({"demo": {
        "owners": {"fixture-service-principal"},
        "worker": worker, "database": reachable,
        "services": {"worker": worker_health, "api": api_health},
        "queues": {"default": queue},
        "logs": {"worker": logs},
        "dependencies": {"downstream": reachable},
    }})
    mcp = build_mcp_server(registry, owner_id="fixture-service-principal", transport_security=TransportSecuritySettings(allowed_hosts=["127.0.0.1:*", "localhost:*"]))
    transport = mcp.streamable_http_app()

    @asynccontextmanager
    async def lifespan(app):
        async with transport.router.lifespan_context(transport):
            yield

    app = FastAPI(lifespan=lifespan)

    @app.middleware("http")
    async def authenticate(request: Request, call_next):
        if request.url.path.startswith("/mcp"):
            body = await request.body()
            if body:
                payload = json.loads(body)
                with requests_path.open("a", encoding="utf-8") as stream:
                    stream.write(json.dumps({"method": payload.get("method")}) + "\n")
            if request.headers.get("Authorization") != f"Bearer {token}":
                return JSONResponse({"detail": "read-only credential required"}, status_code=401)
            state = json.loads(state_path.read_text(encoding="utf-8"))
            if body and payload.get("method") == "tools/call" and state.get("disconnect_once"):
                state["disconnect_once"] = False
                state_path.write_text(json.dumps(state), encoding="utf-8")

                async def broken_stream():
                    yield b"data: "
                    raise RuntimeError("intentional test-only HTTP stream interruption")

                return StreamingResponse(broken_stream(), media_type="text/event-stream")
        return await call_next(request)

    @app.get("/health")
    def health():
        return {"scope": "real TCP MCP, scripted probes"}

    app.mount("/", transport)

    class Server(uvicorn.Server):
        async def startup(self, sockets=None):
            await super().startup(sockets=sockets)
            port = self.servers[0].sockets[0].getsockname()[1]
            ready_path.write_text(json.dumps({"url": f"http://127.0.0.1:{port}/mcp"}), encoding="utf-8")

    Server(uvicorn.Config(app, host="127.0.0.1", port=0, log_level="warning", access_log=False)).run()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--state", required=True)
    parser.add_argument("--requests", required=True)
    parser.add_argument("--ready", required=True)
    main(parser.parse_args())
