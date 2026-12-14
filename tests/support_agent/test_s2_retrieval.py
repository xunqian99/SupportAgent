"""S2 contracts: embedding profiles, atomic indexing and filtered hybrid search."""

import pytest
from sqlalchemy import select

from techresearch.storage import SupportChunk, SupportSourceVersion
from techresearch.support.ingestion import IngestionService
from techresearch.support.retrieval import EmbeddingError, SupportRetrievalService


class CharacterCounter:
    tokenizer_id = "test-character-counter-v1"
    counting_method = "test-only-characters"

    def count(self, text):
        return len(text)


@pytest.mark.asyncio
async def test_context_never_crosses_owner_seed_or_current_version(retrieval, session_factory, users):
    ingestion, service = retrieval
    owner, other = users
    raw = b"\n\n".join(b"# Unit %d\n\n" % i + b"queue timeout " * 35 for i in range(10))
    first = await _ready_version(ingestion, owner, uri="self://neighbors", raw=raw, key="before")
    provider = FakeProvider()
    await service.index_version(owner, first.version_id, provider)
    assert await service.titles(owner) == ["Queue manual"]
    assert not await service.titles(other)
    with session_factory() as session:
        rows = list(session.scalars(select(SupportChunk).where(
            SupportChunk.version_id == first.version_id).order_by(SupportChunk.ordinal)))
    assert len(rows) >= 4
    seed = (first.version_id, rows[1].id)
    seen = [(first.version_id, rows[2].id), seed, seed]
    calls = len(provider.embed_calls)
    hits = await service.neighbors(owner, seen, limit=2)
    assert [h["chunk_id"] for h in hits] == [rows[3].id, rows[0].id]
    assert hits[0]["citation"]["quote"] == rows[3].text
    assert not await service.neighbors(other, [seed], limit=8)
    assert not await service.neighbors(owner, [("another", seed[1])], limit=8)
    replacement = await _ready_version(ingestion, owner, uri="self://neighbors",
                                       raw=raw + b"\n\nRevised", key="after")
    assert replacement.version_id != first.version_id
    assert not await service.titles(owner)
    assert not await service.neighbors(owner, [seed], limit=8)
    assert len(provider.embed_calls) == calls and not provider.rerank_calls
    for invalid in (0, 9, True):
        with pytest.raises(ValueError):
            await service.neighbors(owner, [seed], limit=invalid)


class FakeProvider:
    def __init__(self, *, dimensions=1024):
        self.dimensions = dimensions
        self.embed_calls = []
        self.rerank_calls = []

    async def embed(self, texts):
        self.embed_calls.append(list(texts))
        return [[float(index + 1)] * self.dimensions for index, _ in enumerate(texts)]

    async def rerank(self, query, documents):
        self.rerank_calls.append((query, list(documents)))
        return [(index, float(len(documents) - index)) for index in range(len(documents))]


@pytest.fixture
def retrieval(session_factory, tmp_path):
    ingestion = IngestionService(session_factory, tmp_path, counter=CharacterCounter())
    return ingestion, SupportRetrievalService(
        session_factory,
        profile={"model": "test-embedding", "dimensions": 1024, "profile_version": "test-v1"},
    )


async def _ready_version(ingestion, owner, *, uri, raw, key):
    job = ingestion.create_job(owner, uri, "Queue manual", raw, "text/markdown", idempotency_key=key)
    ingestion.run(job.id)
    return job


@pytest.mark.asyncio
async def test_embedding_dimension_error_does_not_publish_partial_index(retrieval, session_factory, users):
    ingestion, service = retrieval
    owner, _ = users
    job = await _ready_version(
        ingestion,
        owner,
        uri="self://s2/bad-vector",
        raw=b"# Queue\n\nworker timeout depends on socket_timeout.",
        key="bad-vector",
    )

    class BadProvider(FakeProvider):
        async def embed(self, texts):
            return [[0.1] for _ in texts]

    with pytest.raises(EmbeddingError, match="维度"):
        await service.index_version(owner, job.version_id, BadProvider())

    with session_factory() as session:
        version = session.get(SupportSourceVersion, job.version_id)
        chunks = list(session.scalars(select(SupportChunk).where(SupportChunk.version_id == job.version_id)))
        assert version.index_status == "keyword_ready"
        assert all(chunk.embedding is None for chunk in chunks)


@pytest.mark.asyncio
@pytest.mark.parametrize("vectors", [[], [[float("nan")] * 1024]])
async def test_embedding_count_or_non_finite_value_is_rejected(retrieval, users, vectors):
    ingestion, service = retrieval
    owner, _ = users
    job = await _ready_version(
        ingestion,
        owner,
        uri="self://s2/invalid-vector",
        raw=b"worker timeout depends on socket_timeout.",
        key=f"invalid-vector-{len(vectors)}",
    )

    class InvalidProvider(FakeProvider):
        async def embed(self, texts):
            return vectors

    with pytest.raises(EmbeddingError):
        await service.index_version(owner, job.version_id, InvalidProvider())


@pytest.mark.asyncio
async def test_index_version_persists_profile_vectors_and_full_text(retrieval, session_factory, users):
    ingestion, service = retrieval
    owner, _ = users
    job = await _ready_version(
        ingestion,
        owner,
        uri="self://s2/index",
        raw=b"# Queue\n\nworker timeout depends on socket_timeout.",
        key="index",
    )
    provider = FakeProvider()
    await service.index_version(owner, job.version_id, provider)

    with session_factory() as session:
        version = session.get(SupportSourceVersion, job.version_id)
        chunks = list(session.scalars(select(SupportChunk).where(SupportChunk.version_id == job.version_id)))
        assert version.index_status == "ready"
        assert version.embedding_profile == {
            "model": "test-embedding",
            "dimensions": 1024,
            "profile_version": "test-v1",
        }
        assert chunks and all(len(chunk.embedding) == 1024 for chunk in chunks)
        assert all(chunk.terms is not None for chunk in chunks)


@pytest.mark.asyncio
async def test_parsed_version_publishes_keyword_index_without_embedding(retrieval, session_factory, users):
    """TC-S2-04: lexical search remains usable while vector indexing is pending."""
    ingestion, service = retrieval
    owner, _ = users
    job = await _ready_version(
        ingestion,
        owner,
        uri="self://s2/keyword-only",
        raw=b"# Queue\n\nworker timeout depends on socket_timeout.",
        key="keyword-only",
    )

    with session_factory() as session:
        version = session.get(SupportSourceVersion, job.version_id)
        chunks = list(session.scalars(select(SupportChunk).where(SupportChunk.version_id == job.version_id)))
        assert version.index_status == "keyword_ready"
        assert version.embedding_profile is None
        assert chunks and all(chunk.terms is not None for chunk in chunks)

    hits = await service.search(owner, "socket_timeout", None, scheme="keyword", limit=5)
    assert hits and hits[0]["source_version_id"] == job.version_id
    assert hits[0]["citation"]["quote"] == hits[0]["text"]


@pytest.mark.asyncio
async def test_hybrid_search_filters_owner_and_version_and_returns_citations(retrieval, users):
    ingestion, service = retrieval
    owner, other = users
    own = await _ready_version(
        ingestion,
        owner,
        uri="self://s2/own",
        raw=b"# Queue\n\nsocket_timeout controls worker connection timeout.",
        key="own",
    )
    other_job = await _ready_version(
        ingestion,
        other,
        uri="self://s2/other",
        raw=b"# Queue\n\nsocket_timeout belongs to another owner.",
        key="other",
    )
    provider = FakeProvider()
    await service.index_version(owner, own.version_id, provider)
    await service.index_version(other, other_job.version_id, provider)

    hits = await service.search(owner, "socket_timeout", provider, scheme="hybrid_rerank", limit=5)
    assert hits
    assert all(hit["source_version_id"] == own.version_id for hit in hits)
    assert all(hit["citation"]["quote"] == hit["text"] for hit in hits)
    assert all(hit["citation"]["start"] < hit["citation"]["end"] for hit in hits)
    assert provider.rerank_calls

    assert not provider.rerank_calls[-1][1][0].startswith("[Queue manual]")
    planned = await service.search(owner, "socket_timeout", provider, scheme="hybrid_rerank",
                                   limit=6, include_titles=True)
    assert provider.rerank_calls[-1][1][0] == "[Queue manual]\n" + planned[0]["text"]
    assert planned[0]["citation"]["quote"] == planned[0]["text"]

    assert await service.search(owner, "socket_timeout", provider, scheme="vector", version_ids=[other_job.version_id]) == []


@pytest.mark.asyncio
async def test_same_profile_ready_index_is_reused_without_provider_call(retrieval, users):
    ingestion, service = retrieval
    owner, _ = users
    job = await _ready_version(
        ingestion, owner, uri="self://s2/reuse", raw=b"worker queue reuse", key="reuse",
    )
    first = FakeProvider()
    await service.index_version(owner, job.version_id, first)
    second = FakeProvider()
    result = await service.index_version(owner, job.version_id, second)
    assert result["status"] == "reused"
    assert second.embed_calls == []


@pytest.mark.asyncio
async def test_vector_search_excludes_a_different_embedding_profile(retrieval, session_factory, users):
    ingestion, service = retrieval
    owner, _ = users
    matching = await _ready_version(
        ingestion, owner, uri="self://s2/profile-matching", raw=b"socket_timeout matching", key="profile-matching",
    )
    foreign = await _ready_version(
        ingestion, owner, uri="self://s2/profile-foreign", raw=b"socket_timeout foreign", key="profile-foreign",
    )
    provider = FakeProvider()
    await service.index_version(owner, matching.version_id, provider)
    await service.index_version(owner, foreign.version_id, provider)
    with session_factory.begin() as session:
        version = session.get(SupportSourceVersion, foreign.version_id)
        version.embedding_profile = {"model": "other", "dimensions": 1024, "profile_version": "other-v1"}
    hits = await service.search(owner, "socket_timeout", provider, scheme="vector", limit=20)
    assert hits and {hit["source_version_id"] for hit in hits} == {matching.version_id}


def test_v2_search_does_not_fake_vector_success_without_provider(session_factory, tmp_path):
    from uuid import uuid4

    from fastapi.testclient import TestClient

    from techresearch.api import create_app
    from techresearch.config import Settings

    app = create_app(Settings(_env_file=None, dashscope_api_key="", data_dir=str(tmp_path)), session_factory)
    with TestClient(app) as client:
        registered = client.post(
            "/api/v1/auth/register",
            json={"username": uuid4().hex, "password": "search-password-long"},
        )
        headers = {"Authorization": "Bearer " + registered.json()["token"]}
        response = client.post(
            "/api/v2/search",
            headers=headers,
            json={"query": "socket_timeout", "scheme": "vector"},
        )
        assert response.status_code == 503
        assert client.post(
            "/api/v2/search",
            headers=headers,
            json={"query": "socket_timeout", "scheme": "keyword"},
        ).json() == []
