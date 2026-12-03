"""F2a: real PG outbox boundaries; sender is explicitly injected here.

These cases are not a Redis/consumer/worker-process acceptance. F2b supplies it.
"""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path
from threading import Barrier

import pytest
from sqlalchemy import event, func, select

from techresearch.storage import SupportRun, SupportRunOutbox
from techresearch.support.leases import bound_probe_time
from techresearch.support.publication import PublicationUnavailable, SupportRunPublisher

from .test_s5_recovery_scan import create, facts
from .test_s5_recovery_scan import scan_case as scan_case


def publisher(case, calls, **options):
    service = SupportRunPublisher(
        case[0], lambda run_id, task_id: calls.append((run_id, task_id)), **options
    )
    service.clock = case[4]
    return service


def test_pending_publish_commits_after_sender_and_same_record_is_not_sent_twice(scan_case):
    made, _ = create(scan_case, published_age=None)
    before = facts(scan_case, made["run_id"])
    calls = []

    def send(run_id, task_id):
        assert facts(scan_case, run_id)["support_run_outbox"][0]["published_at"] is None
        calls.append((run_id, task_id))
        scan_case[4].advance(1)

    service = SupportRunPublisher(scan_case[0], send)
    service.clock = scan_case[4]
    assert service.publish() == 1
    after = facts(scan_case, made["run_id"])
    assert (
        after["run"] == before["run"]
        and after["support_run_events"] == before["support_run_events"]
    )
    assert after["support_run_outbox"][0]["published_at"] == scan_case[4].instant
    assert calls == [(made["run_id"], before["support_run_outbox"][0]["id"])]
    assert service.publish() == 0 and len(calls) == 1


@pytest.mark.parametrize(
    "status", ["completed", "partial", "failed", "cancelled", "timed_out", "awaiting_input"]
)
def test_terminal_pending_is_not_marked_published_or_sent(scan_case, status):
    made, _ = create(scan_case, status=status, published_age=None)
    before = facts(scan_case, made["run_id"])
    calls = []
    assert publisher(scan_case, calls).publish() == 0
    assert calls == [] and facts(scan_case, made["run_id"]) == before


@pytest.mark.parametrize("offset,expected", [(-0.000001, 0), (0, 1), (0.000001, 1)])
def test_publisher_does_not_redeliver_a_healthy_worker_lease(scan_case, offset, expected):
    made, _ = create(scan_case, status="running", published_age=None)
    with scan_case[0]() as session:
        expiry = session.get(SupportRun, made["run_id"]).lease_until
    scan_case[4].instant = expiry + timedelta(seconds=offset)
    calls = []
    before = facts(scan_case, made["run_id"])
    assert publisher(scan_case, calls).publish() == expected
    assert len(calls) == expected
    assert facts(scan_case, made["run_id"])["run"] == before["run"]


def test_already_published_and_ineligible_pending_do_not_starve_batch(scan_case):
    for _ in range(3):
        create(scan_case, status="failed", published_age=None)
        create(scan_case, status="running", published_age=None)
        create(scan_case, published_age=30)
    expected = [create(scan_case, published_age=None)[0]["run_id"] for _ in range(3)]
    calls = []
    service = publisher(scan_case, calls, batch_size=2)
    assert service.publish() == 2 and service.publish() == 1 and service.publish() == 0
    assert {run_id for run_id, _ in calls} == set(expected)


@pytest.mark.parametrize("change", ["cancel", "claim"])
def test_state_is_read_again_after_locking_outbox(scan_case, monkeypatch, change):
    sessions, owner, runtime, store, _ = scan_case
    made, _ = create(scan_case, published_age=None)
    original = runtime._locked_run

    def bounded(session, owner_id, run_id):
        bound_probe_time(session, 700)
        return original(session, owner_id, run_id)

    monkeypatch.setattr(runtime, "_locked_run", bounded)
    changed = []

    def after(connection, cursor, statement, parameters, context, many):
        if not changed and "FOR UPDATE OF" in statement and "support_run_outbox" in statement:
            changed.append(True)
            if change == "cancel":
                store.cancel(owner, made["run_id"])
            else:
                assert runtime.claim(owner, made["run_id"])

    engine = sessions.kw["bind"]
    event.listen(engine, "after_cursor_execute", after)
    try:
        calls = []
        assert publisher(scan_case, calls).publish() == 0
        assert changed and calls == []
    finally:
        event.remove(engine, "after_cursor_execute", after)


@pytest.mark.parametrize("failure", ["sender", "commit"])
def test_sent_but_uncommitted_message_is_redelivered_with_same_identity(scan_case, failure):
    made, _ = create(scan_case, published_age=None)
    before = facts(scan_case, made["run_id"])
    calls = []

    def send(run_id, task_id):
        calls.append((run_id, task_id))
        if failure == "sender":
            raise OSError("PRIVATE_BROKER_URI after an uncertain send")

    service = SupportRunPublisher(scan_case[0], send)
    engine = scan_case[0].kw["bind"]

    def commit_error(connection):
        raise OSError("PRIVATE_COMMIT secret")

    if failure == "commit":
        event.listen(engine, "commit", commit_error)
    try:
        with pytest.raises(PublicationUnavailable) as caught:
            service.publish()
        assert "PRIVATE" not in str(caught.value)
    finally:
        if failure == "commit":
            event.remove(engine, "commit", commit_error)
    assert calls and facts(scan_case, made["run_id"]) == before
    service = publisher(scan_case, calls)
    assert service.publish() == 1 and calls[0] == calls[1]
    owner, runtime = scan_case[1], scan_case[2]
    assert runtime.claim(owner, made["run_id"]).attempt == 1
    assert runtime.claim(owner, made["run_id"]) is None


def test_batch_failure_preserves_all_pending_markers_and_run_states(scan_case):
    made = [create(scan_case, published_age=None)[0] for _ in range(2)]
    before = [facts(scan_case, item["run_id"]) for item in made]
    calls = []

    def send(run_id, task_id):
        calls.append((run_id, task_id))
        if len(calls) == 2:
            raise RuntimeError("PRIVATE_SENDER_FAILURE")

    with pytest.raises(PublicationUnavailable):
        SupportRunPublisher(scan_case[0], send).publish()
    assert len(calls) == 2
    assert [facts(scan_case, item["run_id"]) for item in made] == before


def test_publisher_skip_locked_and_concurrent_dispatch(scan_case):
    made = [create(scan_case, published_age=None)[0] for _ in range(2)]
    calls, barrier = [], Barrier(2)
    sessions = scan_case[0]
    with sessions.begin() as holder:
        holder.scalar(
            select(SupportRunOutbox)
            .where(SupportRunOutbox.run_id == made[0]["run_id"])
            .with_for_update()
        )

        def publish():
            barrier.wait(timeout=3)
            return publisher(scan_case, calls).publish()

        with ThreadPoolExecutor(max_workers=2) as pool:
            jobs = [pool.submit(publish) for _ in range(2)]
            counts = [job.result(timeout=4) for job in jobs]
    assert sum(counts) == 1 and calls[0][0] == made[1]["run_id"]
    assert publisher(scan_case, calls).publish() == 1
    assert len({task_id for _, task_id in calls}) == 2


def test_actual_database_publication_clock_ignores_host_now(scan_case, monkeypatch):
    from techresearch import worker

    made, _ = create(scan_case, published_age=None)
    monkeypatch.setattr(worker, "make_sessions", lambda config: scan_case[0])
    monkeypatch.setattr(worker, "now", lambda: scan_case[4].instant - timedelta(days=100))
    monkeypatch.setattr(worker.support_run, "apply_async", lambda **kwargs: None)
    with scan_case[0]() as session:
        before = session.scalar(select(func.clock_timestamp()))
    assert worker.support_run_dispatch.run() == 1
    actual = facts(scan_case, made["run_id"])["support_run_outbox"][0]["published_at"]
    with scan_case[0]() as session:
        after = session.scalar(select(func.clock_timestamp()))
    assert before <= actual <= after


def test_worker_sender_uses_bounded_explicit_connection_and_disables_hidden_retries(
    scan_case, monkeypatch
):
    from techresearch import worker

    made, _ = create(scan_case, published_age=None)
    connections, sends, closed = [], [], []

    class Connection:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            closed.append(True)

    connection = Connection()

    def factory(**options):
        connections.append(options)
        return connection

    monkeypatch.setattr(worker, "make_sessions", lambda config: scan_case[0])
    monkeypatch.setattr(worker.celery, "connection_for_write", factory)
    monkeypatch.setattr(worker.support_run, "apply_async", lambda **kwargs: sends.append(kwargs))
    assert worker.support_run_dispatch.run() == 1
    assert connections == [
        {
            "connect_timeout": 2,
            "transport_options": {
                "socket_connect_timeout": 2,
                "socket_timeout": 2,
                "retry_on_timeout": False,
                "max_retries": 0,
            },
        }
    ]
    assert sends[0]["args"] == [made["run_id"]] and sends[0]["connection"] is connection
    assert sends[0]["retry"] is False and closed == [True]


def test_committed_marker_with_lost_reply_does_not_publish_again(scan_case):
    made, _ = create(scan_case, published_age=None)
    calls = []

    def lost(session):
        raise OSError("PRIVATE_RESPONSE_LOST")

    event.listen(scan_case[0].class_, "after_commit", lost)
    try:
        with pytest.raises(PublicationUnavailable):
            publisher(scan_case, calls).publish()
    finally:
        event.remove(scan_case[0].class_, "after_commit", lost)
    assert facts(scan_case, made["run_id"])["support_run_outbox"][0]["published_at"] is not None
    assert publisher(scan_case, calls).publish() == 0 and len(calls) == 1


@pytest.mark.parametrize("batch_size", [0, 101, True])
def test_publication_batch_bounds_are_validated(scan_case, batch_size):
    with pytest.raises(ValueError):
        publisher(scan_case, [], batch_size=batch_size)


def test_compose_independent_recovery_has_no_redis_dependency():
    import yaml

    services = yaml.safe_load(Path("compose.yaml").read_text(encoding="utf-8"))["services"]
    recovery = services.get("recovery")
    assert recovery is not None, "default deployment needs the independent monitor service"
    assert recovery["command"] == ["python", "-m", "techresearch.support.monitor"]
    assert recovery["depends_on"] == {"migrate": {"condition": "service_completed_successfully"}}
    assert "env_file" not in recovery, "the DB-only monitor does not need model secrets"
