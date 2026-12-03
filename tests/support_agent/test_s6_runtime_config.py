"""L5b runtime configuration collection contract.

These tests use a detached Settings-like object and a saved Support bundle. They
never create a database connection or construct a provider, and they must not
emit any credential or endpoint value into the collected JSON.
"""

from copy import deepcopy
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace

import pytest

from techresearch.support.answer import COMPOSE_SYSTEM
from techresearch.support.experiment_config import validate_retrieval_experiment_config
from techresearch.support.runtime_config import collect_retrieval_experiment_config

from .experiment_config_fixture import full_config

ROOT = Path(__file__).resolve().parents[2]
CITATION_VALIDATION = "validate citation locations and reject unsupported evidence"


def settings(**overrides):
    values = {
        "chat_model": "fixture-chat-runtime",
        "embedding_model": "fixture-embedding",
        "embedding_dimensions": 1024,
        "rerank_model": "fixture-rerank-runtime",
        "model_base_url": "https://runtime.example.invalid/v1",
        "rerank_url": "https://runtime.example.invalid/rerank",
        "dashscope_api_key": "fixture-secret-must-never-be-exported",
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def bundle():
    declared = full_config()
    index = deepcopy(declared["corpus"]["index_snapshot"])
    return {
        "snapshot": {
            "schema_version": "support-corpus-snapshot-v1",
            "owner_id": declared["owner_id"],
            "version_ids": index["version_ids"],
            "fingerprint": declared["corpus"]["snapshot_fingerprint"],
        },
        "index_snapshot": index,
    }


def test_collector_returns_a_strict_complete_config_from_current_bundle_and_files():
    config = collect_retrieval_experiment_config(
        settings(), bundle(), ROOT,
        compose_system=COMPOSE_SYSTEM,
        citation_validation=CITATION_VALIDATION,
    )
    assert validate_retrieval_experiment_config(config) == config
    assert config["corpus"]["snapshot_fingerprint"] == bundle()["snapshot"]["fingerprint"]
    assert config["corpus"]["index_snapshot"] == bundle()["index_snapshot"]
    source_map = config["implementation"]["source_sha256"]
    expected_sources = {
        path.relative_to(ROOT).as_posix()
        for path in (ROOT / "src").rglob("*.py")
    }
    assert set(source_map) == expected_sources
    assert config["implementation"]["uv_lock_sha256"] == sha256(
        (ROOT / "uv.lock").read_bytes()
    ).hexdigest()
    assert config["implementation"]["pyproject_sha256"] == sha256(
        (ROOT / "pyproject.toml").read_bytes()
    ).hexdigest()


def test_collector_hashes_endpoints_and_prompts_without_exporting_secrets():
    runtime_settings = settings()
    config = collect_retrieval_experiment_config(
        runtime_settings, bundle(), ROOT,
        compose_system=COMPOSE_SYSTEM,
        citation_validation=CITATION_VALIDATION,
    )
    assert config["models"]["chat"]["endpoint_sha256"] == sha256(
        runtime_settings.model_base_url.encode("utf-8")
    ).hexdigest()
    assert config["models"]["embedding"]["endpoint_sha256"] == sha256(
        (runtime_settings.model_base_url + "/embeddings").encode("utf-8")
    ).hexdigest()
    assert config["models"]["rerank"]["endpoint_sha256"] == sha256(
        runtime_settings.rerank_url.encode("utf-8")
    ).hexdigest()
    assert config["prompts"]["compose_system_sha256"] == sha256(
        COMPOSE_SYSTEM.encode("utf-8")
    ).hexdigest()
    assert config["prompts"]["citation_validation_sha256"] == sha256(
        CITATION_VALIDATION.encode("utf-8")
    ).hexdigest()
    serialized = repr(config)
    assert runtime_settings.dashscope_api_key not in serialized
    assert runtime_settings.model_base_url not in serialized
    assert runtime_settings.rerank_url not in serialized


def test_collector_uses_settings_models_and_actual_provider_parameter_contract():
    config = collect_retrieval_experiment_config(
        settings(chat_model="chat-from-settings", rerank_model="rerank-from-settings"),
        bundle(), ROOT,
        compose_system=COMPOSE_SYSTEM,
        citation_validation=CITATION_VALIDATION,
    )
    assert config["models"]["chat"]["model"] == "chat-from-settings"
    assert config["models"]["embedding"]["profile"]["model"] == "fixture-embedding"
    assert config["models"]["rerank"]["model"] == "rerank-from-settings"
    assert config["models"]["chat"]["generate"] == {
        "response_format": {"type": "json_object"},
        "max_tokens": None,
        "max_tokens_policy": "not_sent_provider_default",
    }
    assert config["models"]["chat"]["stream"] == {
        "max_tokens": 4096, "stream_usage": True, "response_format": None,
    }
    assert config["models"]["embedding"]["batch_size"] == 10
    assert config["models"]["embedding"]["encoding_format"] == "float"
    assert config["models"]["rerank"]["top_n_cap"] == 30
    assert config["models"]["rerank"]["return_documents"] is False


def test_collector_rejects_settings_embedding_profile_drift():
    with pytest.raises(ValueError):
        collect_retrieval_experiment_config(
            settings(embedding_model="embedding-from-settings"), bundle(), ROOT,
            compose_system=COMPOSE_SYSTEM, citation_validation=CITATION_VALIDATION,
        )


@pytest.mark.parametrize("broken", [
    {},
    {"snapshot": bundle()["snapshot"]},
    {"index_snapshot": bundle()["index_snapshot"]},
])
def test_collector_rejects_missing_current_support_bundle_parts(broken):
    with pytest.raises(ValueError):
        collect_retrieval_experiment_config(
            settings(), broken, ROOT,
            compose_system=COMPOSE_SYSTEM,
            citation_validation=CITATION_VALIDATION,
        )


@pytest.mark.parametrize("mutation", ["owner", "corpus_fingerprint", "profile", "lexical"])
def test_collector_rejects_current_bundle_identity_or_profile_drift(mutation):
    current = bundle()
    if mutation == "owner":
        current["snapshot"]["owner_id"] = "foreign-owner"
    elif mutation == "corpus_fingerprint":
        current["snapshot"]["fingerprint"] = "f" * 64
    elif mutation == "profile":
        current["index_snapshot"]["embedding_profile"]["model"] = "other-profile"
    else:
        current["index_snapshot"]["lexical_profile"]["tokenizer"] = "other-tokenizer"
    with pytest.raises(ValueError):
        collect_retrieval_experiment_config(
            settings(), current, ROOT,
            compose_system=COMPOSE_SYSTEM,
            citation_validation=CITATION_VALIDATION,
        )


@pytest.mark.parametrize("missing", ["uv.lock", "pyproject.toml"])
def test_collector_rejects_missing_implementation_inputs(tmp_path, missing):
    source_root = tmp_path / "project"
    source_root.mkdir()
    (source_root / "src").mkdir()
    for path in (ROOT / "src").rglob("*.py"):
        target = source_root / path.relative_to(ROOT)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(path.read_bytes())
    for name in ("uv.lock", "pyproject.toml"):
        if name != missing:
            (source_root / name).write_bytes((ROOT / name).read_bytes())
    with pytest.raises(ValueError):
        collect_retrieval_experiment_config(
            settings(), bundle(), source_root,
            compose_system=COMPOSE_SYSTEM,
            citation_validation=CITATION_VALIDATION,
        )
