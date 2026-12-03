"""Result rows keep safe errors for successful, failed and timed-out cases."""

from __future__ import annotations

import pytest

from .test_s6_support_experiment_executor import RetrievalDouble, case, hit, runner


@pytest.mark.asyncio
async def test_completed_runner_row_has_explicit_empty_errors():
    value = await runner(RetrievalDouble([hit("chunk-1")])).run_case(case(), "vector")
    assert value["status"] == "completed"
    assert value["errors"] == [] and value["human_quality"] is None


@pytest.mark.asyncio
async def test_failed_runner_row_keeps_only_safe_error_and_failure_denominator():
    private = "Authorization=fixture-private-provider-marker"
    value = await runner(RetrievalDouble(error=RuntimeError(private))).run_case(case(), "vector")
    assert value["status"] == "failed"
    assert isinstance(value["errors"], list) and value["errors"]
    assert all(isinstance(error, str) for error in value["errors"])
    assert private not in repr(value)
    assert value["error_type"] == "RuntimeError"
    assert value["recall_at_10"] == value["mrr"] == 0.0


@pytest.mark.asyncio
async def test_timed_out_runner_row_has_explicit_timeout_error_without_losing_metrics(monkeypatch):
    selected = runner(RetrievalDouble())

    async def timeout(*args, **kwargs):
        raise TimeoutError("fixture timeout")

    monkeypatch.setattr(selected, "_execute", timeout)
    value = await selected.run_case(case(), "vector")
    assert value["status"] == "timed_out" and value["error_type"] == "case_timeout"
    assert value["errors"] == ["case_timeout"]
    assert value["recall_at_10"] == value["mrr"] == 0.0


@pytest.mark.asyncio
async def test_invalid_answer_state_becomes_a_failed_row_with_safe_error():
    selected = runner(RetrievalDouble([hit("chunk-1")]))

    class InvalidAnswer:
        async def answer_verified(self, *args, **kwargs):
            return {"status": "invented", "answer": "fixture draft"}

    selected.answer_service = InvalidAnswer()
    value = await selected.run_case(case(), "vector")
    assert value["status"] == "failed"
    assert value["errors"] == ["ValueError"]
    assert "answer" not in value
    assert value["recall_at_10"] == value["mrr"] == 1.0
