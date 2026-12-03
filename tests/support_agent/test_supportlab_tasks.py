"""L1b adapter boundaries; these tests do not claim a broker or worker process."""

import hashlib
import importlib
import socket
import subprocess
import sys
from contextlib import contextmanager
from types import SimpleNamespace

import pytest
from celery import Celery, shared_task
from celery import _state as celery_state
from kombu import Connection
from kombu.utils import functional
from redis.exceptions import ConnectionError as RedisConnectionError

from techresearch import supportlab_tasks as tasks

TASK_ID = "375694b4-6f99-461d-9ba3-b0b4393fd7de"
WORKER_ID = "supportlab@actual-host"
TEXT = "straße 中文\nExact input"
SECRET = "postgresql://operator:password@private-host/supportlab raw-body-secret"


def lab_error(code, message="固定安全错误"):
    from techresearch.supportlab_storage import LabTaskError

    return LabTaskError(code, message)


@pytest.fixture
def config(tmp_path):
    return SimpleNamespace(
        database_url="postgresql+psycopg://lab:lab@127.0.0.1:1/supportlab",
        broker_url="redis://127.0.0.1:1/0",
        queue="supportlab.test.tasks",
        downstream_url="http://127.0.0.1:1/work",
        downstream_timeout_seconds=0.5,
        broker_timeout_seconds=0.25,
        db_connect_timeout_seconds=1,
        worker_name="supportlab@%h",
        log_dir=tmp_path / "logs",
    )


@pytest.fixture
def app(config):
    celery = tasks.create_celery_app(config)
    yield celery
    celery.close()


class Store:
    """Explicit fake exposing only the specified durable store interface."""

    def __init__(self, status="accepted"):
        self.calls = []
        self.row = {
            "id": TASK_ID,
            "input_text": TEXT,
            "input_hash": hashlib.sha256(TEXT.encode("utf-8")).hexdigest(),
            "status": status,
            "worker_id": None,
            "result": None,
            "error_code": None,
        }
        self.start_error = self.write_error = None
        self.write_result = True

    def start(self, task_id, worker_id):
        self.calls.append(("start", task_id, worker_id))
        if self.start_error:
            raise self.start_error
        if self.row["status"] != "accepted":
            return None
        self.row.update(status="running", worker_id=worker_id)
        return dict(self.row)

    def succeed(self, task_id, worker_id, result, elapsed_ms):
        self.calls.append(("succeed", task_id, worker_id, result, elapsed_ms))
        if self.write_error:
            raise self.write_error
        if self.write_result:
            self.row.update(status="completed", result=result)
        return self.write_result

    def fail(self, task_id, worker_id, error_code, elapsed_ms):
        self.calls.append(("fail", task_id, worker_id, error_code, elapsed_ms))
        if self.write_error:
            raise self.write_error
        if self.write_result:
            self.row.update(status="failed", error_code=error_code)
        return self.write_result


class Downstream:
    def __init__(self, store, error=None):
        self.store, self.error = store, error
        self.calls = []

    def process(self, text, *, task_id):
        assert self.store.row["status"] == "running", "claim must commit before HTTP"
        self.calls.append((text, task_id))
        if self.error:
            raise self.error
        return {
            "task_id": task_id,
            "processed_text": text.upper(),
            "input_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
        }


class Logger:
    def __init__(self):
        self.calls = []

    def emit(self, event, **fields):
        self.calls.append((event, fields))
        return True


def test_celery_factory_is_independent_and_never_eager(app, config):
    assert app.main == "supportlab"
    assert app.conf.broker_url == config.broker_url
    assert app.conf.task_default_queue == config.queue
    assert app.conf.result_backend is None
    assert app.conf.task_always_eager is False
    assert app.conf.task_ignore_result is True
    assert app.conf.task_serializer == "json"
    assert set(app.conf.accept_content) == {"json"}
    assert "techresearch.support_run" not in app.tasks
    assert not app.conf.beat_schedule


def test_foreign_shared_task_before_factory_does_not_enter_the_lab_registry(config, monkeypatch):
    monkeypatch.setattr(celery_state, "_on_app_finalizers", set(celery_state._on_app_finalizers))
    foreign = Celery("foreign-before-lab", set_as_current=False)
    name = "foreign.before_supportlab_factory"

    @foreign.task(name=name, shared=True, lazy=False)
    def foreign_work():
        return "foreign"

    app = tasks.create_celery_app(config)
    try:
        assert name not in app.tasks
        assert foreign.tasks[name] is foreign_work
        assert foreign_work.run() == "foreign"
    finally:
        app.close()
        foreign.close()


def test_foreign_shared_task_broadcast_after_factory_does_not_enter_the_lab_registry(config, monkeypatch):
    monkeypatch.setattr(celery_state, "_on_app_finalizers", set(celery_state._on_app_finalizers))
    app = tasks.create_celery_app(config)
    foreign = Celery("foreign-after-lab", set_as_current=False)
    name = "foreign.after_supportlab_factory"
    app.finalize()
    foreign.finalize()
    try:
        @shared_task(name=name)
        def foreign_work():
            return "foreign"

        assert name not in app.tasks
        assert name in foreign.tasks
        assert foreign.tasks[name].run() == "foreign"
    finally:
        # shared_task broadcasts to every active Celery app in this process.
        # Remove only this test's synthetic name; keep all application tasks.
        for candidate in celery_state._get_active_apps():
            candidate._tasks.pop(name, None)
        app.close()
        foreign.close()


def test_publisher_uses_fixed_identity_queue_and_a_bounded_owned_connection(config):
    calls = []
    connection = object()

    class App:
        @contextmanager
        def connection_for_write(self, **kwargs):
            calls.append(("connection", kwargs))
            yield connection
            calls.append(("closed",))

        def send_task(self, name, **kwargs):
            calls.append(("send", name, kwargs))

    tasks.LabTaskPublisher(App(), config).publish(TASK_ID)
    options = calls[0][1]
    assert options["connect_timeout"] == config.broker_timeout_seconds
    assert options["transport_options"]["socket_connect_timeout"] == config.broker_timeout_seconds
    assert options["transport_options"]["socket_timeout"] == config.broker_timeout_seconds
    assert options["transport_options"]["max_retries"] == 0
    assert calls[1][0:2] == ("send", "supportlab.execute")
    sent = calls[1][2]
    assert sent["args"] == [TASK_ID]
    assert sent["task_id"] == TASK_ID
    assert sent["queue"] == config.queue
    assert sent["retry"] is False
    assert sent["connection"] is connection
    assert calls[-1] == ("closed",)


def test_real_kombu_initial_connection_attempt_is_not_retried(app, config, monkeypatch):
    attempts, sleeps = [], []

    def establish(connection):
        attempts.append(connection)
        raise RedisConnectionError(SECRET)

    monkeypatch.setattr(Connection, "_establish_connection", establish)
    monkeypatch.setattr(functional, "sleep", lambda seconds: sleeps.append(seconds))
    with pytest.raises(Exception) as caught:
        tasks.LabTaskPublisher(app, config).publish(TASK_ID)
    assert caught.value.code == "broker_publish_unknown"
    assert SECRET not in str(caught.value)
    assert len(attempts) == 1
    assert sleeps == []
    assert attempts[0].connect_timeout == config.broker_timeout_seconds
    assert attempts[0].transport_options["socket_timeout"] == config.broker_timeout_seconds


def test_publisher_has_no_eager_execution_path(app, config, monkeypatch):
    called = []

    @app.task(name="supportlab.execute", shared=False, lazy=False)
    def execute(task_id):
        raise AssertionError("publication must not execute tasks")

    @contextmanager
    def connection(**options):
        yield object()

    monkeypatch.setattr(app, "connection_for_write", connection)
    monkeypatch.setattr(app, "send_task", lambda name, **options: called.append((name, options)))
    tasks.LabTaskPublisher(app, config).publish(TASK_ID)
    assert called[0][0] == execute.name
    assert app.conf.task_always_eager is False


@pytest.mark.parametrize("task_id", [None, "", "not-a-uuid", "../private"])
def test_publisher_rejects_invalid_identity_before_connecting(task_id, config):
    class App:
        def connection_for_write(self, **options):
            raise AssertionError("invalid task must not connect")

    with pytest.raises(Exception) as caught:
        tasks.LabTaskPublisher(App(), config).publish(task_id)
    assert caught.value.code == "invalid_input"


def test_executor_claims_then_persists_exact_downstream_result_and_monotonic_duration(monkeypatch):
    store, logger = Store(), Logger()
    downstream = Downstream(store)
    times = iter((70.0, 70.125))
    monkeypatch.setattr(tasks, "monotonic", lambda: next(times), raising=False)
    result = tasks.execute_lab_task(store, TASK_ID, WORKER_ID, downstream, logger)
    assert result == {"task_id": TASK_ID, "status": "completed"}
    assert downstream.calls == [(TEXT, TASK_ID)]
    assert [call[0] for call in store.calls] == ["start", "succeed"]
    assert store.row["status"] == "completed"
    assert store.row["result"] == {
        "task_id": TASK_ID,
        "processed_text": TEXT.upper(),
        "input_sha256": hashlib.sha256(TEXT.encode("utf-8")).hexdigest(),
    }
    assert store.calls[-1][-1] == pytest.approx(125)
    events = [event for event, fields in logger.calls]
    assert events == [
        "task.received", "task.started", "downstream.request_started",
        "downstream.request_completed", "result.write_started", "result.write_committed",
    ]
    for _, fields in logger.calls:
        assert set(fields) <= {"task_id", "worker_id", "duration_ms", "error_code"}
        assert TEXT not in repr(fields)


@pytest.mark.parametrize("status", ["running", "completed", "failed"])
def test_duplicate_running_or_terminal_delivery_never_calls_downstream(status):
    store, logger = Store(status), Logger()
    original = dict(store.row)
    downstream = Downstream(store)
    assert tasks.execute_lab_task(store, TASK_ID, WORKER_ID, downstream, logger) == {
        "task_id": TASK_ID, "status": "skipped",
    }
    assert downstream.calls == []
    assert store.row == original
    assert [call[0] for call in store.calls] == ["start"]
    assert [event for event, _ in logger.calls] == ["task.received", "task.skipped"]


@pytest.mark.parametrize("code", ["downstream_timeout", "downstream_unavailable", "downstream_invalid_response"])
def test_known_downstream_failure_is_durable_and_safely_classified(code, monkeypatch):
    store, logger = Store(), Logger()
    downstream = Downstream(store, lab_error(code, SECRET))
    times = iter((1.0, 1.25))
    monkeypatch.setattr(tasks, "monotonic", lambda: next(times), raising=False)
    assert tasks.execute_lab_task(store, TASK_ID, WORKER_ID, downstream, logger) == {
        "task_id": TASK_ID, "status": "failed", "error_code": code,
    }
    assert store.row["status"] == "failed"
    assert store.row["error_code"] == code
    assert [call[0] for call in store.calls] == ["start", "fail"]
    assert store.calls[-1][-1] == pytest.approx(250)
    assert SECRET not in repr(logger.calls)
    assert logger.calls[-1][0] == "result.write_committed"


def test_unclassified_downstream_exception_does_not_invent_a_durable_cause():
    store, logger = Store(), Logger()
    with pytest.raises(Exception) as caught:
        tasks.execute_lab_task(store, TASK_ID, WORKER_ID, Downstream(store, RuntimeError(SECRET)), logger)
    assert caught.value.code == "task_execution_failed"
    assert SECRET not in str(caught.value)
    assert SECRET not in repr(logger.calls)
    assert store.row["status"] == "running"
    assert [call[0] for call in store.calls] == ["start"]


@pytest.mark.parametrize("error_code", [None, "downstream_timeout"])
def test_result_write_failure_preserves_running_and_never_claims_completion(error_code):
    store, logger = Store(), Logger()
    store.write_error = RuntimeError(SECRET)
    downstream_error = lab_error(error_code, SECRET) if error_code else None
    with pytest.raises(Exception) as caught:
        tasks.execute_lab_task(store, TASK_ID, WORKER_ID, Downstream(store, downstream_error), logger)
    assert caught.value.code == "result_store_unavailable"
    assert SECRET not in str(caught.value)
    assert SECRET not in repr(logger.calls)
    assert store.row["status"] == "running"
    assert len(store.calls) == 2, "an uncertain write must not trigger another terminal write"
    assert logger.calls[-1][0] == "result.write_error"
    assert not any(event == "result.write_committed" for event, _ in logger.calls)


@pytest.mark.parametrize("error_code", [None, "downstream_timeout"])
def test_refused_terminal_write_does_not_report_a_terminal_success(error_code):
    store = Store()
    store.write_result = False
    downstream_error = lab_error(error_code) if error_code else None
    with pytest.raises(Exception) as caught:
        tasks.execute_lab_task(store, TASK_ID, WORKER_ID, Downstream(store, downstream_error))
    assert caught.value.code == "worker_conflict"
    assert store.row["status"] == "running"


@pytest.mark.parametrize("error_code", ["not_found", "worker_conflict"])
def test_start_store_contract_errors_stay_safe_without_http(error_code):
    store, logger = Store(), Logger()
    store.start_error = lab_error(error_code, SECRET)
    downstream = Downstream(store)
    with pytest.raises(Exception) as caught:
        tasks.execute_lab_task(store, TASK_ID, WORKER_ID, downstream, logger)
    assert caught.value.code == error_code
    assert SECRET not in str(caught.value)
    assert downstream.calls == []


def test_unavailable_start_does_not_call_downstream_or_leak_connection_error():
    store = Store()
    store.start_error = RuntimeError(SECRET)
    downstream = Downstream(store)
    with pytest.raises(Exception) as caught:
        tasks.execute_lab_task(store, TASK_ID, WORKER_ID, downstream)
    assert caught.value.code == "result_store_unavailable"
    assert SECRET not in str(caught.value)
    assert downstream.calls == []


@pytest.mark.parametrize("text", [None, "", " \n", "bad\x00text", "x" * 2001])
def test_invalid_persisted_input_never_reaches_downstream(text):
    store = Store()
    store.row["input_text"] = text
    downstream = Downstream(store)
    with pytest.raises(Exception) as caught:
        tasks.execute_lab_task(store, TASK_ID, WORKER_ID, downstream)
    assert caught.value.code == "invalid_input"
    assert downstream.calls == []


def test_log_io_failure_does_not_change_the_database_outcome():
    class BrokenLogger:
        def emit(self, event, **fields):
            raise OSError(SECRET)

    store = Store()
    result = tasks.execute_lab_task(store, TASK_ID, WORKER_ID, Downstream(store), BrokenLogger())
    assert result["status"] == "completed"
    assert store.row["status"] == "completed"


def test_registered_bound_task_uses_real_apply_request_hostname(app):
    store = Store()
    task = tasks.register_lab_task(app, store, Downstream(store))
    assert task.name == "supportlab.execute"
    result = task.apply(args=[TASK_ID], task_id=TASK_ID, throw=True).get()
    assert result == {"task_id": TASK_ID, "status": "completed"}
    assert store.row["worker_id"] == socket.gethostname()
    assert store.row["worker_id"] != "supportlab@%h"


@pytest.mark.parametrize("hostname", [None, "", "   "])
def test_bound_task_requires_hostname_from_its_request(app, hostname):
    store = Store()
    downstream = Downstream(store)
    task = tasks.register_lab_task(app, store, downstream)
    task.push_request(hostname=hostname)
    try:
        with pytest.raises(Exception) as caught:
            task.run(TASK_ID)
    finally:
        task.pop_request()
    assert caught.value.code == "worker_identity_missing"
    assert store.calls == []
    assert downstream.calls == []


def test_importing_worker_or_tasks_never_loads_configuration_or_connects():
    code = """
import socket, sys
import sqlalchemy
from pydantic_settings import BaseSettings
def forbidden(*args, **kwargs):
    raise AssertionError('import must not perform runtime work')
socket.socket.connect = forbidden
sqlalchemy.create_engine = forbidden
BaseSettings.__init__ = forbidden
import techresearch.supportlab_tasks
import techresearch.supportlab_worker
assert 'techresearch.worker' not in sys.modules
assert 'techresearch.config' not in sys.modules
assert 'techresearch.storage' not in sys.modules
"""
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stderr


def test_worker_main_constructs_real_dependencies_lazily_and_starts_fixed_queue(config, monkeypatch):
    from techresearch import supportlab_worker as worker

    modules = {
        name: importlib.import_module(f"techresearch.supportlab_{name}")
        for name in ("config", "storage", "downstream", "logs")
    }
    calls = []
    sessions, store, downstream, logger = object(), object(), object(), object()

    class App:
        def worker_main(self, arguments):
            calls.append(("worker", arguments))

    celery = App()
    monkeypatch.setattr(modules["config"], "SupportLabSettings", lambda: config)
    monkeypatch.setattr(modules["storage"], "make_lab_sessions", lambda cfg: sessions)
    monkeypatch.setattr(modules["storage"], "LabTaskStore", lambda given: store if given is sessions else None)
    monkeypatch.setattr(modules["downstream"], "DownstreamClient", lambda cfg: downstream)
    monkeypatch.setattr(modules["logs"], "LabEventLogger", lambda directory, service: logger)
    monkeypatch.setattr(tasks, "create_celery_app", lambda cfg: celery)
    monkeypatch.setattr(tasks, "register_lab_task", lambda *args: calls.append(("register", args)))
    worker.main()
    assert calls[0] == ("register", (celery, store, downstream, logger))
    arguments = calls[1][1]
    assert arguments[0] == "worker"
    joined = " ".join(arguments)
    assert "--pool=prefork" in joined
    assert "--concurrency=1" in joined
    assert f"--queues={config.queue}" in joined
    assert f"--hostname={config.worker_name}" in joined
