"""L3b host journal contracts with synthetic facts and actual local file locks.

No Docker, model, network or database operation supplies the observations here.
The child-process tests prove only local OS locking and release on process exit.
"""

import copy
import json
import os
import queue
import subprocess
import sys
import threading
from datetime import UTC, datetime
from hashlib import sha256
from uuid import UUID, uuid4

import pytest

from techresearch import supportlab_fault_journal as journal_module
from techresearch.supportlab_manifest import LabControlError, LabManifest, ManifestStore

ROLES = ("api", "mcp", "worker", "redis", "postgres", "downstream")
PRIVATE = "synthetic-private-connection-password-must-not-escape"


@pytest.fixture
def lab(tmp_path):
    manifest = LabManifest.model_validate_json(json.dumps({
        "schema_version": "supportlab-control-manifest-v1", "instance_id": uuid4().hex,
        "project": "supportlab-journal-test", "environment_id": "supportlab-journal",
        "owner_id": str(uuid4()), "queue": "supportlab.journal", "worker_name": "supportlab@journal",
        "daemon_id": "synthetic-journal-daemon", "network_id": "f" * 64,
        "created_at": datetime.now(UTC).isoformat(),
        "resources": {role: {"container_id": format(index, "064x"), "image_id": "sha256:" + format(index + 20, "064x")}
                      for index, role in enumerate(ROLES, 1)},
    }))
    root = tmp_path / "control"
    ManifestStore(root).save(manifest)
    return manifest, root


def observation(manifest, *, stopped=()):
    return {
        "schema_version": "supportlab-control-inspection-v1", "observed_at": datetime.now(UTC).isoformat(),
        "instance_id": manifest.instance_id, "daemon_id": manifest.daemon_id,
        "network": {"network_id": manifest.network_id, "name": "supportlab-journal-network",
                    "member_ids": sorted(item.container_id for role, item in manifest.resources.items() if role not in stopped)},
        "resources": {role: {"container_id": item.container_id, "image_id": item.image_id,
                              "running": role not in stopped, "status": "exited" if role in stopped else "running"}
                      for role, item in manifest.resources.items()},
    }


def journal_files(root, manifest):
    return sorted((root / manifest.instance_id / "journal").glob("*.json"))


def saved_bytes(root, manifest):
    return {path.name: path.read_bytes() for path in journal_files(root, manifest)}


def begin(session, manifest, *, action="setup", scenario="F01", request_id=None, observed=None):
    request_id = request_id or str(uuid4())
    plan = journal_module.build_plan(action, scenario, manifest)
    values = {"request_id": request_id, "action": action, "scenario": scenario, "plan": plan}
    session.append(**values, kind="operation.intent", observation=observed or observation(manifest))
    return values


def complete_setup(session, manifest, *, scenario="F01", request_id=None):
    values = begin(session, manifest, scenario=scenario, request_id=request_id)
    before = observation(manifest)
    role = {"F01": "worker", "F02": "redis", "F03": "postgres"}.get(scenario)
    for index, _step in enumerate(values["plan"]):
        session.append(**values, kind="step.intent", step_index=index, observation=before)
        after = observation(manifest, stopped=(role,))
        session.append(**values, kind="step.observed", step_index=index, observation=after, sent=True)
        before = after
    session.append(**values, kind="operation.succeeded", observation=before)
    return values


def assert_safe_error(call, *, code=None):
    with pytest.raises(LabControlError) as failure:
        call()
    if code is not None:
        assert failure.value.code == code
    assert PRIVATE not in str(failure.value)
    return failure.value


def read_snapshot(root, manifest):
    with journal_module.FaultJournal(root).locked(manifest) as session:
        return session.read()


def test_fixed_plans_only_name_registered_roles_and_original_complete_ids(lab):
    manifest, _root = lab
    expected = {
        ("setup", "F00"): [], ("setup", "F01"): [("worker", "stop")],
        ("setup", "F02"): [("redis", "stop")], ("setup", "F03"): [("postgres", "stop")],
        ("reset", "F00"): [], ("reset", "F01"): [("worker", "stop"), ("worker", "start")],
        ("reset", "F02"): [("redis", "stop"), ("redis", "start"), ("worker", "stop"), ("worker", "start")],
        ("reset", "F03"): [("postgres", "stop"), ("postgres", "start"), ("worker", "stop"), ("worker", "start")],
    }
    for (action, scenario), steps in expected.items():
        plan = journal_module.build_plan(action, scenario, manifest)
        assert [(step.role, step.verb) for step in plan] == steps
        assert [step.container_id for step in plan] == [manifest.resources[role].container_id for role, _verb in steps]
    assert_safe_error(lambda: journal_module.build_plan("exec", "F01", manifest))
    assert_safe_error(lambda: journal_module.build_plan("setup", "F04", manifest))


def test_fault_predicates_use_actual_states_and_allow_dependency_worker_exit(lab):
    manifest, _root = lab
    normal = observation(manifest)
    assert journal_module.target_state_met("F00", normal) is True
    assert journal_module.target_state_met("F01", normal) is False
    assert journal_module.target_state_met("F01", observation(manifest, stopped=("worker",))) is True
    assert journal_module.target_state_met("F02", observation(manifest, stopped=("redis",))) is True
    assert journal_module.target_state_met("F02", observation(manifest, stopped=("redis", "worker"))) is True
    assert journal_module.target_state_met("F03", observation(manifest, stopped=("postgres", "worker"))) is True
    assert journal_module.target_state_met("F02", observation(manifest, stopped=("redis", "api"))) is False


@pytest.mark.parametrize("updates", [
    {"role": "api"}, {"verb": "rm"}, {"container_id": "a" * 12},
    {"container_id": True}, {"command": PRIVATE},
])
def test_step_model_rejects_arbitrary_commands_and_implicit_types(lab, updates):
    manifest, _root = lab
    value = {"role": "worker", "verb": "stop", "container_id": manifest.resources["worker"].container_id} | updates
    with pytest.raises(ValueError) as failure:
        journal_module.FaultStep.model_validate_json(json.dumps(value))
    assert PRIVATE not in str(failure.value)


@pytest.mark.parametrize("updates", [
    {"seq": True}, {"seq": 0}, {"previous_sha256": "short"},
    {"created_at": "2026-11-24T06:00:00"}, {"created_at": "2026-11-24T14:00:00+08:00"},
    {"request_id": "user-chosen-name"}, {"action": "exec"}, {"scenario": "F04"},
    {"kind": "operation.fake"}, {"sent": 1}, {"error_code": PRIVATE}, {"password": PRIVATE},
])
def test_event_schema_rejects_untyped_or_untrusted_fields_before_filesystem_work(lab, updates):
    manifest, _root = lab
    value = {
        "schema_version": "supportlab-fault-event-v1", "seq": 1, "previous_sha256": None,
        "instance_id": manifest.instance_id, "manifest_sha256": "a" * 64,
        "created_at": datetime.now(UTC).isoformat(), "request_id": str(uuid4()),
        "action": "setup", "scenario": "F00", "kind": "operation.intent", "plan": [],
        "step_index": None, "observation": observation(manifest), "sent": None, "error_code": None,
    }
    with pytest.raises(ValueError) as failure:
        journal_module.FaultEvent.model_validate_json(json.dumps(value | updates))
    assert PRIVATE not in str(failure.value)


def test_empty_journal_is_idle_without_claiming_a_fault_or_creating_events(lab):
    manifest, root = lab
    with journal_module.FaultJournal(root).locked(manifest) as session:
        snapshot = session.read()
        assert snapshot.events == () and snapshot.tail_sha256 is None
        state = journal_module.control_state(snapshot)
        assert (state.phase, state.scenario, state.request_id) == ("idle", "F00", None)
    assert not journal_files(root, manifest)


def test_intent_and_observation_are_immutable_hash_chained_facts(lab):
    manifest, root = lab
    with journal_module.FaultJournal(root).locked(manifest) as session:
        values = complete_setup(session, manifest)
        snapshot = session.read()
    files = journal_files(root, manifest)
    assert [path.name for path in files] == [f"{index:08d}.json" for index in range(1, 5)]
    assert [event.seq for event in snapshot.events] == [1, 2, 3, 4]
    assert [event.kind for event in snapshot.events] == ["operation.intent", "step.intent", "step.observed", "operation.succeeded"]
    assert snapshot.events[0].previous_sha256 is None
    for index in range(1, len(files)):
        assert snapshot.events[index].previous_sha256 == sha256(files[index - 1].read_bytes()).hexdigest()
    assert snapshot.tail_sha256 == sha256(files[-1].read_bytes()).hexdigest()
    expected_manifest = sha256(json.dumps(manifest.model_dump(mode="json"), sort_keys=True,
                                          separators=(",", ":"), ensure_ascii=False).encode("utf-8")).hexdigest()
    assert {event.manifest_sha256 for event in snapshot.events} == {expected_manifest}
    state = journal_module.control_state(snapshot)
    assert (state.phase, state.scenario, state.request_id) == ("faulted", "F01", values["request_id"])
    assert all(event.request_id == values["request_id"] for event in snapshot.events)


def test_unfinished_intent_is_unknown_after_a_new_reader(lab):
    manifest, root = lab
    with journal_module.FaultJournal(root).locked(manifest) as session:
        values = begin(session, manifest)
        session.append(**values, kind="step.intent", step_index=0, observation=observation(manifest))
    before = saved_bytes(root, manifest)
    with journal_module.FaultJournal(root).locked(manifest) as session:
        state = journal_module.control_state(session.read())
    assert (state.phase, state.scenario, state.request_id) == ("unknown", "F01", values["request_id"])
    assert saved_bytes(root, manifest) == before


def test_unknown_operation_remains_recorded_when_a_new_reset_completes(lab):
    manifest, root = lab
    with journal_module.FaultJournal(root).locked(manifest) as session:
        first = begin(session, manifest)
        session.append(**first, kind="step.intent", step_index=0, observation=observation(manifest))
        session.append(**first, kind="operation.unknown", error_code="docker_timeout")
    before = saved_bytes(root, manifest)
    with journal_module.FaultJournal(root).locked(manifest) as session:
        reset = begin(session, manifest, action="reset", scenario="F01")
        current = observation(manifest)
        for index, step in enumerate(reset["plan"]):
            session.append(**reset, kind="step.intent", step_index=index, observation=current)
            current = observation(manifest, stopped=("worker",) if step.verb == "stop" else ())
            session.append(**reset, kind="step.observed", step_index=index, observation=current, sent=True)
        session.append(**reset, kind="operation.succeeded", observation=current)
        snapshot = session.read()
    assert all((root / manifest.instance_id / "journal" / name).read_bytes() == raw for name, raw in before.items())
    old = [event for event in snapshot.events if event.request_id == first["request_id"]]
    assert old[-1].kind == "operation.unknown" and old[-1].error_code == "docker_timeout"
    state = journal_module.control_state(snapshot)
    assert (state.phase, state.scenario, state.request_id) == ("idle", "F00", reset["request_id"])


@pytest.mark.parametrize("change", ["reused_request", "switch_active_fault", "setup_after_unknown"])
def test_request_history_cannot_be_reused_or_switch_faults_without_reset(lab, change):
    manifest, root = lab
    with journal_module.FaultJournal(root).locked(manifest) as session:
        if change == "setup_after_unknown":
            values = begin(session, manifest)
            session.append(**values, kind="operation.unknown", error_code="control_interrupted")
        else:
            values = complete_setup(session, manifest)
        before = saved_bytes(root, manifest)
        if change == "reused_request":
            def call():
                return begin(session, manifest, request_id=values["request_id"],
                             observed=observation(manifest, stopped=("worker",)))
        else:
            def call():
                return begin(session, manifest, scenario="F02",
                             observed=observation(manifest, stopped=("worker",)))
        assert_safe_error(call, code="journal_invalid")
        assert saved_bytes(root, manifest) == before


@pytest.mark.parametrize("change", ["unobserved_step", "early_success", "wrong_index", "other_request", "interleaved_request", "foreign_plan"])
def test_invalid_transition_never_appends_a_published_event(lab, change):
    manifest, root = lab
    with journal_module.FaultJournal(root).locked(manifest) as session:
        values = begin(session, manifest)
        values = dict(values)
        kind, extra = "step.intent", {"step_index": 0, "observation": observation(manifest)}
        if change == "unobserved_step":
            kind, extra = "step.observed", {"step_index": 0, "observation": observation(manifest, stopped=("worker",)), "sent": True}
        elif change == "early_success":
            kind, extra = "operation.succeeded", {"observation": observation(manifest, stopped=("worker",))}
        elif change == "wrong_index":
            extra["step_index"] = 1
        elif change == "other_request":
            values["request_id"] = str(uuid4())
        elif change == "interleaved_request":
            values["request_id"] = str(uuid4())
            kind, extra = "operation.intent", {"observation": observation(manifest)}
        else:
            bad = values["plan"][0].model_dump()
            bad["container_id"] = manifest.resources["api"].container_id
            values["plan"] = [journal_module.FaultStep.model_validate(bad)]
        before = saved_bytes(root, manifest)
        assert_safe_error(lambda: session.append(**values, kind=kind, **extra), code="journal_invalid")
        assert saved_bytes(root, manifest) == before


def test_success_requires_actual_target_and_an_observation_for_each_step(lab):
    manifest, root = lab
    with journal_module.FaultJournal(root).locked(manifest) as session:
        values = begin(session, manifest)
        session.append(**values, kind="step.intent", step_index=0, observation=observation(manifest))
        before = saved_bytes(root, manifest)
        assert_safe_error(lambda: session.append(**values, kind="step.observed", step_index=0,
                                                 observation=observation(manifest), sent=True), code="journal_invalid")
        assert saved_bytes(root, manifest) == before
        session.append(**values, kind="step.observed", step_index=0,
                       observation=observation(manifest, stopped=("worker",)), sent=False)
        assert_safe_error(lambda: session.append(**values, kind="operation.succeeded",
                                                 observation=observation(manifest)), code="journal_invalid")


@pytest.mark.parametrize("change", ["secret_extra", "foreign_container", "foreign_network", "foreign_daemon", "inconsistent_state"])
def test_observation_must_be_white_listed_and_bound_to_the_manifest(lab, change):
    manifest, root = lab
    actual = observation(manifest)
    if change == "secret_extra":
        actual["database_url"] = PRIVATE
    elif change == "foreign_container":
        actual["resources"]["worker"]["container_id"] = "e" * 64
    elif change == "foreign_network":
        actual["network"]["network_id"] = "e" * 64
    elif change == "foreign_daemon":
        actual["daemon_id"] = PRIVATE
    else:
        actual["resources"]["worker"]["running"] = False
    with journal_module.FaultJournal(root).locked(manifest) as session:
        assert_safe_error(lambda: begin(session, manifest, observed=actual), code="journal_invalid")
    assert not journal_files(root, manifest)


def test_expired_lock_session_cannot_read_or_write_after_context_exit(lab):
    manifest, root = lab
    with journal_module.FaultJournal(root).locked(manifest) as session:
        pass
    assert_safe_error(session.read, code="control_lock_required")
    assert_safe_error(lambda: begin(session, manifest), code="control_lock_required")


def test_same_process_competitor_is_busy_and_lock_file_is_never_unlinked(lab):
    manifest, root = lab
    lock = root / manifest.instance_id / "control.lock"
    with journal_module.FaultJournal(root).locked(manifest):
        before = lock.stat().st_dev, lock.stat().st_ino
        with pytest.raises(LabControlError) as failure:
            with journal_module.FaultJournal(root).locked(manifest):
                pytest.fail("a competing session acquired the same instance")
        assert failure.value.code == "control_busy"
    assert lock.is_file() and lock.stat().st_size == 1
    assert (lock.stat().st_dev, lock.stat().st_ino) == before


def test_durable_write_failure_does_not_publish_a_partial_event(lab, monkeypatch):
    manifest, root = lab
    with journal_module.FaultJournal(root).locked(manifest) as session:
        def failed_sync(descriptor):
            raise OSError(PRIVATE)

        with monkeypatch.context() as patch:
            patch.setattr(os, "fsync", failed_sync)
            assert_safe_error(lambda: begin(session, manifest), code="control_storage_error")
        assert session.read().events == ()
    assert not journal_files(root, manifest)


@pytest.mark.parametrize("change", ["broken_tail", "gap", "bad_previous_hash", "wrong_manifest", "duplicate_key", "unknown_filename"])
def test_corrupt_published_history_is_rejected_without_falling_back(lab, change):
    manifest, root = lab
    with journal_module.FaultJournal(root).locked(manifest) as session:
        values = begin(session, manifest)
        session.append(**values, kind="step.intent", step_index=0, observation=observation(manifest))
    files = journal_files(root, manifest)
    if change == "broken_tail":
        files[-1].write_bytes(b"{")
    elif change == "gap":
        files[-1].rename(files[-1].with_name("00000003.json"))
    elif change == "bad_previous_hash":
        value = json.loads(files[-1].read_bytes())
        value["previous_sha256"] = "0" * 64
        files[-1].write_text(json.dumps(value), encoding="utf-8")
    elif change == "wrong_manifest":
        value = json.loads(files[-1].read_bytes())
        value["manifest_sha256"] = "0" * 64
        files[-1].write_text(json.dumps(value), encoding="utf-8")
    elif change == "duplicate_key":
        raw = files[-1].read_bytes().lstrip()
        files[-1].write_bytes(b'{"seq":2,' + raw[1:])
    else:
        (files[0].parent / "not-an-event.json").write_bytes(files[0].read_bytes())
    assert_safe_error(lambda: read_snapshot(root, manifest), code="journal_invalid")


def test_the_same_instance_cannot_load_history_under_a_different_manifest(lab):
    manifest, root = lab
    with journal_module.FaultJournal(root).locked(manifest) as session:
        begin(session, manifest)
    other = manifest.model_copy(update={"project": "supportlab-replaced"})
    with pytest.raises(LabControlError):
        with journal_module.FaultJournal(root).locked(other) as session:
            session.read()


def test_known_unpublished_temporary_file_is_not_interpreted_as_committed_event(lab):
    manifest, root = lab
    with journal_module.FaultJournal(root).locked(manifest) as session:
        begin(session, manifest)
        before = session.read()
        folder = root / manifest.instance_id / "journal"
        orphan = folder / (".event-" + uuid4().hex + ".tmp")
        orphan.write_bytes(b"incomplete-unpublished-data")
        assert session.read() == before and orphan.read_bytes() == b"incomplete-unpublished-data"


def test_exact_file_byte_limit_is_accepted_and_one_more_byte_is_rejected(lab):
    manifest, root = lab
    with journal_module.FaultJournal(root).locked(manifest) as session:
        begin(session, manifest)
    path = journal_files(root, manifest)[0]
    raw = path.read_bytes()
    path.write_bytes(raw + b" " * (65536 - len(raw)))
    with journal_module.FaultJournal(root).locked(manifest) as session:
        assert len(session.read().events) == 1
    with path.open("ab") as file:
        file.write(b" ")
    assert_safe_error(lambda: read_snapshot(root, manifest), code="journal_invalid")


def test_event_count_limit_rejects_a_valid_1001st_event(lab):
    manifest, root = lab
    with journal_module.FaultJournal(root).locked(manifest) as session:
        begin(session, manifest, scenario="F00")
    folder = root / manifest.instance_id / "journal"
    template = json.loads((folder / "00000001.json").read_bytes())
    previous, extra = None, None
    for index in range(1, 1002):
        value = copy.deepcopy(template)
        value.update(seq=index, previous_sha256=previous, request_id=str(UUID(int=(index + 1) // 2)),
                     kind="operation.intent" if index % 2 else "operation.succeeded")
        raw = json.dumps(value, separators=(",", ":"), ensure_ascii=False).encode("utf-8") + b"\n"
        if index <= 1000:
            (folder / f"{index:08d}.json").write_bytes(raw)
        else:
            extra = raw
        previous = sha256(raw).hexdigest()
    with journal_module.FaultJournal(root).locked(manifest) as session:
        assert len(session.read().events) == 1000
    (folder / "00001001.json").write_bytes(extra)
    assert_safe_error(lambda: read_snapshot(root, manifest), code="journal_invalid")


LOCK_CHILD = r'''
import json,os,sys
from pathlib import Path
from techresearch.supportlab_manifest import LabControlError,ManifestStore
from techresearch.supportlab_fault_journal import FaultJournal
root=Path(sys.argv[1]); instance=sys.argv[2]; mode=sys.argv[3]
manifest=ManifestStore(root).load(instance)
try:
    with FaultJournal(root).locked(manifest) as session:
        print(json.dumps({"status":"locked","pid":os.getpid()}),flush=True)
        if mode=="hold": sys.stdin.readline()
except LabControlError as exc:
    print(json.dumps({"status":"error","code":exc.code,"pid":os.getpid()}),flush=True)
'''


def child_arguments(root, manifest, mode):
    environment = dict(os.environ)
    executable = sys.executable
    # The Windows venv launcher has a different PID from its Python child.
    # CPython's venv-launcher variable lets us track the real child directly.
    if sys.platform == "win32":
        executable = sys._base_executable
        environment["__PYVENV_LAUNCHER__"] = sys.executable
    return [executable, "-X", "utf8", "-c", LOCK_CHILD, str(root), manifest.instance_id, mode], environment


def test_actual_second_process_cannot_acquire_parent_held_lock(lab):
    manifest, root = lab
    arguments, environment = child_arguments(root, manifest, "once")
    with journal_module.FaultJournal(root).locked(manifest):
        result = subprocess.run(arguments, capture_output=True, text=True, encoding="utf-8", timeout=10,
                                env=environment, creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0)
    assert result.returncode == 0 and not result.stderr
    value = json.loads(result.stdout)
    assert value["status"] == "error" and value["code"] == "control_busy" and value["pid"] != os.getpid()


def test_actual_process_exit_releases_lock_without_deleting_lock_file(lab):
    manifest, root = lab
    arguments, environment = child_arguments(root, manifest, "hold")
    process = subprocess.Popen(arguments, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               text=True, encoding="utf-8", env=environment,
                               creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0)
    line = queue.Queue(maxsize=1)
    reader = threading.Thread(target=lambda: line.put(process.stdout.readline()), daemon=True)
    reader.start()
    try:
        value = json.loads(line.get(timeout=10))
        assert value == {"status": "locked", "pid": process.pid}
        lock = root / manifest.instance_id / "control.lock"
        before = lock.stat().st_dev, lock.stat().st_ino
        with pytest.raises(LabControlError) as failure:
            with journal_module.FaultJournal(root).locked(manifest):
                pytest.fail("second process did not hold the native OS lock")
        assert failure.value.code == "control_busy"
        process.kill()
        process.communicate(timeout=5)
        assert process.returncode is not None and lock.is_file()
        with journal_module.FaultJournal(root).locked(manifest) as session:
            assert session.read().events == ()
        assert (lock.stat().st_dev, lock.stat().st_ino) == before and lock.stat().st_size == 1
    finally:
        if process.poll() is None:
            # Regularly release even if a launcher/PID assumption was wrong;
            # never leave an untracked Python child holding a local file lock.
            try:
                process.communicate(input="release\n", timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.communicate(timeout=5)
        reader.join(timeout=1)
