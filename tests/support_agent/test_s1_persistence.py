"""TC-S1-01/05/06: durable SupportAgent import persistence contracts."""

import hashlib
from pathlib import Path

import pytest
from sqlalchemy import func, select

from techresearch.storage import (
    SupportArtifact,
    SupportChunk,
    SupportIngestionJob,
    SupportSource,
    SupportSourceVersion,
)
from techresearch.support.ingestion import IngestionError, IngestionService


class CharacterCounter:
    tokenizer_id = "test-character-counter-v1"
    counting_method = "test-only-characters"

    def count(self, text):
        return len(text)


@pytest.fixture
def service(session_factory, tmp_path):
    return IngestionService(session_factory, tmp_path, counter=CharacterCounter())


def source_text():
    return b"# Queue\n\nworker timeout depends on socket_timeout.\n\n| parameter | default |\n| --- | --- |\n| socket_timeout | 3 |"


def test_create_job_stores_original_and_reuses_idempotency(service, session_factory, users):
    owner, _ = users
    raw = source_text()
    first = service.create_job(
        owner, "self://manual/queue", "Queue manual", raw, "text/markdown", idempotency_key="request-1"
    )
    second = service.create_job(
        owner, "self://manual/queue", "Queue manual", raw, "text/markdown", idempotency_key="request-1"
    )
    assert first.id == second.id
    assert first.version_id == second.version_id
    with session_factory() as session:
        assert session.scalar(select(func.count()).select_from(SupportIngestionJob).where(SupportIngestionJob.owner_id == owner)) == 1
        artifact = session.scalar(select(SupportArtifact).where(SupportArtifact.version_id == first.version_id))
        assert artifact.kind == "original"
        assert Path(artifact.path).read_bytes() == raw
        assert artifact.sha256 == hashlib.sha256(raw).hexdigest()
        assert Path(artifact.path).resolve().is_relative_to(service.data_root.resolve())


def test_artifact_path_does_not_duplicate_support_agent_root(service, session_factory, users):
    """TC-S1-01: the configured support root is used exactly once across containers."""
    owner, _ = users
    job = service.create_job(
        owner,
        "self://manual/path-contract",
        "Path contract",
        source_text(),
        "text/markdown",
        idempotency_key="path-contract",
    )
    with session_factory() as session:
        artifact = session.scalar(
            select(SupportArtifact).where(
                SupportArtifact.version_id == job.version_id,
                SupportArtifact.kind == "original",
            )
        )
    assert Path(artifact.path).resolve() == (
        service.data_root / owner / job.source_id / job.version_id / "original.bin"
    ).resolve()


def test_same_content_different_request_reuses_version_and_chunks(service, session_factory, users):
    owner, _ = users
    raw = source_text()
    first = service.create_job(owner, "self://manual/queue", "Queue", raw, "text/markdown", idempotency_key="a")
    service.run(first.id)
    second = service.create_job(owner, "self://manual/queue", "Queue", raw, "text/markdown", idempotency_key="b")
    assert second.version_id == first.version_id
    service.run(second.id)
    with session_factory() as session:
        source_versions = select(SupportSourceVersion.id).join(SupportSource).where(SupportSource.owner_id == owner)
        assert session.scalar(select(func.count()).select_from(SupportSourceVersion).where(SupportSourceVersion.id.in_(source_versions))) == 1
        assert session.scalar(select(func.count()).select_from(SupportChunk).where(SupportChunk.version_id.in_(source_versions))) > 0
        assert session.scalar(select(func.count()).select_from(SupportArtifact).where(SupportArtifact.kind == "parsed", SupportArtifact.version_id.in_(source_versions))) == 1
        statuses = set(session.scalars(select(SupportIngestionJob.status).where(SupportIngestionJob.owner_id == owner)))
        assert statuses == {"ready", "deduplicated"}


def test_processing_persists_source_ranges_and_parsed_artifact(service, session_factory, users):
    owner, _ = users
    raw = source_text()
    job = service.create_job(owner, "self://manual/queue", "Queue", raw, "text/markdown", idempotency_key="ranges")
    result = service.run(job.id)
    assert result.status == "ready"
    with session_factory() as session:
        chunks = list(session.scalars(select(SupportChunk).where(SupportChunk.version_id == job.version_id).order_by(SupportChunk.ordinal)))
        parsed = session.scalar(select(SupportArtifact).where(SupportArtifact.version_id == job.version_id, SupportArtifact.kind == "parsed"))
        assert parsed is not None
        assert parsed.media_type == "application/json"
        assert Path(parsed.path).is_file()
        body = Path(parsed.path).read_text(encoding="utf-8")
        assert '"parser_profile"' in body
        assert chunks
        parsed_body = __import__("json").loads(Path(parsed.path).read_text(encoding="utf-8"))["body"]
        for chunk in chunks:
            assert chunk.text == parsed_body[chunk.start:chunk.end]
            assert chunk.end > chunk.start
            assert chunk.metadata_["tokenizer_id"] == "test-character-counter-v1"


def test_ready_version_separates_raw_hash_from_normalized_content_hash(service, session_factory, users):
    """TC-S1-06: raw bytes and normalized parsed content have independent identities."""
    owner, _ = users
    raw = b"# Queue\r\n\r\nworker timeout depends on socket_timeout.\r\n"
    job = service.create_job(
        owner, "self://manual/hash-semantics", "Queue", raw, "text/markdown", idempotency_key="hashes"
    )
    service.run(job.id)

    with session_factory() as session:
        version = session.get(SupportSourceVersion, job.version_id)
        assert version is not None
        assert version.raw_hash == hashlib.sha256(raw).hexdigest()
        assert version.content_hash == hashlib.sha256(b"Queue\n\nworker timeout depends on socket_timeout.").hexdigest()
        assert version.content_hash != version.raw_hash


def test_normalized_content_collision_fails_new_version_without_replacing_current(
    service, session_factory, users
):
    """TC-S1-06: equivalent normalized content never silently overwrites a version."""
    owner, _ = users
    first_raw = b"worker timeout depends on socket_timeout.\r\n"
    second_raw = b"worker timeout depends on socket_timeout.\n\n"
    first = service.create_job(
        owner, "self://manual/collision", "Queue", first_raw, "text/plain", idempotency_key="collision-a"
    )
    service.run(first.id)
    second = service.create_job(
        owner, "self://manual/collision", "Queue", second_raw, "text/plain", idempotency_key="collision-b"
    )

    with pytest.raises(IngestionError) as error:
        service.run(second.id)
    assert error.value.code == "normalized_content_conflict"
    assert service.get_source(owner, first.source_id).current_version_id == first.version_id
    assert service.get_job(owner, second.id).status == "failed"


def test_failed_new_version_does_not_replace_ready_current(service, session_factory, users):
    owner, _ = users
    good = service.create_job(owner, "self://manual/queue", "Queue", source_text(), "text/markdown", idempotency_key="good")
    service.run(good.id)
    bad = service.create_job(owner, "self://manual/queue", "Queue", b"\xff\xfe", "text/markdown", idempotency_key="bad")
    with pytest.raises(IngestionError) as error:
        service.run(bad.id)
    assert error.value.code == "invalid_encoding"
    current = service.get_source(owner, good.source_id)
    assert current.current_version_id == good.version_id
    failed = service.get_job(owner, bad.id)
    assert failed.status == "failed"
    with session_factory() as session:
        assert session.scalar(select(SupportChunk).where(SupportChunk.version_id == bad.version_id)) is None


def test_cancel_is_idempotent_and_retry_has_new_attempt(service, users):
    owner, _ = users
    job = service.create_job(owner, "self://manual/cancel", "Cancel", source_text(), "text/markdown", idempotency_key="cancel")
    cancelled = service.cancel(owner, job.id)
    assert cancelled.status == "cancelled"
    assert service.cancel(owner, job.id).status == "cancelled"
    with pytest.raises(IngestionError) as error:
        service.run(job.id)
    assert error.value.code == "cancelled"
    retried = service.retry(owner, job.id)
    assert retried.id != job.id and retried.version_id == job.version_id and retried.status == "queued"


def test_range_reads_are_bounded_and_owner_scoped(service, users):
    owner, other = users
    raw = source_text()
    job = service.create_job(owner, "self://manual/range", "Range", raw, "text/markdown", idempotency_key="range")
    assert service.read_original(owner, job.source_id, job.version_id, 2, 8) == raw[2:8]
    with pytest.raises(IngestionError) as error:
        service.read_original(owner, job.source_id, job.version_id, -1, 4)
    assert error.value.code == "invalid_range"
    with pytest.raises(IngestionError) as error:
        service.read_original(owner, job.source_id, job.version_id, 0, len(raw) + 1)
    assert error.value.code == "invalid_range"
    with pytest.raises(IngestionError) as error:
        service.get_job(other, job.id)
    assert error.value.code == "not_found"
    with pytest.raises(IngestionError) as error:
        service.cancel(other, job.id)
    assert error.value.code == "not_found"


def test_source_uri_and_media_type_are_validated(service, users):
    owner, _ = users
    with pytest.raises(IngestionError) as error:
        service.create_job(owner, "", "Title", source_text(), "text/markdown", idempotency_key="bad-uri")
    assert error.value.code == "invalid_input"
    with pytest.raises(IngestionError) as error:
        service.create_job(owner, "self://manual/bad", "Title", source_text(), "application/octet-stream", idempotency_key="bad-type")
    assert error.value.code == "unsupported_media_type"
