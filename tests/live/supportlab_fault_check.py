"""L3b assertions: real CLI faults on seven independently owned lab resources.

Only actual Docker/HTTP/PG facts and immutable host journal bytes are accepted.
No model or scenario dictionary supplies observations. Assertions are frozen
before the fixture is added; importing this module creates no resources.
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from uuid import UUID

import supportlab_host_check as l3a

PARENT_SHA256 = "56f2d71737c3ca5c9511b0b3864c292976868b4eb323b3070f5af9d1d0ec5137"
ROLES = ("api", "mcp", "worker", "redis", "postgres", "downstream")
SCENARIOS = ("F00", "F01", "F02", "F03")
MODULE_PATHS = {
    **l3a.L3_MODULE_PATHS,
    "techresearch.supportlab_fault_journal": "src/techresearch/supportlab_fault_journal.py",
    "techresearch.supportlab_fault_control": "src/techresearch/supportlab_fault_control.py",
    "techresearch.supportlab_fault_docker": "src/techresearch/supportlab_fault_docker.py",
    "techresearch.supportlab_docker_process": "src/techresearch/supportlab_docker_process.py",
}


def _request(value):
    assert type(value) is str and str(UUID(value)) == value
    return value


def _fingerprint(manifest):
    return sha256(json.dumps(manifest, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")).hexdigest()


def _plan(action, scenario, resources):
    assert action in {"setup", "reset"} and scenario in SCENARIOS
    roles = {"F01": "worker", "F02": "redis", "F03": "postgres"}
    if scenario == "F00":
        pairs = []
    elif action == "setup":
        pairs = [(roles[scenario], "stop")]
    elif scenario == "F01":
        pairs = [("worker", "stop"), ("worker", "start")]
    else:
        pairs = [(roles[scenario], "stop"), (roles[scenario], "start"), ("worker", "stop"), ("worker", "start")]
    return [{"role": role, "verb": verb, "container_id": resources[role]} for role, verb in pairs]


def _target(scenario, facts):
    values = facts["resources"]
    assert set(values) == set(ROLES)
    if scenario == "F00":
        return all(item["running"] is True for item in values.values())
    stopped = {"F01": "worker", "F02": "redis", "F03": "postgres"}[scenario]
    if values[stopped]["running"] is not False:
        return False
    allowed = {stopped, "worker"} if scenario in {"F02", "F03"} else {stopped}
    return all(item["running"] is True for role, item in values.items() if role not in allowed)


def assert_same_resource_identities(before, after):
    assert before["daemon_id"] == after["daemon_id"]
    assert before["network"]["network_id"] == after["network"]["network_id"]
    for role in ROLES:
        assert before["resources"][role]["container_id"] == after["resources"][role]["container_id"]
        assert before["resources"][role]["image_id"] == after["resources"][role]["image_id"]
        assert before["resources"][role]["labels"] == after["resources"][role]["labels"]


def assert_fault_result(receipt, direct, manifest, *, action, scenario, phase, request_id=None, replayed=False, target=True, secrets):
    l3a.assert_independent_cli_receipt(receipt, action=action, exit_code=0,
                                      driver_pid=receipt["driver_pid"], secrets=secrets)
    value = receipt["stdout_json"]
    assert set(value) == {"schema_version", "instance_id", "request_id", "action", "scenario", "phase",
                          "target_state_met", "replayed", "last_seq", "observation", "service_readiness"}
    assert value["schema_version"] == "supportlab-fault-result-v1"
    assert value["instance_id"] == manifest["instance_id"] and value["action"] == action
    if request_id is not None:
        assert value["request_id"] == _request(request_id)
    assert value["scenario"] == scenario and value["phase"] == phase
    assert value["target_state_met"] is target and value["replayed"] is replayed
    assert value["service_readiness"] == "not_checked"
    assert type(value["last_seq"]) is int and value["last_seq"] >= 0
    observation = value["observation"]
    assert observation["instance_id"] == manifest["instance_id"]
    assert observation["daemon_id"] == direct["daemon_id"] == manifest["daemon_id"]
    assert observation["network"]["network_id"] == manifest["network_id"]
    assert set(observation["resources"]) == set(ROLES)
    for role in ROLES:
        observed, actual, saved = observation["resources"][role], direct["resources"][role], manifest["resources"][role]
        assert observed["container_id"] == actual["container_id"] == saved["container_id"]
        assert observed["image_id"] == actual["image_id"] == saved["image_id"]
        assert type(observed["running"]) is bool and observed["status"] == ("running" if observed["running"] else "exited")
        if role != "worker" or scenario not in {"F02", "F03"} or phase == "idle":
            assert observed["running"] == actual["running"] and observed["status"] == actual["status"]
    assert _target("F00" if action == "reset" else scenario, direct) is target
    l3a._public(value, secrets)


def assert_journal_chain(entries, manifest, *, secrets):
    previous = None
    for sequence, entry in enumerate(entries, 1):
        assert entry["name"] == f"{sequence:08d}.json"
        value = entry["value"]
        assert value["schema_version"] == "supportlab-fault-event-v1" and value["seq"] == sequence
        assert value["instance_id"] == manifest["instance_id"] and value["manifest_sha256"] == _fingerprint(manifest)
        assert value["previous_sha256"] == previous
        assert re.fullmatch(r"[0-9a-f]{64}", entry["sha256"])
        l3a._stamp(value["created_at"])
        _request(value["request_id"])
        assert value["action"] in {"setup", "reset"} and value["scenario"] in SCENARIOS
        assert value["plan"] == _plan(value["action"], value["scenario"],
                                       {role: item["container_id"] for role, item in manifest["resources"].items()})
        l3a._public(value, secrets)
        previous = entry["sha256"]


def assert_completed_operation(entries, *, action, scenario, request_id, resources):
    selected = [entry["value"] for entry in entries if entry["value"]["request_id"] == request_id]
    plan = _plan(action, scenario, resources)
    expected = ["operation.intent", *(kind for _ in plan for kind in ("step.intent", "step.observed")), "operation.succeeded"]
    assert [value["kind"] for value in selected] == expected
    assert all(value["action"] == action and value["scenario"] == scenario and value["error_code"] is None for value in selected)
    for index, step in enumerate(plan):
        intent, observed = selected[1 + 2 * index:3 + 2 * index]
        assert intent["step_index"] == observed["step_index"] == index
        assert intent["sent"] is None and type(observed["sent"]) is bool
        assert observed["observation"]["resources"][step["role"]]["running"] is (step["verb"] == "start")
        assert l3a._stamp(observed["created_at"]) >= l3a._stamp(intent["created_at"])
    assert _target(scenario if action == "setup" else "F00", selected[-1]["observation"])


def assert_existing_journal_bytes_preserved(before, after):
    assert set(before) <= set(after)
    assert all(after[name] == value for name, value in before.items())


def assert_readonly_replay(before, after, journal_before, journal_after, *, scenario):
    assert_same_resource_identities(before, after)
    assert journal_before == journal_after
    for role in ROLES:
        old, new = before["resources"][role], after["resources"][role]
        assert old["started_at"] == new["started_at"]
        if role == "worker" and scenario in {"F02", "F03"}:
            assert old["running"] == new["running"] or (old["running"] is True and new["running"] is False)
        else:
            assert old == new


def assert_actual_task_after_reset(case, *, worker_name, previous_ids):
    assert case["task_id"] not in previous_ids
    l3a.l2.l1.assert_successful_task(case["http_status"], case["http_body"], case["pg_row"], case["logs"],
                                   task_id=case["task_id"], request_id=case["request_id"], text=case["text"], worker_name=worker_name)


def assert_real_lock_conflict(holder, receipt, journal_before, journal_after, before, after):
    assert holder["phase"] == "lock_acquired" and type(holder["pid"]) is int and holder["pid"] > 0
    assert holder["pid"] == holder["spawn_pid"]
    assert receipt["exit_code"] == 2 and receipt["stdout_json"] is None
    assert_readonly_replay(before, after, journal_before, journal_after, scenario="F00")


def assert_real_post_send_crash(receipt, entries, direct, *, request_id, worker_id):
    assert receipt["exit_code"] == 78 and receipt["entrypoint"] == "actual_controller_post_send_crash"
    assert receipt["spawn_pid"] != receipt["driver_pid"] and receipt["stderr_safe"] is True
    selected = [item["value"] for item in entries if item["value"]["request_id"] == request_id]
    assert [item["kind"] for item in selected] == ["operation.intent", "step.intent"]
    assert selected[-1]["plan"] == [{"role": "worker", "verb": "stop", "container_id": worker_id}]
    assert direct["resources"]["worker"]["container_id"] == worker_id
    assert direct["resources"]["worker"]["running"] is False


def assert_unknown_reset_preserves_original(entries, *, old_request, reset_request, resources):
    old = [item["value"] for item in entries if item["value"]["request_id"] == old_request]
    assert [item["kind"] for item in old] == ["operation.intent", "step.intent", "operation.unknown"]
    assert old[-1]["error_code"] == "control_interrupted"
    assert_completed_operation(entries, action="reset", scenario="F01", request_id=reset_request, resources=resources)


def assert_fault_source_proof(proof, expected, *, root):
    assert set(proof["modules"]) == set(proof["hashes"]) == set(MODULE_PATHS)
    for name, relative in MODULE_PATHS.items():
        assert Path(proof["modules"][name]).resolve() == (root / relative).resolve()
        assert proof["hashes"][name] == expected[name]


def assert_fault_cleanup(cleanup, resources):
    l3a.assert_exact_seven_resources_cleaned(cleanup, resources)


# Fixture implementation starts after the separately frozen assertion stage.
PROJECT_ROOT = l3a.PROJECT_ROOT
ASSERTION_FILE = PROJECT_ROOT / "artifacts/support-agent/S6/B07-L3b-live-assertions-v2.py"
ASSERTION_SHA256 = "446e2b3f00d655496577ae854195069b3c9d36375b2690fa01c9b5d822fa4c05"
LOCK_PROGRAM = r'''
import json,os,sys
from techresearch.supportlab_control_files import ManifestStore
from techresearch.supportlab_fault_journal import FaultJournal
manifest=ManifestStore(sys.argv[1]).load(sys.argv[2])
with FaultJournal(sys.argv[1]).locked(manifest):
    print(json.dumps({"phase":"lock_acquired","pid":os.getpid()}),flush=True)
    assert sys.stdin.readline().strip()=="release"
print(json.dumps({"phase":"released","pid":os.getpid()}),flush=True)
'''
CRASH_PROGRAM = r'''
import asyncio,json,os,sys
from techresearch.supportlab_control_files import ManifestStore
from techresearch.supportlab_fault_journal import FaultJournal
from techresearch.supportlab_fault_control import FaultController
from techresearch.supportlab_fault_docker import DockerMutator
class PostSendCrash(DockerMutator):
    async def apply_step(self,manifest,step):
        result=await super().apply_step(manifest,step)
        assert step.role=="worker" and step.verb=="stop" and result["sent"] is True
        assert result["observation"]["resources"]["worker"]["running"] is False
        os._exit(78)
async def main():
    await FaultController(manifest_store=ManifestStore(sys.argv[1]),journal=FaultJournal(sys.argv[1]),
                          mutator=PostSendCrash()).setup(sys.argv[2],"F01",sys.argv[3])
try:
    asyncio.run(main())
except BaseException as exc:
    print(json.dumps({"error_type":type(exc).__name__}),flush=True)
    raise SystemExit(2)
'''


def frozen_proof():
    import ast

    raw = ASSERTION_FILE.read_bytes()
    assert sha256(raw).hexdigest() == ASSERTION_SHA256
    assert sha256(Path(l3a.__file__).read_bytes()).hexdigest() == PARENT_SHA256
    original, current = ast.parse(raw), ast.parse(Path(__file__).read_bytes())
    before = {node.name: ast.dump(node, include_attributes=False) for node in original.body if isinstance(node, ast.FunctionDef)}
    after = {node.name: ast.dump(node, include_attributes=False) for node in current.body if isinstance(node, ast.FunctionDef)}
    assert all(after[name] == value for name, value in before.items())
    constants = {ast.dump(node, include_attributes=False) for node in current.body if isinstance(node, ast.Assign)}
    assert all(ast.dump(node, include_attributes=False) in constants for node in original.body if isinstance(node, ast.Assign))
    return {"snapshot_sha256": ASSERTION_SHA256, "assertion_functions": 12, "helper_functions": 4,
            "all_original_function_asts_unchanged": True, "parent": l3a.frozen_assertion_proof()}


class FaultCheck(l3a.OwnedHostCheck):
    def __init__(self, output, *, image_id):
        super().__init__(output, image_id=image_id)
        self.fault_hashes = {name: sha256((PROJECT_ROOT / relative).read_bytes()).hexdigest()
                             for name, relative in MODULE_PATHS.items()}
        self.fault_driver_hash = sha256(Path(__file__).read_bytes()).hexdigest()
        self.task_ids = set()
        self.pg_create_attempted = False
        self.record.update(stage_scope="B07-L3b_actual_fixed_fault_control",
                           quality_scope="actual host mutations and new-task recovery; no diagnosis/model quality claim")

    def record_pg_volume(self):
        inspection = self.inspect("postgres")
        assert inspection["Image"] == l3a.l2.l1.POSTGRES_IMAGE
        volumes = [row for row in inspection["Mounts"] if row["Type"] == "volume"]
        assert len(volumes) == 1 and volumes[0]["Destination"] == "/var/lib/postgresql/data"
        assert volumes[0]["RW"] is True and re.fullmatch(r"[0-9a-f]{64}", volumes[0]["Name"])
        assert not inspection["HostConfig"].get("Tmpfs")
        self.volumes["postgres"] = [volumes[0]["Name"]]
        self.identities()
        self.save("postgres-persistence-fixture.json", {
            "postgres_container_id": self.resources["postgres"], "anonymous_volume_id": volumes[0]["Name"],
            "new_owned_volume": True, "matches_product_compose_persistence": True,
            "prior_fixture": "L1/L2/L3a used tmpfs; its bytes do not survive a container stop/start",
            "reset_bootstrap_allowed": False,
            "cleanup": "parent checks the recorded full volume ID, removes with its owning container, and verifies absence",
        })

    def create_container(self, role):
        if role != "postgres":
            return super().create_container(role)
        self.inspect("network")
        environment = {"POSTGRES_DB": "supportlab", "POSTGRES_USER": "supportlab", "POSTGRES_PASSWORD": self.password}
        arguments = ["container", "create", "--pull=never", "--name", self.hosts[role], "--restart=no",
                     "--network", self.resources["network"], *self.labels(role),
                     "--publish", "127.0.0.1::5432", "--mount", "type=volume,target=/var/lib/postgresql/data,volume-nocopy"]
        for name in environment:
            arguments.extend(("--env", name))
        self.pg_create_attempted = True
        try:
            result = self.docker(*arguments, l3a.l2.l1.POSTGRES_IMAGE, environment=environment)
            self.resources[role] = l3a._id(result.stdout.decode().strip())
            self.record_pg_volume()
            self.save("identity/postgres-created.json", self.inspect(role))
        except BaseException:
            if role not in self.resources:
                self.recover_created_identity(role, self.hosts[role])
            if role in self.resources:
                self.record_pg_volume()
            raise

    def cleanup(self):
        unresolved = False
        if self.pg_create_attempted and "postgres" not in self.resources:
            try:
                self.recover_created_identity("postgres", self.hosts["postgres"])
                if "postgres" in self.resources:
                    self.record_pg_volume()
                else:
                    unresolved = True
            except BaseException:
                unresolved = True
        super().cleanup()
        if unresolved:
            self.record["cleanup"]["errors"].append({"role": "postgres", "error_type": "created_identity_unknown"})
            self.record["cleanup"]["all_owned_resources_absent"] = False
            self.record["status"] = "failed_cleanup"
            self.save("cleanup.json", self.record["cleanup"])

    def progress(self, stage):
        self.stage = stage
        with (self.output / "progress.jsonl").open("a", encoding="utf-8") as stream:
            stream.write(json.dumps({"observed_at": datetime.now(UTC).isoformat(), "stage": stage}) + "\n")
        print("L3b stage: " + stage, flush=True)

    def snapshot_sources(self):
        super().snapshot_sources()
        self.save("l3b-assertion-proof.json", frozen_proof())
        self.save("l3b-source-hashes.json", {"modules": self.fault_hashes, "driver": self.fault_driver_hash})
        for name, relative in MODULE_PATHS.items():
            destination = self.output / "source/l3b" / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes((PROJECT_ROOT / relative).read_bytes())
            assert sha256(destination.read_bytes()).hexdigest() == self.fault_hashes[name]
        for source, name in ((Path(__file__), "driver-l3b.py"),
                             (ASSERTION_FILE, "assertions-l3b-v2.py")):
            (self.output / "source" / name).write_bytes(source.read_bytes())

    def child_command(self, arguments):
        import sys

        environment = self.child_environment()
        executable = sys.executable
        if sys.platform == "win32":
            executable = sys._base_executable
            environment["__PYVENV_LAUNCHER__"] = sys.executable
        return [executable, "-X", "utf8", *arguments], environment

    def spawn_child(self, arguments, *, stdin=False):
        import subprocess
        import sys

        command, environment = self.child_command(arguments)
        process = subprocess.Popen(command, cwd=PROJECT_ROOT, env=environment,
                                   stdin=subprocess.PIPE if stdin else subprocess.DEVNULL,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0)
        return process, command[0]

    @staticmethod
    def finish_child(process, *, timeout=180):
        import subprocess
        import time

        deadline = time.monotonic() + timeout
        try:
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("actual_host_child_deadline")
                try:
                    return process.communicate(timeout=min(15, remaining))
                except subprocess.TimeoutExpired:
                    print("L3b waiting for the same actual host child", flush=True)
        except BaseException:
            if process.poll() is None:
                process.kill()
            process.communicate()
            raise

    def fault_source_proof(self, label):
        process, _ = self.spawn_child(["-c", l3a.HOST_SOURCE_PROGRAM, json.dumps(sorted(MODULE_PATHS))])
        stdout, stderr = self.finish_child(process, timeout=25)
        assert process.returncode == 0 and len(stdout) <= 65536 and len(stderr) <= 8192
        proof = json.loads(stdout)
        assert proof["process_id"] == process.pid
        assert_fault_source_proof(proof, self.fault_hashes, root=PROJECT_ROOT)
        self.save("fault-source-proof-" + label + ".json", proof)

    def fault_cli(self, action, *, scenario=None, request_id=None, expected_exit=0, expected_code=None):
        from techresearch.supportlab_manifest import LabControlError

        arguments = ["-m", "techresearch.cli", "support-lab-host", action,
                     "--instance-id", self.owner, "--control-root", str(self.control_root)]
        if scenario is not None:
            arguments.extend(("--scenario", scenario))
        if request_id is not None:
            arguments.extend(("--request-id", request_id))
        started = datetime.now(UTC).isoformat()
        process, executable = self.spawn_child(arguments)
        stdout, stderr = self.finish_child(process)
        receipt = {
            "invocation_id": UUID(int=__import__("secrets").randbits(128)).hex,
            "spawn_pid": process.pid, "driver_pid": self.driver_process_id, "executable": executable,
            "module": "techresearch.cli", "command": "support-lab-host", "action": action,
            "started_at": started, "finished_at": datetime.now(UTC).isoformat(), "exit_code": process.returncode,
            "stdout_bytes": len(stdout), "stdout_sha256": sha256(stdout).hexdigest(),
            "stderr_bytes": len(stderr), "stderr_sha256": sha256(stderr).hexdigest(),
            "stderr_safe": b"Traceback" not in stderr and all(secret.encode() not in stderr for secret in self.secret_values),
            "stdout_json": json.loads(stdout) if stdout else None,
            "expected_error_code": expected_code,
            "expected_error_matched": None if expected_code is None else stderr.decode("utf-8").strip() == str(LabControlError(expected_code)),
        }
        l3a._public(receipt, self.secret_values)
        self.receipts.append(receipt)
        self.save("cli/" + str(len(self.receipts)).zfill(3) + "-" + action + ".json", receipt)
        l3a.assert_independent_cli_receipt(receipt, action=action, exit_code=expected_exit,
                                          driver_pid=self.driver_process_id, secrets=self.secret_values)
        if expected_code is not None:
            assert receipt["expected_error_matched"] is True
        return receipt

    def journal(self):
        folder = self.control_root / self.owner / "journal"
        entries, raw = [], {}
        if folder.exists():
            for path in sorted(folder.glob("*.json")):
                assert re.fullmatch(r"[0-9]{8}\.json", path.name)
                body = path.read_bytes()
                assert 0 < len(body) <= 65536
                raw[path.name] = body
                entries.append({"name": path.name, "sha256": sha256(body).hexdigest(), "value": json.loads(body)})
        assert_journal_chain(entries, self.manifest, secrets=self.secret_values)
        return entries, raw

    def save_journal(self, label):
        entries, raw = self.journal()
        self.save("journal/" + label + ".json", entries)
        return entries, raw

    def lock_identity(self):
        value = (self.control_root / self.owner / "control.lock").stat()
        assert value.st_size == 1
        return value.st_dev, value.st_ino, value.st_size

    def refresh_data_clients_and_wait(self):
        # Docker may assign a new random loopback port when the same container
        # restarts. Updating fixture clients does not rewrite product identity.
        for role, port in (("redis", 6379), ("postgres", 5432)):
            self.ports[role] = l3a.l2.l1.assert_loopback_publication(self.inspect(role), port)
        self.identities()
        self.redis.close()
        self.redis = self.redis_module.Redis(host="127.0.0.1", port=self.ports["redis"], db=0,
                                             socket_connect_timeout=1, socket_timeout=1)

        def ready():
            try:
                return self.redis.ping() and self.pg_query("SELECT current_database() AS name")[0]["name"] == "supportlab"
            except (self.redis_module.RedisError, self.psycopg.OperationalError):
                return False

        self.wait("actual_dependency_connections_after_reset", ready, seconds=30)
        self.worker_ready_and_proof()

    def new_completed_task(self, label):
        case = self.actual_task(label)
        assert_actual_task_after_reset(case, worker_name=self.worker_name, previous_ids=self.task_ids)
        self.task_ids.add(case["task_id"])
        return case

    def replay(self, action, scenario, request_id, phase):
        before, (_, journal_before) = self.direct_facts(), self.journal()
        receipt = self.fault_cli(action, scenario=scenario if action == "setup" else None, request_id=request_id)
        after, (_, journal_after) = self.direct_facts(), self.journal()
        assert_readonly_replay(before, after, journal_before, journal_after, scenario=scenario if action == "setup" else "F00")
        assert_fault_result(receipt, after, self.manifest, action=action, scenario=scenario, phase=phase,
                            request_id=request_id, replayed=True, secrets=self.secret_values)
        return receipt

    def scenario_case(self, scenario):
        from uuid import uuid4

        self.progress("actual_cli_setup_" + scenario)
        _, previous = self.journal()
        before = self.direct_facts()
        setup_id = str(uuid4())
        receipt = self.fault_cli("setup", scenario=scenario, request_id=setup_id)
        direct = self.direct_facts()
        assert_same_resource_identities(before, direct)
        phase = "idle" if scenario == "F00" else "faulted"
        assert_fault_result(receipt, direct, self.manifest, action="setup", scenario=scenario, phase=phase,
                            request_id=setup_id, secrets=self.secret_values)
        entries, current = self.save_journal(scenario + "-setup")
        assert_existing_journal_bytes_preserved(previous, current)
        assert_completed_operation(entries, action="setup", scenario=scenario, request_id=setup_id, resources=self.resources)
        self.replay("setup", scenario, setup_id, phase)

        self.progress("actual_cli_verify_" + scenario)
        verified = self.fault_cli("verify", scenario=scenario)
        assert_fault_result(verified, self.direct_facts(), self.manifest, action="verify", scenario=scenario,
                            phase=phase, secrets=self.secret_values)
        assert self.journal()[1] == current

        self.progress("actual_cli_reset_" + scenario)
        reset_id = str(uuid4())
        reset = self.fault_cli("reset", request_id=reset_id)
        restored = self.direct_facts()
        assert_same_resource_identities(before, restored)
        assert_fault_result(reset, restored, self.manifest, action="reset", scenario=scenario, phase="idle",
                            request_id=reset_id, secrets=self.secret_values)
        entries, reset_bytes = self.save_journal(scenario + "-reset")
        assert_existing_journal_bytes_preserved(current, reset_bytes)
        assert_completed_operation(entries, action="reset", scenario=scenario, request_id=reset_id, resources=self.resources)
        self.refresh_data_clients_and_wait()
        task = self.new_completed_task(scenario + "-after-product-reset")
        self.replay("reset", scenario, reset_id, "idle")
        assert self.manifest_path.read_bytes() == self.manifest_bytes
        self.record["cases"][scenario] = {"passed": True, "setup_request_id": setup_id,
                                           "reset_request_id": reset_id, "new_completed_task_id": task["task_id"],
                                           "same_container_ids": True, "journal_events": len(entries)}

    def actual_lock_case(self):
        from concurrent.futures import ThreadPoolExecutor

        self.progress("real_second_process_lock_conflict")
        process, _ = self.spawn_child(["-c", LOCK_PROGRAM, str(self.control_root), self.owner], stdin=True)
        try:
            pool = ThreadPoolExecutor(max_workers=1)
            try:
                line = pool.submit(process.stdout.readline).result(timeout=15)
            except BaseException:
                if process.poll() is None:
                    process.kill()
                raise
            finally:
                # A timeout must kill the owned process before waiting for its
                # pipe-reader thread, otherwise executor shutdown can hang.
                pool.shutdown(wait=True, cancel_futures=True)
            holder = json.loads(line)
            holder["spawn_pid"] = process.pid
            before, (_, old) = self.direct_facts(), self.journal()
            rejected = self.fault_cli("verify", expected_exit=2, expected_code="control_busy")
            after, (_, new) = self.direct_facts(), self.journal()
            assert_real_lock_conflict(holder, rejected, old, new, before, after)
            process.stdin.write(b"release\n")
            process.stdin.flush()
            stdout, stderr = self.finish_child(process, timeout=15)
            assert process.returncode == 0 and json.loads(stdout)["phase"] == "released" and not stderr
            self.save("actual-lock-conflict.json", {"holder": holder, "receipt": rejected,
                                                    "before": before, "after": after, "lock_file_identity": self.lock_identity()})
        finally:
            if process.poll() is None:
                process.kill()
                process.communicate()
        check = self.fault_cli("verify", scenario="F00")
        assert_fault_result(check, self.direct_facts(), self.manifest, action="verify", scenario="F00",
                            phase="idle", secrets=self.secret_values)
        self.record["cases"]["real_process_lock_conflict_and_release"] = {"passed": True}

    def actual_crash_case(self):
        from uuid import uuid4

        self.progress("actual_fixed_stop_then_process_exit_before_result_commit")
        _, previous = self.journal()
        crash_id = str(uuid4())
        started = datetime.now(UTC).isoformat()
        process, executable = self.spawn_child(["-c", CRASH_PROGRAM, str(self.control_root), self.owner, crash_id])
        stdout, stderr = self.finish_child(process)
        receipt = {"entrypoint": "actual_controller_post_send_crash", "exit_code": process.returncode,
                   "spawn_pid": process.pid, "driver_pid": self.driver_process_id, "executable": executable,
                   "program_sha256": sha256(CRASH_PROGRAM.encode()).hexdigest(), "started_at": started,
                   "finished_at": datetime.now(UTC).isoformat(), "stdout_bytes": len(stdout), "stdout_sha256": sha256(stdout).hexdigest(),
                   "stderr_bytes": len(stderr), "stderr_sha256": sha256(stderr).hexdigest(),
                   "stderr_safe": b"Traceback" not in stderr and all(secret.encode() not in stderr for secret in self.secret_values)}
        self.save("post-send-crash-receipt.json", receipt)
        entries, crashed = self.save_journal("post-send-crash")
        direct = self.direct_facts()
        assert_real_post_send_crash(receipt, entries, direct, request_id=crash_id, worker_id=self.resources["worker"])
        assert_existing_journal_bytes_preserved(previous, crashed)
        verify = self.fault_cli("verify")
        assert_fault_result(verify, self.direct_facts(), self.manifest, action="verify", scenario="F01",
                            phase="unknown", secrets=self.secret_values)
        before = self.direct_facts()
        rejected = self.fault_cli("setup", scenario="F01", request_id=crash_id,
                                  expected_exit=2, expected_code="control_unknown")
        assert_readonly_replay(before, self.direct_facts(), crashed, self.journal()[1], scenario="F01")
        self.save("unknown-original-request-refused.json", rejected)
        reset_id = str(uuid4())
        reset = self.fault_cli("reset", request_id=reset_id)
        assert_fault_result(reset, self.direct_facts(), self.manifest, action="reset", scenario="F01",
                            phase="idle", request_id=reset_id, secrets=self.secret_values)
        entries, recovered = self.save_journal("unknown-reset")
        assert_existing_journal_bytes_preserved(crashed, recovered)
        assert_unknown_reset_preserves_original(entries, old_request=crash_id, reset_request=reset_id, resources=self.resources)
        self.refresh_data_clients_and_wait()
        task = self.new_completed_task("unknown-after-product-reset")
        self.record["cases"]["post_send_process_crash_unknown_and_new_reset"] = {
            "passed": True, "old_request_id": crash_id, "new_reset_request_id": reset_id,
            "new_completed_task_id": task["task_id"], "original_journal_bytes_preserved": True,
        }

    def run(self):
        try:
            self.snapshot_sources()
            self.fault_source_proof("initial")
            self.image_lock_proof()
            self.prepare_services()
            self.new_completed_task("before-fault-controls")
            registered = super().cli("register")
            self.manifest = registered["stdout_json"]
            self.manifest_path = self.control_root / self.owner / "manifest.json"
            self.manifest_bytes = self.manifest_path.read_bytes()
            assert json.loads(self.manifest_bytes) == self.manifest
            baseline = self.direct_facts()
            l3a.assert_registered_manifest(self.manifest, baseline, instance_id=self.owner, project=self.project,
                                           environment_id=self.environment_id, owner_id=str(UUID(self.owner)),
                                           queue=self.queue, worker_name=self.worker_name, resources=self.resources,
                                           receipt=registered, secrets=self.secret_values)
            for scenario in SCENARIOS:
                self.scenario_case(scenario)
                if scenario == "F00":
                    lock_identity = self.lock_identity()
                    self.actual_lock_case()
            self.actual_crash_case()
            assert self.lock_identity() == lock_identity
            assert self.manifest_path.read_bytes() == self.manifest_bytes
            self.fault_source_proof("final")
            assert self.fault_driver_hash == sha256(Path(__file__).read_bytes()).hexdigest()
            self.record["status"] = "passed_actual_l3b_fixed_faults_and_unknown_recovery"
        except BaseException as exc:
            self.record["status"] = "blocked_precondition" if isinstance(exc, l3a.l2.l1.LiveCheckBlocked) else "failed"
            self.record["failure"] = {"stage": self.stage, "error_type": type(exc).__name__}
            if isinstance(exc, AssertionError):
                trace, locations = exc.__traceback__, []
                while trace is not None:
                    if Path(trace.tb_frame.f_code.co_filename).resolve() == Path(__file__).resolve():
                        locations.append({"function": trace.tb_frame.f_code.co_name, "line": trace.tb_lineno})
                    trace = trace.tb_next
                self.record["failure"]["assertion_locations"] = locations
        finally:
            self.collect_diagnostics()
            self.cleanup()
            if self.record["status"] == "passed_actual_l3b_fixed_faults_and_unknown_recovery":
                try:
                    assert_fault_cleanup(self.record["cleanup"], self.resources)
                except AssertionError:
                    self.record["status"] = "failed_cleanup"
            self.record["finished_at"] = datetime.now(UTC).isoformat()
            self.save("acceptance.json", self.record)
            self.save("checksums.json", {path.relative_to(self.output).as_posix(): sha256(path.read_bytes()).hexdigest()
                                         for path in sorted(self.output.rglob("*")) if path.is_file() and path.name != "checksums.json"})
        print(json.dumps({"status": self.record["status"], "output": str(self.output),
                          "cleanup": self.record["cleanup"]["all_owned_resources_absent"]}), flush=True)
        return 0 if self.record["status"] == "passed_actual_l3b_fixed_faults_and_unknown_recovery" else 1


def main():
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    proof = frozen_proof()
    if not args.execute:
        print(json.dumps({"status": "dry_run_no_resources_created", "assertions": proof,
                          "planned_resources": ["network", *ROLES], "scenarios": list(SCENARIOS),
                          "actual_model_calls": False, "agent_database_access": False,
                          "additional_cases": ["real_process_lock_conflict", "actual_stop_then_process_exit78"]}))
        return 0
    allowed = (PROJECT_ROOT / "artifacts/support-agent/S6").resolve()
    if args.output is None:
        parser.error("--execute requires a fresh S6 output directory")
    output = args.output.resolve()
    if output == allowed or not output.is_relative_to(allowed) or output.exists():
        parser.error("--output must be a fresh directory strictly inside S6")
    output.mkdir(parents=True, exist_ok=False)
    try:
        driver = FaultCheck(output, image_id=l3a.l2.l1.APP_IMAGE)
    except Exception as exc:
        (output / "acceptance.json").write_text(json.dumps({"status": "blocked_precondition", "stage": "initialization",
                                                           "error_type": type(exc).__name__, "resources_created": False}) + "\n", encoding="utf-8")
        return 1
    return driver.run()


if __name__ == "__main__":
    raise SystemExit(main())
