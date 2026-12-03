"""L5d4: freeze answer text, bound the full request and authorize final citations.

Counters and model responses are explicit component fixtures. These tests do
not measure provider billing tokens, access saved project data or sign gold.
Only root runs this file; no test/database/model execution belongs to this task.
"""

from __future__ import annotations

import hashlib
import json
from copy import deepcopy

import pytest

from techresearch.providers import text_chat_messages
from techresearch.support.answer import COMPOSE_SYSTEM
from techresearch.support.context_budget import canonical_json
from techresearch.support.experiment_answer import SupportVerifiedAnswerService

from .test_s6_answer_adapter import StreamProvider, _batch


class CharacterCounter:
    tokenizer_id = "fixture-character-counter-v1"
    counting_method = "fixture-only-characters"

    def __init__(self):
        self.seen = []

    def count(self, value):
        self.seen.append(value)
        return len(value)


def request_data(value):
    """Recognize the shared serialized model request, not individual parts."""
    try:
        messages = json.loads(value)
    except (TypeError, ValueError):
        return None
    if (type(messages) is not list or len(messages) != 2
            or any(type(message) is not dict for message in messages)
            or [message.get("role") for message in messages] != ["system", "user"]):
        return None
    try:
        return json.loads(messages[1]["content"])
    except (TypeError, ValueError, KeyError):
        return None


class RequestBoundaryCounter(CharacterCounter):
    """Controlled full-message sizing; individual parts retain finite sizes."""

    tokenizer_id = "fixture-request-boundary-v1"

    def __init__(self, request_tokens):
        super().__init__()
        self.request_tokens = request_tokens
        self.request_count = 0

    def count(self, value):
        self.seen.append(value)
        if request_data(value) is not None:
            self.request_count += 1
            return self.request_tokens
        return len(value)


class CatalogCostCounter(CharacterCounter):
    """Force directory pruning without assuming a particular text excerpt rule."""

    tokenizer_id = "fixture-directory-cost-v1"

    def count(self, value):
        self.seen.append(value)
        data = request_data(value)
        if data is not None and len(data.get("evidence_catalog", [])) > 1:
            return 12001
        return len(value)


def frozen_batch(count=1):
    batch = deepcopy(_batch())
    batch["index_snapshot"]["owner_id"] = batch["snapshot"]["owner_id"]
    if count == 1:
        return batch
    version = batch["snapshot"]["versions"][0]
    body, chunks, hits = "", [], []
    for number in range(1, count + 1):
        value = f"Frozen worker record {number}: queue and task status."
        start = len(body)
        body += value + "\n"
        end = start + len(value)
        chunk_id = f"fixture-chunk-{number}"
        chunks.append({"id": chunk_id, "start": start, "end": end,
                       "page": number, "text": value, "provenance": []})
        hits.append({
            "chunk_id": chunk_id, "source_version_id": version["source_version_id"],
            "source_id": version["source_id"], "artifact_id": version["artifacts"]["parsed"]["id"],
            "text": value,
            "citation": {
                "source_version_id": version["source_version_id"],
                "artifact_id": version["artifacts"]["parsed"]["id"], "chunk_id": chunk_id,
                "start": start, "end": end, "quote": value, "page": number, "provenance": [],
            },
        })
    version.update(body=body, chunks=chunks)
    batch["hits"] = hits
    return batch


async def answer(batch, provider, *, counter=None, question="How do workers consume the queue?"):
    return await SupportVerifiedAnswerService(counter=counter).answer_verified(
        question, batch["hits"], batch["snapshot"], batch["index_snapshot"], provider,
    )


def final_catalog(provider):
    assert len(provider.stream_calls) == 1
    data = json.loads(provider.stream_calls[0]["prompt"])
    assert type(data.get("evidence_catalog")) is list
    return data["evidence_catalog"]


@pytest.mark.asyncio
async def test_missing_counter_fails_before_a_model_call_without_implicit_resources():
    batch = frozen_batch()
    provider = StreamProvider(["Fixture answer[D1]."])
    result = await answer(batch, provider)
    assert result["status"] == "failed"
    assert result["error_type"] == "tokenizer_not_configured"
    assert provider.stream_calls == []


@pytest.mark.asyncio
async def test_tampered_hit_text_never_enters_the_model_as_verified_evidence():
    batch = frozen_batch()
    original_quote = batch["hits"][0]["citation"]["quote"]
    batch["hits"][0]["text"] = "UNVERIFIED_TEXT_MUST_NOT_REACH_MODEL"
    provider = StreamProvider(["Fixture answer[D1]."])
    result = await answer(batch, provider, counter=CharacterCounter())
    assert result["status"] in {"failed", "completed", "partial"}
    for call in provider.stream_calls:
        assert "UNVERIFIED_TEXT_MUST_NOT_REACH_MODEL" not in call["prompt"]
        assert original_quote in call["prompt"]
    if not provider.stream_calls:
        assert result["status"] == "failed"


@pytest.mark.asyncio
@pytest.mark.parametrize("field", ["source_id", "source_version_id"])
async def test_hit_identity_must_match_its_frozen_version_and_citation(field):
    batch = frozen_batch()
    batch["hits"][0][field] = "outside-frozen-source"
    provider = StreamProvider(["Fixture answer[D1]."])
    result = await answer(batch, provider, counter=CharacterCounter())
    assert result["status"] == "failed" and provider.stream_calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("value", [True, 1.0])
async def test_provenance_must_match_canonical_json_types_not_python_equality(value):
    batch = frozen_batch()
    batch["snapshot"]["versions"][0]["chunks"][0]["provenance"] = [{"fixture_coordinate": 1}]
    batch["hits"][0]["citation"]["provenance"] = [{"fixture_coordinate": value}]
    provider = StreamProvider(["Fixture answer[D1]."])
    result = await answer(batch, provider, counter=CharacterCounter())
    assert result["status"] == "failed" and provider.stream_calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("mutation", ["owner", "versions", "corpus"])
async def test_answer_cannot_mix_a_different_owner_or_index_scope(mutation):
    batch = frozen_batch()
    if mutation == "owner":
        batch["index_snapshot"]["owner_id"] = "different-owner"
    elif mutation == "versions":
        batch["index_snapshot"]["version_ids"] = ["outside-version"]
    else:
        batch["index_snapshot"]["corpus_snapshot_fingerprint"] = "c" * 64
    provider = StreamProvider(["Fixture answer[D1]."])
    result = await answer(batch, provider, counter=CharacterCounter())
    assert result["status"] == "failed" and provider.stream_calls == []


@pytest.mark.asyncio
async def test_answer_sends_at_most_eight_sources_and_never_validates_unselected_tail_hits():
    batch = frozen_batch(10)
    # The tail is excluded from generation. Its invalid shape must not break
    # the eight selected, independently valid document positions.
    batch["hits"][8]["citation"] = None
    batch["hits"][9]["text"] = "UNSELECTED_TAIL_MARKER"
    provider = StreamProvider(["Fixture answer[D8]."])
    result = await answer(batch, provider, counter=CharacterCounter())
    assert result["status"] in {"completed", "partial"}
    catalog = final_catalog(provider)
    assert [item["id"] for item in catalog] == [f"D{number}" for number in range(1, 9)]
    assert "UNSELECTED_TAIL_MARKER" not in provider.stream_calls[0]["prompt"]
    assert {item["chunk_id"] for item in result["citations"]} == {"fixture-chunk-8"}


@pytest.mark.asyncio
async def test_source_nine_is_not_authorized_merely_because_it_was_retrieved():
    batch = frozen_batch(10)
    provider = StreamProvider(["Unselected source[D9]."])
    result = await answer(batch, provider, counter=CharacterCounter())
    assert len(final_catalog(provider)) == 8
    assert result["status"] == "partial" and result["gaps"]
    assert result["citations"] == []


@pytest.mark.asyncio
async def test_context_audit_hashes_the_actual_full_messages_and_records_final_ids():
    batch = frozen_batch(2)
    before = deepcopy(batch)
    counter = CharacterCounter()
    provider = StreamProvider(["Fixture answer[D1]."])
    result = await answer(batch, provider, counter=counter)
    assert result["status"] in {"completed", "partial"}
    call = provider.stream_calls[0]
    assert call["system"] == COMPOSE_SYSTEM
    serialized = canonical_json(text_chat_messages(call["system"], call["prompt"]))
    metadata = result["context_metadata"]
    assert serialized in counter.seen
    assert metadata["request_sha256"] == hashlib.sha256(serialized.encode("utf-8")).hexdigest()
    assert metadata["total_sizing_tokens"] == len(serialized) <= 12000
    assert metadata["tokenizer_id"] == counter.tokenizer_id
    assert metadata["counting_method"] == counter.counting_method
    assert metadata["kept_citation_ids"] == [item["id"] for item in final_catalog(provider)]
    assert metadata["omitted_citation_ids"] == []
    assert batch == before


@pytest.mark.asyncio
async def test_complete_request_exactly_at_the_input_limit_can_call_the_model():
    counter = RequestBoundaryCounter(12000)
    provider = StreamProvider(["Fixture answer[D1]."])
    result = await answer(frozen_batch(), provider, counter=counter)
    assert result["status"] == "completed" and len(provider.stream_calls) == 1
    assert result["context_metadata"]["total_sizing_tokens"] == 12000


@pytest.mark.asyncio
async def test_necessary_request_over_the_input_limit_is_rejected_without_a_call():
    counter = RequestBoundaryCounter(12001)
    provider = StreamProvider(["Must not be requested[D1]."])
    result = await answer(frozen_batch(), provider, counter=counter)
    assert result["status"] == "failed" and provider.stream_calls == []
    assert counter.request_count <= 3


@pytest.mark.asyncio
async def test_required_question_is_never_silently_trimmed_to_fit_the_input_limit():
    question = "untrimmed-user-input-" + "x" * 15000
    provider = StreamProvider(["Must not be requested[D1]."])
    result = await answer(frozen_batch(), provider, counter=CharacterCounter(), question=question)
    assert result["status"] == "failed" and provider.stream_calls == []


@pytest.mark.asyncio
async def test_a_citation_removed_by_budget_cannot_be_reauthorized_from_original_hits():
    batch = frozen_batch(3)

    class CiteRemovedSource(StreamProvider):
        async def stream_text(self, system, prompt):
            self.stream_calls.append({"system": system, "prompt": prompt})
            selected = {item["id"] for item in json.loads(prompt)["evidence_catalog"]}
            removed = sorted({"D1", "D2", "D3"} - selected)
            assert removed, "the controlled counter must force source pruning"
            yield "This source was omitted[" + removed[0] + "]."

    counter = CatalogCostCounter()
    provider = CiteRemovedSource([])
    result = await answer(batch, provider, counter=counter)
    catalog = final_catalog(provider)
    assert len(catalog) <= 1
    assert result["status"] == "partial" and result["gaps"] and result["citations"] == []
    metadata = result["context_metadata"]
    kept = [item["id"] for item in catalog]
    assert metadata["kept_citation_ids"] == kept
    assert set(metadata["omitted_citation_ids"]) == {"D1", "D2", "D3"} - set(kept)
    assert metadata["total_sizing_tokens"] <= 12000
    version = batch["snapshot"]["versions"][0]
    for entry in catalog:
        citation = entry["citation"]
        assert version["body"][citation["start"]:citation["end"]] == citation["quote"]
        if "text" in entry:
            assert entry["text"] == citation["quote"]
