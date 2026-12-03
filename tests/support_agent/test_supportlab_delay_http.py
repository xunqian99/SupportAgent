"""Dynamic dependency configuration through actual ASGI routes.

The sleep boundary is controlled here: these tests prove per-request file reads
and cancellation semantics, not an actual five-second HTTP fault.
"""

import asyncio
import hashlib
import json
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest

import techresearch.supportlab_downstream as downstream

UNAVAILABLE = {
    "detail": {
        "code": "dependency_configuration_unavailable",
        "message": "下游配置当前不可用",
    }
}


class EventRecorder:
    def __init__(self):
        self.rows = []

    def emit(self, event, **fields):
        self.rows.append({"event": event, **fields})


@pytest.fixture(autouse=True)
def isolated_delay_environment(tmp_path, monkeypatch):
    monkeypatch.delenv("SUPPORTLAB_DELAY_DIR", raising=False)
    monkeypatch.delenv("SUPPORTLAB_INSTANCE_ID", raising=False)
    monkeypatch.setenv("SUPPORTLAB_LOG_DIR", str(tmp_path / "logs"))


def publish(directory, instance_id, milliseconds):
    """Fixture writer independent of the product reader/writer implementation."""
    directory.mkdir(parents=True, exist_ok=True)
    payload = {
        "schema_version": "supportlab-delay-v1",
        "instance_id": instance_id,
        "delay_ms": milliseconds,
    }
    temporary = directory / (".fixture-" + uuid4().hex + ".tmp")
    temporary.write_bytes(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    temporary.replace(directory / "delay.json")


async def request(client, path, task_id=None):
    if path == "/probe":
        return await client.get(path)
    return await client.post(
        path, json={"task_id": task_id or str(uuid4()), "text": "Straße 中文😀"}
    )


def expected_work(task_id):
    text = "Straße 中文😀"
    return {
        "task_id": task_id,
        "processed_text": text.upper(),
        "input_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
    }


def client_for(app):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://lab")


async def test_both_routes_reread_atomic_file_changes_in_the_same_process(tmp_path, monkeypatch):
    directory, instance = tmp_path / "private-runtime", uuid4().hex
    recorder, sleeps = EventRecorder(), []

    async def controlled_sleep(seconds):
        sleeps.append(seconds)

    monkeypatch.setattr(downstream, "asyncio", SimpleNamespace(sleep=controlled_sleep))
    publish(directory, instance, 0)
    app = downstream.create_downstream_app(
        delay_directory=directory, instance_id=instance, logger=recorder
    )
    async with client_for(app) as client:
        for milliseconds in (0, 5000, 0):
            publish(directory, instance, milliseconds)
            task_id = str(uuid4())
            work = await request(client, "/work", task_id)
            probe = await request(client, "/probe")
            assert work.status_code == 200 and work.json() == expected_work(task_id)
            assert probe.status_code == 200
            assert probe.json() == {"status": "ok", "service": "supportlab-downstream"}
        (directory / "delay.json").unlink()
        assert (await request(client, "/work")).json() == UNAVAILABLE
        assert (await request(client, "/probe")).json() == UNAVAILABLE
        assert (await client.post("/control/setup", json={"scenario": "F04"})).status_code == 404
    assert [seconds for seconds in sleeps if seconds] == [5, 5]
    # The logger is the real app boundary; it receives no operator configuration.
    assert all(set(row) == {"event", "task_id"} for row in recorder.rows)
    assert str(directory) not in json.dumps(recorder.rows, ensure_ascii=False)
    assert instance not in json.dumps(recorder.rows, ensure_ascii=False)


@pytest.mark.parametrize("path", ["/work", "/probe"])
@pytest.mark.parametrize("failure", ["missing", "malformed", "wrong_instance"])
async def test_unavailable_config_returns_safe_503_without_static_fallback(
    tmp_path, monkeypatch, path, failure
):
    directory, instance = tmp_path / "operator-private-path", uuid4().hex
    directory.mkdir()
    if failure == "malformed":
        (directory / "delay.json").write_bytes(b"not-json-private-file-content")
    elif failure == "wrong_instance":
        publish(directory, uuid4().hex, 5000)
    recorder = EventRecorder()

    async def forbidden_sleep(seconds):
        raise AssertionError("invalid configured state cannot silently use another delay")

    monkeypatch.setattr(downstream, "asyncio", SimpleNamespace(sleep=forbidden_sleep))
    app = downstream.create_downstream_app(
        delay_directory=directory, instance_id=instance, logger=recorder
    )
    async with client_for(app) as client:
        response = await request(client, path)
        assert response.status_code == 503 and response.json() == UNAVAILABLE
        assert (await client.get("/health")).json() == {
            "status": "alive", "service": "supportlab-downstream"
        }
    assert "private" not in response.text and "scenario" not in response.text
    assert not any(row["event"] == "downstream.completed" for row in recorder.rows)
    assert all(set(row) == {"event", "task_id"} for row in recorder.rows)


async def test_factory_environment_enables_per_request_reads(tmp_path, monkeypatch):
    directory, instance = tmp_path / "runtime-from-environment", uuid4().hex
    publish(directory, instance, 0)
    monkeypatch.setenv("SUPPORTLAB_DELAY_DIR", str(directory))
    monkeypatch.setenv("SUPPORTLAB_INSTANCE_ID", instance)
    waits = []

    async def controlled_sleep(seconds):
        waits.append(seconds)

    monkeypatch.setattr(downstream, "asyncio", SimpleNamespace(sleep=controlled_sleep))
    app = downstream.create_downstream_app(logger=EventRecorder())
    async with client_for(app) as client:
        assert (await request(client, "/probe")).status_code == 200
        publish(directory, instance, 5000)
        assert (await request(client, "/probe")).status_code == 200
    assert [seconds for seconds in waits if seconds] == [5]


async def test_explicit_factory_arguments_override_unrelated_environment(tmp_path, monkeypatch):
    directory, instance = tmp_path / "explicit-runtime", uuid4().hex
    publish(directory, instance, 0)
    monkeypatch.setenv("SUPPORTLAB_DELAY_DIR", str(tmp_path / "not-the-selected-directory"))
    monkeypatch.setenv("SUPPORTLAB_INSTANCE_ID", uuid4().hex)
    app = downstream.create_downstream_app(
        delay_directory=directory, instance_id=instance, logger=EventRecorder()
    )
    async with client_for(app) as client:
        assert (await request(client, "/probe")).status_code == 200


async def test_instance_metadata_alone_does_not_enable_dynamic_mode(monkeypatch):
    monkeypatch.setenv("SUPPORTLAB_INSTANCE_ID", "existing-general-instance-metadata")
    app = downstream.create_downstream_app(logger=EventRecorder())
    async with client_for(app) as client:
        task_id = str(uuid4())
        response = await request(client, "/work", task_id)
        assert response.status_code == 200 and response.json() == expected_work(task_id)


@pytest.mark.parametrize("case", ["empty_argument", "empty_environment", "missing_instance", "mixed_static"])
def test_dynamic_mode_rejects_incomplete_or_conflicting_startup_configuration(
    tmp_path, monkeypatch, case
):
    directory, instance = tmp_path / "runtime", uuid4().hex
    arguments = {"delay_directory": directory, "instance_id": instance, "logger": EventRecorder()}
    if case == "empty_argument":
        arguments["delay_directory"] = ""
    elif case == "empty_environment":
        arguments.pop("delay_directory")
        monkeypatch.setenv("SUPPORTLAB_DELAY_DIR", "")
    elif case == "missing_instance":
        arguments.pop("instance_id")
    else:
        arguments["delay_seconds"] = 0.03
    with pytest.raises(ValueError):
        downstream.create_downstream_app(**arguments)


async def test_reset_affects_new_requests_without_cancelling_started_wait(tmp_path, monkeypatch):
    directory, instance = tmp_path / "runtime", uuid4().hex
    publish(directory, instance, 5000)
    entered, release, waits = asyncio.Event(), asyncio.Event(), []

    async def controlled_sleep(seconds):
        waits.append(seconds)
        if seconds:
            entered.set()
            await release.wait()

    monkeypatch.setattr(downstream, "asyncio", SimpleNamespace(sleep=controlled_sleep))
    app = downstream.create_downstream_app(
        delay_directory=directory, instance_id=instance, logger=EventRecorder()
    )
    async with client_for(app) as client:
        pending = asyncio.create_task(request(client, "/probe"))
        try:
            await asyncio.wait_for(entered.wait(), timeout=1)
            publish(directory, instance, 0)
            assert not pending.done(), "reset changes future reads, not a wait already begun"
            assert (await request(client, "/probe")).status_code == 200
            assert not pending.done()
            release.set()
            assert (await asyncio.wait_for(pending, timeout=1)).status_code == 200
        finally:
            release.set()
            if not pending.done():
                pending.cancel()
            await asyncio.gather(pending, return_exceptions=True)
    assert [seconds for seconds in waits if seconds] == [5]


async def test_external_cancellation_propagates_without_logging_false_completion(tmp_path, monkeypatch):
    directory, instance = tmp_path / "runtime", uuid4().hex
    publish(directory, instance, 5000)
    entered, release, recorder = asyncio.Event(), asyncio.Event(), EventRecorder()

    async def controlled_sleep(seconds):
        if seconds:
            entered.set()
            await release.wait()

    monkeypatch.setattr(downstream, "asyncio", SimpleNamespace(sleep=controlled_sleep))
    app = downstream.create_downstream_app(
        delay_directory=directory, instance_id=instance, logger=recorder
    )
    cancelled_id, next_id = str(uuid4()), str(uuid4())
    async with client_for(app) as client:
        pending = asyncio.create_task(request(client, "/work", cancelled_id))
        try:
            await asyncio.wait_for(entered.wait(), timeout=1)
            pending.cancel()
            with pytest.raises(asyncio.CancelledError):
                await pending
            assert {"event": "downstream.received", "task_id": cancelled_id} in recorder.rows
            assert {"event": "downstream.completed", "task_id": cancelled_id} not in recorder.rows
            publish(directory, instance, 0)
            assert (await request(client, "/work", next_id)).status_code == 200
            assert {"event": "downstream.completed", "task_id": next_id} in recorder.rows
        finally:
            release.set()
            if not pending.done():
                pending.cancel()
            await asyncio.gather(pending, return_exceptions=True)
