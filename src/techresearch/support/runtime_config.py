"""Collect the configuration actually used by the current Support adapters."""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from pathlib import Path

from ..config import compose_stream_parameters, decision_response_mode
from .answer import COMPOSE_SYSTEM
from .experiment_config import validate_retrieval_experiment_config
from .index_snapshot import validate_index_snapshot


def _sha256(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _endpoint(value, label):
    if type(value) is not str or not value.strip():
        raise ValueError(f"{label} endpoint无效")
    return _sha256(value.encode("utf-8"))


def _source_hashes(root: Path) -> dict[str, str]:
    source = root / "src"
    if not source.is_dir() or not (root / "uv.lock").is_file() or not (root / "pyproject.toml").is_file():
        raise ValueError("源码、uv.lock或pyproject.toml缺失")
    paths = sorted(path for path in source.rglob("*.py") if path.is_file())
    if not paths:
        raise ValueError("源码目录为空")
    return {
        path.relative_to(root).as_posix(): _sha256(path.read_bytes())
        for path in paths
    }


def collect_retrieval_experiment_config(
    settings_like,
    current_bundle: dict,
    source_root: str | Path,
    *,
    compose_system: str = COMPOSE_SYSTEM,
    citation_validation: str,
) -> dict:
    """Collect a complete declaration from current Support facts and code.

    This function proves that the declaration is internally consistent. The
    caller still needs a same-view database capture to establish current facts.
    """
    if type(current_bundle) is not dict or set(current_bundle) != {"snapshot", "index_snapshot"}:
        raise ValueError("当前Support bundle必须同时包含snapshot和index_snapshot")
    snapshot, indexed = current_bundle["snapshot"], current_bundle["index_snapshot"]
    try:
        validate_index_snapshot(indexed, indexed)
    except (TypeError, KeyError, ValueError, OverflowError, UnicodeError) as exc:
        raise ValueError("当前Support index_snapshot无效") from exc
    if type(snapshot) is not dict or snapshot.get("schema_version") != "support-corpus-snapshot-v1":
        raise ValueError("当前Support snapshot无效")
    if snapshot.get("owner_id") != indexed["owner_id"] or snapshot.get("fingerprint") != indexed["corpus_snapshot_fingerprint"]:
        raise ValueError("当前Support snapshot与index身份不一致")
    if snapshot.get("version_ids") != indexed["version_ids"]:
        raise ValueError("当前Support版本范围不一致")
    source_root = Path(source_root).resolve()
    sources = _source_hashes(source_root)
    lexical = indexed["lexical_profile"]
    embedding = indexed["embedding_profile"]
    if (settings_like.embedding_model != embedding["model"]
            or settings_like.embedding_dimensions != embedding["dimensions"]):
        raise ValueError("Settings embedding profile与当前索引不一致")
    config = {
        "schema_version": "support-retrieval-experiment-config-v1",
        "experiment": "retrieval",
        "owner_id": indexed["owner_id"],
        "schemes": ["vector", "hybrid", "hybrid_rerank"],
        "corpus": {
            "snapshot_fingerprint": snapshot["fingerprint"],
            "index_snapshot": indexed,
        },
        "models": {
            "chat": {
                "model": settings_like.chat_model,
                "endpoint_sha256": _endpoint(settings_like.model_base_url, "chat"),
                "temperature": 0,
                "enable_thinking": False,
                "timeout_seconds": 45,
                "max_retries": 0,
                "generate": {
                    "response_format": {"type": "json_object"},
                    "max_tokens": None,
                    "max_tokens_policy": "not_sent_provider_default",
                },
                "stream": {"max_tokens": 4096, "stream_usage": True, "response_format": None},
            },
            "embedding": {
                "profile": embedding,
                "endpoint_sha256": _endpoint(settings_like.model_base_url + "/embeddings", "embedding"),
                "batch_size": 10,
                "encoding_format": "float",
            },
            "rerank": {
                "model": settings_like.rerank_model,
                "endpoint_sha256": _endpoint(settings_like.rerank_url, "rerank"),
                "top_n_cap": 30,
                "return_documents": False,
            },
            "http": {
                "timeout_seconds": 45,
                "max_attempts": 2,
                "retry_statuses": [429, 502, 503, 504],
                "backoff_seconds": 0.5,
                "retry_transport_errors": False,
            },
        },
        "retrieval": {
            "vector_only_candidates": 10,
            "hybrid_vector_candidates": 20,
            "keyword_candidates": 20,
            "rrf_k": 60,
            "fusion_limit": 30,
            "default_search_limit": 8,
            "vector_metric": "cosine",
            "keyword_ranker": "ts_rank_cd",
            "rank_tiebreaker": "chunk_id_asc",
            "lexical_profile": lexical,
        },
        "prompts": {
            "compose_system_sha256": _sha256(compose_system.encode("utf-8")),
            "citation_validation_sha256": _sha256(citation_validation.encode("utf-8")),
        },
        "implementation": {
            "source_sha256": sources,
            "uv_lock_sha256": _sha256((source_root / "uv.lock").read_bytes()),
            "pyproject_sha256": _sha256((source_root / "pyproject.toml").read_bytes()),
        },
        "execution_policy": {
            "retrieval_output_limit": 10,
            "model_context_limit": 8,
            "model_input_token_limit": 12000,
            "case_timeout_seconds": 300,
            "max_logical_provider_calls": 3,
        },
    }
    # Keys are intentionally not read: a valid declaration must be exportable
    # even in a configuration-only process with no provider credential.
    stream_parameters = compose_stream_parameters(settings_like)
    if stream_parameters["enable_thinking"]:
        config["models"]["chat"]["stream"].update(stream_parameters)
    if decision_response_mode(settings_like) == "json_schema":
        config["models"]["chat"]["generate"].update(
            response_format={"type": "json_schema"}, json_schema_policy="caller_pydantic_schema_strict_v1")
    return validate_retrieval_experiment_config(config)


def write_retrieval_experiment_config(config, path):
    """Publish a validated configuration without replacing an existing file."""
    saved = validate_retrieval_experiment_config(config)
    output = Path(path)
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.exists() or output.is_symlink():
        raise FileExistsError("配置输出已存在，拒绝覆盖")
    data = (json.dumps(saved, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n").encode()
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=output.parent, prefix=f".{output.name}.", delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.link(temporary, output)
    finally:
        if temporary is not None:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass
    return output
