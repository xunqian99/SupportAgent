"""Bound every model request while retaining immutable input and source pointers."""

import hashlib
import json
import re
from collections import Counter
from copy import deepcopy
from dataclasses import dataclass
from datetime import UTC, datetime

from ..providers import structured_chat_messages, text_chat_messages
from . import answer_scope
from .agent import validated_retrieval_record
from .citation_format import mask_historical_references
from .diagnostic_contracts import TOOL_ARGUMENTS
from .evidence_coverage import EvidenceContext
from .observation_encoding import compose_observation_view, expand_compose_observations  # noqa: F401
from .passages import numbered_entry, retrieval_titles

MAX_INPUT_TOKENS = 12000
RULE_VERSION = "support-context-v25"
MAX_PROVIDED_HISTORY_TOKENS = 4000
RUNTIME_CITATION_FIELDS = ("environment_id", "observed_at", "tool_name")
TASK_ID_PATTERN = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
QUESTION_TASK_ID = re.compile(
    rf"(?<![\w-])task[_ -]?id\s*(?:(?:is|为|是|[:：=])\s*)?`?({TASK_ID_PATTERN})(?![\w-])"
    rf"|任务(?:编号|\s*ID|号)\s*(?:(?:为|是|[:：=])\s*)?`?({TASK_ID_PATTERN})(?![\w-])",
    re.IGNORECASE,
)
EVENT_NAME = re.compile(r"[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*){1,4}")


def canonical_json(value, *, sort_keys=False) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=sort_keys)


def explicit_task_ids(question, provided):
    """Resolve only explicit identities from this question and its structured response."""
    current_ids = {next(group for group in match.groups() if group).lower()
                   for match in QUESTION_TASK_ID.finditer(question)}
    response = provided.get("recorded_http_response")
    body = response.get("body") if isinstance(response, dict) else None
    task_id = body.get("id") if isinstance(body, dict) else None
    if isinstance(task_id, str) and re.fullmatch(TASK_ID_PATTERN, task_id, re.IGNORECASE):
        current_ids.add(task_id.lower())
    return current_ids


class ContextBudgetError(ValueError):
    code = "context_budget_exceeded"

    def __init__(self):
        super().__init__("context_budget_exceeded：完整问题、确认条件和系统约束无法放入输入预算")


@dataclass(frozen=True)
class BuiltContext:
    prompt: str
    metadata: dict
    gaps: list[str]
    evidence_catalog: list[dict] | None = None


class ContextBuilder:
    def __init__(self, counter):
        self.counter = counter

    def build_compose(self, **inputs) -> BuiltContext:
        built = self.build(schema=None, **inputs)
        return BuiltContext(built.prompt, {**built.metadata, "phase": "compose"}, built.gaps,
                            built.evidence_catalog)

    def _size(self, value) -> int:
        return self.counter.count(canonical_json(value))

    def _compose_observation_view(self, rows):
        return compose_observation_view(rows, self.counter)

    @staticmethod
    def _task_log_association(question, provided, observations, environment_id):
        """Match explicit current task labels against rows in the bounded packet."""
        current_ids = explicit_task_ids(question, provided)

        observed = set()
        for observation in observations:
            if (observation.get("tool_name") != "get_recent_logs"
                    or observation.get("environment_id") != environment_id):
                continue
            result = observation.get("result", {})
            rows = result.get("logs", []) if isinstance(result, dict) else []
            common = observation.get("common_log_fields", {})
            if isinstance(common, dict) and isinstance(observation.get("log_entries"), list):
                rows = [{**common, **entry["value"]} for entry in observation["log_entries"]
                        if isinstance(entry, dict) and isinstance(entry.get("value"), dict)]
            if isinstance(rows, list):
                observed.update(row["task_id"] for row in rows if isinstance(row, dict)
                                and isinstance(row.get("task_id"), str) and row["task_id"])
        if not observed:
            return None
        matched = {item for item in observed if item.lower() in current_ids}
        return {"matched_task_ids": sorted(matched), "unlinked_task_ids": sorted(observed - matched)}

    @staticmethod
    def _task_event_rows(data, *, strict_window=False):
        matched = set(data["evidence_policy"].get("task_log_association", {}).get("matched_task_ids", ()))
        environment = data["confirmed_context"].get("environment_id")
        if not matched or not environment:
            return
        time_range = data["confirmed_context"].get("time_range", {})
        observations = data["observations"]
        counts = Counter(row.get("observation_id") for row in observations)
        references = {entry["observation_id"]: entry for entry in data["evidence_catalog"]
                      if entry.get("kind") == "runtime" and entry.get("tool_name") == "get_recent_logs"
                      and entry.get("environment_id") == environment}
        for observation in observations:
            identity = observation.get("observation_id")
            reference = references.get(identity)
            if (reference is None or counts[identity] != 1 or observation.get("kind") != "tool"
                    or observation.get("tool_name") != "get_recent_logs"
                    or observation.get("environment_id") != environment
                    or reference.get("observed_at") != observation.get("observed_at")):
                continue
            arguments = observation.get("arguments", {})
            service = arguments.get("service_id")
            if type(service) is not str or not service or arguments.get("environment_id", environment) != environment:
                continue
            result = observation.get("result", observation.get("result_metadata", {}))
            if type(result) is not dict or result.get("status") != "ok" or result.get("environment_id", environment) != environment:
                continue
            try:
                bounds = [datetime.fromisoformat(arguments[key].replace("Z", "+00:00")) if key in arguments else None
                          for key in ("since", "until")]
            except (TypeError, AttributeError, ValueError):
                continue
            if any(bound is not None and bound.utcoffset() is None for bound in bounds):
                continue
            since, until = bounds
            if strict_window and (
                since is None or until is None
                or any(arguments.get(key) != time_range.get(key) for key in ("since", "until"))
            ):
                # Compare timezone-aware values if equivalent formatting differs.
                try:
                    expected = [datetime.fromisoformat(time_range[key]) for key in ("since", "until")]
                except (KeyError, TypeError, ValueError):
                    continue
                if list(bounds) != expected:
                    continue
            rows = result.get("logs", [])
            if "log_entries" in observation:
                common = observation.get("common_log_fields", {})
                rows = [{**common, **entry["value"]} for entry in observation["log_entries"]
                        if type(entry.get("index")) is int and entry["index"] >= 0
                        and entry.get("path") == f"/result/logs/{entry['index']}"
                        and type(entry.get("value")) is dict and not common.keys() & entry["value"].keys()]
            for row in rows if type(rows) is list else ():
                if type(row) is not dict or row.get("service") != service:
                    continue
                task, event, observed_at = (row.get(key) for key in ("task_id", "event", "observed_at"))
                if (type(task) is not str or task not in matched
                        or row.get("environment_id", environment) != environment
                        or type(event) is not str or len(event) > 64 or not EVENT_NAME.fullmatch(event)
                        or type(observed_at) is not str):
                    continue
                try:
                    timestamp = datetime.fromisoformat(observed_at.replace("Z", "+00:00"))
                except ValueError:
                    continue
                if timestamp.utcoffset() is None or since and timestamp < since or until and timestamp > until:
                    continue
                yield task, reference["id"], row

    @staticmethod
    def _task_event_refs(data):
        events = {}
        for task, reference, row in ContextBuilder._task_event_rows(data):
            events.setdefault(task, {}).setdefault(reference, set()).add(row["event"])
        return {task: {reference: sorted(names) for reference, names in refs.items()}
                for task, refs in sorted(events.items())}

    @staticmethod
    def _compact_runtime_catalog(data, observations):
        counts = Counter(row.get("observation_id") for row in observations)
        tools = {row["observation_id"]: row for row in observations
                 if row.get("kind") == "tool" and row.get("observation_id")
                 and counts[row["observation_id"]] == 1}
        catalog = []
        compacted = False
        for entry in data["evidence_catalog"]:
            observation = tools.get(entry.get("observation_id"), {})
            if entry.get("kind") == "runtime" and all(
                type(entry.get(field)) is str and entry[field]
                and entry[field] == observation.get(field) for field in RUNTIME_CITATION_FIELDS
            ):
                entry = {key: value for key, value in entry.items() if key not in RUNTIME_CITATION_FIELDS}
                compacted = True
            catalog.append(entry)
        if not compacted:
            return data
        return {
            **data, "evidence_catalog": catalog,
            "runtime_citation_from_observations": (
                "缺少环境、采样时间及工具名的运行引用按 observation_id 读取本轮同一工具观察的 "
                "environment_id、observed_at、tool_name；先还原 observations 的共享字段。"
            ),
        }

    @staticmethod
    def _compact_document_catalog(data):
        display_fields = ("quote", "passages", "title", "uri", "source_version_id", "page")
        catalog = []
        for entry in data["evidence_catalog"]:
            if entry.get("kind") == "document":
                citation = entry["citation"]
                entry = {
                    **entry,
                    "citation": {key: citation[key] for key in display_fields if citation.get(key) is not None},
                }
            catalog.append(entry)
        return {**data, "evidence_catalog": catalog}

    @staticmethod
    def _compose_retrieval(observation, entries):
        matched = []
        for entry in entries:
            if entry.get("kind") != "document" or entry.get("observation_id") != observation.get("observation_id"):
                continue
            citation = entry.get("citation", {})
            start, end, quote = citation.get("start"), citation.get("end"), citation.get("quote")
            valid = False
            for hit in observation.get("hits", []):
                original = hit.get("citation", {}) if isinstance(hit, dict) else {}
                if not isinstance(original, dict):
                    continue
                a, b, text = original.get("start"), original.get("end"), original.get("quote")
                if (type(start) is int and type(end) is int and type(a) is int and type(b) is int
                        and isinstance(quote, str) and quote and isinstance(text, str)
                        and a <= start < end <= b and text[start-a:end-a] == quote
                        and all(canonical_json(citation.get(key)) == canonical_json(original.get(key))
                                for key in ("source_version_id", "chunk_id", "page"))):
                    valid = True
                    break
            if not valid:
                raise ValueError("compose_document_binding")
            matched.append(entry["id"])
        skeleton = {key: deepcopy(observation[key]) for key in (
            "observation_id", "kind", "query", "environment_id", "observed_at", "captured_at",
        ) if key in observation}
        skeleton["document_ids"] = matched
        return skeleton

    @staticmethod
    def _action_feedback(value, observations, step, allowed_tools):
        valid = (type(value) is dict and type(value.get("failed_step")) is int
                 and 1 <= value["failed_step"] < step)
        if valid and value.get("code") == "runtime_tools_unavailable":
            valid = not allowed_tools and set(value) == {"code", "failed_step"}
        elif valid and type(value.get("observation_id")) is str and value.get("code") == "repeated_retrieval":
            valid = (set(value) == {"code", "failed_step", "query", "observation_id"}
                     and type(value["query"]) is str and 0 < len(value["query"]) <= 1000
                     and value["query"] == value["query"].strip()
                     and any(item.get("kind") == "retrieval" and item.get("observation_id") == value["observation_id"]
                             and isinstance(item.get("query"), str) and item["query"].strip() == value["query"]
                             for item in observations))
        elif valid and type(value.get("observation_id")) is str and value.get("code") in {"mcp_scope_mismatch", "mcp_invalid_arguments"}:
            valid = (set(value) == {"code", "failed_step", "tool_name", "observation_id"}
                     and value["tool_name"] in allowed_tools
                     and any(item.get("kind") == "action_error" and item.get("observation_id") == value["observation_id"]
                             and item.get("failed_step") == value["failed_step"] and item.get("tool_name") == value["tool_name"]
                             and item.get("result", {}).get("error_code") == value["code"] for item in observations))
        else:
            valid = False
        if not valid:
            raise ValueError("invalid_action_feedback")
        return deepcopy(value)

    @staticmethod
    def _historical(entry, field):
        """Encode local citation labels in a prompt copy, preserving stored text."""
        result = deepcopy(entry)
        original = result[field]
        encoded = mask_historical_references(original)
        if encoded != original:
            result[field] = encoded
            result["citation_scope"] = "historical"
            if field == "excerpt":
                result["excerpt_encoding"] = "historical-citations-v5"
        return result

    @staticmethod
    def _omission_index(observations):
        """Evict superseded samples, old KB, then the latest KB and tool facts."""
        def scope(item):
            arguments = deepcopy(item.get("arguments", {}))
            if item.get("tool_name") == "get_recent_logs":
                arguments.pop("limit", None)
                for field in ("since", "until"):
                    try:
                        value = datetime.fromisoformat(arguments[field].replace("Z", "+00:00"))
                        if value.tzinfo is not None:
                            arguments[field] = value.astimezone(UTC).isoformat()
                    except (KeyError, AttributeError, TypeError, ValueError):
                        pass
            return (item.get("tool_name"), item.get("environment_id"),
                    json.dumps(arguments, sort_keys=True, ensure_ascii=False))

        latest = {scope(item): index for index, item in enumerate(observations)
                  if item.get("kind") == "tool"}
        newest_retrieval = max((i for i, item in enumerate(observations)
                                if item.get("kind") == "retrieval"), default=-1)

        def priority(index):
            item = observations[index]
            if item.get("kind") == "tool":
                return (3 if latest[scope(item)] == index else 0), index
            return (2 if index == newest_retrieval else 1), index

        return min(range(len(observations)), key=priority)

    def _trim_observation(self, observations, originals, question):
        index = self._omission_index(observations)
        current = observations[index]
        if (current.get("kind") == "retrieval"
                and sum(item.get("kind") == "retrieval" for item in observations) == 1):
            original = next((item for item in originals if item.get("observation_id") == current.get("observation_id")), None)
            if original is not None and current.get("observation_id"):
                current_size = self._size(current)
                for limit in (750, 500, 256):
                    if limit >= current_size:
                        continue
                    smaller = self._observation(original, question, token_limit=limit)
                    if smaller.get("hit_excerpts") and self._size(smaller) < current_size:
                        observations[index] = smaller
                        return
        observations.pop(index)

    @staticmethod
    def _correction(value, schema, step):
        """Accept only the graph's bounded public validation feedback."""
        valid = (
            type(value) is dict
            and set(value) == {"code", "failed_step", "failed_request_sha256", "diagnostics"}
            and value["code"] == "structured_response_invalid"
            and type(value["failed_step"]) is int and 1 <= value["failed_step"] < step
            and type(value["failed_request_sha256"]) is str
            and re.fullmatch(r"[0-9a-f]{64}", value["failed_request_sha256"]) is not None
        )
        if not valid:
            raise ValueError("invalid_structured_correction")
        diagnostics = value["diagnostics"]
        categories = {"empty_response", "json_invalid", "schema_validation", "truncated_response"}
        if (type(diagnostics) is not dict or set(diagnostics) != {"category", "errors"}
                or diagnostics["category"] not in categories
                or type(diagnostics["errors"]) is not list or not 1 <= len(diagnostics["errors"]) <= 8):
            raise ValueError("invalid_structured_correction")
        fields = set(schema.model_fields) if schema is not None else set()
        error_types = {
            "missing", "string_type", "literal_error", "extra_forbidden", "int_parsing", "value_error",
            "int_type", "float_type", "float_parsing", "bool_type", "bool_parsing", "dict_type", "list_type",
            "model_type", "none_required", "string_too_long", "string_too_short", "too_long", "too_short",
            "greater_than", "greater_than_equal", "less_than", "less_than_equal", "finite_number", "enum",
            "validation_error", "empty_response", "json_invalid", "truncated_response",
        }
        for row in diagnostics["errors"]:
            if (type(row) is not dict or set(row) != {"type", "path"}
                    or type(row["type"]) is not str or row["type"] not in error_types
                    or type(row["path"]) is not list or len(row["path"]) != 1
                    or type(row["path"][0]) is not str or row["path"][0] not in fields | {"$"}):
                raise ValueError("invalid_structured_correction")
        return deepcopy(value)

    def _excerpt(self, text: str, question: str, limit: int, *, prefer_entities_on_miss: bool = False) -> tuple[str, int, int]:
        """Extract an original Unicode range, favoring lines matching the question."""
        if limit < 1:
            return "", 0, 0
        terms = set(re.findall(r"[A-Za-z0-9_]{3,}", question.lower()))
        terms.update(part[i:i + 2] for part in re.findall(r"[\u4e00-\u9fff]+", question) for i in range(len(part) - 1))
        best_start, best_score, offset = 0, 0, 0
        for line in text.splitlines(keepends=True):
            score = sum(term in line.lower() for term in terms)
            if score > best_score:
                best_start, best_score = offset, score
            offset += len(line)
        lookbehind = min(64, limit // 4)
        start = max(0, best_start - lookbehind)
        matched = best_score > 0
        # Within one very long line, choose a window near its first useful term.
        if best_start == 0 and terms:
            matches = [text.lower().find(term) for term in terms]
            valid = [position for position in matches if position >= 0]
            if valid:
                matched = True
                start = max(0, min(valid) - lookbehind)
        if not matched and prefer_entities_on_miss and self.counter.count(text) > limit:
            # When an older message has zero term overlap with an anaphoric follow-up,
            # prefer the last identifier/number cluster rather than boilerplate head text.
            entities = list(re.finditer(r"[A-Za-z0-9_.-]{3,}|\d+", text))
            if entities:
                anchor = entities[-1].start()
                start = max(0, anchor - lookbehind * 2)
            else:
                start = max(0, len(text) - limit * 2)
        left, right = 0, len(text) - start
        while left < right:
            middle = (left + right + 1) // 2
            if self.counter.count(text[start:start + middle]) <= limit:
                left = middle
            else:
                right = middle - 1
        excerpt = text[start:start + left]
        # BPE length is not generally monotonic; validate the selected range.
        while excerpt and self.counter.count(excerpt) > limit:
            excerpt = excerpt[:-1]
        return excerpt, start, start + len(excerpt)

    def _history_summary(self, older: list[dict], question: str) -> list[dict]:
        summary = []
        for message in reversed(older):
            if not message.get("message_id"):
                continue  # Never fabricate a persistent message ID for caller text.
            excerpt, start, end = self._excerpt(
                message["content"], question, 200,
                prefer_entities_on_miss=(message.get("role") == "user"),
            )
            if not excerpt:
                continue
            entry = {
                "message_id": message["message_id"], "role": message["role"],
                "environment_id": message.get("environment_id"), "created_at": message.get("created_at"),
                "excerpt": excerpt, "start": start, "end": end,
            }
            entry = self._historical(entry, "excerpt")
            if self._size([entry, *summary]) > 1500:
                continue
            summary.insert(0, entry)
        return summary

    def _log_rows(self, header, result, indices):
        indices = sorted(indices)
        rows = [result["logs"][index] for index in indices]
        plain = {
            **header,
            "result_metadata": deepcopy({key: value for key, value in result.items() if key != "logs"}),
            "log_entries": [{"index": index, "path": f"/result/logs/{index}", "value": deepcopy(result["logs"][index])}
                            for index in indices],
            "omitted_log_count": len(result["logs"]) - len(indices), "truncated_for_context": True,
        }
        if len(rows) < 2 or not all(type(row) is dict for row in rows):
            return plain
        # JSON type and value must both match: Python considers True == 1 and
        # 1 == 1.0, which would change an original field during reconstruction.
        common = {key: deepcopy(value) for key, value in rows[0].items()
                  if all(key in row and canonical_json(row[key], sort_keys=True) == canonical_json(value, sort_keys=True)
                         for row in rows[1:])}
        if not common:
            return plain
        shared = {**plain, "log_encoding": "shared-fields-v1", "common_log_fields": common,
                  "log_entries": [{"index": index, "path": f"/result/logs/{index}",
                                   "value": {key: deepcopy(value) for key, value in result["logs"][index].items()
                                             if key not in common}} for index in indices]}
        return shared if self._size(shared) < self._size(plain) else plain

    def _provided_history(self, packages, question):
        if type(packages) is not list:
            raise ValueError("invalid_provided_history")
        groups, identities = [], set()
        for package in packages:
            if type(package) is not dict or type(package.get("observations")) is not list:
                raise ValueError("invalid_provided_history")
            group = {key: deepcopy(package[key]) for key in (
                "package_id", "fingerprint", "environment_id", "started_at", "finished_at", "origin",
            ) if key in package}
            group.update(observations=[], omitted_observation_count=0)
            for original in package["observations"]:
                identity = original.get("observation_id") if type(original) is dict else None
                if type(identity) is not str or not identity or identity in identities:
                    raise ValueError("invalid_provided_history")
                identities.add(identity)
                # This remains nested user-provided historical data, never a
                # new tool call or a member of the current citation catalog.
                row = {**deepcopy(original), "kind": "tool", "environment_id": package.get("environment_id")}
                group["observations"].append(self._observation(row, question))
            if group["observations"]:
                groups.append(group)
        return groups

    def _trim_provided_history(self, groups):
        candidates = [(self._size(row), -group_index, -row_index, group_index, row_index)
                      for group_index, group in enumerate(groups) for row_index, row in enumerate(group["observations"])]
        _, _, _, group_index, row_index = max(candidates)
        group = groups[group_index]
        group["observations"].pop(row_index)
        group["omitted_observation_count"] += 1
        if not group["observations"]:
            groups.pop(group_index)

    def _equivalent_logs(self, originals, kept):
        def strip_time(value):
            return {key: item for key, item in value.items() if key != "observed_at"}

        def scope(row):
            arguments = deepcopy(row.get("arguments", {}))
            arguments.pop("limit", None)
            for field in ("since", "until"):
                value = datetime.fromisoformat(arguments[field].replace("Z", "+00:00"))
                if value.utcoffset() is None:
                    raise ValueError("log_window_timezone")
                arguments[field] = value.astimezone(UTC).isoformat()
            return row.get("environment_id"), canonical_json(arguments, sort_keys=True)

        def complete(candidate, original):
            if canonical_json(candidate.get("result"), sort_keys=True) == canonical_json(original.get("result"), sort_keys=True):
                return True
            if "log_entries" not in candidate or type(candidate.get("result_metadata")) is not dict:
                return False
            logs = original["result"]["logs"]
            entries = candidate["log_entries"]
            if type(entries) is not list or len(entries) != len(logs) or candidate.get("omitted_log_count") != 0:
                return False
            common = candidate.get("common_log_fields", {})
            values = [{**common, **entry["value"]} if common else entry["value"] for entry in entries]
            return ([(entry["index"], entry["path"]) for entry in entries] == [(index, f"/result/logs/{index}") for index in range(len(logs))]
                    and canonical_json({**candidate["result_metadata"], "logs": values}, sort_keys=True)
                    == canonical_json(original["result"], sort_keys=True))

        visible = {row.get("observation_id"): row for row in kept}
        covered = []
        for index, old in enumerate(originals):
            if old.get("observation_id") in visible or old.get("kind") != "tool" or old.get("tool_name") != "get_recent_logs":
                continue
            result = old.get("result")
            if type(result) is not dict or type(result.get("logs")) is not list:
                continue
            for new in originals[index + 1:]:
                candidate = visible.get(new.get("observation_id"))
                if candidate is None or new.get("kind") != "tool" or new.get("tool_name") != "get_recent_logs":
                    continue
                try:
                    if scope(old) != scope(new) or not complete(candidate, new):
                        continue
                    old_time = datetime.fromisoformat(old["observed_at"].replace("Z", "+00:00"))
                    new_time = datetime.fromisoformat(new["observed_at"].replace("Z", "+00:00"))
                    if old_time.utcoffset() is None or new_time.utcoffset() is None or new_time < old_time:
                        continue
                    if canonical_json(strip_time(result), sort_keys=True) != canonical_json(strip_time(new["result"]), sort_keys=True):
                        continue
                except (KeyError, TypeError, ValueError, AttributeError):
                    continue
                covered.append({"observation_id": old["observation_id"], "observed_at": old["observed_at"],
                                "captured_at": old.get("captured_at"), "arguments": deepcopy(old.get("arguments", {})),
                                "represented_by_observation_id": new["observation_id"]})
                break
        return covered

    def _observation(self, observation: dict, question: str, *, token_limit=1000, task_ids=()) -> dict:
        if self._size(observation) <= token_limit:
            return deepcopy(observation)
        compact = {
            key: deepcopy(observation[key]) for key in (
                "observation_id", "kind", "environment_id", "observed_at", "captured_at", "tool_name", "query", "arguments",
            ) if key in observation
        }
        if observation.get("kind") == "retrieval":
            texts = []
            for index, hit in enumerate(observation.get("hits", [])[:8]):
                if not isinstance(hit, dict):
                    continue
                text, path = hit.get("text"), f"/hits/{index}/text"
                if not isinstance(text, str):
                    citation = hit.get("citation")
                    text = citation.get("quote") if isinstance(citation, dict) else None
                    path = f"/hits/{index}/citation/quote"
                if isinstance(text, str) and text:
                    texts.append((text, path))
            for count in range(len(texts), 0, -1):
                candidate = {**compact, "hit_excerpts": [
                    {"path": path, "start": 0, "end": 0, "excerpt": ""}
                    for _, path in texts[:count]
                ], "truncated_for_context": True}
                allowance = (token_limit - self._size(candidate) - 40) // count
                while allowance >= 24:
                    candidate["hit_excerpts"] = []
                    for text, path in texts[:count]:
                        excerpt, start, end = self._excerpt(text, question, allowance)
                        candidate["hit_excerpts"].append({"path": path, "start": start, "end": end, "excerpt": excerpt})
                    if self._size(candidate) <= token_limit:
                        return candidate
                    allowance = allowance * 3 // 4
        result = observation.get("result")
        if (observation.get("kind") == "tool" and isinstance(result, dict)
                and isinstance(result.get("logs"), list)):
            logs = result["logs"]
            selected = []
            candidate = self._log_rows(compact, result, selected)
            if self._size(candidate) <= token_limit:
                identifiers = set(re.findall(r"[A-Za-z0-9_-]+", question))

                def priority_of(index):
                    task = logs[index].get("task_id") if type(logs[index]) is dict else None
                    if not isinstance(task, str):
                        return 2
                    # A recovery attachment may contain IDs of other successful tasks.
                    # Prefer explicit IDs even when those rows occur later in the log.
                    if task.lower() in task_ids:
                        return 0
                    return 1 if task in identifiers else 2

                priority = sorted(range(len(logs)), key=priority_of)
                for index in priority:
                    trial = self._log_rows(compact, result, [*selected, index])
                    if self._size(trial) <= token_limit:
                        selected.append(index)
                        candidate = trial
                return candidate
            return {"observation_id": observation.get("observation_id"), "kind": observation.get("kind"),
                    "log_entries": [], "omitted_log_count": len(logs), "truncated_for_context": True}
        if isinstance(result, dict) and isinstance(result.get("logs"), str):
            original, path = result["logs"], "/result/logs"
            encoding = "unicode-string"
        else:
            original, path = canonical_json(result if result is not None else observation.get("hits", [])), "/result" if result is not None else "/hits"
            encoding = "canonical-json"
        allowance = max(0, token_limit - self._size(compact) - 100)
        while allowance > 0:
            excerpt, start, end = self._excerpt(original, question, allowance)
            candidate = {
                **compact, "excerpt": excerpt,
                "source": {"observation_id": observation.get("observation_id"), "path": path, "encoding": encoding, "start": start, "end": end},
                "truncated_for_context": True,
            }
            if self._size(candidate) <= token_limit:
                return candidate
            allowance //= 2
        return {"observation_id": observation.get("observation_id"), "kind": observation.get("kind"), "truncated_for_context": True}

    def build(
        self, *, system: str, schema, question: str, messages: list[dict], confirmed_context: dict,
        context_revision: int, observations: list[dict], allowed_tools: list[str], step: int, limits: dict,
        tool_schemas: dict | None = None, evidence_catalog: list[dict] | None = None, correction: dict | None = None,
        action_feedback: dict | None = None, response_format: dict | None = None,
        provided_evidence: dict | None = None,
        evidence_context: EvidenceContext | None = None,
        numbered_passages: bool = False,
        include_source_titles: bool = False,
        scoped_answers: bool = False,
        grouped_passages: bool = False,
        prioritize_current_task: bool = True,
    ) -> BuiltContext:
        response_format = deepcopy(response_format)
        compose_plan = schema is None and evidence_catalog is not None
        numbered = {}
        if compose_plan:
            retrieval_ids = {item.get("observation_id") for item in observations if item.get("kind") == "retrieval"}
            if any(entry.get("kind") == "document" and entry.get("observation_id") not in retrieval_ids
                   for entry in evidence_catalog):
                raise ValueError("compose_document_binding")
            if numbered_passages:
                titles = retrieval_titles(observations) if include_source_titles else None
                numbered = {entry["id"]: numbered_entry(entry, titles, grouped=grouped_passages) for entry in evidence_catalog
                            if entry.get("kind") == "document"}
        data = {
            "question": question, "confirmed_context": deepcopy(confirmed_context), "context_revision": context_revision,
            "messages": [], "history_summary": [], "observations": [], "allowed_tools": allowed_tools,
            "step": step, "limits": limits, "context_gaps": [],
        }
        if tool_schemas:
            data["tool_schemas"] = deepcopy(tool_schemas)
        if correction is not None:
            data["correction"] = self._correction(correction, schema, step)
        if action_feedback is not None:
            data["action_feedback"] = self._action_feedback(action_feedback, observations, step, allowed_tools)
        if evidence_context is not None:
            if type(evidence_context) is not EvidenceContext:
                raise ValueError("invalid_evidence_context")
            data["evidence_context"] = evidence_context.as_dict()
        source_history = []
        selection_question = question
        if provided_evidence is not None:
            if type(provided_evidence) is not dict:
                raise ValueError("invalid_provided_evidence")
            public = deepcopy(provided_evidence)
            packages = public.pop("historical_mcp_packages", [])
            selection_question += " " + canonical_json(public)
            source_history = self._provided_history(packages, selection_question)
            data.update(provided_evidence=public, provided_history=[])

        def provided_status():
            original_ids = [row["observation_id"] for group in source_history for row in group["observations"]]
            current = [row for group in data.get("provided_history", []) for row in group["observations"]]
            kept = {row["observation_id"] for row in current}
            omitted = [identity for identity in original_ids if identity not in kept]
            truncated = [row["observation_id"] for row in current if row.get("truncated_for_context")]
            return omitted, truncated

        prompt_view, serialized_prompt = {}, ""
        compact_documents = False

        def observation_size():
            if compose_plan:
                view = self._compose_observation_view(data["observations"])
                if "observation_encoding" in view:
                    return self._size(view)
            return self._size(data["observations"])

        def request():
            nonlocal prompt_view, serialized_prompt
            kept = {item.get("observation_id") for item in data["observations"]}
            equivalent = self._equivalent_logs(observations, data["observations"])
            covered = {row["observation_id"] for row in equivalent}
            if equivalent:
                data["equivalent_log_samples"] = equivalent
            else:
                data.pop("equivalent_log_samples", None)
            omitted = any(item.get("observation_id") not in kept | covered for item in observations)
            gaps = ["输入预算不足，部分观察未送入模型，完整记录需按 observation_id 核对"] if omitted else []
            missing, truncated = provided_status()
            if provided_evidence is not None:
                data["provided_history_omitted_observation_count"] = len(missing)
            if missing:
                gaps.append("输入预算不足，部分用户随附历史采样未送入模型；不能据此补造过去状态或完整趋势")
            if truncated:
                gaps.append("部分用户随附历史采样仅提供原行子集或原文范围，须保留覆盖限制")
            data["context_gaps"] = gaps
            if evidence_catalog is not None:
                data["evidence_catalog"] = [deepcopy(item) for item in evidence_catalog if item.get("observation_id") in kept]
                data["evidence_policy"] = {
                    "allowed_ids": [item["id"] for item in data["evidence_catalog"]],
                    "historical_messages_are_evidence": False,
                    "document_citations_allowed": any(item.get("kind") == "document" for item in data["evidence_catalog"]),
                }
                if compose_plan:
                    association = self._task_log_association(question, data.get("provided_evidence", {}),
                                                             data["observations"],
                                                             confirmed_context.get("environment_id"))
                    if association is not None:
                        data["evidence_policy"]["task_log_association"] = association
                        if association["matched_task_ids"]:
                            data["evidence_policy"]["task_scope"] = (
                                "Only matched task IDs support task stages. Unlinked IDs are candidates only. "
                                "Component probes do not establish task stages."
                            )
                        else:
                            data["evidence_policy"]["task_scope"] = (
                                "No task ID is linked to this request. Do not treat any log task as this request. "
                                "Aggregate probes cannot confirm delivery or execution."
                            )
            prompt_view = {**data, **self._compose_observation_view(data["observations"])} if compose_plan else data
            if numbered:
                prompt_view["evidence_catalog"] = [
                    numbered.get(entry["id"], entry) for entry in data["evidence_catalog"]
                ]
            if include_source_titles and compose_plan:
                # Keep the original question next to the requested answer format without
                # duplicating a long user message or charging it twice.
                prompt_view["question"] = prompt_view.pop("question")
                prompt_view["answer_format"] = answer_scope.ANSWER_HINT if scoped_answers else (
                    "用中文简短回答，每行一句中文，句末附方括号包裹的实际段落标签、[CHECK] 或 [LIMIT]。"
                    "不要抄录示例、网址或连接目标。最后单独一行 END。"
                )
            serialized_prompt = canonical_json(prompt_view)
            if schema is None:
                wire = canonical_json(text_chat_messages(system, serialized_prompt))
                if compose_plan and self.counter.count(wire) > MAX_INPUT_TOKENS:
                    compact = self._compact_runtime_catalog(prompt_view, data["observations"])
                    if compact is not prompt_view:
                        compact_prompt = canonical_json(compact)
                        compact_wire = canonical_json(text_chat_messages(system, compact_prompt))
                        if self.counter.count(compact_wire) < self.counter.count(wire):
                            prompt_view, serialized_prompt, wire = compact, compact_prompt, compact_wire
                    if compact_documents and self.counter.count(wire) > MAX_INPUT_TOKENS:
                        compact = self._compact_document_catalog(prompt_view)
                        compact_prompt = canonical_json(compact)
                        compact_wire = canonical_json(text_chat_messages(system, compact_prompt))
                        if self.counter.count(compact_wire) < self.counter.count(wire):
                            prompt_view, serialized_prompt, wire = compact, compact_prompt, compact_wire
                return wire
            messages = structured_chat_messages(system, serialized_prompt, schema)
            return canonical_json({"messages": messages, "response_format": response_format}
                                  if response_format is not None else messages, sort_keys=response_format is not None)

        if self.counter.count(request()) > MAX_INPUT_TOKENS:
            raise ContextBudgetError()
        historical = deepcopy(messages)
        current_id = None
        if historical and historical[-1].get("role") == "user" and historical[-1].get("content") == question:
            current_id = historical.pop().get("message_id")
        data["messages"] = [self._historical(item, "content") for item in historical[-11:]]
        data["history_summary"] = self._history_summary(historical[:-11], question)
        if provided_evidence is not None:
            data["provided_history"] = deepcopy(source_history)
            while data["provided_history"] and self._size(data["provided_history"]) > MAX_PROVIDED_HISTORY_TOKENS:
                self._trim_provided_history(data["provided_history"])
        budget_originals = [self._compose_retrieval(item, evidence_catalog)
                            if compose_plan and item.get("kind") == "retrieval" else item for item in observations]
        task_ids = explicit_task_ids(question, data.get("provided_evidence", {})) if prioritize_current_task else set()
        data["observations"] = [self._observation(item, selection_question, task_ids=task_ids)
                                for item in budget_originals]
        while data["observations"] and observation_size() > 4000:
            self._trim_observation(data["observations"], budget_originals, selection_question)
        while self.counter.count(request()) > MAX_INPUT_TOKENS and len(data["history_summary"]) > 1:
            data["history_summary"].pop(0)
        summary_candidates = historical[:-11]
        while self.counter.count(request()) > MAX_INPUT_TOKENS and data["messages"]:
            data["messages"].pop(0)
            # Summaries must extract from the original message's Unicode range.
            original = historical[len(historical) - len(data["messages"]) - 1]
            summary_candidates = [*summary_candidates, original]
            data["history_summary"] = self._history_summary(summary_candidates, question)
            while self.counter.count(request()) > MAX_INPUT_TOKENS and len(data["history_summary"]) > 1:
                data["history_summary"].pop(0)
        while self.counter.count(request()) > MAX_INPUT_TOKENS and data["history_summary"]:
            data["history_summary"].pop(0)
        while self.counter.count(request()) > MAX_INPUT_TOKENS and data.get("provided_history"):
            self._trim_provided_history(data["provided_history"])
        compact_documents = True
        while self.counter.count(request()) > MAX_INPUT_TOKENS and data["observations"]:
            self._trim_observation(data["observations"], budget_originals, selection_question)
        kept_observation_ids = [item["observation_id"] for item in data["observations"] if item.get("observation_id")]
        omitted_observation_ids = [item["observation_id"] for item in observations if item.get("observation_id") not in kept_observation_ids]
        if self.counter.count(request()) > MAX_INPUT_TOKENS:
            raise ContextBudgetError()
        text = request()
        if compose_plan:
            event_refs = self._task_event_refs(data)
            if event_refs:
                candidate = {**prompt_view, "evidence_policy": {
                    **prompt_view["evidence_policy"], "task_event_refs": event_refs,
                }}
                candidate_prompt = canonical_json(candidate)
                candidate_wire = canonical_json(text_chat_messages(system, candidate_prompt))
                if self.counter.count(candidate_wire) <= MAX_INPUT_TOKENS:
                    serialized_prompt, text = candidate_prompt, candidate_wire
        gaps = list(data["context_gaps"])
        kept_message_ids = [item["message_id"] for item in data["messages"] if item.get("message_id")]
        summary_ids = [item["message_id"] for item in data["history_summary"]]
        removed_ids = [item["message_id"] for item in historical if item.get("message_id") and item["message_id"] not in {*kept_message_ids, *summary_ids}]
        metadata = {
            "rule_version": RULE_VERSION, "tokenizer_id": self.counter.tokenizer_id,
            "counting_method": self.counter.counting_method, "context_revision": context_revision, "step": step,
            "limit": MAX_INPUT_TOKENS, "total_sizing_tokens": self.counter.count(text),
            "part_sizing_tokens": {key: observation_size() if key == "observations" else self._size(data[key])
                                   for key in ("question", "confirmed_context", "messages", "history_summary", "observations", "allowed_tools", "tool_schemas", "correction", "action_feedback", "evidence_context") if key in data},
            "part_counts_are_additive": False, "current_message_id": current_id,
            "kept_message_ids": kept_message_ids, "summarized_message_ids": summary_ids, "removed_message_ids": removed_ids,
            "observation_ids": kept_observation_ids, "omitted_observation_ids": omitted_observation_ids,
            "request_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
        }
        if response_format is not None:
            metadata["response_format_sha256"] = hashlib.sha256(canonical_json(response_format, sort_keys=True).encode()).hexdigest()
        if provided_evidence is not None:
            missing, truncated = provided_status()
            metadata.update(omitted_provided_observation_ids=missing, truncated_provided_observation_ids=truncated,
                            provided_history_token_limit=MAX_PROVIDED_HISTORY_TOKENS)
        if data.get("equivalent_log_samples"):
            metadata["equivalent_log_observation_ids"] = [row["observation_id"] for row in data["equivalent_log_samples"]]
        if "observation_encoding" in prompt_view:
            metadata["observation_encoding"] = prompt_view["observation_encoding"]
        return BuiltContext(serialized_prompt, metadata, gaps, data.get("evidence_catalog"))


def bounded_observation(observation: dict) -> dict:
    """Retain a bounded raw record; compaction only changes later prompt copies."""
    raw = canonical_json(observation).encode("utf-8")
    if len(raw) <= 64 * 1024:
        return observation
    header = {
        key: str(observation[key])[:200] if observation[key] is not None else None
        for key in ("observation_id", "kind", "tool_name", "environment_id", "observed_at", "captured_at")
        if key in observation
    }
    record = {
        **header, "arguments_omitted": "arguments" in observation,
        "result": {"status": "truncated", "preview": "", "raw_bytes": len(raw), "raw_sha256": hashlib.sha256(raw).hexdigest(), "truncated": True},
    }
    if observation.get("kind") == "retrieval":
        audit = validated_retrieval_record(observation.get("document_retrieval"))
        if audit is not None:
            record["document_retrieval"] = audit
    if (observation.get("kind") == "tool" and type(observation.get("tool_name")) is str
            and observation["tool_name"] in TOOL_ARGUMENTS):
        try:
            clean = TOOL_ARGUMENTS[observation["tool_name"]].model_validate_json(
                canonical_json(observation.get("arguments"))).model_dump(mode="json")
            result = observation.get("result", {})
            status, code = result.get("status"), result.get("error_code")
            if (clean["environment_id"] == observation.get("environment_id") and status in {"ok", "error"}
                    and (status == "ok" or type(code) is str and 0 < len(code) <= 100)):
                record["coverage_attempt"] = {"encoding": "bounded-tool-attempt-v1", "arguments": clean,
                    "result_status": status, "error_code": code if status == "error" else None,
                    "raw_sha256": record["result"]["raw_sha256"]}
        except (ValueError, TypeError, KeyError, AttributeError):
            pass  # An unverified input cannot produce a trusted attempt witness.
    preview = raw[:64 * 1024].decode("utf-8", errors="ignore")
    left, right = 0, len(preview)
    while left < right:
        middle = (left + right + 1) // 2
        record["result"]["preview"] = preview[:middle]
        if len(canonical_json(record).encode("utf-8")) <= 64 * 1024:
            left = middle
        else:
            right = middle - 1
    record["result"]["preview"] = preview[:left]
    return record
