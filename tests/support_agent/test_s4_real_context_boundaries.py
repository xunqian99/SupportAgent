"""TC-S4-09: retained real outputs must not leak labels or broken log facts."""
import importlib.util
import json
import re
from copy import deepcopy
from pathlib import Path

import pytest

from techresearch.support.context_budget import ContextBuilder, canonical_json
from techresearch.support.tokenization import DEFAULT_RESOURCE_DIR, QwenSizingCounter

from .test_s4_context_budget import CharacterCounter

S6 = Path(__file__).resolve().parents[2] / "artifacts/support-agent/S6"


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def build(counter, **overrides):
    args = dict(system="boundary test", question="当前worker怎样", messages=[], confirmed_context={},
                context_revision=1, observations=[], allowed_tools=[], step=1, limits={})
    args.update(overrides)
    built = ContextBuilder(counter).build_compose(**args)
    return built, json.loads(built.prompt)


@pytest.mark.parametrize("summarized", [False, True])
def test_actual_bare_local_labels_cannot_cross_into_next_turn(summarized):
    row = read(S6 / "B07-ai-diagnosis-first/dev-diag-01--fixed_workflow.json")
    text = row["answer"]
    # The summary test uses a real short line with bare labels, not a new answer.
    if summarized:
        text = next(line for line in text.splitlines() if "（O6）" in line)
    message = {"message_id": "saved-actual-answer", "role": "assistant", "content": text}
    messages = [message]
    if summarized:
        messages += [{"message_id": f"later-{i}", "role": "user", "content": "背景"} for i in range(11)]
    before = deepcopy(messages)
    _, data = build(CharacterCounter(), messages=messages)
    historical = data["history_summary"] if summarized else data["messages"]
    entry = next(e for e in historical if e["message_id"] == message["message_id"])
    encoded = entry["excerpt"] if summarized else entry["content"]
    assert not re.search(r"(?<![A-Za-z0-9_])[DO][0-9]+(?![A-Za-z0-9_])", encoded)
    assert messages == before
    if summarized:
        assert entry["excerpt_encoding"] == "historical-citations-v5"
        assert text[entry["start"]:entry["end"]]


def test_mask_only_changes_prompt_history_not_current_or_embedded_identifiers():
    text = "worker旧O6、(D4)和`O2`；代码worker_O6 D12config UUID 7035eaf1。"
    _, data = build(CharacterCounter(), question="当前O6如何", messages=[
        {"message_id": "old", "role": "assistant", "content": text}])
    assert data["question"] == "当前O6如何"
    encoded = data["messages"][0]["content"]
    assert "worker_O6 D12config UUID 7035eaf1" in encoded
    assert "旧O6" not in encoded and "(D4)" not in encoded and "`O2`" not in encoded


@pytest.mark.parametrize("actual_tokenizer", [False, True])
def test_actual_worker_observation_compacts_to_whole_original_json_rows(actual_tokenizer):
    proof = read(S6 / "B07-runtime-excerpt-boundary-discovery-first.json")
    book = read(S6 / "B07-60-review-evidence-fifth/review.json")
    case = next(c for c in book["cases"] if c["case"]["id"] == "holdout-diag-02")
    reference = next(p for p in case["actual_runtime_packages"] if p["phase"] == case["evaluation_package_phase"])
    package = read(S6 / "B07-60-review-evidence-fifth" / reference["path"] / "package.json")
    original = next(o for o in package["observations"] if o["observation_id"] == proof["original_observation_id"])
    before = deepcopy(original)
    counter = QwenSizingCounter.from_directory(DEFAULT_RESOURCE_DIR) if actual_tokenizer else CharacterCounter()
    built, data = build(counter, observations=[original], question="数据库连接检查失败，核对result.write_committed")
    compact = data["observations"][0]
    entries = compact.get("log_entries", [])
    assert entries, "runtime facts were replaced with a fragment of canonical JSON"
    for entry in entries:
        index = entry["index"]
        assert entry["path"] == f"/result/logs/{index}"
        value = {**compact.get("common_log_fields", {}), **entry["value"]}
        assert value == original["result"]["logs"][index]
        assert value["event"] and value["observed_at"]
    assert any({**compact.get("common_log_fields", {}), **e["value"]}["event"] == "result.write_committed" for e in entries)
    assert compact["omitted_log_count"] == len(original["result"]["logs"]) - len(entries)
    for key in ("truncated", "tail_capped", "invalid_lines", "status", "observed_at"):
        assert compact["result_metadata"][key] == original["result"][key]
    assert counter.count(canonical_json(compact)) <= 1000
    assert built.metadata["total_sizing_tokens"] <= 12000 and original == before


def test_oversized_single_log_row_is_omitted_without_a_misleading_fragment():
    observation = {"observation_id": "one-large-row", "kind": "tool", "tool_name": "get_recent_logs",
        "result": {"status": "ok", "truncated": False, "logs": [
            {"event": "result.write_error", "task_id": "task", "detail": "x" * 10000}]}}
    _, data = build(CharacterCounter(), observations=[observation])
    compact = data["observations"][0]
    assert compact.get("log_entries") == []
    assert compact["omitted_log_count"] == 1 and "excerpt" not in compact
    assert compact["truncated_for_context"] is True


@pytest.mark.parametrize("mutation", [None, "value", "index", "path", "omitted_count", "metadata"])
def test_whole_row_feedback_verifier_rejects_tampering(mutation):
    module_path = Path(__file__).resolve().parents[1] / "live/support_three_round_assertions.py"
    spec = importlib.util.spec_from_file_location("row_feedback_verifier", module_path)
    checker = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(checker)
    observation = {"observation_id": "saved", "kind": "tool", "tool_name": "get_recent_logs",
        "arguments": {"service_id": "worker"}, "result": {"status": "ok", "truncated": False,
        "logs": [{"event": "result.write_committed", "task_id": "task"},
                 {"event": "task.started", "task_id": "other", "detail": "x" * 10000}]}}
    _, data = build(CharacterCounter(), observations=[observation])
    compact = deepcopy(data["observations"][0])
    if mutation == "value":
        compact["log_entries"][0]["value"]["task_id"] = "forged"
    elif mutation == "index":
        compact["log_entries"][0]["index"] = 1
    elif mutation == "path":
        compact["log_entries"][0]["path"] = "/result/logs/1"
    elif mutation == "omitted_count":
        compact["omitted_log_count"] = 0
    elif mutation == "metadata":
        compact["result_metadata"]["truncated"] = True
    assert checker._observation_contains(compact, observation) is (mutation is None)


def test_v4_receipt_keeps_its_old_mask_instead_of_using_new_bare_label_rules():
    from techresearch.support.citation_format import (
        mask_historical_references,
        mask_historical_references_v4,
    )

    original = "worker O6和[O1]"
    assert mask_historical_references_v4(original) == "worker O6和〈历史采样引用〉"
    assert mask_historical_references(original) == "worker 〈历史采样引用〉和〈历史采样引用〉"
    module_path = Path(__file__).resolve().parents[1] / "live/support_three_round_assertions.py"
    spec = importlib.util.spec_from_file_location("old_history_verifier", module_path)
    checker = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(checker)
    message = {"id": "saved", "role": "assistant", "content": original}
    historical = {"history_summary": [{"message_id": "saved", "role": "assistant",
        "excerpt": mask_historical_references_v4(original), "start": 0, "end": len(original),
        "citation_scope": "historical", "excerpt_encoding": "historical-citations-v4"}]}
    assert checker._history_contains(historical, message)


@pytest.mark.parametrize("older_than_recent_window", [False, True])
def test_last_optional_history_summary_yields_to_a_current_tool_that_fits(older_than_recent_window):
    observation = {"observation_id": "latest-tool", "kind": "tool", "tool_name": "get_worker_status",
                   "result": {"status": "ok", "detail": "x" * 480}}
    messages = [{"message_id": "old", "role": "assistant", "content": "旧背景事实 " * 1000}]
    if older_than_recent_window:
        messages += [{"message_id": f"recent-{i}", "role": "user", "content": "背景"} for i in range(11)]
    inputs = dict(system="s", question="q" * 10900, observations=[observation])
    baseline, without_history = build(CharacterCounter(), **inputs)
    assert without_history["observations"] == [observation]
    assert baseline.metadata["total_sizing_tokens"] <= 12000
    before = deepcopy(messages)
    result, data = build(CharacterCounter(), **inputs, messages=messages)
    assert result.metadata["observation_ids"] == ["latest-tool"], "optional history evicted a current fact that fits"
    assert not result.metadata["omitted_observation_ids"]
    assert data["observations"] == [observation] and not data["context_gaps"]
    assert result.metadata["total_sizing_tokens"] <= 12000 and messages == before
