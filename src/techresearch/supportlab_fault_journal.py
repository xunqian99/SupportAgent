"""Append-only fault intents and observations under a permanent local OS lock.

The operator directory is not shared with Agent or MCP. Hashes detect damaged
published history, not a same-privilege operator deleting an entire suffix.
"""

from __future__ import annotations

import errno
import json
import os
import re
import stat
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from typing import Annotated, Any, Literal
from uuid import UUID, uuid4

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator, model_validator

from .supportlab_control_files import _links
from .supportlab_delay_binding import DelayBindingStore, binding_fingerprint
from .supportlab_manifest import FullID, ImageID, LabControlError, LabManifest, ManifestStore

ROLES = ("api", "mcp", "worker", "redis", "postgres", "downstream")
MAX_EVENTS = 1000
MAX_EVENT_BYTES = 65536
_EVENT_NAME = re.compile(r"[0-9]{8}\.json")
_TEMP_NAME = re.compile(r"\.event-[0-9a-f]{32}\.tmp")
_SHA = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
_INSTANCE = Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]
_SCENARIO = Literal["F00", "F01", "F02", "F03"]
_ACTION = Literal["setup", "reset"]
_ERROR_CODE = Literal[
    "manifest_invalid", "identity_mismatch", "manifest_exists", "manifest_missing",
    "control_path_invalid", "control_storage_error", "docker_unavailable", "docker_timeout",
    "docker_response_invalid", "control_failed", "journal_invalid", "control_busy",
    "control_lock_required", "control_request_conflict", "control_scenario_conflict",
    "control_unknown", "control_state_drift", "fault_not_observed", "control_cancelled",
    "control_interrupted",
]
_BOUND_ERROR_CODE = _ERROR_CODE | Literal[
    "delay_binding_invalid", "delay_binding_missing", "delay_binding_exists",
    "delay_binding_mismatch", "delay_configuration_unavailable",
]


class _StrictModel(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True,
                              hide_input_in_errors=True, revalidate_instances="always")


def _utc(value):
    if value.utcoffset() != timedelta(0):
        raise ValueError("控制记录时间必须使用UTC")
    return value.astimezone(UTC)


class FaultStep(_StrictModel):
    role: Literal["worker", "redis", "postgres"]
    verb: Literal["start", "stop"]
    container_id: FullID


class DelayStep(_StrictModel):
    role: Literal["downstream"]
    verb: Literal["set_delay"]
    delay_ms: int
    binding_sha256: _SHA

    @field_validator("delay_ms")
    @classmethod
    def fixed_delay(cls, value):
        if value not in {0, 5000}:
            raise ValueError("延迟步骤只允许固定毫秒值")
        return value


class _ObservedResource(_StrictModel):
    container_id: FullID
    image_id: ImageID
    running: bool
    status: Literal["running", "exited"]

    @model_validator(mode="after")
    def consistent_state(self):
        if self.running != (self.status == "running"):
            raise ValueError("容器状态观察不一致")
        return self


class _ObservedNetwork(_StrictModel):
    network_id: FullID
    name: Annotated[str, Field(min_length=1, max_length=255)]
    member_ids: Annotated[list[FullID], Field(max_length=6)]

    @field_validator("name")
    @classmethod
    def visible_name(cls, value):
        if any(ord(char) < 33 for char in value):
            raise ValueError("网络名称观察无效")
        value.encode("utf-8")
        return value

    @field_validator("member_ids")
    @classmethod
    def unique_members(cls, value):
        if len(set(value)) != len(value):
            raise ValueError("网络成员重复")
        return value


class _HostObservation(_StrictModel):
    schema_version: Literal["supportlab-control-inspection-v1"]
    observed_at: AwareDatetime
    instance_id: _INSTANCE
    daemon_id: Annotated[str, Field(min_length=1, max_length=128)]
    network: _ObservedNetwork
    resources: dict[str, _ObservedResource]

    @field_validator("observed_at")
    @classmethod
    def utc_observation(cls, value):
        return _utc(value)

    @field_validator("daemon_id")
    @classmethod
    def opaque_daemon(cls, value):
        if any(not 33 <= ord(char) <= 126 for char in value):
            raise ValueError("Docker标识观察无效")
        return value

    @model_validator(mode="after")
    def complete_resources(self):
        if set(self.resources) != set(ROLES):
            raise ValueError("观察必须包含六个固定角色")
        identities = {item.container_id for item in self.resources.values()}
        if len(identities) != 6 or self.network.network_id in identities:
            raise ValueError("观察资源身份重复")
        members = set(self.network.member_ids)
        running = {item.container_id for item in self.resources.values() if item.running}
        if not running <= members <= identities:
            raise ValueError("观察网络成员不一致")
        return self


def _observation(value):
    if isinstance(value, _HostObservation):
        value = value.model_dump(mode="json")
    raw = json.dumps(value, ensure_ascii=False, allow_nan=False)
    return _HostObservation.model_validate_json(raw).model_dump(mode="json")


class _ObservedDelay(_StrictModel):
    binding_sha256: _SHA
    downstream_id: FullID
    delay_ms: int
    mount_verified: Literal[True]

    @field_validator("delay_ms")
    @classmethod
    def fixed_delay(cls, value):
        if value not in {0, 5000}:
            raise ValueError("延迟观察只允许固定毫秒值")
        return value

    @field_validator("mount_verified", mode="before")
    @classmethod
    def verified_mount(cls, value):
        if type(value) is not bool or value is not True:
            raise ValueError("延迟观察必须已经核对挂载")
        return value


class _HostObservationV2(_HostObservation):
    schema_version: Literal["supportlab-fault-inspection-v2"]
    delay: _ObservedDelay

    @model_validator(mode="after")
    def same_downstream(self):
        if self.delay.downstream_id != self.resources["downstream"].container_id:
            raise ValueError("延迟观察不属于该下游")
        return self


def _observation_v2(value):
    if isinstance(value, _HostObservationV2):
        value = value.model_dump(mode="json")
    raw = json.dumps(value, ensure_ascii=False, allow_nan=False)
    return _HostObservationV2.model_validate_json(raw).model_dump(mode="json")


class FaultEvent(_StrictModel):
    schema_version: Literal["supportlab-fault-event-v1"]
    seq: Annotated[int, Field(ge=1)]
    previous_sha256: _SHA | None
    instance_id: _INSTANCE
    manifest_sha256: _SHA
    created_at: AwareDatetime
    request_id: str
    action: _ACTION
    scenario: _SCENARIO
    kind: Literal["operation.intent", "step.intent", "step.observed", "operation.succeeded", "operation.unknown"]
    plan: Annotated[list[FaultStep], Field(max_length=4)]
    step_index: Annotated[int, Field(ge=0, le=3)] | None = None
    observation: dict[str, Any] | None = None
    sent: bool | None = None
    error_code: _ERROR_CODE | None = None

    @field_validator("created_at")
    @classmethod
    def utc_event(cls, value):
        return _utc(value)

    @field_validator("request_id")
    @classmethod
    def canonical_request(cls, value):
        if str(UUID(value)) != value:
            raise ValueError("控制请求标识必须为规范UUID")
        return value

    @field_validator("observation")
    @classmethod
    def strict_observation(cls, value):
        return None if value is None else _observation(value)

    @model_validator(mode="after")
    def event_shape(self):
        if self.kind in {"step.intent", "step.observed"}:
            if self.step_index is None:
                raise ValueError("步骤事件缺少序号")
        elif self.step_index is not None:
            raise ValueError("操作事件不能包含步骤序号")
        if self.kind == "step.observed":
            if self.sent is None or self.observation is None:
                raise ValueError("步骤结果缺少实际观察")
        elif self.sent is not None:
            raise ValueError("只有步骤观察可以记录发送事实")
        if self.kind == "operation.succeeded" and self.observation is None:
            raise ValueError("成功事件必须包含实际观察")
        if self.kind == "operation.unknown":
            if self.error_code is None:
                raise ValueError("未知结果缺少安全原因码")
        elif self.error_code is not None:
            raise ValueError("非未知事件不能包含错误码")
        return self


class FaultEventV2(FaultEvent):
    schema_version: Literal["supportlab-fault-event-v2"]
    binding_sha256: _SHA
    scenario: Literal["F00", "F01", "F02", "F03", "F04"]
    plan: Annotated[list[FaultStep | DelayStep], Field(max_length=5)]
    step_index: Annotated[int, Field(ge=0, le=4)] | None = None
    error_code: _BOUND_ERROR_CODE | None = None

    @field_validator("observation")
    @classmethod
    def strict_observation(cls, value):
        return None if value is None else _observation_v2(value)

    @model_validator(mode="after")
    def same_binding(self):
        if self.observation is not None and self.observation["delay"]["binding_sha256"] != self.binding_sha256:
            raise ValueError("事件与观察必须绑定同一保存版本")
        if any(isinstance(step, DelayStep) and step.binding_sha256 != self.binding_sha256 for step in self.plan):
            raise ValueError("延迟步骤必须属于事件的绑定版本")
        return self


@dataclass(frozen=True)
class JournalSnapshot:
    events: tuple[FaultEvent | FaultEventV2, ...] = ()
    tail_sha256: str | None = None


@dataclass(frozen=True)
class FaultState:
    phase: str = "idle"
    scenario: str = "F00"
    request_id: str | None = None


def _require(condition):
    if not condition:
        raise LabControlError("journal_invalid")


def _manifest(value):
    try:
        return LabManifest.model_validate(value)
    except (ValueError, TypeError, AttributeError):
        raise LabControlError("manifest_invalid") from None


def manifest_fingerprint(manifest):
    checked = _manifest(manifest)
    raw = json.dumps(checked.model_dump(mode="json"), sort_keys=True,
                     separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return sha256(raw).hexdigest()


def build_plan(action, scenario, manifest):
    manifest = _manifest(manifest)
    _require(type(action) is str and action in {"setup", "reset"})
    _require(type(scenario) is str and scenario in {"F00", "F01", "F02", "F03"})
    if scenario == "F00":
        actions = []
    elif action == "setup":
        actions = [({"F01": "worker", "F02": "redis", "F03": "postgres"}[scenario], "stop")]
    elif scenario == "F01":
        actions = [("worker", "stop"), ("worker", "start")]
    else:
        dependency = "redis" if scenario == "F02" else "postgres"
        actions = [(dependency, "stop"), (dependency, "start"), ("worker", "stop"), ("worker", "start")]
    return [FaultStep(role=role, verb=verb, container_id=manifest.resources[role].container_id)
            for role, verb in actions]


def target_state_met(scenario, observation):
    _require(type(scenario) is str and scenario in {"F00", "F01", "F02", "F03"})
    try:
        facts = _observation(observation)["resources"]
    except (ValueError, TypeError, UnicodeError, RecursionError, OverflowError):
        return False
    stopped = {role for role, value in facts.items() if value["running"] is False}
    if scenario == "F00":
        return not stopped
    if scenario == "F01":
        return stopped == {"worker"}
    dependency = "redis" if scenario == "F02" else "postgres"
    return dependency in stopped and stopped <= {dependency, "worker"}


def build_bound_plan(action, scenario, manifest, binding_sha256):
    manifest = _manifest(manifest)
    _require(type(action) is str and action in {"setup", "reset"})
    _require(type(scenario) is str and scenario in {"F00", "F01", "F02", "F03", "F04"})
    _require(type(binding_sha256) is str and re.fullmatch(r"[0-9a-f]{64}", binding_sha256) is not None)
    if action == "setup" and scenario == "F04":
        return [DelayStep(role="downstream", verb="set_delay", delay_ms=5000, binding_sha256=binding_sha256)]
    old = [] if scenario == "F04" else build_plan(action, scenario, manifest)
    if action == "reset":
        return [DelayStep(role="downstream", verb="set_delay", delay_ms=0, binding_sha256=binding_sha256), *old]
    return old


def base_observation(observation):
    checked = _observation_v2(observation)
    checked.pop("delay")
    checked["schema_version"] = "supportlab-control-inspection-v1"
    return _observation(checked)


def bound_target_state_met(scenario, observation):
    _require(type(scenario) is str and scenario in {"F00", "F01", "F02", "F03", "F04"})
    try:
        checked = _observation_v2(observation)
        expected = 5000 if scenario == "F04" else 0
        if checked["delay"]["delay_ms"] != expected:
            return False
        return target_state_met("F00" if scenario == "F04" else scenario, base_observation(checked))
    except (ValueError, TypeError, UnicodeError, RecursionError, OverflowError):
        return False


def control_state(snapshot):
    try:
        if not snapshot.events:
            return FaultState()
        last = snapshot.events[-1]
        if last.kind == "operation.succeeded":
            if last.action == "reset" or last.scenario == "F00":
                return FaultState("idle", "F00", last.request_id)
            return FaultState("faulted", last.scenario, last.request_id)
        return FaultState("unknown", last.scenario, last.request_id)
    except (AttributeError, TypeError, IndexError):
        raise LabControlError("journal_invalid") from None


def _bound_observation(value, manifest):
    if value is None:
        return
    _require(value["instance_id"] == manifest.instance_id and value["daemon_id"] == manifest.daemon_id)
    _require(value["network"]["network_id"] == manifest.network_id)
    for role, expected in manifest.resources.items():
        actual = value["resources"][role]
        _require(actual["container_id"] == expected.container_id and actual["image_id"] == expected.image_id)


def _validate_next(events, event, manifest):
    _require(event.instance_id == manifest.instance_id and event.manifest_sha256 == manifest_fingerprint(manifest))
    _require(event.seq == len(events) + 1)
    bound = isinstance(event, FaultEventV2)
    if not bound:
        _require(not any(isinstance(old, FaultEventV2) for old in events))
    expected_plan = build_bound_plan(event.action, event.scenario, manifest, event.binding_sha256) if bound else build_plan(event.action, event.scenario, manifest)
    _require(event.plan == expected_plan)
    _bound_observation(event.observation, manifest)
    previous = events[-1] if events else None
    if event.kind == "operation.intent":
        _require(all(old.request_id != event.request_id for old in events))
        _require(previous is None or previous.kind in {"operation.succeeded", "operation.unknown"})
        state = control_state(JournalSnapshot(events=tuple(events)))
        if state.phase == "unknown":
            _require(event.action == "reset" and event.scenario == state.scenario)
        elif state.phase == "faulted":
            _require(event.scenario == state.scenario)
        elif event.action == "reset":
            _require(event.scenario == "F00")
        if event.observation is not None:
            if state.phase == "idle":
                if bound:
                    # Only a known bound reset may reconcile configuration
                    # drift while all six original containers remain normal.
                    _require(target_state_met("F00", base_observation(event.observation)) if event.action == "reset"
                             else bound_target_state_met("F00", event.observation))
                else:
                    _require(target_state_met("F00", event.observation))
            elif state.phase == "faulted" and event.action == "setup":
                _require(bound_target_state_met(event.scenario, event.observation) if bound
                         else target_state_met(event.scenario, event.observation))
        return
    _require(previous is not None and previous.kind not in {"operation.succeeded", "operation.unknown"})
    _require(event.schema_version == previous.schema_version)
    if bound:
        _require(event.binding_sha256 == previous.binding_sha256)
    _require((event.request_id, event.action, event.scenario, event.plan) ==
             (previous.request_id, previous.action, previous.scenario, previous.plan))
    if event.kind == "step.intent":
        expected = 0 if previous.kind == "operation.intent" else (
            previous.step_index + 1 if previous.kind == "step.observed" else None
        )
        _require(event.step_index == expected and event.step_index is not None and event.step_index < len(event.plan))
    elif event.kind == "step.observed":
        _require(previous.kind == "step.intent" and event.step_index == previous.step_index)
        _require(event.step_index is not None and event.step_index < len(event.plan))
        step = event.plan[event.step_index]
        if isinstance(step, DelayStep):
            _require(event.observation["delay"]["delay_ms"] == step.delay_ms)
        else:
            _require(event.observation["resources"][step.role]["running"] is (step.verb == "start"))
    elif event.kind == "operation.succeeded":
        _require((not event.plan and previous.kind == "operation.intent") or
                 (previous.kind == "step.observed" and previous.step_index == len(event.plan) - 1))
        target = "F00" if event.action == "reset" else event.scenario
        _require(bound_target_state_met(target, event.observation) if bound else target_state_met(target, event.observation))
    else:
        _require(event.kind == "operation.unknown")


def _pairs(items):
    result = {}
    for key, value in items:
        if key in result:
            raise ValueError("重复事件JSON键")
        result[key] = value
    return result


def _constant(_value):
    raise ValueError("事件JSON包含非有限数")


def _decode_event(raw):
    try:
        _require(type(raw) is bytes and 0 < len(raw) <= MAX_EVENT_BYTES)
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=_pairs, parse_constant=_constant)
        _require(type(value) is dict)
        version = value.get("schema_version")
        if version == "supportlab-fault-event-v1":
            return FaultEvent.model_validate_json(raw)
        if version == "supportlab-fault-event-v2":
            return FaultEventV2.model_validate_json(raw)
        raise LabControlError("journal_invalid")
    except LabControlError:
        raise
    except (ValueError, TypeError, UnicodeError, RecursionError, OverflowError):
        raise LabControlError("journal_invalid") from None


def _read_regular(path):
    descriptor, failure = None, None
    try:
        _links(path)
        before = path.lstat()
        _require(stat.S_ISREG(before.st_mode) and 0 < before.st_size <= MAX_EVENT_BYTES)
        descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0))
        opened = os.fstat(descriptor)
        _require(stat.S_ISREG(opened.st_mode) and (before.st_dev, before.st_ino) == (opened.st_dev, opened.st_ino))
        parts, remaining = [], MAX_EVENT_BYTES + 1
        while remaining:
            part = os.read(descriptor, min(8192, remaining))
            if not part:
                break
            parts.append(part)
            remaining -= len(part)
        _links(path)
        after = path.lstat()
        _require((opened.st_dev, opened.st_ino) == (after.st_dev, after.st_ino))
        return b"".join(parts)
    except BaseException as exc:
        failure = exc
        raise
    finally:
        if descriptor is not None:
            try:
                os.close(descriptor)
            except OSError:
                if failure is None:
                    raise LabControlError("control_storage_error") from None


class FaultJournal:
    def __init__(self, root):
        self.root = Path(root).absolute()

    @contextmanager
    def locked(self, manifest):
        manifest = _manifest(manifest)
        directory = self.root / manifest.instance_id
        lock_path = directory / "control.lock"
        descriptor, session, acquired = None, None, False
        owner_pid, failure = os.getpid(), None
        try:
            stored = ManifestStore(self.root).load(manifest.instance_id)
            _require(manifest_fingerprint(stored) == manifest_fingerprint(manifest))
            _links(lock_path)
            try:
                before = lock_path.lstat()
                _require(stat.S_ISREG(before.st_mode) and before.st_size in {0, 1})
            except FileNotFoundError:
                before = None
            descriptor = os.open(lock_path, os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
                                 | getattr(os, "O_BINARY", 0), 0o600)
            opened = os.fstat(descriptor)
            _require(stat.S_ISREG(opened.st_mode) and opened.st_size in {0, 1})
            if before is not None:
                _require((before.st_dev, before.st_ino) == (opened.st_dev, opened.st_ino))
            if opened.st_size == 0:
                os.write(descriptor, b"\0")
                os.fsync(descriptor)
            os.lseek(descriptor, 0, os.SEEK_SET)
            try:
                if os.name == "nt":
                    import msvcrt

                    msvcrt.locking(descriptor, msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as exc:
                if exc.errno in {errno.EACCES, errno.EAGAIN, errno.EDEADLK}:
                    raise LabControlError("control_busy") from None
                raise
            acquired = True
            _links(lock_path)
            after = lock_path.lstat()
            _require((opened.st_dev, opened.st_ino) == (after.st_dev, after.st_ino) and after.st_size == 1)
            stored = ManifestStore(self.root).load(manifest.instance_id)
            _require(manifest_fingerprint(stored) == manifest_fingerprint(manifest))
            session = LockedFaultJournal(self, manifest, descriptor, (opened.st_dev, opened.st_ino), owner_pid)
            yield session
        except LabControlError as exc:
            failure = exc
            raise
        except OSError:
            failure = LabControlError("control_storage_error")
            raise failure from None
        except BaseException as exc:
            failure = exc
            raise
        finally:
            if session is not None:
                session._active = False
            cleanup_error = None
            if descriptor is not None:
                try:
                    if acquired and os.getpid() == owner_pid:
                        os.lseek(descriptor, 0, os.SEEK_SET)
                        if os.name == "nt":
                            import msvcrt

                            msvcrt.locking(descriptor, msvcrt.LK_UNLCK, 1)
                        else:
                            import fcntl

                            fcntl.flock(descriptor, fcntl.LOCK_UN)
                except OSError as exc:
                    cleanup_error = exc
                finally:
                    try:
                        os.close(descriptor)
                    except OSError as exc:
                        cleanup_error = exc
            if cleanup_error is not None and failure is None:
                raise LabControlError("control_storage_error") from None


class LockedFaultJournal:
    def __init__(self, journal, manifest, descriptor, identity, owner_pid):
        self._journal, self._manifest = journal, manifest
        self._descriptor, self._identity, self._owner_pid = descriptor, identity, owner_pid
        self._active = True

    @property
    def _folder(self):
        return self._journal.root / self._manifest.instance_id / "journal"

    def _check(self):
        if not self._active or os.getpid() != self._owner_pid:
            raise LabControlError("control_lock_required")
        lock_path = self._folder.parent / "control.lock"
        _links(lock_path)
        actual = os.fstat(self._descriptor)
        current = lock_path.lstat()
        _require((actual.st_dev, actual.st_ino) == self._identity == (current.st_dev, current.st_ino))
        _require(stat.S_ISREG(current.st_mode) and current.st_size == 1)
        stored = ManifestStore(self._journal.root).load(self._manifest.instance_id)
        _require(manifest_fingerprint(stored) == manifest_fingerprint(self._manifest))

    def require_manifest(self, manifest, *, root):
        try:
            checked = _manifest(manifest)
            same = (Path(root).absolute() == self._journal.root
                    and manifest_fingerprint(checked) == manifest_fingerprint(self._manifest))
        except (ValueError, TypeError, AttributeError, OSError):
            raise LabControlError("control_lock_required") from None
        if not same:
            raise LabControlError("control_lock_required")
        try:
            self._check()
        except OSError:
            raise LabControlError("control_lock_required") from None

    def _current_binding_hash(self):
        binding = DelayBindingStore(self._journal.root).load(self._manifest.instance_id)
        if (binding.manifest_sha256 != manifest_fingerprint(self._manifest)
                or binding.daemon_id != self._manifest.daemon_id
                or binding.downstream_id != self._manifest.resources["downstream"].container_id):
            raise LabControlError("delay_binding_mismatch")
        return binding_fingerprint(binding)

    def _require_binding(self, expected):
        if self._current_binding_hash() != expected:
            raise LabControlError("delay_binding_mismatch")

    def read(self):
        try:
            self._check()
            folder = self._folder
            _links(folder)
            try:
                _require(stat.S_ISDIR(folder.lstat().st_mode))
            except FileNotFoundError:
                return JournalSnapshot()
            files = []
            with os.scandir(folder) as entries:
                for index, entry in enumerate(entries):
                    _require(index < MAX_EVENTS * 2)
                    metadata = entry.stat(follow_symlinks=False)
                    _require(stat.S_ISREG(metadata.st_mode) and not getattr(metadata, "st_file_attributes", 0) & 0x400)
                    if _TEMP_NAME.fullmatch(entry.name):
                        continue
                    _require(_EVENT_NAME.fullmatch(entry.name) is not None)
                    files.append(Path(entry.path))
                    _require(len(files) <= MAX_EVENTS)
            events, previous, bound_hash = [], None, None
            for seq, path in enumerate(sorted(files), 1):
                _require(path.name == f"{seq:08d}.json")
                raw = _read_regular(path)
                event = _decode_event(raw)
                _require(event.previous_sha256 == previous)
                if isinstance(event, FaultEventV2):
                    if bound_hash is None:
                        bound_hash = self._current_binding_hash()
                    if event.binding_sha256 != bound_hash:
                        raise LabControlError("delay_binding_mismatch")
                _validate_next(events, event, self._manifest)
                events.append(event)
                previous = sha256(raw).hexdigest()
            if bound_hash is not None:
                self._require_binding(bound_hash)
            return JournalSnapshot(tuple(events), previous)
        except LabControlError:
            raise
        except OSError:
            raise LabControlError("control_storage_error") from None
        except (ValueError, TypeError, AttributeError, RecursionError, OverflowError):
            raise LabControlError("journal_invalid") from None

    def append(self, *, request_id, action, scenario, kind, plan, step_index=None,
               observation=None, sent=None, error_code=None, binding_sha256=None):
        temporary, descriptor, failure = None, None, None
        try:
            self._check()
            snapshot = self.read()
            _require(len(snapshot.events) < MAX_EVENTS)
            payload = {
                "schema_version": "supportlab-fault-event-v1" if binding_sha256 is None else "supportlab-fault-event-v2",
                "seq": len(snapshot.events) + 1,
                "previous_sha256": snapshot.tail_sha256, "instance_id": self._manifest.instance_id,
                "manifest_sha256": manifest_fingerprint(self._manifest), "created_at": datetime.now(UTC).isoformat(),
                "request_id": request_id, "action": action, "scenario": scenario, "kind": kind,
                "plan": [step.model_dump(mode="json") if isinstance(step, (FaultStep, DelayStep)) else step for step in plan],
                "step_index": step_index, "observation": observation, "sent": sent, "error_code": error_code,
            }
            if binding_sha256 is not None:
                payload["binding_sha256"] = binding_sha256
            event = _decode_event(json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8"))
            if isinstance(event, FaultEventV2):
                self._require_binding(event.binding_sha256)
            _validate_next(list(snapshot.events), event, self._manifest)
            raw = event.model_dump_json().encode("utf-8") + b"\n"
            _require(len(raw) <= MAX_EVENT_BYTES)
            folder = self._folder
            _links(folder)
            folder.mkdir(exist_ok=True)
            _links(folder)
            _require(stat.S_ISDIR(folder.lstat().st_mode))
            target = folder / f"{event.seq:08d}.json"
            temporary = folder / (".event-" + uuid4().hex + ".tmp")
            descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL
                                 | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0), 0o600)
            with os.fdopen(descriptor, "wb") as stream:
                descriptor = None
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
                written = os.fstat(stream.fileno())
            self._check()
            if isinstance(event, FaultEventV2):
                self._require_binding(event.binding_sha256)
            _links(target)
            os.link(temporary, target, follow_symlinks=False)
            _links(target)
            actual = target.lstat()
            _require((actual.st_dev, actual.st_ino) == (written.st_dev, written.st_ino))
            if os.name == "posix":
                directory = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
                try:
                    os.fsync(directory)
                finally:
                    os.close(directory)
            return event
        except LabControlError as exc:
            failure = exc
            raise
        except FileExistsError:
            failure = LabControlError("journal_invalid")
            raise failure from None
        except OSError:
            failure = LabControlError("control_storage_error")
            raise failure from None
        except (ValueError, TypeError, AttributeError, RecursionError, OverflowError):
            failure = LabControlError("journal_invalid")
            raise failure from None
        except BaseException as exc:
            failure = exc
            raise
        finally:
            cleanup_error = None
            if descriptor is not None:
                try:
                    os.close(descriptor)
                except OSError as exc:
                    cleanup_error = exc
            if temporary is not None:
                try:
                    temporary.unlink(missing_ok=True)
                except OSError as exc:
                    cleanup_error = exc
            if cleanup_error is not None and failure is None:
                raise LabControlError("control_storage_error") from None
