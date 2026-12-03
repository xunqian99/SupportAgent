"""Commit dispatch permissions without claiming knowledge of remote delivery."""

import re
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from ..storage import SupportCallReservation
from .budgets import time_budget_reason
from .errors import CallHistoryUnknown, CallLimitExceeded, CallStorageUnavailable, RunBudgetExceeded
from .leases import LeaseConflict, bound_probe_time, lease_time, locked_attempt, verify_live_lease
from .runtime import RuntimeConflict, SupportClaim


class CallReservationConflict(ValueError):
    code = "call_identity_conflict"


@dataclass(frozen=True)
class CallPermit:
    id: str
    fresh: bool
    status: str
    reserved_at: datetime
    finished_at: datetime | None


class SupportCallBudget:
    def __init__(self, runtime):
        self.runtime = runtime

    def reserve_repair(self, claim, *, operation_key, request_fingerprint, timeout_ms=2000):
        """Reserve the run's one repair send, retaining prior-attempt identity."""
        return self._reserve(claim, category="decide", invocation_key="structured-repair:1",
                             operation_key=operation_key, request_fingerprint=request_fingerprint,
                             timeout_ms=timeout_ms, repair=True)

    @staticmethod
    def _permit(row, *, fresh=False):
        return CallPermit(row.id, fresh, row.status, row.reserved_at, row.finished_at)

    @contextmanager
    def _transaction(self, claim, timeout_ms):
        failure = None
        try:
            with self.runtime.sessions.begin() as session:
                bound_probe_time(session, timeout_ms)
                run = self.runtime._locked_run(session, claim.owner_id, claim.run_id)
                audit = locked_attempt(session, run)
                current = lease_time(session, self.runtime.clock)
                verify_live_lease(run, audit, current, claim.attempt, claim.lease_token)
                reason = time_budget_reason(run, audit, current)
                if reason is not None:
                    self.runtime._close_time_budget(session, run, audit, current, reason)
                    failure = RunBudgetExceeded(reason)
                elif run.call_budget_state != "tracked":
                    self.runtime._fail_call_history(session, run, audit, current)
                    failure = CallHistoryUnknown()
                else:
                    yield session, run, current
        except LeaseConflict:
            raise RuntimeConflict("执行租约已失效", code="lease_invalid") from None
        except (SQLAlchemyError, OSError):
            raise CallStorageUnavailable() from None
        if failure is not None:
            raise failure  # Terminal transaction has committed; do not roll it back.

    def reserve(self, claim: SupportClaim, *, category: str, invocation_key: str,
                operation_key: str, request_fingerprint: str, timeout_ms=2000) -> CallPermit:
        if invocation_key == "structured-repair:1":
            raise CallReservationConflict("结构化纠错标识仅允许专用预占入口")
        return self._reserve(claim, category=category, invocation_key=invocation_key,
                             operation_key=operation_key, request_fingerprint=request_fingerprint,
                             timeout_ms=timeout_ms)

    def _reserve(self, claim: SupportClaim, *, category: str, invocation_key: str,
                 operation_key: str, request_fingerprint: str, timeout_ms=2000,
                 repair=False) -> CallPermit:
        if any(not isinstance(key, str) or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9:._-]{0,99}", key) is None
               for key in (invocation_key, operation_key)):
            raise ValueError("调用标识无效")
        if not isinstance(request_fingerprint, str) or re.fullmatch(r"[0-9a-f]{64}", request_fingerprint) is None:
            raise ValueError("调用请求指纹无效")
        if not isinstance(category, str) or category not in ("decide", "compose", "retrieve", "mcp"):
            raise ValueError("调用类别无效")
        with self._transaction(claim, timeout_ms) as (session, run, current):
            existing = session.scalar(select(SupportCallReservation).where(
                SupportCallReservation.run_id == run.id,
                SupportCallReservation.invocation_key == invocation_key,
            ).with_for_update())
            if existing is not None:
                if (existing.category, existing.operation_key, existing.request_fingerprint) != (
                    category, operation_key, request_fingerprint,
                ) or (not repair and existing.attempt != claim.attempt):
                    raise CallReservationConflict("调用身份与原请求不一致")
                return self._permit(existing)
            if category == "decide":
                if run.decision_calls >= run.max_decisions:
                    raise CallLimitExceeded("decision_budget_exceeded")
                run.decision_calls += 1
            elif category in {"retrieve", "mcp"}:
                if run.tool_calls >= run.max_tool_calls:
                    raise CallLimitExceeded("tool_budget_exceeded")
                run.tool_calls += 1
            elif session.scalar(select(SupportCallReservation.id).where(
                SupportCallReservation.run_id == run.id,
                SupportCallReservation.attempt == claim.attempt,
                SupportCallReservation.category == "compose",
            ).limit(1)) is not None:
                raise CallLimitExceeded("compose_budget_exceeded")
            row = SupportCallReservation(
                run_id=run.id, attempt=claim.attempt, category=category, invocation_key=invocation_key,
                operation_key=operation_key, request_fingerprint=request_fingerprint,
                reserved_at=current, status="reserved",
            )
            session.add(row)
            session.flush()
            return self._permit(row, fresh=True)

    def finish(self, claim: SupportClaim, reservation_id: str, *, status: str,
               timeout_ms=2000) -> CallPermit:
        if not isinstance(status, str) or status not in ("succeeded", "failed"):
            raise ValueError("调用完成状态无效")
        if not isinstance(reservation_id, str) or not 1 <= len(reservation_id) <= 36:
            raise ValueError("调用记录标识无效")
        with self._transaction(claim, timeout_ms) as (session, run, current):
            row = session.scalar(select(SupportCallReservation).where(
                SupportCallReservation.run_id == run.id,
                SupportCallReservation.id == reservation_id,
            ).with_for_update())
            if row is None or row.attempt != claim.attempt:
                raise CallReservationConflict("调用记录不属于本次执行")
            if current < row.reserved_at:
                raise CallReservationConflict("调用完成时间早于预占时间")
            if row.status != "reserved":
                if row.status != status:
                    raise CallReservationConflict("调用已保存其他完成状态")
                return self._permit(row)
            row.status, row.finished_at = status, current
            session.flush()
            return self._permit(row)

    def snapshot(self, claim: SupportClaim, *, timeout_ms=2000) -> dict:
        with self._transaction(claim, timeout_ms) as (_session, run, _current):
            return {key: getattr(run, key) for key in (
                "decision_calls", "tool_calls", "max_decisions", "max_tool_calls",
            )}

    def stop_limit(self, claim: SupportClaim, code: str, *, timeout_ms=2000) -> None:
        """The sequential orchestration has drained its work before closing."""
        with self._transaction(claim, timeout_ms) as (session, run, current):
            exhausted = (
                run.decision_calls >= run.max_decisions if code == "decision_budget_exceeded" else
                run.tool_calls >= run.max_tool_calls if code == "tool_budget_exceeded" else
                session.scalar(select(SupportCallReservation.id).where(
                    SupportCallReservation.run_id == run.id,
                    SupportCallReservation.attempt == claim.attempt,
                    SupportCallReservation.category == "compose",
                ).limit(1)) is not None if code == "compose_budget_exceeded" else False
            )
            if not exhausted:
                raise CallReservationConflict("调用预算未耗尽，不能保存预算终态")
            self.runtime._close_time_budget(session, run, locked_attempt(session, run), current, code)
        raise RunBudgetExceeded(code)
