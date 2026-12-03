"""Bind current task identities to log rows delivered in the compose request."""

import json

from techresearch.support import context_budget
from techresearch.support.context_budget import ContextBuilder

from .test_s4_context_budget import CharacterCounter

CURRENT = "f64d6890-c4f7-4624-b9a3-186621a3ae73"
OTHER = "6fd150a1-3180-4db6-b112-4ec9865a9d72"
EARLIER = "0b0c5532-3e51-4ae3-9d68-ef4d896aa1ab"
STAMP = "2026-12-02T09:58:49.742763Z"


def log_observation(rows):
    return {
        "kind": "tool",
        "observation_id": "current-api-log",
        "environment_id": "env",
        "observed_at": STAMP,
        "tool_name": "get_recent_logs",
        "arguments": {"service_id": "api"},
        "result": {"status": "ok", "logs": rows},
    }


def compose(question, observations, *, messages=(), provided_evidence=None):
    entries = [
        {"id": f"O{index}", "kind": "runtime", "observation_id": row["observation_id"],
         "tool_name": row["tool_name"], "observed_at": row["observed_at"],
         "environment_id": row["environment_id"]}
        for index, row in enumerate(observations, 1)
    ]
    built = ContextBuilder(CharacterCounter()).build_compose(
        system="根据本轮证据回答。", question=question, messages=list(messages),
        confirmed_context={"environment_id": "env"}, context_revision=1,
        observations=observations, allowed_tools=[], step=1, limits={},
        evidence_catalog=entries, provided_evidence=provided_evidence,
    )
    return json.loads(built.prompt)


def assert_association(packet, *, matched=(), unlinked=()):
    association = packet["evidence_policy"]["task_log_association"]
    assert sorted(association["matched_task_ids"]) == sorted(matched)
    assert sorted(association["unlinked_task_ids"]) == sorted(unlinked)


def test_only_exact_current_task_matches_and_its_log_id_is_listed_once():
    rows = [
        {"task_id": CURRENT, "event": "task.accepted"},
        {"task_id": CURRENT, "event": "task.started"},
        {"task_id": CURRENT + "-other", "event": "task.accepted"},
    ]
    packet = compose(f"任务编号是 {CURRENT}。请核对执行进度。", [log_observation(rows)])

    assert packet["observations"][0]["result"]["logs"] == rows
    assert_association(packet, matched=[CURRENT], unlinked=[CURRENT + "-other"])


def test_bare_pasted_identifier_does_not_confirm_the_users_task():
    packet = compose(f"记录里有一串 {OTHER}。这次提交未返回任务编号。",
                     [log_observation([{"task_id": OTHER, "event": "task.accepted"}])])

    assert_association(packet, unlinked=[OTHER])


def test_earlier_user_and_assistant_ids_and_similar_event_are_unlinked():
    rows = [
        {"task_id": task_id, "observed_at": STAMP, "event": "broker.publish_error",
         "error_code": "broker_publish_unknown"}
        for task_id in (CURRENT, EARLIER)
    ]
    messages = [
        {"message_id": "past-user", "role": "user", "content": f"任务编号是 {EARLIER}。"},
        {"message_id": "past-assistant", "role": "assistant",
         "content": f"任务编号是 {CURRENT}。"},
    ]
    packet = compose(f"本次提交未返回任务编号。{STAMP} 返回 broker_publish_unknown。",
                     [log_observation(rows)], messages=messages)

    assert len(packet["messages"]) == 2
    assert_association(packet, unlinked=[CURRENT, EARLIER])


def test_excluded_log_row_cannot_create_a_match_or_reported_candidate():
    rows = [
        {"task_id": CURRENT, "event": "task.started", "detail": "x" * 1300},
        {"task_id": OTHER, "event": "task.received"},
    ]
    packet = compose(f"任务编号是 {CURRENT}。请核对执行进度。", [log_observation(rows)])

    sent = packet["observations"][0]
    assert sent["omitted_log_count"] == 1
    assert sent["log_entries"] == [{"index": 1, "path": "/result/logs/1", "value": rows[1]}]
    assert_association(packet, unlinked=[OTHER])


def test_retained_shared_log_rows_supply_their_common_task_identity():
    rows = [
        {"task_id": CURRENT, "worker_id": "w" * 280, "event": event}
        for event in ("task.received", "task.started", "result.write_committed")
    ]
    packet = compose(f"任务编号是 {CURRENT}。请核对执行进度。", [log_observation(rows)])

    sent = packet["observations"][0]
    assert sent["log_encoding"] == "shared-fields-v1"
    assert sent["common_log_fields"]["task_id"] == CURRENT
    assert [{**sent["common_log_fields"], **row["value"]} for row in sent["log_entries"]] == rows
    assert_association(packet, matched=[CURRENT])


def test_current_recorded_response_id_binds_only_current_logs():
    provided = {
        "recorded_http_response": {"http_status": 202, "body": {"id": CURRENT}},
        "recorded_original_http_query": {
            "recorded_http_response": {"http_status": 200, "body": {"id": OTHER}},
        },
        "historical_mcp_packages": [{"package_id": "past-sample", "environment_id": "env",
                                     "observations": [log_observation([{"task_id": EARLIER}])]}],
    }
    rows = [{"task_id": task_id, "event": "task.received"} for task_id in (OTHER, CURRENT)]
    packet = compose("请核对刚才随附的提交响应。", [log_observation(rows)], provided_evidence=provided)

    assert packet["provided_evidence"]["recorded_http_response"]["body"]["id"] == CURRENT
    assert packet["provided_history"][0]["observations"][0]["result"]["logs"] == [
        {"task_id": EARLIER},
    ]
    assert_association(packet, matched=[CURRENT], unlinked=[OTHER])


def test_other_environment_cannot_supply_a_current_task_match():
    current = log_observation([{"task_id": OTHER, "event": "task.started"}])
    foreign = {**log_observation([{"task_id": CURRENT, "event": "task.started"}]),
               "observation_id": "foreign-log", "environment_id": "other-env"}
    packet = compose(f"任务编号是 {CURRENT}。", [current, foreign])
    assert_association(packet, unlinked=[OTHER])


def test_task_event_index_keeps_only_visible_same_task_records():
    rows = [
        {"task_id": CURRENT, "event": "broker.publish_confirmed", "observed_at": STAMP, "service": "api"},
        {"task_id": OTHER, "event": "task.received", "observed_at": STAMP, "service": "api"},
        {"task_id": CURRENT, "event": "task.started", "detail": "x" * 1300, "observed_at": STAMP, "service": "api"},
    ]
    empty_worker = {**log_observation([]), "observation_id": "worker-log", "arguments": {"service_id": "worker"}}
    packet = compose(f"任务编号是 {CURRENT}。", [log_observation(rows), empty_worker])

    assert packet["evidence_policy"]["task_event_refs"] == {
        CURRENT: {"O1": ["broker.publish_confirmed"]},
    }


def test_task_event_index_ignores_probes_and_error_payloads():
    false_event = {"task_id": CURRENT, "event": "task.received", "observed_at": STAMP, "service": "api"}
    failed = log_observation([false_event])
    failed["result"]["status"] = "error"
    queue = {**log_observation([false_event]), "observation_id": "queue", "tool_name": "get_queue_status"}
    packet = compose(f"任务编号是 {CURRENT}。", [failed, queue])

    assert "task_event_refs" not in packet["evidence_policy"]


def test_task_event_index_yields_to_the_original_request_budget(monkeypatch):
    row = {"task_id": CURRENT, "event": "task.accepted", "observed_at": STAMP, "service": "api"}
    question = f"任务编号是 {CURRENT}。"
    observations = [log_observation([row])]
    packet = compose(question, observations)
    assert packet["evidence_policy"].pop("task_event_refs")
    wire = context_budget.canonical_json(context_budget.text_chat_messages(
        "根据本轮证据回答。", context_budget.canonical_json(packet),
    ))
    monkeypatch.setattr(context_budget, "MAX_INPUT_TOKENS", len(wire))

    assert compose(question, observations) == packet
