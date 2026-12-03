"""Replay the current-handbook budget regression from the real F04 receipt."""

import hashlib
import json
from copy import deepcopy
from pathlib import Path

from techresearch.providers import text_chat_messages
from techresearch.support.answer import COMPOSE_SYSTEM
from techresearch.support.context_budget import ContextBuilder, canonical_json
from techresearch.support.evidence_coverage import EvidenceContext
from techresearch.support.observation_encoding import expand_compose_observations
from techresearch.support.tokenization import DEFAULT_RESOURCE_DIR, QwenSizingCounter

SOURCE = (
    Path(__file__).resolve().parents[2]
    / "artifacts/support-agent/S6/B07-L6f-qwen4-f01-fix-final/F04-agent.json"
)
RUNTIME_HEADER_FIELDS = ("environment_id", "observed_at", "tool_name")


def _verified_documents(observations, selections):
    entries = []
    for selection in selections:
        [source] = selection["sources"]
        observation = observations[source["observation_index"]]
        assert observation["kind"] == "retrieval"
        assert observation["observation_id"] == source["observation_id"] == selection["observation_id"]
        hit = observation["hits"][source["hit_index"]]
        original, identity = hit["citation"], selection["identity"]
        assert original["start"] <= identity["start"] < identity["end"] <= original["end"]
        assert len(original["quote"]) == original["end"] - original["start"]
        start = identity["start"] - original["start"]
        end = identity["end"] - original["start"]
        quote = original["quote"][start:end]
        assert hashlib.sha256(quote.encode()).hexdigest() == identity["quote_sha256"]
        assert all(original[key] == identity[key] for key in ("source_version_id", "chunk_id", "page"))
        assert original["artifact_id"] in {None, identity["artifact_id"]}
        entries.append({
            "id": selection["catalog_id"],
            "kind": "document",
            "observation_id": observation["observation_id"],
            "citation": {
                "source_version_id": identity["source_version_id"],
                "version_id": identity["source_version_id"],
                "artifact_id": identity["artifact_id"],
                "chunk_id": identity["chunk_id"],
                "quote": quote,
                "start": identity["start"],
                "end": identity["end"],
                "page": identity["page"],
                "provenance": deepcopy(hit["provenance"]),
                "title": hit["title"],
                "uri": hit["uri"],
                "position_verified": True,
            },
        })
    return entries


def _runtime_entries(observations, selections):
    entries = []
    for selection in selections:
        observation = observations[selection["observation_index"]]
        assert observation["kind"] == "tool"
        assert observation["observation_id"] == selection["observation_id"]
        entries.append({
            "id": selection["catalog_id"],
            "kind": "runtime",
            "observation_id": observation["observation_id"],
            **{key: observation[key] for key in RUNTIME_HEADER_FIELDS},
        })
    return entries


def test_real_f04_compose_keeps_verified_handbook_and_current_runtime_facts():
    original_bytes = SOURCE.read_bytes()
    saved = json.loads(original_bytes)
    request = next(row for row in saved["model_requests"] if row["method"] == "stream_text")
    original_prompt = json.loads(next(row["content"] for row in request["messages"]
                                      if row["role"] == "user"))
    compose = next(event["payload"] for event in saved["events"]
                   if event["type"] == "context.built" and event["payload"].get("phase") == "compose")
    audit = compose["catalog_selection"]
    observations = [event["payload"] for event in saved["events"]
                    if event["type"] == "observation.recorded"]
    documents = _verified_documents(observations, audit["selected_documents"])
    runtimes = _runtime_entries(observations, audit["selected_runtimes"])
    assert len(documents) == len(runtimes) == 8
    assert runtimes == original_prompt["evidence_catalog"]
    assert compose["omitted_observation_ids"] == [observations[0]["observation_id"]]
    assert audit["post_budget_document_count"] == 0

    entries = [*documents, *runtimes]
    before = canonical_json([observations, entries])
    counter = QwenSizingCounter.from_directory(DEFAULT_RESOURCE_DIR)
    builder = ContextBuilder(counter)
    built = builder.build_compose(
        system=COMPOSE_SYSTEM,
        question=original_prompt["question"],
        messages=[],
        confirmed_context=original_prompt["confirmed_context"],
        context_revision=original_prompt["context_revision"],
        observations=observations,
        allowed_tools=original_prompt["allowed_tools"],
        step=original_prompt["step"],
        limits=original_prompt["limits"],
        evidence_catalog=entries,
        evidence_context=EvidenceContext(canonical_json(original_prompt["evidence_context"])),
    )

    prompt = json.loads(built.prompt)
    assert built.metadata["omitted_observation_ids"] == []
    assert built.metadata["observation_ids"] == [row["observation_id"] for row in observations]
    assert built.gaps == prompt["context_gaps"] == []
    assert built.evidence_catalog == entries
    document_ids = [f"D{i}" for i in range(1, 9)]
    runtime_ids = [f"O{i}" for i in range(1, 9)]
    assert prompt["evidence_policy"]["document_citations_allowed"] is True
    assert prompt["evidence_policy"]["allowed_ids"] == document_ids + runtime_ids
    prompt_catalog = prompt["evidence_catalog"]
    assert prompt_catalog[:8] == documents
    assert [row["id"] for row in prompt_catalog[8:]] == runtime_ids
    restored = expand_compose_observations(prompt)
    retrieval, *tools = restored
    assert retrieval["document_ids"] == document_ids
    assert tools == expand_compose_observations(original_prompt)

    assert prompt["runtime_citation_from_observations"]
    tools_by_id = {tool["observation_id"]: tool for tool in tools}
    for compact, full in zip(prompt_catalog[8:], runtimes, strict=True):
        assert all(key not in compact for key in RUNTIME_HEADER_FIELDS)
        tool = tools_by_id[compact["observation_id"]]
        assert {**compact, **{key: tool[key] for key in RUNTIME_HEADER_FIELDS}} == full

    wire = canonical_json(text_chat_messages(COMPOSE_SYSTEM, built.prompt))
    assert built.metadata["request_sha256"] == hashlib.sha256(wire.encode()).hexdigest()
    assert built.metadata["total_sizing_tokens"] == counter.count(wire) <= 12000
    assert built.metadata["part_sizing_tokens"]["observations"] <= 4000
    assert canonical_json([observations, entries]) == before
    assert SOURCE.read_bytes() == original_bytes
