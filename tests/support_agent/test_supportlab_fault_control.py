"""L3b controller behavior against explicit in-memory observations and journal.

No Docker, network, database or model is used. The fake mutation boundary
requires a committed matching step intent and a fresh complete inspection.
Real process locking and real Docker behavior have separate acceptance gates.
"""

import asyncio
import copy
import json
from contextlib import contextmanager
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

import pytest

from techresearch.supportlab_fault_control import FaultController
from techresearch.supportlab_fault_journal import FaultEvent, FaultStep, JournalSnapshot
from techresearch.supportlab_manifest import LabControlError, LabManifest, verify_manifest

ROLES = ("api", "mcp", "worker", "redis", "postgres", "downstream")
PRIVATE = "private-synthetic-inspection-value-must-not-be-published"
RESULT_KEYS = {"schema_version", "instance_id", "request_id", "action", "scenario", "phase",
               "target_state_met", "replayed", "last_seq", "observation", "service_readiness"}


def identity(label):
    return sha256(label.encode()).hexdigest()


def fingerprint(manifest):
    return sha256(json.dumps(manifest.model_dump(mode="json"), sort_keys=True,
                             separators=(",", ":")).encode()).hexdigest()


def plan_for(action, scenario, manifest):
    role = {"F01": "worker", "F02": "redis", "F03": "postgres"}.get(scenario)
    pairs = [] if role is None else [(role, "stop")]
    if action == "reset" and role is not None:
        pairs = [(role, "stop"), (role, "start")]
        if role != "worker":
            pairs += [("worker", "stop"), ("worker", "start")]
    return [FaultStep(role=target, verb=verb, container_id=manifest.resources[target].container_id)
            for target, verb in pairs]


class ManifestMemory:
    root = Path("explicit-test-control-root")

    def __init__(self, manifest):
        self.manifest = manifest
        self.loads = []
        self.journal = None

    def load(self, instance_id):
        self.loads.append((instance_id, bool(self.journal and self.journal.held)))
        assert instance_id == self.manifest.instance_id
        return self.manifest


class JournalMemory:
    root = Path("explicit-test-control-root")

    def __init__(self):
        self.events = []
        self.tail = None
        self.held = False
        self.busy = False
        self.manifest = None
        self.failures = {}
        self.attempts = []
        self.after_append = None
        self.on_lock_enter = None

    @contextmanager
    def locked(self, manifest):
        if self.busy or self.held:
            raise LabControlError("control_busy")
        self.held, self.manifest = True, manifest
        try:
            if self.on_lock_enter:
                self.on_lock_enter()
            yield self
        finally:
            self.held = False

    def read(self):
        assert self.held
        return JournalSnapshot(events=tuple(self.events), tail_sha256=self.tail)

    def append(self, request_id, action, scenario, kind, plan, step_index=None,
               observation=None, sent=None, error_code=None):
        assert self.held, "controller must hold its instance lock while saving"
        self.attempts.append(kind)
        if self.failures.get(kind, 0):
            self.failures[kind] -= 1
            raise LabControlError("control_storage_error")
        payload = {
            "schema_version": "supportlab-fault-event-v1", "seq": len(self.events) + 1,
            "previous_sha256": self.tail, "instance_id": self.manifest.instance_id,
            "manifest_sha256": fingerprint(self.manifest), "created_at": datetime.now(UTC).isoformat(),
            "request_id": request_id, "action": action, "scenario": scenario, "kind": kind,
            "plan": [step.model_dump(mode="json") for step in plan], "step_index": step_index,
            "observation": observation, "sent": sent, "error_code": error_code,
        }
        event = FaultEvent.model_validate_json(json.dumps(payload))
        self.events.append(event)
        self.tail = sha256(event.model_dump_json().encode()).hexdigest()
        if self.after_append:
            self.after_append(event)
        return event


class ObservedLab:
    def __init__(self, manifest, journal):
        self.manifest, self.journal = manifest, journal
        self.calls, self.samples = [], 0
        labels = {"techresearch.acceptance_owner": manifest.instance_id,
                  "com.docker.compose.project": manifest.project}
        self.network_name = "supportlab-controller-network"
        self.network = {"Id": manifest.network_id, "Name": self.network_name,
                        "Labels": labels | {"techresearch.acceptance_role": "network"}, "Containers": {}}
        self.containers = {}
        for role in ROLES:
            item = manifest.resources[role]
            self.containers[role] = {
                "Id": item.container_id, "Image": item.image_id,
                "Config": {"Labels": labels | {"techresearch.acceptance_role": role}, "Env": [PRIVATE]},
                "HostConfig": {"NetworkMode": manifest.network_id, "RestartPolicy": {"Name": "no"}},
                "State": {"Running": True, "Status": "running", "Paused": False, "Restarting": False, "Dead": False},
                "NetworkSettings": {"Networks": {self.network_name: {"NetworkID": manifest.network_id}}},
            }
            self.network["Containers"][item.container_id] = {"Name": "supportlab-" + role}
        self.daemon_calls = 0

    async def daemon_id(self):
        assert self.journal.held, "inspection must remain inside the instance lock"
        self.daemon_calls += 1
        self.calls.append(("daemon",))
        if self.daemon_calls % 2 == 0:
            self.samples += 1
        return self.manifest.daemon_id

    async def inspect_container(self, container_id):
        assert self.journal.held
        self.calls.append(("container", container_id))
        return copy.deepcopy(next(item for item in self.containers.values() if item["Id"] == container_id))

    async def inspect_network(self, network_id):
        assert self.journal.held and network_id == self.manifest.network_id
        self.calls.append(("network", network_id))
        return copy.deepcopy(self.network)

    def set_running(self, role, running):
        self.containers[role]["State"].update(Running=running, Status="running" if running else "exited")
        container_id = self.manifest.resources[role].container_id
        if running:
            self.network["Containers"][container_id] = {"Name": "supportlab-" + role}
        else:
            self.network["Containers"].pop(container_id, None)

    def observation(self):
        return verify_manifest(self.manifest, daemon_id=self.manifest.daemon_id,
                               network=self.network, containers=self.containers)


class MutationBoundary:
    def __init__(self, lab, journal):
        self.lab, self.journal = lab, journal
        self.calls, self.sent = [], []
        self.previous_sample = 0
        self.fail_after_effect = None
        self.auto_worker_exit = False

    async def apply_step(self, manifest, step):
        assert self.journal.held
        event = self.journal.events[-1]
        assert event.kind == "step.intent", "physical changes require a durable step intent"
        assert event.plan[event.step_index] == step
        assert self.lab.samples > self.previous_sample, "each step requires another complete preflight"
        self.previous_sample = self.lab.samples
        assert step.container_id == manifest.resources[step.role].container_id
        self.calls.append((step.role, step.verb, step.container_id))
        desired = step.verb == "start"
        sent = self.lab.containers[step.role]["State"]["Running"] is not desired
        if sent:
            self.sent.append((step.role, step.verb, step.container_id))
            self.lab.set_running(step.role, desired)
        if self.auto_worker_exit and step.role in {"redis", "postgres"} and step.verb == "stop":
            self.lab.set_running("worker", False)
        if self.fail_after_effect is not None:
            failure, self.fail_after_effect = self.fail_after_effect, None
            raise failure
        return {"observation": self.lab.observation(), "sent": sent}


@pytest.fixture
def harness():
    manifest = LabManifest.model_validate_json(json.dumps({
        "schema_version": "supportlab-control-manifest-v1", "instance_id": uuid4().hex,
        "project": "supportlab-controller-test", "environment_id": "supportlab-controller",
        "owner_id": str(uuid4()), "queue": "supportlab.controller", "worker_name": "supportlab@controller",
        "daemon_id": "controller-daemon", "network_id": identity("controller-network"),
        "created_at": datetime.now(UTC).isoformat(),
        "resources": {role: {"container_id": identity("container-" + role), "image_id": "sha256:" + identity("image-" + role)}
                      for role in ROLES},
    }))
    store, journal = ManifestMemory(manifest), JournalMemory()
    store.journal = journal
    lab = ObservedLab(manifest, journal)
    mutator = MutationBoundary(lab, journal)
    controller = FaultController(store, journal, inspector=lab, mutator=mutator)
    return manifest, store, journal, lab, mutator, controller


def assert_result(result, *, action, scenario, phase, request_id, replayed=False):
    assert set(result) == RESULT_KEYS
    assert result["schema_version"] == "supportlab-fault-result-v1"
    assert result["action"] == action and result["scenario"] == scenario and result["phase"] == phase
    assert result["request_id"] == request_id and result["replayed"] is replayed
    assert result["service_readiness"] == "not_checked"
    assert type(result["target_state_met"]) is bool
    assert type(result["last_seq"]) is int
    assert PRIVATE not in json.dumps(result) and '"Env"' not in json.dumps(result)


def saved(events):
    return [event.model_dump(mode="json") for event in events]


async def test_f00_records_operation_without_any_physical_change(harness):
    manifest, store, journal, lab, mutator, controller = harness
    request = str(uuid4())
    result = await controller.setup(manifest.instance_id, "F00", request)
    assert_result(result, action="setup", scenario="F00", phase="idle", request_id=request)
    assert result["target_state_met"] is True and result["last_seq"] == 2
    assert [item.kind for item in journal.events] == ["operation.intent", "operation.succeeded"]
    assert mutator.calls == [] and lab.samples >= 1
    assert any(held for _, held in store.loads) and not journal.held


async def test_verify_reloads_inconsistent_sample_inside_lock_without_writing(harness):
    manifest, _, journal, lab, mutator, controller = harness
    original_network = lab.inspect_network
    reads = []

    async def read_network(identity):
        reads.append(identity)
        if len(reads) == 1:
            lab.set_running("worker", False)
        return await original_network(identity)

    lab.inspect_network = read_network
    result = await controller.verify(manifest.instance_id)
    assert result["target_state_met"] is False
    assert result["observation"]["resources"]["worker"]["running"] is False
    assert len(reads) == 2 and lab.samples == 2
    assert journal.events == [] and mutator.calls == [] and not journal.held


async def test_cancel_during_second_sample_releases_lock_without_writing(harness):
    manifest, _, journal, lab, mutator, controller = harness
    original_network = lab.inspect_network
    reads = []

    async def read_network(identity):
        reads.append(identity)
        if len(reads) == 1:
            lab.set_running("worker", False)
        else:
            raise asyncio.CancelledError
        return await original_network(identity)

    lab.inspect_network = read_network
    with pytest.raises(asyncio.CancelledError):
        await controller.verify(manifest.instance_id)
    assert len(reads) == 2 and journal.events == [] and mutator.calls == [] and not journal.held


async def test_post_send_permanent_mismatch_is_unknown_and_never_resends(harness):
    from techresearch.supportlab_fault_docker import DockerMutator

    manifest, _, journal, lab, _, controller = harness
    original_network = lab.inspect_network
    sends, post_reads = [], []

    async def read_network(identity):
        if sends:
            post_reads.append(identity)
        return await original_network(identity)

    async def spawn(*args, **kwargs):
        sends.append(args)
        lab.set_running("redis", False)
        lab.containers["worker"]["Image"] = "sha256:" + "b" * 64
        process = type("AcknowledgedProcess", (), {})()
        process.stdout, process.stderr = asyncio.StreamReader(), asyncio.StreamReader()
        process.stdout.feed_data((manifest.resources["redis"].container_id + "\n").encode())
        process.stdout.feed_eof()
        process.stderr.feed_eof()
        process.returncode = 0

        async def wait():
            return 0

        process.wait = wait
        return process

    lab.inspect_network = read_network
    controller.mutator = DockerMutator(inspector=lab, spawn=spawn)
    with pytest.raises(LabControlError) as error:
        await controller.setup(manifest.instance_id, "F02", str(uuid4()))
    assert error.value.code == "identity_mismatch"
    assert len(sends) == 1 and len(post_reads) == 2 and not journal.held
    assert [event.kind for event in journal.events] == ["operation.intent", "step.intent", "operation.unknown"]
    assert journal.events[-1].error_code == "identity_mismatch"


async def test_intents_keep_the_fresh_preflight_facts_without_private_inputs(harness):
    manifest, _, journal, _, _, controller = harness
    await controller.setup(manifest.instance_id, "F01", str(uuid4()))
    intents = [event for event in journal.events if event.kind in {"operation.intent", "step.intent"}]
    assert len(intents) == 2
    for event in intents:
        assert event.observation is not None
        assert event.observation["resources"]["worker"]["running"] is True
        assert PRIVATE not in json.dumps(event.model_dump(mode="json"))


async def test_idle_reset_refuses_untracked_drift_before_creating_an_operation(harness):
    manifest, _, journal, lab, mutator, controller = harness
    lab.set_running("api", False)
    with pytest.raises(LabControlError) as failure:
        await controller.reset(manifest.instance_id, str(uuid4()))
    assert failure.value.code == "control_state_drift"
    assert journal.events == [] and mutator.calls == []


async def test_old_setup_replay_must_also_match_the_current_control_state(harness):
    manifest, _, journal, lab, mutator, controller = harness
    original = str(uuid4())
    await controller.setup(manifest.instance_id, "F01", original)
    await controller.reset(manifest.instance_id, str(uuid4()))
    # An operator changed the worker after a successful reset. The old F01
    # target now matches, but the current idle/F00 record has drifted.
    lab.set_running("worker", False)
    before, calls = saved(journal.events), list(mutator.calls)
    with pytest.raises(LabControlError) as failure:
        await controller.setup(manifest.instance_id, "F01", original)
    assert failure.value.code == "control_state_drift"
    assert saved(journal.events) == before and mutator.calls == calls


@pytest.mark.parametrize(("scenario", "role"), [("F01", "worker"), ("F02", "redis"), ("F03", "postgres")])
async def test_setup_has_matching_durable_intent_before_the_only_fixed_step(harness, scenario, role):
    manifest, _, journal, lab, mutator, controller = harness
    request = str(uuid4())
    result = await controller.setup(manifest.instance_id, scenario, request)
    assert_result(result, action="setup", scenario=scenario, phase="faulted", request_id=request)
    assert result["target_state_met"] is True
    assert mutator.calls == [(role, "stop", manifest.resources[role].container_id)]
    assert [item.kind for item in journal.events] == ["operation.intent", "step.intent", "step.observed", "operation.succeeded"]
    assert journal.events[2].sent is True and lab.samples >= 2 and not journal.held


@pytest.mark.parametrize("scenario", ["F02", "F03"])
async def test_dependency_fault_allows_worker_to_exit_without_losing_the_control_result(harness, scenario):
    manifest, _, _, lab, mutator, controller = harness
    mutator.auto_worker_exit = True
    result = await controller.setup(manifest.instance_id, scenario, str(uuid4()))
    assert result["phase"] == "faulted" and result["target_state_met"] is True
    assert lab.containers["worker"]["State"]["Running"] is False


@pytest.mark.parametrize("scenario", ["F01", "F02", "F03"])
async def test_reset_uses_original_dependency_and_worker_stop_start_plan(harness, scenario):
    manifest, _, journal, _, mutator, controller = harness
    await controller.setup(manifest.instance_id, scenario, str(uuid4()))
    mutator.calls.clear()
    request = str(uuid4())
    result = await controller.reset(manifest.instance_id, request)
    assert_result(result, action="reset", scenario=scenario, phase="idle", request_id=request)
    assert result["target_state_met"] is True
    assert mutator.calls == [(step.role, step.verb, step.container_id) for step in plan_for("reset", scenario, manifest)]
    operation = [event for event in journal.events if event.request_id == request]
    assert operation[0].kind == "operation.intent" and operation[-1].kind == "operation.succeeded"
    assert len([event for event in operation if event.kind == "step.intent"]) == len(plan_for("reset", scenario, manifest))


async def test_completed_request_replay_is_fresh_but_does_not_append_or_send(harness):
    manifest, _, journal, lab, mutator, controller = harness
    request = str(uuid4())
    await controller.setup(manifest.instance_id, "F01", request)
    before, calls, samples = saved(journal.events), list(mutator.calls), lab.samples
    result = await controller.setup(manifest.instance_id, "F01", request)
    assert_result(result, action="setup", scenario="F01", phase="faulted", request_id=request, replayed=True)
    assert saved(journal.events) == before and mutator.calls == calls and lab.samples > samples


async def test_reset_replay_uses_original_fault_identity_without_restarting_again(harness):
    manifest, _, journal, lab, mutator, controller = harness
    await controller.setup(manifest.instance_id, "F02", str(uuid4()))
    request = str(uuid4())
    await controller.reset(manifest.instance_id, request)
    before, calls, samples = saved(journal.events), list(mutator.calls), lab.samples
    result = await controller.reset(manifest.instance_id, request)
    assert_result(result, action="reset", scenario="F02", phase="idle", request_id=request, replayed=True)
    assert result["target_state_met"] is True
    assert saved(journal.events) == before and mutator.calls == calls and lab.samples > samples


async def test_reset_of_idle_f00_records_no_container_change(harness):
    manifest, _, journal, _, mutator, controller = harness
    request = str(uuid4())
    result = await controller.reset(manifest.instance_id, request)
    assert_result(result, action="reset", scenario="F00", phase="idle", request_id=request)
    assert result["target_state_met"] is True and mutator.calls == []
    assert [event.kind for event in journal.events] == ["operation.intent", "operation.succeeded"]


async def test_successful_replay_refuses_actual_state_drift(harness):
    manifest, _, journal, lab, mutator, controller = harness
    request = str(uuid4())
    await controller.setup(manifest.instance_id, "F01", request)
    lab.set_running("worker", True)
    before, calls = saved(journal.events), list(mutator.calls)
    with pytest.raises(LabControlError) as failure:
        await controller.setup(manifest.instance_id, "F01", request)
    assert failure.value.code == "control_state_drift"
    assert saved(journal.events) == before and mutator.calls == calls


@pytest.mark.parametrize("action", ["setup", "reset"])
async def test_request_identity_cannot_be_reused_for_another_command(harness, action):
    manifest, _, journal, _, mutator, controller = harness
    request = str(uuid4())
    await controller.setup(manifest.instance_id, "F01", request)
    before, calls = saved(journal.events), list(mutator.calls)
    with pytest.raises(LabControlError) as failure:
        if action == "setup":
            await controller.setup(manifest.instance_id, "F02", request)
        else:
            await controller.reset(manifest.instance_id, request)
    assert failure.value.code == "control_request_conflict"
    assert saved(journal.events) == before and mutator.calls == calls


async def test_new_request_for_same_fault_verifies_and_records_unsent_target_step(harness):
    manifest, _, journal, lab, mutator, controller = harness
    await controller.setup(manifest.instance_id, "F01", str(uuid4()))
    sent, samples = list(mutator.sent), lab.samples
    request = str(uuid4())
    result = await controller.setup(manifest.instance_id, "F01", request)
    assert result["target_state_met"] is True and result["replayed"] is False
    assert mutator.sent == sent and lab.samples > samples
    observed = [event for event in journal.events if event.request_id == request and event.kind == "step.observed"]
    assert len(observed) == 1 and observed[0].sent is False


async def test_another_fault_requires_reset_before_new_setup(harness):
    manifest, _, journal, _, mutator, controller = harness
    await controller.setup(manifest.instance_id, "F01", str(uuid4()))
    before, calls = saved(journal.events), list(mutator.calls)
    with pytest.raises(LabControlError) as failure:
        await controller.setup(manifest.instance_id, "F02", str(uuid4()))
    assert failure.value.code == "control_scenario_conflict"
    assert saved(journal.events) == before and mutator.calls == calls


async def test_verify_reports_actual_false_without_repair_or_journal_changes(harness):
    manifest, _, journal, lab, mutator, controller = harness
    lab.set_running("worker", False)
    result = await controller.verify(manifest.instance_id, "F00")
    assert result["action"] == "verify" and result["target_state_met"] is False
    assert result["service_readiness"] == "not_checked" and result["replayed"] is False
    assert journal.events == [] and mutator.calls == [] and not journal.held


async def test_busy_instance_lock_prevents_any_observation_or_mutation(harness):
    manifest, _, journal, lab, mutator, controller = harness
    journal.busy = True
    with pytest.raises(LabControlError) as failure:
        await controller.setup(manifest.instance_id, "F01", str(uuid4()))
    assert failure.value.code == "control_busy"
    assert lab.calls == [] and mutator.calls == [] and journal.events == []


async def test_manifest_changed_while_entering_lock_is_rejected_before_intent(harness):
    manifest, store, journal, lab, mutator, controller = harness

    def replace_metadata():
        payload = manifest.model_dump(mode="json")
        payload["owner_id"] = str(uuid4())
        store.manifest = LabManifest.model_validate_json(json.dumps(payload))

    journal.on_lock_enter = replace_metadata
    with pytest.raises(LabControlError) as failure:
        await controller.setup(manifest.instance_id, "F01", str(uuid4()))
    assert failure.value.code == "identity_mismatch"
    assert lab.calls == [] and mutator.calls == [] and journal.events == [] and not journal.held


async def test_failed_operation_intent_has_no_external_effect(harness):
    manifest, _, journal, _, mutator, controller = harness
    journal.failures["operation.intent"] = 1
    with pytest.raises(LabControlError) as failure:
        await controller.setup(manifest.instance_id, "F01", str(uuid4()))
    assert failure.value.code == "control_storage_error"
    assert mutator.calls == [] and journal.events == [] and not journal.held


async def test_failed_step_intent_does_not_send_the_step(harness):
    manifest, _, journal, _, mutator, controller = harness
    journal.failures["step.intent"] = 1
    with pytest.raises(LabControlError) as failure:
        await controller.setup(manifest.instance_id, "F01", str(uuid4()))
    assert failure.value.code in {"control_storage_error", "control_unknown"}
    assert mutator.calls == []
    assert journal.events[0].kind == "operation.intent"
    assert not any(event.kind == "operation.succeeded" for event in journal.events)
    result = await controller.verify(manifest.instance_id)
    assert result["phase"] == "unknown"


async def test_timeout_after_actual_effect_preserves_unknown_and_refuses_same_request(harness):
    manifest, _, journal, lab, mutator, controller = harness
    request = str(uuid4())
    mutator.fail_after_effect = LabControlError("docker_timeout")
    with pytest.raises(LabControlError) as failure:
        await controller.setup(manifest.instance_id, "F01", request)
    assert failure.value.code in {"docker_timeout", "control_unknown"}
    assert lab.containers["worker"]["State"]["Running"] is False
    before, calls = saved(journal.events), list(mutator.calls)
    result = await controller.verify(manifest.instance_id)
    assert result["phase"] == "unknown"
    with pytest.raises(LabControlError) as repeated:
        await controller.setup(manifest.instance_id, "F01", request)
    assert repeated.value.code == "control_unknown"
    assert saved(journal.events) == before and mutator.calls == calls


async def test_unknown_cannot_be_replaced_by_new_setup_request(harness):
    manifest, _, journal, _, mutator, controller = harness
    mutator.fail_after_effect = LabControlError("docker_timeout")
    with pytest.raises(LabControlError):
        await controller.setup(manifest.instance_id, "F01", str(uuid4()))
    before, calls = saved(journal.events), list(mutator.calls)
    with pytest.raises(LabControlError) as failure:
        await controller.setup(manifest.instance_id, "F01", str(uuid4()))
    assert failure.value.code == "control_unknown"
    assert saved(journal.events) == before and mutator.calls == calls


@pytest.mark.parametrize("failed_kind", ["step.observed", "operation.succeeded"])
async def test_result_storage_failure_never_publishes_success(harness, failed_kind):
    manifest, _, journal, _, mutator, controller = harness
    request = str(uuid4())
    journal.failures[failed_kind] = 1
    with pytest.raises(LabControlError) as failure:
        await controller.setup(manifest.instance_id, "F01", request)
    assert failure.value.code in {"control_storage_error", "control_unknown"}
    assert len(mutator.sent) == 1
    assert not any(event.kind == "operation.succeeded" for event in journal.events)
    before = saved(journal.events)
    result = await controller.verify(manifest.instance_id)
    assert result["phase"] == "unknown" and saved(journal.events) == before


async def test_reset_result_save_failure_stops_before_remaining_plan_steps(harness):
    manifest, _, journal, lab, mutator, controller = harness
    await controller.setup(manifest.instance_id, "F02", str(uuid4()))
    mutator.calls.clear()
    journal.failures["step.observed"] = 1
    request = str(uuid4())
    with pytest.raises(LabControlError) as failure:
        await controller.reset(manifest.instance_id, request)
    assert failure.value.code in {"control_storage_error", "control_unknown"}
    assert mutator.calls == [("redis", "stop", manifest.resources["redis"].container_id)]
    assert lab.containers["redis"]["State"]["Running"] is False
    assert not any(event.kind == "operation.succeeded" and event.request_id == request for event in journal.events)
    assert (await controller.verify(manifest.instance_id))["phase"] == "unknown"


@pytest.mark.parametrize("unknown_save_fails", [False, True])
async def test_external_cancellation_wins_even_when_unknown_cannot_be_saved(harness, unknown_save_fails):
    manifest, _, journal, _, mutator, controller = harness
    if unknown_save_fails:
        journal.failures["operation.unknown"] = 1
    mutator.fail_after_effect = asyncio.CancelledError()
    with pytest.raises(asyncio.CancelledError):
        await controller.setup(manifest.instance_id, "F01", str(uuid4()))
    assert not journal.held and len(mutator.sent) == 1
    result = await controller.verify(manifest.instance_id)
    assert result["phase"] == "unknown"
    assert not any(event.kind == "operation.succeeded" for event in journal.events)


@pytest.mark.parametrize("last_kind", ["step.intent", "step.observed"])
async def test_new_reset_closes_old_interrupted_request_without_rewriting_history(harness, last_kind):
    manifest, _, journal, lab, mutator, controller = harness
    old, new = str(uuid4()), str(uuid4())
    plan = plan_for("setup", "F01", manifest)
    with journal.locked(manifest):
        journal.append(request_id=old, action="setup", scenario="F01", kind="operation.intent", plan=plan)
        journal.append(request_id=old, action="setup", scenario="F01", kind="step.intent", plan=plan, step_index=0)
        lab.set_running("worker", False)
        if last_kind == "step.observed":
            journal.append(request_id=old, action="setup", scenario="F01", kind="step.observed", plan=plan,
                           step_index=0, observation=lab.observation(), sent=True)
    before = saved(journal.events)
    result = await controller.reset(manifest.instance_id, new)
    assert_result(result, action="reset", scenario="F01", phase="idle", request_id=new)
    assert saved(journal.events[:len(before)]) == before
    closure = journal.events[len(before)]
    assert closure.kind == "operation.unknown" and closure.request_id == old and closure.error_code == "control_interrupted"
    assert journal.events[len(before) + 1].kind == "operation.intent"
    assert journal.events[len(before) + 1].request_id == new
    assert mutator.calls == [(step.role, step.verb, step.container_id) for step in plan_for("reset", "F01", manifest)]


async def test_identity_change_between_steps_stops_before_the_next_send(harness):
    manifest, _, journal, lab, mutator, controller = harness
    await controller.setup(manifest.instance_id, "F02", str(uuid4()))
    mutator.calls.clear()
    request = str(uuid4())

    def change_identity(event):
        if event.request_id == request and event.kind == "step.observed" and event.step_index == 0:
            lab.containers["worker"]["Image"] = "sha256:" + identity("foreign-image")

    journal.after_append = change_identity
    with pytest.raises(LabControlError):
        await controller.reset(manifest.instance_id, request)
    assert len(mutator.calls) == 1
    own = [event for event in journal.events if event.request_id == request]
    assert len([event for event in own if event.kind == "step.intent"]) == 1
    assert not any(event.kind == "operation.succeeded" for event in own)


@pytest.mark.parametrize("scenario", ["F04", "all", "worker", None, True])
async def test_invalid_or_unimplemented_scenarios_have_zero_effects(harness, scenario):
    manifest, _, journal, _, mutator, controller = harness
    with pytest.raises(LabControlError):
        await controller.setup(manifest.instance_id, scenario, str(uuid4()))
    assert journal.events == [] and mutator.calls == []


@pytest.mark.parametrize("request_id", ["", "retry", uuid4().hex, "B10342D0-4BDF-4AB2-8202-F6A91933F804", True, None])
async def test_mutations_require_a_canonical_stable_request_identity(harness, request_id):
    manifest, _, journal, _, mutator, controller = harness
    with pytest.raises(LabControlError):
        await controller.setup(manifest.instance_id, "F01", request_id)
    assert journal.events == [] and mutator.calls == []
