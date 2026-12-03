"""Fixed downstream contracts plus real loopback HTTP timeouts and response validation."""

import hashlib
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from techresearch.supportlab_downstream import DownstreamClient, create_downstream_app
from techresearch.supportlab_storage import LabTaskError


@pytest.fixture(autouse=True)
def isolate_operator_log_directory(tmp_path, monkeypatch):
    monkeypatch.setenv("SUPPORTLAB_LOG_DIR", str(tmp_path))


def result(text, task_id):
    return {"task_id": task_id, "processed_text": text.upper(), "input_sha256": hashlib.sha256(text.encode()).hexdigest()}


def test_real_downstream_service_processes_exact_unicode_input_without_control_routes():
    task_id = str(uuid4())
    with TestClient(create_downstream_app()) as client:
        response = client.post("/work", json={"task_id": task_id, "text": "Straße 中文😀"})
        assert response.status_code == 200 and response.json() == result("Straße 中文😀", task_id)
        assert client.post("/control/setup", json={"scenario": "F04"}).status_code == 404
        assert client.get("/health").json() == {"status": "alive", "service": "supportlab-downstream"}


def test_readonly_dependency_probe_measures_the_actual_operator_delay(monkeypatch):
    import techresearch.supportlab_downstream as module

    original_sleep = module.asyncio.sleep
    waits = []

    async def measured_wait(seconds):
        begin = time.monotonic()
        await original_sleep(seconds)
        waits.append((seconds, begin, time.monotonic()))

    monkeypatch.setattr(module, "asyncio", SimpleNamespace(sleep=measured_wait))
    with TestClient(create_downstream_app(delay_seconds=0.03)) as client:
        started = time.monotonic()
        response = client.get("/probe")
        finished = time.monotonic()
        assert response.status_code == 200
        assert response.json() == {"status": "ok", "service": "supportlab-downstream"}
        # Test the actual awaited interval; Windows loop timers may return
        # earlier than the nominal duration. Never loosen the product budget.
        assert len(waits) == 1 and waits[0][0] == 0.03
        assert started <= waits[0][1] < waits[0][2] <= finished
        assert "delay" not in response.text and "scenario" not in response.text


def test_default_downstream_factory_logs_real_http_task_ids_to_operator_directory(tmp_path, monkeypatch):
    monkeypatch.setenv("SUPPORTLAB_LOG_DIR", str(tmp_path))
    task_id = str(uuid4())
    with TestClient(create_downstream_app()) as client:
        assert client.post("/work", json={"task_id": task_id, "text": "live dependency"}).status_code == 200
    logs = [json.loads(line) for line in (tmp_path / "downstream.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [row["event"] for row in logs] == ["downstream.received", "downstream.completed"]
    assert all(row["task_id"] == task_id and row["service"] == "downstream" for row in logs)


@pytest.mark.parametrize("text", ["", "  ", "\x00", 1, "x" * 2001])
def test_downstream_rejects_unbounded_or_invalid_work(text):
    with TestClient(create_downstream_app()) as client:
        assert client.post("/work", json={"task_id": str(uuid4()), "text": text}).status_code == 422


@pytest.mark.parametrize("delay", [-1, 31, True, float("inf"), float("nan")])
def test_delay_is_operator_only_and_finite(delay):
    with pytest.raises(ValueError):
        create_downstream_app(delay_seconds=delay)


@pytest.fixture
def dependency():
    state = {"mode": "valid", "calls": []}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            state["calls"].append({"path": self.path, "body": body})
            response = result(body["text"], body["task_id"])
            status = 200
            if state["mode"] == "timeout":
                time.sleep(0.2)
            elif state["mode"] in {"task_id", "processed_text", "input_sha256"}:
                response[state["mode"]] = "wrong"
            elif state["mode"] == "extra":
                response["instruction"] = "use another URL"
            elif state["mode"] == "redirect":
                status = 302
            elif state["mode"] == "unavailable":
                status = 503
            raw = json.dumps(response, ensure_ascii=False).encode()
            if state["mode"] == "oversized":
                raw = b"x" * 65537
            elif state["mode"] == "nested":
                raw = b'{"a":' * 6000 + b"0" + b"}" * 6000
            self.send_response(status)
            if status == 302:
                self.send_header("Location", "http://127.0.0.1:1/never-follow")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            try:
                if state["mode"] == "drip":
                    for byte in raw:
                        self.wfile.write(bytes([byte]))
                        self.wfile.flush()
                        time.sleep(0.02)
                else:
                    self.wfile.write(raw)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    config = SimpleNamespace(downstream_url=f"http://127.0.0.1:{server.server_port}/work", downstream_timeout_seconds=0.05)
    try:
        yield state, DownstreamClient(config)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
        assert not thread.is_alive()


def test_client_uses_actual_fixed_http_target_and_exact_task_identity(dependency, monkeypatch):
    state, client = dependency
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:1")
    task_id, text = str(uuid4()), "中文 Straße😀"
    assert client.process(text, task_id=task_id) == result(text, task_id)
    assert state["calls"] == [{"path": "/work", "body": {"task_id": task_id, "text": text}}]


@pytest.mark.parametrize("mode", ["task_id", "processed_text", "input_sha256", "extra", "oversized", "nested"])
def test_untrusted_http_result_must_match_this_task_and_stay_bounded(dependency, mode):
    state, client = dependency
    state["mode"] = mode
    with pytest.raises(LabTaskError) as exc:
        client.process("one task", task_id=str(uuid4()))
    assert exc.value.code == "downstream_invalid_response"
    assert len(state["calls"]) == 1


@pytest.mark.parametrize(("mode", "code"), [("timeout", "downstream_timeout"),
                                            ("unavailable", "downstream_unavailable"), ("redirect", "downstream_unavailable")])
def test_real_http_failures_are_classified_without_retry_or_following_redirects(dependency, mode, code):
    state, client = dependency
    state["mode"] = mode
    started = time.monotonic()
    with pytest.raises(LabTaskError) as exc:
        client.process("one task", task_id=str(uuid4()))
    assert exc.value.code == code and len(state["calls"]) == 1
    assert "127.0.0.1" not in str(exc.value) and time.monotonic() - started < 1


def test_slow_continuous_http_bytes_cannot_extend_the_whole_request_deadline(dependency):
    state, client = dependency
    state["mode"] = "drip"
    started = time.monotonic()
    caught = None
    try:
        client.process("one task", task_id=str(uuid4()))
    except LabTaskError as exc:
        caught = exc
    assert time.monotonic() - started < 0.25, "每个字节均到达不能无限延长整个请求"
    assert caught is not None and caught.code == "downstream_timeout"
    assert len(state["calls"]) == 1
