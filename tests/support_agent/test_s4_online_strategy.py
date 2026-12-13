"""Online document planning and run-local observability. No external calls."""

from types import SimpleNamespace
from uuid import uuid4

import pytest
from langgraph.checkpoint.memory import InMemorySaver

from techresearch.support.errors import CallStorageUnavailable
from techresearch.support.events import SupportEventStore
from techresearch.support.graph import build_support_graph
from techresearch.support.run_metrics import AttemptMetrics, active_metrics
from techresearch.support.runtime import SupportRunRuntime

from .test_s4_document_retrieval_plan import FINISH, Retrieval, batch, engine, retrieve

TOPICS = ["task_routes 如何配置", "result_expires 默认多久", "worker_concurrency 如何设置"]
THREE = "？".join(TOPICS) + "？"


@pytest.mark.parametrize(("first_hits", "explicit", "limits"), [
    (8, None, [5, 5, 6]),
    (2, None, [5, 7, 7]),
    (8, 4, [4, 6, 6]),
])
async def test_split_shares_remaining_evidence_slots(support_sizing_counter, first_hits, explicit, limits):
    hits = {topic: batch(str(i), first_hits if not i else 8) for i, topic in enumerate(TOPICS)}
    retrieval = Retrieval(hits)
    events = []
    product = engine([retrieve(THREE, document_limit=explicit), retrieve(THREE), retrieve(THREE), FINISH],
                     retrieval, support_sizing_counter, events, query_planning=True)
    result = await product.run(THREE)
    assert result.status == "completed" and not result.gaps
    assert result.tool_calls == 3
    assert [options.get("limit", 8) for _, _, options in retrieval.calls] == limits
    assert [item.get("document_limit", 8) for kind, item in events
            if kind == "decision" and item["kind"] == "retrieve"] == limits
    assert len(product.provider.compose[0]["evidence_catalog"]) == 16


async def test_split_preserves_saved_limit_and_reuses_duplicate_slots_on_resume(support_sizing_counter):
    hits = {topic: batch(str(i), 8) for i, topic in enumerate(TOPICS)}
    hits[TOPICS[1]][:2] = hits[TOPICS[0]][:2]
    retrieval = Retrieval(hits)
    saver = InMemorySaver()
    config = {"configurable": {"thread_id": "split"}, "recursion_limit": 150}
    first = engine([retrieve(THREE)], retrieval, support_sizing_counter, query_planning=True)
    graph = build_support_graph(first, checkpointer=saver)
    await graph.ainvoke({"question": THREE}, config, interrupt_before=["execute"], durability="sync")
    assert (await graph.aget_state(config)).values["action"]["document_limit"] == 5
    second = engine([retrieve(THREE), retrieve(THREE), FINISH], retrieval,
                    support_sizing_counter, query_planning=False)
    resumed = build_support_graph(second, checkpointer=saver)
    result = await resumed.ainvoke(None, config, durability="sync")
    assert result["result"]["status"] == "completed"
    assert [options.get("limit", 8) for _, _, options in retrieval.calls] == [5, 5, 8]
    assert len(second.provider.compose[0]["evidence_catalog"]) == 16


async def test_two_independent_topics_use_separate_budgeted_actions(support_sizing_counter):
    topics = ["task_routes 如何配置", "result_expires 默认多久"]
    question = "？".join(topics) + "？"
    retrieval = Retrieval({q: batch(q, 8) for q in [question, *topics]})
    events = []
    product = engine([retrieve(question, document_limit=3), retrieve(question), FINISH],
                     retrieval, support_sizing_counter, events)
    product.query_planning = True
    result = await product.run(question)
    assert [row[1] for row in retrieval.calls] == topics
    assert retrieval.calls[0][2]["limit"] == 3
    assert result.tool_calls == 2 and result.status == "completed"
    assert product.provider.compose[0]["question"] == question
    assert product.provider.decisions[0]["limits"]["query_plan"]["topics"] == topics
    assert [p["strategy"] for k, p in events if k == "retrieval.completed"] == ["split", "split"]


async def test_split_skips_an_already_searched_topic_even_with_surrounding_spaces(support_sizing_counter):
    first, second = "task_routes 如何配置", "result_expires 默认多久"
    question = f"{first}？{second}？"
    retrieval = Retrieval({q: batch(q.strip(), 1) for q in (first, f" {first} ", second)})
    product = engine([retrieve(f" {first} "), retrieve(question), FINISH],
                     retrieval, support_sizing_counter, query_planning=True)
    await product.run(question)
    assert [row[1].strip() for row in retrieval.calls] == [first, second]


async def test_rejected_dispatch_does_not_count_as_a_search(support_sizing_counter):
    async def snapshot():
        return {"tool_calls": 0, "max_decisions": 12, "max_tool_calls": 20}

    async def invoke(category, key, request, work, **kwargs):
        if category == "retrieve":
            raise CallStorageUnavailable()
        return await work()

    retrieval = Retrieval({})
    product = engine([retrieve("Redis")], retrieval, support_sizing_counter)
    product.dispatcher = SimpleNamespace(snapshot=snapshot, invoke=invoke)
    metrics = AttemptMetrics(product, 1)
    token = active_metrics.set(metrics)
    try:
        with pytest.raises(CallStorageUnavailable):
            await product.run("Redis")
    finally:
        active_metrics.reset(token)
    assert not retrieval.calls
    assert metrics.summary()["strategies"] == {"direct": 0, "rewrite": 0, "split": 0}


@pytest.mark.parametrize(("prior", "expected"), [
    ("result_expires 如何设置？", "result_expires 它的默认值呢？"),
    ("task_routes 和 result_expires 有何关系？", "它的默认值呢？"),
    ("普通问题", "它的默认值呢？"),
])
async def test_followup_only_uses_an_unambiguous_user_setting(support_sizing_counter, prior, expected):
    question = "它的默认值呢？"
    retrieval = Retrieval({q: batch("source", 1) for q in (question, expected)})
    product = engine([retrieve(question), FINISH], retrieval, support_sizing_counter)
    product.query_planning = True
    await product.run(question, messages=[
        {"role": "user", "content": prior}, {"role": "assistant", "content": "错误字段 fake_key [D1]"},
        {"role": "user", "content": question},
    ])
    assert retrieval.calls[0][1] == expected


@pytest.mark.parametrize(("text", "query", "budget"), [
    ("task_routes 如何配置？result_expires 默认多久？", "task_routes default", 3),
    ("task_routes 如何配置？result_expires 默认多久？", None, 1),
    ("https://example.org/?a=1;b=2", None, 3),
    ("SELECT * FROM a; SELECT * FROM b;", None, 3),
])
async def test_keep_specific_queries_and_unsplittable_input(support_sizing_counter, text, query, budget):
    requested = query or text
    retrieval = Retrieval({requested: batch("first", 1)})
    product = engine([retrieve(requested), FINISH], retrieval, support_sizing_counter)
    product.query_planning = True
    await product.run(text, max_tool_calls=budget)
    assert retrieval.calls[0][1] == requested


async def test_worker_metrics_are_per_attempt_replayed_and_do_not_expose_prompts(
    session_factory, users, support_sizing_counter,
):
    owner = users[0]
    store = SupportEventStore(session_factory)
    runtime = SupportRunRuntime(session_factory)
    question = "什么是 Redis"
    created = store.append_user_message(owner, "metrics", question, uuid4().hex)
    run = created["run_id"]
    claim = runtime.claim(owner, run)
    retrieval = Retrieval({question: []})
    product = engine([retrieve(question), FINISH], retrieval, support_sizing_counter)
    product.owner_id = owner
    product.provider.calls = [{"kind": "chat", "usage": {"total_tokens": 900}}]
    generate = product.provider.generate

    async def record(*args, **kwargs):
        product.provider.calls.append({"kind": "chat", "usage": {"total_tokens": 16}, "debug": "private"})
        return await generate(*args, **kwargs)

    product.provider.generate = record
    await runtime.execute(claim, product, question)
    summary = store.events_after(owner, run)[-1]["payload"]["metrics"]
    assert summary["model_calls"] == 2 and summary["reported_tokens"] == 32
    assert summary["elapsed_ms"] >= 0 and summary["attempt"] == 1
    assert summary["strategies"]["direct"] == 1 and "private" not in str(summary)
    assert store.snapshot(owner, created["conversation_id"])["runs"][0]["metrics"] == summary


async def test_failure_keeps_unknown_usage_separate(session_factory, users):
    owner = users[0]
    store = SupportEventStore(session_factory)
    runtime = SupportRunRuntime(session_factory)
    run = store.append_user_message(owner, "metrics", "问", uuid4().hex)["run_id"]
    claim = runtime.claim(owner, run)
    provider = SimpleNamespace(calls=[])

    async def fail(*args, **kwargs):
        provider.calls.extend([
            {"kind": "chat", "usage": {"input_tokens": 4, "output_tokens": 3}},
            {"kind": "embedding", "usage": {"total_tokens": True}},
            {"kind": "tracing_error", "usage": None},
            {"kind": "rerank", "usage": None},
        ])
        raise ValueError("provider failed")

    with pytest.raises(ValueError):
        await runtime.execute(claim, SimpleNamespace(provider=provider, run=fail), "问")
    summary = store.events_after(owner, run)[-1]["payload"]["metrics"]
    assert summary["model_calls"] == 3
    assert summary["reported_tokens"] == 7 and summary["unknown_usage_calls"] == 2
