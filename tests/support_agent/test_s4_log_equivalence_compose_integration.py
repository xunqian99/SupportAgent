"""Real saved API samples under explicit synthetic pressure; no DB/provider."""

import hashlib
import json
from copy import deepcopy
from pathlib import Path

import pytest

from techresearch.support.context_budget import (
    MAX_INPUT_TOKENS,
    ContextBuilder,
    expand_compose_observations,
)

S6 = Path(__file__).resolve().parents[2] / "artifacts/support-agent/S6"

class FixedPairCharacterCounter:
    # Controlled component-test units, not a provider tokenizer.
    tokenizer_id = "test-only-fixed-pair-characters-v1"
    counting_method = "ceil-unicode-characters-divided-by-two"

    def count(self, text):
        return (len(text) + 1) // 2


def fixture_wire(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def fixture_identity(value):
    # Preserve JSON value types while ignoring object-key order.
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"))


@pytest.mark.parametrize("change_representative_event", [False, True])
def test_compose_omitted_real_log_sample_emits_equivalence_only_when_complete(
    change_representative_event,
):
    path = S6 / "B07-L6c-qwen4-live-fourth/F03-agent.json"
    saved_bytes = path.read_bytes()
    assert hashlib.sha256(saved_bytes).hexdigest() == (
        "d4411a17df3e238cceca73e38b2726be0effe37ca2f79cf3fbacd26dac527d06"
    )
    saved = json.loads(saved_bytes)
    api = [
        event["payload"] for event in saved["events"]
        if event["type"] == "observation.recorded"
        and event["payload"].get("tool_name") == "get_recent_logs"
        and event["payload"].get("arguments", {}).get("service_id") == "api"
    ]
    assert len(api) == 2
    assert [row["arguments"]["limit"] for row in api] == [100, 200]
    assert api[0]["result"]["logs"] == api[1]["result"]["logs"]
    assert [row["observation_id"] for row in api] == [
        "fbdf8768-4df2-4af2-b416-72bfb01f2871",
        "1241b4f6-cd4b-49c1-baf1-f86015d9504f",
    ]
    old, new = deepcopy(api)

    # All three are explicitly synthetic, complete, independent latest scopes.
    # The fixed padding induces observation-budget pressure without changing
    # any real log content, source identity or product budget constant.
    pressure = [
        {
            "kind": "tool",
            "observation_id": f"fixture-pressure-{index}",
            "tool_name": "get_worker_status",
            "environment_id": f"fixture-env-{index}",
            "observed_at": "2026-12-01T09:25:00Z",
            "arguments": {"environment_id": f"fixture-env-{index}"},
            "result": {"status": "ok", "detail": "x" * 1680},
        }
        for index in range(3)
    ]
    counter = FixedPairCharacterCounter()
    assert MAX_INPUT_TOKENS == 12000
    assert [counter.count(fixture_wire(row)) for row in api] == [626, 626]
    assert [counter.count(fixture_wire(row)) for row in pressure] == [960] * 3
    assert counter.count(fixture_wire([old, new, *pressure])) == 4134
    assert counter.count(fixture_wire([new, *pressure])) == 3507

    if change_representative_event:
        # An explicit negative fixture variant, never a historical observation.
        # Same scope means old is still superseded for budget priority, but
        # changed event content must prevent equivalent evidence coverage.
        new["result"]["logs"][0]["event"] = "fixture-different-event"

    observations = [old, new, *pressure]
    before = deepcopy(observations)
    expected_kept = [new, *pressure]
    assert all(counter.count(fixture_wire(row)) <= 1000 for row in observations)
    assert counter.count(fixture_wire(observations)) > 4000
    assert counter.count(fixture_wire(expected_kept)) <= 4000
    system = "Retain exact source observations; pressure fixtures are synthetic."
    built = ContextBuilder(counter).build_compose(
        system=system,
        question="Which API sample still carries all saved events?",
        messages=[], confirmed_context={}, context_revision=1,
        observations=observations, allowed_tools=["get_recent_logs", "get_worker_status"],
        step=2, limits={"max_steps": 12, "max_tool_calls": 20},
        evidence_catalog=[],
    )
    prompt = json.loads(built.prompt)
    kept = expand_compose_observations(prompt)

    # Assert actual selection and complete original rows, not helper outputs.
    assert built.metadata["omitted_observation_ids"] == [old["observation_id"]]
    assert built.metadata["observation_ids"] == [
        row["observation_id"] for row in expected_kept
    ]
    assert fixture_identity(kept) == fixture_identity(expected_kept)
    assert "observation_encoding" not in prompt
    assert all("truncated_for_context" not in row for row in kept)
    assert built.metadata["part_sizing_tokens"]["observations"] == (
        counter.count(fixture_wire(expected_kept))
    )
    assert built.metadata["part_sizing_tokens"]["observations"] <= 4000

    if change_representative_event:
        # A blanket removal of omission gaps must not pass the positive case.
        assert "equivalent_log_samples" not in prompt
        assert "equivalent_log_observation_ids" not in built.metadata
        assert built.gaps == prompt["context_gaps"]
        assert any("部分观察未送入模型" in gap for gap in built.gaps)
    else:
        expected_mapping = [{
            "observation_id": old["observation_id"],
            "observed_at": old["observed_at"],
            "captured_at": old["captured_at"],
            "arguments": deepcopy(old["arguments"]),
            "represented_by_observation_id": new["observation_id"],
        }]
        assert fixture_identity(prompt["equivalent_log_samples"]) == (
            fixture_identity(expected_mapping)
        )
        assert built.metadata["equivalent_log_observation_ids"] == [
            old["observation_id"]
        ]
        assert not built.gaps and prompt["context_gaps"] == []

    # Independently reconstruct the actual plain-text request from its public
    # output. No model call is made and no budget is widened for this test.
    request = fixture_wire([
        {"role": "system", "content": system},
        {"role": "user", "content": built.prompt},
    ])
    assert built.metadata["limit"] == 12000
    assert built.metadata["total_sizing_tokens"] == counter.count(request)
    assert counter.count(request) <= 12000
    assert built.metadata["request_sha256"] == hashlib.sha256(
        request.encode("utf-8")
    ).hexdigest()
    assert fixture_identity(observations) == fixture_identity(before)
    assert path.read_bytes() == saved_bytes
