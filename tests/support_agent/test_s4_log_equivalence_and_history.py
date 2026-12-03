"""Real redundant logs and prior samples retain facts without widening total input."""

import importlib
import json
from copy import deepcopy
from pathlib import Path

import pytest

from techresearch.support.answer import COMPOSE_SYSTEM, SupportEvidenceCatalog
from techresearch.support.context_budget import ContextBuilder, expand_compose_observations
from techresearch.support.tokenization import DEFAULT_RESOURCE_DIR, QwenSizingCounter

S6 = Path(__file__).resolve().parents[2] / "artifacts/support-agent/S6"


def build(raw, *, question="当前任务状态", provided=None, context=None, entries=None):
    return ContextBuilder(QwenSizingCounter.from_directory(DEFAULT_RESOURCE_DIR)).build_compose(
        system=COMPOSE_SYSTEM, question=question, messages=[], confirmed_context=context or {},
        context_revision=1, observations=raw, allowed_tools=[], step=1, limits={},
        evidence_catalog=entries, provided_evidence=provided)


def test_actual_redundant_api_samples_fit_and_preserve_provenance_with_document_once():
    saved = json.loads((S6 / "B07-L6c-qwen4-live-fourth/F03-agent.json").read_text(encoding="utf-8"))
    request = next(r for r in saved["model_requests"] if r["method"] == "stream_text")
    actual = json.loads(request["messages"][1]["content"])
    raw = [e["payload"] for e in saved["events"] if e["type"] == "observation.recorded"]
    before = deepcopy(raw)
    built = build(raw, question=actual["question"], context=actual["confirmed_context"], entries=actual["evidence_catalog"])
    prompt = json.loads(built.prompt)
    kept = expand_compose_observations(prompt)
    assert not built.metadata["omitted_observation_ids"]
    assert {o["observation_id"] for o in kept} == {o["observation_id"] for o in raw}
    api = [o for o in raw if o.get("tool_name") == "get_recent_logs" and o["arguments"]["service_id"] == "api"]
    assert len(api) == 2 and [o["arguments"]["limit"] for o in api] == [100, 200]
    for original in api:
        assert next(o for o in kept if o["observation_id"] == original["observation_id"]) == original
    assert not prompt.get("equivalent_log_samples")
    # Actual inputs now fit together. Still verify the saved duplicate's source
    # mapping when only its later, complete representative is retained.
    old, new = api
    equivalent = ContextBuilder(QwenSizingCounter.from_directory(DEFAULT_RESOURCE_DIR))._equivalent_logs(api, [new])
    assert len(equivalent) == 1 and equivalent[0]["observation_id"] == old["observation_id"]
    assert equivalent[0]["represented_by_observation_id"] == new["observation_id"]
    assert equivalent[0]["observed_at"] == old["observed_at"]
    assert equivalent[0]["arguments"] == old["arguments"]
    assert new["result"]["logs"] == old["result"]["logs"]
    assert not built.gaps and prompt["context_gaps"] == []
    assert "equivalent_log_observation_ids" not in built.metadata
    assert raw == before and built.metadata["total_sizing_tokens"] <= 12000


@pytest.mark.parametrize("mutation", [None, "event", "coverage", "environment", "window", "earlier", "partial_rows"])
def test_only_complete_later_equivalent_log_can_cover_an_omitted_sample(mutation):
    template = {"kind": "tool", "tool_name": "get_recent_logs", "environment_id": "env",
        "arguments": {"environment_id": "env", "service_id": "api", "since": "2026-12-01T00:00:00Z", "until": "2026-12-01T00:01:00Z", "limit": 100},
        "observed_at": "2026-12-01T00:01:01Z", "result": {"status": "ok", "observed_at": "2026-12-01T00:01:01Z", "logs": [{"event": "published", "task_id": "task"}], "truncated": False}}
    old = {**deepcopy(template), "observation_id": "old"}
    new = {**deepcopy(template), "observation_id": "new", "observed_at": "2026-12-01T00:01:02Z"}
    new["result"]["observed_at"] = new["observed_at"]
    new["arguments"]["limit"] = 200
    new["arguments"]["since"] = "2026-12-01T00:00:00+00:00"
    candidate = deepcopy(new)
    if mutation == "event":
        new["result"]["logs"][0]["event"] = "failed"
        candidate = deepcopy(new)
    elif mutation == "coverage":
        new["result"]["truncated"] = True
        candidate = deepcopy(new)
    elif mutation == "environment":
        new["arguments"]["environment_id"] = "other"
        candidate = deepcopy(new)
    elif mutation == "window":
        new["arguments"]["until"] = "2026-12-01T00:02:00Z"
        candidate = deepcopy(new)
    elif mutation == "earlier":
        new["observed_at"] = "2026-12-01T00:00:59Z"
        candidate = deepcopy(new)
    elif mutation == "partial_rows":
        candidate.pop("result")
        candidate.update(truncated_for_context=True, log_entries=[], result_metadata={"status": "ok"}, omitted_log_count=1)
    covered = ContextBuilder(QwenSizingCounter.from_directory(DEFAULT_RESOURCE_DIR))._equivalent_logs([old, new], [candidate])
    assert bool(covered) is (mutation is None)


@pytest.mark.parametrize("case_id", ["dev-diag-07", "dev-diag-08"])
def test_actual_historical_queue_and_worker_states_fit_with_all_current_observations(case_id, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "scripts"))
    replay = importlib.import_module("support_diagnosis_replay")
    bundle = S6 / "B07-60-review-evidence-fifth"
    book = json.loads((bundle / "review.json").read_text(encoding="utf-8"))
    case = next(c for c in book["cases"] if c["case"]["id"] == case_id)
    ref = next(p for p in case["actual_runtime_packages"] if p["phase"] == case["evaluation_package_phase"])
    package = json.loads((bundle / ref["path"] / "package.json").read_text(encoding="utf-8"))
    question, provided = replay.replay_inputs(case, package)
    tools = replay.FrozenTools(package)
    entries, _ = SupportEvidenceCatalog(None, package["owner_id"]).build(package["observations"], tools.context)
    built = build(package["observations"], question=question, provided=provided, context=tools.context, entries=entries)
    prompt = json.loads(built.prompt)
    for old in prompt["provided_history"]:
        assert {"get_queue_status", "get_worker_status"} <= {o["tool_name"] for o in old["observations"]}
    assert len(prompt["provided_history"]) == 2
    assert not built.metadata["omitted_observation_ids"]
    depths = [o["result"]["depth"] for g in prompt["provided_history"] for o in g["observations"] if o["tool_name"] == "get_queue_status"]
    assert depths == ([0, 1] if case_id == "dev-diag-07" else [1, 0])
    assert built.metadata["total_sizing_tokens"] <= 12000
