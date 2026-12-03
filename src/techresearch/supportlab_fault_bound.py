"""Per-operation bound fault control under an already-held instance lock."""

from __future__ import annotations

import asyncio

from .supportlab_delay import DelayConfigError, DelayFile
from .supportlab_delay_binding import DelayBindingStore, binding_fingerprint, directory_identity
from .supportlab_delay_host import DelayBindingManager
from .supportlab_fault_journal import (
    DelayStep,
    base_observation,
    bound_target_state_met,
    build_bound_plan,
    control_state,
    manifest_fingerprint,
    target_state_met,
)
from .supportlab_manifest import LabControlError


def bound_operation(controller, manifest, locked, snapshot):
    """Choose from saved authority, never from a shared mutable controller mode."""
    store = DelayBindingStore(controller.journal.root)
    try:
        binding = store.load(manifest.instance_id)
    except LabControlError as exc:
        if exc.code != "delay_binding_missing":
            raise
        if any(event.schema_version == "supportlab-fault-event-v2" for event in snapshot.events):
            raise
        return None
    fingerprint = binding_fingerprint(binding)
    if (binding.manifest_sha256 != manifest_fingerprint(manifest)
            or binding.daemon_id != manifest.daemon_id
            or binding.downstream_id != manifest.resources["downstream"].container_id
            or any(event.schema_version == "supportlab-fault-event-v2"
                   and event.binding_sha256 != fingerprint for event in snapshot.events)):
        raise LabControlError("delay_binding_mismatch")
    manager = controller.binding_manager
    if manager is None:
        manager = DelayBindingManager(controller.manifest_store, controller.journal, binding_store=store,
                                      inspector=controller.inspector, mount_inspector=controller.mount_inspector)
    return BoundFaultOperation(controller, manifest, locked, snapshot, binding, fingerprint, store, manager)


class BoundFaultOperation:
    def __init__(self, controller, manifest, locked, snapshot, binding, fingerprint, store, manager):
        self.controller, self.manifest, self.locked, self.snapshot = controller, manifest, locked, snapshot
        self.binding, self.fingerprint, self.store, self.manager = binding, fingerprint, store, manager

    async def _observe(self):
        return await self.manager.observe_locked(self.manifest, self.locked, self.fingerprint)

    def _require_binding(self):
        self.locked.require_manifest(self.manifest, root=self.controller.journal.root)
        current = self.store.load(self.manifest.instance_id)
        if (binding_fingerprint(current) != self.fingerprint
                or directory_identity(self.binding.runtime_directory) !=
                (self.binding.directory_device, self.binding.directory_inode)):
            raise LabControlError("delay_binding_mismatch")

    def _append(self, *, binding_sha256=None, **values):
        return self.locked.append(binding_sha256=binding_sha256 or self.fingerprint, **values)

    def _result(self, snapshot, observation, *, action, scenario, request_id, replayed=False):
        state = control_state(snapshot)
        expected = "F00" if action == "reset" else scenario
        return {"schema_version": "supportlab-fault-result-v2", "instance_id": self.manifest.instance_id,
                "request_id": request_id, "action": action, "scenario": scenario, "phase": state.phase,
                "target_state_met": bool(bound_target_state_met(expected, observation)), "replayed": replayed,
                "last_seq": snapshot.events[-1].seq if snapshot.events else 0, "observation": observation,
                "service_readiness": "not_checked", "binding_sha256": self.fingerprint}

    async def _replay(self, *, action, scenario, request_id):
        matching = [event for event in self.snapshot.events if event.request_id == request_id]
        if not matching:
            return None
        original, last = matching[0], matching[-1]
        if original.action != action or scenario is not None and original.scenario != scenario:
            raise LabControlError("control_request_conflict")
        state = control_state(self.snapshot)
        if last.kind != "operation.succeeded" or state.phase == "unknown":
            raise LabControlError("control_unknown")
        observed = await self._observe()
        expected = "F00" if action == "reset" else original.scenario
        if not bound_target_state_met(state.scenario, observed) or not bound_target_state_met(expected, observed):
            raise LabControlError("control_state_drift")
        return self._result(self.snapshot, observed, action=action, scenario=original.scenario,
                            request_id=request_id, replayed=True)

    @staticmethod
    def _failure(exc):
        if isinstance(exc, LabControlError):
            return exc
        if isinstance(exc, DelayConfigError):
            return LabControlError("delay_configuration_unavailable")
        return exc

    def _unknown(self, *, action, scenario, request_id, plan, failure):
        try:
            own = [event for event in self.locked.read().events if event.request_id == request_id]
            if not own or own[-1].kind in {"operation.succeeded", "operation.unknown"}:
                return
            code = failure.code if isinstance(failure, LabControlError) else (
                "control_cancelled" if isinstance(failure, asyncio.CancelledError) else "control_interrupted"
            )
            self._append(action=action, scenario=scenario, request_id=request_id, plan=plan,
                         kind="operation.unknown", error_code=code)
        except BaseException:
            # A durable unclosed intent remains unknown. Never replace the
            # operation's captured binding merely to make this write succeed.
            pass

    async def _step(self, step):
        self._require_binding()
        if isinstance(step, DelayStep):
            if step.binding_sha256 != self.fingerprint:
                raise LabControlError("delay_binding_mismatch")
            runtime = DelayFile(self.binding.runtime_directory, self.manifest.instance_id)
            sent = runtime.read() != step.delay_ms
            if sent:
                runtime.set(step.delay_ms)
        else:
            returned = await self.controller.mutator.apply_step(self.manifest, step)
            if (type(returned) is not dict or set(returned) != {"observation", "sent"}
                    or type(returned["observation"]) is not dict or type(returned["sent"]) is not bool):
                raise LabControlError("docker_response_invalid")
            sent = returned["sent"]
        observed = await self._observe()
        if isinstance(step, DelayStep):
            matched = observed["delay"]["delay_ms"] == step.delay_ms
        else:
            matched = observed["resources"][step.role]["running"] is (step.verb == "start")
        if not matched:
            raise LabControlError("fault_not_observed")
        return observed, sent

    async def _run(self, *, action, scenario, request_id, initial_observation):
        plan = build_bound_plan(action, scenario, self.manifest, self.fingerprint)
        committed = False
        try:
            self._append(action=action, scenario=scenario, request_id=request_id, plan=plan,
                         kind="operation.intent", observation=initial_observation)
            committed = True
            for index, step in enumerate(plan):
                before = await self._observe()
                self._append(action=action, scenario=scenario, request_id=request_id, plan=plan,
                             kind="step.intent", step_index=index, observation=before)
                observed, sent = await self._step(step)
                self._append(action=action, scenario=scenario, request_id=request_id, plan=plan,
                             kind="step.observed", step_index=index, observation=observed, sent=sent)
            observed = await self._observe()
            if not bound_target_state_met("F00" if action == "reset" else scenario, observed):
                raise LabControlError("control_state_drift")
            self._append(action=action, scenario=scenario, request_id=request_id, plan=plan,
                         kind="operation.succeeded", observation=observed)
            return self._result(self.locked.read(), observed, action=action, scenario=scenario, request_id=request_id)
        except BaseException as exc:
            failure = self._failure(exc)
            if committed:
                self._unknown(action=action, scenario=scenario, request_id=request_id, plan=plan, failure=failure)
            if isinstance(failure, (LabControlError, asyncio.CancelledError)):
                if failure is exc:
                    raise
                raise failure from None
            if isinstance(failure, Exception):
                raise LabControlError("control_unknown" if committed else "control_storage_error") from None
            raise

    async def setup(self, scenario, request_id):
        replayed = await self._replay(action="setup", scenario=scenario, request_id=request_id)
        if replayed is not None:
            return replayed
        state = control_state(self.snapshot)
        if state.phase == "unknown":
            raise LabControlError("control_unknown")
        if state.phase == "faulted" and state.scenario != scenario:
            raise LabControlError("control_scenario_conflict")
        observed = await self._observe()
        if not bound_target_state_met(state.scenario if state.phase == "faulted" else "F00", observed):
            raise LabControlError("control_state_drift")
        return await self._run(action="setup", scenario=scenario, request_id=request_id, initial_observation=observed)

    async def verify(self, scenario=None):
        state = control_state(self.snapshot)
        observed = await self._observe()
        return self._result(self.snapshot, observed, action="verify", scenario=state.scenario if scenario is None else scenario,
                            request_id=state.request_id)

    async def reset(self, request_id):
        replayed = await self._replay(action="reset", scenario=None, request_id=request_id)
        if replayed is not None:
            return replayed
        state = control_state(self.snapshot)
        observed = await self._observe()
        # Only delay drift may be reconciled from idle; container drift never
        # grants a new recovery plan or authorizes a configuration write.
        if state.phase == "idle" and not target_state_met("F00", base_observation(observed)):
            raise LabControlError("control_state_drift")
        if state.phase == "unknown" and self.snapshot.events:
            previous = self.snapshot.events[-1]
            if previous.kind != "operation.unknown":
                values = {"request_id": previous.request_id, "action": previous.action,
                          "scenario": previous.scenario, "kind": "operation.unknown",
                          "plan": previous.plan, "error_code": "control_interrupted"}
                if previous.schema_version == "supportlab-fault-event-v2":
                    values["binding_sha256"] = previous.binding_sha256
                self.locked.append(**values)
        return await self._run(action="reset", scenario=state.scenario, request_id=request_id, initial_observation=observed)
