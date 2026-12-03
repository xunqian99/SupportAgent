import json
from argparse import Namespace
from copy import deepcopy

import pytest

from techresearch.support.evaluation import (
    build_support_candidate_cases,
    build_support_freeze,
    load_support_cases,
    support_evaluation_gate,
    validate_comparison_arms,
    validate_support_cases,
    verify_support_freeze,
    write_support_candidate_jsonl,
)

from .experiment_config_fixture import full_config


def reviewed_case(
    case_id="doc-1",
    *,
    family="doc-family-1",
    split="dev",
    category="doc_qa",
    expected_chunk_ids=None,
    question="worker 如何声明监听队列？",
):
    return {
        "id": case_id,
        "family": family,
        "split": split,
        "category": category,
        "question": question,
        "required_points": ["说明队列配置入口"],
        "reference_sources": ["celery-workers-v5.5.3"],
        "expected_chunk_ids": ["chunk-1"] if expected_chunk_ids is None else expected_chunk_ids,
        "human_reviewed": True,
        "reviewer": "reviewer-a",
        "reviewed_at": "2026-11-22T10:00:00Z",
    }


def test_unreviewed_or_cross_split_support_cases_are_blocked():
    cases = [
        reviewed_case(),
        reviewed_case("diag-1", family="doc-family-1", split="holdout"),
    ]
    with pytest.raises(ValueError, match="家族"):
        validate_support_cases(cases)

    cases[1]["family"] = "diag-family-1"
    cases[1]["human_reviewed"] = False
    with pytest.raises(ValueError, match="人工"):
        validate_support_cases(cases)


def test_unanswerable_case_requires_gap_metadata_but_no_gold_chunk():
    case = reviewed_case(
        "unknown-1",
        category="unanswerable",
        expected_chunk_ids=[],
    )
    validate_support_cases([case])
    case["reference_sources"] = []
    with pytest.raises(ValueError, match="参考证据"):
        validate_support_cases([case])


def test_reviewed_answerable_case_still_requires_real_gold_chunk():
    case = reviewed_case("reviewed-without-gold")
    case["expected_chunk_ids"] = []
    with pytest.raises(ValueError, match="参考片段"):
        validate_support_cases([case])


def test_candidate_writer_does_not_overwrite_reviewed_dataset(tmp_path):
    path = tmp_path / "candidates.jsonl"
    path.write_text(
        json.dumps(reviewed_case("already-reviewed"), ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="已审核"):
        write_support_candidate_jsonl(path)


def test_support_freeze_binds_dataset_split_and_runtime_config():
    cases = [reviewed_case(), reviewed_case("h-1", family="holdout-family", split="holdout", question="Redis连接失败时需要区分哪些错误？")]
    actual = full_config()
    frozen = build_support_freeze(cases, actual)
    assert frozen["frozen"] is True
    assert frozen["split_counts"] == {"dev": 1, "holdout": 1}

    verify_support_freeze(frozen, actual, cases, split="holdout")
    changed = deepcopy(actual)
    changed["models"]["chat"]["model"] = "fixture-chat-other-version"
    with pytest.raises(ValueError, match="冻结"):
        verify_support_freeze(frozen, changed, cases, split="holdout")


def test_support_jsonl_loader_reports_duplicate_ids_and_preserves_order(tmp_path):
    dataset = tmp_path / "cases.jsonl"
    cases = [reviewed_case("a"), reviewed_case("b", family="f2", question="任务超时需要核对哪些配置？")]
    dataset.write_text(
        "\n".join(json.dumps(case, ensure_ascii=False) for case in cases), encoding="utf-8"
    )
    loaded = load_support_cases(dataset, require_review=True)
    assert [case["id"] for case in loaded] == ["a", "b"]

    dataset.write_text(
        "\n".join(json.dumps(case, ensure_ascii=False) for case in [cases[0], cases[0]]),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="重复"):
        load_support_cases(dataset, require_review=False)


def test_candidate_gate_requires_explicit_unreviewed_mode(tmp_path):
    path = tmp_path / "candidates.jsonl"
    write_support_candidate_jsonl(path)
    with pytest.raises(ValueError, match="人工"):
        support_evaluation_gate(path, split="dev")
    result = support_evaluation_gate(path, split="dev", allow_unreviewed=True)
    assert result["status"] == "candidate_validated"
    assert result["cases"] == 30
    assert result["formal_ready"] is False
    assert result["runtime_verified"] is False


def test_candidate_builder_creates_balanced_unreviewed_dev_and_holdout_sets():
    cases = build_support_candidate_cases()
    assert len(cases) == 60
    assert sum(case["split"] == "dev" for case in cases) == 30
    assert sum(case["split"] == "holdout" for case in cases) == 30
    for split in ("dev", "holdout"):
        selected = [case for case in cases if case["split"] == split]
        assert sum(case["category"] == "doc_qa" for case in selected) == 12
        assert sum(case["category"] == "diagnosis" for case in selected) == 12
        assert sum(case["category"] in {"unanswerable", "conflict"} for case in selected) == 6
    assert all(case["human_reviewed"] is False for case in cases)
    assert {case["family"] for case in cases if case["split"] == "dev"}.isdisjoint(
        {case["family"] for case in cases if case["split"] == "holdout"}
    )
    validate_support_cases(cases, require_review=False)


def comparison_arm(scheme, *, experiment="retrieval", **conditions):
    return {
        "experiment": experiment,
        "scheme": scheme,
        "conditions": {
            "model": "qwen-plus-2026-01",
            "snapshot": "sources-1",
            "question_set": "questions-1",
            "prompt": "prompt-1",
            **conditions,
        },
    }


def test_comparison_arms_require_same_conditions_within_an_experiment():
    arms = [comparison_arm("vector"), comparison_arm("hybrid")]
    result = validate_comparison_arms(arms)
    assert result["experiment"] == "retrieval"
    assert result["schemes"] == ["vector", "hybrid"]

    with pytest.raises(ValueError, match="不可比"):
        validate_comparison_arms(
            [comparison_arm("vector"), comparison_arm("hybrid", model="qwen-plus-older")]
        )


def test_parsing_retrieval_and_diagnosis_cannot_share_a_comparison_group():
    with pytest.raises(ValueError, match="实验类型"):
        validate_comparison_arms(
            [comparison_arm("docling", experiment="parsing"), comparison_arm("vector")]
        )


def test_diagnosis_arms_must_pin_the_same_fault_start_state():
    arms = [
        comparison_arm("checklist", experiment="diagnosis", fault_scenario="F01"),
        comparison_arm("react", experiment="diagnosis", fault_scenario="F01"),
    ]
    assert validate_comparison_arms(arms)["fault_scenario"] == "F01"
    with pytest.raises(ValueError, match="故障起始"):
        validate_comparison_arms(
            [
                arms[0],
                comparison_arm("react", experiment="diagnosis", fault_scenario="F04"),
            ]
        )


@pytest.mark.asyncio
async def test_support_execute_refuses_unreviewed_candidates_before_provider_calls():
    from techresearch.cli import support_evaluate

    args = Namespace(
        dataset="data/support-agent/evaluation/candidates.jsonl",
        split="dev",
        freeze=None,
        actual=None,
        allow_unreviewed=True,
        execute=True,
        username=None,
        scheme="all",
        ablation="none",
        output="artifacts/experiments/support.json",
    )
    with pytest.raises(ValueError, match="正式实验"):
        await support_evaluate(args)


def test_reviewed_case_fixture_preserves_explicit_empty_gold_list():
    assert reviewed_case(category="unanswerable", expected_chunk_ids=[])["expected_chunk_ids"] == []
