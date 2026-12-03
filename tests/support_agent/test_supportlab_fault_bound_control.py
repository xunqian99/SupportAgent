"""Bound fault operations through the formal controller and real local files.

Docker observations and container changes are explicit synthetic boundaries.
The runtime file, immutable binding, OS lock and journal are real. These tests
do not establish an actual downstream delay or worker timeout.
"""

import asyncio
import copy
import json
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from types import SimpleNamespace
from uuid import uuid4

import pytest

from techresearch.supportlab_control_files import ManifestStore
from techresearch.supportlab_delay import DelayConfigError, DelayFile
from techresearch.supportlab_delay_binding import (
    DelayBindingStore,
    binding_bytes,
    binding_fingerprint,
)
from techresearch.supportlab_delay_host import DelayBindingManager
from techresearch.supportlab_fault_control import FaultController
from techresearch.supportlab_fault_journal import FaultJournal, LockedFaultJournal
from techresearch.supportlab_manifest import LabControlError, LabManifest, verify_manifest

ROLES = ("api", "mcp", "worker", "redis", "postgres", "downstream")
RESULT_KEYS = {
    "schema_version", "instance_id", "request_id", "action", "scenario", "phase",
    "target_state_met", "replayed", "last_seq", "observation", "service_readiness",
    "binding_sha256",
}
PRIVATE = "private-synthetic-bound-control-detail-must-not-escape"


@pytest.fixture(autouse=True)
def no_implicit_real_docker_client(monkeypatch):
    async def forbidden(*args, **kwargs):
        raise AssertionError("bound unit fixtures cannot launch a real Docker client")

    monkeypatch.setattr(asyncio, "create_subprocess_exec", forbidden)


def digest(value):
    return sha256(value.encode("utf-8")).hexdigest()


def journal_files(env):
    return sorted((env.control / env.manifest.instance_id / "journal").glob("*.json"))


def saved(env):
    return {path.name: (path.read_bytes(), path.stat().st_mtime_ns) for path in journal_files(env)}


def events(env):
    return [json.loads(path.read_bytes()) for path in journal_files(env)]


def binding_path(env):
    return env.control / env.manifest.instance_id / "delay-binding-v1.json"


def assert_preserved(before, env):
    current = saved(env)
    assert all(current[name] == value for name, value in before.items())


def assert_v2(result, env, *, action, scenario, phase, milliseconds, replayed=False, target=True):
    assert set(result) == RESULT_KEYS
    assert result["schema_version"] == "supportlab-fault-result-v2"
    assert result["instance_id"] == env.manifest.instance_id
    assert result["action"] == action and result["scenario"] == scenario
    assert result["phase"] == phase and result["replayed"] is replayed
    assert result["target_state_met"] is target and result["service_readiness"] == "not_checked"
    assert type(result["last_seq"]) is int and result["last_seq"] >= 0
    assert result["binding_sha256"] == env.binding_hash
    observation = result["observation"]
    assert observation["schema_version"] == "supportlab-fault-inspection-v2"
    assert set(observation["resources"]) == set(ROLES)
    assert observation["delay"] == {
        "binding_sha256": env.binding_hash,
        "downstream_id": env.manifest.resources["downstream"].container_id,
        "delay_ms": milliseconds, "mount_verified": True,
    }
    assert type(observation["delay"]["delay_ms"]) is int
    encoded = json.dumps(result)
    assert str(env.runtime) not in encoded and str(env.control) not in encoded and PRIVATE not in encoded


async def make_environment(root, *, bound=True):
    root.mkdir(parents=True, exist_ok=True)
    instance = uuid4().hex
    manifest = LabManifest.model_validate_json(json.dumps({
        "schema_version": "supportlab-control-manifest-v1", "instance_id": instance,
        "project": "supportlab-bound-control", "environment_id": "supportlab-bound",
        "owner_id": str(uuid4()), "queue": "supportlab.bound", "worker_name": "supportlab@bound",
        "daemon_id": "shared-synthetic-bound-daemon", "network_id": digest(instance + "/network"),
        "created_at": datetime.now(UTC).isoformat(),
        "resources": {role: {"container_id": digest(instance + "/" + role),
                              "image_id": "sha256:" + digest("image/" + role)} for role in ROLES},
    }))
    env = SimpleNamespace(manifest=manifest, control=root / "control", runtime=root / "runtime",
                          on_inspection=None, binding_hash=None)
    actual_store = ManifestStore(env.control)
    actual_store.save(manifest)

    class Store:
        root = env.control
        override = None

        def load(self, identity):
            return self.override or actual_store.load(identity)

    class Journal:
        root = env.control

        def __init__(self):
            self.backend, self.active = FaultJournal(self.root), set()

        @property
        def held(self):
            return bool(self.active)

        @contextmanager
        def locked(self, selected):
            with self.backend.locked(selected) as locked:
                self.active.add(selected.instance_id)
                try:
                    yield locked
                finally:
                    self.active.discard(selected.instance_id)

    env.store, env.journal = Store(), Journal()
    labels = {"techresearch.acceptance_owner": instance,
              "com.docker.compose.project": manifest.project}
    env.containers = {
        role: {"Id": item.container_id, "Image": item.image_id,
               "Config": {"Labels": labels | {"techresearch.acceptance_role": role}},
               "State": {"Running": True, "Status": "running", "Paused": False,
                         "Restarting": False, "Dead": False},
               "HostConfig": {"NetworkMode": manifest.network_id, "RestartPolicy": {"Name": "no"}},
               "NetworkSettings": {"Networks": {"bound-network": {"NetworkID": manifest.network_id}}}}
        for role, item in manifest.resources.items()
    }
    env.network = {"Id": manifest.network_id, "Name": "bound-network",
                   "Labels": labels | {"techresearch.acceptance_role": "network"},
                   "Containers": {item.container_id: {} for item in manifest.resources.values()}}

    def set_running(role, running):
        env.containers[role]["State"].update(Running=running, Status="running" if running else "exited")
        identity = manifest.resources[role].container_id
        if running:
            env.network["Containers"][identity] = {}
        else:
            env.network["Containers"].pop(identity, None)

    env.set_running = set_running

    class Inspector:
        async def daemon_id(self):
            assert instance in env.journal.active
            await asyncio.sleep(0)
            if env.on_inspection is not None:
                env.on_inspection("daemon")
            return manifest.daemon_id

        async def inspect_container(self, identity):
            assert instance in env.journal.active
            return copy.deepcopy(next(value for value in env.containers.values() if value["Id"] == identity))

        async def inspect_network(self, identity):
            assert instance in env.journal.active and identity == manifest.network_id
            value = copy.deepcopy(env.network)
            if env.on_inspection is not None:
                env.on_inspection("network")
            return value

    class Mounts:
        async def inspect_mounts(self, identity):
            assert instance in env.journal.active
            await asyncio.sleep(0)
            role = next(role for role, item in manifest.resources.items() if item.container_id == identity)
            return {"Id": identity, "Mounts": [
                {"Type": "bind", "Source": str(env.runtime),
                 "Destination": "/app/supportlab-delay", "RW": False},
            ] if role == "downstream" else []}

    class Mutator:
        def __init__(self):
            self.calls, self.sent = [], []

        async def apply_step(self, selected, step):
            assert instance in env.journal.active and selected == manifest
            last = events(env)[-1]
            assert last["kind"] == "step.intent", "container changes require published intent"
            assert last["plan"][last["step_index"]] == step.model_dump(mode="json")
            assert step.role in {"worker", "redis", "postgres"}, "delay writes belong to the real file layer"
            assert step.container_id == manifest.resources[step.role].container_id
            call = step.role, step.verb, step.container_id
            self.calls.append(call)
            desired = step.verb == "start"
            sent = env.containers[step.role]["State"]["Running"] is not desired
            if sent:
                self.sent.append(call)
                set_running(step.role, desired)
            if step.role in {"redis", "postgres"} and step.verb == "stop":
                set_running("worker", False)
            # Deliberately return v1 facts. The formal bound controller must
            # obtain a fresh complete v2 observation before publishing them.
            return {"sent": sent, "observation": verify_manifest(
                manifest, daemon_id=manifest.daemon_id, containers=env.containers, network=env.network,
            )}

    env.inspector, env.mounts, env.mutator = Inspector(), Mounts(), Mutator()
    env.delay = DelayFile(env.runtime, instance)
    env.delay.create()
    env.bindings = DelayBindingStore(env.control)
    env.manager = DelayBindingManager(env.store, env.journal, inspector=env.inspector,
                                      mount_inspector=env.mounts)
    env.controller = FaultController(env.store, env.journal, inspector=env.inspector, mutator=env.mutator,
                                     binding_manager=env.manager, mount_inspector=env.mounts)
    if bound:
        await env.manager.bind(instance, env.runtime)
        env.binding_hash = binding_fingerprint(env.bindings.load(instance))
    return env


@pytest.fixture
async def environment(tmp_path):
    return await make_environment(tmp_path)


async def test_f04_changes_the_real_runtime_file_and_resets_without_container_commands(environment):
    env = environment
    setup_id, reset_id = str(uuid4()), str(uuid4())
    result = await env.controller.setup(env.manifest.instance_id, "F04", setup_id)
    assert_v2(result, env, action="setup", scenario="F04", phase="faulted", milliseconds=5000)
    assert env.delay.read() == 5000 and env.mutator.calls == []
    assert all(value["schema_version"] == "supportlab-fault-event-v2" for value in events(env))
    assert events(env)[0]["plan"] == [{"role": "downstream", "verb": "set_delay", "delay_ms": 5000,
                                      "binding_sha256": env.binding_hash}]
    before = saved(env)
    checked = await env.controller.verify(env.manifest.instance_id)
    assert_v2(checked, env, action="verify", scenario="F04", phase="faulted", milliseconds=5000)
    assert saved(env) == before
    restored = await env.controller.reset(env.manifest.instance_id, reset_id)
    assert_v2(restored, env, action="reset", scenario="F04", phase="idle", milliseconds=0)
    assert env.delay.read() == 0 and env.mutator.calls == [] and not env.journal.held
    assert_preserved(before, env)
    after = await env.controller.verify(env.manifest.instance_id)
    assert_v2(after, env, action="verify", scenario="F00", phase="idle", milliseconds=0)


async def test_bound_f00_records_the_binding_without_claiming_service_readiness(environment):
    env = environment
    result = await env.controller.setup(env.manifest.instance_id, "F00", str(uuid4()))
    assert_v2(result, env, action="setup", scenario="F00", phase="idle", milliseconds=0)
    assert env.delay.read() == 0 and env.mutator.calls == []
    assert all(value["binding_sha256"] == env.binding_hash for value in events(env))


@pytest.mark.parametrize("scenario,role", [("F01", "worker"), ("F02", "redis"), ("F03", "postgres")])
async def test_bound_container_reset_clears_delay_first_and_publishes_only_v2_observations(
    environment, scenario, role,
):
    env = environment
    await env.controller.setup(env.manifest.instance_id, scenario, str(uuid4()))
    request = str(uuid4())
    result = await env.controller.reset(env.manifest.instance_id, request)
    assert_v2(result, env, action="reset", scenario=scenario, phase="idle", milliseconds=0)
    own = [value for value in events(env) if value["request_id"] == request]
    plan = own[0]["plan"]
    assert plan[0] == {"role": "downstream", "verb": "set_delay", "delay_ms": 0,
                       "binding_sha256": env.binding_hash}
    expected = [(role, "stop"), (role, "start")]
    if role != "worker":
        expected += [("worker", "stop"), ("worker", "start")]
    assert [(step["role"], step["verb"]) for step in plan[1:]] == expected
    assert len(plan) <= 5 and env.delay.read() == 0
    assert all(value["observation"]["schema_version"] == "supportlab-fault-inspection-v2"
               for value in own if value["observation"] is not None)
    assert all(value["State"]["Running"] for value in env.containers.values())


async def test_unbound_f04_is_refused_without_creating_runtime_fault_or_journal(tmp_path):
    env = await make_environment(tmp_path, bound=False)
    original = (env.runtime / "delay.json").read_bytes()
    with pytest.raises(LabControlError):
        await env.controller.setup(env.manifest.instance_id, "F04", str(uuid4()))
    assert env.delay.read() == 0 and (env.runtime / "delay.json").read_bytes() == original
    assert events(env) == [] and env.mutator.calls == [] and not env.journal.held


async def test_idle_delay_drift_is_reported_and_only_new_reset_clears_it(environment):
    env = environment
    env.delay.set(5000)
    checked = await env.controller.verify(env.manifest.instance_id, scenario="F00")
    assert_v2(checked, env, action="verify", scenario="F00", phase="idle", milliseconds=5000, target=False)
    with pytest.raises(LabControlError) as failure:
        await env.controller.setup(env.manifest.instance_id, "F01", str(uuid4()))
    assert failure.value.code == "control_state_drift" and events(env) == []
    result = await env.controller.reset(env.manifest.instance_id, str(uuid4()))
    assert_v2(result, env, action="reset", scenario="F00", phase="idle", milliseconds=0)
    assert env.mutator.calls == [] and env.delay.read() == 0


@pytest.mark.parametrize("stopped", ["worker", "api"])
async def test_idle_container_drift_does_not_gain_free_repairs_or_clear_delay(environment, stopped):
    env = environment
    env.delay.set(5000)
    env.set_running(stopped, False)
    before = (env.runtime / "delay.json").read_bytes()
    with pytest.raises(LabControlError) as failure:
        await env.controller.reset(env.manifest.instance_id, str(uuid4()))
    assert failure.value.code == "control_state_drift"
    assert (env.runtime / "delay.json").read_bytes() == before and events(env) == []
    assert env.mutator.calls == [] and not env.journal.held


@pytest.mark.parametrize("action", ["setup", "reset"])
async def test_successful_bound_request_replay_keeps_all_published_bytes(environment, action):
    env = environment
    setup_id, reset_id = str(uuid4()), str(uuid4())
    await env.controller.setup(env.manifest.instance_id, "F04", setup_id)
    if action == "reset":
        await env.controller.reset(env.manifest.instance_id, reset_id)
    before, config = saved(env), (env.runtime / "delay.json").read_bytes()
    if action == "setup":
        result = await env.controller.setup(env.manifest.instance_id, "F04", setup_id)
    else:
        result = await env.controller.reset(env.manifest.instance_id, reset_id)
    assert_v2(result, env, action=action, scenario="F04", phase="faulted" if action == "setup" else "idle",
              milliseconds=5000 if action == "setup" else 0, replayed=True)
    assert saved(env) == before and (env.runtime / "delay.json").read_bytes() == config


async def test_old_v1_prefix_is_unchanged_and_replay_obeys_current_bound_state(tmp_path):
    env = await make_environment(tmp_path, bound=False)
    old_id = str(uuid4())
    await env.controller.setup(env.manifest.instance_id, "F00", old_id)
    old = saved(env)
    assert old and all(value["schema_version"] == "supportlab-fault-event-v1" for value in events(env))
    await env.manager.bind(env.manifest.instance_id, env.runtime)
    env.binding_hash = binding_fingerprint(env.bindings.load(env.manifest.instance_id))
    await env.controller.setup(env.manifest.instance_id, "F04", str(uuid4()))
    before = saved(env)
    with pytest.raises(LabControlError) as failure:
        await env.controller.setup(env.manifest.instance_id, "F00", old_id)
    assert failure.value.code == "control_state_drift" and saved(env) == before
    await env.controller.reset(env.manifest.instance_id, str(uuid4()))
    replay = await env.controller.setup(env.manifest.instance_id, "F00", old_id)
    assert_v2(replay, env, action="setup", scenario="F00", phase="idle", milliseconds=0, replayed=True)
    assert_preserved(old, env)
    assert any(value["schema_version"] == "supportlab-fault-event-v2" for value in events(env))


@pytest.mark.parametrize("conflict", ["action", "scenario"])
async def test_bound_request_identity_cannot_change_its_action_or_scenario(environment, conflict):
    env, request = environment, str(uuid4())
    await env.controller.setup(env.manifest.instance_id, "F04", request)
    before = saved(env), (env.runtime / "delay.json").read_bytes()
    with pytest.raises(LabControlError) as failure:
        if conflict == "action":
            await env.controller.reset(env.manifest.instance_id, request)
        else:
            await env.controller.setup(env.manifest.instance_id, "F01", request)
    assert failure.value.code == "control_request_conflict"
    assert (saved(env), (env.runtime / "delay.json").read_bytes()) == before


@pytest.mark.parametrize("kind", ["operation.intent", "step.intent"])
async def test_intent_storage_failure_causes_zero_runtime_updates(environment, monkeypatch, kind):
    env = environment
    append, update = LockedFaultJournal.append, DelayFile.set
    writes = []

    def fail(self, **values):
        if values["kind"] == kind:
            raise LabControlError("control_storage_error")
        return append(self, **values)

    def record_update(self, milliseconds):
        writes.append(milliseconds)
        return update(self, milliseconds)

    monkeypatch.setattr(LockedFaultJournal, "append", fail)
    monkeypatch.setattr(DelayFile, "set", record_update)
    before = (env.runtime / "delay.json").read_bytes()
    with pytest.raises(LabControlError):
        await env.controller.setup(env.manifest.instance_id, "F04", str(uuid4()))
    assert writes == [] and (env.runtime / "delay.json").read_bytes() == before
    assert env.mutator.calls == [] and not env.journal.held
    if kind == "operation.intent":
        assert events(env) == []
    else:
        assert events(env)[0]["kind"] == "operation.intent"
        assert events(env)[-1]["kind"] == "operation.unknown"


@pytest.mark.parametrize("failure", ["write_return_error", "post_observe_error", "result_save_error"])
async def test_post_effect_failure_is_unknown_and_new_reset_preserves_old_bytes(
    environment, monkeypatch, failure,
):
    env, request = environment, str(uuid4())
    update, observe, append = DelayFile.set, env.manager.observe_locked, LockedFaultJournal.append
    writes, state = [], {"fail": True}

    def set_delay(self, milliseconds):
        writes.append(milliseconds)
        update(self, milliseconds)
        if failure == "write_return_error" and milliseconds == 5000 and state["fail"]:
            state["fail"] = False
            raise DelayConfigError("delay_storage_error")

    async def observed(*arguments, **keywords):
        value = await observe(*arguments, **keywords)
        if failure == "post_observe_error" and env.delay.read() == 5000 and state["fail"]:
            state["fail"] = False
            raise LabControlError("docker_timeout")
        return value

    def saved_event(self, **values):
        if failure == "result_save_error" and values["kind"] == "operation.succeeded" and state["fail"]:
            state["fail"] = False
            raise LabControlError("control_storage_error")
        return append(self, **values)

    monkeypatch.setattr(DelayFile, "set", set_delay)
    monkeypatch.setattr(env.manager, "observe_locked", observed)
    monkeypatch.setattr(LockedFaultJournal, "append", saved_event)
    with pytest.raises(LabControlError):
        await env.controller.setup(env.manifest.instance_id, "F04", request)
    assert writes == [5000] and env.delay.read() == 5000
    assert events(env)[-1]["kind"] == "operation.unknown"
    assert all(value["binding_sha256"] == env.binding_hash for value in events(env))
    old = saved(env)
    with pytest.raises(LabControlError) as replay:
        await env.controller.setup(env.manifest.instance_id, "F04", request)
    assert replay.value.code == "control_unknown" and writes == [5000] and saved(env) == old
    result = await env.controller.reset(env.manifest.instance_id, str(uuid4()))
    assert_v2(result, env, action="reset", scenario="F04", phase="idle", milliseconds=0)
    assert writes == [5000, 0] and not env.journal.held
    assert_preserved(old, env)


@pytest.mark.parametrize("position", ["before_effect", "after_effect"])
async def test_external_cancellation_propagates_and_preserves_actual_configuration(
    environment, monkeypatch, position,
):
    env = environment
    observe = env.manager.observe_locked
    cancelled = []

    async def observed(*arguments, **keywords):
        value = await observe(*arguments, **keywords)
        if not cancelled and (position == "before_effect" or env.delay.read() == 5000):
            cancelled.append(True)
            raise asyncio.CancelledError
        return value

    monkeypatch.setattr(env.manager, "observe_locked", observed)
    with pytest.raises(asyncio.CancelledError):
        await env.controller.setup(env.manifest.instance_id, "F04", str(uuid4()))
    assert cancelled == [True] and not env.journal.held and env.mutator.calls == []
    assert env.delay.read() == (0 if position == "before_effect" else 5000)
    if position == "before_effect":
        assert events(env) == []
    else:
        assert events(env)[-1]["kind"] == "operation.unknown"


@pytest.mark.parametrize("drift", ["missing", "replaced"])
async def test_v2_history_never_falls_back_when_its_binding_disappears_or_changes(environment, drift):
    env = environment
    await env.controller.setup(env.manifest.instance_id, "F00", str(uuid4()))
    before = saved(env), (env.runtime / "delay.json").read_bytes()
    if drift == "missing":
        binding_path(env).unlink()
    else:
        binding = env.bindings.load(env.manifest.instance_id)
        changed = binding.model_copy(update={"created_at": binding.created_at + timedelta(seconds=1)})
        binding_path(env).write_bytes(binding_bytes(changed))
    with pytest.raises(LabControlError):
        await env.controller.setup(env.manifest.instance_id, "F04", str(uuid4()))
    with pytest.raises(LabControlError):
        await env.controller.verify(env.manifest.instance_id)
    assert (saved(env), (env.runtime / "delay.json").read_bytes()) == before
    assert env.mutator.calls == [] and not env.journal.held


async def test_manifest_change_after_delay_effect_cannot_publish_success(environment):
    env = environment

    def drift(stage):
        if stage == "network" and env.delay.read() == 5000:
            env.store.override = env.manifest.model_copy(update={"daemon_id": "different-final-manifest"})

    env.on_inspection = drift
    with pytest.raises(LabControlError):
        await env.controller.setup(env.manifest.instance_id, "F04", str(uuid4()))
    assert env.delay.read() == 5000 and events(env)[-1]["kind"] == "operation.unknown"
    assert not any(value["kind"] == "operation.succeeded" for value in events(env))
    assert not env.journal.held


async def test_one_controller_keeps_bound_context_local_when_two_instances_interleave(tmp_path):
    first = await make_environment(tmp_path / "first")
    second = await make_environment(tmp_path / "second")
    ManifestStore(first.control).save(second.manifest)
    DelayBindingStore(first.control).save(second.bindings.load(second.manifest.instance_id))
    second.journal = first.journal
    by_instance = {env.manifest.instance_id: env for env in (first, second)}
    by_container = {item.container_id: env for env in (first, second) for item in env.manifest.resources.values()}
    by_network = {env.manifest.network_id: env for env in (first, second)}

    class Inspector:
        async def daemon_id(self):
            await asyncio.sleep(0)
            return first.manifest.daemon_id

        async def inspect_container(self, identity):
            return await by_container[identity].inspector.inspect_container(identity)

        async def inspect_network(self, identity):
            return await by_network[identity].inspector.inspect_network(identity)

    class Mounts:
        async def inspect_mounts(self, identity):
            return await by_container[identity].mounts.inspect_mounts(identity)

    class Mutator:
        async def apply_step(self, manifest, step):
            return await by_instance[manifest.instance_id].mutator.apply_step(manifest, step)

    inspector, mounts = Inspector(), Mounts()
    manager = DelayBindingManager(first.store, first.journal, inspector=inspector, mount_inspector=mounts)
    controller = FaultController(first.store, first.journal, inspector=inspector, mutator=Mutator(),
                                 binding_manager=manager, mount_inspector=mounts)
    results = await asyncio.gather(
        controller.setup(first.manifest.instance_id, "F04", str(uuid4())),
        controller.setup(second.manifest.instance_id, "F00", str(uuid4())),
    )
    assert_v2(results[0], first, action="setup", scenario="F04", phase="faulted", milliseconds=5000)
    assert_v2(results[1], second, action="setup", scenario="F00", phase="idle", milliseconds=0)
    assert first.delay.read() == 5000 and second.delay.read() == 0
    for env in (first, second):
        assert all(value["binding_sha256"] == env.binding_hash for value in events(env))
    assert not first.journal.active
