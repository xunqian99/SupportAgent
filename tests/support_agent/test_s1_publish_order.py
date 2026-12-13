"""TC-DOC-02: publication, redelivery and recovery on isolated PostgreSQL."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier, Event

import pytest
from sqlalchemy import select

from techresearch.storage import (
    SupportArtifact,
    SupportChunk,
    SupportIngestionJob,
    SupportIngestionOutbox,
    SupportSourceVersion,
)
from techresearch.support import ingestion
from techresearch.support.ingestion import IngestionError, IngestionService


@pytest.fixture
def service(session_factory, tmp_path, support_sizing_counter):
    return IngestionService(session_factory, tmp_path, counter=support_sizing_counter)


def submit(service, owner, key, raw=b"worker queue"):
    return service.create_job(
        owner,
        "self://publish-order",
        "Manual",
        raw,
        "text/plain",
        idempotency_key=key,
    )


def test_late_success_keeps_newer_current_and_old_history(service, users, session_factory):
    owner, _ = users
    old = submit(service, owner, "old")
    new = submit(service, owner, "new", b"new settings")
    assert service.run(new.id).status == "ready"
    assert service.run(old.id).status == "ready"
    assert service.get_source(owner, old.source_id).current_version_id == new.version_id
    with session_factory() as session:
        assert session.get(SupportSourceVersion, old.version_id).index_status == "keyword_ready"
    assert service.run(new.id).status == "ready"
    assert service.get_job(owner, new.id).attempt == 1


def test_concurrent_retries_have_one_successor_and_outbox(service, users, session_factory):
    owner, _ = users
    old = submit(service, owner, "first")
    service.cancel(owner, old.id)
    together = Barrier(2, timeout=10)

    def retry():
        together.wait()
        return service.retry(owner, old.id)

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(retry) for _ in range(2)]
        first, second = [future.result(timeout=15) for future in futures]
    assert first.id == second.id != old.id
    assert service.run(first.id).status == "ready"
    assert service.retry(owner, old.id).id == first.id
    assert service.get_job(owner, old.id).status == "cancelled"
    with session_factory() as session:
        jobs = session.scalars(
            select(SupportIngestionJob.id).where(
                SupportIngestionJob.version_id == old.version_id,
            )
        ).all()
        assert set(jobs) == {old.id, first.id}
        assert session.scalars(
            select(SupportIngestionOutbox.job_id).where(
                SupportIngestionOutbox.job_id.in_(jobs),
                SupportIngestionOutbox.event_type == "ingestion.retry",
            )
        ).all() == [first.id]


@pytest.mark.parametrize(
    "damage", ["missing_row", "missing_file", "size", "content", "stored_hash"]
)
def test_corrupt_original_fails_without_publishing(service, users, session_factory, damage):
    owner, _ = users
    current = submit(service, owner, "old")
    service.run(current.id)
    raw = b"new settings"
    job = submit(service, owner, "new", raw)
    with session_factory.begin() as session:
        original = session.scalar(
            select(SupportArtifact).where(
                SupportArtifact.version_id == job.version_id,
                SupportArtifact.kind == "original",
            )
        )
        path = Path(original.path)
        if damage == "missing_row":
            session.delete(original)
        elif damage == "missing_file":
            path.unlink()
        elif damage == "size":
            original.byte_size += 1
        elif damage == "content":
            path.write_bytes(b"bad settings")
        else:
            original.sha256 = "0" * 64
    with pytest.raises(IngestionError) as exc:
        service.run(job.id)
    failed = service.get_job(owner, job.id)
    assert failed.status == failed.stage == "failed"
    assert failed.error_code == exc.value.code
    assert service.get_source(owner, job.source_id).current_version_id == current.version_id
    with session_factory() as session:
        version = session.get(SupportSourceVersion, job.version_id)
        assert version.status == "failed" and version.error_code == failed.error_code
        assert (
            session.scalar(select(SupportChunk).where(SupportChunk.version_id == version.id))
            is None
        )
    if damage == "content":
        path.write_bytes(raw)
        retry = service.retry(owner, failed.id)
        assert service.run(retry.id).status == "ready"
        with session_factory() as session:
            version = session.get(SupportSourceVersion, job.version_id)
            assert version.error_code is None and version.error_message is None
        assert service.get_job(owner, failed.id).status == "failed"


def test_same_version_may_finish_parsing_twice_but_publishes_once(
    service,
    users,
    session_factory,
    monkeypatch,
):
    owner, _ = users
    jobs = [submit(service, owner, key) for key in ("first", "second")]
    assert jobs[0].version_id == jobs[1].version_id
    parse = ingestion.parse_text
    together = Barrier(2, timeout=10)

    def synchronized_parse(*args):
        together.wait()
        return parse(*args)

    monkeypatch.setattr(ingestion, "parse_text", synchronized_parse)
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(service.run, job.id) for job in jobs]
        assert {future.result(timeout=15).status for future in futures} == {"ready", "deduplicated"}
    with session_factory() as session:
        assert session.scalars(
            select(SupportChunk.ordinal).where(
                SupportChunk.version_id == jobs[0].version_id,
            )
        ).all() == [0]


def test_cancel_during_parse_prevents_late_publication(service, users, monkeypatch):
    owner, _ = users
    job = submit(service, owner, "cancel")
    parse = ingestion.parse_text
    started, resume = Event(), Event()

    def pause(*args):
        started.set()
        assert resume.wait(10)
        return parse(*args)

    monkeypatch.setattr(ingestion, "parse_text", pause)
    with ThreadPoolExecutor(max_workers=2) as pool:
        running = pool.submit(service.run, job.id)
        try:
            assert started.wait(10)
            cancelled = pool.submit(service.cancel, owner, job.id)
            assert cancelled.result(timeout=3).status == "cancelled"
        finally:
            resume.set()
        with pytest.raises(IngestionError, match="取消"):
            running.result(timeout=10)
    assert service.get_source(owner, job.source_id).current_version_id is None
    assert service.get_job(owner, job.id).status == "cancelled"
