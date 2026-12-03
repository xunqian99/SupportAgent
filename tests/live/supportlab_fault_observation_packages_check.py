"""Actual fault/recovery packages with frozen SDK, task and resource assertions.

Import and dry-run create no resources. Explicit execution creates one owned Lab
and keeps a single real MCP connection through four faults and their recoveries.
No model, Agent database, candidate binding or human signature is involved.
"""

from __future__ import annotations

import argparse
import ast
import asyncio
import json
import re
import time
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import supportlab_observation_package_check as healthy

PARENT_DRIVER_SHA256 = "c6ab460738a70e6ef501d565d5766cc9e50cc2070c5e1f1970e3b33d45390a65"
PROJECT_ROOT = Path(__file__).resolve().parents[2]
SCENARIOS = ("F01", "F02", "F03", "F04")
PHASES = ("fault", "recovery")
INDEX_SCHEMA = "support-fault-observation-index-v1"
CALL_ORDER = (
    "get_service_health", "get_queue_status", "get_worker_status", "check_database_connection",
    "get_recent_logs", "get_recent_logs", "get_dependency_status",
)
CONNECTION_ERRORS = frozenset({"probe_unavailable", "probe_timeout"})
SUCCESS_EVENTS = frozenset({
    "task.received", "task.started", "downstream.request_started", "downstream.request_completed",
    "result.write_started", "result.write_committed",
})
PURE_FUNCTIONS = (
    "_stamp", "_canonical", "_uuid", "_call", "_filtered_logs",
    "assert_package_matches_actual_ordered_calls", "assert_two_log_observations_match_direct_window",
    "assert_fault_tool_signature", "assert_f01_actual_queued_task", "assert_f02_actual_unknown_task",
    "assert_f03_actual_storage_unavailable", "assert_f04_actual_worker_and_probe_timeouts",
    "assert_recovery_tools_and_new_task", "assert_original_rows_after_recovery",
    "assert_control_pair_and_resource_identity", "assert_eight_public_packages_and_private_index",
    "assert_fault_observation_resources_cleaned",
)
ASSERTION_FILE = PROJECT_ROOT / "artifacts/support-agent/S6/B07-L4b-live-assertions.py"
ASSERTION_SHA256 = "ea0bcf6a702c7443997069760be4d21b0e4d5452a850a1c78b10f12e6908b248"
PACKAGE_MODULE_PATH = healthy.PACKAGE_MODULE_PATH


def _stamp(value: str) -> datetime:
    assert type(value) is str
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    assert parsed.tzinfo is not None and parsed.utcoffset() is not None
    return parsed


def _canonical(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False).encode("utf-8")


def _uuid(value: str) -> str:
    assert type(value) is str and str(UUID(value)) == value
    return value


def _call(calls: list[dict], tool: str, service: str | None = None) -> dict:
    selected = [call for call in calls if call["tool"] == tool
                and (service is None or call["arguments"].get("service_id") == service)]
    assert len(selected) == 1
    return selected[0]


def _filtered_logs(rows: list[dict], service: str, since: str, until: str) -> list[dict]:
    start, finish = _stamp(since), _stamp(until)
    return sorted((row for row in rows if row["service"] == service
                   and start <= _stamp(row["observed_at"]) <= finish),
                  key=lambda row: _stamp(row["observed_at"]), reverse=True)


def assert_package_matches_actual_ordered_calls(
    package: dict, calls: list[dict], catalog: list[dict], *, owner_id: str,
    environment_id: str, mcp_container_id: str, expected_task_ids: list[str],
    secrets: list[str] | tuple[str, ...],
) -> None:
    """Seven retained SDK receipts map one-to-one to seven public observations."""
    l2 = healthy.bound.faults.l3a.l2
    l2.assert_mcp_catalog(catalog)
    assert set(package) == healthy.PACKAGE_FIELDS and package["schema_version"] == healthy.PACKAGE_SCHEMA
    _uuid(package["package_id"])
    assert package["owner_id"] == owner_id and package["environment_id"] == environment_id
    assert type(calls) is list and len(calls) == len(package["observations"]) == 7
    assert tuple(call["tool"] for call in calls) == CALL_ORDER
    assert len(set(expected_task_ids)) == len(expected_task_ids) <= 32
    assert all(_uuid(identity) == identity for identity in expected_task_ids)
    assert package["task_ids"] == expected_task_ids
    start, finish = _stamp(package["started_at"]), _stamp(package["finished_at"])
    assert 0 <= (finish - start).total_seconds() <= 3600
    connections, observation_ids = set(), set()
    for observation, call in zip(package["observations"], calls, strict=True):
        l2.assert_observation_metadata(call, environment_id=environment_id, secrets=secrets)
        connections.add(l2._connection(call))
        assert call["mcp_container_id"] == mcp_container_id
        assert start <= _stamp(call["started_at"]) <= _stamp(call["finished_at"]) <= finish
        assert set(observation) == healthy.OBSERVATION_FIELDS and observation["kind"] == "tool"
        identity = _uuid(observation["observation_id"])
        assert identity not in observation_ids
        observation_ids.add(identity)
        assert observation["tool_name"] == call["tool"]
        assert observation["environment_id"] == environment_id
        assert observation["arguments"]["environment_id"] == environment_id
        assert _canonical(observation["arguments"]) == _canonical(call["arguments"])
        assert _canonical(observation["result"]) == _canonical(call["result"])
        assert observation["result_sha256"] == sha256(_canonical(call["result"])).hexdigest()
        assert _stamp(observation["observed_at"]) == _stamp(call["result"]["observed_at"])
        assert start <= _stamp(observation["observed_at"]) <= _stamp(observation["captured_at"]) <= finish
        assert _stamp(call["finished_at"]) <= _stamp(observation["captured_at"])
    assert len(connections) == 1
    assert package["fingerprint"] == sha256(_canonical({
        key: value for key, value in package.items() if key != "fingerprint"
    })).hexdigest()
    assert _call(calls, "get_recent_logs", "api") is not _call(calls, "get_recent_logs", "worker")


def assert_two_log_observations_match_direct_window(
    package: dict, calls: list[dict], direct_logs: list[dict],
) -> None:
    """Both actual log calls use one complete window; empty results are valid."""
    windows = set()
    allowed_tasks = set(package["task_ids"])
    for service in ("api", "worker"):
        call = _call(calls, "get_recent_logs", service)
        arguments, result = call["arguments"], call["result"]
        assert arguments["limit"] == 200
        since, until = arguments["since"], arguments["until"]
        assert _stamp(package["started_at"]) <= _stamp(since) <= _stamp(until) <= _stamp(package["finished_at"])
        windows.add((since, until))
        assert result["status"] == "ok" and result["invalid_lines"] == 0
        assert result["tail_capped"] is False and result["truncated"] is False
        expected = _filtered_logs(direct_logs, service, since, until)
        assert len(expected) <= 200 and result["logs"] == expected
        assert all(row.get("task_id") is None or row["task_id"] in allowed_tasks for row in expected)
    assert len(windows) == 1


def assert_fault_tool_signature(scenario: str, calls: list[dict], *, queue: str) -> None:
    """A live process is not dependency health; failed probes remain errors."""
    assert scenario in SCENARIOS
    service = _call(calls, "get_service_health")["result"]
    assert _call(calls, "get_service_health")["arguments"]["service_id"] == "api"
    assert service["status"] == "ok" and service["service"] == "api" and service["reachable"] is True
    queue_result = _call(calls, "get_queue_status")["result"]
    worker = _call(calls, "get_worker_status")["result"]
    database = _call(calls, "check_database_connection")["result"]
    dependency = _call(calls, "get_dependency_status")["result"]
    if scenario == "F02":
        for result in (queue_result, worker):
            assert result["status"] == "error" and result["error_code"] in CONNECTION_ERRORS
    else:
        assert queue_result["status"] == "ok" and queue_result["reachable"] is True
        assert queue_result["queue"] == queue and type(queue_result["depth"]) is int
        assert queue_result["depth"] == (1 if scenario == "F01" else 0)
        healthy.bound.faults.l3a.l2._worker_fact(worker, responding=scenario != "F01")
    if scenario == "F03":
        assert database["status"] == "error" and database["error_code"] in CONNECTION_ERRORS
    else:
        assert database["status"] == "ok" and database["reachable"] is True and database["read_only"] is True
    if scenario == "F04":
        assert dependency["status"] == "error" and dependency["error_code"] == "probe_timeout"
    else:
        assert dependency["status"] == "ok" and dependency["reachable"] is True


def assert_f01_actual_queued_task(
    case: dict, *, queue: str, worker_id: str, owner: str, project: str,
) -> None:
    l1 = healthy.bound.faults.l3a.l2.l1
    assert l1.assert_http_admission(case["http_status"], case["http_body"],
                                    request_id=case["request_id"], text=case["text"]) == case["task_id"]
    l1.assert_stopped_worker_retains_queued_task(
        case["samples"], worker_id=worker_id, owner=owner, project=project,
        task_id=case["task_id"], request_id=case["request_id"], text=case["text"], queue=queue,
    )
    rows = case["samples"][-1]["logs"]
    for event in ("task.accepted", "broker.publish_confirmed"):
        assert len(l1._events(rows, case["task_id"], "api", event)) == 1


def assert_f02_actual_unknown_task(
    case: dict, *, redis_id: str, owner: str, project: str,
) -> None:
    l1 = healthy.bound.faults.l3a.l2.l1
    assert case["http_body"]["detail"]["error_code"] == "broker_publish_unknown"
    l1.assert_broker_offline_is_real_unknown(
        status=case["http_status"], body_text=case["http_text"], pg_row=case["pg_row"],
        redis_inspection=case["redis_inspection"], redis_id=redis_id, owner=owner, project=project,
        request_id=case["request_id"], text=case["text"], logs=case["logs"],
    )
    assert json.loads(case["http_text"]) == case["http_body"]
    assert len(l1._events(case["logs"], case["pg_row"]["id"], "api", "task.accepted")) == 1


def assert_f03_actual_storage_unavailable(
    case: dict, *, postgres_id: str, owner: str, project: str, worker_name: str,
) -> None:
    l1 = healthy.bound.faults.l3a.l2.l1
    inspection = case["postgres_inspection"]
    l1.assert_owned_resource(inspection, resource_id=postgres_id, owner=owner, role="postgres", project=project)
    assert inspection["State"]["Running"] is False
    known = case["known_completed_task"]
    healthy.assert_actual_sample_task(known, worker_name=worker_name)
    assert case["queried_task_id"] == known["task_id"]
    _uuid(case["post_request_id"])
    assert type(case["post_text"]) is str and case["post_text"].strip()
    for name in ("post_response", "get_response"):
        response = case[name]
        assert response["status"] == 503 and response["body"]["detail"]["error_code"] == "storage_unavailable"
        assert json.loads(response["text"]) == response["body"]
        assert not any(marker in response["text"].casefold() for marker in ("postgresql", "redis://", "traceback"))
    assert case["post_request_id"] != known["request_id"]


def assert_f04_actual_worker_and_probe_timeouts(
    case: dict, calls: list[dict], *, worker_name: str, downstream_id: str,
) -> None:
    bound = healthy.bound
    bound.assert_actual_five_second_http(case["http_probe"], downstream_id=downstream_id)
    assert case["failed_task"]["actual_probe_elapsed_seconds"] == case["http_probe"]["elapsed_seconds"]
    bound.assert_actual_worker_timeout(case["failed_task"], worker_name=worker_name, downstream_id=downstream_id)
    dependency = _call(calls, "get_dependency_status")["result"]
    assert dependency["status"] == "error" and dependency["error_code"] == "probe_timeout"


def assert_recovery_tools_and_new_task(
    package: dict, calls: list[dict], catalog: list[dict], new_task: dict, *,
    reset_receipt: dict, environment_id: str, queue: str, worker_name: str,
    direct_queue_depth: int, readonly_catalog: dict, direct_logs: list[dict],
    dependency_http: dict, secrets: list[str] | tuple[str, ...],
) -> None:
    l2 = healthy.bound.faults.l3a.l2
    assert _stamp(package["started_at"]) <= _stamp(reset_receipt["started_at"]) <= _stamp(reset_receipt["finished_at"])
    assert _stamp(reset_receipt["finished_at"]) <= _stamp(new_task["pg_row"]["accepted_at"])
    assert _stamp(new_task["pg_row"]["finished_at"]) <= _stamp(package["finished_at"])
    healthy.assert_actual_sample_task(new_task, worker_name=worker_name)
    assert new_task["task_id"] in package["task_ids"]
    single = {tool: _call(calls, tool) for tool in healthy.TOOL_NAMES if tool != "get_recent_logs"}
    single["get_recent_logs"] = _call(calls, "get_recent_logs", "worker")
    l2.assert_actual_six_tools(
        single, catalog=catalog, environment_id=environment_id, queue=queue,
        direct_queue_depth=direct_queue_depth, readonly_catalog=readonly_catalog,
        direct_logs=direct_logs, dependency_http=dependency_http, secrets=secrets,
    )
    logs = single["get_recent_logs"]["result"]["logs"]
    same_task = [row for row in logs if row.get("task_id") == new_task["task_id"]]
    assert {row["event"] for row in same_task} == SUCCESS_EVENTS and len(same_task) == len(SUCCESS_EVENTS)
    assert all(row["worker_id"] == worker_name for row in same_task)


def assert_original_rows_after_recovery(
    scenario: str, fault_case: dict, recovery_case: dict, *, worker_name: str,
) -> None:
    l1 = healthy.bound.faults.l3a.l2.l1
    assert scenario in SCENARIOS
    new_task = recovery_case["new_task"]
    healthy.assert_actual_sample_task(new_task, worker_name=worker_name)
    assert new_task["task_id"] not in recovery_case["previous_task_ids"]
    if scenario in {"F01", "F02"}:
        before = fault_case["samples"][0]["pg_row"] if scenario == "F01" else fault_case["pg_row"]
        original = recovery_case["original_completed_task"]
        healthy.assert_actual_sample_task(original, worker_name=worker_name)
        after = original["pg_row"]
        assert before["status"] == "accepted" and after["status"] == "completed"
        for field in ("id", "request_id", "input_hash", "input_text", "accepted_at"):
            assert before[field] == after[field]
        assert after["id"] in recovery_case["previous_task_ids"] and after["id"] != new_task["task_id"]
        if scenario == "F02":
            assert l1._row(recovery_case["before_retry_row"]) == l1._row(before)
            assert recovery_case["before_retry_row"]["publication_state"] == "unknown"
            assert recovery_case["retry_request"] == {"request_id": before["request_id"], "text": before["input_text"]}
            assert _stamp(recovery_case["reset_receipt"]["finished_at"]) <= _stamp(recovery_case["retry_started_at"])
            assert l1.assert_http_admission(
                recovery_case["retry_status"], recovery_case["retry_body"],
                request_id=before["request_id"], text=before["input_text"],
            ) == before["id"]
    elif scenario == "F03":
        before = fault_case["known_completed_task"]["pg_row"]
        assert l1._row(recovery_case["known_completed_after"]) == l1._row(before)
        assert recovery_case["rejected_request_id"] == fault_case["post_request_id"]
        assert type(recovery_case["rejected_request_count"]) is int and recovery_case["rejected_request_count"] == 0
        assert before["id"] != new_task["task_id"]
    else:
        before = fault_case["failed_task"]["pg_row"]
        after = recovery_case["failed_after"]
        assert l1._row(before) == l1._row(after)
        assert after["status"] == "failed" and after["error_code"] == "downstream_timeout" and after["result"] is None
        assert after["id"] in recovery_case["previous_task_ids"] and after["id"] != new_task["task_id"]


def assert_control_pair_and_resource_identity(
    scenario: str, control: dict, manifest: dict, *, binding_sha256: str,
    secrets: list[str] | tuple[str, ...],
) -> None:
    bound = healthy.bound
    assert scenario in SCENARIOS
    for action, phase, milliseconds in (("setup", "faulted", 5000 if scenario == "F04" else 0), ("reset", "idle", 0)):
        bound.assert_bound_fault_result(
            control[action + "_receipt"], control[action + "_direct"], manifest,
            action=action, scenario=scenario, phase=phase, binding_sha256=binding_sha256,
            milliseconds=milliseconds, actual_delay_ms=control[action + "_delay_ms"],
            request_id=control[action + "_request_id"], secrets=secrets,
        )
    bound.faults.assert_same_resource_identities(control["before"], control["reset_direct"])
    before_mcp = control["before"]["resources"]["mcp"]
    after_mcp = control["reset_direct"]["resources"]["mcp"]
    assert before_mcp["running"] is True and after_mcp["running"] is True
    assert before_mcp["started_at"] == after_mcp["started_at"]
    assert control["manifest_before"] == control["manifest_after"]
    assert control["binding_before"] == control["binding_after"]


def assert_eight_public_packages_and_private_index(
    index: dict, exports: dict[str, dict], calls_by_package: dict[str, list[dict]], *,
    public_root_entries: list[str], secrets: list[str] | tuple[str, ...],
    private_markers: list[str] | tuple[str, ...],
) -> None:
    assert set(index) == {"schema_version", "packages", "human_review_signed", "candidate_binding_changed"}
    assert index["schema_version"] == INDEX_SCHEMA
    assert index["human_review_signed"] is False and index["candidate_binding_changed"] is False
    assert len(index["packages"]) == len(exports) == len(calls_by_package) == len(public_root_entries) == 8
    assert set(public_root_entries) == set(exports) == set(calls_by_package)
    assert {(_uuid(identity)) for identity in public_root_entries} == set(exports)
    assert {(row["scenario"], row["phase"]) for row in index["packages"]} == {
        (scenario, phase) for scenario in SCENARIOS for phase in PHASES
    }
    identities, connections = set(), set()
    for entry in index["packages"]:
        assert set(entry) == {"scenario", "phase", "package_id", "relative_directory", "package_sha256", "manifest_sha256"}
        identity = _uuid(entry["package_id"])
        assert identity not in identities
        identities.add(identity)
        assert entry["relative_directory"] == "public-packages/" + identity
        exported = exports[identity]
        package, loaded = exported["package"], exported["loaded"]
        assert package["package_id"] == loaded["package_id"] == identity
        assert exported["relative_directory"] == entry["relative_directory"]
        package_bytes, manifest_bytes = exported["package_bytes"], exported["manifest_bytes"]
        healthy.assert_export_and_load_match_actual_package(
            package, loaded, package_bytes, manifest_bytes, directory_entries=exported["directory_entries"],
        )
        healthy.assert_public_package_excludes_private_evidence(
            package, package_bytes, manifest_bytes, secrets=secrets,
            private_markers=[*private_markers, *SCENARIOS],
        )
        assert entry["package_sha256"] == sha256(package_bytes).hexdigest()
        assert entry["manifest_sha256"] == sha256(manifest_bytes).hexdigest()
        assert len(calls_by_package[identity]) == 7
        connections.update(healthy.bound.faults.l3a.l2._connection(call) for call in calls_by_package[identity])
    assert identities == set(exports) and len(connections) == 1


def assert_fault_observation_resources_cleaned(
    cleanup: dict, resources: dict, *, postgres_volume_id: str,
) -> None:
    healthy.assert_observation_resources_and_volume_cleaned(cleanup, resources, postgres_volume_id=postgres_volume_id)


def prepared_proof() -> dict:
    parent = Path(healthy.__file__).resolve()
    assert sha256(parent.read_bytes()).hexdigest() == PARENT_DRIVER_SHA256
    frozen = ASSERTION_FILE.read_bytes()
    assert sha256(frozen).hexdigest() == ASSERTION_SHA256
    original = ast.parse(frozen)
    current = ast.parse(Path(__file__).read_text(encoding="utf-8"))
    old_nodes = {node.name: node for node in original.body if isinstance(node, ast.FunctionDef)}
    new_nodes = {node.name: node for node in current.body if isinstance(node, ast.FunctionDef)}
    assert set(PURE_FUNCTIONS) <= old_nodes.keys() and set(PURE_FUNCTIONS) <= new_nodes.keys()
    hashes = {}
    for name in PURE_FUNCTIONS:
        previous = ast.dump(old_nodes[name], include_attributes=False)
        assert ast.dump(new_nodes[name], include_attributes=False) == previous
        hashes[name] = sha256(previous.encode()).hexdigest()
    old_constants = {ast.dump(node, include_attributes=False) for node in original.body if isinstance(node, ast.Assign)}
    new_constants = {ast.dump(node, include_attributes=False) for node in current.body if isinstance(node, ast.Assign)}
    assert old_constants <= new_constants
    return {
        "status": "frozen_asts_and_constants_unchanged", "snapshot_sha256": ASSERTION_SHA256,
        "parent_driver_sha256": PARENT_DRIVER_SHA256,
        "parent_assertions": healthy.prepared_proof(),
        "function_ast_sha256": hashes,
        "assertion_functions": 12, "helper_functions": 5,
        "fixture_implemented": True, "assertions_frozen": True,
    }


class FaultObservationPackagesCheck(healthy.ObservationPackageCheck):
    def __init__(self, output: Path, *, image_id: str):
        super().__init__(output, image_id=image_id)
        self.fault_package_driver_hash = sha256(Path(__file__).read_bytes()).hexdigest()
        self.public_root = output / "public-packages"
        self.exports, self.calls_by_package = {}, {}
        self.package_index = {
            "schema_version": INDEX_SCHEMA, "packages": [],
            "human_review_signed": False, "candidate_binding_changed": False,
        }
        self.record.update(
            stage_scope="B07-L4b_actual_four_fault_and_recovery_observation_packages",
            quality_scope="actual fault/recovery observations; no autonomous Agent diagnosis or model quality claim",
            driver_sha256=self.fault_package_driver_hash,
            actual_fault_packages_checked=False, actual_package_export_checked=False,
        )

    def progress(self, stage: str) -> None:
        self.stage = stage
        with (self.output / "progress.jsonl").open("a", encoding="utf-8") as stream:
            stream.write(json.dumps({"observed_at": datetime.now(UTC).isoformat(), "stage": stage}) + "\n")
        print("L4b stage: " + stage, flush=True)

    def snapshot_sources(self) -> None:
        super().snapshot_sources()
        self.save("l4b-assertion-proof.json", prepared_proof())
        self.save("l4b-source-hashes.json", {
            "host_package_module": self.package_module_hash, "driver": self.fault_package_driver_hash,
        })
        (self.output / "source/driver-l4b.py").write_bytes(Path(__file__).read_bytes())
        (self.output / "source/assertions-l4b-first.py").write_bytes(ASSERTION_FILE.read_bytes())

    def complete_logs(self) -> list[dict]:
        def sample():
            try:
                return self.logs()
            except RuntimeError as exc:
                if str(exc) != "incomplete_structured_log_line":
                    raise
                return None

        return self.wait("complete_actual_structured_log_snapshot", sample, seconds=10)

    @staticmethod
    def response_receipt(response) -> dict:
        return {"status": response.status_code, "body": response.json(), "text": response.text}

    def create_fault_case(self, scenario: str, known_completed_task: dict) -> dict:
        l1 = healthy.bound.faults.l3a.l2.l1
        self.progress(scenario + "_actual_fault_business_observation")
        request_id, text = str(uuid4()), "L4b actual fault sample " + scenario + " Straße 中文 😀"
        if scenario == "F01":
            response = self.client.post("/tasks", json={"request_id": request_id, "text": text})
            task_id = l1.assert_http_admission(response.status_code, response.json(), request_id=request_id, text=text)
            assert task_id not in self.task_ids
            self.task_ids.add(task_id)
            started, samples = time.monotonic(), []
            for offset in (0, 1.2):
                while time.monotonic() - started < offset:
                    time.sleep(min(0.1, max(0.0, offset - (time.monotonic() - started))))
                samples.append({
                    "elapsed_seconds": time.monotonic() - started,
                    "pg_row": self.pg_row(task_id=task_id), "queue_envelopes": self.queue_envelopes(),
                    "logs": self.complete_logs(), "worker_inspect": self.inspect("worker"),
                })
            case = {"task_id": task_id, "request_id": request_id, "text": text,
                    "http_status": response.status_code, "http_body": response.json(), "samples": samples}
            assert_f01_actual_queued_task(case, queue=self.queue, worker_id=self.resources["worker"],
                                          owner=self.owner, project=self.project)
        elif scenario == "F02":
            response = self.client.post("/tasks", json={"request_id": request_id, "text": text})
            row = self.pg_row(request_id=request_id)
            assert row["id"] not in self.task_ids
            self.task_ids.add(row["id"])
            case = {
                "task_id": row["id"], "request_id": request_id, "text": text,
                "http_status": response.status_code, "http_body": response.json(), "http_text": response.text,
                "pg_row": row, "redis_inspection": self.inspect("redis"), "logs": self.complete_logs(),
            }
            assert_f02_actual_unknown_task(case, redis_id=self.resources["redis"], owner=self.owner, project=self.project)
        elif scenario == "F03":
            post = self.client.post("/tasks", json={"request_id": request_id, "text": text})
            queried_id = known_completed_task["task_id"]
            get = self.client.get("/tasks/" + queried_id)
            case = {
                "known_completed_task": known_completed_task, "queried_task_id": queried_id,
                "post_request_id": request_id, "post_text": text,
                "post_response": self.response_receipt(post), "get_response": self.response_receipt(get),
                "postgres_inspection": self.inspect("postgres"),
            }
            assert_f03_actual_storage_unavailable(case, postgres_id=self.resources["postgres"], owner=self.owner,
                                                 project=self.project, worker_name=self.worker_name)
        else:
            assert scenario == "F04"
            probe = self.loopback_http("L4b-F04-five-second-probe")
            healthy.bound.assert_actual_five_second_http(probe, downstream_id=self.resources["downstream"])
            failed = self.failed_worker_task(probe["elapsed_seconds"])
            case = {"http_probe": probe, "failed_task": failed}
            self.save("private-facts/F04-failed-before.json", failed["pg_row"])
        self.save("private-facts/" + scenario + "-fault-business.json", case)
        return case

    def create_recovery_case(self, scenario: str, fault_case: dict, reset_receipt: dict) -> dict:
        self.progress(scenario + "_actual_original_and_new_tasks_after_reset")
        self.refresh_data_clients_and_wait()
        case = {"reset_receipt": reset_receipt, "previous_task_ids": sorted(self.task_ids)}
        if scenario in {"F01", "F02"}:
            task_id, request_id, text = fault_case["task_id"], fault_case["request_id"], fault_case["text"]
            if scenario == "F02":
                case["before_retry_row"] = self.pg_row(task_id=task_id)
                self.save("private-facts/F02-before-explicit-retry.json", case["before_retry_row"])
                case["retry_request"] = {"request_id": request_id, "text": text}
                case["retry_started_at"] = datetime.now(UTC).isoformat()
                response = self.client.post("/tasks", json=case["retry_request"])
                case.update(retry_status=response.status_code, retry_body=response.json())
                healthy.bound.faults.l3a.l2.l1.assert_http_admission(
                    response.status_code, response.json(), request_id=request_id, text=text,
                )
            completed = self.completed(task_id, request_id, text)
            case["original_completed_task"] = {"task_id": task_id, "request_id": request_id, "text": text, **completed}
        elif scenario == "F03":
            known_id = fault_case["known_completed_task"]["task_id"]
            case["known_completed_after"] = self.pg_row(task_id=known_id)
            case["rejected_request_id"] = fault_case["post_request_id"]
            count = self.pg_query("SELECT count(*) AS count FROM public.supportlab_tasks WHERE request_id = %s",
                                  (case["rejected_request_id"],))
            assert len(count) == 1
            case["rejected_request_count"] = count[0]["count"]
            self.save("private-facts/F03-known-completed-after.json", case["known_completed_after"])
            self.save("private-facts/F03-rejected-request-count.json", {
                "request_id": case["rejected_request_id"], "count": case["rejected_request_count"],
            })
        case["new_task"] = self.new_completed_task("L4b-" + scenario + "-after-reset")
        if scenario == "F04":
            case["failed_after"] = self.pg_row(task_id=fault_case["failed_task"]["task_id"])
            self.save("private-facts/F04-failed-after.json", case["failed_after"])
        assert_original_rows_after_recovery(scenario, fault_case, case, worker_name=self.worker_name)
        self.save("private-facts/" + scenario + "-recovery-business.json", case)
        return case

    async def collect_package(self, client, catalog, *, scenario, phase, started_at, task_ids):
        from techresearch.support import observation_packages

        self.progress(scenario + "_" + phase + "_same_connection_seven_actual_sdk_calls")
        until = datetime.now(UTC).isoformat()
        plans = [
            ("get_service_health", {"environment_id": self.environment_id, "service_id": "api"}),
            ("get_queue_status", {"environment_id": self.environment_id, "queue_name": self.queue}),
            ("get_worker_status", {"environment_id": self.environment_id}),
            ("check_database_connection", {"environment_id": self.environment_id}),
            ("get_recent_logs", {"environment_id": self.environment_id, "service_id": "api",
                                 "since": started_at, "until": until, "limit": 200}),
            ("get_recent_logs", {"environment_id": self.environment_id, "service_id": "worker",
                                 "since": started_at, "until": until, "limit": 200}),
            ("get_dependency_status", {"environment_id": self.environment_id, "dependency_id": "downstream"}),
        ]
        calls, observations = [], []
        for tool, arguments in plans:
            call = await self.observation(client, tool, arguments)
            calls.append(call)
            observations.append({
                "kind": "tool", "observation_id": str(uuid4()), "environment_id": self.environment_id,
                "tool_name": tool, "arguments": arguments, "result": call["result"],
                "observed_at": call["result"]["observed_at"], "captured_at": datetime.now(UTC).isoformat(),
            })
        direct_logs = await asyncio.to_thread(self.complete_logs)
        finished_at = datetime.now(UTC).isoformat()
        package = observation_packages.build_observation_package(
            owner_id=self.owner_id, environment_id=self.environment_id, started_at=started_at, finished_at=finished_at,
            observations=observations, task_ids=task_ids,
        )
        validated = observation_packages.validate_observation_package(
            package, owner_id=self.owner_id, environment_id=self.environment_id,
        )
        assert _canonical(validated) == _canonical(package)
        assert_package_matches_actual_ordered_calls(
            package, calls, catalog, owner_id=self.owner_id, environment_id=self.environment_id,
            mcp_container_id=self.resources["mcp"], expected_task_ids=task_ids, secrets=self.secret_values,
        )
        assert_two_log_observations_match_direct_window(package, calls, direct_logs)
        if phase == "fault":
            assert_fault_tool_signature(scenario, calls, queue=self.queue)
        identity = package["package_id"]
        relative = "public-packages/" + identity
        destination = self.output / relative
        actual_output = observation_packages.export_observation_package(
            package, destination, owner_id=self.owner_id, environment_id=self.environment_id,
        )
        assert Path(actual_output).resolve() == destination.resolve()
        loaded = observation_packages.load_observation_package(
            destination, owner_id=self.owner_id, environment_id=self.environment_id,
        )
        package_bytes, manifest_bytes = (destination / "package.json").read_bytes(), (destination / "manifest.json").read_bytes()
        exported = {
            "package": package, "loaded": loaded, "package_bytes": package_bytes, "manifest_bytes": manifest_bytes,
            "relative_directory": relative, "directory_entries": [path.name for path in destination.iterdir()],
        }
        healthy.assert_export_and_load_match_actual_package(
            package, loaded, package_bytes, manifest_bytes, directory_entries=exported["directory_entries"],
        )
        healthy.assert_public_package_excludes_private_evidence(
            package, package_bytes, manifest_bytes, secrets=self.secret_values,
            private_markers=[str(self.control_root), str(self.runtime_directory), self.binding_hash,
                             *self.resources.values(), *SCENARIOS],
        )
        self.exports[identity], self.calls_by_package[identity] = exported, calls
        self.package_index["packages"].append({
            "scenario": scenario, "phase": phase, "package_id": identity, "relative_directory": relative,
            "package_sha256": sha256(package_bytes).hexdigest(), "manifest_sha256": sha256(manifest_bytes).hexdigest(),
        })
        self.save("private-facts/package-index.json", self.package_index)
        self.save("private-facts/" + scenario + "-" + phase + "-sdk-and-logs.json", {
            "package_id": identity, "calls": calls, "direct_logs": direct_logs,
            "mcp_container_id": self.resources["mcp"], "started_at": started_at, "finished_at": finished_at,
        })
        self.record["cases"][scenario + "_" + phase + "_package"] = {
            "passed": True, "package_id": identity, "observation_count": 7, "task_ids": task_ids,
        }
        return {"package": package, "calls": calls, "direct_logs": direct_logs}

    async def collect_all_fault_and_recovery_packages(self):
        from techresearch.support import observation_packages

        assert Path(observation_packages.__file__).resolve() == (PROJECT_ROOT / PACKAGE_MODULE_PATH).resolve()
        assert sha256(Path(observation_packages.__file__).read_bytes()).hexdigest() == self.package_module_hash
        known_completed = await asyncio.to_thread(self.new_completed_task, "L4b-initial-known-completed")
        first_failure = None
        try:
            self.progress("single_actual_mcp_connection_for_all_eight_windows")
            client = await self.connect_mcp()
            assert client.session is not None
            listed = await client.session.list_tools()
            catalog = [{"name": tool.name, "inputSchema": tool.inputSchema} for tool in listed.tools]
            healthy.bound.faults.l3a.l2.assert_mcp_catalog(catalog)
            self.save("private-facts/actual-mcp-catalog.json", catalog)
            for scenario in SCENARIOS:
                self.progress(scenario + "_fixed_setup_and_private_control_facts")
                before = await asyncio.to_thread(self.direct_facts)
                _, previous_journal = await asyncio.to_thread(self.journal)
                manifest_before, binding_before = self.manifest_path.read_bytes(), self.binding_path.read_bytes()
                setup_id = str(uuid4())
                setup = await asyncio.to_thread(self.fault_cli, "setup", scenario=scenario, request_id=setup_id)
                setup_direct = await asyncio.to_thread(self.direct_facts)
                setup_delay = self.actual_delay_ms()
                healthy.bound.assert_bound_fault_result(
                    setup, setup_direct, self.manifest, action="setup", scenario=scenario, phase="faulted",
                    binding_sha256=self.binding_hash, milliseconds=5000 if scenario == "F04" else 0,
                    actual_delay_ms=setup_delay, request_id=setup_id, secrets=self.secret_values,
                )
                entries, setup_journal = await asyncio.to_thread(self.save_journal, scenario + "-fault-setup")
                healthy.bound.faults.assert_existing_journal_bytes_preserved(previous_journal, setup_journal)
                healthy.bound.assert_completed_bound_operation(
                    entries, action="setup", scenario=scenario, request_id=setup_id,
                    resources=self.resources, binding_sha256=self.binding_hash,
                )
                fault_start = datetime.now(UTC).isoformat()
                fault_case = await asyncio.to_thread(self.create_fault_case, scenario, known_completed)
                if scenario in {"F01", "F02"}:
                    fault_task_ids = [fault_case["task_id"]]
                elif scenario == "F04":
                    fault_task_ids = [fault_case["failed_task"]["task_id"]]
                else:
                    fault_task_ids = []
                fault_package = await self.collect_package(client, catalog, scenario=scenario, phase="fault",
                                                           started_at=fault_start, task_ids=fault_task_ids)
                if scenario == "F04":
                    assert_f04_actual_worker_and_probe_timeouts(
                        fault_case, fault_package["calls"], worker_name=self.worker_name,
                        downstream_id=self.resources["downstream"],
                    )
                recovery_start = datetime.now(UTC).isoformat()
                self.progress(scenario + "_reset_inside_the_recovery_sampling_window")
                reset_id = str(uuid4())
                reset = await asyncio.to_thread(self.fault_cli, "reset", request_id=reset_id)
                reset_direct = await asyncio.to_thread(self.direct_facts)
                reset_delay = self.actual_delay_ms()
                healthy.bound.assert_bound_fault_result(
                    reset, reset_direct, self.manifest, action="reset", scenario=scenario, phase="idle",
                    binding_sha256=self.binding_hash, milliseconds=0, actual_delay_ms=reset_delay,
                    request_id=reset_id, secrets=self.secret_values,
                )
                entries, reset_journal = await asyncio.to_thread(self.save_journal, scenario + "-recovery-reset")
                healthy.bound.faults.assert_existing_journal_bytes_preserved(setup_journal, reset_journal)
                healthy.bound.assert_completed_bound_operation(
                    entries, action="reset", scenario=scenario, request_id=reset_id,
                    resources=self.resources, binding_sha256=self.binding_hash,
                )
                recovery_case = await asyncio.to_thread(self.create_recovery_case, scenario, fault_case, reset)
                related = ([fault_case["task_id"]] if scenario in {"F01", "F02"} else
                           [fault_case["failed_task"]["task_id"]] if scenario == "F04" else [])
                related.append(recovery_case["new_task"]["task_id"])
                recovery_package = await self.collect_package(client, catalog, scenario=scenario, phase="recovery",
                                                              started_at=recovery_start, task_ids=related)
                direct = await asyncio.to_thread(self.direct_observation_facts)
                assert_recovery_tools_and_new_task(
                    recovery_package["package"], recovery_package["calls"], catalog, recovery_case["new_task"],
                    reset_receipt=reset, environment_id=self.environment_id, queue=self.queue,
                    worker_name=self.worker_name, secrets=self.secret_values, **direct,
                )
                control = {
                    "before": before, "setup_receipt": setup, "setup_direct": setup_direct,
                    "setup_delay_ms": setup_delay, "setup_request_id": setup_id,
                    "reset_receipt": reset, "reset_direct": reset_direct,
                    "reset_delay_ms": reset_delay, "reset_request_id": reset_id,
                    "manifest_before": manifest_before, "manifest_after": self.manifest_path.read_bytes(),
                    "binding_before": binding_before, "binding_after": self.binding_path.read_bytes(),
                }
                assert_control_pair_and_resource_identity(scenario, control, self.manifest,
                                                          binding_sha256=self.binding_hash, secrets=self.secret_values)
                self.save("private-facts/" + scenario + "-controls.json", control)
                self.save("private-facts/" + scenario + "-recovery-direct-facts.json", direct)
                self.record["cases"][scenario + "_fault_and_recovery"] = {
                    "passed": True, "fault_package_id": fault_package["package"]["package_id"],
                    "recovery_package_id": recovery_package["package"]["package_id"],
                    "new_task_id": recovery_case["new_task"]["task_id"],
                    "original_resource_ids_preserved": True,
                }
                known_completed = recovery_case["new_task"]
            assert_eight_public_packages_and_private_index(
                self.package_index, self.exports, self.calls_by_package,
                public_root_entries=[path.name for path in self.public_root.iterdir()], secrets=self.secret_values,
                private_markers=[str(self.control_root), str(self.runtime_directory), self.binding_hash, *self.resources.values()],
            )
            assert len({row["observation_id"] for export in self.exports.values()
                        for row in export["package"]["observations"]}) == 56
            self.record.update(actual_fault_packages_checked=True, actual_package_export_checked=True,
                               public_package_count=8, actual_sdk_call_count=56,
                               same_mcp_connection_all_windows=True, human_review_signed=False,
                               candidate_binding_changed=False)
        except BaseException as exc:
            first_failure = exc
            raise
        finally:
            closing_failure = None
            for client, http_client in reversed(self.retained_clients):
                try:
                    await client.aclose()
                except BaseException as exc:
                    closing_failure = exc
                    self.record.setdefault("mcp_close_errors", []).append({"error_type": type(exc).__name__})
                finally:
                    try:
                        await http_client.aclose()
                    except BaseException as exc:
                        closing_failure = exc
                        self.record.setdefault("mcp_close_errors", []).append({"error_type": type(exc).__name__})
            if closing_failure is not None and first_failure is None:
                raise closing_failure

    def run(self) -> int:
        try:
            self.snapshot_sources()
            self.source_proof("initial")
            self.progress("private_prepare_delay_before_any_lab_service")
            prepared = self.host_cli("prepare-delay", extra=("--delay-directory", str(self.runtime_directory)))
            assert prepared["stdout_json"] == {
                "schema_version": "supportlab-delay-preparation-v1", "instance_id": self.owner,
                "delay_ms": 0, "created": True,
            }
            assert self.actual_delay_ms() == 0 and not self.resources and not self.control_root.exists()
            self.image_lock_proof()
            self.prepare_services()
            self.register_and_bind()
            lock_identity = self.lock_identity()
            asyncio.run(self.collect_all_fault_and_recovery_packages())
            self.mcp_runtime_proof("final")
            self.source_proof("final")
            self.save_journal("all-fault-and-recovery-windows-final")
            assert self.lock_identity() == lock_identity
            assert self.manifest_path.read_bytes() == self.manifest_bytes
            assert self.binding_path.read_bytes() == self.binding_bytes and self.actual_delay_ms() == 0
            assert sha256((PROJECT_ROOT / PACKAGE_MODULE_PATH).read_bytes()).hexdigest() == self.package_module_hash
            assert sha256(Path(__file__).read_bytes()).hexdigest() == self.fault_package_driver_hash
            self.record["status"] = "passed_actual_four_fault_and_recovery_observation_packages"
        except BaseException as exc:
            blocked = isinstance(exc, healthy.bound.faults.l3a.l2.l1.LiveCheckBlocked)
            self.record["status"] = "blocked_precondition" if blocked else "failed"
            self.record["failure"] = {"stage": self.stage, "error_type": type(exc).__name__}
            if blocked:
                self.record["failure"]["code"] = str(exc)
            if hasattr(exc, "code") and re.fullmatch(r"[a-z][a-z0-9_]{0,99}", str(exc.code)):
                self.record["failure"]["code"] = exc.code
            trace, locations = exc.__traceback__, []
            while trace is not None:
                path = Path(trace.tb_frame.f_code.co_filename).resolve()
                if path in {Path(__file__).resolve(), (PROJECT_ROOT / PACKAGE_MODULE_PATH).resolve()}:
                    locations.append({"file": path.name, "function": trace.tb_frame.f_code.co_name, "line": trace.tb_lineno})
                trace = trace.tb_next
            self.record["failure"]["locations"] = locations
        finally:
            self.collect_diagnostics()
            self.cleanup()
            if self.record["status"] == "passed_actual_four_fault_and_recovery_observation_packages":
                try:
                    assert_fault_observation_resources_cleaned(
                        self.record["cleanup"], self.resources, postgres_volume_id=self.volumes["postgres"][0],
                    )
                except (AssertionError, KeyError, IndexError) as exc:
                    self.record["status"] = "failed_cleanup"
                    self.record["cleanup_assertion_error"] = type(exc).__name__
            self.record["finished_at"] = datetime.now(UTC).isoformat()
            self.save("acceptance.json", self.record)
            self.save("checksums.json", {
                path.relative_to(self.output).as_posix(): sha256(path.read_bytes()).hexdigest()
                for path in sorted(self.output.rglob("*")) if path.is_file() and path.name != "checksums.json"
            })
        print(json.dumps({"status": self.record["status"], "output": str(self.output),
                          "cleanup": self.record["cleanup"]["all_owned_resources_absent"]}), flush=True)
        return 0 if self.record["status"] == "passed_actual_four_fault_and_recovery_observation_packages" else 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--image", help="Explicit complete immutable Linux app image identity")
    arguments = parser.parse_args()
    if arguments.image is not None and re.fullmatch(r"sha256:[0-9a-f]{64}", arguments.image) is None:
        parser.error("--image must be a complete immutable sha256 identity")
    proof = prepared_proof()
    if not arguments.execute:
        print(json.dumps({
            "status": "dry_run_no_resources_created", "assertions": proof,
            "planned_scenarios": list(SCENARIOS), "planned_phases": list(PHASES),
            "planned_public_packages": 8, "planned_observations_per_package": 7,
            "planned_image": arguments.image, "actual_fault_packages_checked": False,
            "actual_model_calls": False, "candidate_binding_changed": False, "human_review_signed": False,
        }))
        return 0
    if arguments.image is None or arguments.output is None:
        parser.error("--execute requires explicit --image and fresh S6 --output")
    allowed = (PROJECT_ROOT / "artifacts/support-agent/S6").resolve()
    output = arguments.output.resolve()
    if output == allowed or not output.is_relative_to(allowed) or output.exists():
        parser.error("--output must be fresh and strictly inside S6")
    output.mkdir(parents=True, exist_ok=False)
    try:
        driver = FaultObservationPackagesCheck(output, image_id=arguments.image)
    except Exception as exc:
        (output / "acceptance.json").write_text(json.dumps({
            "status": "blocked_precondition", "stage": "initialization",
            "error_type": type(exc).__name__, "resources_created": False,
        }) + "\n", encoding="utf-8")
        return 1
    return driver.run()


if __name__ == "__main__":
    raise SystemExit(main())
