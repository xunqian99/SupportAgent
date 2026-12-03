"""Pure acceptance contracts before actual independent diagnosis Lab smoke.

Declared packets and temporary filesystem paths are used; root runs all tests.
Tool observations intentionally have no account owner field: account evidence
comes from the independently observed MCP config and host manifest.
"""

from __future__ import annotations

import importlib
import json
import subprocess
import sys
from copy import deepcopy
from pathlib import Path
from uuid import UUID

import pytest

from .test_s6_diagnosis_lab_binding import ACCOUNT, INSTANCE, ROLES

IMAGE = "sha256:" + "a" * 64
STAMP = "2026-11-30T08:00:00+00:00"


@pytest.fixture
def driver(monkeypatch):
    project = Path(__file__).resolve().parents[2]
    monkeypatch.syspath_prepend(str(project / "tests/live"))
    return importlib.import_module("support_diagnosis_lab_check")


@pytest.fixture
def allowed(driver, tmp_path, monkeypatch):
    root = tmp_path / "artifacts/support-agent/S6"
    root.mkdir(parents=True)
    monkeypatch.setattr(driver, "S6", root)
    return root


def prepared_scope():
    schema = "b07l6a_" + "1" * 32
    return {
        "schema_version": "support-diagnosis-scope-ownership-v1",
        "database": "research_test", "port": 15434, "schema": schema,
        "checkpoint_schema": schema, "data_root": "C:/explicit/clone/sources",
        "owner_id": ACCOUNT, "username": "explicit-diagnosis-account",
        "scope_kind": "postgresql_schema", "lab_instance_id": None,
        "physical_instance_id": "pg-instance-" + schema,
        "corpus_snapshot_fingerprint": "a" * 64, "index_snapshot_fingerprint": "b" * 64,
        "version_ids": [f"version-{index}" for index in range(21)],
        "acceptance_file": "acceptance.json",
    }


def observation_packet():
    environment = "supportlab-l2-" + INSTANCE
    queue, worker_name = "supportlab.l1d." + INSTANCE, "supportlab@l1d-" + INSTANCE
    resources = {role: f"{index:064x}" for index, role in enumerate(("network", *ROLES), 1)}
    calls = []
    for tool in ("get_worker_status", "get_queue_status"):
        arguments = {"environment_id": environment}
        result = {"status": "ok", "observed_at": STAMP}
        if tool == "get_worker_status":
            result.update(reachable=True, ping_responded=True, queues_responded=True,
                          queue_subscribed=True, response_state="responding", unregistered_queue_count=0)
        else:
            arguments["queue_name"] = queue
            result.update(reachable=True, queue=queue, depth=0)
        calls.append({"tool": tool, "arguments": arguments, "result": result,
                      "started_at": STAMP, "finished_at": STAMP, "elapsed_seconds": .01,
                      "mcp_container_id": resources["mcp"]})
    return {
        "schema_version": "support-diagnosis-lab-smoke-v1",
        "owner_id": ACCOUNT, "prepared_owner_id": ACCOUNT, "instance_id": INSTANCE,
        "environment_id": environment, "queue": queue, "worker_name": worker_name,
        "no_models": True, "actual_model_calls": False, "human_review_performed": False,
        "formal_quality_evaluation": False, "gold_selected": False,
        "runtime_configuration": {"owner_id": ACCOUNT, "environment_id": environment,
                                  "queue": queue, "worker_name": worker_name},
        "manifest": {"owner_id": ACCOUNT, "instance_id": INSTANCE, "environment_id": environment},
        "resource_ids_before": resources, "resource_ids_after": deepcopy(resources),
        "actual_task": {"task_id": "1a1d8b3d-8bc7-413a-94c7-3a9e217a16ea",
                        "request_id": "1a1d8b3d-8bc7-413a-94c7-3a9e217a16eb",
                        "worker_name": worker_name, "pg_row": {"status": "completed", "worker_id": worker_name}},
        "calls": calls,
    }


def test_complete_prepared_scope_is_accepted_without_mutation(driver):
    value = prepared_scope()
    before = deepcopy(value)
    assert driver.check_prepared_scope(value) is None
    assert value == before


@pytest.mark.parametrize("kind", ["not-prepared", "wrong-database", "wrong-port", "missing-account",
                                    "instance-as-account", "old-schema", "checkpoint-mismatch", "lab-id",
                                    "missing-data-root", "missing-versions", "bad-fingerprint"])
def test_prepared_scope_rejects_wrong_or_incomplete_handoff_before_resources(driver, kind):
    value = prepared_scope()
    if kind == "not-prepared":
        value["schema_version"] = "unfinished-prepare"
    elif kind == "wrong-database":
        value["database"] = "research"
    elif kind == "wrong-port":
        value["port"] = 5432
    elif kind == "missing-account":
        del value["owner_id"]
    elif kind == "instance-as-account":
        value["owner_id"] = INSTANCE
    elif kind == "old-schema":
        value["schema"] = "b07l4d_" + "1" * 32
    elif kind == "checkpoint-mismatch":
        value["checkpoint_schema"] = "public"
    elif kind == "lab-id":
        value["lab_instance_id"] = INSTANCE
    elif kind == "missing-data-root":
        value["data_root"] = ""
    elif kind == "missing-versions":
        value["version_ids"] = []
    else:
        value["index_snapshot_fingerprint"] = "not-a-hash"
    with pytest.raises(ValueError):
        driver.check_prepared_scope(value)


def test_live_packet_binds_account_runtime_and_environment_without_tool_owner_field(driver):
    packet = observation_packet()
    assert all("owner_id" not in call["result"] for call in packet["calls"])
    before = deepcopy(packet)
    assert driver.check_mcp_scope(packet) is None
    assert packet == before


def test_actual_completed_task_row_uses_worker_id_without_invented_worker_name(driver):
    packet = observation_packet()
    row = packet["actual_task"]["pg_row"]
    assert row["worker_id"] == packet["worker_name"] and "worker_name" not in row
    assert driver.check_mcp_scope(packet) is None


@pytest.mark.parametrize("kind", ["runtime-account", "manifest-account", "prepared-account", "runtime-environment",
                                    "manifest-instance", "foreign-tool-environment", "resource-replacement",
                                    "foreign-mcp-container", "missing-worker", "missing-queue", "duplicate-tool",
                                    "worker-error", "queue-unreachable", "task-incomplete", "foreign-task-worker",
                                    "missing-time", "naive-time", "stale-time", "finished-before-start",
                                    "claimed-model", "claimed-review", "claimed-quality"])
def test_live_scope_or_observation_failure_cannot_be_marked_smoke_success(driver, kind):
    packet = observation_packet()
    if kind == "runtime-account":
        packet["runtime_configuration"]["owner_id"] = str(UUID(INSTANCE))
    elif kind == "manifest-account":
        packet["manifest"]["owner_id"] = str(UUID(INSTANCE))
    elif kind == "prepared-account":
        packet["prepared_owner_id"] = str(UUID(INSTANCE))
    elif kind == "runtime-environment":
        packet["runtime_configuration"]["environment_id"] = "foreign-environment"
    elif kind == "manifest-instance":
        packet["manifest"]["instance_id"] = "2" * 32
    elif kind == "foreign-tool-environment":
        packet["calls"][0]["arguments"]["environment_id"] = "foreign-environment"
    elif kind == "resource-replacement":
        packet["resource_ids_after"]["worker"] = "c" * 64
    elif kind == "foreign-mcp-container":
        packet["calls"][0]["mcp_container_id"] = "c" * 64
    elif kind == "missing-worker":
        packet["calls"] = packet["calls"][1:]
    elif kind == "missing-queue":
        packet["calls"] = packet["calls"][:1]
    elif kind == "duplicate-tool":
        packet["calls"][1] = deepcopy(packet["calls"][0])
    elif kind == "worker-error":
        packet["calls"][0]["result"].update(status="error", error_code="probe_timeout")
    elif kind == "queue-unreachable":
        packet["calls"][1]["result"]["reachable"] = False
    elif kind == "task-incomplete":
        packet["actual_task"]["pg_row"]["status"] = "queued"
    elif kind == "foreign-task-worker":
        packet["actual_task"]["pg_row"]["worker_id"] = "supportlab@foreign"
    elif kind == "missing-time":
        del packet["calls"][0]["result"]["observed_at"]
    elif kind == "naive-time":
        packet["calls"][0]["result"]["observed_at"] = "2026-11-30T08:00:00"
    elif kind == "stale-time":
        packet["calls"][0]["result"]["observed_at"] = "2020-01-01T00:00:00+00:00"
    elif kind == "finished-before-start":
        packet["calls"][0]["finished_at"] = "2026-11-30T07:00:00+00:00"
    elif kind == "claimed-model":
        packet["actual_model_calls"] = True
    elif kind == "claimed-review":
        packet["human_review_performed"] = True
    else:
        packet["formal_quality_evaluation"] = True
    with pytest.raises(ValueError):
        driver.check_mcp_scope(packet)


def test_fresh_direct_output_is_created_without_modifying_historical_files(driver, allowed):
    historical = allowed / "historical"
    historical.mkdir()
    marker = historical / "keep.txt"
    marker.write_bytes(b"previous evidence")
    destination = allowed / "new-lab-smoke"
    assert driver.guard_output_directory(destination) == destination.resolve()
    assert destination.is_dir() and list(destination.iterdir()) == []
    assert marker.read_bytes() == b"previous evidence"


@pytest.mark.parametrize("kind", ["existing", "root", "outside", "historical-child"])
def test_invalid_or_existing_output_scope_is_rejected(driver, allowed, kind):
    historical = allowed / "historical"
    historical.mkdir()
    marker = historical / "keep.txt"
    marker.write_bytes(b"saved")
    target = {"existing": historical, "root": allowed,
              "outside": allowed.parent / "outside", "historical-child": historical / "new"}[kind]
    with pytest.raises((ValueError, FileExistsError)):
        driver.guard_output_directory(target)
    assert marker.read_bytes() == b"saved"


def test_default_dry_run_imports_only_standard_library_and_reads_no_prepared_file(driver, tmp_path):
    code = f"""
import builtins, runpy, sys
original = builtins.__import__
forbidden = {{'techresearch', 'sqlalchemy', 'psycopg', 'httpx', 'redis', 'support_diagnosis_lab', 'supportlab_fault_delay_check'}}
def guarded(name, *args, **kwargs):
    if name.split('.')[0] in forbidden:
        raise RuntimeError('dry_run_imported_resource_module')
    return original(name, *args, **kwargs)
builtins.__import__ = guarded
sys.argv = ['support_diagnosis_lab_check.py', '--prepared', 'missing-ownership.json', '--output', 'must-not-exist']
runpy.run_path({str(Path(driver.__file__).resolve())!r}, run_name='__main__')
"""
    process = subprocess.run([sys.executable, "-"], input=code, cwd=tmp_path, capture_output=True,
                             text=True, encoding="utf-8", timeout=15, check=False)
    assert process.returncode == 0, process.stderr
    value = json.loads(process.stdout)
    assert value["status"] == "dry_run_no_resources_created"
    assert value["actual_model_calls"] is False and value["no_models"] is True
    assert value["resources_created"] is False and value["formal_quality_evaluation"] is False
    assert value["human_review_performed"] is False and value["gold_selected"] is False
    assert set(value["planned_tools"]) == {"get_worker_status", "get_queue_status"}
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("image", ["latest", "sha256:abc", "sha256:" + "A" * 64])
def test_invalid_image_is_rejected_before_resource_entry(driver, monkeypatch, image):
    monkeypatch.setattr(driver, "execute", lambda *args: pytest.fail("invalid image reached execute"))
    with pytest.raises(SystemExit) as result:
        driver.main(["--execute", "--prepared", "ownership.json", "--image", image, "--output", "fresh"])
    assert result.value.code == 2


@pytest.mark.parametrize("omitted", ["prepared", "image", "output"])
def test_execute_requires_all_explicit_resource_parameters(driver, monkeypatch, omitted):
    monkeypatch.setattr(driver, "execute", lambda *args: pytest.fail("missing parameter reached execute"))
    pairs = {"prepared": "ownership.json", "image": IMAGE, "output": "fresh"}
    arguments = ["--execute"]
    for name, value in pairs.items():
        if name != omitted:
            arguments.extend(("--" + name, value))
    with pytest.raises(SystemExit) as result:
        driver.main(arguments)
    assert result.value.code == 2


def test_valid_explicit_parameters_are_dispatched_without_implicit_paths(driver, monkeypatch):
    calls = []
    monkeypatch.setattr(driver, "execute", lambda *args: calls.append(args) or 7)
    assert driver.main(["--execute", "--prepared", "ownership.json", "--image", IMAGE, "--output", "fresh"]) == 7
    assert calls == [(Path("ownership.json"), IMAGE, Path("fresh"))]


def test_execute_accepts_actual_preparation_sources_root_before_retained_fact_access(
    driver, allowed, monkeypatch,
):
    """Stop at a declared fact seam, before any real Lab/resource constructor."""
    facts = importlib.import_module("support_runtime_config_v2_check")
    lab_helper = importlib.import_module("support_diagnosis_lab")
    prepared_directory = allowed / "prepared-existing"
    prepared_directory.mkdir()
    sources = prepared_directory / "sources"
    sources.mkdir()
    owned = prepared_scope()
    owned["data_root"] = str(sources)
    ownership_path = prepared_directory / "ownership.json"
    ownership_path.write_text(json.dumps(owned), encoding="utf-8")
    counts = {"versions": 21, "chunks": 7596, "files": 42, "tables": 30}
    acceptance = {
        "schema_version": "support-diagnosis-prepare-v1", "status": "prepared",
        "complete": True, "no_models": True, "actual_model_calls": False,
        "owner_id": ACCOUNT, "physical_instance_id": owned["physical_instance_id"],
        "target_schema": owned["schema"], "target_data_root": str(sources),
        "source": {"owner_id": ACCOUNT,
                   "corpus_snapshot_fingerprint": owned["corpus_snapshot_fingerprint"],
                   "index_snapshot_fingerprint": owned["index_snapshot_fingerprint"],
                   "counts": {name: counts[name] for name in ("versions", "chunks", "files")}},
        "target": {"owner_id": ACCOUNT, "physical_instance_id": owned["physical_instance_id"],
                   "schema": owned["schema"], "counts": counts,
                   "corpus_snapshot_fingerprint": owned["corpus_snapshot_fingerprint"],
                   "index_snapshot_fingerprint": owned["index_snapshot_fingerprint"]},
        "checkpoint": {"schema_version": "support-diagnosis-checkpoint-v1",
                       "schema": owned["schema"], "table_count": 30},
        "counts": counts,
    }
    (prepared_directory / "acceptance.json").write_text(json.dumps(acceptance), encoding="utf-8")
    visited = []
    read_json = facts.read_json

    class ReachedRetainedFacts(RuntimeError):
        pass

    def read_selected(path):
        if Path(path) == facts.OWNERSHIP:
            visited.append(Path(path))
            raise ReachedRetainedFacts("explicit fixture stops before resources")
        return read_json(path)

    monkeypatch.setattr(facts, "read_json", read_selected)
    monkeypatch.setattr(lab_helper, "make_diagnosis_lab",
                        lambda *args, **kwargs: pytest.fail("preflight fixture created a Lab"))
    output = allowed / "new-lab-preflight"
    assert driver.execute(ownership_path, IMAGE, output) == 1
    assert visited == [facts.OWNERSHIP], "actual sources root was rejected before the retained facts seam"
    saved = json.loads((output / "acceptance.json").read_text(encoding="utf-8"))
    assert saved["failure"]["error_type"] == "ReachedRetainedFacts"
    assert saved["resources_creation_attempted"] is False and saved["resources_created"] is False
