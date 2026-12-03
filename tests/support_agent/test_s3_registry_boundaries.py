"""L2a direct registry boundaries; all callbacks are local and perform no I/O."""

import asyncio
import json
from datetime import UTC, datetime, timedelta
from functools import partial

import pytest

from techresearch.support.diagnostic_mcp import DiagnosticError, DiagnosticRegistry

SECRET = "postgresql://private-user:private-password@private-host/private-db"
NOW = datetime(2026, 11, 24, tzinfo=UTC)
SAFE_CODES = {"probe_timeout", "probe_unavailable", "probe_contract_error", "probe_failed"}


def registry_for(callback, **kwargs):
    return DiagnosticRegistry({"demo": {
        "owners": {"owner"},
        "services": {"api": callback},
        "queues": {"default": callback},
        "worker": callback,
        "database": callback,
        "logs": {"api": callback},
        "dependencies": {"downstream": callback},
    }}, **kwargs)


def assert_safe_error(result, code):
    assert result["status"] == "error"
    assert result["error_code"] == code
    assert code in SAFE_CODES
    assert datetime.fromisoformat(result["observed_at"]).tzinfo is not None
    encoded = json.dumps(result, ensure_ascii=False, allow_nan=False).encode("utf-8")
    assert len(encoded) <= 65536
    assert SECRET not in encoded.decode("utf-8")
    return result


@pytest.mark.parametrize("budget", [True, False, 0, -1, 10.01, float("inf"), float("nan"), "1", None])
def test_registry_rejects_invalid_probe_budgets(budget):
    with pytest.raises(ValueError):
        registry_for(None, probe_timeout_seconds=budget)


@pytest.mark.parametrize("budget", [0.001, 1, 5.0, 10])
async def test_registry_accepts_finite_bounded_probe_budgets(budget):
    async def probe():
        return {"reachable": True}

    result = await registry_for(probe, probe_timeout_seconds=budget).get_worker_status("owner", "demo")
    assert result["status"] == "ok" and result["reachable"] is True


@pytest.mark.parametrize("tool,args", [
    ("get_service_health", ("api",)),
    ("get_queue_status", ("default",)),
    ("get_worker_status", ()),
    ("check_database_connection", ()),
    ("get_recent_logs", ("api", NOW - timedelta(minutes=1), NOW)),
    ("get_dependency_status", ("downstream",)),
])
async def test_sync_callbacks_are_rejected_before_invocation_for_every_tool(tool, args):
    calls = []

    def synchronous(*values):
        calls.append(values)
        return {"reachable": True, "logs": []}

    result = await getattr(registry_for(synchronous), tool)("owner", "demo", *args)
    assert calls == []
    assert_safe_error(result, "probe_contract_error")


async def test_sync_callback_returning_awaitable_is_rejected_before_invocation():
    called = False

    def synchronous():
        nonlocal called
        called = True
        future = asyncio.get_running_loop().create_future()
        future.set_result({"reachable": True})
        return future

    result = await registry_for(synchronous).get_worker_status("owner", "demo")
    assert called is False
    assert_safe_error(result, "probe_contract_error")


async def test_sync_callable_object_is_rejected_before_invocation():
    class Probe:
        called = False

        def __call__(self):
            self.called = True
            return {"reachable": True}

    probe = Probe()
    result = await registry_for(probe).get_worker_status("owner", "demo")
    assert probe.called is False
    assert_safe_error(result, "probe_contract_error")


@pytest.mark.parametrize("kind", ["callable_object", "partial"])
async def test_async_callable_objects_and_partials_are_supported(kind):
    class Probe:
        async def __call__(self):
            return {"reachable": False}

    async def probe(value):
        return {"reachable": value}

    callback = Probe() if kind == "callable_object" else partial(probe, False)
    result = await registry_for(callback).get_worker_status("owner", "demo")
    assert result["status"] == "ok" and result["reachable"] is False


async def test_probe_timeout_is_an_observation_and_async_cleanup_finishes():
    entered = asyncio.Event()
    cleaned = asyncio.Event()

    async def waiting():
        try:
            entered.set()
            await asyncio.Event().wait()
        finally:
            await asyncio.sleep(0)
            cleaned.set()

    result = await asyncio.wait_for(
        registry_for(waiting, probe_timeout_seconds=0.02).get_worker_status("owner", "demo"),
        timeout=0.5,
    )
    assert entered.is_set() and cleaned.is_set()
    assert_safe_error(result, "probe_timeout")


async def test_external_cancellation_propagates_after_probe_cleanup():
    entered = asyncio.Event()
    cleaned = asyncio.Event()

    async def waiting():
        try:
            entered.set()
            await asyncio.Event().wait()
        finally:
            await asyncio.sleep(0)
            cleaned.set()

    task = asyncio.create_task(registry_for(waiting).get_worker_status("owner", "demo"))
    await asyncio.wait_for(entered.wait(), timeout=0.5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert cleaned.is_set()


@pytest.mark.parametrize("failure,code", [
    (RuntimeError(SECRET), "probe_failed"),
    (OSError(SECRET), "probe_failed"),
    (TimeoutError(SECRET), "probe_timeout"),
    (DiagnosticError("probe_unavailable", SECRET, retryable=True), "probe_unavailable"),
    (DiagnosticError("probe_timeout", SECRET), "probe_timeout"),
    (DiagnosticError("probe_contract_error", SECRET), "probe_contract_error"),
    (DiagnosticError("probe_failed", SECRET), "probe_failed"),
    (DiagnosticError(SECRET, SECRET), "probe_failed"),
])
async def test_probe_errors_use_only_fixed_safe_codes_and_messages(failure, code):
    async def failing():
        raise failure

    async def other_failure():
        raise DiagnosticError(code, "a different private message")

    result = assert_safe_error(await registry_for(failing).get_worker_status("owner", "demo"), code)
    other = assert_safe_error(await registry_for(other_failure).get_worker_status("owner", "demo"), code)
    assert result.get("message") == other.get("message")
    assert type(failure).__name__ not in json.dumps(result)


@pytest.mark.parametrize("field,value", [
    ("status", "ok"),
    ("status", "error"),
    ("observed_at", "2026-11-24T00:00:00Z"),
    ("error_code", "probe_failed"),
    ("message", SECRET),
])
async def test_callback_cannot_forge_registry_envelope(field, value):
    async def forged():
        return {field: value, "reachable": True}

    assert_safe_error(await registry_for(forged).get_worker_status("owner", "demo"), "probe_contract_error")


@pytest.mark.parametrize("value", [
    None, [], "value", 1,
    {"number": float("nan")}, {"number": float("inf")}, {"number": -float("inf")},
    {"value": object()}, {"value": b"bytes"}, {"value": (1, 2)},
    {"value": "\ud800"}, {"\udfff": "value"}, {1: "non-string-key"},
])
async def test_non_json_probe_values_are_safe_contract_errors(value):
    async def invalid():
        return value

    assert_safe_error(await registry_for(invalid).get_worker_status("owner", "demo"), "probe_contract_error")


@pytest.mark.parametrize("kind", ["deep", "cyclic"])
async def test_deep_and_cyclic_probe_values_are_safe_contract_errors(kind):
    payload = {}
    if kind == "cyclic":
        payload["self"] = payload
    else:
        cursor = payload
        for _ in range(6000):
            child = {}
            cursor["child"] = child
            cursor = child

    async def invalid():
        return payload

    assert_safe_error(await registry_for(invalid).get_worker_status("owner", "demo"), "probe_contract_error")


@pytest.mark.parametrize("value", ["a" * 65536, "界" * 22000])
async def test_whole_non_log_result_is_bounded_in_utf8_bytes(value):
    async def oversized():
        return {"value": value}

    assert_safe_error(await registry_for(oversized).get_worker_status("owner", "demo"), "probe_contract_error")


async def test_non_log_budget_counts_the_envelope_not_only_callback_payload():
    payload = {"value": "a" * (65536 - 30)}
    assert len(json.dumps(payload).encode("utf-8")) < 65536

    async def almost_full():
        return payload

    assert_safe_error(await registry_for(almost_full).get_worker_status("owner", "demo"), "probe_contract_error")


async def test_small_json_result_preserves_real_unreachable_observation():
    async def unreachable():
        return {"reachable": False, "depth": 0, "queues": ["supportlab.tasks"], "latency_ms": 2.5}

    result = await registry_for(unreachable).get_worker_status("owner", "demo")
    assert result["status"] == "ok" and result["reachable"] is False
    assert result["queues"] == ["supportlab.tasks"]


@pytest.mark.parametrize("limit", [True, False, 1.0, "1", None, 0, 201])
async def test_direct_log_limit_requires_integer_between_one_and_200(limit):
    called = False

    async def logs(*args):
        nonlocal called
        called = True
        return {"logs": []}

    with pytest.raises(DiagnosticError) as caught:
        await registry_for(logs).get_recent_logs("owner", "demo", "api", NOW, NOW, limit=limit)
    assert caught.value.code == "limit_exceeded"
    assert called is False


@pytest.mark.parametrize("payload", [
    {"logs": "not-list"}, {"logs": [object()]}, {"logs": [{"number": float("nan")}]},
    {"logs": [{"message": "\ud800"}]}, {"logs": [], "truncated": "yes"},
    {"logs": [], "metadata": "a" * 65536},
])
async def test_log_postprocessing_errors_are_safe_contract_observations(payload):
    async def logs(*args):
        return payload

    result = await registry_for(logs).get_recent_logs("owner", "demo", "api", NOW, NOW)
    assert_safe_error(result, "probe_contract_error")


async def test_source_log_truncation_is_preserved():
    async def logs(*args):
        return {"logs": [{"event": "task.started"}], "truncated": True}

    result = await registry_for(logs).get_recent_logs("owner", "demo", "api", NOW, NOW)
    assert result["status"] == "ok" and result["truncated"] is True


async def test_logs_are_clipped_before_whole_result_validation():
    async def logs(*args):
        return {"logs": [{"event": "task.started"}] * 10000}

    result = await registry_for(logs).get_recent_logs("owner", "demo", "api", NOW, NOW, limit=2)
    assert result["status"] == "ok" and result["truncated"] is True
    assert result["logs"] == [{"event": "task.started"}] * 2


async def test_log_byte_bound_includes_metadata_envelope_and_truncation_marker():
    async def logs(*args):
        return {"logs": [{"message": "a" * 32700}, {"message": "b" * 32700}], "component": "c" * 200}

    result = await registry_for(logs).get_recent_logs("owner", "demo", "api", NOW, NOW)
    assert result["status"] == "ok" and result["truncated"] is True
    assert len(result["logs"]) == 1
    assert result["component"] == "c" * 200
    assert len(json.dumps(result, ensure_ascii=False, allow_nan=False).encode("utf-8")) <= 65536


async def test_one_oversized_log_entry_returns_empty_bounded_truncated_logs():
    async def logs(*args):
        return {"logs": [{"message": "界" * 30000}]}

    result = await registry_for(logs).get_recent_logs("owner", "demo", "api", NOW, NOW)
    assert result["status"] == "ok" and result["truncated"] is True
    assert result["logs"] == []
