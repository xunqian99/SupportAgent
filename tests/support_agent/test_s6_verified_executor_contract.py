"""Frozen experiments require an explicitly verified retrieval result.

All source, model and human-quality data in this file are component fixtures.
They do not connect to PostgreSQL, invoke a provider, or sign a real dataset.
The database-view guarantee is exercised by the separate retrieval PG tests.
"""

from __future__ import annotations

import hashlib
import json
from copy import deepcopy

import pytest

from techresearch.support.experiment_runner import SupportRetrievalExperimentRunner
from techresearch.support.index_snapshot import build_index_snapshot

from .experiment_config_fixture import full_config


@pytest.fixture
def frozen_batch():
    config = full_config()
    indexed = config["corpus"]["index_snapshot"]
    return {
        "hits": [fixture_hit("fixture-chunk-1", indexed["version_ids"][0])],
        "snapshot": {
            "owner_id": config["owner_id"],
            "version_ids": list(indexed["version_ids"]),
            "fingerprint": config["corpus"]["snapshot_fingerprint"],
        },
        "index_snapshot": deepcopy(indexed),
    }


def fixture_hit(chunk_id, version_id):
    return {
        "chunk_id": chunk_id, "source_version_id": version_id,
        "source_id": "fixture-source", "text": "fixture source text",
        "citation": {
            "chunk_id": chunk_id, "source_version_id": version_id,
            "quote": "fixture source text",
        },
    }


def fixture_case(*, expected_chunk_ids=None):
    return {
        "id": "fixture-verified-case", "category": "doc_qa",
        "question": "Fixture question about a worker queue.",
        "required_points": ["Fixture required point."],
        "expected_chunk_ids": ["fixture-chunk-1"] if expected_chunk_ids is None else expected_chunk_ids,
    }


def call_record(owner_id, query, provider, scheme, version_ids, limit):
    return {
        "owner_id": owner_id, "query": query, "provider": provider,
        "scheme": scheme, "version_ids": list(version_ids), "limit": limit,
    }


class VerifiedRetrievalDouble:
    def __init__(self, batch, *, error=None):
        self.batch = deepcopy(batch)
        self.error = error
        self.verified_calls = []
        self.legacy_calls = []

    async def search_verified(self, owner_id, query, provider, *, scheme, version_ids, limit, budget=None):
        self.verified_calls.append(call_record(owner_id, query, provider.raw, scheme, version_ids, limit))
        if self.error is not None:
            raise self.error
        return deepcopy(self.batch)

    async def search(self, owner_id, query, provider, *, scheme, version_ids, limit):
        # Keeping this ordinary route usable makes a bypass an observable
        # contract failure, rather than a missing-method or fixture exception.
        self.legacy_calls.append(call_record(owner_id, query, provider, scheme, version_ids, limit))
        if self.error is not None:
            raise self.error
        return deepcopy(self.batch["hits"])


class LegacyRetrievalDouble:
    def __init__(self, hits):
        self.hits = deepcopy(hits)
        self.calls = []

    async def search(self, owner_id, query, provider, *, scheme, version_ids, limit):
        self.calls.append(call_record(owner_id, query, provider, scheme, version_ids, limit))
        return deepcopy(self.hits)


class AnswerDouble:
    def __init__(self, *, error=None):
        self.error = error
        self.calls = []

    async def generate(self, question, context):
        self.calls.append({"question": question, "context": deepcopy(context)})
        if self.error is not None:
            raise self.error
        return {"answer": "Explicit component answer fixture[D1].", "usage": None, "citations": []}


class VerifiedAnswerDouble:
    def __init__(self, *, error=None):
        self.error = error
        self.calls = []

    async def answer_verified(self, question, hits, snapshot, index_snapshot, provider, *, scheme, budget, progress=None):
        self.calls.append({"question": question, "hits": deepcopy(hits), "scheme": scheme,
                           "budget": budget, "snapshot": deepcopy(snapshot),
                           "index_snapshot": deepcopy(index_snapshot)})
        budget.reserve("chat")
        if self.error is not None:
            raise self.error
        return {"status": "completed", "answer": "回答[D1]。", "usage": None,
                "citations": [{"chunk_id": hits[0]["chunk_id"]}], "gaps": []}


def make_runner(frozen, retrieval, provider, *, index_fingerprint=None, answer_service=None):
    class ComponentAnswer:
        async def answer_verified(self, question, hits, snapshot, indexed, scoped, **kwargs):
            # Explicit component fake; production no longer has generate fallback.
            result = await provider.generate(question, hits)
            return {"status": "completed", "citations": [], "gaps": [], **result}

    return SupportRetrievalExperimentRunner(
        retrieval=retrieval, provider=provider,
        answer_service=ComponentAnswer() if answer_service is None else answer_service,
        owner_id=frozen["snapshot"]["owner_id"],
        version_ids=list(frozen["snapshot"]["version_ids"]),
        corpus_snapshot_fingerprint=frozen["snapshot"]["fingerprint"],
        index_snapshot_fingerprint=(
            frozen["index_snapshot"]["fingerprint"] if index_fingerprint is None else index_fingerprint
        ),
        output_limit=10, model_context_limit=8,
    )


def resign_index(indexed):
    unsigned = {key: value for key, value in indexed.items() if key != "fingerprint"}
    raw = json.dumps(unsigned, ensure_ascii=False, sort_keys=True,
                     separators=(",", ":"), allow_nan=False).encode("utf-8")
    indexed["fingerprint"] = hashlib.sha256(raw).hexdigest()


@pytest.mark.asyncio
@pytest.mark.parametrize("scheme", ["vector", "hybrid", "hybrid_rerank"])
async def test_runner_requires_the_verified_route_and_passes_the_frozen_scope(frozen_batch, scheme):
    retrieval = VerifiedRetrievalDouble(frozen_batch)
    provider = AnswerDouble()
    before = deepcopy(retrieval.batch)
    case = fixture_case()
    row = await make_runner(frozen_batch, retrieval, provider).run_case(case, scheme)

    assert row["status"] in {"completed", "partial"}
    assert retrieval.verified_calls == [call_record(
        frozen_batch["snapshot"]["owner_id"], case["question"], provider, scheme,
        frozen_batch["snapshot"]["version_ids"], 10,
    )]
    assert retrieval.legacy_calls == [] and len(provider.calls) == 1
    assert row["retrieved_chunk_ids"] == ["fixture-chunk-1"]
    assert row["recall_at_10"] == 1.0 and row["mrr"] == 1.0
    assert row["human_quality"] is None and retrieval.batch == before


@pytest.mark.asyncio
async def test_runner_uses_verified_plain_text_answer_service_and_preserves_batch_metrics(frozen_batch):
    retrieval = VerifiedRetrievalDouble(frozen_batch)
    provider = AnswerDouble()
    answer = VerifiedAnswerDouble()
    runner = make_runner(frozen_batch, retrieval, provider, answer_service=answer)
    row = await runner.run_case(fixture_case(), "vector")

    assert row["status"] == "completed"
    assert row["answer"] == "回答[D1]。"
    assert row["retrieved_chunk_ids"] == ["fixture-chunk-1"]
    assert row["recall_at_10"] == 1.0 and row["mrr"] == 1.0
    assert len(answer.calls) == 1 and answer.calls[0]["scheme"] == "vector"
    # This synthetic retrieval double makes no provider calls; only the
    # explicit answer fixture reserves one. Actual phase counts have own tests.
    assert answer.calls[0]["budget"].logical_provider_calls == 1
    assert provider.calls == []


@pytest.mark.asyncio
async def test_runner_answer_failure_keeps_verified_hits_and_metrics(frozen_batch):
    retrieval = VerifiedRetrievalDouble(frozen_batch)
    answer = VerifiedAnswerDouble(error=RuntimeError("private answer marker"))
    row = await make_runner(frozen_batch, retrieval, AnswerDouble(), answer_service=answer).run_case(
        fixture_case(), "hybrid",
    )

    assert row["status"] == "failed"
    assert row["retrieved_chunk_ids"] == ["fixture-chunk-1"]
    assert row["recall_at_10"] == 1.0 and row["mrr"] == 1.0
    assert "private answer marker" not in str(row)


@pytest.mark.asyncio
@pytest.mark.parametrize("gold", [["fixture-chunk-1"], []])
async def test_plain_search_cannot_bypass_index_verification_or_call_the_model(frozen_batch, gold):
    retrieval = LegacyRetrievalDouble(frozen_batch["hits"])
    provider = AnswerDouble()
    row = await make_runner(frozen_batch, retrieval, provider).run_case(
        fixture_case(expected_chunk_ids=gold), "vector",
    )

    assert row["status"] == "failed" and row["error_type"] == "unverified_retrieval"
    assert retrieval.calls == [] and provider.calls == [] and "answer" not in row
    assert row["recall_at_10"] == (0.0 if gold else None)
    assert row["mrr"] == (0.0 if gold else None) and row["human_quality"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize("mutation", [
    "snapshot-owner", "snapshot-versions", "snapshot-fingerprint", "index-fingerprint",
    "resigned-index-owner", "resigned-index-versions", "resigned-index-corpus",
])
async def test_batch_identities_and_corpus_link_must_match_the_frozen_experiment(frozen_batch, mutation):
    batch = deepcopy(frozen_batch)
    indexed = batch["index_snapshot"]
    expected_index_fp = frozen_batch["index_snapshot"]["fingerprint"]
    if mutation == "snapshot-owner":
        batch["snapshot"]["owner_id"] = "foreign-owner"
    elif mutation == "snapshot-versions":
        batch["snapshot"]["version_ids"] = ["foreign-version"]
    elif mutation == "snapshot-fingerprint":
        batch["snapshot"]["fingerprint"] = "0" * 64
    elif mutation == "index-fingerprint":
        indexed["fingerprint"] = "0" * 64
    else:
        if mutation == "resigned-index-owner":
            indexed["owner_id"] = "foreign-owner"
        elif mutation == "resigned-index-versions":
            indexed["version_ids"] = ["foreign-version"]
            indexed["versions"][0]["version_id"] = "foreign-version"
        else:
            indexed["corpus_snapshot_fingerprint"] = "d" * 64
        resign_index(indexed)
        # This deliberately matches the returned index fingerprint. A mere
        # fingerprint-string comparison cannot catch the broken relationships.
        expected_index_fp = indexed["fingerprint"]
    retrieval, provider = VerifiedRetrievalDouble(batch), AnswerDouble()
    row = await make_runner(
        frozen_batch, retrieval, provider, index_fingerprint=expected_index_fp,
    ).run_case(fixture_case(), "hybrid")

    assert row["status"] == "failed" and row["error_type"] == "scope_drift"
    assert provider.calls == [] and "answer" not in row
    assert row["retrieved_chunk_ids"] == []
    assert row["recall_at_10"] == 0.0 and row["mrr"] == 0.0
    assert row["human_quality"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize("field", ["vector_digest", "terms_digest", "chunk_digest"])
async def test_matching_index_fingerprint_is_not_a_substitute_for_validating_its_body(frozen_batch, field):
    batch = deepcopy(frozen_batch)
    assert batch["index_snapshot"]["versions"][0][field] != "0" * 64
    batch["index_snapshot"]["versions"][0][field] = "0" * 64
    assert batch["index_snapshot"]["fingerprint"] == frozen_batch["index_snapshot"]["fingerprint"]
    retrieval, provider = VerifiedRetrievalDouble(batch), AnswerDouble()
    row = await make_runner(frozen_batch, retrieval, provider).run_case(fixture_case(), "vector")

    assert row["status"] == "failed" and row["error_type"] == "scope_drift"
    assert provider.calls == [] and "answer" not in row
    assert row["recall_at_10"] == 0.0 and row["mrr"] == 0.0


@pytest.mark.asyncio
@pytest.mark.parametrize("gold", [["fixture-chunk-1"], []])
async def test_retrieval_failures_keep_metric_keys_unknown_quality_and_safe_errors(frozen_batch, gold):
    marker = "private provider DSN and credential marker"
    retrieval = VerifiedRetrievalDouble(frozen_batch, error=RuntimeError(marker))
    provider = AnswerDouble()
    row = await make_runner(frozen_batch, retrieval, provider).run_case(
        fixture_case(expected_chunk_ids=gold), "hybrid_rerank",
    )

    assert row["status"] == "failed" and row["error_type"] == "RuntimeError"
    assert row["retrieved_chunk_ids"] == [] and provider.calls == []
    assert row["recall_at_10"] == (0.0 if gold else None)
    assert row["mrr"] == (0.0 if gold else None)
    assert row["usage"] is None and row["human_quality"] is None
    assert marker not in json.dumps(row, ensure_ascii=False)


@pytest.mark.asyncio
async def test_answer_failure_preserves_the_verified_rankings_and_retrieval_metrics(frozen_batch):
    frozen = deepcopy(frozen_batch)
    version = frozen["snapshot"]["version_ids"][0]
    indexed = frozen["index_snapshot"]
    frozen["hits"] = [fixture_hit("fixture-other-chunk", version), *frozen["hits"]]
    frozen["index_snapshot"] = build_index_snapshot(
        indexed["owner_id"], indexed["version_ids"], indexed["corpus_snapshot_fingerprint"],
        indexed["embedding_profile"], indexed["lexical_profile"],
        [{"version_id": version, "chunks": [
            {"chunk_id": hit["chunk_id"], "ordinal": ordinal,
             "embedding_text": hit["text"], "embedding": [0.25] * 1024,
             "terms": "'fixture':1 'source':2 'text':3"}
            for ordinal, hit in enumerate(frozen["hits"])
        ]}],
    )
    batch = deepcopy(frozen)
    retrieval = VerifiedRetrievalDouble(batch)
    marker = "private model credential marker"
    provider = AnswerDouble(error=RuntimeError(marker))
    row = await make_runner(frozen, retrieval, provider).run_case(
        fixture_case(expected_chunk_ids=["fixture-chunk-1", "fixture-unrecalled-gold"]), "hybrid",
    )

    assert row["status"] == "failed" and row["error_type"] == "RuntimeError"
    assert len(retrieval.verified_calls) == 1 and retrieval.legacy_calls == []
    assert row["retrieved_chunk_ids"] == ["fixture-other-chunk", "fixture-chunk-1"]
    assert row["recall_at_10"] == 0.5 and row["mrr"] == 0.5
    assert row["human_quality"] is None and row["usage"] is None and "answer" not in row
    assert marker not in json.dumps(row, ensure_ascii=False)
