"""Regression cases for incomplete planning and answer checks."""
import asyncio
from uuid import uuid4

import pytest

from techresearch.support.agent import SupportReActEngine
from techresearch.support.events import SupportEventStore
from techresearch.support.runtime import SupportRunRuntime

from .test_s4_document_retrieval_plan import Retrieval, batch, retrieve
from .test_s4_structured_repair import Provider, structured_error


def product(outcomes, counter, owner="owner"):
    result = SupportReActEngine(Provider(outcomes), Retrieval({"query": batch("internal", 1)}), None,
                                owner_id=owner, counter=counter)
    result.partial_guidance = True
    return result


@pytest.mark.parametrize(("reason", "steps"), [("步数", 1), ("重复", 5), ("校验", 5)])
async def test_safe_planning_exit_without_extra_calls(reason, steps, support_sizing_counter):
    actions = [structured_error()] * 2 if reason == "校验" else [retrieve("query")] * 3
    engine = product(actions, support_sizing_counter)
    result = await engine.run("队列排查", max_steps=steps)
    assert result.status == "partial" and result.gaps and result.answer
    assert reason in result.answer and "请" in result.answer
    assert "internal" not in result.answer and not result.citations
    assert len(engine.provider.requests) == min(steps, len(actions))
    assert not engine.provider.stream_requests


async def test_no_guidance_on_cancellation_or_legacy(support_sizing_counter):
    cancel = asyncio.Event()
    cancel.set()
    engine = product([retrieve("query")], support_sizing_counter)
    assert (await engine.run("队列", cancel_event=cancel)).answer is None
    engine.partial_guidance = False
    assert (await engine.run("队列", max_steps=1)).answer is None


async def test_guidance_and_gap_survive_snapshot(session_factory, users, support_sizing_counter):
    owner = users[0]
    runtime = SupportRunRuntime(session_factory)
    store = SupportEventStore(session_factory)
    created = store.append_user_message(owner, "停止", "排查问题", uuid4().hex)
    claim = runtime.claim(owner, created["run_id"])
    engine = product([structured_error(), structured_error()], support_sizing_counter, owner)
    r = await runtime.execute(claim, engine, "排查问题")
    snapshot = store.snapshot(owner, created["conversation_id"])
    assert snapshot["runs"][0]["gaps"] == r.gaps
    assert snapshot["messages"][-1]["role"] == "assistant"
    assert snapshot["messages"][-1]["content"] == r.answer and r.answer
    assert [e["type"] for e in store.events_after(owner, claim.run_id)][-2:] == ["message.partial", "run.partial"]
