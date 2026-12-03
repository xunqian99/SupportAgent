"""Budgeted experiments use the locked Bailian and LangChain HTTP adapters.

HTTP responses and source positions below are controlled fixtures. The real
SDK parses them, but no network, model, database or human evaluation is used.
Only root executes these tests.
"""

from __future__ import annotations

import asyncio
import json
import time

import httpx
import pytest

from techresearch.config import Settings
from techresearch.providers import Bailian
from techresearch.support.answer import COMPOSE_SYSTEM
from techresearch.support.experiment_answer import SupportVerifiedAnswerService
from techresearch.support.experiment_budget import BudgetedExperimentProvider, ExperimentCaseBudget

from .test_s6_answer_adapter import _batch

BASE = "https://fixture.invalid/compatible-mode/v1"
RERANK = "https://fixture.invalid/api/v1/rerank"
FIXTURE_KEY = "explicit-controlled-http-provider-key"
ANSWER = "队列核对见[D1]。"


def settings():
    return Settings(
        _env_file=None, dashscope_api_key=FIXTURE_KEY,
        model_base_url=BASE, rerank_url=RERANK, chat_model="qwen-plus",
        embedding_model="text-embedding-v4", embedding_dimensions=1024,
        rerank_model="qwen3-rerank", langfuse_public_key="", langfuse_secret_key="",
    )


def event(row):
    return ("data: " + json.dumps(row, ensure_ascii=False) + "\n\n").encode("utf-8")


def chat_chunk(*, content="", finish=None, usage=None):
    row = {"id": "fixture-budgeted-chat", "object": "chat.completion.chunk", "created": 1,
           "model": "qwen-plus", "choices": [{"index": 0, "delta": {"content": content},
                                                "finish_reason": finish}]}
    if usage is not None:
        row["choices"] = []
        row["usage"] = usage
    return row


class ChatBody(httpx.AsyncByteStream):
    def __init__(self, *, hang=False):
        self.hang = hang
        self.closed = False
        self.first_sent = asyncio.Event()

    async def __aiter__(self):
        self.first_sent.set()
        yield event(chat_chunk(content=ANSWER))
        if self.hang:
            await asyncio.Event().wait()
        yield event(chat_chunk(finish="stop"))
        yield event(chat_chunk(usage={"prompt_tokens": 7, "completion_tokens": 4,
                                      "total_tokens": 11}))
        yield b"data: [DONE]\n\n"

    async def aclose(self):
        self.closed = True


class Counter:
    tokenizer_id = "controlled-http-character-fixture"
    counting_method = "fixture-only-characters"

    def count(self, value):
        return len(value)


def embedding_response():
    return {"data": [{"index": 0, "embedding": [0.25] * 1024}],
            "usage": {"prompt_tokens": 3, "total_tokens": 3}}


@pytest.mark.asyncio
async def test_actual_bailian_http_embedding_rerank_and_sdk_plain_text_answer_share_one_case_budget():
    requests = []
    body = ChatBody()

    async def respond(request):
        payload = json.loads(request.content)
        requests.append((str(request.url), payload))
        if str(request.url) == BASE + "/embeddings":
            assert payload == {"model": "text-embedding-v4", "input": ["fixture question"],
                               "dimensions": 1024, "encoding_format": "float"}
            return httpx.Response(200, json=embedding_response())
        if str(request.url) == RERANK:
            assert payload == {"model": "qwen3-rerank",
                               "input": {"query": "fixture question", "documents": ["fixture document"]},
                               "parameters": {"return_documents": False, "top_n": 1}}
            return httpx.Response(200, json={
                "output": {"results": [{"index": 0, "relevance_score": 0.9}]},
                "usage": {"input_tokens": 5, "total_tokens": 5},
            })
        assert str(request.url) == BASE + "/chat/completions"
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=body)

    batch = _batch()
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        raw = Bailian(settings(), client=client)
        budget = ExperimentCaseBudget(max_logical_provider_calls=3, timeout_seconds=2)
        provider = BudgetedExperimentProvider(raw, budget)
        assert await provider.embed(["fixture question"]) == [[0.25] * 1024]
        assert await provider.rerank("fixture question", ["fixture document"]) == [(0, 0.9)]
        answer = await SupportVerifiedAnswerService(counter=Counter()).answer_verified(
            "怎样核对 worker？", batch["hits"], batch["snapshot"], batch["index_snapshot"],
            provider, scheme="hybrid_rerank", budget=budget,
        )
        assert answer["status"] == "completed" and answer["answer"] == ANSWER
        assert answer["citations"][0]["artifact_id"] == "artifact-a"
        assert not client.is_closed, "The injected client remains owned by this test"

    assert len(requests) == 3 and body.closed
    chat = requests[-1][1]
    assert chat["model"] == "qwen-plus" and chat["enable_thinking"] is False
    assert chat["stream"] is True and chat["stream_options"]["include_usage"] is True
    assert "response_format" not in chat and "ReportDraft" not in json.dumps(chat)
    assert chat["messages"][0] == {"role": "system", "content": COMPOSE_SYSTEM}
    sent = json.loads(chat["messages"][-1]["content"])
    assert len(sent["evidence_catalog"]) == 1
    assert sent["evidence_catalog"][0]["text"] == batch["hits"][0]["citation"]["quote"]
    assert sent["evidence_catalog"][0]["citation"]["chunk_id"] == "chunk-a"
    summary = provider.summary()
    assert summary["logical_provider_calls"] == 3 and summary["usage_known"] is True
    assert summary["usage"] == {"input_tokens": 15, "output_tokens": 4, "total_tokens": 19}
    assert [call["kind"] for call in summary["calls"]] == ["embedding", "rerank", "chat_stream"]
    assert all(len(call["attempts"]) == 1 for call in summary["calls"])
    assert FIXTURE_KEY not in repr(summary)


@pytest.mark.asyncio
async def test_actual_bailian_429_retry_is_two_http_attempts_but_one_logical_call():
    requests = []

    async def respond(request):
        assert str(request.url) == BASE + "/embeddings"
        requests.append(json.loads(request.content))
        if len(requests) == 1:
            return httpx.Response(429, json={"error": "fixture rate limit"})
        return httpx.Response(200, json=embedding_response())

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        raw = Bailian(settings(), client=client)
        provider = BudgetedExperimentProvider(
            raw, ExperimentCaseBudget(max_logical_provider_calls=1, timeout_seconds=2),
        )
        assert await provider.embed(["fixture question"]) == [[0.25] * 1024]
        assert not client.is_closed

    assert len(requests) == 2 and requests[0] == requests[1]
    assert len(raw.calls) == 2
    summary = provider.summary()
    assert summary["logical_provider_calls"] == 1 and len(summary["calls"]) == 1
    call = summary["calls"][0]
    assert call["status"] == "completed" and len(call["attempts"]) == 2
    assert [attempt["status"] for attempt in call["attempts"]] == ["failed", "completed"]
    assert summary["usage_known"] is False and summary["usage"] is None
    assert FIXTURE_KEY not in repr(summary)


@pytest.mark.asyncio
async def test_actual_sdk_hanging_sse_is_cancelled_and_response_closed_by_remaining_case_deadline():
    requests = []
    body = ChatBody(hang=True)

    async def respond(request):
        assert str(request.url) == BASE + "/chat/completions"
        requests.append(json.loads(request.content))
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=body)

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        raw = Bailian(settings(), client=client)
        provider = BudgetedExperimentProvider(
            # The SDK must reach the hanging body before this deadline. A
            # 30ms fixture also measured cold SDK setup and could expire before
            # any HTTP request, which tests a different boundary.
            raw, ExperimentCaseBudget(max_logical_provider_calls=1, timeout_seconds=0.5),
        )
        stream = provider.stream_text(COMPOSE_SYSTEM, "fixture frozen evidence[D1]")
        started = time.monotonic()
        pieces = []
        try:
            with pytest.raises(TimeoutError):
                async with asyncio.timeout(2):
                    async for piece in stream:
                        pieces.append(piece)
        finally:
            await stream.aclose()
        assert time.monotonic() - started < 1.5
        assert not client.is_closed

    assert pieces == [ANSWER] and len(requests) == 1
    assert body.first_sent.is_set() and body.closed
    assert raw.calls[-1]["kind"] == "chat_stream" and raw.calls[-1]["status"] == "cancelled"
    summary = provider.summary()
    assert summary["logical_provider_calls"] == 1
    assert summary["calls"][-1]["status"] == "timed_out"
    assert summary["usage"] is None and summary["usage_known"] is False
