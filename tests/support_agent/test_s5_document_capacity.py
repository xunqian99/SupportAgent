"""D16 component/file regressions from sealed first-browser evidence.

These checks do not open a database, call a provider, or certify saved-source
provenance. The sealed D8 executions keep their original outcomes and bytes.
"""

import hashlib
import json
from copy import deepcopy
from pathlib import Path

import pytest

from techresearch.providers import text_chat_messages
from techresearch.support.answer import COMPOSE_SYSTEM, SupportEvidenceCatalog
from techresearch.support.context_budget import (
    ContextBuilder,
    canonical_json,
    expand_compose_observations,
)
from techresearch.support.tokenization import DEFAULT_RESOURCE_DIR, QwenSizingCounter

ROOT = Path(__file__).resolve().parents[2]
FIRST_BROWSER = ROOT / "output/playwright/support-section-lab-first"
SEALED_SHA256 = {
    2: "33f9e7d5c498fa268e9c6454cf992597e72608535539fbe973bc53db35ae7639",
    3: "2fc95745c93c98107a6875275d8a61d9e398ae215658c210521a656692afb69f",
}


def _sealed_execution(number):
    path = FIRST_BROWSER / f"execution-{number}.json"
    raw = path.read_bytes()
    assert hashlib.sha256(raw).hexdigest() == SEALED_SHA256[number]
    saved = json.loads(raw)
    request = next(row for row in saved["model_requests"] if row["method"] == "stream_text")
    prompt = json.loads(next(row["content"] for row in request["messages"] if row["role"] == "user"))
    observations = [deepcopy(event["payload"]) for event in saved["events"]
                    if event["type"] == "observation.recorded"]
    return saved, request, prompt, observations


def _document_identity(citation):
    # File-level identity, independently reconstructed from the saved public
    # fields; unlike source validation, this makes no PostgreSQL claim.
    return json.dumps([citation.get(key) for key in (
        "source_version_id", "artifact_id", "chunk_id", "start", "end", "quote", "page",
    )], ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _component_hit(index):
    text = f"Component document {index}."
    return {"citation": {
        "source_version_id": "component-version", "artifact_id": "component-artifact",
        "chunk_id": f"component-chunk-{index}", "start": 0, "end": len(text),
        "quote": text, "page": None, "provenance": [],
    }}


def _retrieval(name, indices):
    return {"kind": "retrieval", "observation_id": name,
            "query": f"component query {name}", "hits": [_component_hit(index) for index in indices]}


def _assert_sealed_bytes(number):
    assert hashlib.sha256((FIRST_BROWSER / f"execution-{number}.json").read_bytes()).hexdigest() == SEALED_SHA256[number]


def test_first_browser_resume_two_real_batches_keep_all_sixteen_documents_citable():
    _, _, prompt, observations = _sealed_execution(2)
    before = deepcopy(observations)
    assert [len(row["hits"]) for row in observations] == [8, 8]
    raw_identities = [_document_identity(hit["citation"]) for row in observations for hit in row["hits"]]
    assert len(set(raw_identities)) == 16

    catalog = SupportEvidenceCatalog(None, "component-only-first-browser")
    entries, gaps, audit = catalog.build_with_audit(observations, prompt["confirmed_context"])
    assert len(entries) == 16, "the actual second eight-hit batch must not discard the other eight citations"
    assert [entry["id"] for entry in entries] == [f"D{index}" for index in range(1, 17)]
    expected_chunks = [observations[batch]["hits"][index]["citation"]["chunk_id"]
                       for index in range(8) for batch in (1, 0)]
    assert [entry["citation"]["chunk_id"] for entry in entries] == expected_chunks
    assert {_document_identity(entry["citation"]) for entry in entries} == set(raw_identities)
    assert gaps == [] and audit["document_limit"] == 16
    assert audit["selected_document_count"] == 16 and audit["omitted_document_count"] == 0
    assert all(entry["citation"]["position_verified"] is False for entry in entries)
    valid, errors = catalog.revalidate(entries, prompt["confirmed_context"])
    citations, reference_errors = catalog.check_answer(
        "本轮文件组件目录：" + "".join(f"[{entry['id']}]" for entry in entries), valid)
    assert errors == reference_errors == [] and len(citations) == 16
    assert observations == before
    _assert_sealed_bytes(2)


def test_first_browser_cancel_sixteen_raw_hits_keep_fifteen_distinct_including_expiration():
    _, _, prompt, observations = _sealed_execution(3)
    before = deepcopy(observations)
    assert [len(row["hits"]) for row in observations] == [8, 8]
    identities = [_document_identity(hit["citation"]) for row in observations for hit in row["hits"]]
    assert len(identities) == 16 and len(set(identities)) == 15
    assert _document_identity(observations[0]["hits"][5]["citation"]) == _document_identity(observations[1]["hits"][0]["citation"])

    catalog = SupportEvidenceCatalog(None, "component-only-first-browser")
    entries, gaps, audit = catalog.build_with_audit(observations, prompt["confirmed_context"])
    assert len(entries) == 15, "actual Expiration and result_expires hits must survive the D8 defect"
    expected_sources = [(1, 0), (0, 0), (1, 1), (0, 1), (1, 2), (0, 2), (1, 3), (0, 3),
                        (1, 4), (0, 4), (1, 5), (0, 6), (1, 6), (0, 7), (1, 7)]
    assert [entry["citation"]["chunk_id"] for entry in entries] == [
        observations[batch]["hits"][index]["citation"]["chunk_id"] for batch, index in expected_sources]
    assert entries[0]["observation_id"] == observations[1]["observation_id"]
    assert audit["document_candidate_count"] == 16
    assert audit["verified_unique_document_count"] == 15 and audit["duplicate_document_count"] == 1
    assert audit["document_limit"] == 16 and audit["omitted_document_count"] == 0 and gaps == []
    expiration = next(entry for entry in entries if "Expiration" in entry["citation"]["quote"])
    result_expiry = next(entry for entry in entries if "result_expires" in entry["citation"]["quote"])
    assert (expiration["id"], result_expiry["id"]) == ("D11", "D15")
    assert expiration["citation"]["chunk_id"] == "802e7b50-5788-4951-9513-d64844d81ec0"
    assert result_expiry["citation"]["chunk_id"] == "c8efe064-1fbd-47f6-9a7b-5d343071ceea"
    citations, errors = catalog.check_answer(
        f"过期证据[{expiration['id']}]，结果过期证据[{result_expiry['id']}]。", entries)
    assert errors == [] and [row["id"] for row in citations] == ["D11", "D15"]
    assert all(entry["citation"]["position_verified"] is False for entry in entries)
    assert observations == before
    _assert_sealed_bytes(3)


@pytest.mark.parametrize("unique", [16, 17])
def test_component_sixteen_limit_preserves_newest_batch_round_robin_and_real_overflow(unique):
    observations = [_retrieval("old-eight", range(8)), _retrieval("new-eight", range(8, 16))]
    if unique == 17:
        observations.append(_retrieval("newest-one", [16]))
    before = deepcopy(observations)
    entries, gaps, audit = SupportEvidenceCatalog(None, "component-owner").build_with_audit(observations, {})
    assert len(entries) == 16, "D16 is a bounded capacity, not an unbounded catalog or the old D8"
    expected = ([value for pair in zip(range(8, 16), range(8), strict=True) for value in pair] if unique == 16 else
                [16, 8, 0, 9, 1, 10, 2, 11, 3, 12, 4, 13, 5, 14, 6, 15])
    assert [entry["citation"]["chunk_id"] for entry in entries] == [f"component-chunk-{index}" for index in expected]
    assert audit["document_limit"] == 16 and audit["selected_document_count"] == 16
    assert audit["verified_unique_document_count"] == unique
    assert audit["omitted_document_count"] == unique - 16
    assert bool(gaps) is (unique == 17)
    if unique == 17:
        assert audit["omitted_documents"][0]["reason_code"] == "document_limit"
        assert audit["omitted_documents"][0]["identity"]["chunk_id"] == "component-chunk-7"
    assert observations == before


@pytest.mark.parametrize("duplicate", [False, True])
def test_component_validation_is_not_skipped_for_invalid_occurrence_beyond_sixteen(duplicate):
    class ComponentValidator(SupportEvidenceCatalog):
        """Explicit test validation boundary, never saved-source verification."""

        def __init__(self):
            super().__init__(None, "component-owner")
            self.checked = []

        def _document(self, hit):
            self.checked.append(hit["citation"]["chunk_id"])
            if hit["citation"].get("provenance") == {"component-invalid": True}:
                raise ValueError("component_invalid_location")
            return super()._document(hit)

    observation = _retrieval("sixteen-valid-then-invalid", range(16))
    invalid = _component_hit(0 if duplicate else 16)
    invalid["citation"]["provenance"] = {"component-invalid": True}
    observation["hits"].append(invalid)
    before = deepcopy(observation)
    catalog = ComponentValidator()
    entries, gaps, audit = catalog.build_with_audit([observation], {})
    assert len(catalog.checked) == 17, "source verification must run even after capacity is filled"
    assert len(entries) == 16 and audit["document_limit"] == 16
    assert audit["rejected_document_count"] == 1 and audit["omitted_document_count"] == 0
    assert audit["rejected_documents"][0]["reason_code"] == "document_invalid"
    assert audit["verified_document_candidate_count"] == 16 and audit["duplicate_document_count"] == 0
    assert all(entry["observation_id"] == observation["observation_id"] for entry in entries)
    assert all(entry["citation"]["position_verified"] is False for entry in entries)
    assert gaps and observation == before


@pytest.fixture(scope="module")
def actual_qwen_counter():
    return QwenSizingCounter.from_directory(DEFAULT_RESOURCE_DIR)


def _original_history(saved, prompt):
    """Reconstruct runtime.load_message_history from saved original messages.

    The current run's own attempt drafts are not older-run history. The current
    user is included once so ContextBuilder can remove its duplicate as usual.
    """
    current_run_id = saved["accepted"]["run_id"]
    runs = saved["snapshot"]["runs"]
    current = next(run for run in runs if run["id"] == current_run_id)
    prior_ids = {run["id"] for run in runs
                 if (run["created_at"], run["id"]) < (current["created_at"], current["id"])}
    contexts = {run["id"]: run["context_snapshot"] for run in runs}
    messages = []
    for row in saved["snapshot"]["messages"]:
        is_current_user = row["run_id"] == current_run_id and row["role"] == "user"
        is_prior = row["run_id"] in prior_ids and (
            row["role"] == "user" or row["role"] == "assistant" and row["status"] in {"completed", "partial"})
        if is_current_user or is_prior:
            messages.append({
                "role": row["role"], "content": row["content"], "message_id": row["id"],
                "run_id": row["run_id"], "environment_id": contexts[row["run_id"]].get("environment_id"),
                "created_at": row["created_at"],
            })
    assert messages[-1]["role"] == "user" and messages[-1]["content"] == prompt["question"]
    return messages


@pytest.mark.parametrize("number,expected_documents", [(2, 16), (3, 15)])
def test_actual_sixteen_capacity_compose_keeps_complete_question_and_all_documents_under_original_budgets(
    actual_qwen_counter, number, expected_documents,
):
    saved, request, old_prompt, observations = _sealed_execution(number)
    messages = _original_history(saved, old_prompt)
    before = deepcopy((observations, messages))
    entries, gaps, _ = SupportEvidenceCatalog(None, "component-owner").build_with_audit(
        observations, old_prompt["confirmed_context"])
    assert len(entries) == expected_documents and gaps == []
    system = next(row["content"] for row in request["messages"] if row["role"] == "system")
    built = ContextBuilder(actual_qwen_counter).build_compose(
        system=system, question=old_prompt["question"], messages=messages,
        confirmed_context=old_prompt["confirmed_context"], context_revision=old_prompt["context_revision"],
        observations=observations, allowed_tools=old_prompt["allowed_tools"], step=old_prompt["step"],
        limits=old_prompt["limits"], evidence_catalog=entries,
    )
    prompt = json.loads(built.prompt)
    assert prompt["question"] == old_prompt["question"] and prompt["confirmed_context"] == old_prompt["confirmed_context"]
    assert prompt["limits"] == old_prompt["limits"] and prompt["context_revision"] == old_prompt["context_revision"]
    assert [entry["id"] for entry in prompt["evidence_catalog"]] == [entry["id"] for entry in entries]
    assert prompt["evidence_catalog"][-1]["id"] == f"D{expected_documents}"
    assert prompt["evidence_policy"]["allowed_ids"] == [entry["id"] for entry in entries]
    assert built.metadata["omitted_observation_ids"] == [] and built.gaps == []
    restored = expand_compose_observations(prompt)
    assert {row["observation_id"] for row in restored} == {row["observation_id"] for row in observations}
    for row in restored:
        assert actual_qwen_counter.count(json.dumps(row, ensure_ascii=False, separators=(",", ":"))) <= 1000
    assert built.metadata["part_sizing_tokens"]["observations"] <= 4000
    envelope = json.dumps([
        {"role": "system", "content": system}, {"role": "user", "content": built.prompt},
    ], ensure_ascii=False, separators=(",", ":"))
    assert actual_qwen_counter.count(envelope) == built.metadata["total_sizing_tokens"] <= 12000
    assert hashlib.sha256(envelope.encode()).hexdigest() == built.metadata["request_sha256"]
    if number == 3:
        assert any("Expiration" in entry["citation"]["quote"] for entry in prompt["evidence_catalog"])
        assert any("result_expires" in entry["citation"]["quote"] for entry in prompt["evidence_catalog"])
    assert (observations, messages) == before
    _assert_sealed_bytes(number)


def test_optional_history_from_saved_original_text_yields_before_actual_current_d15(actual_qwen_counter):
    saved, request, old_prompt, observations = _sealed_execution(3)
    original_messages = _original_history(saved, old_prompt)
    old_assistant = next(row for row in original_messages if row["role"] == "assistant" and len(row["content"]) > 1000)
    # Explicit stress schedule, not a new real conversation or a new gold answer:
    # every long historical body is copied byte-for-byte from the sealed record.
    messages = [{**deepcopy(old_assistant), "message_id": f"saved-text-stress-{index}"} for index in range(14)]
    messages.append(deepcopy(original_messages[-1]))
    before = deepcopy(messages)
    entries, gaps, _ = SupportEvidenceCatalog(None, "component-owner").build_with_audit(
        observations, old_prompt["confirmed_context"])
    assert len(entries) == 15 and gaps == []
    system = next(row["content"] for row in request["messages"] if row["role"] == "system")
    built = ContextBuilder(actual_qwen_counter).build_compose(
        system=system, question=old_prompt["question"], messages=messages,
        confirmed_context=old_prompt["confirmed_context"], context_revision=old_prompt["context_revision"],
        observations=observations, allowed_tools=old_prompt["allowed_tools"], step=old_prompt["step"],
        limits=old_prompt["limits"], evidence_catalog=entries,
    )
    prompt = json.loads(built.prompt)
    assert len(prompt["messages"]) < 14 and built.metadata["removed_message_ids"]
    assert [entry["id"] for entry in prompt["evidence_catalog"]] == [f"D{index}" for index in range(1, 16)]
    assert prompt["question"] == old_prompt["question"]
    assert built.metadata["omitted_observation_ids"] == [] and built.gaps == []
    assert built.metadata["total_sizing_tokens"] <= 12000
    assert built.metadata["part_sizing_tokens"]["observations"] <= 4000
    assert messages == before
    _assert_sealed_bytes(3)


def test_current_compose_preserves_the_actual_browser_retry_packet(actual_qwen_counter):
    source = ROOT / "output/playwright/support-compose-retrieval-lab-first/execution-4.json"
    raw = source.read_bytes()
    assert hashlib.sha256(raw).hexdigest() == "f03749f91fc07eb5fc51e064aa6c93bd6d7df696cded8c02e265ae05dd0d0d47"
    saved = json.loads(raw)
    request, = [row for row in saved["model_requests"] if row["method"] == "stream_text"]
    original = json.loads(request["messages"][1]["content"])
    observations = [event["payload"] for event in saved["events"] if event["type"] == "observation.recorded"]
    entries = original["evidence_catalog"]
    assert len(observations) == 3 and len(entries) == 15
    inputs = {
        **{key: original[key] for key in
           ("question", "confirmed_context", "context_revision", "allowed_tools", "step", "limits")},
        "messages": _original_history(saved, original),
        "observations": observations,
        "evidence_catalog": entries,
    }
    builder = ContextBuilder(actual_qwen_counter)
    baseline = builder.build_compose(system=request["messages"][0]["content"], **inputs)
    assert baseline.prompt == request["messages"][1]["content"]
    assert baseline.metadata["request_sha256"] == request["request_sha256"]

    current = builder.build_compose(system=COMPOSE_SYSTEM, **inputs)
    assert current.prompt == baseline.prompt
    assert current.evidence_catalog == entries and current.gaps == []
    assert current.metadata["omitted_observation_ids"] == []
    wire = canonical_json(text_chat_messages(COMPOSE_SYSTEM, current.prompt))
    assert current.metadata["total_sizing_tokens"] == actual_qwen_counter.count(wire) <= 12000
    assert current.metadata["request_sha256"] == hashlib.sha256(wire.encode()).hexdigest()
    assert source.read_bytes() == raw
