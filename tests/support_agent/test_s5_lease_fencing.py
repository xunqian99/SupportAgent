"""B05-C2 / TC-S5-02/04/05/06/07: explicit, expiring worker ownership.

Actual research_test transactions and official checkpoint saver. MCP network
effects are forbidden until the local ownership boundary has accepted a claim.
"""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta
from threading import Event
from uuid import uuid4

import pytest
from sqlalchemy import event, func, select

from techresearch.config import Settings
from techresearch.storage import (
    SupportGraphOperation,
    SupportMessage,
    SupportRun,
    SupportRunAttempt,
    SupportRunEvent,
)
from techresearch.support.checkpoints import SupportGraphJournal, SupportGraphSaver
from techresearch.support.context import EnvironmentCatalog
from techresearch.support.events import EventConflict, SupportEventStore
from techresearch.support.mcp_client import ScopedDiagnosticTools
from techresearch.support.runtime import SupportRunRuntime

from .recovery_fixture import expire_run
from .test_s4_graph_persistence import checkpoint


@pytest.fixture
def leased(session_factory, users):
    owner, other = users
    config = Settings(_env_file=None, support_environments=[{
        "id": "demo", "title": "演示", "owner_ids": [owner], "service_ids": ["worker"],
    }], support_mcp_connections=[{
        "environment_id": "demo", "url": "http://diagnostic.test/mcp", "token": "fixture-read-only-secret",
    }])
    catalog = EnvironmentCatalog(config.support_environments)
    store = SupportEventStore(session_factory, catalog=catalog)
    context = {"environment_id": "demo", "service_id": "worker"}
    created = store.append_user_message(owner, "租约边界", "检查任务", uuid4().hex,
        context_patch=context, expected_context_revision=0)
    runtime = SupportRunRuntime(session_factory, catalog=catalog)
    claim = runtime.claim(owner, created["run_id"])
    draft = store.ensure_assistant_message(owner, claim.run_id, expected_attempt=claim.attempt, lease_token=claim.lease_token)
    store.append_message_delta(owner, claim.run_id, draft["id"], "已保存正文", expected_attempt=claim.attempt, lease_token=claim.lease_token)
    return {"sessions":session_factory, "owner":owner, "other":other, "store":store, "runtime":runtime,
        "claim":claim, "draft":draft, "created":created, "config":config, "context":context}


def state(case):
    with case["sessions"]() as session:
        run_id = case["claim"].run_id
        result = {}
        for model, key in [(SupportRun,"id"),(SupportRunAttempt,"run_id"),(SupportMessage,"run_id"),
            (SupportRunEvent,"run_id"),(SupportGraphOperation,"run_id")]:
            rows = list(session.scalars(select(model).where(getattr(model,key)==run_id)))
            result[model.__tablename__] = sorted(
                [{c.name:getattr(row,c.name) for c in model.__table__.columns} for row in rows], key=repr)
        return result


def invalid_claim(case, invalid):
    claim = case["claim"]
    if invalid == "missing":
        return replace(claim, lease_token=None)
    if invalid == "wrong":
        return replace(claim, lease_token="different-worker")
    expire_run(case["sessions"], claim.run_id)
    if invalid == "stale":
        assert case["runtime"].claim(claim.owner_id, claim.run_id).attempt == 2
    return claim


def write(case, kind, claim):
    store, draft = case["store"], case["draft"]
    kwargs = {"expected_attempt":claim.attempt, "lease_token":claim.lease_token}
    if kind == "event":
        return store.append_event(claim.owner_id, claim.run_id, "tool.completed", {"result":"late"}, **kwargs)
    if kind == "ensure":
        return store.ensure_assistant_message(claim.owner_id, claim.run_id, **kwargs)
    if kind == "delta":
        return store.append_message_delta(claim.owner_id, claim.run_id, draft["id"], "迟到正文", **kwargs)
    if kind == "message_final":
        return store.finalize_message(claim.owner_id, claim.run_id, draft["id"], "迟到全文", status="completed", **kwargs)
    if kind == "run_final":
        return store.finish_run(claim.owner_id, claim.run_id, "completed", "迟到结果", {}, message_id=draft["id"], **kwargs)
    return store.verify_active_attempt(claim.owner_id, claim.run_id, claim.attempt, claim.lease_token)


@pytest.mark.parametrize("kind", ["event","ensure","delta","message_final","run_final","stream_check"])
@pytest.mark.parametrize("invalid", ["missing","wrong","expired","stale"])
def test_every_message_and_event_boundary_rejects_invalid_claim_without_writes(leased, kind, invalid):
    claim = invalid_claim(leased, invalid)
    before = state(leased)
    with pytest.raises(EventConflict):
        write(leased, kind, claim)
    assert state(leased) == before


@pytest.mark.parametrize("operation", ["load","commit"])
@pytest.mark.parametrize("invalid", ["missing","wrong","expired","stale"])
def test_graph_journal_rejects_invalid_claim_on_reads_and_commits(leased, operation, invalid):
    claim = invalid_claim(leased, invalid)
    before = state(leased)
    journal = SupportGraphJournal(leased["sessions"], claim)
    with pytest.raises(EventConflict):
        if operation == "load":
            journal.load("observation:late", {"tool":"get_worker_status"})
        else:
            journal.commit("observation:late", {"tool":"get_worker_status"}, {"answer":"late"}, [("observation.recorded", {"id":"late"})])
    assert state(leased) == before


@pytest.mark.parametrize("operation", ["prepare","get","put","pending"])
@pytest.mark.parametrize("invalid", ["missing","wrong","expired","stale"])
def test_official_checkpoint_boundaries_reject_invalid_claim_atomically(leased, operation, invalid):
    with SupportGraphSaver(leased["sessions"], leased["claim"]) as seed:
        first = checkpoint()
        config = seed.put(seed.config, first, {"source":"input","step":0}, first["channel_versions"])
    claim = invalid_claim(leased, invalid)
    before = state(leased)
    with SupportGraphSaver(leased["sessions"], claim) as saver:
        raw_before = {table:list(saver.conn.execute(f"SELECT * FROM {table} WHERE thread_id=%s", (saver.thread_id,)))
            for table in ["checkpoints","checkpoint_blobs","checkpoint_writes"]}
        with pytest.raises(EventConflict):
            if operation == "prepare":
                saver._prepare()
            elif operation == "get":
                saver.get_tuple(config)
            elif operation == "put":
                new = checkpoint()
                saver.put(config, new, {"source":"loop","step":1}, new["channel_versions"])
            else:
                saver.put_writes(config, [("question","迟到状态")], "late-task")
        assert {table:list(saver.conn.execute(f"SELECT * FROM {table} WHERE thread_id=%s", (saver.thread_id,)))
            for table in raw_before} == raw_before
    assert state(leased) == before


@pytest.mark.parametrize("invalid", ["missing","wrong","expired","stale"])
def test_mcp_rejects_invalid_claim_before_any_connection(leased, invalid):
    claim = invalid_claim(leased, invalid)
    tools = ScopedDiagnosticTools(leased["sessions"], claim, leased["context"], settings_loader=lambda:leased["config"])
    before = state(leased)
    with pytest.raises(EventConflict):
        tools._before_attempt({"environment_id":"demo"})
    assert state(leased) == before


@pytest.mark.parametrize("status", ["completed","partial","awaiting_input","failed","timed_out","cancelled"])
def test_worker_terminal_state_closes_audit_and_charges_known_interval(leased, status):
    claim, store = leased["claim"], leased["store"]
    with leased["sessions"]() as session:
        started = session.get(SupportRun,claim.run_id).first_started_at
    store.clock = lambda:started + timedelta(seconds=15)
    kwargs = {"expected_attempt":claim.attempt,"lease_token":claim.lease_token}
    if status in {"completed","partial","awaiting_input"}:
        store.finish_run(claim.owner_id,claim.run_id,status,"完整结果",{}, **kwargs)
    else:
        store.append_event(claim.owner_id,claim.run_id,f"run.{status}",{}, **kwargs)
    with leased["sessions"]() as session:
        run = session.get(SupportRun,claim.run_id)
        audit = session.get(SupportRunAttempt,(claim.run_id,1))
        assert run.status == audit.status == status
        assert run.lease_token is run.lease_until is None
        assert run.active_ms == audit.active_ms == 15000
        assert audit.ended_at == started+timedelta(seconds=15)
        assert audit.heartbeat_at == started


def test_message_finalization_keeps_execution_lease_until_run_finishes(leased):
    write(leased,"message_final",leased["claim"])
    with leased["sessions"]() as session:
        run = session.get(SupportRun,leased["claim"].run_id)
        assert run.status == "running" and run.lease_token == leased["claim"].lease_token
        assert session.get(SupportRunAttempt,(run.id,1)).ended_at is None


@pytest.mark.parametrize("condition", ["live","expired","unknown"])
def test_owner_cancel_closes_lease_once_even_without_live_worker(leased, condition):
    claim, store = leased["claim"], leased["store"]
    if condition == "expired":
        expire_run(leased["sessions"],claim.run_id)
    elif condition == "unknown":
        with leased["sessions"].begin() as session:
            session.get(SupportRun,claim.run_id).budget_state = "legacy_unknown"
            session.delete(session.get(SupportRunAttempt,(claim.run_id,1)))
    store.cancel(claim.owner_id,claim.run_id)
    with leased["sessions"]() as session:
        run = session.get(SupportRun,claim.run_id)
        audit = session.get(SupportRunAttempt,(claim.run_id,1))
        assert run.status == "cancelled" and run.lease_token is run.lease_until is None
        if condition == "unknown":
            assert run.budget_state == "legacy_unknown" and audit is None
        else:
            assert audit.status == "cancelled" and audit.ended_at is not None
            if condition == "expired":
                assert run.active_ms == audit.active_ms == 60000
                assert audit.ended_at == audit.lease_until
    before = state(leased)
    store.cancel(claim.owner_id,claim.run_id)
    assert state(leased) == before


def test_terminal_insert_failure_rolls_back_closing_lease_and_draft(leased):
    before = state(leased)
    def reject(_mapper,_connection,target):
        if target.run_id == leased["claim"].run_id and target.type == "run.cancelled":
            raise RuntimeError("fixture terminal failure")
    event.listen(SupportRunEvent,"before_insert",reject)
    try:
        with pytest.raises(RuntimeError,match="fixture terminal failure"):
            leased["store"].cancel(leased["owner"],leased["claim"].run_id)
    finally:
        event.remove(SupportRunEvent,"before_insert",reject)
    assert state(leased) == before


@pytest.mark.parametrize("message", ["old_attempt","completed_explicit","completed_implicit"])
def test_finish_cannot_publish_old_attempt_or_rewrite_completed_message(leased, message):
    claim = leased["claim"]
    if message == "old_attempt":
        expire_run(leased["sessions"],claim.run_id)
        claim = leased["runtime"].claim(claim.owner_id,claim.run_id)
    else:
        write(leased,"message_final",claim)
    before = state(leased)
    with pytest.raises(EventConflict,match="助手消息"):
        leased["store"].finish_run(claim.owner_id,claim.run_id,"completed","不能覆盖的结果",{},
            expected_attempt=claim.attempt,lease_token=claim.lease_token,
            message_id=None if message == "completed_implicit" else leased["draft"]["id"])
    assert state(leased) == before


def test_claim_unknown_history_closes_existing_audit_without_fabricated_time(leased):
    from techresearch.support.runtime import RuntimeConflict

    claim = leased["claim"]
    with leased["sessions"].begin() as session:
        session.get(SupportRun,claim.run_id).budget_state = "legacy_unknown"
    before = state(leased)["support_run_attempts"][0]
    with pytest.raises(RuntimeConflict,match="历史"):
        leased["runtime"].claim(claim.owner_id,claim.run_id)
    with leased["sessions"]() as session:
        run = session.get(SupportRun,claim.run_id)
        audit = session.get(SupportRunAttempt,(claim.run_id,1))
        assert run.status == audit.status == "failed"
        assert run.budget_state == "legacy_unknown" and run.lease_token is run.lease_until is None
        assert audit.ended_at is None and audit.active_ms == run.active_ms == 0
        assert audit.started_at == before["started_at"] and audit.heartbeat_at == before["heartbeat_at"]


def test_owner_cancel_of_inconsistent_audit_does_not_invent_usage_or_end_time(leased):
    claim = leased["claim"]
    with leased["sessions"].begin() as session:
        session.get(SupportRunAttempt,(claim.run_id,1)).lease_token = uuid4().hex
    leased["store"].cancel(claim.owner_id,claim.run_id)
    with leased["sessions"]() as session:
        run = session.get(SupportRun,claim.run_id)
        audit = session.get(SupportRunAttempt,(claim.run_id,1))
        assert run.status == audit.status == "cancelled" and run.budget_state == "legacy_unknown"
        assert audit.ended_at is None and audit.active_ms == run.active_ms == 0
        assert run.lease_token is run.lease_until is None


@pytest.mark.parametrize("attempt", [None,True,1.5])
def test_worker_cannot_omit_or_coerce_attempt_even_with_correct_token(leased, attempt):
    claim = leased["claim"]
    before = state(leased)
    with pytest.raises(EventConflict):
        leased["store"].append_event(claim.owner_id,claim.run_id,"decision",{},
            expected_attempt=attempt,lease_token=claim.lease_token)
    assert state(leased) == before


def test_cancelling_never_started_queue_does_not_fabricate_attempt_or_usage(leased):
    store, owner = leased["store"], leased["owner"]
    created = store.append_user_message(owner,"取消排队","排队问题",uuid4().hex)
    store.cancel(owner,created["run_id"])
    with leased["sessions"]() as session:
        run = session.get(SupportRun,created["run_id"])
        assert run.status == "cancelled" and run.first_started_at is None
        assert run.lease_token is run.lease_until is None
        assert run.active_ms == 0 and run.budget_state == "tracked"
        assert list(session.scalars(select(SupportRunAttempt).where(SupportRunAttempt.run_id==run.id))) == []


@pytest.mark.parametrize("operation", ["write","renew"])
def test_corrupt_persisted_token_is_rejected_without_raw_comparison_error(leased, operation):
    from techresearch.support.runtime import RuntimeConflict

    claim = leased["claim"]
    corrupt_token = "损坏凭证" + uuid4().hex
    with leased["sessions"].begin() as session:
        session.get(SupportRun,claim.run_id).lease_token = corrupt_token
        session.get(SupportRunAttempt,(claim.run_id,1)).lease_token = corrupt_token
    before = state(leased)
    with pytest.raises(EventConflict if operation == "write" else RuntimeConflict):
        write(leased,"event",claim) if operation == "write" else leased["runtime"].renew(claim)
    assert state(leased) == before


def test_writer_checks_database_time_after_waiting_for_run_lock(leased):
    claim, entered = leased["claim"], Event()

    def delayed_write():
        entered.set()
        return write(leased,"event",claim)

    with ThreadPoolExecutor(max_workers=1) as pool:
        with leased["sessions"].begin() as session:
            run = session.scalar(select(SupportRun).where(SupportRun.id==claim.run_id).with_for_update())
            audit = session.get(SupportRunAttempt,(claim.run_id,1))
            current = session.scalar(select(func.clock_timestamp()))
            run.lease_until = audit.lease_until = current + timedelta(milliseconds=150)
            future = pool.submit(delayed_write)
            assert entered.wait(2)
            assert not future.done(), "the writer must wait for the held row lock"
            # An actual short deadline expires while the transaction keeps its lock.
            Event().wait(0.25)
        before = state(leased)
        with pytest.raises(EventConflict,match="租约"):
            future.result(timeout=3)
    assert state(leased) == before


@pytest.mark.parametrize("result_status", ["completed","partial"])
def test_committed_compose_result_can_finish_after_takeover_without_rewriting_text(leased, result_status):
    old = leased["claim"]
    SupportGraphJournal(leased["sessions"],old).commit("compose.result:1", {"request_sha256":"a"*64}, {
        "message_id":leased["draft"]["id"],"content":"已保存正文","status":result_status,"gaps":[],
    }, [])
    expire_run(leased["sessions"],old.run_id)
    claim = leased["runtime"].claim(old.owner_id,old.run_id)
    leased["store"].finish_run(claim.owner_id,claim.run_id,result_status,"已保存正文",{"steps":1},
        expected_attempt=claim.attempt,lease_token=claim.lease_token,message_id=leased["draft"]["id"])
    messages = [row for row in state(leased)["support_messages"] if row["role"]=="assistant"]
    assert len(messages)==1 and messages[0]["id"]==leased["draft"]["id"]
    assert messages[0]["content"]=="已保存正文" and messages[0]["status"]==result_status


@pytest.mark.parametrize("corruption", ["text","message_id","attempt","streaming","published"])
def test_old_compose_record_cannot_authorize_modified_or_unfinished_result(leased, corruption):
    old = leased["claim"]
    if corruption == "published":
        leased["store"].finalize_message(old.owner_id,old.run_id,leased["draft"]["id"],"已保存正文",
            status="completed",expected_attempt=old.attempt,lease_token=old.lease_token)
    SupportGraphJournal(leased["sessions"],old).commit("compose.result:1", {"request_sha256":"a"*64}, {
        "message_id":uuid4().hex if corruption=="message_id" else leased["draft"]["id"],
        "content":"已保存正文","status":"streaming" if corruption=="streaming" else "completed","gaps":[],
    }, [])
    expire_run(leased["sessions"],old.run_id)
    claim = leased["runtime"].claim(old.owner_id,old.run_id)
    if corruption == "attempt":
        with leased["sessions"].begin() as session:
            session.get(SupportGraphOperation,(old.run_id,"compose.result:1")).attempt = claim.attempt
    before = state(leased)
    with pytest.raises(EventConflict,match="助手消息"):
        leased["store"].finish_run(claim.owner_id,claim.run_id,"completed","篡改正文" if corruption=="text" else "已保存正文",{"steps":1},
            expected_attempt=claim.attempt,lease_token=claim.lease_token,message_id=leased["draft"]["id"])
    assert state(leased)==before
