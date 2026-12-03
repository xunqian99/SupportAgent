"""Bind a run's confirmed scope to operator-owned read-only MCP credentials."""

import asyncio
import json
from copy import deepcopy
from datetime import UTC, datetime
from uuid import uuid4

import httpx
from pydantic import ValidationError

from .context import ContextError, ContextTimeRange, EnvironmentCatalog
from .diagnostic_contracts import TOOL_ARGUMENTS, LogsInput, tool_schemas
from .diagnostic_mcp import DiagnosticError, DiagnosticMCPClient
from .diagnostic_metadata import SERVICE_TOOLS
from .errors import CallLimitExceeded
from .events import EventConflict, SupportEventStore
from .leases import bound_probe_time


class ScopedDiagnosticTools:
    handles_call_budget = True

    def __init__(self, sessions, claim, context, *, settings_loader, client_factory=None, timeout_seconds=10):
        from .calls import SupportCallBudget
        from .dispatch import CallDispatcher
        from .runtime import SupportRunRuntime

        self.sessions, self.claim, self.context = sessions, claim, deepcopy(context)
        self.settings_loader = settings_loader
        self.client_factory = client_factory or DiagnosticMCPClient
        self.timeout_seconds = timeout_seconds
        self.dispatcher = CallDispatcher(SupportCallBudget(SupportRunRuntime(sessions)), claim)

    def bind_dispatch(self, dispatcher):
        if dispatcher.claim != self.claim:
            raise EventConflict("诊断调用预算归属不一致")
        self.dispatcher = dispatcher

    def _connection(self, config):
        return next((row for row in config.support_mcp_connections if row.environment_id == self.context.get("environment_id")), None)

    @property
    def allowed_tools(self):
        return set(DiagnosticMCPClient.REQUIRED_TOOLS) if self._connection(self.settings_loader()) else set()

    @property
    def schemas(self):
        config = self.settings_loader()
        catalog = EnvironmentCatalog(config.support_environments)
        catalog.validate(self.claim.owner_id, self.context)
        visible = next((row for row in catalog.visible(self.claim.owner_id)
                        if row["id"] == self.context.get("environment_id")), None)
        services = ([self.context["service_id"]] if self.context.get("service_id")
                    else visible["service_ids"] if visible else [])
        schemas = {name: schema for name, schema in tool_schemas().items() if name in self.allowed_tools}
        for schema in schemas.values():
            if "service_id" in schema.get("properties", {}):
                schema["properties"]["service_id"]["enum"] = services
        return schemas

    @property
    def coverage_metadata(self):
        config = self.settings_loader()
        catalog = EnvironmentCatalog(config.support_environments)
        metadata = catalog.coverage_metadata(self.claim.owner_id, self.context)
        if metadata is None:
            return None
        allowed = DiagnosticMCPClient.REQUIRED_TOOLS if self._connection(config) is not None else set()
        try:
            window_confirmed = self.context.get("time_range") is not None and bool(
                ContextTimeRange.model_validate(self.context["time_range"]))
        except (ValidationError, ValueError):
            window_confirmed = False
        capabilities = []
        for capability in metadata["capabilities"]:
            reason = None
            if capability["tool_name"] not in allowed:
                reason = "tool_not_allowed"
            elif (capability["tool_name"] in SERVICE_TOOLS and self.context.get("service_id")
                  and capability["subject"] != self.context["service_id"]):
                reason = "service_scope"
            elif capability["tool_name"] == "get_recent_logs" and not window_confirmed:
                reason = "time_scope"
            capabilities.append({**capability, "available": reason is None, "unavailable_reason": reason})
        return {**metadata, "environment_id": self.context["environment_id"], "capabilities": capabilities}

    def _arguments(self, name, arguments):
        if name not in TOOL_ARGUMENTS:
            raise DiagnosticError("mcp_tool_forbidden", "只允许登记的只读诊断工具")
        try:
            model = TOOL_ARGUMENTS[name].model_validate_json(json.dumps(arguments, allow_nan=False))
        except (ValidationError, ValueError, TypeError) as exc:
            raise DiagnosticError("mcp_invalid_arguments", "诊断工具参数不符合只读契约") from exc
        if not self.context.get("environment_id") or model.environment_id != self.context["environment_id"]:
            raise DiagnosticError("mcp_scope_mismatch", "诊断环境必须与本轮已确认条件一致")
        if hasattr(model, "service_id") and self.context.get("service_id") and model.service_id != self.context["service_id"]:
            raise DiagnosticError("mcp_scope_mismatch", "诊断服务必须与本轮已确认条件一致")
        if isinstance(model, LogsInput):
            window = self.context.get("time_range")
            if not window:
                raise DiagnosticError("mcp_scope_unconfirmed", "查询日志前需要确认时间窗")
            confirmed = ContextTimeRange.model_validate(window)
            if not confirmed.since <= model.since < model.until <= confirmed.until:
                raise DiagnosticError("mcp_scope_mismatch", "日志查询不能超出本轮已确认时间窗")
        return model.model_dump(mode="json")

    def _before_attempt(self, arguments):
        config = self.settings_loader()
        catalog = EnvironmentCatalog(config.support_environments)
        catalog.validate(self.claim.owner_id, self.context)
        try:
            catalog.validate(self.claim.owner_id, {
                "environment_id": arguments["environment_id"],
                **({"service_id": arguments["service_id"]} if "service_id" in arguments else {}),
            })
        except ContextError as exc:
            # Only the already authorized environment's model-supplied service
            # is an argument error. The context/owner check above stays fatal.
            if exc.code != "invalid_context" or arguments["environment_id"] != self.context.get("environment_id"):
                raise
            raise DiagnosticError("mcp_scope_mismatch", "诊断服务必须属于已确认环境的登记服务") from exc
        with self.sessions.begin() as session:
            bound_probe_time(session, 2000)
            run = SupportEventStore(self.sessions)._owned_run(session, self.claim.owner_id, self.claim.run_id, self.claim.attempt, self.claim.lease_token)
            if run.status != "running":
                raise EventConflict("诊断调用需要活动运行")
        connection = self._connection(config)
        if connection is None:
            raise DiagnosticError("mcp_not_configured", "当前环境尚未配置只读诊断连接")
        return connection

    async def _attempt(self, connection, name, arguments, operation_key):
        async with asyncio.timeout(self.timeout_seconds):
            async with httpx.AsyncClient(
                headers={"Authorization": f"Bearer {connection.token.get_secret_value()}"},
                timeout=httpx.Timeout(self.timeout_seconds, connect=min(3, self.timeout_seconds)),
                follow_redirects=False, trust_env=False,
            ) as http:
                client = self.client_factory(str(connection.url), http_client=http, timeout_seconds=self.timeout_seconds)
                try:
                    await client.connect()
                    current = await self.dispatcher.db(self._before_attempt, arguments)
                    if str(current.url) != str(connection.url) or current.token != connection.token:
                        raise DiagnosticError("mcp_configuration_changed", "诊断连接配置已变化", retryable=True)

                    async def invoke():
                        result = await client.call(name, arguments)
                        if result.get("environment_id", arguments["environment_id"]) != arguments["environment_id"]:
                            raise DiagnosticError("mcp_invalid_result", "诊断观察的环境与请求不一致")
                        return self._redact(result, connection.token.get_secret_value())

                    return await self.dispatcher.invoke("mcp", operation_key,
                        {"tool": name, "arguments": arguments, "scope": self.context, "url": str(connection.url)}, invoke)
                finally:
                    await client.aclose()

    async def call(self, name, arguments):
        return await self.call_bounded(name, arguments, max_attempts=2)

    @staticmethod
    def _redact(value, credential):
        if isinstance(value, str):
            return value.replace(credential, "[redacted]")
        if isinstance(value, list):
            return [ScopedDiagnosticTools._redact(item, credential) for item in value]
        if isinstance(value, dict):
            secret_keys = {"password", "passwd", "pwd", "token", "secret", "api_key", "authorization"}
            return {
                key: "[redacted]" if key.lower() in secret_keys else ScopedDiagnosticTools._redact(item, credential)
                for key, item in value.items()
            }
        return value

    async def call_bounded(self, name, arguments, *, max_attempts, operation_key=None):
        if type(max_attempts) is not int or max_attempts < 1:
            raise DiagnosticError("tool_budget_exceeded", "没有剩余诊断尝试额度")
        arguments = self._arguments(name, arguments)
        operation_key = operation_key or "mcp:" + uuid4().hex
        for attempt in range(1, min(2, max_attempts) + 1):
            usage = await self.dispatcher.snapshot()
            if usage["tool_calls"] >= usage["max_tool_calls"]:
                raise CallLimitExceeded("tool_budget_exceeded")
            connection = await self.dispatcher.db(self._before_attempt, arguments)
            try:
                result = await self._attempt(connection, name, arguments, operation_key)
                return {**result, "environment_id": arguments["environment_id"], "attempts": attempt}
            except (DiagnosticError, TimeoutError) as exc:
                retryable = isinstance(exc, TimeoutError) or exc.retryable
                if retryable and attempt < min(2, max_attempts):
                    continue
                return {
                    "status": "error", "observed_at": datetime.now(UTC).isoformat(),
                    "environment_id": arguments["environment_id"], "attempts": attempt,
                    "error_code": "mcp_unavailable" if isinstance(exc, TimeoutError) else exc.code,
                    "message": "诊断工具不可用；请依据其他证据说明缺口。",
                }
