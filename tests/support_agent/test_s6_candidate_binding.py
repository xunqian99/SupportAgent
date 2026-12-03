"""B07-A4b: explicit alias bindings against real current Support PG/files.

Only isolated research_test and tmp_path artifacts participate. No network,
embedding/provider or legacy ResearchGraph/Library is used by these fixtures.
"""

import hashlib
import json
from copy import deepcopy
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import select

from techresearch.storage import SupportArtifact, SupportChunk, SupportIngestionJob, SupportSource
from techresearch.support.candidate_binding import SupportCandidateBindingService
from techresearch.support.evaluation import build_support_candidate_cases
from techresearch.support.ingestion import IngestionService
from techresearch.support.review import SupportReviewService, write_review_packet

STAMP = "2026-11-24T09:00:00+00:00"
RAW = "# 队列手册\n\n重复🙂原文。核对worker所监听的真实队列及观察时间。".encode()


def fingerprint(value):
    body = {key: item for key, item in value.items() if key != "fingerprint"}
    encoded = json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(encoded.encode()).hexdigest()


def signed_record(owner, sources):
    ready = sum(item["status"] == "ready" for item in sources)
    result = {
        "schema_version": "support-corpus-import-v1", "owner_id": owner,
        "manifest_fingerprint": "a" * 64, "fetched_at": STAMP,
        "status": "completed" if ready == len(sources) else "partial" if ready else "failed",
        "sources": deepcopy(sources),
    }
    result["fingerprint"] = fingerprint(result)
    return result


def create_source(corpus, *, alias="celery-workers", owner=None, uri=None, raw=RAW):
    uri = uri or "https://docs.celeryq.dev/" + uuid4().hex
    owner = owner or corpus["owner"]
    job = corpus["ingestion"].create_job(
        owner, uri, "队列手册", raw, "text/markdown", idempotency_key=uuid4().hex,
    )
    corpus["ingestion"].run(job.id)
    version = corpus["review"].capture_snapshot(owner, [job.version_id])["versions"][0]
    return {
        "alias": alias, "url": uri, "component": "Celery", "declared_version": "5.5.3",
        "attribution": "BSD-3-Clause", "status": "ready", "fetched_at": STAMP,
        "source_id": job.source_id, "source_version_id": job.version_id, "job_id": job.id,
        "parsed_artifact_id": version["artifacts"]["parsed"]["id"],
        "raw_hash": version["raw_hash"], "content_hash": version["content_hash"],
        "index_status": version["index_status"],
    }


def candidate(case_id="dev-doc-1", *, aliases=None, category="doc_qa"):
    return {
        "id": case_id, "family": "family-" + case_id, "split": "dev", "category": category,
        "question": "题目" + case_id + "：怎样核对资料里的队列配置？",
        "required_points": ["按真实资料说明配置与边界"],
        "reference_sources": aliases or ["celery-workers"], "expected_chunk_ids": [],
        "candidate_generated": True, "human_reviewed": False, "reviewer": None, "reviewed_at": None,
    }


@pytest.fixture
def binding_corpus(session_factory, users, tmp_path, support_sizing_counter):
    root = tmp_path / "candidate-corpus"
    case = {
        "sessions": session_factory, "owner": users[0], "other": users[1], "root": root,
        "ingestion": IngestionService(session_factory, root, counter=support_sizing_counter),
        "review": SupportReviewService(session_factory, root),
        "service": SupportCandidateBindingService(session_factory, root),
    }
    case["source"] = create_source(case)
    case["record"] = signed_record(case["owner"], [case["source"]])
    return case


def build(corpus, cases=None, *, record=None, category=None):
    return corpus["service"].build_packet(
        corpus["owner"], corpus["record"] if record is None else record,
        [candidate()] if cases is None else cases, category=category,
    )


def actual_packet(value):
    assert isinstance(value, dict), "绑定服务必须返回可审阅的真实评审包"
    assert value.get("schema_version") == "support-review-packet-v1"
    return value


def gold_for(corpus):
    version = corpus["review"].capture_snapshot(
        corpus["owner"], [corpus["source"]["source_version_id"]],
    )["versions"][0]
    chunk = next(row for row in version["chunks"] if "重复🙂原文" in row["text"])
    quote = "重复🙂原文"
    start = version["body"].index(quote)
    return {
        "source_id": version["source_id"], "source_version_id": version["source_version_id"],
        "artifact_id": version["artifacts"]["parsed"]["id"], "chunk_id": chunk["id"],
        "start": start, "end": start + len(quote), "quote": quote,
        "page": chunk["page"], "provenance": deepcopy(chunk["provenance"]),
    }


def test_binding_uses_explicit_alias_order_actual_versions_and_complete_packet_hash(binding_corpus):
    corpus = binding_corpus
    second = create_source(corpus, alias="celery-routing", raw="# 路由\n\n检查路由配置。".encode())
    record = signed_record(corpus["owner"], [corpus["source"], second])
    cases = [candidate(aliases=["celery-routing", "celery-workers"])]
    before = deepcopy((record, cases))
    packet = actual_packet(build(corpus, cases, record=record))
    output = packet["cases"][0]
    assert output["reference_sources"] == [second["source_id"], corpus["source"]["source_id"]]
    assert output["reference_aliases"] == ["celery-routing", "celery-workers"]
    assert output["source_bindings"] == [
        {key: item[key] for key in ("alias", "source_id", "source_version_id", "parsed_artifact_id")}
        for item in (second, corpus["source"])
    ]
    assert packet["selection"] == {
        "category": None, "input_case_ids": [cases[0]["id"]],
        "selected_case_ids": [cases[0]["id"]], "excluded_case_ids": [],
    }
    assert packet["import_fingerprint"] == record["fingerprint"]
    assert packet["fingerprint"] == fingerprint(packet)
    assert packet["status"] == "unreviewed" and packet["human_reviewed"] is False
    assert output["expected_chunk_ids"] == output["gold_bindings"] == []
    assert output["human_reviewed"] is False and output["reviewer"] is None
    assert all(version["retrieval_ready"] is False for version in packet["snapshot"]["versions"])
    assert (record, cases) == before


@pytest.mark.parametrize("mode", ["missing", "failed", "title-only", "wrong-case"])
def test_default_all_never_drops_unresolved_aliases_or_guesses_by_title(binding_corpus, mode):
    corpus = binding_corpus
    cases = [candidate(), candidate("dev-diag-1", aliases=["supportlab-F01-runbook"], category="diagnosis")]
    record = deepcopy(corpus["record"])
    if mode == "failed":
        record["sources"].append({
            "alias": "supportlab-F01-runbook", "url": "https://docs.celeryq.dev/missing",
            "component": "Celery", "declared_version": "5.5.3", "attribution": "BSD-3-Clause",
            "status": "failed", "fetched_at": STAMP, "error_code": "fetch_failed", "message": "资料获取失败",
        })
        record["status"] = "partial"
    elif mode == "title-only":
        with corpus["sessions"].begin() as session:
            session.get(SupportSource, corpus["source"]["source_id"]).title = "supportlab-F01-runbook"
    elif mode == "wrong-case":
        cases[0]["reference_sources"] = ["Celery-Workers"]
        cases.pop()
    record["fingerprint"] = fingerprint(record)
    with pytest.raises(ValueError):
        build(corpus, cases, record=record)


def test_explicit_doc_selection_retains_all_input_and_excluded_ids_with_partial_import(binding_corpus):
    corpus = binding_corpus
    cases = build_support_candidate_cases()
    aliases = sorted({alias for case in cases if case["category"] == "doc_qa" for alias in case["reference_sources"]})
    sources = [create_source(corpus, alias=alias) for alias in aliases]
    sources.append({
        "alias": "supportlab-F00-runbook", "url": "https://docs.celeryq.dev/runbook",
        "component": "supportlab", "declared_version": "1", "attribution": "Project",
        "status": "failed", "fetched_at": STAMP, "error_code": "fetch_failed", "message": "资料获取失败",
    })
    record = signed_record(corpus["owner"], sources)
    packet = actual_packet(build(corpus, cases, record=record, category="doc_qa"))
    selected = [case["id"] for case in cases if case["category"] == "doc_qa"]
    excluded = [case["id"] for case in cases if case["category"] != "doc_qa"]
    assert len(packet["cases"]) == len(selected) == 24
    assert packet["selection"] == {
        "category": "doc_qa", "input_case_ids": [case["id"] for case in cases],
        "selected_case_ids": selected, "excluded_case_ids": excluded,
    }
    assert {case["id"] for case in packet["cases"]} == set(selected)
    assert len(packet["snapshot"]["versions"]) == len(aliases)
    assert all(not case["gold_bindings"] for case in packet["cases"])


def test_boundary_selection_groups_actual_unanswerable_and_conflict_categories(binding_corpus):
    cases = [candidate(), candidate("gap", category="unanswerable"), candidate("conflict", category="conflict")]
    packet = actual_packet(build(binding_corpus, cases, category="boundary"))
    assert [case["category"] for case in packet["cases"]] == ["unanswerable", "conflict"]
    assert packet["selection"]["selected_case_ids"] == ["gap", "conflict"]
    assert packet["selection"]["excluded_case_ids"] == [cases[0]["id"]]


@pytest.mark.parametrize("category", ["unknown", "unanswerable", "", 1, "diagnosis"])
def test_invalid_or_empty_category_selection_is_explicitly_rejected(binding_corpus, category):
    with pytest.raises(ValueError):
        build(binding_corpus, category=category)


def test_historical_import_version_remains_selected_after_new_current_version(binding_corpus):
    corpus = binding_corpus
    old = deepcopy(corpus["source"])
    latest = create_source(corpus, uri=old["url"], raw="# 新手册\n\n后来的配置不能替代旧证据。".encode())
    assert latest["source_version_id"] != old["source_version_id"]
    packet = actual_packet(build(corpus))
    assert packet["snapshot"]["version_ids"] == [old["source_version_id"]]
    assert packet["cases"][0]["source_bindings"][0]["source_version_id"] == old["source_version_id"]
    assert "后来的配置" not in packet["snapshot"]["versions"][0]["body"]


def test_two_exact_aliases_for_one_version_preserve_both_bindings_without_duplicate_sources(binding_corpus):
    corpus = binding_corpus
    synonym = {**corpus["source"], "alias": "same-manual"}
    record = signed_record(corpus["owner"], [corpus["source"], synonym])
    packet = actual_packet(build(corpus, [candidate(aliases=["celery-workers", "same-manual"])], record=record))
    case = packet["cases"][0]
    assert case["reference_sources"] == [corpus["source"]["source_id"]]
    assert case["reference_aliases"] == ["celery-workers", "same-manual"]
    assert [item["alias"] for item in case["source_bindings"]] == case["reference_aliases"]
    assert packet["snapshot"]["version_ids"] == [corpus["source"]["source_version_id"]]


def test_selected_aliases_cannot_make_one_source_reference_mean_two_versions(binding_corpus):
    corpus = binding_corpus
    later = create_source(corpus, alias="new-manual", uri=corpus["source"]["url"], raw=b"new saved body")
    record = signed_record(corpus["owner"], [corpus["source"], later])
    with pytest.raises(ValueError):
        build(corpus, [candidate(aliases=["celery-workers", "new-manual"])], record=record)


@pytest.mark.parametrize("field,value", [
    ("source_id", "absent-source"), ("source_version_id", "absent-version"),
    ("parsed_artifact_id", "absent-parsed-artifact"), ("job_id", "absent-job"),
    ("url", "https://docs.celeryq.dev/different"), ("raw_hash", "b" * 64),
    ("content_hash", "c" * 64), ("index_status", "ready"),
])
def test_recomputed_record_cannot_forge_actual_source_version_file_or_job_mapping(binding_corpus, field, value):
    record = deepcopy(binding_corpus["record"])
    record["sources"][0][field] = value
    record["fingerprint"] = fingerprint(record)
    with pytest.raises(ValueError):
        build(binding_corpus, record=record)


@pytest.mark.parametrize("mode", ["record-owner", "foreign-source", "other-job", "job-owner", "job-status"])
def test_owner_and_ingestion_job_relationships_are_checked_against_pg(binding_corpus, mode):
    corpus = binding_corpus
    record = deepcopy(corpus["record"])
    if mode == "record-owner":
        record["owner_id"] = corpus["other"]
    elif mode == "foreign-source":
        record["sources"] = [create_source(corpus, owner=corpus["other"])]
    elif mode == "other-job":
        record["sources"][0]["job_id"] = create_source(corpus)["job_id"]
    else:
        with corpus["sessions"].begin() as session:
            job = session.get(SupportIngestionJob, corpus["source"]["job_id"])
            if mode == "job-owner":
                job.owner_id = corpus["other"]
            else:
                job.status = "failed"
    record["fingerprint"] = fingerprint(record)
    with pytest.raises(ValueError):
        build(corpus, record=record)


@pytest.mark.parametrize("mode", [
    "bad-fingerprint", "schema", "duplicate-alias", "blank-alias", "missing-ready-field",
    "missing-manifest-fingerprint", "missing-fetched-at", "bad-status", "status-count-mismatch", "empty-sources",
])
def test_import_record_integrity_and_complete_structure_are_required(binding_corpus, mode):
    record = deepcopy(binding_corpus["record"])
    if mode == "schema":
        record["schema_version"] = "legacy-library"
    elif mode == "duplicate-alias":
        record["sources"].append(deepcopy(record["sources"][0]))
    elif mode == "blank-alias":
        record["sources"][0]["alias"] = " "
    elif mode == "missing-ready-field":
        record["sources"][0].pop("parsed_artifact_id")
    elif mode == "missing-manifest-fingerprint":
        record.pop("manifest_fingerprint")
    elif mode == "missing-fetched-at":
        record["sources"][0].pop("fetched_at")
    elif mode == "bad-status":
        record["sources"][0]["status"] = "completed"
    elif mode == "status-count-mismatch":
        record["status"] = "failed"
    elif mode == "empty-sources":
        record["sources"] = []
    record["fingerprint"] = "0" * 64 if mode == "bad-fingerprint" else fingerprint(record)
    with pytest.raises(ValueError):
        build(binding_corpus, record=record)


@pytest.mark.parametrize("mode", ["original-bytes", "parsed-bytes", "chunk-text"])
def test_binding_reuses_actual_saved_file_and_unicode_chunk_validation(binding_corpus, mode):
    corpus = binding_corpus
    version_id = corpus["source"]["source_version_id"]
    with corpus["sessions"].begin() as session:
        if mode == "chunk-text":
            chunk = session.scalar(select(SupportChunk).where(SupportChunk.version_id == version_id))
            chunk.text = "并非保存的真实原文"
        else:
            kind = mode.removesuffix("-bytes")
            artifact = session.scalar(select(SupportArtifact).where(
                SupportArtifact.version_id == version_id, SupportArtifact.kind == kind,
            ))
            Path(artifact.path).write_bytes(b"tampered file")
    with pytest.raises(ValueError):
        build(corpus)


@pytest.mark.parametrize("field,value", [("human_reviewed", True), ("reviewer", "真人"), ("reviewed_at", STAMP)])
def test_signed_input_is_rejected_without_mutating_original(binding_corpus, field, value):
    cases = [candidate()]
    cases[0][field] = value
    before = deepcopy(cases)
    with pytest.raises(ValueError):
        build(binding_corpus, cases)
    assert cases == before


def test_selected_and_excluded_inputs_are_both_validated_before_selection(binding_corpus):
    cases = [candidate(), candidate("duplicate", category="diagnosis")]
    cases[1]["id"] = cases[0]["id"]
    with pytest.raises(ValueError):
        build(binding_corpus, cases, category="doc_qa")


def test_embedded_gold_keeps_exact_original_version_and_unicode_quote(binding_corpus):
    gold = gold_for(binding_corpus)
    cases = [candidate()]
    cases[0]["expected_chunk_ids"] = [gold["chunk_id"]]
    cases[0]["gold_bindings"] = [deepcopy(gold)]
    before = deepcopy(cases)
    packet = actual_packet(build(binding_corpus, cases))
    assert packet["cases"][0]["expected_chunk_ids"] == [gold["chunk_id"]]
    assert packet["cases"][0]["gold_bindings"] == [{**gold, "position_verified": True}]
    assert cases == before


@pytest.mark.parametrize("mode", ["missing-binding", "wrong-version", "wrong-quote", "foreign-chunk"])
def test_existing_gold_cannot_be_silently_dropped_or_rebound(binding_corpus, mode):
    gold = gold_for(binding_corpus)
    cases = [candidate()]
    cases[0]["expected_chunk_ids"] = [gold["chunk_id"]]
    if mode != "missing-binding":
        cases[0]["gold_bindings"] = [gold]
    if mode == "wrong-version":
        gold["source_version_id"] = str(uuid4())
    elif mode == "wrong-quote":
        gold["quote"] = "这不是原文"
    elif mode == "foreign-chunk":
        gold["chunk_id"] = str(uuid4())
        cases[0]["expected_chunk_ids"] = [gold["chunk_id"]]
    with pytest.raises(ValueError):
        build(binding_corpus, cases)


def test_exported_review_preserves_explicit_scope_and_alias_version_mapping(binding_corpus, tmp_path):
    cases = [candidate(), candidate("missing-diag", aliases=["unavailable-runbook"], category="diagnosis")]
    packet = actual_packet(build(binding_corpus, cases, category="doc_qa"))
    target = tmp_path / "review-output"
    write_review_packet(packet, target)
    manifest = json.loads((target / "manifest.json").read_text(encoding="utf-8"))
    review = (target / "review.md").read_text(encoding="utf-8")
    exported = json.loads((target / "cases.jsonl").read_text(encoding="utf-8").strip())
    assert manifest["selection"] == packet["selection"]
    assert manifest["import_fingerprint"] == packet["import_fingerprint"]
    assert manifest["case_source_bindings"][cases[0]["id"]] == {
        key: packet["cases"][0][key] for key in ("reference_aliases", "source_bindings")
    }
    assert exported["source_bindings"] == packet["cases"][0]["source_bindings"]
    assert all(value in review for value in ("doc_qa", "missing-diag", "celery-workers"))
    assert binding_corpus["source"]["source_version_id"] in review
