"""Real saved attachments must yield to current replay facts, without leaking review data."""

import importlib
import json
from copy import deepcopy
from dataclasses import replace
from pathlib import Path

import pytest

from techresearch.support.answer import SupportEvidenceCatalog
from techresearch.support.context_budget import ContextBudgetError, ContextBuilder, canonical_json
from techresearch.support.observation_packages import load_observation_package
from techresearch.support.tokenization import DEFAULT_RESOURCE_DIR, QwenSizingCounter

from .test_s4_context_budget import CharacterCounter

ROOT = Path(__file__).resolve().parents[2]
BUNDLE = ROOT / "artifacts/support-agent/S6/B07-60-review-evidence-fifth"


@pytest.fixture
def replay(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    return importlib.import_module("support_diagnosis_replay")


def actual_case(name):
    book = json.loads((BUNDLE / "review.json").read_text(encoding="utf-8"))
    case = next(row for row in book["cases"] if row["case"]["id"] == name)
    reference = next(p for p in case["actual_runtime_packages"] if p["phase"] == case["evaluation_package_phase"])
    raw = json.loads((BUNDLE / reference["path"] / "package.json").read_text(encoding="utf-8"))
    package = load_observation_package(BUNDLE / reference["path"], owner_id=raw["owner_id"], environment_id=raw["environment_id"])
    return case, package


@pytest.mark.parametrize("name", ["dev-diag-07", "dev-diag-08"])
async def test_actual_history_is_separate_and_current_worker_queue_reach_both_arms(replay, name):
    case, package = actual_case(name)
    before = deepcopy(case)
    captures = {"fixed_workflow": [], "react": []}

    class Retrieval:
        async def search(self, owner, query, provider, **kwargs):
            return []

    class Provider:
        calls = []

        def __init__(self, arm):
            self.arm = arm
            self.actions = iter([{"kind": "call_tool", "tool_name": tool,
                                  "arguments": next(o["arguments"] for o in package["observations"] if o["tool_name"] == tool)}
                                 for tool in ["get_worker_status", "get_queue_status"]] + [{"kind": "finish", "answer": "fixture"}])

        async def generate(self, system, prompt, schema):
            captures[self.arm].append(json.loads(prompt))
            return schema.model_validate(next(self.actions))

        async def stream_text(self, system, prompt):
            data = json.loads(prompt)
            captures[self.arm].append(data)
            yield "Explicit component output" + "".join(f"[{entry['id']}]" for entry in data["evidence_catalog"])

    rows = await replay.run_comparison([case], {name: package}, provider_factory=lambda _, arm: Provider(arm),
        retrieval=Retrieval(), owner_id=package["owner_id"], counter=QwenSizingCounter.from_directory(DEFAULT_RESOURCE_DIR),
        catalog=SupportEvidenceCatalog(None, package["owner_id"]))
    assert len(rows) == 2 and all(row["answer"] for row in rows)
    for arm, prompts in captures.items():
        last = prompts[-1]
        assert len(last["question"]) < 1000, "historical JSON still occupies the protected question"
        assert last["provided_evidence"]["recorded_http_response"] == case["provided_evidence"]["recorded_http_response"]
        assert "historical_mcp_packages" not in last["provided_evidence"]
        assert last["provided_history"]
        assert {"get_worker_status", "get_queue_status"} <= {o["tool_name"] for o in last["observations"] if o["kind"] == "tool"}, arm
        assert QwenSizingCounter.from_directory(DEFAULT_RESOURCE_DIR).count(canonical_json(last["provided_history"])) <= 4000
    assert rows[0]["provided_evidence_sha256"] == rows[1]["provided_evidence_sha256"]
    assert case == before


def build(provided, observations=None, question="当前队列如何"):
    return ContextBuilder(CharacterCounter()).build_compose(system="s", question=question, messages=[],
        confirmed_context={}, context_revision=1, observations=observations or [], allowed_tools=[], step=1, limits={},
        provided_evidence=provided)


def history():
    return {"package_id": "old-package", "fingerprint": "a" * 64, "environment_id": "env",
        "origin": "actual_preceding_mcp_package_historical_attachment", "started_at": "2026-11-30T00:00:00Z",
        "finished_at": "2026-11-30T00:00:01Z", "observations": [
            {"observation_id": "old-queue", "tool_name": "get_queue_status", "arguments": {"environment_id": "env"},
             "result": {"depth": 1}, "observed_at": "2026-11-30T00:00:01Z"},
            {"observation_id": "old-log", "tool_name": "get_recent_logs", "arguments": {"service_id": "worker"},
             "result": {"logs": [{"event": "task.received", "task_id": "old", "detail": "x" * 6000}]},
             "observed_at": "2026-11-30T00:00:01Z"}]}


def test_history_omissions_are_explicit_and_never_enter_current_catalog():
    provided = {"recorded_http_response": {"http_status": 202, "body": {"status": "accepted"}},
                "historical_mcp_packages": [history()]}
    before = deepcopy(provided)
    built = build(provided)
    data = json.loads(built.prompt)
    assert data["provided_evidence"] == {"recorded_http_response": provided["recorded_http_response"]}
    assert data["observations"] == []
    assert data["provided_history"][0]["package_id"] == "old-package"
    assert built.metadata["omitted_provided_observation_ids"] == []
    assert built.metadata["truncated_provided_observation_ids"] == ["old-log"]
    assert built.gaps and provided == before


def test_optional_history_cannot_evict_a_current_observation_that_fits():
    current = {"observation_id": "now", "kind": "tool", "tool_name": "get_queue_status", "result": {"depth": 2, "detail": "x" * 280}}
    protected = {"recorded_http_response": {"http_status": 202}}
    baseline = build(protected, [current], question="q" * 10800)
    assert json.loads(baseline.prompt)["observations"] == [current]
    built = build({**protected, "historical_mcp_packages": [history()]}, [current], question="q" * 10800)
    data = json.loads(built.prompt)
    assert data["observations"] == [current]
    assert not data["provided_history"]
    assert not built.metadata["omitted_observation_ids"]
    assert set(built.metadata["omitted_provided_observation_ids"]) == {"old-log", "old-queue"}


def test_current_public_record_is_protected_instead_of_silently_truncated():
    with pytest.raises(ContextBudgetError):
        build({"recorded_http_response": {"body": "x" * 13000}})


@pytest.mark.parametrize("mutation", ["environment", "future", "naive_time", "future_observation", "other_target_environment"])
async def test_invalid_historical_scope_fails_both_rows_before_provider_calls(replay, mutation):
    case, package = actual_case("dev-diag-07")
    item = case["provided_evidence"]["historical_mcp_packages"][0]
    if mutation == "environment":
        item["environment_id"] = "other-environment"
    elif mutation == "future":
        item["finished_at"] = "2099-01-01T00:00:00Z"
    elif mutation == "naive_time":
        item["finished_at"] = "2026-01-01T00:00:00"
    elif mutation == "future_observation":
        item["observations"][0]["observed_at"] = "2099-01-01T00:00:00Z"
    else:
        item["observations"][0]["arguments"]["environment_id"] = "other-environment"
    called = []

    def factory(*args):
        called.append(args)
        raise AssertionError("provider must not be constructed")

    rows = await replay.run_comparison([case], {case["case"]["id"]: package}, provider_factory=factory,
        retrieval=None, owner_id=package["owner_id"], counter=CharacterCounter(), catalog=None)
    assert len(rows) == 2 and all(row["status"] == "failed" for row in rows)
    assert called == []


async def test_fixed_workflow_audits_observations_removed_when_the_full_request_is_tight(replay):
    _, package = actual_case("dev-diag-07")
    captured = []

    class Retrieval:
        async def search(self, *args, **kwargs):
            return []

    class Provider:
        async def stream_text(self, system, prompt):
            data = json.loads(prompt)
            captured.append(data)
            yield "Explicit fixture" + "".join(f"[{entry['id']}]" for entry in data["evidence_catalog"])

    # Force whole-request pressure even when the recorded observations fit the
    # local observation region with shared environment fields.
    question = "当前状态 " + "x" * 8700
    result = await replay.fixed_workflow(question, package, provider=Provider(), retrieval=Retrieval(),
        owner_id=package["owner_id"], counter=CharacterCounter(), catalog=SupportEvidenceCatalog(None, package["owner_id"]))
    original = {row["observation_id"] for row in package["observations"]}
    kept = {row["observation_id"] for row in captured[0]["observations"]}
    assert captured[0]["question"] == question
    assert original - kept
    assert original - kept <= set(result["context_metadata"]["omitted_observation_ids"])
    assert result["gaps"] and result["status"] == "partial"


async def test_fixed_workflow_revalidates_compact_runtime_references_with_full_identity(replay, monkeypatch):
    _, package = actual_case("dev-diag-07")
    original_build = ContextBuilder.build_compose
    headers = {"environment_id", "tool_name", "observed_at"}
    context_gaps = []

    def compact_build(builder, **inputs):
        built = original_build(builder, **inputs)
        context_gaps.extend(built.gaps)
        packet = json.loads(built.prompt)
        packet["evidence_catalog"] = [
            {key: value for key, value in entry.items() if key not in headers}
            if entry["kind"] == "runtime" else entry for entry in packet["evidence_catalog"]
        ]
        return replace(built, prompt=canonical_json(packet))

    class Retrieval:
        async def search(self, *args, **kwargs):
            return []

    class Provider:
        async def stream_text(self, system, prompt):
            rows = json.loads(prompt)["evidence_catalog"]
            assert rows and not headers.intersection(rows[0])
            yield f"Explicit fixture [{rows[0]['id']}]"

    monkeypatch.setattr(ContextBuilder, "build_compose", compact_build)
    result = await replay.fixed_workflow(
        "当前状态", package, provider=Provider(), retrieval=Retrieval(),
        owner_id=package["owner_id"], counter=CharacterCounter(),
        catalog=SupportEvidenceCatalog(None, package["owner_id"]),
    )
    assert result["gaps"] == context_gaps
    assert len(result["citations"]) == 1
    assert headers <= result["citations"][0].keys()
    assert result["citations"][0]["environment_id"] == package["environment_id"]
