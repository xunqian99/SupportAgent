"""Lease accounting shared by worker ownership boundaries.

Callers lock the run before its attempt and commit both in one transaction.
No model or tool wait belongs in that transaction.
"""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from secrets import compare_digest

from sqlalchemy import func, select

from ..storage import SupportRun, SupportRunAttempt


class LeaseConflict(ValueError):
    """The claimed execution no longer has a trustworthy lease."""

    code = "lease_invalid"


def lease_time(session, clock: Callable[[], datetime] | None = None) -> datetime:
    """Read the database wall clock after locking; clocks are explicit test seams."""
    instant = clock() if clock is not None else session.scalar(select(func.clock_timestamp()))
    if not isinstance(instant, datetime) or instant.tzinfo is None or instant.utcoffset() is None:
        raise LeaseConflict("租约时钟无效")
    return instant.astimezone(UTC)


def locked_attempt(session, run: SupportRun) -> SupportRunAttempt | None:
    return session.scalar(
        select(SupportRunAttempt)
        .where(SupportRunAttempt.run_id == run.id, SupportRunAttempt.attempt == run.attempt)
        .with_for_update()
    )


def bound_probe_time(session, timeout_ms: int | None) -> None:
    if timeout_ms is not None:
        if type(timeout_ms) is not int or timeout_ms < 1:
            raise ValueError("租约检查超时必须为正整数")
        session.execute(select(func.set_config("statement_timeout", str(timeout_ms), True)))
        session.execute(select(func.set_config("lock_timeout", str(timeout_ms), True)))


def verify_audit(run: SupportRun, audit: SupportRunAttempt, instant: datetime) -> None:
    """Validate persisted ownership before accounting, including expired takeovers."""
    if (
        not isinstance(run.lease_token, str) or not run.lease_token or not run.lease_token.isascii()
        or run.lease_token != audit.lease_token
        or run.lease_until != audit.lease_until
        or audit.status != "running"
        or audit.ended_at is not None
        or run.first_started_at is None
        or run.first_started_at > audit.started_at
        or audit.heartbeat_at > instant
    ):
        raise LeaseConflict("租约与执行审计不一致")


def verify_live_lease(run, audit, instant: datetime, expected_attempt, token) -> None:
    """One ownership rule for ORM writers and the saver sharing a psycopg transaction."""
    if type(expected_attempt) is not int or run.attempt != expected_attempt:
        raise LeaseConflict("attempt 已过期或缺失")
    if run.status != "running":
        raise LeaseConflict("运行已结束或尚未领取")
    if (
        run.budget_state != "tracked" or run.first_started_at is None
        or audit is None or run.lease_until is None
        or not isinstance(token, str) or not token or not token.isascii()
        or not isinstance(run.lease_token, str) or not run.lease_token or not run.lease_token.isascii()
        or not compare_digest(token, run.lease_token)
    ):
        raise LeaseConflict("执行租约缺失或不一致")
    verify_audit(run, audit, instant)
    if instant >= run.lease_until:
        raise LeaseConflict("执行租约已过期")


def account_active(run: SupportRun, audit: SupportRunAttempt, until: datetime) -> None:
    """Charge known lease-held wall time; round each interval up to milliseconds."""
    elapsed = until - audit.heartbeat_at
    if elapsed < timedelta(0):
        raise LeaseConflict("租约时间倒退")
    microseconds = elapsed // timedelta(microseconds=1)
    elapsed_ms = (microseconds + 999) // 1000
    run.active_ms += elapsed_ms
    audit.active_ms += elapsed_ms


def expire_attempt(run: SupportRun, audit: SupportRunAttempt) -> None:
    account_active(run, audit, audit.lease_until)
    audit.status = "expired"
    audit.ended_at = audit.lease_until
    # Ending a lost lease is not an observed heartbeat.

