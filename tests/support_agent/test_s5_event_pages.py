"""Bounded database reads during reconnection and one-shot replay."""

import json
from uuid import uuid4

import pytest
from starlette.requests import Request

from techresearch.api import create_app
from techresearch.config import Settings
from techresearch.storage import SupportRun, SupportRunEvent
from techresearch.support.events import EventConflict, SupportEventStore
from techresearch.support.runtime import SupportRunRuntime


@pytest.fixture
def backlog(session_factory, users):
    owner = users[0]
    store = SupportEventStore(session_factory)
    run_id = store.append_user_message(owner, "长回答", "问题", uuid4().hex)["run_id"]
    claim = SupportRunRuntime(session_factory).claim(owner, run_id)
    with session_factory.begin() as session:
        run = session.get(SupportRun, run_id)
        session.add_all(SupportRunEvent(run_id=run.id, attempt=run.attempt, seq=i, type="message.delta",
                                       payload={"text": str(i)}) for i in range(run.next_seq + 1, 140))
        run.next_seq = 139
    app = create_app(Settings(_env_file=None), session_factory)
    endpoint = next(route.endpoint for route in app.routes if route.path == "/api/v2/runs/{run_id}/events")
    return store, claim, endpoint


def request(disconnect=False):
    async def receive():
        return {"type": "http.disconnect"} if disconnect else {"type": "http.request", "body": b""}

    return Request({"type": "http", "method": "GET", "path": "/"}, receive)


@pytest.mark.parametrize("once", [True, False])
async def test_replay_pages_are_bounded_and_ordered(backlog, monkeypatch, once):
    store, claim, endpoint = backlog
    pages = []
    original = SupportEventStore.event_page

    def read(*args, **kwargs):
        page = original(*args, **kwargs)
        pages.append(len(page.events))
        return page

    def finish():
        store.append_event(claim.owner_id, claim.run_id, "run.completed", {},
                           expected_attempt=claim.attempt, lease_token=claim.lease_token)

    full = store.events_after(claim.owner_id, claim.run_id)
    assert len(full) == 139
    monkeypatch.setattr(SupportEventStore, "event_page", read)
    if not once:
        finish()
    response = await endpoint(claim.run_id, claim.owner_id, request(), after_seq=3, last_event_id=8, once=once)
    if once:
        # A commit after the initial read belongs to the next one-shot request.
        finish()
    rows = [json.loads(chunk.split("data: ")[1]) async for chunk in response.body_iterator]
    assert rows[:131] == full[8:]
    assert [row["seq"] for row in rows] == list(range(9, 140 if once else 141))
    assert pages == [64, 64, 3 if once else 4]


async def test_disconnect_stops_before_fetching_another_page(backlog):
    _, claim, endpoint = backlog
    response = await endpoint(claim.run_id, claim.owner_id, request(True), after_seq=0, last_event_id=0, once=False)
    rows = [chunk async for chunk in response.body_iterator]
    assert len(rows) == 64


async def test_invalid_cursor_is_still_rejected_before_starting_stream(backlog):
    _, claim, endpoint = backlog
    with pytest.raises(EventConflict):
        await endpoint(claim.run_id, claim.owner_id, request(), after_seq=0, last_event_id=140, once=True)
