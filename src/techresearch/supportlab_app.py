"""Read-only MCP factory backed by actual registered supportlab observations."""

import os
import secrets
import sys
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from mcp.server.transport_security import TransportSecuritySettings

from .support.diagnostic_mcp import build_mcp_server
from .supportlab_config import SupportLabProbeSettings


def create_mcp_app(*, config=None, probes=None):
    forbidden = {"SUPPORTLAB_CONTROL_TOKEN", "SUPPORTLAB_DATABASE_URL", "SUPPORTLAB_BROKER_URL",
                 "SUPPORTLAB_DOWNSTREAM_URL", "SUPPORTLAB_PROBE_DATABASE_PASSWORD"}
    if any(os.environ.get(key) for key in forbidden):
        raise ValueError("MCP进程不能加载业务写库或故障控制配置")
    config = config or SupportLabProbeSettings()
    if probes is None:
        if sys.platform != "linux":
            raise ValueError("真实MCP探针需在Linux容器运行；本机测试请显式注入适配器")
        from .supportlab_probes import SupportLabProbes

        probes = SupportLabProbes(config)
    mcp = build_mcp_server(probes.registry(), owner_id=config.owner_id,
                           transport_security=TransportSecuritySettings(allowed_hosts=config.allowed_hosts))
    transport = mcp.streamable_http_app()

    @asynccontextmanager
    async def lifespan(app):
        async with transport.router.lifespan_context(transport):
            try:
                yield
            finally:
                await probes.aclose()

    app = FastAPI(title="Supportlab read-only MCP", lifespan=lifespan)

    @app.middleware("http")
    async def boundary(request, call_next):
        if request.url.path not in {"/health", "/mcp", "/mcp/"}:
            return JSONResponse({"detail": "Not Found"}, status_code=404)
        if request.url.path.startswith("/mcp"):
            supplied = request.headers.get("Authorization", "").encode("utf-8")
            expected = ("Bearer " + config.mcp_token.get_secret_value()).encode("utf-8")
            if not secrets.compare_digest(supplied, expected):
                return JSONResponse({"detail": "read-only MCP credential required"}, status_code=401)
        return await call_next(request)

    @app.get("/health")
    def health():
        return {"status": "alive", "service": "supportlab-mcp"}

    app.mount("/", transport)
    return app
