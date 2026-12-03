"""End-to-end component budgets use actual calls, retain failures and never fabricate totals."""

from __future__ import annotations

import asyncio
from copy import deepcopy

import pytest

from techresearch.support import experiment_runner
from techresearch.support.experiment_budget import ExperimentCaseBudget

from .test_s6_answer_adapter import answerer
from .test_s6_answer_context_limits import frozen_batch as full_batch
from .test_s6_budgeted_provider import RawProvider, known_usage
from .test_s6_verified_executor_contract import fixture_case, make_runner
from .test_s6_verified_executor_contract import frozen_batch as frozen_batch


class ActualRetrieval:
    def __init__(self, batch, *, empty=False, hang=False):
        self.batch, self.empty, self.hang = deepcopy(batch), empty, hang
        self.closed = False

    async def search_verified(self, owner, query, provider, *, scheme, version_ids, limit, budget=None):
        try:
            if self.hang:
                await asyncio.Event().wait()
            await provider.embed([query])
            if scheme == "hybrid_rerank":
                await provider.rerank(query, ["fixture document"])
            result = deepcopy(self.batch)
            if self.empty:
                result["hits"] = []
            return result
        finally:
            self.closed = True


class StreamAnswer:
    async def answer_verified(self, question, hits, snapshot, indexed, provider, *, scheme, budget, progress=None):
        pieces = [part async for part in provider.stream_text("fixture system", "fixture prompt")]
        return {"status": "completed", "answer": "".join(pieces), "citations": [], "gaps": []}


@pytest.mark.parametrize("scheme,total,calls", [("vector", 14, 2), ("hybrid_rerank", 19, 3)])
async def test_runner_counts_actual_calls_and_retains_every_phases_safe_usage(frozen_batch, scheme, total, calls):
    raw = RawProvider(usage=known_usage())
    runner = make_runner(frozen_batch, ActualRetrieval(frozen_batch), raw, answer_service=StreamAnswer())
    row = await runner.run_case(fixture_case(), scheme)
    assert row["status"] == "completed"
    assert row["usage"]["total_tokens"] == total
    assert row["logical_provider_calls"] == calls
    assert len(row["provider_calls"]) == calls
    assert [call["kind"] for call in row["provider_calls"]] == (
        ["embedding", "rerank", "chat_stream"] if calls == 3 else ["embedding", "chat_stream"]
    )
    assert "authorization" not in repr(row).lower()


async def test_hanging_verification_before_provider_is_stopped_by_the_whole_case_deadline(
    frozen_batch, monkeypatch,
):
    monkeypatch.setattr(experiment_runner, "ExperimentCaseBudget", lambda **kwargs: ExperimentCaseBudget(
        max_logical_provider_calls=kwargs["max_logical_provider_calls"], timeout_seconds=0.03,
    ))
    retrieval = ActualRetrieval(frozen_batch, hang=True)
    raw = RawProvider(usage=known_usage())
    runner = make_runner(frozen_batch, retrieval, raw, answer_service=StreamAnswer())
    row = await asyncio.wait_for(runner.run_case(fixture_case(), "vector"), timeout=0.5)
    assert row["status"] == "timed_out" and row["error_type"] == "case_timeout"
    assert row["logical_provider_calls"] == 0 and row["provider_calls"] == []
    assert row["recall_at_10"] == 0 and row["mrr"] == 0
    assert retrieval.closed and raw.invocations == []


async def test_unknown_usage_remains_unknown_but_preceding_phases_are_kept(frozen_batch):
    usage = known_usage()
    usage["chat_stream"] = None
    raw = RawProvider(usage=usage)
    runner = make_runner(frozen_batch, ActualRetrieval(frozen_batch), raw, answer_service=StreamAnswer())
    row = await runner.run_case(fixture_case(), "vector")
    assert row["usage"] is None and row["usage_known"] is False
    assert row["provider_calls"][0]["usage"] is not None
    assert row["provider_calls"][-1]["usage"] is None


async def test_no_hits_with_no_gold_is_an_explicit_evidence_gap_not_a_completed_empty_answer(frozen_batch):
    raw = RawProvider(usage=known_usage())
    row = await make_runner(
        frozen_batch, ActualRetrieval(frozen_batch, empty=True), raw, answer_service=StreamAnswer(),
    ).run_case(fixture_case(expected_chunk_ids=[]), "vector")
    assert row["status"] == "partial" and row["gaps"]
    assert row["recall_at_10"] is None and row["mrr"] is None
    assert row["logical_provider_calls"] == 1
    assert len(raw.invocations) == 1 and raw.invocations[0][0] == "embedding"


async def test_model_failure_preserves_retrieval_and_safe_prior_provider_usage(frozen_batch):
    raw = RawProvider(usage=known_usage())

    class FailAnswer(StreamAnswer):
        async def answer_verified(self, *args, **kwargs):
            raw.error = RuntimeError("private failure body")
            return await super().answer_verified(*args, **kwargs)

    row = await make_runner(
        frozen_batch, ActualRetrieval(frozen_batch), raw, answer_service=FailAnswer(),
    ).run_case(fixture_case(), "vector")
    assert row["status"] == "failed" and row["recall_at_10"] == 1 and row["mrr"] == 1
    assert row["retrieved_chunk_ids"] == ["fixture-chunk-1"]
    assert len(row["provider_calls"]) == 2 and row["provider_calls"][0]["usage"]
    assert "private failure body" not in repr(row)


async def test_deadline_after_first_answer_piece_keeps_partial_text_usage_and_closes_stream(
    monkeypatch,
):
    batch = full_batch()
    # The real answer validator needs full source positions. Bind a valid
    # index digest around that snapshot identity for the runner boundary.
    from .experiment_config_fixture import full_config
    from .test_s6_verified_executor_contract import resign_index

    indexed = deepcopy(full_config()["corpus"]["index_snapshot"])
    indexed["owner_id"] = batch["snapshot"]["owner_id"]
    indexed["version_ids"] = batch["snapshot"]["version_ids"]
    indexed["versions"][0]["version_id"] = indexed["version_ids"][0]
    indexed["corpus_snapshot_fingerprint"] = batch["snapshot"]["fingerprint"]
    resign_index(indexed)
    batch["index_snapshot"] = indexed
    monkeypatch.setattr(experiment_runner, "ExperimentCaseBudget", lambda **kwargs: ExperimentCaseBudget(
        max_logical_provider_calls=kwargs["max_logical_provider_calls"], timeout_seconds=0.03,
    ))
    raw = RawProvider(usage=known_usage(), hang="after-first-piece")
    row = await asyncio.wait_for(make_runner(
        batch, ActualRetrieval(batch), raw, answer_service=answerer(),
    ).run_case(fixture_case(expected_chunk_ids=["chunk-a"]), "vector"), timeout=0.5)
    assert row["status"] == "partial" and row["error_type"] == "case_timeout"
    assert row["answer"] == "Fixture answer[D1]." and row["gaps"]
    assert row["recall_at_10"] == 1 and row["mrr"] == 1
    assert raw.stream_closed.is_set() and row["logical_provider_calls"] == 2
    assert row["provider_calls"][-1]["status"] in {"cancelled", "timed_out"}


async def test_user_cancellation_propagates_without_leaving_an_open_provider(frozen_batch):
    raw = RawProvider(usage=known_usage(), hang="embedding")
    runner = make_runner(frozen_batch, ActualRetrieval(frozen_batch), raw, answer_service=StreamAnswer())
    task = asyncio.create_task(runner.run_case(fixture_case(), "vector"))
    await asyncio.wait_for(raw.entered.wait(), timeout=0.3)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert raw.closed.is_set()
