"""Read-only host registration for exact, independently owned lab resources.

Docker output remains private to this adapter. Public observations are rebuilt
by the manifest validator; these commands cannot modify a container or network.
"""

from __future__ import annotations

import asyncio
import json
import math
import re
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

from .supportlab_docker_process import run_docker
from .supportlab_manifest import LabControlError, LabManifest, capture_manifest, verify_manifest

_ROLES = ("api", "mcp", "worker", "redis", "postgres", "downstream")
_STDOUT_LIMIT = 1024 * 1024
_STDERR_LIMIT = 8 * 1024
_ID_PATTERN = re.compile(r"[0-9a-f]{64}")
_LABEL_TEMPLATE = (
    '{"techresearch.acceptance_owner":{{json (index .Config.Labels "techresearch.acceptance_owner")}},'
    '"techresearch.acceptance_role":{{json (index .Config.Labels "techresearch.acceptance_role")}},'
    '"com.docker.compose.project":{{json (index .Config.Labels "com.docker.compose.project")}}}'
)
_CONTAINER_TEMPLATE = (
    '{"Id":{{json .Id}},"Image":{{json .Image}},'
    '"Config":{"Labels":' + _LABEL_TEMPLATE + '},'
    '"State":{"Status":{{json .State.Status}},"Running":{{json .State.Running}},'
    '"Paused":{{json .State.Paused}},"Restarting":{{json .State.Restarting}},"Dead":{{json .State.Dead}}},'
    '"HostConfig":{"RestartPolicy":{"Name":{{json .HostConfig.RestartPolicy.Name}}},'
    '"NetworkMode":{{json .HostConfig.NetworkMode}}},'
    '"NetworkSettings":{"Networks":{{json .NetworkSettings.Networks}}}}'
)
_NETWORK_TEMPLATE = (
    '{"Id":{{json .Id}},"Name":{{json .Name}},"Driver":{{json .Driver}},'
    '"Scope":{{json .Scope}},"Internal":{{json .Internal}},'
    '"Labels":{"techresearch.acceptance_owner":{{json (index .Labels "techresearch.acceptance_owner")}},'
    '"techresearch.acceptance_role":{{json (index .Labels "techresearch.acceptance_role")}},'
    '"com.docker.compose.project":{{json (index .Labels "com.docker.compose.project")}}},'
    '"Containers":{{json .Containers}}}'
)


def _full_id(value: Any) -> str:
    if type(value) is not str or _ID_PATTERN.fullmatch(value) is None:
        raise LabControlError("manifest_invalid")
    return value


def _unique_pairs(items):
    value = {}
    for key, item in items:
        if key in value:
            raise ValueError("duplicate JSON key")
        value[key] = item
    return value


def _invalid_constant(value):
    raise ValueError("non-finite JSON value")


def _decode(raw: bytes) -> Any:
    """A small strict decoder; no diagnostic content escapes on errors."""
    try:
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_pairs,
                           parse_constant=_invalid_constant)
        pending = [(value, 0)]
        while pending:
            item, depth = pending.pop()
            if depth > 64:
                raise ValueError("JSON depth")
            if type(item) is dict:
                for key, child in item.items():
                    key.encode("utf-8")
                    pending.append((child, depth + 1))
            elif type(item) is list:
                pending.extend((child, depth + 1) for child in item)
            elif type(item) is str:
                item.encode("utf-8")
            elif type(item) is float and not math.isfinite(item):
                raise ValueError("non-finite JSON number")
        return value
    except (ValueError, UnicodeError, TypeError, RecursionError, OverflowError):
        raise LabControlError("docker_response_invalid") from None










class DockerInspector:
    """A bounded reader with three fixed Docker commands and no mutation API."""

    def __init__(
        self, *, timeout_seconds: float = 5,
        spawn: Callable[..., Awaitable[Any]] | None = None,
    ):
        if (type(timeout_seconds) not in {int, float} or not math.isfinite(timeout_seconds)
                or not 0 < timeout_seconds <= 10):
            raise ValueError("Docker检查总预算必须大于0且不超过10秒")
        self.timeout_seconds = float(timeout_seconds)
        self._spawn = spawn or asyncio.create_subprocess_exec

    async def _inspect(self, *arguments: str) -> Any:
        return _decode(await run_docker(arguments, timeout_seconds=self.timeout_seconds, spawn=self._spawn))

    async def daemon_id(self) -> str:
        value = await self._inspect("info", "--format", "{{json .ID}}")
        if (type(value) is not str or not 1 <= len(value) <= 128
                or any(not 33 <= ord(char) <= 126 for char in value)):
            raise LabControlError("docker_response_invalid")
        return value

    async def inspect_container(self, identity: str) -> dict[str, Any]:
        identity = _full_id(identity)
        value = await self._inspect("container", "inspect", identity, "--format", _CONTAINER_TEMPLATE)
        if type(value) is not dict:
            raise LabControlError("docker_response_invalid")
        return value

    async def inspect_network(self, identity: str) -> dict[str, Any]:
        identity = _full_id(identity)
        value = await self._inspect("network", "inspect", identity, "--format", _NETWORK_TEMPLATE)
        if type(value) is not dict:
            raise LabControlError("docker_response_invalid")
        return value


def _validate_selection(
    *, instance_id, project, environment_id, owner_id, queue, worker_name, container_ids, network_id,
) -> None:
    try:
        if type(container_ids) is not dict or set(container_ids) != set(_ROLES):
            raise ValueError("invalid role selection")
        _full_id(network_id)
        for value in container_ids.values():
            _full_id(value)
        if len({network_id, *container_ids.values()}) != 7:
            raise ValueError("duplicate resource selection")
        # These neutral image/daemon values validate metadata before Docker;
        # they never become saved facts or substitute for actual inspection.
        LabManifest.model_validate({
            "schema_version": "supportlab-control-manifest-v1", "instance_id": instance_id,
            "project": project, "environment_id": environment_id, "owner_id": owner_id,
            "queue": queue, "worker_name": worker_name, "network_id": network_id,
            "daemon_id": "selection-validation-only", "created_at": datetime.now(UTC),
            "resources": {role: {"container_id": container_ids[role], "image_id": "sha256:" + "0" * 64}
                          for role in _ROLES},
        })
    except Exception:
        raise LabControlError("manifest_invalid") from None


async def _sample(docker: DockerInspector, container_ids: dict[str, str], network_id: str) -> dict:
    daemon = await docker.daemon_id()
    containers = {role: await docker.inspect_container(container_ids[role]) for role in _ROLES}
    network = await docker.inspect_network(network_id)
    if await docker.daemon_id() != daemon:
        raise LabControlError("identity_mismatch")
    return {"daemon_id": daemon, "containers": containers, "network": network}


async def register_lab(
    *, instance_id: str, project: str, environment_id: str, owner_id: str,
    queue: str, worker_name: str, container_ids: dict[str, str], network_id: str,
    store: Any, docker: DockerInspector | None = None,
) -> LabManifest:
    try:
        metadata = {"instance_id": instance_id, "project": project, "environment_id": environment_id,
                    "owner_id": owner_id, "queue": queue, "worker_name": worker_name}
        _validate_selection(**metadata, container_ids=container_ids, network_id=network_id)
        docker = docker if docker is not None else DockerInspector()
        manifest = capture_manifest(**metadata, **await _sample(docker, container_ids, network_id))
        store.save(manifest)
        return manifest
    except LabControlError:
        raise
    except Exception:
        raise LabControlError("manifest_invalid") from None


async def check_lab(
    *, instance_id: str, store: Any, docker: DockerInspector | None = None,
) -> dict[str, Any]:
    try:
        loaded = store.load(instance_id)
        if not isinstance(loaded, LabManifest):
            raise LabControlError("manifest_invalid")
        manifest = LabManifest.model_validate(loaded.model_dump())
        if manifest.instance_id != instance_id:
            raise LabControlError("identity_mismatch")
        docker = docker if docker is not None else DockerInspector()
        ids = {role: manifest.resources[role].container_id for role in _ROLES}
        return verify_manifest(manifest, **await _sample(docker, ids, manifest.network_id))
    except LabControlError:
        raise
    except Exception:
        raise LabControlError("manifest_invalid") from None
