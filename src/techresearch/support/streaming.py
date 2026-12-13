"""Persist-first streaming for assistant responses."""

import asyncio
import codecs
from typing import Any

from .errors import StreamStateUnavailable
from .events import EventConflict, SupportEventStore
from .heartbeat import await_lease_call
from .runtime import SupportClaim

_MAX_DELTA = 64
_FLUSH_SECONDS = 0.05


class _DeltaBuffer:
    """The supplier stays on its owning task. Only pending text is shared with the timer."""

    def __init__(self, claim, message_id, append):
        self.claim, self.message_id, self.append = claim, message_id, append
        self.owner = asyncio.current_task()
        self.loop = asyncio.get_running_loop()
        self.lock = asyncio.Lock()
        self.ready = asyncio.Event()
        self.deadline = 0.0
        self.pending = ""
        self.committed = []

    async def _commit(self):
        if self.owner.cancelling():
            raise asyncio.CancelledError
        if not self.pending:
            return
        piece, self.pending = self.pending, ""
        self.ready.clear()
        await await_lease_call(self.claim, self.append, self.claim, self.message_id, piece)
        self.committed.append(piece)

    async def add(self, text):
        async with self.lock:
            offset = 0
            while offset < len(text):
                size = min(_MAX_DELTA - len(self.pending), len(text) - offset)
                if not self.pending:
                    self.deadline = self.loop.time() + _FLUSH_SECONDS
                    self.ready.set()
                self.pending += text[offset:offset + size]
                offset += size
                if not self.committed or len(self.pending) == _MAX_DELTA:
                    await self._commit()

    async def flush(self):
        async with self.lock:
            await self._commit()

    async def flush_on_deadline(self):
        while True:
            await self.ready.wait()
            await asyncio.sleep(max(0, self.deadline - self.loop.time()))
            async with self.lock:
                # A full batch might already have started a new window.
                if self.loop.time() >= self.deadline:
                    await self._commit()


class SupportStreamingRuntime:
    def __init__(self, sessions):
        self.events = SupportEventStore(sessions)

    def ensure_assistant_message(self, claim: SupportClaim) -> dict:
        return self.events.ensure_assistant_message(
            claim.owner_id,
            claim.run_id,
            expected_attempt=claim.attempt,
            lease_token=claim.lease_token,
        )

    def append_delta(self, claim: SupportClaim, message_id: str, text: str) -> dict:
        return self.events.append_message_delta(
            claim.owner_id,
            claim.run_id,
            message_id,
            text,
            expected_attempt=claim.attempt,
            lease_token=claim.lease_token,
        )

    @staticmethod
    def _chunk_text(chunk: Any, decoder) -> str:
        if isinstance(chunk, dict):
            if "delta" in chunk:
                return SupportStreamingRuntime._chunk_text(chunk["delta"], decoder)
            if "text" in chunk:
                return SupportStreamingRuntime._chunk_text(chunk["text"], decoder)
            raise ValueError("stream chunk 缺少 delta/text")
        if isinstance(chunk, bytes):
            return decoder.decode(chunk, final=False)
        if isinstance(chunk, str):
            # A provider normally uses one representation consistently. Flush
            # any preceding byte fragments before accepting a decoded string.
            return decoder.decode(b"", final=True) + chunk
        raise TypeError("不支持的 stream chunk 类型")

    async def consume(self, claim: SupportClaim, message_id: str, source, *, finalize: bool = True) -> dict:
        decoder = codecs.getincrementaldecoder("utf-8")("strict")
        buffer = _DeltaBuffer(claim, message_id, self.append_delta)
        status, error = "completed", None
        iterator = source.__aiter__()
        owner = asyncio.current_task()
        monitors = []
        state_failure = None

        async def verify():
            try:
                await await_lease_call(claim, self.events.verify_active_attempt, claim.owner_id,
                                       claim.run_id, claim.attempt, claim.lease_token, timeout_ms=2000)
            except EventConflict:
                raise
            except Exception:
                raise StreamStateUnavailable("无法核验运行状态，已停止回答流") from None

        async def watch():
            while True:
                await asyncio.sleep(0.2)
                await verify()

        async def supervise(work):
            nonlocal state_failure
            try:
                await work()
            except Exception as exc:
                # A failed write must also interrupt a stalled supplier.
                if not owner.done() and not owner.cancelling():
                    state_failure = exc
                    owner.cancel()

        try:
            await verify()
            for name, work in (("watch", watch), ("flush", buffer.flush_on_deadline)):
                monitors.append(asyncio.create_task(
                    supervise(work), name=f"support-stream-{name}:{claim.run_id}:{claim.attempt}",
                ))
            eof = object()
            while True:
                # Only supplier/decoder failures can produce a partial response.
                try:
                    chunk = await anext(iterator, eof)
                    text = decoder.decode(b"", final=True) if chunk is eof else self._chunk_text(chunk, decoder)
                except (EventConflict, StreamStateUnavailable):
                    raise
                except Exception as exc:
                    status, error = "partial", type(exc).__name__
                    break
                if text:
                    await buffer.add(text)
                if chunk is eof:
                    break
            await buffer.flush()
            content = "".join(buffer.committed)
            if not content and not error:
                status, error = "partial", "EmptyStream"
        except asyncio.CancelledError:
            if state_failure is not None and owner.cancelling() == 1:
                owner.uncancel()
                raise state_failure from None
            raise
        finally:
            for monitor in monitors:
                monitor.cancel()
            await asyncio.gather(*monitors, return_exceptions=True)
            close = getattr(iterator, "aclose", None)
            if close is not None:
                await close()

        payload = {"answer": content}
        if error:
            payload.update(gaps=["模型流中断或没有正文"], error=error)
        if not finalize:
            return {"status":status, "content":content, "gaps":payload.get("gaps", [])}
        # One transaction publishes both terminal events. Failure propagates;
        # the last committed draft remains recoverable without a false final.
        await await_lease_call(
            claim, self.events.finish_run,
            claim.owner_id, claim.run_id, status, content, payload,
            expected_attempt=claim.attempt, lease_token=claim.lease_token, message_id=message_id,
        )
        return {"status": status, "content": content}
