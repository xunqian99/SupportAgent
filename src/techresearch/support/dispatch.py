"""Only committed fresh permissions may enter a remote operation."""

import asyncio
from uuid import uuid4

from sqlalchemy.exc import SQLAlchemyError

from .calls import CallReservationConflict
from .checkpoints import request_hash
from .errors import CallStorageUnavailable, StructuredRepairOutcomeUnknown
from .events import EventConflict
from .heartbeat import await_lease_call
from .runtime import RuntimeConflict


class CallDispatcher:
    def __init__(self, budget, claim):
        self.budget, self.claim = budget, claim

    async def invoke_repair(self, key, request, work, *, cancel_event=None):
        """Only the run's fresh repair permission may send another request."""
        await self._cancel(cancel_event)
        permit = await self.db(self.budget.reserve_repair, self.claim, operation_key=key,
                               request_fingerprint=request_hash({"category": "decide", "request": request}))
        if not permit.fresh:
            raise StructuredRepairOutcomeUnknown()
        return await self._work(permit, work, cancel_event=cancel_event)

    async def db(self, operation, *args, **kwargs):
        try:
            return await await_lease_call(self.claim, operation, *args, **kwargs)
        except RuntimeConflict as exc:
            raise EventConflict("执行租约已失效", code=exc.code) from None
        except (SQLAlchemyError, OSError):
            raise CallStorageUnavailable() from None

    async def snapshot(self):
        return await self.db(self.budget.snapshot, self.claim)

    async def _cancel(self, cancel_event):
        if cancel_event is not None and cancel_event.is_set():
            await self.db(self.budget.runtime.events.append_event, self.claim.owner_id, self.claim.run_id,
                          "run.cancelled", {}, expected_attempt=self.claim.attempt,
                          lease_token=self.claim.lease_token, timeout_ms=2000)
            raise EventConflict("运行已取消")

    async def invoke(self, category, key, request, work, *, cancel_event=None, result_status=None):
        await self._cancel(cancel_event)
        permit = await self.db(self.budget.reserve, self.claim, category=category,
                               operation_key=key, invocation_key="invoke:" + uuid4().hex,
                               request_fingerprint=request_hash({"category": category, "request": request}))
        if not permit.fresh:
            raise CallReservationConflict("重复预占没有新的发送许可")
        return await self._work(permit, work, cancel_event=cancel_event, result_status=result_status)

    async def _work(self, permit, work, *, cancel_event=None, result_status=None):
        await self._cancel(cancel_event)
        await self.snapshot()  # A cancellation/takeover after commit cannot reach the supplier.
        try:
            result = await work()
        except asyncio.CancelledError:
            raise  # A cancelled wait cannot prove the remote request failed.
        except Exception:
            await self.db(self.budget.finish, self.claim, permit.id, status="failed")
            raise
        status = result_status(result) if result_status is not None else "succeeded"
        await self.db(self.budget.finish, self.claim, permit.id, status=status)
        return result
