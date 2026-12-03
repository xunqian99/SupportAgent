"""Fixed host mutations: safe selection, argv, actual observation and deadline."""

import asyncio
import copy
import json
import sys
from datetime import UTC, datetime
from uuid import uuid4

import pytest

from techresearch.supportlab_fault_docker import DockerMutator
from techresearch.supportlab_fault_journal import FaultStep
from techresearch.supportlab_manifest import LabControlError, LabManifest

ROLES = ("api", "mcp", "worker", "redis", "postgres", "downstream")


def fixture_lab():
    instance = uuid4().hex
    resources = {
        role: {"container_id": format(i, "064x"), "image_id": "sha256:" + format(i + 10, "064x")}
        for i, role in enumerate(ROLES, 1)
    }
    manifest = LabManifest.model_validate_json(
        json.dumps(
            {
                "schema_version": "supportlab-control-manifest-v1",
                "instance_id": instance,
                "owner_id": str(uuid4()),
                "project": "supportlab-mutation-test",
                "environment_id": "supportlab",
                "queue": "supportlab.tasks",
                "worker_name": "supportlab@worker",
                "daemon_id": "test-daemon",
                "network_id": "f" * 64,
                "created_at": datetime.now(UTC).isoformat(),
                "resources": resources,
            }
        )
    )
    labels = {
        "techresearch.acceptance_owner": instance,
        "com.docker.compose.project": manifest.project,
    }
    containers = {
        role: {
            "Id": item["container_id"],
            "Image": item["image_id"],
            "Config": {"Labels": labels | {"techresearch.acceptance_role": role}},
            "State": {
                "Running": True,
                "Status": "running",
                "Paused": False,
                "Restarting": False,
                "Dead": False,
            },
            "HostConfig": {"NetworkMode": manifest.network_id, "RestartPolicy": {"Name": "no"}},
            "NetworkSettings": {
                "Networks": {"supportlab-test": {"NetworkID": manifest.network_id}}
            },
        }
        for role, item in resources.items()
    }
    network = {
        "Id": manifest.network_id,
        "Name": "supportlab-test",
        "Labels": labels | {"techresearch.acceptance_role": "network"},
        "Containers": {item["container_id"]: {} for item in resources.values()},
    }

    class Inspector:
        async def daemon_id(self):
            return manifest.daemon_id

        async def inspect_container(self, identity):
            return copy.deepcopy(
                next(value for value in containers.values() if value["Id"] == identity)
            )

        async def inspect_network(self, identity):
            return copy.deepcopy(network)

    return manifest, containers, network, Inspector()


class Process:
    def __init__(self, raw, code=0):
        self.stdout, self.stderr = asyncio.StreamReader(), asyncio.StreamReader()
        self.stdout.feed_data(raw)
        self.stdout.feed_eof()
        self.stderr.feed_eof()
        self.returncode = code

    async def wait(self):
        return self.returncode

    def kill(self):
        self.returncode = -9


@pytest.mark.parametrize(
    "role,verb", [("worker", "stop"), ("redis", "stop"), ("postgres", "start")]
)
async def test_fixed_mutation_uses_full_identity_and_verifies_actual_target(role, verb):
    manifest, containers, network, inspector = fixture_lab()
    container = containers[role]
    initial = verb != "start"
    container["State"].update(Running=initial, Status="running" if initial else "exited")
    if not initial:
        network["Containers"].pop(container["Id"])
    calls = []

    async def spawn(*args, **kwargs):
        calls.append((args, kwargs))
        running = verb == "start"
        container["State"].update(Running=running, Status="running" if running else "exited")
        if running:
            network["Containers"][container["Id"]] = {}
        else:
            network["Containers"].pop(container["Id"], None)
        return Process((container["Id"] + "\n").encode())

    result = await DockerMutator(inspector=inspector, spawn=spawn).apply_step(
        manifest, FaultStep(role=role, verb=verb, container_id=container["Id"])
    )
    assert result["sent"] is True and result["observation"]["resources"][role]["running"] is (
        verb == "start"
    )
    expected = (
        ("docker", "container", verb, "--timeout", "8", container["Id"])
        if verb == "stop"
        else ("docker", "container", "start", container["Id"])
    )
    assert calls[0][0] == expected and calls[0][1].get("shell", False) is False


async def test_already_matched_step_is_observed_without_sending_a_mutation():
    manifest, _, _, inspector = fixture_lab()

    async def forbidden(*args, **kwargs):
        raise AssertionError("no mutation expected")

    result = await DockerMutator(inspector=inspector, spawn=forbidden).apply_step(
        manifest,
        FaultStep(
            role="worker", verb="start", container_id=manifest.resources["worker"].container_id
        ),
    )
    assert (
        result["sent"] is False and result["observation"]["resources"]["worker"]["running"] is True
    )


@pytest.mark.parametrize("change", ["foreign_id", "foreign_owner", "wrong_role", "wrong_verb"])
async def test_bad_selection_or_changed_ownership_causes_zero_physical_commands(change):
    manifest, containers, _, inspector = fixture_lab()
    data = {
        "role": "worker",
        "verb": "stop",
        "container_id": manifest.resources["worker"].container_id,
    }
    if change == "foreign_id":
        data["container_id"] = "a" * 64
    elif change == "foreign_owner":
        containers["worker"]["Config"]["Labels"]["techresearch.acceptance_owner"] = "b" * 32
    elif change == "wrong_role":
        data["role"] = "api"
    else:
        data["verb"] = "remove"
    called = []

    async def spawn(*args, **kwargs):
        called.append(args)
        return Process(b"")

    with pytest.raises(LabControlError):
        await DockerMutator(inspector=inspector, spawn=spawn).apply_step(
            manifest, FaultStep.model_construct(**data)
        )
    assert called == []


async def test_successful_cli_ack_does_not_substitute_for_actual_postcondition():
    manifest, _, _, inspector = fixture_lab()
    identity = manifest.resources["worker"].container_id

    async def spawn(*args, **kwargs):
        return Process((identity + "\n").encode())

    with pytest.raises(LabControlError):
        await DockerMutator(inspector=inspector, spawn=spawn).apply_step(
            manifest, FaultStep(role="worker", verb="stop", container_id=identity)
        )


@pytest.mark.parametrize("value", [True, 0, 5, 8, 21, float("nan")])
def test_mutation_budget_exceeds_stop_grace_and_remains_bounded(value):
    with pytest.raises(ValueError):
        DockerMutator(timeout_seconds=value)


async def test_external_cancel_reaps_client_without_claiming_daemon_cancellation():
    manifest, _, _, inspector = fixture_lab()
    children = []

    async def spawn(*args, **kwargs):
        # Deliberately substituted Python, no Docker daemon or real mutation.
        child = await asyncio.create_subprocess_exec(
            sys.executable,
            "-I",
            "-c",
            "import time;time.sleep(30)",
            stdin=kwargs["stdin"],
            stdout=kwargs["stdout"],
            stderr=kwargs["stderr"],
            limit=kwargs["limit"],
        )
        children.append(child)
        return child

    task = asyncio.create_task(
        DockerMutator(inspector=inspector, spawn=spawn).apply_step(
            manifest,
            FaultStep(
                role="worker", verb="stop", container_id=manifest.resources["worker"].container_id
            ),
        )
    )
    try:
        while not children:
            if task.done():
                await task
                pytest.fail("operation ended before its owned client was spawned")
            await asyncio.sleep(0.005)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert children[0].returncode is not None
    finally:
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        for child in children:
            if child.returncode is None:
                child.kill()
            await asyncio.gather(child.stdout.read(), child.stderr.read(), child.wait())


async def test_post_stop_worker_exit_during_sampling_reloads_facts_without_resending():
    manifest, containers, network, inspector = fixture_lab()
    original_network = inspector.inspect_network
    sent, network_reads = [], []

    async def read_network(identity):
        network_reads.append(identity)
        if sent and len(network_reads) == 2:
            # The container read already returned running. Before the network
            # read, broker loss makes the actual worker leave the network.
            containers["worker"]["State"].update(Running=False, Status="exited")
            network["Containers"].pop(manifest.resources["worker"].container_id)
        return await original_network(identity)

    inspector.inspect_network = read_network

    async def spawn(*args, **kwargs):
        sent.append(args)
        containers["redis"]["State"].update(Running=False, Status="exited")
        network["Containers"].pop(manifest.resources["redis"].container_id)
        return Process((manifest.resources["redis"].container_id + "\n").encode())

    result = await DockerMutator(inspector=inspector, spawn=spawn).apply_step(
        manifest, FaultStep(role="redis", verb="stop", container_id=manifest.resources["redis"].container_id)
    )
    assert result["sent"] is True and len(sent) == 1
    assert len(network_reads) == 3  # before, inconsistent after, complete fresh after
    assert result["observation"]["resources"]["worker"]["running"] is False
    assert result["observation"]["resources"]["redis"]["running"] is False
    assert manifest.resources["worker"].container_id not in result["observation"]["network"]["member_ids"]


@pytest.mark.parametrize("change", ["owner", "image", "container_id", "network_id", "extra_member"])
async def test_permanent_identity_mismatch_is_bounded_and_never_sends(change):
    manifest, containers, network, inspector = fixture_lab()
    if change == "owner":
        containers["worker"]["Config"]["Labels"]["techresearch.acceptance_owner"] = "b" * 32
    elif change == "image":
        containers["worker"]["Image"] = "sha256:" + "b" * 64
    elif change == "container_id":
        containers["worker"]["Id"] = "b" * 64
    elif change == "network_id":
        network["Id"] = "b" * 64
    else:
        network["Containers"]["b" * 64] = {}
    reads, sent = [], []
    original_network = inspector.inspect_network

    async def read_network(identity):
        reads.append(identity)
        return await original_network(identity)

    # Selecting by the requested role keeps the deliberately mismatched raw
    # container ID observable instead of failing in the fixture's lookup.
    async def read_container(identity):
        role = next(role for role, item in manifest.resources.items() if item.container_id == identity)
        return copy.deepcopy(containers[role])

    async def spawn(*args, **kwargs):
        sent.append(args)
        raise AssertionError("invalid ownership cannot cause a physical mutation")

    inspector.inspect_network, inspector.inspect_container = read_network, read_container
    with pytest.raises(LabControlError) as error:
        await DockerMutator(inspector=inspector, spawn=spawn).apply_step(
            manifest, FaultStep(role="worker", verb="stop", container_id=manifest.resources["worker"].container_id)
        )
    assert error.value.code == "identity_mismatch"
    assert len(reads) == 2 and sent == []


@pytest.mark.parametrize("code", ["identity_mismatch", "docker_timeout", "docker_response_invalid"])
async def test_sampling_read_errors_are_not_retried_even_when_named_identity_mismatch(code):
    manifest, _, _, inspector = fixture_lab()
    reads, sent = [], []

    async def read_network(identity):
        reads.append(identity)
        raise LabControlError(code)

    async def spawn(*args, **kwargs):
        sent.append(args)
        raise AssertionError("failed reading cannot cause a mutation")

    inspector.inspect_network = read_network
    with pytest.raises(LabControlError) as error:
        await DockerMutator(inspector=inspector, spawn=spawn).apply_step(
            manifest, FaultStep(role="worker", verb="stop", container_id=manifest.resources["worker"].container_id)
        )
    assert error.value.code == code and len(reads) == 1 and sent == []


async def test_daemon_change_during_sampling_is_not_retried_or_mutated():
    manifest, _, _, inspector = fixture_lab()
    daemon_reads = []

    async def daemon_id():
        daemon_reads.append(True)
        return manifest.daemon_id if len(daemon_reads) == 1 else "another-daemon"

    async def forbidden(*args, **kwargs):
        raise AssertionError("changed daemon cannot cause a mutation")

    inspector.daemon_id = daemon_id
    with pytest.raises(LabControlError) as error:
        await DockerMutator(inspector=inspector, spawn=forbidden).apply_step(
            manifest, FaultStep(role="worker", verb="stop", container_id=manifest.resources["worker"].container_id)
        )
    assert error.value.code == "identity_mismatch" and len(daemon_reads) == 2
