"""Host binding contracts against real local files and explicit Docker facts.

These tests never contact Docker. The saved binding, journal lock and runtime
file are real; Docker observations are a controlled boundary, not live proof.
"""

import asyncio
import copy
import json
import os
from contextlib import contextmanager
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest

from techresearch.supportlab_control_files import ManifestStore
from techresearch.supportlab_delay import DelayFile
from techresearch.supportlab_delay_binding import DelayBindingStore, binding_fingerprint
from techresearch.supportlab_delay_host import (
    DelayBindingManager,
    DelayMountInspector,
    prepare_delay_directory,
)
from techresearch.supportlab_fault_journal import FaultJournal, build_plan
from techresearch.supportlab_manifest import LabControlError, LabManifest, verify_manifest

ROLES = ("api", "mcp", "worker", "redis", "postgres", "downstream")
DESTINATION = "/app/supportlab-delay"
PRIVATE = "private-synthetic-mount-and-host-path-must-not-escape"


def mount(source, destination=DESTINATION, *, writable=False, kind="bind"):
    return {"Type": kind, "Source": str(source), "Destination": destination, "RW": writable}


def journal_bytes(environment):
    folder = environment.control / environment.manifest.instance_id / "journal"
    return {path.name: path.read_bytes() for path in folder.glob("*.json")}


def binding_path(environment):
    return environment.control / environment.manifest.instance_id / "delay-binding-v1.json"


@pytest.fixture
def environment(tmp_path):
    instance = uuid4().hex
    control, runtime = tmp_path / "control", tmp_path / "runtime"
    manifest = LabManifest.model_validate_json(json.dumps({
        "schema_version": "supportlab-control-manifest-v1", "instance_id": instance,
        "project": "supportlab-binding-test", "environment_id": "supportlab",
        "owner_id": str(uuid4()), "queue": "supportlab.binding", "worker_name": "supportlab@binding",
        "daemon_id": "binding-daemon", "network_id": "f" * 64,
        "created_at": datetime.now(UTC).isoformat(),
        "resources": {role: {"container_id": format(index, "064x"),
                              "image_id": "sha256:" + format(index + 20, "064x")}
                      for index, role in enumerate(ROLES, 1)},
    }))
    actual_store = ManifestStore(control)
    actual_store.save(manifest)

    class Store:
        root = control
        override = None

        def load(self, selected):
            return self.override or actual_store.load(selected)

    class Journal:
        root = control
        held = False
        backend = FaultJournal(control)

        @contextmanager
        def locked(self, selected):
            with self.backend.locked(selected) as locked:
                self.held = True
                try:
                    yield locked
                finally:
                    self.held = False

    store, journal = Store(), Journal()
    labels = {"techresearch.acceptance_owner": instance,
              "com.docker.compose.project": manifest.project}
    containers = {
        role: {"Id": item.container_id, "Image": item.image_id,
               "Config": {"Labels": labels | {"techresearch.acceptance_role": role}},
               "State": {"Running": True, "Status": "running", "Paused": False,
                         "Restarting": False, "Dead": False},
               "HostConfig": {"NetworkMode": manifest.network_id, "RestartPolicy": {"Name": "no"}},
               "NetworkSettings": {"Networks": {"binding-network": {"NetworkID": manifest.network_id}}}}
        for role, item in manifest.resources.items()
    }
    network = {"Id": manifest.network_id, "Name": "binding-network",
               "Labels": labels | {"techresearch.acceptance_role": "network"},
               "Containers": {item.container_id: {} for item in manifest.resources.values()}}

    class Inspector:
        calls = []

        async def daemon_id(self):
            assert journal.held
            self.calls.append(("daemon",))
            return manifest.daemon_id

        async def inspect_container(self, identity):
            assert journal.held
            self.calls.append(("container", identity))
            return copy.deepcopy(next(value for value in containers.values() if value["Id"] == identity))

        async def inspect_network(self, identity):
            assert journal.held and identity == manifest.network_id
            self.calls.append(("network", identity))
            return copy.deepcopy(network)

    class Mounts:
        calls = []
        on_read = None

        def __init__(self):
            self.facts = {role: [] for role in ROLES}
            self.facts["downstream"] = [mount(runtime)]

        async def inspect_mounts(self, identity):
            assert journal.held
            self.calls.append(identity)
            role = next(role for role, item in manifest.resources.items() if item.container_id == identity)
            if self.on_read is not None:
                self.on_read(role)
            return {"Id": identity, "Mounts": copy.deepcopy(self.facts[role])}

    class Bindings:
        root = control
        actual = DelayBindingStore(control)
        saves = []
        failure = None

        def load(self, identity):
            assert journal.held
            return self.actual.load(identity)

        def save(self, value):
            assert journal.held, "the immutable registration must remain inside the instance lock"
            self.saves.append(value)
            if self.failure is not None:
                raise self.failure
            return self.actual.save(value)

    delay = DelayFile(runtime, instance)
    delay.create()
    inspector, mounts, bindings = Inspector(), Mounts(), Bindings()
    manager = DelayBindingManager(store, journal, binding_store=bindings,
                                  inspector=inspector, mount_inspector=mounts)
    return SimpleNamespace(manifest=manifest, control=control, runtime=runtime, delay=delay,
                           store=store, journal=journal, inspector=inspector, mounts=mounts,
                           bindings=bindings, manager=manager, containers=containers, network=network)


def assert_public(result, environment, *, action, milliseconds=0):
    assert set(result) == {"schema_version", "action", "instance_id", "binding_sha256",
                          "downstream_id", "delay_ms", "mount_verified"}
    assert result["schema_version"] == "supportlab-delay-binding-result-v1"
    assert result["action"] == action and result["instance_id"] == environment.manifest.instance_id
    assert result["downstream_id"] == environment.manifest.resources["downstream"].container_id
    assert result["delay_ms"] == milliseconds and type(result["delay_ms"]) is int
    assert result["mount_verified"] is True
    assert str(environment.runtime) not in json.dumps(result)
    assert str(environment.control) not in json.dumps(result) and PRIVATE not in json.dumps(result)


def test_prepare_is_exclusive_and_never_resets_an_existing_delay(tmp_path):
    instance, runtime, control = uuid4().hex, tmp_path / "runtime", tmp_path / "control"
    result = prepare_delay_directory(instance, runtime, control_root=control)
    assert result == {"schema_version": "supportlab-delay-preparation-v1",
                      "instance_id": instance, "delay_ms": 0, "created": True}
    item = DelayFile(runtime, instance)
    item.set(5000)
    before = (runtime / "delay.json").read_bytes()
    with pytest.raises(ValueError):
        prepare_delay_directory(instance, runtime, control_root=control)
    assert item.read() == 5000 and (runtime / "delay.json").read_bytes() == before
    assert not control.exists()


@pytest.mark.parametrize("relationship", ["same", "inside", "parent"])
def test_prepare_refuses_runtime_and_control_overlap_before_creating_files(tmp_path, relationship):
    control = tmp_path / "control" / "private"
    runtime = {"same": control, "inside": control / "runtime", "parent": control.parent}[relationship]
    with pytest.raises(ValueError):
        prepare_delay_directory(uuid4().hex, runtime, control_root=control)
    assert not runtime.exists()


class Process:
    def __init__(self, raw):
        self.stdout, self.stderr = asyncio.StreamReader(), asyncio.StreamReader()
        self.stdout.feed_data(raw)
        self.stdout.feed_eof()
        self.stderr.feed_eof()
        self.returncode = 0

    async def wait(self):
        return self.returncode

    def kill(self):
        self.returncode = -9


async def test_mount_reader_uses_only_the_fixed_full_identity_command_and_private_projection(tmp_path):
    identity, calls = "a" * 64, []
    facts = {"Id": identity, "Mounts": [mount(tmp_path)]}

    async def spawn(*args, **kwargs):
        calls.append((args, kwargs))
        return Process(json.dumps(facts).encode())

    result = await DelayMountInspector(spawn=spawn).inspect_mounts(identity)
    assert result == facts and len(calls) == 1
    arguments, options = calls[0]
    assert arguments[:5] == ("docker", "container", "inspect", identity, "--format")
    assert len(arguments) == 6 and options.get("shell", False) is False
    assert all(field in arguments[5] for field in ("Id", "Mounts", "Type", "Source", "Destination", "RW"))
    assert "Env" not in arguments[5] and "Config" not in arguments[5] and "{{json .}}" not in arguments[5]


@pytest.mark.parametrize("change", ["foreign_id", "extra_private_fields", "non_bool_rw", "too_many_mounts"])
async def test_mount_reader_rejects_untrusted_identity_or_shape(tmp_path, change):
    identity = "a" * 64
    facts = {"Id": identity, "Mounts": [mount(tmp_path)]}
    if change == "foreign_id":
        facts["Id"] = "b" * 64
    elif change == "extra_private_fields":
        facts["Env"] = [PRIVATE]
    elif change == "non_bool_rw":
        facts["Mounts"][0]["RW"] = 0
    else:
        facts["Mounts"] *= 33

    async def spawn(*args, **kwargs):
        return Process(json.dumps(facts).encode())

    with pytest.raises(LabControlError) as failure:
        await DelayMountInspector(spawn=spawn).inspect_mounts(identity)
    assert failure.value.code in {"docker_response_invalid", "identity_mismatch"}
    assert PRIVATE not in str(failure.value)


async def test_mount_reader_refuses_partial_identity_before_spawning():
    calls = []

    async def forbidden(*args, **kwargs):
        calls.append(args)
        raise AssertionError("partial IDs cannot select resources")

    with pytest.raises(LabControlError):
        await DelayMountInspector(spawn=forbidden).inspect_mounts("a" * 12)
    assert calls == []


async def test_mount_reader_external_cancellation_reaps_the_owned_client():
    spawned = asyncio.Event()
    process = SimpleNamespace(stdout=asyncio.StreamReader(), stderr=asyncio.StreamReader(), returncode=None)
    ended = asyncio.Event()

    def kill():
        process.returncode = -9
        process.stdout.feed_eof()
        process.stderr.feed_eof()
        ended.set()

    async def wait():
        await ended.wait()
        return process.returncode

    process.kill, process.wait = kill, wait

    async def spawn(*args, **kwargs):
        spawned.set()
        return process

    pending = asyncio.create_task(DelayMountInspector(spawn=spawn).inspect_mounts("a" * 64))
    try:
        await asyncio.wait_for(spawned.wait(), timeout=1)
        pending.cancel()
        with pytest.raises(asyncio.CancelledError):
            await pending
        assert process.returncode == -9 and ended.is_set()
    finally:
        if not pending.done():
            pending.cancel()
        await asyncio.gather(pending, return_exceptions=True)


async def test_bind_and_check_use_the_instance_lock_fresh_resources_and_an_immutable_record(environment):
    env = environment
    manifest_path = env.control / env.manifest.instance_id / "manifest.json"
    original_manifest, original_journal = manifest_path.read_bytes(), journal_bytes(env)
    bound = await env.manager.bind(env.manifest.instance_id, env.runtime)
    assert_public(bound, env, action="bind")
    saved = env.bindings.actual.load(env.manifest.instance_id)
    assert bound["binding_sha256"] == binding_fingerprint(saved)
    assert set(env.mounts.calls) == {item.container_id for item in env.manifest.resources.values()}
    assert sum(call[0] == "daemon" for call in env.inspector.calls) >= 4
    before = binding_path(env).read_bytes(), binding_path(env).stat().st_mtime_ns
    env.delay.set(5000)
    checked = await env.manager.verify(env.manifest.instance_id)
    assert_public(checked, env, action="check", milliseconds=5000)
    assert checked["binding_sha256"] == bound["binding_sha256"]
    assert (binding_path(env).read_bytes(), binding_path(env).stat().st_mtime_ns) == before
    assert manifest_path.read_bytes() == original_manifest and journal_bytes(env) == original_journal
    assert not env.journal.held and len(env.bindings.saves) == 1


@pytest.mark.parametrize("change", ["writable", "single_file", "wrong_source", "parent_shadow", "child_shadow"])
async def test_bind_refuses_untrusted_target_mount_without_publishing(environment, tmp_path, change):
    env = environment
    selected = env.mounts.facts["downstream"][0]
    unrelated = tmp_path / "other" / "runtime"
    unrelated.mkdir(parents=True)
    if change == "writable":
        selected["RW"] = True
    elif change == "single_file":
        selected["Source"] = str(env.runtime / "delay.json")
    elif change == "wrong_source":
        selected["Source"] = str(unrelated)
    else:
        destination = "/app" if change == "parent_shadow" else DESTINATION + "/overrides"
        env.mounts.facts["downstream"].append(mount(unrelated, destination))
    before = (env.runtime / "delay.json").read_bytes()
    with pytest.raises(LabControlError) as failure:
        await env.manager.bind(env.manifest.instance_id, env.runtime)
    assert failure.value.code == "delay_binding_mismatch"
    assert not binding_path(env).exists() and not env.bindings.saves
    assert (env.runtime / "delay.json").read_bytes() == before and journal_bytes(env) == {}
    assert not env.journal.held


@pytest.mark.parametrize("leak", ["downstream_alias", "mcp_runtime", "worker_control"])
async def test_bind_refuses_registered_services_sharing_configuration_or_control(environment, leak):
    env = environment
    role, source = {
        "downstream_alias": ("downstream", env.runtime),
        "mcp_runtime": ("mcp", env.runtime),
        "worker_control": ("worker", env.control),
    }[leak]
    env.mounts.facts[role].append(mount(source, "/exposed-private-directory"))
    with pytest.raises(LabControlError) as failure:
        await env.manager.bind(env.manifest.instance_id, env.runtime)
    assert failure.value.code == "delay_binding_mismatch"
    assert not binding_path(env).exists() and not env.bindings.saves and not env.journal.held


def mark_journal(environment, *, succeeded):
    env = environment
    request, plan = str(uuid4()), build_plan("setup", "F01", env.manifest)
    with env.journal.locked(env.manifest) as locked:
        def observation():
            return verify_manifest(env.manifest, daemon_id=env.manifest.daemon_id,
                                   network=env.network, containers=env.containers)
        locked.append(request_id=request, action="setup", scenario="F01", kind="operation.intent",
                      plan=plan, observation=observation())
        if succeeded:
            locked.append(request_id=request, action="setup", scenario="F01", kind="step.intent",
                          plan=plan, step_index=0, observation=observation())
            env.containers["worker"]["State"].update(Running=False, Status="exited")
            env.network["Containers"].pop(env.manifest.resources["worker"].container_id)
            locked.append(request_id=request, action="setup", scenario="F01", kind="step.observed",
                          plan=plan, step_index=0, observation=observation(), sent=True)
            locked.append(request_id=request, action="setup", scenario="F01", kind="operation.succeeded",
                          plan=plan, observation=observation())


@pytest.mark.parametrize("precondition", ["nonzero", "container_stopped", "unknown"])
async def test_binding_does_not_adopt_a_fault_or_unknown_operation(environment, precondition):
    env = environment
    if precondition == "nonzero":
        env.delay.set(5000)
    elif precondition == "container_stopped":
        env.containers["worker"]["State"].update(Running=False, Status="exited")
        env.network["Containers"].pop(env.manifest.resources["worker"].container_id)
    else:
        mark_journal(env, succeeded=False)
    old_journal, old_file = journal_bytes(env), (env.runtime / "delay.json").read_bytes()
    with pytest.raises(LabControlError):
        await env.manager.bind(env.manifest.instance_id, env.runtime)
    assert not binding_path(env).exists() and not env.bindings.saves
    assert journal_bytes(env) == old_journal and (env.runtime / "delay.json").read_bytes() == old_file
    assert not env.journal.held


async def test_check_refuses_a_replaced_host_directory_even_when_new_contents_are_valid(environment):
    env = environment
    await env.manager.bind(env.manifest.instance_id, env.runtime)
    original = binding_path(env).read_bytes()
    archived = env.runtime.with_name("original-runtime-inode")
    env.runtime.rename(archived)
    env.runtime.mkdir()
    DelayFile(env.runtime, env.manifest.instance_id).create()
    with pytest.raises(LabControlError) as failure:
        await env.manager.verify(env.manifest.instance_id)
    assert failure.value.code == "delay_binding_mismatch"
    assert binding_path(env).read_bytes() == original and journal_bytes(env) == {}
    assert not env.journal.held


async def test_check_requires_the_original_mount_source_text_as_well_as_directory_identity(environment):
    env = environment
    await env.manager.bind(env.manifest.instance_id, env.runtime)
    env.mounts.facts["downstream"][0]["Source"] = str(env.runtime) + os.sep + "."
    with pytest.raises(LabControlError) as failure:
        await env.manager.verify(env.manifest.instance_id)
    assert failure.value.code == "delay_binding_mismatch"
    assert not env.journal.held


@pytest.mark.parametrize("succeeded", [False, True])
async def test_check_can_investigate_unknown_or_faulted_history_without_appending_success(environment, succeeded):
    env = environment
    await env.manager.bind(env.manifest.instance_id, env.runtime)
    mark_journal(env, succeeded=succeeded)
    before = journal_bytes(env), binding_path(env).read_bytes()
    result = await env.manager.verify(env.manifest.instance_id)
    assert_public(result, env, action="check")
    assert (journal_bytes(env), binding_path(env).read_bytes()) == before
    assert not env.journal.held


async def test_manifest_change_during_mount_reads_is_refused_before_publication(environment):
    env = environment

    def change_manifest(role):
        env.store.override = env.manifest.model_copy(update={"daemon_id": "different-registered-daemon"})

    env.mounts.on_read = change_manifest
    with pytest.raises(LabControlError):
        await env.manager.bind(env.manifest.instance_id, env.runtime)
    assert not binding_path(env).exists() and not env.bindings.saves and not env.journal.held


@pytest.mark.parametrize("action", ["bind", "check"])
async def test_manifest_change_during_final_resource_sample_cannot_publish_or_report_old_binding(
    environment, action,
):
    env = environment
    before = None
    if action == "check":
        await env.manager.bind(env.manifest.instance_id, env.runtime)
        before = binding_path(env).read_bytes()
    original_network = env.inspector.inspect_network
    reads = []

    async def read_network(identity):
        observed = await original_network(identity)
        reads.append(identity)
        if len(reads) == 2:
            env.store.override = env.manifest.model_copy(update={"daemon_id": "new-final-registration"})
        return observed

    env.inspector.inspect_network = read_network
    with pytest.raises(LabControlError) as error:
        if action == "bind":
            await env.manager.bind(env.manifest.instance_id, env.runtime)
        else:
            await env.manager.verify(env.manifest.instance_id)
    assert error.value.code == "identity_mismatch"
    assert len(reads) == 2 and not env.journal.held and journal_bytes(env) == {}
    if action == "bind":
        assert not binding_path(env).exists() and env.bindings.saves == []
    else:
        assert binding_path(env).read_bytes() == before and len(env.bindings.saves) == 1


async def test_existing_instance_lock_blocks_binding_before_resource_reads(environment):
    env = environment
    with env.journal.backend.locked(env.manifest):
        with pytest.raises(LabControlError) as failure:
            await env.manager.bind(env.manifest.instance_id, env.runtime)
    assert failure.value.code == "control_busy"
    assert env.inspector.calls == [] and env.mounts.calls == [] and not binding_path(env).exists()


async def test_cancelled_mount_read_releases_instance_lock_without_registration(environment):
    env = environment

    def cancel(role):
        raise asyncio.CancelledError

    env.mounts.on_read = cancel
    with pytest.raises(asyncio.CancelledError):
        await env.manager.bind(env.manifest.instance_id, env.runtime)
    assert not binding_path(env).exists() and not env.bindings.saves and not env.journal.held
    assert journal_bytes(env) == {}


async def test_binding_write_failure_preserves_runtime_and_journal(environment):
    env = environment
    env.bindings.failure = LabControlError("control_storage_error")
    before = (env.runtime / "delay.json").read_bytes(), journal_bytes(env)
    with pytest.raises(LabControlError) as failure:
        await env.manager.bind(env.manifest.instance_id, env.runtime)
    assert failure.value.code == "control_storage_error"
    assert len(env.bindings.saves) == 1 and not binding_path(env).exists()
    assert ((env.runtime / "delay.json").read_bytes(), journal_bytes(env)) == before
    assert not env.journal.held
