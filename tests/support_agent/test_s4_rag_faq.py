"""Approved answer integration with real parsed artifacts, Redis and the Worker graph."""

import os
from uuid import uuid4

import pytest
from redis.asyncio import Redis
from sqlalchemy import select, update

from techresearch.storage import SupportChunk, SupportSource, now
from techresearch.support.checkpoints import SupportGraphPersistence
from techresearch.support.events import SupportEventStore
from techresearch.support.ingestion import IngestionService
from techresearch.support.runtime import SupportRunRuntime

from .test_s4_grounded_answer import deltas
from .test_s4_semantic_rag import decision, make

QUESTION = "订单可以在 7 天内撤销吗？"
ALIAS = "订单撤销期限是多久？"
ANSWER = "订单在付款后 7 天内可以撤销。"


@pytest.fixture
def approved(session_factory, users, tmp_path, support_sizing_counter):
    owner = users[0]
    service = IngestionService(session_factory, tmp_path, counter=support_sizing_counter)
    job = service.create_job(owner, "self://orders/" + uuid4().hex, "Orders",
                             ANSWER.encode(), "text/plain", idempotency_key=uuid4().hex)
    service.run(job.id)
    with session_factory() as db:
        chunk = db.scalar(select(SupportChunk).where(SupportChunk.version_id == job.version_id))
        return {"owner_id": owner, "chunk_id": chunk.id, "questions": [QUESTION, ALIAS]}


def faq(sessions, owner, entries, **opts):
    return make(sessions, owner, decision(), support_faq_entries=entries, **opts)


async def test_approved_answer_uses_no_model_and_keeps_verified_citation(session_factory, users, approved):
    owner = users[0]
    engine, provider, _ = faq(session_factory, owner, [approved], support_answer_review="model")
    store = SupportEventStore(session_factory)
    runtime = SupportRunRuntime(session_factory)
    row = store.append_user_message(owner, "订单", QUESTION, uuid4().hex)
    claim = runtime.claim(owner, row["run_id"])
    engine.persistence = SupportGraphPersistence(session_factory, claim)
    result = await runtime.execute(claim, engine, QUESTION, messages=runtime.load_question(
        owner, claim.run_id, include_history=True)[1])
    assert not provider.plans and not provider.streams and not provider.embed_calls
    assert result.answer == ANSWER + " [D1]" and result.status == "completed"
    assert result.citations[0]["position_verified"] and result.citations[0]["chunk_id"] == approved["chunk_id"]
    assert store.snapshot(owner, row["conversation_id"])["messages"][-1]["content"] == result.answer


@pytest.mark.parametrize("case", ["number", "negation", "other", "misconfigured", "history", "ambiguous"])
async def test_similar_or_unauthorized_question_never_returns_approved_text(session_factory, users, approved, case):
    owner, other = users
    entries = [approved]
    if case == "ambiguous":
        entries.append({**approved, "chunk_id": str(uuid4())})
    if case == "misconfigured":
        entries = [{**approved, "owner_id": other}]
    agent, provider, _ = faq(session_factory, other if case in ("other", "misconfigured") else owner, entries)
    history = [{"role": "user", "content": "不同版本", "message_id": "a"}] if case == "history" else []
    question = {"number": QUESTION.replace("7", "8"), "negation": QUESTION.replace("可以", "不可以")}
    result = await agent.run(question.get(case, QUESTION), messages=history)
    assert len(provider.plans) == 1 and ANSWER not in result.answer


async def test_source_replaced_while_paused_before_compose_is_not_served(session_factory, users, approved):
    from langgraph.checkpoint.memory import InMemorySaver

    from techresearch.support.graph import build_support_graph

    agent, provider, events = faq(session_factory, users[0], [approved])
    graph = build_support_graph(agent, checkpointer=InMemorySaver())
    conf = {"configurable": {"thread_id": "expired"}}
    await graph.ainvoke({"question": QUESTION}, conf, interrupt_before=["compose_stream"])
    with session_factory.begin() as db:
        db.execute(update(SupportSource).where(SupportSource.owner_id == users[0]).values(current_version_id=None))
    done = await graph.ainvoke(None, conf)
    assert done["result"]["status"] == "partial" and not done["result"]["citations"]
    assert ANSWER not in deltas(events) and not provider.plans and not provider.streams


def test_bm25_prefers_rare_terms_and_accounts_for_document_length():
    from techresearch.support.faq import bm25

    scores = bm25(["common", "unique"], [["common"], ["common"] * 2, ["unique"], ["common", "other"]])
    assert scores[2] > scores[1] > scores[0] > scores[3]
    assert bm25(["none"], [[], []]) == [0, 0]


async def test_similar_faq_is_a_candidate_only_after_owner_and_profile_check(session_factory, users):
    from .test_s2_keyword_fallback import QUERY_VECTOR, seed
    from .test_s4_semantic_rag import PROFILE

    owner = users[0]
    _, (correct,) = seed(session_factory, owner, [(ANSWER, QUERY_VECTOR)], profile=PROFILE)
    _, (other,) = seed(session_factory, users[1], [("foreign document", QUERY_VECTOR)], profile=PROFILE)
    _, (wrong,) = seed(session_factory, owner, [("wrong profile", QUERY_VECTOR)])
    entries = [{"owner_id": owner, "chunk_id": identity, "questions": [QUESTION]}
               for identity in (correct, other, wrong)]
    agent, provider, _ = faq(session_factory, owner, entries)
    result = await agent.run(QUESTION.replace("7", "8"))
    assert provider.plans and len(provider.rerank_calls) == 1
    assert [h["chunk_id"] for h in result.observations[0]["hits"]] == [correct]


async def test_redis_outage_does_not_trigger_paid_fallback(session_factory, users, approved, monkeypatch):
    def unavailable(*args, **kwargs):
        raise OSError("unavailable")

    monkeypatch.setattr(Redis, "from_url", unavailable)
    agent, provider, events = faq(session_factory, users[0], [approved], support_faq_cache_ttl_seconds=60)
    result = await agent.run(QUESTION)
    assert result.answer == deltas(events) == ANSWER + " [D1]" and not provider.plans


@pytest.mark.parametrize("remove", ["delete", "replace"])
async def test_real_redis_hot_alias_corruption_and_source_change(session_factory, users, approved, remove):
    url = os.environ.get("SUPPORT_TEST_REDIS_URL")
    if not url:
        pytest.skip("requires isolated redis")
    agent, provider, _ = faq(session_factory, users[0], [approved], redis_url=url, support_faq_cache_ttl_seconds=60)
    for text, strategy in [(QUESTION, "faq_bm25"), (ALIAS, "faq_cached"), (QUESTION, "faq_exact")]:
        result = await agent.run(text)
        assert result.answer == ANSWER + " [D1]" and not provider.plans
        assert result.observations[0]["retrieval_strategy"] == strategy
    key = agent.retrieval.faq.key(users[0], approved["chunk_id"], QUESTION)
    assert all(s not in key for s in (users[0], QUESTION, approved["chunk_id"]))
    async with Redis.from_url(url) as redis:
        assert 0 < await redis.ttl(key) <= 60
        await redis.set(key, "伪造答案", ex=60)
        assert (await agent.run(QUESTION)).answer == ANSWER + " [D1]"
    with session_factory.begin() as db:
        changes = {"deleted_at": now()} if remove == "delete" else {"current_version_id": None}
        db.execute(update(SupportSource).where(SupportSource.owner_id == users[0]).values(**changes))
    result = await agent.run(QUESTION)
    assert len(provider.plans) == 1 and ANSWER not in result.answer
