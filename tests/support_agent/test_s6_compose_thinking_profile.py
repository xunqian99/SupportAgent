"""The effective compose mode is explicit while decision JSON stays unchanged."""

import json
from copy import deepcopy

import httpx
import pytest
from pydantic import BaseModel

from techresearch.config import Settings
from techresearch.providers import Bailian
from techresearch.support.experiment_config import validate_retrieval_experiment_config
from techresearch.support.runtime_config import collect_retrieval_experiment_config

from .experiment_config_fixture import full_config
from .test_s6_runtime_config import ROOT, bundle, settings


class Decision(BaseModel):
    answer: str


@pytest.mark.parametrize("enabled", [False, True])
async def test_actual_sdk_only_enables_thinking_on_the_final_stream(enabled):
    requests = []

    def respond(request):
        body = json.loads(request.content)
        requests.append(body)
        if not body.get("stream"):
            return httpx.Response(200, json={"id": "fixture-decision", "model": "qwen4-max", "object": "chat.completion",
                "choices": [{"index": 0, "message": {"role": "assistant", "content": '{"answer":"fixture"}'}, "finish_reason": "stop"}]})
        events = [{"id": "fixture-stream", "object": "chat.completion.chunk", "created": 1, "model": "qwen4-max",
                   "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}
                  for delta, finish in (({"reasoning_content": "PRIVATE_FIXTURE_REASONING"}, None),
                                        ({"content": "完整正文。"}, None), ({}, "stop"))]
        content = "".join("data: " + json.dumps(e, ensure_ascii=False) + "\n\n" for e in events) + "data: [DONE]\n\n"
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, text=content)

    config = Settings(_env_file=None, dashscope_api_key="explicit-fixture-key", chat_model="qwen4-max",
        model_base_url="https://fixture.invalid/v1", support_compose_thinking=enabled)
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        provider = Bailian(config, client=client)
        assert (await provider.generate("fixture system", "fixture question", Decision)).answer == "fixture"
        assert [part async for part in provider.stream_text("fixture system", "fixture evidence")] == ["完整正文。"]
    assert requests[0]["enable_thinking"] is False and "thinking_budget" not in requests[0]
    assert requests[1]["enable_thinking"] is enabled
    # The locked SDK serializes the max_tokens constructor option using its
    # current API name max_completion_tokens for this model.
    assert requests[1].get("max_completion_tokens", requests[1].get("max_tokens")) == 4096
    if enabled:
        assert requests[1]["thinking_budget"] == 1024
    else:
        assert "thinking_budget" not in requests[1]
    assert "PRIVATE_FIXTURE_REASONING" not in repr(provider.calls)


def test_thinking_stream_declaration_is_accepted_without_changing_decision_mode():
    value = full_config()
    value["models"]["chat"]["stream"].update(enable_thinking=True, thinking_budget=1024)
    assert validate_retrieval_experiment_config(value) == value
    assert value["models"]["chat"]["enable_thinking"] is False


@pytest.mark.parametrize("overrides", [
    {"enable_thinking": False, "thinking_budget": 1024},
    {"enable_thinking": "true", "thinking_budget": 1024},
    {"enable_thinking": True, "thinking_budget": 4096},
    {"enable_thinking": True},
])
def test_ambiguous_or_unbounded_stream_overrides_remain_invalid(overrides):
    value = deepcopy(full_config())
    value["models"]["chat"]["stream"].update(overrides)
    with pytest.raises(ValueError):
        validate_retrieval_experiment_config(value)


def test_current_config_distinguishes_enabled_compose_from_default():
    disabled = collect_retrieval_experiment_config(settings(support_compose_thinking=False), bundle(), ROOT, citation_validation="fixture citation")
    enabled = collect_retrieval_experiment_config(settings(support_compose_thinking=True), bundle(), ROOT, citation_validation="fixture citation")
    assert disabled != enabled
    assert enabled["models"]["chat"]["stream"].get("enable_thinking") is True
    assert enabled["models"]["chat"]["enable_thinking"] is False


def test_public_config_reports_compose_mode_separately_from_decision_mode():
    config = Settings(_env_file=None, support_compose_thinking=True)
    assert config.public_config().get("compose_thinking") is True
    assert config.public_config()["thinking"] is False
