"""Locked, journaled finite fault operations on registered lab resources.

An acknowledged Docker client is not the source of control truth. Every step
has a durable intent, an actual post-observation and an immutable completion.
An unfinished operation stays unknown until a new explicit reset reconciles it.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Awaitable, Callable
from typing import Any
from uuid import UUID

from .supportlab_fault_docker import observe_fault_state
from .supportlab_fault_journal import (
    JournalSnapshot,
    build_plan,
    control_state,
    manifest_fingerprint,
    target_state_met,
)
from .supportlab_host import DockerInspector
from .supportlab_manifest import LabControlError, LabManifest

_SCENARIOS = frozenset({"F00", "F01", "F02", "F03", "F04"})


def _validate_instance(instance_id: str) -> None:
    if type(instance_id) is not str or re.fullmatch(r"[0-9a-f]{32}", instance_id) is None:
        raise LabControlError("control_path_invalid")


def _validate_request(request_id: str) -> None:
    try:
        if type(request_id) is not str or str(UUID(request_id)) != request_id:
            raise ValueError
    except (ValueError, TypeError, AttributeError):
        raise LabControlError("manifest_invalid") from None


def _validate_scenario(scenario: str) -> None:
    if type(scenario) is not str or scenario not in _SCENARIOS:
        raise LabControlError("manifest_invalid")


class FaultController:
    """Apply only the scenario plans, with the instance lock held across waits."""

    def __init__(self, manifest_store: Any, journal: Any, inspector=None, mutator=None,
                 *, binding_manager=None, mount_inspector=None):
        self.manifest_store = manifest_store
        self.journal = journal
        self.inspector = inspector if inspector is not None else DockerInspector()
        self.binding_manager, self.mount_inspector = binding_manager, mount_inspector
        if mutator is None:
            from .supportlab_fault_docker import DockerMutator

            mutator = DockerMutator(inspector=self.inspector)
        self.mutator = mutator

    def _load(self, instance_id: str) -> LabManifest:
        loaded = self.manifest_store.load(instance_id)
        if not isinstance(loaded, LabManifest):
            raise LabControlError("manifest_invalid")
        try:
            manifest = LabManifest.model_validate(loaded)
        except (ValueError, TypeError):
            raise LabControlError("manifest_invalid") from None
        if manifest.instance_id != instance_id:
            raise LabControlError("identity_mismatch")
        return manifest

    async def _locked_call(
        self, instance_id: str, operation: Callable[[LabManifest, Any], Awaitable[dict]],
    ) -> dict:
        _validate_instance(instance_id)
        cancellation = None
        try:
            selected = self._load(instance_id)
            selected_fingerprint = manifest_fingerprint(selected)
            with self.journal.locked(selected) as locked:
                current = self._load(instance_id)
                if manifest_fingerprint(current) != selected_fingerprint:
                    raise LabControlError("identity_mismatch")
                try:
                    return await operation(current, locked)
                except asyncio.CancelledError as exc:
                    # Preserve cancellation if lock cleanup itself fails.
                    cancellation = exc
                    raise
        except BaseException as exc:
            if cancellation is not None:
                raise cancellation from None
            if isinstance(exc, (asyncio.CancelledError, LabControlError)):
                raise
            if isinstance(exc, Exception):
                raise LabControlError("control_storage_error") from None
            raise

    async def _preflight(self, manifest: LabManifest) -> dict:
        current = self._load(manifest.instance_id)
        if manifest_fingerprint(current) != manifest_fingerprint(manifest):
            raise LabControlError("identity_mismatch")
        return await observe_fault_state(manifest, self.inspector)

    @staticmethod
    def _result(
        manifest: LabManifest, snapshot: JournalSnapshot, observation: dict,
        *, action: str, scenario: str, request_id: str | None, replayed: bool = False,
    ) -> dict:
        state = control_state(snapshot)
        expected = "F00" if action == "reset" else scenario
        return {
            "schema_version": "supportlab-fault-result-v1", "instance_id": manifest.instance_id,
            "request_id": request_id, "action": action, "scenario": scenario,
            "phase": state.phase, "target_state_met": bool(target_state_met(expected, observation)),
            "replayed": replayed, "last_seq": snapshot.events[-1].seq if snapshot.events else 0,
            "observation": observation, "service_readiness": "not_checked",
        }

    async def _replay(
        self, manifest: LabManifest, snapshot: JournalSnapshot,
        *, action: str, scenario: str | None, request_id: str,
    ) -> dict | None:
        matching = [event for event in snapshot.events if event.request_id == request_id]
        if not matching:
            return None
        original, last = matching[0], matching[-1]
        if original.action != action or (scenario is not None and original.scenario != scenario):
            raise LabControlError("control_request_conflict")
        if any(event.manifest_sha256 != manifest_fingerprint(manifest) for event in matching):
            raise LabControlError("identity_mismatch")
        state = control_state(snapshot)
        if last.kind != "operation.succeeded" or state.phase == "unknown":
            raise LabControlError("control_unknown")
        observed = await self._preflight(manifest)
        if not target_state_met(state.scenario, observed):
            raise LabControlError("control_state_drift")
        expected = "F00" if action == "reset" else original.scenario
        if not target_state_met(expected, observed):
            raise LabControlError("control_state_drift")
        return self._result(manifest, snapshot, observed, action=action, scenario=original.scenario,
                            request_id=request_id, replayed=True)

    @staticmethod
    def _mark_unknown(locked: Any, *, request_id: str, action: str, scenario: str,
                      plan: list, failure: BaseException) -> None:
        """Try to record uncertainty without replacing the original failure."""
        try:
            current = locked.read()
            own = [event for event in current.events if event.request_id == request_id]
            # A write may commit despite an acknowledgement error. Never
            # replace a durable terminal record with a guessed outcome.
            if not own or own[-1].kind in {"operation.succeeded", "operation.unknown"}:
                return
            code = failure.code if isinstance(failure, LabControlError) else "control_interrupted"
            locked.append(request_id=request_id, action=action, scenario=scenario,
                          kind="operation.unknown", plan=plan, error_code=code)
        except BaseException:
            # An unclosed durable intent already derives unknown on next read.
            pass

    async def _run(
        self, manifest: LabManifest, locked: Any, *, action: str,
        scenario: str, request_id: str, initial_observation: dict,
    ) -> dict:
        plan = build_plan(action, scenario, manifest)
        committed = False
        try:
            locked.append(request_id=request_id, action=action, scenario=scenario,
                          kind="operation.intent", plan=plan, observation=initial_observation)
            committed = True
            observation = initial_observation
            for index, step in enumerate(plan):
                before_step = await self._preflight(manifest)
                locked.append(request_id=request_id, action=action, scenario=scenario,
                              kind="step.intent", plan=plan, step_index=index, observation=before_step)
                returned = await self.mutator.apply_step(manifest, step)
                if (type(returned) is not dict or set(returned) != {"observation", "sent"}
                        or type(returned["observation"]) is not dict or type(returned["sent"]) is not bool):
                    raise LabControlError("docker_response_invalid")
                observation = returned["observation"]
                locked.append(request_id=request_id, action=action, scenario=scenario,
                              kind="step.observed", plan=plan, step_index=index,
                              observation=observation, sent=returned["sent"])
            # Sample the final target again instead of treating a saved prior
            # observation as a promise that no outside actor changed state.
            observation = await self._preflight(manifest)
            expected = "F00" if action == "reset" else scenario
            if not target_state_met(expected, observation):
                raise LabControlError("control_state_drift")
            locked.append(request_id=request_id, action=action, scenario=scenario,
                          kind="operation.succeeded", plan=plan, observation=observation)
            return self._result(manifest, locked.read(), observation, action=action,
                                scenario=scenario, request_id=request_id)
        except BaseException as exc:
            if committed:
                self._mark_unknown(locked, request_id=request_id, action=action,
                                   scenario=scenario, plan=plan, failure=exc)
            if isinstance(exc, (asyncio.CancelledError, LabControlError)):
                raise
            if isinstance(exc, Exception):
                raise LabControlError("control_unknown" if committed else "control_storage_error") from None
            raise

    async def setup(self, instance_id: str, scenario: str, request_id: str) -> dict:
        _validate_scenario(scenario)
        _validate_request(request_id)

        async def apply(manifest: LabManifest, locked: Any) -> dict:
            snapshot = locked.read()
            from .supportlab_fault_bound import bound_operation

            bound = bound_operation(self, manifest, locked, snapshot)
            if bound is not None:
                return await bound.setup(scenario, request_id)
            if scenario == "F04":
                raise LabControlError("delay_binding_missing")
            replayed = await self._replay(manifest, snapshot, action="setup", scenario=scenario, request_id=request_id)
            if replayed is not None:
                return replayed
            state = control_state(snapshot)
            if state.phase == "unknown":
                raise LabControlError("control_unknown")
            if state.phase == "faulted" and state.scenario != scenario:
                raise LabControlError("control_scenario_conflict")
            observed = await self._preflight(manifest)
            expected = state.scenario if state.phase == "faulted" else "F00"
            if not target_state_met(expected, observed):
                raise LabControlError("control_state_drift")
            return await self._run(manifest, locked, action="setup", scenario=scenario,
                                   request_id=request_id, initial_observation=observed)

        return await self._locked_call(instance_id, apply)

    async def verify(self, instance_id: str, scenario: str | None = None) -> dict:
        if scenario is not None:
            _validate_scenario(scenario)

        async def inspect(manifest: LabManifest, locked: Any) -> dict:
            snapshot = locked.read()
            from .supportlab_fault_bound import bound_operation

            bound = bound_operation(self, manifest, locked, snapshot)
            if bound is not None:
                return await bound.verify(scenario)
            if scenario == "F04":
                raise LabControlError("delay_binding_missing")
            state = control_state(snapshot)
            selected = state.scenario if scenario is None else scenario
            observed = await self._preflight(manifest)
            return self._result(manifest, snapshot, observed, action="verify", scenario=selected,
                                request_id=state.request_id)

        return await self._locked_call(instance_id, inspect)

    async def reset(self, instance_id: str, request_id: str) -> dict:
        _validate_request(request_id)

        async def restore(manifest: LabManifest, locked: Any) -> dict:
            snapshot = locked.read()
            from .supportlab_fault_bound import bound_operation

            bound = bound_operation(self, manifest, locked, snapshot)
            if bound is not None:
                return await bound.reset(request_id)
            replayed = await self._replay(manifest, snapshot, action="reset", scenario=None, request_id=request_id)
            if replayed is not None:
                return replayed
            state = control_state(snapshot)
            observed = await self._preflight(manifest)
            if state.phase == "idle" and not target_state_met("F00", observed):
                raise LabControlError("control_state_drift")
            if state.phase == "unknown" and snapshot.events:
                previous = snapshot.events[-1]
                if previous.kind != "operation.unknown":
                    # Close without changing old intents or observations. This
                    # begins a new reset, rather than replaying an unknown send.
                    locked.append(request_id=previous.request_id, action=previous.action,
                                  scenario=previous.scenario, kind="operation.unknown",
                                  plan=previous.plan, error_code="control_interrupted")
            return await self._run(manifest, locked, action="reset", scenario=state.scenario,
                                   request_id=request_id, initial_observation=observed)

        return await self._locked_call(instance_id, restore)
