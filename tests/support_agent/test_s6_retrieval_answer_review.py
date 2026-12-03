"""Test independent retrieval answer scoring without external services."""

import importlib
import json
from copy import deepcopy
from pathlib import Path

import pytest

from .test_s6_review_finalize import unsigned_packet as unsigned_packet


@pytest.fixture
def audit(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "scripts"))
    return importlib.import_module("review_support_retrieval_answers")


def evidence():
    chunk = {"id": "chunk-1", "start": 0, "end": 3, "text": "引用句", "page": 1, "provenance": []}
    version = {"source_version_id": "version-1", "artifacts": {"parsed": {"id": "parsed-1"}}, "chunks": [chunk]}
    citation = {
        "source_version_id": "version-1", "artifact_id": "parsed-1", "chunk_id": "chunk-1",
        "start": 0, "end": 3, "quote": "引用句", "page": 1, "provenance": [],
    }
    return version, citation


def fixture(audit):
    version, citation = evidence()
    supported = {
        "case_id": "dev-doc-1", "scheme": "vector", "status": "completed",
        "answer": "甲[D1]。乙[D1]。", "recall_at_10": 1.0, "mrr": 1.0,
        "retrieved_chunk_ids": ["chunk-1"], "context_metadata": {"kept_citation_ids": ["D1"]},
        "citations": [citation], "seconds": 3.0, "provider_calls": [{"attempts": [{}]}],
        "usage_known": True, "usage": {"total_tokens": 20},
    }
    failed = {
        "case_id": "dev-gap-1", "scheme": "vector", "status": "failed",
        "recall_at_10": None, "mrr": None, "retrieved_chunk_ids": [],
        "seconds": 5.0, "provider_calls": [{"attempts": [{}]}], "usage_known": False, "usage": None,
    }
    cases = [
        {"id": "dev-doc-1", "question": "文档问题", "category": "doc_qa",
         "required_points": ["甲", "乙"], "gold_bindings": [citation]},
        {"id": "dev-gap-1", "question": "证据不足问题", "category": "unanswerable",
         "required_points": ["说明缺口"], "gold_bindings": []},
    ]
    result = {"split": "dev", "schemes": ["vector"], "rows": [supported, failed],
              "human_reviewed": True, "formal_quality_evaluation": False}
    draft = audit.build_workbook(result, cases, {"versions": [version]}, {"result_sha256": "a" * 64})
    signed = deepcopy(draft)
    signed["human_reviewed"] = True
    for row in signed["rows"]:
        row.update(reviewer_kind="human", reviewer="synthetic fixture", reviewed_at="2026-12-02T10:00:00+08:00",
                   notes="Synthetic declaration for validating aggregation")
        for field in audit.OUTCOMES:
            row[field] = row["status"] == "completed"
        for point in row["required_points"]:
            point.update(covered=row["status"] == "completed", notes="Synthetic point check")
    signed["rows"][0]["citation_reviews"][0]["claims"] = [
        {"start": 0, "end": 5, "supported": True, "notes": "First citation occurrence"},
        {"start": 6, "end": 11, "supported": True, "notes": "Second citation occurrence"},
    ]
    return result, draft, signed


def test_metrics_keep_failed_answers_and_report_distinct_denominators(audit):
    result, draft, signed = fixture(audit)
    before = deepcopy(result)
    report = audit.summarize(result, draft, signed)
    assert report["answer_count"] == 2
    assert report["raw_formal_quality_evaluation"] is False
    arm = report["arms"]["vector"]
    assert arm["overall"]["required_point_coverage"] == {"numerator": 2, "denominator": 3, "rate": 2 / 3}
    assert arm["overall"]["citation_claim_support"] == {"numerator": 2, "denominator": 2, "rate": 1.0}
    assert arm["overall"]["citation_supported_answers"]["denominator"] == 1
    assert arm["overall"]["business_completion"]["denominator"] == 2
    assert arm["overall"]["elapsed_seconds"]["failed"]["median"] == 5
    assert arm["overall"]["reported_tokens"] is None
    assert arm["overall"]["reported_tokens_known_subtotal"] == 20
    assert arm["by_category"]["unanswerable"]["recall_at_10"] is None
    assert arm["by_category"]["unanswerable"]["citation_supported_answers"]["rate"] is None
    assert result == before


@pytest.mark.parametrize("change", [
    "unreviewed", "ai", "naive_time", "blank_notes", "not_boolean", "omitted_row",
    "forged_answer", "forged_citation", "forged_category", "claimed_empty_success",
    "duplicated_occurrence", "missing_occurrence",
])
def test_requires_explicit_unchanged_and_complete_answer_reviews(audit, change):
    result, draft, signed = fixture(audit)
    first, second = signed["rows"]
    if change == "unreviewed":
        signed["human_reviewed"] = False
    elif change == "ai":
        first["reviewer_kind"] = "AI"
    elif change == "naive_time":
        first["reviewed_at"] = "2026-12-02T10:00:00"
    elif change == "blank_notes":
        first["required_points"][0]["notes"] = " "
    elif change == "not_boolean":
        first["citation_support"] = 1
    elif change == "omitted_row":
        signed["rows"].pop()
    elif change == "forged_answer":
        first["answer"] += "changed"
    elif change == "forged_citation":
        first["citations"][0]["quote"] = "changed"
    elif change == "forged_category":
        first["category"] = "unanswerable"
    elif change == "claimed_empty_success":
        second["business_completed"] = True
    elif change == "duplicated_occurrence":
        claims = first["citation_reviews"][0]["claims"]
        claims.append(deepcopy(claims[0]))
    elif change == "missing_occurrence":
        first["citation_reviews"][0]["claims"].pop()
    with pytest.raises(ValueError):
        audit.summarize(result, draft, signed)


def test_raw_citation_order_and_exact_snapshot_evidence_are_bound(audit):
    result, _, _ = fixture(audit)
    version, _ = evidence()
    row = result["rows"][0]
    index = {"chunk-1": (version, version["chunks"][0])}
    assert audit.document_citations(row, index)[0]["id"] == "D1"
    row["citations"][0]["quote"] = "不对应"
    with pytest.raises(ValueError, match="saved_citation_evidence_drift"):
        audit.document_citations(row, index)


def test_interrupted_reference_cannot_receive_credit_without_published_evidence(audit):
    result, draft, signed = fixture(audit)
    original = draft["rows"][0]
    reviewed = signed["rows"][0]
    original["citations"] = reviewed["citations"] = []
    original["citation_reviews"][0]["citation_sha256"] = None
    reviewed["citation_reviews"][0]["citation_sha256"] = None
    with pytest.raises(ValueError, match="uncatalogued_citation_cannot_be_supported"):
        audit.summarize(result, draft, signed)


def test_file_inputs_are_bound_to_result_manifest_and_output_is_exclusive(audit, tmp_path):
    result, _, _ = fixture(audit)
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    result_path = bundle / "result.json"
    manifest_path = bundle / "manifest.json"
    raw = json.dumps(result, ensure_ascii=False).encode()
    result_path.write_bytes(raw)
    manifest_path.write_text(json.dumps({
        "schema_version": audit.RESULT_MANIFEST_SCHEMA, "status": "complete",
        "result_fingerprint": audit.support_dataset_fingerprint(result),
        "files": {"result.json": {"sha256": audit.digest(raw), "byte_size": len(raw)}},
    }), encoding="utf-8")
    assert audit.load_result(bundle)[0] == result
    output = tmp_path / "result-review.json"
    audit.publish(output, {"value": "first"})
    with pytest.raises(FileExistsError):
        audit.publish(output, {"value": "second"})
    assert json.loads(output.read_bytes()) == {"value": "first"}
    assert result_path.read_bytes() == raw
    result_path.write_bytes(raw + b"\n")
    with pytest.raises(ValueError, match="result_bundle_modified_or_incomplete"):
        audit.load_result(bundle)


def test_native_result_is_reviewed_end_to_end(audit, tmp_path, unsigned_packet):
    from techresearch.evaluation import retrieval_metrics
    from techresearch.support.experiment_results import SCHEMA_VERSION, write_experiment_result

    from .test_s6_formal_reviewed_packet_gate import write_pair
    from .test_s6_review_finalize import digest, gold_for, reviewed_packet
    from .test_s6_runtime_binding import assemble, bound_parts

    reviewed = reviewed_packet(unsigned_packet)
    for case in reviewed["cases"]:
        if case["category"] != "conflict":
            continue
        bound = [target for group in case["source_bindings"] for target in group["targets"]]
        versions = {target["source_version_id"]: target for target in bound}
        gold = [gold_for({"source_bindings": [{"targets": [target]}]}, reviewed)
                for target in list(versions.values())[:2]]
        case.update(review_decision="conflict", gold_bindings=gold, expected_chunk_ids=[item["chunk_id"] for item in gold])
        for entry in case["point_reviews"]:
            entry.update(chunk_ids=case["expected_chunk_ids"], gap="")
    reviewed["fingerprint"] = digest({key: value for key, value in reviewed.items() if key != "fingerprint"})
    reviewed_path, source_path = write_pair(tmp_path, reviewed, unsigned_packet)
    base, runtime = bound_parts()
    base["owner_id"] = runtime["owner_id"] = unsigned_packet["owner_id"]
    snapshot = unsigned_packet["snapshot"]
    index = unsigned_packet["index_snapshot"]
    base["corpus"] = {"snapshot_fingerprint": snapshot["fingerprint"], "index_snapshot": index}
    base["models"]["embedding"]["profile"] = index["embedding_profile"]
    runtime["models"]["embedding_model"] = index["embedding_profile"]["model"]
    base["retrieval"]["lexical_profile"] = index["lexical_profile"]
    actual = assemble(base, runtime)
    actual_path = tmp_path / "actual.json"
    actual_path.write_text(json.dumps(actual), encoding="utf-8")

    case = next(case for case in reviewed["cases"] if case["split"] == "dev" and case["category"] == "doc_qa")
    citation = {key: value for key, value in case["gold_bindings"][0].items()
                if key not in {"position_verified", "source_id"}}
    calls = []
    answer = "测试比较。甲说法[D1]。"
    schemes = ["vector", "hybrid", "hybrid_rerank"]
    retrieved = [citation["chunk_id"]]
    rows = [{
        "case_id": case["id"], "scheme": scheme, "status": "completed", "retrieved_chunk_ids": retrieved,
        "human_quality": None, "usage": None, "usage_known": False, "provider_calls": calls,
        "errors": [], "answer": answer, "citations": [citation], "seconds": 12.0,
        "context_metadata": {"kept_citation_ids": ["D1"]},
        **retrieval_metrics(retrieved, case["expected_chunk_ids"], k=10),
    } for scheme in schemes]
    started = "2026-12-02T10:00:00+00:00"
    raw = {
        "schema_version": SCHEMA_VERSION, "config_fingerprint": digest(actual),
        "dataset_fingerprint": digest([case]), "index_snapshot_fingerprint": index["fingerprint"],
        "corpus_snapshot_fingerprint": snapshot["fingerprint"], "owner_id": unsigned_packet["owner_id"],
        "split": "dev", "schemes": schemes, "rows": rows, "started_at": started, "finished_at": started,
        "human_reviewed": True, "formal_quality_evaluation": False,
    }
    bundle = write_experiment_result(raw, tmp_path / "native", expected_cases=[case], expected_config=actual)
    raw_before = {path.name: path.read_bytes() for path in bundle.iterdir()}
    shared = ["--bundle", str(bundle), "--source-packet", str(source_path), "--reviewed-packet", str(reviewed_path),
              "--actual", str(actual_path), "--case-id", case["id"]]
    draft_path = tmp_path / "draft.json"
    assert audit.main(["prepare", *shared, "--output", str(draft_path)]) == 0
    draft = json.loads(draft_path.read_bytes())
    assert draft["human_reviewed"] is False
    draft["human_reviewed"] = True
    for row in draft["rows"]:
        row.update(reviewer_kind="human", reviewer="synthetic test fixture", reviewed_at=started,
                   notes="Synthetic statement for verifying the native CLI lifecycle")
        row.update(dict.fromkeys(audit.OUTCOMES, True))
        row["unsupported_claims"] = False
        for point in row["required_points"]:
            point.update(covered=True, notes="Synthetic covered point")
        row["citation_reviews"][0]["claims"] = [
            {"start": 0, "end": len(answer), "supported": True, "notes": "Synthetic citation support"}
        ]
    approvals = tmp_path / "approvals.json"
    approvals.write_text(json.dumps(draft), encoding="utf-8")
    output = tmp_path / "answer-metrics.json"
    assert audit.main(["finalize", *shared, "--reviewed-answers", str(approvals), "--output", str(output)]) == 0
    report = json.loads(output.read_bytes())
    assert report["answer_count"] == 3 and report["case_count"] == 1
    assert all(report["arms"][scheme]["overall"]["citation_claim_support"]["rate"] == 1 for scheme in schemes)
    assert {path.name: path.read_bytes() for path in bundle.iterdir()} == raw_before
