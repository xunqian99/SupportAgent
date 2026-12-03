"""L5d2: provider call and wall-clock budgets are enforced before awaits."""

from __future__ import annotations

import pytest


def budget(*, now=0.0, calls=3, timeout=300.0):
    from techresearch.support.experiment_budget import ExperimentCaseBudget

    def clock():
        return now
    return ExperimentCaseBudget(max_logical_provider_calls=calls,
                                timeout_seconds=timeout, clock=clock)


def test_budget_reserves_each_logical_provider_call_before_remote_work():
    item = budget(calls=3)
    assert item.reserve("embedding") == 1
    assert item.reserve("rerank") == 2
    assert item.reserve("chat") == 3
    with pytest.raises(ValueError, match="budget"):
        item.reserve("chat")
    assert item.logical_provider_calls == 3


def test_budget_rejects_call_after_deadline_without_incrementing_count():
    current = [10.0]
    from techresearch.support.experiment_budget import ExperimentCaseBudget

    item = ExperimentCaseBudget(max_logical_provider_calls=3, timeout_seconds=5,
                                clock=lambda: current[0])
    assert item.reserve("embedding") == 1
    current[0] = 15.01
    with pytest.raises(ValueError, match="timeout"):
        item.reserve("chat")
    assert item.logical_provider_calls == 1


def test_budget_remaining_seconds_is_bounded_and_never_negative():
    current = [3.0]
    from techresearch.support.experiment_budget import ExperimentCaseBudget

    item = ExperimentCaseBudget(max_logical_provider_calls=3, timeout_seconds=2,
                                clock=lambda: current[0])
    assert item.remaining_seconds() == 2
    current[0] = 6.0
    assert item.remaining_seconds() == 0


@pytest.mark.asyncio
async def test_answer_stream_is_not_started_after_budget_is_exhausted():
    from .test_s6_answer_adapter import StreamProvider, _batch, answerer

    provider = StreamProvider(["不应调用[D1]"])
    item = budget(calls=0)
    result = await answerer().answer_verified(
        "怎样核对 worker？", _batch()["hits"], _batch()["snapshot"],
        _batch()["index_snapshot"], provider, budget=item,
    )
    assert result["status"] == "failed" and provider.stream_calls == []
