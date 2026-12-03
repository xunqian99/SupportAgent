"""L4d explicit-corpus indexing boundaries, before the verified implementation.

The provider is an explicit deterministic fixture. Real PostgreSQL protects
publication and preservation assertions; these tests never call Bailian.
"""

from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import event, select

from techresearch.storage import (
    SupportArtifact,
    SupportChunk,
    SupportSource,
    SupportSourceVersion,
    now,
)
from techresearch.support.indexing import IndexBuildError, SupportCorpusIndexService
from techresearch.support.ingestion import IngestionService

PROFILE = {"model": "test-embedding", "dimensions": 1024, "profile_version": "test-v1"}
PRIVATE_PROVIDER_DETAIL = "fixture-provider-private-body-Authorization-secret"


class Counter:
    tokenizer_id = "test-character-counter-v1"
    counting_method = "test-only-characters"

    def count(self, text):
        return len(text)


class Provider:
    def __init__(self, *, profile=None, fail_at=None, on_embed=None, value=0.25):
        self.embedding_profile = deepcopy(PROFILE if profile is None else profile)
        self.calls = []
        self.fail_at = fail_at
        self.on_embed = on_embed
        self.value = value

    async def embed(self, texts):
        self.calls.append(list(texts))
        if self.on_embed is not None:
            self.on_embed(texts)
        if self.fail_at is not None and len(self.calls) == self.fail_at:
            raise RuntimeError(PRIVATE_PROVIDER_DETAIL)
        return [[self.value + index * 0.01] * 1024 for index, _ in enumerate(texts)]


def make_ready(case, *, owner=None, raw=None):
    key = uuid4().hex
    job = case["ingestion"].create_job(
        owner or case["owner"], "self://l4d/" + key, "L4d source",
        raw if raw is not None else b"# Queue\n\nsocket_timeout and worker queue.\n\nA second observable paragraph.",
        "text/markdown", idempotency_key=key,
    )
    case["ingestion"].run(job.id)
    return job


def index_state(case, version_ids):
    """Only index state: concurrent input changes are kept separate."""
    with case["sessions"]() as session:
        versions = list(session.scalars(select(SupportSourceVersion).where(
            SupportSourceVersion.id.in_(version_ids),
        ).order_by(SupportSourceVersion.id)))
        chunks = list(session.scalars(select(SupportChunk).where(
            SupportChunk.version_id.in_(version_ids),
        ).order_by(SupportChunk.id)))
        return {
            "versions": {
                row.id: {
                    "status": row.index_status,
                    "profile": deepcopy(row.embedding_profile),
                    "indexed_chunk_count": row.indexed_chunk_count,
                }
                for row in versions
            },
            "chunks": {
                row.id: {
                    "vector": None if row.embedding is None else list(map(float, row.embedding)),
                    "terms": None if row.terms is None else str(row.terms),
                }
                for row in chunks
            },
        }


def ordered_jobs(case, count=2):
    return sorted((make_ready(case) for _ in range(count)), key=lambda job: job.version_id)


def failure_rows(error, version_ids):
    record = error.record
    assert record["version_ids"] == sorted(version_ids)
    assert [row["version_id"] for row in record["versions"]] == sorted(version_ids)
    assert PRIVATE_PROVIDER_DETAIL not in str(error)
    assert PRIVATE_PROVIDER_DETAIL not in json.dumps(record, ensure_ascii=False)
    return record["versions"]


@pytest.fixture
def corpus(session_factory, tmp_path, users):
    profile = deepcopy(PROFILE)
    return {
        "sessions": session_factory,
        "root": tmp_path,
        "owner": users[0],
        "other": users[1],
        "profile": profile,
        "ingestion": IngestionService(session_factory, tmp_path, counter=Counter()),
        "service": SupportCorpusIndexService(session_factory, tmp_path, profile=profile),
    }


@pytest.mark.parametrize("invalid", ["unparsed", "foreign", "deleted", "raw_file", "ordinal"])
async def test_invalid_last_version_causes_zero_provider_calls_and_writes(corpus, invalid):
    first, last = ordered_jobs(corpus)
    ids = [first.version_id, last.version_id]
    with corpus["sessions"].begin() as session:
        if invalid == "unparsed":
            session.get(SupportSourceVersion, last.version_id).status = "queued"
        elif invalid == "foreign":
            session.get(SupportSource, last.source_id).owner_id = corpus["other"]
        elif invalid == "deleted":
            session.get(SupportSource, last.source_id).deleted_at = now()
        elif invalid == "ordinal":
            chunk = session.scalar(select(SupportChunk).where(
                SupportChunk.version_id == last.version_id,
            ).order_by(SupportChunk.ordinal.desc()))
            chunk.ordinal += 2
        else:
            artifact = session.scalar(select(SupportArtifact).where(
                SupportArtifact.version_id == last.version_id,
                SupportArtifact.kind == "original",
            ))
            Path(artifact.path).write_bytes(b"changed after import")
    before = index_state(corpus, ids)
    provider = Provider()
    with pytest.raises(IndexBuildError):
        await corpus["service"].index_versions(corpus["owner"], ids, provider)
    assert provider.calls == []
    assert index_state(corpus, ids) == before


async def test_missing_last_version_preflight_has_no_calls_or_partial_publication(corpus):
    first = make_ready(corpus)
    ids = [first.version_id, "ffffffff-ffff-4fff-bfff-ffffffffffff"]
    before = index_state(corpus, [first.version_id])
    provider = Provider()
    with pytest.raises(IndexBuildError):
        await corpus["service"].index_versions(corpus["owner"], ids, provider)
    assert provider.calls == []
    assert index_state(corpus, [first.version_id]) == before


async def test_same_profile_complete_versions_reuse_without_new_provider_calls(corpus):
    jobs = ordered_jobs(corpus)
    ids = [job.version_id for job in jobs]
    initial = Provider()
    result = await corpus["service"].index_versions(corpus["owner"], list(reversed(ids)), initial)
    assert result["version_ids"] == ids
    assert [row["status"] for row in result["versions"]] == ["ready", "ready"]
    before = index_state(corpus, ids)
    reuse = Provider(value=0.75)
    result = await corpus["service"].index_versions(corpus["owner"], ids, reuse)
    assert [row["status"] for row in result["versions"]] == ["reused", "reused"]
    assert reuse.calls == []
    assert index_state(corpus, ids) == before


@pytest.mark.parametrize("damage", ["missing_vector", "wrong_count", "missing_terms", "stale_terms"])
async def test_incomplete_same_profile_ready_version_is_not_falsely_reused(corpus, damage):
    job = make_ready(corpus)
    ids = [job.version_id]
    await corpus["service"].index_versions(corpus["owner"], ids, Provider())
    original = index_state(corpus, ids)
    with corpus["sessions"].begin() as session:
        version = session.get(SupportSourceVersion, job.version_id)
        chunk = session.scalar(select(SupportChunk).where(SupportChunk.version_id == job.version_id))
        if damage == "missing_vector":
            chunk.embedding = None
        elif damage == "wrong_count":
            version.indexed_chunk_count += 1
        elif damage == "missing_terms":
            chunk.terms = None
        else:
            chunk.terms = "'wrong-lexical-profile':1"
    repair = Provider(value=0.75)
    result = await corpus["service"].index_versions(corpus["owner"], ids, repair)
    assert repair.calls
    assert result["versions"][0]["status"] == "ready"
    repaired = index_state(corpus, ids)
    assert repaired["versions"][job.version_id]["indexed_chunk_count"] == len(repaired["chunks"])
    assert all(row["vector"] is not None and row["terms"] is not None for row in repaired["chunks"].values())
    assert {key: row["terms"] for key, row in repaired["chunks"].items()} == {
        key: row["terms"] for key, row in original["chunks"].items()
    }


async def test_ready_version_with_ordinal_gap_is_rejected_before_paid_repair(corpus):
    job = make_ready(corpus)
    ids = [job.version_id]
    await corpus["service"].index_versions(corpus["owner"], ids, Provider())
    with corpus["sessions"].begin() as session:
        chunk = session.scalar(select(SupportChunk).where(
            SupportChunk.version_id == job.version_id,
        ).order_by(SupportChunk.ordinal.desc()))
        chunk.ordinal += 2
    before = index_state(corpus, ids)
    repair = Provider()
    with pytest.raises(IndexBuildError):
        await corpus["service"].index_versions(corpus["owner"], ids, repair)
    assert repair.calls == []
    assert index_state(corpus, ids) == before


@pytest.mark.parametrize("change", ["embedding_text", "text", "ordinal", "deleted", "parse_status"])
async def test_input_change_during_provider_call_rejects_without_publishing(corpus, change):
    job = make_ready(corpus)
    ids = [job.version_id]
    before = index_state(corpus, ids)

    def mutate(_texts):
        with corpus["sessions"].begin() as session:
            if change == "deleted":
                session.get(SupportSource, job.source_id).deleted_at = now()
            elif change == "parse_status":
                session.get(SupportSourceVersion, job.version_id).status = "failed"
            else:
                chunk = session.scalar(select(SupportChunk).where(
                    SupportChunk.version_id == job.version_id,
                ).order_by(SupportChunk.ordinal.desc()))
                if change == "ordinal":
                    chunk.ordinal += 2
                else:
                    setattr(chunk, change, getattr(chunk, change) + " changed during embed")

    provider = Provider(on_embed=mutate)
    with pytest.raises(IndexBuildError):
        await corpus["service"].index_versions(corpus["owner"], ids, provider)
    assert len(provider.calls) == 1
    assert index_state(corpus, ids) == before


async def test_new_profile_provider_failure_preserves_old_ready_index(corpus):
    job = make_ready(corpus)
    ids = [job.version_id]
    await corpus["service"].index_versions(corpus["owner"], ids, Provider())
    before = index_state(corpus, ids)
    replacement_profile = {**PROFILE, "model": "new-test-embedding", "profile_version": "test-v2"}
    replacement = SupportCorpusIndexService(corpus["sessions"], corpus["root"], profile=replacement_profile)
    provider = Provider(profile=replacement_profile, fail_at=1)
    with pytest.raises(IndexBuildError) as caught:
        await replacement.index_versions(corpus["owner"], ids, provider)
    assert index_state(corpus, ids) == before
    assert [row["status"] for row in failure_rows(caught.value, ids)] == ["failed"]


@pytest.mark.parametrize("change", ["embedding_text", "deleted"])
async def test_later_version_change_after_full_preflight_is_not_silently_rebound(corpus, change):
    first, later = ordered_jobs(corpus)
    ids = [first.version_id, later.version_id]

    def change_later(_texts):
        with corpus["sessions"].begin() as session:
            if change == "deleted":
                session.get(SupportSource, later.source_id).deleted_at = now()
            else:
                chunk = session.scalar(select(SupportChunk).where(
                    SupportChunk.version_id == later.version_id,
                ).order_by(SupportChunk.ordinal))
                chunk.embedding_text = "new context after preflight\n\n" + chunk.text

    provider = Provider(on_embed=change_later)
    with pytest.raises(IndexBuildError) as caught:
        await corpus["service"].index_versions(corpus["owner"], ids, provider)
    assert len(provider.calls) == 1
    assert [row["status"] for row in failure_rows(caught.value, ids)] == ["ready", "failed"]
    state = index_state(corpus, ids)
    assert state["versions"][first.version_id]["status"] == "ready"
    assert state["versions"][later.version_id]["status"] == "keyword_ready"
    with corpus["sessions"]() as session:
        assert all(chunk.embedding is None for chunk in session.scalars(select(SupportChunk).where(
            SupportChunk.version_id == later.version_id,
        )))


@pytest.mark.parametrize("fail_at", [1, 2])
async def test_first_failed_version_stops_later_calls_and_records_not_run(corpus, fail_at):
    jobs = ordered_jobs(corpus, count=3)
    ids = [job.version_id for job in jobs]
    provider = Provider(fail_at=fail_at)
    with pytest.raises(IndexBuildError) as caught:
        await corpus["service"].index_versions(corpus["owner"], ids, provider)
    assert len(provider.calls) == fail_at
    expected_statuses = ["ready"] * (fail_at - 1) + ["failed"] + ["not_run"] * (3 - fail_at)
    assert [row["status"] for row in failure_rows(caught.value, ids)] == expected_statuses
    saved = index_state(corpus, ids)
    for position, version_id in enumerate(ids):
        assert saved["versions"][version_id]["status"] == ("ready" if position < fail_at - 1 else "keyword_ready")
    retry = Provider()
    result = await corpus["service"].index_versions(corpus["owner"], ids, retry)
    assert [row["status"] for row in result["versions"]] == ["reused"] * (fail_at - 1) + ["ready"] * (4 - fail_at)
    assert len(retry.calls) == 4 - fail_at


async def test_mid_publication_database_failure_rolls_back_all_replacement_vectors(corpus):
    # Two real sections require two chunks under both saved chunking policies.
    job = make_ready(corpus, raw=b"# Queue\n\nsocket_timeout and worker queue.\n\n# Worker\n\nA second observable paragraph.")
    ids = [job.version_id]
    await corpus["service"].index_versions(corpus["owner"], ids, Provider())
    before = index_state(corpus, ids)
    assert len(before["chunks"]) >= 2
    replacement_profile = {**PROFILE, "model": "replacement-embedding", "profile_version": "test-v2"}
    replacement = SupportCorpusIndexService(corpus["sessions"], corpus["root"], profile=replacement_profile)
    engine = corpus["sessions"].kw["bind"]
    writes = 0

    def fail_second_update(_connection, _cursor, statement, _parameters, _context, _executemany):
        nonlocal writes
        if statement.lstrip().upper().startswith("UPDATE SUPPORT_CHUNKS") and "embedding" in statement:
            writes += 1
            if writes == 2:
                raise RuntimeError(PRIVATE_PROVIDER_DETAIL)

    event.listen(engine, "before_cursor_execute", fail_second_update)
    try:
        with pytest.raises(IndexBuildError) as caught:
            await replacement.index_versions(corpus["owner"], ids, Provider(profile=replacement_profile, value=0.75))
    finally:
        event.remove(engine, "before_cursor_execute", fail_second_update)
    assert writes == 2
    assert index_state(corpus, ids) == before
    assert [row["status"] for row in failure_rows(caught.value, ids)] == ["failed"]


@pytest.mark.parametrize("declaration", ["missing", "model", "dimensions", "profile_version"])
async def test_corpus_provider_profile_must_match_before_any_call(corpus, declaration):
    job = make_ready(corpus)
    ids = [job.version_id]
    before = index_state(corpus, ids)
    provider = Provider()
    if declaration == "missing":
        del provider.embedding_profile
    else:
        provider.embedding_profile[declaration] = 512 if declaration == "dimensions" else "other"
    with pytest.raises(IndexBuildError):
        await corpus["service"].index_versions(corpus["owner"], ids, provider)
    assert provider.calls == []
    assert index_state(corpus, ids) == before


@pytest.mark.parametrize("field,value", [
    ("model", ""), ("model", 1), ("dimensions", True), ("dimensions", 512),
    ("profile_version", ""), ("profile_version", None),
])
def test_corpus_profile_shape_is_validated_before_database_access(tmp_path, field, value):
    profile = {**PROFILE, field: value}

    def forbidden_sessions():
        pytest.fail("Invalid profile accessed the database")

    with pytest.raises((IndexBuildError, ValueError)):
        SupportCorpusIndexService(forbidden_sessions, tmp_path, profile=profile)
