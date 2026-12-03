"""Saved public failures must retain their actual selected handbook and tools.

These are pure input-budget replays, not a new provenance or model assessment.
"""

import hashlib
import json
from copy import deepcopy
from pathlib import Path

import pytest

from techresearch.providers import text_chat_messages
from techresearch.support.answer import COMPOSE_SYSTEM
from techresearch.support.context_budget import (
    ContextBuilder,
    canonical_json,
    expand_compose_observations,
)
from techresearch.support.evidence_coverage import EvidenceContext
from techresearch.support.tokenization import DEFAULT_RESOURCE_DIR, QwenSizingCounter

ROOT = Path(__file__).resolve().parents[2]
BATCH = ROOT / "artifacts/support-agent/S6/B07-L6d-qwen4-coverage-second"


def saved_public_inputs(case):
    saved = json.loads((BATCH / f"{case}-agent.json").read_text(encoding="utf-8"))
    request = next(row for row in saved["model_requests"] if row["method"] == "stream_text")
    prompt = json.loads(next(row["content"] for row in request["messages"] if row["role"] == "user"))
    audit = next(event["payload"]["catalog_selection"] for event in reversed(saved["events"])
                 if event["type"] == "context.built")
    raw = [event["payload"] for event in saved["events"] if event["type"] == "observation.recorded"]
    by_id = {row["observation_id"]: row for row in raw}
    entries = []
    for selection in audit["selected_documents"]:
        hit = by_id[selection["observation_id"]]["hits"][selection["sources"][0]["hit_index"]]
        original, position = hit["citation"], selection["identity"]
        quote = original["quote"][position["start"]-original["start"]:position["end"]-original["start"]]
        assert hashlib.sha256(quote.encode()).hexdigest() == position["quote_sha256"]
        assert all(original[key] == position[key] for key in ("source_version_id", "chunk_id", "page"))
        entries.append({
            "id": selection["catalog_id"], "kind": "document", "observation_id": selection["observation_id"],
            "citation": {
                "source_version_id": position["source_version_id"], "version_id": position["source_version_id"],
                "artifact_id": position["artifact_id"], "chunk_id": position["chunk_id"], "quote": quote,
                "start": position["start"], "end": position["end"], "page": position["page"],
                "provenance": deepcopy(hit.get("provenance", [])), "title": hit["title"], "uri": hit["uri"],
                "position_verified": True,
            },
        })
    entries.extend(deepcopy(row) for row in prompt["evidence_catalog"] if row["kind"] == "runtime")
    inputs = {
        "system": COMPOSE_SYSTEM, "question": prompt["question"], "messages": [],
        "confirmed_context": prompt["confirmed_context"], "context_revision": prompt["context_revision"],
        "observations": raw, "allowed_tools": prompt["allowed_tools"], "step": prompt["step"],
        "limits": prompt["limits"], "evidence_catalog": entries,
        "evidence_context": EvidenceContext(canonical_json(prompt["evidence_context"])),
    }
    return raw, entries, inputs


@pytest.mark.parametrize("case", ["F00", "F02", "F03"])
def test_actual_collected_handbook_and_eight_tools_reach_the_bounded_compose_request(case, monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "tests/live"))
    from support_three_round_assertions import _current_observations

    source = BATCH / f"{case}-agent.json"
    source_sha = hashlib.sha256(source.read_bytes()).hexdigest()
    raw, entries, inputs = saved_public_inputs(case)
    before = deepcopy(raw)
    counter = QwenSizingCounter.from_directory(DEFAULT_RESOURCE_DIR)
    builder = ContextBuilder(counter)
    built = builder.build_compose(**inputs)
    prompt = json.loads(built.prompt)
    assert len(raw) == 9 and sum(row["kind"] == "tool" for row in raw) == 8
    assert set(built.metadata["observation_ids"]) == {row["observation_id"] for row in raw}
    assert built.metadata["omitted_observation_ids"] == []
    assert built.gaps == [] and prompt["context_gaps"] == []
    assert built.evidence_catalog == entries
    assert [entry["id"] for entry in prompt["evidence_catalog"]] == [entry["id"] for entry in entries]
    assert [entry for entry in prompt["evidence_catalog"] if entry["kind"] == "document"] == [
        entry for entry in entries if entry["kind"] == "document"
    ]
    assert sum(row["kind"] == "document" for row in entries) == 8
    restored = expand_compose_observations(prompt)
    assert canonical_json(_current_observations(prompt), sort_keys=True) == canonical_json(restored, sort_keys=True)
    if case == "F03":
        malformed = deepcopy(prompt)
        next(iter(malformed["observation_aliases"].values()))["from"] = "/captured_at"
        with pytest.raises(ValueError, match="three_round_observation_encoding"):
            _current_observations(malformed)
    expected = [builder._observation(builder._compose_retrieval(row, entries)
                if row["kind"] == "retrieval" else row, inputs["question"]) for row in raw]
    assert canonical_json(restored, sort_keys=True) == canonical_json(expected, sort_keys=True)
    assert max(counter.count(canonical_json(row)) for row in restored) <= 1000
    assert built.metadata["part_sizing_tokens"]["observations"] <= 4000
    assert built.metadata["total_sizing_tokens"] <= 12000
    wire = canonical_json(text_chat_messages(inputs["system"], built.prompt))
    assert built.metadata["request_sha256"] == hashlib.sha256(wire.encode()).hexdigest()
    assert built.metadata["total_sizing_tokens"] == counter.count(wire)
    assert raw == before and hashlib.sha256(source.read_bytes()).hexdigest() == source_sha
