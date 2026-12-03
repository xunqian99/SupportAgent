"""Metrics must use explicit independent answer reviews, including failed rows."""

import importlib
from copy import deepcopy
from pathlib import Path

import pytest


@pytest.fixture
def metrics(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "scripts"))
    return importlib.import_module("finalize_support_diagnosis_metrics")


def fixture(metrics):
    rows = [{"case_id": "fixture-case", "arm": arm, "answer": "explicit synthetic answer" if i == 0 else None,
             "status": "completed" if i == 0 else "failed", "seconds": 3 + i, "tool_calls": 2 if i == 0 else None,
             "provider_calls": [{"usage": {"input_tokens": 10, "output_tokens": 5}}] if i == 0 else [{"usage": None}]}
            for i, arm in enumerate(("fixed_workflow", "react"))]
    review = {"schema_version": "support-diagnosis-answer-review-draft-v1", "result_sha256": "a" * 64,
              "human_reviewed": True, "rows": [{"case_id": row["case_id"], "arm": row["arm"],
                "answer_sha256": metrics.fingerprint(row["answer"]), "reviewer": "Synthetic test reviewer",
                "reviewed_at": "2026-11-30T00:00:00+00:00", "required_points": [{"point": "test point", "covered": i == 0, "notes": "fixture"}],
                "citation_support": False, "scope_respected": True, "unsupported_claims": False,
                "conclusion_appropriate": i == 0, "notes": "synthetic test declaration"} for i, row in enumerate(rows)]}
    template = deepcopy(review)
    template["human_reviewed"] = False
    return {"rows": rows, "split": "dev", "formal_quality_evaluation": False}, template, review


def test_unsigned_review_cannot_create_metrics(metrics):
    result, template, _ = fixture(metrics)
    with pytest.raises(ValueError, match="independent_answer_review_required"):
        metrics.summarize(result, template, template, result_sha256="a" * 64)


@pytest.mark.parametrize("change", ["missing_row", "duplicate", "answer", "point", "unsigned_row", "bad_boolean", "naive_time"])
def test_review_must_match_every_answer_and_every_point(metrics, change):
    result, template, review = fixture(metrics)
    row = review["rows"][0]
    if change == "missing_row":
        review["rows"].pop()
    elif change == "duplicate":
        review["rows"][-1] = row
    elif change == "answer":
        row["answer_sha256"] = "b" * 64
    elif change == "point":
        row["required_points"][0]["point"] = "changed"
    elif change == "unsigned_row":
        row["reviewer"] = None
    elif change == "bad_boolean":
        row["citation_support"] = 1
    else:
        row["reviewed_at"] = "2026-11-30T00:00:00"
    with pytest.raises(ValueError):
        metrics.summarize(result, template, review, result_sha256="a" * 64)


def test_metrics_keep_failed_arm_and_report_unknown_tokens(metrics):
    result, template, review = fixture(metrics)
    before = deepcopy(result)
    report = metrics.summarize(result, template, review, result_sha256="a" * 64)
    assert report["case_count"] == 1 and report["answer_count"] == 2
    fixed, react = report["arms"]["fixed_workflow"], report["arms"]["react"]
    assert fixed["required_point_coverage"] == 1 and react["required_point_coverage"] == 0
    assert react["completed_rate"] == 0 and react["failed_count"] == 1
    assert fixed["reported_tokens"] == 15 and react["reported_tokens"] is None
    assert react["unknown_usage_calls"] == 1 and result == before


def citation_fixture(metrics):
    result, template, review = fixture(metrics)
    answer = "这是显式合成夹具结论。[O1]"
    citation = {"id": "O1", "kind": "runtime", "observation_id": "fixture-observation"}
    result["rows"][0].update(answer=answer, citations=[citation])
    entry = {"id": "O1", "citation_sha256": metrics.fingerprint(citation), "claims": [
        {"start": 0, "end": len(answer), "supported": True, "notes": "Explicit synthetic pair review"}]}
    for workbook in (template, review):
        workbook["rows"][0]["answer_sha256"] = metrics.fingerprint(answer)
        workbook["rows"][0]["citation_reviews"] = [deepcopy(entry)]
        workbook["rows"][0]["citation_support"] = True
    template["rows"][0]["citation_reviews"][0]["claims"] = []
    return result, template, review


def test_citation_support_counts_reviewed_claim_pairs(metrics):
    result, template, review = citation_fixture(metrics)
    report = metrics.summarize(result, template, review, result_sha256="a" * 64)
    fixed = report["arms"]["fixed_workflow"]
    assert fixed["reviewed_citation_claim_pairs"] == 1 and fixed["citation_claim_support_rate"] == 1
    assert report["arms"]["react"]["citation_claim_support_rate"] is None


@pytest.mark.parametrize("change", ["missing", "wrong_identity", "range", "omitted_reference", "unknown_reference"])
def test_citation_reviews_cannot_skip_a_reference_or_borrow_an_identity(metrics, change):
    result, template, review = citation_fixture(metrics)
    row = review["rows"][0]
    entry = row["citation_reviews"][0]
    if change == "missing":
        entry["claims"] = []
    elif change == "wrong_identity":
        entry["citation_sha256"] = "b" * 64
    elif change == "range":
        entry["claims"][0]["end"] = 999999
    elif change == "omitted_reference":
        entry["claims"][0]["end"] = 2
    else:
        result["rows"][0]["answer"] += " [O999]"
        for workbook in (template, review):
            workbook["rows"][0]["answer_sha256"] = metrics.fingerprint(result["rows"][0]["answer"])
    with pytest.raises(ValueError):
        metrics.summarize(result, template, review, result_sha256="a" * 64)


def test_provider_reported_total_does_not_become_unknown_for_embedding_usage(metrics):
    result, template, review = fixture(metrics)
    result["rows"][0]["provider_calls"] = [{"usage": {"prompt_tokens": 17, "total_tokens": 17}}]
    report = metrics.summarize(result, template, review, result_sha256="a" * 64)
    assert report["arms"]["fixed_workflow"]["reported_tokens"] == 17
