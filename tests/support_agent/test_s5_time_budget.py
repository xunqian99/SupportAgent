"""B05-D1 / TC-S5-02/05/06/07: cumulative time, never per-attempt reset."""

import asyncio
import time
from dataclasses import replace
from uuid import uuid4

import pytest
from sqlalchemy import event

from techresearch.storage import SupportRun, SupportRunAttempt, SupportRunEvent
from techresearch.support.agent import ReActResult
from techresearch.support.events import EventConflict, SupportEventStore
from techresearch.support.reports import SupportReportService
from techresearch.support.runtime import SupportRunRuntime

from .test_s5_heartbeat import IdleEngine, cleanup, eventually
from .test_s5_leases import Clock, saved


def prepare(sessions, users):
    owner,_=users
    store=SupportEventStore(sessions)
    created=store.append_user_message(owner,"累计时间预算","检查任务",uuid4().hex)
    runtime=SupportRunRuntime(sessions)
    claim=runtime.claim(owner,created["run_id"])
    with sessions() as session:
        clock=Clock(session.get(SupportRun,claim.run_id).first_started_at)
    runtime.clock=store.clock=clock
    draft=store.ensure_assistant_message(owner,claim.run_id,expected_attempt=1,lease_token=claim.lease_token)
    store.append_message_delta(owner,claim.run_id,draft["id"],"已提交正文",expected_attempt=1,lease_token=claim.lease_token)
    return store,runtime,claim,clock,created


def set_boundary(sessions, claim, clock, kind, offset=0):
    with sessions.begin() as session:
        run=session.get(SupportRun,claim.run_id)
        audit=session.get(SupportRunAttempt,(claim.run_id,claim.attempt))
        if kind=="active":
            run.active_ms=audit.active_ms=900
            run.max_active_ms=1000
        else:
            run.max_wall_ms=100
    clock.advance(0.1+offset)


@pytest.mark.parametrize("kind,offset,exhausted",[("active",-.001,False),("active",0,True),("active",.001,True),
    ("wall",-.000001,False),("wall",0,True),("wall",.000001,True)])
def test_time_boundary_preserves_partial_and_commits_before_raising(session_factory,users,kind,offset,exhausted):
    store,runtime,claim,clock,created=prepare(session_factory,users)
    set_boundary(session_factory,claim,clock,kind,offset)
    before=saved(session_factory,claim.run_id)
    rows=store.events_after(claim.owner_id,claim.run_id)
    if not exhausted:
        assert runtime.enforce_time_budget(claim) is None
        assert saved(session_factory,claim.run_id)==before
        assert store.events_after(claim.owner_id,claim.run_id)==rows
        return
    with pytest.raises(RuntimeError) as caught:
        runtime.enforce_time_budget(claim)
    code=f"{kind}_budget_exceeded"
    assert caught.value.code==code
    run,attempts=saved(session_factory,claim.run_id)
    assert run["status"]==attempts[0]["status"]=="timed_out"
    assert run["lease_token"] is run["lease_until"] is None
    assert run["first_started_at"]==before[0]["first_started_at"]
    assert attempts[0]["ended_at"]==clock.instant
    assert run["active_ms"]==attempts[0]["active_ms"]
    tail=store.events_after(claim.owner_id,claim.run_id,len(rows))
    assert [row["type"] for row in tail]==["message.partial","run.timed_out"]
    assert tail[-1]["payload"]["code"]==code
    message=store.snapshot(claim.owner_id,created["conversation_id"])["messages"][-1]
    assert message["content"]=="已提交正文" and message["status"]=="partial" and message["citations"]==[]


@pytest.mark.parametrize("kind",["active","wall"])
def test_renewal_cannot_extend_exhausted_budget_and_failure_is_durable(session_factory,users,kind):
    store,runtime,claim,clock,_=prepare(session_factory,users)
    set_boundary(session_factory,claim,clock,kind)
    with pytest.raises(RuntimeError) as caught:
        runtime.renew(claim)
    assert caught.value.code==f"{kind}_budget_exceeded"
    run,attempts=saved(session_factory,claim.run_id)
    assert run["status"]=="timed_out" and len(attempts)==1
    assert store.events_after(claim.owner_id,claim.run_id)[-1]["type"]=="run.timed_out"


@pytest.mark.parametrize("expired",[False,True])
def test_claim_closes_exhausted_run_instead_of_creating_attempt(session_factory,users,expired):
    store,runtime,claim,clock,_=prepare(session_factory,users)
    with session_factory.begin() as session:
        session.get(SupportRun,claim.run_id).max_active_ms=60000 if expired else 100
    clock.advance(60 if expired else .1)
    assert runtime.claim(claim.owner_id,claim.run_id) is None
    run,attempts=saved(session_factory,claim.run_id)
    assert run["status"]=="timed_out" and run["attempt"]==1 and len(attempts)==1
    assert attempts[0]["status"]==("expired" if expired else "timed_out")
    assert run["active_ms"]==(60000 if expired else 100)
    assert store.events_after(claim.owner_id,claim.run_id)[-1]["payload"]["code"]=="active_budget_exceeded"


def test_takeover_retains_usage_and_does_not_charge_expired_interval_twice(session_factory,users):
    _,runtime,claim,clock,_=prepare(session_factory,users)
    with session_factory.begin() as session:
        run=session.get(SupportRun,claim.run_id)
        run.max_active_ms=100000
        run.decision_calls,run.tool_calls=3,7
    clock.advance(61)
    second=runtime.claim(claim.owner_id,claim.run_id)
    assert second.attempt==2
    assert runtime.enforce_time_budget(second) is None
    assert saved(session_factory,claim.run_id)[0]["active_ms"]==60000
    clock.advance(40)
    with pytest.raises(RuntimeError) as caught:
        runtime.enforce_time_budget(second)
    assert caught.value.code=="active_budget_exceeded"
    run,attempts=saved(session_factory,claim.run_id)
    assert run["active_ms"]==100000 and [row["active_ms"] for row in attempts]==[60000,40000]
    assert (run["decision_calls"],run["tool_calls"],run["max_active_ms"])==(3,7,100000)


def test_wall_budget_includes_unowned_gap_after_expiry_without_inventing_active_time(session_factory,users):
    _,runtime,claim,clock,_=prepare(session_factory,users)
    with session_factory.begin() as session:
        session.get(SupportRun,claim.run_id).max_wall_ms=100000
    clock.advance(100)
    assert runtime.claim(claim.owner_id,claim.run_id) is None
    run,attempts=saved(session_factory,claim.run_id)
    assert run["status"]=="timed_out" and run["active_ms"]==60000
    assert len(attempts)==1 and attempts[0]["status"]=="expired"


@pytest.mark.parametrize("invalid",["owner","token","expired","unknown"])
def test_budget_entry_rejects_invalid_claim_without_any_side_effect(session_factory,users,invalid):
    store,runtime,claim,clock,_=prepare(session_factory,users)
    attempted=claim
    if invalid=="owner":
        attempted=replace(claim,owner_id=users[1])
    elif invalid=="token":
        attempted=replace(claim,lease_token=None)
    elif invalid=="expired":
        clock.advance(60)
    else:
        with session_factory.begin() as session:
            session.get(SupportRun,claim.run_id).budget_state="legacy_unknown"
    before=saved(session_factory,claim.run_id)
    rows=store.events_after(claim.owner_id,claim.run_id)
    with pytest.raises(EventConflict):
        runtime.enforce_time_budget(attempted)
    assert saved(session_factory,claim.run_id)==before
    assert store.events_after(claim.owner_id,claim.run_id)==rows


@pytest.mark.parametrize("kind",["active","wall"])
def test_budget_terminal_insert_failure_rolls_back_message_audit_and_usage(session_factory,users,kind):
    store,runtime,claim,clock,created=prepare(session_factory,users)
    set_boundary(session_factory,claim,clock,kind)
    before=saved(session_factory,claim.run_id)
    snapshot=store.snapshot(claim.owner_id,created["conversation_id"])
    rows=store.events_after(claim.owner_id,claim.run_id)
    def fail(_mapper,_connection,target):
        if target.run_id==claim.run_id and target.type=="run.timed_out":
            raise OSError("fixture time-budget terminal failed")
    event.listen(SupportRunEvent,"before_insert",fail)
    try:
        with pytest.raises(OSError,match="time-budget terminal failed"):
            runtime.enforce_time_budget(claim)
    finally:
        event.remove(SupportRunEvent,"before_insert",fail)
    assert saved(session_factory,claim.run_id)==before
    assert store.snapshot(claim.owner_id,created["conversation_id"])==snapshot
    assert store.events_after(claim.owner_id,claim.run_id)==rows


def test_over_limit_fact_is_preserved_and_active_budget_has_priority(session_factory,users):
    _,runtime,claim,clock,_=prepare(session_factory,users)
    with session_factory.begin() as session:
        run=session.get(SupportRun,claim.run_id)
        run.active_ms=session.get(SupportRunAttempt,(claim.run_id,1)).active_ms=2147483649
        run.max_wall_ms=1
    clock.advance(.001)
    with pytest.raises(RuntimeError) as caught:
        runtime.enforce_time_budget(claim)
    assert caught.value.code=="active_budget_exceeded"
    assert saved(session_factory,claim.run_id)[0]["active_ms"]==2147483650


async def test_guard_stops_idle_work_on_real_short_time_budget_and_preserves_draft(session_factory,users):
    owner,_=users
    store=SupportEventStore(session_factory)
    created=store.append_user_message(owner,"实际时间预算","检查任务",uuid4().hex)
    runtime=SupportRunRuntime(session_factory,lease_seconds=1,heartbeat_seconds=.05,poll_seconds=.02)
    claim=runtime.claim(owner,created["run_id"])
    draft=store.ensure_assistant_message(owner,claim.run_id,expected_attempt=1,lease_token=claim.lease_token)
    store.append_message_delta(owner,claim.run_id,draft["id"],"已有正文",expected_attempt=1,lease_token=claim.lease_token)
    with session_factory.begin() as session:
        session.get(SupportRun,claim.run_id).max_active_ms=250
    engine=IdleEngine()
    task=asyncio.create_task(runtime.execute(claim,engine,"检查任务"))
    try:
        assert await eventually(engine.entered.is_set)
        assert await eventually(task.done,timeout=1), "time budget must stop a live, continuously renewed idle run"
        with pytest.raises(RuntimeError) as caught:
            await task
        assert caught.value.code=="active_budget_exceeded"
        assert engine.closed.is_set() and not engine.release.is_set()
        snapshot=store.snapshot(owner,created["conversation_id"])
        assert snapshot["runs"][0]["status"]=="timed_out"
        assert snapshot["messages"][-1]["content"]=="已有正文" and snapshot["messages"][-1]["status"]=="partial"
    finally:
        await cleanup(task,engine)


async def test_result_returned_after_blocking_work_is_checked_before_publishing(session_factory,users):
    owner,_=users
    store=SupportEventStore(session_factory)
    created=store.append_user_message(owner,"发布前预算","检查任务",uuid4().hex)
    runtime=SupportRunRuntime(session_factory,poll_seconds=5)
    claim=runtime.claim(owner,created["run_id"])
    with session_factory.begin() as session:
        session.get(SupportRun,claim.run_id).max_active_ms=100
    class BusyEngine:
        async def run(self,*args,**kwargs):
            time.sleep(.2)  # Intentional blocking test workload, not a performance benchmark.
            return ReActResult("completed",answer="不应发布的迟到结果",steps=1,tool_calls=0)
    with pytest.raises(RuntimeError) as caught:
        await runtime.execute(claim,BusyEngine(),"检查任务")
    assert caught.value.code=="active_budget_exceeded"
    rows=store.events_after(owner,claim.run_id)
    assert rows[-1]["type"]=="run.timed_out" and not any(row["type"]=="message.finalized" for row in rows)


@pytest.mark.parametrize("kind",["active","wall"])
def test_time_budget_reason_survives_snapshot_and_report_export(session_factory,users,kind):
    store,runtime,claim,clock,created=prepare(session_factory,users)
    set_boundary(session_factory,claim,clock,kind)
    with pytest.raises(RuntimeError):
        runtime.enforce_time_budget(claim)
    snapshot=store.snapshot(claim.owner_id,created["conversation_id"])
    failure=snapshot["runs"][0]["error"]
    assert failure["type"]=="RunBudgetExceeded" and failure["code"]==f"{kind}_budget_exceeded"
    assert "已保存阶段成果" in failure["message"]
    report=SupportReportService(session_factory).create(claim.owner_id,claim.run_id)
    assert report["data"]["error"]==failure
    assert failure["message"] in report["markdown"] and failure["message"] in report["html"]
    assert report["data"]["answer"]=="已提交正文"
