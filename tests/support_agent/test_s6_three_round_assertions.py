"""Declared real-shape projections for the future three-round live checker.

Messages and context metadata use the product serializers and ContextBuilder;
no database, model, MCP, Docker or network connection is opened. These fixtures
exercise record consistency, never certify a real diagnosis or human quality.
"""

from __future__ import annotations

import importlib
import json
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

import pytest

from techresearch.providers import structured_chat_messages, text_chat_messages
from techresearch.support.agent import AgentAction
from techresearch.support.answer import COMPOSE_SYSTEM
from techresearch.support.context_budget import ContextBuilder
from techresearch.support.graph import SYSTEM

ENVIRONMENT = "supportlab-three-round-declared"
ORIGIN = datetime(2026, 11, 30, 8, tzinfo=UTC)


def uid(label):
    return str(uuid5(NAMESPACE_URL, "three-round-declared/" + label))


def when(seconds):
    return (ORIGIN + timedelta(seconds=seconds)).isoformat()


def canonical(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


class Counter:
    tokenizer_id = "explicit-three-round-character-fixture"
    counting_method = "fixture-only-characters"

    def count(self, value):
        return len(value)


@pytest.fixture
def checker(monkeypatch):
    project = Path(__file__).resolve().parents[2]
    monkeypatch.syspath_prepend(str(project / "tests/live"))
    return importlib.import_module("support_three_round_assertions")


def message(index, role, content, created_at, *, status="completed", revision=1):
    return {"id": uid(f"{role}-{index}"), "conversation_id": uid("conversation"), "run_id": uid(f"run-{index}"),
            "role": role, "content": content, "client_message_id": uid(f"client-{role}-{index}"),
            "status": status, "revision": revision, "created_at": created_at, "citations": []}


def history(messages, contexts):
    return [{"message_id": item["id"], "run_id": item["run_id"], "role": item["role"],
             "content": item["content"], "created_at": item["created_at"],
             "environment_id": contexts[item["run_id"]].get("environment_id")} for item in messages]


def request_record(question, context, revision, messages, observations, step, *, compose=False, catalog=None):
    inputs = dict(system=COMPOSE_SYSTEM if compose else SYSTEM, question=question,
                  messages=messages, confirmed_context=context, context_revision=revision,
                  observations=observations, allowed_tools=[] if compose else ["get_worker_status"],
                  step=step, limits={"max_steps": 12, "max_tool_calls": 20})
    if compose:
        built = ContextBuilder(Counter()).build_compose(**inputs, evidence_catalog=catalog or [])
        wire = text_chat_messages(COMPOSE_SYSTEM, built.prompt)
    else:
        built = ContextBuilder(Counter()).build(**inputs, schema=AgentAction)
        wire = structured_chat_messages(SYSTEM, built.prompt, AgentAction)
    assert built.metadata["request_sha256"] == sha256(canonical(wire).encode()).hexdigest()
    return {"method": "stream_text" if compose else "generate",
            "request_sha256": built.metadata["request_sha256"], "messages": wire, "usage": None}, built.metadata


def declared_rounds():
    contexts = {
        uid("run-1"): {},
        uid("run-2"): {"environment_id": ENVIRONMENT, "service_id": "worker"},
        uid("run-3"): {"environment_id": ENVIRONMENT, "service_id": "worker"},
    }
    questions = ["任务一直没有结果，需要先提供什么信息？",
                 "请检查已确认环境的worker，并结合知识库资料说明当前情况。",
                 "它现在怎么样？请重新检查当前状态。"]
    answers = ["请补充需要检查的环境与服务范围。",
               "已检索检查方法[D1]，本次worker回应正常[O1]。",
               "重新采样时worker仍有回应[O1]。"]
    all_messages, runs, rounds = [], [], []
    for index, (question, answer) in enumerate(zip(questions, answers, strict=True), 1):
        seconds, run_id = (index - 1) * 60, uid(f"run-{index}")
        context, revision = contexts[run_id], 0 if index == 1 else 1
        user = message(index, "user", question, when(seconds), status="accepted")
        assistant = message(index, "assistant", answer, when(seconds + 10), revision=3 if index > 1 else 2)
        assistant["client_message_id"] = "assistant:" + run_id
        accepted = {"conversation_id": uid("conversation"), "run_id": run_id,
                    "message": {key: value for key, value in user.items() if key != "citations"},
                    "context_snapshot": deepcopy(context), "context_revision": revision}
        current_history = history([*all_messages, user], contexts)
        events, requests = [], []

        def emit(kind, payload, *, events=events, run_id=run_id, seconds=seconds):
            events.append({"run_id": run_id, "attempt": 1, "seq": len(events) + 1,
                           "type": kind, "payload": deepcopy(payload), "created_at": when(seconds + len(events))})

        def model(observations, step, *, compose=False, catalog=None, question=question, context=context,
                  revision=revision, current_history=current_history, emit=emit, requests=requests):
            row, metadata = request_record(question, context, revision, current_history, observations, step,
                                           compose=compose, catalog=catalog)
            emit("context.built", metadata)
            requests.append(row)

        emit("run.queued", {"message_id": user["id"], "context_patch": context if index == 2 else {},
                            "context_revision": revision, "confirmed_at": when(seconds) if index == 2 else None})
        emit("run.started", {})
        if index == 1:
            model([], 1)
            emit("decision", {"kind": "clarify", "question": answer})
            emit("message.finalized", {"message_id": assistant["id"], "text": answer, "revision": 2})
            emit("run.awaiting_input", {"steps": 1, "tool_calls": 0, "question": answer})
            status = "awaiting_input"
        else:
            tool = {"kind": "tool", "observation_id": uid(f"tool-observation-{index}"),
                    "tool_name": "get_worker_status", "arguments": {"environment_id": ENVIRONMENT},
                    "result": {"status": "ok", "observed_at": when(seconds + 5),
                               "reachable": True, "ping_responded": True, "queues_responded": True,
                               "response_state": "responding", "queue_subscribed": True,
                               "unregistered_queue_count": 0, "attempts": 1},
                    "observed_at": when(seconds + 5), "captured_at": when(seconds + 5),
                    "environment_id": ENVIRONMENT}
            observations = []
            if index == 2:
                citation = {"source_version_id": uid("source-version"), "artifact_id": uid("artifact"),
                            "chunk_id": uid("chunk"), "quote": "检查worker的当前响应状态", "start": 0,
                            "end": len("检查worker的当前响应状态"),
                            "page": None, "provenance": [], "position_verified": True,
                            "title": "明确的资料fixture", "uri": "self://declared/runbook"}
                retrieval = {"kind": "retrieval", "observation_id": uid("retrieval-observation-2"),
                             "query": "worker检查方法", "environment_id": ENVIRONMENT,
                             "captured_at": when(seconds + 3),
                             "hits": [{"chunk_id": citation["chunk_id"], "source_version_id": citation["source_version_id"],
                                       "text": citation["quote"], "citation": citation}]}
                model([], 1)
                emit("decision", {"kind": "retrieve", "query": retrieval["query"]})
                emit("observation.recorded", retrieval)
                emit("retrieval.completed", {"count": 1, "query": retrieval["query"], "citations": [citation]})
                observations.append(retrieval)
            model(observations, 2 if index == 2 else 1)
            emit("decision", {"kind": "call_tool", "tool_name": "get_worker_status"})
            emit("observation.recorded", tool)
            emit("tool.completed", {"tool_name": "get_worker_status", "status": "ok"})
            observations.append(tool)
            model(observations, 3 if index == 2 else 2)
            emit("decision", {"kind": "finish"})
            runtime_citation = {"id": "O1", "kind": "runtime", "observation_id": tool["observation_id"],
                                "environment_id": ENVIRONMENT, "observed_at": tool["observed_at"],
                                "tool_name": tool["tool_name"]}
            catalog = [runtime_citation]
            citations = [runtime_citation]
            if index == 2:
                document = {"id": "D1", "kind": "document", "observation_id": retrieval["observation_id"],
                            "citation": citation}
                catalog.insert(0, document)
                citations.insert(0, {"id": "D1", **citation})
            model(observations, 3 if index == 2 else 2, compose=True, catalog=catalog)
            emit("message.delta", {"message_id": assistant["id"], "text": answer, "revision": 2})
            emit("evidence.checked", {"citations": citations, "gaps": [], "semantic_support": "not_evaluated"})
            emit("message.finalized", {"message_id": assistant["id"], "text": answer,
                                       "revision": 3, "citations": citations})
            emit("run.completed", {"steps": 3 if index == 2 else 2, "tool_calls": 2 if index == 2 else 1,
                                   "answer": answer, "citations": citations})
            assistant["citations"] = citations
            status = "completed"
        run = {"id": run_id, "conversation_id": uid("conversation"), "status": status, "attempt": 1,
               "tool_calls": 0 if index == 1 else 2 if index == 2 else 1,
               "parent_run_id": None, "context_snapshot": deepcopy(context), "context_revision": revision,
               "last_seq": len(events), "created_at": user["created_at"], "updated_at": events[-1]["created_at"]}
        runs.append(run)
        all_messages.extend((user, assistant))
        snapshot = {"conversation": {"id": uid("conversation"), "title": "明确的三轮fixture",
                                      "confirmed_context": deepcopy(context), "context_revision": revision},
                    "messages": deepcopy(all_messages), "runs": deepcopy(runs)}
        rounds.append({"accepted": accepted, "snapshot": snapshot, "events": events, "model_requests": requests})
    return rounds


def prompt(row):
    return json.loads(row["messages"][-1]["content"])


def rewrite_request(round_value, row, data):
    previous = row["request_sha256"]
    row["messages"][-1]["content"] = canonical(data)
    row["request_sha256"] = sha256(canonical(row["messages"]).encode()).hexdigest()
    for event in round_value["events"]:
        if event["type"] == "context.built" and event["payload"]["request_sha256"] == previous:
            event["payload"]["request_sha256"] = row["request_sha256"]


def test_complete_three_round_records_are_accepted_without_mutation_or_usage_invention(checker):
    values = declared_rounds()
    before = deepcopy(values)
    assert checker.check_three_rounds(values, environment_id=ENVIRONMENT) is None
    assert values == before
    assert all(row["usage"] is None for value in values for row in value["model_requests"])


def test_event_and_request_collection_order_does_not_define_causality(checker):
    values = declared_rounds()
    for value in values:
        value["events"].reverse()
        value["model_requests"].reverse()
    assert checker.check_three_rounds(values, environment_id=ENVIRONMENT) is None


@pytest.mark.parametrize("kind", ["missing-round", "first-not-awaiting", "first-no-assistant", "first-guessed-environment",
                                    "second-no-retrieval", "second-no-tool", "second-no-delta", "second-no-final",
                                    "second-no-citations", "third-no-tool", "third-stale-observation", "third-changed-context",
                                    "third-changed-revision", "third-lost-history", "cross-conversation", "duplicate-sequence",
                                    "unbound-request-hash", "forged-request-hash", "tool-only-in-compose",
                                    "second-missing-request-context", "tool-before-observation"])
def test_missing_persisted_history_scope_or_observation_feedback_fails(checker, kind):
    values = declared_rounds()
    if kind == "missing-round":
        values.pop()
    elif kind == "first-not-awaiting":
        values[0]["snapshot"]["runs"][0]["status"] = "completed"
    elif kind == "first-no-assistant":
        values[0]["snapshot"]["messages"] = [item for item in values[0]["snapshot"]["messages"] if item["role"] != "assistant"]
    elif kind == "first-guessed-environment":
        values[0]["accepted"]["context_snapshot"] = {"environment_id": ENVIRONMENT}
    elif kind in {"second-no-retrieval", "second-no-tool", "third-no-tool"}:
        selected = values[2] if kind == "third-no-tool" else values[1]
        removed = "retrieval" if kind == "second-no-retrieval" else "tool"
        selected["events"] = [event for event in selected["events"]
                              if not (event["type"] == "observation.recorded" and event["payload"]["kind"] == removed)]
    elif kind == "second-no-delta":
        values[1]["events"] = [event for event in values[1]["events"] if event["type"] != "message.delta"]
    elif kind == "second-no-final":
        values[1]["events"] = [event for event in values[1]["events"] if event["type"] != "message.finalized"]
    elif kind == "second-no-citations":
        for item in values[1]["snapshot"]["messages"]:
            if item["run_id"] == values[1]["accepted"]["run_id"] and item["role"] == "assistant":
                item["citations"] = []
    elif kind == "third-stale-observation":
        for event in values[2]["events"]:
            if event["type"] == "observation.recorded" and event["payload"]["kind"] == "tool":
                event["payload"]["observed_at"] = when(0)
                event["payload"]["result"]["observed_at"] = when(0)
    elif kind == "third-changed-context":
        values[2]["accepted"]["context_snapshot"]["environment_id"] = "unconfirmed-other-environment"
    elif kind == "third-changed-revision":
        values[2]["accepted"]["context_revision"] += 1
    elif kind == "third-lost-history":
        values[2]["snapshot"]["messages"] = [item for item in values[2]["snapshot"]["messages"]
                                              if item["run_id"] == values[2]["accepted"]["run_id"]]
    elif kind == "cross-conversation":
        values[2]["accepted"]["conversation_id"] = uid("other-conversation")
    elif kind == "duplicate-sequence":
        values[1]["events"][-1]["seq"] = values[1]["events"][-2]["seq"]
    elif kind == "unbound-request-hash":
        next(event for event in values[1]["events"] if event["type"] == "context.built")["payload"]["request_sha256"] = "0" * 64
    elif kind == "forged-request-hash":
        values[1]["model_requests"][0]["request_sha256"] = "0" * 64
    elif kind == "second-missing-request-context":
        for row in values[1]["model_requests"]:
            data = prompt(row)
            data["confirmed_context"] = {}
            rewrite_request(values[1], row, data)
    elif kind == "tool-before-observation":
        selected = values[1]
        tool_event = next(event for event in selected["events"] if event["type"] == "observation.recorded" and event["payload"]["kind"] == "tool")
        # Keep all IDs and hashes, but move the persisted observation after
        # every context build: its appearance cannot be attributed backward.
        tool_event["seq"] = max(event["seq"] for event in selected["events"]) + 1
    else:
        for row in values[1]["model_requests"]:
            if row["method"] != "generate":
                continue
            data = prompt(row)
            data["observations"] = [observation for observation in data["observations"] if observation["kind"] != "tool"]
            rewrite_request(values[1], row, data)
    with pytest.raises(ValueError):
        checker.check_three_rounds(values, environment_id=ENVIRONMENT)


def test_second_actual_request_must_contain_first_clarification_history(checker):
    values = declared_rounds()
    for row in values[1]["model_requests"]:
        data = prompt(row)
        data["messages"] = []
        data["history_summary"] = []
        rewrite_request(values[1], row, data)
    with pytest.raises(ValueError):
        checker.check_three_rounds(values, environment_id=ENVIRONMENT)


def test_fresh_outer_observation_time_cannot_hide_stale_actual_tool_result(checker):
    values = declared_rounds()
    selected = values[2]
    tool = next(event["payload"] for event in selected["events"]
                if event["type"] == "observation.recorded" and event["payload"]["kind"] == "tool")
    tool["result"]["observed_at"] = when(0)
    # Rebind the actual provider input as well: rejecting only a mismatched
    # request hash would not detect the false freshness claim.
    for row in selected["model_requests"]:
        data = prompt(row)
        for candidate in data["observations"]:
            if candidate.get("observation_id") == tool["observation_id"]:
                candidate["result"]["observed_at"] = when(0)
        rewrite_request(selected, row, data)
    with pytest.raises(ValueError):
        checker.check_three_rounds(values, environment_id=ENVIRONMENT)


def test_followup_cannot_reuse_prior_round_observation_identity_as_new_sampling(checker):
    values = declared_rounds()
    prior = next(event["payload"]["observation_id"] for event in values[1]["events"]
                 if event["type"] == "observation.recorded" and event["payload"]["kind"] == "tool")
    current = next(event["payload"]["observation_id"] for event in values[2]["events"]
                   if event["type"] == "observation.recorded" and event["payload"]["kind"] == "tool")
    values[2] = json.loads(json.dumps(values[2], ensure_ascii=False).replace(current, prior))
    for row in values[2]["model_requests"]:
        rewrite_request(values[2], row, prompt(row))
    with pytest.raises(ValueError):
        checker.check_three_rounds(values, environment_id=ENVIRONMENT)


def compact_followup_records():
    """Use the product builder, rather than hand-crafting a compact record."""
    values = declared_rounds()
    selected = values[2]
    tool = next(event["payload"] for event in selected["events"]
                if event["type"] == "observation.recorded" and event["payload"]["kind"] == "tool")
    tool["result"]["logs"] = "worker 当前采样的公开日志\n" + "公开证据行🚀\n" * 600
    for row in selected["model_requests"]:
        data = prompt(row)
        observations = [deepcopy(tool) if item.get("observation_id") == tool["observation_id"] else item
                        for item in data["observations"]]
        inputs = {name: data[name] for name in (
            "question", "confirmed_context", "context_revision", "messages", "allowed_tools", "step", "limits",
        )}
        inputs["observations"] = observations
        if row["method"] == "stream_text":
            built = ContextBuilder(Counter()).build_compose(
                system=COMPOSE_SYSTEM, **inputs, evidence_catalog=data["evidence_catalog"],
            )
            messages = text_chat_messages(COMPOSE_SYSTEM, built.prompt)
        else:
            built = ContextBuilder(Counter()).build(system=SYSTEM, schema=AgentAction, **inputs)
            messages = structured_chat_messages(SYSTEM, built.prompt, AgentAction)
        old_hash = row["request_sha256"]
        row["messages"], row["request_sha256"] = messages, built.metadata["request_sha256"]
        for event in selected["events"]:
            if event["type"] == "context.built" and event["payload"]["request_sha256"] == old_hash:
                event["payload"] = built.metadata
    assert any(item.get("truncated_for_context") is True and item.get("source", {}).get("path") == "/result/logs"
               for row in selected["model_requests"] for item in prompt(row)["observations"])
    return values


def test_real_context_builder_compact_tool_excerpt_retains_feedback_proof(checker):
    values = compact_followup_records()
    assert checker.check_three_rounds(values, environment_id=ENVIRONMENT) is None


def test_rehashed_compact_excerpt_with_wrong_original_range_is_rejected(checker):
    values = compact_followup_records()
    for row in values[2]["model_requests"]:
        data = prompt(row)
        for item in data["observations"]:
            if item.get("truncated_for_context") is True:
                item["source"]["start"] += 1
        rewrite_request(values[2], row, data)
    with pytest.raises(ValueError):
        checker.check_three_rounds(values, environment_id=ENVIRONMENT)


def renumber_round_events(values, index):
    selected = values[index]
    for seq, event in enumerate(selected["events"], 1):
        event["seq"] = seq
    run_id = selected["accepted"]["run_id"]
    for later in values[index:]:
        for run in later["snapshot"]["runs"]:
            if run["id"] == run_id:
                run["last_seq"] = len(selected["events"])


def insert_structured_failure_before_next_successful_decision(values, index=1):
    """Add actual graph-shaped failed request/error and a linked correction.

    The successful fixture actions, histories, observations and final answer
    remain intact. Calling this twice creates a second repair attempt in the
    same run, which the product's one-repair bound must reject.
    """
    selected = values[index]
    row = next(item for item in selected["model_requests"]
               if item["method"] == "generate" and item.get("status") != "failed")
    prior_hash = row["request_sha256"]
    built_event = next(event for event in selected["events"]
                       if event["type"] == "context.built" and event["payload"]["request_sha256"] == prior_hash)
    failed_request, failed_context = deepcopy(row), deepcopy(built_event)
    failed_request["status"] = "failed"
    failed_step = prompt(row)["step"]
    diagnostics = {"category": "schema_validation", "errors": [{"type": "missing", "path": ["answer"]}]}
    correction = {"code": "structured_response_invalid", "failed_step": failed_step,
                  "failed_request_sha256": prior_hash, "diagnostics": deepcopy(diagnostics)}
    error_event = {
        "run_id": selected["accepted"]["run_id"], "attempt": 1, "seq": built_event["seq"] + 1,
        "type": "decision.structured_error",
        "payload": {"step": failed_step, "request_sha256": prior_hash, "diagnostics": diagnostics},
        "created_at": built_event["created_at"],
    }
    for current in selected["model_requests"]:
        data = prompt(current)
        if data["step"] < failed_step:
            continue
        old_hash = current["request_sha256"]
        data["step"] += 1
        if current is row:
            data["correction"] = correction
        rewrite_request(selected, current, data)
        for event in selected["events"]:
            if event["type"] == "context.built" and event["payload"]["request_sha256"] == current["request_sha256"]:
                event["payload"]["step"] = data["step"]
        assert old_hash != current["request_sha256"]
    selected["model_requests"].insert(selected["model_requests"].index(row), failed_request)
    offset = selected["events"].index(built_event)
    selected["events"][offset:offset] = [failed_context, error_event]
    selected["events"][-1]["payload"]["steps"] += 1
    renumber_round_events(values, index)
    return values


def test_one_actual_structured_failure_and_bound_correction_preserve_three_round_success(checker):
    values = insert_structured_failure_before_next_successful_decision(declared_rounds())
    before = deepcopy(values)
    assert checker.check_three_rounds(values, environment_id=ENVIRONMENT) is None
    assert values == before


@pytest.mark.parametrize("mutation", ["missing-error", "wrong-failed-hash", "failed-stream", "second-repair"])
def test_failed_request_or_unbound_or_repeated_correction_cannot_certify_live_success(checker, mutation):
    values = insert_structured_failure_before_next_successful_decision(declared_rounds())
    selected = values[1]
    if mutation == "missing-error":
        selected["events"] = [event for event in selected["events"] if event["type"] != "decision.structured_error"]
        renumber_round_events(values, 1)
    elif mutation == "wrong-failed-hash":
        row = next(item for item in selected["model_requests"] if "correction" in prompt(item))
        data = prompt(row)
        data["correction"]["failed_request_sha256"] = "0" * 64
        rewrite_request(selected, row, data)
    elif mutation == "failed-stream":
        next(item for item in selected["model_requests"] if item["method"] == "stream_text")["status"] = "failed"
    else:
        insert_structured_failure_before_next_successful_decision(values)
    with pytest.raises(ValueError):
        checker.check_three_rounds(values, environment_id=ENVIRONMENT)
