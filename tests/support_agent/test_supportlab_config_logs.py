"""L1 operator configuration and safe operational logs; no external services."""

import json
from datetime import datetime
from uuid import uuid4

import pytest
from pydantic import ValidationError

from techresearch.supportlab_config import SupportLabSettings
from techresearch.supportlab_logs import LabEventLogger


def config(**changes):
    values = {"database_url": "postgresql+psycopg://lab:private-pass@127.0.0.1:15435/supportlab",
              "broker_url": "redis://:broker-pass@127.0.0.1:16391/0", "downstream_url": "http://127.0.0.1:18202/work"}
    return SupportLabSettings(_env_file=None, **(values | changes))


def test_lab_configuration_is_independent_and_hides_database_and_broker_credentials():
    value = config()
    assert value.queue == "supportlab.tasks" and value.worker_name == "supportlab@%h"
    assert value.downstream_timeout_seconds == 2 and value.broker_timeout_seconds == 1
    assert "private-pass" not in repr(value) and "broker-pass" not in repr(value)


@pytest.mark.parametrize(("field", "bad"), [
    ("database_url", "postgresql+psycopg://lab:pw@localhost/research"),
    ("database_url", "sqlite:///supportlab"), ("database_url", "postgresql+psycopg://lab@db/supportlab?options=override"),
    ("database_url", "not-a-url"),
    ("broker_url", "amqp://guest:guest@localhost/"), ("broker_url", "redis://localhost/0?socket_timeout=999"),
    ("queue", "celery"), ("queue", "supportlab.bad queue"),
    ("downstream_url", "http://secret:password@localhost/work"), ("downstream_url", "http://localhost/elsewhere"),
    ("downstream_url", "http://localhost/work?target=other"), ("downstream_url", "http://localhost/work#other"),
    ("downstream_timeout_seconds", 0), ("downstream_timeout_seconds", float("nan")),
    ("downstream_timeout_seconds", 31), ("broker_timeout_seconds", float("inf")),
    ("broker_timeout_seconds", 6), ("db_connect_timeout_seconds", 0), ("db_connect_timeout_seconds", True),
    ("worker_name", "agent-worker"),
])
def test_operator_config_rejects_shared_or_unbounded_targets(field, bad):
    with pytest.raises((ValueError, ValidationError)):
        config(**{field: bad})


def test_event_is_one_small_json_line_without_user_input(tmp_path):
    task_id = str(uuid4())
    logger = LabEventLogger(tmp_path, "worker")
    assert logger.emit("downstream.request_completed", task_id=task_id, worker_id="supportlab@node", duration_ms=3.2)
    raw = (tmp_path / "worker.jsonl").read_bytes()
    assert raw.count(b"\n") == 1 and len(raw) <= 2048
    event = json.loads(raw)
    assert event == {"observed_at": event["observed_at"], "service": "worker", "event": "downstream.request_completed",
                     "task_id": task_id, "worker_id": "supportlab@node", "duration_ms": 3.2}
    assert datetime.fromisoformat(event["observed_at"]).utcoffset() is not None


@pytest.mark.parametrize(("event", "fields"), [
    ("scenario.applied", {}), ("task.started", {"text": "private input"}),
    ("task.started", {"url": "postgresql://secret"}), ("task.started", {"task_id": "not-a-uuid"}),
    ("task.started", {"worker_id": "worker\npassword"}), ("task.started", {"duration_ms": -1}),
    ("task.started", {"duration_ms": float("nan")}), ("task.started", {"duration_ms": True}),
    ("task.started", {"error_code": "private-secret-detail"}),
])
def test_invalid_or_private_log_fields_do_not_create_a_file(tmp_path, event, fields):
    with pytest.raises(ValueError):
        LabEventLogger(tmp_path, "api").emit(event, **fields)
    assert not list(tmp_path.iterdir())


def test_log_service_cannot_select_an_arbitrary_path(tmp_path):
    with pytest.raises(ValueError):
        LabEventLogger(tmp_path, "../private")


def test_runtime_log_io_failure_is_reported_without_exposing_exception(tmp_path, monkeypatch, capsys):
    import techresearch.supportlab_logs as module

    logger = LabEventLogger(tmp_path, "api")
    monkeypatch.setattr(module.os, "open", lambda *a, **k: (_ for _ in ()).throw(OSError("private password detail")))
    assert logger.emit("task.accepted", task_id=str(uuid4())) is False
    assert not capsys.readouterr().err


def test_timeout_configuration_accepts_an_explicit_environment_integer(monkeypatch):
    monkeypatch.setenv("SUPPORTLAB_DB_CONNECT_TIMEOUT_SECONDS", "2")
    assert config().db_connect_timeout_seconds == 2


def test_log_close_error_returns_false_after_releasing_its_descriptor(tmp_path, monkeypatch):
    import techresearch.supportlab_logs as module

    real_close = module.os.close

    def close_then_error(descriptor):
        real_close(descriptor)
        raise OSError("private close detail")

    monkeypatch.setattr(module.os, "close", close_then_error)
    assert LabEventLogger(tmp_path, "api").emit("task.accepted", task_id=str(uuid4())) is False
