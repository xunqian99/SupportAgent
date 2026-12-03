"""Result integrity is checked against declared inputs, not optimistic rows.

All cases below use local declarations and temporary files.  No model,
database or human review is exercised; root runs the red/green checks.
"""

from __future__ import annotations

from copy import deepcopy

import pytest

from .test_s6_result_manifest import CASES, bound_config, result_value, validate


@pytest.mark.parametrize("split", ["holdout", "invented", None])
def test_result_split_must_match_selected_case_split(split):
    value = result_value()
    value["split"] = split
    with pytest.raises(ValueError):
        validate(value, expected_config=bound_config(), expected_cases=CASES)


@pytest.mark.parametrize("field,value", [
    ("started_at", "not-a-date"),
    ("started_at", "2026-11-30T04:00:00"),
    ("finished_at", "2026-11-30T03:59:59+00:00"),
])
def test_result_time_window_requires_timezone_and_order(field, value):
    result = result_value()
    result[field] = value
    with pytest.raises(ValueError):
        validate(result, expected_config=bound_config(), expected_cases=CASES)


def test_selected_cases_fingerprint_is_checked_without_config():
    value = result_value()
    cases = deepcopy(CASES)
    cases[0]["question"] = "Changed input with the same selected case id"
    with pytest.raises(ValueError):
        validate(value, expected_cases=cases)


def test_rank_metrics_are_recomputed_when_gold_is_declared():
    cases = deepcopy(CASES)
    cases[0]["expected_chunk_ids"] = ["fixture-chunk-1"]
    cases[1]["expected_chunk_ids"] = []
    value = result_value(cases=cases)
    value["rows"][0]["retrieved_chunk_ids"] = ["wrong-chunk"]
    with pytest.raises(ValueError):
        validate(value, expected_config=bound_config(), expected_cases=cases)


def test_empty_gold_does_not_allow_numeric_retrieval_metrics():
    cases = deepcopy(CASES)
    cases[0]["expected_chunk_ids"] = ["fixture-chunk-1"]
    cases[1]["expected_chunk_ids"] = []
    value = result_value(cases=cases)
    value["rows"][3].update(recall_at_10=0.0, mrr=0.0)
    with pytest.raises(ValueError):
        validate(value, expected_config=bound_config(), expected_cases=cases)


@pytest.mark.parametrize("mutation", ["unknown_usage", "wrong_sum", "unknown_field", "non_object"])
def test_provider_audit_is_strict_and_agrees_with_total_usage(mutation):
    value = result_value()
    row = value["rows"][0]
    if mutation == "unknown_usage":
        row["provider_calls"][0]["usage"] = None
    elif mutation == "wrong_sum":
        row["provider_calls"][0]["usage"] = {
            "input_tokens": 1, "output_tokens": 1, "total_tokens": 2,
        }
    elif mutation == "unknown_field":
        row["provider_calls"][0]["raw_response"] = "unlisted provider response"
    else:
        row["provider_calls"] = ["not an audit object"]
    with pytest.raises(ValueError):
        validate(value, expected_config=bound_config(), expected_cases=CASES)


@pytest.mark.parametrize("calls", [True, -1, 3, 99])
def test_logical_call_count_is_exact_nonnegative_and_within_scheme_budget(calls):
    value = result_value()
    value["rows"][0]["logical_provider_calls"] = calls
    with pytest.raises(ValueError):
        validate(value, expected_config=bound_config(), expected_cases=CASES)


@pytest.mark.parametrize("field,value", [("status", {}), ("scheme", []), ("case_id", {})])
def test_wrong_json_field_types_raise_validation_error_not_type_error(field, value):
    result = result_value()
    result["rows"][0][field] = value
    with pytest.raises(ValueError):
        validate(result, expected_config=bound_config(), expected_cases=CASES)


def test_reviewed_question_flag_cannot_certify_generated_answer_quality():
    result = result_value()
    result["human_reviewed"] = True
    result["formal_quality_evaluation"] = True
    with pytest.raises(ValueError):
        validate(result, expected_config=bound_config(), expected_cases=CASES)


def test_missing_optional_counter_cannot_bypass_actual_call_limit():
    result = result_value()
    row = result["rows"][0]
    row["provider_calls"] = row["provider_calls"] * 3
    row["usage"] = {"input_tokens": 30, "output_tokens": 15, "total_tokens": 45}
    with pytest.raises(ValueError):
        validate(result, expected_config=bound_config(), expected_cases=CASES)

