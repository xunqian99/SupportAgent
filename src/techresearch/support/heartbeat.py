"""Own independent lease supervision and drain database work on every exit."""

import asyncio

from .errors import (
    ExecutionAuthorizationRevoked,
    LeaseHeartbeatUnavailable,
    RunBudgetExceeded,
    StreamStateUnavailable,
)
from .events import EventConflict


async def await_lease_call(claim, operation, *args, **kwargs):
    """Do not abandon a database thread when its async owner is cancelled."""
    work = asyncio.create_task(asyncio.to_thread(operation, *args, **kwargs),
        name=f"support-lease-call:{claim.run_id}:{claim.attempt}")
    try:
        return await asyncio.shield(work)
    except asyncio.CancelledError:
        while not work.done():
            try:
                await asyncio.shield(work)
            except asyncio.CancelledError:
                continue
            except Exception:
                break
        await asyncio.gather(work, return_exceptions=True)
        raise


class RunLeaseHeartbeat:
    def __init__(self, runtime, claim, context, cancel_event=None):
        self.runtime, self.claim, self.context = runtime, claim, context
        self.cancel_event = cancel_event
        self.failure = None
        self.task = None

    async def _call(self, operation, *args, **kwargs):
        return await await_lease_call(self.claim, operation, *args, **kwargs)

    def _probe(self):
        try:
            self.runtime.events.verify_active_attempt(self.claim.owner_id, self.claim.run_id,
                self.claim.attempt, self.claim.lease_token, timeout_ms=2000)
            if self.cancel_event is not None and self.cancel_event.is_set():
                self.runtime.events.append_event(self.claim.owner_id, self.claim.run_id, "run.cancelled", {},
                    expected_attempt=self.claim.attempt, lease_token=self.claim.lease_token, timeout_ms=2000)
                raise EventConflict("运行已取消")
        except EventConflict:
            raise
        except Exception:
            raise StreamStateUnavailable("无法核验运行状态，已停止执行") from None
        try:
            catalog = self.runtime.catalog_loader() if self.runtime.catalog_loader is not None else self.runtime.catalog
            catalog.validate(self.claim.owner_id, self.context)
        except Exception:
            raise ExecutionAuthorizationRevoked("无法确认本次运行的环境权限，已停止执行") from None
        self.check_budget()

    def check_budget(self):
        try:
            self.runtime.enforce_time_budget(self.claim, timeout_ms=2000)
        except (RunBudgetExceeded, EventConflict):
            raise
        except Exception:
            raise StreamStateUnavailable("无法核验运行预算，已停止执行") from None

    def _renew(self):
        try:
            self.runtime.renew(self.claim, timeout_ms=2000)
        except RunBudgetExceeded:
            raise
        except Exception as exc:
            if isinstance(exc, EventConflict) or getattr(exc, "code", None) in {
                "lease_invalid", "lease_inconsistent", "runtime_conflict",
            }:
                raise EventConflict("执行租约已失效", code="lease_invalid") from None
            raise LeaseHeartbeatUnavailable("无法续期执行租约，已停止执行") from None

    async def _watch(self):
        loop = asyncio.get_running_loop()
        due = loop.time() + self.runtime.heartbeat_seconds
        try:
            while True:
                await asyncio.sleep(min(self.runtime.poll_seconds, max(0, due-loop.time())))
                await self._call(self._probe)
                if loop.time() >= due:
                    await self._call(self._renew)
                    due = loop.time() + self.runtime.heartbeat_seconds
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            if not self.owner.done() and not self.owner.cancelling():
                self.failure = exc
                self.owner.cancel()

    def check(self):
        if self.failure is not None:
            if self.owner.cancelling() > 1:
                raise asyncio.CancelledError
            if self.owner.cancelling():
                self.owner.uncancel()
            raise self.failure

    async def __aenter__(self):
        self.owner = asyncio.current_task()
        await self._call(self._probe)
        self.task = asyncio.create_task(self._watch(), name=f"support-run-heartbeat:{self.claim.run_id}:{self.claim.attempt}")
        return self

    async def __aexit__(self, error_type, error, traceback):
        if self.task is not None:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
        if error_type is asyncio.CancelledError and self.failure is not None:
            self.check()
        if error_type is None:
            self.check()
        return False
