"""Repair recoverable delivery intent without taking a worker's lease."""

from datetime import timedelta

from sqlalchemy import and_, case, func, literal, or_, select, text
from sqlalchemy.exc import SQLAlchemyError

from ..storage import SupportRun, SupportRunAttempt, SupportRunOutbox
from .budgets import time_budget_reason
from .leases import (
    LeaseConflict,
    bound_probe_time,
    expire_attempt,
    lease_time,
    locked_attempt,
    verify_audit,
)
from .resumptions import ResumeConflict, budget_reason, queued_grant
from .runtime import RuntimeConflict


class RecoveryScanUnavailable(RuntimeError):
    code = "recovery_scan_unavailable"

    def __init__(self):
        super().__init__("暂时无法核验恢复队列，本次扫描未完成，请稍后重试")


class SupportRecoveryScanner:
    def __init__(self, runtime, *, batch_size=50, stale_seconds=15):
        if type(batch_size) is not int or not 1 <= batch_size <= 100:
            raise ValueError("batch_size 必须为1–100的整数")
        if type(stale_seconds) is not int or not 1 <= stale_seconds <= 300:
            raise ValueError("stale_seconds 必须为1–300的整数")
        self.runtime = runtime
        self.batch_size = batch_size
        self.stale_seconds = stale_seconds

    def scan(self):
        result = {"examined": 0, "requeued": 0, "closed": 0, "skipped": 0}
        try:
            with self.runtime.sessions.begin() as session:
                bound_probe_time(session, 2000)
                # Validate even an empty scan's clock. This instant only selects
                # candidates; authorization reads the clock again after locks.
                candidate_time = lease_time(session, self.runtime.clock)
                runs = list(session.scalars(self._candidates(candidate_time)))
                for run in runs:
                    result["examined"] += 1
                    audit = locked_attempt(session, run)
                    current = lease_time(session, self.runtime.clock)
                    disposition = self._ready(session, run, audit, current)
                    if disposition != "dispatch":
                        result[disposition] += 1
                        continue
                    box = session.scalar(
                        select(SupportRunOutbox)
                        .where(
                            SupportRunOutbox.run_id == run.id,
                        )
                        .with_for_update(skip_locked=True)
                    )
                    if box is None:
                        if (
                            session.scalar(
                                select(SupportRunOutbox.id).where(SupportRunOutbox.run_id == run.id)
                            )
                            is not None
                        ):
                            result["skipped"] += 1
                            continue
                        session.add(SupportRunOutbox(run_id=run.id))
                        result["requeued"] += 1
                    elif box.published_at is not None and box.published_at <= current - timedelta(
                        seconds=self.stale_seconds
                    ):
                        box.published_at = None
                        result["requeued"] += 1
                    else:
                        result["skipped"] += 1
                return result
        except (SQLAlchemyError, OSError, LeaseConflict):
            raise RecoveryScanUnavailable() from None

    def _candidates(self, candidate_time):
        run, audit, box = SupportRun, SupportRunAttempt, SupportRunOutbox
        instant = literal(candidate_time)
        elapsed_ms = func.greatest(
            0,
            func.ceil(
                func.extract("epoch", func.least(instant, audit.lease_until) - audit.heartbeat_at)
                * 1000
            ),
        )
        estimated_active = run.active_ms + case(
            (
                and_(run.status == "running", audit.status == "running", audit.ended_at.is_(None)),
                elapsed_ms,
            ),
            else_=0,
        )
        exhausted = and_(
            run.first_started_at.is_not(None),
            or_(
                estimated_active >= run.max_active_ms,
                run.first_started_at
                <= instant - run.max_wall_ms * text("INTERVAL '1 millisecond'"),
                run.attempt >= run.max_attempts,
            ),
        )
        unknown_running = and_(
            run.status == "running",
            or_(
                run.budget_state != "tracked",
                run.call_budget_state != "tracked",
                run.first_started_at.is_(None),
                run.lease_until.is_(None),
                run.lease_token.is_(None),
                audit.run_id.is_(None),
                audit.status != "running",
                audit.ended_at.is_not(None),
                run.lease_token.is_distinct_from(audit.lease_token),
                run.lease_until.is_distinct_from(audit.lease_until),
                audit.heartbeat_at > instant,
            ),
        )
        unknown_queue = and_(
            run.status == "queued",
            or_(
                and_(
                    run.first_started_at.is_(None),
                    or_(
                        run.attempt > 1,
                        run.active_ms > 0,
                        run.decision_calls > 0,
                        run.tool_calls > 0,
                        run.next_seq > 1,
                        run.graph_thread_id.is_not(None),
                    ),
                ),
                and_(
                    run.first_started_at.is_not(None),
                    or_(run.budget_state != "tracked", run.call_budget_state != "tracked"),
                ),
            ),
        )
        stalled = or_(
            run.status == "queued", and_(run.status == "running", run.lease_until <= instant)
        )
        stale_publication = or_(
            box.id.is_(None), box.published_at <= instant - timedelta(seconds=self.stale_seconds)
        )
        return (
            select(run)
            .outerjoin(audit, and_(audit.run_id == run.id, audit.attempt == run.attempt))
            .outerjoin(box, box.run_id == run.id)
            .where(
                or_(
                    unknown_running, unknown_queue, and_(stalled, or_(stale_publication, exhausted))
                )
            )
            .order_by(run.created_at, run.id)
            .limit(self.batch_size)
            .with_for_update(of=run, skip_locked=True)
        )

    def _unknown(self, session, run, audit, current, code):
        run.budget_state = "legacy_unknown"
        if audit is not None and audit.status == "running":
            audit.status, audit.ended_at = "failed", None
        self.runtime._fail_claim(
            session,
            run,
            current,
            code,
            error=RuntimeConflict("历史执行依据不完整，已保留阶段成果，请重新尝试", code=code),
        )
        return "closed"

    def _ready(self, session, run, audit, current):
        runtime = self.runtime
        if run.status == "queued":
            if runtime._virgin_queue(session, run):
                return "dispatch"
            try:
                queued_grant(session, run, audit, current)
            except ResumeConflict as exc:
                if run.first_started_at is None or run.budget_state != "tracked":
                    return self._unknown(session, run, audit, current, "legacy_usage_unknown")
                runtime._fail_claim(
                    session, run, current, exc.code, error=RuntimeConflict(str(exc), code=exc.code)
                )
                return "closed"
            reason = budget_reason(run, audit, current)
            if reason is not None:
                if reason in {"active_budget_exceeded", "wall_budget_exceeded"}:
                    runtime._close_time_budget(session, run, audit, current, reason)
                else:
                    runtime._fail_claim(session, run, current, reason)
                return "closed"
            return "dispatch"
        if run.status != "running":
            return "skipped"
        if (
            run.budget_state != "tracked"
            or run.first_started_at is None
            or audit is None
            or run.lease_token is None
            or run.lease_until is None
        ):
            return self._unknown(session, run, audit, current, "legacy_usage_unknown")
        try:
            verify_audit(run, audit, current)
        except LeaseConflict:
            return self._unknown(session, run, audit, current, "lease_inconsistent")
        reason = time_budget_reason(run, audit, current)
        if reason is not None:
            runtime._close_time_budget(session, run, audit, current, reason)
            return "closed"
        if run.call_budget_state != "tracked":
            runtime._fail_call_history(session, run, audit, current)
            return "closed"
        if run.lease_until > current:
            return "skipped"
        if run.attempt >= run.max_attempts:
            expire_attempt(run, audit)
            runtime._fail_claim(session, run, current, "attempt_budget_exceeded")
            return "closed"
        return "dispatch"
