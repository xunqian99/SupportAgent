"""S5 streaming contracts: commit deltas before replay and preserve partials."""

import asyncio

import pytest

from techresearch.support.events import EventConflict, SupportEventStore
from techresearch.support.runtime import SupportRunRuntime
from techresearch.support.streaming import SupportStreamingRuntime


class ByteStream:
    def __init__(self, pieces, error=None):
        self.pieces = pieces
        self.error = error

    def __aiter__(self):
        self.index = 0
        return self

    async def __anext__(self):
        if self.index < len(self.pieces):
            value = self.pieces[self.index]
            self.index += 1
            return value
        if self.error is not None:
            error, self.error = self.error, None
            raise error
        raise StopAsyncIteration


def prepared_claim(session_factory, users, client_id):
    owner, _ = users
    events = SupportEventStore(session_factory)
    created = events.append_user_message(owner, "流式", "检查队列", client_id)
    claim = SupportRunRuntime(session_factory).claim(owner, created["run_id"])
    return owner, created, claim


@pytest.mark.asyncio
async def test_utf8_split_deltas_are_committed_before_replay(session_factory, users):
    owner, created, claim = prepared_claim(session_factory, users, "stream-complete")
    runtime = SupportStreamingRuntime(session_factory)
    assistant = runtime.ensure_assistant_message(claim)

    result = await runtime.consume(
        claim,
        assistant["id"],
        ByteStream([b"worker ", "队".encode()[:1], "队".encode()[1:], "正常"]),
    )

    assert result["status"] == "completed"
    assert result["content"] == "worker 队正常"
    events = SupportEventStore(session_factory).events_after(owner, created["run_id"])
    assert [event["type"] for event in events][-2:] == ["message.finalized", "run.completed"]
    assert "worker 队正常" in "".join(
        event["payload"].get("text", "") for event in events if event["type"] == "message.delta"
    )


@pytest.mark.asyncio
async def test_stream_error_preserves_partial_content_and_marks_partial(session_factory, users):
    owner, created, claim = prepared_claim(session_factory, users, "stream-partial")
    runtime = SupportStreamingRuntime(session_factory)
    assistant = runtime.ensure_assistant_message(claim)

    result = await runtime.consume(
        claim,
        assistant["id"],
        ByteStream(["已保存"], RuntimeError("provider disconnected")),
    )

    assert result["status"] == "partial"
    assert result["content"] == "已保存"
    snapshot = SupportEventStore(session_factory).snapshot(owner, created["conversation_id"])
    assistant_row = next(row for row in snapshot["messages"] if row["id"] == assistant["id"])
    assert assistant_row["content"] == "已保存"
    assert assistant_row["status"] == "partial"
    assert snapshot["runs"][0]["status"] == "partial"


def test_late_stream_write_is_rejected_after_cancel(session_factory, users):
    owner, created, claim = prepared_claim(session_factory, users, "stream-cancel")
    runtime = SupportStreamingRuntime(session_factory)
    assistant = runtime.ensure_assistant_message(claim)
    SupportEventStore(session_factory).cancel(owner, created["run_id"])

    with pytest.raises(EventConflict, match="已结束"):
        runtime.append_delta(claim, assistant["id"], "迟到")


@pytest.mark.asyncio
async def test_b04_database_failure_never_finalizes_uncommitted_text(session_factory, users, monkeypatch):
    """TC-S5-02: failure of the second commit cannot be repaired by publishing it as partial."""
    owner, created, claim = prepared_claim(session_factory, users, "b04-uncommitted")
    runtime = SupportStreamingRuntime(session_factory)
    assistant = runtime.ensure_assistant_message(claim)
    original = runtime.append_delta

    def save(claim, message_id, text):
        if text == "不可发布":
            raise OSError("test database unavailable")
        return original(claim, message_id, text)

    monkeypatch.setattr(runtime, "append_delta", save)
    with pytest.raises(OSError, match="database unavailable"):
        await runtime.consume(claim, assistant["id"], ByteStream(["已保存", "不可发布"]))
    snapshot = SupportEventStore(session_factory).snapshot(owner, created["conversation_id"])
    message = next(row for row in snapshot["messages"] if row["id"] == assistant["id"])
    assert message["content"] == "已保存"
    assert message["status"] == "streaming"
    events = SupportEventStore(session_factory).events_after(owner, claim.run_id)
    assert all(row["type"] not in {"message.finalized", "message.partial", "run.completed"} for row in events)
    assert "不可发布" not in str(events)


@pytest.mark.asyncio
async def test_b04_final_message_and_run_commit_roll_back_together(session_factory, users):
    """TC-S5-02: a terminal event failure must not leave a finalized message."""
    from sqlalchemy import event
    from sqlalchemy.orm import Session

    from techresearch.storage import SupportRunEvent

    owner, created, claim = prepared_claim(session_factory, users, "b04-final-atomic")
    runtime = SupportStreamingRuntime(session_factory)
    assistant = runtime.ensure_assistant_message(claim)

    def fail_terminal(session, *_):
        if any(isinstance(row, SupportRunEvent) and row.run_id == claim.run_id and row.type == "run.completed" for row in session.new):
            raise OSError("test terminal transaction rollback")

    event.listen(Session, "before_flush", fail_terminal)
    try:
        with pytest.raises(OSError, match="terminal transaction"):
            await runtime.consume(claim, assistant["id"], ByteStream(["已保存正文"]))
    finally:
        event.remove(Session, "before_flush", fail_terminal)
    snapshot = SupportEventStore(session_factory).snapshot(owner, created["conversation_id"])
    message = next(row for row in snapshot["messages"] if row["id"] == assistant["id"])
    assert message["content"] == "已保存正文" and message["status"] == "streaming"
    assert snapshot["runs"][0]["status"] == "running"
    assert all(row["type"] not in {"message.finalized", "message.partial"} for row in SupportEventStore(session_factory).events_after(owner, claim.run_id))


@pytest.mark.asyncio
async def test_b04_stream_is_closed_in_owning_task_when_consumer_finishes(session_factory, users):
    import asyncio

    _, _, claim = prepared_claim(session_factory, users, "b04-stream-closed")
    runtime = SupportStreamingRuntime(session_factory)
    assistant = runtime.ensure_assistant_message(claim)

    class Source(ByteStream):
        closed_in_task = None

        async def aclose(self):
            self.closed_in_task = asyncio.current_task()

    source = Source(["真实增量的测试夹具"])
    await runtime.consume(claim, assistant["id"], source)
    assert source.closed_in_task is asyncio.current_task()


@pytest.mark.asyncio
async def test_b04_long_supplier_delta_is_committed_as_bounded_unicode_batches(session_factory, users):
    owner, _, claim = prepared_claim(session_factory, users, "b04-batch-size")
    runtime = SupportStreamingRuntime(session_factory)
    assistant = runtime.ensure_assistant_message(claim)
    text = "中文🙂" * 80
    result = await runtime.consume(claim, assistant["id"], ByteStream([text]))
    batches = [row["payload"]["text"] for row in SupportEventStore(session_factory).events_after(owner, claim.run_id) if row["type"] == "message.delta"]
    assert all(0 < len(piece) <= 64 for piece in batches)
    assert "".join(batches) == result["content"] == text


@pytest.mark.asyncio
async def test_b04_empty_stream_is_partial_and_not_an_empty_success(session_factory, users):
    owner, _, claim = prepared_claim(session_factory, users, "b04-empty-stream")
    runtime = SupportStreamingRuntime(session_factory)
    assistant = runtime.ensure_assistant_message(claim)
    result = await runtime.consume(claim, assistant["id"], ByteStream([]))
    assert result["status"] == "partial"
    assert SupportEventStore(session_factory).events_after(owner, claim.run_id)[-1]["type"] == "run.partial"


@pytest.mark.asyncio
@pytest.mark.parametrize("invalid", ["missing", "user", "foreign"])
async def test_b04_terminal_commit_rejects_wrong_message_even_without_delta(session_factory, users, invalid):
    """TC-S5-02/07: empty/error paths must still validate the assistant object."""
    owner, created, claim = prepared_claim(session_factory, users, f"b04-wrong-message-{invalid}")
    runtime = SupportStreamingRuntime(session_factory)
    runtime.ensure_assistant_message(claim)
    message_id = "not-a-message"
    if invalid == "user":
        snapshot = SupportEventStore(session_factory).snapshot(owner, created["conversation_id"])
        message_id = next(row["id"] for row in snapshot["messages"] if row["role"] == "user")
    elif invalid == "foreign":
        other = users[1]
        foreign = SupportEventStore(session_factory).append_user_message(other, "他人会话", "测试", f"b04-foreign-{invalid}")
        other_claim = SupportRunRuntime(session_factory).claim(other, foreign["run_id"])
        message_id = runtime.ensure_assistant_message(other_claim)["id"]
    with pytest.raises(EventConflict, match="助手消息"):
        await runtime.consume(claim, message_id, ByteStream([]))
    assert SupportEventStore(session_factory).snapshot(owner, created["conversation_id"])["runs"][0]["status"] == "running"


@pytest.mark.parametrize("mode", ["external_cancel", "state_unavailable"])
async def test_b04_idle_stream_cleans_monitor_and_preserves_external_cancellation(session_factory, users, monkeypatch, mode):
    owner, _, claim = prepared_claim(session_factory, users, f"b04-idle-{mode}")
    runtime = SupportStreamingRuntime(session_factory)
    draft = runtime.ensure_assistant_message(claim)
    paused, never = asyncio.Event(), asyncio.Event()
    closed = []
    before = set(asyncio.all_tasks())

    async def source():
        try:
            yield "已提交正文"
            paused.set()
            await never.wait()
        finally:
            closed.append(asyncio.current_task())

    task = asyncio.create_task(runtime.consume(claim, draft["id"], source(), finalize=False))
    try:
        await asyncio.wait_for(paused.wait(), timeout=2)
        if mode == "external_cancel":
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        else:
            def fail(*args, **kwargs):
                raise OSError("private database endpoint must never be published")
            monkeypatch.setattr(runtime.events, "verify_active_attempt", fail, raising=False)
            await asyncio.wait({task}, timeout=1)
            assert task.done(), "state probe failure must stop an idle stream"
            with pytest.raises(RuntimeError, match="运行状态") as failure:
                await task
            assert "private" not in str(failure.value)
        assert closed == [task]
        assert not [item for item in asyncio.all_tasks()-before if not item.done()]
        rows = SupportEventStore(session_factory).events_after(owner, claim.run_id)
        assert rows[-1]["type"] == "message.delta" and rows[-1]["payload"]["text"] == "已提交正文"
    finally:
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)
