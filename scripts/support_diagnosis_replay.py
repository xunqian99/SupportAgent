"""Frozen real observations for a fixed-workflow/ReAct comparison.

This module makes no connections at import. Replayed tools never contact a Lab
and never convert an unavailable lookup into a fabricated runtime observation.
The caller supplies a verified retriever, real provider and saved-source catalog.
Human-reviewed inputs and answer-quality review are separate gates.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from copy import deepcopy
from datetime import UTC, datetime
from time import monotonic
from uuid import uuid4


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def fingerprint(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def compose_provenance():
    """Describe the exact composer used by both replay arms.

    The replay deliberately keeps the existing free-text composer because the
    frozen rubric includes component and timeline cases that require the full
    recorded evidence packet. This explicit binding prevents a later task
    diagnosis renderer from being introduced without changing the experiment
    conditions and freeze identity.
    """
    from techresearch.support.answer import COMPOSE_SYSTEM

    return {
        "route": "legacy_free_text",
        "format": "text_stream_v1",
        "system_sha256": hashlib.sha256(COMPOSE_SYSTEM.encode("utf-8")).hexdigest(),
    }


class ReplayUnavailable(ValueError):
    """The frozen recording contains no observation for this exact target."""


def validate_human_case(source, reviewed, *, allowed_chunks, allowed_observations, allowed_supplements):
    """Validate declarations and evidence membership; never sign or choose gold."""
    if set(source) != set(reviewed) or any(source[k] != reviewed[k] for k in source if k != "review"):
        raise ValueError("review_source_changed")
    if source.get("case", {}).get("category") != "diagnosis":
        raise ValueError("diagnosis_case_required")
    review = reviewed.get("review", {})
    if (review.get("human_reviewed") is not True or review.get("decision") != "supported"
            or not isinstance(review.get("reviewer"), str) or not review["reviewer"].strip()
            or not isinstance(review.get("notes"), str) or not review["notes"].strip()):
        raise ValueError("human_review_required")
    try:
        date = datetime.fromisoformat(review["reviewed_at"].replace("Z", "+00:00"))
        if date.utcoffset() is None:
            raise ValueError
    except (KeyError, ValueError, TypeError, AttributeError):
        raise ValueError("review_timestamp_required") from None
    points = review.get("points")
    expected = source["case"]["required_points"]
    if not isinstance(points, list) or len(points) != len(expected):
        raise ValueError("point_reviews_required")
    for text, point in zip(expected, points, strict=True):
        if (point.get("point") != text or point.get("supported") is not True or point.get("gap") != ""
                or set(point) != {"point", "chunk_ids", "observation_ids", "supplemental_paths", "supported", "gap"}):
            raise ValueError("point_review_incomplete")
        for field, allowed in (("chunk_ids", allowed_chunks), ("observation_ids", allowed_observations),
                               ("supplemental_paths", allowed_supplements)):
            values = point[field]
            if (not isinstance(values, list) or any(not isinstance(v, str) for v in values)
                    or len(values) != len(set(values)) or not set(values) <= set(allowed)):
                raise ValueError("point_evidence_outside_case")
        if not any(point[field] for field in ("chunk_ids", "observation_ids", "supplemental_paths")):
            raise ValueError("point_evidence_required")
    return deepcopy(reviewed)


class FrozenTools:
    """Only serve a real result from the selected package; no network fallback."""

    def __init__(self, package):
        from techresearch.support.diagnostic_contracts import tool_schemas
        from techresearch.support.observation_packages import validate_observation_package

        self.package = validate_observation_package(package, owner_id=package["owner_id"], environment_id=package["environment_id"])
        self.schemas = tool_schemas()
        for name, schema in self.schemas.items():
            properties = schema["properties"]
            properties["environment_id"]["enum"] = [package["environment_id"]]
            for field in ("service_id", "queue_name", "dependency_id"):
                if field in properties:
                    properties[field]["enum"] = sorted({o["arguments"][field] for o in package["observations"]
                        if o["tool_name"] == name and field in o["arguments"]})
        self.calls = []
        logs = [o for o in package["observations"] if o["tool_name"] == "get_recent_logs"]
        windows = {(o["arguments"]["since"], o["arguments"]["until"]) for o in logs}
        if len(windows) != 1:
            raise ValueError("one_recorded_log_window_required")
        since, until = next(iter(windows))
        self.context = {"environment_id": package["environment_id"], "time_range": {"since": since, "until": until}}

    async def call(self, name, arguments):
        from techresearch.support.diagnostic_contracts import TOOL_ARGUMENTS
        from techresearch.support.mcp_client import ScopedDiagnosticTools

        if name not in TOOL_ARGUMENTS:
            raise ReplayUnavailable("unregistered_replay_tool")
        clean = ScopedDiagnosticTools._arguments(self, name, arguments)
        expected = deepcopy(clean)
        expected.pop("limit", None)
        for original in self.package["observations"]:
            if original["tool_name"] != name:
                continue
            target = deepcopy(original["arguments"])
            target.pop("limit", None)
            # Datetime spellings may differ while denoting the same bound.
            if name == "get_recent_logs":
                for values in (expected, target):
                    for field in ("since", "until"):
                        values[field] = datetime.fromisoformat(values[field].replace("Z", "+00:00")).astimezone(UTC).isoformat()
            if canonical(target) != canonical(expected):
                continue
            result = deepcopy(original["result"])
            if name == "get_recent_logs" and isinstance(result.get("logs"), list):
                limit = clean.get("limit", 50)
                if len(result["logs"]) > limit:
                    result["logs"] = result["logs"][:limit]
                    result["truncated"] = True
            self.calls.append({"tool_name": name, "arguments": deepcopy(clean),
                               "original_observation_id": original["observation_id"],
                               "original_result_sha256": fingerprint(original["result"]),
                               "returned_result_sha256": fingerprint(result), "mode": "frozen_replay"})
            return result
        self.calls.append({"tool_name": name, "arguments": deepcopy(clean), "mode": "lookup_unavailable"})
        raise ReplayUnavailable("recorded_target_or_window_unavailable")


class MemoryAnswer:
    """Experiment output only; it does not claim durable product streaming."""

    def __init__(self, catalog):
        self.catalog = catalog

    async def collect(self, source):
        pieces, gaps = [], []
        try:
            async for piece in source:
                pieces.append(piece)
        except asyncio.CancelledError:
            raise
        except Exception:
            gaps.append("供应商文本流未正常结束")
        finally:
            await source.aclose()
        return {"status": "partial" if gaps else "completed", "content": "".join(pieces), "gaps": gaps, "message_id": None}


async def fixed_workflow(question, package, *, provider, retrieval, owner_id, counter, catalog, retrieval_query=None, provided_evidence=None):
    from techresearch.support.answer import COMPOSE_SYSTEM
    from techresearch.support.context_budget import ContextBuilder

    tools = FrozenTools(package)
    query = question if retrieval_query is None else retrieval_query
    hits = await retrieval.search(owner_id, query, provider, scheme="hybrid")
    observations = [{"kind": "retrieval", "observation_id": str(uuid4()), "query": query, "hits": hits[:8]}]
    # The fixed arm consumes each recorded acquisition once in original order.
    # The ReAct arm has the same available targets and upper budgets.
    for observation in package["observations"]:
        await tools.call(observation["tool_name"], observation["arguments"])
        observations.append(deepcopy(observation))
    limits = {"max_steps": 12, "max_tool_calls": 20}
    common = dict(system=COMPOSE_SYSTEM, question=question, messages=[], confirmed_context=tools.context,
                  context_revision=1, observations=observations, allowed_tools=sorted(tools.schemas),
                  step=1, limits=limits, provided_evidence=provided_evidence)
    builder = ContextBuilder(counter)
    entries, gaps = catalog.build(observations, tools.context)
    built = builder.build_compose(**common, evidence_catalog=entries)
    composed = await MemoryAnswer(catalog).collect(provider.stream_text(COMPOSE_SYSTEM, built.prompt))
    valid, validation = catalog.revalidate(built.evidence_catalog, tools.context)
    citations, reference_gaps = catalog.check_answer(composed["content"], valid)
    gaps = list(dict.fromkeys([*gaps, *built.gaps, *composed["gaps"], *validation, *reference_gaps]))
    return {"status": "partial" if gaps else "completed", "answer": composed["content"], "citations": citations,
            "gaps": gaps, "steps": 0, "tool_calls": 1 + len(tools.calls), "replay_calls": tools.calls,
            "context_metadata": built.metadata, "compose_provenance": compose_provenance()}


async def react_workflow(question, package, *, provider, retrieval, owner_id, counter, catalog, provided_evidence=None):
    from techresearch.support.agent import SupportReActEngine

    tools, events = FrozenTools(package), []
    engine = SupportReActEngine(provider, retrieval, tools, owner_id=owner_id,
                               allowed_tools=set(tools.schemas), counter=counter)
    engine.answer_sink = MemoryAnswer(catalog)
    result = await engine.run(question, confirmed_context=tools.context, context_revision=1,
                              provided_evidence=provided_evidence,
                              max_steps=12, max_tool_calls=20,
                              event_hook=lambda kind, payload: events.append({"type": kind, "payload": deepcopy(payload)}))
    return {"status": result.status, "answer": result.answer, "question": result.question, "citations": result.citations,
            "gaps": result.gaps, "steps": result.steps, "tool_calls": result.tool_calls,
            "replay_calls": tools.calls, "events": events, "compose_provenance": compose_provenance()}


def replay_inputs(case, package):
    provided = deepcopy(case.get("provided_evidence") or {})
    if type(provided) is not dict or type(provided.get("historical_mcp_packages", [])) is not list:
        raise ValueError("invalid_provided_evidence")

    def timestamp(value):
        date = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if date.utcoffset() is None:
            raise ValueError("historical_timezone_required")
        return date

    earliest = min(timestamp(row["captured_at"]) for row in package["observations"])
    for old in provided.get("historical_mcp_packages", []):
        if (old.get("environment_id") != package["environment_id"]
                or old.get("origin") != "actual_preceding_mcp_package_historical_attachment"
                or timestamp(old["started_at"]) > timestamp(old["finished_at"])
                or timestamp(old["finished_at"]) > earliest):
            raise ValueError("historical_package_scope_or_time")
        for observation in old["observations"]:
            arguments_environment = observation.get("arguments", {}).get("environment_id", package["environment_id"])
            if observation.get("environment_id", arguments_environment) != package["environment_id"] or arguments_environment != package["environment_id"]:
                raise ValueError("historical_observation_scope")
            observed_at = timestamp(observation["observed_at"])
            if not timestamp(old["started_at"]) <= observed_at <= timestamp(old["finished_at"]):
                raise ValueError("historical_observation_time")
    question = (case["case"]["question"] + f" 环境为 {package['environment_id']}；"
                "组件为Celery、Redis消息代理与PostgreSQL业务结果库。当前使用已声明时间窗的真实历史观察回放，不能声称是现在的实时状态。")
    return question, provided


async def run_comparison(cases, packages, *, provider_factory, retrieval, owner_id, counter, catalog):
    """Keep every selected case x arm, including failure and unknown usage."""
    rows = []
    for ordinal, case in enumerate(cases):
        arms = ("fixed_workflow", "react") if ordinal % 2 == 0 else ("react", "fixed_workflow")
        for arm in arms:
            case_id = case["case"]["id"]
            package = packages[case_id]
            provider = None
            started = monotonic()
            row = {"case_id": case_id, "arm": arm, "mode": "frozen_observation_replay",
                   "actual_mcp_transport_calls": 0, "human_quality": None, "formal_quality_evaluation": False,
                   "package_fingerprint": package["fingerprint"],
                   "compose_provenance": compose_provenance()}
            try:
                question, provided = replay_inputs(case, package)
                row.update(input_question_sha256=hashlib.sha256(question.encode()).hexdigest(),
                           provided_evidence_sha256=fingerprint(provided))
                provider = provider_factory(case_id, arm)
                async with asyncio.timeout(300):
                    function = fixed_workflow if arm == "fixed_workflow" else react_workflow
                    extra = {"retrieval_query": case["case"]["question"]} if arm == "fixed_workflow" else {}
                    result = await function(question, package, provider=provider, retrieval=retrieval,
                                            owner_id=owner_id, counter=counter, catalog=catalog,
                                            provided_evidence=provided, **extra)
                row.update(result)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                row.update(status="failed", answer=None, citations=[], error={"type": type(exc).__name__})
            fields = {"kind", "model", "usage", "reported_usage", "seconds", "status", "input_count",
                      "input_sha256", "dimensions", "response_valid", "finish_reason", "structured_error"}
            calls = [{k: deepcopy(v) for k, v in call.items() if k in fields} for call in getattr(provider, "calls", [])]
            row.update(seconds=monotonic() - started, provider_calls=calls)
            rows.append(row)
    if len(rows) != len(cases) * 2 or len({(r["case_id"], r["arm"]) for r in rows}) != len(rows):
        raise ValueError("comparison_denominator_mismatch")
    return rows
