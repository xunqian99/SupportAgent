"""Durable execution wiring for a SupportAgent ReAct run.

The runtime owns the small amount of worker state that must survive a process
restart: a queued run is claimed under a row lock, an expired running run is
reclaimed with a new attempt, and every public event is fenced by that attempt
before it is committed.  The model and tools remain injected dependencies so
offline tests never silently call a real provider.
"""

from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timedelta
from math import isfinite
from secrets import compare_digest, token_hex
from typing import Any

from sqlalchemy import and_, case, or_, select

from ..storage import (
    SupportCallReservation,
    SupportConversation,
    SupportGraphOperation,
    SupportMessage,
    SupportResumeRequest,
    SupportRun,
    SupportRunAttempt,
    SupportRunEvent,
)
from .budgets import time_budget_reason
from .context import ContextError, ContextPatch, EnvironmentCatalog
from .errors import (
    CallHistoryUnknown,
    CallLimitExceeded,
    CallStorageUnavailable,
    ExecutionAuthorizationRevoked,
    LeaseHeartbeatUnavailable,
    RunBudgetExceeded,
    StreamStateUnavailable,
)
from .events import TERMINAL, EventConflict, SupportEventStore
from .heartbeat import RunLeaseHeartbeat, await_lease_call
from .leases import (
    LeaseConflict,
    account_active,
    bound_probe_time,
    expire_attempt,
    lease_time,
    locked_attempt,
    verify_audit,
    verify_live_lease,
)
from .resumptions import ResumeConflict, budget_reason, inspect_graph, queued_grant


class RuntimeConflict(ValueError):
    """The run cannot be claimed by the requested owner or worker."""

    def __init__(self, message: str, *, code: str = "runtime_conflict"):
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class SupportClaim:
    owner_id: str
    run_id: str
    attempt: int
    lease_token: str | None = None


class SupportRunRuntime:
    def __init__(self, sessions, *, lease_seconds: int = 60, catalog: EnvironmentCatalog | None = None,
                 heartbeat_seconds: float | None = None, poll_seconds: float = 0.2, catalog_loader=None):
        if type(lease_seconds) is not int or lease_seconds < 1:
            raise ValueError("lease_seconds 必须为正整数")
        self.sessions = sessions
        self.lease_seconds = lease_seconds
        self.catalog = catalog if catalog is not None else EnvironmentCatalog()
        self.events = SupportEventStore(sessions, catalog=self.catalog)
        self.clock = None
        heartbeat_seconds = min(15.0, lease_seconds / 4) if heartbeat_seconds is None else heartbeat_seconds
        if any(type(value) not in {int, float} or not isfinite(value) or value <= 0
            for value in (heartbeat_seconds, poll_seconds)) or heartbeat_seconds >= lease_seconds:
            raise ValueError("心跳和检查间隔必须有限且为正，心跳须短于租约")
        self.heartbeat_seconds = heartbeat_seconds
        self.poll_seconds = poll_seconds
        self.catalog_loader = catalog_loader

    @staticmethod
    def _locked_run(session, owner_id: str, run_id: str) -> SupportRun:
        run = session.scalar(
            select(SupportRun)
            .join(SupportConversation, SupportRun.conversation_id == SupportConversation.id)
            .where(SupportRun.id == run_id, SupportConversation.owner_id == owner_id)
            .with_for_update(of=SupportRun)
        )
        if run is None:
            raise RuntimeConflict("运行不存在或归属错误")
        return run

    @staticmethod
    def _virgin_queue(session, run: SupportRun) -> bool:
        """A migrated zero counter alone cannot prove that execution never began."""
        if (
            run.attempt != 1
            or run.tool_calls or run.decision_calls or run.active_ms
            or run.first_started_at is not None
            or run.lease_token is not None or run.lease_until is not None
            or run.graph_thread_id is not None or run.graph_checkpoint_id is not None
            or run.graph_version is not None or run.next_seq != 1
        ):
            return False
        if session.scalar(select(SupportRunAttempt.run_id).where(SupportRunAttempt.run_id == run.id).limit(1)):
            return False
        if session.scalar(select(SupportGraphOperation.run_id).where(SupportGraphOperation.run_id == run.id).limit(1)):
            return False
        if session.scalar(select(SupportCallReservation.id).where(SupportCallReservation.run_id == run.id).limit(1)):
            return False
        messages = list(session.scalars(select(SupportMessage).where(SupportMessage.run_id == run.id)))
        events = list(session.scalars(select(SupportRunEvent).where(SupportRunEvent.run_id == run.id)))
        return (
            len(messages) == 1 and messages[0].role == "user"
            and messages[0].conversation_id == run.conversation_id
            and len(events) == 1 and events[0].type == "run.queued"
            and events[0].seq == 1 and events[0].attempt == 1
            and events[0].payload.get("message_id") == messages[0].id
        )

    def _fail_claim(self, session, run: SupportRun, current, code: str, *, error=None) -> None:
        if code == "legacy_usage_unknown":
            audit = locked_attempt(session, run)
            if audit is not None and audit.status == "running":
                audit.status, audit.ended_at = "failed", None
        self.events._close_incomplete_drafts(session, run, "failed")
        run.status, run.updated_at = "failed", current
        run.lease_token = run.lease_until = None
        run.next_seq += 1
        payload = {"code": code}
        if error is not None:
            payload.update(error=type(error).__name__, message=str(error))
        session.add(SupportRunEvent(
            run_id=run.id, attempt=run.attempt, seq=run.next_seq,
            type="run.failed", payload=payload,
        ))

    def _fail_call_history(self, session, run, audit, current):
        """Call history can be unknown while lease-held time remains known."""
        ended = min(current, audit.lease_until)
        account_active(run, audit, ended)
        audit.status = "expired" if current >= audit.lease_until else "failed"
        audit.ended_at = ended
        error = CallHistoryUnknown()
        self._fail_claim(session, run, current, error.code, error=error)

    def _close_time_budget(self, session, run, audit, current, reason):
        """Both ownership records are locked; close only known lease-held time."""
        if audit.status == "running":
            ended = min(current, audit.lease_until)
            account_active(run, audit, ended)
            audit.status = "expired" if current >= audit.lease_until else "timed_out"
            audit.ended_at = ended
        self.events._close_incomplete_drafts(session, run, "timed_out")
        run.status, run.updated_at = "timed_out", current
        run.lease_token = run.lease_until = None
        run.next_seq += 1
        error = RunBudgetExceeded(reason)
        session.add(SupportRunEvent(
            run_id=run.id, attempt=run.attempt, seq=run.next_seq, type="run.timed_out",
            payload={"code":reason, "error":"RunBudgetExceeded", "message":str(error),
                "gaps":[str(error)], "active_ms":run.active_ms},
        ))

    def claim(self, owner_id: str, run_id: str) -> SupportClaim | None:
        """First claim, expired takeover, or explicitly authorized continuation."""
        conflict = None
        claim = None
        with self.sessions.begin() as session:
            run = self._locked_run(session, owner_id, run_id)
            if run.status in TERMINAL:
                return None
            if run.status not in {"queued", "running"}:
                raise RuntimeConflict("运行状态不能领取")
            audit = locked_attempt(session, run)
            current = lease_time(session, self.clock)
            if run.status == "queued":
                if self._virgin_queue(session, run):
                    run.budget_state = run.call_budget_state = "tracked"
                    run.first_started_at = current
                elif session.scalar(select(SupportResumeRequest.id).where(SupportResumeRequest.run_id == run.id).limit(1)):
                    try:
                        grant = queued_grant(session, run, audit, current)
                        reason = budget_reason(run, audit, current)
                        if reason is not None:
                            if reason in {"active_budget_exceeded", "wall_budget_exceeded"}:
                                self._close_time_budget(session, run, audit, current, reason)
                            else:
                                self._fail_claim(session, run, current, reason)
                            return None
                        context = ContextPatch.model_validate(run.context_snapshot).model_dump(mode="json", exclude_unset=True)
                        catalog = self.catalog_loader() if self.catalog_loader is not None else self.catalog
                        catalog.validate(owner_id, context)
                        inspect_graph(session, run, owner_id)
                        current = lease_time(session, self.clock)
                        reason = budget_reason(run, audit, current)
                        if reason is not None:
                            if reason in {"active_budget_exceeded", "wall_budget_exceeded"}:
                                self._close_time_budget(session, run, audit, current, reason)
                            else:
                                self._fail_claim(session, run, current, reason)
                            return None
                        run.attempt = grant.target_attempt
                    except ContextError:
                        error = ExecutionAuthorizationRevoked("原确认环境已不可访问")
                        self._fail_claim(session, run, current, error.code, error=error)
                        return None
                    except ResumeConflict as exc:
                        self._fail_claim(session, run, current, exc.code)
                        conflict = RuntimeConflict(str(exc), code=exc.code)
                else:
                    run.budget_state = "legacy_unknown"
                    self._fail_claim(session, run, current, "legacy_usage_unknown")
                    conflict = RuntimeConflict("历史执行用量不可确认，请重新发起", code="legacy_usage_unknown")
            elif (run.budget_state != "tracked" or run.first_started_at is None
                  or run.lease_token is None or run.lease_until is None or audit is None):
                run.budget_state = "legacy_unknown"
                self._fail_claim(session, run, current, "legacy_usage_unknown")
                conflict = RuntimeConflict("历史执行用量不可确认，请重新发起", code="legacy_usage_unknown")
            else:
                try:
                    verify_audit(run, audit, current)
                except LeaseConflict as exc:
                    raise RuntimeConflict(str(exc), code="lease_inconsistent") from exc
                reason = time_budget_reason(run, audit, current)
                if reason is not None:
                    self._close_time_budget(session, run, audit, current, reason)
                    return None
                if run.call_budget_state != "tracked":
                    self._fail_call_history(session, run, audit, current)
                    conflict = CallHistoryUnknown()
                elif run.lease_until > current:
                    return None
                else:
                    expire_attempt(run, audit)
                    if run.attempt >= run.max_attempts:
                        self._fail_claim(session, run, current, "attempt_budget_exceeded")
                        return None
                    run.attempt += 1
            if conflict is None:
                run.status, run.updated_at = "running", current
                run.lease_token = token_hex(32)
                run.lease_until = current + timedelta(seconds=self.lease_seconds)
                session.add(SupportRunAttempt(
                    run_id=run.id, attempt=run.attempt, lease_token=run.lease_token,
                    status="running", started_at=current, heartbeat_at=current,
                    lease_until=run.lease_until, active_ms=0,
                ))
                run.next_seq += 1
                session.add(SupportRunEvent(
                    run_id=run.id, attempt=run.attempt, seq=run.next_seq,
                    type="run.started", payload={"attempt": run.attempt},
                ))
                claim = SupportClaim(owner_id, run.id, run.attempt, run.lease_token)
        if conflict is not None:
            raise conflict
        return claim

    def renew(self, claim: SupportClaim, *, timeout_ms: int | None = None) -> datetime:
        """Renew only the caller's still-live lease; never acquire one implicitly."""
        failure = None
        expiry = None
        with self.sessions.begin() as session:
            bound_probe_time(session, timeout_ms)
            run = self._locked_run(session, claim.owner_id, claim.run_id)
            audit = locked_attempt(session, run)
            current = lease_time(session, self.clock)
            if (
                run.status != "running" or run.attempt != claim.attempt
                or run.budget_state != "tracked" or run.first_started_at is None
                or not isinstance(claim.lease_token, str) or not claim.lease_token
                or not claim.lease_token.isascii()
                or not isinstance(run.lease_token, str) or not run.lease_token or not run.lease_token.isascii()
                or not compare_digest(claim.lease_token, run.lease_token)
                or run.lease_until is None or run.lease_until <= current or audit is None
            ):
                raise RuntimeConflict("执行租约已失效", code="lease_invalid")
            try:
                verify_audit(run, audit, current)
            except LeaseConflict as exc:
                raise RuntimeConflict(str(exc), code="lease_inconsistent") from exc
            reason = time_budget_reason(run, audit, current)
            if reason is not None:
                self._close_time_budget(session, run, audit, current, reason)
                failure = RunBudgetExceeded(reason)
            else:
                account_active(run, audit, current)
                audit.heartbeat_at = current
                run.lease_until = max(run.lease_until, current + timedelta(seconds=self.lease_seconds))
                audit.lease_until = run.lease_until
                expiry = run.lease_until
        if failure is not None:
            raise failure
        return expiry

    async def execute(
        self,
        claim: SupportClaim,
        engine: Any,
        question: str,
        *,
        messages: list[dict] | None = None,
        cancel_event=None,
    ):
        """Run the injected engine and commit its public events and terminal result."""

        from .calls import SupportCallBudget
        from .run_metrics import AttemptMetrics, active_metrics

        calls = SupportCallBudget(self)

        async def emit(event_type: str, payload: dict):
            self.events.append_event(
                claim.owner_id,
                claim.run_id,
                event_type,
                payload,
                expected_attempt=claim.attempt,
                lease_token=claim.lease_token,
            )

        publishing = False
        metrics = AttemptMetrics(engine, claim.attempt)
        token = active_metrics.set(metrics)
        try:
            context, revision = self.load_confirmed_context(claim.owner_id, claim.run_id)
            self.catalog.validate(claim.owner_id, context)
            async with RunLeaseHeartbeat(self, claim, context, cancel_event) as heartbeat:
                if hasattr(engine, "bind_storage"):
                    engine.bind_storage(self.sessions, claim)
                if hasattr(engine, "bind_call_budget"):
                    engine.bind_call_budget(calls, claim)
                result = await engine.run(
                    question,
                    messages=messages or [],
                    event_hook=emit,
                    cancel_event=cancel_event,
                    confirmed_context=context,
                    context_revision=revision,
                )
                heartbeat.check()
                await await_lease_call(claim, heartbeat.check_budget)
                heartbeat.check()
                usage = await await_lease_call(claim, calls.snapshot, claim)
                result.tool_calls = usage["tool_calls"]
                payload = {"steps": result.steps, "tool_calls": result.tool_calls, "metrics": metrics.summary()}
                if result.answer is not None:
                    payload["answer"] = result.answer
                if result.question is not None:
                    payload["question"] = result.question
                if result.gaps:
                    payload["gaps"] = result.gaps
                if result.message_id is not None or result.citations:
                    payload["citations"] = result.citations
                content = result.question if result.status == "awaiting_input" else result.answer
                publishing = True
                self.events.finish_run(
                    claim.owner_id, claim.run_id, result.status, content, payload,
                    expected_attempt=claim.attempt, lease_token=claim.lease_token,
                    message_id=result.message_id,
                )
                return result
        except EventConflict:
            raise
        except (RunBudgetExceeded, CallHistoryUnknown):
            raise  # The budget service already committed the terminal transaction.
        except CallLimitExceeded as exc:
            await await_lease_call(claim, calls.stop_limit, claim, exc.code)
            raise
        except Exception as exc:
            if publishing:
                raise  # A rolled-back terminal publish stays uncommitted.
            failure = {"error": type(exc).__name__, "message": str(exc)[:500], "metrics": metrics.summary()}
            error_code = getattr(exc, "code", None)
            if isinstance(error_code, str):
                failure["code"] = error_code[:100]
            safe_failure = isinstance(exc, (StreamStateUnavailable, LeaseHeartbeatUnavailable, ExecutionAuthorizationRevoked, CallStorageUnavailable))
            try:
                if safe_failure:
                    await await_lease_call(claim, self.events.append_event,
                        claim.owner_id, claim.run_id, "run.failed", failure,
                        expected_attempt=claim.attempt, lease_token=claim.lease_token, timeout_ms=2000)
                else:
                    self.events.append_event(
                        claim.owner_id, claim.run_id, "run.failed", failure,
                        expected_attempt=claim.attempt, lease_token=claim.lease_token,
                    )
            except EventConflict:
                raise
            except Exception:
                if safe_failure:
                    raise exc from None
                raise
            raise
        finally:
            active_metrics.reset(token)

    def enforce_time_budget(self, claim: SupportClaim, *, timeout_ms: int | None = None) -> None:
        """Check the accepted limits; commit an exhausted result before signalling stop."""
        failure = None
        with self.sessions.begin() as session:
            bound_probe_time(session, timeout_ms)
            try:
                run = self._locked_run(session, claim.owner_id, claim.run_id)
            except RuntimeConflict as exc:
                raise EventConflict("运行不存在") from exc
            audit = locked_attempt(session, run)
            current = lease_time(session, self.clock)
            try:
                verify_live_lease(run, audit, current, claim.attempt, claim.lease_token)
            except LeaseConflict as exc:
                raise EventConflict(str(exc), code=exc.code) from exc
            reason = time_budget_reason(run, audit, current)
            if reason is not None:
                self._close_time_budget(session, run, audit, current, reason)
                failure = RunBudgetExceeded(reason)
        if failure is not None:
            raise failure

    def load_confirmed_context(self, owner_id: str, run_id: str) -> tuple[dict, int]:
        """Read immutable accepted scope, never the conversation's later selection."""
        with self.sessions() as session:
            run = session.scalar(
                select(SupportRun)
                .join(SupportConversation, SupportRun.conversation_id == SupportConversation.id)
                .where(SupportRun.id == run_id, SupportConversation.owner_id == owner_id)
            )
            if run is None:
                raise RuntimeConflict("运行归属错误")
            context = ContextPatch.model_validate(run.context_snapshot).model_dump(mode="json", exclude_unset=True)
            return deepcopy(context), run.context_revision

    def load_question(self, owner_id: str, run_id: str, *, include_history: bool = False) -> tuple[str, list[dict]]:
        """Load persisted user context for a Celery task or a resumed worker."""
        with self.sessions() as session:
            row = session.scalar(
                select(SupportRun)
                .join(SupportConversation, SupportRun.conversation_id == SupportConversation.id)
                .where(
                    SupportRun.id == run_id,
                    SupportConversation.owner_id == owner_id,
                )
            )
            if row is None:
                raise RuntimeConflict("运行归属错误")
            current_message = session.scalar(
                select(SupportMessage)
                .where(SupportMessage.run_id == run_id, SupportMessage.role == "user")
                .order_by(SupportMessage.created_at.desc(), SupportMessage.id.desc())
                .limit(1)
            )
            if current_message is None:
                raise RuntimeConflict("运行缺少用户消息")
            statement = (
                    select(SupportMessage, SupportRun.context_snapshot)
                    .join(SupportRun, SupportMessage.run_id == SupportRun.id)
                    .where(
                        SupportRun.conversation_id == row.conversation_id,
                        or_(
                            SupportRun.created_at < row.created_at,
                            and_(SupportRun.created_at == row.created_at, SupportRun.id < row.id),
                            SupportMessage.id == current_message.id,
                        ),
                        or_(
                            SupportMessage.role == "user",
                            and_(
                                SupportMessage.role == "assistant",
                                SupportMessage.status.in_({"completed", "partial"}),
                            ),
                        ),
                    )
                    .order_by(
                        SupportRun.created_at.desc(),
                        SupportRun.id.desc(),
                        case((SupportMessage.role == "assistant", 1), else_=0).desc(),
                        SupportMessage.created_at.desc(),
                        SupportMessage.id.desc(),
                    )
            )
            if not include_history:
                statement = statement.limit(12)
            messages = []
            for message, context in reversed(session.execute(statement).all()):
                item = {"role": message.role, "content": message.content}
                if include_history:
                    item.update(
                        message_id=message.id, run_id=message.run_id,
                        environment_id=context.get("environment_id"), created_at=message.created_at.isoformat(),
                    )
                messages.append(item)
            return current_message.content, messages

    def owner_for_run(self, run_id: str) -> str:
        with self.sessions() as session:
            owner = session.scalar(
                select(SupportConversation.owner_id)
                .join(SupportRun, SupportRun.conversation_id == SupportConversation.id)
                .where(SupportRun.id == run_id)
            )
            if owner is None:
                raise RuntimeConflict("运行不存在")
            return owner
