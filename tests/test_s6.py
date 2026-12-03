import pytest

from techresearch.evaluation import aggregate, retrieval_metrics, validate_dataset


def test_recall_mrr_and_unanswerable_are_not_conflated():
    result = retrieval_metrics(["x", "b", "a"], ["a", "b", "c"], 10)
    assert result["recall_at_10"] == pytest.approx(2 / 3)
    assert result["mrr"] == 0.5
    assert retrieval_metrics(["x"], [], 10)["recall_at_10"] is None


def test_failures_stay_in_completion_denominator_and_unknown_usage_is_not_zero():
    result = aggregate(
        [
            {"status": "completed", "seconds": 2, "tokens": 100},
            {"status": "failed", "seconds": 1, "tokens": None, "error": "provider"},
        ]
    )
    assert result["completion_rate"] == 0.5
    assert result["unknown_usage_runs"] == 1
    assert result["failure_reasons"] == {"provider": 1}
    assert result["citation_support_rate"] is None


def test_null_human_labels_can_be_aggregated_before_review():
    result = aggregate(
        [
            {"status": "partial", "tokens": None, "human_labels": None},
            {
                "status": "completed",
                "tokens": 12,
                "human_labels": {
                    "reviewer": "reviewer-a",
                    "citations_judged": 2,
                    "citations_supported": 1,
                    "points_total": 4,
                    "points_covered": 3,
                },
            },
        ]
    )
    assert result["human_labeled_runs"] == 1
    assert result["citation_support_rate"] == 0.5
    assert result["required_point_coverage"] == 0.75
    assert result["unknown_usage_runs"] == 1


def test_family_leakage_and_unreviewed_cases_block_official_evaluation():
    cases = [
        {"id": "a", "family": "same", "split": "dev", "human_reviewed": False},
        {"id": "b", "family": "same", "split": "test", "human_reviewed": True},
    ]
    with pytest.raises(ValueError, match="家族"):
        validate_dataset(cases)
    cases[1]["family"] = "other"
    with pytest.raises(ValueError, match="人工"):
        validate_dataset(cases)


def test_heldout_requires_matching_freeze_and_complete_labels(tmp_path):
    from techresearch.evaluation import verify_freeze

    with pytest.raises(ValueError, match="冻结"):
        verify_freeze(None, {"snapshot": "s"})
    with pytest.raises(ValueError, match="不匹配"):
        verify_freeze({"snapshot": "old", "frozen": True}, {"snapshot": "new"})


def test_candidate_dataset_is_120_balanced_and_does_not_claim_human_review():
    import json
    from pathlib import Path

    cases = [
        json.loads(line)
        for line in Path("data/evaluation/candidates.jsonl")
        .read_text(encoding="utf-8")
        .splitlines()
    ]
    assert len(cases) == 120
    assert sum(case["split"] == "dev" for case in cases) == 60
    assert sum(case["split"] == "test" for case in cases) == 60
    assert all(
        not case["human_reviewed"] and case["required_points"] and case["reference_sources"]
        for case in cases
    )
    validate_dataset(cases, require_review=False)
