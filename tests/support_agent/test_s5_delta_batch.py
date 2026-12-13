"""TC-DELTA. Streaming commit boundaries, cancellation and supplier task ownership."""

import asyncio
import threading

import pytest

from techresearch.support.events import EventConflict, SupportEventStore
from techresearch.support.runtime import SupportClaim, SupportRunRuntime
from techresearch.support.streaming import SupportStreamingRuntime


async def test_burst_preserves_first_delta_and_coalesces_128_characters(session_factory, users):
    owner, _ = users
    store = SupportEventStore(session_factory)
    run_id = store.append_user_message(owner, "批量写入", "检查队列", "burst")["run_id"]
    claim = SupportRunRuntime(session_factory).claim(owner, run_id)
    runtime = SupportStreamingRuntime(session_factory)
    message_id = runtime.ensure_assistant_message(claim)["id"]
    tail = "字🙂" * 63 + "尾"
    first = []

    async def source():
        yield "首"
        first.append(store.events_after(owner, run_id)[-1]["payload"].get("text"))
        for char in tail:
            yield char

    result = await runtime.consume(claim, message_id, source())
    events = store.events_after(owner, run_id)
    pieces = [row["payload"]["text"] for row in events if row["type"] == "message.delta"]
    assert first == ["首"]
    assert [len(item) for item in pieces] == [1, 64, 63]
    assert "".join(pieces) == result["content"] == "首" + tail
    assert [row["type"] for row in events[-2:]] == ["message.finalized", "run.completed"]


class RecordingStore:
    def __init__(self):
        self.writes = []
        self.threads = []
        self.finished = []
        self.fail_at = None

    def verify_active_attempt(self, *args, **kwargs):
        pass

    def append_message_delta(self, owner, run_id, message_id, text, **kwargs):
        self.threads.append(threading.get_ident())
        if len(self.threads) == self.fail_at:
            raise OSError("delta commit failed")
        self.writes.append(text)

    def finish_run(self, owner, run_id, status, content, payload, **kwargs):
        self.finished.append((status, content))


@pytest.fixture
def stream():
    runtime = SupportStreamingRuntime(None)
    runtime.events = RecordingStore()
    return runtime, SupportClaim("owner", "run", 1, "token")


@pytest.mark.parametrize("mode", ["complete", "supplier_error", "invalid_utf8"])
async def test_flushes_complete_utf8_before_end_or_supplier_failure(stream, mode):
    runtime, claim = stream
    tasks = []

    async def source():
        try:
            for value in "首🙂尾".encode():
                tasks.append(asyncio.current_task())
                yield {"delta": bytes([value])}
            if mode == "supplier_error":
                raise RuntimeError("supplier unavailable")
            if mode == "invalid_utf8":
                yield b"\xe4"
        finally:
            tasks.append(asyncio.current_task())

    result = await runtime.consume(claim, "message", source())
    assert set(tasks) == {asyncio.current_task()}
    assert runtime.events.writes == ["首", "🙂尾"]
    assert threading.get_ident() not in runtime.events.threads
    status = "completed" if mode == "complete" else "partial"
    assert result == {"status": status, "content": "首🙂尾"}
    assert runtime.events.finished == [(status, "首🙂尾")]


async def test_short_tail_commits_while_next_supplier_chunk_is_stalled(stream):
    runtime, claim = stream
    paused, release = asyncio.Event(), asyncio.Event()

    async def source():
        yield "首"
        yield "短"
        yield "尾"
        paused.set()
        await release.wait()
        yield "后续"

    task = asyncio.create_task(runtime.consume(claim, "message", source()))
    try:
        await asyncio.wait_for(paused.wait(), 2)
        assert runtime.events.writes == ["首"]
        async with asyncio.timeout(1):
            while len(runtime.events.writes) == 1:
                await asyncio.sleep(0.005)
        assert runtime.events.writes == ["首", "短尾"]
        assert not task.done()
        release.set()
        result = await task
        assert result["content"] == "首短尾后续"
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.parametrize("mode", ["cancel", "lease_lost"])
async def test_never_flushes_pending_text_after_cancel_or_lost_lease(stream, mode):
    runtime, claim = stream
    closed = []

    async def source():
        try:
            yield "首"
            yield "未提交"
            if mode == "lease_lost":
                raise EventConflict("lease expired")
            asyncio.current_task().cancel()
            await asyncio.sleep(0)
        finally:
            closed.append(asyncio.current_task())

    task = asyncio.create_task(runtime.consume(claim, "message", source()))
    with pytest.raises(asyncio.CancelledError if mode == "cancel" else EventConflict):
        await task
    assert closed == [task]
    assert runtime.events.writes == ["首"]
    assert not runtime.events.finished


@pytest.mark.parametrize("mode", ["timer", "eof", "supplier_error", "full"])
async def test_batch_storage_failure_never_becomes_a_partial_answer(stream, mode):
    runtime, claim = stream
    runtime.events.fail_at = 2
    closed = []

    async def source():
        try:
            yield "首"
            yield "余"
            yield "文" * (63 if mode == "full" else 1)
            if mode == "timer":
                await asyncio.Event().wait()
            if mode == "supplier_error":
                raise RuntimeError("supplier unavailable")
        finally:
            closed.append(asyncio.current_task())

    task = asyncio.create_task(runtime.consume(claim, "message", source()))
    with pytest.raises(OSError, match="delta commit failed"):
        await asyncio.wait_for(task, 2)
    assert closed == [task]
    assert runtime.events.writes == ["首"]
    assert not runtime.events.finished
    assert len(runtime.events.threads) == 2
