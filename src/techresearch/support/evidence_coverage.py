"""Public task scope and procedural observation coverage, never root-cause rules."""

import hashlib
import json
import re
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from .diagnostic_contracts import TOOL_ARGUMENTS
from .diagnostic_metadata import CoverageMetadata

ScopeId = Annotated[str, StringConstraints(strict=True, min_length=1, max_length=100)]
ScopeTopic = Annotated[str, StringConstraints(strict=True, min_length=1, max_length=200)]


class EvidenceScope(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    mode: Literal["document_question", "component_status", "task_diagnosis"]
    question_quote: str = Field(min_length=1, max_length=400)
    profile_id: ScopeId | None = None
    capability_ids: list[ScopeId] = Field(default_factory=list, max_length=16)
    document_topics: list[ScopeTopic] = Field(default_factory=list, max_length=4)


class CoverageError(ValueError):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def fingerprint(value):
    return hashlib.sha256(canonical(value).encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class EvidenceContext:
    """Only server-derived coverage may enter the mandatory prompt region."""

    encoded: str

    def as_dict(self):
        return json.loads(self.encoded)


_SUBJECT_FIELD = {"get_service_health": "service_id", "get_queue_status": "queue_name",
                  "get_dependency_status": "dependency_id", "get_recent_logs": "service_id"}


class CoveragePolicy:
    def __init__(self, metadata, question, context, context_revision):
        if type(metadata) is not dict or set(metadata) != {"schema_version", "environment_id", "capabilities", "profiles"}:
            raise CoverageError("metadata_fields")
        if type(metadata["environment_id"]) is not str or metadata["environment_id"] != context.get("environment_id"):
            raise CoverageError("metadata_environment")
        core = {key: deepcopy(metadata[key]) for key in ("schema_version", "profiles")}
        core["capabilities"] = []
        for cap in metadata["capabilities"]:
            if (type(cap) is not dict or "unavailable_reason" not in cap or type(cap.get("available")) is not bool
                    or cap.get("unavailable_reason") not in {None, "service_scope", "time_scope", "tool_not_allowed"}
                    or cap["available"] != (cap.get("unavailable_reason") is None)):
                raise CoverageError("metadata_availability")
            core["capabilities"].append({key: value for key, value in cap.items()
                                         if key not in {"available", "unavailable_reason"}})
        validated = CoverageMetadata.model_validate(core).model_dump(mode="json")
        self.metadata = {**validated, "environment_id": metadata["environment_id"], "capabilities": [
            {**cap, "available": raw["available"], "unavailable_reason": raw["unavailable_reason"]}
            for cap, raw in zip(validated["capabilities"], metadata["capabilities"], strict=True)]}
        self.question, self.context = question, deepcopy(context)
        self.capabilities = {cap["id"]: cap for cap in self.metadata["capabilities"]}
        self.profiles = {profile["id"]: profile for profile in self.metadata["profiles"]}
        self.request = {"policy_sha256": fingerprint(self.metadata), "question_sha256": fingerprint(question),
                        "context_sha256": fingerprint(context), "context_revision": context_revision}

    def validate_scope(self, value):
        scope = EvidenceScope.model_validate(value).model_dump(mode="json")
        if not scope["question_quote"].strip() or scope["question_quote"] not in self.question:
            raise CoverageError("question_quote_mismatch")
        ids, topics = scope["capability_ids"], scope["document_topics"]
        if len(set(ids)) != len(ids) or len(set(topics)) != len(topics) or any(not topic.strip() for topic in topics):
            raise CoverageError("scope_duplicate_or_blank")
        if any(identity not in self.capabilities for identity in ids):
            raise CoverageError("scope_unknown_capability")
        mode, profile = scope["mode"], scope["profile_id"]
        if mode == "task_diagnosis":
            if profile not in self.profiles:
                raise CoverageError("scope_profile_required")
            service = self.context.get("service_id")
            if service and service not in self.profiles[profile]["service_ids"]:
                raise CoverageError("scope_profile_service_mismatch")
        elif profile is not None:
            raise CoverageError("scope_unexpected_profile")
        if mode == "component_status" and not ids:
            raise CoverageError("scope_component_capability_required")
        if mode == "document_question" and (ids or not topics):
            raise CoverageError("scope_document_shape")
        return scope

    def required(self, scope):
        scope = self.validate_scope(scope)
        required = list(scope["capability_ids"])
        documents = bool(scope["document_topics"])
        if scope["mode"] == "task_diagnosis":
            profile = self.profiles[scope["profile_id"]]
            required = list(dict.fromkeys([*profile["required_capability_ids"], *required]))
            documents |= profile["requires_document_retrieval"]
        return required, documents

    def allows_retrieval_scope(self, accepted, proposed):
        """A static lookup can describe its topic without changing the frozen plan."""
        if accepted["mode"] != "component_status":
            return False
        try:
            proposed = self.validate_scope(proposed)
        except (CoverageError, ValueError):
            return False
        if proposed["mode"] == "document_question":
            return True
        return (proposed["mode"] == "component_status"
                and set(proposed["capability_ids"]) == set(accepted["capability_ids"]))

    def _matches(self, cap, observation):
        if observation.get("kind") != "tool" or observation.get("tool_name") != cap["tool_name"]:
            return False
        try:
            result = observation.get("result")
            if type(result) is not dict:
                return False
            original_arguments, result_status, error_code = observation.get("arguments"), result.get("status"), result.get("error_code")
            if result_status == "truncated":
                witness = observation.get("coverage_attempt")
                if (type(witness) is not dict or set(witness) != {"encoding", "arguments", "result_status", "error_code", "raw_sha256"}
                        or witness["encoding"] != "bounded-tool-attempt-v1" or result.get("truncated") is not True
                        or type(result.get("raw_bytes")) is not int or result["raw_bytes"] <= 65536
                        or type(witness["raw_sha256"]) is not str or re.fullmatch(r"[0-9a-f]{64}", witness["raw_sha256"]) is None
                        or witness["raw_sha256"] != result.get("raw_sha256")):
                    return False
                original_arguments, result_status, error_code = witness["arguments"], witness["result_status"], witness["error_code"]
                if (result_status == "ok" and error_code is not None
                        or result_status == "error" and (type(error_code) is not str or not 0 < len(error_code) <= 100)):
                    return False
            arguments = TOOL_ARGUMENTS[cap["tool_name"]].model_validate_json(canonical(original_arguments))
            clean = arguments.model_dump(mode="json")
            if clean["environment_id"] != self.context["environment_id"] or observation.get("environment_id") != clean["environment_id"]:
                return False
            field = _SUBJECT_FIELD.get(cap["tool_name"])
            if field and clean[field] != cap["subject"]:
                return False
            if field == "service_id" and self.context.get("service_id") and clean[field] != self.context["service_id"]:
                return False
            if result_status not in {"ok", "error"}:
                return False
            if result.get("environment_id", clean["environment_id"]) != clean["environment_id"]:
                return False
            stamp = datetime.fromisoformat(str(observation.get("observed_at")).replace("Z", "+00:00"))
            if stamp.tzinfo is None or stamp.utcoffset() is None:
                return False
            if cap["tool_name"] == "get_recent_logs":
                from .context import ContextTimeRange

                window = ContextTimeRange.model_validate(self.context.get("time_range"))
                if arguments.since != window.since or arguments.until != window.until:
                    return False
            if result_status == "error" and (type(error_code) is not str or not error_code):
                return False
        except (ValueError, TypeError, KeyError):
            return False
        return bool(observation.get("observation_id"))

    def check(self, scope, observations):
        required, documents = self.required(scope)
        rows = []
        for identity in required:
            cap = self.capabilities[identity]
            samples = [observation for observation in observations if self._matches(cap, observation)] if cap["available"] else []
            state = "attempted" if samples else "not_attempted" if cap["available"] else "blocked_by_scope"
            evidence = "not_evaluated"
            if samples:
                result = samples[-1]["result"]
                evidence = "observed_error" if result["status"] == "error" else "incomplete" if result.get("truncated") is True else "observed_value"
            rows.append({"capability_id": identity, "tool_name": cap["tool_name"], "subject": cap["subject"],
                         "vantage": cap["vantage"], "attempt_state": state, "evidence_state": evidence,
                         "observation_ids": [row["observation_id"] for row in samples]})
        searches = [row["observation_id"] for row in observations if row.get("kind") == "retrieval"
                    and row.get("observation_id") and type(row.get("query")) is str and row["query"].strip()]
        return {"scope_sha256": fingerprint(scope), "mode": scope["mode"], "profile_id": scope["profile_id"],
                "capabilities": rows, "documents": {"required": documents, "attempted": bool(searches),
                "observation_ids": searches, "semantic_support": "not_evaluated"},
                "attempts_complete": all(row["attempt_state"] == "attempted" for row in rows) and (not documents or bool(searches)),
                "semantic_support": "not_evaluated"}

    @staticmethod
    def gaps(coverage):
        gaps = [f"必要取证尚未取得：{row['capability_id']}（{row['attempt_state']}）"
                for row in coverage["capabilities"] if row["attempt_state"] != "attempted"]
        if coverage["documents"]["required"] and not coverage["documents"]["attempted"]:
            gaps.append("尚未尝试本轮所需资料检索，资料主题支持未评估")
        return gaps

    def prompt_context(self, scope, observations, feedback, *, compose=False):
        report = self.check(scope, observations) if scope is not None else None
        metadata = deepcopy(self.metadata)
        if compose:
            ids = set(self.required(scope)[0]) if scope is not None else set()
            metadata["capabilities"] = [row for row in metadata["capabilities"] if row["id"] in ids]
            metadata["profiles"] = []
        return EvidenceContext(canonical({"metadata": metadata, "scope": scope, "coverage": report,
                                          "scope_required": scope is None, "feedback": deepcopy(feedback)}))
