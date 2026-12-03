"""Runtime declaration for the actual Support answer path."""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from copy import deepcopy
from pathlib import Path
from urllib.parse import urlparse

from .answer import COMPOSE_SYSTEM
from .experiment_config import _json_value, validate_retrieval_experiment_config

SCHEMA = "support-retrieval-experiment-runtime-v2"
BOUND_SCHEMA = "support-retrieval-experiment-config-v2"
_HASH = 64


def _sha(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _text(value):
    return type(value) is str and bool(value.strip()) and value == value.strip()


def _hash(value):
    return type(value) is str and len(value) == _HASH and all(char in "0123456789abcdef" for char in value)


def _endpoint(value):
    if not _text(value) or any(ord(char) < 33 for char in value) or "\\" in value:
        raise ValueError("runtime endpoint invalid")
    try:
        parsed = urlparse(value)
        if (parsed.scheme != "https" or not parsed.hostname or parsed.username is not None
                or parsed.password is not None or parsed.query or parsed.fragment
                or "?" in value or "#" in value):
            raise ValueError
        _ = parsed.port  # Reject malformed port values without exposing the URL.
    except ValueError:
        raise ValueError("runtime endpoint must be HTTPS without credentials, query or fragment") from None


def validate_runtime_experiment_config(value):
    _json_value(value)
    expected = {"schema_version", "experiment", "owner_id", "answer_method", "models",
                "prompts", "tokenizer", "execution_policy"}
    if type(value) is not dict or set(value) != expected:
        raise ValueError("runtime v2 fields invalid")
    if value["schema_version"] != SCHEMA or value["experiment"] != "retrieval":
        raise ValueError("runtime v2 schema invalid")
    if (not _text(value["owner_id"]) or value["owner_id"] == "runtime-unbound"
            or value["answer_method"] != "stream_text"):
        raise ValueError("runtime answer contract invalid")
    models = value["models"]
    if type(models) is not dict or set(models) != {"chat_model", "chat_endpoint", "embedding_model",
                                                   "embedding_endpoint", "rerank_model", "rerank_endpoint"}:
        raise ValueError("runtime model fields invalid")
    if not all(_text(models[key]) for key in ("chat_model", "embedding_model", "rerank_model",
                                               "chat_endpoint", "embedding_endpoint", "rerank_endpoint")):
        raise ValueError("runtime model metadata invalid")
    for role in ("chat", "embedding", "rerank"):
        _endpoint(models[role + "_endpoint"])
    if models["embedding_endpoint"] != models["chat_endpoint"] + "/embeddings":
        raise ValueError("embedding endpoint must match the actual adapter URL")
    if (models["chat_endpoint"] == models["rerank_endpoint"]
            or models["chat_endpoint"].endswith("/embeddings")):
        raise ValueError("runtime endpoint roles invalid")
    prompts = value["prompts"]
    if (type(prompts) is not dict or set(prompts) != {"compose_system_sha256", "citation_validation_sha256"}
            or not all(_hash(prompts[key]) for key in prompts)
            or prompts["compose_system_sha256"] != _sha(COMPOSE_SYSTEM)
            or prompts["citation_validation_sha256"] == "0" * 64):
        raise ValueError("runtime prompt metadata invalid")
    tokenizer = value["tokenizer"]
    if (type(tokenizer) is not dict or set(tokenizer) != {"tokenizer_id", "counting_method"}
            or not all(_text(tokenizer[key]) for key in tokenizer)):
        raise ValueError("runtime tokenizer metadata invalid")
    policy = value["execution_policy"]
    if type(policy) is not dict or set(policy) != {"statement_timeout_ms", "case_timeout_seconds",
                                                    "max_input_tokens", "logical_call_limits"}:
        raise ValueError("runtime policy fields invalid")
    if (type(policy["statement_timeout_ms"]) is not int or policy["statement_timeout_ms"] != 45000
            or type(policy["case_timeout_seconds"]) is not int or policy["case_timeout_seconds"] != 300
            or type(policy["max_input_tokens"]) is not int or policy["max_input_tokens"] != 12000):
        raise ValueError("runtime limits invalid")
    limits = policy["logical_call_limits"]
    if (type(limits) is not dict or set(limits) != {"vector", "hybrid", "hybrid_rerank"}
            or any(type(number) is not int for number in limits.values())
            or limits != {"vector": 2, "hybrid": 2, "hybrid_rerank": 3}):
        raise ValueError("runtime logical call limits invalid")
    return deepcopy(value)


def collect_runtime_experiment_config(
    settings, source_root, citation_validation, tokenizer_metadata, *, owner_id=None,
):
    if type(citation_validation) is not str or not citation_validation.strip():
        raise ValueError("citation validator metadata invalid")
    if type(tokenizer_metadata) is not dict:
        raise ValueError("tokenizer metadata invalid")
    value = {
        "schema_version": SCHEMA,
        "experiment": "retrieval",
        "owner_id": owner_id,
        "answer_method": "stream_text",
        "models": {
            "chat_model": settings.chat_model,
            "chat_endpoint": settings.model_base_url,
            "embedding_model": settings.embedding_model,
            "embedding_endpoint": settings.model_base_url + "/embeddings",
            "rerank_model": settings.rerank_model,
            "rerank_endpoint": settings.rerank_url,
        },
        "prompts": {
            "compose_system_sha256": _sha(COMPOSE_SYSTEM),
            "citation_validation_sha256": _sha(citation_validation),
        },
        "tokenizer": deepcopy(tokenizer_metadata),
        "execution_policy": {
            "statement_timeout_ms": 45000, "case_timeout_seconds": 300,
            "max_input_tokens": 12000,
            "logical_call_limits": {"vector": 2, "hybrid": 2, "hybrid_rerank": 3},
        },
    }
    # source_root is accepted for the next source-hash extension; no files or
    # credentials are read in this metadata-only collector.
    del source_root
    return validate_runtime_experiment_config(value)


def assemble_runtime_experiment_config(base_config, runtime):
    """Keep the complete corpus/implementation declaration and bind its runtime."""
    return validate_bound_runtime_config({"schema_version": BOUND_SCHEMA,
                                          "base_config": base_config, "runtime": runtime})


def validate_bound_runtime_config(value):
    """Check consistency, without authenticating a source or reviewer."""
    _json_value(value)
    if (type(value) is not dict or set(value) != {"schema_version", "base_config", "runtime"}
            or value["schema_version"] != BOUND_SCHEMA):
        raise ValueError("完整运行配置v2字段或版本无效")
    base = validate_retrieval_experiment_config(value["base_config"])
    runtime = validate_runtime_experiment_config(value["runtime"])
    if runtime["owner_id"] != base["owner_id"] or runtime["prompts"] != base["prompts"]:
        raise ValueError("运行元数据与完整配置的用户或提示不一致")
    for role in ("chat", "embedding", "rerank"):
        model = base["models"][role]
        model_id = model["profile"]["model"] if role == "embedding" else model["model"]
        if (runtime["models"][role + "_model"] != model_id
                or _sha(runtime["models"][role + "_endpoint"]) != model["endpoint_sha256"]):
            raise ValueError("运行元数据与完整配置的模型或endpoint不一致")
    policy, declared = runtime["execution_policy"], base["execution_policy"]
    if (policy["case_timeout_seconds"] != declared["case_timeout_seconds"]
            or policy["max_input_tokens"] != declared["model_input_token_limit"]
            or max(policy["logical_call_limits"].values()) != declared["max_logical_provider_calls"]):
        raise ValueError("运行元数据与完整配置的预算不一致")
    return {"schema_version": BOUND_SCHEMA, "base_config": base, "runtime": runtime}


def write_bound_runtime_config(value, path):
    """Fsync same-volume staging, then atomically publish without replacement."""
    saved = validate_bound_runtime_config(value)
    output = Path(path)
    if output.exists() or output.is_symlink():
        raise FileExistsError("完整配置输出已存在，拒绝覆盖")
    raw = (json.dumps(saved, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False)
           + "\n").encode("utf-8")
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=output.parent, prefix=f".{output.name}.", delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.link(temporary, output)
    finally:
        if temporary is not None:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass  # Cleanup cannot replace the publication result.
    return output


def validate_experiment_configuration(value):
    """Version-aware offline/freeze validation; formal execute requires v2."""
    if type(value) is dict and value.get("schema_version") == BOUND_SCHEMA:
        return validate_bound_runtime_config(value)
    return validate_retrieval_experiment_config(value)
