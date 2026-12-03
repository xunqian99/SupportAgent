"""L5b current-Support retrieval experiment contract tests.

These tests intentionally use only in-memory retrieval/provider doubles.  They
must not reach the legacy Library/ResearchGraph or any external service.
"""

from __future__ import annotations

from copy import deepcopy

import pytest

from techresearch.support.experiment_runner import SupportRetrievalExperimentRunner
from techresearch.support.index_snapshot import build_index_snapshot

from .experiment_config_fixture import LEXICAL, PROFILE

OWNER = "fixture-experiment-owner"
VERSION_IDS = ["version-a", "version-b"]
CORPUS_FP = "a" * 64
INDEX = build_index_snapshot(
    OWNER, VERSION_IDS, CORPUS_FP, PROFILE, LEXICAL,
    [{"version_id": version, "chunks": [
        {"chunk_id": version + "-fixture-chunk", "ordinal": 0,
         "embedding_text": "fixture source text", "embedding": [0.25] * 1024,
         "terms": "'fixture':1"},
    ]} for version in VERSION_IDS],
)
INDEX_FP = INDEX["fingerprint"]
SCHEMES = ["vector", "hybrid", "hybrid_rerank"]


def case(case_id="case-1", *, expected_chunk_ids=None, category="doc_qa"):
    return {
        "id": case_id,
        "question": "worker 如何核对当前队列？",
        "category": category,
        "expected_chunk_ids": ["chunk-1"] if expected_chunk_ids is None else expected_chunk_ids,
        "required_points": ["说明核对范围"],
    }


def hit(chunk_id, *, version="version-a", text="原文证据"):
    return {
        "chunk_id": chunk_id,
        "source_version_id": version,
        "text": text,
        "citation": {"chunk_id": chunk_id, "source_version_id": version, "quote": text},
    }


class RetrievalDouble:
    def __init__(self, hits=None, error=None):
        self.hits = list(hits or [])
        self.error = error
        self.calls = []
        self.index_snapshot_fingerprint = INDEX_FP

    async def search_verified(self, owner_id, query, provider, *, scheme, version_ids, limit, budget=None):
        # Synthetic verification fixture; real index/session behavior has its
        # own PG tests. Preserve the original routing/metric assertions below.
        if self.index_snapshot_fingerprint != INDEX_FP:
            raise ValueError("scope_drift")
        self.calls.append({
            "owner_id": owner_id, "query": query, "provider": provider.raw,
            "scheme": scheme, "version_ids": list(version_ids), "limit": limit,
        })
        if self.error is not None:
            raise self.error
        return {
            "hits": deepcopy(self.hits),
            "snapshot": {"owner_id": OWNER, "version_ids": list(VERSION_IDS),
                         "fingerprint": CORPUS_FP},
            "index_snapshot": deepcopy(INDEX),
        }


class ProviderDouble:
    def __init__(self, *, error=None, usage=None):
        self.error = error
        self.usage = usage
        self.calls = []

    async def generate(self, question, context):
        self.calls.append({"question": question, "context": deepcopy(context)})
        if self.error is not None:
            raise self.error
        return {"answer": "基于证据的回答", "usage": self.usage, "citations": []}


def runner(retrieval, provider=None, *, version_ids=None, index_fp=INDEX_FP):
    raw = provider if provider is not None else ProviderDouble()

    class ComponentAnswer:
        async def answer_verified(self, question, hits, snapshot, indexed, scoped, **kwargs):
            result = await raw.generate(question, hits)
            return {"status": "completed", "citations": [], "gaps": [], **result}

    return SupportRetrievalExperimentRunner(
        retrieval=retrieval,
        provider=raw,
        answer_service=ComponentAnswer(),
        owner_id=OWNER,
        version_ids=VERSION_IDS if version_ids is None else version_ids,
        corpus_snapshot_fingerprint=CORPUS_FP,
        index_snapshot_fingerprint=index_fp,
        output_limit=10,
        model_context_limit=8,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("scheme", SCHEMES)
async def test_each_current_support_scheme_uses_the_frozen_scope_and_evaluation_top10(scheme):
    retrieval = RetrievalDouble([hit(f"chunk-{i}") for i in range(12)])
    provider = ProviderDouble(usage=None)
    row = await runner(retrieval, provider).run_case(case(), scheme)

    assert row["status"] in {"completed", "partial"}
    assert row["scheme"] == scheme
    assert retrieval.calls == [{
        "owner_id": OWNER,
        "query": "worker 如何核对当前队列？",
        "provider": provider,
        "scheme": scheme,
        "version_ids": VERSION_IDS,
        "limit": 10,
    }]
    assert len(row["retrieved_chunk_ids"]) == 10
    assert row["usage"] is None


@pytest.mark.asyncio
async def test_duplicate_hits_are_deduplicated_before_top10_and_context_is_at_most_eight():
    hits = [hit("same") for _ in range(4)] + [hit(f"unique-{i}") for i in range(10)]
    retrieval, provider = RetrievalDouble(hits), ProviderDouble()
    row = await runner(retrieval, provider).run_case(case(), "hybrid")

    assert row["retrieved_chunk_ids"] == ["same", *[f"unique-{i}" for i in range(9)]]
    assert len(provider.calls) == 1
    assert len(provider.calls[0]["context"]) <= 8
    assert [item["chunk_id"] for item in provider.calls[0]["context"]] == row["retrieved_chunk_ids"][:8]


@pytest.mark.asyncio
async def test_scope_drift_fails_the_case_without_publishing_an_answer():
    retrieval = RetrievalDouble(error=ValueError("scope_drift"))
    provider = ProviderDouble()
    row = await runner(retrieval, provider).run_case(case(), "vector")

    assert row["status"] == "failed"
    assert row["error_type"] == "scope_drift"
    assert "answer" not in row
    assert provider.calls == []


@pytest.mark.asyncio
async def test_provider_failure_keeps_a_failed_row_and_unknown_usage():
    retrieval = RetrievalDouble([hit("chunk-1")])
    provider = ProviderDouble(error=RuntimeError("provider unavailable"))
    row = await runner(retrieval, provider).run_case(case(), "hybrid_rerank")

    assert row["status"] == "failed"
    assert row["error_type"] == "RuntimeError"
    assert row["retrieved_chunk_ids"] == ["chunk-1"]
    assert row["usage"] is None


@pytest.mark.asyncio
async def test_empty_retrieval_with_gold_is_a_zero_metric_failed_case():
    retrieval = RetrievalDouble([])
    row = await runner(retrieval).run_case(case(expected_chunk_ids=["gold-chunk"]), "vector")

    assert row["status"] == "failed"
    assert row["recall_at_10"] == 0.0
    assert row["mrr"] == 0.0
    assert row["human_quality"] is None


@pytest.mark.asyncio
async def test_empty_gold_is_not_scored_as_zero_and_human_quality_stays_na():
    retrieval = RetrievalDouble([])
    row = await runner(retrieval).run_case(
        case(category="unanswerable", expected_chunk_ids=[]), "hybrid",
    )

    assert row["status"] in {"completed", "partial"}
    assert row["recall_at_10"] is None
    assert row["mrr"] is None
    assert row["human_quality"] is None


@pytest.mark.asyncio
async def test_run_keeps_every_case_by_scheme_in_the_failure_denominator():
    retrieval = RetrievalDouble([hit("chunk-1")])
    provider = ProviderDouble(error=RuntimeError("provider unavailable"))
    rows = await runner(retrieval, provider).run(
        [case("a"), case("b", expected_chunk_ids=[])], schemes=SCHEMES,
    )

    assert len(rows) == 2 * len(SCHEMES)
    assert {(row["case_id"], row["scheme"]) for row in rows} == {
        (case_id, scheme) for case_id in ("a", "b") for scheme in SCHEMES
    }
    assert all(row["status"] == "failed" for row in rows)


@pytest.mark.asyncio
async def test_unknown_scheme_and_empty_frozen_scope_fail_before_retrieval():
    retrieval = RetrievalDouble([hit("chunk-1")])
    with pytest.raises(ValueError):
        await runner(retrieval).run_case(case(), "agent")
    assert retrieval.calls == []

    with pytest.raises(ValueError):
        runner(retrieval, version_ids=[])


@pytest.mark.asyncio
async def test_index_identity_is_required_for_every_experiment_runner():
    retrieval = RetrievalDouble([hit("chunk-1")])
    with pytest.raises(ValueError):
        SupportRetrievalExperimentRunner(
            retrieval=retrieval, provider=ProviderDouble(), owner_id=OWNER,
            version_ids=VERSION_IDS, corpus_snapshot_fingerprint=CORPUS_FP,
            index_snapshot_fingerprint=None, output_limit=10, model_context_limit=8,
        )


@pytest.mark.asyncio
async def test_index_fingerprint_drift_fails_before_retrieval():
    retrieval = RetrievalDouble([hit("chunk-1")])
    retrieval.index_snapshot_fingerprint = "c" * 64
    row = await runner(retrieval).run_case(case(), "vector")
    assert row["status"] == "failed" and row["error_type"] == "scope_drift"
    assert retrieval.calls == []
