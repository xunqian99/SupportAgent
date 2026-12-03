"""B05-F1: actual PG scan, pending repair and closure without a broker.

Each case uses a private schema inside research_test. Synthetic clock shifts
are explicit fixtures, never measurements of real worker outage duration.
"""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from threading import Barrier
from uuid import uuid4

import pytest
from sqlalchemy import event, func, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import sessionmaker

from techresearch.storage import (
    Base,
    SupportCallReservation,
    SupportMessage,
    SupportRun,
    SupportRunAttempt,
    SupportRunEvent,
    SupportRunOutbox,
    User,
)
from techresearch.support.events import SupportEventStore
from techresearch.support.recovery import SupportRunRecovery
from techresearch.support.runtime import SupportRunRuntime
from techresearch.support.scanning import RecoveryScanUnavailable, SupportRecoveryScanner

from .test_s5_leases import Clock

TABLES = [
    Base.metadata.tables[name]
    for name in (
        "users",
        "support_conversations",
        "support_runs",
        "support_run_attempts",
        "support_call_reservations",
        "support_messages",
        "support_run_events",
        "support_run_outbox",
        "support_graph_operations",
        "support_resume_requests",
        "support_reports",
    )
]


@pytest.fixture
def scan_case(session_factory):
    engine = session_factory.kw["bind"]
    assert engine.url.database == "research_test"
    schema = "scan_case_" + uuid4().hex
    scoped = engine.execution_options(schema_translate_map={None: schema})
    with engine.begin() as connection:
        connection.exec_driver_sql(f'CREATE SCHEMA "{schema}"')
    try:
        Base.metadata.create_all(scoped, tables=TABLES)
        sessions = sessionmaker(scoped, expire_on_commit=False)
        with sessions.begin() as session:
            user = User(username=uuid4().hex, password_hash="fixture")
            session.add(user)
            session.flush()
            owner = user.id
            clock = Clock(session.scalar(select(func.clock_timestamp())))
        runtime = SupportRunRuntime(sessions)
        runtime.clock = clock
        store = SupportEventStore(sessions)
        store.clock = clock
        yield sessions, owner, runtime, store, clock
    finally:
        Base.metadata.drop_all(scoped, tables=TABLES)
        with engine.begin() as connection:
            connection.exec_driver_sql(f'DROP SCHEMA "{schema}"')


def create(case, *, status="queued", published_age=30, draft=False):
    sessions, owner, runtime, store, clock = case
    chat = store.create_conversation(owner, uuid4().hex)
    made = store.append_user_message(owner, "", "扫描测试问题", uuid4().hex, chat["id"])
    claim = None
    if status != "queued":
        claim = runtime.claim(owner, made["run_id"])
        if draft:
            message = store.ensure_assistant_message(
                owner, claim.run_id, expected_attempt=1, lease_token=claim.lease_token
            )
            store.append_message_delta(
                owner,
                claim.run_id,
                message["id"],
                "已提交正文🙂",
                expected_attempt=1,
                lease_token=claim.lease_token,
            )
        if status != "running":
            store.append_event(
                owner,
                claim.run_id,
                "run." + status,
                {},
                expected_attempt=1,
                lease_token=claim.lease_token,
            )
    with sessions.begin() as session:
        box = session.scalar(
            select(SupportRunOutbox).where(SupportRunOutbox.run_id == made["run_id"])
        )
        box.published_at = (
            None if published_age is None else clock.instant - timedelta(seconds=published_age)
        )
    return made, claim


def facts(case, run_id):
    sessions = case[0]
    with sessions() as session:
        run = session.get(SupportRun, run_id)
        result = {"run": {c.name: getattr(run, c.name) for c in run.__table__.columns}}
        for cls in (
            SupportRunAttempt,
            SupportRunOutbox,
            SupportRunEvent,
            SupportMessage,
            SupportCallReservation,
        ):
            result[cls.__tablename__] = sorted(
                [
                    {c.name: getattr(row, c.name) for c in row.__table__.columns}
                    for row in session.scalars(select(cls).where(cls.run_id == run_id))
                ],
                key=repr,
            )
        return result


@pytest.mark.parametrize("age,expected", [(14.999999, 0), (15, 1), (15.000001, 1)])
def test_published_queued_redrive_uses_exact_db_cooldown_and_no_new_attempt(
    scan_case, age, expected
):
    made, _ = create(scan_case, published_age=age)
    before = facts(scan_case, made["run_id"])
    scanner = SupportRecoveryScanner(scan_case[2])
    result = scanner.scan()
    assert result["requeued"] == expected
    after = facts(scan_case, made["run_id"])
    assert after["run"] == before["run"] and after["support_run_attempts"] == []
    assert after["support_run_events"] == before["support_run_events"]
    assert (after["support_run_outbox"][0]["published_at"] is None) == bool(expected)
    assert scanner.scan()["requeued"] == 0


def test_pending_queue_does_not_get_extra_outbox_or_events(scan_case):
    made, _ = create(scan_case, published_age=None)
    before = facts(scan_case, made["run_id"])
    result = SupportRecoveryScanner(scan_case[2]).scan()
    assert result["requeued"] == result["closed"] == 0
    assert facts(scan_case, made["run_id"]) == before


def test_missing_outbox_is_repaired_without_rewriting_run(scan_case):
    made, _ = create(scan_case)
    with scan_case[0].begin() as session:
        session.delete(
            session.scalar(
                select(SupportRunOutbox).where(SupportRunOutbox.run_id == made["run_id"])
            )
        )
    before = facts(scan_case, made["run_id"])
    result = SupportRecoveryScanner(scan_case[2]).scan()
    assert result["requeued"] == 1
    after = facts(scan_case, made["run_id"])
    assert after["run"] == before["run"] and len(after["support_run_outbox"]) == 1
    assert after["support_run_outbox"][0]["published_at"] is None


@pytest.mark.parametrize("offset,expected", [(-0.000001, 0), (0, 1), (0.000001, 1)])
def test_expired_lease_is_requeued_but_never_claimed_by_scanner(scan_case, offset, expected):
    made, _ = create(scan_case, status="running")
    with scan_case[0].begin() as session:
        run = session.get(SupportRun, made["run_id"])
        run.updated_at = scan_case[4].instant - timedelta(days=1)
        expiry = run.lease_until
    scan_case[4].instant = expiry + timedelta(seconds=offset)
    before = facts(scan_case, made["run_id"])
    result = SupportRecoveryScanner(scan_case[2]).scan()
    assert result["requeued"] == expected and result["closed"] == 0
    after = facts(scan_case, made["run_id"])
    assert (
        after["run"] == before["run"]
        and after["support_run_attempts"] == before["support_run_attempts"]
    )
    assert after["support_run_events"] == before["support_run_events"]


@pytest.mark.parametrize(
    "status", ["completed", "partial", "failed", "cancelled", "timed_out", "awaiting_input"]
)
def test_terminal_runs_are_not_requeued_or_rewritten(scan_case, status):
    made, _ = create(scan_case, status=status, draft=True)
    before = facts(scan_case, made["run_id"])
    result = SupportRecoveryScanner(scan_case[2]).scan()
    assert result["requeued"] == result["closed"] == 0
    assert facts(scan_case, made["run_id"]) == before


@pytest.mark.parametrize("limit", ["attempt", "active", "wall"])
def test_exhausted_run_is_closed_without_broker_even_if_outbox_is_pending(scan_case, limit):
    made, _ = create(scan_case, status="running", published_age=None, draft=True)
    with scan_case[0].begin() as session:
        run = session.get(SupportRun, made["run_id"])
        expiry = run.lease_until
        if limit == "attempt":
            run.max_attempts = 1
        elif limit == "active":
            run.max_active_ms = 60000
        else:
            run.max_wall_ms = 60000
    scan_case[4].instant = expiry
    result = SupportRecoveryScanner(scan_case[2]).scan()
    assert result["closed"] == 1 and result["requeued"] == 0
    after = facts(scan_case, made["run_id"])
    assert after["run"]["status"] == ("failed" if limit == "attempt" else "timed_out")
    assert after["run"]["attempt"] == 1 and after["run"]["active_ms"] == 60000
    assert after["run"]["lease_token"] is after["run"]["lease_until"] is None
    assert after["support_run_attempts"][0]["status"] == "expired"
    assert after["support_run_attempts"][0]["ended_at"] == expiry
    assert (
        next(m for m in after["support_messages"] if m["role"] == "assistant")["status"]
        == "partial"
    )
    assert (
        sorted(after["support_run_events"], key=lambda e: e["seq"])[-2]["type"] == "message.partial"
    )
    assert SupportRecoveryScanner(scan_case[2]).scan()["closed"] == 0


@pytest.mark.parametrize(
    "damage", ["time_unknown", "calls_unknown", "audit_missing", "token_mismatch"]
)
def test_untrustworthy_running_history_is_closed_without_new_budget(scan_case, damage):
    made, _ = create(scan_case, status="running", published_age=None, draft=True)
    with scan_case[0].begin() as session:
        run = session.get(SupportRun, made["run_id"])
        audit = session.get(SupportRunAttempt, (run.id, 1))
        if damage == "time_unknown":
            run.budget_state = "legacy_unknown"
        elif damage == "calls_unknown":
            run.call_budget_state = "legacy_unknown"
        elif damage == "audit_missing":
            session.delete(audit)
        else:
            run.lease_token = "z" * 64
    scan_case[4].advance(20)
    result = SupportRecoveryScanner(scan_case[2]).scan()
    assert result["closed"] == 1 and result["requeued"] == 0
    after = facts(scan_case, made["run_id"])
    assert after["run"]["status"] == "failed" and after["run"]["attempt"] == 1
    assert len(after["support_run_attempts"]) <= 1
    assert after["run"]["active_ms"] == (20000 if damage == "calls_unknown" else 0)
    if damage == "calls_unknown":
        assert after["run"]["budget_state"] == "tracked"
    else:
        assert after["run"]["budget_state"] == "legacy_unknown"


@pytest.mark.parametrize("expired", [False, True])
def test_resume_queue_preserves_closed_audit_and_waiting_wall_limit(scan_case, expired):
    sessions, owner, _, _, clock = scan_case
    made, _ = create(scan_case, status="failed")
    service = SupportRunRecovery(sessions)
    service.clock = clock
    assert service.resume(owner, made["run_id"], str(uuid4()), 1)
    with sessions.begin() as session:
        box = session.scalar(
            select(SupportRunOutbox).where(SupportRunOutbox.run_id == made["run_id"])
        )
        box.published_at = clock.instant - timedelta(seconds=20)
        run = session.get(SupportRun, made["run_id"])
        if expired:
            run.max_wall_ms = 1000
    clock.advance(2)
    before = facts(scan_case, made["run_id"])
    result = SupportRecoveryScanner(scan_case[2]).scan()
    assert result["closed" if expired else "requeued"] == 1
    after = facts(scan_case, made["run_id"])
    assert after["support_run_attempts"] == before["support_run_attempts"]
    assert after["run"]["attempt"] == 1
    assert after["run"]["status"] == ("timed_out" if expired else "queued")


def test_pending_and_recent_queues_do_not_starve_bounded_recovery_batch(scan_case):
    for _ in range(4):
        create(scan_case, published_age=None)
    for _ in range(4):
        create(scan_case, published_age=1)
    stalled = [create(scan_case, published_age=30)[0] for _ in range(3)]
    scanner = SupportRecoveryScanner(scan_case[2], batch_size=2)
    assert scanner.scan()["requeued"] == 2
    assert scanner.scan()["requeued"] == 1
    assert all(
        facts(scan_case, made["run_id"])["support_run_outbox"][0]["published_at"] is None
        for made in stalled
    )


@pytest.mark.parametrize("locked", ["run", "outbox"])
def test_locked_rows_are_skipped_without_blocking_other_runs(scan_case, locked):
    sessions = scan_case[0]
    one, _ = create(scan_case)
    two, _ = create(scan_case)
    cls = SupportRun if locked == "run" else SupportRunOutbox
    condition = cls.id == one["run_id"] if locked == "run" else cls.run_id == one["run_id"]
    with sessions.begin() as holder:
        holder.scalar(select(cls).where(condition).with_for_update())
        with ThreadPoolExecutor(max_workers=1) as pool:
            result = pool.submit(SupportRecoveryScanner(scan_case[2]).scan).result(timeout=4)
    assert result["requeued"] == 1
    assert facts(scan_case, one["run_id"])["support_run_outbox"][0]["published_at"] is not None
    assert facts(scan_case, two["run_id"])["support_run_outbox"][0]["published_at"] is None


def test_concurrent_scanners_redrive_each_run_once(scan_case):
    made, _ = create(scan_case)
    barrier = Barrier(2)

    def scan():
        barrier.wait(timeout=3)
        return SupportRecoveryScanner(scan_case[2]).scan()

    with ThreadPoolExecutor(max_workers=2) as pool:
        tasks = [pool.submit(scan) for _ in range(2)]
        results = [task.result(timeout=5) for task in tasks]
    assert sum(result["requeued"] for result in results) == 1
    assert len(facts(scan_case, made["run_id"])["support_run_outbox"]) == 1


@pytest.mark.parametrize("stage", ["read", "outbox", "terminal"])
def test_scan_storage_fault_rolls_back_safely(scan_case, stage):
    sessions = scan_case[0]
    made, _ = create(
        scan_case, status="running" if stage == "terminal" else "queued", draft=stage == "terminal"
    )
    if stage == "terminal":
        with sessions.begin() as session:
            run = session.get(SupportRun, made["run_id"])
            run.max_attempts = 1
            scan_case[4].instant = run.lease_until
    before = facts(scan_case, made["run_id"])

    def fail(connection, cursor, statement, parameters, context, many):
        if (
            (stage == "read" and statement.startswith("SELECT"))
            or (
                stage == "outbox"
                and statement.startswith("UPDATE")
                and "support_run_outbox" in statement
            )
            or (
                stage == "terminal"
                and statement.startswith("INSERT")
                and "support_run_events" in statement
            )
        ):
            raise OperationalError("PRIVATE_SQL", {}, Exception("PRIVATE_DSN secret"))

    engine = sessions.kw["bind"]
    event.listen(engine, "before_cursor_execute", fail)
    try:
        with pytest.raises(RecoveryScanUnavailable) as caught:
            SupportRecoveryScanner(scan_case[2]).scan()
        assert "PRIVATE" not in str(caught.value)
    finally:
        event.remove(engine, "before_cursor_execute", fail)
    assert facts(scan_case, made["run_id"]) == before


@pytest.mark.parametrize(
    "options",
    [
        {"batch_size": 0},
        {"batch_size": 101},
        {"batch_size": True},
        {"stale_seconds": 0},
        {"stale_seconds": 301},
        {"stale_seconds": 1.5},
    ],
)
def test_scan_rejects_invalid_bounds(scan_case, options):
    with pytest.raises(ValueError):
        SupportRecoveryScanner(scan_case[2], **options)


def test_product_beat_runs_recovery_scanner_every_fifteen_seconds(scan_case, monkeypatch):
    from techresearch import worker

    schedule = worker.celery.conf.beat_schedule.get("support-run-recovery")
    assert schedule == {"task": "techresearch.support_run_recover", "schedule": 15.0}
    made, _ = create(scan_case)
    monkeypatch.setattr(worker, "make_sessions", lambda config: scan_case[0])
    result = worker.support_run_recover.run()
    assert result["requeued"] == 1
    assert facts(scan_case, made["run_id"])["run"]["attempt"] == 1


@pytest.mark.parametrize("invalid", [None, datetime(2026, 11, 23)])
def test_invalid_clock_does_not_silently_pass_an_empty_scan(scan_case, invalid):
    scan_case[2].clock = lambda: invalid
    with pytest.raises(RecoveryScanUnavailable):
        SupportRecoveryScanner(scan_case[2]).scan()


def test_failure_in_later_outbox_insert_rolls_back_prior_redrive(scan_case):
    sessions = scan_case[0]
    first, _ = create(scan_case)
    second, _ = create(scan_case)
    with sessions.begin() as session:
        session.delete(
            session.scalar(
                select(SupportRunOutbox).where(SupportRunOutbox.run_id == second["run_id"])
            )
        )
    before = [facts(scan_case, made["run_id"]) for made in (first, second)]

    def fail(connection, cursor, statement, parameters, context, many):
        if statement.startswith("INSERT") and "support_run_outbox" in statement:
            raise OSError("PRIVATE_INSERT_FAILURE")

    engine = sessions.kw["bind"]
    event.listen(engine, "before_cursor_execute", fail)
    try:
        with pytest.raises(RecoveryScanUnavailable):
            SupportRecoveryScanner(scan_case[2]).scan()
    finally:
        event.remove(engine, "before_cursor_execute", fail)
    assert [facts(scan_case, made["run_id"]) for made in (first, second)] == before


def test_expired_pending_audit_estimate_reaches_budget_without_stale_publication(scan_case):
    sessions, _, _, _, clock = scan_case
    made, _ = create(scan_case, status="running", published_age=None)
    with sessions.begin() as session:
        run = session.get(SupportRun, made["run_id"])
        audit = session.get(SupportRunAttempt, (run.id, 1))
        run.active_ms = audit.active_ms = 250000
        audit.heartbeat_at = audit.started_at + timedelta(seconds=250)
        run.lease_until = audit.lease_until = audit.started_at + timedelta(seconds=310)
        clock.instant = run.lease_until
    result = SupportRecoveryScanner(scan_case[2]).scan()
    assert result["closed"] == 1
    after = facts(scan_case, made["run_id"])
    assert after["run"]["status"] == "timed_out"
    assert after["run"]["active_ms"] == 310000, (
        "record actual known time without clamping it to the limit"
    )
    assert after["run"]["attempt"] == 1


def test_locked_outbox_does_not_delay_a_budget_terminal(scan_case):
    sessions, _, _, _, clock = scan_case
    made, _ = create(scan_case, status="running", draft=True)
    with sessions.begin() as session:
        run = session.get(SupportRun, made["run_id"])
        run.max_attempts = 1
        clock.instant = run.lease_until
    with sessions.begin() as holder:
        holder.scalar(
            select(SupportRunOutbox)
            .where(SupportRunOutbox.run_id == made["run_id"])
            .with_for_update()
        )
        with ThreadPoolExecutor(max_workers=1) as pool:
            result = pool.submit(SupportRecoveryScanner(scan_case[2]).scan).result(timeout=4)
    assert result["closed"] == 1
    assert facts(scan_case, made["run_id"])["run"]["status"] == "failed"


def test_committed_scan_with_lost_reply_does_not_requeue_twice(scan_case):
    sessions = scan_case[0]
    made, _ = create(scan_case)

    def lost(session):
        raise OSError("PRIVATE_LOST_SCAN_REPLY")

    # A dedicated Session subclass avoids altering fixtures in the public schema.
    event.listen(sessions.class_, "after_commit", lost)
    try:
        with pytest.raises(RecoveryScanUnavailable):
            SupportRecoveryScanner(scan_case[2]).scan()
    finally:
        event.remove(sessions.class_, "after_commit", lost)
    before = facts(scan_case, made["run_id"])
    assert before["support_run_outbox"][0]["published_at"] is None
    assert SupportRecoveryScanner(scan_case[2]).scan()["requeued"] == 0
    assert facts(scan_case, made["run_id"]) == before
