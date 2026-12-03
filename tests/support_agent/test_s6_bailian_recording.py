"""L6b transparent recording contracts with controlled base adapter methods.

Only the base Bailian methods are substituted. No HTTP client, model, database
or deployment credential is used; root runs these tests before implementation.
"""

from __future__ import annotations

import asyncio
import hashlib
import importlib
import json
from pathlib import Path

import pytest

from techresearch.config import Settings
from techresearch.providers import Bailian, structured_chat_messages, text_chat_messages
from techresearch.support.agent import AgentAction
from techresearch.support.context_budget import ContextBuilder, canonical_json

RUN_ID = "11111111-1111-4111-8111-111111111111"
FIXTURE_KEY = "fixture-provider-credential-never-recorded"
PRIVATE_RESPONSE = "fixture-private-model-response-not-in-input-audit"
PRIVATE_EXCEPTION = "fixture-private-exception-body-not-in-input-audit"
ROW_FIELDS = {"run_id", "round", "call_ordinal", "method", "request_sha256", "messages", "status"}


@pytest.fixture
def recorder_module(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "live"))
    return importlib.import_module("support_bailian_recording")


@pytest.fixture
def recorder(recorder_module):
    config = Settings(_env_file=None, dashscope_api_key=FIXTURE_KEY,
                      model_base_url="https://fixture.invalid/compatible-mode/v1",
                      langfuse_public_key="", langfuse_secret_key="")
    value = recorder_module.make_recording_bailian(config, run_id=RUN_ID, round_number=2)
    assert isinstance(value, Bailian)
    return value


def checked_request(provider, *, method, messages, status, ordinal=1):
    requests = provider.requests
    assert len(requests) >= ordinal, "Every actual base adapter invocation needs a request record"
    row = requests[ordinal - 1]
    assert set(row) == ROW_FIELDS
    assert row == {
        "run_id": RUN_ID, "round": 2, "call_ordinal": ordinal,
        "method": method, "messages": messages, "status": status,
        "request_sha256": hashlib.sha256(canonical_json(messages).encode()).hexdigest(),
    }
    encoded = json.dumps(requests, ensure_ascii=False)
    assert FIXTURE_KEY not in encoded
    assert PRIVATE_RESPONSE not in encoded
    assert PRIVATE_EXCEPTION not in encoded
    return row


async def test_generate_forwards_exact_inputs_schema_and_response_without_recording_response(
    recorder, monkeypatch,
):
    calls = []
    response = {"kind": "clarify", "reasoning_content": PRIVATE_RESPONSE}

    async def generate(provider, system, prompt, schema):
        calls.append((provider, system, prompt, schema))
        return response

    monkeypatch.setattr(Bailian, "generate", generate)
    result = await recorder.generate("公开system", "中文🚀原文prompt", AgentAction)
    assert result is response
    assert calls == [(recorder, "公开system", "中文🚀原文prompt", AgentAction)]
    assert calls[0][3] is AgentAction
    checked_request(recorder, method="generate", status="completed",
                    messages=structured_chat_messages("公开system", "中文🚀原文prompt", AgentAction))


async def test_generated_request_hash_matches_context_builder_exact_message_envelope(
    recorder, monkeypatch, support_sizing_counter,
):
    built = ContextBuilder(support_sizing_counter).build(
        system="只输出公开action", schema=AgentAction, question="它现在怎样？",
        messages=[], confirmed_context={"environment_id": "demo"}, context_revision=1,
        observations=[{"observation_id": "observed-1", "kind": "tool", "result": {"status": "ok"}}],
        allowed_tools=["get_worker_status"], step=2, limits={"max_steps": 12, "max_tool_calls": 20},
    )

    async def generate(provider, system, prompt, schema):
        return {"kind": "finish", "answer": "公开动作"}

    monkeypatch.setattr(Bailian, "generate", generate)
    await recorder.generate("只输出公开action", built.prompt, AgentAction)
    row = checked_request(recorder, method="generate", status="completed",
                          messages=structured_chat_messages("只输出公开action", built.prompt, AgentAction))
    assert row["request_sha256"] == built.metadata["request_sha256"]
    assert json.loads(row["messages"][1]["content"])["observations"][0]["observation_id"] == "observed-1"


async def test_generate_exception_identity_propagates_and_private_error_is_not_recorded(recorder, monkeypatch):
    error = RuntimeError(PRIVATE_EXCEPTION)

    async def generate(provider, system, prompt, schema):
        raise error

    monkeypatch.setattr(Bailian, "generate", generate)
    with pytest.raises(RuntimeError) as caught:
        await recorder.generate("system", "prompt", AgentAction)
    assert caught.value is error
    checked_request(recorder, method="generate", status="failed",
                    messages=structured_chat_messages("system", "prompt", AgentAction))


async def test_generate_external_cancellation_propagates_and_is_not_completed(recorder, monkeypatch):
    entered, closed = asyncio.Event(), []

    async def generate(provider, system, prompt, schema):
        entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            closed.append(True)

    monkeypatch.setattr(Bailian, "generate", generate)
    task = asyncio.create_task(recorder.generate("system", "prompt", AgentAction))
    await asyncio.wait_for(entered.wait(), timeout=1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert closed == [True]
    checked_request(recorder, method="generate", status="cancelled",
                    messages=structured_chat_messages("system", "prompt", AgentAction))


async def test_stream_forwards_every_piece_unchanged_and_closes_original_source(recorder, monkeypatch):
    chunks = ["中文", "", "🚀", "正文[D1]。"]
    calls, closed = [], []

    async def stream(provider, system, prompt):
        calls.append((provider, system, prompt))
        try:
            for chunk in chunks:
                yield chunk
        finally:
            closed.append(True)

    monkeypatch.setattr(Bailian, "stream_text", stream)
    assert [piece async for piece in recorder.stream_text("公开system", "原样prompt")] == chunks
    assert calls == [(recorder, "公开system", "原样prompt")] and closed == [True]
    checked_request(recorder, method="stream_text", status="completed",
                    messages=text_chat_messages("公开system", "原样prompt"))


async def test_stream_exception_preserves_received_pieces_and_exact_exception(recorder, monkeypatch):
    error = RuntimeError(PRIVATE_EXCEPTION)
    closed, pieces = [], []

    async def stream(provider, system, prompt):
        try:
            yield "已收到的片段"
            raise error
        finally:
            closed.append(True)

    monkeypatch.setattr(Bailian, "stream_text", stream)
    with pytest.raises(RuntimeError) as caught:
        async for piece in recorder.stream_text("system", "prompt"):
            pieces.append(piece)
    assert caught.value is error and pieces == ["已收到的片段"] and closed == [True]
    checked_request(recorder, method="stream_text", status="failed",
                    messages=text_chat_messages("system", "prompt"))


async def test_partial_stream_explicit_close_closes_original_and_records_cancelled(recorder, monkeypatch):
    closed = []

    async def stream(provider, system, prompt):
        try:
            yield "保留原片段"
            yield "不应消费"
        finally:
            closed.append(True)

    monkeypatch.setattr(Bailian, "stream_text", stream)
    iterator = recorder.stream_text("system", "prompt")
    assert await anext(iterator) == "保留原片段"
    await iterator.aclose()
    assert closed == [True]
    checked_request(recorder, method="stream_text", status="cancelled",
                    messages=text_chat_messages("system", "prompt"))


async def test_stream_external_cancel_closes_hanging_source_without_changing_exception(recorder, monkeypatch):
    waiting, closed, pieces = asyncio.Event(), [], []

    async def stream(provider, system, prompt):
        try:
            yield "首片"
            waiting.set()
            await asyncio.Event().wait()
        finally:
            closed.append(True)

    monkeypatch.setattr(Bailian, "stream_text", stream)

    async def consume():
        async for piece in recorder.stream_text("system", "prompt"):
            pieces.append(piece)

    task = asyncio.create_task(consume())
    await asyncio.wait_for(waiting.wait(), timeout=1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert pieces == ["首片"] and closed == [True]
    checked_request(recorder, method="stream_text", status="cancelled",
                    messages=text_chat_messages("system", "prompt"))


async def test_request_views_are_detached_and_ordinals_cover_both_adapter_methods(recorder, monkeypatch):
    async def generate(provider, system, prompt, schema):
        return {"kind": "finish", "answer": "公开动作"}

    async def stream(provider, system, prompt):
        yield "公开正文"

    monkeypatch.setattr(Bailian, "generate", generate)
    monkeypatch.setattr(Bailian, "stream_text", stream)
    await recorder.generate("system-1", "prompt-1", AgentAction)
    assert [piece async for piece in recorder.stream_text("system-2", "prompt-2")] == ["公开正文"]
    first = checked_request(recorder, method="generate", status="completed", ordinal=1,
                            messages=structured_chat_messages("system-1", "prompt-1", AgentAction))
    checked_request(recorder, method="stream_text", status="completed", ordinal=2,
                    messages=text_chat_messages("system-2", "prompt-2"))
    first["messages"][0]["content"] = "changed returned view"
    view = recorder.requests
    view.append({"invented": True})
    assert len(recorder.requests) == 2
    assert recorder.requests[0]["messages"][0]["content"].startswith("system-1")

