"""L5d3 runtime configuration: the declaration must describe the actual answer path."""

from __future__ import annotations

import hashlib
import json
from copy import deepcopy
from types import SimpleNamespace

import pytest

from techresearch.support.answer import COMPOSE_SYSTEM


def _sha(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def runtime_config():
    return {
        "schema_version": "support-retrieval-experiment-runtime-v2",
        "experiment": "retrieval",
        "owner_id": "fixture-runtime-owner",
        "answer_method": "stream_text",
        "models": {
            "chat_model": "fixture-chat",
            "chat_endpoint": "https://fixture.invalid/v1",
            "embedding_model": "fixture-embedding",
            "embedding_endpoint": "https://fixture.invalid/v1/embeddings",
            "rerank_model": "fixture-rerank",
            "rerank_endpoint": "https://fixture.invalid/rerank",
        },
        "prompts": {
            "compose_system_sha256": _sha(COMPOSE_SYSTEM),
            "citation_validation_sha256": "5" * 64,
        },
        "tokenizer": {
            "tokenizer_id": "qwen3-sizing-estimate-fixture",
            "counting_method": "fixture-tokenizer-count",
        },
        "execution_policy": {
            "statement_timeout_ms": 45000,
            "case_timeout_seconds": 300,
            "max_input_tokens": 12000,
            "logical_call_limits": {"vector": 2, "hybrid": 2, "hybrid_rerank": 3},
        },
    }


def validate(value):
    from techresearch.support.experiment_config_v2 import validate_runtime_experiment_config

    return validate_runtime_experiment_config(value)


def test_runtime_v2_is_strict_and_returns_a_detached_copy():
    value = runtime_config()
    checked = validate(value)
    assert checked == value and checked is not value
    checked["models"]["chat_endpoint"] = "changed"
    assert value["models"]["chat_endpoint"] == "https://fixture.invalid/v1"


def test_v1_declaration_and_wrong_answer_method_cannot_enter_formal_runtime():
    value = runtime_config()
    value["schema_version"] = "support-retrieval-experiment-config-v1"
    with pytest.raises(ValueError):
        validate(value)
    value = runtime_config()
    value["answer_method"] = "generate_report_draft"
    with pytest.raises(ValueError):
        validate(value)


@pytest.mark.parametrize("path", [
    ("answer_method",), ("models", "chat_endpoint"),
    ("models", "embedding_endpoint"), ("models", "rerank_endpoint"),
    ("prompts", "compose_system_sha256"), ("tokenizer", "tokenizer_id"),
    ("execution_policy", "statement_timeout_ms"),
])
def test_required_runtime_metadata_never_uses_defaults(path):
    value = runtime_config()
    current = value
    for key in path[:-1]:
        current = current[key]
    del current[path[-1]]
    with pytest.raises(ValueError):
        validate(value)


@pytest.mark.parametrize("mutation", ["chat", "embedding", "rerank"])
def test_actual_endpoint_roles_are_distinct_and_embedding_appends_embeddings(mutation):
    value = runtime_config()
    if mutation == "chat":
        value["models"]["chat_endpoint"] = "https://fixture.invalid/api/v1"
    elif mutation == "embedding":
        value["models"]["embedding_endpoint"] = "https://fixture.invalid/v1"
    else:
        value["models"]["rerank_endpoint"] = "https://fixture.invalid/v1"
    with pytest.raises(ValueError):
        validate(value)


def test_prompt_hash_must_bind_plain_text_system_and_citation_validator():
    value = runtime_config()
    value["prompts"]["compose_system_sha256"] = _sha(COMPOSE_SYSTEM + "\nchanged")
    with pytest.raises(ValueError):
        validate(value)
    value = runtime_config()
    value["prompts"]["citation_validation_sha256"] = "0" * 64
    with pytest.raises(ValueError):
        validate(value)


@pytest.mark.parametrize("field", ["tokenizer_id", "counting_method"])
def test_tokenizer_metadata_is_required_and_nonempty(field):
    value = runtime_config()
    value["tokenizer"][field] = ""
    with pytest.raises(ValueError):
        validate(value)


@pytest.mark.parametrize("mutation", ["statement", "tokens", "vector_calls", "rerank_calls"])
def test_runtime_budget_constants_cannot_drift(mutation):
    value = runtime_config()
    if mutation == "statement":
        value["execution_policy"]["statement_timeout_ms"] = 45000.0
    elif mutation == "tokens":
        value["execution_policy"]["max_input_tokens"] = 12001
    elif mutation == "vector_calls":
        value["execution_policy"]["logical_call_limits"]["vector"] = 3
    else:
        value["execution_policy"]["logical_call_limits"]["hybrid_rerank"] = 2
    with pytest.raises(ValueError):
        validate(value)


@pytest.mark.parametrize("value", [float("nan"), float("inf"), -float("inf")])
def test_nonfinite_runtime_configuration_is_not_json(value):
    config = runtime_config()
    config["execution_policy"]["case_timeout_seconds"] = value
    with pytest.raises(ValueError):
        validate(config)


def test_tuples_unknown_fields_and_nested_private_credentials_are_rejected():
    config = runtime_config()
    config["execution_policy"]["logical_call_limits"] = (2, 2, 3)
    with pytest.raises(ValueError):
        validate(config)
    config = runtime_config()
    config["provider_key"] = "secret-fixture-key"
    with pytest.raises(ValueError):
        validate(config)
    config = runtime_config()
    config["models"]["chat_api_key"] = "secret-fixture-key"
    with pytest.raises(ValueError):
        validate(config)


def test_collector_is_deterministic_and_does_not_require_key_or_construct_provider(tmp_path):
    from techresearch.support.experiment_config_v2 import collect_runtime_experiment_config

    settings = SimpleNamespace(
        chat_model="fixture-chat", model_base_url="https://fixture.invalid/v1",
        embedding_model="fixture-embedding", rerank_model="fixture-rerank",
        rerank_url="https://fixture.invalid/rerank", dashscope_api_key="",
    )
    metadata = {
        "tokenizer_id": "qwen3-sizing-estimate-fixture",
        "counting_method": "fixture-tokenizer-count",
    }
    first = collect_runtime_experiment_config(
        settings, source_root=tmp_path, citation_validation="fixture-citation-validator",
        tokenizer_metadata=metadata, owner_id="fixture-runtime-owner",
    )
    second = collect_runtime_experiment_config(
        settings, source_root=tmp_path, citation_validation="fixture-citation-validator",
        tokenizer_metadata=metadata, owner_id="fixture-runtime-owner",
    )
    assert first == second == validate(first)
    assert "dashscope_api_key" not in json.dumps(first, ensure_ascii=False)


def test_collector_does_not_mutate_settings_or_metadata():
    from techresearch.support.experiment_config_v2 import collect_runtime_experiment_config

    settings = SimpleNamespace(
        chat_model="fixture-chat", model_base_url="https://fixture.invalid/v1",
        embedding_model="fixture-embedding", rerank_model="fixture-rerank",
        rerank_url="https://fixture.invalid/rerank", dashscope_api_key="secret",
    )
    metadata = {
        "tokenizer_id": "qwen3-sizing-estimate-fixture",
        "counting_method": "fixture-tokenizer-count",
    }
    before_settings, before_metadata = deepcopy(vars(settings)), deepcopy(metadata)
    collect_runtime_experiment_config(
        settings, source_root=None, citation_validation="fixture-citation-validator",
        tokenizer_metadata=metadata, owner_id="fixture-runtime-owner",
    )
    assert vars(settings) == before_settings and metadata == before_metadata
