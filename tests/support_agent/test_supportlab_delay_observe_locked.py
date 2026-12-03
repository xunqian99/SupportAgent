"""Shared bound observations use an existing real journal capability.

The directories, binding and OS lock are real local fixtures. Docker facts are
controlled observations; these tests do not establish a live mounted F04.
"""

import asyncio
import json
from datetime import datetime, timedelta
from uuid import uuid4

import pytest

from support_agent.test_supportlab_delay_binding_host import (
    binding_path,
    journal_bytes,
)
from support_agent.test_supportlab_delay_binding_host import (
    environment as environment,
)
from techresearch.supportlab_control_files import ManifestStore
from techresearch.supportlab_delay import DelayFile
from techresearch.supportlab_delay_binding import binding_bytes, binding_fingerprint
from techresearch.supportlab_fault_journal import FaultJournal
from techresearch.supportlab_manifest import LabControlError


@pytest.fixture
async def bound_environment(environment):
    env = environment
    await env.manager.bind(env.manifest.instance_id, env.runtime)
    env.saved_binding = env.bindings.actual.load(env.manifest.instance_id)
    env.binding_hash = binding_fingerprint(env.saved_binding)
    env.inspector.calls.clear()
    env.mounts.calls.clear()
    return env


def stored_facts(env):
    target = binding_path(env)
    manifest = env.control / env.manifest.instance_id / "manifest.json"
    return {
        "binding": (target.read_bytes(), target.stat().st_mtime_ns),
        "manifest": (manifest.read_bytes(), manifest.stat().st_mtime_ns),
        "journal": journal_bytes(env),
    }


def assert_complete_observation(value, env, milliseconds):
    assert set(value) == {
        "schema_version", "observed_at", "instance_id", "daemon_id", "network", "resources", "delay",
    }
    assert value["schema_version"] == "supportlab-fault-inspection-v2"
    assert datetime.fromisoformat(value["observed_at"]).utcoffset() == timedelta(0)
    assert value["instance_id"] == env.manifest.instance_id
    assert value["daemon_id"] == env.manifest.daemon_id
    assert value["network"]["network_id"] == env.manifest.network_id
    assert set(value["resources"]) == set(env.manifest.resources)
    for role, expected in env.manifest.resources.items():
        assert value["resources"][role] == {
            "container_id": expected.container_id, "image_id": expected.image_id,
            "running": True, "status": "running",
        }
    assert set(value["network"]["member_ids"]) == {
        item.container_id for item in env.manifest.resources.values()
    }
    assert value["delay"] == {
        "binding_sha256": env.binding_hash,
        "downstream_id": env.manifest.resources["downstream"].container_id,
        "delay_ms": milliseconds,
        "mount_verified": True,
    }
    assert type(value["delay"]["delay_ms"]) is int
    assert value["delay"]["mount_verified"] is True
    rendered = json.dumps(value, ensure_ascii=False)
    assert json.dumps(str(env.runtime), ensure_ascii=False) not in rendered
    assert json.dumps(str(env.control), ensure_ascii=False) not in rendered
    assert "runtime_directory" not in rendered and "mount_source" not in rendered


@pytest.mark.parametrize("milliseconds", [0, 5000])
async def test_locked_observation_reuses_the_held_lock_and_returns_all_public_facts(
    bound_environment, milliseconds,
):
    env = bound_environment
    env.delay.set(milliseconds)
    before = stored_facts(env)
    with env.journal.locked(env.manifest) as locked:
        result = await env.manager.observe_locked(env.manifest, locked, env.binding_hash)
        assert env.journal.held
        assert_complete_observation(result, env, milliseconds)
    assert stored_facts(env) == before
    assert set(env.mounts.calls) == {item.container_id for item in env.manifest.resources.values()}
    assert not env.journal.held and len(env.bindings.saves) == 1


async def test_observation_refuses_an_expired_real_capability_before_resource_reads(bound_environment):
    env = bound_environment
    with env.journal.locked(env.manifest) as locked:
        pass
    before = stored_facts(env)
    with pytest.raises(LabControlError) as error:
        await env.manager.observe_locked(env.manifest, locked, env.binding_hash)
    assert error.value.code == "control_lock_required"
    assert env.inspector.calls == [] and env.mounts.calls == []
    assert stored_facts(env) == before and not env.journal.held


async def test_observation_refuses_a_valid_capability_from_another_root(bound_environment):
    env = bound_environment
    other = env.control.with_name("another-control-root")
    ManifestStore(other).save(env.manifest)
    before = stored_facts(env)
    with FaultJournal(other).locked(env.manifest) as foreign:
        with pytest.raises(LabControlError) as error:
            await env.manager.observe_locked(env.manifest, foreign, env.binding_hash)
    assert error.value.code == "control_lock_required"
    assert env.inspector.calls == [] and env.mounts.calls == []
    assert stored_facts(env) == before


async def test_observation_refuses_a_capability_for_another_manifest(bound_environment):
    env = bound_environment
    other = env.manifest.model_copy(update={"instance_id": uuid4().hex})
    ManifestStore(env.control).save(other)
    before = stored_facts(env)
    with FaultJournal(env.control).locked(other) as foreign:
        with pytest.raises(LabControlError) as error:
            await env.manager.observe_locked(env.manifest, foreign, env.binding_hash)
    assert error.value.code == "control_lock_required"
    assert env.inspector.calls == [] and env.mounts.calls == []
    assert stored_facts(env) == before


@pytest.mark.parametrize("expected_hash", [None, "e" * 64])
async def test_observation_does_not_adopt_another_expected_binding(bound_environment, expected_hash):
    env = bound_environment
    before = stored_facts(env)
    with env.journal.locked(env.manifest) as locked:
        with pytest.raises(LabControlError) as error:
            await env.manager.observe_locked(env.manifest, locked, expected_hash)
        assert error.value.code == "delay_binding_mismatch"
    assert env.inspector.calls == [] and env.mounts.calls == []
    assert stored_facts(env) == before


async def test_observation_does_not_fallback_when_the_binding_is_missing(bound_environment):
    env = bound_environment
    binding_path(env).unlink()
    with env.journal.locked(env.manifest) as locked:
        with pytest.raises(LabControlError) as error:
            await env.manager.observe_locked(env.manifest, locked, env.binding_hash)
    assert error.value.code == "delay_binding_missing"
    assert env.inspector.calls == [] and env.mounts.calls == []
    assert not binding_path(env).exists() and journal_bytes(env) == {}


async def test_observation_refuses_a_binding_replaced_during_mount_reads(bound_environment):
    env = bound_environment
    replacement = env.saved_binding.model_copy(update={
        "created_at": env.saved_binding.created_at + timedelta(seconds=1),
    })
    replacement_bytes = binding_bytes(replacement)
    assert binding_fingerprint(replacement) != env.binding_hash
    changed = []

    def replace_binding(role):
        if not changed:
            # An explicit external file replacement, never a product rebind.
            binding_path(env).write_bytes(replacement_bytes)
            changed.append(role)

    env.mounts.on_read = replace_binding
    with env.journal.locked(env.manifest) as locked:
        with pytest.raises(LabControlError) as error:
            await env.manager.observe_locked(env.manifest, locked, env.binding_hash)
    assert error.value.code == "delay_binding_mismatch"
    assert changed and binding_path(env).read_bytes() == replacement_bytes
    assert journal_bytes(env) == {} and len(env.bindings.saves) == 1


async def test_observation_rechecks_directory_identity_after_the_final_resource_sample(bound_environment):
    env = bound_environment
    before = stored_facts(env)
    original_network = env.inspector.inspect_network
    reads = []

    async def read_network(identity):
        observed = await original_network(identity)
        reads.append(identity)
        if len(reads) == 2:
            env.runtime.rename(env.runtime.with_name("runtime-before-final-sample"))
            env.runtime.mkdir()
            DelayFile(env.runtime, env.manifest.instance_id).create()
        return observed

    env.inspector.inspect_network = read_network
    with env.journal.locked(env.manifest) as locked:
        with pytest.raises(LabControlError) as error:
            await env.manager.observe_locked(env.manifest, locked, env.binding_hash)
    assert error.value.code == "delay_binding_mismatch" and len(reads) == 2
    assert stored_facts(env) == before


async def test_observation_rechecks_manifest_after_the_final_resource_sample(bound_environment):
    env = bound_environment
    before = stored_facts(env)
    original_network = env.inspector.inspect_network
    reads = []

    async def read_network(identity):
        observed = await original_network(identity)
        reads.append(identity)
        if len(reads) == 2:
            env.store.override = env.manifest.model_copy(update={"daemon_id": "new-final-observe-manifest"})
        return observed

    env.inspector.inspect_network = read_network
    with env.journal.locked(env.manifest) as locked:
        with pytest.raises(LabControlError) as error:
            await env.manager.observe_locked(env.manifest, locked, env.binding_hash)
    assert error.value.code == "identity_mismatch" and len(reads) == 2
    assert stored_facts(env) == before


async def test_observation_rechecks_the_capability_before_returning(bound_environment):
    env = bound_environment
    before = stored_facts(env)
    changed = []
    with env.journal.locked(env.manifest) as locked:
        def invalidate_capability(role):
            if not changed:
                # Controlled capability invalidation; the OS lock is released
                # by the real context manager after this assertion.
                locked._active = False
                changed.append(role)

        env.mounts.on_read = invalidate_capability
        with pytest.raises(LabControlError) as error:
            await env.manager.observe_locked(env.manifest, locked, env.binding_hash)
        assert error.value.code == "control_lock_required"
    assert changed and stored_facts(env) == before


@pytest.mark.parametrize("failure", ["missing", "malformed"])
async def test_locked_observation_maps_configuration_errors_without_private_details(bound_environment, failure):
    env = bound_environment
    if failure == "missing":
        (env.runtime / "delay.json").unlink()
    else:
        (env.runtime / "delay.json").write_bytes(b"private-invalid-runtime-content")
    before = stored_facts(env)
    with env.journal.locked(env.manifest) as locked:
        with pytest.raises(LabControlError) as error:
            await env.manager.observe_locked(env.manifest, locked, env.binding_hash)
    assert error.value.code == "delay_configuration_unavailable"
    assert "private" not in str(error.value) and str(env.runtime) not in str(error.value)
    assert stored_facts(env) == before


async def test_cancelled_locked_observation_propagates_and_does_not_publish(bound_environment):
    env = bound_environment
    before = stored_facts(env)

    def cancel(role):
        raise asyncio.CancelledError

    env.mounts.on_read = cancel
    with env.journal.locked(env.manifest) as locked:
        with pytest.raises(asyncio.CancelledError):
            await env.manager.observe_locked(env.manifest, locked, env.binding_hash)
    assert stored_facts(env) == before and len(env.bindings.saves) == 1
    assert not env.journal.held


async def test_public_verify_uses_the_locked_shared_observation_without_journal_writes(
    bound_environment, monkeypatch,
):
    env = bound_environment
    original = env.manager.observe_locked
    calls = []

    async def observe(manifest, locked, expected_binding_sha256):
        assert env.journal.held
        calls.append(expected_binding_sha256)
        return await original(manifest, locked, expected_binding_sha256)

    monkeypatch.setattr(env.manager, "observe_locked", observe)
    env.delay.set(5000)
    before = stored_facts(env)
    result = await env.manager.verify(env.manifest.instance_id)
    assert calls == [env.binding_hash]
    assert result == {
        "schema_version": "supportlab-delay-binding-result-v1", "action": "check",
        "instance_id": env.manifest.instance_id, "binding_sha256": env.binding_hash,
        "downstream_id": env.manifest.resources["downstream"].container_id,
        "delay_ms": 5000, "mount_verified": True,
    }
    assert stored_facts(env) == before and len(env.bindings.saves) == 1
    assert not env.journal.held
