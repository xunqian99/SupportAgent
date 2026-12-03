"""B06-C: real PostgreSQL snapshot/reconnect consistency under committed writes.

No provider, broker or clock is simulated. A separate engine commits a genuine
business write while after_cursor_execute holds the reader between statements.
An old consistent snapshot is acceptable; its cursor must still recover every
subsequently committed delta, final message, citation and run terminal event.
"""

import re
import time
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import sessionmaker

from techresearch.storage import SupportMessage, SupportRun
from techresearch.support.events import EventConflict, SupportEventStore
from techresearch.support.runtime import SupportRunRuntime


@pytest.fixture
def draft_case(session_factory, users):
    owner, other = users
    assert session_factory.kw["bind"].url.database == "research_test"
    store = SupportEventStore(session_factory)
    made = store.append_user_message(owner, "一致快照", "解释已经保存的片段", uuid4().hex)
    claim = SupportRunRuntime(session_factory).claim(owner, made["run_id"])
    message = store.ensure_assistant_message(
        owner, claim.run_id, expected_attempt=claim.attempt, lease_token=claim.lease_token
    )
    store.append_message_delta(
        owner,
        claim.run_id,
        message["id"],
        "已保存首段🙂",
        expected_attempt=claim.attempt,
        lease_token=claim.lease_token,
    )
    return {
        "owner": owner,
        "other": other,
        "store": store,
        "made": made,
        "claim": claim,
        "message_id": message["id"],
        "sessions": session_factory,
    }


def append_delta(store, case, value):
    claim = case["claim"]
    return store.append_message_delta(
        case["owner"],
        claim.run_id,
        case["message_id"],
        value,
        expected_attempt=claim.attempt,
        lease_token=claim.lease_token,
    )


def snapshot_with_committed_interleave(case, *, after_table, write):
    """Let the actual writer commit before allowing the reader to continue.

    A short writer lock timeout bounds regressions that replace consistency
    with read locks; there is no unbounded future or sleeper after a failure.
    The independent engine also prevents recursive listener invocation.
    """
    reader_engine = case["sessions"].kw["bind"]
    writer_engine = create_engine(reader_engine.url, connect_args={"connect_timeout": 5})
    writer_sessions = sessionmaker(writer_engine, expire_on_commit=False)
    state = {"triggered": False, "committed_while_reader_held": False}

    def timeouts(connection, record):
        with connection.cursor() as cursor:
            cursor.execute("SET lock_timeout='1000ms'")
            cursor.execute("SET statement_timeout='1500ms'")
        connection.commit()

    event.listen(writer_engine, "connect", timeouts)

    def write_separately():
        with writer_engine.connect() as connection:
            state["writer_backend_pid"] = connection.exec_driver_sql(
                "SELECT pg_backend_pid()"
            ).scalar_one()
        result = write(SupportEventStore(writer_sessions))
        state["committed_while_reader_held"] = True
        return result

    with ThreadPoolExecutor(max_workers=1) as pool:

        def interleave(connection, cursor, statement, parameters, context, many):
            if state["triggered"] or not re.search(
                r"\bFROM\s+" + re.escape(after_table) + r"\b", statement, re.IGNORECASE
            ):
                return
            state["triggered"] = True  # Guard the diagnostic SELECT against recursion.
            state["reader_backend_pid"] = connection.exec_driver_sql(
                "SELECT pg_backend_pid()"
            ).scalar_one()
            started = time.monotonic()
            state["writer_result"] = pool.submit(write_separately).result(timeout=3)
            state["write_seconds"] = time.monotonic() - started
            assert state["committed_while_reader_held"]
            assert state["reader_backend_pid"] != state["writer_backend_pid"]

        event.listen(reader_engine, "after_cursor_execute", interleave)
        try:
            snapshot = case["store"].snapshot(case["owner"], case["made"]["conversation_id"])
        finally:
            event.remove(reader_engine, "after_cursor_execute", interleave)
            writer_engine.dispose()
    assert state["triggered"], "Reader never reached the requested controlled interleave"
    assert state["committed_while_reader_held"], "Writer did not commit during the snapshot"
    return snapshot, state


def projection(snapshot, case):
    message = next(row for row in snapshot["messages"] if row["id"] == case["message_id"])
    run = next(row for row in snapshot["runs"] if row["id"] == case["claim"].run_id)
    return {
        "content": message["content"],
        "revision": message["revision"],
        "message_status": message["status"],
        "citations": message["citations"],
        "run_status": run["status"],
        "last_seq": run["last_seq"],
        "error": run.get("error"),
    }


def replay_from_snapshot(snapshot, case):
    """Apply only what a reconnecting user is allowed to read after last_seq."""
    visible = deepcopy(projection(snapshot, case))
    tail = case["store"].events_after(case["owner"], case["claim"].run_id, visible["last_seq"])
    for row in tail:
        payload = row["payload"]
        if payload.get("message_id") == case["message_id"]:
            if row["type"] == "message.delta":
                visible["content"] += payload["text"]
                visible["revision"] = payload["revision"]
            elif row["type"] in {"message.finalized", "message.partial"}:
                visible.update(
                    content=payload["text"],
                    revision=payload["revision"],
                    message_status="completed" if row["type"] == "message.finalized" else "partial",
                )
                if "citations" in payload:
                    visible["citations"] = payload["citations"]
        if row["type"].startswith("run."):
            visible["run_status"] = row["type"].removeprefix("run.")
            if row["type"] == "run.failed":
                visible["error"] = {"type": payload["error"], "message": payload["message"]}
        visible["last_seq"] = row["seq"]
    return visible, tail


def assert_matches_persisted_message(visible, case):
    with case["sessions"]() as session:
        message = session.get(SupportMessage, case["message_id"])
        run = session.get(SupportRun, case["claim"].run_id)
        assert visible["content"] == message.content, (
            "Snapshot cursor skipped a committed answer fragment"
        )
        assert visible["revision"] == message.revision
        assert visible["message_status"] == message.status
        assert visible["run_status"] == run.status
        assert visible["last_seq"] == run.next_seq


def test_delta_between_message_and_run_reads_remains_recoverable_from_returned_cursor(draft_case):
    """TC-S5-03/06: old body + new last_seq must not hide an actual delta."""
    case = draft_case
    before = projection(
        case["store"].snapshot(case["owner"], case["made"]["conversation_id"]), case
    )
    snapshot, state = snapshot_with_committed_interleave(
        case,
        after_table="support_messages",
        write=lambda writer: append_delta(writer, case, "后提交尾段✅"),
    )
    assert state["writer_result"]["content"] == before["content"] + "后提交尾段✅"
    visible, _tail = replay_from_snapshot(snapshot, case)
    assert_matches_persisted_message(visible, case)
    # A later request must see writes committed after the previous read view.
    fresh = case["store"].snapshot(case["owner"], case["made"]["conversation_id"])
    assert projection(fresh, case) == visible


@pytest.mark.parametrize("terminal", ["completed", "failed"])
def test_terminal_and_citation_commit_after_run_read_does_not_mix_snapshot_views(
    draft_case, terminal
):
    """Late final events belong either to the whole view or to its replay tail."""
    case = draft_case
    before_snapshot = case["store"].snapshot(case["owner"], case["made"]["conversation_id"])
    before = projection(before_snapshot, case)
    claim = case["claim"]
    # This is a saved-event fixture for projection consistency, not evidence
    # retrieval/semantic citation acceptance (which has its own real-source tests).
    citations = [{"id": "D1", "quote": "明确的快照事件测试引用"}]

    def finish(writer):
        if terminal == "completed":
            return writer.finish_run(
                case["owner"],
                claim.run_id,
                "completed",
                "已保存完整回答[D1]。",
                {"citations": citations},
                expected_attempt=claim.attempt,
                lease_token=claim.lease_token,
                message_id=case["message_id"],
            )
        return writer.append_event(
            case["owner"],
            claim.run_id,
            "run.failed",
            {"error": "ProviderError", "message": "明确的并发失败测试"},
            expected_attempt=claim.attempt,
            lease_token=claim.lease_token,
        )

    snapshot, _state = snapshot_with_committed_interleave(
        case, after_table="support_runs", write=finish
    )
    fresh = case["store"].snapshot(case["owner"], case["made"]["conversation_id"])
    after = projection(fresh, case)
    visible, tail = replay_from_snapshot(snapshot, case)
    assert_matches_persisted_message(visible, case)
    assert visible == after
    assert projection(snapshot, case) == after or (tail and tail[-1]["type"] == "run." + terminal)
    assert projection(snapshot, case) in (before, after), (
        "Old message/run acquired citations from a later committed final event"
    )


def test_concurrent_writer_commits_while_snapshot_reader_is_still_held(draft_case):
    """A consistent read must not hold business row locks across the snapshot."""
    case = draft_case
    snapshot, state = snapshot_with_committed_interleave(
        case,
        after_table="support_conversations",
        write=lambda writer: append_delta(writer, case, "并发写入仍能完成"),
    )
    assert state["committed_while_reader_held"]
    assert state["reader_backend_pid"] != state["writer_backend_pid"]
    visible, _tail = replay_from_snapshot(snapshot, case)
    assert_matches_persisted_message(visible, case)


def test_snapshot_owner_isolation_survives_other_owners_committed_messages(draft_case):
    case = draft_case
    foreign = case["store"].append_user_message(
        case["other"], "外部会话", "OTHER_OWNER_PRIVATE_MESSAGE", uuid4().hex
    )
    with pytest.raises(EventConflict, match="会话不存在"):
        case["store"].snapshot(case["other"], case["made"]["conversation_id"])
    with pytest.raises(EventConflict, match="会话不存在"):
        case["store"].snapshot(case["owner"], foreign["conversation_id"])
    own = case["store"].snapshot(case["owner"], case["made"]["conversation_id"])
    assert {row["run_id"] for row in own["messages"]} == {case["claim"].run_id}
    assert {row["id"] for row in own["runs"]} == {case["claim"].run_id}
    assert all("OTHER_OWNER_PRIVATE_MESSAGE" not in row["content"] for row in own["messages"])
    with case["sessions"]() as session:
        assert (
            session.scalar(select(SupportRun).where(SupportRun.id == foreign["run_id"])) is not None
        )
