"""Transparent stream-close behavior with explicit controlled base sources.

The actual base adapter methods are replaced only at their stream boundary.
No HTTP, model or external resource is invoked; root runs red/green checks.
"""

from __future__ import annotations

import asyncio

import pytest

from techresearch.providers import Bailian, text_chat_messages

from .test_s6_bailian_recording import checked_request
from .test_s6_bailian_recording import recorder as recorder
from .test_s6_bailian_recording import recorder_module as recorder_module


async def test_explicit_partial_close_propagates_base_cleanup_error_instead_of_hiding_it(
    recorder, monkeypatch,
):
    error = RuntimeError("fixture-only base close failure")
    closed = []

    async def stream(provider, system, prompt):
        try:
            yield "保留首片"
            yield "未读取片段"
        finally:
            closed.append(True)
            raise error

    monkeypatch.setattr(Bailian, "stream_text", stream)
    iterator = recorder.stream_text("public-system", "public-prompt")
    assert await anext(iterator) == "保留首片"
    with pytest.raises(RuntimeError) as caught:
        await iterator.aclose()
    assert caught.value is error and closed == [True]
    checked_request(recorder, method="stream_text", status="failed",
                    messages=text_chat_messages("public-system", "public-prompt"))


class ControlledIterator:
    def __init__(self, *, failure=None, close_failure=None, wait=False):
        self.failure, self.close_failure, self.wait = failure, close_failure, wait
        self.position, self.close_count = 0, 0
        self.entered = asyncio.Event()

    def __aiter__(self):
        return self

    async def __anext__(self):
        self.position += 1
        if self.position == 1:
            return "首片"
        self.entered.set()
        if self.wait:
            await asyncio.Event().wait()
        if self.failure is not None:
            raise self.failure
        raise StopAsyncIteration

    async def aclose(self):
        self.close_count += 1
        if self.close_failure is not None:
            raise self.close_failure


async def test_source_error_identity_survives_secondary_close_error(recorder, monkeypatch):
    primary = RuntimeError("fixture source primary failure")
    secondary = OSError("fixture cleanup secondary failure")
    source = ControlledIterator(failure=primary, close_failure=secondary)
    monkeypatch.setattr(Bailian, "stream_text", lambda *args: source)
    pieces = []
    with pytest.raises(RuntimeError) as caught:
        async for piece in recorder.stream_text("public-system", "public-prompt"):
            pieces.append(piece)
    assert caught.value is primary and pieces == ["首片"] and source.close_count == 1
    checked_request(recorder, method="stream_text", status="failed",
                    messages=text_chat_messages("public-system", "public-prompt"))


async def test_external_cancellation_survives_secondary_close_error(recorder, monkeypatch):
    source = ControlledIterator(wait=True, close_failure=RuntimeError("fixture cleanup secondary failure"))
    monkeypatch.setattr(Bailian, "stream_text", lambda *args: source)
    pieces = []

    async def consume():
        async for piece in recorder.stream_text("public-system", "public-prompt"):
            pieces.append(piece)

    task = asyncio.create_task(consume())
    await asyncio.wait_for(source.entered.wait(), timeout=1)
    task.cancel("explicit caller cancellation")
    with pytest.raises(asyncio.CancelledError) as caught:
        await task
    assert caught.value.args == ("explicit caller cancellation",)
    assert pieces == ["首片"] and source.close_count == 1
    checked_request(recorder, method="stream_text", status="cancelled",
                    messages=text_chat_messages("public-system", "public-prompt"))


async def test_normal_exhaustion_close_error_is_an_actual_failure_not_completed(recorder, monkeypatch):
    error = OSError("fixture normal-close failure")
    source = ControlledIterator(close_failure=error)
    monkeypatch.setattr(Bailian, "stream_text", lambda *args: source)
    pieces = []
    with pytest.raises(OSError) as caught:
        async for piece in recorder.stream_text("public-system", "public-prompt"):
            pieces.append(piece)
    assert caught.value is error and pieces == ["首片"] and source.close_count == 1
    checked_request(recorder, method="stream_text", status="failed",
                    messages=text_chat_messages("public-system", "public-prompt"))
