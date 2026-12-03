import asyncio

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from techresearch.graph import Budget, BudgetExceeded, ResearchGraph
from techresearch.schemas import Finding, Plan, PlanDecision, SubQuestion, ToolSelection


class ScriptedModel:
    def __init__(self, clarification=False):
        self.clarification = clarification
        self.compressions = []

    async def generate(self, system, prompt, schema):
        if schema is PlanDecision:
            if self.clarification:
                return PlanDecision(clarifications=["现有数据库是什么？"])
            return PlanDecision(
                plan=Plan(
                    goal="比较",
                    required_points=["维护"],
                    questions=[
                        SubQuestion(id="a", question="A"),
                        SubQuestion(id="b", question="B"),
                    ],
                )
            )
        if schema is ToolSelection:
            return ToolSelection(tools=["local"], query=prompt.split("子问题：")[-1].split("\n")[0])
        if schema is Finding:
            self.compressions.append(prompt)
            return Finding(summary="证据不足", gaps=["需要实测"], covered_points=[])
        raise AssertionError(schema)


class LibraryFixture:
    def __init__(self):
        self.inflight = 0
        self.peak = 0

    async def search(self, user, query, provider, **kwargs):
        self.inflight += 1
        self.peak = max(self.peak, self.inflight)
        await asyncio.sleep(0.02)
        self.inflight -= 1
        return [
            {"chunk_id": query, "version_id": "v", "text": "private_" + query, "start": 0, "end": 9}
        ]


@pytest.mark.asyncio
async def test_plan_interrupt_edit_and_isolated_concurrent_subgraphs():
    model = ScriptedModel()
    budget = Budget(max_calls=20, seconds=20)
    runner = ResearchGraph(model, LibraryFixture(), None, None, "u", budget, InMemorySaver())
    graph = runner.build(with_report=False)
    config = {"configurable": {"thread_id": "isolated"}}
    paused = await graph.ainvoke({"question": "对比", "constraints": "两人维护"}, config)
    assert paused["__interrupt__"] and not model.compressions
    edited = paused["decision"]["plan"]
    edited["goal"] = "按用户修改后的目标"
    result = await graph.ainvoke(Command(resume=edited), config)
    assert result["plan"]["goal"] == "按用户修改后的目标"
    assert len(result["findings"]) == 2
    assert all(not ("private_A" in p and "private_B" in p) for p in model.compressions)
    assert budget.calls == 2
    assert runner.library.peak == 2


@pytest.mark.asyncio
async def test_missing_context_returns_clarification_without_research():
    runner = ResearchGraph(
        ScriptedModel(True), LibraryFixture(), None, None, "u", Budget(), InMemorySaver()
    )
    state = await runner.build().ainvoke(
        {"question": "怎么选", "constraints": ""}, {"configurable": {"thread_id": "clarify"}}
    )
    assert state["decision"]["clarifications"] and "findings" not in state


@pytest.mark.asyncio
async def test_shared_budget_is_atomic_and_deadline_is_enforced():
    budget = Budget(max_calls=2, seconds=10)
    result = await asyncio.gather(
        *(budget.reserve("search") for _ in range(5)), return_exceptions=True
    )
    assert sum(isinstance(x, BudgetExceeded) for x in result) == 3
    assert budget.calls == 2
    expired = Budget(seconds=-1)
    with pytest.raises(BudgetExceeded, match="时间"):
        await expired.reserve("fetch")


@pytest.mark.asyncio
async def test_official_mcp_rejects_write_tool_even_if_model_requests_it():
    from techresearch.config import Settings
    from techresearch.github_mcp import GitHubMCP

    mcp = GitHubMCP(Settings())
    with pytest.raises(ValueError, match="只读"):
        await mcp.call("create_issue", {})


def test_mcp_file_payload_is_decoded_into_readable_source_text():
    import base64
    import json

    from techresearch.github_mcp import file_document

    raw = "# README\n支持过滤".encode()
    encoded = {
        "content": [
            {
                "type": "text",
                "text": json.dumps(
                    {"encoding": "base64", "content": base64.b64encode(raw).decode()}
                ),
            }
        ]
    }
    assert file_document(encoded) == raw
    assert (
        file_document({"content": [{"type": "resource", "resource": {"text": "actual text"}}]})
        == b"actual text"
    )


@pytest.mark.asyncio
async def test_mcp_disconnect_has_only_one_reconnect(monkeypatch):
    from contextlib import asynccontextmanager

    import techresearch.github_mcp as module
    from techresearch.config import Settings

    count = 0

    @asynccontextmanager
    async def broken(_):
        nonlocal count
        count += 1
        raise ConnectionError("disconnected")
        yield  # pragma: no cover

    monkeypatch.setattr(module, "stdio_client", broken)
    with pytest.raises(module.AcquisitionError, match="断连"):
        await module.GitHubMCP(Settings(github_personal_access_token="fixture")).call(
            "get_file_contents", {}
        )
    assert count == 2
