"""New reviewed declarations must remain closed at formal evaluation gates.

All reviewer metadata below is a synthetic, in-memory test fixture. The real
unsigned packet and candidate question set are never signed or rewritten.
"""

from __future__ import annotations

from copy import deepcopy

import pytest

from techresearch.support.evaluation import build_support_freeze, validate_support_cases

from .experiment_config_fixture import full_config
from .test_s6_evaluation import reviewed_case
from .test_s6_review_finalize import reviewed_packet
from .test_s6_review_finalize import unsigned_packet as unsigned_packet
from .test_s6_review_finalize_contract import binding_for_version, set_gold


@pytest.fixture
def current_reviews(unsigned_packet):
    return reviewed_packet(unsigned_packet)


def formal_gate(case, gate):
    """A valid config and valid split prevent unrelated preflight rejection."""
    if gate == "validate":
        return validate_support_cases([case], require_review=True)
    return build_support_freeze([case], full_config())


@pytest.mark.parametrize("gate", ["validate", "freeze"])
def test_complete_current_review_is_accepted_without_altering_it(current_reviews, gate):
    case = deepcopy(next(row for row in current_reviews["cases"] if row["category"] == "doc_qa"))
    before = deepcopy(case)
    result = formal_gate(case, gate)
    assert result and case == before


@pytest.mark.parametrize("gate", ["validate", "freeze"])
def test_legacy_cases_without_new_review_fields_remain_compatible(gate):
    case = reviewed_case()
    assert not {"review_decision", "review_notes", "point_reviews"} & set(case)
    assert formal_gate(case, gate)


@pytest.mark.parametrize("gate", ["validate", "freeze"])
def test_current_source_bound_cases_cannot_be_downgraded_by_removing_all_review_fields(
    current_reviews, gate,
):
    case = deepcopy(current_reviews["cases"][0])
    for field in ("review_decision", "review_notes", "point_reviews"):
        del case[field]
    assert case["source_bindings"] and case["gold_bindings"]
    with pytest.raises(ValueError):
        formal_gate(case, gate)


@pytest.mark.parametrize("gate", ["validate", "freeze"])
@pytest.mark.parametrize("category", ["doc_qa", "unanswerable", "conflict"])
def test_incomplete_review_cannot_become_a_formal_sample_even_with_existing_gold(
    current_reviews, gate, category,
):
    case = deepcopy(next(row for row in current_reviews["cases"] if row["category"] == category))
    case["review_decision"] = "insufficient_evidence"
    case["point_reviews"][0]["gap"] = "Fixture evidence does not cover the complete requirement."
    with pytest.raises(ValueError):
        formal_gate(case, gate)


@pytest.mark.parametrize("gate", ["validate", "freeze"])
@pytest.mark.parametrize("field", ["review_decision", "review_notes", "point_reviews"])
def test_partial_new_review_contract_cannot_fall_back_to_legacy_validation(
    current_reviews, gate, field,
):
    case = deepcopy(current_reviews["cases"][0])
    del case[field]
    with pytest.raises(ValueError):
        formal_gate(case, gate)


@pytest.mark.parametrize("gate", ["validate", "freeze"])
@pytest.mark.parametrize("mutation", [
    "not-list", "empty", "non-object", "unknown-field", "missing-point", "unknown-chunk",
    "duplicate-chunk", "supported-gap",
])
def test_formal_gate_rejects_malformed_or_incomplete_point_reviews(current_reviews, gate, mutation):
    case = deepcopy(current_reviews["cases"][0])
    points = case["point_reviews"]
    if mutation == "not-list":
        case["point_reviews"] = None
    elif mutation == "empty":
        case["point_reviews"] = []
    elif mutation == "non-object":
        points[0] = None
    elif mutation == "unknown-field":
        points[0]["extension"] = "must not be ignored"
    elif mutation == "missing-point":
        points.pop()
    elif mutation == "unknown-chunk":
        points[0]["chunk_ids"] = ["not-the-reviewed-gold"]
    elif mutation == "duplicate-chunk":
        points[0]["chunk_ids"] *= 2
    else:
        points[0]["gap"] = "Fixture still lacks a required fact."
    with pytest.raises(ValueError):
        formal_gate(case, gate)


@pytest.mark.parametrize("gate", ["validate", "freeze"])
@pytest.mark.parametrize("category,decision", [
    ("doc_qa", "unanswerable"), ("doc_qa", "conflict"),
    ("unanswerable", "supported"), ("unanswerable", "conflict"),
    ("conflict", "supported"), ("conflict", "unanswerable"),
])
def test_formal_gate_requires_decision_to_match_the_original_category(
    current_reviews, gate, category, decision,
):
    case = deepcopy(next(row for row in current_reviews["cases"] if row["category"] == category))
    case["review_decision"] = decision
    with pytest.raises(ValueError):
        formal_gate(case, gate)


@pytest.mark.parametrize("gate", ["validate", "freeze"])
@pytest.mark.parametrize("mutation", ["no-gold", "one-version", "two-chunks-one-version"])
def test_formal_conflict_requires_two_distinct_version_evidence_positions(
    current_reviews, gate, mutation,
):
    case = deepcopy(next(row for row in current_reviews["cases"] if row["category"] == "conflict"))
    version_id = case["source_bindings"][0]["targets"][0]["source_version_id"]
    version = next(row for row in current_reviews["snapshot"]["versions"]
                   if row["source_version_id"] == version_id)
    case["review_decision"] = "conflict"
    if mutation == "no-gold":
        set_gold(case, [])
    elif mutation == "one-version":
        set_gold(case, [binding_for_version(version)])
    else:
        assert len(version["chunks"]) >= 2
        set_gold(case, [binding_for_version(version, chunk) for chunk in version["chunks"][:2]])
    with pytest.raises(ValueError):
        formal_gate(case, gate)


@pytest.mark.parametrize("gate", ["validate", "freeze"])
def test_two_version_conflict_fixture_can_pass_the_mechanical_formal_gate(current_reviews, gate):
    case = deepcopy(next(row for row in current_reviews["cases"] if row["category"] == "conflict"))
    targets = case["source_bindings"][0]["targets"]
    versions = {row["source_version_id"]: row for row in current_reviews["snapshot"]["versions"]}
    case["review_decision"] = "conflict"
    set_gold(case, [binding_for_version(versions[target["source_version_id"]]) for target in targets[:2]])
    assert len({gold["source_version_id"] for gold in case["gold_bindings"]}) == 2
    assert formal_gate(case, gate)


@pytest.mark.parametrize("gate", ["validate", "freeze"])
def test_unanswerable_fixture_can_pass_only_with_explicit_empty_gold_and_point_gaps(
    current_reviews, gate,
):
    case = deepcopy(next(row for row in current_reviews["cases"] if row["category"] == "unanswerable"))
    assert case["review_decision"] == "unanswerable" and not case["gold_bindings"]
    assert all(point["gap"] and not point["chunk_ids"] for point in case["point_reviews"])
    assert formal_gate(case, gate)


@pytest.mark.parametrize("gate", ["validate", "freeze"])
@pytest.mark.parametrize("mutation", [
    "chunk-only", "source-list", "version-object", "artifact-bool", "page-bool",
    "start-bool", "end-float", "position-integer", "unknown-field",
])
def test_formal_supported_gold_keeps_complete_strict_position_declarations(
    current_reviews, gate, mutation,
):
    case = deepcopy(next(row for row in current_reviews["cases"] if row["category"] == "doc_qa"))
    binding = case["gold_bindings"][0]
    if mutation == "chunk-only":
        case["gold_bindings"] = [{"chunk_id": binding["chunk_id"]}]
    elif mutation == "source-list":
        binding["source_id"] = []
    elif mutation == "version-object":
        binding["source_version_id"] = {}
    elif mutation == "artifact-bool":
        binding["artifact_id"] = True
    elif mutation == "page-bool":
        binding["page"] = True
    elif mutation == "start-bool":
        binding["start"] = False
    elif mutation == "end-float":
        binding["end"] = float(binding["end"])
    elif mutation == "position-integer":
        binding["position_verified"] = 1
    else:
        binding["extra-position-field"] = "not in the reviewed gold contract"
    with pytest.raises(ValueError):
        formal_gate(case, gate)


@pytest.mark.parametrize("gate", ["validate", "freeze"])
def test_formal_conflict_gold_cannot_drop_position_fields_after_packet_review(current_reviews, gate):
    case = deepcopy(next(row for row in current_reviews["cases"] if row["category"] == "conflict"))
    targets = case["source_bindings"][0]["targets"]
    versions = {row["source_version_id"]: row for row in current_reviews["snapshot"]["versions"]}
    case["review_decision"] = "conflict"
    set_gold(case, [binding_for_version(versions[target["source_version_id"]]) for target in targets[:2]])
    assert len({gold["source_version_id"] for gold in case["gold_bindings"]}) == 2
    del case["gold_bindings"][0]["start"]
    with pytest.raises(ValueError):
        formal_gate(case, gate)


@pytest.mark.parametrize("gate", ["validate", "freeze"])
@pytest.mark.parametrize("field,value", [
    ("reviewed_at", "tomorrow"),
    ("reviewed_at", "2026-11-29T14:00:00"),
    ("reviewed_at", "2026-11-29"),
    ("reviewer", " fixture-reviewer-with-padding "),
    ("reviewer", []),
])
def test_formal_new_review_keeps_iso_timezone_and_strict_reviewer_metadata(
    current_reviews, gate, field, value,
):
    case = deepcopy(next(row for row in current_reviews["cases"] if row["category"] == "doc_qa"))
    case[field] = value
    with pytest.raises(ValueError):
        formal_gate(case, gate)
