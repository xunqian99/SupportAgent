"""S5 contracts: durable message/run events and reconnectable cursors."""

import pytest

from techresearch.storage import SupportRunEvent
from techresearch.support.events import EventConflict, SupportEventStore
from techresearch.support.runtime import SupportRunRuntime


@pytest.fixture
def store(session_factory):
    return SupportEventStore(session_factory)


def test_duplicate_client_message_is_idempotent_and_active_run_is_serialized(store, users):
    owner, _ = users
    first = store.append_user_message(owner, "诊断任务", "worker 为什么超时？", "client-1")
    repeated = store.append_user_message(owner, "诊断任务", "worker 为什么超时？", "client-1")
    assert repeated == first
    with pytest.raises(EventConflict, match="活动运行"):
        store.append_user_message(owner, "诊断任务", "换一个问题", "client-2")


def test_events_are_committed_in_run_order_and_snapshot_replays_after_cursor(store, session_factory, users):
    owner, _ = users
    created = store.append_user_message(owner, "诊断任务", "worker 为什么超时？", "client-2")
    run_id = created["run_id"]
    claim = SupportRunRuntime(store.sessions).claim(owner, run_id)
    first = store.append_event(owner, run_id, "message.delta", {"text": "worker"}, expected_attempt=claim.attempt, lease_token=claim.lease_token)
    second = store.append_event(owner, run_id, "message.finalized", {"text": "worker 可达"}, expected_attempt=claim.attempt, lease_token=claim.lease_token)
    assert (first["seq"], second["seq"]) == (3, 4)
    assert [event["seq"] for event in store.events_after(owner, run_id, 2)] == [3, 4]
    snapshot = store.snapshot(owner, created["conversation_id"])
    assert snapshot["runs"][0]["last_seq"] == 4
    with session_factory() as session:
        assert session.scalar(
            __import__("sqlalchemy").select(SupportRunEvent).where(SupportRunEvent.run_id == run_id)
        ) is not None


def test_cancel_is_persisted_and_rejects_late_stream_writes(store, users):
    owner, _ = users
    created = store.append_user_message(owner, "取消", "停止", "client-cancel")
    run_id = created["run_id"]
    cancelled = store.cancel(owner, run_id)
    assert cancelled["status"] == "cancelled"
    with pytest.raises(EventConflict, match="已结束"):
        store.append_event(owner, run_id, "message.delta", {"text": "late"})
    assert store.events_after(owner, run_id, 0)[-1]["type"] == "run.cancelled"


def test_snapshot_preserves_failure_reason_after_reload(store, users):
    owner, _ = users
    created = store.append_user_message(owner, "失败恢复", "检查配置", "client-failure-reload")
    claim = SupportRunRuntime(store.sessions).claim(owner, created["run_id"])
    store.append_event(
        owner,
        created["run_id"],
        "run.failed",
        {"error": "ProviderError", "message": "缺少 DASHSCOPE_API_KEY"},
        expected_attempt=claim.attempt, lease_token=claim.lease_token,
    )

    snapshot = store.snapshot(owner, created["conversation_id"])

    assert snapshot["runs"][0]["status"] == "failed"
    assert snapshot["runs"][0]["error"] == {
        "type": "ProviderError",
        "message": "缺少 DASHSCOPE_API_KEY",
    }


def test_v2_conversation_sse_replays_committed_events(session_factory, tmp_path):
    from uuid import uuid4

    from fastapi.testclient import TestClient

    from techresearch.api import create_app
    from techresearch.config import Settings

    app = create_app(Settings(data_dir=str(tmp_path)), session_factory)
    with TestClient(app) as client:
        registered = client.post(
            "/api/v1/auth/register",
            json={"username": uuid4().hex, "password": "stream-password-long"},
        )
        headers = {"Authorization": "Bearer " + registered.json()["token"]}
        conversation = client.post("/api/v2/conversations", headers=headers, json={"title": "诊断"})
        assert conversation.status_code == 201, conversation.text
        conversation_id = conversation.json()["id"]
        message = client.post(
            f"/api/v2/conversations/{conversation_id}/messages",
            headers=headers,
            json={"content": "worker 为什么超时？", "client_message_id": "api-client-1"},
        )
        assert message.status_code == 202, message.text
        run_id = message.json()["run_id"]
        stream = client.get(
            f"/api/v2/runs/{run_id}/events?once=true", headers=headers
        )
        assert stream.status_code == 200
        assert "event: run.queued" in stream.text
        snapshot = client.get(
            f"/api/v2/conversations/{conversation_id}/snapshot", headers=headers
        )
        assert snapshot.status_code == 200
        assert snapshot.json()["runs"][0]["last_seq"] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["completed", "partial", "failed", "cancelled", "timed_out", "awaiting_input"])
async def test_sse_drains_terminal_events_and_closes_without_heartbeat(
    session_factory, tmp_path, users, status,
):
    """TC-S5-03: full and resumed subscriptions close after every committed tail event."""
    import asyncio
    import json

    from starlette.requests import Request

    from techresearch.api import create_app
    from techresearch.config import Settings

    owner, _ = users
    events = SupportEventStore(session_factory)
    created = events.append_user_message(owner, f"tail-{status}", "保存的测试问题", f"tail-{status}")
    run_id = created["run_id"]
    claim = SupportRunRuntime(session_factory).claim(owner, run_id)
    events.append_event(owner, run_id, "message.finalized", {"text": "保存的正文"}, expected_attempt=claim.attempt, lease_token=claim.lease_token)
    terminal = events.append_event(owner, run_id, f"run.{status}", {}, expected_attempt=claim.attempt, lease_token=claim.lease_token)
    app = create_app(Settings(data_dir=str(tmp_path)), session_factory)
    endpoint = next(route.endpoint for route in app.routes if route.path == "/api/v2/runs/{run_id}/events")

    async def receive():
        return {"type": "http.request", "body": b""}

    async def read_tail(after_seq):
        request = Request({"type": "http", "method": "GET", "path": "/"}, receive)
        response = await endpoint(
            run_id=run_id, user=owner, request=request,
            after_seq=after_seq, last_event_id=0, once=False,
        )
        chunks = [chunk async for chunk in response.body_iterator]
        return "".join(chunk.decode() if isinstance(chunk, bytes) else chunk for chunk in chunks)

    for cursor in (0, 2, terminal["seq"]):
        body = await asyncio.wait_for(read_tail(cursor), timeout=0.3)
        delivered = [json.loads(line.removeprefix("data: ")) for line in body.splitlines() if line.startswith("data: ")]
        assert [row["seq"] for row in delivered] == list(range(cursor + 1, terminal["seq"] + 1))
        assert ": heartbeat" not in body
