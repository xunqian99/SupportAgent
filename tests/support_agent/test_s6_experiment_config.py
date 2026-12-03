"""L5a validates full retrieval experiment declarations without runtime access."""

from __future__ import annotations

import hashlib
import json
from copy import deepcopy

import pytest

from techresearch.support.experiment_config import validate_retrieval_experiment_config

from .experiment_config_fixture import REQUIRED_SOURCE_PATHS, full_config


def at(value, path):
    for name in path:
        value = value[name]
    return value


def replace(value, path, replacement):
    parent = at(value, path[:-1])
    parent[path[-1]] = replacement


def seal_index(value):
    indexed = value["corpus"]["index_snapshot"]
    indexed["fingerprint"] = hashlib.sha256(json.dumps(
        {key: item for key, item in indexed.items() if key != "fingerprint"},
        ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False,
    ).encode("utf-8")).hexdigest()


def test_complete_retrieval_configuration_is_accepted_as_a_detached_json_copy():
    declared = full_config()
    before = deepcopy(declared)
    checked = validate_retrieval_experiment_config(declared)
    assert checked == before and checked is not declared
    assert declared == before
    declared["models"]["chat"]["model"] = "changed-after-validation"
    declared["corpus"]["index_snapshot"]["versions"][0]["chunk_digest"] = "f" * 64
    assert checked == before
    checked["retrieval"]["lexical_profile"]["dictionary_sha256"] = "e" * 64
    assert declared["retrieval"]["lexical_profile"]["dictionary_sha256"] == before["retrieval"]["lexical_profile"]["dictionary_sha256"]


def test_additional_valid_source_module_hash_is_preserved_without_reading_files():
    declared = full_config()
    declared["implementation"]["source_sha256"]["src/techresearch/support/fixture_extra.py"] = "9" * 64
    assert validate_retrieval_experiment_config(declared) == declared


@pytest.mark.parametrize("declared", [None, [], {}, "not-a-config", True])
def test_empty_or_non_object_configuration_is_rejected(declared):
    with pytest.raises(ValueError):
        validate_retrieval_experiment_config(declared)


@pytest.mark.parametrize("path", [
    ("owner_id",), ("corpus", "index_snapshot"), ("models", "chat"),
    ("models", "embedding"), ("models", "rerank"), ("models", "http"),
    ("retrieval", "lexical_profile"), ("prompts", "citation_validation_sha256"),
    ("implementation", "uv_lock_sha256"), ("execution_policy", "case_timeout_seconds"),
    ("models", "chat", "generate", "max_tokens_policy"),
    ("models", "chat", "stream", "stream_usage"),
])
def test_missing_nested_field_never_uses_a_default(path):
    declared = full_config()
    del at(declared, path[:-1])[path[-1]]
    with pytest.raises(ValueError):
        validate_retrieval_experiment_config(declared)


@pytest.mark.parametrize("path", [
    (), ("corpus",), ("models",), ("models", "chat"),
    ("models", "chat", "generate"), ("models", "chat", "generate", "response_format"),
    ("models", "chat", "stream"), ("models", "embedding"), ("models", "rerank"),
    ("models", "http"), ("retrieval",), ("prompts",), ("implementation",), ("execution_policy",),
])
def test_unknown_field_at_each_contract_boundary_is_rejected(path):
    declared = full_config()
    at(declared, path)["unrecognized"] = "fixture-only-extension"
    with pytest.raises(ValueError):
        validate_retrieval_experiment_config(declared)


@pytest.mark.parametrize("path,value", [
    (("models", "chat", "temperature"), 0.0),
    (("models", "chat", "temperature"), False),
    (("models", "chat", "timeout_seconds"), 45.0),
    (("models", "chat", "max_retries"), False),
    (("models", "embedding", "batch_size"), 10.0),
    (("models", "rerank", "top_n_cap"), "30"),
    (("models", "http", "max_attempts"), True),
    (("retrieval", "rrf_k"), 60.0),
    (("execution_policy", "retrieval_output_limit"), 10.0),
    (("execution_policy", "max_logical_provider_calls"), True),
])
def test_integer_constants_require_exact_integer_types(path, value):
    declared = full_config()
    replace(declared, path, value)
    with pytest.raises(ValueError):
        validate_retrieval_experiment_config(declared)


@pytest.mark.parametrize("path,value", [
    (("models", "chat", "enable_thinking"), 0),
    (("models", "chat", "stream", "stream_usage"), 1),
    (("models", "rerank", "return_documents"), 0),
    (("models", "http", "retry_transport_errors"), "false"),
    (("models", "chat", "generate", "max_tokens"), 4096),
    (("models", "chat", "stream", "response_format"), {}),
])
def test_boolean_and_null_contracts_do_not_accept_coercion(path, value):
    declared = full_config()
    replace(declared, path, value)
    with pytest.raises(ValueError):
        validate_retrieval_experiment_config(declared)


@pytest.mark.parametrize("path,value", [
    (("schema_version",), "support-agent-eval-v1"),
    (("experiment",), "diagnosis"),
    (("schemes",), ["hybrid", "vector", "hybrid_rerank"]),
    (("schemes",), ["vector", "hybrid", "agent"]),
    (("schemes",), ("vector", "hybrid", "hybrid_rerank")),
    (("models", "chat", "temperature"), 0.5),
    (("models", "chat", "generate", "response_format", "type"), "text"),
    (("models", "chat", "stream", "max_tokens"), 2048),
    (("models", "embedding", "encoding_format"), "base64"),
    (("models", "http", "retry_statuses"), [429, 502, 503]),
    (("retrieval", "vector_metric"), "l2"),
    (("retrieval", "default_search_limit"), 10),
    (("execution_policy", "model_context_limit"), 10),
])
def test_effective_algorithm_and_provider_constants_are_not_arbitrary(path, value):
    declared = full_config()
    replace(declared, path, value)
    with pytest.raises(ValueError):
        validate_retrieval_experiment_config(declared)


@pytest.mark.parametrize("value", [float("nan"), float("inf"), -float("inf")])
def test_non_finite_http_backoff_is_rejected_as_invalid_json(value):
    declared = full_config()
    declared["models"]["http"]["backoff_seconds"] = value
    with pytest.raises(ValueError):
        validate_retrieval_experiment_config(declared)


@pytest.mark.parametrize("path,value", [
    (("owner_id",), ""), (("owner_id",), " owner-with-padding"),
    (("models", "chat", "model"), None), (("models", "chat", "model"), ""),
    (("models", "rerank", "model"), "fixture\nmodel"),
    (("models", "embedding", "profile", "profile_version"), ""),
])
def test_model_profile_and_owner_identifiers_must_be_nonempty_text(path, value):
    declared = full_config()
    replace(declared, path, value)
    with pytest.raises(ValueError):
        validate_retrieval_experiment_config(declared)


@pytest.mark.parametrize("mode", ["owner", "corpus", "embedding-model", "embedding-profile-version", "lexical"])
def test_corpus_owner_profile_and_lexical_declarations_must_match_the_complete_index(mode):
    declared = full_config()
    if mode == "owner":
        declared["owner_id"] = "other-fixture-owner"
    elif mode == "corpus":
        declared["corpus"]["snapshot_fingerprint"] = "e" * 64
    elif mode == "embedding-model":
        declared["models"]["embedding"]["profile"]["model"] = "other-fixture-embedding"
    elif mode == "embedding-profile-version":
        declared["models"]["embedding"]["profile"]["profile_version"] = "other-fixture-profile"
    else:
        declared["retrieval"]["lexical_profile"]["active_dictionary_total"] += 1
    with pytest.raises(ValueError):
        validate_retrieval_experiment_config(declared)


@pytest.mark.parametrize("mode", ["profile-dimensions", "profile-extra-field", "lexical-missing-field", "lexical-extra-field", "lexical-bool-total"])
def test_resealed_matching_index_profiles_still_need_the_exact_new_contract(mode):
    declared = full_config()
    indexed = declared["corpus"]["index_snapshot"]
    if mode.startswith("profile"):
        if mode == "profile-dimensions":
            declared["models"]["embedding"]["profile"]["dimensions"] = 512
        else:
            declared["models"]["embedding"]["profile"]["unrecognized"] = "fixture"
        indexed["embedding_profile"] = deepcopy(declared["models"]["embedding"]["profile"])
    else:
        lexical = declared["retrieval"]["lexical_profile"]
        if mode == "lexical-missing-field":
            del lexical["dictionary_sha256"]
        elif mode == "lexical-extra-field":
            lexical["unrecognized"] = "fixture"
        else:
            lexical["active_dictionary_total"] = True
        indexed["lexical_profile"] = deepcopy(lexical)
    seal_index(declared)
    with pytest.raises(ValueError):
        validate_retrieval_experiment_config(declared)


@pytest.mark.parametrize("path,value", [
    (("models", "chat", "endpoint_sha256"), "https://fixture.invalid/v1?api_key=not-a-key"),
    (("models", "embedding", "endpoint_sha256"), "A" * 64),
    (("models", "rerank", "endpoint_sha256"), "g" * 64),
    (("prompts", "compose_system_sha256"), "1" * 63),
    (("implementation", "uv_lock_sha256"), ""),
    (("implementation", "pyproject_sha256"), None),
])
def test_hash_fields_are_lowercase_sha256_not_raw_endpoints_or_placeholders(path, value):
    declared = full_config()
    replace(declared, path, value)
    with pytest.raises(ValueError):
        validate_retrieval_experiment_config(declared)


@pytest.mark.parametrize("mode", ["missing-required", "empty-map", "bad-hash", "wrong-container"])
def test_implementation_source_map_contains_all_required_modules_with_real_hash_shape(mode):
    declared = full_config()
    sources = declared["implementation"]["source_sha256"]
    if mode == "missing-required":
        del sources[REQUIRED_SOURCE_PATHS[0]]
    elif mode == "empty-map":
        declared["implementation"]["source_sha256"] = {}
    elif mode == "bad-hash":
        sources[REQUIRED_SOURCE_PATHS[0]] = "pending-runtime-collection"
    else:
        declared["implementation"]["source_sha256"] = list(sources.items())
    with pytest.raises(ValueError):
        validate_retrieval_experiment_config(declared)


@pytest.mark.parametrize("path", [
    "src/../outside.py", "src/techresearch/../outside.py", "src//extra.py",
    "/src/techresearch/extra.py", "C:/src/techresearch/extra.py", "src\\techresearch\\extra.py",
    "src/techresearch/extra.txt", "data/extra.py", "src/techresearch/extra.py:secret",
])
def test_source_paths_are_safe_src_relative_python_paths(path):
    declared = full_config()
    declared["implementation"]["source_sha256"][path] = "9" * 64
    with pytest.raises(ValueError):
        validate_retrieval_experiment_config(declared)


def test_resealed_index_summary_cannot_omit_a_version_or_a_digest():
    declared = full_config()
    del declared["corpus"]["index_snapshot"]["versions"][0]["terms_digest"]
    seal_index(declared)
    with pytest.raises(ValueError):
        validate_retrieval_experiment_config(declared)
