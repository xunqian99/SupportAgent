"""S4 contracts: bounded ReAct decisions, multi-turn context and tool policy."""

import pytest
from pydantic import ValidationError

from techresearch.support.agent import AgentAction, ReActError, SupportReActEngine

from .stream_fixture import scripted_stream


@scripted_stream
class Model:
    def __init__(self, actions):
        self.actions = iter(actions)
        self.prompts = []

    async def generate(self, system, prompt, schema):
        self.prompts.append(prompt)
        action = next(self.actions)
        return schema.model_validate(action)


class Retrieval:
    async def search(self, owner_id, query, provider, **kwargs):
        return [
            {
                "chunk_id": "chunk-1",
                "source_version_id": "version-1",
                "text": "worker timeout is controlled by socket_timeout.",
                "citation": {"source_version_id": "version-1", "chunk_id": "chunk-1",
                             "quote": "worker timeout is controlled by socket_timeout.",
                             "start": 0, "end": len("worker timeout is controlled by socket_timeout."), "page": None},
            }
        ]


class Tools:
    async def call(self, name, arguments):
        assert name == "get_worker_status"
        return {"status": "ok", "observed_at": "2026-11-22T00:00:00+00:00", "reachable": True}


@pytest.mark.asyncio
async def test_react_loop_retrieves_calls_tool_and_finishes_with_public_events(support_sizing_counter):
    events = []

    async def event(kind, payload):
        events.append((kind, payload))

    model = Model(
        [
            {"kind": "retrieve", "query": "socket_timeout"},
            {"kind": "call_tool", "tool_name": "get_worker_status", "arguments": {"environment_id": "demo"}},
            {"kind": "finish", "answer": "worker 可达，需继续核对 socket_timeout。"},
        ]
    )
    engine = SupportReActEngine(
        model,
        Retrieval(),
        Tools(),
        owner_id="owner-a",
        allowed_tools={"get_worker_status"},
        event_hook=event,
        counter=support_sizing_counter,
    )
    result = await engine.run("worker 为什么超时？")

    assert result.status == "completed"
    assert result.answer.startswith("worker 可达")
    assert result.observations[0]["kind"] == "retrieval"
    assert result.observations[1]["kind"] == "tool"
    assert [kind for kind, _ in events] == [
        "context.built", "decision", "observation.recorded", "retrieval.completed",
        "context.built", "decision", "observation.recorded", "tool.completed",
        "context.built", "decision", "context.built", "message.delta", "evidence.checked",
    ]
    retrieval_event = events[3][1]
    assert retrieval_event["citations"][0]["chunk_id"] == "chunk-1"
    assert retrieval_event["citations"][0]["quote"].startswith("worker timeout")
    assert all("thought" not in payload for _, payload in events)


@pytest.mark.asyncio
async def test_react_loop_can_pause_for_clarification_and_continue_with_history(support_sizing_counter):
    first = Model([{"kind": "clarify", "question": "请提供 environment_id。"}])
    engine = SupportReActEngine(first, Retrieval(), Tools(), owner_id="owner-a", counter=support_sizing_counter)
    paused = await engine.run("worker 现在怎么样？", messages=[{"role": "user", "content": "worker 现在怎么样？"}])
    assert paused.status == "awaiting_input"
    assert paused.question == "请提供 environment_id。"


@pytest.mark.asyncio
async def test_react_loop_rejects_unregistered_write_tool(support_sizing_counter):
    model = Model([{"kind": "call_tool", "tool_name": "get_worker_status", "arguments": {}}])
    engine = SupportReActEngine(model, Retrieval(), Tools(), owner_id="owner-a", allowed_tools={"get_service_health"}, counter=support_sizing_counter)
    with pytest.raises(ReActError, match="只允许"):
        await engine.run("执行命令")


def test_agent_action_requires_kind_specific_fields():
    with pytest.raises(ValidationError):
        AgentAction(kind="call_tool", arguments={})
    with pytest.raises(ValidationError):
        AgentAction(kind="finish", answer="")


@pytest.mark.asyncio
async def test_b01_new_turn_does_not_reuse_observations_after_environment_switch(support_sizing_counter):
    """TC-S4-02: a historical response never becomes a fresh runtime observation."""
    import json

    calls = []

    class EnvironmentTools:
        async def call(self, name, arguments):
            calls.append(arguments["environment_id"])
            return {"status": "ok", "environment_id": arguments["environment_id"]}

    model = Model([
        {"kind": "call_tool", "tool_name": "get_worker_status", "arguments": {"environment_id": "demo-a"}},
        {"kind": "finish", "answer": "demo-a 的历史结果"},
        {"kind": "call_tool", "tool_name": "get_worker_status", "arguments": {"environment_id": "demo-b"}},
        {"kind": "finish", "answer": "demo-b 的新结果"},
    ])
    engine = SupportReActEngine(model, Retrieval(), EnvironmentTools(), owner_id="owner", allowed_tools={"get_worker_status"}, counter=support_sizing_counter)
    await engine.run("检查 demo-a")
    await engine.run("现在检查 demo-b", messages=[{"role": "assistant", "content": "demo-a 的历史结果"}])

    assert calls == ["demo-a", "demo-b"]
    assert json.loads(model.prompts[2])["observations"] == []
    assert json.loads(model.prompts[3])["observations"][0]["result"]["environment_id"] == "demo-b"
