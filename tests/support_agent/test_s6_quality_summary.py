"""TC-QUALITY. Local arithmetic fixtures never require an experiment or model."""

import json
import runpy
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts/rag_quality.py"


@pytest.fixture
def summarize():
    return runpy.run_path(str(SCRIPT))["summarize"]


@pytest.fixture
def sample():
    def case(cid, split, category, refs, hits, supported, unsupported):
        return {
            "id": cid,
            "split": split,
            "category": category,
            "references": refs,
            "results": [
                {
                    "arm": "vector",
                    "config_id": "cfg",
                    "hits": hits,
                    "citation_supported": supported,
                    "unsupported": unsupported,
                }
            ],
        }

    return {
        "config_id": "cfg",
        "arms": ["vector"],
        "cases": [
            case("doc", "dev", "doc_qa", ["a", "b"], ["x", "x", "a", "b"], True, False),
            case("conflict", "holdout", "conflict", ["c"], [], None, None),
            case("gap", "dev", "unanswerable", ["z"], ["z"], None, True),
        ],
    }


def test_scores_macro_average_per_question_and_excludes_unanswerable(summarize, sample):
    report = summarize(sample, k=2)
    assert report["formal_quality_evaluation"] is False
    arm = report["arms"]["vector"]
    assert arm["answers"] == 3 and arm["ranking_cases"] == 2
    assert arm["recall_at_k"] == 0.25 and arm["mrr_at_k"] == 0.25
    assert arm["citation_support"] == {"positive": 1, "reviewed": 1, "unreviewed": 1, "rate": 1}
    assert arm["unsupported_assertion"] == {
        "positive": 1,
        "reviewed": 2,
        "unreviewed": 1,
        "rate": 0.5,
    }
    assert summarize(sample, k=3)["arms"]["vector"]["recall_at_k"] == 0.5


def test_reviews_have_independent_denominators_and_unknown_rate(summarize, sample):
    sample["cases"][1]["results"][0]["citation_supported"] = False
    arm = summarize(sample, split="holdout")["arms"]["vector"]
    assert arm["answers"] == 1 and arm["citation_support"]["rate"] == 0
    assert arm["unsupported_assertion"]["reviewed"] == 0
    assert arm["unsupported_assertion"]["rate"] is None
    sample["cases"] = [sample["cases"][2]]
    arm = summarize(sample)["arms"]["vector"]
    assert arm["ranking_cases"] == 0 and arm["recall_at_k"] is arm["mrr_at_k"] is None
    assert arm["citation_support"]["unreviewed"] == 0


@pytest.mark.parametrize(
    "change",
    [
        "mixed_config",
        "missing_arm",
        "duplicate_case",
        "duplicate_arm",
        "unknown_arm",
        "invalid_label",
        "empty_reference",
        "gap_has_citation_label",
    ],
)
def test_rejects_noncomparable_or_invalid_inputs(summarize, sample, change):
    case = sample["cases"][0]
    row = case["results"][0]
    if change == "mixed_config":
        row["config_id"] = "other"
    elif change == "missing_arm":
        sample["arms"].append("hybrid")
    elif change == "duplicate_case":
        sample["cases"].append(case)
    elif change == "duplicate_arm":
        case["results"].append(row)
    elif change == "unknown_arm":
        row["arm"] = "unknown"
    elif change == "invalid_label":
        row["unsupported"] = 1
    elif change == "empty_reference":
        case["references"] = []
    else:
        sample["cases"][2]["results"][0]["citation_supported"] = False
    with pytest.raises(ValueError):
        summarize(sample)


@pytest.mark.parametrize("k", [0, 11, True])
def test_rejects_invalid_cutoff(summarize, sample, k):
    with pytest.raises(ValueError):
        summarize(sample, k=k)


def test_demo_cli_needs_no_artifacts_and_exposes_no_quality_claim(tmp_path):
    completed = subprocess.run(
        [sys.executable, "-B", "-X", "utf8", str(SCRIPT), "--demo", "--k", "3"],
        cwd=tmp_path,
        capture_output=True,
        check=True,
    )
    result = json.loads(completed.stdout)
    assert result["source"] == "demo" and result["k"] == 3
    assert set(result["arms"]) == {"vector", "hybrid", "hybrid_rerank"}
    assert result["formal_quality_evaluation"] is False
    assert not list(tmp_path.iterdir())


def test_archive_cli_rejects_unbound_manifest(tmp_path):
    directory = tmp_path / "B07-ai-v24-retrieval-regression-first"
    directory.mkdir()
    (directory / "manifest.json").write_text("{}", encoding="utf-8")
    completed = subprocess.run(
        [sys.executable, "-B", "-X", "utf8", str(SCRIPT), "--v24", str(tmp_path)],
        capture_output=True,
        check=False,
    )
    assert completed.returncode != 0 and b"manifest.json" in completed.stderr
    assert not completed.stdout
