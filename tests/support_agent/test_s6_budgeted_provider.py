"""L5d4: enforce actual provider calls, deadlines, cleanup and safe usage.

All providers below are explicit in-memory fixtures. The outer wait_for bounds
tests only; the tighter case deadline must do the production cancellation.
No provider credential, database, HTTP connection or model is used here.
"""

from __future__ import annotations

import asyncio
import time
from copy import deepcopy

import pytest

from techresearch.support.experiment_budget import ExperimentCaseBudget

SECRET = "fixture-private-provider-authorization-credential"


def wrapped(raw, budget):
    from techresearch.support.experiment_budget import BudgetedExperimentProvider

    return BudgetedExperimentProvider(raw, budget)


class RawProvider:
    """Fixture usage is appended by the raw adapter when each call finishes."""

    embedding_profile = {"model": "fixture-embedding", "dimensions": 1024,
                         "profile_version": "fixture-v1"}

    def __init__(self, *, usage=None, hang=None, error=None, retries=False):
        self.calls = []
        self.invocations = []
        self.usage = deepcopy({} if usage is None else usage)
        self.hang = hang
        self.error = error
        self.retries = retries
        self.entered = asyncio.Event()
        self.closed = asyncio.Event()
        self.stream_closed = asyncio.Event()
        self.credentials = SECRET

    def record(self, kind, *, completed=True):
        self.calls.append({
            "kind": kind, "model": "fixture-model", "usage": deepcopy(self.usage.get(kind)),
            "status": "completed" if completed else "failed", "response_valid": completed,
            "seconds": 0.01, "Authorization": SECRET, "raw_response": {"token": SECRET},
            "error": None if completed else SECRET,
        })

    async def invoke(self, kind, arguments):
        self.invocations.append((kind, deepcopy(arguments)))
        self.entered.set()
        finished = False
        try:
            if self.hang == kind:
                await asyncio.Event().wait()
            if self.error is not None:
                raise self.error
            if self.retries:
                self.record(kind, completed=False)
            finished = True
            return [[0.25] * 1024] if kind == "embedding" else [(0, 0.9)]
        finally:
            self.record(kind, completed=finished)
            self.closed.set()

    async def embed(self, texts):
        return await self.invoke("embedding", texts)

    async def rerank(self, query, documents):
        return await self.invoke("rerank", [query, documents])

    async def stream_text(self, system, prompt):
        self.invocations.append(("chat_stream", [system, prompt]))
        self.entered.set()
        finished = False
        try:
            if self.hang == "chat_stream":
                await asyncio.Event().wait()
            yield "Fixture answer[D1]."
            if self.error is not None:
                raise self.error
            if self.hang == "after-first-piece":
                await asyncio.Event().wait()
            finished = True
        finally:
            self.record("chat_stream", completed=finished)
            self.closed.set()
            self.stream_closed.set()


async def perform(provider, kind):
    if kind == "embedding":
        return await provider.embed(["fixture question"])
    if kind == "rerank":
        return await provider.rerank("fixture question", ["fixture document"])
    return [piece async for piece in provider.stream_text("fixture system", "fixture prompt")]


def known_usage():
    return {
        "embedding": {"prompt_tokens": 3, "total_tokens": 3},
        "rerank": {"input_tokens": 5, "output_tokens": 0, "total_tokens": 5},
        "chat_stream": {"input_tokens": 7, "output_tokens": 4, "total_tokens": 11},
    }


@pytest.mark.asyncio
async def test_fourth_logical_call_is_rejected_before_the_raw_adapter_and_not_counted():
    raw = RawProvider(usage=known_usage())
    budget = ExperimentCaseBudget(max_logical_provider_calls=3, timeout_seconds=1)
    provider = wrapped(raw, budget)
    await perform(provider, "embedding")
    await perform(provider, "rerank")
    await perform(provider, "chat_stream")
    before = deepcopy(raw.invocations)

    with pytest.raises(ValueError, match="budget"):
        await provider.embed(["must not be sent"])

    assert raw.invocations == before
    assert budget.logical_provider_calls == 3
    assert provider.summary()["logical_provider_calls"] == 3
    assert len(provider.calls) == 3


@pytest.mark.asyncio
async def test_expired_budget_refuses_a_raw_request_without_reserving_it():
    now = [10.0]
    budget = ExperimentCaseBudget(max_logical_provider_calls=3, timeout_seconds=1,
                                  clock=lambda: now[0])
    raw = RawProvider()
    provider = wrapped(raw, budget)
    now[0] = 11.01

    with pytest.raises(ValueError, match="timeout"):
        await provider.embed(["must not be sent"])

    assert raw.invocations == [] and raw.calls == [] and provider.calls == []
    assert budget.logical_provider_calls == 0


@pytest.mark.asyncio
async def test_all_three_phases_are_normalized_aggregated_and_sanitized():
    usage = known_usage()
    usage["chat_stream"].update({"private": {"Authorization": SECRET}, "bool_counter": True})
    raw = RawProvider(usage=usage)
    provider = wrapped(raw, ExperimentCaseBudget(timeout_seconds=1))
    for kind in ("embedding", "rerank", "chat_stream"):
        await perform(provider, kind)

    result = provider.summary()
    assert result["usage_known"] is True
    assert result["usage"] == {"input_tokens": 15, "output_tokens": 4, "total_tokens": 19}
    assert result["logical_provider_calls"] == 3
    assert [call["kind"] for call in result["calls"]] == ["embedding", "rerank", "chat_stream"]
    assert all(call["status"] == "completed" and len(call["attempts"]) == 1
               for call in result["calls"])
    assert SECRET not in repr(result) and "Authorization" not in repr(result)
    assert provider.embedding_profile == raw.embedding_profile
    # The caller must not be able to rewrite the facade's audit by editing a summary.
    result["calls"][0]["attempts"].clear()
    assert len(provider.summary()["calls"][0]["attempts"]) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("unknown", [
    None,
    {"input_tokens": True, "output_tokens": 1, "total_tokens": 2},
    {"input_tokens": -1, "output_tokens": 1, "total_tokens": 0},
    {"input_tokens": 1, "prompt_tokens": 2, "output_tokens": 1, "total_tokens": 2},
])
async def test_one_unknown_or_invalid_phase_prevents_a_fabricated_complete_total(unknown):
    usage = known_usage()
    usage["rerank"] = unknown
    provider = wrapped(RawProvider(usage=usage), ExperimentCaseBudget(timeout_seconds=1))
    for kind in ("embedding", "rerank", "chat_stream"):
        await perform(provider, kind)

    result = provider.summary()
    assert result["usage"] is None and result["usage_known"] is False
    assert result["calls"][0]["usage"] is not None
    assert result["calls"][-1]["usage"] is not None
    assert result["logical_provider_calls"] == 3


@pytest.mark.asyncio
async def test_raw_adapter_history_is_not_counted_as_this_cases_usage():
    raw = RawProvider(usage=known_usage())
    raw.calls.append({"kind": "embedding", "usage": {"total_tokens": 9000}, "Authorization": SECRET})
    provider = wrapped(raw, ExperimentCaseBudget(timeout_seconds=1))
    await provider.embed(["fixture question"])

    result = provider.summary()
    assert result["usage"] == {"input_tokens": 3, "output_tokens": 0, "total_tokens": 3}
    assert len(result["calls"]) == 1 and len(result["calls"][0]["attempts"]) == 1
    assert "9000" not in repr(result) and SECRET not in repr(result)


@pytest.mark.asyncio
async def test_http_retry_attempts_remain_one_logical_call_with_safe_attempt_records():
    raw = RawProvider(usage=known_usage(), retries=True)
    provider = wrapped(raw, ExperimentCaseBudget(timeout_seconds=1))
    await provider.embed(["fixture question"])

    result = provider.summary()
    assert result["logical_provider_calls"] == 1 and len(result["calls"]) == 1
    assert result["calls"][0]["kind"] == "embedding"
    assert len(result["calls"][0]["attempts"]) == 2
    assert result["calls"][0]["status"] == "completed"
    assert SECRET not in repr(result) and "raw_response" not in repr(result)


@pytest.mark.asyncio
async def test_provider_failure_retains_previous_usage_without_exposing_exception_text():
    raw = RawProvider(usage=known_usage())
    provider = wrapped(raw, ExperimentCaseBudget(timeout_seconds=1))
    await provider.embed(["fixture question"])
    raw.error = RuntimeError(SECRET)
    with pytest.raises(RuntimeError):
        await provider.rerank("fixture question", ["fixture document"])

    result = provider.summary()
    assert len(result["calls"]) == 2
    assert result["calls"][0]["usage"] is not None
    assert result["calls"][1]["status"] == "failed"
    assert SECRET not in repr(result)


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["embedding", "rerank", "chat_stream"])
async def test_hanging_provider_is_cancelled_by_the_case_deadline_and_runs_cleanup(kind):
    raw = RawProvider(usage=known_usage(), hang=kind)
    provider = wrapped(raw, ExperimentCaseBudget(timeout_seconds=0.03))
    started = time.monotonic()

    with pytest.raises(TimeoutError):
        await asyncio.wait_for(perform(provider, kind), timeout=0.5)

    assert time.monotonic() - started < 0.25
    assert raw.entered.is_set() and raw.closed.is_set()
    assert provider.calls[-1]["status"] == "timed_out"
    assert provider.summary()["logical_provider_calls"] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["embedding", "chat_stream"])
async def test_external_cancellation_propagates_and_closes_the_owned_operation(kind):
    raw = RawProvider(usage=known_usage(), hang=kind)
    provider = wrapped(raw, ExperimentCaseBudget(timeout_seconds=1))
    task = asyncio.create_task(perform(provider, kind))
    try:
        await asyncio.wait_for(raw.entered.wait(), timeout=0.3)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    assert raw.closed.is_set()
    assert provider.calls[-1]["status"] == "cancelled"


@pytest.mark.asyncio
async def test_early_stream_close_immediately_closes_the_underlying_generator():
    raw = RawProvider(usage=known_usage(), hang="after-first-piece")
    provider = wrapped(raw, ExperimentCaseBudget(timeout_seconds=1))
    stream = provider.stream_text("fixture system", "fixture prompt")

    assert await asyncio.wait_for(anext(stream), timeout=0.3) == "Fixture answer[D1]."
    await stream.aclose()

    assert raw.stream_closed.is_set()
    assert provider.calls[-1]["status"] == "cancelled"
    assert provider.summary()["logical_provider_calls"] == 1


@pytest.mark.parametrize("changes", [
    {"max_logical_provider_calls": 2.0},
    {"timeout_seconds": float("nan")},
    {"timeout_seconds": float("inf")},
    {"timeout_seconds": True},
])
def test_budget_configuration_rejects_nonfinite_or_coerced_limits(changes):
    with pytest.raises(ValueError):
        ExperimentCaseBudget(**changes)


@pytest.mark.asyncio
async def test_partial_reported_usage_is_preserved_without_claiming_a_complete_total():
    raw = RawProvider(usage={"embedding": {"total_tokens": 7, "private": SECRET}})
    provider = wrapped(raw, ExperimentCaseBudget(timeout_seconds=1))
    await provider.embed(["fixture question"])
    summary = provider.summary()
    assert summary["usage"] is None and summary["usage_known"] is False
    assert summary["calls"][0]["attempts"][0]["reported_usage"] == {"total_tokens": 7}
    assert SECRET not in repr(summary)
