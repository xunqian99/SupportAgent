"""F2a: real Celery/Kombu connection policy without a socket or database.

Only the final transport connection attempt and retry clock/sleep are scripted.
The real task publication path must not retry an initial broker connection.
"""

import pytest
from celery import Celery
from kombu import Connection
from kombu.exceptions import OperationalError
from kombu.utils import functional
from redis.exceptions import ConnectionError as RedisConnectionError


def test_formal_sender_does_not_retry_initial_kombu_connection(monkeypatch):
    from techresearch import worker

    app = Celery(
        "publication-connection-policy-test",
        broker="redis://127.0.0.1:1/0",
        set_as_current=False,
    )

    @app.task(name="techresearch.support_run", shared=False, lazy=False)
    def task(run_id):
        raise AssertionError("publication must never execute a task eagerly")

    attempts, backoffs = [], []
    elapsed = [0.0]

    def establish(connection):
        attempts.append(True)
        elapsed[0] += 0.001
        raise RedisConnectionError("scripted unavailable broker")

    def sleep(seconds):
        backoffs.append(seconds)
        elapsed[0] += seconds

    monkeypatch.setattr(worker, "celery", app)
    monkeypatch.setattr(worker, "support_run", task)
    monkeypatch.setattr(Connection, "_establish_connection", establish)
    monkeypatch.setattr(functional, "time", lambda: elapsed[0])
    monkeypatch.setattr(functional, "sleep", sleep)
    try:
        with pytest.raises(OperationalError, match="scripted unavailable broker"):
            worker._publish_support_run("connection-policy-run", "connection-policy-outbox")
        assert len(attempts) == 1, "initial broker connection must not retry behind retry=False"
        assert backoffs == [], "the sender must leave retry scheduling to the durable outbox"
    finally:
        app.close()
