"""New Lab subtype wiring uses synthetic adapters and real frozen assertions.

No parent resource constructor, Docker, database or model is invoked. The
registration/binding test supplies temporary files and declared observations;
it proves account wiring, not actual Lab existence or account authorization.
"""

from __future__ import annotations

import importlib
import json
import sys
from copy import deepcopy
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest

from .test_s6_diagnosis_lab_binding import ACCOUNT, INSTANCE, ROLES

IMAGE = "sha256:" + "a" * 64


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()


@pytest.fixture
def runtime(monkeypatch):
    project = Path(__file__).resolve().parents[2]
    monkeypatch.syspath_prepend(str(project / "tests/live"))
    module = importlib.import_module("support_diagnosis_lab")
    bound = importlib.import_module("supportlab_fault_delay_check")
    return SimpleNamespace(module=module, bound=bound)


@pytest.fixture
def lab(runtime, tmp_path, monkeypatch):
    def parent(self, output, *, image_id):
        self.output, self.image_id = Path(output), image_id
        self.owner = INSTANCE
        self.project = "supportlab-l1d-" + INSTANCE[:12]
        self.environment_id = "supportlab-l2-" + INSTANCE
        self.hosts = {role: self.project + "-" + role for role in ROLES}
        self.queue, self.worker_name = "supportlab.l1d." + INSTANCE, "supportlab@l1d-" + INSTANCE
        self.resources = {role: f"{index:064x}" for index, role in enumerate(("network", *ROLES), 1)}
        self.control_root, self.runtime_directory = self.output / "host-control", self.output / "runtime-delay"
        self.runtime_directory.mkdir()
        self.secret_values = ["fixture-probe-password-long-enough", "fixture-mcp-token-long-enough",
                              "fixture-writer-password-long-enough"]
        self.probe_password, self.mcp_token, self.password = self.secret_values
        self.bound, self.old_prefix, self.prefix_mtimes = False, {}, {}
        self.record, self.calls = {}, []

    monkeypatch.setattr(runtime.bound.BoundDelayCheck, "__init__", parent)
    return runtime.module.make_diagnosis_lab(tmp_path, image_id=IMAGE, agent_owner_id=ACCOUNT)


def test_factory_preserves_random_instance_and_explicit_account_and_inherits_real_bound_driver(runtime, lab):
    assert isinstance(lab, runtime.bound.BoundDelayCheck)
    assert lab.owner == INSTANCE and lab.agent_owner_id == ACCOUNT
    assert str(UUID(lab.owner)) != lab.agent_owner_id
    assert lab.queue.endswith(INSTANCE) and lab.worker_name.endswith(INSTANCE)


def test_invalid_account_is_rejected_before_parent_constructor(runtime, tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(runtime.bound.BoundDelayCheck, "__init__", lambda *args, **kwargs: calls.append(True))
    with pytest.raises(ValueError):
        runtime.module.make_diagnosis_lab(tmp_path, image_id=IMAGE, agent_owner_id=INSTANCE)
    assert calls == [] and list(tmp_path.iterdir()) == []


def test_subtype_mcp_environment_uses_the_independent_account_helper(runtime, lab, monkeypatch):
    sentinel, calls = {"fixture-only": "helper-result"}, []

    def helper(selected):
        calls.append(selected)
        return sentinel

    monkeypatch.setattr(runtime.module, "diagnosis_mcp_environment", helper)
    assert lab.mcp_environment() is sentinel
    assert calls == [lab]


def test_subtype_mcp_account_is_not_derived_from_container_instance(lab):
    environment = lab.mcp_environment()
    assert environment["SUPPORTLAB_OWNER_ID"] == ACCOUNT
    assert environment["SUPPORTLAB_ENVIRONMENT_ID"] == "supportlab-l2-" + INSTANCE


def observed_probe_config(lab):
    return {
        "environment_id": lab.environment_id, "owner_id": ACCOUNT,
        "api_url": "http://" + lab.hosts["api"] + ":8000/health",
        "broker_probe_url": "redis://" + lab.hosts["redis"] + ":6379/0",
        "database_probe_url": "postgresql://supportlab_probe:redacted-present@" + lab.hosts["postgres"] + ":5432/supportlab",
        "dependency_url": "http://" + lab.hosts["downstream"] + ":8000/probe",
        "queue": lab.queue, "worker_name": lab.worker_name, "log_dir": "/app/l1d-logs",
        "network_timeout_seconds": 1, "probe_timeout_seconds": 5,
        "allowed_hosts": ["127.0.0.1", "127.0.0.1:*", lab.hosts["mcp"], lab.hosts["mcp"] + ":*"],
    }


def test_actual_probe_configuration_accepts_independent_account_without_mutation(runtime, lab):
    observed = observed_probe_config(lab)
    before = deepcopy(observed)
    assert runtime.module.assert_diagnosis_probe_configuration(lab, observed) is None
    assert observed == before


@pytest.mark.parametrize("kind", ["instance-as-account", "wrong-environment", "writer-role", "wrong-host", "unknown-field"])
def test_actual_probe_configuration_rejects_account_or_runtime_scope_mismatch(runtime, lab, kind):
    observed = observed_probe_config(lab)
    if kind == "instance-as-account":
        observed["owner_id"] = str(UUID(INSTANCE))
    elif kind == "wrong-environment":
        observed["environment_id"] = "other-environment"
    elif kind == "writer-role":
        observed["database_probe_url"] = observed["database_probe_url"].replace("supportlab_probe:", "supportlab:")
    elif kind == "wrong-host":
        observed["api_url"] = "http://unregistered.invalid:8000/health"
    else:
        observed["control_root"] = "private-controller"
    with pytest.raises((ValueError, AssertionError)):
        runtime.module.assert_diagnosis_probe_configuration(lab, observed)


def test_subtype_runtime_proof_validates_actual_account_and_retains_physical_isolation_delegates(
    runtime, lab, tmp_path, monkeypatch,
):
    """Only the owner-configuration branch is under test, not Docker/source proof."""
    l2 = runtime.bound.faults.l3a.l2
    lab.source, lab.logs_dir = tmp_path / "source-mount", tmp_path / "service-logs"
    lab.source.mkdir()
    lab.logs_dir.mkdir()
    (lab.output / "source").mkdir()
    (lab.output / "source/driver-l2.py").write_bytes(b"explicit source-proof seam fixture")
    lab.l2_hashes, lab.driver_hash = {"fixture": "a" * 64}, "b" * 64
    inspection = {"Image": IMAGE, "Mounts": [
        {"Destination": "/app/src", "Source": str(lab.source), "Type": "bind", "RW": False},
        {"Destination": "/app/l1d-logs", "Source": str(lab.logs_dir), "Type": "bind", "RW": False},
    ]}
    actual = {"config": observed_probe_config(lab)}
    calls = []

    def account_assert(selected, config):
        calls.append(("account", selected, deepcopy(config)))
        assert selected is lab and config == actual["config"]

    def isolation(value, **kwargs):
        calls.append(("isolation", kwargs))
        assert value is inspection and kwargs["owner"] == INSTANCE

    def source_proof(value, **kwargs):
        calls.append(("source", kwargs))
        assert value["config"] == actual["config"] and value["image_id"] == IMAGE

    monkeypatch.setattr(lab, "inspect", lambda role: inspection)
    monkeypatch.setattr(lab, "docker", lambda *args: SimpleNamespace(stdout=json.dumps(actual).encode()))
    monkeypatch.setattr(lab, "save", lambda *args: None)
    monkeypatch.setattr(l2.l1, "expected_mount_path", lambda source, observed: observed)
    monkeypatch.setattr(l2.l1, "frozen_assertion_proof", lambda: {"fixture-only": True})
    monkeypatch.setattr(l2, "assert_mcp_container_isolation", isolation)
    monkeypatch.setattr(l2, "assert_l2_runtime_source_proof", source_proof)
    monkeypatch.setattr(runtime.module, "assert_diagnosis_probe_configuration", account_assert)
    assert lab.mcp_runtime_proof("fixture") is inspection
    assert [call[0] for call in calls] == ["isolation", "account", "source"]


@pytest.fixture
def registration(runtime, lab, monkeypatch):
    """Supply declared CLI observations, retaining real old pure assertions."""
    stamp = datetime.now(UTC).isoformat()
    labels = runtime.bound.faults.l3a
    direct = {
        "daemon_id": "fixture-daemon",
        "network": {"network_id": lab.resources["network"], "name": lab.project,
                    "labels": {labels.OWNER_LABEL: INSTANCE, labels.PROJECT_LABEL: lab.project, labels.ROLE_LABEL: "network"},
                    "member_ids": [lab.resources[role] for role in ROLES]},
        "resources": {role: {"container_id": lab.resources[role], "image_id": IMAGE,
                             "running": True, "status": "running", "started_at": stamp,
                             "labels": {labels.OWNER_LABEL: INSTANCE, labels.PROJECT_LABEL: lab.project, labels.ROLE_LABEL: role},
                             "network_ids": [lab.resources["network"]]} for role in ROLES},
    }
    state = {"direct": direct, "register_calls": [], "bind_assertions": [], "account_override": None}
    journal_dir = lab.control_root / INSTANCE / "journal"
    journal_dir.mkdir(parents=True)
    manifest_path = lab.control_root / INSTANCE / "manifest.json"
    binding_path = lab.control_root / INSTANCE / "delay-binding-v1.json"

    def receipt(action, value):
        raw = canonical(value)
        return {"action": action, "exit_code": 0, "spawn_pid": 22, "driver_pid": 11,
                "invocation_id": uuid4().hex, "module": "techresearch.cli", "command": "support-lab-host",
                "executable": str(Path(sys.executable).resolve()), "started_at": stamp, "finished_at": stamp,
                "stdout_bytes": len(raw), "stdout_sha256": sha256(raw).hexdigest(),
                "stderr_bytes": 0, "stderr_sha256": sha256(b"").hexdigest(), "stderr_safe": True,
                "stdout_json": value}

    def host_cli(action, *, extra=(), expected_exit=0):
        assert expected_exit == 0
        lab.calls.append(action)
        if action == "register":
            state["register_calls"].append(list(extra))
            fields = dict(zip(extra[::2], extra[1::2], strict=True))
            value = {"schema_version": "supportlab-control-manifest-v1", "instance_id": INSTANCE,
                     "project": lab.project, "environment_id": lab.environment_id,
                     "owner_id": state["account_override"] or fields["--owner-id"], "queue": lab.queue,
                     "worker_name": lab.worker_name, "daemon_id": direct["daemon_id"],
                     "network_id": lab.resources["network"], "created_at": stamp,
                     "resources": {role: {"container_id": lab.resources[role], "image_id": IMAGE} for role in ROLES}}
            manifest_path.write_bytes(canonical(value) + b"\n")
            return receipt(action, value)
        assert action in {"bind-delay", "check-delay"}
        inode = lab.runtime_directory.stat()
        binding = {"schema_version": "supportlab-delay-binding-v1", "instance_id": INSTANCE,
                   "manifest_sha256": runtime.bound.faults._fingerprint(lab.manifest),
                   "daemon_id": direct["daemon_id"], "downstream_id": lab.resources["downstream"],
                   "runtime_directory": str(lab.runtime_directory), "directory_device": inode.st_dev,
                   "directory_inode": inode.st_ino, "mount_source": str(lab.runtime_directory),
                   "mount_destination": runtime.bound.DELAY_DESTINATION, "mount_type": "bind",
                   "read_only": True, "created_at": stamp}
        raw = canonical(binding) + b"\n"
        if action == "bind-delay":
            assert tuple(extra) == ("--delay-directory", str(lab.runtime_directory))
            binding_path.write_bytes(raw)
        value = {"schema_version": "supportlab-delay-binding-result-v1",
                 "action": "bind" if action == "bind-delay" else "check", "instance_id": INSTANCE,
                 "binding_sha256": sha256(raw).hexdigest(), "downstream_id": lab.resources["downstream"],
                 "delay_ms": 0, "mount_verified": True}
        return receipt(action, value)

    def fault_cli(action, *, scenario, request_id):
        lab.calls.append("setup-F00")
        observation = {"instance_id": INSTANCE, "daemon_id": direct["daemon_id"],
                       "network": direct["network"], "resources": direct["resources"]}
        result = {"schema_version": "supportlab-fault-result-v1", "instance_id": INSTANCE,
                  "request_id": request_id, "action": action, "scenario": scenario,
                  "phase": "idle", "target_state_met": True, "replayed": False,
                  "last_seq": 2, "observation": observation, "service_readiness": "not_checked"}
        values = [{"request_id": request_id, "kind": kind, "action": action, "scenario": scenario,
                   "error_code": None, "observation": observation}
                  for kind in ("operation.intent", "operation.succeeded")]
        state["entries"] = []
        state["journal"] = {}
        for index, value in enumerate(values, 1):
            name, raw = f"{index:08d}.json", canonical(value) + b"\n"
            (journal_dir / name).write_bytes(raw)
            state["entries"].append({"value": value})
            state["journal"][name] = raw
        return receipt("setup", result)

    def inspect_role(role):
        mounts = [{"Type": "bind", "Source": str(lab.runtime_directory),
                   "Destination": runtime.bound.DELAY_DESTINATION, "RW": False}] if role == "downstream" else []
        return {"Mounts": mounts}

    def save(name, value):
        path = lab.output / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")

    def verify_binding(*args, **kwargs):
        state["bind_assertions"].append((kwargs["action"], args[2]["owner_id"]))
        return original_binding_assertion(*args, **kwargs)

    original_binding_assertion = runtime.bound.assert_actual_bound_registration
    monkeypatch.setattr(lab, "progress", lambda stage: None)
    monkeypatch.setattr(lab, "direct_facts", lambda: deepcopy(direct))
    monkeypatch.setattr(lab, "host_cli", host_cli)
    monkeypatch.setattr(lab, "fault_cli", fault_cli)
    monkeypatch.setattr(lab, "save_journal", lambda label: (deepcopy(state["entries"]), deepcopy(state["journal"])))
    monkeypatch.setattr(lab, "journal", lambda: (deepcopy(state["entries"]), deepcopy(state["journal"])))
    monkeypatch.setattr(lab, "actual_delay_ms", lambda: 0)
    monkeypatch.setattr(lab, "inspect", inspect_role)
    monkeypatch.setattr(lab, "save", save)
    monkeypatch.setattr(runtime.bound, "assert_actual_bound_registration", verify_binding)
    return state


def test_subtype_registration_and_later_binding_keep_instance_account_independent(runtime, lab, registration, monkeypatch):
    expected = runtime.module.build_registration_arguments(lab)
    helper_calls = []
    original = runtime.module.build_registration_arguments

    def builder(selected):
        helper_calls.append(selected)
        return original(selected)

    monkeypatch.setattr(runtime.module, "build_registration_arguments", builder)
    lab.register_and_bind()
    assert registration["register_calls"] == [expected]
    assert helper_calls == [lab]
    assert lab.manifest["instance_id"] == INSTANCE and lab.manifest["owner_id"] == ACCOUNT
    assert lab.owner == INSTANCE and lab.agent_owner_id == ACCOUNT
    assert lab.manifest_path.parent.name == INSTANCE and lab.binding_path.parent.name == INSTANCE
    assert lab.bound and len(lab.old_prefix) == 2
    assert registration["bind_assertions"] == [("bind-delay", ACCOUNT), ("check-delay", ACCOUNT)]
    assert lab.calls == ["register", "setup-F00", "bind-delay", "check-delay"]


def test_subtype_rejects_manifest_with_instance_derived_account_before_mutation(lab, registration):
    registration["account_override"] = str(UUID(INSTANCE))
    with pytest.raises((ValueError, AssertionError)):
        lab.register_and_bind()
    assert lab.calls == ["register"]
    assert not lab.bound and not (lab.control_root / INSTANCE / "delay-binding-v1.json").exists()
