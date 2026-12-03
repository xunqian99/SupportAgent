"""Business boundaries for reversible current-observation environment encoding.

Pure scripted contexts only. No database, model, transport or Lab operations.
"""

import hashlib
import json
from copy import deepcopy

import pytest

from techresearch.support.context_budget import (
    ContextBudgetError,
    ContextBuilder,
    expand_compose_observations,
)


class CharacterCounter:
    tokenizer_id = "compose-encoding-boundary-characters"
    counting_method = "test-only-characters"

    def count(self, text):
        return len(text)


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def actual_messages(system, prompt):
    return json.dumps([
        {"role": "system", "content": system},
        {"role": "user", "content": prompt},
    ], ensure_ascii=False, separators=(",", ":"))


def tool(identity, *, environment="registered-" + "environment-" * 12, detail="", at="2026-12-01T00:01:00Z"):
    return {
        "kind": "tool", "observation_id": identity, "tool_name": "get_worker_status",
        "environment_id": environment, "observed_at": at,
        "arguments": {"environment_id": environment},
        "result": {"status": "ok", "detail": detail},
    }


def build(observations, **changes):
    inputs = dict(
        system="Preserve source identity, original times and bounded evidence.",
        question="Which observations support the current report?", messages=[],
        confirmed_context={}, context_revision=1, observations=observations,
        allowed_tools=[], step=2, limits={"max_steps": 12, "max_tool_calls": 20},
        evidence_catalog=[],
    )
    inputs.update(changes)
    result = ContextBuilder(CharacterCounter()).build_compose(**inputs)
    return inputs, result, json.loads(result.prompt)


@pytest.mark.parametrize("mutation", [
    "unknown_version", "missing_common", "extra_common", "bool_environment",
    "integer_environment", "float_environment", "empty_environment", "conflicting_row",
    "non_list_rows", "one_row",
])
def test_encoded_header_cannot_create_a_false_environment_or_overwrite_a_row(mutation):
    encoded = {
        "observation_encoding": "shared-environment-v1",
        "observation_common_fields": {"environment_id": "registered-env"},
        "observations": [{"observation_id": "first"}, {"observation_id": "second"}],
    }
    if mutation == "unknown_version":
        encoded["observation_encoding"] = "unrecognized-codec"
    elif mutation == "missing_common":
        del encoded["observation_common_fields"]
    elif mutation == "extra_common":
        encoded["observation_common_fields"]["observed_at"] = "forged-time"
    elif mutation == "bool_environment":
        encoded["observation_common_fields"]["environment_id"] = True
    elif mutation == "integer_environment":
        encoded["observation_common_fields"]["environment_id"] = 1
    elif mutation == "float_environment":
        encoded["observation_common_fields"]["environment_id"] = 1.0
    elif mutation == "empty_environment":
        encoded["observation_common_fields"]["environment_id"] = ""
    elif mutation == "conflicting_row":
        encoded["observations"][0]["environment_id"] = "another-env"
    elif mutation == "non_list_rows":
        encoded["observations"] = {"observation_id": "first"}
    elif mutation == "one_row":
        encoded["observations"].pop()
    before = deepcopy(encoded)
    with pytest.raises(ValueError, match="invalid_observation_encoding"):
        expand_compose_observations(encoded)
    assert encoded == before


@pytest.mark.parametrize("mutation", ["missing", "null", "different", "bool", "int", "float"])
def test_environment_encoding_never_fills_missing_or_coerces_different_identity(mutation):
    rows = [tool("first"), tool("second"), tool("third")]
    if mutation == "missing":
        del rows[1]["environment_id"]
    else:
        rows[1]["environment_id"] = {
            "null": None, "different": "different-environment", "bool": True, "int": 1, "float": 1.0,
        }[mutation]
    before = deepcopy(rows)
    _, built, prompt = build(rows)
    assert "observation_encoding" not in prompt
    assert canonical(expand_compose_observations(prompt)) == canonical(rows)
    assert canonical(rows) == canonical(before)
    assert built.metadata["omitted_observation_ids"] == []


def test_encoding_preserves_original_order_json_types_arguments_and_sample_times():
    rows = [tool("first"), tool("second"), tool("third")]
    for index, row in enumerate(rows):
        row["observed_at"] = f"2026-12-01T00:01:0{index}Z"
        row["arguments"].update(flag=[True, 1, 1.0], marker="🙂 原参数", missing_value=None)
        row["result"].update(values=[True, 1, 1.0, None, "1"], nested={"same": "same", "unicode": "🙂原值"})
    before = deepcopy(rows)
    inputs, built, prompt = build(rows)
    assert prompt["observation_encoding"] == "shared-environment-v2"
    restored = expand_compose_observations(prompt)
    assert canonical(restored) == canonical(rows)
    assert [row["observation_id"] for row in restored] == ["first", "second", "third"]
    assert [type(value) for value in restored[0]["result"]["values"]] == [bool, int, float, type(None), str]
    assert canonical(rows) == canonical(before)
    # Independently bind the actual provider request, including the shared header.
    actual = actual_messages(inputs["system"], built.prompt)
    assert built.metadata["request_sha256"] == hashlib.sha256(actual.encode("utf-8")).hexdigest()
    assert built.metadata["total_sizing_tokens"] == len(actual)
    wire_observations = {key: prompt[key] for key in (
        "observations", "observation_encoding", "observation_common_fields", "observation_common_paths", "observation_aliases",
    ) if key in prompt}
    # The production canonical serializer preserves insertion order for sizing.
    wire_size = len(json.dumps(wire_observations, ensure_ascii=False, separators=(",", ":")))
    assert built.metadata["part_sizing_tokens"]["observations"] == wire_size
    assert wire_size <= 4000


def test_user_provided_history_keeps_its_original_environment_and_cannot_gain_current_header():
    current = [tool("now-first"), tool("now-second"), tool("now-third")]
    old = tool("historical-worker", environment="different-old-environment", at="2026-11-30T01:00:00Z")
    supplied = {
        "recorded_http_response": {"http_status": 202, "body": {"status": "running", "typed": [True, 1, 1.0]}},
        "historical_mcp_packages": [{
            "package_id": "old-package", "environment_id": old["environment_id"],
            "started_at": "2026-11-30T00:59:00Z", "finished_at": "2026-11-30T01:01:00Z",
            "origin": "explicit-user-history", "observations": [old],
        }],
    }
    before = deepcopy(supplied)
    _, _, prompt = build(current, provided_evidence=supplied)
    assert prompt["observation_encoding"] == "shared-environment-v2"
    historical = prompt["provided_history"][0]["observations"]
    assert canonical(historical) == canonical([old])
    assert historical[0]["environment_id"] != prompt["observation_common_fields"]["environment_id"]
    assert "observation_encoding" not in prompt["provided_history"][0]
    assert prompt["provided_evidence"] == {"recorded_http_response": supplied["recorded_http_response"]}
    assert canonical(supplied) == canonical(before)
    assert all(row["observation_id"] != old["observation_id"] for row in expand_compose_observations(prompt))


def test_real_observation_overflow_retains_gaps_and_never_uses_the_header_to_hide_cost():
    rows = [tool(f"large-{index}", detail="data-" * 140) for index in range(12)]
    before = deepcopy(rows)
    inputs, built, prompt = build(rows)
    assert built.metadata["omitted_observation_ids"]
    assert built.gaps and prompt["context_gaps"]
    assert built.metadata["part_sizing_tokens"]["observations"] <= 4000
    assert len(actual_messages(inputs["system"], built.prompt)) <= 12000
    kept = set(built.metadata["observation_ids"])
    assert kept.isdisjoint(built.metadata["omitted_observation_ids"])
    restored = expand_compose_observations(prompt)
    assert {row["observation_id"] for row in restored} == kept
    assert all(len(json.dumps(row, ensure_ascii=False, separators=(",", ":"))) <= 1000 for row in restored)
    assert canonical(rows) == canonical(before)


def test_full_request_pressure_still_omits_evidence_and_rejects_oversize_protected_question():
    rows = [tool(f"pressure-{index}", detail="x" * 500) for index in range(5)]
    inputs, built, prompt = build(rows, question="q" * 11000)
    assert built.metadata["omitted_observation_ids"] and built.gaps
    assert prompt["question"] == "q" * 11000
    assert len(actual_messages(inputs["system"], built.prompt)) <= 12000
    with pytest.raises(ContextBudgetError):
        build(rows, question="q" * 12001)


def test_exact_full_request_boundary_uses_actual_prompt_and_one_more_protected_character_fails():
    inputs, baseline, _ = build([], question="q")
    padding = 12000 - len(actual_messages(inputs["system"], baseline.prompt))
    exact_inputs, exact, _ = build([], question="q" + "x" * padding)
    assert len(actual_messages(exact_inputs["system"], exact.prompt)) == 12000
    assert exact.metadata["total_sizing_tokens"] == 12000
    with pytest.raises(ContextBudgetError):
        build([], question=exact_inputs["question"] + "x")


def log_observation(identity, timestamp):
    row = tool(identity, at=timestamp)
    row["tool_name"] = "get_recent_logs"
    row["arguments"].update(service_id="worker", since="2026-12-01T00:00:00Z", until="2026-12-01T00:01:00Z", limit=100)
    row["result"] = {
        "status": "ok", "observed_at": timestamp, "truncated": False,
        "logs": [{"task_id": "task", "worker_id": "worker", "event": "started", "typed": True},
                 {"task_id": "task", "worker_id": "worker", "event": "committed", "typed": 1}],
    }
    return row


def test_equivalent_log_after_header_roundtrip_still_identifies_the_exact_original_sample():
    old = log_observation("old-log", "2026-12-01T00:01:01Z")
    new = log_observation("new-log", "2026-12-01T00:01:02Z")
    _, _, prompt = build([new, tool("side-first"), tool("side-second")])
    assert prompt["observation_encoding"] == "shared-environment-v2"
    restored = expand_compose_observations(prompt)
    candidate = next(row for row in restored if row["observation_id"] == "new-log")
    before = deepcopy([old, new])
    covered = ContextBuilder(CharacterCounter())._equivalent_logs([old, new], [candidate])
    assert covered == [{
        "observation_id": old["observation_id"], "observed_at": old["observed_at"],
        "captured_at": None, "arguments": old["arguments"],
        "represented_by_observation_id": new["observation_id"],
    }]
    assert canonical([old, new]) == canonical(before)
    for mutation in ("environment", "window", "result_type", "partial_rows", "earlier"):
        changed, visible = deepcopy(new), deepcopy(candidate)
        if mutation == "environment":
            changed["environment_id"] = visible["environment_id"] = "another-environment"
        elif mutation == "window":
            changed["arguments"]["until"] = visible["arguments"]["until"] = "2026-12-01T00:02:00Z"
        elif mutation == "result_type":
            if "result" in visible:
                visible["result"]["logs"][0]["typed"] = 1
            else:
                visible["log_entries"][0]["value"]["typed"] = 1
        elif mutation == "partial_rows":
            visible.pop("result", None)
            visible.update(result_metadata={"status": "ok"}, log_entries=[], omitted_log_count=2)
        elif mutation == "earlier":
            changed["observed_at"] = visible["observed_at"] = "2026-12-01T00:00:59Z"
        assert ContextBuilder(CharacterCounter())._equivalent_logs([old, changed], [visible]) == [], mutation
