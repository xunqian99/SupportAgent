"""L4c: local manuals enter current Support storage after complete preflight.

TC-S1-01/02/04/05/06, TC-S2-03/04/06 and TC-S6-01. PostgreSQL,
the parser and chunk persistence are real; sizing is an explicit test adapter.
These cases do not call a model, acquire official documents or sign a review.
"""

import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import datetime
from pathlib import Path
from threading import Barrier
from uuid import uuid4

import pytest
from sqlalchemy import event, func, select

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
from techresearch.support.ingestion import IngestionService
from techresearch.support.local_corpus import (
    SupportLocalCorpusImporter,
    validate_local_manifest,
    write_local_import_record,
)
from techresearch.support.parsers import ParseError
from techresearch.support.review import SupportReviewService, _fingerprint

MANIFEST_SCHEMA = "support-local-corpus-manifest-v1"
IMPORT_SCHEMA = "support-local-corpus-import-v1"
CODE = b"def process():\n    return True\n"
RAW = (
    "# 任务身份与生命周期\r\n\r\n"
    "按任务编号核对接受、处理与结果😀。\r\n\r\n"
    "| 字段 | 含义 |\r\n| --- | --- |\r\n| request_id | 请求身份 |\r\n\r\n"
    "```python\r\nresult = \"原文🙂\"\r\n```\r\n"
).encode()


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def source(alias="task-lifecycle", *, raw=RAW, **changes):
    return {
        "source_id": alias, "source_type": "project_manual", "component": "SupportLab",
        "version": "manual-1", "uri": "support-manual://supportlab/" + alias,
        "title": "任务身份与生命周期", "path": alias + ".md", "media_type": "text/markdown",
        "license_or_attribution": "Project-authored documentation",
        "raw_sha256": digest(raw), "byte_size": len(raw),
        "code_references": [{"path": "src/a.py", "sha256": digest(CODE)}],
        **changes,
    }


def manifest(*sources):
    items = list(sources) if sources else [source()]
    return {"schema_version": MANIFEST_SCHEMA, "source_count": len(items), "sources": items}


@pytest.fixture
def local(session_factory, users, tmp_path, support_sizing_counter):
    manual_root, code_root = tmp_path / "manuals", tmp_path / "project"
    manual_root.mkdir()
    (code_root / "src").mkdir(parents=True)
    (code_root / "src/a.py").write_bytes(CODE)
    (manual_root / "task-lifecycle.md").write_bytes(RAW)
    data_root = tmp_path / "saved-support-data"
    return {
        "sessions": session_factory, "owner": users[0], "other": users[1],
        "manual_root": manual_root, "code_root": code_root, "root": data_root,
        "counter": support_sizing_counter,
        "importer": SupportLocalCorpusImporter(
            session_factory, data_root, manual_root, code_root,
            counter=support_sizing_counter,
        ),
    }


def add_manual(case, alias, raw=RAW, **changes):
    entry = source(alias, raw=raw, **changes)
    (case["manual_root"] / entry["path"]).write_bytes(raw)
    return entry


def artifacts(case, version_id):
    with case["sessions"]() as session:
        return {row.kind: row for row in session.scalars(select(SupportArtifact).where(
            SupportArtifact.version_id == version_id,
        ))}


def artifact_state(case, version_id):
    return {kind: (
        row.id, row.path, row.sha256, row.byte_size, deepcopy(row.metadata_),
        Path(row.path).read_bytes(), Path(row.path).stat().st_mtime_ns,
    ) for kind, row in artifacts(case, version_id).items()}


def assert_record(record, case, requested, *, status="completed"):
    assert set(record) == {
        "schema_version", "owner_id", "manifest_fingerprint", "imported_at",
        "status", "sources", "fingerprint",
    }
    assert record["schema_version"] == IMPORT_SCHEMA
    assert record["owner_id"] == case["owner"] and record["status"] == status
    assert record["manifest_fingerprint"] == _fingerprint(requested)
    assert record["fingerprint"] == _fingerprint({k: v for k, v in record.items() if k != "fingerprint"})
    assert datetime.fromisoformat(record["imported_at"]).utcoffset() is not None
    assert len(record["sources"]) == len(requested["sources"])
    for saved, selected in zip(record["sources"], requested["sources"], strict=True):
        assert saved["alias"] == selected["source_id"] and saved["uri"] == selected["uri"]
        assert saved["component"] == selected["component"]
        assert saved["declared_version"] == selected["version"]
        assert saved["title"] == selected["title"]
        assert saved["attribution"] == selected["license_or_attribution"]
        assert saved["code_references"] == selected["code_references"]
        assert datetime.fromisoformat(saved["imported_at"]).utcoffset() is not None
        assert "url" not in saved and "fetched_at" not in saved
    encoded = json.dumps(record, ensure_ascii=False, allow_nan=False)
    assert str(case["manual_root"]) not in encoded and str(case["code_root"]) not in encoded


def test_local_manifest_is_a_detached_exact_json_copy():
    given = manifest()
    before = deepcopy(given)
    actual = validate_local_manifest(given)
    assert actual == before and given == before
    actual["sources"][0]["code_references"][0]["sha256"] = "0" * 64
    assert given == before


@pytest.mark.parametrize("path", ["src/a:b.py", "src/a" + chr(0) + "b.py", "src/a" + chr(10) + "b.py"])
def test_code_reference_rejects_alternate_stream_and_control_character_paths(path):
    value = manifest()
    value["sources"][0]["code_references"][0]["path"] = path
    with pytest.raises(ValueError):
        validate_local_manifest(value)


def test_code_reference_container_is_a_json_list_without_implicit_coercion():
    value = manifest()
    value["sources"][0]["code_references"] = tuple(value["sources"][0]["code_references"])
    with pytest.raises(ValueError):
        validate_local_manifest(value)


def test_manifest_metadata_must_be_encodable_utf8_before_files_are_read():
    value = manifest()
    value["sources"][0]["title"] = chr(0xD800)
    with pytest.raises(ValueError):
        validate_local_manifest(value)


@pytest.mark.parametrize("field,separator", [
    ("title", chr(0x85)), ("component", chr(0x2028)), ("version", chr(0x2029)),
    ("license_or_attribution", chr(0x85)), ("title", chr(0x2028)), ("title", chr(0x2029)),
])
def test_single_line_metadata_rejects_unicode_line_separators(field, separator):
    value = manifest()
    value["sources"][0][field] = "第一行" + separator + "第二行"
    with pytest.raises(ValueError):
        validate_local_manifest(value)


@pytest.mark.parametrize("change", [
    lambda m: m.update(schema_version="support-agent.source-manifest.v1"),
    lambda m: m.update(extra="undeclared"),
    lambda m: m.update(source_count=True),
    lambda m: m.update(source_count=2),
    lambda m: m.update(sources=[]),
    lambda m: m["sources"][0].update(source_id="Private-Alias"),
    lambda m: m["sources"][0].update(source_id="1task"),
    lambda m: m["sources"][0].update(source_type="public_official_source"),
    lambda m: m["sources"][0].update(uri="https://example.invalid/manual"),
    lambda m: m["sources"][0].update(uri="support-manual://other/task-lifecycle"),
    lambda m: m["sources"][0].update(uri="support-manual://supportlab/other"),
    lambda m: m["sources"][0].update(title=" title"),
    lambda m: m["sources"][0].update(title="x" * 201),
    lambda m: m["sources"][0].update(component=""),
    lambda m: m["sources"][0].update(version="manual-1\nprivate"),
    lambda m: m["sources"][0].update(license_or_attribution="attribution "),
    lambda m: m["sources"][0].update(media_type="text/html"),
    lambda m: m["sources"][0].update(raw_sha256="A" * 64),
    lambda m: m["sources"][0].update(byte_size=True),
    lambda m: m["sources"][0].update(byte_size=1.0),
    lambda m: m["sources"][0].update(byte_size=0),
    lambda m: m["sources"][0].update(byte_size=256 * 1024 + 1),
    lambda m: m["sources"][0].update(private="not-a-source-field"),
    lambda m: m["sources"][0].update(code_references=[]),
    lambda m: m["sources"][0]["code_references"][0].update(sha256="not-a-hash"),
    lambda m: m["sources"][0]["code_references"][0].update(extra="not-a-reference-field"),
], ids=[
    "official-schema", "unknown-top-field", "boolean-count", "wrong-count", "empty",
    "uppercase-alias", "numeric-prefix", "official-source-kind", "http-uri", "wrong-uri-host",
    "wrong-uri-alias", "trimmed-title", "long-title", "empty-component", "multiline-version",
    "trimmed-attribution", "non-markdown", "uppercase-hash", "boolean-size", "float-size",
    "empty-size", "oversized", "unknown-source-field", "missing-code-ref", "invalid-code-hash",
    "unknown-code-field",
])
def test_invalid_complete_manifest_is_rejected_before_file_or_database_access(change):
    value = manifest()
    change(value)
    with pytest.raises(ValueError):
        validate_local_manifest(value)


@pytest.mark.parametrize("path", ["../manual.md", "sub/manual.md", "sub\\manual.md", "/manual.md", "C:/manual.md", "manual.txt"])
def test_manual_file_must_be_a_neutral_markdown_leaf(path):
    with pytest.raises(ValueError):
        validate_local_manifest(manifest(source(path=path)))


@pytest.mark.parametrize("path", ["../src/a.py", "src/../a.py", "src//a.py", "src/./a.py", "src\\a.py", "/src/a.py", "data/a.py", "src/a.md"])
def test_code_reference_cannot_escape_or_change_its_source_file_kind(path):
    value = manifest()
    value["sources"][0]["code_references"][0]["path"] = path
    with pytest.raises(ValueError):
        validate_local_manifest(value)


@pytest.mark.parametrize("duplicate", ["source_id", "path", "uri", "code_reference"])
def test_duplicate_source_or_reference_identities_are_rejected(duplicate):
    first, second = source(), source("worker-consumption")
    if duplicate == "code_reference":
        first["code_references"] *= 2
        value = manifest(first)
    else:
        second[duplicate] = first[duplicate]
        value = manifest(first, second)
    with pytest.raises(ValueError):
        validate_local_manifest(value)


def test_manifest_count_and_exact_size_boundaries_are_supported():
    values = [source(f"manual-{n}") for n in range(32)]
    values[0]["byte_size"] = 256 * 1024
    values[0]["code_references"] = [{"path": f"src/a{n}.py", "sha256": digest(CODE)} for n in range(12)]
    actual = validate_local_manifest(manifest(*values))
    assert len(actual["sources"]) == 32 and actual["sources"][0]["byte_size"] == 256 * 1024
    with pytest.raises(ValueError):
        validate_local_manifest(manifest(*values, source("manual-32")))
    values[0]["code_references"].append({"path": "src/extra.py", "sha256": digest(CODE)})
    with pytest.raises(ValueError):
        validate_local_manifest(manifest(*values))


@pytest.mark.parametrize("broken", [
    "missing-manual", "manual-hash", "manual-size", "missing-code", "code-hash",
    "invalid-utf8", "blank-text", "manual-is-directory", "code-is-directory",
])
def test_last_bad_file_fails_the_whole_preflight_without_sql_or_artifacts(local, broken):
    # Given a valid first source and a bad final file, Then the first is not imported.
    first, second = source(), add_manual(local, "worker-consumption")
    second["code_references"] = [{"path": "src/second.py", "sha256": digest(CODE)}]
    manual_path = local["manual_root"] / second["path"]
    code_path = local["code_root"] / "src/second.py"
    code_path.write_bytes(CODE)
    if broken == "missing-manual":
        manual_path.unlink()
    elif broken == "manual-hash":
        second["raw_sha256"] = "0" * 64
    elif broken == "manual-size":
        second["byte_size"] += 1
    elif broken == "missing-code":
        code_path.unlink()
    elif broken == "code-hash":
        second["code_references"][0]["sha256"] = "0" * 64
    elif broken in {"invalid-utf8", "blank-text"}:
        raw = b"\xff\xfe" if broken == "invalid-utf8" else b" \r\n\t"
        manual_path.write_bytes(raw)
        second.update(raw_sha256=digest(raw), byte_size=len(raw))
    elif broken == "manual-is-directory":
        manual_path.unlink()
        manual_path.mkdir()
    else:
        code_path.unlink()
        code_path.mkdir()
    statements = []
    engine = local["sessions"].kw["bind"]

    def capture(_conn, _cursor, statement, _parameters, _context, _many):
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", capture)
    try:
        with pytest.raises(ValueError):
            local["importer"].import_manifest(local["owner"], manifest(first, second))
    finally:
        event.remove(engine, "before_cursor_execute", capture)
    assert statements == [] and not local["root"].exists()
    with local["sessions"]() as session:
        assert session.scalar(select(func.count()).select_from(SupportSource).where(
            SupportSource.owner_id == local["owner"],
        )) == 0


@pytest.mark.parametrize("location", ["manual", "code", "code-parent"])
def test_visible_links_are_rejected_even_when_their_target_is_inside_the_trusted_root(local, location):
    value = manifest()
    try:
        if location == "manual":
            path = local["manual_root"] / "task-lifecycle.md"
            target = local["manual_root"] / "actual.md"
            target.write_bytes(RAW)
            path.unlink()
            path.symlink_to(target)
        elif location == "code":
            path = local["code_root"] / "src/a.py"
            target = local["code_root"] / "src/actual.py"
            target.write_bytes(CODE)
            path.unlink()
            path.symlink_to(target)
        else:
            target = local["code_root"] / "actual-src"
            target.mkdir()
            (target / "a.py").write_bytes(CODE)
            (local["code_root"] / "src/linked").symlink_to(target, target_is_directory=True)
            value["sources"][0]["code_references"][0]["path"] = "src/linked/a.py"
    except OSError:
        pytest.skip("Native symlink creation is not available to this test process")
    with pytest.raises(ValueError):
        local["importer"].import_manifest(local["owner"], value)
    assert not local["root"].exists()


def test_verified_bytes_are_retained_when_later_input_changes_during_database_work(local):
    second = add_manual(local, "worker-consumption", RAW + "\n第二份既定资料。".encode())
    requested = manifest(source(), second)
    original_second = (local["manual_root"] / second["path"]).read_bytes()
    changed = []
    engine = local["sessions"].kw["bind"]

    def replace_after_preflight(_conn, _cursor, _statement, _parameters, _context, _many):
        if not changed:
            changed.append(True)
            (local["manual_root"] / second["path"]).write_bytes(b"# changed after preflight\n")

    event.listen(engine, "before_cursor_execute", replace_after_preflight)
    try:
        record = local["importer"].import_manifest(local["owner"], requested)
    finally:
        event.remove(engine, "before_cursor_execute", replace_after_preflight)
    assert changed and record["status"] == "completed"
    saved = record["sources"][1]
    assert saved["raw_hash"] == digest(original_second)
    assert Path(artifacts(local, saved["source_version_id"])["original"].path).read_bytes() == original_second


def test_actual_markdown_and_unicode_positions_enter_only_current_support_storage(local):
    requested = manifest()
    before = deepcopy(requested)
    with local["sessions"]() as session:
        legacy = [session.scalar(select(func.count()).select_from(model)) for model in (Source, SourceVersion)]
    record = local["importer"].import_manifest(local["owner"], requested)
    assert_record(record, local, requested)
    assert requested == before
    item = record["sources"][0]
    assert item["status"] == "ready" and item["raw_hash"] == digest(RAW)
    assert item["index_status"] == "keyword_ready" and item["media_type"] == "text/markdown"
    with local["sessions"]() as session:
        saved_source = session.get(SupportSource, item["source_id"])
        version = session.get(SupportSourceVersion, item["source_version_id"])
        job = session.get(SupportIngestionJob, item["job_id"])
        parsed = session.get(SupportArtifact, item["parsed_artifact_id"])
        chunks = list(session.scalars(select(SupportChunk).where(SupportChunk.version_id == version.id)))
        assert saved_source.owner_id == local["owner"] and saved_source.uri == requested["sources"][0]["uri"]
        assert saved_source.title == requested["sources"][0]["title"]
        assert saved_source.current_version_id == version.id == job.version_id == parsed.version_id
        assert job.status == "ready" and job.stage == "completed"
        assert version.status == "ready" and version.embedding_profile is None
        assert version.index_status == "keyword_ready"
        document = json.loads(Path(parsed.path).read_text(encoding="utf-8"))
        assert digest(document["body"].encode()) == item["content_hash"]
        assert "😀" in document["body"] and "原文🙂" in document["body"]
        assert chunks and all(chunk.embedding is None and chunk.terms is not None for chunk in chunks)
        assert all(document["body"][chunk.start:chunk.end] == chunk.text for chunk in chunks)
        assert [session.scalar(select(func.count()).select_from(model)) for model in (Source, SourceVersion)] == legacy
    assert Path(artifacts(local, item["source_version_id"])["original"].path).read_bytes() == RAW


@pytest.mark.asyncio
async def test_keyword_ready_recalls_words_inside_continuous_chinese_without_embeddings(local):
    from techresearch.support.retrieval import SupportRetrievalService

    raw = "# 连续中文\n\n消息队列发生积压需要检查消费者状态。".encode()
    (local["manual_root"] / "task-lifecycle.md").write_bytes(raw)
    record = local["importer"].import_manifest(local["owner"], manifest(source(raw=raw)))
    item = record["sources"][0]
    assert item["index_status"] == "keyword_ready"
    hits = await SupportRetrievalService(local["sessions"]).search(
        local["owner"], "队列", None, scheme="keyword", version_ids=[item["source_version_id"]],
    )
    assert hits and all(hit["source_version_id"] == item["source_version_id"] for hit in hits)
    assert any("消息队列发生积压" in hit["text"] for hit in hits)
    with local["sessions"]() as session:
        version = session.get(SupportSourceVersion, item["source_version_id"])
        assert version.embedding_profile is None and version.indexed_chunk_count == 0


@pytest.mark.asyncio
async def test_vector_publication_does_not_change_existing_keyword_terms(local):
    from techresearch.support.retrieval import SupportRetrievalService

    class ScriptedEmbedding:
        async def embed(self, texts):
            return [[0.01] * 1024 for _ in texts]

    raw = "# 索引一致性\n\n消息队列发生积压需要检查消费者状态。".encode()
    (local["manual_root"] / "task-lifecycle.md").write_bytes(raw)
    record = local["importer"].import_manifest(local["owner"], manifest(source(raw=raw)))
    version_id = record["sources"][0]["source_version_id"]

    def terms():
        with local["sessions"]() as session:
            return {chunk.id: str(chunk.terms) for chunk in session.scalars(
                select(SupportChunk).where(SupportChunk.version_id == version_id)
            )}

    before = terms()
    await SupportRetrievalService(local["sessions"]).index_version(local["owner"], version_id, ScriptedEmbedding())
    assert terms() == before


def test_identical_import_reuses_job_versions_files_and_snapshot(local):
    first = local["importer"].import_manifest(local["owner"], manifest())
    item = first["sources"][0]
    state = artifact_state(local, item["source_version_id"])
    review = SupportReviewService(local["sessions"], local["root"])
    snapshot = review.capture_snapshot(local["owner"], [item["source_version_id"]])
    second = local["importer"].import_manifest(local["owner"], manifest())
    again = second["sources"][0]
    for field in ("source_id", "source_version_id", "job_id", "parsed_artifact_id"):
        assert again[field] == item[field]
    assert artifact_state(local, item["source_version_id"]) == state
    assert review.capture_snapshot(local["owner"], [item["source_version_id"]]) == snapshot
    with local["sessions"]() as session:
        assert session.scalar(select(func.count()).select_from(SupportSourceVersion).where(
            SupportSourceVersion.source_id == item["source_id"],
        )) == 1


def test_content_update_keeps_old_artifacts_and_title_while_publishing_new_version(local):
    first = local["importer"].import_manifest(local["owner"], manifest())["sources"][0]
    old_state = artifact_state(local, first["source_version_id"])
    review = SupportReviewService(local["sessions"], local["root"])
    old_snapshot = review.capture_snapshot(local["owner"], [first["source_version_id"]])
    raw = RAW + "\n新增：恢复后仍应独立核对原记录。".encode()
    (local["manual_root"] / "task-lifecycle.md").write_bytes(raw)
    requested = manifest(source(raw=raw, title="改版标题", version="manual-2"))
    second_record = local["importer"].import_manifest(local["owner"], requested)
    assert_record(second_record, local, requested)
    second = second_record["sources"][0]
    assert second["source_id"] == first["source_id"] and second["source_version_id"] != first["source_version_id"]
    assert second["raw_hash"] == digest(raw)
    assert artifact_state(local, first["source_version_id"]) == old_state
    assert review.validate_snapshot(local["owner"], old_snapshot) == old_snapshot
    with local["sessions"]() as session:
        saved = session.get(SupportSource, first["source_id"])
        assert saved.current_version_id == second["source_version_id"]
        assert saved.title == "任务身份与生命周期"


def test_source_created_after_title_precheck_keeps_its_first_title_and_snapshot(local, monkeypatch):
    # A legitimate import wins between the corpus pre-read and create_job's query.
    raw = RAW + "\n这是后续修订正文。".encode()
    (local["manual_root"] / "task-lifecycle.md").write_bytes(raw)
    requested = manifest(source(raw=raw, title="后续声明标题", version="manual-2"))
    create = IngestionService.create_job
    inserted = []
    review = SupportReviewService(local["sessions"], local["root"])

    def concurrent_first(service, owner_id, uri, title, incoming, media_type, **kwargs):
        if not inserted:
            inserted.append(None)
            first = create(service, owner_id, uri, "先完成的资料标题", RAW, media_type,
                           idempotency_key="concurrent-first-import")
            service.run(first.id)
            inserted[0] = (first.source_id, review.capture_snapshot(owner_id, [first.version_id]))
        return create(service, owner_id, uri, title, incoming, media_type, **kwargs)

    monkeypatch.setattr(IngestionService, "create_job", concurrent_first)
    record = local["importer"].import_manifest(local["owner"], requested)
    assert record["status"] == "completed"
    identity, snapshot = inserted[0]
    with local["sessions"]() as session:
        assert session.get(SupportSource, identity).title == "先完成的资料标题"
    assert review.validate_snapshot(local["owner"], snapshot) == snapshot


def test_declaration_only_change_is_recorded_without_relabeling_saved_source(local):
    first = local["importer"].import_manifest(local["owner"], manifest())["sources"][0]
    state = artifact_state(local, first["source_version_id"])
    changed = manifest(source(title="新的声明标题", version="manual-2"))
    record = local["importer"].import_manifest(local["owner"], changed)
    assert_record(record, local, changed)
    for field in ("source_id", "source_version_id", "job_id", "parsed_artifact_id"):
        assert record["sources"][0][field] == first[field]
    assert artifact_state(local, first["source_version_id"]) == state
    with local["sessions"]() as session:
        assert session.get(SupportSource, first["source_id"]).title == "任务身份与生命周期"


def test_other_owner_cannot_reuse_local_source_version_or_artifact_identities(local):
    first = local["importer"].import_manifest(local["owner"], manifest())["sources"][0]
    second = local["importer"].import_manifest(local["other"], manifest())["sources"][0]
    assert second["status"] == "ready"
    for field in ("source_id", "source_version_id", "job_id", "parsed_artifact_id"):
        assert first[field] != second[field]
    with pytest.raises(ValueError):
        SupportReviewService(local["sessions"], local["root"]).capture_snapshot(local["other"], [first["source_version_id"]])


def test_parser_failure_is_partial_safe_and_does_not_hide_later_success(local, monkeypatch):
    from techresearch.support import ingestion

    failing_raw = b"# FAIL-PARSER\nThis remains valid UTF8 for preflight.\n"
    first = add_manual(local, "failing-manual", failing_raw)
    second = add_manual(local, "worker-consumption")
    real_parse = ingestion.parse_text

    def parse(raw, kind):
        if b"FAIL-PARSER" in raw:
            raise ParseError("parser_unavailable", "private-detail postgresql://private-user:private-secret@db/private")
        return real_parse(raw, kind)

    monkeypatch.setattr(ingestion, "parse_text", parse)
    record = local["importer"].import_manifest(local["owner"], manifest(first, second))
    assert_record(record, local, manifest(first, second), status="partial")
    assert [row["status"] for row in record["sources"]] == ["failed", "ready"]
    failed = record["sources"][0]
    assert failed["error_code"] == "ingestion_failed" and failed["message"].strip()
    encoded = json.dumps(record)
    assert "private-detail" not in encoded and "private-secret" not in encoded
    with local["sessions"]() as session:
        source_row = session.scalar(select(SupportSource).where(
            SupportSource.owner_id == local["owner"], SupportSource.uri == first["uri"],
        ))
        assert source_row.current_version_id is None


def test_failed_new_parse_preserves_old_active_version_and_retries_formally(local, monkeypatch):
    from techresearch.support import ingestion

    first = local["importer"].import_manifest(local["owner"], manifest())["sources"][0]
    old_state = artifact_state(local, first["source_version_id"])
    new_raw = RAW + b"\nA genuinely different revision.\n"
    (local["manual_root"] / "task-lifecycle.md").write_bytes(new_raw)
    requested = manifest(source(raw=new_raw, version="manual-2"))
    real_parse = ingestion.parse_text

    def unavailable(_raw, _kind):
        raise ParseError("parser_unavailable", "private-detail")

    monkeypatch.setattr(ingestion, "parse_text", unavailable)
    failed_record = local["importer"].import_manifest(local["owner"], requested)
    assert failed_record["status"] == "failed"
    with local["sessions"]() as session:
        failed_job = session.scalar(select(SupportIngestionJob).where(
            SupportIngestionJob.owner_id == local["owner"], SupportIngestionJob.status == "failed",
        ))
        failed_id, new_version_id = failed_job.id, failed_job.version_id
        assert session.get(SupportSource, first["source_id"]).current_version_id == first["source_version_id"]
    original_state = artifact_state(local, new_version_id)["original"]
    retry_calls = []
    real_retry = IngestionService.retry

    def retry(service, owner_id, job_id):
        retry_calls.append((owner_id, job_id))
        return real_retry(service, owner_id, job_id)

    monkeypatch.setattr(ingestion, "parse_text", real_parse)
    monkeypatch.setattr(IngestionService, "retry", retry)
    recovered = local["importer"].import_manifest(local["owner"], requested)
    assert_record(recovered, local, requested)
    item = recovered["sources"][0]
    assert item["source_version_id"] == new_version_id and item["job_id"] != failed_id
    assert retry_calls == [(local["owner"], failed_id)]
    assert artifact_state(local, new_version_id)["original"] == original_state
    assert artifact_state(local, first["source_version_id"]) == old_state
    with local["sessions"]() as session:
        assert session.get(SupportIngestionJob, failed_id).status == "failed"
        assert session.scalar(select(SupportIngestionOutbox.event_type).where(
            SupportIngestionOutbox.job_id == item["job_id"],
        )) == "ingestion.retry"
    third = local["importer"].import_manifest(local["owner"], requested)
    assert third["sources"][0]["job_id"] == item["job_id"] and len(retry_calls) == 1


def complete_record():
    requested = source()
    imported_at = "2026-11-24T12:00:00+00:00"
    saved = {
        "alias": requested["source_id"], "uri": requested["uri"], "component": requested["component"],
        "declared_version": requested["version"], "title": requested["title"],
        "attribution": requested["license_or_attribution"], "code_references": requested["code_references"],
        "imported_at": imported_at, "status": "ready", "source_id": str(uuid4()),
        "source_version_id": str(uuid4()), "job_id": str(uuid4()), "parsed_artifact_id": str(uuid4()),
        "raw_hash": digest(RAW), "content_hash": "b" * 64,
        "index_status": "keyword_ready", "media_type": "text/markdown",
    }
    record = {"schema_version": IMPORT_SCHEMA, "owner_id": str(uuid4()),
              "manifest_fingerprint": _fingerprint(manifest()), "imported_at": imported_at,
              "status": "completed", "sources": [saved]}
    return {**record, "fingerprint": _fingerprint(record)}


def test_local_record_writer_publishes_complete_json_without_overwriting(tmp_path):
    record, path = complete_record(), tmp_path / "records/local-import.json"
    before = deepcopy(record)
    assert write_local_import_record(record, path) == path
    assert record == before and json.loads(path.read_text(encoding="utf-8")) == before
    raw = path.read_bytes()
    with pytest.raises(FileExistsError):
        write_local_import_record(record, path)
    assert path.read_bytes() == raw and list(path.parent.iterdir()) == [path]


@pytest.mark.parametrize("change", ["schema", "fingerprint", "body"])
def test_local_writer_refuses_tampered_or_official_record_before_output(tmp_path, change):
    record = complete_record()
    if change == "schema":
        record["schema_version"] = "support-corpus-import-v1"
        record["fingerprint"] = _fingerprint({k: v for k, v in record.items() if k != "fingerprint"})
    elif change == "fingerprint":
        record["fingerprint"] = "0" * 64
    else:
        record["sources"][0]["declared_version"] = "changed"
    path = tmp_path / "not-published.json"
    with pytest.raises(ValueError):
        write_local_import_record(record, path)
    assert not path.exists()


def test_concurrent_local_record_writers_cannot_publish_partial_or_replaced_json(tmp_path):
    path, record, barrier = tmp_path / "race.json", complete_record(), Barrier(2)

    def publish():
        barrier.wait(timeout=5)
        try:
            write_local_import_record(record, path)
            return "created"
        except FileExistsError:
            return "exists"

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(lambda _: publish(), range(2)))
    assert sorted(results) == ["created", "exists"]
    assert json.loads(path.read_text(encoding="utf-8")) == record
    assert list(tmp_path.iterdir()) == [path]
