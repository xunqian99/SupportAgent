"""Reject invalid causal witnesses before accepting real variant receipts."""

import importlib
import json
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import pytest


@pytest.fixture
def variant(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "live"))
    return importlib.import_module("supportlab_variant_check")


def write_case():
    return {"task_id": "actual-task", "worker_address": "172.20.0.4",
            "blocked_backend": {"client_addr": "172.20.0.4"},
            "api_pg_probe": {"connected": True}, "worker_pg_probe": {"connected": False},
            "api_read": {"status": 200, "body": {"id": "actual-task", "status": "running", "result": None}},
            "logs": [{"service": "worker", "task_id": "actual-task", "event": event,
                      "observed_at": f"2026-11-30T00:00:0{n}Z"} for n, event in enumerate(
                          ("task.started", "downstream.request_completed", "result.write_started", "result.write_error"))]}


def test_actual_same_task_compute_then_write_gap_is_accepted(variant):
    variant.assert_write_failure(write_case())


@pytest.mark.parametrize("corruption", ["wrong_task", "committed", "wrong_process", "api_also_broken", "old_computation"])
def test_write_gap_cannot_use_another_task_or_healthy_commit(variant, corruption):
    value = deepcopy(write_case())
    if corruption == "wrong_task":
        value["logs"][1]["task_id"] = "another-task"
    elif corruption == "committed":
        value["logs"].append({**value["logs"][-1], "event": "result.write_committed"})
    elif corruption == "wrong_process":
        value["blocked_backend"]["client_addr"] = "172.20.0.2"
    elif corruption == "api_also_broken":
        value["api_pg_probe"]["connected"] = False
    else:
        value["logs"][1]["observed_at"] = "2026-12-01T00:00:00Z"
    with pytest.raises(AssertionError):
        variant.assert_write_failure(value)


def test_split_broker_requires_api_success_and_actual_worker_failure(variant):
    case = {"api_ping": True, "worker_probe": {"connected": False}, "admission": {"status": 202},
            "task_id": "actual-task", "task": {"id": "actual-task", "publication_state": "published", "status": "accepted"},
            "queue_depth": 1, "worker_network_detached": True}
    variant.assert_split_broker(case)
    case["worker_probe"]["connected"] = True
    with pytest.raises(AssertionError):
        variant.assert_split_broker(case)


def test_actual_sampling_plan_passes_the_six_official_parameter_contracts(variant):
    from techresearch.support.diagnostic_contracts import TOOL_ARGUMENTS

    plans = variant.sampling_plan("supportlab.actual", "2026-11-30T00:00:00Z", "2026-11-30T00:01:00Z")
    assert len(plans) == 7 and {name for name, _ in plans} == set(TOOL_ARGUMENTS)
    for name, arguments in plans:
        TOOL_ARGUMENTS[name].model_validate_json(json.dumps({"environment_id": "actual-env", **arguments}))


def active_recovery():
    return {"task_id": "fixture-task", "active_observation": {"sampled_at": "2026-12-01T00:00:05Z",
        "active": {"fixture-worker": [{"id": "fixture-task"}]}}, "completed_response": {"id": "fixture-task", "status": "completed",
        "started_at": "2026-12-01T00:00:02Z", "finished_at": "2026-12-01T00:00:10Z"}}


@pytest.mark.parametrize("change", [None, "another_task", "empty", "after_completed", "wrong_terminal"])
def test_recovery_active_witness_requires_the_same_actual_task_and_time_order(variant, change):
    remaining = importlib.import_module("supportlab_remaining_variant_check")
    value = active_recovery()
    if change == "another_task":
        value["active_observation"]["active"]["fixture-worker"][0]["id"] = "another-task"
    elif change == "empty":
        value["active_observation"]["active"] = {}
    elif change == "after_completed":
        value["active_observation"]["sampled_at"] = "2026-12-01T00:00:20Z"
    elif change == "wrong_terminal":
        value["completed_response"]["status"] = "running"
    if change:
        with pytest.raises(AssertionError):
            remaining.assert_recovery_active(value)
    else:
        remaining.assert_recovery_active(value)


def test_exited_service_is_unavailable_instead_of_a_fabricated_connection_failure(variant):
    remaining = importlib.import_module("supportlab_remaining_variant_check")
    earlier = {"connected": True, "registered_target": {"host": "fixture-broker", "port": 6379}, "target_kind": "broker",
               "sampled_at": "2026-12-01T00:00:00Z"}
    value = remaining.exited_service_probe(earlier, {"Status": "exited", "Running": False, "ExitCode": 1})
    assert value["connected"] is None and value["probe_available"] is False
    assert value["registered_target"] == earlier["registered_target"] and value["prior_sampled_at"] == earlier["sampled_at"]
    with pytest.raises(AssertionError):
        remaining.exited_service_probe(earlier, {"Status": "running", "Running": True})


def test_native_exec_failure_saves_redacted_diagnostic_and_never_returns_a_probe_sample(variant):
    saved, args = [], []
    scope = SimpleNamespace(resources={"worker": "fixture-worker"}, secret_values=["PRIVATE-FIXTURE-SECRET"], record={},
        inspect=lambda role: {"State": {"Running": False}},
        docker=lambda *values, **kwargs: args.append((values, kwargs)) or SimpleNamespace(returncode=1, stdout=b"", stderr=b"fixture failure PRIVATE-FIXTURE-SECRET"),
        save=lambda path, value: saved.append((path, value)))
    with pytest.raises(RuntimeError, match="actual_service_exec_failed"):
        variant.VariantCheck.exec_json(scope, "worker", "explicit fixed fixture program")
    assert args[0][1]["check"] is False and len(saved) == 1
    assert "PRIVATE-FIXTURE-SECRET" not in json.dumps(saved)
    assert saved[0][1]["service"] == "worker" and "connected" not in saved[0][1]
