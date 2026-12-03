"""Complete v2 declarations bind runtime metadata to retained corpus and code.

Every identity and digest here is an explicit component fixture. These tests
do not read a provider key, query PostgreSQL, or sign a real evaluation case.
"""

from __future__ import annotations

import hashlib
from copy import deepcopy
from types import SimpleNamespace

import pytest

from techresearch.support.answer import COMPOSE_SYSTEM

from .experiment_config_fixture import full_config
from .test_s6_experiment_config_v2 import runtime_config


def sha(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def bound_parts(*, chat_endpoint="https://fixture.invalid/v1"):
    """Make both declarations describe exactly the same component adapters."""
    base = full_config()
    runtime = runtime_config()
    runtime["owner_id"] = base["owner_id"]
    runtime["models"]["chat_endpoint"] = chat_endpoint
    runtime["models"]["embedding_endpoint"] = chat_endpoint.rstrip("/") + "/embeddings"
    for role in ("chat", "embedding", "rerank"):
        base["models"][role]["endpoint_sha256"] = sha(runtime["models"][role + "_endpoint"])
    base["prompts"]["compose_system_sha256"] = sha(COMPOSE_SYSTEM)
    runtime["prompts"] = deepcopy(base["prompts"])
    return base, runtime


def envelope(base, runtime):
    return {"schema_version": "support-retrieval-experiment-config-v2",
            "base_config": deepcopy(base), "runtime": deepcopy(runtime)}


def assemble(base, runtime):
    from techresearch.support.experiment_config_v2 import assemble_runtime_experiment_config

    return assemble_runtime_experiment_config(base, runtime)


def validate(value):
    from techresearch.support.experiment_config_v2 import validate_bound_runtime_config

    return validate_bound_runtime_config(value)


def test_complete_v2_binds_corpus_index_code_and_runtime_without_mutating_inputs():
    base, runtime = bound_parts()
    before = deepcopy((base, runtime))
    value = assemble(base, runtime)
    assert value == envelope(base, runtime)
    assert validate(value) == value
    assert value["base_config"]["corpus"]["index_snapshot"] == base["corpus"]["index_snapshot"]
    assert value["base_config"]["implementation"] == base["implementation"]
    assert (base, runtime) == before
    value["base_config"]["implementation"]["source_sha256"].clear()
    value["runtime"]["models"]["chat_model"] = "mutated-return"
    assert (base, runtime) == before


@pytest.mark.parametrize("missing", ["schema_version", "base_config", "runtime"])
def test_incomplete_v2_envelopes_do_not_omit_the_old_full_declaration(missing):
    base, runtime = bound_parts()
    value = envelope(base, runtime)
    del value[missing]
    with pytest.raises(ValueError):
        validate(value)


@pytest.mark.parametrize("missing", ["corpus", "implementation", "owner_id", "models", "prompts"])
def test_base_corpus_model_or_implementation_binding_is_mandatory(missing):
    base, runtime = bound_parts()
    del base[missing]
    with pytest.raises(ValueError):
        assemble(base, runtime)


@pytest.mark.parametrize("mutation", ["owner", "chat-model", "embedding-model", "rerank-model",
                                      "chat-endpoint", "rerank-endpoint", "citation-hash"])
def test_runtime_and_complete_base_declaration_must_describe_the_same_adapters(mutation):
    base, runtime = bound_parts()
    if mutation == "owner":
        runtime["owner_id"] = "different-fixture-owner"
    elif mutation.endswith("-model"):
        runtime["models"][mutation.replace("-", "_")] = "different-fixture-model"
    elif mutation == "chat-endpoint":
        # Keep the runtime internally coherent so only cross-declaration
        # endpoint binding can reject these otherwise legitimate HTTPS URLs.
        runtime["models"]["chat_endpoint"] = "https://other.invalid/compatible-mode/v1"
        runtime["models"]["embedding_endpoint"] = (
            runtime["models"]["chat_endpoint"] + "/embeddings"
        )
    elif mutation == "rerank-endpoint":
        runtime["models"]["rerank_endpoint"] = "https://other.invalid/rerank"
    else:
        runtime["prompts"]["citation_validation_sha256"] = "9" * 64
    with pytest.raises(ValueError):
        assemble(base, runtime)
    with pytest.raises(ValueError):
        validate(envelope(base, runtime))


@pytest.mark.parametrize("mutation", ["index-digest", "source-hash", "missing-code"])
def test_bound_config_validates_the_complete_retained_index_and_code_fields(mutation):
    base, runtime = bound_parts()
    if mutation == "index-digest":
        base["corpus"]["index_snapshot"]["versions"][0]["vector_digest"] = "9" * 64
    elif mutation == "source-hash":
        path = next(iter(base["implementation"]["source_sha256"]))
        base["implementation"]["source_sha256"][path] = "invalid-digest"
    else:
        base["implementation"]["source_sha256"].clear()
    with pytest.raises(ValueError):
        validate(envelope(base, runtime))


@pytest.mark.parametrize("endpoint", [
    "https://dashscope.aliyuncs.com/compatible-mode/v1",
    "https://fixture.invalid/api/v1",
])
def test_real_bailian_and_other_legitimate_chat_base_paths_are_supported(endpoint):
    base, runtime = bound_parts(chat_endpoint=endpoint)
    assert validate(assemble(base, runtime))["runtime"]["models"]["chat_endpoint"] == endpoint


@pytest.mark.parametrize("endpoint", [
    "http://fixture.invalid/v1", "https://user:password@fixture.invalid/v1",
    "https://fixture.invalid/v1?api_key=secret", "https://fixture.invalid/v1#secret",
    "/v1", "https:///v1",
])
def test_runtime_endpoints_are_absolute_https_urls_without_credentials_or_extra_data(endpoint):
    base, runtime = bound_parts(chat_endpoint=endpoint)
    with pytest.raises(ValueError):
        assemble(base, runtime)


@pytest.mark.parametrize("endpoint", [
    "https://other.invalid/v1/embeddings", "https://fixture.invalid/v1",
    "https://fixture.invalid/v1/other/embeddings",
])
def test_embedding_endpoint_is_the_exact_actual_chat_base_plus_embeddings(endpoint):
    base, runtime = bound_parts()
    runtime["models"]["embedding_endpoint"] = endpoint
    # Match its hash in base so only the endpoint construction rule rejects it.
    base["models"]["embedding"]["endpoint_sha256"] = sha(endpoint)
    with pytest.raises(ValueError):
        assemble(base, runtime)


@pytest.mark.parametrize("role", ["chat", "embedding", "rerank"])
def test_endpoint_safety_applies_to_every_role(role):
    base, runtime = bound_parts()
    runtime["models"][role + "_endpoint"] += "?api_key=secret"
    base["models"][role]["endpoint_sha256"] = sha(runtime["models"][role + "_endpoint"])
    with pytest.raises(ValueError):
        validate(envelope(base, runtime))


@pytest.mark.parametrize("scheme,value", [("vector", 2.0), ("hybrid", 2.0),
                                          ("hybrid_rerank", 3.0), ("vector", True)])
def test_logical_call_limits_have_strict_integer_types(scheme, value):
    base, runtime = bound_parts()
    runtime["execution_policy"]["logical_call_limits"][scheme] = value
    with pytest.raises(ValueError):
        assemble(base, runtime)


@pytest.mark.parametrize("mutation", ["missing-owner", "unbound-owner", "missing-tokenizer",
                                      "empty-tokenizer", "unknown-tokenizer"])
def test_runtime_owner_and_tokenizer_metadata_cannot_be_unbound_or_incomplete(mutation):
    base, runtime = bound_parts()
    if mutation == "missing-owner":
        del runtime["owner_id"]
    elif mutation == "unbound-owner":
        runtime["owner_id"] = "runtime-unbound"
    elif mutation == "missing-tokenizer":
        del runtime["tokenizer"]["tokenizer_id"]
    elif mutation == "empty-tokenizer":
        runtime["tokenizer"]["tokenizer_id"] = ""
    else:
        runtime["tokenizer"]["untrusted_extension"] = "not accepted"
    with pytest.raises(ValueError):
        assemble(base, runtime)


def test_runtime_collector_requires_explicit_owner_and_does_not_read_a_key():
    from techresearch.support.experiment_config_v2 import collect_runtime_experiment_config

    class Config(SimpleNamespace):
        @property
        def dashscope_api_key(self):
            pytest.fail("runtime metadata collection must not access provider credentials")

    config = Config(chat_model="fixture-chat", model_base_url="https://fixture.invalid/v1",
                    embedding_model="fixture-embedding", rerank_model="fixture-rerank",
                    rerank_url="https://fixture.invalid/rerank")
    metadata = {"tokenizer_id": "fixture-tokenizer-v1", "counting_method": "fixture-count"}
    runtime = collect_runtime_experiment_config(
        config, source_root=None, citation_validation="fixture citation code",
        tokenizer_metadata=metadata, owner_id="explicit-fixture-owner",
    )
    assert runtime["owner_id"] == "explicit-fixture-owner"
    with pytest.raises((TypeError, ValueError)):
        collect_runtime_experiment_config(
            config, source_root=None, citation_validation="fixture citation code",
            tokenizer_metadata=metadata,
        )


def test_bound_validator_returns_an_independent_copy_and_rejects_unknown_fields():
    base, runtime = bound_parts()
    value = envelope(base, runtime)
    checked = validate(value)
    checked["runtime"]["tokenizer"]["counting_method"] = "mutated-copy"
    assert value["runtime"]["tokenizer"]["counting_method"] != "mutated-copy"
    value["api_key"] = "must not be exported"
    with pytest.raises(ValueError):
        validate(value)
