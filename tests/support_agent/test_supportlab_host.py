"""L3a read-only host adapters; subprocess probes below do not run Docker."""

import asyncio
import copy
import json
import sys
import time
import traceback
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from uuid import UUID

import pytest

from techresearch.supportlab_host import DockerInspector, check_lab, register_lab
from techresearch.supportlab_manifest import LabControlError, LabManifest

ROLES = ("api", "mcp", "worker", "redis", "postgres", "downstream")
OWNER_LABEL = "techresearch.acceptance_owner"
ROLE_LABEL = "techresearch.acceptance_role"
PROJECT_LABEL = "com.docker.compose.project"
PRIVATE = "synthetic-private-inspect-password-must-not-escape"


def _id(value):
    return sha256(value.encode()).hexdigest()


@pytest.fixture
def lab():
    instance = "3bc9274db3814f9a9b0a2465cb63f472"
    project = "supportlab-host-" + instance[:12]
    network_id = _id("l3a-host-network")
    labels = {OWNER_LABEL: instance, PROJECT_LABEL: project}
    containers = {}
    for role in ROLES:
        containers[role] = {
            "Id": _id("l3a-host-container-" + role),
            "Image": "sha256:" + _id("l3a-host-image-" + role),
            "Config": {"Labels": {**labels, ROLE_LABEL: role}},
            "HostConfig": {"RestartPolicy": {"Name": "no"}, "NetworkMode": network_id},
            "State": {"Status": "running", "Running": True, "Paused": False,
                      "Restarting": False, "Dead": False},
            "NetworkSettings": {"Networks": {project: {"NetworkID": network_id}}},
        }
    return {
        "instance_id": instance, "project": project, "environment_id": "supportlab-host-test",
        "owner_id": str(UUID("28c59960-9a28-4ccb-bb89-1bbcb3825ba8")),
        "queue": "supportlab.host-test", "worker_name": "supportlab@host-test",
        "daemon_id": "opaque-docker-daemon:host-test", "containers": containers,
        "container_ids": {role: item["Id"] for role, item in containers.items()},
        "network_id": network_id,
        "network": {"Id": network_id, "Name": project, "Driver": "bridge", "Scope": "local",
                    "Internal": True, "Labels": {**labels, ROLE_LABEL: "network"},
                    "Containers": {item["Id"]: {"Name": project + "-" + role}
                                   for role, item in containers.items()}},
    }


class MemoryStore:
    def __init__(self):
        self.saved = []
        self.loaded = []

    def save(self, manifest):
        self.saved.append(manifest)

    def load(self, instance_id):
        self.loaded.append(instance_id)
        assert self.saved and self.saved[-1].instance_id == instance_id
        return self.saved[-1]


class ObservedDocker:
    """Explicit fake snapshots, not evidence of actual container ownership."""

    def __init__(self, lab, *, end_daemon=None):
        self.lab = copy.deepcopy(lab)
        self.calls = []
        self.daemons = 0
        self.end_daemon = end_daemon
        self.error_at = None

    async def daemon_id(self):
        self.calls.append(("daemon",))
        self.daemons += 1
        return (self.end_daemon if self.end_daemon is not None and self.daemons % 2 == 0
                else self.lab["daemon_id"])

    async def inspect_container(self, container_id):
        self.calls.append(("container", container_id))
        if container_id == self.error_at:
            raise LabControlError("docker_unavailable")
        return copy.deepcopy(next(item for item in self.lab["containers"].values()
                                  if item["Id"] == container_id))

    async def inspect_network(self, network_id):
        self.calls.append(("network", network_id))
        assert network_id == self.lab["network_id"]
        return copy.deepcopy(self.lab["network"])


def register_inputs(lab, store, docker):
    return {name: lab[name] for name in ("instance_id", "project", "environment_id", "owner_id",
                                         "queue", "worker_name", "container_ids", "network_id")} | {
        "store": store, "docker": docker,
    }


def assert_complete_sample(calls, lab):
    assert len(calls) == 9 and calls[0] == calls[-1] == ("daemon",)
    assert set(calls[1:7]) == {("container", value) for value in lab["container_ids"].values()}
    assert calls[7] == ("network", lab["network_id"])


async def test_register_uses_actual_snapshots_then_saves_only_valid_manifest(lab):
    docker, store = ObservedDocker(lab), MemoryStore()
    before = datetime.now(UTC)
    result = await register_lab(**register_inputs(lab, store, docker))
    assert isinstance(result, LabManifest)
    assert store.saved == [result] and store.loaded == []
    assert result.daemon_id == lab["daemon_id"]
    assert result.network_id == lab["network_id"]
    assert set(result.resources) == set(ROLES)
    assert before <= result.created_at <= datetime.now(UTC)
    assert_complete_sample(docker.calls, lab)


async def test_check_loads_same_manifest_and_samples_instead_of_reusing_register_state(lab):
    docker, store = ObservedDocker(lab), MemoryStore()
    manifest = await register_lab(**register_inputs(lab, store, docker))
    docker.calls.clear()
    worker = docker.lab["containers"]["worker"]
    worker["State"].update(Status="exited", Running=False)
    docker.lab["network"]["Containers"].pop(worker["Id"])
    result = await check_lab(instance_id=lab["instance_id"], store=store, docker=docker)
    assert store.loaded == [lab["instance_id"]] and store.saved == [manifest]
    assert result["schema_version"] == "supportlab-control-inspection-v1"
    assert result["resources"]["worker"]["running"] is False
    assert result["resources"]["worker"]["status"] == "exited"
    assert_complete_sample(docker.calls, lab)


@pytest.mark.parametrize("operation", ["register", "check"])
async def test_sampling_rejects_daemon_change_and_does_not_publish_a_second_manifest(lab, operation):
    docker, store = ObservedDocker(lab), MemoryStore()
    if operation == "check":
        await register_lab(**register_inputs(lab, store, docker))
        docker.calls.clear()
    docker.end_daemon = "foreign-daemon"
    saved = list(store.saved)
    with pytest.raises(LabControlError):
        if operation == "register":
            await register_lab(**register_inputs(lab, store, docker))
        else:
            await check_lab(instance_id=lab["instance_id"], store=store, docker=docker)
    assert store.saved == saved
    assert_complete_sample(docker.calls, lab)


@pytest.mark.parametrize("change", ["foreign_owner", "foreign_image", "unknown_network_member"])
async def test_check_revalidates_identity_and_never_replaces_registered_ids(lab, change):
    docker, store = ObservedDocker(lab), MemoryStore()
    manifest = await register_lab(**register_inputs(lab, store, docker))
    docker.calls.clear()
    if change == "foreign_owner":
        docker.lab["containers"]["worker"]["Config"]["Labels"][OWNER_LABEL] = "f" * 32
    elif change == "foreign_image":
        docker.lab["containers"]["mcp"]["Image"] = "sha256:" + "f" * 64
    else:
        docker.lab["network"]["Containers"][_id("unregistered")] = {"Name": "techresearch-api"}
    with pytest.raises(LabControlError):
        await check_lab(instance_id=lab["instance_id"], store=store, docker=docker)
    assert store.saved == [manifest]
    assert manifest.resources["worker"].container_id == lab["container_ids"]["worker"]


@pytest.mark.parametrize("change", ["short_container", "name_container", "missing_role", "extra_role",
                                   "duplicate_container", "short_network", "duplicate_network"])
async def test_register_invalid_selection_is_rejected_before_any_docker_command(lab, change):
    docker, store = ObservedDocker(lab), MemoryStore()
    values = register_inputs(copy.deepcopy(lab), store, docker)
    if change == "short_container":
        values["container_ids"]["worker"] = lab["container_ids"]["worker"][:12]
    elif change == "name_container":
        values["container_ids"]["worker"] = "supportlab-worker"
    elif change == "missing_role":
        values["container_ids"].pop("worker")
    elif change == "extra_role":
        values["container_ids"]["bootstrap"] = _id("bootstrap")
    elif change == "duplicate_container":
        values["container_ids"]["worker"] = values["container_ids"]["api"]
    elif change == "short_network":
        values["network_id"] = lab["network_id"][:12]
    else:
        values["network_id"] = values["container_ids"]["api"]
    with pytest.raises(LabControlError):
        await register_lab(**values)
    assert docker.calls == [] and store.saved == []


async def test_register_inspection_failure_never_publishes_partial_manifest(lab):
    docker, store = ObservedDocker(lab), MemoryStore()
    docker.error_at = lab["container_ids"]["worker"]
    with pytest.raises(LabControlError) as exc:
        await register_lab(**register_inputs(lab, store, docker))
    assert exc.value.code == "docker_unavailable"
    assert not store.saved


async def test_check_result_and_manifest_contain_no_unselected_inspection_secrets(lab):
    docker, store = ObservedDocker(lab), MemoryStore()
    for item in docker.lab["containers"].values():
        item["Config"].update(Env=["PASSWORD=" + PRIVATE], Cmd=[PRIVATE])
        item["Args"] = [PRIVATE]
        item["Mounts"] = [{"Source": PRIVATE}]
        item["Config"]["Labels"]["private-label"] = PRIVATE
    manifest = await register_lab(**register_inputs(lab, store, docker))
    result = await check_lab(instance_id=lab["instance_id"], store=store, docker=docker)
    text = json.dumps({"manifest": manifest.model_dump(mode="json"), "observation": result})
    assert PRIVATE not in text
    assert all(marker not in text for marker in ("Env", "Args", "Mounts", "private-label"))


class ImmediateProcess:
    def __init__(self, stdout, *, stderr=b"", returncode=0):
        self.stdin = None
        self.stdout, self.stderr = asyncio.StreamReader(), asyncio.StreamReader()
        self.stdout.feed_data(stdout)
        self.stdout.feed_eof()
        self.stderr.feed_data(stderr)
        self.stderr.feed_eof()
        self.returncode = returncode
        self.killed = False

    def kill(self):
        self.killed = True
        self.returncode = -9

    async def wait(self):
        return self.returncode


def spawn_payload(payload, *, stderr=b"", returncode=0):
    calls = []

    async def spawn(*args, **kwargs):
        calls.append((args, kwargs))
        return ImmediateProcess(payload, stderr=stderr, returncode=returncode)

    return spawn, calls


def assert_readonly_argv(call, kind, identity=None):
    args, options = call
    assert Path(args[0]).stem.lower() == "docker"
    assert options.get("shell", False) is False
    assert options["stdout"] == options["stderr"] == asyncio.subprocess.PIPE
    assert "--format" in args
    template = args[args.index("--format") + 1]
    assert not any(field in template for field in (".Env", ".Args", ".Mounts"))
    assert not any(word in args for word in ("stop", "start", "restart", "exec", "rm", "kill", "compose"))
    if kind == "daemon":
        assert args[1] == "info"
    else:
        assert args[1:3] == (kind, "inspect")
        assert args.count(identity) == 1


@pytest.mark.parametrize("kind", ["daemon", "container", "network"])
async def test_inspector_uses_only_fixed_readonly_commands_and_returns_json(lab, kind):
    value = lab["daemon_id"] if kind == "daemon" else lab["containers"]["api"] if kind == "container" else lab["network"]
    spawn, calls = spawn_payload(json.dumps(value).encode())
    inspector = DockerInspector(spawn=spawn)
    if kind == "daemon":
        result = await inspector.daemon_id()
        identity = None
    else:
        identity = lab["container_ids"]["api"] if kind == "container" else lab["network_id"]
        result = await getattr(inspector, "inspect_" + kind)(identity)
    assert result == value and len(calls) == 1
    assert_readonly_argv(calls[0], kind, identity)


def test_inspector_has_no_general_or_mutating_command_surface():
    inspector = DockerInspector()
    assert not any(hasattr(inspector, name) for name in
                   ("run", "command", "execute", "start", "stop", "restart", "remove", "exec"))


@pytest.mark.parametrize("value", [True, 0, -1, 10.001, float("nan"), float("inf")])
def test_inspector_rejects_invalid_total_budgets(value):
    with pytest.raises((ValueError, LabControlError)):
        DockerInspector(timeout_seconds=value)


@pytest.mark.parametrize("method", ["inspect_container", "inspect_network"])
@pytest.mark.parametrize("identity", ["a" * 12, "supportlab-worker", "a" * 63 + ";", "--help", True])
async def test_inspector_rejects_nonfull_ids_before_spawn(method, identity):
    spawn, calls = spawn_payload(b"{}")
    with pytest.raises(LabControlError):
        await getattr(DockerInspector(spawn=spawn), method)(identity)
    assert calls == []


@pytest.mark.parametrize("payload", [b"not-json", b"\xff", b"[]", b"{}", b"null", b"NaN",
                                      b'""', b'" "', b'{"id":1,"id":2}'])
async def test_inspector_rejects_invalid_daemon_response_without_raw_output(payload):
    spawn, _ = spawn_payload(payload, stderr=PRIVATE.encode())
    with pytest.raises(LabControlError) as exc:
        await DockerInspector(spawn=spawn).daemon_id()
    assert exc.value.code == "docker_response_invalid"
    assert PRIVATE not in "".join(traceback.format_exception(exc.value))


@pytest.mark.parametrize("method", ["inspect_container", "inspect_network"])
@pytest.mark.parametrize("payload", [b"[]", b'"value"', b"null", b'{"Id":"one","Id":"two"}', b'{"bad":NaN}'])
async def test_inspector_rejects_nonobject_or_ambiguous_inspection_response(method, payload):
    spawn, _ = spawn_payload(payload)
    with pytest.raises(LabControlError) as exc:
        await getattr(DockerInspector(spawn=spawn), method)(_id("target"))
    assert exc.value.code == "docker_response_invalid"


async def test_inspector_nonzero_exit_and_spawn_failure_hide_original_error():
    spawn, _ = spawn_payload(PRIVATE.encode(), stderr=PRIVATE.encode(), returncode=1)
    with pytest.raises(LabControlError) as nonzero:
        await DockerInspector(spawn=spawn).daemon_id()
    assert nonzero.value.code == "docker_unavailable"

    async def failed(*args, **kwargs):
        raise OSError(PRIVATE)

    with pytest.raises(LabControlError) as missing:
        await DockerInspector(spawn=failed).daemon_id()
    assert missing.value.code == "docker_unavailable"
    for error in (nonzero.value, missing.value):
        assert PRIVATE not in "".join(traceback.format_exception(error))


async def wait_created(created, task):
    async def wait():
        while not created:
            if task.done():
                await task
                pytest.fail("operation ended before its explicitly injected process was spawned")
            await asyncio.sleep(0.005)
    await asyncio.wait_for(wait(), timeout=3)


def real_python_spawn(program, created):
    async def spawn(*args, **kwargs):
        selected = {key: value for key, value in kwargs.items()
                    if key in {"stdout", "stderr", "stdin", "limit", "env"}}
        process = await asyncio.create_subprocess_exec(sys.executable, "-I", "-c", program, **selected)
        created.append(process)
        return process
    return spawn


async def cleanup_children(children):
    for child in children:
        if child.returncode is None:
            child.kill()
        await asyncio.gather(child.stdout.read(), child.stderr.read(), child.wait())


async def test_real_python_process_total_timeout_kills_and_reaps_owned_child():
    """Real OS deadline, deliberately substituted Python child, no Docker call."""
    children = []
    spawn = real_python_spawn("import time; time.sleep(30)", children)
    started = time.monotonic()
    try:
        with pytest.raises(LabControlError) as exc:
            await DockerInspector(timeout_seconds=0.3, spawn=spawn).daemon_id()
        assert exc.value.code == "docker_timeout"
        assert children and children[0].returncode is not None
        assert time.monotonic() - started < 2
    finally:
        await cleanup_children(children)


@pytest.mark.parametrize("fd,size", [(1, 1024 * 1024 + 1), (2, 8193)])
async def test_real_python_oversized_output_is_bounded_before_timeout_and_child_is_reaped(fd, size):
    children = []
    program = f"import os,time; os.write({fd}, b'x'*{size}); time.sleep(30)"
    spawn = real_python_spawn(program, children)
    started = time.monotonic()
    try:
        with pytest.raises(LabControlError) as exc:
            await DockerInspector(timeout_seconds=2, spawn=spawn).daemon_id()
        assert exc.value.code == "docker_response_invalid"
        assert children and children[0].returncode is not None
        assert time.monotonic() - started < 1.5
    finally:
        await cleanup_children(children)


async def test_real_python_process_external_cancel_is_propagated_after_reaping():
    children = []
    spawn = real_python_spawn("import time; time.sleep(30)", children)
    task = asyncio.create_task(DockerInspector(spawn=spawn).daemon_id())
    try:
        await wait_created(children, task)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert children[0].returncode is not None
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        await cleanup_children(children)


async def test_cancel_during_actual_spawn_still_obtains_and_reaps_child():
    children, returned = [], asyncio.Event()
    real_spawn = real_python_spawn("import time; time.sleep(30)", children)

    async def delayed_spawn(*args, **kwargs):
        child = await real_spawn(*args, **kwargs)
        await returned.wait()
        return child

    task = asyncio.create_task(DockerInspector(spawn=delayed_spawn).daemon_id())
    try:
        await wait_created(children, task)
        task.cancel()
        returned.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, timeout=2)
        assert children[0].returncode is not None
    finally:
        returned.set()
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        await cleanup_children(children)
