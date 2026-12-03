"""Complete declarations for the current Support retrieval comparison.

This module checks declarations, not the runtime, source authentication or
human review. The runtime must independently collect and compare its inputs.
"""

from __future__ import annotations

import json
import math
import re
import unicodedata

from .index_snapshot import validate_index_snapshot

SCHEMA = "support-retrieval-experiment-config-v1"
_HASH = re.compile(r"[0-9a-f]{64}\Z")
_SOURCE = re.compile(r"src/[A-Za-z0-9_./-]+\.py\Z")
_REQUIRED_SOURCES = frozenset({
    "src/techresearch/providers.py",
    "src/techresearch/support/retrieval.py",
    "src/techresearch/support/answer.py",
    "src/techresearch/support/context_budget.py",
})


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _json_value(value, *, parents=None, depth=0):
    """Reject Python-only containers and coercions before making a JSON copy."""
    _require(depth <= 128, "实验配置JSON嵌套过深")
    kind = type(value)
    if value is None or kind in {bool, int}:
        return
    if kind is float:
        _require(math.isfinite(value), "实验配置包含非有限数值")
        return
    if kind is str:
        try:
            value.encode("utf-8")
        except UnicodeError as exc:
            raise ValueError("实验配置不是有效UTF8 JSON") from exc
        return
    _require(kind in {dict, list}, "实验配置必须使用严格JSON类型")
    ancestors = set() if parents is None else parents
    identity = id(value)
    _require(identity not in ancestors, "实验配置不能包含循环引用")
    ancestors.add(identity)
    try:
        if kind is dict:
            _require(all(type(key) is str for key in value), "实验配置对象键必须是字符串")
            for key, item in value.items():
                _json_value(key, parents=ancestors, depth=depth + 1)
                _json_value(item, parents=ancestors, depth=depth + 1)
        else:
            for item in value:
                _json_value(item, parents=ancestors, depth=depth + 1)
    finally:
        ancestors.remove(identity)


def _canonical(value):
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                          allow_nan=False).encode("utf-8")
    except (TypeError, ValueError, UnicodeError, RecursionError) as exc:
        raise ValueError("实验配置不是有效JSON") from exc


def _object(value, fields, label):
    _require(type(value) is dict and set(value) == set(fields), label + "字段缺失或包含未知字段")
    return value


def _exact(value, expected, label):
    # JSON identity distinguishes 0/0.0 and false/0 even where Python == does not.
    _require(_canonical(value) == _canonical(expected), label + "与规定的有效参数不一致")


def _identifier(value, label):
    _require(
        type(value) is str and bool(value.strip()) and value == value.strip()
        and all(not unicodedata.category(char).startswith("C") for char in value),
        label + "必须是非空且不含控制符的标识",
    )


def _hash(value, label):
    _require(type(value) is str and _HASH.fullmatch(value) is not None,
             label + "必须是小写SHA256摘要")


def _embedding_profile(value):
    value = _object(value, {"model", "dimensions", "profile_version"}, "embedding profile")
    _identifier(value["model"], "embedding模型")
    _identifier(value["profile_version"], "embedding profile版本")
    _exact(value["dimensions"], 1024, "embedding维度")


def _lexical_profile(value):
    value = _object(value, {
        "language", "tokenizer", "tokenizer_version", "dictionary_sha256",
        "active_dictionary_sha256", "active_dictionary_total", "implementation_sha256",
    }, "分词profile")
    for key in ("language", "tokenizer", "tokenizer_version"):
        _identifier(value[key], "分词profile标识")
    for key in ("dictionary_sha256", "active_dictionary_sha256", "implementation_sha256"):
        _hash(value[key], "分词profile摘要")
    _require(type(value["active_dictionary_total"]) is int and value["active_dictionary_total"] > 0,
             "分词profile词频总量必须为正整数")


def _models(value):
    models = _object(value, {"chat", "embedding", "rerank", "http"}, "模型配置")
    chat = _object(models["chat"], {
        "model", "endpoint_sha256", "temperature", "enable_thinking", "timeout_seconds",
        "max_retries", "generate", "stream",
    }, "chat配置")
    _identifier(chat["model"], "chat模型")
    _hash(chat["endpoint_sha256"], "chat endpoint")
    for key, expected in {"temperature": 0, "enable_thinking": False, "timeout_seconds": 45,
                          "max_retries": 0}.items():
        _exact(chat[key], expected, "chat参数")
    generate_expected = {"response_format": {"type": "json_object"}, "max_tokens": None,
                         "max_tokens_policy": "not_sent_provider_default"}
    if (type(chat["generate"]) is dict and type(chat["generate"].get("response_format")) is dict
            and chat["generate"]["response_format"].get("type") == "json_schema"):
        generate_expected.update(response_format={"type": "json_schema"},
                                 json_schema_policy="caller_pydantic_schema_strict_v1")
    generate = _object(chat["generate"], set(generate_expected), "generate配置")
    _exact(generate, generate_expected, "generate配置")
    stream_expected = {"max_tokens": 4096, "stream_usage": True, "response_format": None}
    if type(chat["stream"]) is dict and "enable_thinking" in chat["stream"]:
        stream_expected.update(enable_thinking=True, thinking_budget=1024)
    stream = _object(chat["stream"], set(stream_expected), "stream配置")
    _exact(stream, stream_expected, "stream配置")

    embedding = _object(models["embedding"], {"profile", "endpoint_sha256", "batch_size", "encoding_format"},
                        "embedding配置")
    _embedding_profile(embedding["profile"])
    _hash(embedding["endpoint_sha256"], "embedding endpoint")
    _exact(embedding["batch_size"], 10, "embedding批大小")
    _exact(embedding["encoding_format"], "float", "embedding编码")

    rerank = _object(models["rerank"], {"model", "endpoint_sha256", "top_n_cap", "return_documents"},
                     "rerank配置")
    _identifier(rerank["model"], "rerank模型")
    _hash(rerank["endpoint_sha256"], "rerank endpoint")
    _exact(rerank["top_n_cap"], 30, "rerank数量上限")
    _exact(rerank["return_documents"], False, "rerank正文返回策略")

    http = _object(models["http"], {"timeout_seconds", "max_attempts", "retry_statuses", "backoff_seconds",
                                   "retry_transport_errors"}, "HTTP配置")
    _exact(http, {"timeout_seconds": 45, "max_attempts": 2, "retry_statuses": [429, 502, 503, 504],
                  "backoff_seconds": 0.5, "retry_transport_errors": False}, "HTTP配置")
    return embedding["profile"]


def _retrieval(value):
    expected = {
        "vector_only_candidates": 10, "hybrid_vector_candidates": 20,
        "keyword_candidates": 20, "rrf_k": 60, "fusion_limit": 30,
        "default_search_limit": 8, "vector_metric": "cosine",
        "keyword_ranker": "ts_rank_cd", "rank_tiebreaker": "chunk_id_asc",
    }
    value = _object(value, {*expected, "lexical_profile"}, "检索配置")
    for key, expected_value in expected.items():
        _exact(value[key], expected_value, "检索参数")
    _lexical_profile(value["lexical_profile"])
    return value["lexical_profile"]


def _implementation(value):
    value = _object(value, {"source_sha256", "uv_lock_sha256", "pyproject_sha256"}, "实现配置")
    _hash(value["uv_lock_sha256"], "uv lock")
    _hash(value["pyproject_sha256"], "pyproject")
    sources = value["source_sha256"]
    _require(type(sources) is dict and bool(sources) and _REQUIRED_SOURCES <= set(sources),
             "实现源码摘要缺少必要模块")
    for path, digest in sources.items():
        _require(type(path) is str and _SOURCE.fullmatch(path) is not None
                 and all(part not in {"", ".", ".."} for part in path.split("/")),
                 "实现源码路径必须是安全的src相对Python路径")
        _hash(digest, "实现源码")


def validate_retrieval_experiment_config(value):
    """Validate and detach a complete retrieval experiment declaration."""
    _json_value(value)
    config = _object(value, {
        "schema_version", "experiment", "owner_id", "schemes", "corpus", "models",
        "retrieval", "prompts", "implementation", "execution_policy",
    }, "实验配置")
    _exact(config["schema_version"], SCHEMA, "实验配置版本")
    _exact(config["experiment"], "retrieval", "实验类型")
    _identifier(config["owner_id"], "实验归属")
    _exact(config["schemes"], ["vector", "hybrid", "hybrid_rerank"], "比较方案")
    corpus = _object(config["corpus"], {"snapshot_fingerprint", "index_snapshot"}, "资料配置")
    _hash(corpus["snapshot_fingerprint"], "资料快照")
    indexed = corpus["index_snapshot"]
    try:
        validate_index_snapshot(indexed, indexed)
    except (TypeError, KeyError, ValueError, OverflowError, UnicodeError, RecursionError) as exc:
        raise ValueError("实验索引快照格式或摘要无效") from exc
    _identifier(indexed["owner_id"], "索引归属")
    _exact(config["owner_id"], indexed["owner_id"], "实验与索引归属")
    _exact(corpus["snapshot_fingerprint"], indexed["corpus_snapshot_fingerprint"], "资料与索引快照")
    _embedding_profile(indexed["embedding_profile"])
    _lexical_profile(indexed["lexical_profile"])
    profile = _models(config["models"])
    lexical = _retrieval(config["retrieval"])
    _exact(profile, indexed["embedding_profile"], "模型与索引profile")
    _exact(lexical, indexed["lexical_profile"], "检索与索引分词profile")
    prompts = _object(config["prompts"], {"compose_system_sha256", "citation_validation_sha256"}, "提示配置")
    for digest in prompts.values():
        _hash(digest, "提示或引用校验")
    _implementation(config["implementation"])
    policy = _object(config["execution_policy"], {
        "retrieval_output_limit", "model_context_limit", "model_input_token_limit",
        "case_timeout_seconds", "max_logical_provider_calls",
    }, "执行策略")
    _exact(policy, {"retrieval_output_limit": 10, "model_context_limit": 8,
                    "model_input_token_limit": 12000, "case_timeout_seconds": 300,
                    "max_logical_provider_calls": 3}, "执行策略")
    return json.loads(_canonical(config))
