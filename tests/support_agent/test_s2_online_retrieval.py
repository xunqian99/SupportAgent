"""Live corpus changes, query-vector cache isolation and real candidate SQL."""

import os
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from pydantic import ValidationError
from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy import event, update

from techresearch.config import Settings
from techresearch.storage import SupportSource, now
from techresearch.support.retrieval import EmbeddingError, RetrievalError, SupportRetrievalService

from .test_s2_keyword_fallback import MANUAL, QUERY_VECTOR, LocalQueryProvider, seed

PROFILE = SupportRetrievalService.profile
QUERY = "task_routes"


class Provider(LocalQueryProvider):
    embedding_profile = PROFILE


def service(sessions, **options):
    config = Settings(_env_file=None, **{"support_query_cache_ttl_seconds": 300, **options})
    return SupportRetrievalService.from_config(sessions, config)


def test_chat_and_cache_defaults_and_bounds(monkeypatch):
    monkeypatch.delenv("SUPPORT_RETRIEVAL_SCHEME", raising=False)
    monkeypatch.delenv("SUPPORT_QUERY_CACHE_TTL_SECONDS", raising=False)
    config = Settings(_env_file=None)
    assert config.support_retrieval_scheme == "hybrid"
    assert config.support_query_cache_ttl_seconds == 0
    for invalid in ({"support_retrieval_scheme": "vector"}, {"support_query_cache_ttl_seconds": -1},
                    {"support_query_cache_ttl_seconds": 86401}):
        with pytest.raises(ValidationError):
            Settings(_env_file=None, **invalid)


@pytest.fixture
def cache(monkeypatch):
    items = {}
    client = AsyncMock()
    client.__aenter__.return_value = client
    client.get.side_effect = items.get

    def put(key, value, *, ex):
        assert ex == 300
        items[key] = value

    client.set.side_effect = put
    monkeypatch.setattr(Redis, "from_url", lambda *args, **kwargs: client)
    return client, items


async def test_only_vectors_are_reused_across_api_and_worker(session_factory, users, cache):
    owner, other = users
    provider = Provider()
    first, _ = seed(session_factory, owner, [(MANUAL, QUERY_VECTOR)], profile=PROFILE)
    second, _ = seed(session_factory, owner, [("second", QUERY_VECTOR)], profile=PROFILE)
    api, worker = service(session_factory), service(session_factory)
    hits = await api.search(owner, QUERY, provider, version_ids=[first])
    assert [hit["source_version_id"] for hit in hits] == [first]
    hits = await worker.search(owner, QUERY, provider, scheme="hybrid_rerank", version_ids=[second])
    assert [hit["source_version_id"] for hit in hits] == [second]
    assert provider.rerank_calls == [(QUERY, ["second"])]
    with session_factory.begin() as session:
        session.execute(update(SupportSource).where(SupportSource.owner_id == owner).values(deleted_at=now()))
    assert await api.search(owner, QUERY, provider) == []
    assert provider.embed_calls == [[QUERY]]

    client, items = cache
    assert client.set.await_count == 1
    key, value = next(iter(items.items()))
    for secret in (QUERY, owner, MANUAL):
        assert secret not in str(key) and secret.encode() not in value
    await api.search(other, QUERY, provider)
    await api.search(owner, QUERY.upper(), provider)
    await service(session_factory, model_base_url="https://other.invalid").search(owner, QUERY, provider)
    provider.embedding_profile = {**PROFILE, "model": "other"}
    await service(session_factory, embedding_model="other").search(owner, QUERY, provider)
    assert len(items) == len(provider.embed_calls) == 5
    with pytest.raises(RetrievalError, match="profile"):
        await api.search(owner, QUERY, provider)


async def test_cache_disabled_and_keyword_do_not_touch_redis(session_factory, users, cache):
    provider, owner = Provider(), users[0]
    disabled = service(session_factory, support_query_cache_ttl_seconds=0)
    for _ in range(2):
        await disabled.search(owner, QUERY, provider)
    await service(session_factory).search(owner, QUERY, None, scheme="keyword")
    assert provider.embed_calls == [[QUERY], [QUERY]]
    assert not cache[0].get.called and not cache[0].set.called


async def test_cache_failure_is_a_miss_and_provider_errors_propagate(session_factory, users, cache):
    client, items = cache
    provider, owner = Provider(), users[0]
    online = service(session_factory)
    await online.search(owner, QUERY, provider)
    assert items
    key, payload = next(iter(items.items()))
    for invalid in (b"bad", bytes(len(payload))):
        items[key] = invalid
        await online.search(owner, QUERY, provider)
        assert items[key] == payload
    client.get.side_effect = RedisError("unavailable")
    writes = client.set.await_count
    await online.search(owner, QUERY, provider)
    assert client.set.await_count == writes  # No second wait on a broken cache.
    client.get.side_effect = lambda key: None
    client.set.side_effect = TimeoutError()
    await online.search(owner, QUERY, provider)
    assert provider.embed_calls == [[QUERY]] * 5
    provider.embed = AsyncMock(return_value=[[float("nan")] * 1024])
    calls = client.set.await_count
    with pytest.raises(EmbeddingError):
        await online.search(owner, QUERY, provider)
    assert client.set.await_count == calls


async def test_both_rankings_share_one_view_and_project_only_hit_columns(session_factory, users):
    owner = users[0]
    _, ids = seed(session_factory, owner, [(MANUAL, QUERY_VECTOR)], profile=PROFILE)
    engine = session_factory.kw["bind"]
    statements = []

    def changed_after_lexical(_conn, _cursor, sql, _params, _context, _many):
        if "FROM support_chunks" not in sql:
            return
        statements.append(sql)
        if len(statements) == 1:
            with session_factory.begin() as other:
                other.execute(update(SupportSource).where(SupportSource.owner_id == owner).values(deleted_at=now()))

    event.listen(engine, "after_cursor_execute", changed_after_lexical)
    try:
        online = SupportRetrievalService(session_factory)
        hits = await online.search(owner, QUERY, Provider())
    finally:
        event.remove(engine, "after_cursor_execute", changed_after_lexical)
    assert [hit["chunk_id"] for hit in hits] == ids
    assert hits[0]["retrieval_score"] == pytest.approx(2 / 61)
    assert len(statements) == 2
    for sql in statements:
        projected = sql.split("FROM support_chunks")[0]
        assert not any(field in projected for field in ("embedding", "terms", "metadata", "parser_profile"))
    assert await online.search(owner, QUERY, Provider()) == []


@pytest.mark.skipif(not os.getenv("SUPPORT_TEST_REDIS_URL"), reason="requires an isolated Redis")
async def test_redis_expiry_and_cross_client_reuse(session_factory, users):
    url = os.environ["SUPPORT_TEST_REDIS_URL"]
    provider, owner, query = Provider(), users[0], uuid4().hex
    for _ in range(2):
        await service(session_factory, redis_url=url).search(owner, query, provider)
    assert len(provider.embed_calls) == 1
    async with Redis.from_url(url) as redis:
        key = service(session_factory, redis_url=url).query_cache.key(owner, query, PROFILE)
        assert 0 < await redis.ttl(key) <= 300
        await redis.expire(key, 0)
    await service(session_factory, redis_url=url).search(owner, query, provider)
    assert len(provider.embed_calls) == 2


@pytest.mark.skipif(not os.getenv("SUPPORT_TEST_REDIS_URL"), reason="requires an isolated Redis")
@pytest.mark.parametrize("pipeline", ["legacy", "semantic"])
def test_worker_reuses_vector_but_reranks_and_verifies_each_time(
    session_factory, users, tmp_path, monkeypatch, support_worker_sizing_counter, pipeline,
):
    """Run the production worker entry twice with real PG/Redis and a scripted provider."""
    import asyncio
    import json

    from techresearch import worker
    from techresearch.support.events import SupportEventStore
    from techresearch.support.ingestion import IngestionService

    from .test_s4_evidence_coverage import Provider as Chat

    config = Settings(
        _env_file=None, redis_url=os.environ["SUPPORT_TEST_REDIS_URL"],
        support_query_cache_ttl_seconds=300, support_retrieval_scheme="hybrid_rerank",
        support_rag_pipeline=pipeline,
    )
    owner = users[0]
    ingest = IngestionService(session_factory, tmp_path, counter=support_worker_sizing_counter)
    online = SupportRetrievalService.from_config(session_factory, config)
    for title in ("alpha", "beta"):
        job = ingest.create_job(owner, "self://" + title, title, f"{QUERY} {title}".encode(),
                                "text/plain", idempotency_key=title)
        ingest.run(job.id)
        asyncio.run(online.index_version(owner, job.version_id, Provider()))

    semantic = pipeline == "semantic"
    actions = [{"intent": "document", "strategy": "direct", "queries": [],
                "evidence_requirements": [], "missing_evidence": []}] if semantic else [
        {"kind": "retrieve", "query": QUERY, "document_limit": 1},
        {"kind": "finish", "answer": "依据手册。"},
    ]
    provider = Chat(actions * 2)
    provider.config = config
    # Return the actual top result using the default answer protocol.
    async def select_result(system, prompt):
        catalog = json.loads(prompt)["evidence_catalog"]
        assert len(catalog) == (2 if semantic else 1)
        entry = catalog[0]
        assert "task_routes" in entry["citation"]["passages"][entry["id"] + ".1"]
        yield json.dumps([entry["id"], 1, "手册包含 task_routes"]) + "\nEND"

    provider.stream_text = select_result
    provider.embedding_profile = PROFILE
    provider.embed = AsyncMock(return_value=[QUERY_VECTOR])
    provider.rerank = AsyncMock(return_value=[(1, 0.9), (0, 0.1)])
    monkeypatch.setattr(worker, "settings", lambda: config)
    monkeypatch.setattr(worker, "make_sessions", lambda _: session_factory)
    monkeypatch.setattr(worker, "Bailian", lambda _: provider)
    store = SupportEventStore(session_factory)
    for iteration in range(2):
        created = store.append_user_message(owner, "排队", QUERY, uuid4().hex)
        run_id = created["run_id"]
        assert worker.support_run.run(run_id)["status"] == "completed"
        events = store.events_after(owner, run_id)
        payload = next(item["payload"] for item in events if item["type"] == "retrieval.completed")
        assert payload["scheme"] == "hybrid_rerank" and payload["count"] == (2 if semantic else 1)
        reranked = provider.rerank.await_args.args[1][1]
        if semantic:
            title, reranked = reranked.split("\n")
            assert title in {"[alpha]", "[beta]"}
            assert payload["strategy"] == "direct"
        assert payload["citations"][0]["quote"] == reranked
        answer, = events[-1]["payload"]["citations"]
        assert answer["supporting_quotes"][0]["quote"] == payload["citations"][0]["quote"]
        assert events[-1]["payload"]["tool_calls"] == 1
        metrics = events[-1]["payload"]["metrics"]
        assert metrics["cache_hits"] == iteration
        assert metrics["cache_misses"] == 1 - iteration
    provider.embed.assert_awaited_once_with([QUERY])
    assert provider.rerank.await_count == 2
    assert len(provider.prompts) == 2 * len(actions)
