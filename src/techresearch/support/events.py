"""Durable SupportAgent conversation, run and SSE event journal."""

import hashlib
import json
from copy import deepcopy
from dataclasses import dataclass

from sqlalchemy import and_, delete, select, update

from ..storage import (
    SupportCallReservation,
    SupportConversation,
    SupportGraphOperation,
    SupportMessage,
    SupportReport,
    SupportResumeRequest,
    SupportRun,
    SupportRunAttempt,
    SupportRunEvent,
    SupportRunOutbox,
    now,
)
from .context import ContextError, ContextPatch, EnvironmentCatalog, merge_context
from .leases import (
    LeaseConflict,
    account_active,
    bound_probe_time,
    lease_time,
    locked_attempt,
    verify_audit,
    verify_live_lease,
)


class EventConflict(ValueError):
    """A duplicate message, active run or invalid event cursor/state."""

    def __init__(self, message: str, *, code: str = "event_conflict"):
        super().__init__(message)
        self.code = code


TERMINAL = {"completed", "partial", "failed", "cancelled", "timed_out", "awaiting_input"}
ACTIVE = {"queued", "running"}
DEFAULT_CONVERSATION_TITLES = {"新的技术研究", "新会话"}
_UNSET = object()


def _summarize_title(content: str, limit: int = 28) -> str:
    clean = " ".join(content.split())
    if len(clean) <= limit:
        return clean
    return clean[:limit].rstrip() + "..."


@dataclass(frozen=True)
class SupportEventPage:
    events: list[dict]
    status: str
    last_seq: int


class SupportEventStore:
    def __init__(self, sessions, *, catalog: EnvironmentCatalog | None = None):
        self.sessions = sessions
        self.catalog = catalog if catalog is not None else EnvironmentCatalog()
        self.clock = None

    @staticmethod
    def _event(event: SupportRunEvent) -> dict:
        return {
            "run_id": event.run_id,
            "attempt": event.attempt,
            "seq": event.seq,
            "type": event.type,
            "payload": event.payload,
            "created_at": event.created_at.isoformat(),
        }

    @staticmethod
    def _message(message: SupportMessage) -> dict:
        return {
            "id": message.id,
            "conversation_id": message.conversation_id,
            "run_id": message.run_id,
            "role": message.role,
            "content": message.content,
            "client_message_id": message.client_message_id,
            "status": message.status,
            "revision": message.revision,
            "created_at": message.created_at.isoformat(),
        }

    @staticmethod
    def _run(run: SupportRun) -> dict:
        return {
            "id": run.id,
            "conversation_id": run.conversation_id,
            "status": run.status,
            "attempt": run.attempt,
            "tool_calls": run.tool_calls,
            "parent_run_id": run.parent_run_id,
            "context_snapshot": deepcopy(run.context_snapshot),
            "context_revision": run.context_revision,
            "last_seq": run.next_seq,
            "created_at": run.created_at.isoformat(),
            "updated_at": run.updated_at.isoformat(),
        }

    def create_conversation(self, owner_id: str, title: str) -> dict:
        if not title.strip() or len(title) > 200:
            raise EventConflict("会话标题无效")
        with self.sessions.begin() as session:
            row = SupportConversation(owner_id=owner_id, title=title.strip())
            session.add(row)
            session.flush()
            return {"id": row.id, "title": row.title, "created_at": row.created_at.isoformat()}

    def rename_conversation(self, owner_id: str, conversation_id: str, title: str) -> dict:
        clean = " ".join(title.split())
        if not clean or len(clean) > 200:
            raise EventConflict("会话标题无效")
        with self.sessions.begin() as session:
            row = self._owned_conversation(session, owner_id, conversation_id)
            row.title = clean
            session.flush()
            return {"id": row.id, "title": row.title, "created_at": row.created_at.isoformat()}

    def delete_conversation(self, owner_id: str, conversation_id: str) -> dict:
        with self.sessions.begin() as session:
            row = self._owned_conversation(session, owner_id, conversation_id)
            runs = list(
                session.scalars(
                    select(SupportRun)
                    .where(SupportRun.conversation_id == row.id)
                    .with_for_update()
                ).all()
            )
            if any(run.status in ACTIVE for run in runs):
                raise EventConflict("会话有运行中的任务，请先取消后再删除")
            run_ids = [run.id for run in runs]
            if run_ids:
                session.execute(delete(SupportResumeRequest).where(SupportResumeRequest.run_id.in_(run_ids)))
                session.execute(delete(SupportCallReservation).where(SupportCallReservation.run_id.in_(run_ids)))
                session.execute(delete(SupportGraphOperation).where(SupportGraphOperation.run_id.in_(run_ids)))
            session.execute(delete(SupportReport).where(SupportReport.conversation_id == row.id))
            session.execute(delete(SupportMessage).where(SupportMessage.conversation_id == row.id))
            if run_ids:
                session.execute(delete(SupportRunOutbox).where(SupportRunOutbox.run_id.in_(run_ids)))
                session.execute(delete(SupportRunEvent).where(SupportRunEvent.run_id.in_(run_ids)))
                session.execute(delete(SupportRunAttempt).where(SupportRunAttempt.run_id.in_(run_ids)))
                session.execute(
                    update(SupportRun)
                    .where(SupportRun.conversation_id == row.id)
                    .values(parent_run_id=None, retry_request_id=None, retry_fingerprint=None)
                )
                session.execute(delete(SupportRun).where(SupportRun.conversation_id == row.id))
            session.execute(delete(SupportConversation).where(SupportConversation.id == row.id))
            return {"id": conversation_id, "deleted": True}

    def _owned_conversation(self, session, owner_id: str, conversation_id: str):
        row = session.scalar(
            select(SupportConversation)
            .where(SupportConversation.id == conversation_id, SupportConversation.owner_id == owner_id)
            .with_for_update()
        )
        if row is None:
            raise EventConflict("会话不存在", code="not_found")
        return row

    def append_user_message(
        self,
        owner_id: str,
        title: str,
        content: str,
        client_message_id: str,
        conversation_id: str | None = None,
        *,
        context_patch=_UNSET,
        expected_context_revision: int | None = None,
    ) -> dict:
        if not content.strip() or len(content) > 8000 or not client_message_id.strip():
            raise EventConflict("消息或幂等键无效")
        if context_patch is _UNSET:
            patch = {}
        elif context_patch is None:
            raise ContextError("invalid_context", "context_patch 必须为对象")
        else:
            patch = ContextPatch.model_validate(context_patch).model_dump(mode="json", exclude_unset=True)
        if patch and (
            type(expected_context_revision) is not int or expected_context_revision < 0
        ):
            raise ContextError("invalid_context", "条件更新必须携带非负整数 expected_context_revision")
        fingerprint = hashlib.sha256(json.dumps(
            {"content": content, "context_patch": patch, "expected_context_revision": expected_context_revision if patch else None},
            sort_keys=True, ensure_ascii=False, separators=(",", ":"),
        ).encode("utf-8")).hexdigest()
        with self.sessions.begin() as session:
            conversation = (
                self._owned_conversation(session, owner_id, conversation_id)
                if conversation_id is not None else None
            )
            existing_query = (
                select(SupportMessage)
                .join(SupportConversation, SupportMessage.conversation_id == SupportConversation.id)
                .where(
                    SupportConversation.owner_id == owner_id,
                    SupportMessage.client_message_id == client_message_id,
                )
            )
            if conversation is not None:
                existing_query = existing_query.where(SupportMessage.conversation_id == conversation.id)
            existing = session.scalar(existing_query)
            if existing is not None:
                original_run = session.get(SupportRun, existing.run_id)
                if original_run.request_fingerprint is None:
                    matches = existing.content == content and not patch
                else:
                    matches = original_run.request_fingerprint == fingerprint
                if not matches:
                    raise EventConflict("同一消息幂等键对应不同请求")
                owner_conv = conversation or session.get(SupportConversation, existing.conversation_id)
                return self._accepted(
                    existing,
                    original_run,
                    conversation_title=owner_conv.title if owner_conv is not None else None,
                )
            if conversation_id is None:
                conversation = session.scalar(
                    select(SupportConversation)
                    .where(SupportConversation.owner_id == owner_id, SupportConversation.title == title.strip())
                    .order_by(SupportConversation.created_at.desc())
                    .with_for_update()
                )
                if conversation is None:
                    conversation = SupportConversation(owner_id=owner_id, title=title.strip())
                    session.add(conversation)
                    session.flush()
            if conversation.title in DEFAULT_CONVERSATION_TITLES:
                has_messages = session.scalar(
                    select(SupportMessage.id)
                    .where(SupportMessage.conversation_id == conversation.id)
                    .limit(1)
                )
                if has_messages is None:
                    summarized = _summarize_title(content)
                    if summarized:
                        conversation.title = summarized
            active = session.scalar(
                select(SupportRun)
                .where(SupportRun.conversation_id == conversation.id, SupportRun.status.in_(ACTIVE))
                .order_by(SupportRun.created_at.desc())
                .with_for_update()
            )
            if active is not None:
                raise EventConflict("会话已有活动运行")
            if patch and expected_context_revision != conversation.context_revision:
                raise EventConflict("确认条件版本已过期，请刷新后重试")
            context = merge_context(conversation.confirmed_context, patch)
            self.catalog.validate(owner_id, context)
            if context != conversation.confirmed_context:
                conversation.confirmed_context = deepcopy(context)
                conversation.context_revision += 1
            run = SupportRun(
                conversation_id=conversation.id, status="queued", next_seq=1,
                context_snapshot=deepcopy(context), context_revision=conversation.context_revision,
                request_fingerprint=fingerprint,
            )
            session.add(run)
            session.flush()
            session.add(SupportRunOutbox(run_id=run.id))
            message = SupportMessage(
                conversation_id=conversation.id,
                run_id=run.id,
                role="user",
                content=content,
                client_message_id=client_message_id,
            )
            session.add(message)
            session.flush()
            session.add(
                SupportRunEvent(
                    run_id=run.id,
                    attempt=run.attempt,
                    seq=1,
                    type="run.queued",
                    payload={
                        "message_id": message.id, "context_patch": patch,
                        "context_revision": run.context_revision,
                        "confirmed_at": message.created_at.isoformat() if patch else None,
                    },
                )
            )
            session.flush()
            return self._accepted(message, run, conversation_title=conversation.title)

    def _accepted(self, message: SupportMessage, run: SupportRun, *, conversation_title: str | None = None) -> dict:
        payload = {
            "conversation_id": message.conversation_id, "run_id": run.id,
            "message": self._message(message), "context_snapshot": deepcopy(run.context_snapshot),
            "context_revision": run.context_revision,
        }
        if conversation_title is not None:
            payload["conversation_title"] = conversation_title
        return payload

    def append_event(
        self,
        owner_id: str,
        run_id: str,
        event_type: str,
        payload: dict,
        *,
        expected_attempt: int | None = None,
        lease_token: str | None = None,
        timeout_ms: int | None = None,
    ) -> dict:
        with self.sessions.begin() as session:
            bound_probe_time(session, timeout_ms)
            run = self._owned_run(session, owner_id, run_id, expected_attempt, lease_token)
            if event_type == "run.started":
                run.status = "running"
            elif event_type.startswith("run.") and event_type.rsplit(".", 1)[-1] in TERMINAL:
                status = event_type.rsplit(".", 1)[-1]
                self._end_lease(session, run, status, expected_attempt, lease_token)
                if status in {"failed", "cancelled", "timed_out", "partial"}:
                    self._close_incomplete_drafts(session, run, status)
                run.status = status
            run.next_seq += 1
            run.updated_at = now()
            event = SupportRunEvent(
                run_id=run.id,
                attempt=run.attempt,
                seq=run.next_seq,
                type=event_type,
                payload=payload,
            )
            session.add(event)
            session.flush()
            return self._event(event)

    def _owned_run(self, session, owner_id: str, run_id: str, expected_attempt: int | None = None, lease_token: str | None = None):
        run = session.scalar(
            select(SupportRun)
            .join(SupportConversation, SupportRun.conversation_id == SupportConversation.id)
            .where(SupportRun.id == run_id, SupportConversation.owner_id == owner_id)
            .with_for_update(of=SupportRun)
        )
        if run is None:
            raise EventConflict("运行不存在")
        if expected_attempt is not None and run.attempt != expected_attempt:
            raise EventConflict("attempt 已过期")
        if run.status in TERMINAL:
            raise EventConflict("运行已结束，不能追加事件")
        audit = locked_attempt(session, run)
        try:
            verify_live_lease(run, audit, lease_time(session, self.clock), expected_attempt, lease_token)
        except LeaseConflict as exc:
            raise EventConflict(str(exc), code=exc.code) from exc
        return run

    def verify_active_attempt(self, owner_id: str, run_id: str, expected_attempt: int, lease_token: str | None = None, *, timeout_ms: int | None = None) -> None:
        """A short, unlocked run/audit read for idle stream fencing; never renews."""
        with self.sessions() as session:
            bound_probe_time(session, timeout_ms)
            row = session.execute(select(SupportRun, SupportRunAttempt)
                .join(SupportConversation, SupportRun.conversation_id == SupportConversation.id)
                .outerjoin(SupportRunAttempt, and_(SupportRunAttempt.run_id == SupportRun.id,
                    SupportRunAttempt.attempt == SupportRun.attempt))
                .where(SupportRun.id == run_id, SupportConversation.owner_id == owner_id)).first()
            if row is None:
                raise EventConflict("运行不存在")
            try:
                verify_live_lease(row[0], row[1], lease_time(session, self.clock), expected_attempt, lease_token)
            except LeaseConflict as exc:
                raise EventConflict(str(exc), code=exc.code) from exc

    def _end_lease(self, session, run, status, expected_attempt=None, lease_token=None, *, control=False):
        """Caller already owns the run lock; close audit before acquiring message locks."""
        audit = locked_attempt(session, run)
        current = lease_time(session, self.clock)
        if control:
            virgin = run.status == "queued" and run.first_started_at is None and audit is None and run.lease_token is None
            if run.status == "queued" and audit is not None and audit.status != "running":
                from .resumptions import ResumeConflict, closed_history

                try:
                    closed_history(session, run, audit, current)
                except ResumeConflict:
                    pass  # Existing control cancellation preserves unknown history explicitly.
                else:
                    return current  # Closed time is known; never settle it twice.
            if not virgin:
                try:
                    if audit is None or run.budget_state != "tracked":
                        raise LeaseConflict("历史执行用量不可确认")
                    verify_audit(run, audit, current)
                    ended = min(current, run.lease_until)
                    account_active(run, audit, ended)
                    audit.status, audit.ended_at = status, ended
                except LeaseConflict:
                    run.budget_state = "legacy_unknown"
                    if audit is not None and audit.status == "running":
                        audit.status, audit.ended_at = status, None
        else:
            try:
                verify_live_lease(run, audit, current, expected_attempt, lease_token)
                account_active(run, audit, current)
            except LeaseConflict as exc:
                raise EventConflict(str(exc), code=exc.code) from exc
            audit.status, audit.ended_at = status, current
        run.lease_token = run.lease_until = None
        return current

    @staticmethod
    def _assistant_key(run):
        return f"assistant:{run.id}" + (f":{run.attempt}" if run.attempt > 1 else "")

    def _ensure_assistant(self, session, run):
        message = session.scalar(select(SupportMessage).where(
            SupportMessage.run_id == run.id,
            SupportMessage.client_message_id == self._assistant_key(run),
        ))
        if message is not None:
            return message
        previous = list(session.scalars(select(SupportMessage).where(
            SupportMessage.run_id == run.id, SupportMessage.role == "assistant",
            SupportMessage.status.in_({"streaming", "partial"}),
        ).order_by(SupportMessage.created_at, SupportMessage.id)))
        message = SupportMessage(
            conversation_id=run.conversation_id, run_id=run.id, role="assistant", content="",
            client_message_id=self._assistant_key(run), status="streaming",
        )
        session.add(message)
        session.flush()
        for old in previous:
            if old.status == "streaming":
                old.status = "partial"
                old.revision += 1
            run.next_seq += 1
            session.add(SupportRunEvent(
                run_id=run.id, attempt=run.attempt, seq=run.next_seq, type="message.superseded",
                payload={"message_id":old.id, "replacement_message_id":message.id, "revision":old.revision},
            ))
        return message

    def ensure_assistant_message(self, owner_id: str, run_id: str, *, expected_attempt: int, lease_token: str | None = None) -> dict:
        """One durable draft per attempt; previous partial content stays separate."""
        with self.sessions.begin() as session:
            run = self._owned_run(session, owner_id, run_id, expected_attempt, lease_token)
            message = self._ensure_assistant(session, run)
            return self._message(message)

    def append_message_delta(
        self,
        owner_id: str,
        run_id: str,
        message_id: str,
        text: str,
        *,
        expected_attempt: int,
        lease_token: str | None = None,
    ) -> dict:
        if not text:
            raise EventConflict("空的流式片段")
        with self.sessions.begin() as session:
            run = self._owned_run(session, owner_id, run_id, expected_attempt, lease_token)
            message = session.scalar(
                select(SupportMessage)
                .where(SupportMessage.id == message_id, SupportMessage.run_id == run.id)
                .with_for_update()
            )
            if message is None or message.role != "assistant":
                raise EventConflict("助手消息不存在")
            if message.client_message_id != self._assistant_key(run) or message.status != "streaming":
                raise EventConflict("助手消息不属于当前attempt的活动草稿")
            message.content += text
            message.status = "streaming"
            message.revision += 1
            run.next_seq += 1
            run.updated_at = now()
            event = SupportRunEvent(
                run_id=run.id,
                attempt=run.attempt,
                seq=run.next_seq,
                type="message.delta",
                payload={"message_id": message.id, "text": text, "revision": message.revision},
            )
            session.add(event)
            session.flush()
            return {"content": message.content, "revision": message.revision}

    def finalize_message(
        self,
        owner_id: str,
        run_id: str,
        message_id: str,
        content: str,
        *,
        status: str,
        expected_attempt: int,
        lease_token: str | None = None,
        error: str | None = None,
    ) -> dict:
        if status not in {"completed", "partial"}:
            raise EventConflict("消息终态无效")
        with self.sessions.begin() as session:
            run = self._owned_run(session, owner_id, run_id, expected_attempt, lease_token)
            message = session.scalar(
                select(SupportMessage)
                .where(SupportMessage.id == message_id, SupportMessage.run_id == run.id)
                .with_for_update()
            )
            if message is None or message.role != "assistant":
                raise EventConflict("助手消息不存在")
            if message.client_message_id != self._assistant_key(run) or message.status != "streaming":
                raise EventConflict("助手消息不属于当前attempt的活动草稿")
            message.content = content
            message.status = status
            message.revision += 1
            run.next_seq += 1
            run.updated_at = now()
            payload = {
                "message_id": message.id,
                "text": message.content,
                "revision": message.revision,
            }
            if error is not None:
                payload["error"] = error
            event = SupportRunEvent(
                run_id=run.id,
                attempt=run.attempt,
                seq=run.next_seq,
                type="message.finalized" if status == "completed" else "message.partial",
                payload=payload,
            )
            session.add(event)
            session.flush()
            return self._message(message)

    @staticmethod
    def _close_incomplete_drafts(session, run: SupportRun, reason: str) -> None:
        """Close only saved drafts under the caller's already-locked run transaction."""
        drafts = session.scalars(
            select(SupportMessage)
            .where(
                SupportMessage.run_id == run.id,
                SupportMessage.role == "assistant",
                SupportMessage.status == "streaming",
            )
            .order_by(SupportMessage.created_at, SupportMessage.id)
            .with_for_update()
        )
        for message in drafts:
            message.status = "partial"
            message.revision += 1
            run.next_seq += 1
            session.add(SupportRunEvent(
                run_id=run.id,
                attempt=run.attempt,
                seq=run.next_seq,
                type="message.partial",
                payload={
                    "message_id": message.id,
                    "text": message.content,
                    "revision": message.revision,
                    "reason": reason,
                    "citations": [],
                },
            ))

    def cancel(self, owner_id: str, run_id: str) -> dict:
        with self.sessions.begin() as session:
            run = session.scalar(
                select(SupportRun)
                .join(SupportConversation, SupportRun.conversation_id == SupportConversation.id)
                .where(SupportRun.id == run_id, SupportConversation.owner_id == owner_id)
                .with_for_update(of=SupportRun)
            )
            if run is None:
                raise EventConflict("运行不存在")
            if run.status in TERMINAL:
                return self._run(run)
            current = self._end_lease(session, run, "cancelled", control=True)
            self._close_incomplete_drafts(session, run, "cancelled")
            run.status = "cancelled"
            run.next_seq += 1
            run.updated_at = current
            event = SupportRunEvent(
                run_id=run.id,
                attempt=run.attempt,
                seq=run.next_seq,
                type="run.cancelled",
                payload={},
            )
            session.add(event)
            session.flush()
            return self._run(run)

    @staticmethod
    def _committed_compose(session, run, message, content, payload):
        """Publish an immutable accepted result after a checkpoint crash, never an old prefix."""
        steps = payload.get("steps")
        if type(steps) is not int or steps < 1:
            return False
        operation = session.get(SupportGraphOperation, (run.id, f"compose.result:{steps}"))
        if operation is None or not 1 <= operation.attempt < run.attempt:
            return False
        saved = operation.result
        original_key = f"assistant:{run.id}" + (f":{operation.attempt}" if operation.attempt > 1 else "")
        return (
            isinstance(saved, dict) and saved.get("status") in {"completed", "partial"}
            and saved.get("message_id") == message.id
            and saved.get("content") == content == message.content
            and message.client_message_id == original_key
        )

    def finish_run(
        self,
        owner_id: str,
        run_id: str,
        status: str,
        content: str | None,
        payload: dict,
        *,
        expected_attempt: int,
        lease_token: str | None = None,
        message_id: str | None = None,
    ) -> dict:
        """Commit the assistant reply and end this execution in one transaction."""
        if status not in {"completed", "partial", "awaiting_input"}:
            raise EventConflict("运行结束状态无效")
        with self.sessions.begin() as session:
            run = self._owned_run(session, owner_id, run_id, expected_attempt, lease_token)
            self._end_lease(session, run, status, expected_attempt, lease_token)
            if content is not None:
                if message_id is not None:
                    message = session.scalar(select(SupportMessage).where(
                        SupportMessage.run_id == run.id, SupportMessage.role == "assistant",
                        SupportMessage.id == message_id,
                    ))
                    if message is None:
                        raise EventConflict("助手消息不存在或归属错误")
                else:
                    message = self._ensure_assistant(session, run)
                if message.status != "streaming" or (
                    message.client_message_id != self._assistant_key(run)
                    and not self._committed_compose(session, run, message, content, payload)
                ):
                    raise EventConflict("助手消息不属于当前attempt的活动草稿")
                message.content = content
                message.status = "partial" if status == "partial" else "completed"
                message.revision += 1
                run.next_seq += 1
                session.add(SupportRunEvent(
                    run_id=run.id,
                    attempt=run.attempt,
                    seq=run.next_seq,
                    type="message.partial" if status == "partial" else "message.finalized",
                    payload={"message_id": message.id, "text": content, "revision": message.revision,
                             **({"citations":deepcopy(payload["citations"])} if "citations" in payload else {})},
                ))
            if status == "partial" and content is None:
                self._close_incomplete_drafts(session, run, status)
            run.status = status
            payload = {**payload, "tool_calls": run.tool_calls}
            run.next_seq += 1
            run.updated_at = now()
            event = SupportRunEvent(
                run_id=run.id,
                attempt=run.attempt,
                seq=run.next_seq,
                type=f"run.{status}",
                payload=payload,
            )
            session.add(event)
            session.flush()
            return self._event(event)

    def events_after(self, owner_id: str, run_id: str, after_seq: int = 0) -> list[dict]:
        return self.event_page(owner_id, run_id, after_seq).events

    def event_page(
        self, owner_id: str, run_id: str, after_seq: int = 0, *,
        limit: int | None = None, through_seq: int | None = None,
    ) -> SupportEventPage:
        """Bound the SQL read without changing the committed end cursor."""
        if after_seq < 0:
            raise EventConflict("事件游标无效")
        with self.sessions.begin() as session:
            run = session.scalar(
                select(SupportRun)
                .join(SupportConversation, SupportRun.conversation_id == SupportConversation.id)
                .where(SupportRun.id == run_id, SupportConversation.owner_id == owner_id)
                .with_for_update(read=True, of=SupportRun)
            )
            if run is None:
                raise EventConflict("运行不存在")
            if after_seq > run.next_seq:
                raise EventConflict("事件游标超过已提交末尾")
            statement = (
                select(SupportRunEvent)
                .where(SupportRunEvent.run_id == run_id, SupportRunEvent.seq > after_seq)
                .order_by(SupportRunEvent.seq)
            )
            if through_seq is not None:
                statement = statement.where(SupportRunEvent.seq <= through_seq)
            events = [self._event(event) for event in session.scalars(statement.limit(limit))]
            return SupportEventPage(events=events, status=run.status, last_seq=run.next_seq)

    def snapshot(self, owner_id: str, conversation_id: str) -> dict:
        with self.sessions() as session:
            # Bodies, revisions, citations and replay cursors must share a read
            # view. A newer cursor with an older body would skip a saved delta.
            session.connection(execution_options={"isolation_level": "REPEATABLE READ"})
            conversation = session.scalar(
                select(SupportConversation).where(
                    SupportConversation.id == conversation_id,
                    SupportConversation.owner_id == owner_id,
                )
            )
            if conversation is None:
                raise EventConflict("会话不存在")
            messages = list(
                session.scalars(
                    select(SupportMessage)
                    .where(SupportMessage.conversation_id == conversation_id)
                    .order_by(SupportMessage.created_at, SupportMessage.id)
                )
            )
            runs = list(
                session.scalars(
                    select(SupportRun)
                    .where(SupportRun.conversation_id == conversation_id)
                    .order_by(SupportRun.created_at, SupportRun.id)
                )
            )
            failure_by_run: dict[str, dict[str, str]] = {}
            failure_attempts: dict[str, int] = {}
            partial_gaps_by_run: dict[str, list[str]] = {}
            partial_attempts: dict[str, int] = {}
            citations_by_message: dict[str, list] = {}
            metrics_by_attempt = {}
            if runs:
                summary_events = session.scalars(
                    select(SupportRunEvent)
                    .where(
                        SupportRunEvent.run_id.in_([run.id for run in runs]),
                        SupportRunEvent.type.in_([
                            "run.completed", "run.awaiting_input", "run.failed", "run.timed_out",
                            "run.partial", "message.finalized", "message.partial",
                        ]),
                    )
                    .order_by(SupportRunEvent.seq)
                )
                for event in summary_events:
                    payload = event.payload if isinstance(event.payload, dict) else {}
                    if event.type.startswith("run.") and isinstance(payload.get("metrics"), dict):
                        metrics_by_attempt[event.run_id, event.attempt] = payload["metrics"]
                    if event.type in {"run.completed", "run.awaiting_input"}:
                        continue
                    if event.type == "run.partial":
                        raw_gaps = payload.get("gaps")
                        if isinstance(raw_gaps, list) and any(isinstance(item, str) and item for item in raw_gaps):
                            partial_gaps_by_run[event.run_id] = [item for item in raw_gaps if isinstance(item, str) and item]
                            partial_attempts[event.run_id] = event.attempt
                        continue
                    if event.type not in {"run.failed", "run.timed_out"}:
                        if "citations" in payload:
                            citations_by_message[payload.get("message_id")] = deepcopy(payload["citations"])
                        continue
                    failure_by_run[event.run_id] = {
                        "type": str(payload.get("error") or ("TimeoutError" if event.type == "run.timed_out" else "UnknownError")),
                        "message": str(payload.get("message") or ("后台运行超时" if event.type == "run.timed_out" else "后台运行失败")),
                    }
                    failure_attempts[event.run_id] = event.attempt
                    if event.type == "run.timed_out" and isinstance(payload.get("code"), str):
                        failure_by_run[event.run_id]["code"] = payload["code"]
            run_payloads = []
            for run in runs:
                payload = self._run(run)
                if (metrics := metrics_by_attempt.get((run.id, run.attempt))) and run.status in TERMINAL:
                    payload["metrics"] = metrics
                if run.status in {"failed", "timed_out"} and failure_attempts.get(run.id) == run.attempt:
                    payload["error"] = failure_by_run[run.id]
                elif run.status == "partial" and partial_attempts.get(run.id) == run.attempt:
                    payload["gaps"] = partial_gaps_by_run[run.id]
                run_payloads.append(payload)
            return {
                "conversation": {
                    "id": conversation.id, "title": conversation.title,
                    "confirmed_context": deepcopy(conversation.confirmed_context),
                    "context_revision": conversation.context_revision,
                },
                "messages": [{**self._message(message), "citations":citations_by_message.get(message.id, [])} for message in messages],
                "runs": run_payloads,
            }
