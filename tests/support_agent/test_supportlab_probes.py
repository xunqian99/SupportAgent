"""L2 actual-probe contracts; explicit adapters, temp files and loopback HTTP.

No broker or database connection is used. The root task alone runs this suite.
"""

import asyncio
import inspect
import json
import threading
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from psycopg.errors import ConnectionTimeout
from pydantic import SecretStr

import techresearch.supportlab_probes as module
from techresearch.support.diagnostic_mcp import DiagnosticError
from techresearch.supportlab_probes import SupportLabProbes


@pytest.fixture
def config(tmp_path):
    return SimpleNamespace(
        environment_id="supportlab", owner_id=str(uuid4()), mcp_token=SecretStr("private-mcp-token"),
        api_url="http://api.invalid/health", broker_probe_url=SecretStr("redis://probe:private-broker@redis.invalid/0"),
        database_probe_url=SecretStr("postgresql://supportlab_probe:private-database@db.invalid/supportlab"),
        dependency_url="http://downstream.invalid/probe", queue="supportlab.tasks", worker_name="supportlab@worker",
        log_dir=tmp_path, network_timeout_seconds=0.2, probe_timeout_seconds=0.4,
    )


def fake_http(monkeypatch, handler):
    captured = {}
    real_client = httpx.AsyncClient

    def client(**kwargs):
        captured.update(kwargs)
        return real_client(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(module.httpx, "AsyncClient", client)
    return captured


async def expect_error(awaitable, code):
    with pytest.raises(DiagnosticError) as caught:
        await awaitable
    assert caught.value.code == code
    assert "private-" not in str(caught.value)


async def wait_until(predicate, task):
    """Bound harness entry waits even while the callable is still an empty stub."""
    async with asyncio.timeout(0.5):
        while not predicate():
            if task.done():
                await task
                pytest.fail("Probe completed before entering the expected adapter")
            await asyncio.sleep(0)


def test_registry_contains_only_fixed_operator_targets_and_async_callbacks(config):
    registry = SupportLabProbes(config).registry()
    assert set(registry.environments) == {config.environment_id}
    environment = registry.environments[config.environment_id]
    assert environment["owners"] == {config.owner_id}
    assert set(environment["services"]) == {"api", "redis", "worker"}
    assert set(environment["queues"]) == {config.queue}
    assert set(environment["logs"]) == {"api", "worker", "downstream"}
    assert set(environment["dependencies"]) == {"downstream"}
    callbacks = [*environment["services"].values(), *environment["queues"].values(),
                 *environment["logs"].values(), *environment["dependencies"].values(),
                 environment["worker"], environment["database"]]
    assert all(inspect.iscoroutinefunction(callback) for callback in callbacks)


async def test_health_uses_fixed_get_and_filters_http_body(monkeypatch, config):
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(200, json={"status": "alive", "service": "supportlab-api"})

    captured = fake_http(monkeypatch, handler)
    result = await SupportLabProbes(config).service_health("api")
    assert result["service"] == "api" and result["reachable"] is True
    assert result["latency_ms"] >= 0
    assert not {"status", "observed_at", "message", "error_code"} & result.keys()
    assert len(requests) == 1 and requests[0].method == "GET"
    assert str(requests[0].url) == config.api_url
    assert captured["trust_env"] is False and captured["follow_redirects"] is False
    assert captured["timeout"] == config.network_timeout_seconds


@pytest.mark.parametrize("status,body", [
    (302, b"private-response"), (500, b"private-response"),
    (200, b'{"status":"alive","service":"other"}'),
    (200, b'{"status":"alive","service":"supportlab-api","secret":"private-response"}'),
    (200, b"private-invalid-json"), (200, b"x" * 4097),
    (200, b"[" * 2000 + b"]" * 2000), (200, b'"\\ud800"'),
])
async def test_health_rejects_redirect_bad_schema_oversize_and_deep_json(monkeypatch, config, status, body):
    fake_http(monkeypatch, lambda request: httpx.Response(status, content=body))
    await expect_error(SupportLabProbes(config).service_health("api"),
                       "probe_unavailable" if status != 200 else "probe_contract_error")


async def test_http_transport_failure_has_safe_code(monkeypatch, config):
    def handler(request):
        raise httpx.ConnectError("private-credential-in-exception", request=request)

    fake_http(monkeypatch, handler)
    await expect_error(SupportLabProbes(config).dependency_status(), "probe_unavailable")


async def test_dependency_measures_actual_async_roundtrip(monkeypatch, config):
    actual_wait_ms = []

    async def handler(request):
        assert request.method == "GET" and str(request.url) == config.dependency_url
        started = module.monotonic()
        await asyncio.sleep(0.025)
        actual_wait_ms.append(int((module.monotonic() - started) * 1000))
        return httpx.Response(200, json={"status": "ok", "service": "supportlab-downstream"})

    fake_http(monkeypatch, handler)
    result = await SupportLabProbes(config).dependency_status()
    # Event-loop timer resolution can wake sleep before its nominal duration.
    # The probe must include the measured adapter wait, not a guessed 20ms.
    assert result["reachable"] is True and len(actual_wait_ms) == 1
    assert actual_wait_ms[0] > 0 and result["latency_ms"] >= actual_wait_ms[0]


async def test_dependency_has_total_deadline_and_propagates_external_cancel(monkeypatch, config):
    entered = asyncio.Event()
    closed = asyncio.Event()

    async def handler(request):
        entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            closed.set()

    fake_http(monkeypatch, handler)
    config.probe_timeout_seconds = 0.03
    await expect_error(SupportLabProbes(config).dependency_status(), "probe_timeout")
    assert closed.is_set()
    entered.clear()
    task = asyncio.create_task(SupportLabProbes(config).dependency_status())
    await wait_until(entered.is_set, task)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


async def test_http_external_cancel_wins_over_transport_close_failure(monkeypatch, config):
    entered, closed = asyncio.Event(), asyncio.Event()
    real_client = httpx.AsyncClient

    class FailingCloseTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request):
            entered.set()
            await asyncio.Event().wait()

        async def aclose(self):
            closed.set()
            raise RuntimeError("private-http-close-failure")

    def client(**kwargs):
        return real_client(transport=FailingCloseTransport(), **kwargs)

    monkeypatch.setattr(module.httpx, "AsyncClient", client)
    task = asyncio.create_task(SupportLabProbes(config).dependency_status())
    await wait_until(entered.is_set, task)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert closed.is_set()


@pytest.mark.parametrize("service", ["../api", "postgres", "private-target"])
async def test_unregistered_service_does_not_select_a_network_target(config, service):
    await expect_error(SupportLabProbes(config).service_health(service), "probe_contract_error")


class FakeRedis:
    def __init__(self, *, ping=True, depth=3, error=None):
        self.ping_value, self.depth, self.error = ping, depth, error
        self.commands, self.closed = [], False

    async def ping(self):
        self.commands.append("PING")
        if self.error:
            raise self.error
        return self.ping_value

    async def llen(self, queue):
        self.commands.append(("LLEN", queue))
        return self.depth

    async def aclose(self, *, close_connection_pool):
        assert close_connection_pool is True
        self.closed = True


def install_redis(monkeypatch, client):
    captured = {}

    def from_url(url, **kwargs):
        captured.update(url=url, **kwargs)
        return client

    monkeypatch.setattr(module.Redis, "from_url", from_url)
    return captured


async def test_queue_observes_real_commands_and_disables_hidden_retries(monkeypatch, config):
    client = FakeRedis()
    captured = install_redis(monkeypatch, client)
    result = await SupportLabProbes(config).queue_status()
    assert result == {"reachable": True, "queue": config.queue, "depth": 3}
    assert client.commands == ["PING", ("LLEN", config.queue)] and client.closed
    assert captured["url"] == config.broker_probe_url.get_secret_value()
    assert captured["socket_timeout"] == captured["socket_connect_timeout"] == config.network_timeout_seconds
    assert captured["retry"]._retries == 0


@pytest.mark.parametrize("ping,depth", [(False, 0), (1, 0), (True, -1), (True, True), (True, "4")])
async def test_redis_rejects_nonfacts_and_closes(monkeypatch, config, ping, depth):
    client = FakeRedis(ping=ping, depth=depth)
    install_redis(monkeypatch, client)
    await expect_error(SupportLabProbes(config).queue_status(), "probe_contract_error")
    assert client.closed


async def test_redis_failure_does_not_disclose_dsn_and_closes(monkeypatch, config):
    client = FakeRedis(error=RuntimeError("private-broker-password"))
    install_redis(monkeypatch, client)
    await expect_error(SupportLabProbes(config).queue_status(), "probe_unavailable")
    assert client.closed


async def test_redis_health_only_pings_fixed_client(monkeypatch, config):
    client = FakeRedis()
    install_redis(monkeypatch, client)
    assert await SupportLabProbes(config).service_health("redis") == {"service": "redis", "reachable": True}
    assert client.commands == ["PING"] and client.closed


@pytest.mark.parametrize("method", ["service_health", "queue_status"])
async def test_redis_external_cancel_wins_over_close_failure(monkeypatch, config, method):
    entered = asyncio.Event()

    class FailingCloseRedis(FakeRedis):
        async def ping(self):
            entered.set()
            await asyncio.Event().wait()

        async def aclose(self, *, close_connection_pool):
            self.closed = True
            raise RuntimeError("private-close-failure")

    client = FailingCloseRedis()
    install_redis(monkeypatch, client)
    probes = SupportLabProbes(config)
    operation = probes.service_health("redis") if method == "service_health" else probes.queue_status()
    task = asyncio.create_task(operation)
    await wait_until(entered.is_set, task)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert client.closed


class FakeCursor:
    def __init__(self, value):
        self.value = value

    async def fetchone(self):
        return self.value


class FakePG:
    def __init__(self, *, readonly="on", result=(1,), blocked=False):
        self.readonly, self.result, self.blocked = readonly, result, blocked
        self.sql, self.closed, self.query_cancelled_after_close = [], False, False
        self.started = asyncio.Event()

    async def execute(self, sql):
        self.sql.append(sql)
        if sql == "SHOW transaction_read_only":
            return FakeCursor((self.readonly,))
        self.started.set()
        if self.blocked:
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                self.query_cancelled_after_close = self.closed
                raise
        return FakeCursor(self.result)

    async def close(self):
        self.closed = True


def install_pg(monkeypatch, connection):
    captured = {}

    async def connect(dsn, **kwargs):
        captured.update(dsn=dsn, **kwargs)
        return connection

    monkeypatch.setattr(module.AsyncConnection, "connect", connect)
    return captured


async def test_pg_only_checks_readonly_and_select_one_with_fixed_startup_options(monkeypatch, config):
    connection = FakePG()
    captured = install_pg(monkeypatch, connection)
    result = await SupportLabProbes(config).database_connection()
    assert result["reachable"] is True and result["read_only"] is True and result["latency_ms"] >= 0
    assert connection.sql == ["SHOW transaction_read_only", "SELECT 1"] and connection.closed
    assert captured["dsn"] == config.database_probe_url.get_secret_value()
    assert captured["autocommit"] is True
    assert "default_transaction_read_only=on" in captured["options"]
    assert "statement_timeout=" in captured["options"] and "lock_timeout=" in captured["options"]


@pytest.mark.parametrize("readonly,result", [("off", (1,)), ("on", (2,)), ("on", (True,)), ("on", None)])
async def test_pg_rejects_unreadonly_or_wrong_result(monkeypatch, config, readonly, result):
    connection = FakePG(readonly=readonly, result=result)
    install_pg(monkeypatch, connection)
    await expect_error(SupportLabProbes(config).database_connection(), "probe_contract_error")
    assert connection.closed


async def test_pg_deadline_closes_before_cancelling_query(monkeypatch, config):
    connection = FakePG(blocked=True)
    install_pg(monkeypatch, connection)
    config.probe_timeout_seconds = 0.025
    await expect_error(SupportLabProbes(config).database_connection(), "probe_timeout")
    assert connection.closed and connection.query_cancelled_after_close


async def test_pg_external_cancel_closes_and_drains_query(monkeypatch, config):
    connection = FakePG(blocked=True)
    install_pg(monkeypatch, connection)
    task = asyncio.create_task(SupportLabProbes(config).database_connection())
    await wait_until(connection.started.is_set, task)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert connection.closed and connection.query_cancelled_after_close


async def test_pg_external_cancel_wins_over_close_failure_and_still_drains_query(monkeypatch, config):
    class FailingClosePG(FakePG):
        async def close(self):
            self.closed = True
            raise RuntimeError("private-close-failure")

    connection = FailingClosePG(blocked=True)
    install_pg(monkeypatch, connection)
    task = asyncio.create_task(SupportLabProbes(config).database_connection())
    await wait_until(connection.started.is_set, task)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert connection.closed and connection.query_cancelled_after_close


async def test_pg_connect_timeout_uses_fixed_timeout_code(monkeypatch, config):
    async def connect(*args, **kwargs):
        raise ConnectionTimeout("private-server-address-and-password")

    monkeypatch.setattr(module.AsyncConnection, "connect", connect)
    await expect_error(SupportLabProbes(config).database_connection(), "probe_timeout")


class FakePipe:
    def __init__(self, process, raw):
        self.process, self.raw = process, raw

    async def read(self, size):
        await self.process.gate.wait()
        value, self.raw = self.raw[:size], self.raw[size:]
        return value


class FakeStdin:
    def __init__(self):
        self.raw, self.closed = b"", False

    def write(self, raw):
        self.raw += raw

    async def drain(self):
        pass

    def close(self):
        self.closed = True


class FakeProcess:
    def __init__(self, payload, *, blocked=False):
        raw = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        self.stdin = FakeStdin()
        self.stdout = FakePipe(self, raw)
        self.gate = asyncio.Event()
        self.returncode = None if blocked else 0
        self.killed = self.waited = False
        if not blocked:
            self.gate.set()

    def kill(self):
        self.killed, self.returncode = True, -9
        self.gate.set()

    async def wait(self):
        self.waited = True
        await self.gate.wait()
        return self.returncode


def worker_payload(**updates):
    return {"ping_responded": True, "queues_responded": True, "queue_subscribed": True,
            "unregistered_queue_count": 0, **updates}


async def test_worker_fixed_program_credentials_stdin_and_filtered_output(monkeypatch, config):
    process = FakeProcess(worker_payload())
    captured = {}

    async def spawn(*args, **kwargs):
        captured.update(args=args, **kwargs)
        return process

    monkeypatch.setattr(module.asyncio, "create_subprocess_exec", spawn)
    result = await SupportLabProbes(config).worker_status()
    assert result == {"reachable": True, "ping_responded": True, "queues_responded": True,
                      "response_state": "responding", "registered_queue": config.queue,
                      "queue_subscribed": True, "unregistered_queue_count": 0}
    assert captured["args"][1:3] == ("-I", "-c")
    assert "private-" not in str(captured["args"]) + str(captured["env"])
    assert captured["stderr"] == asyncio.subprocess.DEVNULL
    supplied = json.loads(process.stdin.raw)
    assert supplied["broker_url"] == config.broker_probe_url.get_secret_value()
    assert supplied["worker_name"] == config.worker_name and supplied["queue"] == config.queue
    assert process.stdin.closed and process.waited


@pytest.mark.parametrize("payload,expected", [
    (worker_payload(queue_subscribed=False, unregistered_queue_count=1), "responding"),
    (worker_payload(ping_responded=False), "partial_response"),
    (worker_payload(ping_responded=False, queues_responded=False, queue_subscribed=None,
                    unregistered_queue_count=None), "no_response"),
])
async def test_worker_partial_absence_is_a_fact(monkeypatch, config, payload, expected):
    process = FakeProcess(payload)

    async def spawn(*args, **kwargs):
        return process

    monkeypatch.setattr(module.asyncio, "create_subprocess_exec", spawn)
    result = await SupportLabProbes(config).worker_status()
    assert result["response_state"] == expected
    assert result["reachable"] is (expected != "no_response")
    assert result["registered_queue"] == config.queue
    assert result["queue_subscribed"] is payload["queue_subscribed"]


async def test_worker_health_exposes_the_same_subscription_target(monkeypatch, config):
    async def spawn(*args, **kwargs):
        return FakeProcess(worker_payload())

    monkeypatch.setattr(module.asyncio, "create_subprocess_exec", spawn)
    probes = SupportLabProbes(config)
    registry = probes.registry()
    worker = await registry.get_worker_status(config.owner_id, config.environment_id)
    health = await registry.get_service_health(config.owner_id, config.environment_id, "worker")

    assert worker["status"] == health["status"] == "ok"
    assert worker["registered_queue"] == health["registered_queue"] == config.queue
    assert worker["queue_subscribed"] is health["queue_subscribed"] is True


@pytest.mark.parametrize("payload", [
    b"private-invalid-json", b"x" * 4097,
    worker_payload(secret="private-raw-reply"), worker_payload(ping_responded=1),
    worker_payload(registered_queue="supportlab.foreign"),
    worker_payload(unregistered_queue_count=-1),
])
async def test_worker_rejects_unsafe_or_invalid_child_output(monkeypatch, config, payload):
    process = FakeProcess(payload)

    async def spawn(*args, **kwargs):
        return process

    monkeypatch.setattr(module.asyncio, "create_subprocess_exec", spawn)
    await expect_error(SupportLabProbes(config).worker_status(), "probe_contract_error")
    assert process.waited


async def test_worker_timeout_and_external_cancel_kill_and_wait(monkeypatch, config):
    processes = []

    async def spawn(*args, **kwargs):
        process = FakeProcess(worker_payload(), blocked=True)
        processes.append(process)
        return process

    monkeypatch.setattr(module.asyncio, "create_subprocess_exec", spawn)
    config.probe_timeout_seconds = 0.025
    probes = SupportLabProbes(config)
    await expect_error(probes.worker_status(), "probe_timeout")
    assert processes[0].killed and processes[0].waited
    task = asyncio.create_task(probes.worker_status())
    await wait_until(lambda: len(processes) >= 2, task)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert processes[1].killed and processes[1].waited


async def test_worker_cancel_during_spawn_still_reaps_obtained_process(monkeypatch, config):
    entered, release = asyncio.Event(), asyncio.Event()
    process = FakeProcess(worker_payload(), blocked=True)

    async def spawn(*args, **kwargs):
        entered.set()
        await release.wait()
        return process

    monkeypatch.setattr(module.asyncio, "create_subprocess_exec", spawn)
    task = asyncio.create_task(SupportLabProbes(config).worker_status())
    await wait_until(entered.is_set, task)
    task.cancel()
    await asyncio.sleep(0)
    assert not task.done()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert process.killed and process.waited


async def test_worker_concurrency_is_two_until_processes_exit(monkeypatch, config):
    processes = []

    async def spawn(*args, **kwargs):
        process = FakeProcess(worker_payload(), blocked=True)
        processes.append(process)
        return process

    monkeypatch.setattr(module.asyncio, "create_subprocess_exec", spawn)
    config.probe_timeout_seconds = 1
    probes = SupportLabProbes(config)
    tasks = [asyncio.create_task(probes.worker_status()) for _ in range(3)]
    try:
        for _ in range(20):
            await asyncio.sleep(0)
        assert len(processes) == 2
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
    assert all(process.killed and process.waited for process in processes)


def log_line(config, timestamp, **updates):
    return {"observed_at": timestamp.isoformat(), "service": "worker", "event": "task.started",
            "task_id": str(uuid4()), "worker_id": config.worker_name, **updates}


def write_logs(config, rows, service="worker"):
    (config.log_dir / f"{service}.jsonl").write_bytes(
        b"".join((json.dumps(row, ensure_ascii=True) + "\n").encode() for row in rows))


async def test_logs_validate_filter_and_sort_newest_first(config):
    now = datetime.now(UTC)
    rows = [log_line(config, now - timedelta(seconds=2)), log_line(config, now),
            log_line(config, now - timedelta(hours=2)), log_line(config, now + timedelta(seconds=2))]
    write_logs(config, rows)
    result = await SupportLabProbes(config).recent_logs("worker", now - timedelta(minutes=1), now)
    assert result["logs"] == [rows[1], rows[0]]
    assert result["invalid_lines"] == 0 and result["tail_capped"] is False and result["truncated"] is False


@pytest.mark.parametrize("updates", [
    {"secret": "private-raw-log"}, {"worker_id": "private-worker"}, {"event": "private-event"},
    {"error_code": "private-error"}, {"task_id": "not-uuid"}, {"duration_ms": True},
    {"duration_ms": float("nan")}, {"observed_at": "2026-11-24T00:00:00"}, {"service": "api"},
])
async def test_invalid_log_lines_are_counted_and_never_returned(config, updates):
    now = datetime.now(UTC)
    write_logs(config, [log_line(config, now, **updates)])
    result = await SupportLabProbes(config).recent_logs("worker", now - timedelta(seconds=1), now)
    assert result["logs"] == [] and result["invalid_lines"] == 1
    assert "private-" not in json.dumps(result)


async def test_log_tail_caps_bytes_lines_and_keeps_recent_two_hundred(config):
    now = datetime.now(UTC)
    rows = [log_line(config, now - timedelta(milliseconds=index)) for index in range(210)]
    write_logs(config, rows)
    path = config.log_dir / "worker.jsonl"
    path.write_bytes(b"x" * (1024 * 1024 + 10) + b"\n" + path.read_bytes() + b"unfinished-private-log")
    result = await SupportLabProbes(config).recent_logs("worker", now - timedelta(seconds=1), now)
    assert len(result["logs"]) == 200 and result["logs"] == rows[:200]
    assert result["tail_capped"] is True and result["truncated"] is True
    assert "unfinished-private-log" not in json.dumps(result)


async def test_log_rejects_oversize_and_invalid_utf8_before_json(config):
    now = datetime.now(UTC)
    (config.log_dir / "worker.jsonl").write_bytes(b"x" * 2049 + b"\n\xff\n")
    result = await SupportLabProbes(config).recent_logs("worker", now - timedelta(seconds=1), now)
    assert result["logs"] == [] and result["invalid_lines"] == 2


async def test_log_incomplete_final_record_sets_truncated_without_claiming_bad_line(config):
    now = datetime.now(UTC)
    row = log_line(config, now)
    write_logs(config, [row])
    path = config.log_dir / "worker.jsonl"
    path.write_bytes(path.read_bytes() + b'{"observed_at":"private-incomplete')
    result = await SupportLabProbes(config).recent_logs("worker", now - timedelta(seconds=1), now)
    assert result["logs"] == [row]
    assert result["truncated"] is True and result["tail_capped"] is False
    # A writer can finish this record later. It is omitted, rather than called
    # an invalid complete JSONL event.
    assert result["invalid_lines"] == 0
    assert "private-incomplete" not in json.dumps(result)


async def test_empty_log_file_is_not_truncated(config):
    now = datetime.now(UTC)
    (config.log_dir / "worker.jsonl").write_bytes(b"")
    result = await SupportLabProbes(config).recent_logs("worker", now, now)
    assert result == {"logs": [], "truncated": False, "invalid_lines": 0, "tail_capped": False}


@pytest.mark.parametrize("body_bytes,valid", [(2047, True), (2048, False)])
async def test_log_record_byte_limit_includes_newline(config, body_bytes, valid):
    now = datetime.now(UTC)
    row = log_line(config, now)
    encoded = json.dumps(row).encode("utf-8")
    # JSON permits trailing whitespace; this remains an otherwise valid event.
    body = encoded + b" " * (body_bytes - len(encoded))
    assert len(body) == body_bytes
    (config.log_dir / "worker.jsonl").write_bytes(body + b"\n")
    result = await SupportLabProbes(config).recent_logs("worker", now, now)
    assert result["logs"] == ([row] if valid else [])
    assert result["invalid_lines"] == (0 if valid else 1)


@pytest.mark.parametrize("service", ["../worker", "redis", "worker.jsonl"])
async def test_logs_reject_unregistered_filenames(config, service):
    now = datetime.now(UTC)
    await expect_error(SupportLabProbes(config).recent_logs(service, now, now), "probe_contract_error")


async def test_log_missing_file_returns_safe_unavailable(config):
    now = datetime.now(UTC)
    await expect_error(SupportLabProbes(config).recent_logs("worker", now, now), "probe_unavailable")


async def test_logs_reject_directory_instead_of_regular_file(config):
    (config.log_dir / "worker.jsonl").mkdir()
    now = datetime.now(UTC)
    await expect_error(SupportLabProbes(config).recent_logs("worker", now, now), "probe_unavailable")


async def test_log_symlink_is_rejected_when_os_allows_symlinks(config, tmp_path):
    target = tmp_path / "private-target.jsonl"
    target.write_text("private-content")
    try:
        (config.log_dir / "worker.jsonl").symlink_to(target)
    except OSError:
        pytest.skip("Host does not grant native symlink creation; Linux live gate checks atomic open")
    now = datetime.now(UTC)
    await expect_error(SupportLabProbes(config).recent_logs("worker", now, now), "probe_unavailable")


async def test_cancelled_log_read_keeps_capacity_until_thread_returns(monkeypatch, config):
    entered, release = threading.Event(), threading.Event()
    probes = SupportLabProbes(config)

    def blocked_read(*args):
        entered.set()
        assert release.wait(timeout=2)
        return {"logs": [], "invalid_lines": 0, "tail_capped": False, "truncated": False}

    monkeypatch.setattr(probes, "_read_log_snapshot", blocked_read)
    now = datetime.now(UTC)
    task = asyncio.create_task(probes.recent_logs("worker", now, now))
    await wait_until(entered.is_set, task)
    task.cancel()
    await asyncio.sleep(0)
    assert not task.done()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task


async def test_loopback_http_roundtrip_and_slow_bytes_have_real_total_bound(config):
    requests = []
    sent_at = []

    async def respond(reader, writer):
        try:
            request = await reader.readuntil(b"\r\n\r\n")
            requests.append(request)
            body = b'{"status":"ok","service":"supportlab-downstream"}'
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: " + str(len(body)).encode() + b"\r\nConnection: close\r\n\r\n")
            await writer.drain()
            for byte in body:
                writer.write(bytes([byte]))
                await writer.drain()
                sent_at.append(asyncio.get_running_loop().time())
                await asyncio.sleep(0.025)
        except (ConnectionError, asyncio.IncompleteReadError):
            pass
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except ConnectionError:
                pass

    connections = []

    def connected(reader, writer):
        connections.append(asyncio.create_task(respond(reader, writer)))

    server = await asyncio.start_server(connected, "127.0.0.1", 0)
    config.dependency_url = f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}/probe"
    config.network_timeout_seconds = 0.08
    config.probe_timeout_seconds = 0.2
    started = asyncio.get_running_loop().time()
    try:
        await expect_error(SupportLabProbes(config).dependency_status(), "probe_timeout")
        assert requests and requests[0].startswith(b"GET /probe HTTP/1.1")
        assert asyncio.get_running_loop().time() - started < 0.5
        assert sent_at[-1] - sent_at[0] >= 0.08
    finally:
        print({"probe_elapsed_seconds": asyncio.get_running_loop().time() - started,
               "requests_received": len(requests), "body_bytes_sent": len(sent_at),
               "body_send_span_seconds": sent_at[-1] - sent_at[0] if sent_at else 0})
        server.close()
        await server.wait_closed()
        await asyncio.gather(*connections)
