"""L5d2 tests: answer generation must use frozen evidence and plain text streaming."""

from __future__ import annotations

from copy import deepcopy

import pytest

from techresearch.support.answer import COMPOSE_SYSTEM


def _batch():
    body = "第一段说明 worker 队列。第二段说明任务状态。"
    version_id = "version-a"
    chunk_id = "chunk-a"
    return {
        "snapshot": {
            "owner_id": "owner-a",
            "version_ids": [version_id],
            "fingerprint": "a" * 64,
            "versions": [{
                "source_version_id": version_id,
                "source_id": "source-a",
                "uri": "support://source-a",
                "body": body,
                "artifacts": {"parsed": {"id": "artifact-a"}},
                "chunks": [{
                    "id": chunk_id, "start": 0, "end": len(body), "page": 1,
                    "text": body, "provenance": [],
                }],
            }],
        },
        "index_snapshot": {"fingerprint": "b" * 64, "owner_id": "owner-a", "version_ids": [version_id],
                            "corpus_snapshot_fingerprint": "a" * 64},
        "hits": [{
            "chunk_id": chunk_id, "source_version_id": version_id,
            "source_id": "source-a", "artifact_id": "artifact-a", "text": body,
            "citation": {
                "source_version_id": version_id, "artifact_id": "artifact-a",
                "chunk_id": chunk_id, "start": 0, "end": len(body),
                "quote": body, "page": 1, "provenance": [],
            },
        }],
    }


class StreamProvider:
    embedding_profile = {"model": "fixture", "dimensions": 1024, "profile_version": "fixture"}

    def __init__(self, chunks, *, error=None, usage=None):
        self.chunks = list(chunks)
        self.error = error
        self.usage = usage
        self.stream_calls = []
        self.generate_calls = []
        self.calls = []

    async def stream_text(self, system, prompt):
        self.stream_calls.append({"system": system, "prompt": prompt})
        try:
            for chunk in self.chunks:
                yield chunk
            if self.error is not None:
                raise self.error
        finally:
            self.calls.append({"kind": "chat_stream", "usage": self.usage,
                               "status": "completed" if self.error is None else "failed"})

    async def generate(self, *args, **kwargs):
        self.generate_calls.append((args, kwargs))
        raise AssertionError("answer adapter must not use structured generate")


def answerer():
    from techresearch.support.experiment_answer import SupportVerifiedAnswerService

    class FixtureCounter:
        tokenizer_id = "fixture-character-counter-v1"
        counting_method = "fixture-only-characters"

        def count(self, value):
            return len(value)

    return SupportVerifiedAnswerService(counter=FixtureCounter())


@pytest.mark.asyncio
async def test_answer_uses_plain_text_stream_and_only_frozen_citations():
    batch = _batch()
    before = deepcopy(batch)
    provider = StreamProvider(["结论见[D1]。"], usage={"total_tokens": 12})

    result = await answerer().answer_verified(
        "怎样核对 worker？", batch["hits"], batch["snapshot"], batch["index_snapshot"],
        provider, scheme="vector",
    )

    assert result["status"] == "completed"
    assert result["answer"] == "结论见[D1]。"
    assert result["citations"][0]["chunk_id"] == "chunk-a"
    assert result["gaps"] == []
    assert provider.generate_calls == []
    assert len(provider.stream_calls) == 1
    assert provider.stream_calls[0]["system"] == COMPOSE_SYSTEM
    assert "chunk-a" in provider.stream_calls[0]["prompt"]
    assert batch == before


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", ["结论没有引用。", "结论见[D9]。"])
async def test_unknown_or_missing_citation_is_partial_and_has_no_fake_citation(answer):
    batch = _batch()
    provider = StreamProvider([answer])

    result = await answerer().answer_verified(
        "怎样核对 worker？", batch["hits"], batch["snapshot"], batch["index_snapshot"],
        provider,
    )

    assert result["status"] == "partial"
    assert result["citations"] == []
    assert result["gaps"]


@pytest.mark.parametrize("text", ["结论〈D1〉", "结论【D1】", "结论［D1］", "结论[D1,D1]"])
async def test_experiment_answer_uses_the_same_finite_reference_contract(text):
    batch = _batch()
    result = await answerer().answer_verified("核对", batch["hits"], batch["snapshot"], batch["index_snapshot"], StreamProvider([text]))
    assert result["status"] == "completed" and result["answer"] == text
    assert len(result["citations"]) == 1 and result["citations"][0]["chunk_id"] == "chunk-a"


async def test_experiment_answer_cannot_hide_unknown_group_member_beside_known_single_reference():
    batch = _batch()
    text = "正确[D1]；未提供[D1,D999]"
    result = await answerer().answer_verified("核对", batch["hits"], batch["snapshot"], batch["index_snapshot"], StreamProvider([text]))
    assert result["status"] == "partial" and result["answer"] == text and result["gaps"]


@pytest.mark.asyncio
@pytest.mark.parametrize("mutation", ["version", "range", "quote", "page"])
async def test_invalid_frozen_citation_is_rejected_before_stream(mutation):
    batch = _batch()
    citation = batch["hits"][0]["citation"]
    if mutation == "version":
        citation["source_version_id"] = "other-version"
    elif mutation == "range":
        citation["end"] += 1
    elif mutation == "quote":
        citation["quote"] = "fabricated"
    else:
        citation["page"] = 2
    provider = StreamProvider(["不应调用[D1]。"])

    result = await answerer().answer_verified(
        "怎样核对 worker？", batch["hits"], batch["snapshot"], batch["index_snapshot"],
        provider,
    )

    assert result["status"] == "failed"
    assert result["citations"] == [] and provider.stream_calls == []


@pytest.mark.asyncio
async def test_answer_rejects_index_snapshot_identity_drift_before_stream():
    batch = _batch()
    provider = StreamProvider(["不应调用[D1]。"])
    bad_index = {**batch["index_snapshot"], "corpus_snapshot_fingerprint": "c" * 64}

    result = await answerer().answer_verified(
        "怎样核对 worker？", batch["hits"], batch["snapshot"], bad_index, provider,
    )

    assert result["status"] == "failed" and provider.stream_calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("mutation", ["provenance-number", "provenance-bool", "artifact"])
async def test_answer_rejects_citation_type_or_artifact_drift(mutation):
    batch = _batch()
    citation = batch["hits"][0]["citation"]
    if mutation == "provenance-number":
        citation["provenance"] = [1]
    elif mutation == "provenance-bool":
        citation["provenance"] = [True]
    else:
        citation["artifact_id"] = "other-artifact"
    provider = StreamProvider(["不应调用[D1]。"])

    result = await answerer().answer_verified(
        "怎样核对 worker？", batch["hits"], batch["snapshot"], batch["index_snapshot"], provider,
    )

    assert result["status"] == "failed" and provider.stream_calls == []


@pytest.mark.asyncio
async def test_stream_failure_preserves_committed_text_as_partial_and_usage_unknown():
    batch = _batch()
    provider = StreamProvider(["已收到[D1]"], error=RuntimeError("private provider marker"))

    result = await answerer().answer_verified(
        "怎样核对 worker？", batch["hits"], batch["snapshot"], batch["index_snapshot"],
        provider,
    )

    assert result["status"] == "partial"
    assert result["answer"] == "已收到[D1]"
    assert result["usage"] is None
    assert "private provider marker" not in str(result)


@pytest.mark.asyncio
async def test_usage_accepts_only_safe_nonnegative_integer_counters():
    batch = _batch()
    provider = StreamProvider(["结论见[D1]。"], usage={
        "total_tokens": 7, "prompt_tokens": 3, "completion_tokens": 4,
        "private": {"authorization": "secret"}, "bad": -1,
    })

    result = await answerer().answer_verified(
        "怎样核对 worker？", batch["hits"], batch["snapshot"], batch["index_snapshot"],
        provider,
    )

    assert result["usage"] == {"total_tokens": 7, "input_tokens": 3, "output_tokens": 4}
    assert "authorization" not in str(result)
