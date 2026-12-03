"""Complete declaration fixtures, never collected from runtime or human review."""

from __future__ import annotations

from copy import deepcopy

from techresearch.support.index_snapshot import build_index_snapshot

OWNER = "fixture-experiment-owner"
PROFILE = {"model": "fixture-embedding", "dimensions": 1024, "profile_version": "fixture-v1"}
LEXICAL = {
    "language": "simple",
    "tokenizer": "jieba",
    "tokenizer_version": "fixture-jieba-v1",
    "dictionary_sha256": "d" * 64,
    "active_dictionary_sha256": "a" * 64,
    "active_dictionary_total": 100,
    "implementation_sha256": "b" * 64,
}
REQUIRED_SOURCE_PATHS = (
    "src/techresearch/providers.py",
    "src/techresearch/support/retrieval.py",
    "src/techresearch/support/answer.py",
    "src/techresearch/support/context_budget.py",
)


def full_config():
    """Build an independent full JSON declaration without touching files/DB."""
    snapshot = build_index_snapshot(
        OWNER, ["fixture-version-1"], "c" * 64,
        deepcopy(PROFILE), deepcopy(LEXICAL),
        [{"version_id": "fixture-version-1", "chunks": [
            {"chunk_id": "fixture-chunk-1", "ordinal": 0,
             "embedding_text": "fixture source text", "embedding": [0.25] * 1024,
             "terms": "'fixture':1 'source':2 'text':3"},
        ]}],
    )
    return {
        "schema_version": "support-retrieval-experiment-config-v1",
        "experiment": "retrieval",
        "owner_id": OWNER,
        "schemes": ["vector", "hybrid", "hybrid_rerank"],
        "corpus": {"snapshot_fingerprint": "c" * 64, "index_snapshot": snapshot},
        "models": {
            "chat": {
                "model": "fixture-chat", "endpoint_sha256": "1" * 64,
                "temperature": 0, "enable_thinking": False,
                "timeout_seconds": 45, "max_retries": 0,
                "generate": {
                    "response_format": {"type": "json_object"}, "max_tokens": None,
                    "max_tokens_policy": "not_sent_provider_default",
                },
                "stream": {"max_tokens": 4096, "stream_usage": True, "response_format": None},
            },
            "embedding": {
                "profile": deepcopy(PROFILE), "endpoint_sha256": "2" * 64,
                "batch_size": 10, "encoding_format": "float",
            },
            "rerank": {
                "model": "fixture-rerank", "endpoint_sha256": "3" * 64,
                "top_n_cap": 30, "return_documents": False,
            },
            "http": {
                "timeout_seconds": 45, "max_attempts": 2,
                "retry_statuses": [429, 502, 503, 504], "backoff_seconds": 0.5,
                "retry_transport_errors": False,
            },
        },
        "retrieval": {
            "vector_only_candidates": 10, "hybrid_vector_candidates": 20,
            "keyword_candidates": 20, "rrf_k": 60, "fusion_limit": 30,
            "default_search_limit": 8, "vector_metric": "cosine",
            "keyword_ranker": "ts_rank_cd", "rank_tiebreaker": "chunk_id_asc",
            "lexical_profile": deepcopy(LEXICAL),
        },
        "prompts": {"compose_system_sha256": "4" * 64, "citation_validation_sha256": "5" * 64},
        "implementation": {
            "source_sha256": {path: "6" * 64 for path in REQUIRED_SOURCE_PATHS},
            "uv_lock_sha256": "7" * 64, "pyproject_sha256": "8" * 64,
        },
        "execution_policy": {
            "retrieval_output_limit": 10, "model_context_limit": 8,
            "model_input_token_limit": 12000, "case_timeout_seconds": 300,
            "max_logical_provider_calls": 3,
        },
    }
