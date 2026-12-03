"""Original question premises require matching real temporal witnesses."""

import importlib
from copy import deepcopy
from pathlib import Path

import pytest


@pytest.fixture
def drivers(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "live"))
    return (importlib.import_module("supportlab_remaining_variant_check"),
            importlib.import_module("supportlab_deadline_variant_check"))


def growth():
    return [{"environment_id": "fixture-env", "observations": [{"tool_name": "get_queue_status",
        "captured_at": f"2026-12-01T00:00:0{n}Z", "result": {"status": "ok", "reachable": True,
        "queue": "fixture.queue", "depth": n}}, {"tool_name": "get_worker_status",
        "result": {"ping_responded": n == 0, "response_state": "responding" if n == 0 else "no_response"}}]}
        for n in range(3)]


@pytest.mark.parametrize("change", [None, "one_increase", "flat", "other_queue", "other_environment", "old_time", "failed_probe", "wrong_task"])
def test_queue_growth_needs_two_actual_increases_and_native_task_identity(drivers, change):
    packages = growth()
    envelopes = [{"headers": {"id": task}} for task in ("first", "second")]
    if change == "one_increase":
        packages.pop()
    elif change == "flat":
        packages[-1]["observations"][0]["result"]["depth"] = 1
    elif change == "other_queue":
        packages[-1]["observations"][0]["result"]["queue"] = "unrelated.queue"
    elif change == "other_environment":
        packages[-1]["environment_id"] = "unrelated-env"
    elif change == "old_time":
        packages[-1]["observations"][0]["captured_at"] = "2026-11-30T00:00:00Z"
    elif change == "failed_probe":
        packages[-1]["observations"][0]["result"]["reachable"] = False
    elif change == "wrong_task":
        envelopes[-1]["headers"]["id"] = "unrelated-task"
    if change:
        with pytest.raises(AssertionError):
            drivers[0].assert_queue_growth(packages, ["first", "second"], envelopes)
    else:
        drivers[0].assert_queue_growth(packages, ["first", "second"], envelopes)


def recovered():
    facts = {"original": {"id": "original", "status": "running", "result": None},
        "original_api_read": {"status": 200, "body": {"id": "original", "status": "running", "result": None}},
        "new_task": {"task_id": "new", "http_body": {"id": "new", "status": "completed"}},
        "original_celery_result": {"task_id": "original", "state": "FAILURE", "error_type": "TimeLimitExceeded"},
        "worker_computed_progress": [{"task_id": "original", "output": "prefix"}]}
    package = {"observations": [{"tool_name": "get_dependency_status", "result": {"status": "ok", "reachable": True}}]}
    return facts, package


@pytest.mark.parametrize("change", [None, "dependency_timeout", "other_result", "business_repaired", "no_progress", "same_new_task"])
def test_recovered_dependency_does_not_repair_old_business_terminal(drivers, change):
    facts, package = deepcopy(recovered())
    if change == "dependency_timeout":
        package["observations"][0]["result"] = {"status": "error", "error_code": "probe_timeout"}
    elif change == "other_result":
        facts["original_celery_result"]["task_id"] = "unrelated"
    elif change == "business_repaired":
        facts["original_api_read"]["body"]["status"] = "completed"
    elif change == "no_progress":
        facts["worker_computed_progress"] = []
    elif change == "same_new_task":
        facts["new_task"]["task_id"] = "original"
    if change:
        with pytest.raises(AssertionError):
            drivers[1].assert_deadline_recovery(facts, package)
    else:
        drivers[1].assert_deadline_recovery(facts, package)
