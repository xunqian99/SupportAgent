"""B04-A2 / TC-S5-01/06: actual SDK deltas, usage and stream cleanup."""

import asyncio
from types import SimpleNamespace

import httpx
import pytest

from techresearch.config import Settings
from techresearch.providers import Bailian, ProviderError


def chunk(text="", *, usage=None, finish=None):
    return SimpleNamespace(content=text, usage_metadata=usage, response_metadata={"finish_reason": finish})


@pytest.fixture
def adapter(monkeypatch):
    state = {"pieces": [chunk("首段"), chunk("尾段", finish="stop")], "closed": False, "requests": []}

    class Model:
        def __init__(self, **kwargs):
            state["configuration"] = kwargs

        def bind(self, **kwargs):
            raise AssertionError("compose must not use JSON response_format")

        async def ainvoke(self, *args, **kwargs):
            raise AssertionError("compose must consume astream directly")

        async def astream(self, messages, **kwargs):
            state["requests"].append(messages)
            try:
                for item in state["pieces"]:
                    if isinstance(item, BaseException):
                        raise item
                    yield item
                    if state.get("gate") is not None:
                        await state["gate"].wait()
            finally:
                state["closed"] = True

    monkeypatch.setattr("techresearch.providers.ChatOpenAI", Model)
    state["provider"] = Bailian(Settings(_env_file=None, dashscope_api_key="test-stream-secret"))
    return state


async def collect(provider):
    return [piece async for piece in provider.stream_text("可信系统约束", "完整问题与证据")]


async def test_b04_first_delta_arrives_before_provider_completes(adapter):
    adapter["gate"] = asyncio.Event()
    iterator = adapter["provider"].stream_text("可信系统约束", "完整问题与证据")
    try:
        first = await anext(iterator, None)
        assert first == "首段"
        assert not adapter["closed"]
        adapter["gate"].set()
        assert [piece async for piece in iterator] == ["尾段"]
    finally:
        await iterator.aclose()
    assert adapter["closed"]


async def test_b04_plain_text_request_usage_and_audit_are_separate(adapter):
    usage = {"input_tokens": 20, "output_tokens": 5, "total_tokens": 25}
    adapter["pieces"] += [chunk(usage=usage)]
    assert await collect(adapter["provider"]) == ["首段", "尾段"]
    config = adapter["configuration"]
    assert config["max_retries"] == 0
    assert config["stream_usage"] is True
    assert config["extra_body"]["enable_thinking"] is False
    assert config["max_tokens"] > 0
    request = adapter["requests"][0]
    assert [message.content for message in request] == ["可信系统约束", "完整问题与证据"]
    record = adapter["provider"].calls[-1]
    assert record["kind"] == "chat_stream" and record["usage"] == usage
    assert 0 <= record["first_text_seconds"] <= record["seconds"]
    assert record["status"] == "completed"


async def test_b04_stream_without_usage_keeps_unknown(adapter):
    assert await collect(adapter["provider"])
    assert adapter["provider"].calls[-1]["usage"] is None


async def test_b04_owned_http_client_closes_and_consumer_close_is_audited(adapter):
    iterator = adapter["provider"].stream_text("system", "prompt")
    assert await anext(iterator, None) == "首段"
    client = adapter["configuration"]["http_async_client"]
    assert isinstance(client, httpx.AsyncClient) and not client.is_closed
    await iterator.aclose()
    assert client.is_closed and adapter["closed"]
    assert adapter["provider"].calls[-1]["status"] == "cancelled"


@pytest.mark.parametrize("pieces", [[], [chunk()], [chunk(usage={"total_tokens": 0})]])
async def test_b04_empty_stream_is_not_a_success(adapter, pieces):
    adapter["pieces"] = pieces
    with pytest.raises(ProviderError, match="空"):
        await collect(adapter["provider"])
    assert adapter["closed"] and adapter["provider"].calls[-1]["status"] == "failed"


@pytest.mark.parametrize("finish", ["length", "content_filter", None])
async def test_b04_truncated_or_unterminated_stream_is_not_completed(adapter, finish):
    adapter["pieces"] = [chunk("已返回片段", finish=finish)]
    with pytest.raises(ProviderError):
        await collect(adapter["provider"])
    assert adapter["closed"]
    assert len(adapter["requests"]) == 1
    assert adapter["provider"].calls[-1]["status"] == "failed"


async def test_b04_provider_error_is_safe_and_does_not_restart_stream(adapter):
    adapter["pieces"] = [chunk("已返回片段"), RuntimeError("prompt=private; key=test-stream-secret")]
    with pytest.raises(ProviderError) as error:
        await collect(adapter["provider"])
    assert "private" not in str(error.value) and "test-stream-secret" not in str(error.value)
    assert adapter["closed"] and len(adapter["requests"]) == 1
    assert adapter["provider"].calls[-1]["usage"] is None


async def test_b04_outer_cancel_closes_stream_without_retry(adapter):
    adapter["gate"] = asyncio.Event()
    first = asyncio.Event()

    async def consume():
        async for _ in adapter["provider"].stream_text("system", "prompt"):
            first.set()

    task = asyncio.create_task(consume())
    first_wait = asyncio.create_task(first.wait())
    try:
        await asyncio.wait({task, first_wait}, timeout=1, return_when=asyncio.FIRST_COMPLETED)
        assert first.is_set(), "stream finished without producing a first delta"
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert adapter["closed"] and len(adapter["requests"]) == 1
        assert adapter["provider"].calls[-1]["status"] == "cancelled"
    finally:
        first_wait.cancel()
        await asyncio.gather(first_wait, return_exceptions=True)
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


async def test_b04_missing_key_does_not_construct_sdk_model(adapter):
    provider = Bailian(Settings(_env_file=None, dashscope_api_key=""))
    with pytest.raises(ProviderError, match="DASHSCOPE_API_KEY"):
        await collect(provider)
    assert not adapter["requests"]


async def test_b04_actual_langchain_http_sse_parses_utf8_and_usage_before_end():
    """Real LangChain/OpenAI parser over controlled HTTP transport; no real model."""
    import json

    gate = asyncio.Event()
    state = {"closed": False, "requests": []}

    class Body(httpx.AsyncByteStream):
        async def __aiter__(self):
            row = {"id": "fixture", "object": "chat.completion.chunk", "created": 1,
                   "model": "qwen-plus", "choices": [{"index": 0, "delta": {"content": "首段🙂"}, "finish_reason": None}]}
            raw = ("data: " + json.dumps(row, ensure_ascii=False) + "\n\n").encode()
            position = raw.index("🙂".encode()) + 1
            yield raw[:position]
            yield raw[position:]
            await gate.wait()
            row["choices"] = [{"index": 0, "delta": {"content": "尾段"}, "finish_reason": "stop"}]
            yield ("data: " + json.dumps(row) + "\n\n").encode()
            row["choices"] = []
            row["usage"] = {"prompt_tokens": 20, "completion_tokens": 5, "total_tokens": 25}
            yield ("data: " + json.dumps(row) + "\n\ndata: [DONE]\n\n").encode()

        async def aclose(self):
            state["closed"] = True

    async def respond(request):
        state["requests"].append(json.loads(request.content))
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=Body())

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        provider = Bailian(Settings(_env_file=None, dashscope_api_key="fixture-key", model_base_url="https://fixture.invalid/v1"), client=client)
        iterator = provider.stream_text("system", "prompt")
        try:
            first = await anext(iterator, None)
            assert first == "首段🙂"
            assert not state["closed"]
            gate.set()
            assert [piece async for piece in iterator] == ["尾段"]
        finally:
            await iterator.aclose()
        assert not client.is_closed, "Injected HTTP client belongs to its caller"
    assert state["closed"] and len(state["requests"]) == 1
    request = state["requests"][0]
    assert request["stream"] and request["stream_options"]["include_usage"]
    assert "response_format" not in request
    assert request["enable_thinking"] is False
    assert provider.calls[-1]["usage"]["total_tokens"] == 25
