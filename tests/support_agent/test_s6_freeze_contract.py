"""L5a freeze declarations: explicit fixtures, no real human labels or models."""

import hashlib
import json
from collections import Counter
from copy import deepcopy

import pytest

from techresearch.support.evaluation import (
    build_support_freeze,
    support_evaluation_gate,
    verify_support_freeze,
)

from .experiment_config_fixture import full_config
from .test_s6_evaluation import reviewed_case


def digest(value):
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def reseal(value):
    result = deepcopy(value)
    result["fingerprint"] = digest({key: item for key, item in result.items() if key != "fingerprint"})
    return result


def fixture_cases():
    # These declarations test mechanics; they are not reviewed project data.
    return [
        reviewed_case("dev-doc", family="fixture-dev-doc", question="夹具开发题：如何核对监听队列？"),
        reviewed_case("holdout-doc", family="fixture-holdout-doc", split="holdout", question="夹具保留题：如何核对数据库连接？"),
        reviewed_case("dev-gap", family="fixture-dev-gap", category="unanswerable", question="夹具缺口题：缺少日志时能确认根因吗？"),
        reviewed_case("holdout-conflict", family="fixture-holdout-conflict", split="holdout", category="conflict", question="夹具冲突题：如何保留相反采样结果？"),
    ]


def expected_freeze(cases, config, selected=None):
    ids = [case["id"] for case in cases]
    chosen = ids if selected is None else [item for item in ids if item in selected]
    return reseal({
        "schema_version": "support-retrieval-freeze-v1", "frozen": True,
        "config": deepcopy(config), "config_fingerprint": digest(config),
        "dataset_fingerprint": digest(cases),
        "split_counts": dict(sorted(Counter(case["split"] for case in cases).items())),
        "families_fingerprint": digest(sorted({(case["family"], case["split"]) for case in cases})),
        "selection": {
            "input_case_ids": ids, "selected_case_ids": chosen,
            "excluded_case_ids": [item for item in ids if item not in chosen],
        },
    })


def test_full_freeze_has_exact_versioned_envelope_and_all_independent_fingerprints():
    cases, config = fixture_cases(), full_config()
    before = deepcopy((cases, config))
    frozen = build_support_freeze(cases, config)
    assert frozen == expected_freeze(cases, config)
    assert verify_support_freeze(frozen, config, cases) is None
    assert (cases, config) == before
    config["models"]["chat"]["model"] = "fixture-changed-after-build"
    cases[0]["required_points"].append("changed after build")
    assert frozen == expected_freeze(*before)


@pytest.mark.parametrize("actual", [None, {}, [], {"snapshot": "old", "models": "old"}])
def test_freeze_builder_requires_complete_actual_instead_of_accepting_empty_or_legacy_declarations(actual):
    with pytest.raises(ValueError):
        build_support_freeze(fixture_cases(), actual)


@pytest.mark.parametrize("actual", [None, {}, {"models": "only-one-legacy-key"}])
def test_actual_cannot_be_omitted_or_reduced_when_verifying_an_original_freeze(actual):
    cases, config = fixture_cases(), full_config()
    frozen = build_support_freeze(cases, config)
    with pytest.raises(ValueError):
        verify_support_freeze(frozen, actual, cases)


@pytest.mark.parametrize("field", [
    "schema_version", "experiment", "owner_id", "schemes", "corpus", "models", "retrieval",
    "prompts", "implementation", "execution_policy",
])
def test_freeze_build_and_verify_require_each_full_config_field(field):
    cases, config = fixture_cases(), full_config()
    frozen = build_support_freeze(cases, config)
    incomplete = deepcopy(config)
    incomplete.pop(field)
    with pytest.raises(ValueError):
        build_support_freeze(cases, incomplete)
    with pytest.raises(ValueError):
        verify_support_freeze(frozen, incomplete, cases)


@pytest.mark.parametrize("path", [
    ("corpus", "index_snapshot"),
    ("models", "chat", "generate", "max_tokens_policy"),
    ("models", "chat", "stream", "stream_usage"),
    ("models", "embedding", "profile"),
    ("models", "rerank", "return_documents"),
    ("models", "http", "retry_transport_errors"),
    ("retrieval", "lexical_profile"),
    ("prompts", "citation_validation_sha256"),
    ("implementation", "source_sha256"),
    ("execution_policy", "retrieval_output_limit"),
])
def test_freeze_rejects_required_nested_configuration_omissions(path):
    config = full_config()
    parent = config
    for key in path[:-1]:
        parent = parent[key]
    parent.pop(path[-1])
    with pytest.raises(ValueError):
        build_support_freeze(fixture_cases(), config)


@pytest.mark.parametrize("path,value", [
    (("models", "chat", "model"), "fixture-other-chat"),
    (("models", "chat", "endpoint_sha256"), "a" * 64),
    (("models", "rerank", "model"), "fixture-other-reranker"),
    (("prompts", "compose_system_sha256"), "b" * 64),
    (("implementation", "uv_lock_sha256"), "c" * 64),
])
def test_valid_but_different_complete_actual_configuration_cannot_reuse_freeze(path, value):
    cases, config = fixture_cases(), full_config()
    frozen = build_support_freeze(cases, config)
    changed = deepcopy(config)
    parent = changed
    for key in path[:-1]:
        parent = parent[key]
    assert parent[path[-1]] != value
    parent[path[-1]] = value
    with pytest.raises(ValueError):
        verify_support_freeze(frozen, changed, cases)


@pytest.mark.parametrize("change", ["unknown", "temperature_float", "temperature_bool", "nan"])
def test_freeze_rejects_unknown_fields_and_python_equal_or_nonfinite_json_values(change):
    config = full_config()
    if change == "unknown":
        config["unverified_extension"] = "must not be silently accepted"
    else:
        config["models"]["chat"]["temperature"] = {
            "temperature_float": 0.0, "temperature_bool": False, "nan": float("nan"),
        }[change]
    with pytest.raises(ValueError):
        build_support_freeze(fixture_cases(), config)


@pytest.mark.parametrize("field", [
    "schema_version", "frozen", "config", "config_fingerprint", "dataset_fingerprint",
    "split_counts", "families_fingerprint", "selection", "fingerprint",
])
def test_verifier_rejects_each_missing_freeze_envelope_field_even_after_resealing(field):
    cases, config = fixture_cases(), full_config()
    frozen = expected_freeze(cases, config)
    frozen.pop(field)
    if field != "fingerprint":
        frozen = reseal(frozen)
    with pytest.raises(ValueError):
        verify_support_freeze(frozen, config, cases)


@pytest.mark.parametrize("change", [
    "old_schema", "extra_field", "frozen_integer", "config_hash", "dataset_hash", "family_hash",
    "split_count_float", "config_model", "config_temperature_float", "selection_overlap", "selection_drop",
])
def test_resigning_an_inconsistent_freeze_does_not_bypass_independent_checks(change):
    cases, config = fixture_cases(), full_config()
    frozen = expected_freeze(cases, config)
    if change == "old_schema":
        frozen["schema_version"] = "support-agent-eval-v1"
    elif change == "extra_field":
        frozen["legacy_snapshot"] = "must be rejected"
    elif change == "frozen_integer":
        frozen["frozen"] = 1
    elif change in {"config_hash", "dataset_hash", "family_hash"}:
        field = {"config_hash": "config_fingerprint", "dataset_hash": "dataset_fingerprint",
                 "family_hash": "families_fingerprint"}[change]
        frozen[field] = "0" * 64
    elif change == "split_count_float":
        frozen["split_counts"]["dev"] = float(frozen["split_counts"]["dev"])
    elif change in {"config_model", "config_temperature_float"}:
        field = "model" if change == "config_model" else "temperature"
        frozen["config"]["models"]["chat"][field] = "fixture-other-chat" if field == "model" else 0.0
        frozen["config_fingerprint"] = digest(frozen["config"])
    elif change == "selection_overlap":
        frozen["selection"]["excluded_case_ids"] = ["dev-doc"]
    else:
        frozen["selection"]["input_case_ids"].pop()
    frozen = reseal(frozen)
    with pytest.raises(ValueError):
        verify_support_freeze(frozen, config, cases)


def test_explicit_case_ids_keep_original_order_and_bind_entire_input_dataset():
    cases, config = fixture_cases(), full_config()
    requested = ["holdout-doc", "dev-doc"]
    before = deepcopy((cases, config, requested))
    frozen = build_support_freeze(cases, config, case_ids=requested)
    assert frozen == expected_freeze(cases, config, requested)
    assert frozen["selection"]["selected_case_ids"] == ["dev-doc", "holdout-doc"]
    verify_support_freeze(frozen, config, cases, case_ids=requested)
    assert (cases, config, requested) == before
    with pytest.raises(ValueError):
        verify_support_freeze(frozen, config, cases)
    changed = deepcopy(cases)
    changed[-1]["required_points"].append("unselected input still belongs to frozen question set")
    with pytest.raises(ValueError):
        verify_support_freeze(frozen, config, changed, case_ids=requested)


@pytest.mark.parametrize("ids", [[], ["dev-doc", "dev-doc"], ["unknown"], "dev-doc", [None], False])
def test_invalid_explicit_case_selection_is_not_silently_replaced_with_all_cases(ids):
    cases, config = fixture_cases(), full_config()
    with pytest.raises(ValueError):
        build_support_freeze(cases, config, case_ids=ids)


def test_selected_diagnosis_is_rejected_and_unselected_diagnosis_stays_in_scope_metadata():
    cases, config = fixture_cases(), full_config()
    cases.append(reviewed_case("diagnosis", family="fixture-diagnosis", category="diagnosis", question="夹具诊断题：应先采样哪些运行证据？"))
    with pytest.raises(ValueError):
        build_support_freeze(cases, config)
    frozen = build_support_freeze(cases, config, case_ids=["dev-doc", "holdout-doc"])
    assert frozen["selection"]["excluded_case_ids"] == ["dev-gap", "holdout-conflict", "diagnosis"]
    verify_support_freeze(frozen, config, cases, case_ids=["dev-doc", "holdout-doc"])


@pytest.mark.parametrize("change", ["unreviewed", "missing_reviewer", "family_leak", "duplicate_id"])
def test_all_input_cases_are_validated_even_when_invalid_case_is_excluded(change):
    cases = fixture_cases()
    if change == "unreviewed":
        cases[-1]["human_reviewed"] = False
    elif change == "missing_reviewer":
        cases[-1]["reviewer"] = None
    elif change == "family_leak":
        cases[-1]["family"] = cases[0]["family"]
    else:
        cases[-1]["id"] = cases[0]["id"]
    with pytest.raises(ValueError):
        build_support_freeze(cases, full_config(), case_ids=["dev-doc", "holdout-doc"])


def test_holdout_requires_a_selected_holdout_case_instead_of_any_input_holdout_case():
    cases, config = fixture_cases(), full_config()
    frozen = build_support_freeze(cases, config, case_ids=["dev-doc"])
    with pytest.raises(ValueError):
        verify_support_freeze(frozen, config, cases, case_ids=["dev-doc"])
    verify_support_freeze(frozen, config, cases, split="dev", case_ids=["dev-doc"])


def write_cases(tmp_path, cases):
    path = tmp_path / "fixture-cases.jsonl"
    path.write_text("\n".join(json.dumps(case, ensure_ascii=False) for case in cases) + "\n", encoding="utf-8")
    return path


@pytest.mark.parametrize("configured", [False, True])
def test_reviewed_dev_gate_reports_declaration_checks_without_runtime_or_formal_readiness(tmp_path, configured):
    path = write_cases(tmp_path, fixture_cases())
    result = support_evaluation_gate(path, split="dev", actual=full_config() if configured else None)
    assert result["status"] == ("configuration_validated" if configured else "dataset_validated")
    assert result["formal_ready"] is False and result["runtime_verified"] is False
    assert result["freeze_checked"] is False


@pytest.mark.parametrize("actual", [None, {}])
def test_holdout_gate_cannot_report_success_by_substituting_an_empty_actual(tmp_path, actual):
    cases, config = fixture_cases(), full_config()
    path = write_cases(tmp_path, cases)
    frozen = build_support_freeze(cases, config)
    with pytest.raises(ValueError):
        support_evaluation_gate(path, split="holdout", freeze=frozen, actual=actual)


def test_holdout_gate_is_only_a_freeze_declaration_check_and_never_allows_unreviewed_mode(tmp_path):
    cases, config = fixture_cases(), full_config()
    path = write_cases(tmp_path, cases)
    frozen = build_support_freeze(cases, config)
    result = support_evaluation_gate(path, split="holdout", freeze=frozen, actual=config)
    assert result["status"] == "freeze_validated" and result["freeze_checked"] is True
    assert result["formal_ready"] is False and result["runtime_verified"] is False
    with pytest.raises(ValueError):
        support_evaluation_gate(path, split="holdout", freeze=frozen, actual=config, allow_unreviewed=True)


@pytest.mark.parametrize("change", ["frozen_schemes_tuple", "frozen_selection_tuple", "case_gold_tuple"])
def test_freeze_does_not_coerce_python_containers_into_valid_json_declarations(change):
    cases, config = fixture_cases(), full_config()
    frozen = build_support_freeze(cases, config)
    if change == "case_gold_tuple":
        cases[0]["expected_chunk_ids"] = tuple(cases[0]["expected_chunk_ids"])
        with pytest.raises(ValueError):
            build_support_freeze(cases, config)
    else:
        if change == "frozen_schemes_tuple":
            frozen["config"]["schemes"] = tuple(frozen["config"]["schemes"])
        else:
            frozen["selection"]["selected_case_ids"] = tuple(frozen["selection"]["selected_case_ids"])
        with pytest.raises(ValueError):
            verify_support_freeze(frozen, config, cases)


def test_offline_gate_reports_a_container_split_as_a_value_error(tmp_path):
    path = write_cases(tmp_path, fixture_cases())
    with pytest.raises(ValueError):
        support_evaluation_gate(path, split=[])
