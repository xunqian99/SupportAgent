"""Pure assertions for retained records from a real three-round Agent run.

Each input round is the driver's unmodified accepted/snapshot/events projection
plus actual provider request messages. Checks establish persisted consistency
and observation feedback; they do not evaluate diagnosis semantics or billing.
"""

from __future__ import annotations

import json
import re
from copy import deepcopy
from datetime import datetime
from hashlib import sha256


def _require(condition, code):
    if not condition:
        raise ValueError(code)


def _stamp(value):
    _require(type(value) is str, "three_round_timestamp")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise ValueError("three_round_timestamp") from None
    _require(parsed.tzinfo is not None and parsed.utcoffset() is not None, "three_round_timestamp")
    return parsed


def _canonical(value):
    # ContextBuilder hashes the exact message sequence with its original key
    # order. Sorting would certify a different provider request envelope.
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _history_contains(data, message):
    def matches(entry, text, original, *, summary=False):
        if text == original:
            return True  # Historical v1 receipts remain independently readable.
        if (entry.get("citation_scope") == "historical"
                and (not summary or entry.get("excerpt_encoding") == "historical-citations-v5")):
            from techresearch.support.citation_format import mask_historical_references

            if text == mask_historical_references(original):
                return True
        if (entry.get("citation_scope") == "historical"
                and (not summary or entry.get("excerpt_encoding") == "historical-citations-v4")):
            from techresearch.support.citation_format import mask_historical_references_v4

            if text == mask_historical_references_v4(original):
                return True
        if (entry.get("citation_scope") == "historical"
                and (not summary or entry.get("excerpt_encoding") == "historical-citations-v3")):
            old = re.compile(r"\[([DO][0-9]+)\]|〈([DO][0-9]+)〉|【([DO][0-9]+)】|［([DO][0-9]+)］")
            expected = old.sub(lambda match: "〈历史资料引用〉" if next(g for g in match.groups() if g is not None)[0] == "D" else "〈历史采样引用〉", original)
            if text == expected:
                return True
        if (entry.get("citation_scope") == "historical"
                and (not summary or entry.get("excerpt_encoding") == "historical-citations-v2")):
            expected = re.sub(r"\[([DO])\d+\]",
                              lambda match: "〈历史资料引用〉" if match[1] == "D" else "〈历史采样引用〉", original)
            if text == expected:
                return True
        return (entry.get("citation_scope") == "historical"
                and (not summary or entry.get("excerpt_encoding") == "historical-citations-v1")
                and text == re.sub(r"\[([DO]\d+)\]", r"〈历史引用 \1〉", original))

    for entry in data.get("messages", []):
        if (type(entry) is dict and entry.get("message_id") == message["id"]
                and entry.get("role") == message["role"] and matches(entry, entry.get("content"), message["content"])):
            return True
    for entry in data.get("history_summary", []):
        if type(entry) is not dict or entry.get("message_id") != message["id"] or entry.get("role") != message["role"]:
            continue
        start, end, excerpt = entry.get("start"), entry.get("end"), entry.get("excerpt")
        if (type(start) is int and type(end) is int and 0 <= start < end <= len(message["content"])
                and type(excerpt) is str and matches(entry, excerpt, message["content"][start:end], summary=True)):
            return True
    return False


def _current_observations(data):
    """Independently restore declared wire fields before source checks."""
    code = "three_round_observation_encoding"
    rows = data.get("observations", [])
    extra_keys = {"observation_common_paths", "observation_aliases"} & data.keys()
    if not extra_keys and "observation_encoding" not in data and "observation_common_fields" not in data:
        return rows
    common = data.get("observation_common_fields")
    _require(type(rows) is list and len(rows) >= 2
             and type(common) is dict and set(common) == {"environment_id"}
             and type(common["environment_id"]) is str and bool(common["environment_id"])
             and all(type(row) is dict and "environment_id" not in row for row in rows),
             code)
    if data.get("observation_encoding") == "shared-environment-v1":
        _require(not extra_keys, code)
        return [{**row, **common} for row in rows]

    paths = data.get("observation_common_paths")
    env_parents = {"/arguments/environment_id": "arguments", "/result/environment_id": "result",
                   "/result_metadata/environment_id": "result_metadata"}
    _require(data.get("observation_encoding") == "shared-environment-v2"
             and type(paths) is dict and paths.keys() <= {"/environment_id", *env_parents}
             and paths.get("/environment_id") == list(range(len(rows))), code)
    restored = deepcopy(rows)

    def indices(value):
        _require(type(value) is list and bool(value)
                 and all(type(i) is int and 0 <= i < len(rows) for i in value)
                 and value == sorted(set(value)), code)
        return value

    def insert(index, parent, field, value):
        target = restored[index] if parent is None else restored[index].get(parent)
        _require(type(target) is dict and field not in target, code)
        target[field] = value

    for path, positions in paths.items():
        for index in indices(positions):
            insert(index, env_parents.get(path), "environment_id", common["environment_id"])
    if "observation_aliases" in data:
        aliases = data["observation_aliases"]
        time_parents = {"/result/observed_at": "result", "/result_metadata/observed_at": "result_metadata"}
        _require(type(aliases) is dict and bool(aliases) and aliases.keys() <= time_parents.keys(), code)
        for path, descriptor in aliases.items():
            _require(type(descriptor) is dict and descriptor.keys() == {"from", "rows"}
                     and descriptor["from"] == "/observed_at", code)
            for index in indices(descriptor["rows"]):
                value = rows[index].get("observed_at")
                _require(type(value) is str and bool(value), code)
                insert(index, time_parents[path], "observed_at", value)
    return restored


def _observation_contains(candidate, observation):
    if type(candidate) is not dict or candidate.get("observation_id") != observation.get("observation_id"):
        return False
    if candidate == observation:
        return True
    # ContextBuilder may send an original range plus a source pointer rather
    # than the full tool result. Check the range against the retained event;
    # an ID alone does not prove that tool evidence reached the next decision.
    if candidate.get("truncated_for_context") is not True or candidate.get("kind") != "tool":
        return False
    for name in ("tool_name", "environment_id", "observed_at"):
        if name in candidate and candidate[name] != observation.get(name):
            return False
    if "log_entries" in candidate:
        result, entries = observation.get("result"), candidate.get("log_entries")
        if (type(result) is not dict or type(result.get("logs")) is not list
                or type(entries) is not list or not entries
                or candidate.get("result_metadata") != {key: value for key, value in result.items() if key != "logs"}
                or candidate.get("arguments") != observation.get("arguments")):
            return False
        shared = "log_encoding" in candidate or "common_log_fields" in candidate
        common = candidate.get("common_log_fields")
        if shared and (candidate.get("log_encoding") != "shared-fields-v1"
                       or type(common) is not dict or not common or len(entries) < 2):
            return False
        indices = []
        for entry in entries:
            if type(entry) is not dict or set(entry) != {"index", "path", "value"}:
                return False
            index = entry["index"]
            value = entry["value"]
            if shared:
                if type(value) is not dict or set(value) & set(common):
                    return False
                value = {**common, **value}
            if (type(index) is not int or not 0 <= index < len(result["logs"])
                    or entry["path"] != f"/result/logs/{index}"
                    or json.dumps(value, ensure_ascii=False, sort_keys=True) != json.dumps(result["logs"][index], ensure_ascii=False, sort_keys=True)):
                return False
            indices.append(index)
        return (indices == sorted(set(indices))
                and candidate.get("omitted_log_count") == len(result["logs"]) - len(indices))
    source, excerpt = candidate.get("source"), candidate.get("excerpt")
    if type(source) is not dict or source.get("observation_id") != observation["observation_id"]:
        return False
    result = observation.get("result")
    if type(result) is not dict:
        return False
    if isinstance(result.get("logs"), str):
        original, path, encoding = result["logs"], "/result/logs", "unicode-string"
    else:
        original, path, encoding = _canonical(result), "/result", "canonical-json"
    start, end = source.get("start"), source.get("end")
    return (source.get("path") == path and source.get("encoding") == encoding
            and type(start) is int and type(end) is int and 0 <= start < end <= len(original)
            and type(excerpt) is str and bool(excerpt) and excerpt == original[start:end])


def _structured_failure_binding(bindings, events):
    failures = [binding for binding in bindings if binding[0].get("status") == "failed"]
    corrections = [binding for binding in bindings if "correction" in binding[2]]
    errors = [event for event in events if event["type"] == "decision.structured_error"]
    if not failures and not corrections and not errors:
        return
    _require(len(failures) == len(corrections) == len(errors) == 1,
             "three_round_structured_repair_count")
    failed_row, failed_context, failed_data = failures[0]
    repaired_row, repaired_context, repaired_data = corrections[0]
    error = errors[0]
    step = failed_data.get("step")
    _require(failed_row["method"] == repaired_row["method"] == "generate"
             and repaired_row.get("status", "completed") == "completed"
             and type(step) is int and step >= 1
             and failed_context["payload"].get("step") == step
             and type(repaired_data.get("step")) is int and repaired_data["step"] == step + 1
             and repaired_context["payload"].get("step") == step + 1,
             "three_round_structured_repair_steps")
    payload = error["payload"]
    _require(set(payload) == {"step", "request_sha256", "diagnostics"}
             and payload["step"] == step
             and payload["request_sha256"] == failed_row["request_sha256"]
             and failed_context["seq"] < error["seq"] < repaired_context["seq"],
             "three_round_structured_error_binding")
    expected = {
        "code": "structured_response_invalid", "failed_step": step,
        "failed_request_sha256": failed_row["request_sha256"], "diagnostics": payload["diagnostics"],
    }
    _require(repaired_data["correction"] == expected, "three_round_structured_correction_binding")
    # Apply the product's fixed safe diagnostic vocabulary and field boundary.
    # A matched arbitrary object is not enough to certify a valid correction.
    from techresearch.support.agent import AgentAction
    from techresearch.support.context_budget import ContextBuilder

    ContextBuilder._correction(expected, AgentAction, step + 1)
    decisions_after_failure = sorted(
        (binding for binding in bindings
         if binding[0]["method"] == "generate" and binding[1]["seq"] > failed_context["seq"]),
        key=lambda binding: binding[1]["seq"],
    )
    _require(decisions_after_failure and decisions_after_failure[0] is corrections[0],
             "three_round_structured_correction_not_next_decision")


def _request_bindings(round_value, events, context, revision, user, run_id, round_number):
    requests = round_value.get("model_requests")
    _require(type(requests) is list and requests, "three_round_model_requests_missing")
    contexts = [event for event in events if event["type"] == "context.built"]
    _require(contexts, "three_round_context_events_missing")
    by_hash = {}
    for event in contexts:
        digest = event["payload"].get("request_sha256")
        _require(type(digest) is str and digest not in by_hash, "three_round_context_hash_ambiguous")
        by_hash[digest] = event
    bindings, seen = [], set()
    for row in requests:
        _require(type(row) is dict and row.get("method") in {"generate", "stream_text"},
                 "three_round_request_method")
        _require("run_id" not in row or row["run_id"] == run_id, "three_round_request_run_scope")
        _require("round" not in row or row["round"] == round_number, "three_round_request_round_scope")
        status = row.get("status", "completed")
        _require(status == "completed" or (row["method"] == "generate" and status == "failed"),
                 "three_round_request_not_completed")
        messages = row.get("messages")
        _require(type(messages) is list and len(messages) == 2
                 and all(type(item) is dict and type(item.get("content")) is str for item in messages)
                 and messages[0].get("role") == "system" and messages[1].get("role") == "user",
                 "three_round_request_messages")
        response_format = row.get("response_format")
        wire = messages
        if response_format is not None:
            _require(row["method"] == "generate" and type(response_format) is dict
                     and response_format.get("type") == "json_schema"
                     and type(response_format.get("json_schema")) is dict
                     and response_format["json_schema"].get("strict") is True,
                     "three_round_request_response_format")
            wire = {"messages": messages, "response_format": response_format}
        raw = (json.dumps(wire, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
               if response_format is not None else _canonical(wire))
        digest = sha256(raw.encode("utf-8")).hexdigest()
        _require(row.get("request_sha256") == digest and digest in by_hash and digest not in seen,
                 "three_round_request_hash_binding")
        seen.add(digest)
        event = by_hash[digest]
        if response_format is not None:
            _require(event["payload"].get("response_format_sha256") == sha256(json.dumps(response_format,
                     ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest(),
                     "three_round_response_format_hash_binding")
        _require((event["payload"].get("phase") == "compose") == (row["method"] == "stream_text"),
                 "three_round_request_phase_binding")
        try:
            data = json.loads(messages[1]["content"])
        except (ValueError, TypeError):
            raise ValueError("three_round_request_prompt_json") from None
        _require(type(data) is dict and data.get("question") == user["content"]
                 and data.get("confirmed_context") == context
                 and type(data.get("context_revision")) is int and data["context_revision"] == revision,
                 "three_round_request_context_binding")
        _require(event["payload"].get("context_revision") == revision,
                 "three_round_context_event_revision")
        _current_observations(data)  # Check the wire codec without changing its hash.
        bindings.append((row, event, data))
    _require(seen == set(by_hash), "three_round_context_without_actual_request")
    _structured_failure_binding(bindings, events)
    return bindings


def check_three_rounds(rounds, *, environment_id):
    """Check clarify, evidence-backed answer and fresh scoped follow-up records."""
    _require(type(rounds) is list and len(rounds) == 3, "three_round_count")
    _require(type(environment_id) is str and bool(environment_id), "three_round_environment")
    conversation_id, previous_messages, previous_runs = None, {}, {}
    confirmed_context = confirmed_revision = None
    previous_tool_observation_ids = set()
    for index, value in enumerate(rounds, 1):
        _require(type(value) is dict, "three_round_record")
        accepted, snapshot = value.get("accepted"), value.get("snapshot")
        _require(type(accepted) is dict and type(snapshot) is dict, "three_round_accepted_or_snapshot")
        selected_conversation = accepted.get("conversation_id")
        _require(type(selected_conversation) is str and bool(selected_conversation), "three_round_conversation")
        if conversation_id is None:
            conversation_id = selected_conversation
        _require(selected_conversation == conversation_id and type(snapshot.get("conversation")) is dict
                 and snapshot["conversation"].get("id") == conversation_id, "three_round_conversation_scope")
        context, revision = accepted.get("context_snapshot"), accepted.get("context_revision")
        _require(type(context) is dict and type(revision) is int and revision >= 0, "three_round_accepted_context")
        _require(snapshot["conversation"].get("confirmed_context") == context
                 and snapshot["conversation"].get("context_revision") == revision, "three_round_snapshot_context")
        if index == 1:
            _require(not context.get("environment_id"), "three_round_unconfirmed_environment_selected")
        elif index == 2:
            _require(context.get("environment_id") == environment_id and revision > rounds[0]["accepted"]["context_revision"],
                     "three_round_confirmation_missing")
            confirmed_context, confirmed_revision = context, revision
        else:
            _require(context == confirmed_context and revision == confirmed_revision, "three_round_followup_context_changed")
        run_id, user = accepted.get("run_id"), accepted.get("message")
        _require(type(run_id) is str and bool(run_id) and run_id not in previous_runs
                 and type(user) is dict and user.get("run_id") == run_id
                 and user.get("conversation_id") == conversation_id and user.get("role") == "user"
                 and type(user.get("content")) is str and bool(user["content"].strip()), "three_round_user_message_scope")
        message_time = _stamp(user.get("created_at"))
        messages, runs = snapshot.get("messages"), snapshot.get("runs")
        _require(type(messages) is list and type(runs) is list, "three_round_snapshot_collections")
        _require(all(type(item) is dict and type(item.get("id")) is str for item in messages)
                 and len({item["id"] for item in messages}) == len(messages), "three_round_message_identity")
        message_map = {item["id"]: item for item in messages}
        _require(user.get("id") in message_map and all(message_map[user["id"]].get(name) == user.get(name)
                 for name in ("run_id", "role", "content", "created_at")), "three_round_accepted_message_missing")
        _require(all(item.get("conversation_id") == conversation_id for item in messages), "three_round_snapshot_message_scope")
        for message_id, old in previous_messages.items():
            _require(message_id in message_map and all(message_map[message_id].get(name) == old.get(name)
                     for name in ("run_id", "role", "content", "status", "created_at")), "three_round_history_lost")
        _require(all(type(item) is dict and type(item.get("id")) is str for item in runs)
                 and len({item["id"] for item in runs}) == len(runs), "three_round_run_identity")
        run_map = {item["id"]: item for item in runs}
        _require(run_id in run_map and all(old_id in run_map for old_id in previous_runs), "three_round_run_missing")
        run = run_map[run_id]
        expected_status = "awaiting_input" if index == 1 else "completed"
        _require(run.get("conversation_id") == conversation_id and run.get("status") == expected_status
                 and run.get("context_snapshot") == context and run.get("context_revision") == revision,
                 "three_round_run_context_or_status")
        events = value.get("events")
        _require(type(events) is list and bool(events) and all(type(event) is dict for event in events), "three_round_events_missing")
        _require(all(event.get("run_id") == run_id and type(event.get("seq")) is int and event["seq"] > 0
                     and type(event.get("type")) is str and type(event.get("payload")) is dict for event in events),
                 "three_round_event_shape")
        _require(len({event["seq"] for event in events}) == len(events), "three_round_duplicate_event_sequence")
        ordered = sorted(events, key=lambda event: event["seq"])
        _require(run.get("last_seq") == ordered[-1]["seq"], "three_round_snapshot_cursor_mismatch")
        terminal = [event for event in ordered if event["type"] == "run." + expected_status]
        _require(len(terminal) == 1 and terminal[0]["seq"] == ordered[-1]["seq"], "three_round_terminal_event_missing")
        assistants = [item for item in messages if item.get("run_id") == run_id and item.get("role") == "assistant"
                      and item.get("status") == "completed" and type(item.get("content")) is str and item["content"].strip()]
        _require(bool(assistants), "three_round_assistant_reply_missing")
        assistant = max(assistants, key=lambda item: (_stamp(item["created_at"]), item["id"]))
        finalized = [event for event in ordered if event["type"] == "message.finalized"
                     and event["payload"].get("message_id") == assistant["id"]]
        _require(bool(finalized) and finalized[-1]["payload"].get("text") == assistant["content"]
                 and finalized[-1]["seq"] < terminal[0]["seq"], "three_round_finalized_reply_missing")
        bindings = _request_bindings(value, ordered, context, revision, user, run_id, index)
        generated = [(row, event, data) for row, event, data in bindings
                     if row["method"] == "generate" and row.get("status", "completed") == "completed"]
        _require(bool(generated), "three_round_actual_decision_missing")
        if previous_messages:
            _require(any(all(_history_contains(data, item) for item in previous_messages.values())
                         for _, _, data in generated), "three_round_actual_request_history_missing")
        observations = [event for event in ordered if event["type"] == "observation.recorded"]
        if index == 1:
            decisions = [event for event in ordered if event["type"] == "decision" and event["payload"].get("kind") == "clarify"]
            _require(bool(decisions) and decisions[-1]["payload"].get("question") == assistant["content"]
                     and terminal[0]["payload"].get("question") == assistant["content"], "three_round_clarification_not_saved")
            _require(not any(event["payload"].get("kind") == "tool" for event in observations), "three_round_unconfirmed_tool_call")
        else:
            tools = [event for event in observations if event["payload"].get("kind") == "tool"]
            _require(bool(tools), "three_round_actual_tool_observation_missing")
            if index == 2:
                retrievals = [event for event in observations if event["payload"].get("kind") == "retrieval"
                              and type(event["payload"].get("hits")) is list and event["payload"]["hits"]]
                _require(bool(retrievals), "three_round_actual_retrieval_missing")
            feedback = False
            current_tool_observation_ids = set()
            for event in tools:
                observation = event["payload"]
                _require(type(observation.get("observation_id")) is str and observation.get("environment_id") == environment_id
                         and type(observation.get("result")) is dict, "three_round_tool_scope")
                _require(observation["observation_id"] not in previous_tool_observation_ids,
                         "three_round_reused_tool_observation")
                current_tool_observation_ids.add(observation["observation_id"])
                _require(_stamp(observation.get("observed_at")) >= message_time, "three_round_stale_tool_observation")
                if "observed_at" in observation["result"]:
                    _require(observation["result"]["observed_at"] == observation["observed_at"]
                             and _stamp(observation["result"]["observed_at"]) >= message_time,
                             "three_round_tool_result_time_mismatch")
                for _, built, data in generated:
                    if (built["seq"] > event["seq"]
                            and observation["observation_id"] in built["payload"].get("observation_ids", [])
                            and any(_observation_contains(candidate, observation) for candidate in _current_observations(data))):
                        feedback = True
            _require(feedback, "three_round_tool_observation_not_in_later_decision")
            _require(any(row["method"] == "stream_text" for row, _, _ in bindings), "three_round_actual_stream_request_missing")
            _require(any(event["type"] == "message.delta" and event["payload"].get("message_id") == assistant["id"]
                         and type(event["payload"].get("text")) is str and event["payload"]["text"] for event in ordered),
                     "three_round_saved_stream_delta_missing")
            citations = assistant.get("citations")
            _require(type(citations) is list and bool(citations)
                     and finalized[-1]["payload"].get("citations") == citations, "three_round_citations_missing")
            previous_tool_observation_ids.update(current_tool_observation_ids)
        previous_messages = {item["id"]: item for item in messages}
        previous_runs = run_map
    return None
