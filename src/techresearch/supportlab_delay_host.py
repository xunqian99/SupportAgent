"""Fixed private mount reads and locked immutable delay registrations.

Only native operator-local paths are supported. Matching a daemon path does
not prove that a remote daemon shares the operator's filesystem.
"""

import asyncio
import math
import os
import stat
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

from .supportlab_control_files import _instance, _links
from .supportlab_delay import DelayConfigError, DelayFile
from .supportlab_delay_binding import (
    DelayBinding,
    DelayBindingStore,
    binding_fingerprint,
    directory_identity,
    native_directory,
)
from .supportlab_docker_process import run_docker
from .supportlab_fault_docker import observe_fault_state
from .supportlab_fault_journal import (
    LockedFaultJournal,
    control_state,
    manifest_fingerprint,
    target_state_met,
)
from .supportlab_host import DockerInspector, _decode, _full_id
from .supportlab_manifest import ROLES, LabControlError, LabManifest

DELAY_DESTINATION = "/app/supportlab-delay"
_MOUNTS_TEMPLATE = (
    '{"Id":{{json .Id}},"Mounts":[{{range $i, $m := .Mounts}}{{if $i}},{{end}}'
    '{"Type":{{json $m.Type}},"Source":{{json $m.Source}},'
    '"Destination":{{json $m.Destination}},"RW":{{json $m.RW}}}{{end}}]}'
)


def _mount_facts(identity, value):
    if (type(value) is not dict or set(value) != {"Id", "Mounts"}
            or type(value["Mounts"]) is not list or len(value["Mounts"]) > 32):
        raise LabControlError("docker_response_invalid")
    if value["Id"] != identity:
        raise LabControlError("identity_mismatch")
    destinations = set()
    for mount in value["Mounts"]:
        if (type(mount) is not dict or set(mount) != {"Type", "Source", "Destination", "RW"}
                or type(mount["RW"]) is not bool):
            raise LabControlError("docker_response_invalid")
        try:
            for key in ("Type", "Source", "Destination"):
                text = mount[key]
                if type(text) is not str or len(text) > 4096 or any(ord(char) < 32 for char in text):
                    raise ValueError
                text.encode("utf-8")
            target = PurePosixPath(mount["Destination"])
            if (mount["Type"] not in {"bind", "volume", "tmpfs"} or not target.is_absolute()
                    or ".." in target.parts or "\\" in mount["Destination"]
                    or str(target) != mount["Destination"] or str(target) in destinations):
                raise ValueError
        except (ValueError, TypeError, UnicodeError):
            raise LabControlError("docker_response_invalid") from None
        destinations.add(str(target))
    return value


def _overlap(left, right):
    return left.is_relative_to(right) or right.is_relative_to(left)


def _separate(runtime, control_root):
    control = native_directory(Path(control_root).absolute())
    _links(control)
    if _overlap(runtime, control):
        raise LabControlError("delay_binding_mismatch")
    return control


def prepare_delay_directory(instance_id, runtime_directory, *, control_root):
    _instance(instance_id)
    runtime = native_directory(runtime_directory)
    _separate(runtime, control_root)
    DelayFile(runtime, instance_id).create()
    return {"schema_version": "supportlab-delay-preparation-v1", "instance_id": instance_id,
            "delay_ms": 0, "created": True}


class DelayMountInspector:
    def __init__(self, *, timeout_seconds=5, spawn=None):
        if (type(timeout_seconds) not in {int, float} or not math.isfinite(timeout_seconds)
                or not 0 < timeout_seconds <= 10):
            raise ValueError("Docker挂载检查预算必须大于0且不超过10秒")
        self.timeout_seconds, self.spawn = float(timeout_seconds), spawn

    async def inspect_mounts(self, full_id):
        full_id = _full_id(full_id)
        raw = await run_docker(("container", "inspect", full_id, "--format", _MOUNTS_TEMPLATE),
                               timeout_seconds=self.timeout_seconds, spawn=self.spawn)
        return _mount_facts(full_id, _decode(raw))


class DelayBindingManager:
    def __init__(self, manifest_store, journal, binding_store=None, inspector=None, mount_inspector=None):
        self.manifest_store, self.journal = manifest_store, journal
        self.control_root = Path(manifest_store.root).absolute()
        self.binding_store = binding_store if binding_store is not None else DelayBindingStore(self.control_root)
        if (Path(self.journal.root).absolute() != self.control_root
                or Path(self.binding_store.root).absolute() != self.control_root):
            raise LabControlError("control_path_invalid")
        self.inspector = inspector if inspector is not None else DockerInspector()
        self.mount_inspector = mount_inspector if mount_inspector is not None else DelayMountInspector()

    def _load(self, instance_id):
        try:
            manifest = self.manifest_store.load(instance_id)
            if not isinstance(manifest, LabManifest):
                raise ValueError
            manifest = LabManifest.model_validate(manifest)
        except LabControlError:
            raise
        except (ValueError, TypeError):
            raise LabControlError("manifest_invalid") from None
        if manifest.instance_id != instance_id:
            raise LabControlError("identity_mismatch")
        return manifest

    async def _call(self, instance_id, operation):
        _instance(instance_id)
        cancellation = None
        try:
            selected = self._load(instance_id)
            with self.journal.locked(selected) as locked:
                current = self._load(instance_id)
                if manifest_fingerprint(current) != manifest_fingerprint(selected):
                    raise LabControlError("identity_mismatch")
                try:
                    return await operation(current, locked)
                except asyncio.CancelledError as exc:
                    cancellation = exc
                    raise
        except BaseException as exc:
            if cancellation is not None:
                raise cancellation from None
            if isinstance(exc, (LabControlError, asyncio.CancelledError)):
                raise
            if isinstance(exc, DelayConfigError):
                raise LabControlError("delay_configuration_unavailable") from None
            if isinstance(exc, Exception):
                raise LabControlError("control_storage_error") from None
            raise

    async def _preflight(self, manifest):
        if manifest_fingerprint(self._load(manifest.instance_id)) != manifest_fingerprint(manifest):
            raise LabControlError("identity_mismatch")
        observed = await observe_fault_state(manifest, self.inspector)
        if manifest_fingerprint(self._load(manifest.instance_id)) != manifest_fingerprint(manifest):
            raise LabControlError("identity_mismatch")
        return observed

    async def _mounts(self, manifest, runtime, expected_identity, *, original_source=None):
        control = _separate(runtime, self.control_root)
        if directory_identity(runtime) != expected_identity:
            raise LabControlError("delay_binding_mismatch")
        observations = {}
        for role in ROLES:
            identity = manifest.resources[role].container_id
            observations[role] = _mount_facts(identity, await self.mount_inspector.inspect_mounts(identity))["Mounts"]
        targets = [mount for mount in observations["downstream"] if mount["Destination"] == DELAY_DESTINATION]
        if len(targets) != 1:
            raise LabControlError("delay_binding_mismatch")
        target = targets[0]
        if target["Type"] != "bind" or target["RW"] is not False:
            raise LabControlError("delay_binding_mismatch")
        source = native_directory(target["Source"])
        if (os.path.normcase(str(source)) != os.path.normcase(str(runtime))
                or directory_identity(source) != expected_identity
                or original_source is not None and target["Source"] != original_source):
            raise LabControlError("delay_binding_mismatch")
        fixed = PurePosixPath(DELAY_DESTINATION)
        for role, mounts in observations.items():
            for mount in mounts:
                if role == "downstream" and mount is target:
                    continue
                if role == "downstream" and _overlap(PurePosixPath(mount["Destination"]), fixed):
                    raise LabControlError("delay_binding_mismatch")
                if mount["Type"] == "bind":
                    other = native_directory(mount["Source"])
                    try:
                        _links(other)
                        facts = other.lstat()
                        if not (stat.S_ISDIR(facts.st_mode) or stat.S_ISREG(facts.st_mode)):
                            raise ValueError
                    except (OSError, ValueError):
                        raise LabControlError("delay_binding_mismatch") from None
                    if _overlap(other, runtime) or _overlap(other, control):
                        raise LabControlError("delay_binding_mismatch")
        if directory_identity(runtime) != expected_identity:
            raise LabControlError("delay_binding_mismatch")
        return target["Source"]

    @staticmethod
    def _config(runtime, manifest, expected_identity):
        if directory_identity(runtime) != expected_identity:
            raise LabControlError("delay_binding_mismatch")
        value = DelayFile(runtime, manifest.instance_id).read()
        if directory_identity(runtime) != expected_identity:
            raise LabControlError("delay_binding_mismatch")
        return value

    @staticmethod
    def _public(binding, *, action, delay_ms):
        return {"schema_version": "supportlab-delay-binding-result-v1", "action": action,
                "instance_id": binding.instance_id, "binding_sha256": binding_fingerprint(binding),
                "downstream_id": binding.downstream_id, "delay_ms": delay_ms, "mount_verified": True}

    async def bind(self, instance_id, runtime_directory):
        async def register(manifest, locked):
            state = control_state(locked.read())
            if state.phase != "idle":
                raise LabControlError("control_unknown" if state.phase == "unknown" else "control_state_drift")
            try:
                self.binding_store.load(instance_id)
            except LabControlError as exc:
                if exc.code != "delay_binding_missing":
                    raise
            else:
                raise LabControlError("delay_binding_exists")
            runtime = native_directory(runtime_directory)
            _separate(runtime, self.control_root)
            identity = directory_identity(runtime)
            before = await self._preflight(manifest)
            if not target_state_met("F00", before) or self._config(runtime, manifest, identity) != 0:
                raise LabControlError("control_state_drift")
            source = await self._mounts(manifest, runtime, identity)
            after = await self._preflight(manifest)
            if not target_state_met("F00", after) or self._config(runtime, manifest, identity) != 0:
                raise LabControlError("control_state_drift")
            binding = DelayBinding(
                schema_version="supportlab-delay-binding-v1", instance_id=instance_id,
                manifest_sha256=manifest_fingerprint(manifest), daemon_id=manifest.daemon_id,
                downstream_id=manifest.resources["downstream"].container_id,
                runtime_directory=str(runtime), directory_device=identity[0], directory_inode=identity[1],
                mount_source=source, mount_destination=DELAY_DESTINATION, mount_type="bind", read_only=True,
                created_at=datetime.now(UTC),
            )
            self.binding_store.save(binding)
            return self._public(binding, action="bind", delay_ms=0)
        return await self._call(instance_id, register)

    async def observe_locked(self, manifest, locked, expected_binding_sha256):
        """Read bound facts using an existing capability, without taking a lock.

        The caller captures the expected immutable binding before starting an
        operation. A changed binding is not adopted while collecting facts.
        Journal history validation remains with the caller; this method does
        not append an event or convert an unknown operation into success.
        """
        if not isinstance(locked, LockedFaultJournal):
            raise LabControlError("control_lock_required")
        locked.require_manifest(manifest, root=self.control_root)
        if (type(expected_binding_sha256) is not str or len(expected_binding_sha256) != 64
                or any(character not in "0123456789abcdef" for character in expected_binding_sha256)):
            raise LabControlError("delay_binding_mismatch")
        binding = self.binding_store.load(manifest.instance_id)
        if (binding.instance_id != manifest.instance_id
                or binding.manifest_sha256 != manifest_fingerprint(manifest)
                or binding.daemon_id != manifest.daemon_id
                or binding.downstream_id != manifest.resources["downstream"].container_id
                or binding_fingerprint(binding) != expected_binding_sha256):
            raise LabControlError("delay_binding_mismatch")
        runtime = native_directory(binding.runtime_directory)
        identity = binding.directory_device, binding.directory_inode
        await self._preflight(manifest)
        await self._mounts(manifest, runtime, identity, original_source=binding.mount_source)
        try:
            value = self._config(runtime, manifest, identity)
        except DelayConfigError:
            # This method is also called directly by the already-locked fault
            # controller, outside the public verify() exception boundary.
            raise LabControlError("delay_configuration_unavailable") from None
        observed = await self._preflight(manifest)
        locked.require_manifest(manifest, root=self.control_root)
        if (directory_identity(runtime) != identity
                or binding_fingerprint(self.binding_store.load(manifest.instance_id)) != expected_binding_sha256):
            raise LabControlError("delay_binding_mismatch")
        if manifest_fingerprint(self._load(manifest.instance_id)) != manifest_fingerprint(manifest):
            raise LabControlError("identity_mismatch")
        locked.require_manifest(manifest, root=self.control_root)
        return {
            **observed,
            "schema_version": "supportlab-fault-inspection-v2",
            "delay": {
                "binding_sha256": expected_binding_sha256,
                "downstream_id": binding.downstream_id,
                "delay_ms": value,
                "mount_verified": True,
            },
        }

    async def verify(self, instance_id):
        async def inspect(manifest, locked):
            locked.read()
            binding = self.binding_store.load(instance_id)
            original_hash = binding_fingerprint(binding)
            observed = await self.observe_locked(manifest, locked, original_hash)
            return self._public(binding, action="check", delay_ms=observed["delay"]["delay_ms"])
        return await self._call(instance_id, inspect)
