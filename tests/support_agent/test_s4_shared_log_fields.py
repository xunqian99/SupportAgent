"""TC-S4-09: fit complete task lifecycle rows without losing source fields."""

import importlib.util
import json
from copy import deepcopy
from pathlib import Path

import pytest

from techresearch.support.context_budget import ContextBuilder, canonical_json
from techresearch.support.tokenization import DEFAULT_RESOURCE_DIR, QwenSizingCounter

from .test_s4_context_budget import CharacterCounter

S6 = Path(__file__).resolve().parents[2] / "artifacts/support-agent/S6"


def decode(compact):
    common = compact.get("common_log_fields", {})
    return [(entry["index"], {**common, **entry["value"]} if common else entry["value"])
            for entry in compact["log_entries"]]


def build(observation, question, counter):
    before = deepcopy(observation)
    built = ContextBuilder(counter).build_compose(
        system="日志字段只能按保存记录解释", question=question, messages=[], confirmed_context={},
        context_revision=1, observations=[observation], allowed_tools=[], step=1, limits={},
    )
    data = json.loads(built.prompt)
    assert observation == before
    assert built.metadata["total_sizing_tokens"] <= 12000
    compact = data["observations"][0]
    assert counter.count(canonical_json(compact)) <= 1000
    return compact


@pytest.mark.parametrize("case", ["F00", "F03", "F04"])
def test_retained_real_task_lifecycle_contains_receive_and_start_within_original_budget(case):
    saved = json.loads((S6 / "B07-L6c-qwen4-live-third" / f"{case}-agent.json").read_text(encoding="utf-8"))
    original = next(event["payload"] for event in saved["events"]
                    if event["type"] == "observation.recorded" and event["payload"].get("tool_name") == "get_recent_logs"
                    and event["payload"]["arguments"].get("service_id") == "worker")
    compact = build(original, saved["accepted"]["message"]["content"], QwenSizingCounter.from_directory(DEFAULT_RESOURCE_DIR))
    rows = decode(compact)
    assert {"task.received", "task.started", "result.write_committed"} <= {row["event"] for _, row in rows}
    assert [index for index, _ in rows] == list(range(6))
    for index, row in rows:
        assert canonical_json(row, sort_keys=True) == canonical_json(original["result"]["logs"][index], sort_keys=True)
    assert compact["omitted_log_count"] == len(original["result"]["logs"]) - len(rows)
    assert compact["result_metadata"] == {key: value for key, value in original["result"].items() if key != "logs"}


def test_current_question_task_rows_precede_other_tasks_for_selection_but_keep_source_order():
    logs = [{"task_id": task, "worker_id": "worker-" + "w" * 100, "event": event, "time": str(index)}
            for task in ["newer-other-task", "explicit-task"]
            for index, event in enumerate(["result.write_committed", "result.write_started", "task.started", "task.received"])]
    original = {"observation_id": "saved", "kind": "tool", "tool_name": "get_recent_logs", "result": {"status": "ok", "logs": logs}}
    compact = build(original, "核对 explicit-task 的领取和提交", CharacterCounter())
    rows = decode(compact)
    assert {4, 5, 6, 7} <= {index for index, _ in rows}
    assert [index for index, _ in rows] == sorted(index for index, _ in rows)
    assert all(row == logs[index] for index, row in rows)


def test_same_numeric_value_with_distinct_json_types_is_not_factored_together():
    logs = [{"task_id": "explicit-task", "worker_id": "w" * 300, "event": str(index), "typed": value}
            for index, value in enumerate([True, 1, 1.0])]
    original = {"observation_id": "saved", "kind": "tool", "tool_name": "get_recent_logs", "result": {"logs": logs}}
    compact = build(original, "explicit-task", CharacterCounter())
    assert len(compact["log_entries"]) == 3
    assert "typed" not in compact.get("common_log_fields", {})
    assert [type(row["typed"]) for _, row in decode(compact)] == [bool, int, float]


@pytest.mark.parametrize("logs", [[{"event": "one"}], ["line", 1, True, None]])
def test_small_or_mixed_json_logs_keep_original_representation(logs):
    original = {"observation_id": "saved", "kind": "tool", "tool_name": "get_recent_logs", "result": {"logs": logs}}
    assert build(original, "当前状态", CharacterCounter()) == original


@pytest.mark.parametrize("mutation", [None, "common_value", "common_type", "missing_common", "overlap", "encoding", "index", "value"])
def test_feedback_verifier_checks_reconstruction_and_rejects_encoding_tampering(mutation):
    original = {"observation_id": "saved", "kind": "tool", "tool_name": "get_recent_logs", "arguments": {},
                "result": {"status": "ok", "logs": [{"task_id": "task", "flag": True, "event": "start"},
                                                       {"task_id": "task", "flag": True, "event": "commit"}]}}
    compact = {key: value for key, value in original.items() if key != "result"}
    compact.update(result_metadata={"status": "ok"}, log_encoding="shared-fields-v1",
                   common_log_fields={"task_id": "task", "flag": True}, truncated_for_context=True, omitted_log_count=0,
                   log_entries=[{"index": 0, "path": "/result/logs/0", "value": {"event": "start"}},
                                {"index": 1, "path": "/result/logs/1", "value": {"event": "commit"}}])
    if mutation == "common_value":
        compact["common_log_fields"]["task_id"] = "other"
    elif mutation == "common_type":
        compact["common_log_fields"]["flag"] = 1
    elif mutation == "missing_common":
        compact.pop("common_log_fields")
    elif mutation == "overlap":
        compact["log_entries"][0]["value"]["task_id"] = "task"
    elif mutation == "encoding":
        compact["log_encoding"] = "unknown"
    elif mutation == "index":
        compact["log_entries"][0]["index"] = 1
    elif mutation == "value":
        compact["log_entries"][0]["value"]["event"] = "forged"
    path = Path(__file__).resolve().parents[1] / "live/support_three_round_assertions.py"
    spec = importlib.util.spec_from_file_location("shared_field_feedback_verifier", path)
    checker = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(checker)
    assert checker._observation_contains(compact, original) is (mutation is None)
