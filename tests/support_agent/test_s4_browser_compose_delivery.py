"""Replay the saved browser retry where six selected citations were not delivered."""

import hashlib
import json
from copy import deepcopy
from pathlib import Path

from techresearch.providers import text_chat_messages
from techresearch.support.answer import COMPOSE_SYSTEM
from techresearch.support.context_budget import ContextBuilder, canonical_json
from techresearch.support.observation_encoding import expand_compose_observations
from techresearch.support.tokenization import DEFAULT_RESOURCE_DIR, QwenSizingCounter

SOURCE = (
    Path(__file__).resolve().parents[2]
    / "output/playwright/support-task-scope-lab-first/execution-4.json"
)


def _sha256(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _restore_server_catalog(observations, selections):
    catalog = []
    for selection in selections:
        source = selection["sources"][-1]
        observation = observations[source["observation_index"]]
        assert observation["kind"] == "retrieval"
        assert observation["observation_id"] == source["observation_id"] == selection["observation_id"]
        hit = observation["hits"][source["hit_index"]]
        original = hit["citation"]
        identity = selection["identity"]
        assert all(original[field] == identity[field] for field in ("source_version_id", "chunk_id", "page"))
        assert original["artifact_id"] in {None, identity["artifact_id"]}
        assert original["start"] <= identity["start"] < identity["end"] <= original["end"]
        start = identity["start"] - original["start"]
        end = identity["end"] - original["start"]
        quote = original["quote"][start:end]
        assert len(quote) == identity["end"] - identity["start"]
        assert _sha256(quote) == identity["quote_sha256"]
        catalog.append({
            "id": selection["catalog_id"],
            "kind": "document",
            "observation_id": selection["observation_id"],
            "citation": {
                "source_version_id": identity["source_version_id"],
                "version_id": identity["source_version_id"],
                "artifact_id": identity["artifact_id"],
                "chunk_id": identity["chunk_id"],
                "quote": quote,
                "start": identity["start"],
                "end": identity["end"],
                "page": identity["page"],
                "provenance": deepcopy(original["provenance"]),
                "title": hit["title"],
                "uri": hit["uri"],
                "position_verified": True,
            },
        })
    return catalog


def _compose_history(saved, current_id):
    messages = {message["id"]: message for message in saved["snapshot"]["messages"]}
    decision = json.loads(saved["model_requests"][0]["messages"][1]["content"])
    # The decision captures the original ordering and environment for each message.
    history = []
    for entry in decision["messages"]:
        message = messages[entry["message_id"]]
        original = dict(entry)
        original.pop("citation_scope", None)
        original["content"] = message["content"]
        history.append(original)
    message = messages[current_id]
    history.append({
        "role": message["role"],
        "content": message["content"],
        "message_id": message["id"],
        "run_id": message["run_id"],
        "environment_id": None,
        "created_at": message["created_at"],
    })
    return history


def test_browser_retry_keeps_all_selected_document_quotes_and_server_citations():
    receipt_bytes = SOURCE.read_bytes()
    saved = json.loads(receipt_bytes)
    [request] = [request for request in saved["model_requests"] if request["method"] == "stream_text"]
    [compose] = [event["payload"] for event in saved["events"]
                 if event["type"] == "context.built" and event["payload"].get("phase") == "compose"]
    observations = [event["payload"] for event in saved["events"] if event["type"] == "observation.recorded"]
    original_prompt = json.loads(request["messages"][1]["content"])
    audit = compose["catalog_selection"]
    catalog = _restore_server_catalog(observations, audit["selected_documents"])

    assert len(observations) == 3
    assert len(catalog) == audit["selected_document_count"] == 16
    assert audit["post_budget_document_count"] == 10
    assert compose["omitted_observation_ids"] == [observations[0]["observation_id"]]
    assert [entry for entry in catalog if entry["id"] in audit["actual_document_ids"]] == (
        original_prompt["evidence_catalog"]
    )

    history = _compose_history(saved, compose["current_message_id"])
    before = canonical_json([observations, catalog, history])
    counter = QwenSizingCounter.from_directory(DEFAULT_RESOURCE_DIR)
    assert counter.tokenizer_id == compose["tokenizer_id"]
    built = ContextBuilder(counter).build_compose(
        system=COMPOSE_SYSTEM,
        question=original_prompt["question"],
        messages=history,
        confirmed_context=original_prompt["confirmed_context"],
        context_revision=original_prompt["context_revision"],
        observations=observations,
        allowed_tools=original_prompt["allowed_tools"],
        step=original_prompt["step"],
        limits=original_prompt["limits"],
        evidence_catalog=catalog,
    )
    packet = json.loads(built.prompt)
    document_ids = [entry["id"] for entry in catalog]
    assert built.metadata["current_message_id"] == compose["current_message_id"]
    assert built.metadata["omitted_observation_ids"] == []
    assert built.metadata["observation_ids"] == [row["observation_id"] for row in observations]
    assert built.gaps == packet["context_gaps"] == []
    assert built.evidence_catalog == catalog
    assert packet["evidence_policy"]["allowed_ids"] == document_ids
    assert packet["evidence_policy"]["document_citations_allowed"] is True

    for observation, saved_observation in zip(expand_compose_observations(packet), observations, strict=True):
        observation_id = saved_observation["observation_id"]
        assert observation["observation_id"] == observation_id
        assert observation["query"] == saved_observation["query"]
        assert observation["document_ids"] == [
            entry["id"] for entry in catalog if entry["observation_id"] == observation_id
        ]

    for projected, server_entry in zip(packet["evidence_catalog"], catalog, strict=True):
        for key in ("id", "kind", "observation_id"):
            assert projected[key] == server_entry[key]
        for key in ("quote", "title", "uri", "source_version_id"):
            assert projected["citation"][key] == server_entry["citation"][key]
        if server_entry["citation"]["page"] is not None:
            assert projected["citation"]["page"] == server_entry["citation"]["page"]

    wire = canonical_json(text_chat_messages(COMPOSE_SYSTEM, built.prompt))
    assert built.metadata["request_sha256"] == _sha256(wire)
    assert built.metadata["total_sizing_tokens"] == counter.count(wire) <= 12000
    assert built.metadata["part_sizing_tokens"]["observations"] <= 4000
    assert canonical_json([observations, catalog, history]) == before
    assert SOURCE.read_bytes() == receipt_bytes
