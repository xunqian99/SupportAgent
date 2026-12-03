"""Owner-authorized retries with atomic acceptance and conversation locking."""

from copy import deepcopy
from uuid import UUID, uuid4

import psycopg
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from ..storage import (
    SupportConversation,
    SupportMessage,
    SupportResumeRequest,
    SupportRun,
    SupportRunEvent,
    SupportRunOutbox,
)
from .checkpoints import request_hash
from .context import ContextPatch, EnvironmentCatalog
from .events import ACTIVE, TERMINAL, EventConflict, SupportEventStore
from .leases import bound_probe_time, lease_time, locked_attempt
from .resumptions import (
    RESUMABLE,
    ResumeConflict,
    budget_reason,
    closed_history,
    inspect_graph,
    source_terminal,
)

LIMIT_FIELDS = ("max_attempts", "max_active_ms", "max_wall_ms", "max_decisions", "max_tool_calls")


class RecoveryUnavailable(RuntimeError):
    code = "recovery_unavailable"

    def __init__(self):
        super().__init__("暂时无法保存执行请求，请稍后使用同一请求标识重试")


class SupportRunRecovery:
    def __init__(self, sessions, *, catalog=None):
        self.sessions = sessions
        self.catalog = catalog if catalog is not None else EnvironmentCatalog()
        self.clock = None

    def resume(self, owner_id, run_id, client_request_id, expected_attempt):
        if not isinstance(client_request_id, str):
            raise ValueError("client_request_id 必须为 UUID 字符串")
        try:
            key = str(UUID(client_request_id))
        except ValueError:
            raise ValueError("client_request_id 必须为 UUID 字符串") from None
        if type(expected_attempt) is not int or not 1 <= expected_attempt <= 2:
            raise ValueError("expected_attempt 必须为1–2的整数")
        fingerprint = request_hash({"kind": "resume", "run_id": run_id, "expected_attempt": expected_attempt})
        try:
            with self.sessions.begin() as session:
                bound_probe_time(session, 2000)
                conversation_id = session.scalar(select(SupportRun.conversation_id)
                    .join(SupportConversation, SupportRun.conversation_id == SupportConversation.id)
                    .where(SupportRun.id == run_id, SupportConversation.owner_id == owner_id))
                if conversation_id is None:
                    raise EventConflict("运行不存在", code="not_found")
                conversation = session.scalar(select(SupportConversation).where(
                    SupportConversation.id == conversation_id, SupportConversation.owner_id == owner_id,
                ).with_for_update())
                if conversation is None:
                    raise EventConflict("运行不存在", code="not_found")
                run = session.scalar(select(SupportRun).where(SupportRun.id == run_id, SupportRun.conversation_id == conversation.id).with_for_update())
                if run is None:
                    raise EventConflict("运行不存在", code="not_found")
                audit = locked_attempt(session, run)
                existing = session.scalar(select(SupportResumeRequest).where(
                    SupportResumeRequest.run_id == run.id, SupportResumeRequest.client_request_id == key,
                ).with_for_update())
                if existing is not None:
                    if existing.request_fingerprint != fingerprint:
                        raise EventConflict("同一恢复标识对应不同请求", code="idempotency_conflict")
                    return self._resumed(existing, run)
                if run.status not in RESUMABLE:
                    raise EventConflict("当前运行状态不能恢复", code="invalid_transition")
                if run.attempt != expected_attempt:
                    raise EventConflict("执行次数已变化，请刷新", code="attempt_conflict")
                if session.scalar(select(SupportRun.id).where(SupportRun.conversation_id == conversation.id, SupportRun.status.in_(ACTIVE)).with_for_update()) is not None:
                    raise EventConflict("会话已有活动运行", code="active_run")
                current = lease_time(session, self.clock)
                closed_history(session, run, audit, current)
                reason = budget_reason(run, audit, current)
                if reason is not None:
                    raise ResumeConflict(reason, "原运行预算已耗尽，请重新尝试")
                source_terminal(session, run, run.status, run.next_seq)
                if session.scalar(select(SupportResumeRequest.id).where(SupportResumeRequest.run_id == run.id, SupportResumeRequest.target_attempt == run.attempt + 1)):
                    raise ResumeConflict("resume_already_requested")
                self._question(session, run)
                context = ContextPatch.model_validate(run.context_snapshot).model_dump(mode="json", exclude_unset=True)
                self.catalog.validate(owner_id, context)
                inspect_graph(session, run, owner_id)
                current = lease_time(session, self.clock)
                reason = budget_reason(run, audit, current)
                if reason is not None:
                    raise ResumeConflict(reason, "原运行预算已耗尽，请重新尝试")
                grant = SupportResumeRequest(
                    id=str(uuid4()), run_id=run.id, client_request_id=key,
                    from_attempt=run.attempt, target_attempt=run.attempt + 1,
                    request_fingerprint=fingerprint, source_status=run.status,
                    source_event_seq=run.next_seq, queued_event_seq=run.next_seq + 1,
                )
                run.status, run.updated_at, run.next_seq = "queued", current, grant.queued_event_seq
                session.add(SupportRunEvent(run_id=run.id, attempt=run.attempt, seq=run.next_seq, type="run.resume_requested", payload={
                    "request_id": grant.id, "client_request_id": key,
                    "from_attempt": grant.from_attempt, "target_attempt": grant.target_attempt,
                }))
                session.flush()  # Both referenced events must exist before the grant.
                session.add(grant)
                outbox = session.scalar(select(SupportRunOutbox).where(SupportRunOutbox.run_id == run.id).with_for_update())
                if outbox is None:
                    session.add(SupportRunOutbox(run_id=run.id))
                else:
                    outbox.published_at = None
                session.flush()
                return self._resumed(grant, run)
        except ResumeConflict as exc:
            raise EventConflict(str(exc), code=exc.code) from None
        except (SQLAlchemyError, psycopg.Error, OSError):
            raise RecoveryUnavailable() from None

    @staticmethod
    def _resumed(grant, run):
        return {"id": grant.id, "run_id": run.id, "conversation_id": run.conversation_id,
                "client_request_id": grant.client_request_id, "from_attempt": grant.from_attempt,
                "target_attempt": grant.target_attempt, "accepted_seq": grant.queued_event_seq,
                "accepted_at": grant.accepted_at.isoformat()}

    def retry(self, owner_id, run_id, client_request_id):
        if not isinstance(client_request_id, str):
            raise ValueError("client_request_id 必须为 UUID 字符串")
        try:
            key = str(UUID(client_request_id))
        except ValueError:
            raise ValueError("client_request_id 必须为 UUID 字符串") from None
        fingerprint = request_hash({"kind": "retry", "parent_run_id": run_id})
        try:
            with self.sessions.begin() as session:
                bound_probe_time(session, 2000)
                # Discover scope without taking the run lock; every control
                # acceptance takes conversation before parent/active run locks.
                conversation_id = session.scalar(select(SupportRun.conversation_id)
                    .join(SupportConversation, SupportRun.conversation_id == SupportConversation.id)
                    .where(SupportRun.id == run_id, SupportConversation.owner_id == owner_id))
                if conversation_id is None:
                    raise EventConflict("运行不存在", code="not_found")
                conversation = session.scalar(select(SupportConversation)
                    .where(SupportConversation.id == conversation_id, SupportConversation.owner_id == owner_id)
                    .with_for_update())
                if conversation is None:
                    raise EventConflict("运行不存在", code="not_found")
                parent = session.scalar(select(SupportRun)
                    .where(SupportRun.id == run_id, SupportRun.conversation_id == conversation.id)
                    .with_for_update())
                if parent is None:
                    raise EventConflict("运行不存在", code="not_found")
                existing = session.scalar(select(SupportRun).where(
                    SupportRun.conversation_id == conversation.id, SupportRun.retry_request_id == key,
                ))
                if existing is not None:
                    if existing.parent_run_id != run_id or existing.retry_fingerprint != fingerprint:
                        raise EventConflict("同一重试请求标识对应不同原运行", code="idempotency_conflict")
                    return self._accepted(session, existing)
                if parent.status not in TERMINAL:
                    raise EventConflict("仅已结束运行可以重新尝试", code="invalid_transition")
                active = session.scalar(select(SupportRun.id).where(
                    SupportRun.conversation_id == conversation.id, SupportRun.status.in_(ACTIVE),
                ).with_for_update())
                if active is not None:
                    raise EventConflict("会话已有活动运行", code="active_run")
                question = self._question(session, parent)
                context = ContextPatch.model_validate(parent.context_snapshot).model_dump(mode="json", exclude_unset=True)
                self.catalog.validate(owner_id, context)
                child = SupportRun(
                    conversation_id=conversation.id, status="queued", next_seq=1,
                    parent_run_id=parent.id, retry_request_id=key, retry_fingerprint=fingerprint,
                    context_snapshot=deepcopy(context), context_revision=parent.context_revision,
                    request_fingerprint=request_hash({"content": question.content, "context_patch": {}, "expected_context_revision": None}),
                    **{name: getattr(parent, name) for name in LIMIT_FIELDS},
                )
                session.add(child)
                session.flush()
                message = SupportMessage(
                    conversation_id=conversation.id, run_id=child.id, role="user", content=question.content,
                    client_message_id=str(uuid4()),
                )
                session.add(message)
                session.flush()
                session.add_all([
                    SupportRunOutbox(run_id=child.id),
                    SupportRunEvent(run_id=child.id, attempt=1, seq=1, type="run.queued", payload={
                        "message_id": message.id, "parent_run_id": parent.id, "client_request_id": key,
                        "context_revision": child.context_revision,
                    }),
                ])
                session.flush()
                return self._accepted(session, child)
        except (SQLAlchemyError, OSError):
            # No database/private driver text can escape into a public event.
            raise RecoveryUnavailable() from None

    @staticmethod
    def _question(session, run):
        messages = list(session.scalars(select(SupportMessage).where(
            SupportMessage.run_id == run.id, SupportMessage.role == "user",
        )))
        if (len(messages) != 1 or messages[0].conversation_id != run.conversation_id
            or not messages[0].content.strip() or len(messages[0].content) > 8000):
            raise EventConflict("原运行用户消息不完整，请核对历史记录", code="history_inconsistent")
        return messages[0]

    def _accepted(self, session, child):
        return {
            **SupportEventStore(self.sessions)._accepted(self._question(session, child), child),
            "parent_run_id": child.parent_run_id,
            "client_request_id": child.retry_request_id,
        }
