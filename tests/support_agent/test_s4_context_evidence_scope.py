"""Current evidence IDs must not acquire meaning from another turn."""

import json
from copy import deepcopy

import pytest

from techresearch.support.answer import SupportEvidenceCatalog
from techresearch.support.context_budget import ContextBuilder

from .test_s4_context_budget import CharacterCounter


def build(**overrides):
    inputs = dict(system="scope test", question="worker现在如何", messages=[], confirmed_context={},
                  context_revision=1, observations=[], allowed_tools=[], step=1, limits={})
    inputs.update(overrides)
    result = ContextBuilder(CharacterCounter()).build_compose(**inputs)
    return result, json.loads(result.prompt)


@pytest.mark.parametrize("role", ["user", "assistant"])
@pytest.mark.parametrize("summarized", [False, True])
def test_history_reference_is_not_an_active_current_reference(role, summarized):
    original = {"message_id": "old", "role": role, "content": "worker旧事实[D1]和[O1]，未知[D8]。"}
    messages = [original]
    if summarized:
        messages += [{"message_id": f"later-{i}", "role": "user", "content": "背景"} for i in range(11)]
    before = deepcopy(messages)
    _, data = build(messages=messages)
    entry = (data["history_summary"] if summarized else data["messages"])[0]
    text = entry["excerpt" if summarized else "content"]
    assert "[D1]" not in text and "[O1]" not in text and "[D8]" not in text
    assert "D1" not in text and "O1" not in text and "D8" not in text
    assert "历史资料引用" in text and "历史采样引用" in text
    assert entry["citation_scope"] == "historical"
    if summarized:
        assert entry["excerpt_encoding"] == "historical-citations-v5"
        assert entry["start"] == 0 and entry["end"] == len(original["content"])
    assert messages == before


def test_current_catalog_and_observations_and_question_are_never_relabelled():
    observations = [{"observation_id": "now", "kind": "tool", "tool_name": "worker",
                     "result": {"message": "literal [D1]"}}]
    entries = [{"id": "O1", "kind": "runtime", "observation_id": "now"}]
    _, data = build(question="解释[D1]", observations=observations, evidence_catalog=entries,
                    messages=[{"role": "assistant", "content": "旧[D1]"}])
    assert data["question"] == "解释[D1]"
    assert data["observations"] == observations and data["evidence_catalog"] == entries
    assert data["evidence_policy"] == {"allowed_ids": ["O1"], "historical_messages_are_evidence": False,
                                       "document_citations_allowed": False}
    assert data["messages"][0]["content"] != "旧[D1]"
    citations, gaps = SupportEvidenceCatalog.check_answer("新事实[O1]但旧事实[D1]", entries)
    assert [c["id"] for c in citations] == ["O1"]
    assert gaps == ["回答包含不存在或未提供的引用编号"]


def tool(identity, name, length=600):
    return {"observation_id": identity, "kind": "tool", "tool_name": name,
            "result": {"status": "ok", "detail": "x" * length}}


def retrieval(identity, length=600):
    return {"observation_id": identity, "kind": "retrieval", "hits": [{"text": "r" * length}]}


@pytest.mark.parametrize("full_budget", [False, True])
def test_both_budget_paths_retain_latest_tool_facts_ahead_of_later_retrieval(full_budget):
    observations = [tool("worker-now", "worker"), tool("queue-now", "queue")]
    observations += [retrieval(f"kb-{i}") for i in range(7)]
    before = deepcopy(observations)
    built, data = build(observations=observations, question="q" * (9500 if full_budget else 1))
    kept = [o["observation_id"] for o in data["observations"]]
    assert "worker-now" in kept and "queue-now" in kept
    assert len(kept) < len(observations)
    assert built.metadata["total_sizing_tokens"] <= 12000
    assert set(kept).isdisjoint(built.metadata["omitted_observation_ids"])
    assert data["context_gaps"] and observations == before


def test_updated_tool_fact_wins_over_old_sample_and_keeps_original_order():
    observations = [tool("old-worker", "worker"), tool("queue-now", "queue"),
                    tool("new-worker", "worker")]
    observations += [retrieval(f"kb-{i}") for i in range(4)]
    _, data = build(observations=observations, question="q" * 10000)
    kept = [o["observation_id"] for o in data["observations"]]
    assert "old-worker" not in kept
    assert "queue-now" in kept and "new-worker" in kept
    assert kept == [o["observation_id"] for o in observations if o["observation_id"] in kept]


def test_unavoidable_tool_omission_is_reported_instead_of_exceeding_budget():
    observations = [tool(f"tool-{i}", str(i), length=850) for i in range(8)]
    built, data = build(observations=observations)
    assert built.metadata["omitted_observation_ids"]
    assert data["context_gaps"] and built.metadata["total_sizing_tokens"] <= 12000


def test_same_tool_for_different_services_keeps_both_latest_scopes():
    api = {**tool("api-log", "get_recent_logs", 650), "arguments": {"service_id": "api"}}
    workers = [{**tool(f"worker-log-{i}", "get_recent_logs", 650), "arguments": {"service_id": "worker"}}
               for i in range(7)]
    _, data = build(observations=[api, *workers])
    kept = [item["observation_id"] for item in data["observations"]]
    assert "api-log" in kept and "worker-log-6" in kept


def test_superseded_logs_do_not_evict_the_only_current_document_observation():
    observations = [tool("worker", "worker", 400), tool("queue", "queue", 400), retrieval("kb-current", 650)]
    observations += [{**tool(f"log-{i}", "logs", 650), "arguments": {"service_id": "worker"}} for i in range(7)]
    _, data = build(observations=observations)
    kept = [item["observation_id"] for item in data["observations"]]
    assert {"worker", "queue", "kb-current", "log-6"} <= set(kept)


def test_compact_log_keeps_target_arguments_for_retention_scope():
    original = {**tool("long-api", "get_recent_logs", 4000), "arguments": {"service_id": "api"}}
    _, data = build(observations=[original])
    assert data["observations"][0]["arguments"] == {"service_id": "api"}


def test_log_row_limit_does_not_create_seven_separate_target_scopes():
    observations = [retrieval("current-kb", 650)]
    observations += [{**tool(f"log-{i}", "get_recent_logs", 650),
                      "arguments": {"service_id": "worker", "limit": i + 1,
                                    "since": "2026-11-30T00:00:00Z" if i % 2 else "2026-11-30T00:00:00+00:00"}}
                     for i in range(7)]
    _, data = build(observations=observations)
    kept = [o["observation_id"] for o in data["observations"]]
    assert {"current-kb", "log-6"} <= set(kept)


def test_latest_knowledge_can_use_remaining_budget_beside_six_tool_scopes():
    observations = [tool(f"tool-{i}", f"tool-{i}", 430) for i in range(6)]
    observations += [retrieval("current-kb", 850)]
    before = deepcopy(observations)
    result, data = build(observations=observations)
    assert [o["observation_id"] for o in data["observations"]] == [o["observation_id"] for o in observations]
    assert data["observations"][-1].get("hit_excerpts"), "budget preservation must still carry actual hit text"
    assert len(json.dumps(data["observations"], ensure_ascii=False, separators=(",", ":"))) <= 4000
    assert not result.metadata["omitted_observation_ids"] and observations == before

