"""PRD5.40: repeated knowledge queries stop one run without fake completion.

The real graph is exercised with explicit decision, retrieval and tool
fixtures. No provider, database, MCP service or historical live output is
used. Knowledge-query identity is exact text after stripping edge whitespace;
runtime tools remain eligible for fresh observations with the same arguments.
"""

from __future__ import annotations

import json
from copy import deepcopy
from itertools import chain, repeat

import pytest
from langgraph.checkpoint.memory import InMemorySaver

from techresearch.support.agent import SupportReActEngine
from techresearch.support.graph import build_support_graph

QUERY = "worker queue 当前状态检查方法"


class Provider:
    def __init__(self, actions, *, repeat_last=False):
        self.actions = iter(chain(actions, repeat(actions[-1]))) if repeat_last else iter(actions)
        self.prompts = []
        self.streams = 0
        self.answer = None

    async def generate(self, system, prompt, schema):
        self.prompts.append(json.loads(prompt))
        action = schema.model_validate(next(self.actions))
        if action.kind == "finish":
            self.answer = action.answer
        return action

    async def stream_text(self, system, prompt):
        self.streams += 1
        entries = json.loads(prompt).get("evidence_catalog", [])
        references = "".join(f"[{item['id']}]" for item in entries)
        yield self.answer + references


class Retrieval:
    def __init__(self, *, empty=False):
        self.calls = []
        self.empty = empty

    async def search(self, owner_id, query, provider, **kwargs):
        self.calls.append((owner_id, query))
        if self.empty:
            return []
        quote = "worker 当前状态须结合实际采样核对。"
        return [{
            "chunk_id": "controlled-chunk", "source_version_id": "controlled-version",
            "text": quote,
            "citation": {"chunk_id": "controlled-chunk", "source_version_id": "controlled-version",
                         "artifact_id": "controlled-artifact", "quote": quote,
                         "start": 0, "end": len(quote), "page": None, "provenance": []},
        }]


class Tools:
    def __init__(self):
        self.calls = []

    async def call(self, name, arguments):
        self.calls.append((name, deepcopy(arguments)))
        sample = len(self.calls)
        return {"status": "ok", "sample": sample, "reachable": True,
                "observed_at": f"2026-11-30T10:00:{sample:02d}+00:00"}


def product(counter, actions, *, retrieval=None, tools=None, repeat_last=False):
    return SupportReActEngine(
        Provider(actions, repeat_last=repeat_last), retrieval if retrieval is not None else Retrieval(),
        tools if tools is not None else Tools(), owner_id="controlled-owner",
        allowed_tools={"get_worker_status"}, counter=counter,
    )


def initial():
    return {"question": "它当前怎样？", "messages": [],
            "confirmed_context": {"environment_id": "controlled-environment"},
            "context_revision": 1, "max_steps": 12, "max_tool_calls": 20}


def invocation(thread):
    return {"configurable": {"thread_id": thread}, "recursion_limit": 150}


def assert_repeat_partial(outcome, events, engine):
    result = outcome["result"]
    assert result["status"] == "partial"
    assert result["steps"] == 3 and result["tool_calls"] == 1
    assert any("重复" in gap and ("检索" in gap or "查询" in gap) for gap in result["gaps"])
    assert result["answer"] is None and engine.provider.streams == 0
    assert len(engine.provider.prompts) == 3
    assert outcome["action"]["kind"] == "retrieve", "The guard must not replace the model action with finish"
    assert not any(kind == "decision" and payload.get("kind") == "finish" for kind, payload in events)
    observations = [payload for kind, payload in events if kind == "observation.recorded"]
    assert len(observations) == 1 and result["observations"] == observations
    assert result["observations"][0]["kind"] == "retrieval"


@pytest.mark.asyncio
@pytest.mark.parametrize("first,second", [(QUERY, QUERY), (QUERY, " \n" + QUERY + "\t "),
                                         ("  " + QUERY, QUERY)])
async def test_same_run_repeated_query_does_not_search_again_or_invent_finish(support_sizing_counter, first, second):
    retrieval, events = Retrieval(), []
    engine = product(support_sizing_counter, [
        {"kind": "retrieve", "query": first}, {"kind": "retrieve", "query": second},
    ], retrieval=retrieval, repeat_last=True)
    graph = build_support_graph(engine, event_hook=lambda name, payload: events.append((name, deepcopy(payload))))
    outcome = await graph.ainvoke(initial(), invocation("repeat-query"))
    assert len(retrieval.calls) == 1, "A repeated query must stop before a second embedding/search call"
    assert_repeat_partial(outcome, events, engine)
    assert outcome["result"]["observations"][0]["query"] == first
    assert outcome["result"]["observations"][0]["hits"]


@pytest.mark.asyncio
async def test_repeated_empty_retrieval_is_partial_with_original_empty_observation(support_sizing_counter):
    retrieval, events = Retrieval(empty=True), []
    engine = product(support_sizing_counter, [
        {"kind": "retrieve", "query": QUERY}, {"kind": "retrieve", "query": QUERY},
    ], retrieval=retrieval, repeat_last=True)
    outcome = await build_support_graph(engine, event_hook=lambda name, payload: events.append(
        (name, deepcopy(payload)),
    )).ainvoke(initial(), invocation("repeat-empty"))
    assert len(retrieval.calls) == 1
    assert_repeat_partial(outcome, events, engine)
    assert outcome["result"]["observations"][0]["hits"] == []


@pytest.mark.asyncio
@pytest.mark.parametrize("second", ["worker queue 连接排查方法", "Worker queue 当前状态检查方法",
                                    "worker  queue 当前状态检查方法"])
async def test_different_queries_continue_with_original_step_and_tool_limits(support_sizing_counter, second):
    retrieval = Retrieval()
    engine = product(support_sizing_counter, [
        {"kind": "retrieve", "query": QUERY}, {"kind": "retrieve", "query": second},
        {"kind": "finish", "answer": "依据两次检索的资料给出检查建议。"},
    ], retrieval=retrieval)
    outcome = await build_support_graph(engine).ainvoke(initial(), invocation("different-queries"))
    assert [query for _, query in retrieval.calls] == [QUERY, second]
    assert outcome["result"]["status"] == "completed"
    assert outcome["result"]["steps"] == 3 and outcome["result"]["tool_calls"] == 2
    assert outcome["max_steps"] == 12 and outcome["max_tool_calls"] == 20
    for prompt in engine.provider.prompts:
        assert prompt["limits"]["max_steps"] == 12
        assert prompt["limits"]["max_tool_calls"] == 20
        assert prompt["limits"]["document_retrieval"]["catalog_limit"] == 16


@pytest.mark.asyncio
async def test_next_run_can_retrieve_same_query_without_cross_run_cache(support_sizing_counter):
    retrieval = Retrieval()
    engine = product(support_sizing_counter, [
        {"kind": "retrieve", "query": QUERY}, {"kind": "finish", "answer": "第一轮资料回答。"},
        {"kind": "retrieve", "query": QUERY}, {"kind": "finish", "answer": "第二轮重新检索。"},
    ], retrieval=retrieval)
    graph = build_support_graph(engine, checkpointer=InMemorySaver())
    first = await graph.ainvoke(initial(), invocation("first-run"), durability="sync")
    second = await graph.ainvoke(initial(), invocation("next-run"), durability="sync")
    assert [query for _, query in retrieval.calls] == [QUERY, QUERY]
    assert first["result"]["status"] == second["result"]["status"] == "completed"
    before, after = (value["result"]["observations"][0] for value in (first, second))
    assert before["observation_id"] != after["observation_id"]
    assert engine.provider.prompts[2]["observations"] == []


@pytest.mark.asyncio
async def test_identical_runtime_tool_arguments_are_not_deduplicated(support_sizing_counter):
    tools = Tools()
    arguments = {"environment_id": "controlled-environment"}
    action = {"kind": "call_tool", "tool_name": "get_worker_status", "arguments": arguments}
    engine = product(support_sizing_counter, [action, deepcopy(action),
        {"kind": "finish", "answer": "两次采样分别保留各自时点。"}], tools=tools)
    outcome = await build_support_graph(engine).ainvoke(initial(), invocation("fresh-runtime-samples"))
    assert tools.calls == [("get_worker_status", arguments), ("get_worker_status", arguments)]
    assert outcome["result"]["status"] == "completed" and outcome["result"]["tool_calls"] == 2
    observations = outcome["result"]["observations"]
    assert len(observations) == 2 and [item["result"]["sample"] for item in observations] == [1, 2]
    assert observations[0]["observation_id"] != observations[1]["observation_id"]
    assert observations[0]["observed_at"] != observations[1]["observed_at"]
