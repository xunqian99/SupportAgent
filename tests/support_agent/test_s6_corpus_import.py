"""B07-A4a: fetched bytes enter current Support storage, never a legacy corpus.

The fetcher below is an explicit offline adapter. PostgreSQL and ingestion are
real; these tests neither use the network nor call any model.
"""

import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import datetime
from pathlib import Path
from threading import Barrier

import pytest
from sqlalchemy import func, select

from techresearch.config import Settings
from techresearch.storage import (
    Source,
    SourceVersion,
    SupportArtifact,
    SupportChunk,
    SupportIngestionJob,
    SupportIngestionOutbox,
    SupportSource,
    SupportSourceVersion,
)
from techresearch.support.corpus_import import (
    SupportCorpusImporter,
    validate_corpus_manifest,
    write_import_record,
)
from techresearch.support.ingestion import IngestionService
from techresearch.support.parsers import ParseError
from techresearch.support.review import SupportReviewService, _fingerprint

URL = "https://docs.celeryq.dev/en/v5.5.3/userguide/workers.html"
RAW = "# Worker 手册\r\n\r\n核对😀队列、worker与 socket_timeout。\r\n".encode()


def manifest(*sources):
    return {
        "schema_version": "support-agent.source-manifest.v1",
        "source_count": len(sources) if sources else 1,
        "sources": list(sources) if sources else [{
            "source_id": "celery-workers", "source_type": "public_official_source",
            "component": "Celery", "version": "5.5.3", "url": URL,
            "fetched": True, "fetched_at": "2020-01-01T00:00:00+00:00",
            "content_sha256": "0" * 64, "snapshot_path": None,
            "license_or_attribution": "BSD-3-Clause",
        }],
    }


class OfflineWeb:
    def __init__(self, responses=None):
        self.responses = responses or {URL: (RAW, "text/markdown; charset=utf-8")}
        self.calls = []

    async def fetch(self, url):
        self.calls.append(url)
        value = self.responses[url]
        if isinstance(value, Exception):
            raise value
        return value


@pytest.fixture
def corpus(session_factory, users, tmp_path, support_sizing_counter):
    web = OfflineWeb()
    root = tmp_path / "corpus"
    return {
        "sessions": session_factory, "owner": users[0], "other": users[1],
        "root": root, "web": web,
        "importer": SupportCorpusImporter(
            session_factory, root, web, counter=support_sizing_counter,
        ),
    }


def assert_record(record, owner, source_manifest, status):
    assert record["schema_version"] == "support-corpus-import-v1"
    assert record["owner_id"] == owner and record["status"] == status
    assert record["manifest_fingerprint"] == _fingerprint(source_manifest)
    assert record["fingerprint"] == _fingerprint({
        key: value for key, value in record.items() if key != "fingerprint"
    })
    assert datetime.fromisoformat(record["fetched_at"]).tzinfo is not None
    assert len(record["sources"]) == len(source_manifest["sources"])
    for item, requested in zip(record["sources"], source_manifest["sources"], strict=True):
        assert item["alias"] == requested["source_id"]
        assert item["url"] == requested["url"]
        assert item["component"] == requested["component"]
        assert item["declared_version"] == requested["version"]
        assert item["attribution"] == requested["license_or_attribution"]
        assert datetime.fromisoformat(item["fetched_at"]).tzinfo is not None
    json.dumps(record, ensure_ascii=False, allow_nan=False)


def version_artifacts(case, version_id):
    with case["sessions"]() as session:
        return {row.kind: row for row in session.scalars(select(SupportArtifact).where(
            SupportArtifact.version_id == version_id,
        ))}


def artifact_state(case, version_id):
    return {kind: (
        row.id, row.path, row.sha256, row.byte_size, deepcopy(row.metadata_),
        Path(row.path).read_bytes(), Path(row.path).stat().st_mtime_ns,
    ) for kind, row in version_artifacts(case, version_id).items()}


@pytest.mark.parametrize("change", [
    lambda value: value.update(schema_version="legacy-manifest"),
    lambda value: value.update(source_count=2),
    lambda value: value.update(source_count=True),
    lambda value: value.update(sources=[]),
    lambda value: value["sources"][0].update(source_id=" "),
    lambda value: value["sources"][0].update(component=[]),
    lambda value: value["sources"][0].update(version=""),
    lambda value: value["sources"][0].update(license_or_attribution=None),
    lambda value: value["sources"][0].update(url="file:///private/manual"),
    lambda value: value["sources"][0].update(url="https://secret:password@docs.celeryq.dev/manual"),
    lambda value: (
        value["sources"].append(deepcopy(value["sources"][0])), value.update(source_count=2),
    ),
], ids=[
    "schema", "count", "boolean-count", "empty", "alias", "component", "version",
    "attribution", "non-http", "url-credentials", "duplicate-alias",
])
def test_manifest_rejects_invalid_complete_request(change):
    value = manifest()
    change(value)
    with pytest.raises(ValueError):
        validate_corpus_manifest(value)


def test_validation_retains_historical_manifest_without_mutating_it():
    value = manifest()
    before = deepcopy(value)
    validated = validate_corpus_manifest(value)
    assert validated == before and value == before
    validated["sources"][0]["component"] = "changed by caller"
    assert value == before


async def test_whole_manifest_preflight_precedes_any_fetch_or_storage(corpus):
    value = manifest()
    invalid = {**value["sources"][0], "source_id": "later", "version": ""}
    value["sources"].append(invalid)
    value["source_count"] = 2
    with pytest.raises(ValueError):
        await corpus["importer"].import_manifest(corpus["owner"], value)
    assert corpus["web"].calls == [] and not corpus["root"].exists()
    with corpus["sessions"]() as session:
        assert session.scalar(select(func.count()).select_from(SupportSource).where(
            SupportSource.owner_id == corpus["owner"],
        )) == 0


async def test_fresh_bytes_map_to_current_support_tables_and_keyword_only(corpus):
    value = manifest()
    before = deepcopy(value)
    with corpus["sessions"]() as session:
        legacy_counts = [session.scalar(select(func.count()).select_from(model)) for model in (Source, SourceVersion)]
    record = await corpus["importer"].import_manifest(corpus["owner"], value)
    assert_record(record, corpus["owner"], value, "completed")
    assert value == before and corpus["web"].calls == [URL]
    item = record["sources"][0]
    assert item["status"] == "ready" and item["raw_hash"] == hashlib.sha256(RAW).hexdigest()
    assert item["raw_hash"] != value["sources"][0]["content_sha256"]
    assert item["index_status"] == "keyword_ready"
    with corpus["sessions"]() as session:
        source = session.get(SupportSource, item["source_id"])
        version = session.get(SupportSourceVersion, item["source_version_id"])
        job = session.get(SupportIngestionJob, item["job_id"])
        parsed = session.get(SupportArtifact, item["parsed_artifact_id"])
        chunks = list(session.scalars(select(SupportChunk).where(SupportChunk.version_id == version.id)))
        assert source.owner_id == corpus["owner"] and source.uri == URL
        assert source.current_version_id == version.id == job.version_id == parsed.version_id
        assert job.source_id == source.id and job.status == "ready"
        assert version.raw_hash == item["raw_hash"] and version.content_hash == item["content_hash"]
        assert version.embedding_profile is None and version.index_status == "keyword_ready"
        assert chunks and all(chunk.embedding is None and chunk.terms is not None for chunk in chunks)
        document = json.loads(Path(parsed.path).read_text(encoding="utf-8"))
        assert hashlib.sha256(document["body"].encode()).hexdigest() == item["content_hash"]
        assert all(document["body"][chunk.start:chunk.end] == chunk.text for chunk in chunks)
        assert [session.scalar(select(func.count()).select_from(model)) for model in (Source, SourceVersion)] == legacy_counts
    assert Path(version_artifacts(corpus, item["source_version_id"])["original"].path).read_bytes() == RAW


async def test_every_rerun_fetches_but_ready_job_and_artifacts_are_immutable(corpus, monkeypatch):
    value = manifest()
    first = await corpus["importer"].import_manifest(corpus["owner"], value)
    original = first["sources"][0]
    state = artifact_state(corpus, original["source_version_id"])
    runs = []
    real_run = IngestionService.run

    def record_run(self, job_id):
        runs.append(job_id)
        return real_run(self, job_id)

    monkeypatch.setattr(IngestionService, "run", record_run)
    second = await corpus["importer"].import_manifest(corpus["owner"], value)
    assert_record(second, corpus["owner"], value, "completed")
    assert corpus["web"].calls == [URL, URL] and runs == []
    for key in ("source_id", "source_version_id", "job_id", "parsed_artifact_id", "raw_hash", "content_hash"):
        assert second["sources"][0][key] == original[key]
    assert artifact_state(corpus, original["source_version_id"]) == state


async def test_new_alias_same_uri_and_bytes_preserves_frozen_snapshot_identity(corpus):
    value = manifest()
    first = (await corpus["importer"].import_manifest(corpus["owner"], value))["sources"][0]
    review = SupportReviewService(corpus["sessions"], corpus["root"])
    frozen = review.capture_snapshot(corpus["owner"], [first["source_version_id"]])
    value["sources"][0]["source_id"] = "workers-new-legal-alias"

    second = (await corpus["importer"].import_manifest(corpus["owner"], value))["sources"][0]

    assert second["status"] == "ready" and second["alias"] != first["alias"]
    assert second["job_id"] != first["job_id"]
    assert second["source_version_id"] == first["source_version_id"]
    recaptured = review.capture_snapshot(corpus["owner"], [first["source_version_id"]])
    assert recaptured["fingerprint"] == frozen["fingerprint"]
    assert review.validate_snapshot(corpus["owner"], frozen) == frozen


async def test_new_version_and_alias_preserve_explicit_historical_snapshot(corpus):
    value = manifest()
    first = (await corpus["importer"].import_manifest(corpus["owner"], value))["sources"][0]
    review = SupportReviewService(corpus["sessions"], corpus["root"])
    frozen = review.capture_snapshot(corpus["owner"], [first["source_version_id"]])
    value["sources"][0]["source_id"] = "workers-updated-alias"
    corpus["web"].responses[URL] = (RAW + "\n新增版本要求检查 retry_policy。".encode(), "text/markdown")

    second = (await corpus["importer"].import_manifest(corpus["owner"], value))["sources"][0]

    assert second["status"] == "ready" and second["source_id"] == first["source_id"]
    assert second["source_version_id"] != first["source_version_id"]
    with corpus["sessions"]() as session:
        assert session.get(SupportSource, first["source_id"]).current_version_id == second["source_version_id"]
    assert review.validate_snapshot(corpus["owner"], frozen) == frozen
    assert review.capture_snapshot(corpus["owner"], [first["source_version_id"]])["fingerprint"] == frozen["fingerprint"]


@pytest.mark.parametrize("changed", ["url", "bytes", "alias", "media"], ids=str)
async def test_job_identity_includes_alias_url_media_and_actual_raw_hash(corpus, changed):
    value = manifest()
    first = (await corpus["importer"].import_manifest(corpus["owner"], value))["sources"][0]
    if changed == "url":
        value["sources"][0]["url"] = URL + "?edition=next"
        corpus["web"].responses[URL + "?edition=next"] = (RAW, "text/markdown")
    elif changed == "bytes":
        corpus["web"].responses[URL] = (RAW + "\n下一版说明。".encode(), "text/markdown")
    elif changed == "alias":
        value["sources"][0]["source_id"] = "workers-alias-two"
    else:
        corpus["web"].responses[URL] = (RAW, "text/plain")
    second = (await corpus["importer"].import_manifest(corpus["owner"], value))["sources"][0]
    with corpus["sessions"]() as session:
        jobs = list(session.scalars(select(SupportIngestionJob).where(
            SupportIngestionJob.owner_id == corpus["owner"],
        )))
    assert len(jobs) == 2 and len({job.idempotency_key for job in jobs}) == 2
    if changed != "media":
        assert second["status"] == "ready" and second["job_id"] != first["job_id"]
        if changed in {"url", "bytes"}:
            assert second["source_version_id"] != first["source_version_id"]


@pytest.mark.parametrize("initial_status", ["failed", "cancelled"])
async def test_incomplete_same_bytes_use_formal_retry_and_reuse_original(corpus, monkeypatch, initial_status):
    import techresearch.support.ingestion as module

    real_parse = module.parse_text
    monkeypatch.setattr(module, "parse_text", lambda *args, **kwargs: (_ for _ in ()).throw(
        ParseError("parser_unavailable", "private postgresql://secret:password@db/internal"),
    ))
    first_record = await corpus["importer"].import_manifest(corpus["owner"], manifest())
    assert first_record["status"] == "failed"
    assert "secret" not in json.dumps(first_record) and "password" not in json.dumps(first_record)
    with corpus["sessions"].begin() as session:
        old = session.scalar(select(SupportIngestionJob).where(SupportIngestionJob.owner_id == corpus["owner"]))
        old.status = initial_status
        old.cancel_requested = initial_status == "cancelled"
        old_id, version_id = old.id, old.version_id
    state = artifact_state(corpus, version_id)
    retries = []
    real_retry = IngestionService.retry

    def record_retry(self, owner_id, job_id):
        retries.append((owner_id, job_id))
        return real_retry(self, owner_id, job_id)

    monkeypatch.setattr(module, "parse_text", real_parse)
    monkeypatch.setattr(IngestionService, "retry", record_retry)
    second = await corpus["importer"].import_manifest(corpus["owner"], manifest())
    assert_record(second, corpus["owner"], manifest(), "completed")
    item = second["sources"][0]
    assert retries == [(corpus["owner"], old_id)]
    assert item["job_id"] != old_id and item["source_version_id"] == version_id
    assert artifact_state(corpus, version_id)["original"] == state["original"]
    with corpus["sessions"]() as session:
        assert session.scalar(select(SupportIngestionOutbox.event_type).where(
            SupportIngestionOutbox.job_id == item["job_id"],
        )) == "ingestion.retry"
        assert session.get(SupportIngestionJob, old_id).status == initial_status
    third = await corpus["importer"].import_manifest(corpus["owner"], manifest())
    assert third["sources"][0]["job_id"] == item["job_id"] and len(retries) == 1


async def test_partial_failures_continue_in_request_order_and_hide_internal_details(corpus):
    good, bad_fetch, bad_parse = (deepcopy(manifest()["sources"][0]) for _ in range(3))
    good["source_id"] = "good"
    bad_fetch.update(source_id="fetch-error", url=URL + "?fetch=bad")
    bad_parse.update(source_id="parse-error", url=URL + "?parse=bad")
    corpus["web"].responses[bad_fetch["url"]] = RuntimeError("postgresql://secret:password@db/private")
    corpus["web"].responses[bad_parse["url"]] = (b"\xff\xfe", "text/plain")
    value = manifest(bad_fetch, good, bad_parse)
    record = await corpus["importer"].import_manifest(corpus["owner"], value)
    assert_record(record, corpus["owner"], value, "partial")
    assert [item["status"] for item in record["sources"]] == ["failed", "ready", "failed"]
    assert corpus["web"].calls == [bad_fetch["url"], URL, bad_parse["url"]]
    for item in (record["sources"][0], record["sources"][2]):
        assert item["error_code"] and item["message"]
    assert "secret" not in json.dumps(record) and "password" not in json.dumps(record)


async def test_same_url_and_bytes_for_other_owner_cannot_reuse_first_owners_ids(corpus):
    first = (await corpus["importer"].import_manifest(corpus["owner"], manifest()))["sources"][0]
    second = (await corpus["importer"].import_manifest(corpus["other"], manifest()))["sources"][0]
    assert second["status"] == "ready"
    assert all(first[key] != second[key] for key in ("source_id", "source_version_id", "job_id", "parsed_artifact_id"))


def complete_record():
    value = {
        "schema_version": "support-corpus-import-v1", "owner_id": "owner",
        "manifest_fingerprint": "a" * 64, "fetched_at": "2026-11-24T00:00:00+00:00",
        "status": "failed", "sources": [],
    }
    return {**value, "fingerprint": _fingerprint(value)}


def test_writer_creates_complete_json_and_refuses_to_overwrite_existing_output(tmp_path):
    path = tmp_path / "records" / "import.json"
    record = complete_record()
    assert write_import_record(record, path) == path
    assert json.loads(path.read_text(encoding="utf-8")) == record
    before = path.read_bytes()
    with pytest.raises(FileExistsError):
        write_import_record(record, path)
    assert path.read_bytes() == before and list(path.parent.iterdir()) == [path]


def test_concurrent_writers_publish_once_without_partial_json(tmp_path):
    path = tmp_path / "race.json"
    barrier = Barrier(2)
    record = complete_record()

    def publish():
        barrier.wait(timeout=5)
        try:
            write_import_record(record, path)
            return "created"
        except FileExistsError:
            return "exists"

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(lambda _: publish(), range(2)))
    assert sorted(results) == ["created", "exists"]
    assert json.loads(path.read_text(encoding="utf-8")) == record
    assert list(tmp_path.iterdir()) == [path]


def test_default_official_allowlist_adds_only_redis_readthedocs_host():
    domains = Settings(_env_file=None).allowed_domains
    assert "redis.readthedocs.io" in domains
    assert "readthedocs.io" not in domains
