"""B05-A / TC-S5-02/05/06/07: abnormal termination preserves durable drafts.

Real PostgreSQL transactions and product API; no model or browser acceptance.
"""

import hashlib
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event

from techresearch.api import create_app
from techresearch.config import Settings
from techresearch.storage import SessionToken, SupportRunEvent, now
from techresearch.support.events import EventConflict, SupportEventStore
from techresearch.support.reports import SupportReportService
from techresearch.support.runtime import SupportRunRuntime

from .recovery_fixture import expire_run


def prepared(session_factory, users, text="已保存的回答🙂"):
    owner, _ = users
    store = SupportEventStore(session_factory)
    created = store.append_user_message(owner, "终态草稿", "检查任务", uuid4().hex)
    claim = SupportRunRuntime(session_factory).claim(owner, created["run_id"])
    draft = store.ensure_assistant_message(owner, claim.run_id, expected_attempt=claim.attempt, lease_token=claim.lease_token)
    # Retrieval candidates have not been validated as support for this draft.
    store.append_event(owner, claim.run_id, "retrieval.completed", {
        "query": "worker", "count": 1,
        "citations": [{"id": "D1", "chunk_id": "unvalidated-candidate", "quote": "候选正文"}],
    }, expected_attempt=claim.attempt, lease_token=claim.lease_token)
    if text:
        store.append_message_delta(owner, claim.run_id, draft["id"], text, expected_attempt=claim.attempt, lease_token=claim.lease_token)
    return store, owner, created, claim, draft


def terminate(store, claim, mode):
    if mode == "cancel":
        return store.cancel(claim.owner_id, claim.run_id)
    if mode == "finish_partial":
        return store.finish_run(
            claim.owner_id, claim.run_id, "partial", None,
            {"gaps": ["执行预算耗尽"]}, expected_attempt=claim.attempt, lease_token=claim.lease_token,
        )
    status = "cancelled" if mode == "append_cancel" else mode
    return store.append_event(
        claim.owner_id, claim.run_id, f"run.{status}",
        {"error": "FixtureFailure", "message": "测试失败原因"},
        expected_attempt=claim.attempt, lease_token=claim.lease_token,
    )


def target_status(mode):
    return {"cancel": "cancelled", "append_cancel": "cancelled", "finish_partial": "partial"}.get(mode, mode)


@pytest.mark.parametrize("mode", ["cancel", "append_cancel", "failed", "timed_out", "partial", "finish_partial"])
@pytest.mark.parametrize("text", ["", "已保存的回答🙂"])
def test_abnormal_terminal_atomically_marks_draft_partial_and_replays_before_run_end(
    session_factory, users, mode, text,
):
    """Saved text, including empty real drafts, must lose the generating label."""
    store, owner, created, claim, draft = prepared(session_factory, users, text)
    before = store.snapshot(owner, created["conversation_id"])
    cursor = before["runs"][0]["last_seq"]
    revision = before["messages"][-1]["revision"]

    terminate(store, claim, mode)

    snapshot = store.snapshot(owner, created["conversation_id"])
    message = snapshot["messages"][-1]
    assert message["status"] == "partial", "terminal runs cannot leave streaming drafts"
    assert message["id"] == draft["id"] and message["content"] == text
    assert message["revision"] == revision + 1 and message["citations"] == []
    assert snapshot["runs"][0]["status"] == target_status(mode)
    tail = store.events_after(owner, claim.run_id, cursor)
    assert [row["type"] for row in tail] == ["message.partial", f"run.{target_status(mode)}"]
    assert [row["seq"] for row in tail] == [cursor + 1, cursor + 2]
    assert tail[0]["payload"] == {
        "message_id": draft["id"], "text": text, "revision": revision + 1,
        "reason": target_status(mode), "citations": [],
    }
    assert all(row["attempt"] == claim.attempt for row in tail)
    report = SupportReportService(session_factory).create(owner, claim.run_id)
    assert report["data"]["answer"] == text
    assert report["data"]["citations"] == [], "unverified retrieval candidates are not final citations"
    with pytest.raises(EventConflict, match="已结束"):
        store.append_message_delta(owner, claim.run_id, draft["id"], "不能补写", expected_attempt=claim.attempt, lease_token=claim.lease_token)


@pytest.mark.parametrize("mode", ["cancel", "failed", "timed_out", "finish_partial"])
def test_terminal_event_insert_failure_rolls_back_message_revision_status_and_events(
    session_factory, users, mode,
):
    """A committed prefix survives; a failed terminal transaction is invisible."""
    store, owner, created, claim, _ = prepared(session_factory, users)
    before = store.snapshot(owner, created["conversation_id"])
    before_events = store.events_after(owner, claim.run_id)

    def reject_terminal(mapper, connection, target):
        if target.run_id == claim.run_id and target.type == f"run.{target_status(mode)}":
            raise OSError("injected terminal insert failure")

    event.listen(SupportRunEvent, "before_insert", reject_terminal)
    try:
        with pytest.raises(OSError, match="terminal insert"):
            terminate(store, claim, mode)
    finally:
        event.remove(SupportRunEvent, "before_insert", reject_terminal)

    assert store.snapshot(owner, created["conversation_id"]) == before
    assert store.events_after(owner, claim.run_id) == before_events


@pytest.mark.parametrize("mode", ["cancel", "failed", "timed_out", "finish_partial"])
def test_no_draft_is_not_replaced_with_an_invented_reply(session_factory, users, mode):
    owner, _ = users
    store = SupportEventStore(session_factory)
    created = store.append_user_message(owner, "无草稿", "测试", uuid4().hex)
    claim = SupportRunRuntime(session_factory).claim(owner, created["run_id"])
    terminate(store, claim, mode)
    snapshot = store.snapshot(owner, created["conversation_id"])
    assert [row["role"] for row in snapshot["messages"]] == ["user"]
    assert [row["type"] for row in store.events_after(owner, claim.run_id)] == [
        "run.queued", "run.started", f"run.{target_status(mode)}",
    ]


@pytest.mark.parametrize("mode", ["cancel", "failed"])
def test_other_owners_cannot_terminalize_a_draft(session_factory, users, mode):
    store, owner, created, claim, _ = prepared(session_factory, users)
    before = store.snapshot(owner, created["conversation_id"])
    from techresearch.support.runtime import SupportClaim

    foreign_claim = SupportClaim(users[1], claim.run_id, claim.attempt)
    with pytest.raises(EventConflict, match="不存在"):
        terminate(store, foreign_claim, mode)
    assert store.snapshot(owner, created["conversation_id"]) == before


def test_stale_attempt_cannot_mark_new_draft_partial_or_publish_failure(session_factory, users):
    store, owner, created, old, _ = prepared(session_factory, users)
    expire_run(session_factory, old.run_id)
    current = SupportRunRuntime(session_factory).claim(owner, old.run_id)
    assert current.attempt == 2
    draft = store.ensure_assistant_message(owner, current.run_id, expected_attempt=current.attempt, lease_token=current.lease_token)
    store.append_message_delta(owner, current.run_id, draft["id"], "新尝试正文", expected_attempt=current.attempt, lease_token=current.lease_token)
    before = store.snapshot(owner, created["conversation_id"])
    with pytest.raises(EventConflict, match="attempt"):
        terminate(store, old, "failed")
    assert store.snapshot(owner, created["conversation_id"]) == before

    terminate(store, current, "failed")
    after = store.snapshot(owner, created["conversation_id"])
    assert after["messages"][-2] == before["messages"][-2], "old partial remains unchanged"
    assert after["messages"][-1]["status"] == "partial"
    assert after["messages"][-1]["content"] == "新尝试正文"


def test_termination_preserves_already_published_message_and_other_runs(session_factory, users):
    store, owner, created, claim, draft = prepared(session_factory, users)
    published = store.finalize_message(
        owner, claim.run_id, draft["id"], "已经发布的正文", status="completed", expected_attempt=claim.attempt, lease_token=claim.lease_token,
    )
    _, _, other, _, _ = prepared(session_factory, (users[1], owner))
    other_snapshot = store.snapshot(users[1], other["conversation_id"])
    cursor = store.snapshot(owner, created["conversation_id"])["runs"][0]["last_seq"]

    terminate(store, claim, "failed")
    current = store.snapshot(owner, created["conversation_id"])["messages"][-1]
    assert {key: current[key] for key in published} == published
    assert [row["type"] for row in store.events_after(owner, claim.run_id, cursor)] == ["run.failed"]
    assert store.snapshot(users[1], other["conversation_id"]) == other_snapshot


def test_empty_replacement_draft_does_not_export_previous_attempt_answer(session_factory, users):
    """An empty current answer is meaningful; old partial text is not a fallback."""
    store, owner, created, first, _ = prepared(session_factory, users, "旧尝试的不完整回答")
    expire_run(session_factory, first.run_id)
    current = SupportRunRuntime(session_factory).claim(owner, first.run_id)
    draft = store.ensure_assistant_message(owner, current.run_id, expected_attempt=current.attempt, lease_token=current.lease_token)
    store.cancel(owner, current.run_id)

    snapshot = store.snapshot(owner, created["conversation_id"])
    assert snapshot["messages"][-1]["id"] == draft["id"]
    assert snapshot["messages"][-1]["content"] == ""
    assert snapshot["messages"][-1]["status"] == "partial"
    report = SupportReportService(session_factory).create(owner, current.run_id)
    assert report["data"]["answer"] == "", "do not export a superseded attempt as the current answer"
    assert "旧尝试的不完整回答" not in report["markdown"]
    assert "旧尝试的不完整回答" not in report["html"]
    assert "没有已保存的回答正文" in report["markdown"]


@pytest.mark.parametrize("compete", ["cancel", "failed"])
def test_concurrent_termination_has_one_partial_and_one_run_terminal(session_factory, users, compete):
    store, owner, created, claim, _ = prepared(session_factory, users)
    barrier = threading.Barrier(2)

    def invoke(mode):
        barrier.wait(timeout=3)
        try:
            terminate(store, claim, mode)
            return "accepted"
        except EventConflict:
            return "fenced"

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(invoke, "cancel")
        second = pool.submit(invoke, compete)
        outcomes = [first.result(timeout=5), second.result(timeout=5)]
    assert "accepted" in outcomes
    snapshot = store.snapshot(owner, created["conversation_id"])
    rows = store.events_after(owner, claim.run_id)
    assert snapshot["messages"][-1]["status"] == "partial"
    assert sum(row["type"] == "message.partial" for row in rows) == 1
    assert sum(row["type"] in {"run.cancelled", "run.failed"} for row in rows) == 1
    assert [row["seq"] for row in rows] == list(range(1, snapshot["runs"][0]["last_seq"] + 1))
    before = snapshot
    store.cancel(owner, claim.run_id)
    assert store.snapshot(owner, created["conversation_id"]) == before


@pytest.mark.asyncio
async def test_runtime_failure_after_saved_delta_terminalizes_only_committed_text(session_factory, users):
    store, owner, created, claim, _ = prepared(session_factory, users)

    class FailingEngine:
        async def run(self, *args, **kwargs):
            raise RuntimeError("fixture provider stopped")

    with pytest.raises(RuntimeError, match="provider stopped"):
        await SupportRunRuntime(session_factory).execute(claim, FailingEngine(), "检查任务")
    snapshot = store.snapshot(owner, created["conversation_id"])
    assert snapshot["runs"][0]["status"] == "failed"
    assert snapshot["messages"][-1]["status"] == "partial"
    assert snapshot["messages"][-1]["content"] == "已保存的回答🙂"
    assert snapshot["runs"][0]["error"]["message"] == "fixture provider stopped"


def test_cancel_api_snapshot_sse_and_report_agree_on_partial_draft(session_factory, users, tmp_path):
    store, owner, created, claim, draft = prepared(session_factory, users)
    cursor = store.snapshot(owner, created["conversation_id"])["runs"][0]["last_seq"]
    token = uuid4().hex
    with session_factory.begin() as session:
        session.add(SessionToken(
            user_id=owner, token_hash=hashlib.sha256(token.encode()).hexdigest(),
            expires_at=now() + timedelta(hours=1),
        ))
    app = create_app(Settings(data_dir=str(tmp_path)), session_factory)
    with TestClient(app, headers={"Authorization": "Bearer " + token}) as client:
        response = client.post(f"/api/v2/runs/{claim.run_id}/cancel")
        assert response.status_code == 200 and response.json()["status"] == "cancelled"
        replay = client.get(f"/api/v2/runs/{claim.run_id}/events?once=true", headers={"Last-Event-ID": str(cursor)})
        assert replay.status_code == 200
        rows = [json.loads(line[6:]) for line in replay.text.splitlines() if line.startswith("data: ")]
        assert [row["type"] for row in rows] == ["message.partial", "run.cancelled"]
        snapshot = client.get(f"/api/v2/conversations/{created['conversation_id']}/snapshot").json()
        assert snapshot["messages"][-1]["id"] == draft["id"]
        assert snapshot["messages"][-1]["status"] == "partial"
        report = client.post(f"/api/v2/runs/{claim.run_id}/reports", json={"operation_key": "cancel-export"})
        assert report.status_code == 201
        assert report.json()["data"]["answer"] == rows[0]["payload"]["text"] == snapshot["messages"][-1]["content"]
        assert report.json()["data"]["citations"] == []
        repeated = client.post(f"/api/v2/runs/{claim.run_id}/cancel")
        assert repeated.status_code == 200 and repeated.json() == response.json()
