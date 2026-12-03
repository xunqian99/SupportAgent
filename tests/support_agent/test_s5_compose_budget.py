"""B04-A1 / TC-S4-09: size the actual plain-text compose request."""

import hashlib
import json
from copy import deepcopy

import pytest

from techresearch.support.context_budget import ContextBudgetError, ContextBuilder


class CharacterCounter:
    tokenizer_id = "test-compose-characters"
    counting_method = "test-only-characters"

    def count(self, text):
        return len(text)


def actual_messages(system, prompt):
    # Independent reconstruction of the text content sent to the chat SDK.
    return json.dumps([
        {"role": "system", "content": system},
        {"role": "user", "content": prompt},
    ], ensure_ascii=False, separators=(",", ":"))


def build(**changes):
    inputs = {
        "system": "回答技术问题，引用保存的证据，不输出私密推理。",
        "question": "队列为什么积压🙂？", "messages": [],
        "confirmed_context": {"environment_id": "demo"}, "context_revision": 3,
        "observations": [], "allowed_tools": [], "step": 4,
        "limits": {"max_steps": 12, "max_tool_calls": 20},
        **changes,
    }
    return inputs, ContextBuilder(CharacterCounter()).build_compose(**inputs)


def test_b04_compose_sizes_actual_plain_messages_without_action_schema():
    inputs, built = build()
    actual = actual_messages(inputs["system"], built.prompt)
    assert built.metadata["total_sizing_tokens"] == len(actual)
    assert built.metadata["request_sha256"] == hashlib.sha256(actual.encode()).hexdigest()
    assert built.metadata["phase"] == "compose"
    assert "只返回JSON" not in actual and "fields_match_kind" not in actual
    data = json.loads(built.prompt)
    assert data["question"] == inputs["question"]
    assert data["confirmed_context"] == inputs["confirmed_context"]


def test_b04_compose_exact_budget_and_one_more_protected_character():
    inputs, base = build(question="q", confirmed_context={})
    padding = 12000 - len(actual_messages(inputs["system"], base.prompt))
    inputs, exact = build(question="q" + "x" * padding, confirmed_context={})
    assert exact.metadata["total_sizing_tokens"] == 12000
    assert len(actual_messages(inputs["system"], exact.prompt)) == 12000
    with pytest.raises(ContextBudgetError):
        build(question=inputs["question"] + "x", confirmed_context={})


@pytest.mark.parametrize("changes", [
    {"question": "不可截断问题🙂" * 3000},
    {"confirmed_context": {"environment_id": "demo", "component_version": "x" * 12000}},
    {"system": "不可丢弃系统约束" * 3000},
    {"tool_schemas": {"registered": {"description": "x" * 12000}}},
])
def test_b04_compose_rejects_oversize_protected_input(changes):
    with pytest.raises(ContextBudgetError):
        build(**changes)


def test_b04_compose_long_history_has_real_source_ranges_and_current_question_once():
    history = [
        {"message_id": f"m{i}", "role": "user" if i % 2 == 0 else "assistant",
         "content": "排查队列🙂\n" * 700, "environment_id": "older"}
        for i in range(15)
    ]
    history.append({"message_id": "current", "role": "user", "content": "队列为什么积压🙂？"})
    before = deepcopy(history)
    inputs, built = build(messages=history)
    data = json.loads(built.prompt)
    assert len(actual_messages(inputs["system"], built.prompt)) <= 12000
    assert all(item.get("message_id") != "current" for item in data["messages"])
    assert data["history_summary"]
    by_id = {item["message_id"]: item for item in history}
    for item in data["history_summary"]:
        assert by_id[item["message_id"]]["content"][item["start"]:item["end"]] == item["excerpt"]
    assert history == before


def test_b04_compose_compacts_observations_without_mutating_saved_evidence():
    observations = [{
        "observation_id": f"o{i}", "kind": "tool", "environment_id": "demo",
        "observed_at": "2026-11-22T00:00:00Z",
        "result": {"logs": "队列积压🙂\n" * 2000},
    } for i in range(8)]
    before = deepcopy(observations)
    inputs, built = build(observations=observations)
    data = json.loads(built.prompt)
    assert len(actual_messages(inputs["system"], built.prompt)) <= 12000
    for item in data["observations"]:
        source = item["source"]
        original = next(row for row in observations if row["observation_id"] == source["observation_id"])
        assert original["result"]["logs"][source["start"]:source["end"]] == item["excerpt"]
    assert observations == before
    assert built.metadata["omitted_observation_ids"] and built.gaps


def test_b04_compose_counter_failure_is_not_silently_replaced():
    class Broken(CharacterCounter):
        def count(self, text):
            raise ValueError("test counter damaged")

    inputs, _ = build()
    with pytest.raises(ValueError, match="counter damaged"):
        ContextBuilder(Broken()).build_compose(**inputs)
