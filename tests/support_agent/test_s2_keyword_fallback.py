"""Strict-first lexical fallback against real isolated PostgreSQL.

Vectors are explicit local fixtures, never requested from a model or indexed
through a provider. Assertions cover returned candidates and SQL call counts.
"""

from hashlib import sha256
from uuid import uuid4

import pytest
from sqlalchemy import Text, cast, event, func, select

from techresearch.storage import SupportChunk, SupportSource, SupportSourceVersion, now
from techresearch.support.retrieval import SupportRetrievalService, tokenize

PROFILE = {"model": "local-fixture", "dimensions": 1024, "profile_version": "test-v1"}
# The original dev-doc-04 wording that gave zero strict lexical candidates.
QUESTION = "task_routes与调用任务时传入的queue参数分别在哪里设置，选型时应核对哪些限制？"
MANUAL = "task_routes routes tasks to the worker queue."
QUERY_VECTOR = [1.0, *([0.0] * 1023)]
FAR_VECTOR = [0.0, 1.0, *([0.0] * 1022)]


def seed(session_factory, owner, contents, *, profile=None, deleted=False):
    """Create owned ready rows without ingestion, indexing or remote calls."""
    with session_factory.begin() as session:
        source = SupportSource(
            owner_id=owner, uri="self://lexical-fallback/" + uuid4().hex,
            title="Local lexical fixture", deleted_at=now() if deleted else None,
        )
        session.add(source)
        session.flush()
        version = SupportSourceVersion(
            source_id=source.id, content_hash=sha256(str(contents).encode()).hexdigest(),
            raw_hash="a" * 64, media_type="text/plain", status="ready",
            index_status="ready", embedding_profile=PROFILE if profile is None else profile,
            indexed_chunk_count=len(contents),
        )
        session.add(version)
        session.flush()
        source.current_version_id = version.id
        ids = []
        for ordinal, (content, vector) in enumerate(contents):
            chunk = SupportChunk(
                version_id=version.id, ordinal=ordinal, kind="paragraph", text=content,
                embedding_text=content, start=0, end=len(content), embedding=vector,
                terms=func.to_tsvector("simple", tokenize(content)),
            )
            session.add(chunk)
            session.flush()
            ids.append(chunk.id)
        return version.id, ids


def strict_ids(session_factory, owner, version_ids, query, *, keyword_only=False):
    with session_factory() as session:
        tsquery = func.websearch_to_tsquery("simple", tokenize(query))
        base = SupportRetrievalService._base_query(
            owner, version_ids, keyword_only=keyword_only,
            profile=None if keyword_only else PROFILE,
        )
        rows = session.execute(
            base.where(SupportChunk.terms.op("@@")(tsquery))
            .order_by(func.ts_rank_cd(SupportChunk.terms, tsquery).desc(), SupportChunk.id)
            .limit(20)
        ).all()
        return [row[0].id for row in rows]


def persisted_index(session_factory, version_ids):
    with session_factory() as session:
        return list(session.execute(
            select(SupportChunk.id, cast(SupportChunk.embedding, Text), cast(SupportChunk.terms, Text))
            .where(SupportChunk.version_id.in_(version_ids)).order_by(SupportChunk.id)
        ))


@pytest.fixture
def lexical_calls(session_factory):
    engine = session_factory.kw["bind"]
    calls = []

    def observe(_connection, _cursor, statement, parameters, _context, _many):
        if "websearch_to_tsquery" in statement and "@@" in statement:
            calls.append((statement, parameters))

    event.listen(engine, "before_cursor_execute", observe)
    try:
        yield calls
    finally:
        event.remove(engine, "before_cursor_execute", observe)


class LocalQueryProvider:
    embedding_profile = PROFILE

    def __init__(self):
        self.embed_calls = []
        self.rerank_calls = []

    async def embed(self, texts):
        self.embed_calls.append(list(texts))
        return [QUERY_VECTOR for _ in texts]

    async def rerank(self, query, documents):
        self.rerank_calls.append((query, list(documents)))
        return [(index, float(len(documents) - index)) for index in range(len(documents))]


@pytest.mark.parametrize("scheme", ["keyword", "hybrid", "hybrid_rerank"])
async def test_real_pg_strict_zero_recovers_relevant_candidate(
    session_factory, users, lexical_calls, scheme,
):
    owner, _ = users
    version, ids = seed(session_factory, owner, [(MANUAL, FAR_VECTOR)])
    distractors, _ = seed(
        session_factory, owner,
        [("unrelated gardening flowers", QUERY_VECTOR) for _ in range(21)],
    )
    versions = [version, distractors]
    assert strict_ids(session_factory, owner, versions, QUESTION) == []
    assert strict_ids(session_factory, owner, versions, "task_routes") == ids
    before = persisted_index(session_factory, versions)
    lexical_calls.clear()
    provider = LocalQueryProvider()
    service = SupportRetrievalService(session_factory, profile=PROFILE)

    hits = await service.search(
        owner, QUESTION, None if scheme == "keyword" else provider,
        scheme=scheme, version_ids=versions, limit=8,
    )

    assert ids[0] in {hit["chunk_id"] for hit in hits}
    assert len(lexical_calls) == 2
    assert provider.embed_calls == ([] if scheme == "keyword" else [[QUESTION]])
    assert len(provider.rerank_calls) == (1 if scheme == "hybrid_rerank" else 0)
    assert persisted_index(session_factory, versions) == before


async def test_nonempty_strict_result_keeps_ranking_and_uses_one_query(
    session_factory, users, lexical_calls,
):
    owner, _ = users
    version, _ = seed(session_factory, owner, [
        ("worker queue worker", QUERY_VECTOR), ("worker only", FAR_VECTOR),
        ("queue worker", FAR_VECTOR),
    ])
    expected = strict_ids(session_factory, owner, [version], "worker queue", keyword_only=True)
    assert len(expected) == 2
    lexical_calls.clear()
    hits = await SupportRetrievalService(session_factory, profile=PROFILE).search(
        owner, "worker queue", None, scheme="keyword", version_ids=[version], limit=20,
    )
    assert [hit["chunk_id"] for hit in hits] == expected
    assert len(lexical_calls) == 1


@pytest.mark.parametrize("query", ["ghosttoken", "ghosttoken ghosttoken", "??? !!!"])
async def test_single_distinct_or_empty_token_does_not_repeat_query(
    session_factory, users, lexical_calls, query,
):
    owner, _ = users
    version, _ = seed(session_factory, owner, [(MANUAL, QUERY_VECTOR)])
    assert len(set(tokenize(query).split())) <= 1
    lexical_calls.clear()
    hits = await SupportRetrievalService(session_factory, profile=PROFILE).search(
        owner, query, None, scheme="keyword", version_ids=[version], limit=8,
    )
    assert hits == []
    assert len(lexical_calls) == 1


@pytest.mark.parametrize("scheme", ["keyword", "hybrid"])
async def test_fallback_keeps_owner_explicit_versions_and_profile_scope(
    session_factory, users, scheme,
):
    owner, other = users
    allowed, ids = seed(session_factory, owner, [(MANUAL, QUERY_VECTOR)])
    outside, _ = seed(session_factory, owner, [(MANUAL, QUERY_VECTOR)])
    foreign, _ = seed(session_factory, other, [(MANUAL, QUERY_VECTOR)])
    deleted, _ = seed(session_factory, owner, [(MANUAL, QUERY_VECTOR)], deleted=True)
    wrong_profile, _ = seed(
        session_factory, owner, [(MANUAL, QUERY_VECTOR)],
        profile={**PROFILE, "model": "another-fixture"},
    )
    # Keyword-only deliberately has no embedding-profile restriction, so that
    # pre-existing behavior is preserved; hybrid must enforce its profile.
    versions = [allowed, foreign, deleted] + ([wrong_profile] if scheme == "hybrid" else [])
    assert outside not in versions
    hits = await SupportRetrievalService(session_factory, profile=PROFILE).search(
        owner, QUESTION, None if scheme == "keyword" else LocalQueryProvider(),
        scheme=scheme, version_ids=versions, limit=30,
    )
    assert {hit["chunk_id"] for hit in hits} == set(ids)
    assert {hit["source_version_id"] for hit in hits} == {allowed}


async def test_fallback_keeps_twenty_candidate_cap(session_factory, users, lexical_calls):
    owner, _ = users
    version, _ = seed(session_factory, owner, [(MANUAL, QUERY_VECTOR) for _ in range(25)])
    lexical_calls.clear()
    hits = await SupportRetrievalService(session_factory, profile=PROFILE).search(
        owner, QUESTION, None, scheme="keyword", version_ids=[version], limit=100,
    )
    assert len(hits) == 20
    assert len(lexical_calls) == 2


async def test_or_control_word_is_quoted_as_a_term_on_fallback(
    session_factory, users, lexical_calls,
):
    owner, _ = users
    version, ids = seed(session_factory, owner, [("or", QUERY_VECTOR)])
    # The strict websearch operator has no matching operand. A quoted fallback
    # must preserve the original word 'or' as a searchable simple lexeme.
    query = "missingidentifier or anothermissingidentifier"
    assert strict_ids(session_factory, owner, [version], query, keyword_only=True) == []
    lexical_calls.clear()
    hits = await SupportRetrievalService(session_factory, profile=PROFILE).search(
        owner, query, None, scheme="keyword", version_ids=[version], limit=8,
    )
    assert [hit["chunk_id"] for hit in hits] == ids
    assert len(lexical_calls) == 2
    statement, parameters = lexical_calls[-1]
    assert '"or"' not in statement
    assert any('"or"' in value for value in parameters.values() if isinstance(value, str))
