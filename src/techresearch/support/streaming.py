"""Persist-first streaming for assistant responses."""

import asyncio
import codecs
from typing import Any

from .errors import StreamStateUnavailable
from .events import EventConflict, SupportEventStore
from .runtime import SupportClaim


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
            prefix = decoder.decode(b"", final=True)
            decoder = codecs.getincrementaldecoder("utf-8")("strict")
            return prefix + chunk
        raise TypeError("不支持的 stream chunk 类型")

    async def consume(self, claim: SupportClaim, message_id: str, source, *, finalize: bool = True) -> dict:
        decoder = codecs.getincrementaldecoder("utf-8")("strict")
        content = ""
        status, error = "completed", None
        saving = False
        iterator = source.__aiter__()
        owner = asyncio.current_task()
        monitor = None
        state_failure = None

        async def verify():
            try:
                await asyncio.to_thread(self.events.verify_active_attempt, claim.owner_id, claim.run_id, claim.attempt, claim.lease_token)
            except EventConflict:
                raise
            except Exception:
                raise StreamStateUnavailable("无法核验运行状态，已停止回答流") from None

        async def watch():
            nonlocal state_failure
            while True:
                await asyncio.sleep(0.2)
                try:
                    await verify()
                except Exception as exc:
                    # Do not replace cancellation already requested by our
                    # caller. Only our own cancellation becomes a state error.
                    if not owner.done() and not owner.cancelling():
                        state_failure = exc
                        owner.cancel()
                    return

        def commit(text):
            nonlocal content, saving
            for offset in range(0, len(text), 64):
                piece = text[offset:offset + 64]
                saving = True
                self.append_delta(claim, message_id, piece)
                saving = False
                # Never add a failed/uncommitted piece to later final content.
                content += piece

        try:
            await verify()
            monitor = asyncio.create_task(watch(), name=f"support-stream-watch:{claim.run_id}:{claim.attempt}")
            async for chunk in iterator:
                text = self._chunk_text(chunk, decoder)
                if text:
                    commit(text)
            tail = decoder.decode(b"", final=True)
            if tail:
                commit(tail)
            if not content:
                status, error = "partial", "EmptyStream"
        except asyncio.CancelledError:
            if state_failure is not None and owner.cancelling() == 1:
                owner.uncancel()
                raise state_failure from None
            raise
        except (EventConflict, StreamStateUnavailable):
            raise
        except Exception as exc:
            if saving:
                raise  # Persistence failure is not a supplier failure or a partial commit.
            status, error = "partial", type(exc).__name__
        finally:
            if monitor is not None:
                monitor.cancel()
                await asyncio.gather(monitor, return_exceptions=True)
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
        self.events.finish_run(
            claim.owner_id, claim.run_id, status, content, payload,
            expected_attempt=claim.attempt, lease_token=claim.lease_token, message_id=message_id,
        )
        return {"status": status, "content": content}
