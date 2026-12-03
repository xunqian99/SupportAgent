"""Versioned fault facts over actual local journals and immutable bindings.

The observations are explicit synthetic input. These tests prove journal and
lock contracts, not an actual mounted delay, HTTP timing or Docker fault.
"""

import json
import os
import stat
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from types import SimpleNamespace
from uuid import uuid4

import pytest

from techresearch import supportlab_fault_journal as journal
from techresearch.supportlab_delay_binding import (
    DelayBinding,
    DelayBindingStore,
    binding_bytes,
    binding_fingerprint,
)
from techresearch.supportlab_manifest import LabControlError, LabManifest, ManifestStore

ROLES = ("api", "mcp", "worker", "redis", "postgres", "downstream")
PRIVATE = "private-synthetic-journal-value-must-not-escape"


@pytest.fixture
def bound(tmp_path):
    manifest = LabManifest.model_validate_json(json.dumps({
        "schema_version": "supportlab-control-manifest-v1", "instance_id": uuid4().hex,
        "project": "supportlab-journal-v2", "environment_id": "supportlab-v2",
        "owner_id": str(uuid4()), "queue": "supportlab.v2", "worker_name": "supportlab@v2",
        "daemon_id": "journal-v2-daemon", "network_id": "f" * 64,
        "created_at": datetime.now(UTC).isoformat(),
        "resources": {role: {"container_id": format(index, "064x"),
                              "image_id": "sha256:" + format(index + 20, "064x")}
                      for index, role in enumerate(ROLES, 1)},
    }))
    root, runtime = tmp_path / "control", tmp_path / "runtime"
    runtime.mkdir()
    ManifestStore(root).save(manifest)
    metadata = runtime.stat()
    binding = DelayBinding(
        schema_version="supportlab-delay-binding-v1", instance_id=manifest.instance_id,
        manifest_sha256=journal.manifest_fingerprint(manifest), daemon_id=manifest.daemon_id,
        downstream_id=manifest.resources["downstream"].container_id,
        runtime_directory=str(runtime), directory_device=metadata.st_dev, directory_inode=metadata.st_ino,
        mount_source=str(runtime), mount_destination="/app/supportlab-delay", mount_type="bind", read_only=True,
        created_at=datetime.now(UTC),
    )
    path = DelayBindingStore(root).save(binding)
    return SimpleNamespace(manifest=manifest, root=root, runtime=runtime, binding=binding,
                           hash=binding_fingerprint(binding), binding_path=path)


def observed(context, *, milliseconds=0, stopped=(), version=2):
    manifest = context.manifest
    value = {
        "schema_version": "supportlab-control-inspection-v1", "observed_at": datetime.now(UTC).isoformat(),
        "instance_id": manifest.instance_id, "daemon_id": manifest.daemon_id,
        "network": {"network_id": manifest.network_id, "name": "journal-v2-network",
                    "member_ids": sorted(item.container_id for role, item in manifest.resources.items() if role not in stopped)},
        "resources": {role: {"container_id": item.container_id, "image_id": item.image_id,
                              "running": role not in stopped, "status": "exited" if role in stopped else "running"}
                      for role, item in manifest.resources.items()},
    }
    if version == 2:
        value["schema_version"] = "supportlab-fault-inspection-v2"
        value["delay"] = {"binding_sha256": context.hash,
                          "downstream_id": manifest.resources["downstream"].container_id,
                          "delay_ms": milliseconds, "mount_verified": True}
    return value


def files(context):
    folder = context.root / context.manifest.instance_id / "journal"
    return {path.name: (path.read_bytes(), path.stat().st_mtime_ns) for path in sorted(folder.glob("*.json"))}


def error(operation, *, codes=("journal_invalid",)):
    with pytest.raises(LabControlError) as caught:
        operation()
    assert caught.value.code in codes and PRIVATE not in str(caught.value)
    return caught.value


def info(context, *, action="setup", scenario="F04", request_id=None):
    return {"request_id": request_id or str(uuid4()), "action": action, "scenario": scenario,
            "plan": journal.build_bound_plan(action, scenario, context.manifest, context.hash),
            "binding_sha256": context.hash}


def payload(context, *, action="setup", scenario="F04", kind="operation.intent"):
    delay = {"role": "downstream", "verb": "set_delay", "delay_ms": 5000,
             "binding_sha256": context.hash}
    if (action, scenario) == ("setup", "F04"):
        plan = [delay]
    elif (action, scenario) == ("setup", "F00"):
        plan = []
    elif (action, scenario) == ("reset", "F02"):
        plan = [delay | {"delay_ms": 0}] + [
            {"role": role, "verb": verb, "container_id": context.manifest.resources[role].container_id}
            for role, verb in (("redis", "stop"), ("redis", "start"), ("worker", "stop"), ("worker", "start"))
        ]
    else:
        raise AssertionError("unsupported schema fixture")
    return {"schema_version": "supportlab-fault-event-v2", "seq": 1, "previous_sha256": None,
            "instance_id": context.manifest.instance_id,
            "manifest_sha256": journal.manifest_fingerprint(context.manifest),
            "created_at": datetime.now(UTC).isoformat(), "request_id": str(uuid4()),
            "action": action, "scenario": scenario, "kind": kind,
            "plan": plan,
            "binding_sha256": context.hash, "step_index": None,
            "observation": observed(context), "sent": None, "error_code": None}


def complete(session, context, *, action="setup", scenario="F04", milliseconds=0, stopped=()):
    values = info(context, action=action, scenario=scenario)
    current = observed(context, milliseconds=milliseconds, stopped=stopped)
    session.append(**values, kind="operation.intent", observation=current)
    stopped = set(stopped)
    for index, step in enumerate(values["plan"]):
        session.append(**values, kind="step.intent", step_index=index, observation=current)
        if step.role == "downstream":
            milliseconds = step.delay_ms
        elif step.verb == "stop":
            stopped.add(step.role)
        else:
            stopped.discard(step.role)
        current = observed(context, milliseconds=milliseconds, stopped=stopped)
        session.append(**values, kind="step.observed", step_index=index, observation=current, sent=True)
    session.append(**values, kind="operation.succeeded", observation=current)
    return values


def seed_legacy_zero(context):
    """Prepare a valid pre-existing noncanonical v1 prefix as fixture input."""
    folder = context.root / context.manifest.instance_id / "journal"
    folder.mkdir()
    first = payload(context, scenario="F00")
    first.pop("binding_sha256")
    first.update(schema_version="supportlab-fault-event-v1", plan=[], observation=observed(context, version=1))
    raw = b" \n" + json.dumps(first, indent=2).encode() + b"\n"
    (folder / "00000001.json").write_bytes(raw)
    second = first | {"seq": 2, "previous_sha256": sha256(raw).hexdigest(), "kind": "operation.succeeded"}
    (folder / "00000002.json").write_bytes(json.dumps(second, indent=1).encode() + b"\n")


def test_delay_step_is_fixed_and_frozen(bound):
    step = journal.DelayStep(role="downstream", verb="set_delay", delay_ms=5000, binding_sha256=bound.hash)
    assert step.model_dump() == {"role": "downstream", "verb": "set_delay", "delay_ms": 5000,
                                 "binding_sha256": bound.hash}
    with pytest.raises(ValueError):
        step.delay_ms = 0


@pytest.mark.parametrize("update", [
    {"delay_ms": False}, {"delay_ms": 0.0}, {"delay_ms": 1},
    {"role": "api"}, {"verb": "exec"}, {"binding_sha256": "short"},
])
def test_delay_step_rejects_coercion_or_free_operations(bound, update):
    raw = {"role": "downstream", "verb": "set_delay", "delay_ms": 0, "binding_sha256": bound.hash} | update
    with pytest.raises(ValueError):
        journal.DelayStep.model_validate_json(json.dumps(raw))


def test_bound_plans_add_only_the_fixed_delay_step_and_keep_original_container_ids(bound):
    manifest = bound.manifest
    assert [(step.role, step.verb, step.delay_ms) for step in
            journal.build_bound_plan("setup", "F04", manifest, bound.hash)] == [("downstream", "set_delay", 5000)]
    for scenario in ("F00", "F01", "F02", "F03", "F04"):
        plan = journal.build_bound_plan("reset", scenario, manifest, bound.hash)
        assert plan[0].model_dump() == {"role": "downstream", "verb": "set_delay", "delay_ms": 0,
                                        "binding_sha256": bound.hash}
        old = [] if scenario == "F04" else journal.build_plan("reset", scenario, manifest)
        assert [step.model_dump() for step in plan[1:]] == [step.model_dump() for step in old]
    assert len(journal.build_bound_plan("reset", "F02", manifest, bound.hash)) == 5


def test_bound_predicates_require_configuration_and_actual_container_facts(bound):
    assert journal.bound_target_state_met("F00", observed(bound)) is True
    assert journal.bound_target_state_met("F00", observed(bound, milliseconds=5000)) is False
    assert journal.bound_target_state_met("F04", observed(bound, milliseconds=5000)) is True
    assert journal.bound_target_state_met("F04", observed(bound, milliseconds=5000, stopped=("worker",))) is False
    for scenario, stopped in (("F01", ("worker",)), ("F02", ("redis", "worker")), ("F03", ("postgres",))):
        assert journal.bound_target_state_met(scenario, observed(bound, stopped=stopped)) is True
        assert journal.bound_target_state_met(scenario, observed(bound, stopped=stopped, milliseconds=5000)) is False
    base = journal.base_observation(observed(bound, milliseconds=5000))
    assert base["schema_version"] == "supportlab-control-inspection-v1" and "delay" not in base
    assert base["resources"] == observed(bound)["resources"]


@pytest.mark.parametrize("change", ["bool_delay", "numeric_verified", "foreign_downstream", "hash_mismatch"])
def test_v2_event_requires_strict_supported_observation_without_private_fields(bound, change):
    raw = payload(bound)
    if change == "bool_delay":
        raw["observation"]["delay"]["delay_ms"] = False
    elif change == "numeric_verified":
        raw["observation"]["delay"]["mount_verified"] = 1
    elif change == "foreign_downstream":
        raw["observation"]["delay"]["downstream_id"] = bound.manifest.resources["api"].container_id
    else:
        raw["observation"]["delay"]["binding_sha256"] = "b" * 64
    with pytest.raises(ValueError):
        journal.FaultEventV2.model_validate_json(json.dumps(raw))


@pytest.mark.parametrize("change", ["missing_hash", "unknown_error", "extra_private"])
def test_v2_event_rejects_unbound_or_untrusted_top_level_fields(bound, change):
    raw = payload(bound)
    if change == "missing_hash":
        raw.pop("binding_sha256")
    elif change == "unknown_error":
        raw.update(kind="operation.unknown", error_code=PRIVATE)
    else:
        raw["private_path"] = PRIVATE
    with pytest.raises(ValueError) as caught:
        journal.FaultEventV2.model_validate_json(json.dumps(raw))
    assert PRIVATE not in str(caught.value)


def test_v2_schema_accepts_fifth_step_without_widening_v1_schema(bound):
    raw = payload(bound, action="reset", scenario="F02", kind="step.intent")
    raw["step_index"] = 4
    parsed = journal.FaultEventV2.model_validate_json(json.dumps(raw))
    assert len(parsed.plan) == 5 and parsed.step_index == 4
    legacy = raw | {"schema_version": "supportlab-fault-event-v1"}
    legacy.pop("binding_sha256")
    with pytest.raises(ValueError):
        journal.FaultEvent.model_validate_json(json.dumps(legacy))


def test_mixed_chain_preserves_legacy_bytes_mtime_and_hashes_original_raw(bound):
    seed_legacy_zero(bound)
    before = files(bound)
    with journal.FaultJournal(bound.root).locked(bound.manifest) as session:
        complete(session, bound)
        snapshot = session.read()
    assert all(files(bound)[name] == value for name, value in before.items())
    assert [event.schema_version for event in snapshot.events[:2]] == ["supportlab-fault-event-v1"] * 2
    assert all(event.schema_version == "supportlab-fault-event-v2" for event in snapshot.events[2:])
    values = list(files(bound).values())
    for index, event in enumerate(snapshot.events[1:], 1):
        assert event.previous_sha256 == sha256(values[index - 1][0]).hexdigest()
    assert snapshot.tail_sha256 == sha256(values[-1][0]).hexdigest()


def test_unknown_v2_intent_stays_unknown_and_new_reset_preserves_old_bytes(bound):
    with journal.FaultJournal(bound.root).locked(bound.manifest) as session:
        original = info(bound)
        session.append(**original, kind="operation.intent", observation=observed(bound))
        session.append(**original, kind="step.intent", step_index=0, observation=observed(bound))
    before = files(bound)
    with journal.FaultJournal(bound.root).locked(bound.manifest) as session:
        assert journal.control_state(session.read()).phase == "unknown"
        session.append(**original, kind="operation.unknown", error_code="delay_configuration_unavailable")
        complete(session, bound, action="reset", scenario="F04", milliseconds=5000)
        assert journal.control_state(session.read()).phase == "idle"
    assert all(files(bound)[name] == value for name, value in before.items())


def test_reader_does_not_fall_back_from_unknown_event_version(bound):
    with journal.FaultJournal(bound.root).locked(bound.manifest) as session:
        values = info(bound)
        session.append(**values, kind="operation.intent", observation=observed(bound))
    target = bound.root / bound.manifest.instance_id / "journal/00000001.json"
    raw = json.loads(target.read_bytes()) | {"schema_version": "supportlab-fault-event-v3"}
    target.write_bytes(json.dumps(raw).encode())
    before = files(bound)
    with journal.FaultJournal(bound.root).locked(bound.manifest) as session:
        error(session.read)
    assert files(bound) == before


def test_v2_history_cannot_be_followed_by_v1_even_for_an_empty_plan(bound):
    with journal.FaultJournal(bound.root).locked(bound.manifest) as session:
        complete(session, bound)
        complete(session, bound, action="reset", scenario="F04", milliseconds=5000)
        before = files(bound)
        error(lambda: session.append(request_id=str(uuid4()), action="setup", scenario="F00",
                                     kind="operation.intent", plan=[], observation=observed(bound, version=1)))
    assert files(bound) == before


@pytest.mark.parametrize("change", ["version", "binding_hash"])
def test_active_request_cannot_change_version_or_binding_hash(bound, change):
    with journal.FaultJournal(bound.root).locked(bound.manifest) as session:
        values = info(bound, scenario="F01")
        session.append(**values, kind="operation.intent", observation=observed(bound))
        before = files(bound)
        changed = dict(values)
        if change == "version":
            changed.pop("binding_sha256")
            value = observed(bound, version=1)
        else:
            changed["binding_sha256"] = "b" * 64
            value = observed(bound)
        error(lambda: session.append(**changed, kind="step.intent", step_index=0, observation=value),
              codes=("journal_invalid", "delay_binding_mismatch"))
    assert files(bound) == before


@pytest.mark.parametrize("change", ["missing", "date", "manifest", "downstream"])
def test_v2_reader_requires_the_original_current_binding_and_never_rewrites_events(bound, change):
    with journal.FaultJournal(bound.root).locked(bound.manifest) as session:
        complete(session, bound)
    before = files(bound)
    if change == "missing":
        bound.binding_path.unlink()
    else:
        update = {"created_at": bound.binding.created_at + timedelta(seconds=1)}
        if change == "manifest":
            update = {"manifest_sha256": "b" * 64}
        elif change == "downstream":
            update = {"downstream_id": bound.manifest.resources["api"].container_id}
        replacement = bound.binding.model_copy(update=update)
        bound.binding_path.write_bytes(binding_bytes(replacement))
    with journal.FaultJournal(bound.root).locked(bound.manifest) as session:
        error(session.read, codes=("delay_binding_missing",) if change == "missing" else ("delay_binding_mismatch",))
    assert files(bound) == before


@pytest.mark.parametrize("scenario", ["F00", "F04"])
def test_success_must_match_the_full_bound_target_not_only_container_state(bound, scenario):
    with journal.FaultJournal(bound.root).locked(bound.manifest) as session:
        values = info(bound, scenario=scenario)
        session.append(**values, kind="operation.intent", observation=observed(bound))
        if scenario == "F04":
            session.append(**values, kind="step.intent", step_index=0, observation=observed(bound))
            session.append(**values, kind="step.observed", step_index=0,
                           observation=observed(bound, milliseconds=5000), sent=True)
        before = files(bound)
        wrong = 5000 if scenario == "F00" else 0
        error(lambda: session.append(**values, kind="operation.succeeded",
                                     observation=observed(bound, milliseconds=wrong)))
    assert files(bound) == before


def test_five_step_reset_records_each_effect_and_ends_at_zero(bound):
    with journal.FaultJournal(bound.root).locked(bound.manifest) as session:
        complete(session, bound, scenario="F02")
        values = complete(session, bound, action="reset", scenario="F02", stopped=("redis",))
        snapshot = session.read()
    reset = [event for event in snapshot.events if event.request_id == values["request_id"]]
    assert [event.step_index for event in reset if event.kind == "step.observed"] == [0, 1, 2, 3, 4]
    assert reset[-1].observation["delay"]["delay_ms"] == 0
    assert journal.control_state(snapshot).phase == "idle"


def test_active_lock_capability_matches_manifest_and_root_without_reentry(bound):
    with journal.FaultJournal(bound.root).locked(bound.manifest) as session:
        assert session.require_manifest(bound.manifest, root=bound.root) is None
        assert session.read().events == ()


@pytest.mark.parametrize("change", ["root", "manifest"])
def test_lock_capability_cannot_authorize_another_root_or_manifest(bound, change):
    with journal.FaultJournal(bound.root).locked(bound.manifest) as session:
        root = bound.root.with_name("different-control") if change == "root" else bound.root
        manifest = bound.manifest.model_copy(update={"daemon_id": "different-manifest"}) if change == "manifest" else bound.manifest
        error(lambda: session.require_manifest(manifest, root=root), codes=("control_lock_required",))


def test_released_lock_capability_cannot_be_reused(bound):
    with journal.FaultJournal(bound.root).locked(bound.manifest) as session:
        pass
    error(lambda: session.require_manifest(bound.manifest, root=bound.root), codes=("control_lock_required",))


def test_binding_changed_during_event_fsync_is_rejected_before_publication(bound, monkeypatch):
    real_sync = os.fsync
    changed = []

    def sync(descriptor):
        if stat.S_ISREG(os.fstat(descriptor).st_mode) and not changed:
            changed.append(True)
            replacement = bound.binding.model_copy(update={"created_at": bound.binding.created_at + timedelta(seconds=1)})
            bound.binding_path.write_bytes(binding_bytes(replacement))
        return real_sync(descriptor)

    with journal.FaultJournal(bound.root).locked(bound.manifest) as session:
        values = info(bound)
        with monkeypatch.context() as patch:
            patch.setattr(os, "fsync", sync)
            error(lambda: session.append(**values, kind="operation.intent", observation=observed(bound)),
                  codes=("delay_binding_mismatch",))
    assert changed == [True] and files(bound) == {}
    folder = bound.root / bound.manifest.instance_id / "journal"
    assert not folder.exists() or not list(folder.iterdir())
