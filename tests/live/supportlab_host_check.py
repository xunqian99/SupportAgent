"""L3a assertion stage: actual host-only registration and fresh Docker checks.

These assertions precede the owned-resource driver. CLI output is compared with
direct observations of the exact seven newly owned resources. No model, fault
scenario dictionary or injected Docker adapter supplies the underlying facts.
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path

import supportlab_mcp_check as l2

L2_DRIVER_SHA256 = "ad6082b0198b7fcd748b480f2b8848d3a17ae30e14625884785cb1ab827c5e0e"
ROLES = ("api", "mcp", "worker", "redis", "postgres", "downstream")
OWNER_LABEL = "techresearch.acceptance_owner"
ROLE_LABEL = "techresearch.acceptance_role"
PROJECT_LABEL = "com.docker.compose.project"
MANIFEST_SCHEMA = "supportlab-control-manifest-v1"
INSPECTION_SCHEMA = "supportlab-control-inspection-v1"
L3_MODULE_PATHS = {
    "techresearch.supportlab_manifest": "src/techresearch/supportlab_manifest.py",
    "techresearch.supportlab_control_files": "src/techresearch/supportlab_control_files.py",
    "techresearch.supportlab_host": "src/techresearch/supportlab_host.py",
    "techresearch.cli": "src/techresearch/cli.py",
}


def _id(value):
    assert type(value) is str and re.fullmatch(r"[0-9a-f]{64}", value)
    return value


def _stamp(value):
    assert type(value) is str
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    assert parsed.utcoffset() == timedelta(0)
    return parsed.astimezone(UTC)


def _public(value, secrets):
    raw = json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf-8")
    text = raw.decode("utf-8")
    assert len(raw) <= 1024 * 1024
    assert all(type(secret) is str and len(secret) >= 24 and secret not in text for secret in secrets)
    assert not any(marker in text.casefold() for marker in (
        "postgresql://", "postgresql+psycopg://", "redis://", "traceback", "dashscope_api_key",
        "supportlab_mcp_token", "supportlab_control_token", '"env"', '"args"', '"mounts"',
    ))
    return raw


def assert_independent_cli_receipt(receipt, *, action, exit_code, driver_pid, secrets):
    assert receipt["action"] == action and receipt["exit_code"] == exit_code
    assert type(receipt["spawn_pid"]) is int and receipt["spawn_pid"] > 0 and receipt["spawn_pid"] != driver_pid
    assert re.fullmatch(r"[0-9a-f]{32}", receipt["invocation_id"])
    assert receipt["module"] == "techresearch.cli" and receipt["command"] == "support-lab-host"
    assert Path(receipt["executable"]).is_absolute()
    assert _stamp(receipt["finished_at"]) >= _stamp(receipt["started_at"])
    assert type(receipt["stdout_bytes"]) is int and 0 <= receipt["stdout_bytes"] <= 1024 * 1024
    assert type(receipt["stderr_bytes"]) is int and 0 <= receipt["stderr_bytes"] <= 8192
    _id(receipt["stdout_sha256"])
    _id(receipt["stderr_sha256"])
    assert receipt["stderr_safe"] is True
    if exit_code == 0:
        assert type(receipt["stdout_json"]) is dict
    else:
        assert receipt["stdout_json"] is None and receipt["stdout_bytes"] == 0 and receipt["stderr_bytes"] > 0
    _public(receipt, secrets)


def assert_registered_manifest(manifest, direct, *, instance_id, project, environment_id, owner_id,
                               queue, worker_name, resources, receipt, secrets):
    assert set(manifest) == {
        "schema_version", "instance_id", "project", "environment_id", "owner_id", "queue", "worker_name",
        "daemon_id", "network_id", "created_at", "resources",
    }
    assert manifest["schema_version"] == MANIFEST_SCHEMA and manifest["instance_id"] == instance_id
    assert manifest["project"] == project and manifest["environment_id"] == environment_id
    assert manifest["owner_id"] == owner_id and manifest["queue"] == queue and manifest["worker_name"] == worker_name
    assert manifest["daemon_id"] == direct["daemon_id"]
    assert manifest["network_id"] == resources["network"] == direct["network"]["network_id"]
    assert set(manifest["resources"]) == set(ROLES) and set(direct["resources"]) == set(ROLES)
    assert set(direct["network"]["member_ids"]) == {resources[role] for role in ROLES}
    assert direct["network"]["labels"] == {
        OWNER_LABEL: instance_id, PROJECT_LABEL: project, ROLE_LABEL: "network",
    }
    assert _stamp(receipt["started_at"]) - timedelta(seconds=2) <= _stamp(manifest["created_at"]) <= _stamp(receipt["finished_at"])
    for role in ROLES:
        expected, actual = manifest["resources"][role], direct["resources"][role]
        assert set(expected) == {"container_id", "image_id"}
        assert _id(expected["container_id"]) == resources[role] == actual["container_id"]
        assert re.fullmatch(r"sha256:[0-9a-f]{64}", expected["image_id"]) and expected["image_id"] == actual["image_id"]
        assert actual["running"] is True and actual["status"] == "running"
        assert actual["labels"] == {OWNER_LABEL: instance_id, PROJECT_LABEL: project, ROLE_LABEL: role}
        assert actual["network_ids"] == [manifest["network_id"]]
    assert len({manifest["network_id"], *(item["container_id"] for item in manifest["resources"].values())}) == 7
    _public(manifest, secrets)


def assert_readonly_cli_did_not_change_resources(before, after):
    assert before == after
    assert set(before["resources"]) == set(ROLES)
    for role in ROLES:
        assert type(before["resources"][role]["running"]) is bool
        _stamp(before["resources"][role]["started_at"])


def assert_observation_matches_actual(observation, direct, manifest, receipt, *, secrets):
    assert set(observation) == {"schema_version", "observed_at", "instance_id", "daemon_id", "network", "resources"}
    assert observation["schema_version"] == INSPECTION_SCHEMA
    assert observation["instance_id"] == manifest["instance_id"] and observation["daemon_id"] == direct["daemon_id"] == manifest["daemon_id"]
    assert _stamp(receipt["started_at"]) - timedelta(seconds=2) <= _stamp(observation["observed_at"]) <= _stamp(receipt["finished_at"])
    assert observation["network"] == {key: direct["network"][key] for key in ("network_id", "name", "member_ids")}
    assert set(observation["resources"]) == set(ROLES)
    for role in ROLES:
        expected = {key: direct["resources"][role][key] for key in ("container_id", "image_id", "running", "status")}
        assert observation["resources"][role] == expected
        assert expected["container_id"] == manifest["resources"][role]["container_id"]
        assert expected["image_id"] == manifest["resources"][role]["image_id"]
    _public(observation, secrets)


def assert_fresh_worker_checks(healthy, stopped, recovered, *, worker_id, receipts):
    assert len(receipts) == 3 and len({item["invocation_id"] for item in receipts}) == 3
    for observation in (healthy, stopped, recovered):
        assert observation["resources"]["worker"]["container_id"] == worker_id
    assert healthy["resources"]["worker"]["running"] is True
    assert stopped["resources"]["worker"]["running"] is False and stopped["resources"]["worker"]["status"] == "exited"
    assert recovered["resources"]["worker"]["running"] is True and recovered["resources"]["worker"]["status"] == "running"
    for role in set(ROLES) - {"worker"}:
        assert healthy["resources"][role] == stopped["resources"][role] == recovered["resources"][role]


def assert_manifest_bytes_preserved(before, after, manifest):
    assert type(before) is bytes and before == after
    assert json.loads(before) == manifest
    assert len(before) <= 65536


def assert_tampered_image_is_rejected(original, tampered, receipt, before, after):
    assert set(tampered) == set(original)
    assert {key: value for key, value in tampered.items() if key != "resources"} == {
        key: value for key, value in original.items() if key != "resources"
    }
    assert set(tampered["resources"]) == set(ROLES)
    for role in ROLES:
        expected = dict(original["resources"][role])
        if role == "worker":
            assert re.fullmatch(r"sha256:[0-9a-f]{64}", tampered["resources"][role]["image_id"])
            assert tampered["resources"][role]["image_id"] != expected["image_id"]
            expected["image_id"] = tampered["resources"][role]["image_id"]
        assert tampered["resources"][role] == expected
    assert receipt["exit_code"] == 2 and receipt["stdout_json"] is None
    assert_readonly_cli_did_not_change_resources(before, after)


def assert_actual_tasks_before_and_after(initial, recovered, *, worker_name):
    assert initial["task_id"] != recovered["task_id"] and initial["request_id"] != recovered["request_id"]
    for case in (initial, recovered):
        l2.l1.assert_successful_task(
            case["http_status"], case["http_body"], case["pg_row"], case["logs"],
            task_id=case["task_id"], request_id=case["request_id"], text=case["text"], worker_name=worker_name,
        )


def assert_host_source_proof(proof, expected_hashes, *, project_root):
    assert set(proof["modules"]) == set(L3_MODULE_PATHS)
    assert set(proof["hashes"]) == set(L3_MODULE_PATHS)
    assert Path(proof["executable"]).is_absolute() and type(proof["process_id"]) is int and proof["process_id"] > 0
    for name, relative in L3_MODULE_PATHS.items():
        assert Path(proof["modules"][name]).resolve() == (project_root / relative).resolve()
        assert _id(proof["hashes"][name]) == expected_hashes[name]


def assert_exact_seven_resources_cleaned(cleanup, resources):
    l2.assert_all_seven_owned_resources_cleaned(cleanup, resources)


# The resource driver below was added only after the assertion-stage snapshot
# above was written exclusively and its SHA256 recorded.
ASSERTION_SNAPSHOT_SHA256 = "b45990ae72d6567ad219904ea55c42da6c94a9e86aa1242a521dbe488be05cbd"
PROJECT_ROOT = l2.PROJECT_ROOT
ASSERTION_SNAPSHOT = PROJECT_ROOT / "artifacts/support-agent/S6/B07-L3a-live-assertions.py"
HOST_SOURCE_PROGRAM = r'''
import hashlib,importlib,json,os,sys
from pathlib import Path
names=json.loads(sys.argv[1])
modules={name:importlib.import_module(name) for name in names}
print(json.dumps({
 "executable":sys.executable,"process_id":os.getpid(),
 "modules":{name:module.__file__ for name,module in modules.items()},
 "hashes":{name:hashlib.sha256(Path(module.__file__).read_bytes()).hexdigest() for name,module in modules.items()},
}))
'''


def frozen_assertion_proof():
    import ast

    original_bytes = ASSERTION_SNAPSHOT.read_bytes()
    if sha256(original_bytes).hexdigest() != ASSERTION_SNAPSHOT_SHA256:
        raise l2.l1.LiveCheckBlocked("host_assertion_snapshot_hash_mismatch")
    if sha256(Path(l2.__file__).read_bytes()).hexdigest() != L2_DRIVER_SHA256:
        raise l2.l1.LiveCheckBlocked("l2_fixture_driver_hash_mismatch")
    original, current = ast.parse(original_bytes), ast.parse(Path(__file__).read_bytes())
    old_functions = {node.name: node for node in original.body if isinstance(node, ast.FunctionDef)}
    new_functions = {node.name: node for node in current.body if isinstance(node, ast.FunctionDef)}
    hashes = {}
    for name, node in old_functions.items():
        before = ast.dump(node, include_attributes=False)
        if name not in new_functions or before != ast.dump(new_functions[name], include_attributes=False):
            raise l2.l1.LiveCheckBlocked("host_frozen_assertion_ast_changed")
        hashes[name] = sha256(before.encode("utf-8")).hexdigest()
    old_assignments = {ast.dump(node, include_attributes=False) for node in original.body if isinstance(node, ast.Assign)}
    new_assignments = {ast.dump(node, include_attributes=False) for node in current.body if isinstance(node, ast.Assign)}
    if not old_assignments <= new_assignments:
        raise l2.l1.LiveCheckBlocked("host_frozen_assertion_constants_changed")
    assert sum(name.startswith("assert_") for name in hashes) == 10
    return {
        "snapshot_sha256": ASSERTION_SNAPSHOT_SHA256, "function_ast_sha256": hashes,
        "assertion_functions": 10, "helper_functions": 3, "all_original_function_asts_unchanged": True,
        "l2_driver_sha256": L2_DRIVER_SHA256, "l2": l2.frozen_assertion_proof(),
    }


class OwnedHostCheck(l2.OwnedMCPCheck):
    def __init__(self, output, *, image_id):
        import os

        super().__init__(output, image_id=image_id)
        self.control_root = self.output / "host-control"
        self.host_hashes = {name: sha256((PROJECT_ROOT / relative).read_bytes()).hexdigest()
                            for name, relative in L3_MODULE_PATHS.items()}
        self.host_driver_hash = sha256(Path(__file__).read_bytes()).hexdigest()
        self.driver_process_id = os.getpid()
        self.receipts = []
        self.record.update({
            "stage_scope": "B07-L3a_actual_host_registration_and_readonly_checks",
            "real_host_cli": False, "real_mcp_transport": False,
            "quality_scope": "resource identity and fresh host sampling only; no F00-F04 diagnosis claim",
        })

    @staticmethod
    def _selected_labels(labels):
        return {key: (labels or {}).get(key) for key in (OWNER_LABEL, ROLE_LABEL, PROJECT_LABEL)}

    @classmethod
    def _white_inspection(cls, value):
        if "Config" in value and "HostConfig" in value and "Id" in value:
            state = value.get("State", {})
            return {
                "container_id": value["Id"], "image_id": value.get("Image"),
                "labels": cls._selected_labels(value.get("Config", {}).get("Labels")),
                "state": {key: state.get(key) for key in ("Status", "Running", "Paused", "Restarting", "Dead", "StartedAt")},
                "network_ids": sorted(item.get("NetworkID", "") for item in
                                      value.get("NetworkSettings", {}).get("Networks", {}).values()),
            }
        if "Containers" in value and "Id" in value and "Name" in value:
            return {
                "network_id": value["Id"], "name": value["Name"],
                "labels": cls._selected_labels(value.get("Labels")),
                "member_ids": sorted((value.get("Containers") or {}).keys()),
            }
        excluded = {"Env", "Args", "Mounts", "config", "Config", "Cmd", "redacted_text", "stderr", "stdout"}
        return {key: cls._white_value(item) for key, item in value.items() if key not in excluded}

    @classmethod
    def _white_value(cls, value):
        if isinstance(value, dict):
            return cls._white_inspection(value)
        if isinstance(value, (tuple, list)):
            return [cls._white_value(item) for item in value]
        return value

    def save(self, name, value):
        # Parent fixture assertions still consume actual in-memory inspections.
        # Only selected facts are persisted by this L3a driver.
        return super().save(name, self._white_value(value))

    def progress(self, stage):
        self.stage = stage
        event = {"observed_at": datetime.now(UTC).isoformat(), "stage": stage}
        with (self.output / "progress.jsonl").open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(event) + "\n")
        print("L3a stage: " + stage, flush=True)

    def snapshot_sources(self):
        super().snapshot_sources()
        self.save("l3a-assertion-proof.json", frozen_assertion_proof())
        self.save("l3a-source-hashes.json", {"modules": self.host_hashes, "driver": self.host_driver_hash})
        target = self.output / "source/l3a"
        target.mkdir()
        for name, relative in L3_MODULE_PATHS.items():
            destination = target / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes((PROJECT_ROOT / relative).read_bytes())
            assert sha256(destination.read_bytes()).hexdigest() == self.host_hashes[name]
        (self.output / "source/driver-l3a.py").write_bytes(Path(__file__).read_bytes())
        (self.output / "source/assertions-l3a-first.py").write_bytes(ASSERTION_SNAPSHOT.read_bytes())

    @staticmethod
    def child_environment():
        import os

        environment = dict(os.environ)
        for name in ("DASHSCOPE_API_KEY", "TAVILY_API_KEY", "GITHUB_PERSONAL_ACCESS_TOKEN",
                     "LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY"):
            environment[name] = ""
        environment.update(PYTHONUTF8="1", PYTHONUNBUFFERED="1", PYTHONDONTWRITEBYTECODE="1")
        return environment

    def host_source_proof(self, label):
        import subprocess
        import sys

        result = subprocess.run(
            [sys.executable, "-X", "utf8", "-c", HOST_SOURCE_PROGRAM, json.dumps(sorted(L3_MODULE_PATHS))],
            cwd=PROJECT_ROOT, env=self.child_environment(), capture_output=True, timeout=20,
            creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
        )
        assert result.returncode == 0
        assert len(result.stdout) <= 65536 and len(result.stderr) <= 8192
        assert not any(secret.encode() in result.stdout + result.stderr for secret in self.secret_values)
        proof = json.loads(result.stdout)
        assert_host_source_proof(proof, self.host_hashes, project_root=PROJECT_ROOT)
        self.save("host-source-proof-" + label + ".json", proof)
        return proof

    def direct_facts(self):
        daemon_result = self.docker("info", "--format", "{{json .ID}}")
        daemon = json.loads(daemon_result.stdout)
        assert type(daemon) is str and 0 < len(daemon) <= 128
        network = self.inspect("network")
        containers = {}
        for role in ROLES:
            inspection = self.inspect(role)
            state = inspection["State"]
            containers[role] = {
                "container_id": inspection["Id"], "image_id": inspection["Image"],
                "running": state["Running"], "status": state["Status"], "started_at": state["StartedAt"],
                "labels": self._selected_labels(inspection["Config"]["Labels"]),
                "network_ids": sorted(item["NetworkID"] for item in inspection["NetworkSettings"]["Networks"].values()),
            }
        return {
            "daemon_id": daemon, "resources": containers,
            "network": {"network_id": network["Id"], "name": network["Name"],
                        "labels": self._selected_labels(network.get("Labels")),
                        "member_ids": sorted((network.get("Containers") or {}).keys())},
        }

    def cli(self, action, *, control_root=None, expected_exit=0):
        import subprocess
        import sys
        from uuid import UUID, uuid4

        root = self.control_root if control_root is None else control_root
        arguments = [sys.executable, "-X", "utf8", "-m", "techresearch.cli", "support-lab-host", action,
                     "--instance-id", self.owner, "--control-root", str(root)]
        if action == "register":
            arguments.extend(("--project", self.project, "--environment-id", self.environment_id,
                              "--owner-id", str(UUID(self.owner)), "--queue", self.queue,
                              "--worker-name", self.worker_name, "--network-id", self.resources["network"]))
            for role in ROLES:
                arguments.extend(("--" + role + "-id", self.resources[role]))
        start = datetime.now(UTC).isoformat()
        process = subprocess.Popen(
            arguments, cwd=PROJECT_ROOT, env=self.child_environment(), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
        )
        try:
            stdout, stderr = process.communicate(timeout=65)
        except BaseException:
            process.kill()
            process.communicate()
            raise
        safe_error = b"Traceback" not in stderr and not any(secret.encode() in stderr for secret in self.secret_values)
        try:
            value = json.loads(stdout) if stdout else None
        except (ValueError, UnicodeError):
            value = None
        receipt = {
            "invocation_id": uuid4().hex, "spawn_pid": process.pid, "executable": sys.executable,
            "module": "techresearch.cli", "command": "support-lab-host", "action": action,
            "exit_code": process.returncode, "started_at": start, "finished_at": datetime.now(UTC).isoformat(),
            "stdout_bytes": len(stdout), "stdout_sha256": sha256(stdout).hexdigest(), "stdout_json": value,
            "stderr_bytes": len(stderr), "stderr_sha256": sha256(stderr).hexdigest(), "stderr_safe": safe_error,
        }
        # Persist only receipt metadata and JSON which passes the public-output
        # check. Raw stderr and raw inspection payloads are never written.
        try:
            _public(receipt, self.secret_values)
        except AssertionError:
            self.save("unsafe-cli-output-metadata.json", {key: value for key, value in receipt.items() if key != "stdout_json"})
            raise
        self.receipts.append(receipt)
        self.save("cli/" + str(len(self.receipts)).zfill(2) + "-" + action + ".json", receipt)
        assert_independent_cli_receipt(receipt, action=action, exit_code=expected_exit,
                                       driver_pid=self.driver_process_id, secrets=self.secret_values)
        self.record["real_host_cli"] = True
        return receipt

    def actual_task(self, name):
        from uuid import uuid4

        request_id, text = str(uuid4()), "L3a实际任务 " + name + " Straße 中文 😀"
        response = self.client.post("/tasks", json={"request_id": request_id, "text": text})
        task_id = l2.l1.assert_http_admission(response.status_code, response.json(), request_id=request_id, text=text)
        result = self.completed(task_id, request_id, text)
        case = {"task_id": task_id, "request_id": request_id, "text": text, **result}
        self.save("tasks/" + name + ".json", {"admission": response.json(), **case})
        self.record["cases"]["substrate_" + name] = {"passed": True, "task_id": task_id, "request_id": request_id}
        return case

    def check_once(self, manifest, label, *, control_root=None, expected_exit=0):
        before = self.direct_facts()
        receipt = self.cli("check", control_root=control_root, expected_exit=expected_exit)
        after = self.direct_facts()
        assert_readonly_cli_did_not_change_resources(before, after)
        if expected_exit == 0:
            assert_observation_matches_actual(receipt["stdout_json"], after, manifest, receipt, secrets=self.secret_values)
        self.save("checks/" + label + ".json", {"before": before, "after": after, "receipt": receipt})
        return receipt, before, after

    def host_acceptance(self):
        from uuid import UUID

        self.progress("independent_cli_register_actual_six_running_resources")
        before = self.direct_facts()
        receipt = self.cli("register")
        after = self.direct_facts()
        assert_readonly_cli_did_not_change_resources(before, after)
        manifest = receipt["stdout_json"]
        assert_registered_manifest(
            manifest, after, instance_id=self.owner, project=self.project, environment_id=self.environment_id,
            owner_id=str(UUID(self.owner)), queue=self.queue, worker_name=self.worker_name,
            resources=self.resources, receipt=receipt, secrets=self.secret_values,
        )
        manifest_path = self.control_root / self.owner / "manifest.json"
        registered_bytes = manifest_path.read_bytes()
        assert json.loads(registered_bytes) == manifest
        self.save("actual-registration.json", {"before": before, "after": after, "receipt": receipt,
                                                "manifest_sha256": sha256(registered_bytes).hexdigest()})
        self.record["cases"]["actual_host_registration"] = {"passed": True, "full_resource_ids": 7}

        self.progress("new_cli_process_checks_actual_running_topology")
        healthy, _, _ = self.check_once(manifest, "healthy")
        self.progress("driver_owned_stop_then_new_cli_checks_actual_exited_worker")
        self.wait("queue_idle_before_l3a_worker_sampling", self.queue_idle)
        self.control("worker", "stop")
        stopped, _, _ = self.check_once(manifest, "worker-stopped")
        self.progress("driver_restores_original_worker_then_new_cli_checks_running")
        self.control("worker", "start")
        self.worker_ready_and_proof()
        recovered, _, _ = self.check_once(manifest, "worker-restored")
        assert_fresh_worker_checks(healthy["stdout_json"], stopped["stdout_json"], recovered["stdout_json"],
                                  worker_id=self.resources["worker"], receipts=[healthy, stopped, recovered])
        assert_manifest_bytes_preserved(registered_bytes, manifest_path.read_bytes(), manifest)
        self.record["cases"]["fresh_host_checks_running_exited_running"] = {
            "passed": True, "driver_only_stop_start": True, "product_fault_commands_implemented": False,
            "manifest_sha256_unchanged": sha256(registered_bytes).hexdigest(),
        }

        self.progress("tampered_image_rejected_by_new_cli_without_resource_changes")
        tampered = json.loads(registered_bytes)
        old_image = tampered["resources"]["worker"]["image_id"]
        tampered["resources"]["worker"]["image_id"] = "sha256:" + ("0" * 64 if old_image != "sha256:" + "0" * 64 else "1" * 64)
        alternate_root = self.output / "tampered-host-control"
        folder = alternate_root / self.owner
        folder.mkdir(parents=True, exist_ok=False)
        with (folder / "manifest.json").open("x", encoding="utf-8") as stream:
            json.dump(tampered, stream, ensure_ascii=False)
            stream.write("\n")
        rejected, before, after = self.check_once(manifest, "tampered-image-rejected", control_root=alternate_root, expected_exit=2)
        assert_tampered_image_is_rejected(manifest, tampered, rejected, before, after)
        assert_manifest_bytes_preserved(registered_bytes, manifest_path.read_bytes(), manifest)
        self.record["cases"]["tampered_image_refused_without_mutation"] = {"passed": True, "cli_exit": 2}

    def collect_diagnostics(self):
        # Keep only white facts and raw diagnostic stream hashes. A Docker log
        # may contain arbitrary library diagnostics; it is not copied verbatim.
        for role in ROLES:
            if role not in self.resources:
                continue
            try:
                self.save("final/" + role + "-identity.json", self.inspect(role))
                result = self.docker("container", "logs", "--timestamps", self.resources[role], check=False)
                self.save("final/" + role + "-log-metadata.json", {
                    "returncode": result.returncode, "stdout_bytes": len(result.stdout),
                    "stdout_sha256": sha256(result.stdout).hexdigest(), "stderr_bytes": len(result.stderr),
                    "stderr_sha256": sha256(result.stderr).hexdigest(),
                })
            except Exception as exc:
                self.record.setdefault("diagnostic_errors", []).append({"role": role, "error_type": type(exc).__name__})

    def run(self):
        try:
            self.snapshot_sources()
            self.host_source_proof("initial")
            self.image_lock_proof()
            self.prepare_services()
            initial = self.actual_task("before-host-checks")
            self.host_acceptance()
            restored = self.actual_task("after-host-checks")
            assert_actual_tasks_before_and_after(initial, restored, worker_name=self.worker_name)
            self.host_source_proof("final")
            for name, relative in L3_MODULE_PATHS.items():
                assert sha256((PROJECT_ROOT / relative).read_bytes()).hexdigest() == self.host_hashes[name]
            self.record["status"] = "passed_actual_l3a_host_registration_and_checks"
        except BaseException as exc:
            self.record["status"] = "blocked_precondition" if isinstance(exc, l2.l1.LiveCheckBlocked) else "failed"
            self.record["failure"] = {"stage": self.stage, "error_type": type(exc).__name__}
            if isinstance(exc, l2.l1.LiveCheckBlocked):
                self.record["failure"]["code"] = str(exc)
            if isinstance(exc, AssertionError):
                trace, locations = exc.__traceback__, []
                while trace is not None:
                    if Path(trace.tb_frame.f_code.co_filename).resolve() in {Path(__file__).resolve(), Path(l2.__file__).resolve(), Path(l2.l1.__file__).resolve()}:
                        locations.append({"file": Path(trace.tb_frame.f_code.co_filename).name,
                                          "function": trace.tb_frame.f_code.co_name, "line": trace.tb_lineno})
                    trace = trace.tb_next
                self.record["failure"]["assertion_locations"] = locations
        finally:
            self.collect_diagnostics()
            self.cleanup()
            if self.record["status"] == "passed_actual_l3a_host_registration_and_checks":
                try:
                    assert_exact_seven_resources_cleaned(self.record["cleanup"], self.resources)
                except AssertionError:
                    self.record["status"] = "failed_cleanup"
            self.record["finished_at"] = datetime.now(UTC).isoformat()
            self.save("acceptance.json", self.record)
            checksums = {path.relative_to(self.output).as_posix(): sha256(path.read_bytes()).hexdigest()
                         for path in sorted(self.output.rglob("*")) if path.is_file() and path.name != "checksums.json"}
            self.save("checksums.json", checksums)
        print(json.dumps({"status": self.record["status"], "output": str(self.output),
                          "cleanup_verified": self.record["cleanup"]["all_owned_resources_absent"]}), flush=True)
        return 0 if self.record["status"] == "passed_actual_l3a_host_registration_and_checks" else 1


def main():
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute", action="store_true", help="Create only new exact-owned lab resources for real host CLI acceptance")
    parser.add_argument("--output", type=Path, help="Fresh directory strictly within artifacts/support-agent/S6")
    parser.add_argument("--image", default=l2.l1.APP_IMAGE, help="Existing immutable Linux application image ID")
    args = parser.parse_args()
    if re.fullmatch(r"sha256:[0-9a-f]{64}", args.image) is None:
        parser.error("--image must be a full immutable sha256 image ID")
    proof = frozen_assertion_proof()
    if not args.execute:
        print(json.dumps({"status": "dry_run_no_resources_created", "assertions": proof,
                          "planned_resources": ["network", *ROLES], "actual_host_commands": ["register", "check"],
                          "agent_database_access": False, "real_model_calls": False,
                          "product_fault_commands": "not implemented by L3a",
                          "required_execution": "--execute --output <fresh S6 artifact directory>"}, ensure_ascii=False, indent=2))
        return 0
    if args.output is None:
        parser.error("--execute requires a fresh --output directory")
    output, allowed = args.output.resolve(), (PROJECT_ROOT / "artifacts/support-agent/S6").resolve()
    if output == allowed or not output.is_relative_to(allowed) or output.exists():
        parser.error("--output must be a new directory strictly within artifacts/support-agent/S6")
    output.mkdir(parents=True, exist_ok=False)
    try:
        driver = OwnedHostCheck(output, image_id=args.image)
    except Exception as exc:
        with (output / "acceptance.json").open("x", encoding="utf-8") as stream:
            json.dump({"status": "blocked_precondition", "stage": "driver_initialization",
                       "error_type": type(exc).__name__, "resources_created": False}, stream)
            stream.write("\n")
        return 1
    return driver.run()


if __name__ == "__main__":
    raise SystemExit(main())
