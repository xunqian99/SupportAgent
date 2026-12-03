"""B05-C3 / TC-S5-04/05/06/07: independent renewal while work is idle."""

import asyncio
import json
import time
from dataclasses import replace
from threading import Event, Thread
from uuid import uuid4

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError

from techresearch.storage import SupportRun, SupportRunAttempt
from techresearch.support.agent import ReActResult
from techresearch.support.context import EnvironmentCatalog
from techresearch.support.events import EventConflict, SupportEventStore
from techresearch.support.runtime import SupportRunRuntime

from .recovery_fixture import expire_run


class IdleEngine:
    def __init__(self, *, swallow=False):
        self.entered, self.release, self.closed = asyncio.Event(), asyncio.Event(), asyncio.Event()
        self.swallow = swallow

    async def run(self, *args, **kwargs):
        self.entered.set()
        try:
            await self.release.wait()
        except asyncio.CancelledError:
            if not self.swallow:
                raise
        finally:
            self.closed.set()
        return ReActResult("completed",answer="完成",steps=1,tool_calls=0)


def prepare(sessions, users, *, environment=False):
    owner, other = users
    holder = {"catalog":EnvironmentCatalog([{
        "id":"demo","title":"测试","owner_ids":[owner],"service_ids":["worker"],
    }]) if environment else EnvironmentCatalog()}
    store = SupportEventStore(sessions,catalog=holder["catalog"])
    context={"environment_id":"demo","service_id":"worker"} if environment else {}
    created=store.append_user_message(owner,"独立心跳","检查任务",uuid4().hex,
        context_patch=context,expected_context_revision=0)
    runtime=SupportRunRuntime(sessions,lease_seconds=1,heartbeat_seconds=0.05,poll_seconds=0.02,
        catalog=holder["catalog"],catalog_loader=lambda:holder["catalog"])
    claim=runtime.claim(owner,created["run_id"])
    return store,runtime,claim,created,holder


async def eventually(predicate, timeout=0.8):
    deadline=asyncio.get_running_loop().time()+timeout
    while asyncio.get_running_loop().time()<deadline:
        if predicate():
            return True
        await asyncio.sleep(0.01)
    return predicate()


async def cleanup(task, engine):
    engine.release.set()
    if not task.done():
        task.cancel()
    await asyncio.gather(task,return_exceptions=True)


def audit(sessions, claim):
    with sessions() as session:
        row=session.get(SupportRunAttempt,(claim.run_id,claim.attempt))
        return row.heartbeat_at,row.started_at,row.lease_until,row.status


def assert_no_guard_tasks():
    assert not [t for t in asyncio.all_tasks() if not t.done() and t.get_name().startswith(("support-run-heartbeat:","support-lease-call:"))]


async def test_idle_work_renews_without_events_and_survives_original_expiry(session_factory,users):
    store,runtime,claim,created,_=prepare(session_factory,users)
    engine=IdleEngine()
    task=asyncio.create_task(runtime.execute(claim,engine,"检查任务"))
    try:
        assert await eventually(engine.entered.is_set)
        first=audit(session_factory,claim)
        assert await eventually(lambda:audit(session_factory,claim)[0]>first[0]), "idle work needs an independent heartbeat"
        await asyncio.sleep(1.05)
        assert not task.done(), "valid heartbeat must keep long idle work alive beyond initial lease"
        assert runtime.claim(claim.owner_id,claim.run_id) is None
        assert [e["type"] for e in store.events_after(claim.owner_id,claim.run_id)]==["run.queued","run.started"]
        engine.release.set()
        assert (await task).status=="completed"
        with session_factory() as session:
            run=session.get(SupportRun,claim.run_id)
            assert run.active_ms>=1000 and run.lease_token is None
        assert engine.closed.is_set()
        assert_no_guard_tasks()
    finally:
        await cleanup(task,engine)


@pytest.mark.parametrize("change",["cancel","expired","replacement","token"])
async def test_idle_work_stops_on_invalid_ownership_without_late_writes(session_factory,users,change):
    store,runtime,claim,_,_=prepare(session_factory,users)
    engine=IdleEngine()
    task=asyncio.create_task(runtime.execute(claim,engine,"检查任务"))
    try:
        assert await eventually(engine.entered.is_set)
        if change=="cancel":
            store.cancel(claim.owner_id,claim.run_id)
        elif change=="token":
            with session_factory.begin() as session:
                session.get(SupportRun,claim.run_id).lease_token=uuid4().hex
        else:
            expire_run(session_factory,claim.run_id)
            if change=="replacement":
                assert runtime.claim(claim.owner_id,claim.run_id).attempt==2
        before=store.events_after(claim.owner_id,claim.run_id)
        assert await eventually(task.done), "idle engine must stop when its lease is no longer valid"
        with pytest.raises(EventConflict):
            await task
        assert engine.closed.is_set() and not engine.release.is_set()
        assert store.events_after(claim.owner_id,claim.run_id)==before
        assert_no_guard_tasks()
    finally:
        await cleanup(task,engine)


async def test_revoked_scope_stops_idle_work_and_saves_safe_failure(session_factory,users):
    store,runtime,claim,_,holder=prepare(session_factory,users,environment=True)
    engine=IdleEngine()
    task=asyncio.create_task(runtime.execute(claim,engine,"检查任务"))
    try:
        assert await eventually(engine.entered.is_set)
        holder["catalog"]=EnvironmentCatalog()
        assert await eventually(task.done), "scope revocation must be checked without a new tool call"
        with pytest.raises(RuntimeError) as caught:
            await task
        assert caught.value.code=="authorization_revoked"
        assert store.events_after(claim.owner_id,claim.run_id)[-1]["payload"]["code"]=="authorization_revoked"
        assert engine.closed.is_set()
        assert_no_guard_tasks()
    finally:
        await cleanup(task,engine)


@pytest.mark.parametrize("failure",["renew","probe"])
async def test_heartbeat_system_failure_stops_work_without_private_details(session_factory,users,monkeypatch,failure):
    store,runtime,claim,_,_=prepare(session_factory,users)
    engine=IdleEngine()
    task=asyncio.create_task(runtime.execute(claim,engine,"检查任务"))
    try:
        assert await eventually(engine.entered.is_set)
        def fail(*args,**kwargs):
            raise OSError("private-endpoint-key-do-not-expose")
        monkeypatch.setattr(runtime if failure=="renew" else runtime.events,
            "renew" if failure=="renew" else "verify_active_attempt",fail)
        assert await eventually(task.done), "heartbeat storage failure must stop the provider wait"
        with pytest.raises(RuntimeError) as caught:
            await task
        expected="lease_heartbeat_unavailable" if failure=="renew" else "stream_state_unavailable"
        assert caught.value.code==expected
        rows=store.events_after(claim.owner_id,claim.run_id)
        assert rows[-1]["type"]=="run.failed" and rows[-1]["payload"]["code"]==expected
        assert "private-endpoint" not in json.dumps(rows)
        assert engine.closed.is_set()
        assert_no_guard_tasks()
    finally:
        await cleanup(task,engine)


async def test_swallowed_internal_cancellation_cannot_publish_success(session_factory,users):
    store,runtime,claim,_,_=prepare(session_factory,users)
    engine=IdleEngine(swallow=True)
    task=asyncio.create_task(runtime.execute(claim,engine,"检查任务"))
    try:
        assert await eventually(engine.entered.is_set)
        store.cancel(claim.owner_id,claim.run_id)
        assert await eventually(task.done)
        with pytest.raises(EventConflict):
            await task
        assert [row["type"] for row in store.events_after(claim.owner_id,claim.run_id)][-1]=="run.cancelled"
        assert_no_guard_tasks()
    finally:
        await cleanup(task,engine)


async def test_external_cancel_is_preserved_and_cleans_background_tasks(session_factory,users):
    store,runtime,claim,_,_=prepare(session_factory,users)
    engine=IdleEngine()
    task=asyncio.create_task(runtime.execute(claim,engine,"检查任务"))
    try:
        assert await eventually(engine.entered.is_set)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert engine.closed.is_set()
        assert [row["type"] for row in store.events_after(claim.owner_id,claim.run_id)]==["run.queued","run.started"]
        assert_no_guard_tasks()
    finally:
        await cleanup(task,engine)


@pytest.mark.parametrize("token",[None,"wrong-worker"])
async def test_invalid_claim_is_rejected_before_engine_starts(session_factory,users,token):
    _,runtime,claim,_,_=prepare(session_factory,users)
    engine=IdleEngine()
    task=asyncio.create_task(runtime.execute(replace(claim,lease_token=token),engine,"检查任务"))
    try:
        assert await eventually(task.done), "claim must be checked before entering the engine"
        with pytest.raises(EventConflict):
            await task
        assert not engine.entered.is_set()
        assert_no_guard_tasks()
    finally:
        await cleanup(task,engine)


@pytest.mark.parametrize("key,value",[("heartbeat_seconds",v) for v in [0,-1,True,float("nan"),float("inf"),60]]+
    [("poll_seconds",v) for v in [0,-1,True,float("nan"),float("inf")]])
def test_guard_intervals_require_finite_positive_values_and_room_before_expiry(session_factory,key,value):
    with pytest.raises(ValueError):
        SupportRunRuntime(session_factory,**{key:value})


@pytest.mark.parametrize("cancel_count",[1,2])
async def test_cancellation_waits_for_inflight_renewal_and_leaves_no_thread_task(session_factory,users,monkeypatch,cancel_count):
    _,runtime,claim,_,_=prepare(session_factory,users)
    entered,released,finished=Event(),Event(),Event()
    renew=runtime.renew
    def blocked(*args,**kwargs):
        entered.set()
        try:
            assert released.wait(2), "fixture renewal must be released"
            return renew(*args,**kwargs)
        finally:
            finished.set()
    monkeypatch.setattr(runtime,"renew",blocked)
    engine=IdleEngine()
    task=asyncio.create_task(runtime.execute(claim,engine,"检查任务"))
    try:
        assert await eventually(entered.is_set)
        task.cancel()
        await asyncio.sleep(0.03)
        if cancel_count==2:
            task.cancel()
            await asyncio.sleep(0.03)
        assert not task.done() and not finished.is_set(), "execution must await the issued database operation"
        released.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert finished.is_set() and engine.closed.is_set()
        assert_no_guard_tasks()
    finally:
        released.set()
        await cleanup(task,engine)


async def test_heartbeat_failure_persistence_does_not_block_event_loop_behind_run_lock(session_factory,users,monkeypatch):
    _,runtime,claim,_,_=prepare(session_factory,users)
    engine=IdleEngine()
    task=asyncio.create_task(runtime.execute(claim,engine,"检查任务"))
    ready,released=Event(),Event()
    errors=[]
    def lock_run():
        try:
            with session_factory.begin() as session:
                session.scalar(select(SupportRun).where(SupportRun.id==claim.run_id).with_for_update())
                ready.set()
                released.wait(1.5)
        except BaseException as exc:
            errors.append(type(exc).__name__)
    locker=Thread(target=lock_run,daemon=True)
    try:
        assert await eventually(engine.entered.is_set)
        locker.start()
        assert await eventually(ready.is_set) and not errors, "fixture row lock must be held"
        def fail(*args,**kwargs):
            raise OSError("fixture private heartbeat failure")
        monkeypatch.setattr(runtime,"renew",fail)
        started=time.monotonic()
        await asyncio.sleep(0.15)
        assert time.monotonic()-started<0.6, "safe failure persistence must not block the event loop waiting for a DB lock"
        released.set()
        assert await eventually(task.done)
        with pytest.raises(RuntimeError) as caught:
            await task
        assert caught.value.code=="lease_heartbeat_unavailable"
        assert_no_guard_tasks()
    finally:
        released.set()
        await cleanup(task,engine)
        if locker.ident is not None:
            locker.join(2)
            assert not locker.is_alive() and not errors


async def test_real_renewal_lock_timeout_is_bounded_and_transaction_local(session_factory,users):
    _,runtime,claim,_,_=prepare(session_factory,users)
    with session_factory() as session:
        baseline=tuple(session.scalar(text(f"SHOW {name}")) for name in ["statement_timeout","lock_timeout"])
    with session_factory.begin() as session:
        session.scalar(select(SupportRun).where(SupportRun.id==claim.run_id).with_for_update())
        started=time.monotonic()
        with pytest.raises(DBAPIError):
            await asyncio.to_thread(runtime.renew,claim,timeout_ms=50)
        assert time.monotonic()-started<1
    with session_factory() as session:
        assert tuple(session.scalar(text(f"SHOW {name}")) for name in ["statement_timeout","lock_timeout"])==baseline
        assert session.get(SupportRun,claim.run_id).active_ms==0


async def test_cancel_signal_ends_owned_run_without_waiting_for_another_event(session_factory,users):
    store,runtime,claim,_,_=prepare(session_factory,users)
    signal=asyncio.Event()
    engine=IdleEngine()
    task=asyncio.create_task(runtime.execute(claim,engine,"检查任务",cancel_event=signal))
    try:
        assert await eventually(engine.entered.is_set)
        signal.set()
        assert await eventually(task.done)
        with pytest.raises(EventConflict):
            await task
        assert store.events_after(claim.owner_id,claim.run_id)[-1]["type"]=="run.cancelled"
        assert engine.closed.is_set()
        assert_no_guard_tasks()
    finally:
        await cleanup(task,engine)


async def test_heartbeat_failure_keeps_safe_error_when_failure_save_also_unavailable(session_factory,users,monkeypatch):
    store,runtime,claim,_,_=prepare(session_factory,users)
    engine=IdleEngine()
    task=asyncio.create_task(runtime.execute(claim,engine,"检查任务"))
    try:
        assert await eventually(engine.entered.is_set)
        def fail(*args,**kwargs):
            raise OSError("private-unavailable-database")
        monkeypatch.setattr(runtime,"renew",fail)
        monkeypatch.setattr(runtime.events,"append_event",fail)
        assert await eventually(task.done)
        with pytest.raises(RuntimeError) as caught:
            await task
        assert caught.value.code=="lease_heartbeat_unavailable" and "private-" not in str(caught.value)
        assert store.events_after(claim.owner_id,claim.run_id)[-1]["type"]=="run.started"
        assert_no_guard_tasks()
    finally:
        await cleanup(task,engine)


async def test_engine_failure_closes_lease_and_cleans_supervision(session_factory,users):
    store,runtime,claim,_,_=prepare(session_factory,users)
    class FailedEngine(IdleEngine):
        async def run(self,*args,**kwargs):
            try:
                await asyncio.sleep(0.08)
                raise ValueError("fixture engine failure")
            finally:
                self.closed.set()
    engine=FailedEngine()
    with pytest.raises(ValueError,match="fixture engine failure"):
        await runtime.execute(claim,engine,"检查任务")
    assert engine.closed.is_set()
    assert store.events_after(claim.owner_id,claim.run_id)[-1]["type"]=="run.failed"
    assert_no_guard_tasks()


def test_production_heartbeat_defaults_remain_fifteen_and_sixty_seconds(session_factory):
    runtime=SupportRunRuntime(session_factory)
    assert (runtime.heartbeat_seconds,runtime.lease_seconds,runtime.poll_seconds)==(15,60,0.2)


async def test_local_cancel_signal_cannot_cancel_replacement_after_probe_race(session_factory,users,monkeypatch):
    store,runtime,claim,_,_=prepare(session_factory,users)
    verify=runtime.events.verify_active_attempt
    replacement=[]
    def replace_after_probe(*args,**kwargs):
        verify(*args,**kwargs)
        expire_run(session_factory,claim.run_id)
        replacement.append(runtime.claim(claim.owner_id,claim.run_id))
    monkeypatch.setattr(runtime.events,"verify_active_attempt",replace_after_probe)
    signal=asyncio.Event()
    signal.set()
    engine=IdleEngine()
    with pytest.raises(EventConflict):
        await runtime.execute(claim,engine,"检查任务",cancel_event=signal)
    assert len(replacement)==1 and replacement[0].attempt==2
    with session_factory() as session:
        run=session.get(SupportRun,claim.run_id)
        assert run.status=="running" and run.lease_token==replacement[0].lease_token
    assert store.events_after(claim.owner_id,claim.run_id)[-1]["type"]=="run.started"
    assert not engine.entered.is_set()
    assert_no_guard_tasks()
