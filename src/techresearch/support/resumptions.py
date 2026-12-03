"""Shared proofs for resume admission, queue claims and safe cancellation."""

from types import SimpleNamespace

from langgraph.checkpoint.postgres import PostgresSaver
from sqlalchemy import select

from ..storage import (
    SupportCallReservation,
    SupportGraphOperation,
    SupportResumeRequest,
    SupportRunAttempt,
    SupportRunEvent,
)
from .budgets import time_budget_reason

RESUMABLE = {"failed", "partial", "timed_out"}


class ResumeConflict(ValueError):
    def __init__(self, code, message="恢复依据不完整，请重新尝试创建新任务"):
        super().__init__(message)
        self.code = code


def closed_history(session, run, audit, current):
    """Verify known closed accounting without charging any interval again."""
    if (
        run.budget_state != "tracked"
        or run.call_budget_state != "tracked"
        or run.first_started_at is None
    ):
        raise ResumeConflict("legacy_usage_unknown")
    if audit is None or run.lease_token is not None or run.lease_until is not None:
        raise ResumeConflict("history_inconsistent")
    audits = list(
        session.scalars(
            select(SupportRunAttempt)
            .where(SupportRunAttempt.run_id == run.id)
            .order_by(SupportRunAttempt.attempt)
        )
    )
    if (
        [row.attempt for row in audits] != list(range(1, run.attempt + 1))
        or audits[0].started_at != run.first_started_at
        or sum(row.active_ms for row in audits) != run.active_ms
    ):
        raise ResumeConflict("history_inconsistent")
    for row in audits:
        if (
            row.status not in RESUMABLE | {"expired"}
            or row.ended_at is None
            or not run.first_started_at
            <= row.started_at
            <= row.heartbeat_at
            <= row.ended_at
            <= row.lease_until
            or row.ended_at > current
        ):
            raise ResumeConflict("history_inconsistent")
    calls = list(
        session.scalars(
            select(SupportCallReservation.category).where(SupportCallReservation.run_id == run.id)
        )
    )
    if (
        calls.count("decide") != run.decision_calls
        or calls.count("retrieve") + calls.count("mcp") != run.tool_calls
    ):
        raise ResumeConflict("history_inconsistent")


def budget_reason(run, audit, current):
    reason = time_budget_reason(run, audit, current)
    if reason is not None:
        return reason
    if run.attempt >= run.max_attempts:
        return "attempt_budget_exceeded"
    if run.decision_calls > run.max_decisions:
        return "decision_budget_exceeded"
    if run.tool_calls > run.max_tool_calls:
        return "tool_budget_exceeded"
    return None


def source_terminal(session, run, status, seq):
    audit = session.get(SupportRunAttempt, (run.id, run.attempt))
    event = session.scalar(
        select(SupportRunEvent).where(SupportRunEvent.run_id == run.id, SupportRunEvent.seq == seq)
    )
    if (
        status not in RESUMABLE
        or event is None
        or event.type != "run." + status
        or event.attempt != run.attempt
        or audit is None
        or audit.status not in {status, "expired"}
    ):
        raise ResumeConflict("history_inconsistent")
    return event


def queued_grant(session, run, audit, current):
    """A status flip alone is never permission to start another attempt."""
    from .checkpoints import request_hash

    closed_history(session, run, audit, current)
    grant = session.scalar(
        select(SupportResumeRequest)
        .where(
            SupportResumeRequest.run_id == run.id,
            SupportResumeRequest.from_attempt == run.attempt,
            SupportResumeRequest.target_attempt == run.attempt + 1,
        )
        .with_for_update()
    )
    if grant is None or grant.queued_event_seq != run.next_seq:
        raise ResumeConflict("resume_authorization_invalid")
    if grant.request_fingerprint != request_hash(
        {"kind": "resume", "run_id": run.id, "expected_attempt": run.attempt}
    ):
        raise ResumeConflict("resume_authorization_invalid")
    source_terminal(session, run, grant.source_status, grant.source_event_seq)
    queued = session.scalar(
        select(SupportRunEvent).where(
            SupportRunEvent.run_id == run.id, SupportRunEvent.seq == grant.queued_event_seq
        )
    )
    expected = {
        "request_id": grant.id,
        "client_request_id": grant.client_request_id,
        "from_attempt": grant.from_attempt,
        "target_attempt": grant.target_attempt,
    }
    if (
        queued is None
        or queued.type != "run.resume_requested"
        or queued.attempt != run.attempt
        or queued.payload != expected
        or session.get(SupportRunAttempt, (run.id, grant.target_attempt)) is not None
    ):
        raise ResumeConflict("resume_authorization_invalid")
    return grant


def inspect_graph(session, run, owner_id):
    """Read the accepted official checkpoint in the caller's locked PG txn."""
    from .checkpoints import GRAPH_VERSION
    from .graph import build_support_graph

    pointers = (run.graph_thread_id, run.graph_checkpoint_id, run.graph_version)
    if all(value is None for value in pointers):
        if session.scalar(
            select(SupportGraphOperation.run_id)
            .where(SupportGraphOperation.run_id == run.id)
            .limit(1)
        ):
            raise ResumeConflict("checkpoint_incompatible")
        return
    if (
        not all(pointers)
        or run.graph_version != GRAPH_VERSION
        or run.graph_thread_id != f"support:{owner_id}:{run.id}:{run.attempt}"
    ):
        raise ResumeConflict("checkpoint_incompatible")
    config = {
        "configurable": {
            "thread_id": run.graph_thread_id,
            "checkpoint_ns": "",
            "checkpoint_id": run.graph_checkpoint_id,
        }
    }
    saver = PostgresSaver(session.connection().connection.driver_connection)
    try:
        if saver.get_tuple(config) is None:
            raise ResumeConflict("checkpoint_incompatible")
        state = build_support_graph(SimpleNamespace(), checkpointer=saver).get_state(config)
    except (KeyError, TypeError, ValueError, NotImplementedError):
        raise ResumeConflict("checkpoint_incompatible") from None
    if not state.next:
        raise ResumeConflict("checkpoint_complete", "保存的图已结束，请使用重新尝试生成新回答")
