"""Native schema mode must bind actual HTTP and all counted request inputs."""

import importlib
import json
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from pydantic import BaseModel

from techresearch.config import Settings
from techresearch.providers import Bailian, structured_chat_messages
from techresearch.support.agent import SupportReActEngine
from techresearch.support.context_budget import ContextBudgetError, ContextBuilder
from techresearch.support.runtime_config import collect_retrieval_experiment_config

from .test_s4_context_budget import CharacterCounter
from .test_s6_runtime_config import ROOT, bundle, settings


class SingleAction(BaseModel):
    kind: str


def native_format():
    return {"type": "json_schema", "json_schema": {"name": "SingleAction", "strict": True,
                                                 "schema": SingleAction.model_json_schema()}}


@pytest.mark.parametrize("record_inputs", [False, True])
async def test_actual_sdk_sends_caller_schema_and_still_validates_the_result(monkeypatch, record_inputs):
    requests = []

    def respond(request):
        requests.append(json.loads(request.content))
        return httpx.Response(200, json={"id": "fixture", "object": "chat.completion", "model": "qwen4-max",
            "choices": [{"index": 0, "message": {"role": "assistant", "content": '{"kind":"fixture"}'}, "finish_reason": "stop"}]})

    config = Settings(_env_file=None, dashscope_api_key="explicit-fixture-key", model_base_url="https://fixture.invalid/v1",
                      support_decision_json_schema=True)
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        if record_inputs:
            monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "live"))
            recording = importlib.import_module("support_bailian_recording")
            provider = recording.make_recording_bailian(config, run_id="fixture-run", round_number=1)
            provider.client = client
        else:
            provider = Bailian(config, client=client)
        assert (await provider.generate("fixture system", "fixture input", SingleAction)).kind == "fixture"
    assert requests[0]["response_format"] == native_format()
    assert requests[0]["enable_thinking"] is False
    assert len(requests) == 1
    if record_inputs:
        row = provider.requests[0]
        wire = {"messages": requests[0]["messages"], "response_format": requests[0]["response_format"]}
        assert row["response_format"] == native_format()
        assert row["request_sha256"] == sha256(json.dumps(wire, ensure_ascii=False, sort_keys=True,
                                                        separators=(",", ":")).encode()).hexdigest()


def test_collected_native_schema_policy_differs_from_legacy_mode():
    old = collect_retrieval_experiment_config(settings(), bundle(), ROOT, citation_validation="fixture")
    current = collect_retrieval_experiment_config(settings(support_decision_json_schema=True), bundle(), ROOT, citation_validation="fixture")
    assert old != current
    assert current["models"]["chat"]["generate"]["response_format"]["type"] == "json_schema"


def inputs():
    return dict(system="fixture system", schema=SingleAction, question="fixture question", messages=[],
        confirmed_context={}, context_revision=1, observations=[], allowed_tools=[], step=1, limits={})


def test_response_schema_is_counted_and_hashed_together_with_messages():
    value = inputs()
    builder = ContextBuilder(CharacterCounter())
    built = builder.build(**value, response_format=native_format())
    wire = {"messages": structured_chat_messages(value["system"], built.prompt, SingleAction), "response_format": native_format()}
    raw = json.dumps(wire, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    assert built.metadata["total_sizing_tokens"] == len(raw)
    assert built.metadata["request_sha256"] == sha256(raw.encode()).hexdigest()
    assert built.metadata["request_sha256"] != builder.build(**value).metadata["request_sha256"]


def test_oversize_native_schema_is_rejected_before_any_provider_call():
    declared = native_format()
    declared["json_schema"]["schema"]["description"] = "oversize fixture " * 1200
    with pytest.raises(ContextBudgetError):
        ContextBuilder(CharacterCounter()).build(**inputs(), response_format=declared)


async def test_real_graph_context_hash_matches_the_actual_sdk_schema_request():
    requests, events = [], []

    def respond(request):
        body = json.loads(request.content)
        requests.append(body)
        if not body.get("stream"):
            return httpx.Response(200, json={"id": "fixture-graph", "object": "chat.completion", "model": "qwen4-max",
                "choices": [{"index": 0, "message": {"role": "assistant", "content": '{"kind":"finish","answer":"本轮缺少资料。"}'}, "finish_reason": "stop"}]})
        rows = [{"id": "fixture-stream", "object": "chat.completion.chunk", "created": 1, "model": "qwen4-max",
                 "choices": [{"index": 0, "delta": {"content": text}, "finish_reason": finish}]}
                for text, finish in (("本轮缺少资料。", None), ("", "stop"))]
        data = "".join("data: " + json.dumps(r, ensure_ascii=False) + "\n\n" for r in rows) + "data: [DONE]\n\n"
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, text=data)

    config = Settings(_env_file=None, dashscope_api_key="explicit-fixture-key", model_base_url="https://fixture.invalid/v1",
                      support_decision_json_schema=True, support_compose_thinking=True)
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        provider = Bailian(config, client=client)
        engine = SupportReActEngine(provider, None, SimpleNamespace(schemas={}), owner_id="fixture-owner",
            allowed_tools=set(), counter=CharacterCounter())
        result = await engine.run("只说明资料缺口", event_hook=lambda kind, payload: events.append((kind, payload)))
    assert result.answer == "本轮缺少资料。" and len(requests) == 2
    context = next(payload for kind, payload in events if kind == "context.built")
    wire = {"messages": requests[0]["messages"], "response_format": requests[0]["response_format"]}
    raw = json.dumps(wire, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    assert context["request_sha256"] == sha256(raw.encode()).hexdigest()
    assert context["total_sizing_tokens"] == len(raw) <= 12000
    assert requests[1]["enable_thinking"] is True and requests[1]["thinking_budget"] == 1024
