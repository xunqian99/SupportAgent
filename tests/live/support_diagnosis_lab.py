"""Independent account-binding contracts for a future actual diagnosis Lab.

The existing Lab drivers keep their physical instance ownership and frozen
assertions. These pure entry points are callable neutral contracts first;
subclassing and resource operations follow only after root observes failures.
Account format validation does not authenticate a user or confer permission.
"""

from __future__ import annotations

import json
import re
from urllib.parse import quote
from uuid import UUID

RESOURCE_ROLES = ("api", "mcp", "worker", "redis", "postgres", "downstream")


def _require(condition):
    if not condition:
        raise ValueError("diagnosis_lab_binding_invalid")


def _scope(lab):
    # The physical instance remains independent of the account. These are the
    # existing host registration's identifiers, not caller-selected endpoints.
    patterns = {
        "owner": r"[0-9a-f]{32}",
        "project": r"supportlab(?:-[a-z0-9][a-z0-9_-]*)?",
        "environment_id": r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}",
        "queue": r"supportlab\.[a-zA-Z0-9_.-]{1,80}",
        "worker_name": r"supportlab@[a-zA-Z0-9_.-]{1,100}",
    }
    values = {name: getattr(lab, name, None) for name in patterns}
    _require(all(type(value) is str and re.fullmatch(patterns[name], value)
                 for name, value in values.items()))
    _require(len(values["project"]) <= 80)
    return values


def validate_agent_owner_id(value):
    """Return an explicitly supplied canonical account UUID; no instance fallback."""
    if type(value) is not str:
        raise ValueError("diagnosis_agent_owner_invalid")
    try:
        canonical = str(UUID(value))
    except ValueError:
        raise ValueError("diagnosis_agent_owner_invalid") from None
    if canonical != value:
        raise ValueError("diagnosis_agent_owner_invalid")
    return value


def build_registration_arguments(lab):
    """Build only register extra arguments; host_cli supplies instance/root."""
    account = validate_agent_owner_id(getattr(lab, "agent_owner_id", None))
    scope = _scope(lab)
    resources = getattr(lab, "resources", None)
    _require(type(resources) is dict and set(resources) == {"network", *RESOURCE_ROLES})
    _require(all(type(value) is str and re.fullmatch(r"[0-9a-f]{64}", value)
                 for value in resources.values()))
    _require(len(set(resources.values())) == 7)
    arguments = ["--project", scope["project"], "--environment-id", scope["environment_id"],
                 "--owner-id", account, "--queue", scope["queue"], "--worker-name", scope["worker_name"],
                 "--network-id", resources["network"]]
    for role in RESOURCE_ROLES:
        arguments.extend(("--" + role + "-id", resources[role]))
    return arguments


def diagnosis_mcp_environment(lab):
    """Keep fixed read-only Lab targets and bind an independent account UUID."""
    account = validate_agent_owner_id(getattr(lab, "agent_owner_id", None))
    scope = _scope(lab)
    hosts = getattr(lab, "hosts", None)
    _require(type(hosts) is dict and set(hosts) == set(RESOURCE_ROLES))
    _require(all(type(hosts[role]) is str and hosts[role] == scope["project"] + "-" + role
                 for role in RESOURCE_ROLES))
    mcp_token, probe_password = (getattr(lab, name, None) for name in ("mcp_token", "probe_password"))
    _require(type(mcp_token) is str and 16 <= len(mcp_token) <= 256
             and all(33 <= ord(char) <= 126 for char in mcp_token))
    _require(type(probe_password) is str and 1 <= len(probe_password) <= 256
             and all(33 <= ord(char) <= 126 for char in probe_password))
    # Build an explicit whitelist. Other lab attributes may contain private
    # controller state and business credentials; they never enter this mapping.
    return {
        "SUPPORTLAB_ENVIRONMENT_ID": scope["environment_id"], "SUPPORTLAB_OWNER_ID": account,
        "SUPPORTLAB_MCP_TOKEN": mcp_token,
        "SUPPORTLAB_API_URL": "http://" + hosts["api"] + ":8000/health",
        "SUPPORTLAB_BROKER_PROBE_URL": "redis://" + hosts["redis"] + ":6379/0",
        "SUPPORTLAB_DATABASE_PROBE_URL": "postgresql://supportlab_probe:" + quote(probe_password, safe="")
        + "@" + hosts["postgres"] + ":5432/supportlab",
        "SUPPORTLAB_DEPENDENCY_URL": "http://" + hosts["downstream"] + ":8000/probe",
        "SUPPORTLAB_QUEUE": scope["queue"], "SUPPORTLAB_WORKER_NAME": scope["worker_name"],
        "SUPPORTLAB_LOG_DIR": "/app/l1d-logs", "SUPPORTLAB_NETWORK_TIMEOUT_SECONDS": "1",
        "SUPPORTLAB_PROBE_TIMEOUT_SECONDS": "5",
        "SUPPORTLAB_ALLOWED_HOSTS": json.dumps(["127.0.0.1", "127.0.0.1:*", hosts["mcp"], hosts["mcp"] + ":*"]),
        "PYTHONPATH": "/app/src", "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUTF8": "1", "PYTHONUNBUFFERED": "1",
    }


def assert_diagnosis_probe_configuration(lab, config):
    """Check observed MCP scope without deriving the account from its instance."""
    environment = diagnosis_mcp_environment(lab)
    expected = {
        "environment_id": environment["SUPPORTLAB_ENVIRONMENT_ID"],
        "owner_id": environment["SUPPORTLAB_OWNER_ID"],
        "api_url": environment["SUPPORTLAB_API_URL"],
        "broker_probe_url": environment["SUPPORTLAB_BROKER_PROBE_URL"],
        # The existing runtime program explicitly records password presence,
        # never its value. Compare that exact public observation form.
        "database_probe_url": "postgresql://supportlab_probe:redacted-present@"
        + lab.hosts["postgres"] + ":5432/supportlab",
        "dependency_url": environment["SUPPORTLAB_DEPENDENCY_URL"],
        "queue": environment["SUPPORTLAB_QUEUE"],
        "worker_name": environment["SUPPORTLAB_WORKER_NAME"],
        "log_dir": environment["SUPPORTLAB_LOG_DIR"],
        "network_timeout_seconds": 1, "probe_timeout_seconds": 5,
        "allowed_hosts": json.loads(environment["SUPPORTLAB_ALLOWED_HOSTS"]),
    }
    _require(type(config) is dict and config == expected)
    return None


def make_diagnosis_lab(output, *, image_id, agent_owner_id):
    """Build a Lab with independent physical instance and account bindings.

    Importing this helper module still creates no resources. The parent
    constructor prepares only local driver state; actual Docker operations
    remain the caller's explicit prepare-services step.
    """
    account = validate_agent_owner_id(agent_owner_id)
    from hashlib import sha256
    from pathlib import Path
    from uuid import uuid4

    import supportlab_fault_delay_check as bound

    class DiagnosisLab(bound.BoundDelayCheck):
        def __init__(self):
            self.agent_owner_id = account
            super().__init__(output, image_id=image_id)

        def mcp_environment(self):
            return diagnosis_mcp_environment(self)

        def mcp_runtime_proof(self, label):
            # Keep the original physical isolation and runtime source proof.
            # Only the configuration assertion changes because the registered
            # account is intentionally independent of the instance label.
            l2 = bound.faults.l3a.l2
            inspection = self.inspect("mcp")
            mounts = {row["Destination"]: row for row in inspection["Mounts"]}
            source = l2.l1.expected_mount_path(self.source, mounts["/app/src"]["Source"])
            logs = l2.l1.expected_mount_path(self.logs_dir, mounts["/app/l1d-logs"]["Source"])
            l2.assert_mcp_container_isolation(
                inspection, resource_id=self.resources["mcp"], owner=self.owner,
                project=self.project, image_id=self.image_id, source_path=source,
                logs_path=logs, writer_password=self.password,
            )
            result = self.docker("container", "exec", self.resources["mcp"], "python", "-c",
                                 l2.MCP_RUNTIME_PROGRAM, json.dumps(sorted(l2.L2_MODULE_PATHS)))
            runtime = json.loads(result.stdout)
            runtime["image_id"] = inspection["Image"]
            assert_diagnosis_probe_configuration(self, runtime["config"])
            copied = self.output / "source/driver-l2.py"
            l2.assert_l2_runtime_source_proof(
                runtime, image_id=self.image_id, expected_hashes=self.l2_hashes,
                l1_proof=l2.l1.frozen_assertion_proof(),
                l1_driver_sha256=sha256(Path(l2.l1.__file__).read_bytes()).hexdigest(),
                driver_before_sha256=self.driver_hash,
                driver_after_sha256=sha256(Path(l2.__file__).read_bytes()).hexdigest(),
                copied_driver_sha256=sha256(copied.read_bytes()).hexdigest(),
            )
            self.save("runtime/mcp-" + label + ".json", {
                "runtime": runtime, "inspection": inspection,
                "independently_derived_source_mount": source,
                "independently_derived_logs_mount": logs,
            })
            return inspection

        def register_and_bind(self):
            # Preserve the original registration/prefix/binding assertions and
            # sequence. Only the account selection is independent; instance,
            # paths, labels, journal and resources retain their original IDs.
            self.progress("independent_register_and_v1_F00_prefix")
            extra = build_registration_arguments(self)
            before = self.direct_facts()
            receipt = self.host_cli("register", extra=extra)
            direct = self.direct_facts()
            bound.faults.l3a.assert_readonly_cli_did_not_change_resources(before, direct)
            self.manifest = receipt["stdout_json"]
            self.manifest_path = self.control_root / self.owner / "manifest.json"
            self.manifest_bytes = self.manifest_path.read_bytes()
            bound.faults.l3a.assert_registered_manifest(
                self.manifest, direct, instance_id=self.owner, project=self.project,
                environment_id=self.environment_id, owner_id=self.agent_owner_id,
                queue=self.queue, worker_name=self.worker_name, resources=self.resources,
                receipt=receipt, secrets=self.secret_values,
            )
            prefix_request = str(uuid4())
            prefix = self.fault_cli("setup", scenario="F00", request_id=prefix_request)
            bound.faults.assert_fault_result(
                prefix, self.direct_facts(), self.manifest, action="setup", scenario="F00",
                phase="idle", request_id=prefix_request, secrets=self.secret_values,
            )
            entries, self.old_prefix = self.save_journal("v1-before-binding")
            assert len(entries) == 2
            bound.faults.assert_completed_operation(
                entries, action="setup", scenario="F00", request_id=prefix_request,
                resources=self.resources,
            )
            self.prefix_mtimes = {
                name: (self.control_root / self.owner / "journal" / name).stat().st_mtime_ns
                for name in self.old_prefix
            }
            self.progress("independent_bind_and_check_actual_readonly_directory")
            binding_receipt = self.host_cli("bind-delay", extra=("--delay-directory", str(self.runtime_directory)))
            self.binding_path = self.control_root / self.owner / "delay-binding-v1.json"
            self.binding_bytes = self.binding_path.read_bytes()
            mounts = {
                role: [{key: item[key] for key in ("Type", "Source", "Destination", "RW")}
                       for item in self.inspect(role)["Mounts"]]
                for role in bound.ROLES
            }
            selected = [item for item in mounts["downstream"] if item["Destination"] == bound.DELAY_DESTINATION]
            assert len(selected) == 1
            runtime_stat, source_stat = self.runtime_directory.stat(), Path(selected[0]["Source"]).stat()
            directory_facts = {
                "runtime": {"path": str(self.runtime_directory), "device": runtime_stat.st_dev,
                            "inode": runtime_stat.st_ino},
                "source": {"path": selected[0]["Source"], "device": source_stat.st_dev,
                           "inode": source_stat.st_ino},
            }
            self.binding_hash = bound.assert_actual_bound_registration(
                binding_receipt, self.binding_bytes, self.manifest, mounts, directory_facts,
                action="bind-delay", control_root=self.control_root, secrets=self.secret_values,
            )
            self.bound = True
            check = self.host_cli("check-delay")
            bound.assert_actual_bound_registration(
                check, self.binding_bytes, self.manifest, mounts, directory_facts,
                action="check-delay", control_root=self.control_root, secrets=self.secret_values,
            )
            assert self.journal()[1] == self.old_prefix and self.actual_delay_ms() == 0
            with (self.output / "actual-binding-v1.json").open("xb") as stream:
                stream.write(self.binding_bytes)
            self.save("actual-binding-facts.json", {
                "observed_at": bound.faults.datetime.now(bound.faults.UTC).isoformat(),
                "mount_facts_by_role": mounts, "directory_facts": directory_facts,
                "resource_ids": {role: self.resources[role] for role in bound.ROLES},
                "binding_raw_sha256": sha256(self.binding_bytes).hexdigest(),
                "scope": "operator-private evidence only; no complete inspection or environment",
            })
            self.save("actual-binding-proof.json", {
                "binding_sha256": self.binding_hash, "downstream_id": self.resources["downstream"],
                "runtime_directory_identity": [runtime_stat.st_dev, runtime_stat.st_ino],
                "actual_source_directory_identity": [source_stat.st_dev, source_stat.st_ino],
                "native_source_matches_runtime": Path(selected[0]["Source"]) == self.runtime_directory,
                "mount_destination": bound.DELAY_DESTINATION, "mount_type": "bind", "read_only": True,
                "other_five_roles_do_not_share_runtime_or_private_control": True,
                "manifest_sha256": sha256(self.manifest_bytes).hexdigest(),
                "v1_prefix_count": len(self.old_prefix), "v1_prefix_mtimes": self.prefix_mtimes,
            })

    return DiagnosisLab()
