"""Pure assertions for actual bound F04 acceptance, before its fixture.

The future fixture owns six lab containers, their network and an anonymous PG
volume. It must use a caller-supplied immutable app image; parent drivers and
their fixed image constants stay unchanged. No fixture is implemented yet.
"""

from __future__ import annotations

import argparse
import ast
import json
import math
import re
from hashlib import sha256
from pathlib import Path

import supportlab_fault_check as faults

PARENT_SHA256 = "0dda811b91fc9abf95a106b76170737b01b0e127222cc8721445c552584bb469"
ROLES = ("api", "mcp", "worker", "redis", "postgres", "downstream")
SCENARIOS = ("F00", "F01", "F02", "F03", "F04")
DELAY_DESTINATION = "/app/supportlab-delay"
MODULE_PATHS = {
    **faults.MODULE_PATHS,
    "techresearch.supportlab_delay": "src/techresearch/supportlab_delay.py",
    "techresearch.supportlab_delay_binding": "src/techresearch/supportlab_delay_binding.py",
    "techresearch.supportlab_delay_host": "src/techresearch/supportlab_delay_host.py",
    "techresearch.supportlab_fault_bound": "src/techresearch/supportlab_fault_bound.py",
}


def _plan(action, scenario, resources, binding_sha256):
    assert action in {"setup", "reset"} and scenario in SCENARIOS
    faults.l3a._id(binding_sha256)
    if action == "setup":
        if scenario != "F04":
            return faults._plan(action, scenario, resources)
        milliseconds = 5000
        containers = []
    else:
        milliseconds = 0
        containers = [] if scenario == "F04" else faults._plan(action, scenario, resources)
    return [{"role": "downstream", "verb": "set_delay", "delay_ms": milliseconds,
             "binding_sha256": binding_sha256}, *containers]


def _target(scenario, observation):
    assert scenario in SCENARIOS
    milliseconds = observation["delay"]["delay_ms"]
    assert type(milliseconds) is int and milliseconds in {0, 5000}
    base = "F00" if scenario == "F04" else scenario
    return faults._target(base, observation) and milliseconds == (5000 if scenario == "F04" else 0)


def _delay_observation(observation, manifest, binding_sha256):
    assert observation["schema_version"] == "supportlab-fault-inspection-v2"
    assert observation["instance_id"] == manifest["instance_id"]
    assert observation["daemon_id"] == manifest["daemon_id"]
    assert observation["network"]["network_id"] == manifest["network_id"]
    assert set(observation["resources"]) == set(ROLES)
    delay = observation["delay"]
    assert set(delay) == {"binding_sha256", "downstream_id", "delay_ms", "mount_verified"}
    assert delay["binding_sha256"] == binding_sha256
    assert delay["downstream_id"] == manifest["resources"]["downstream"]["container_id"]
    assert delay["mount_verified"] is True
    assert type(delay["delay_ms"]) is int and delay["delay_ms"] in {0, 5000}
    for role, expected in manifest["resources"].items():
        actual = observation["resources"][role]
        assert actual["container_id"] == expected["container_id"] and actual["image_id"] == expected["image_id"]
        assert type(actual["running"]) is bool
        assert actual["status"] == ("running" if actual["running"] else "exited")
    return delay


def assert_actual_bound_registration(
    receipt, binding_raw, manifest, mounts_by_role, directory_facts, *, action, control_root, secrets,
):
    """directory_facts has independent runtime/source path,device,inode stats."""
    faults.l3a.assert_independent_cli_receipt(
        receipt, action=action, exit_code=0, driver_pid=receipt["driver_pid"], secrets=secrets,
    )
    assert action in {"bind-delay", "check-delay"} and type(binding_raw) is bytes and 0 < len(binding_raw) <= 16384
    binding = json.loads(binding_raw)
    canonical = json.dumps(binding, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8") + b"\n"
    assert canonical == binding_raw and binding["schema_version"] == "supportlab-delay-binding-v1"
    binding_hash = sha256(binding_raw).hexdigest()
    assert binding["instance_id"] == manifest["instance_id"] and binding["daemon_id"] == manifest["daemon_id"]
    assert binding["manifest_sha256"] == faults._fingerprint(manifest)
    assert binding["downstream_id"] == manifest["resources"]["downstream"]["container_id"]
    assert binding["mount_destination"] == DELAY_DESTINATION and binding["mount_type"] == "bind"
    assert binding["read_only"] is True
    faults.l3a._stamp(binding["created_at"])
    runtime, source = directory_facts["runtime"], directory_facts["source"]
    for facts in (runtime, source):
        path = Path(facts["path"])
        assert path.is_absolute() and path.parent != path and ".." not in path.parts
        assert type(facts["device"]) is int and facts["device"] >= 0
        assert type(facts["inode"]) is int and facts["inode"] > 0
    assert Path(runtime["path"]) == Path(source["path"])
    assert (runtime["device"], runtime["inode"]) == (source["device"], source["inode"])
    assert binding["runtime_directory"] == runtime["path"]
    assert (binding["directory_device"], binding["directory_inode"]) == (runtime["device"], runtime["inode"])
    assert set(mounts_by_role) == set(ROLES)
    selected = [item for item in mounts_by_role["downstream"] if item["Destination"] == DELAY_DESTINATION]
    assert len(selected) == 1
    target = selected[0]
    assert target == {"Type": "bind", "Source": source["path"], "Destination": DELAY_DESTINATION, "RW": False}
    assert binding["mount_source"] == target["Source"]
    runtime_path, private_path = Path(runtime["path"]), Path(control_root)
    assert not runtime_path.is_relative_to(private_path) and not private_path.is_relative_to(runtime_path)
    for role, mounts in mounts_by_role.items():
        for item in mounts:
            if role == "downstream" and item is target:
                continue
            if item["Type"] == "bind":
                path = Path(item["Source"])
                assert path.is_absolute()
                assert not path.is_relative_to(runtime_path) and not runtime_path.is_relative_to(path)
                assert not path.is_relative_to(private_path) and not private_path.is_relative_to(path)
    value = receipt["stdout_json"]
    assert value == {
        "schema_version": "supportlab-delay-binding-result-v1", "action": "bind" if action == "bind-delay" else "check",
        "instance_id": manifest["instance_id"], "binding_sha256": binding_hash,
        "downstream_id": binding["downstream_id"], "delay_ms": 0, "mount_verified": True,
    }
    faults.l3a._public(value, secrets)
    return binding_hash


def assert_bound_fault_result(
    receipt, direct, manifest, *, action, scenario, phase, binding_sha256, milliseconds,
    actual_delay_ms, request_id=None, replayed=False, target=True, secrets,
):
    faults.l3a.assert_independent_cli_receipt(
        receipt, action=action, exit_code=0, driver_pid=receipt["driver_pid"], secrets=secrets,
    )
    value = receipt["stdout_json"]
    assert set(value) == {
        "schema_version", "instance_id", "request_id", "action", "scenario", "phase", "target_state_met",
        "replayed", "last_seq", "observation", "service_readiness", "binding_sha256",
    }
    assert value["schema_version"] == "supportlab-fault-result-v2" and value["instance_id"] == manifest["instance_id"]
    assert value["action"] == action and value["scenario"] == scenario and value["phase"] == phase
    assert value["binding_sha256"] == binding_sha256 and value["target_state_met"] is target
    assert value["replayed"] is replayed and value["service_readiness"] == "not_checked"
    assert type(value["last_seq"]) is int and value["last_seq"] >= 0
    if request_id is not None:
        assert value["request_id"] == faults._request(request_id)
    observation = value["observation"]
    delay = _delay_observation(observation, manifest, binding_sha256)
    assert type(actual_delay_ms) is int and actual_delay_ms in {0, 5000}
    assert delay["delay_ms"] == milliseconds == actual_delay_ms
    assert direct["daemon_id"] == manifest["daemon_id"]
    assert direct["network"]["network_id"] == manifest["network_id"]
    for role in ROLES:
        actual, observed = direct["resources"][role], observation["resources"][role]
        assert actual["container_id"] == observed["container_id"] and actual["image_id"] == observed["image_id"]
        # A worker may naturally exit after its Redis/PG disappears between
        # the product sample and this independent Docker read.
        if role == "worker" and scenario in {"F02", "F03"} and phase != "idle":
            assert observed["running"] is actual["running"] or (
                observed["running"] is True and actual["running"] is False
            )
        else:
            assert actual["running"] is observed["running"] and actual["status"] == observed["status"]
    expected = "F00" if action == "reset" else scenario
    assert _target(expected, {**direct, "delay": delay}) is target
    faults.l3a._public(value, secrets)


def assert_mixed_delay_journal(
    entries, raw, manifest, *, binding_sha256, old_prefix, before_mtimes, after_mtimes, secrets,
):
    assert type(old_prefix) is dict and len(old_prefix) >= 2
    assert set(before_mtimes) == set(old_prefix) and set(old_prefix) <= set(raw)
    assert all(raw[name] == data and after_mtimes[name] == before_mtimes[name] for name, data in old_prefix.items())
    previous, seen_v2, request_versions, v1_prefix = None, False, {}, []
    resource_ids = {role: item["container_id"] for role, item in manifest["resources"].items()}
    assert [entry["name"] for entry in entries] == sorted(raw)
    for seq, entry in enumerate(entries, 1):
        name, value = entry["name"], entry["value"]
        assert name == f"{seq:08d}.json" and 0 < len(raw[name]) <= 65536
        assert json.loads(raw[name]) == value and sha256(raw[name]).hexdigest() == entry["sha256"]
        assert value["seq"] == seq and value["previous_sha256"] == previous
        assert value["instance_id"] == manifest["instance_id"]
        assert value["manifest_sha256"] == faults._fingerprint(manifest)
        version = value["schema_version"]
        assert version in {"supportlab-fault-event-v1", "supportlab-fault-event-v2"}
        request = faults._request(value["request_id"])
        signature = version, value["action"], value["scenario"], value.get("binding_sha256")
        assert request not in request_versions or request_versions[request] == signature
        request_versions[request] = signature
        if version == "supportlab-fault-event-v1":
            assert not seen_v2 and name in old_prefix
            v1_prefix.append(entry)
        else:
            seen_v2 = True
            assert value["binding_sha256"] == binding_sha256 and value["scenario"] in SCENARIOS
            assert value["plan"] == _plan(value["action"], value["scenario"], resource_ids, binding_sha256)
            assert len(value["plan"]) <= 5
            if value["observation"] is not None:
                _delay_observation(value["observation"], manifest, binding_sha256)
            if value["kind"] == "operation.succeeded":
                assert _target("F00" if value["action"] == "reset" else value["scenario"], value["observation"])
        faults.l3a._stamp(value["created_at"])
        faults.l3a._public(value, secrets)
        previous = entry["sha256"]
    assert seen_v2 and {entry["name"] for entry in v1_prefix} == set(old_prefix)
    faults.assert_journal_chain(v1_prefix, manifest, secrets=secrets)


def assert_completed_bound_operation(entries, *, action, scenario, request_id, resources, binding_sha256):
    selected = [entry["value"] for entry in entries if entry["value"]["request_id"] == request_id]
    plan = _plan(action, scenario, resources, binding_sha256)
    expected = ["operation.intent", *(kind for _ in plan for kind in ("step.intent", "step.observed")), "operation.succeeded"]
    assert [item["kind"] for item in selected] == expected
    assert all(item["schema_version"] == "supportlab-fault-event-v2" and item["binding_sha256"] == binding_sha256
               and item["error_code"] is None and item["plan"] == plan for item in selected)
    for index, step in enumerate(plan):
        intent, observed = selected[1 + 2 * index:3 + 2 * index]
        assert intent["step_index"] == observed["step_index"] == index
        assert intent["sent"] is None and type(observed["sent"]) is bool
        if step["role"] == "downstream":
            assert observed["observation"]["delay"]["delay_ms"] == step["delay_ms"]
        else:
            assert observed["observation"]["resources"][step["role"]]["running"] is (step["verb"] == "start")
        assert faults.l3a._stamp(observed["created_at"]) >= faults.l3a._stamp(intent["created_at"])
    assert _target("F00" if action == "reset" else scenario, selected[-1]["observation"])


def assert_all_bound_scenarios_reset_with_new_tasks(
    cases, manifest, *, binding_sha256, worker_name, previous_task_ids, secrets,
):
    """Each case supplies independent CLI receipts, Docker reads and PG tasks."""
    assert set(cases) == set(SCENARIOS)
    used = set(previous_task_ids)
    requests = set()
    resources = {role: item["container_id"] for role, item in manifest["resources"].items()}
    for scenario in SCENARIOS:
        case = cases[scenario]
        phase = "idle" if scenario == "F00" else "faulted"
        milliseconds = 5000 if scenario == "F04" else 0
        for action in ("setup", "verify", "reset"):
            request = None if action == "verify" else faults._request(case[action + "_request_id"])
            if request is not None:
                assert request not in requests
                requests.add(request)
            assert_bound_fault_result(
                case[action + "_receipt"], case[action + "_direct"], manifest,
                action=action, scenario=scenario, phase="idle" if action == "reset" else phase,
                binding_sha256=binding_sha256, milliseconds=0 if action == "reset" else milliseconds,
                actual_delay_ms=case[action + "_delay_ms"], request_id=request, secrets=secrets,
            )
            if action != "verify":
                assert_completed_bound_operation(
                    case["entries"], action=action, scenario=scenario, request_id=request,
                    resources=resources, binding_sha256=binding_sha256,
                )
        faults.assert_same_resource_identities(case["setup_direct"], case["reset_direct"])
        task = case["new_task"]
        faults.assert_actual_task_after_reset(task, worker_name=worker_name, previous_ids=used)
        used.add(task["task_id"])
    assert len(used) == len(set(previous_task_ids)) + len(SCENARIOS)


def assert_bound_readonly_replay(
    before, after, journal_before, journal_after, *, scenario, config_before, config_after,
    manifest_before, manifest_after, binding_before, binding_after,
):
    faults.assert_readonly_replay(before, after, journal_before, journal_after, scenario=scenario)
    assert type(config_before) is bytes and config_before == config_after
    assert type(manifest_before) is bytes and manifest_before == manifest_after
    assert type(binding_before) is bytes and binding_before == binding_after


def assert_actual_five_second_http(observation, *, downstream_id):
    assert observation["downstream_container_id"] == downstream_id
    assert observation["method"] == "GET" and observation["path"] == "/probe"
    assert observation["status_code"] == 200
    assert observation["body"] == {"status": "ok", "service": "supportlab-downstream"}
    elapsed = observation["elapsed_seconds"]
    assert type(elapsed) in {int, float} and math.isfinite(elapsed) and 4.5 <= elapsed < 15
    assert faults.l3a._stamp(observation["finished_at"]) >= faults.l3a._stamp(observation["started_at"])
    assert observation["timing_source"] == "actual_loopback_http_monotonic"


def assert_actual_five_second_work(observation, *, downstream_id, task_id, text):
    assert observation["downstream_container_id"] == downstream_id
    assert observation["method"] == "POST" and observation["path"] == "/work"
    assert observation["request_body"] == {"task_id": faults._request(task_id), "text": text}
    assert observation["status_code"] == 200
    assert observation["body"] == {
        "task_id": task_id, "processed_text": text.upper(),
        "input_sha256": sha256(text.encode("utf-8")).hexdigest(),
    }
    elapsed = observation["elapsed_seconds"]
    assert type(elapsed) in {int, float} and math.isfinite(elapsed) and 4.5 <= elapsed < 15
    assert faults.l3a._stamp(observation["finished_at"]) >= faults.l3a._stamp(observation["started_at"])
    assert observation["timing_source"] == "actual_loopback_http_monotonic"


def assert_actual_worker_timeout(case, *, worker_name, downstream_id):
    body, row, rows = case["http_body"], case["pg_row"], case["logs"]
    task_id, request_id, text = case["task_id"], case["request_id"], case["text"]
    assert case["http_status"] == 200 and faults.l3a.l2.l1._row(body) == faults.l3a.l2.l1._row(row)
    assert body["id"] == faults._request(task_id) and body["request_id"] == faults._request(request_id)
    assert body["input_text"] == text and body["input_hash"] == sha256(text.encode("utf-8")).hexdigest()
    assert body["status"] == "failed" and body["error_code"] == "downstream_timeout" and body["result"] is None
    assert body["publication_state"] == "published" and body["worker_id"] == worker_name
    assert faults.l3a._stamp(body["accepted_at"]) <= faults.l3a._stamp(body["started_at"]) <= faults.l3a._stamp(body["finished_at"])
    assert case["downstream_container_id"] == downstream_id and case["worker_timeout_seconds"] == 2
    elapsed = body["downstream_elapsed_ms"]
    assert type(elapsed) is int and 1.5 <= elapsed / 1000 < case["actual_probe_elapsed_seconds"]
    required = ("task.received", "task.started", "downstream.request_started", "downstream.request_timeout",
                "result.write_started", "result.write_committed")
    for event in required:
        found = faults.l3a.l2.l1._events(rows, task_id, "worker", event)
        assert len(found) == 1 and found[0]["worker_id"] == worker_name
    timeout = faults.l3a.l2.l1._events(rows, task_id, "worker", "downstream.request_timeout")[0]
    assert timeout["error_code"] == "downstream_timeout" and timeout["duration_ms"] == elapsed
    assert len(faults.l3a.l2.l1._events(rows, task_id, "downstream", "downstream.received")) == 1
    assert not faults.l3a.l2.l1._events(rows, task_id, "worker", "downstream.request_completed")
    assert not faults.l3a.l2.l1._events(rows, task_id, "worker", "result.write_error")


def assert_actual_zero_delay_probe(observation, *, downstream_id):
    assert observation["downstream_container_id"] == downstream_id
    assert observation["method"] == "GET" and observation["path"] == "/probe"
    assert observation["status_code"] == 200
    assert observation["body"] == {"status": "ok", "service": "supportlab-downstream"}
    elapsed = observation["elapsed_seconds"]
    assert type(elapsed) in {int, float} and math.isfinite(elapsed) and 0 < elapsed < 2
    assert faults.l3a._stamp(observation["finished_at"]) >= faults.l3a._stamp(observation["started_at"])
    assert observation["timing_source"] == "actual_loopback_http_monotonic"


def assert_reset_preserves_failed_task_and_completes_a_new_one(
    failed_before, failed_after, recovered, *, worker_name, previous_task_ids,
):
    assert faults.l3a.l2.l1._row(failed_before) == faults.l3a.l2.l1._row(failed_after)
    assert failed_after["status"] == "failed" and failed_after["error_code"] == "downstream_timeout"
    assert failed_after["id"] in previous_task_ids and recovered["task_id"] not in previous_task_ids
    faults.assert_actual_task_after_reset(recovered, worker_name=worker_name, previous_ids=previous_task_ids)


def assert_control_versions_and_ids_unchanged(
    before, after, *, manifest_before, manifest_after, binding_before, binding_after, runtime_config, instance_id,
):
    """Check the F04 interval, whose file operations never restart a container."""
    faults.assert_same_resource_identities(before, after)
    for role in ROLES:
        assert before["resources"][role]["started_at"] == after["resources"][role]["started_at"]
        assert before["resources"][role]["running"] is True and after["resources"][role]["running"] is True
    assert type(manifest_before) is bytes and manifest_before == manifest_after
    assert type(binding_before) is bytes and binding_before == binding_after
    assert json.loads(runtime_config) == {
        "schema_version": "supportlab-delay-v1", "instance_id": instance_id, "delay_ms": 0,
    }


def assert_actual_post_delay_crash(receipt, entries, direct, *, request_id, binding_sha256, actual_delay_ms):
    assert receipt["entrypoint"] == "actual_controller_post_delay_crash" and receipt["exit_code"] == 78
    assert type(receipt["spawn_pid"]) is int and receipt["spawn_pid"] > 0 and receipt["spawn_pid"] != receipt["driver_pid"]
    assert receipt["stderr_safe"] is True and actual_delay_ms == 5000
    selected = [item["value"] for item in entries if item["value"]["request_id"] == request_id]
    assert [value["kind"] for value in selected] == ["operation.intent", "step.intent"]
    plan = _plan("setup", "F04", {}, binding_sha256)
    assert all(value["schema_version"] == "supportlab-fault-event-v2" and value["plan"] == plan
               and value["binding_sha256"] == binding_sha256 for value in selected)
    assert all(value["running"] is True for value in direct["resources"].values())


def assert_unknown_replay_refused_then_new_reset_preserves_bytes(
    replay_receipt, before, after_replay, final_entries, *, old_request, reset_request, resources, binding_sha256,
    config_before_replay, config_after_replay,
):
    assert replay_receipt["exit_code"] == 2 and replay_receipt["stdout_json"] is None
    assert replay_receipt["expected_error_code"] == "control_unknown" and replay_receipt["expected_error_matched"] is True
    assert before == after_replay and config_before_replay == config_after_replay
    assert json.loads(config_after_replay)["delay_ms"] == 5000
    old = [item["value"] for item in final_entries if item["value"]["request_id"] == old_request]
    assert [item["kind"] for item in old] == ["operation.intent", "step.intent", "operation.unknown"]
    assert old[-1]["error_code"] == "control_interrupted" and old[-1]["binding_sha256"] == binding_sha256
    assert_completed_bound_operation(final_entries, action="reset", scenario="F04", request_id=reset_request,
                                    resources=resources, binding_sha256=binding_sha256)


def assert_delay_resources_and_volume_cleaned(cleanup, resources, *, postgres_volume_id):
    faults.assert_fault_cleanup(cleanup, resources)
    faults.l3a._id(postgres_volume_id)
    selected = [item for item in cleanup["removed"] if item["role"] == "postgres"]
    assert len(selected) == 1 and selected[0]["anonymous_volumes_removed"] == [postgres_volume_id]
    assert sum(len(item.get("anonymous_volumes_removed", [])) for item in cleanup["removed"]) == 1


def assert_bound_source_proof(proof, expected_hashes, *, root):
    assert set(proof["modules"]) == set(proof["hashes"]) == set(MODULE_PATHS)
    assert set(expected_hashes) == set(MODULE_PATHS)
    for name, relative in MODULE_PATHS.items():
        assert Path(proof["modules"][name]).resolve() == (root / relative).resolve()
        assert faults.l3a._id(proof["hashes"][name]) == expected_hashes[name]


# Pure assertion section ends here. Freeze this prefix before adding the fixture.
PROJECT_ROOT = faults.PROJECT_ROOT
ASSERTION_FILE = PROJECT_ROOT / "artifacts/support-agent/S6/B07-L3c3-live-assertions.py"
ASSERTION_SHA256 = "cf5713ca82f9fb8a42bf3a34cc78203b5bdb598a83457666d12c3f8aa16c8365"
LOOPBACK_HTTP_PROGRAM = r'''
import json,sys,time
from datetime import UTC,datetime
import httpx
method,path,raw=sys.argv[1:4]
assert (method,path) in {("GET","/probe"),("POST","/work")}
body=json.loads(raw)
assert body is None if method=="GET" else set(body)=={"task_id","text"}
with httpx.Client(timeout=12,trust_env=False,follow_redirects=False) as client:
    started=datetime.now(UTC).isoformat()
    tick=time.monotonic()
    response=client.request(method,"http://127.0.0.1:8000"+path,json=body)
    elapsed=time.monotonic()-tick
    finished=datetime.now(UTC).isoformat()
    value=response.json()
print(json.dumps({"method":method,"path":path,"request_body":body,
 "status_code":response.status_code,"body":value,"elapsed_seconds":elapsed,
 "started_at":started,"finished_at":finished,
 "timing_source":"actual_loopback_http_monotonic",
 "transport":"operator_container_loopback_http"}))
'''
POST_DELAY_CRASH_PROGRAM = r'''
import asyncio,json,os,sys
from techresearch.supportlab_control_files import ManifestStore
from techresearch.supportlab_fault_journal import FaultJournal
from techresearch.supportlab_fault_control import FaultController
from techresearch.supportlab_delay import DelayFile as RealDelayFile
import techresearch.supportlab_fault_bound as bound
class CrashAfterRealDelay(RealDelayFile):
    def set(self,milliseconds):
        super().set(milliseconds)
        assert milliseconds==5000 and self.read()==5000
        os._exit(78)
async def main():
    bound.DelayFile=CrashAfterRealDelay
    print(json.dumps({"phase":"before_bound_setup","pid":os.getpid()}),flush=True)
    await FaultController(manifest_store=ManifestStore(sys.argv[1]),
                          journal=FaultJournal(sys.argv[1])).setup(sys.argv[2],"F04",sys.argv[3])
try:
    asyncio.run(main())
except BaseException as exc:
    print(json.dumps({"error_type":type(exc).__name__}),flush=True)
    raise SystemExit(2)
'''


def prepared_proof():
    assert sha256(Path(faults.__file__).read_bytes()).hexdigest() == PARENT_SHA256
    raw = ASSERTION_FILE.read_bytes()
    assert sha256(raw).hexdigest() == ASSERTION_SHA256
    original, current = ast.parse(raw), ast.parse(Path(__file__).read_bytes())
    old_functions = {node.name: ast.dump(node, include_attributes=False)
                     for node in original.body if isinstance(node, ast.FunctionDef)}
    new_functions = {node.name: ast.dump(node, include_attributes=False)
                     for node in current.body if isinstance(node, ast.FunctionDef)}
    assert len(old_functions) == 19 and all(new_functions[name] == value for name, value in old_functions.items())
    old_constants = {ast.dump(node, include_attributes=False) for node in original.body if isinstance(node, ast.Assign)}
    new_constants = {ast.dump(node, include_attributes=False) for node in current.body if isinstance(node, ast.Assign)}
    assert old_constants <= new_constants
    functions = {name: sha256(value.encode()).hexdigest() for name, value in old_functions.items()}
    return {"status": "frozen_asts_and_constants_unchanged", "snapshot_sha256": ASSERTION_SHA256,
            "function_ast_sha256": functions,
            "assertion_functions": sum(name.startswith("assert_") for name in functions),
            "helper_functions": sum(not name.startswith("assert_") for name in functions),
            "parent_driver_sha256": PARENT_SHA256, "parent_assertions": faults.frozen_proof()}


class BoundDelayCheck(faults.FaultCheck):
    def __init__(self, output, *, image_id):
        super().__init__(output, image_id=image_id)
        self.runtime_directory = output / "runtime-delay"
        self.bound = False
        self.old_prefix, self.prefix_mtimes = {}, {}
        self.scenario_cases = {}
        self.delay_hashes = {name: sha256((PROJECT_ROOT / relative).read_bytes()).hexdigest()
                             for name, relative in MODULE_PATHS.items()}
        self.delay_driver_hash = sha256(Path(__file__).read_bytes()).hexdigest()
        self.record.update(stage_scope="B07-L3c3_actual_bound_delay_fault_control",
                           quality_scope="actual bound faults, HTTP timing and worker timeout; no model diagnosis claim",
                           actual_mcp_five_second_probe=False)

    def progress(self, stage):
        self.stage = stage
        stamp = faults.datetime.now(faults.UTC).isoformat()
        with (self.output / "progress.jsonl").open("a", encoding="utf-8") as stream:
            stream.write(json.dumps({"observed_at": stamp, "stage": stage}) + "\n")
        print("L3c3 stage: " + stage, flush=True)

    def snapshot_sources(self):
        super().snapshot_sources()
        self.save("l3c3-assertion-proof.json", prepared_proof())
        self.save("l3c3-source-hashes.json", {"modules": self.delay_hashes, "driver": self.delay_driver_hash})
        for name, relative in MODULE_PATHS.items():
            target = self.output / "source/l3c3" / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes((PROJECT_ROOT / relative).read_bytes())
            assert sha256(target.read_bytes()).hexdigest() == self.delay_hashes[name]
        (self.output / "source/driver-l3c3.py").write_bytes(Path(__file__).read_bytes())
        (self.output / "source/assertions-l3c3-first.py").write_bytes(ASSERTION_FILE.read_bytes())

    def source_proof(self, label):
        process, _ = self.spawn_child(["-c", faults.l3a.HOST_SOURCE_PROGRAM, json.dumps(sorted(MODULE_PATHS))])
        stdout, stderr = self.finish_child(process, timeout=30)
        assert process.returncode == 0 and len(stdout) <= 65536 and len(stderr) <= 8192
        assert not any(secret.encode() in stdout + stderr for secret in self.secret_values)
        proof = json.loads(stdout)
        assert proof["process_id"] == process.pid
        assert_bound_source_proof(proof, self.delay_hashes, root=PROJECT_ROOT)
        self.save("bound-source-proof-" + label + ".json", proof)

    def create_container(self, role):
        if role != "downstream":
            return super().create_container(role)
        self.inspect("network")
        environment = {
            **self.app_environment(), "SUPPORTLAB_DELAY_DIR": DELAY_DESTINATION,
            "SUPPORTLAB_INSTANCE_ID": self.owner,
        }
        arguments = ["container", "create", "--pull=never", "--name", self.hosts[role], "--restart=no",
                     "--network", self.resources["network"], *self.labels(role)]
        for key in environment:
            arguments.extend(("--env", key))
        arguments.extend((
            "--mount", "type=bind,source=" + str(self.source) + ",target=/app/src,readonly",
            "--mount", "type=bind,source=" + str(self.logs_dir) + ",target=/app/l1d-logs",
            "--mount", "type=bind,source=" + str(self.runtime_directory) + ",target=" + DELAY_DESTINATION + ",readonly",
            "--publish", "127.0.0.1::8000", self.image_id, "python", "-m", "uvicorn",
            "techresearch.supportlab_downstream:create_downstream_app", "--factory",
            "--host", "0.0.0.0", "--port", "8000", "--no-access-log",
        ))
        try:
            result = self.docker(*arguments, environment=environment)
            self.resources[role] = faults.l3a._id(result.stdout.decode().strip())
            self.identities()
            inspection = self.inspect(role)
            self.volumes[role] = [item["Name"] for item in inspection["Mounts"] if item["Type"] == "volume"]
            assert self.volumes[role] == []
            self.save("identity/downstream-created.json", inspection)
            self.identities()
        except BaseException:
            if role not in self.resources:
                self.recover_created_identity(role, self.hosts[role])
            raise

    def host_cli(self, action, *, extra=(), expected_exit=0):
        from uuid import uuid4

        arguments = ["-m", "techresearch.cli", "support-lab-host", action,
                     "--instance-id", self.owner, "--control-root", str(self.control_root), *extra]
        started = faults.datetime.now(faults.UTC).isoformat()
        process, executable = self.spawn_child(arguments)
        stdout, stderr = self.finish_child(process)
        receipt = {
            "invocation_id": uuid4().hex, "spawn_pid": process.pid, "driver_pid": self.driver_process_id,
            "executable": executable, "module": "techresearch.cli", "command": "support-lab-host",
            "action": action, "exit_code": process.returncode, "started_at": started,
            "finished_at": faults.datetime.now(faults.UTC).isoformat(),
            "stdout_bytes": len(stdout), "stdout_sha256": sha256(stdout).hexdigest(),
            "stderr_bytes": len(stderr), "stderr_sha256": sha256(stderr).hexdigest(),
            "stderr_safe": b"Traceback" not in stderr and all(secret.encode() not in stderr for secret in self.secret_values),
            "stdout_json": json.loads(stdout) if stdout else None,
        }
        faults.l3a._public(receipt, self.secret_values)
        self.receipts.append(receipt)
        self.save("cli/" + str(len(self.receipts)).zfill(3) + "-" + action + ".json", receipt)
        faults.l3a.assert_independent_cli_receipt(
            receipt, action=action, exit_code=expected_exit,
            driver_pid=self.driver_process_id, secrets=self.secret_values,
        )
        self.record["real_host_cli"] = True
        return receipt

    def runtime_bytes(self):
        raw = (self.runtime_directory / "delay.json").read_bytes()
        assert 0 < len(raw) <= 4096
        value = json.loads(raw)
        assert set(value) == {"schema_version", "instance_id", "delay_ms"}
        assert value["schema_version"] == "supportlab-delay-v1" and value["instance_id"] == self.owner
        assert type(value["delay_ms"]) is int and value["delay_ms"] in {0, 5000}
        return raw

    def actual_delay_ms(self):
        return json.loads(self.runtime_bytes())["delay_ms"]

    def journal(self):
        folder = self.control_root / self.owner / "journal"
        entries, raw = [], {}
        if folder.exists():
            for path in sorted(folder.glob("*.json")):
                assert re.fullmatch(r"[0-9]{8}\.json", path.name)
                data = path.read_bytes()
                assert 0 < len(data) <= 65536
                raw[path.name] = data
                entries.append({"name": path.name, "sha256": sha256(data).hexdigest(), "value": json.loads(data)})
        if any(item["value"]["schema_version"] == "supportlab-fault-event-v2" for item in entries):
            after_mtimes = {name: (folder / name).stat().st_mtime_ns for name in self.old_prefix}
            assert_mixed_delay_journal(
                entries, raw, self.manifest, binding_sha256=self.binding_hash, old_prefix=self.old_prefix,
                before_mtimes=self.prefix_mtimes, after_mtimes=after_mtimes, secrets=self.secret_values,
            )
        else:
            faults.assert_journal_chain(entries, self.manifest, secrets=self.secret_values)
            if self.bound:
                assert raw == self.old_prefix
        return entries, raw

    def register_and_bind(self):
        from uuid import UUID, uuid4

        self.progress("independent_register_and_v1_F00_prefix")
        extra = ["--project", self.project, "--environment-id", self.environment_id, "--owner-id", str(UUID(self.owner)),
                 "--queue", self.queue, "--worker-name", self.worker_name, "--network-id", self.resources["network"]]
        for role in ROLES:
            extra.extend(("--" + role + "-id", self.resources[role]))
        before = self.direct_facts()
        receipt = self.host_cli("register", extra=extra)
        direct = self.direct_facts()
        faults.l3a.assert_readonly_cli_did_not_change_resources(before, direct)
        self.manifest = receipt["stdout_json"]
        self.manifest_path = self.control_root / self.owner / "manifest.json"
        self.manifest_bytes = self.manifest_path.read_bytes()
        faults.l3a.assert_registered_manifest(
            self.manifest, direct, instance_id=self.owner, project=self.project, environment_id=self.environment_id,
            owner_id=str(UUID(self.owner)), queue=self.queue, worker_name=self.worker_name,
            resources=self.resources, receipt=receipt, secrets=self.secret_values,
        )
        prefix_request = str(uuid4())
        prefix = self.fault_cli("setup", scenario="F00", request_id=prefix_request)
        faults.assert_fault_result(prefix, self.direct_facts(), self.manifest, action="setup", scenario="F00",
                                   phase="idle", request_id=prefix_request, secrets=self.secret_values)
        entries, self.old_prefix = self.save_journal("v1-before-binding")
        assert len(entries) == 2
        faults.assert_completed_operation(entries, action="setup", scenario="F00", request_id=prefix_request,
                                          resources=self.resources)
        self.prefix_mtimes = {name: (self.control_root / self.owner / "journal" / name).stat().st_mtime_ns
                              for name in self.old_prefix}
        self.progress("independent_bind_and_check_actual_readonly_directory")
        bound = self.host_cli("bind-delay", extra=("--delay-directory", str(self.runtime_directory)))
        self.binding_path = self.control_root / self.owner / "delay-binding-v1.json"
        self.binding_bytes = self.binding_path.read_bytes()
        mounts = {
            role: [{key: item[key] for key in ("Type", "Source", "Destination", "RW")}
                   for item in self.inspect(role)["Mounts"]]
            for role in ROLES
        }
        selected = [item for item in mounts["downstream"] if item["Destination"] == DELAY_DESTINATION]
        assert len(selected) == 1
        runtime_stat, source_stat = self.runtime_directory.stat(), Path(selected[0]["Source"]).stat()
        directory_facts = {
            "runtime": {"path": str(self.runtime_directory), "device": runtime_stat.st_dev, "inode": runtime_stat.st_ino},
            "source": {"path": selected[0]["Source"], "device": source_stat.st_dev, "inode": source_stat.st_ino},
        }
        self.binding_hash = assert_actual_bound_registration(
            bound, self.binding_bytes, self.manifest, mounts, directory_facts,
            action="bind-delay", control_root=self.control_root, secrets=self.secret_values,
        )
        self.bound = True
        check = self.host_cli("check-delay")
        assert_actual_bound_registration(
            check, self.binding_bytes, self.manifest, mounts, directory_facts,
            action="check-delay", control_root=self.control_root, secrets=self.secret_values,
        )
        assert self.journal()[1] == self.old_prefix and self.actual_delay_ms() == 0
        with (self.output / "actual-binding-v1.json").open("xb") as stream:
            stream.write(self.binding_bytes)
        self.save("actual-binding-facts.json", {
            "observed_at": faults.datetime.now(faults.UTC).isoformat(),
            "mount_facts_by_role": mounts, "directory_facts": directory_facts,
            "resource_ids": {role: self.resources[role] for role in ROLES},
            "binding_raw_sha256": sha256(self.binding_bytes).hexdigest(),
            "scope": "operator-private evidence only; no complete inspection or environment",
        })
        self.save("actual-binding-proof.json", {
            "binding_sha256": self.binding_hash, "downstream_id": self.resources["downstream"],
            "runtime_directory_identity": [runtime_stat.st_dev, runtime_stat.st_ino],
            "actual_source_directory_identity": [source_stat.st_dev, source_stat.st_ino],
            "native_source_matches_runtime": Path(selected[0]["Source"]) == self.runtime_directory,
            "mount_destination": DELAY_DESTINATION, "mount_type": "bind", "read_only": True,
            "other_five_roles_do_not_share_runtime_or_private_control": True,
            "manifest_sha256": sha256(self.manifest_bytes).hexdigest(),
            "v1_prefix_count": len(self.old_prefix), "v1_prefix_mtimes": self.prefix_mtimes,
        })

    def loopback_http(self, label, *, work=False):
        from uuid import uuid4

        self.progress("actual_container_loopback_http_" + label)
        self.inspect("downstream")
        method, path = ("POST", "/work") if work else ("GET", "/probe")
        body = {"task_id": str(uuid4()), "text": "L3c3 direct real HTTP Straße 中文 😀"} if work else None
        result = self.docker("container", "exec", self.resources["downstream"], "python", "-c",
                             LOOPBACK_HTTP_PROGRAM, method, path, json.dumps(body, ensure_ascii=False))
        assert len(result.stdout) <= 65536 and len(result.stderr) <= 8192
        assert not any(secret.encode() in result.stdout + result.stderr for secret in self.secret_values)
        observation = json.loads(result.stdout)
        observation["downstream_container_id"] = self.resources["downstream"]
        observation["probe_program_sha256"] = sha256(LOOPBACK_HTTP_PROGRAM.encode()).hexdigest()
        self.save("http/" + label + ".json", observation)
        return observation

    def failed_worker_task(self, probe_elapsed):
        from uuid import uuid4

        self.progress("actual_published_worker_task_times_out_after_two_seconds")
        runtime = self.worker_runtime()
        assert runtime["config"]["downstream_timeout_seconds"] == 2
        self.save("actual-worker-timeout-setting.json", {
            "worker_container_id": self.resources["worker"], "downstream_timeout_seconds": 2,
            "queue": self.queue, "worker_name": self.worker_name,
        })
        request_id, text = str(uuid4()), "L3c3 actual worker timeout Straße 中文 😀"
        admitted = self.client.post("/tasks", json={"request_id": request_id, "text": text})
        task_id = faults.l3a.l2.l1.assert_http_admission(
            admitted.status_code, admitted.json(), request_id=request_id, text=text,
        )
        assert task_id not in self.task_ids
        self.task_ids.add(task_id)

        def terminal():
            response = self.client.get("/tasks/" + task_id)
            assert response.status_code == 200
            body, row = response.json(), self.pg_row(task_id=task_id)
            try:
                logs = self.logs()
            except RuntimeError as exc:
                if str(exc) != "incomplete_structured_log_line":
                    raise
                # The next bounded observation must read a complete real line.
                return None
            assert row["status"] != "completed"
            if body["status"] != "failed" or row["status"] != "failed":
                return None
            if not faults.l3a.l2.l1._events(logs, task_id, "worker", "result.write_committed"):
                return None
            case = {
                "task_id": task_id, "request_id": request_id, "text": text,
                "http_status": response.status_code, "http_body": body, "pg_row": row, "logs": logs,
                "downstream_container_id": self.resources["downstream"], "worker_timeout_seconds": 2,
                "actual_probe_elapsed_seconds": probe_elapsed,
            }
            assert_actual_worker_timeout(case, worker_name=self.worker_name, downstream_id=self.resources["downstream"])
            return case

        case = self.wait("actual_worker_failed_with_committed_result", terminal, seconds=25)
        self.wait("failed_task_queue_drained", self.queue_idle)
        self.save("tasks/F04-actual-worker-timeout.json", {"admission": admitted.json(), **case})
        return case

    def bound_replay(self, action, scenario, request_id, phase):
        before, (_, journal_before) = self.direct_facts(), self.journal()
        config_before = self.runtime_bytes()
        manifest_before, binding_before = self.manifest_path.read_bytes(), self.binding_path.read_bytes()
        receipt = self.fault_cli(action, scenario=scenario if action == "setup" else None, request_id=request_id)
        after, (_, journal_after) = self.direct_facts(), self.journal()
        assert_bound_readonly_replay(
            before, after, journal_before, journal_after, scenario=scenario if action == "setup" else "F00",
            config_before=config_before, config_after=self.runtime_bytes(),
            manifest_before=manifest_before, manifest_after=self.manifest_path.read_bytes(),
            binding_before=binding_before, binding_after=self.binding_path.read_bytes(),
        )
        assert_bound_fault_result(
            receipt, after, self.manifest, action=action, scenario=scenario, phase=phase,
            binding_sha256=self.binding_hash, milliseconds=5000 if action == "setup" and scenario == "F04" else 0,
            actual_delay_ms=self.actual_delay_ms(), request_id=request_id, replayed=True, secrets=self.secret_values,
        )
        return receipt

    def bound_scenario_case(self, scenario):
        from uuid import uuid4

        self.progress("bound_setup_" + scenario)
        before, (_, previous) = self.direct_facts(), self.journal()
        setup_id = str(uuid4())
        setup = self.fault_cli("setup", scenario=scenario, request_id=setup_id)
        setup_direct, setup_delay = self.direct_facts(), self.actual_delay_ms()
        phase = "idle" if scenario == "F00" else "faulted"
        milliseconds = 5000 if scenario == "F04" else 0
        assert_bound_fault_result(
            setup, setup_direct, self.manifest, action="setup", scenario=scenario, phase=phase,
            binding_sha256=self.binding_hash, milliseconds=milliseconds, actual_delay_ms=setup_delay,
            request_id=setup_id, secrets=self.secret_values,
        )
        entries, current = self.save_journal(scenario + "-bound-setup")
        faults.assert_existing_journal_bytes_preserved(previous, current)
        assert_completed_bound_operation(entries, action="setup", scenario=scenario, request_id=setup_id,
                                         resources=self.resources, binding_sha256=self.binding_hash)
        self.bound_replay("setup", scenario, setup_id, phase)
        failed = None
        if scenario == "F04":
            probe = self.loopback_http("F04-five-second-probe")
            assert_actual_five_second_http(probe, downstream_id=self.resources["downstream"])
            work = self.loopback_http("F04-five-second-work", work=True)
            assert_actual_five_second_work(
                work, downstream_id=self.resources["downstream"],
                task_id=work["request_body"]["task_id"], text=work["request_body"]["text"],
            )
            failed = self.failed_worker_task(probe["elapsed_seconds"])
        self.progress("bound_verify_" + scenario)
        verified = self.fault_cli("verify", scenario=scenario)
        verify_direct, verify_delay = self.direct_facts(), self.actual_delay_ms()
        assert_bound_fault_result(
            verified, verify_direct, self.manifest, action="verify", scenario=scenario, phase=phase,
            binding_sha256=self.binding_hash, milliseconds=milliseconds,
            actual_delay_ms=verify_delay, secrets=self.secret_values,
        )
        assert self.journal()[1] == current
        self.progress("bound_reset_" + scenario)
        reset_id = str(uuid4())
        reset = self.fault_cli("reset", request_id=reset_id)
        restored, restored_delay = self.direct_facts(), self.actual_delay_ms()
        assert_bound_fault_result(
            reset, restored, self.manifest, action="reset", scenario=scenario, phase="idle",
            binding_sha256=self.binding_hash, milliseconds=0, actual_delay_ms=restored_delay,
            request_id=reset_id, secrets=self.secret_values,
        )
        entries, reset_bytes = self.save_journal(scenario + "-bound-reset")
        faults.assert_existing_journal_bytes_preserved(current, reset_bytes)
        assert_completed_bound_operation(entries, action="reset", scenario=scenario, request_id=reset_id,
                                         resources=self.resources, binding_sha256=self.binding_hash)
        faults.assert_same_resource_identities(before, restored)
        self.refresh_data_clients_and_wait()
        recovered = self.new_completed_task(scenario + "-after-bound-reset")
        self.bound_replay("reset", scenario, reset_id, "idle")
        if scenario == "F04":
            healthy = self.loopback_http("F04-after-reset-probe")
            assert_actual_zero_delay_probe(healthy, downstream_id=self.resources["downstream"])
            assert_reset_preserves_failed_task_and_completes_a_new_one(
                failed["pg_row"], self.pg_row(task_id=failed["task_id"]), recovered,
                worker_name=self.worker_name, previous_task_ids=self.task_ids - {recovered["task_id"]},
            )
            assert_control_versions_and_ids_unchanged(
                before, self.direct_facts(), manifest_before=self.manifest_bytes,
                manifest_after=self.manifest_path.read_bytes(), binding_before=self.binding_bytes,
                binding_after=self.binding_path.read_bytes(), runtime_config=self.runtime_bytes(), instance_id=self.owner,
            )
        case = {
            "setup_receipt": setup, "setup_direct": setup_direct, "setup_delay_ms": setup_delay,
            "setup_request_id": setup_id, "verify_receipt": verified, "verify_direct": verify_direct,
            "verify_delay_ms": verify_delay, "reset_receipt": reset, "reset_direct": restored,
            "reset_delay_ms": restored_delay, "reset_request_id": reset_id, "entries": entries, "new_task": recovered,
        }
        self.scenario_cases[scenario] = case
        assert self.manifest_path.read_bytes() == self.manifest_bytes
        assert self.binding_path.read_bytes() == self.binding_bytes
        self.save("bound-cases/" + scenario + ".json", case)
        self.record["cases"][scenario] = {
            "passed": True, "setup_request_id": setup_id, "reset_request_id": reset_id,
            "new_completed_task_id": recovered["task_id"], "same_container_ids": True,
            "binding_sha256": self.binding_hash, "journal_events": len(entries),
            "actual_timeout_task_id": None if failed is None else failed["task_id"],
        }

    def actual_delay_crash_case(self):
        from uuid import uuid4

        self.progress("actual_DelayFile_set_5000_then_process_exit78")
        before, (_, previous) = self.direct_facts(), self.journal()
        crash_id = str(uuid4())
        started = faults.datetime.now(faults.UTC).isoformat()
        process, executable = self.spawn_child([
            "-c", POST_DELAY_CRASH_PROGRAM, str(self.control_root), self.owner, crash_id,
        ])
        stdout, stderr = self.finish_child(process)
        receipt = {
            "entrypoint": "actual_controller_post_delay_crash", "exit_code": process.returncode,
            "spawn_pid": process.pid, "driver_pid": self.driver_process_id, "executable": executable,
            "program_sha256": sha256(POST_DELAY_CRASH_PROGRAM.encode()).hexdigest(),
            "started_at": started, "finished_at": faults.datetime.now(faults.UTC).isoformat(),
            "stdout_bytes": len(stdout), "stdout_sha256": sha256(stdout).hexdigest(),
            "stderr_bytes": len(stderr), "stderr_sha256": sha256(stderr).hexdigest(),
            "stderr_safe": b"Traceback" not in stderr and all(secret.encode() not in stderr for secret in self.secret_values),
        }
        handshake = json.loads(stdout)
        assert handshake == {"phase": "before_bound_setup", "pid": process.pid}
        self.save("actual-post-delay-crash-receipt.json", receipt)
        entries, crashed = self.save_journal("actual-post-delay-exit78")
        assert_actual_post_delay_crash(receipt, entries, self.direct_facts(), request_id=crash_id,
                                       binding_sha256=self.binding_hash, actual_delay_ms=self.actual_delay_ms())
        faults.assert_existing_journal_bytes_preserved(previous, crashed)
        self.progress("independent_verify_reports_unknown_without_confirming_the_write")
        verified = self.fault_cli("verify")
        assert_bound_fault_result(
            verified, self.direct_facts(), self.manifest, action="verify", scenario="F04", phase="unknown",
            binding_sha256=self.binding_hash, milliseconds=5000,
            actual_delay_ms=self.actual_delay_ms(), secrets=self.secret_values,
        )
        assert self.journal()[1] == crashed
        config_before = self.runtime_bytes()
        self.progress("unknown_original_request_refused_without_repeating_delay_write")
        rejected = self.fault_cli("setup", scenario="F04", request_id=crash_id,
                                  expected_exit=2, expected_code="control_unknown")
        after_replay = self.journal()[1]
        config_after = self.runtime_bytes()
        self.progress("new_reset_closes_original_unknown_and_clears_real_delay")
        reset_id = str(uuid4())
        reset = self.fault_cli("reset", request_id=reset_id)
        assert_bound_fault_result(
            reset, self.direct_facts(), self.manifest, action="reset", scenario="F04", phase="idle",
            binding_sha256=self.binding_hash, milliseconds=0, actual_delay_ms=self.actual_delay_ms(),
            request_id=reset_id, secrets=self.secret_values,
        )
        entries, recovered_bytes = self.save_journal("actual-post-delay-new-reset")
        assert_unknown_replay_refused_then_new_reset_preserves_bytes(
            rejected, crashed, after_replay, entries, old_request=crash_id, reset_request=reset_id,
            resources=self.resources, binding_sha256=self.binding_hash,
            config_before_replay=config_before, config_after_replay=config_after,
        )
        faults.assert_existing_journal_bytes_preserved(crashed, recovered_bytes)
        self.refresh_data_clients_and_wait()
        task = self.new_completed_task("after-post-delay-exit78-new-reset")
        assert_actual_zero_delay_probe(self.loopback_http("after-exit78-reset-probe"),
                                       downstream_id=self.resources["downstream"])
        assert_control_versions_and_ids_unchanged(
            before, self.direct_facts(), manifest_before=self.manifest_bytes,
            manifest_after=self.manifest_path.read_bytes(), binding_before=self.binding_bytes,
            binding_after=self.binding_path.read_bytes(), runtime_config=self.runtime_bytes(), instance_id=self.owner,
        )
        self.record["cases"]["actual_delay_set_exit78_unknown_new_reset"] = {
            "passed": True, "original_request_id": crash_id, "new_reset_request_id": reset_id,
            "new_completed_task_id": task["task_id"], "original_journal_bytes_preserved": True,
            "real_set_completed_before_process_exit": True,
        }

    def run(self):
        try:
            self.snapshot_sources()
            self.source_proof("initial")
            self.progress("independent_prepare_delay_before_any_service_is_created")
            prepared = self.host_cli("prepare-delay", extra=("--delay-directory", str(self.runtime_directory)))
            assert prepared["stdout_json"] == {
                "schema_version": "supportlab-delay-preparation-v1", "instance_id": self.owner,
                "delay_ms": 0, "created": True,
            }
            assert self.actual_delay_ms() == 0 and not self.resources and not self.control_root.exists()
            self.image_lock_proof()
            self.prepare_services()
            self.new_completed_task("before-bound-fault-controls")
            self.register_and_bind()
            assert_actual_zero_delay_probe(self.loopback_http("before-bound-faults-probe"),
                                           downstream_id=self.resources["downstream"])
            lock_identity = self.lock_identity()
            for scenario in SCENARIOS:
                self.bound_scenario_case(scenario)
            successful = {case["new_task"]["task_id"] for case in self.scenario_cases.values()}
            assert_all_bound_scenarios_reset_with_new_tasks(
                self.scenario_cases, self.manifest, binding_sha256=self.binding_hash, worker_name=self.worker_name,
                previous_task_ids=self.task_ids - successful, secrets=self.secret_values,
            )
            self.actual_delay_crash_case()
            assert self.lock_identity() == lock_identity
            assert self.manifest_path.read_bytes() == self.manifest_bytes
            assert self.binding_path.read_bytes() == self.binding_bytes
            self.source_proof("final")
            assert self.delay_driver_hash == sha256(Path(__file__).read_bytes()).hexdigest()
            self.record["status"] = "passed_actual_bound_F00_F04_delay_timeout_unknown_and_new_reset"
        except BaseException as exc:
            self.record["status"] = "blocked_precondition" if isinstance(exc, faults.l3a.l2.l1.LiveCheckBlocked) else "failed"
            self.record["failure"] = {"stage": self.stage, "error_type": type(exc).__name__}
            if isinstance(exc, faults.l3a.l2.l1.LiveCheckBlocked):
                self.record["failure"]["code"] = str(exc)
            trace, locations = exc.__traceback__, []
            while trace is not None:
                if Path(trace.tb_frame.f_code.co_filename).resolve() == Path(__file__).resolve():
                    locations.append({"function": trace.tb_frame.f_code.co_name, "line": trace.tb_lineno})
                trace = trace.tb_next
            self.record["failure"]["driver_locations"] = locations
        finally:
            self.collect_diagnostics()
            self.cleanup()
            if self.record["status"] == "passed_actual_bound_F00_F04_delay_timeout_unknown_and_new_reset":
                try:
                    assert_delay_resources_and_volume_cleaned(
                        self.record["cleanup"], self.resources, postgres_volume_id=self.volumes["postgres"][0],
                    )
                except (AssertionError, KeyError, IndexError):
                    self.record["status"] = "failed_cleanup"
            self.record["finished_at"] = faults.datetime.now(faults.UTC).isoformat()
            self.save("acceptance.json", self.record)
            self.save("checksums.json", {
                path.relative_to(self.output).as_posix(): sha256(path.read_bytes()).hexdigest()
                for path in sorted(self.output.rglob("*")) if path.is_file() and path.name != "checksums.json"
            })
        print(json.dumps({"status": self.record["status"], "output": str(self.output),
                          "cleanup": self.record["cleanup"]["all_owned_resources_absent"]}), flush=True)
        return 0 if self.record["status"] == "passed_actual_bound_F00_F04_delay_timeout_unknown_and_new_reset" else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--image", help="Explicit immutable Linux app image sha256 identity")
    args = parser.parse_args()
    if args.image is not None and re.fullmatch(r"sha256:[0-9a-f]{64}", args.image) is None:
        parser.error("--image must be a complete immutable sha256 image identity")
    proof = prepared_proof()
    if not args.execute:
        print(json.dumps({"status": "dry_run_no_resources_created", "assertions": proof,
                      "planned_app_image": args.image, "execution_requires_explicit_image": True,
                      "planned_scenarios": list(SCENARIOS), "planned_resources": ["network", *ROLES],
                      "additional_cases": ["actual_five_second_probe_and_work", "actual_worker_two_second_timeout",
                                           "reset_preserves_failure_and_new_task", "actual_delay_set_then_exit78",
                                           "unknown_replay_refused_and_new_reset", "mixed_raw_journal_chain"],
                      "actual_model_calls": False, "agent_database_access": False,
                      "actual_binding_or_F04_checked": False}))
        return 0
    allowed = (PROJECT_ROOT / "artifacts/support-agent/S6").resolve()
    if args.image is None or args.output is None:
        parser.error("--execute requires explicit --image and fresh S6 --output")
    output = args.output.resolve()
    if output == allowed or not output.is_relative_to(allowed) or output.exists():
        parser.error("--output must be fresh and strictly inside S6")
    output.mkdir(parents=True, exist_ok=False)
    try:
        driver = BoundDelayCheck(output, image_id=args.image)
    except Exception as exc:
        (output / "acceptance.json").write_text(
            json.dumps({"status": "blocked_precondition", "stage": "initialization",
                        "error_type": type(exc).__name__, "resources_created": False}) + "\n",
            encoding="utf-8",
        )
        return 1
    return driver.run()


if __name__ == "__main__":
    raise SystemExit(main())
