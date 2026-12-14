"""S5 runtime contracts: claim, fencing and durable ReAct completion."""

import pytest

from techresearch.storage import SupportMessage, SupportRunEvent, SupportRunOutbox
from techresearch.support.agent import ReActResult, SupportReActEngine
from techresearch.support.events import EventConflict, SupportEventStore
from techresearch.support.runtime import RuntimeConflict, SupportRunRuntime

from .recovery_fixture import expire_run
from .stream_fixture import scripted_stream
from .test_s5_recovery_scan import scan_case as scan_case


class FinishedEngine:
    async def run(self, question, *, messages=None, event_hook=None, **kwargs):
        if event_hook is not None:
            await event_hook("message.delta", {"text": "已检查队列。"})
        return ReActResult("completed", answer="队列正常。", steps=2, tool_calls=1)


@scripted_stream
class FinishProvider:
    async def generate(self, _system, _prompt, schema):
        return schema.model_validate({"kind": "finish", "answer": "凭据缺失，无法执行真实研究。"})


class EmptyRetrieval:
    async def search(self, *_args, **_kwargs):
        return []


class NoTools:
    async def call(self, *_args, **_kwargs):
        raise AssertionError("finish action should not call a tool")


class ReplyEngine:
    def __init__(self, status, text):
        self.status = status
        self.text = text

    async def run(self, question, **kwargs):
        if self.status == "awaiting_input":
            return ReActResult(self.status, question=self.text, steps=1)
        return ReActResult(self.status, answer=self.text, steps=1)


def test_b01_awaiting_input_is_not_reclaimed_or_left_as_active(session_factory, users):
    """TC-S4-01/05: waiting for a user is an ended execution, not a worker lease."""
    owner, _ = users
    store = SupportEventStore(session_factory)
    first = store.append_user_message(owner, "补充条件", "任务没结果", "b01-wait-first")
    claim = SupportRunRuntime(session_factory).claim(owner, first["run_id"])
    store.append_event(owner, first["run_id"], "run.awaiting_input", {"question": "哪个环境？"}, expected_attempt=claim.attempt, lease_token=claim.lease_token)
    assert SupportRunRuntime(session_factory).claim(owner, first["run_id"]) is None
    second = store.append_user_message(owner, "", "demo-a", "b01-wait-second", first["conversation_id"])
    assert second["run_id"] != first["run_id"]
    assert store.append_user_message(owner, "", "任务没结果", "b01-wait-first", first["conversation_id"])["run_id"] == first["run_id"]


def test_b01_message_idempotency_is_scoped_to_the_requested_conversation(session_factory, users):
    """TC-S4-05/R14: a replay key cannot redirect a request into a different chat."""
    owner, other = users
    store = SupportEventStore(session_factory)
    first_chat = store.create_conversation(owner, "同名会话")
    second_chat = store.create_conversation(owner, "同名会话")
    foreign_chat = store.create_conversation(other, "别人的会话")
    first = store.append_user_message(owner, "", "第一条", "same-client-id", first_chat["id"])
    second = store.append_user_message(owner, "", "另一条", "same-client-id", second_chat["id"])
    assert second["conversation_id"] == second_chat["id"]
    assert second["run_id"] != first["run_id"]
    with pytest.raises(EventConflict, match="不存在"):
        store.append_user_message(owner, "", "越权", "same-client-id", foreign_chat["id"])


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["completed", "partial", "awaiting_input"])
async def test_b01_runtime_persists_assistant_reply_and_releases_turn(session_factory, users, status):
    """TC-S4-01/02/05: a reply must survive reload and allow the next user turn."""
    owner, _ = users
    store = SupportEventStore(session_factory)
    created = store.append_user_message(owner, "多轮", "任务没有结果", f"b01-reply-{status}")
    runtime = SupportRunRuntime(session_factory)
    claim = runtime.claim(owner, created["run_id"])
    await runtime.execute(claim, ReplyEngine(status, "请提供运行环境。"), "任务没有结果")

    snapshot = store.snapshot(owner, created["conversation_id"])
    assert [(item["role"], item["content"]) for item in snapshot["messages"]] == [
        ("user", "任务没有结果"), ("assistant", "请提供运行环境。"),
    ]
    assistant_status = "partial" if status == "partial" else "completed"
    assert snapshot["messages"][-1]["status"] == assistant_status
    assert snapshot["runs"][0]["status"] == status
    tail = store.events_after(owner, created["run_id"])[-2:]
    assert tail[0]["type"] == ("message.partial" if status == "partial" else "message.finalized")
    assert tail[0]["payload"]["message_id"] == snapshot["messages"][-1]["id"]
    assert tail[1]["type"] == f"run.{status}"
    assert runtime.claim(owner, created["run_id"]) is None
    with pytest.raises(EventConflict, match="已结束"):
        store.append_event(owner, created["run_id"], "message.delta", {"text": "late"}, expected_attempt=1)

    following = store.append_user_message(
        owner, "", "环境是 demo-a", f"b01-next-{status}", created["conversation_id"],
    )
    assert following["run_id"] != created["run_id"]
    assert store.append_user_message(
        owner, "", "环境是 demo-a", f"b01-next-{status}", created["conversation_id"],
    ) == following


@pytest.mark.asyncio
async def test_b01_worker_receives_persisted_three_turn_history(session_factory, users, monkeypatch, support_worker_sizing_counter):
    """TC-S4-02: exercise the actual worker construction, not hand-injected history."""
    import asyncio
    import json

    from techresearch import worker

    owner, _ = users
    store = SupportEventStore(session_factory)
    runtime = SupportRunRuntime(session_factory)
    first = store.append_user_message(owner, "三轮", "任务没有结果", "b01-three-1")
    await runtime.execute(runtime.claim(owner, first["run_id"]), ReplyEngine("completed", "请提供环境。"), "任务没有结果")
    second = store.append_user_message(owner, "", "环境 demo-a，服务 worker", "b01-three-2", first["conversation_id"])
    await runtime.execute(runtime.claim(owner, second["run_id"]), ReplyEngine("completed", "上次观察仅是历史。"), "环境 demo-a，服务 worker")
    third = store.append_user_message(owner, "", "切换到 demo-b，它现在怎样？", "b01-three-3", first["conversation_id"])
    prompts = []

    @scripted_stream
    class RecordingProvider:
        async def generate(self, system, prompt, schema):
            prompts.append(json.loads(prompt))
            return schema.model_validate({"kind": "finish", "answer": "需要重新检查 demo-b。"})

    config = worker.settings().model_copy(update={"support_grounded_answers": False})
    monkeypatch.setattr(worker, "settings", lambda: config)
    monkeypatch.setattr(worker, "make_sessions", lambda config: session_factory)
    monkeypatch.setattr(worker, "Bailian", lambda config: RecordingProvider())
    result = await asyncio.to_thread(worker.support_run.run, third["run_id"])
    assert result["status"] == "completed"
    assert prompts[0]["question"] == "切换到 demo-b，它现在怎样？"
    assert [(m["role"], m["content"]) for m in prompts[0]["messages"]] == [
        ("user", "任务没有结果"), ("assistant", "请提供环境。"),
        ("user", "环境 demo-a，服务 worker"), ("assistant", "上次观察仅是历史。"),
    ]
    assert prompts[0]["observations"] == []
    assert store.snapshot(owner, first["conversation_id"])["messages"][-1]["content"] == "需要重新检查 demo-b。"


def test_b01_load_question_is_bounded_scoped_and_excludes_future_turns(session_factory, users):
    """TC-S4-02/05: bounded history cannot leak another account, chat or later run."""
    owner, other = users
    store = SupportEventStore(session_factory)
    runtime = SupportRunRuntime(session_factory)
    conversation = store.create_conversation(owner, "历史窗口")
    expected = []
    runs = []
    for number in range(8):
        question = f"历史问题-{number}"
        reply = f"保存回答-{number}"
        run = store.append_user_message(owner, "", question, f"b01-history-{number}", conversation["id"])
        runs.append(run)
        old_claim = runtime.claim(owner, run["run_id"])
        store.append_event(owner, run["run_id"], "run.completed", {}, expected_attempt=old_claim.attempt, lease_token=old_claim.lease_token)
        with session_factory.begin() as session:
            session.add(SupportMessage(
                conversation_id=conversation["id"], run_id=run["run_id"], role="assistant",
                content=reply, client_message_id=f"fixture-assistant-{number}", status="completed",
            ))
        expected.extend([{"role": "user", "content": question}, {"role": "assistant", "content": reply}])

    store.append_user_message(other, "别人的会话", "foreign-secret", "b01-other-owner")
    store.append_user_message(owner, "另一个会话", "other-chat-secret", "b01-other-chat")
    question, messages = runtime.load_question(owner, runs[-1]["run_id"])
    assert question == "历史问题-7"  # never take this run's assistant as the question
    assert messages == expected[:-1][-12:]
    old_question, old_messages = runtime.load_question(owner, runs[1]["run_id"])
    assert old_question == "历史问题-1"
    assert old_messages == expected[:3]
    with pytest.raises(RuntimeConflict, match="归属"):
        runtime.load_question(other, runs[-1]["run_id"])


@pytest.mark.asyncio
async def test_b01_reply_and_end_event_roll_back_together(session_factory, users):
    """TC-S5-02: a failed terminal insert must not publish an orphan assistant reply."""
    from sqlalchemy import event, select

    owner, _ = users
    store = SupportEventStore(session_factory)
    created = store.append_user_message(owner, "事务", "缺少环境", "b01-rollback")
    runtime = SupportRunRuntime(session_factory)
    claim = runtime.claim(owner, created["run_id"])

    def reject_end(mapper, connection, target):
        if target.type == "run.awaiting_input":
            raise RuntimeError("injected terminal insert failure")

    event.listen(SupportRunEvent, "before_insert", reject_end)
    try:
        with pytest.raises(RuntimeError, match="injected"):
            await runtime.execute(claim, ReplyEngine("awaiting_input", "请补充环境"), "缺少环境")
    finally:
        event.remove(SupportRunEvent, "before_insert", reject_end)
    with session_factory() as session:
        assert list(session.scalars(select(SupportMessage).where(
            SupportMessage.run_id == created["run_id"], SupportMessage.role == "assistant",
        ))) == []
    assert [e["type"] for e in store.events_after(owner, created["run_id"])] == ["run.queued", "run.started"]


def test_claim_is_serialized_and_reclaim_fences_old_attempt(session_factory, users):
    owner, _ = users
    store = SupportEventStore(session_factory)
    created = store.append_user_message(owner, "运行", "检查队列", "runtime-claim")
    with session_factory() as session:
        outbox = session.query(SupportRunOutbox).filter_by(run_id=created["run_id"]).one()
        assert outbox.published_at is None
    runtime = SupportRunRuntime(session_factory, lease_seconds=30)

    first = runtime.claim(owner, created["run_id"])
    assert first is not None
    assert first.attempt == 1
    assert runtime.claim(owner, created["run_id"]) is None

    expire_run(session_factory, created["run_id"])

    second = runtime.claim(owner, created["run_id"])
    assert second is not None
    assert second.attempt == 2
    with pytest.raises(EventConflict, match="attempt"):
        store.append_event(owner, created["run_id"], "message.delta", {"text": "旧 worker"}, expected_attempt=1)


@pytest.mark.asyncio
async def test_execute_persists_public_events_and_final_status(session_factory, users):
    owner, _ = users
    store = SupportEventStore(session_factory)
    created = store.append_user_message(owner, "运行", "检查队列", "runtime-execute")
    runtime = SupportRunRuntime(session_factory)
    claim = runtime.claim(owner, created["run_id"])
    result = await runtime.execute(claim, FinishedEngine(), "检查队列")

    assert result.status == "completed"
    events = store.events_after(owner, created["run_id"])
    assert [event["type"] for event in events] == [
        "run.queued",
        "run.started",
        "message.delta",
        "message.finalized",
        "run.completed",
    ]
    assert events[-1]["payload"]["answer"] == "队列正常。"
    snapshot = store.snapshot(owner, created["conversation_id"])
    assert snapshot["runs"][0]["status"] == "completed"


@pytest.mark.asyncio
async def test_execute_wires_runtime_events_into_support_react_engine(session_factory, users, support_sizing_counter):
    owner, _ = users
    store = SupportEventStore(session_factory)
    created = store.append_user_message(owner, "运行", "检查队列", "runtime-react-engine")
    runtime = SupportRunRuntime(session_factory)
    claim = runtime.claim(owner, created["run_id"])
    engine = SupportReActEngine(
        FinishProvider(),
        EmptyRetrieval(),
        NoTools(),
        owner_id=owner,
        counter=support_sizing_counter,
    )

    result = await runtime.execute(claim, engine, "检查队列")

    assert result.status == "completed"
    events = store.events_after(owner, created["run_id"])
    assert [event["type"] for event in events] == [
        "run.queued",
        "run.started",
        "context.built",
        "decision",
        "context.built",
        "message.delta",
        "evidence.checked",
        "message.finalized",
        "run.completed",
    ]


def test_stale_or_foreign_claim_is_rejected(session_factory, users):
    owner, other = users
    store = SupportEventStore(session_factory)
    created = store.append_user_message(owner, "运行", "检查队列", "runtime-owner")
    runtime = SupportRunRuntime(session_factory)
    with pytest.raises(RuntimeConflict, match="归属"):
        runtime.claim(other, created["run_id"])


def test_worker_dispatches_run_outbox_once(scan_case, monkeypatch):
    from techresearch import worker

    sessions, owner, _, store, _ = scan_case
    created = store.append_user_message(owner, "运行", "检查队列", "runtime-dispatch")
    with sessions() as session:
        outbox = session.query(SupportRunOutbox).filter_by(run_id=created["run_id"]).one()
        outbox_id = outbox.id
        assert outbox.published_at is None
    published = []

    class FakeTask:
        @staticmethod
        def apply_async(*, args, task_id, **options):
            assert options["retry"] is False
            assert options["connection"] is not None
            published.append((args, task_id))

    monkeypatch.setattr(worker, "make_sessions", lambda _config: sessions)
    monkeypatch.setattr(worker, "support_run", FakeTask())
    assert worker.support_run_dispatch.run() == 1
    assert worker.support_run_dispatch.run() == 0
    assert published == [([created["run_id"]], outbox_id)]
    with sessions() as session:
        assert session.get(SupportRunOutbox, outbox_id).published_at is not None
