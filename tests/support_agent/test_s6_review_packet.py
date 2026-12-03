"""B07-A2: real saved Support sources, exact positions and unsigned review export.

No provider/network is involved. PostgreSQL is the existing isolated research_test
fixture; all source artifacts and exported packets live under pytest's tmp_path.
"""

import hashlib
import json
import re
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import UTC, datetime
from pathlib import Path
from threading import Barrier
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, delete, event, select
from sqlalchemy.orm import sessionmaker

from techresearch.storage import (
    Source,
    SourceVersion,
    SupportArtifact,
    SupportChunk,
    SupportSource,
    SupportSourceVersion,
)
from techresearch.support.ingestion import IngestionService
from techresearch.support.review import SupportReviewService, write_review_packet

RAW = "# 队列手册\n\n重复🙂文字；重复🙂文字。worker监听队列，必须核对观察时间。".encode()


def digest(value):
    return hashlib.sha256(value).hexdigest()


def make_source(case, *, owner=None, uri=None, raw=RAW):
    job = case["ingestion"].create_job(
        owner or case["owner"], uri or "self://review/" + uuid4().hex,
        "待核对的队列手册", raw, "text/markdown", idempotency_key=uuid4().hex,
    )
    case["ingestion"].run(job.id)
    return job


@pytest.fixture
def corpus(session_factory, users, tmp_path, support_sizing_counter):
    root = tmp_path / "support-corpus"
    case = {
        "sessions": session_factory, "owner": users[0], "other": users[1], "root": root,
        "ingestion": IngestionService(session_factory, root, counter=support_sizing_counter),
        "service": SupportReviewService(session_factory, root),
    }
    case["job"] = make_source(case)
    return case


def snapshot(case):
    return case["service"].capture_snapshot(case["owner"], [case["job"].version_id])


def saved_rows(case):
    with case["sessions"]() as session:
        version = session.get(SupportSourceVersion, case["job"].version_id)
        artifacts = {row.kind: row for row in session.scalars(
            select(SupportArtifact).where(SupportArtifact.version_id == version.id)
        )}
        chunks = list(session.scalars(select(SupportChunk).where(
            SupportChunk.version_id == version.id
        ).order_by(SupportChunk.ordinal)))
        return version, artifacts, chunks


def proposed_gold(case, snap):
    version = snap["versions"][0]
    chunk = next(row for row in version["chunks"] if "重复🙂文字" in row["text"])
    quote = "重复🙂文字"
    start = chunk["start"] + chunk["text"].rindex(quote)
    return {
        "source_id": case["job"].source_id, "source_version_id": version["source_version_id"],
        "artifact_id": version["artifacts"]["parsed"]["id"], "chunk_id": chunk["id"],
        "start": start, "end": start + len(quote), "quote": quote,
        "page": chunk["page"], "provenance": deepcopy(chunk["provenance"]),
    }


def question(case, *, case_id="dev-q1", split="dev", gold=None):
    return {
        "id": case_id, "family": "queue-family-" + case_id, "split": split,
        "category": "doc_qa", "question": "队列手册里的重复文字位于哪里？",
        "required_points": ["核对真实手册原文与位置"],
        "reference_sources": [case["job"].source_id],
        "expected_chunk_ids": [] if gold is None else [gold["chunk_id"]],
        "human_reviewed": False, "reviewer": None, "reviewed_at": None,
    }


def review_packet(case):
    snap = snapshot(case)
    gold = proposed_gold(case, snap)
    packet = case["service"].build_review_packet(
        case["owner"], snap, [question(case, gold=gold)], {"dev-q1": [gold]},
    )
    return packet, gold


def test_snapshot_uses_exact_support_versions_and_stable_json_fingerprint(corpus):
    second = make_source(corpus, raw="# 连接\n\n检查Redis连接配置。".encode())
    ids = [corpus["job"].version_id, second.version_id]
    first = corpus["service"].capture_snapshot(corpus["owner"], ids)
    reversed_order = corpus["service"].capture_snapshot(corpus["owner"], list(reversed(ids)))
    assert first["schema_version"] == "support-corpus-snapshot-v1"
    assert first["owner_id"] == corpus["owner"] and first["version_ids"] == sorted(ids)
    assert first["fingerprint"] == reversed_order["fingerprint"]
    assert len(first["fingerprint"]) == 64
    json.dumps(first, ensure_ascii=False, allow_nan=False)
    for version in first["versions"]:
        assert version["index_status"] == "keyword_ready" and version["retrieval_ready"] is False
        assert digest(version["body"].encode()) == version["content_hash"]
        for artifact in version["artifacts"].values():
            relative = Path(artifact["path"])
            assert not relative.is_absolute() and ".." not in relative.parts
            data = (corpus["root"] / relative).read_bytes()
            assert digest(data) == artifact["sha256"] and len(data) == artifact["byte_size"]
        for chunk in version["chunks"]:
            assert version["body"][chunk["start"]:chunk["end"]] == chunk["text"]


@pytest.mark.parametrize("mode", ["empty", "duplicate", "missing", "legacy-only"])
def test_snapshot_never_silently_drops_invalid_or_legacy_version_ids(corpus, mode):
    own = corpus["job"].version_id
    ids = {"empty": [], "duplicate": [own, own], "missing": [own, str(uuid4())]}.get(mode)
    if mode == "legacy-only":
        with corpus["sessions"].begin() as session:
            source = Source(user_id=corpus["owner"], uri="legacy://" + uuid4().hex, title="旧资料")
            session.add(source)
            session.flush()
            version = SourceVersion(source_id=source.id, content_hash="a" * 64, raw_hash="b" * 64,
                                    raw_path="unused", body="旧研究资料", media_type="text/plain", status="ready")
            session.add(version)
            session.flush()
            ids = [own, version.id]
    with pytest.raises(ValueError):
        corpus["service"].capture_snapshot(corpus["owner"], ids)


@pytest.mark.parametrize("mode", ["foreign", "deleted", "deleted-after-capture"])
def test_snapshot_rechecks_owner_and_soft_deletion(corpus, mode):
    original = snapshot(corpus) if mode == "deleted-after-capture" else None
    ids = [corpus["job"].version_id]
    if mode == "foreign":
        ids.append(make_source(corpus, owner=corpus["other"]).version_id)
    else:
        with corpus["sessions"].begin() as session:
            session.get(SupportSource, corpus["job"].source_id).deleted_at = datetime.now(UTC)
    with pytest.raises(ValueError):
        if original is not None:
            corpus["service"].validate_snapshot(corpus["owner"], original)
        else:
            corpus["service"].capture_snapshot(corpus["owner"], ids)


def test_explicit_historical_version_is_not_replaced_by_current_version(corpus):
    before = snapshot(corpus)
    with corpus["sessions"]() as session:
        uri = session.get(SupportSource, corpus["job"].source_id).uri
    latest = make_source(corpus, uri=uri, raw="# 新版\n\n后来的配置不能进入旧快照。".encode())
    assert latest.version_id != corpus["job"].version_id
    after = corpus["service"].validate_snapshot(corpus["owner"], before)
    assert after["version_ids"] == before["version_ids"]
    assert after["fingerprint"] == before["fingerprint"]
    assert "后来的配置" not in after["versions"][0]["body"]


@pytest.mark.parametrize("mode", ["queued", "failed", "no-original", "no-parsed", "no-chunks"])
def test_incomplete_saved_version_cannot_be_a_review_snapshot(corpus, mode):
    version_id = corpus["job"].version_id
    with corpus["sessions"].begin() as session:
        if mode in {"queued", "failed"}:
            session.get(SupportSourceVersion, version_id).status = mode
        elif mode == "no-chunks":
            session.execute(delete(SupportChunk).where(SupportChunk.version_id == version_id))
        else:
            session.execute(delete(SupportArtifact).where(
                SupportArtifact.version_id == version_id, SupportArtifact.kind == mode.removeprefix("no-")))
    with pytest.raises(ValueError):
        snapshot(corpus)


@pytest.mark.parametrize("mode", ["original-bytes", "original-size", "parsed-bytes", "body-hash", "parsed-raw-hash"])
def test_snapshot_verifies_real_original_parsed_and_body_hashes(corpus, mode):
    version, artifacts, _ = saved_rows(corpus)
    kind = "original" if mode.startswith("original") else "parsed"
    artifact = artifacts[kind]
    path = Path(artifact.path)
    if mode.endswith("bytes"):
        path.write_bytes(b"tampered actual file")
    elif mode == "original-size":
        with corpus["sessions"].begin() as session:
            session.get(SupportArtifact, artifact.id).byte_size += 1
    else:
        document = json.loads(path.read_bytes())
        if mode == "body-hash":
            document["body"] += "伪造尾段"
        else:
            document["raw_hash"] = "f" * 64
        changed = json.dumps(document, ensure_ascii=False).encode()
        path.write_bytes(changed)
        with corpus["sessions"].begin() as session:
            row = session.get(SupportArtifact, artifact.id)
            row.sha256, row.byte_size = digest(changed), len(changed)
    with pytest.raises(ValueError):
        snapshot(corpus)


@pytest.mark.parametrize("field,value", [("text", "并非原文"), ("start", -1), ("end", 999999), ("page", 999)])
def test_snapshot_checks_chunk_against_saved_document_positions(corpus, field, value):
    _, _, chunks = saved_rows(corpus)
    with corpus["sessions"].begin() as session:
        setattr(session.get(SupportChunk, chunks[0].id), field, value)
    with pytest.raises(ValueError):
        snapshot(corpus)


@pytest.mark.parametrize("mode", ["original-outside", "parsed-outside", "original-missing", "parsed-missing", "original-crossowner"])
def test_artifact_paths_must_exist_inside_the_explicit_support_data_root(corpus, tmp_path, mode):
    _, artifacts, _ = saved_rows(corpus)
    kind, problem = mode.split("-")
    artifact = artifacts[kind]
    if problem == "missing":
        Path(artifact.path).unlink()
    else:
        outside = (
            corpus["root"] / corpus["other"] / corpus["job"].source_id / corpus["job"].version_id / "original.bin"
            if problem == "crossowner" else tmp_path / (kind + "-outside")
        )
        outside.parent.mkdir(parents=True, exist_ok=True)
        outside.write_bytes(Path(artifact.path).read_bytes())
        with corpus["sessions"].begin() as session:
            session.get(SupportArtifact, artifact.id).path = str(outside)
    with pytest.raises(ValueError):
        snapshot(corpus)


@pytest.mark.parametrize("field", ["owner_id", "version_ids", "body", "chunk", "fingerprint"])
def test_validate_snapshot_rejects_forged_exported_metadata(corpus, field):
    original = snapshot(corpus)
    changed = deepcopy(original)
    if field == "body":
        changed["versions"][0]["body"] += "伪造内容"
    elif field == "chunk":
        changed["versions"][0]["chunks"][0]["text"] = "伪造chunk"
    elif field == "version_ids":
        changed[field].append(str(uuid4()))
    else:
        changed[field] = corpus["other"] if field == "owner_id" else "0" * 64
    with pytest.raises(ValueError):
        corpus["service"].validate_snapshot(corpus["owner"], changed)
    assert original != changed


def test_snapshot_uses_one_pg_read_view_while_a_real_writer_commits(corpus):
    engine = corpus["sessions"].kw["bind"]
    writer_engine = create_engine(engine.url, connect_args={"connect_timeout": 5})
    writer_sessions = sessionmaker(writer_engine, expire_on_commit=False)
    changed = {"triggered": False, "committed": False}
    _, _, chunks = saved_rows(corpus)
    with ThreadPoolExecutor(max_workers=1) as pool:
        def write():
            with writer_sessions.begin() as session:
                session.connection().exec_driver_sql("SET LOCAL lock_timeout='1000ms'")
                session.get(SupportSource, corpus["job"].source_id).title = "后提交的标题"
                row = session.get(SupportChunk, chunks[0].id)
                row.metadata_ = {**row.metadata_, "writer_marker": "committed-after-first-read"}
            changed["committed"] = True

        def interleave(connection, cursor, statement, parameters, context, many):
            if changed["triggered"] or not re.search(r"\bFROM\s+support_(source_versions|sources)\b", statement, re.I):
                return
            changed["triggered"] = True
            pool.submit(write).result(timeout=3)

        event.listen(engine, "after_cursor_execute", interleave)
        try:
            captured = snapshot(corpus)
        finally:
            event.remove(engine, "after_cursor_execute", interleave)
            writer_engine.dispose()
    assert changed["triggered"] and changed["committed"]
    version = captured["versions"][0]
    assert version["title"] == "待核对的队列手册"
    assert all("writer_marker" not in row["metadata"] for row in version["chunks"])
    later = snapshot(corpus)["versions"][0]
    assert later["title"] == "后提交的标题"
    assert later["chunks"][0]["metadata"]["writer_marker"] == "committed-after-first-read"


def test_review_packet_binds_second_unicode_occurrence_without_signing(corpus):
    packet, gold = review_packet(corpus)
    assert packet["schema_version"] == "support-review-packet-v1" and packet["status"] == "unreviewed"
    assert packet["human_reviewed"] is False
    case = packet["cases"][0]
    assert case["human_reviewed"] is False and case["reviewer"] is None and case["reviewed_at"] is None
    assert case["gold_bindings"][0] == {**gold, "position_verified": True}
    body = packet["snapshot"]["versions"][0]["body"]
    assert body[gold["start"]:gold["end"]] == gold["quote"]
    assert body.index(gold["quote"]) < gold["start"]
    json.dumps(packet, ensure_ascii=False, allow_nan=False)


@pytest.mark.parametrize("field,value", [
    ("source_id", "not-selected-source"), ("source_version_id", "not-selected-version"),
    ("artifact_id", "not-parsed-artifact"), ("chunk_id", "nonexistent-gold"),
    ("start", True), ("start", -1), ("end", 999999), ("quote", "捏造引用"),
    ("page", 10), ("provenance", [{"forged": "coordinates"}]),
])
def test_review_packet_rejects_fabricated_gold_and_wrong_unicode_positions(corpus, field, value):
    snap = snapshot(corpus)
    gold = proposed_gold(corpus, snap)
    original_question = question(corpus, gold=gold)
    gold[field] = value
    with pytest.raises(ValueError):
        corpus["service"].build_review_packet(corpus["owner"], snap, [original_question], {"dev-q1": [gold]})


@pytest.mark.parametrize("mode", ["duplicate-question", "cross-family", "foreign-reference", "alias-reference", "gold-set-mismatch"])
def test_review_packet_requires_independent_questions_and_resolved_source_ids(corpus, mode):
    snap = snapshot(corpus)
    gold = proposed_gold(corpus, snap)
    first = question(corpus, gold=gold)
    cases, bindings = [first], {first["id"]: [gold]}
    if mode in {"duplicate-question", "cross-family"}:
        second = question(corpus, case_id="holdout-q1", split="holdout", gold=gold)
        if mode == "duplicate-question":
            second["question"] = "  " + first["question"] + "\n"
        else:
            second["question"] = "如何核对不同的连接参数？"
            second["family"] = first["family"]
        cases.append(second)
        bindings[second["id"]] = [gold]
    elif mode == "foreign-reference":
        first["reference_sources"] = [make_source(corpus, owner=corpus["other"]).source_id]
    elif mode == "alias-reference":
        first["reference_sources"] = ["celery-workers-v5.5.3"]
    else:
        first["expected_chunk_ids"] = []
    with pytest.raises(ValueError):
        corpus["service"].build_review_packet(corpus["owner"], snap, cases, bindings)


@pytest.mark.parametrize("mode", ["pending-gold", "human-reviewed", "reviewer", "reviewed-at"])
def test_review_packet_preserves_unsigned_drafts_and_refuses_existing_signatures(corpus, mode):
    snap = snapshot(corpus)
    draft = question(corpus)
    original = deepcopy(draft)
    if mode == "pending-gold":
        packet = corpus["service"].build_review_packet(corpus["owner"], snap, [draft], {})
        assert packet["cases"][0]["expected_chunk_ids"] == []
        assert packet["cases"][0]["gold_bindings"] == []
        assert packet["cases"][0]["human_reviewed"] is False
    else:
        key = mode.replace("-", "_")
        draft[key] = True if key == "human_reviewed" else "actual-human-signature"
        with pytest.raises(ValueError):
            corpus["service"].build_review_packet(corpus["owner"], snap, [draft], {})
    if mode == "pending-gold":
        assert draft == original


@pytest.mark.parametrize("mode", ["fabricated-without-external", "valid-without-external", "bad-embedded-valid-external"])
def test_review_packet_does_not_discard_or_trust_embedded_gold(corpus, mode):
    snap = snapshot(corpus)
    gold = proposed_gold(corpus, snap)
    case = question(corpus, gold=None if mode == "fabricated-without-external" else gold)
    embedded = deepcopy(gold)
    if mode != "valid-without-external":
        embedded["quote"] = "输入中原有的虚构原文不能被静默清除"
    case["gold_bindings"] = [embedded]
    external = {case["id"]: [gold]} if mode == "bad-embedded-valid-external" else {}
    if mode == "valid-without-external":
        packet = corpus["service"].build_review_packet(corpus["owner"], snap, [case], external)
        assert packet["cases"][0]["gold_bindings"] == [{**gold, "position_verified": True}]
        assert packet["cases"][0]["expected_chunk_ids"] == [gold["chunk_id"]]
    else:
        with pytest.raises(ValueError):
            corpus["service"].build_review_packet(corpus["owner"], snap, [case], external)


@pytest.mark.parametrize("mode", ["success", "existing-output", "write-error", "tampered-packet", "concurrent-output"])
def test_packet_export_has_safe_complete_manifest_and_never_overwrites(corpus, tmp_path, monkeypatch, mode):
    packet, gold = review_packet(corpus)
    output = tmp_path / "review-export"
    if mode == "concurrent-output":
        barrier = Barrier(2)

        def publish():
            barrier.wait(timeout=3)
            try:
                return ("success", write_review_packet(packet, output))
            except FileExistsError:
                return ("conflict", None)

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(publish) for _ in range(2)]
            outcomes = [future.result(timeout=5) for future in futures]
        assert sorted(status for status, _ in outcomes) == ["conflict", "success"]
        assert json.loads((output / "manifest.json").read_text(encoding="utf-8"))["status"] == "unreviewed"
        assert not list(tmp_path.glob(".review-export*"))
        return
    if mode == "existing-output":
        output.mkdir()
        protected = output / "review.md"
        protected.write_text("人工核对结果必须保留", encoding="utf-8")
        with pytest.raises((ValueError, FileExistsError)):
            write_review_packet(packet, output)
        assert protected.read_text(encoding="utf-8") == "人工核对结果必须保留"
        assert not (output / "manifest.json").exists()
        return
    if mode == "tampered-packet":
        packet["cases"][0]["human_reviewed"] = True
        with pytest.raises(ValueError):
            write_review_packet(packet, output)
        assert not output.exists()
        return
    if mode == "write-error":
        original_open = Path.open

        def fail_cases(path, *args, **kwargs):
            if path.name == "cases.jsonl":
                raise OSError("explicit review export disk error")
            return original_open(path, *args, **kwargs)

        monkeypatch.setattr(Path, "open", fail_cases)
        with pytest.raises(OSError, match="explicit review export"):
            write_review_packet(packet, output)
        assert not output.exists(), "a failed draft must not look like a complete exported packet"
        assert not list(tmp_path.glob(".review-export*")), "temporary packet directories must be cleaned"
        return
    result = write_review_packet(packet, output)
    assert result == output and sorted(path.name for path in output.iterdir()) == [
        "cases.jsonl", "manifest.json", "review.md", "snapshot.json",
    ]
    manifest = json.loads((output / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["status"] == "unreviewed" and manifest["human_reviewed"] is False
    assert manifest["snapshot_fingerprint"] == packet["snapshot"]["fingerprint"]
    for name, metadata in manifest["files"].items():
        assert Path(name).name == name and name != "manifest.json"
        data = (output / name).read_bytes()
        assert digest(data) == metadata["sha256"] and len(data) == metadata["byte_size"]
    assert set(manifest["files"]) == {"snapshot.json", "cases.jsonl", "review.md"}
    exported = json.loads((output / "cases.jsonl").read_text(encoding="utf-8").splitlines()[0])
    assert exported["human_reviewed"] is False and exported["reviewer"] is None
    markdown = (output / "review.md").read_text(encoding="utf-8")
    assert gold["quote"] in markdown and "dev-q1" in markdown
    assert "人工" in markdown and "未审核" in markdown and "family" in markdown
    assert not list(tmp_path.glob(".review-export*"))
