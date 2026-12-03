"""B02-A / TC-S4-03/04, TC-S5-04: explicit graph and resumable nodes.

InMemorySaver tests graph behavior only. PostgreSQL/process durability has its
own gate; no test here calls a real model or a diagnostic MCP server.
"""

import asyncio
import json

import pytest
from langgraph.checkpoint.memory import InMemorySaver

from techresearch.support.agent import ReActError, SupportReActEngine
from techresearch.support.graph import build_support_graph

from .stream_fixture import scripted_stream


@scripted_stream
class Provider:
    def __init__(self, actions):
        self.actions = iter(actions)
        self.prompts = []

    async def generate(self, system, prompt, schema):
        self.prompts.append(json.loads(prompt))
        action = next(self.actions)
        if callable(action):
            action = action(self.prompts[-1])
        return schema.model_validate(action)


class Retrieval:
    def __init__(self):
        self.calls = []

    async def search(self, owner, query, provider, **kwargs):
        self.calls.append((owner, query))
        return [{"text": "worker 需要消费正确的队列。", "chunk_id": "c1"}]


class Tools:
    def __init__(self, status="ok"):
        self.status = status
        self.calls = []

    async def call(self, name, arguments):
        self.calls.append((name, arguments))
        return {"status": self.status, "observed_at": "2026-11-22T00:00:00Z"}


def state(question="任务没有结果", **changes):
    return {
        "question": question, "messages": [], "confirmed_context": {},
        "context_revision": 0, "max_steps": 12, "max_tool_calls": 20,
        "steps": 0, "tool_calls": 0, "observations": [], "gaps": [],
        **changes,
    }


def config(thread="test-b02"):
    return {"configurable": {"thread_id": thread}, "recursion_limit": 150}


def engine(counter, actions, *, tools=None, retrieval=None):
    return SupportReActEngine(
        Provider(actions), retrieval or Retrieval(), tools or Tools(),
        owner_id="owner", allowed_tools={"get_worker_status"}, counter=counter,
    )


def test_graph_has_separate_observation_and_decision_nodes(support_sizing_counter):
    """A single node wrapping the old Python loop does not satisfy the contract."""
    graph = build_support_graph(engine(support_sizing_counter, []))
    assert {
        "load_context", "decide", "validate_action", "execute",
        "persist_observation", "finalize",
    } <= set(graph.get_graph().nodes)


@pytest.mark.asyncio
@pytest.mark.parametrize("status,expected", [("ok", "completed"), ("unavailable", "awaiting_input")])
async def test_observation_changes_the_next_action(support_sizing_counter, status, expected):
    """Given the same question, different observed facts permit different paths."""
    def decide(prompt):
        observed = prompt["observations"][-1]["result"]["status"]
        return (
            {"kind": "finish", "answer": "worker 可达，暂不确定根因。"}
            if observed == "ok" else
            {"kind": "clarify", "question": "worker 没有响应，请补充部署时间。"}
        )

    product = engine(support_sizing_counter, [
        {"kind": "call_tool", "tool_name": "get_worker_status", "arguments": {}}, decide,
    ], tools=Tools(status))
    outcome = await build_support_graph(product).ainvoke(state(), config())
    assert outcome["result"]["status"] == expected
    assert outcome["result"]["steps"] == 2
    assert product.provider.prompts[1]["observations"][0]["result"]["status"] == status


@pytest.mark.asyncio
async def test_resume_after_observation_uses_checkpoint_without_repeating_tool(support_sizing_counter):
    """When a saved node is interrupted, a fresh graph continues at decide."""
    saver, tools, events = InMemorySaver(), Tools(), []
    first = engine(support_sizing_counter, [
        {"kind": "call_tool", "tool_name": "get_worker_status", "arguments": {}},
        {"kind": "finish", "answer": "仅用于让旧单节点路径正常结束。"},
    ], tools=tools)
    graph = build_support_graph(first, checkpointer=saver, event_hook=lambda k, p: events.append((k, p)))
    await graph.ainvoke(state(), config(), interrupt_after=["persist_observation"], durability="sync")
    snapshot = await graph.aget_state(config())
    assert snapshot.next == ("decide",)
    observation = snapshot.values["observations"][0]
    assert len(tools.calls) == 1
    assert [k for k, _ in events].count("observation.recorded") == 1

    second = engine(support_sizing_counter, [{"kind": "finish", "answer": "观察仍可复核。"}], tools=tools)
    restored = build_support_graph(second, checkpointer=saver, event_hook=lambda k, p: events.append((k, p)))
    outcome = await restored.ainvoke(None, config(), durability="sync")
    assert outcome["result"]["status"] == "completed"
    assert outcome["result"]["steps"] == 2
    assert len(tools.calls) == 1
    assert second.provider.prompts[0]["observations"][0]["observation_id"] == observation["observation_id"]
    assert [k for k, _ in events].count("observation.recorded") == 1


@pytest.mark.asyncio
async def test_resume_between_execute_and_persist_keeps_the_sample(support_sizing_counter):
    """Execute output is graph state; publishing a saved sample does not requery."""
    saver, tools = InMemorySaver(), Tools()
    first = engine(support_sizing_counter, [
        {"kind": "call_tool", "tool_name": "get_worker_status", "arguments": {}},
        {"kind": "finish", "answer": "仅用于让旧单节点路径正常结束。"},
    ], tools=tools)
    graph = build_support_graph(first, checkpointer=saver)
    await graph.ainvoke(state(), config(), interrupt_after=["execute"], durability="sync")
    snapshot = await graph.aget_state(config())
    assert snapshot.next == ("persist_observation",)
    assert snapshot.values["observations"] == []
    assert len(tools.calls) == 1

    second = engine(support_sizing_counter, [{"kind": "finish", "answer": "复用已采样结果。"}], tools=tools)
    outcome = await build_support_graph(second, checkpointer=saver).ainvoke(None, config(), durability="sync")
    assert len(tools.calls) == 1
    assert outcome["result"]["observations"][0]["result"]["observed_at"] == "2026-11-22T00:00:00Z"


@pytest.mark.asyncio
@pytest.mark.parametrize("kind,status", [("clarify", "awaiting_input"), ("finish", "completed")])
async def test_terminal_graph_resume_does_not_generate_again(support_sizing_counter, kind, status):
    saver = InMemorySaver()
    action = {"kind": kind, "question" if kind == "clarify" else "answer": "保留已保存的结果。"}
    product = engine(support_sizing_counter, [action])
    graph = build_support_graph(product, checkpointer=saver)
    first = await graph.ainvoke(state(), config(), durability="sync")
    second = await graph.ainvoke(None, config(), durability="sync")
    assert first["result"] == second["result"]
    assert second["result"]["status"] == status
    assert len(product.provider.prompts) == 1
    assert (await graph.aget_state(config())).next == ()


@pytest.mark.asyncio
async def test_step_limit_stops_after_saved_observation(support_sizing_counter):
    product = engine(support_sizing_counter, [{"kind": "retrieve", "query": "worker queue"}])
    outcome = await build_support_graph(product).ainvoke(state(max_steps=1), config())
    assert outcome["result"]["status"] == "partial"
    assert outcome["result"]["steps"] == 1
    assert len(outcome["result"]["observations"]) == 1
    assert "达到决策步数上限" in outcome["result"]["gaps"]
    assert len(product.provider.prompts) == 1


@pytest.mark.asyncio
async def test_zero_tool_budget_does_not_execute(support_sizing_counter):
    tools = Tools()
    product = engine(support_sizing_counter, [{"kind": "call_tool", "tool_name": "get_worker_status", "arguments": {}}], tools=tools)
    outcome = await build_support_graph(product).ainvoke(state(max_tool_calls=0), config())
    assert tools.calls == []
    assert outcome["result"]["status"] == "partial"
    assert outcome["result"]["tool_calls"] == 0
    assert "达到工具调用上限" in outcome["result"]["gaps"]


@pytest.mark.asyncio
async def test_unregistered_tool_is_rejected_before_execute(support_sizing_counter):
    tools = Tools()
    product = engine(support_sizing_counter, [{"kind": "call_tool", "tool_name": "check_database_connection", "arguments": {}}], tools=tools)
    with pytest.raises(ReActError, match="只允许"):
        await build_support_graph(product).ainvoke(state(), config())
    assert tools.calls == []


@pytest.mark.asyncio
async def test_no_runtime_tools_can_recover_with_document_retrieval(support_sizing_counter):
    tools, retrieval, events = Tools(), Retrieval(), []
    query = "Celery Worker 订阅队列"
    product = SupportReActEngine(
        Provider([
            {"kind": "call_tool", "tool_name": "get_worker_status", "arguments": {}},
            {"kind": "retrieve", "query": query},
            {"kind": "finish", "answer": "根据你提供的订阅信息，这台 Worker 不会消费 reports。"},
        ]),
        retrieval, tools, owner_id="owner", allowed_tools=set(), counter=support_sizing_counter,
    )
    graph = build_support_graph(product, event_hook=lambda kind, payload: events.append((kind, payload)))
    outcome = await graph.ainvoke(state(question="只订阅 celery 的 Worker 会消费 reports 吗？"), config())

    feedback = {"code": "runtime_tools_unavailable", "failed_step": 1}
    assert [payload for kind, payload in events if kind == "decision.rejected"] == [feedback]
    assert product.provider.prompts[1]["action_feedback"] == feedback
    assert product.provider.prompts[1]["observations"] == []
    assert "action_feedback" not in product.provider.prompts[2]
    assert tools.calls == []
    assert retrieval.calls == [("owner", query)]
    assert outcome["result"]["status"] == "completed"
    assert outcome["result"]["tool_calls"] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(("max_steps", "decisions"), [(1, 1), (12, 2)])
async def test_no_runtime_tools_stops_after_budget_or_repeated_rejection(
    support_sizing_counter, max_steps, decisions,
):
    tools, retrieval = Tools(), Retrieval()
    action = {"kind": "call_tool", "tool_name": "get_worker_status", "arguments": {}}
    product = SupportReActEngine(
        Provider([action] * decisions), retrieval, tools, owner_id="owner",
        allowed_tools=set(), counter=support_sizing_counter,
    )
    outcome = await build_support_graph(product).ainvoke(state(max_steps=max_steps), config())

    assert len(product.provider.prompts) == decisions
    assert tools.calls == retrieval.calls == []
    assert outcome["result"]["status"] == "partial"
    assert outcome["result"]["tool_calls"] == 0
    assert outcome["result"]["observations"] == []
    assert "当前无法读取线上运行状态，请补充相关日志或检查输出" in outcome["result"]["gaps"]


@pytest.mark.asyncio
async def test_cancel_before_first_decision_keeps_zero_budget(support_sizing_counter):
    cancelled = asyncio.Event()
    cancelled.set()
    product = engine(support_sizing_counter, [])
    outcome = await build_support_graph(product, cancel_event=cancelled).ainvoke(state(), config())
    assert outcome["result"]["status"] == "partial"
    assert outcome["result"]["steps"] == 0
    assert product.provider.prompts == []


@pytest.mark.asyncio
async def test_different_threads_do_not_inherit_observations(support_sizing_counter):
    saver = InMemorySaver()
    product = engine(support_sizing_counter, [
        {"kind": "retrieve", "query": "worker"}, {"kind": "finish", "answer": "第一次。"},
        {"kind": "finish", "answer": "第二次。"},
    ])
    graph = build_support_graph(product, checkpointer=saver)
    await graph.ainvoke(state(), config("first"), durability="sync")
    await graph.ainvoke(state("另一个会话"), config("second"), durability="sync")
    assert product.provider.prompts[2]["observations"] == []
    assert product.provider.prompts[2]["question"] == "另一个会话"


@pytest.mark.asyncio
async def test_public_engine_entry_executes_the_graph(support_sizing_counter, monkeypatch):
    """The formal worker's existing engine entry must execute the new graph."""
    from techresearch.support import graph as graph_module

    invoked = []
    build = graph_module.build_support_graph

    def record_build(*args, **kwargs):
        compiled = build(*args, **kwargs)

        class Graph:
            async def ainvoke(self, *call_args, **call_kwargs):
                invoked.append(True)
                return await compiled.ainvoke(*call_args, **call_kwargs)

        return Graph()

    monkeypatch.setattr(graph_module, "build_support_graph", record_build)
    result = await engine(support_sizing_counter, [{"kind": "finish", "answer": "图已执行。"}]).run("检查")
    assert result.answer == "图已执行。"
    assert invoked == [True]


@pytest.mark.asyncio
async def test_resume_revalidates_tool_allowlist_before_external_call(support_sizing_counter):
    """A checkpoint after validation cannot preserve revoked tool authority."""
    saver, tools = InMemorySaver(), Tools()
    first = engine(support_sizing_counter, [{"kind": "call_tool", "tool_name": "get_worker_status", "arguments": {}}], tools=tools)
    graph = build_support_graph(first, checkpointer=saver)
    await graph.ainvoke(state(), config(), interrupt_after=["validate_action"], durability="sync")
    second = engine(support_sizing_counter, [{"kind": "finish", "answer": "不该查询已撤销的工具。"}], tools=tools)
    second.allowed_tools = set()
    with pytest.raises(ReActError, match="只允许"):
        await build_support_graph(second, checkpointer=saver).ainvoke(None, config(), durability="sync")
    assert tools.calls == []
