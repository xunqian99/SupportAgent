"""Transport-only probe changes cannot broaden scope or save reasoning text."""

import importlib
import json
from pathlib import Path

import httpx
import pytest


@pytest.fixture
def probe(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "scripts"))
    return importlib.import_module("probe_support_compose_thinking")


async def test_probe_sends_only_the_exact_public_messages_and_discards_reasoning(probe):
    from techresearch.config import Settings
    from techresearch.providers import Bailian, text_chat_messages

    messages = text_chat_messages("Explicit test system", "Explicit test prompt")
    requests = []

    def respond(request):
        data = json.loads(request.content)
        requests.append(data)
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, text='data: {"id":"fixture","object":"chat.completion.chunk","choices":[{"index":0,"delta":{"role":"assistant","reasoning_content":"PRIVATE_FIXTURE_REASONING"},"finish_reason":null}]}\n\ndata: {"id":"fixture","object":"chat.completion.chunk","choices":[{"index":0,"delta":{"content":"Explicit public answer"},"finish_reason":null}]}\n\ndata: {"id":"fixture","object":"chat.completion.chunk","choices":[{"index":0,"delta":{},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n')

    async with probe.thinking_client(messages)(transport=httpx.MockTransport(respond)) as client:
        provider = Bailian(Settings(_env_file=None, dashscope_api_key="fixture-not-real", model_base_url="https://fixture.invalid/v1"), client=client)
        result = "".join([piece async for piece in provider.stream_text("Explicit test system", "Explicit test prompt")])
        assert result == "Explicit public answer" and client.actual_sends == 1
        assert "PRIVATE_FIXTURE_REASONING" not in json.dumps(provider.calls)
    assert requests[0]["enable_thinking"] is True and requests[0]["thinking_budget"] == 1024
    assert requests[0]["messages"] == messages


async def test_changed_input_and_second_attempt_never_reach_transport(probe):
    messages = [{"role": "system", "content": "fixture"}, {"role": "user", "content": "fixture"}]
    sends = []
    async with probe.thinking_client(messages)(transport=httpx.MockTransport(lambda request: sends.append(request) or httpx.Response(200))) as client:
        with pytest.raises(ValueError, match="exact_saved_compose_request_required"):
            await client.post("https://fixture.invalid/chat/completions", json={"messages": []})
        assert sends == []
        await client.post("https://fixture.invalid/chat/completions", json={"messages": messages})
        with pytest.raises(ValueError, match="one_actual_attempt_per_case"):
            await client.post("https://fixture.invalid/chat/completions", json={"messages": messages})
        assert len(sends) == 1


async def test_model_comparison_keeps_non_thinking_conditions_and_one_actual_attempt(probe):
    messages = [{"role": "system", "content": "fixture"}, {"role": "user", "content": "fixture"}]
    requests = []

    def respond(request):
        requests.append(json.loads(request.content))
        return httpx.Response(200)

    async with probe.thinking_client(messages, enable_thinking=False)(transport=httpx.MockTransport(respond)) as client:
        await client.post("https://fixture.invalid/chat/completions", json={"model": "qwen3-max", "messages": messages, "enable_thinking": True, "thinking_budget": 1024})
    assert requests == [{"model": "qwen3-max", "messages": messages, "enable_thinking": False}]
