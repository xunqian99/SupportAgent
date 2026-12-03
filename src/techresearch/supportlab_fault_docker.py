"""Finite original-container mutations, with actual identity checks on both sides."""

import math

from .supportlab_docker_process import run_docker
from .supportlab_fault_journal import FaultStep
from .supportlab_host import DockerInspector, _sample
from .supportlab_manifest import LabControlError, LabManifest, verify_manifest


async def observe_fault_state(manifest, inspector):
    """Validate whole observations, with one bounded read for a moving lab.

    A dependency failure can stop the worker between container and network
    reads. Discard an inconsistent sample in full. Read failures, daemon
    changes and cancellation propagate without retrying any physical command.
    """
    ids = {role: item.container_id for role, item in manifest.resources.items()}
    for attempt in range(2):
        raw = await _sample(inspector, ids, manifest.network_id)
        try:
            return verify_manifest(manifest, **raw)
        except LabControlError as exc:
            if exc.code != "identity_mismatch" or attempt == 1:
                raise


class DockerMutator:
    def __init__(self, inspector=None, spawn=None, timeout_seconds=15):
        if (
            type(timeout_seconds) not in {int, float}
            or not math.isfinite(timeout_seconds)
            or not 8 < timeout_seconds <= 20
        ):
            raise ValueError("故障启停预算必须大于8秒且不超过20秒")
        self.inspector = inspector if inspector is not None else DockerInspector()
        self.spawn, self.timeout_seconds = spawn, float(timeout_seconds)

    async def _observe(self, manifest):
        return await observe_fault_state(manifest, self.inspector)

    async def apply_step(self, manifest, step):
        try:
            manifest = LabManifest.model_validate(manifest)
            step = FaultStep.model_validate(step.model_dump())
            if step.role not in {"worker", "redis", "postgres"} or step.verb not in {
                "start",
                "stop",
            }:
                raise ValueError
            if step.container_id != manifest.resources[step.role].container_id:
                raise ValueError
        except (ValueError, TypeError, AttributeError, KeyError):
            raise LabControlError("manifest_invalid") from None
        before = await self._observe(manifest)
        desired = step.verb == "start"
        if before["resources"][step.role]["running"] is desired:
            return {"observation": before, "sent": False}
        arguments = (
            ("container", "stop", "--timeout", "8", step.container_id)
            if step.verb == "stop"
            else ("container", "start", step.container_id)
        )
        output = await run_docker(arguments, timeout_seconds=self.timeout_seconds, spawn=self.spawn)
        if output.strip() != step.container_id.encode("ascii"):
            raise LabControlError("docker_response_invalid")
        after = await self._observe(manifest)
        if after["resources"][step.role]["running"] is not desired:
            raise LabControlError("fault_not_observed")
        return {"observation": after, "sent": True}
