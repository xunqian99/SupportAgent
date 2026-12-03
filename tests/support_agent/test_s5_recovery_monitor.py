"""Independent database monitor must not depend on a Celery consumer."""

import asyncio
import inspect
import json
from threading import Event

import pytest

from techresearch.support import monitor
from techresearch.support.scanning import RecoveryScanUnavailable, SupportRecoveryScanner

from .test_s5_recovery_scan import create, facts
from .test_s5_recovery_scan import scan_case as scan_case


async def test_independent_monitor_uses_real_pg_without_a_celery_sender(scan_case):
    made, _ = create(scan_case)
    stopped = asyncio.Event()
    results = []

    def observed(result):
        results.append(result)
        stopped.set()

    await monitor.serve(
        SupportRecoveryScanner(scan_case[2]), stop_event=stopped, on_result=observed
    )
    assert results and results[0]["status"] == "completed"
    assert results[0]["requeued"] == 1
    assert facts(scan_case, made["run_id"])["run"]["attempt"] == 1


async def test_monitor_continues_after_safe_scan_failure_and_stops_before_next_round():
    stopped = asyncio.Event()
    calls, output = [], []

    class Scanner:
        def scan(self):
            calls.append(True)
            if len(calls) == 1:
                raise RecoveryScanUnavailable()
            return {"examined": 0, "requeued": 0, "closed": 0, "skipped": 0}

    def observed(result):
        output.append(result)
        if len(output) == 2:
            stopped.set()

    await asyncio.wait_for(
        monitor.serve(Scanner(), interval=0.01, stop_event=stopped, on_result=observed), timeout=2
    )
    assert len(calls) == 2
    assert output[0] == {"status": "failed", "code": "recovery_scan_unavailable"}
    assert output[1]["status"] == "completed"


async def test_stopped_monitor_does_not_start_database_work():
    stopped = asyncio.Event()
    stopped.set()

    class Scanner:
        def scan(self):
            raise AssertionError("a stopped monitor must not scan")

    await monitor.serve(Scanner(), stop_event=stopped)


async def test_monitor_cancellation_drains_its_inflight_database_thread():
    entered, release, finished = Event(), Event(), Event()

    class Scanner:
        def scan(self):
            entered.set()
            release.wait(timeout=2)
            finished.set()
            return {"examined": 0, "requeued": 0, "closed": 0, "skipped": 0}

    task = asyncio.create_task(monitor.serve(Scanner()))
    try:
        assert await asyncio.to_thread(entered.wait, 1), "monitor must dispatch actual work"
        task.cancel()
        await asyncio.sleep(0.02)
        assert not task.done(), "cancellation must wait for the database thread"
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert finished.is_set()
    finally:
        release.set()
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


@pytest.mark.parametrize("interval", [0, -1, float("nan"), float("inf"), True])
async def test_monitor_rejects_invalid_intervals(interval):
    with pytest.raises(ValueError):
        await monitor.serve(object(), interval=interval)


def test_monitor_defaults_to_fifteen_seconds_and_once_is_safe(capsys):
    assert inspect.signature(monitor.serve).parameters["interval"].default == 15

    class Scanner:
        def scan(self):
            raise RecoveryScanUnavailable()

    assert monitor.once(Scanner()) == 1
    assert (
        capsys.readouterr().out.strip()
        == '{"status": "failed", "code": "recovery_scan_unavailable"}'
    )


def test_once_cli_uses_configured_database_scanner(scan_case, monkeypatch, capsys):
    made, _ = create(scan_case)
    monkeypatch.setattr(monitor, "make_sessions", lambda config: scan_case[0])
    assert monitor.main(["--once"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "completed" and result["requeued"] == 1
    assert facts(scan_case, made["run_id"])["run"]["attempt"] == 1


def test_invalid_cli_interval_fails_before_loading_connections(monkeypatch, capsys):
    def forbidden():
        raise AssertionError("invalid input must not load database configuration")

    monkeypatch.setattr(monitor, "settings", forbidden)
    with pytest.raises(SystemExit) as caught:
        monitor.main(["--interval", "0"])
    assert caught.value.code == 2
    assert "扫描间隔" in capsys.readouterr().err
