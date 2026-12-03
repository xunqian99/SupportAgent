"""Real, bounded observations for the separate supportlab MCP process.

The deployed MCP runs in Linux. Native Windows tests explicitly replace network
and process adapters; psycopg async does not support Windows Proactor loops.
"""

import asyncio
import json
import math
import os
import stat
import sys
from contextlib import asynccontextmanager, suppress
from datetime import UTC, datetime
from pathlib import Path
from time import monotonic
from typing import TYPE_CHECKING
from uuid import UUID

import httpx
from psycopg import AsyncConnection
from psycopg.errors import ConnectionTimeout
from redis.asyncio import Redis
from redis.asyncio.retry import Retry
from redis.backoff import NoBackoff
from redis.exceptions import TimeoutError as RedisTimeoutError

from .support.diagnostic_mcp import DiagnosticError, DiagnosticRegistry
from .support.diagnostic_metadata import CoverageMetadata, DiagnosticProfile, ProbeCapability
from .supportlab_logs import ERROR_CODES, EVENTS

if TYPE_CHECKING:
    from .supportlab_config import SupportLabProbeSettings


_BODY_LIMIT = 4096
_TAIL_LIMIT = 1024 * 1024
_LINE_LIMIT = 2048
_SAFE_MESSAGES = {
    "probe_timeout": "诊断采样超时",
    "probe_unavailable": "诊断目标当前不可用",
    "probe_contract_error": "诊断响应不符合只读采样契约",
}

# This is a fixed program, never a caller-supplied command. It imports no Agent
# settings and receives credentials only through its bounded standard input.
# Remote inspect uses temporary broker protocol resources, never business tasks.
_WORKER_PROGRAM = r'''
import contextlib
import io
import json
import math
import os
import re
import sys
from urllib.parse import urlsplit

def fail(code):
    sys.stdout.write(json.dumps({"error_code": code}, allow_nan=False))

def main():
    raw = sys.stdin.buffer.read(4097)
    if len(raw) > 4096:
        fail("probe_contract_error")
        return
    try:
        data = json.loads(raw)
        if type(data) is not dict or set(data) != {"broker_url", "queue", "worker_name", "timeout"}:
            raise ValueError()
        broker, queue, worker, timeout = (data[key] for key in ("broker_url", "queue", "worker_name", "timeout"))
        if type(broker) is not str or type(queue) is not str or type(worker) is not str:
            raise ValueError()
        target = urlsplit(broker)
        if target.scheme != "redis" or not target.hostname or target.query or target.fragment:
            raise ValueError()
        if not re.fullmatch(r"/(?:[0-9]|1[0-5])", target.path):
            raise ValueError()
        if not re.fullmatch(r"supportlab\.[a-zA-Z0-9_.-]{1,80}", queue):
            raise ValueError()
        if not re.fullmatch(r"supportlab@[a-zA-Z0-9_.\-]{1,100}", worker):
            raise ValueError()
        if type(timeout) not in (int, float) or not math.isfinite(timeout) or not 0 < timeout <= 3:
            raise ValueError()
    except Exception:
        fail("probe_contract_error")
        return
    try:
        with open(os.devnull, "w") as discarded, contextlib.redirect_stdout(discarded):
            from celery import Celery
            app = Celery("supportlab-readonly-probe", broker=broker, set_as_current=False, fixups=[])
            app.conf.update(
                broker_connection_timeout=timeout, broker_connection_retry=False,
                broker_connection_retry_on_startup=False, broker_connection_max_retries=0,
                broker_transport_options={"socket_connect_timeout": timeout, "socket_timeout": timeout, "max_retries": 0},
                task_publish_retry=False, task_publish_retry_policy={"max_retries": 0},
                task_serializer="json", accept_content=["json"], result_backend=None,
            )
            try:
                with app.connection_for_write(connect_timeout=timeout) as connection:
                    connection.ensure_connection(max_retries=0, timeout=timeout)
                    inspector = app.control.inspect(destination=[worker], timeout=timeout, limit=1, connection=connection)
                    ping = inspector.ping()
                    queues = inspector.active_queues()
            finally:
                app.close()
        ping_responded = ping is not None
        queues_responded = queues is not None
        if ping_responded and (type(ping) is not dict or set(ping) != {worker} or ping[worker] != {"ok": "pong"}):
            raise ValueError()
        subscribed, foreign_count = None, None
        if queues_responded:
            if type(queues) is not dict or set(queues) != {worker} or type(queues[worker]) is not list or len(queues[worker]) > 1000:
                raise ValueError()
            names = []
            for item in queues[worker]:
                if type(item) is not dict or type(item.get("name")) is not str:
                    raise ValueError()
                name = item["name"]
                if not name or len(name) > 200 or any(ord(char) < 32 for char in name):
                    raise ValueError()
                names.append(name)
            subscribed = queue in names
            foreign_count = sum(name != queue for name in names)
        sys.stdout.write(json.dumps({"ping_responded": ping_responded, "queues_responded": queues_responded,
                                     "queue_subscribed": subscribed, "unregistered_queue_count": foreign_count}, allow_nan=False))
    except ValueError:
        fail("probe_contract_error")
    except Exception:
        fail("probe_unavailable")

main()
'''


def _failure(code):
    return DiagnosticError(code, _SAFE_MESSAGES[code])


def _unique_object(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise ValueError("duplicate field")
        value[key] = item
    return value


def _invalid_constant(_value):
    raise ValueError("nonfinite JSON")


def _json_object(raw):
    try:
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_object, parse_constant=_invalid_constant)
        if type(value) is not dict:
            raise ValueError()
        return value
    except (ValueError, UnicodeError, RecursionError):
        raise _failure("probe_contract_error") from None


def _elapsed(started):
    return math.ceil(max(0, monotonic() - started) * 1000)


async def _finish(task, *, propagate_cancel=True):
    """Wait for an owned resource operation, including repeated cancellation."""
    interrupted = None
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError as exc:
            if not task.cancelled():
                interrupted = exc
        except BaseException:
            break
    try:
        result = task.result()
    except BaseException:
        if interrupted is not None and propagate_cancel:
            raise interrupted from None
        raise
    if interrupted is not None and propagate_cancel:
        raise interrupted
    return result


class SupportLabProbes:
    def __init__(self, config: "SupportLabProbeSettings"):
        self.config = config
        self._worker_slots = asyncio.Semaphore(2)
        self._file_slots = asyncio.Semaphore(2)
        self._active = set()
        self._closed = False

    def _probe_registration(self):
        return {
            "services": {name: self.service_health for name in ("api", "redis", "worker")},
            "queues": {self.config.queue: self.queue_status},
            "worker": self.worker_status,
            "database": self.database_connection,
            "logs": {name: self.recent_logs for name in ("api", "worker", "downstream")},
            "dependencies": {"downstream": self.dependency_status},
        }

    def registry(self):
        return DiagnosticRegistry({self.config.environment_id: {
            "owners": {self.config.owner_id}, **self._probe_registration(),
        }}, probe_timeout_seconds=self.config.probe_timeout_seconds)

    def coverage_metadata(self):
        """Describe the actual fixed registration; never execute a probe."""
        registration = self._probe_registration()
        capabilities = []
        for service in registration["services"]:
            worker = service == "worker"
            capabilities.append(ProbeCapability(
                id="health-" + service, tool_name="get_service_health", subject=service,
                vantage="mcp-broker-control" if worker else "mcp-process",
                description=("MCP经broker向登记worker发定向控制请求；不证明业务任务成功。" if worker else
                             "MCP进程检查登记组件的固定健康目标；不证明其他进程的业务调用路径。"),
            ))
        if registration["worker"] is not None:
            capabilities.append(ProbeCapability(
                id="worker-control", tool_name="get_worker_status", subject=None, vantage="mcp-broker-control",
                description="MCP经broker核对登记worker的控制响应与队列订阅；不证明某任务完成。",
            ))
        for queue in registration["queues"]:
            capabilities.append(ProbeCapability(
                id="queue-current", tool_name="get_queue_status", subject=queue, vantage="mcp-redis-read",
                description="MCP进程对登记Redis目标执行PING与队列长度读取；不关联特定任务。",
            ))
        if registration["database"] is not None:
            capabilities.append(ProbeCapability(
                id="database-readonly", tool_name="check_database_connection", subject=None,
                vantage="mcp-postgresql-readonly",
                description="MCP使用独立只读角色验证连接与只读查询；不读取业务任务行或验证写权限。",
            ))
        for dependency in registration["dependencies"]:
            capabilities.append(ProbeCapability(
                id="dependency-" + dependency, tool_name="get_dependency_status", subject=dependency,
                vantage="mcp-http-probe",
                description="MCP进程请求登记依赖的固定探针端点；不是worker到业务端点的路径验证。",
            ))
        for service in registration["logs"]:
            capabilities.append(ProbeCapability(
                id="logs-" + service, tool_name="get_recent_logs", subject=service, vantage="mcp-log-snapshot",
                description="MCP读取登记组件在确认时间窗内的只读日志快照；省略行和请求关联仍需核对。",
            ))
        profile = DiagnosticProfile(
            id="task-lifecycle", title="任务发布、执行与结果链路的只读取证基线",
            service_ids=["api", "worker", "downstream"],
            required_capability_ids=["health-api", "worker-control", "queue-current", "database-readonly",
                                     "dependency-downstream", "logs-api", "logs-worker", "logs-downstream"],
            requires_document_retrieval=True,
        )
        return CoverageMetadata(capabilities=capabilities, profiles=[profile]).model_dump(mode="json")

    @asynccontextmanager
    async def _operation(self):
        if self._closed:
            raise _failure("probe_unavailable")
        task = asyncio.current_task()
        self._active.add(task)
        try:
            async with asyncio.timeout(self.config.probe_timeout_seconds):
                yield
        except DiagnosticError:
            raise
        except (TimeoutError, httpx.TimeoutException, RedisTimeoutError, ConnectionTimeout):
            raise _failure("probe_timeout") from None
        except Exception:
            raise _failure("probe_unavailable") from None
        finally:
            self._active.discard(task)

    async def _http(self, url, expected):
        started = monotonic()
        client = httpx.AsyncClient(timeout=self.config.network_timeout_seconds, trust_env=False,
                                   follow_redirects=False)
        failure = None
        try:
            async with client.stream("GET", url) as response:
                try:
                    if response.status_code != 200:
                        raise _failure("probe_unavailable")
                    if response.headers.get("content-encoding", "identity").lower() != "identity":
                        raise _failure("probe_contract_error")
                    raw = bytearray()
                    async for part in response.aiter_bytes():
                        if len(raw) + len(part) > _BODY_LIMIT:
                            raise _failure("probe_contract_error")
                        raw.extend(part)
                    if _json_object(raw) != expected:
                        raise _failure("probe_contract_error")
                except BaseException as exc:
                    # The stream context can itself fail while closing. Retain
                    # cancellation before its __aexit__ can replace the cause.
                    failure = exc
                    raise
        except BaseException as exc:
            if isinstance(failure, asyncio.CancelledError):
                raise failure from None
            failure = exc
            raise
        finally:
            try:
                await _finish(asyncio.create_task(client.aclose()))
            except BaseException:
                if isinstance(failure, asyncio.CancelledError):
                    raise failure from None
                raise
        return {"reachable": True, "latency_ms": _elapsed(started)}

    async def service_health(self, service_id):
        if service_id == "worker":
            return {"service": "worker", **await self.worker_status()}
        async with self._operation():
            if service_id == "api":
                return {"service": "api", **await self._http(self.config.api_url, {"status": "alive", "service": "supportlab-api"})}
            if service_id != "redis":
                raise _failure("probe_contract_error")
            client = self._redis_client()
            failure = None
            try:
                if await client.ping() is not True:
                    raise _failure("probe_contract_error")
                return {"service": "redis", "reachable": True}
            except BaseException as exc:
                failure = exc
                raise
            finally:
                await self._close_redis(client, failure)

    @staticmethod
    async def _close_redis(client, failure):
        try:
            await _finish(asyncio.create_task(client.aclose(close_connection_pool=True)))
        except BaseException:
            if isinstance(failure, asyncio.CancelledError):
                raise failure from None
            raise

    def _redis_client(self):
        return Redis.from_url(self.config.broker_probe_url.get_secret_value(),
                              socket_timeout=self.config.network_timeout_seconds,
                              socket_connect_timeout=self.config.network_timeout_seconds,
                              retry=Retry(NoBackoff(), 0), max_connections=1, decode_responses=False)

    async def queue_status(self):
        async with self._operation():
            client = self._redis_client()
            failure = None
            try:
                if await client.ping() is not True:
                    raise _failure("probe_contract_error")
                depth = await client.llen(self.config.queue)
                if type(depth) is not int or depth < 0:
                    raise _failure("probe_contract_error")
                return {"reachable": True, "queue": self.config.queue, "depth": depth}
            except BaseException as exc:
                failure = exc
                raise
            finally:
                await self._close_redis(client, failure)

    @staticmethod
    def _child_environment():
        environment = {name: os.environ[name] for name in ("SYSTEMROOT", "WINDIR", "TEMP", "TMP") if name in os.environ}
        environment.update(LANG="C.UTF-8", LC_ALL="C.UTF-8")
        return environment

    @staticmethod
    async def _reap(process):
        interrupted = None
        try:
            if process.returncode is None:
                with suppress(ProcessLookupError):
                    process.kill()
            await _finish(asyncio.create_task(process.wait()))
        except asyncio.CancelledError as exc:
            interrupted = exc
        finally:
            if process.stdin is not None:
                process.stdin.close()
        if interrupted is not None:
            raise interrupted

    async def _worker_output(self):
        supplied = json.dumps({"broker_url": self.config.broker_probe_url.get_secret_value(),
                               "queue": self.config.queue, "worker_name": self.config.worker_name,
                               "timeout": self.config.network_timeout_seconds}, allow_nan=False).encode("utf-8")
        if len(supplied) > _BODY_LIMIT:
            raise _failure("probe_contract_error")
        process = None
        spawned = asyncio.create_task(asyncio.create_subprocess_exec(
            sys.executable, "-I", "-c", _WORKER_PROGRAM,
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL, env=self._child_environment(), limit=_BODY_LIMIT + 1,
        ))
        try:
            process = await asyncio.shield(spawned)
            process.stdin.write(supplied)
            await process.stdin.drain()
            process.stdin.close()
            raw = bytearray()
            while True:
                part = await process.stdout.read(_BODY_LIMIT + 1 - len(raw))
                if not part:
                    break
                raw.extend(part)
                if len(raw) > _BODY_LIMIT:
                    raise _failure("probe_contract_error")
            returncode = await process.wait()
            if returncode != 0:
                raise _failure("probe_unavailable")
            return _json_object(raw)
        finally:
            if process is None:
                with suppress(BaseException):
                    process = await _finish(spawned, propagate_cancel=False)
            if process is not None:
                await self._reap(process)

    async def worker_status(self):
        async with self._operation(), self._worker_slots:
            value = await self._worker_output()
            if set(value) == {"error_code"} and value["error_code"] in _SAFE_MESSAGES:
                raise _failure(value["error_code"])
            keys = {"ping_responded", "queues_responded", "queue_subscribed", "unregistered_queue_count"}
            if set(value) != keys or type(value["ping_responded"]) is not bool or type(value["queues_responded"]) is not bool:
                raise _failure("probe_contract_error")
            ping, queues = value["ping_responded"], value["queues_responded"]
            if queues:
                if type(value["queue_subscribed"]) is not bool or type(value["unregistered_queue_count"]) is not int or not 0 <= value["unregistered_queue_count"] <= 1000:
                    raise _failure("probe_contract_error")
            elif value["queue_subscribed"] is not None or value["unregistered_queue_count"] is not None:
                raise _failure("probe_contract_error")
            return {"reachable": ping or queues, "ping_responded": ping, "queues_responded": queues,
                    "response_state": "responding" if ping and queues else "partial_response" if ping or queues else "no_response",
                    "registered_queue": self.config.queue,
                    "queue_subscribed": value["queue_subscribed"], "unregistered_queue_count": value["unregistered_queue_count"]}

    @staticmethod
    async def _database_query(connection):
        readonly = await (await connection.execute("SHOW transaction_read_only")).fetchone()
        if type(readonly) is not tuple or len(readonly) != 1 or readonly[0] != "on":
            raise _failure("probe_contract_error")
        row = await (await connection.execute("SELECT 1")).fetchone()
        if type(row) is not tuple or len(row) != 1 or type(row[0]) is not int or row[0] != 1:
            raise _failure("probe_contract_error")

    @staticmethod
    async def _close_database(connection, query, failure):
        close_error = None
        try:
            if connection is not None:
                await _finish(asyncio.create_task(connection.close()))
        except BaseException as exc:
            close_error = exc
        finally:
            if query is not None:
                if not query.done():
                    query.cancel()
                with suppress(BaseException):
                    await _finish(query, propagate_cancel=False)
        if close_error is not None:
            if isinstance(failure, asyncio.CancelledError):
                raise failure from None
            raise close_error

    async def database_connection(self):
        async with self._operation():
            started = monotonic()
            milliseconds = max(1, math.ceil(self.config.network_timeout_seconds * 1000))
            dsn = self.config.database_probe_url.get_secret_value().replace("postgresql+psycopg://", "postgresql://", 1)
            connect = asyncio.create_task(AsyncConnection.connect(
                dsn, autocommit=True, connect_timeout=max(1, math.ceil(self.config.network_timeout_seconds)),
                options=f"-c default_transaction_read_only=on -c statement_timeout={milliseconds} -c lock_timeout={milliseconds}",
            ))
            connection = query = failure = None
            try:
                completed, _ = await asyncio.wait({connect}, timeout=self.config.probe_timeout_seconds)
                if not completed:
                    raise _failure("probe_timeout")
                connection = connect.result()
                query = asyncio.create_task(self._database_query(connection))
                completed, _ = await asyncio.wait({query}, timeout=self.config.probe_timeout_seconds)
                if not completed:
                    raise _failure("probe_timeout")
                query.result()
                return {"reachable": True, "read_only": True, "latency_ms": _elapsed(started)}
            except BaseException as exc:
                failure = exc
                raise
            finally:
                if connection is None:
                    if not connect.done():
                        connect.cancel()
                    with suppress(BaseException):
                        connection = await _finish(connect, propagate_cancel=False)
                await self._close_database(connection, query, failure)

    async def recent_logs(self, service_id, since, until):
        async with self._operation():
            if service_id not in {"api", "worker", "downstream"} or not isinstance(since, datetime) or not isinstance(until, datetime) or since.utcoffset() is None or until.utcoffset() is None or until < since:
                raise _failure("probe_contract_error")
            async with self._file_slots:
                read = asyncio.create_task(asyncio.to_thread(self._read_log_snapshot, service_id, since, until))
                try:
                    return await asyncio.shield(read)
                except BaseException:
                    with suppress(BaseException):
                        await _finish(read, propagate_cancel=False)
                    raise

    async def dependency_status(self):
        async with self._operation():
            return await self._http(self.config.dependency_url, {"status": "ok", "service": "supportlab-downstream"})

    @staticmethod
    def _reject_reparse(path):
        for component in (path, *path.parents):
            metadata = component.lstat()
            if stat.S_ISLNK(metadata.st_mode) or getattr(metadata, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400):
                raise OSError("unsupported link")

    def _open_log(self, service_id):
        root = Path(self.config.log_dir).absolute()
        if os.name == "posix" and hasattr(os, "O_NOFOLLOW"):
            flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
            directory = os.open(root.anchor, flags)
            try:
                for component in root.parts[1:]:
                    opened = os.open(component, flags, dir_fd=directory)
                    os.close(directory)
                    directory = opened
                return os.open(service_id + ".jsonl", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
            finally:
                os.close(directory)
        # Offline Windows regression boundary only. Production uses the Linux
        # directory descriptors above, without a path-check/open race.
        path = root / (service_id + ".jsonl")
        self._reject_reparse(path)
        before = path.lstat()
        descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_BINARY", 0))
        try:
            self._reject_reparse(path)
            after, opened = path.lstat(), os.fstat(descriptor)
            identities = {(item.st_dev, item.st_ino) for item in (before, after, opened)}
            if len(identities) != 1:
                raise OSError("file changed")
            return descriptor
        except BaseException:
            os.close(descriptor)
            raise

    def _log_record(self, raw, service_id, since, until):
        if not raw or len(raw) + 1 > _LINE_LIMIT:
            raise ValueError()
        value = _json_object(raw)
        required = {"observed_at", "service", "event"}
        allowed = required | {"task_id", "worker_id", "duration_ms", "error_code"}
        if not required.issubset(value) or set(value) - allowed or value["service"] != service_id or type(value["event"]) is not str or value["event"] not in EVENTS:
            raise ValueError()
        if type(value["observed_at"]) is not str:
            raise ValueError()
        observed = datetime.fromisoformat(value["observed_at"].replace("Z", "+00:00"))
        if observed.utcoffset() is None:
            raise ValueError()
        observed = observed.astimezone(UTC)
        if "task_id" in value and (type(value["task_id"]) is not str or str(UUID(value["task_id"])) != value["task_id"]):
            raise ValueError()
        if "worker_id" in value and value["worker_id"] != self.config.worker_name:
            raise ValueError()
        if "duration_ms" in value and (type(value["duration_ms"]) not in {int, float} or not math.isfinite(value["duration_ms"]) or not 0 <= value["duration_ms"] <= 86400000):
            raise ValueError()
        if "error_code" in value and (type(value["error_code"]) is not str or value["error_code"] not in ERROR_CODES):
            raise ValueError()
        if not since <= observed <= until:
            return None
        value["observed_at"] = observed.isoformat()
        return observed, value

    def _read_log_snapshot(self, service_id, since, until):
        descriptor = self._open_log(service_id)
        try:
            metadata = os.fstat(descriptor)
            if not stat.S_ISREG(metadata.st_mode):
                raise OSError("not a regular log")
            offset = max(0, metadata.st_size - _TAIL_LIMIT)
            os.lseek(descriptor, offset, os.SEEK_SET)
            remaining = min(metadata.st_size, _TAIL_LIMIT)
            chunks = []
            while remaining:
                part = os.read(descriptor, min(65536, remaining))
                if not part:
                    break
                chunks.append(part)
                remaining -= len(part)
        finally:
            os.close(descriptor)
        raw = b"".join(chunks)
        incomplete_tail = bool(raw) and not raw.endswith(b"\n")
        if offset:
            raw = raw.partition(b"\n")[2]
        lines = raw.split(b"\n")[:-1]
        records, invalid = [], 0
        for line in lines:
            try:
                record = self._log_record(line, service_id, since, until)
            except (ValueError, TypeError, OverflowError, DiagnosticError):
                invalid += 1
                continue
            if record is not None:
                records.append(record)
        records.sort(key=lambda row: row[0], reverse=True)
        return {"logs": [record for _, record in records[:200]], "truncated": bool(offset) or incomplete_tail or len(records) > 200,
                "invalid_lines": invalid, "tail_capped": bool(offset)}

    async def aclose(self):
        self._closed = True
        tasks = [task for task in self._active if task is not asyncio.current_task()]
        for task in tasks:
            task.cancel()
        if tasks:
            await _finish(asyncio.ensure_future(asyncio.gather(*tasks, return_exceptions=True)))
