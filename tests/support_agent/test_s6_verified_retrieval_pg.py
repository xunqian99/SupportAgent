"""L5d1: actual PostgreSQL snapshot verification and retrieval share one view.

Provider values are explicit deterministic fixtures. The tests use actual
pgvector/tsvector SQL and committed concurrent transactions, never a live model.
Only root runs this file against the isolated research_test database.
"""

from __future__ import annotations

import asyncio
from copy import deepcopy

import pytest
from sqlalchemy import event, select, text

from techresearch.storage import SupportChunk, SupportSource, now
from techresearch.support.experiment_retrieval import SupportVerifiedRetrievalService
from techresearch.support.index_snapshot import SupportIndexSnapshotService

from .test_s2_index_build import Provider, index_state, make_ready
from .test_s2_index_build import corpus as corpus

QUERY = "worker socket_timeout queue"


class QueryProvider(Provider):
    def __init__(self, *, profile, fail_embed=False, fail_rerank=False):
        super().__init__(profile=profile)
        self.fail_embed = fail_embed
        self.fail_rerank = fail_rerank
        self.rerank_calls = []

    async def embed(self, texts):
        if self.fail_embed:
            self.calls.append(list(texts))
            raise RuntimeError("fixture query embedding failure")
        return await super().embed(texts)

    async def rerank(self, query, documents):
        self.rerank_calls.append((query, list(documents)))
        if self.fail_rerank:
            raise RuntimeError("fixture query rerank failure")
        return [(index, float(len(documents) - index)) for index in range(len(documents))]


async def prepare(case):
    job = make_ready(case)
    await case["service"].index_versions(case["owner"], [job.version_id], Provider())
    expected = SupportIndexSnapshotService(
        case["sessions"], case["root"], profile=case["profile"],
    ).capture(case["owner"], [job.version_id])
    return job, expected


def verified_service(case, expected):
    return SupportVerifiedRetrievalService(
        case["sessions"], case["root"], expected_index=expected,
    )


async def search(case, service, provider, version_id, scheme="hybrid", **changes):
    arguments = {"scheme": scheme, "version_ids": [version_id], "limit": 10, **changes}
    return await service.search_verified(case["owner"], QUERY, provider, **arguments)


@pytest.mark.parametrize("scheme", ["vector", "hybrid", "hybrid_rerank"])
async def test_verified_schemes_execute_real_sql_and_preserve_the_saved_index(corpus, scheme):
    job, expected = await prepare(corpus)
    service = verified_service(corpus, expected)
    provider = QueryProvider(profile=corpus["profile"])
    before = index_state(corpus, [job.version_id])
    result = await search(corpus, service, provider, job.version_id, scheme)

    assert set(result) == {"hits", "snapshot", "index_snapshot"}
    assert result["index_snapshot"] == expected
    assert result["snapshot"]["fingerprint"] == expected["corpus_snapshot_fingerprint"]
    assert result["snapshot"]["owner_id"] == corpus["owner"]
    assert result["snapshot"]["version_ids"] == [job.version_id]
    assert result["hits"] and len(result["hits"]) <= 10
    assert all(hit["source_version_id"] == job.version_id for hit in result["hits"])
    assert all(hit["citation"]["artifact_id"] for hit in result["hits"])
    assert provider.calls == [[QUERY]]
    assert bool(provider.rerank_calls) == (scheme == "hybrid_rerank")
    assert index_state(corpus, [job.version_id]) == before
    assert SupportIndexSnapshotService(
        corpus["sessions"], corpus["root"], profile=corpus["profile"],
    ).capture(corpus["owner"], [job.version_id]) == expected


@pytest.mark.parametrize("field", ["embedding", "terms", "embedding_text"])
async def test_same_profile_persisted_drift_is_rejected_before_query_embedding(corpus, field):
    job, expected = await prepare(corpus)
    with corpus["sessions"].begin() as session:
        chunk = session.scalar(select(SupportChunk).where(
            SupportChunk.version_id == job.version_id,
        ).order_by(SupportChunk.ordinal))
        replacement = {
            "embedding": [0.875] * 1024,
            "terms": "'fixture_drift':1",
            "embedding_text": "Fixture changed prefix\n" + chunk.embedding_text,
        }
        setattr(chunk, field, replacement[field])
    before = index_state(corpus, [job.version_id])
    provider = QueryProvider(profile=corpus["profile"])
    with pytest.raises(ValueError):
        await search(corpus, verified_service(corpus, expected), provider, job.version_id)
    assert provider.calls == [] and provider.rerank_calls == []
    assert index_state(corpus, [job.version_id]) == before


@pytest.mark.parametrize("scope", ["other-owner", "different-version", "extra-version", "empty-version"])
async def test_scope_mismatch_cannot_reach_query_embedding(corpus, scope):
    job, expected = await prepare(corpus)
    service = verified_service(corpus, expected)
    provider = QueryProvider(profile=corpus["profile"])
    owner_id = corpus["other"] if scope == "other-owner" else corpus["owner"]
    versions = {
        "other-owner": [job.version_id],
        "different-version": ["ffffffff-ffff-4fff-bfff-ffffffffffff"],
        "extra-version": [job.version_id, "ffffffff-ffff-4fff-bfff-ffffffffffff"],
        "empty-version": [],
    }[scope]
    with pytest.raises(ValueError):
        await service.search_verified(
            owner_id, QUERY, provider, scheme="vector", version_ids=versions, limit=10,
        )
    assert provider.calls == [] and provider.rerank_calls == []


async def test_provider_profile_mismatch_is_rejected_before_query_embedding(corpus):
    job, expected = await prepare(corpus)
    wrong_profile = {**corpus["profile"], "model": "fixture-other-model"}
    provider = QueryProvider(profile=wrong_profile)
    with pytest.raises(ValueError):
        await search(corpus, verified_service(corpus, expected), provider, job.version_id)
    assert provider.calls == [] and provider.rerank_calls == []


@pytest.mark.parametrize("changed", ["embedding", "title", "deleted"])
async def test_concurrent_commit_after_verification_cannot_change_this_queries_rr_results(
    corpus, monkeypatch, changed,
):
    job, expected = await prepare(corpus)
    service = verified_service(corpus, expected)
    baseline = await search(
        corpus, service, QueryProvider(profile=corpus["profile"]), job.version_id, "vector",
    )
    assert baseline["hits"]
    victim = baseline["hits"][0]["chunk_id"]
    original_capture = SupportIndexSnapshotService.capture_in_session
    captured_sessions = []

    def capture_then_commit(instance, session, owner_id, version_ids, **kwargs):
        bundle = original_capture(instance, session, owner_id, version_ids, **kwargs)
        captured_sessions.append(session)
        with corpus["sessions"].begin() as concurrent:
            if changed == "embedding":
                # A new READ COMMITTED query excludes this row; the original
                # repeatable-read query must still retrieve its old vector.
                concurrent.get(SupportChunk, victim).embedding = None
            else:
                source = concurrent.get(SupportSource, job.source_id)
                if changed == "title":
                    source.title = "Fixture title committed after index verification"
                else:
                    source.deleted_at = now()
        return bundle

    with monkeypatch.context() as context:
        context.setattr(SupportIndexSnapshotService, "capture_in_session", capture_then_commit)
        during = await search(
            corpus, service, QueryProvider(profile=corpus["profile"]), job.version_id, "vector",
        )
    assert during == baseline
    assert captured_sessions and all(not session.in_transaction() for session in captured_sessions)
    next_provider = QueryProvider(profile=corpus["profile"])
    with pytest.raises(ValueError):
        await search(corpus, service, next_provider, job.version_id, "vector")
    assert next_provider.calls == []


@pytest.mark.parametrize("scheme", ["vector", "hybrid", "hybrid_rerank"])
async def test_snapshot_and_candidate_queries_use_the_same_read_only_rr_connection(
    corpus, monkeypatch, scheme,
):
    job, expected = await prepare(corpus)
    engine = corpus["sessions"].kw["bind"]
    original_capture = SupportIndexSnapshotService.capture_in_session
    captures, ranking_connections = [], []

    def observe_capture(instance, session, owner_id, version_ids, **kwargs):
        captures.append({
            "connection": session.connection(),
            "read_only": session.scalar(text("SHOW transaction_read_only")),
            "isolation": session.scalar(text("SHOW transaction_isolation")),
        })
        return original_capture(instance, session, owner_id, version_ids, **kwargs)

    def observe_sql(connection, cursor, statement, parameters, context, executemany):
        if "<=>" in statement or "ts_rank_cd(" in statement:
            ranking_connections.append(connection)

    event.listen(engine, "before_cursor_execute", observe_sql)
    try:
        with monkeypatch.context() as context:
            context.setattr(SupportIndexSnapshotService, "capture_in_session", observe_capture)
            result = await search(
                corpus, verified_service(corpus, expected),
                QueryProvider(profile=corpus["profile"]), job.version_id, scheme,
            )
    finally:
        event.remove(engine, "before_cursor_execute", observe_sql)
    assert result["hits"]
    assert len(captures) == 1 and ranking_connections
    assert captures[0]["read_only"] == "on"
    assert captures[0]["isolation"].lower() == "repeatable read"
    assert all(connection is captures[0]["connection"] for connection in ranking_connections)


@pytest.mark.parametrize("failure", ["embed", "rerank"])
async def test_provider_failure_releases_the_verification_transaction_and_connection(
    corpus, monkeypatch, failure,
):
    job, expected = await prepare(corpus)
    engine = corpus["sessions"].kw["bind"]
    before_pool = engine.pool.checkedout()
    before = index_state(corpus, [job.version_id])
    original_capture = SupportIndexSnapshotService.capture_in_session
    captured_sessions = []

    def observe_capture(instance, session, owner_id, version_ids, **kwargs):
        captured_sessions.append(session)
        return original_capture(instance, session, owner_id, version_ids, **kwargs)

    provider = QueryProvider(
        profile=corpus["profile"], fail_embed=failure == "embed", fail_rerank=failure == "rerank",
    )
    with monkeypatch.context() as context:
        context.setattr(SupportIndexSnapshotService, "capture_in_session", observe_capture)
        with pytest.raises((ValueError, RuntimeError)):
            await search(corpus, verified_service(corpus, expected), provider, job.version_id, "hybrid_rerank")
    assert provider.calls == [[QUERY]]
    assert bool(provider.rerank_calls) == (failure == "rerank")
    assert captured_sessions and all(not session.in_transaction() for session in captured_sessions)
    assert engine.pool.checkedout() == before_pool
    assert index_state(corpus, [job.version_id]) == before


async def test_callers_cannot_mutate_the_expected_index_after_service_construction(corpus):
    job, expected = await prepare(corpus)
    original = deepcopy(expected)
    service = verified_service(corpus, expected)
    expected["fingerprint"] = "0" * 64
    expected["version_ids"].clear()
    result = await search(
        corpus, service, QueryProvider(profile=corpus["profile"]), job.version_id, "vector",
    )
    assert result["index_snapshot"] == original


async def test_caller_owned_snapshot_rejects_a_read_committed_transaction(corpus):
    job, _ = await prepare(corpus)
    snapshots = SupportIndexSnapshotService(
        corpus["sessions"], corpus["root"], profile=corpus["profile"],
    )
    with corpus["sessions"]() as session:
        session.connection(execution_options={"isolation_level": "READ COMMITTED"})
        with pytest.raises(ValueError, match="REPEATABLE READ"):
            snapshots.capture_in_session(session, corpus["owner"], [job.version_id])


async def test_mutating_the_callers_version_list_during_embedding_cannot_expand_retrieval(corpus):
    job, expected = await prepare(corpus)
    other = make_ready(corpus)
    await corpus["service"].index_versions(corpus["owner"], [other.version_id], Provider())
    versions = [job.version_id]
    provider = QueryProvider(profile=corpus["profile"])
    provider.on_embed = lambda texts: versions.append(other.version_id)
    result = await verified_service(corpus, expected).search_verified(
        corpus["owner"], QUERY, provider, scheme="vector", version_ids=versions, limit=10,
    )
    assert versions == [job.version_id, other.version_id]
    assert result["hits"] and all(hit["source_version_id"] == job.version_id for hit in result["hits"])
    assert result["index_snapshot"] == expected


async def test_embedding_cancellation_releases_the_read_only_transaction(corpus, monkeypatch):
    job, expected = await prepare(corpus)
    engine = corpus["sessions"].kw["bind"]
    checked_out = engine.pool.checkedout()
    sessions = []
    capture = SupportIndexSnapshotService.capture_in_session

    def observe(instance, session, *args, **kwargs):
        sessions.append(session)
        return capture(instance, session, *args, **kwargs)

    def cancel(texts):
        raise asyncio.CancelledError

    provider = QueryProvider(profile=corpus["profile"])
    provider.on_embed = cancel
    monkeypatch.setattr(SupportIndexSnapshotService, "capture_in_session", observe)
    with pytest.raises(asyncio.CancelledError):
        await search(corpus, verified_service(corpus, expected), provider, job.version_id)
    assert sessions and all(not session.in_transaction() for session in sessions)
    assert engine.pool.checkedout() == checked_out
