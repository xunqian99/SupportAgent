"""Current index snapshots read actual PostgreSQL vector and tsvector values."""

from copy import deepcopy

import pytest
from sqlalchemy import select

from techresearch.storage import SupportChunk, SupportSource
from techresearch.support.index_snapshot import IndexSnapshotError, SupportIndexSnapshotService

from .test_s2_index_build import Provider, make_ready
from .test_s2_index_build import corpus as corpus


def snapshot_service(case):
    return SupportIndexSnapshotService(case["sessions"], case["root"], profile=case["profile"])


async def test_keyword_ready_cannot_be_frozen_as_a_complete_vector_index(corpus):
    job = make_ready(corpus)
    with pytest.raises(IndexSnapshotError):
        snapshot_service(corpus).capture(corpus["owner"], [job.version_id])


async def test_index_snapshot_reads_same_profile_complete_actual_persisted_index(corpus):
    job = make_ready(corpus)
    ids = [job.version_id]
    result = await corpus["service"].index_versions(corpus["owner"], ids, Provider())
    service = snapshot_service(corpus)
    snap = service.capture(corpus["owner"], ids)
    assert result["index_snapshot"] == snap
    assert snap["embedding_profile"] == corpus["profile"]
    assert snap["versions"][0]["chunk_count"] > 0
    assert service.validate(corpus["owner"], snap) == snap
    assert snap == deepcopy(snap)


@pytest.mark.parametrize("field", ["embedding", "terms"])
async def test_same_profile_vector_or_terms_change_invalidates_saved_index(corpus, field):
    job = make_ready(corpus)
    ids = [job.version_id]
    await corpus["service"].index_versions(corpus["owner"], ids, Provider())
    service = snapshot_service(corpus)
    snap = service.capture(corpus["owner"], ids)
    with corpus["sessions"].begin() as session:
        chunk = session.scalar(select(SupportChunk).where(SupportChunk.version_id == job.version_id))
        setattr(chunk, field, [0.75] * 1024 if field == "embedding" else "'changed':1")
    with pytest.raises(IndexSnapshotError):
        service.validate(corpus["owner"], snap)


async def test_index_snapshot_foreign_owner_cannot_obtain_source_metadata(corpus):
    job = make_ready(corpus)
    await corpus["service"].index_versions(corpus["owner"], [job.version_id], Provider())
    with pytest.raises(IndexSnapshotError):
        snapshot_service(corpus).capture(corpus["other"], [job.version_id])


async def test_snapshot_keeps_one_database_view_across_concurrent_vector_commit(corpus, monkeypatch):
    job = make_ready(corpus)
    ids = [job.version_id]
    await corpus["service"].index_versions(corpus["owner"], ids, Provider())
    service = snapshot_service(corpus)
    before = service.capture(corpus["owner"], ids)
    original_capture = service.review.capture_in_session

    def capture_then_change(session, owner_id, version_ids):
        captured = original_capture(session, owner_id, version_ids)
        with corpus["sessions"].begin() as concurrent:
            chunk = concurrent.scalar(select(SupportChunk).where(SupportChunk.version_id == job.version_id))
            chunk.embedding = [0.875] * 1024
        return captured

    with monkeypatch.context() as context:
        context.setattr(service.review, "capture_in_session", capture_then_change)
        during = service.capture(corpus["owner"], ids)
    assert during == before
    assert service.capture(corpus["owner"], ids) != before


async def test_bundle_contains_full_source_and_index_from_the_same_view(corpus, monkeypatch):
    job = make_ready(corpus)
    ids = [job.version_id]
    built = await corpus["service"].index_versions(corpus["owner"], ids, Provider())
    service = snapshot_service(corpus)
    original_capture = service.review.capture_in_session

    def capture_then_change(session, owner_id, version_ids):
        captured = original_capture(session, owner_id, version_ids)
        with corpus["sessions"].begin() as concurrent:
            source = concurrent.get(SupportSource, job.source_id)
            source.title = "changed concurrently after source view"
            chunk = concurrent.scalar(select(SupportChunk).where(SupportChunk.version_id == job.version_id))
            chunk.embedding = [0.875] * 1024
        return captured

    with monkeypatch.context() as context:
        context.setattr(service.review, "capture_in_session", capture_then_change)
        bundle = service.capture_bundle(corpus["owner"], ids)
    assert bundle["index_snapshot"] == built["index_snapshot"]
    assert bundle["snapshot"]["fingerprint"] == bundle["index_snapshot"]["corpus_snapshot_fingerprint"]
    assert bundle["snapshot"]["version_ids"] == ids
    after = service.capture_bundle(corpus["owner"], ids)
    assert after["index_snapshot"] != bundle["index_snapshot"]
    assert after["snapshot"]["versions"][0]["title"] == "changed concurrently after source view"


async def test_bundle_can_include_per_chunk_witness_without_changing_default_shape(corpus):
    from techresearch.support.index_witness import validate_index_witness

    job = make_ready(corpus)
    ids = [job.version_id]
    await corpus["service"].index_versions(corpus["owner"], ids, Provider())
    service = snapshot_service(corpus)
    ordinary = service.capture_bundle(corpus["owner"], ids)
    witnessed = service.capture_bundle(corpus["owner"], ids, include_witness=True)
    assert set(ordinary) == {"snapshot", "index_snapshot"}
    assert set(witnessed) == {"snapshot", "index_snapshot", "index_witness"}
    assert witnessed["snapshot"] == ordinary["snapshot"]
    assert witnessed["index_snapshot"] == ordinary["index_snapshot"]
    assert validate_index_witness(
        witnessed["index_witness"], witnessed["snapshot"], witnessed["index_snapshot"],
    ) == witnessed["index_witness"]
    assert len(witnessed["index_witness"]["versions"][0]["chunks"]) == ordinary["index_snapshot"]["versions"][0]["chunk_count"]


@pytest.mark.parametrize("changed", ["title", "embedding", "terms"])
async def test_witness_source_and_index_share_old_rr_view_after_real_concurrent_commit(corpus, monkeypatch, changed):
    from techresearch.support.index_witness import validate_index_witness

    job = make_ready(corpus)
    ids = [job.version_id]
    await corpus["service"].index_versions(corpus["owner"], ids, Provider())
    service = snapshot_service(corpus)
    before = service.capture_bundle(corpus["owner"], ids, include_witness=True)
    original_capture = service.review.capture_in_session

    def capture_then_change(session, owner_id, version_ids):
        captured = original_capture(session, owner_id, version_ids)
        with corpus["sessions"].begin() as concurrent:
            if changed == "title":
                source = concurrent.get(SupportSource, job.source_id)
                source.title = "witness source title changed after RR began"
            else:
                chunk = concurrent.scalar(select(SupportChunk).where(
                    SupportChunk.version_id == job.version_id,
                ).order_by(SupportChunk.ordinal))
                setattr(chunk, changed, [0.875] * 1024 if changed == "embedding" else "'changed':1")
        return captured

    with monkeypatch.context() as context:
        context.setattr(service.review, "capture_in_session", capture_then_change)
        during = service.capture_bundle(corpus["owner"], ids, include_witness=True)
    assert during == before
    assert validate_index_witness(
        during["index_witness"], during["snapshot"], during["index_snapshot"],
    ) == during["index_witness"]
    if changed == "terms":
        with pytest.raises(IndexSnapshotError):
            service.capture_bundle(corpus["owner"], ids, include_witness=True)
    else:
        after = service.capture_bundle(corpus["owner"], ids, include_witness=True)
        assert after != before
        assert validate_index_witness(
            after["index_witness"], after["snapshot"], after["index_snapshot"],
        ) == after["index_witness"]
