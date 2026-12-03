"""Freeze and preflight must retain the complete v2 runtime declaration.

All cases, reviewers, corpora and hashes here are mechanical test fixtures.
They never stand for reviewed project data and do not access external services.
"""

from __future__ import annotations

import hashlib
import json
from copy import deepcopy

import pytest

from techresearch.support.evaluation import (
    build_support_freeze,
    support_evaluation_gate,
    verify_support_freeze,
    write_support_freeze,
)
from techresearch.support.experiment_config_v2 import assemble_runtime_experiment_config

from .test_s6_evaluation import reviewed_case
from .test_s6_runtime_binding import bound_parts


def fixture_cases():
    """Explicit old-format reviewer declarations test mechanics, never truth."""
    return [
        reviewed_case("fixture-dev", family="fixture-dev-family", question="夹具开发题：如何核对队列？"),
        reviewed_case("fixture-holdout", family="fixture-holdout-family", split="holdout",
                      question="夹具保留题：如何核对连接？"),
    ]


def bound_config():
    return assemble_runtime_experiment_config(*bound_parts())


def digest(value):
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                     allow_nan=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def test_v2_freeze_round_trip_preserves_full_runtime_corpus_and_source_configuration(tmp_path):
    cases, actual = fixture_cases(), bound_config()
    before = deepcopy((cases, actual))
    frozen = build_support_freeze(cases, actual)

    assert frozen["config"] == actual
    assert set(frozen["config"]) == {"schema_version", "base_config", "runtime"}
    assert frozen["config"]["base_config"]["corpus"] == actual["base_config"]["corpus"]
    assert frozen["config"]["base_config"]["implementation"] == actual["base_config"]["implementation"]
    assert frozen["config"]["runtime"]["tokenizer"] == actual["runtime"]["tokenizer"]
    assert frozen["config_fingerprint"] == digest(actual)
    assert verify_support_freeze(frozen, actual, cases, split="holdout") is None
    destination = tmp_path / "freeze.json"
    assert write_support_freeze(frozen, destination) == destination
    restored = json.loads(destination.read_text(encoding="utf-8"))
    assert restored == frozen
    assert verify_support_freeze(restored, actual, cases, split="holdout") is None
    assert (cases, actual) == before


def test_old_full_v1_declarations_remain_compatible_with_offline_freeze_mechanics():
    cases, (actual, _) = fixture_cases(), bound_parts()
    frozen = build_support_freeze(cases, actual)
    assert frozen["config"] == actual
    assert verify_support_freeze(frozen, actual, cases, split="holdout") is None


@pytest.mark.parametrize("split", ["dev", "holdout"])
def test_v2_evaluation_gate_accepts_cases_override_without_reloading_a_jsonl_file(tmp_path, split):
    cases, actual = fixture_cases(), bound_config()
    frozen = build_support_freeze(cases, actual) if split == "holdout" else None
    missing = tmp_path / "must-not-be-read.jsonl"
    result = support_evaluation_gate(
        missing, split=split, actual=actual, freeze=frozen, cases_override=cases,
    )
    assert result["status"] == ("freeze_validated" if split == "holdout" else "configuration_validated")
    assert result["cases"] == 1 and result["split"] == split
    assert result["formal_ready"] is False and result["runtime_verified"] is False
    assert not missing.exists()


@pytest.mark.parametrize("mutation", ["source", "corpus", "runtime", "tokenizer"])
def test_valid_but_changed_v2_config_cannot_reuse_a_holdout_freeze(tmp_path, mutation):
    cases, actual = fixture_cases(), bound_config()
    frozen = build_support_freeze(cases, actual)
    base, runtime = deepcopy((actual["base_config"], actual["runtime"]))
    if mutation == "source":
        path = next(iter(base["implementation"]["source_sha256"]))
        previous = base["implementation"]["source_sha256"][path]
        base["implementation"]["source_sha256"][path] = "9" * 64 if previous != "9" * 64 else "8" * 64
    elif mutation == "corpus":
        base["corpus"]["snapshot_fingerprint"] = "8" * 64
        indexed = base["corpus"]["index_snapshot"]
        indexed["corpus_snapshot_fingerprint"] = "8" * 64
        indexed["fingerprint"] = digest({key: value for key, value in indexed.items() if key != "fingerprint"})
    elif mutation == "runtime":
        base["models"]["chat"]["model"] = "fixture-new-chat"
        runtime["models"]["chat_model"] = "fixture-new-chat"
    else:
        runtime["tokenizer"]["tokenizer_id"] = "fixture-new-tokenizer"
    changed = assemble_runtime_experiment_config(base, runtime)
    # Each changed declaration is itself structurally valid; only the frozen
    # experiment identity must reject it, rather than an unrelated shape gate.
    assert build_support_freeze(cases, changed)["config"] == changed
    with pytest.raises(ValueError):
        verify_support_freeze(frozen, changed, cases, split="holdout")
    with pytest.raises(ValueError):
        support_evaluation_gate(
            tmp_path / "unused.jsonl", split="holdout", actual=changed,
            freeze=frozen, cases_override=cases,
        )


@pytest.mark.parametrize("missing", ["base_config", "runtime"])
def test_v2_omitted_sections_are_rejected_by_freeze_and_dev_preflight(tmp_path, missing):
    cases, incomplete = fixture_cases(), bound_config()
    del incomplete[missing]
    with pytest.raises(ValueError):
        build_support_freeze(cases, incomplete)
    with pytest.raises(ValueError):
        support_evaluation_gate(
            tmp_path / "unused.jsonl", split="dev", actual=incomplete, cases_override=cases,
        )


def test_metadata_only_runtime_declaration_cannot_substitute_for_bound_actual(tmp_path):
    cases, metadata_only = fixture_cases(), bound_parts()[1]
    with pytest.raises(ValueError):
        build_support_freeze(cases, metadata_only)
    with pytest.raises(ValueError):
        support_evaluation_gate(
            tmp_path / "unused.jsonl", split="dev", actual=metadata_only, cases_override=cases,
        )


def test_resigning_a_runtime_mutation_in_the_saved_freeze_cannot_hide_holdout_drift():
    cases, actual = fixture_cases(), bound_config()
    frozen = build_support_freeze(cases, actual)
    changed = deepcopy(frozen)
    changed["config"]["runtime"]["tokenizer"]["counting_method"] = "fixture-other-counting-method"
    changed["config_fingerprint"] = digest(changed["config"])
    changed["fingerprint"] = digest({key: value for key, value in changed.items() if key != "fingerprint"})
    with pytest.raises(ValueError):
        verify_support_freeze(changed, actual, cases, split="holdout")
