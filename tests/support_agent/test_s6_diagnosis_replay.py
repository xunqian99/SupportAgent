"""Replay infrastructure fixtures, never a formal model-quality evaluation."""

import importlib
import json
from copy import deepcopy
from pathlib import Path
from uuid import uuid4

import pytest

from techresearch.support.observation_packages import build_observation_package


@pytest.fixture
def replay(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "scripts"))
    return importlib.import_module("support_diagnosis_replay")


@pytest.fixture
def recorded():
    environment, owner = "fixture-env", str(uuid4())
    observed = "2026-11-30T00:00:01+00:00"
    rows = []
    for name, args in [("get_worker_status", {}), ("get_recent_logs", {"service_id": "worker",
        "since": "2026-11-30T00:00:00+00:00", "until": observed, "limit": 200})]:
        result = {"status": "ok", "observed_at": observed}
        result.update({"reachable": True} if name == "get_worker_status" else {"logs": [], "truncated": False})
        rows.append({"kind": "tool", "observation_id": str(uuid4()), "environment_id": environment,
                     "tool_name": name, "arguments": {"environment_id": environment, **args},
                     "result": result, "observed_at": observed, "captured_at": observed})
    return build_observation_package(owner_id=owner, environment_id=environment,
        started_at="2026-11-30T00:00:00+00:00", finished_at="2026-11-30T00:00:02+00:00", observations=rows)


async def test_replay_returns_original_sample_and_does_not_mutate_it(replay, recorded):
    original = deepcopy(recorded)
    tools = replay.FrozenTools(recorded)
    result = await tools.call("get_worker_status", {"environment_id": "fixture-env"})
    assert result == recorded["observations"][0]["result"]
    assert result["observed_at"] == "2026-11-30T00:00:01+00:00" and recorded == original
    assert tools.calls[0]["mode"] == "frozen_replay"


def test_replay_schemas_expose_exact_available_targets_without_observed_facts(replay, recorded):
    tools = replay.FrozenTools(recorded)
    assert tools.schemas["get_recent_logs"]["properties"]["service_id"]["enum"] == ["worker"]
    assert tools.schemas["get_worker_status"]["properties"]["environment_id"]["enum"] == ["fixture-env"]
    assert "observed_at" not in json.dumps(tools.schemas) and "reachable" not in json.dumps(tools.schemas)


async def test_missing_target_is_explicit_and_never_fabricates_a_sample(replay, recorded):
    tools = replay.FrozenTools(recorded)
    with pytest.raises(replay.ReplayUnavailable):
        await tools.call("check_database_connection", {"environment_id": "fixture-env"})
    assert tools.calls[-1]["mode"] == "lookup_unavailable" and "result" not in tools.calls[-1]


async def test_replay_still_enforces_environment_and_time_scope(replay, recorded):
    from techresearch.support.diagnostic_mcp import DiagnosticError

    tools = replay.FrozenTools(recorded)
    with pytest.raises(DiagnosticError):
        await tools.call("get_worker_status", {"environment_id": "another-owner-environment"})
    with pytest.raises(DiagnosticError):
        await tools.call("get_recent_logs", {"environment_id": "fixture-env", "service_id": "worker",
            "since": "2026-11-30T00:00:00Z", "until": "2026-11-30T01:00:00Z", "limit": 50})
    assert tools.calls == []


def review_case():
    return {"case": {"id": "dev-diag-01", "category": "diagnosis", "question": "检查当前任务", "required_points": ["核对事实"]},
            "review": {"human_reviewed": False, "decision": None, "reviewer": None, "reviewed_at": None,
                       "notes": "", "points": [{"point": "核对事实", "chunk_ids": [], "observation_ids": [],
                            "supplemental_paths": [], "supported": None, "gap": ""}]}}


def test_unsigned_review_stays_blocked_without_selecting_any_gold(replay):
    source = review_case()
    before = deepcopy(source)
    with pytest.raises(ValueError, match="human_review_required"):
        replay.validate_human_case(source, source, allowed_chunks=[], allowed_observations=[], allowed_supplements=[])
    assert source == before


def test_claimed_review_cannot_change_question_or_borrow_other_case_evidence(replay):
    source = review_case()
    signed = deepcopy(source)
    signed["review"].update(human_reviewed=True, decision="supported", reviewer="Explicit test fixture reviewer",
                            reviewed_at="2026-11-30T00:00:00+00:00", notes="Synthetic declaration for validator testing")
    signed["review"]["points"][0].update(supported=True, observation_ids=["another-case-observation"])
    with pytest.raises(ValueError, match="point_evidence_outside_case"):
        replay.validate_human_case(source, signed, allowed_chunks=[], allowed_observations=["this-case"], allowed_supplements=[])
    signed["case"]["question"] = "changed"
    with pytest.raises(ValueError, match="review_source_changed"):
        replay.validate_human_case(source, signed, allowed_chunks=[], allowed_observations=[], allowed_supplements=[])


async def test_fixed_and_react_keep_both_rows_and_do_not_pass_review_notes_to_model(replay, recorded, support_sizing_counter):
    from techresearch.support.answer import SupportEvidenceCatalog

    class Retrieval:
        async def search(self, *args, **kwargs):
            return []

    prompts = []

    class Provider:
        calls = []

        def __init__(self):
            self.actions = iter([{"kind": "call_tool", "tool_name": "get_worker_status", "arguments": {"environment_id": "fixture-env"}},
                                 {"kind": "finish", "answer": "这是明确的离线测试"}])

        async def generate(self, system, prompt, schema):
            prompts.append(prompt)
            return schema.model_validate(next(self.actions))

        async def stream_text(self, system, prompt):
            prompts.append(prompt)
            entries = json.loads(prompt)["evidence_catalog"]
            yield "这是测试夹具输出" + "".join(f"[{e['id']}]" for e in entries)

    case = review_case()
    case["review"]["notes"] = "PRIVATE_REVIEW_ROOT_CAUSE_NEVER_FOR_MODEL"
    rows = await replay.run_comparison([case], {"dev-diag-01": recorded}, provider_factory=lambda *_: Provider(),
        retrieval=Retrieval(), owner_id="fixture-owner", counter=support_sizing_counter, catalog=SupportEvidenceCatalog(None, "fixture-owner"))
    assert len(rows) == 2 and {r["arm"] for r in rows} == {"fixed_workflow", "react"}
    assert all(r["status"] == "completed" and r["actual_mcp_transport_calls"] == 0 and r["human_quality"] is None for r in rows), [{k: r.get(k) for k in ("arm", "status", "error", "gaps")} for r in rows]
    assert {row["compose_provenance"]["route"] for row in rows} == {"legacy_free_text"}
    assert len({row["compose_provenance"]["system_sha256"] for row in rows}) == 1
    assert all("PRIVATE_REVIEW_ROOT_CAUSE" not in prompt for prompt in prompts)


async def test_failure_keeps_denominator_and_safe_error(replay, recorded, support_sizing_counter):
    class Retrieval:
        async def search(self, *args, **kwargs):
            raise RuntimeError("PRIVATE_PROVIDER_ERROR_BODY")

    class Provider:
        calls = [{"kind": "chat", "status": "failed", "raw_response": "PRIVATE_PROVIDER_ERROR_BODY"}]

        async def generate(self, *args):
            raise RuntimeError("PRIVATE_PROVIDER_ERROR_BODY")

    rows = await replay.run_comparison([review_case()], {"dev-diag-01": recorded}, provider_factory=lambda *_: Provider(),
        retrieval=Retrieval(), owner_id="fixture-owner", counter=support_sizing_counter, catalog=None)
    assert len(rows) == 2 and all(r["status"] == "failed" for r in rows)
    assert "PRIVATE_PROVIDER_ERROR_BODY" not in json.dumps(rows)
