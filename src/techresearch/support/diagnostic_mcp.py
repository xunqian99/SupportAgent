"""Bounded, read-only diagnostic tools exposed through MCP.

The registry owns every probe target. Tool callers can select an environment and
registered identifier, but cannot provide arbitrary URLs, SQL, shell commands or
credentials.
"""

import asyncio
import inspect
import json
import math
from contextlib import AsyncExitStack
from datetime import UTC, datetime, timedelta
from typing import Any

import anyio
import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from mcp.shared.exceptions import McpError

from .diagnostic_contracts import TOOL_ARGUMENTS, tool_schemas


class DiagnosticError(ValueError):
    """A diagnostic request is outside the registered read-only scope."""

    def __init__(self, code: str, message: str, *, retryable: bool = False):
        super().__init__(message)
        self.code = code
        self.retryable = retryable


def _now() -> datetime:
    return datetime.now(UTC)


_MAX_RESULT_BYTES = 64 * 1024
_MAX_JSON_DEPTH = 64
_RESERVED_FIELDS = frozenset({"status", "observed_at", "error_code", "message"})
_PROBE_MESSAGES = {
    "probe_timeout": "诊断探针超时",
    "probe_unavailable": "诊断探针暂不可用",
    "probe_contract_error": "诊断探针结果不符合只读契约",
    "probe_failed": "诊断探针执行失败",
}


def _json_size(payload: dict[str, Any]) -> int:
    """Validate strict JSON iteratively and count its complete UTF-8 encoding.

    Counting uses the standard encoder's default punctuation, so the bound also
    holds when a transport uses compact JSON. Stop once the result is oversized;
    neither a huge string nor an arbitrarily wide container needs serialization.
    """
    size = 0
    ancestors: set[int] = set()
    pending = [(payload, 0, False)]
    while pending:
        value, depth, leaving = pending.pop()
        kind = type(value)
        if leaving:
            ancestors.remove(id(value))
            continue
        if kind in {dict, list}:
            if depth > _MAX_JSON_DEPTH or id(value) in ancestors:
                raise ValueError("Invalid JSON structure")
            ancestors.add(id(value))
            size += 2 + max(0, len(value) - 1) * 2
            if size > _MAX_RESULT_BYTES:
                return size
            pending.append((value, depth, True))
            if kind is dict:
                for key, item in reversed(value.items()):
                    if type(key) is not str:
                        raise ValueError("Invalid JSON key")
                    if len(key) > _MAX_RESULT_BYTES:
                        return _MAX_RESULT_BYTES + 1
                    size += len(json.dumps(key, ensure_ascii=False).encode("utf-8")) + 2
                    if size > _MAX_RESULT_BYTES:
                        return size
                    pending.append((item, depth + 1, False))
            else:
                pending.extend((item, depth + 1, False) for item in reversed(value))
        elif kind is str:
            if len(value) > _MAX_RESULT_BYTES:
                return _MAX_RESULT_BYTES + 1
            size += len(json.dumps(value, ensure_ascii=False).encode("utf-8"))
        elif value is None or kind in {bool, int, float}:
            size += len(json.dumps(value, allow_nan=False))
        else:
            raise ValueError("Invalid JSON value")
        if size > _MAX_RESULT_BYTES:
            return size
    return size


class DiagnosticRegistry:
    """Execute only probes registered by the operator for each environment."""

    def __init__(self, environments: dict[str, dict[str, Any]], *, probe_timeout_seconds=5.0):
        if (
            type(probe_timeout_seconds) not in {int, float}
            or not 0 < probe_timeout_seconds <= 10
            or not math.isfinite(probe_timeout_seconds)
        ):
            raise ValueError("诊断探针预算必须大于0且不超过10秒")
        self.environments = environments
        self.probe_timeout_seconds = float(probe_timeout_seconds)

    def _environment(self, owner_id: str, environment_id: str) -> dict[str, Any]:
        environment = self.environments.get(environment_id)
        if environment is None or owner_id not in set(environment.get("owners", set())):
            raise DiagnosticError("environment_forbidden", "环境不存在或当前用户无权诊断")
        return environment

    @staticmethod
    def _ok(payload: dict[str, Any]) -> dict[str, Any]:
        return {"status": "ok", "observed_at": _now().isoformat(), **payload}

    @staticmethod
    def _error(code: str) -> dict[str, Any]:
        if type(code) is not str or code not in _PROBE_MESSAGES:
            code = "probe_failed"
        return {
            "status": "error",
            "observed_at": _now().isoformat(),
            "error_code": code,
            "message": _PROBE_MESSAGES[code],
        }

    @classmethod
    def _logs(cls, payload: dict[str, Any], limit: int) -> dict[str, Any]:
        logs = payload.get("logs", [])
        truncated = payload.get("truncated", False)
        if type(logs) is not list or type(truncated) is not bool:
            raise ValueError("Invalid log result")
        result = cls._ok({**payload, "logs": [], "truncated": truncated or len(logs) > limit})
        if _json_size(result) > _MAX_RESULT_BYTES:
            raise ValueError("Oversized log metadata")
        for item in logs[:limit]:
            result["logs"].append(item)
            if _json_size(result) > _MAX_RESULT_BYTES:
                result["logs"].pop()
                result["truncated"] = True
                break
        return result

    async def _probe(self, callback, *args, log_limit: int | None = None) -> dict[str, Any]:
        if not (
            inspect.iscoroutinefunction(callback)
            or (callable(callback) and inspect.iscoroutinefunction(callback.__call__))
        ):
            return self._error("probe_contract_error")
        try:
            timeout = asyncio.timeout(self.probe_timeout_seconds)
            async with timeout:
                value = await callback(*args)
                try:
                    if type(value) is not dict or _RESERVED_FIELDS.intersection(value):
                        raise ValueError("Invalid probe result")
                    result = self._ok(value) if log_limit is None else self._logs(value, log_limit)
                    if _json_size(result) > _MAX_RESULT_BYTES:
                        raise ValueError("Oversized probe result")
                except (ValueError, TypeError, RecursionError, OverflowError):
                    return self._error("probe_contract_error")
            return self._error("probe_timeout") if timeout.expired() else result
        except TimeoutError:
            return self._error("probe_timeout")
        except DiagnosticError as exc:
            return self._error(exc.code)
        except Exception:  # cancellation and other BaseExceptions propagate
            return self._error("probe_failed")

    async def get_service_health(self, owner_id: str, environment_id: str, service_id: str):
        environment = self._environment(owner_id, environment_id)
        callback = environment.get("services", {}).get(service_id)
        if callback is None:
            raise DiagnosticError("service_not_registered", "服务不在环境登记范围内")
        return await self._probe(callback, service_id)

    async def get_queue_status(self, owner_id: str, environment_id: str, queue_name: str):
        environment = self._environment(owner_id, environment_id)
        callback = environment.get("queues", {}).get(queue_name)
        if callback is None:
            raise DiagnosticError("queue_not_registered", "队列不在环境登记范围内")
        return await self._probe(callback)

    async def get_worker_status(self, owner_id: str, environment_id: str):
        environment = self._environment(owner_id, environment_id)
        callback = environment.get("worker")
        if callback is None:
            raise DiagnosticError("worker_not_registered", "环境没有登记 worker 探针")
        return await self._probe(callback)

    async def check_database_connection(self, owner_id: str, environment_id: str):
        environment = self._environment(owner_id, environment_id)
        callback = environment.get("database")
        if callback is None:
            raise DiagnosticError("database_not_registered", "环境没有登记数据库探针")
        return await self._probe(callback)

    async def get_recent_logs(
        self,
        owner_id: str,
        environment_id: str,
        service_id: str,
        since: datetime,
        until: datetime,
        limit: int = 50,
    ):
        if type(limit) is not int or limit < 1 or limit > 200:
            raise DiagnosticError("limit_exceeded", "日志数量必须在1到200之间")
        if since.tzinfo is None or until.tzinfo is None or until < since:
            raise DiagnosticError("invalid_time_window", "日志时间窗无效")
        if until - since > timedelta(hours=1):
            raise DiagnosticError("time_window_exceeded", "日志时间窗最多一小时")
        environment = self._environment(owner_id, environment_id)
        callback = environment.get("logs", {}).get(service_id)
        if callback is None:
            raise DiagnosticError("service_not_registered", "服务不在环境登记范围内")
        return await self._probe(callback, service_id, since, until, log_limit=limit)

    async def get_dependency_status(self, owner_id: str, environment_id: str, dependency_id: str):
        environment = self._environment(owner_id, environment_id)
        callback = environment.get("dependencies", {}).get(dependency_id)
        if callback is None:
            raise DiagnosticError("dependency_not_registered", "依赖不在环境登记范围内")
        return await self._probe(callback)


class _ReadOnlyDiagnosticMCP(FastMCP):
    async def call_tool(self, name, arguments):
        if not isinstance(name, str) or name not in TOOL_ARGUMENTS:
            raise DiagnosticError("mcp_tool_forbidden", "只允许登记的只读诊断工具")
        try:
            raw = json.dumps(arguments, ensure_ascii=False, allow_nan=False)
            if len(raw.encode("utf-8")) > 8192:
                raise ValueError
            TOOL_ARGUMENTS[name].model_validate_json(raw)
        except (ValueError, TypeError, UnicodeError, RecursionError):
            raise DiagnosticError("mcp_argument_error", "工具参数不符合固定只读契约") from None
        return await super().call_tool(name, arguments)


def build_mcp_server(
    registry: DiagnosticRegistry,
    *,
    owner_id: str,
    transport_security: TransportSecuritySettings | None = None,
) -> FastMCP:
    """Create a server whose credentials already scope it to one user."""

    server_kwargs = {
        "instructions": "只读诊断。所有目标必须来自登记环境，结果包含采样时间。",
        "stateless_http": True,
    }
    if transport_security is not None:
        server_kwargs["transport_security"] = transport_security
    server = _ReadOnlyDiagnosticMCP("supportagent-diagnostic", **server_kwargs)

    @server.tool()
    async def get_service_health(environment_id: str, service_id: str) -> dict:
        return await registry.get_service_health(owner_id, environment_id, service_id)

    @server.tool()
    async def get_queue_status(environment_id: str, queue_name: str) -> dict:
        return await registry.get_queue_status(owner_id, environment_id, queue_name)

    @server.tool()
    async def get_worker_status(environment_id: str) -> dict:
        return await registry.get_worker_status(owner_id, environment_id)

    @server.tool()
    async def check_database_connection(environment_id: str) -> dict:
        return await registry.check_database_connection(owner_id, environment_id)

    @server.tool()
    async def get_recent_logs(
        environment_id: str,
        service_id: str,
        since: str,
        until: str,
        limit: int = 50,
    ) -> dict:
        try:
            start = datetime.fromisoformat(since.replace("Z", "+00:00"))
            end = datetime.fromisoformat(until.replace("Z", "+00:00"))
        except ValueError as exc:
            raise DiagnosticError("invalid_time_window", "时间必须是 ISO-8601") from exc
        return await registry.get_recent_logs(owner_id, environment_id, service_id, start, end, limit)

    @server.tool()
    async def get_dependency_status(environment_id: str, dependency_id: str) -> dict:
        return await registry.get_dependency_status(owner_id, environment_id, dependency_id)

    return server


class DiagnosticMCPClient:
    """One MCP connection; the run binding owns bounded retries and budgets."""

    REQUIRED_TOOLS = {
        "get_service_health",
        "get_queue_status",
        "get_worker_status",
        "check_database_connection",
        "get_recent_logs",
        "get_dependency_status",
    }

    def __init__(self, url: str, *, http_client=None, timeout_seconds: float = 10):
        self.url = url
        self.http_client = http_client
        self._stack: AsyncExitStack | None = None
        self.session: ClientSession | None = None
        self.tools: set[str] = set()
        self.timeout_seconds = timeout_seconds

    @staticmethod
    def _connection_error(exc):
        errors = DiagnosticMCPClient._leaves(exc)
        for error in errors:
            if isinstance(error, httpx.HTTPStatusError) and error.response.status_code in {401, 403}:
                return DiagnosticError("mcp_unauthorized", "诊断 MCP 凭据无效或权限不足")
        transient = any(isinstance(error, (httpx.TransportError, TimeoutError, anyio.BrokenResourceError, anyio.ClosedResourceError, anyio.EndOfStream)) or (isinstance(error, McpError) and error.error.code in {-32000, -32001}) or (isinstance(error, httpx.HTTPStatusError) and error.response.status_code >= 500) for error in errors)
        return (
            DiagnosticError("mcp_unavailable", "诊断 MCP 连接失败或超时", retryable=True)
            if transient else DiagnosticError("mcp_protocol_error", "诊断 MCP 协议响应无效")
        )

    @staticmethod
    def _leaves(exc):
        if isinstance(exc, BaseExceptionGroup):
            return [leaf for item in exc.exceptions for leaf in DiagnosticMCPClient._leaves(item)]
        return [exc]

    async def _failed_connection(self, stack, original):
        """Unwind SDK cancel scopes in their owning task before classifying.

        Transport TaskGroup failures initially cancel the awaiting parent; the
        actual HTTP error is raised when that group is closed. External task
        cancellation remains cancellation and is never converted to a retry.
        """
        failure = original
        try:
            await stack.aclose()
        except BaseException as closing:
            failure = closing
        if isinstance(original, DiagnosticError):
            return original
        if isinstance(original, asyncio.CancelledError):
            transport_errors = (httpx.HTTPError, McpError, anyio.BrokenResourceError, anyio.ClosedResourceError, anyio.EndOfStream)
            if not any(isinstance(item, transport_errors) for item in self._leaves(failure)):
                raise original
        elif not isinstance(original, Exception):
            raise original
        return self._connection_error(failure)

    @classmethod
    def _validate_tools(cls, tools):
        rows = {tool.name: tool for tool in tools}
        if not cls.REQUIRED_TOOLS.issubset(rows):
            raise DiagnosticError("mcp_schema_mismatch", "诊断 MCP 缺少必需只读工具")
        for name, expected in tool_schemas().items():
            actual = rows[name].inputSchema
            properties = actual.get("properties", {})
            if (
                actual.get("type") != "object"
                or set(actual.get("required", [])) != set(expected.get("required", []))
                or any(properties.get(key, {}).get("type") != value.get("type") for key, value in expected["properties"].items())
            ):
                raise DiagnosticError("mcp_schema_mismatch", "诊断 MCP 工具参数与本地只读契约不兼容")

    @staticmethod
    def _observation(result):
        try:
            payload = result.structuredContent
            if payload is None:
                if len(result.content) != 1 or result.content[0].type != "text":
                    raise ValueError()
                payload = json.loads(result.content[0].text)
            if not isinstance(payload, dict) or payload.get("status") not in {"ok", "error"}:
                raise ValueError()
            observed = datetime.fromisoformat(payload["observed_at"].replace("Z", "+00:00"))
            if observed.tzinfo is None:
                raise ValueError()
            return payload
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            raise DiagnosticError("mcp_invalid_result", "诊断 MCP 未返回有效的带采样时间观察") from exc

    async def connect(self) -> set[str]:
        if self._stack is not None:
            return self.tools
        stack = AsyncExitStack()
        try:
            read, write, _ = await stack.enter_async_context(
                streamable_http_client(self.url, http_client=self.http_client)
            )
            session = await stack.enter_async_context(ClientSession(
                read, write, read_timeout_seconds=timedelta(seconds=self.timeout_seconds),
            ))
            await session.initialize()
            listed = await session.list_tools()
            self._validate_tools(listed.tools)
            self._stack, self.session, self.tools = stack, session, set(self.REQUIRED_TOOLS)
            return self.tools
        except BaseException as exc:
            raise await self._failed_connection(stack, exc) from exc

    async def call(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        if name not in self.REQUIRED_TOOLS:
            raise DiagnosticError("mcp_tool_forbidden", "只允许登记的只读诊断工具")
        if self.session is None:
            await self.connect()
        assert self.session is not None
        try:
            result = await self.session.call_tool(name, arguments)
        except BaseException as exc:
            stack, self._stack = self._stack, None
            self.session, self.tools = None, set()
            if stack is not None:
                raise await self._failed_connection(stack, exc) from exc
            raise
        if result.isError:
            raise DiagnosticError("mcp_tool_error", "诊断 MCP 工具返回错误")
        return self._observation(result)

    async def aclose(self):
        if self._stack is not None:
            stack = self._stack
            self._stack = None
            self.session = None
            self.tools = set()
            await stack.aclose()
