"""Strict result validation and atomic publication for support experiments.

The result package is deliberately a small, boring boundary.  It binds every
row to the frozen runtime configuration and selected case set, keeps failed
cases in the denominator, and commits ``manifest.json`` last so a directory is
never mistaken for a complete result while it is being written.
"""

from __future__ import annotations

import copy
import hashlib
import json
import math
import os
import stat
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any

from ..evaluation import retrieval_metrics
from .experiment_budget import normalized_usage, sum_usage
from .experiment_config_v2 import validate_bound_runtime_config

SCHEMA_VERSION = "support-retrieval-experiment-result-v1"
_SCHEMES = ("vector", "hybrid", "hybrid_rerank")
_TOP_LEVEL = {
    "schema_version", "config_fingerprint", "dataset_fingerprint",
    "index_snapshot_fingerprint", "corpus_snapshot_fingerprint", "owner_id",
    "split", "schemes", "rows", "started_at", "finished_at",
    "formal_quality_evaluation", "human_reviewed",
}
_ROW_FIELDS = {
    "case_id", "scheme", "status", "retrieved_chunk_ids", "recall_at_10",
    "mrr", "human_quality", "usage", "usage_known", "provider_calls", "errors",
    # Runtime rows may carry answer/evidence/audit details.  These are still
    # explicitly listed so arbitrary private fields cannot cross the boundary.
    "answer", "citations", "gaps", "context_metadata", "error_type", "seconds",
    "logical_provider_calls", "index_fingerprint", "corpus_fingerprint",
}
_REQUIRED_ROW_FIELDS = {
    "case_id", "scheme", "status", "retrieved_chunk_ids", "recall_at_10",
    "mrr", "human_quality", "usage", "usage_known", "provider_calls", "errors",
}
_SENSITIVE = ("authorization=", "bearer ", "api_key", "secret", "password", "dsn=")


def _canonical(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                      allow_nan=False).encode("utf-8")


def _fingerprint(value: Any) -> str:
    return hashlib.sha256(_canonical(value)).hexdigest()


def _strict_json(value: Any, path: str = "$") -> None:
    """Reject values which JSON encoding would silently coerce or hide."""
    if value is None or isinstance(value, (str, bool, int)):
        return
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(f"non_finite_json:{path}")
        return
    if isinstance(value, list):
        for index, item in enumerate(value):
            _strict_json(item, f"{path}[{index}]")
        return
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str):
                raise ValueError(f"non_string_json_key:{path}")
            _strict_json(item, f"{path}.{key}")
        return
    raise ValueError(f"non_json_value:{path}")


def _check_sensitive(value: Any, path: str = "$") -> None:
    if isinstance(value, str):
        lowered = value.lower()
        if any(marker in lowered for marker in _SENSITIVE):
            raise ValueError(f"sensitive_value:{path}")
    elif isinstance(value, list):
        for index, item in enumerate(value):
            _check_sensitive(item, f"{path}[{index}]")
    elif isinstance(value, dict):
        for key, item in value.items():
            lowered = key.lower()
            if any(marker.strip("=") in lowered for marker in ("authorization", "api_key", "secret", "password", "dsn")):
                raise ValueError(f"sensitive_field:{path}.{key}")
            _check_sensitive(item, f"{path}.{key}")


def _require_digest(value: Any, name: str) -> str:
    if not isinstance(value, str) or len(value) != 64 or any(char not in "0123456789abcdef" for char in value):
        raise ValueError(f"invalid_{name}")
    return value


def _expected_identity(config: dict[str, Any]) -> dict[str, str]:
    config = validate_bound_runtime_config(config)
    try:
        base = config["base_config"]
        corpus = base["corpus"]
        index = corpus["index_snapshot"]
        owner_id = base["owner_id"]
        index_fingerprint = index["fingerprint"]
        corpus_fingerprint = corpus["snapshot_fingerprint"]
    except (KeyError, TypeError) as exc:
        raise ValueError("invalid_bound_config") from exc
    return {
        "config_fingerprint": _fingerprint(config),
        "index_snapshot_fingerprint": _require_digest(index_fingerprint, "index_snapshot_fingerprint"),
        "corpus_snapshot_fingerprint": _require_digest(corpus_fingerprint, "corpus_snapshot_fingerprint"),
        "owner_id": owner_id,
    }


def _timestamp(value: Any) -> datetime:
    if type(value) is not str or value != value.strip():
        raise ValueError("result_timestamp")
    try:
        saved = datetime.fromisoformat(value)
    except ValueError:
        raise ValueError("result_timestamp") from None
    if saved.tzinfo is None or saved.utcoffset() is None:
        raise ValueError("result_timestamp_timezone")
    return saved


def _usage(value: Any) -> dict[str, int] | None:
    if value is None:
        return None
    if (type(value) is not dict or set(value) != {"input_tokens", "output_tokens", "total_tokens"}
            or normalized_usage(value) != value):
        raise ValueError("result_usage")
    return value


def _seconds(value: Any) -> None:
    if type(value) not in {int, float} or not math.isfinite(value) or value < 0:
        raise ValueError("result_seconds")


def _provider_usage(calls: Any, *, scheme: str) -> dict[str, int] | None:
    if type(calls) is not list or len(calls) > (3 if scheme == "hybrid_rerank" else 2):
        raise ValueError("result_provider_calls")
    kinds = {"embedding", "chat_stream", "rerank"} if scheme == "hybrid_rerank" else {"embedding", "chat_stream"}
    statuses = {"completed", "failed", "timed_out", "cancelled"}
    billing_fields = {"input_tokens", "prompt_tokens", "output_tokens", "completion_tokens", "total_tokens"}
    for call in calls:
        if (type(call) is not dict
                or set(call) != {"kind", "status", "usage", "attempts", "seconds"}
                or type(call["kind"]) is not str or call["kind"] not in kinds
                or type(call["status"]) is not str or call["status"] not in statuses
                or type(call["attempts"]) is not list):
            raise ValueError("result_provider_call_schema")
        _seconds(call["seconds"])
        _usage(call["usage"])
        for attempt in call["attempts"]:
            if (type(attempt) is not dict
                    or not {"kind", "status", "usage"} <= set(attempt)
                    or not set(attempt) <= {"kind", "status", "usage", "reported_usage", "model"}
                    or attempt["kind"] != call["kind"]
                    or type(attempt["status"]) is not str or attempt["status"] not in statuses):
                raise ValueError("result_provider_attempt_schema")
            _usage(attempt["usage"])
            if "model" in attempt and (type(attempt["model"]) is not str or not attempt["model"]
                                       or len(attempt["model"]) > 200):
                raise ValueError("result_provider_attempt_model")
            reported = attempt.get("reported_usage")
            if reported is not None and (type(reported) is not dict or not set(reported) <= billing_fields
                                         or any(type(number) is not int or number < 0 for number in reported.values())):
                raise ValueError("result_provider_reported_usage")
        # Empty attempts are retained for historical declared fixtures.  Real
        # attempts, when present, must account for the entire logical call.
        if call["attempts"] and call["usage"] != sum_usage([attempt["usage"] for attempt in call["attempts"]]):
            raise ValueError("result_provider_attempt_usage_drift")
    return sum_usage([call["usage"] for call in calls])


def validate_experiment_result(
    value: dict[str, Any], *, expected_config: dict[str, Any] | None = None,
    expected_cases: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Validate and return a detached result value.

    ``expected_config`` and ``expected_cases`` are required by formal callers;
    accepting them as optional keeps this helper useful for package inspection.
    When supplied, they are authoritative and rows cannot complete or change
    the selected matrix implicitly.
    """
    _strict_json(value)
    if not isinstance(value, dict) or set(value) != _TOP_LEVEL:
        raise ValueError("result_top_level_schema")
    if value["schema_version"] != SCHEMA_VERSION:
        raise ValueError("result_schema_version")
    if not isinstance(value["schemes"], list) or value["schemes"] != list(_SCHEMES):
        raise ValueError("result_schemes")
    if not isinstance(value["rows"], list):
        raise ValueError("result_rows")
    if type(value["split"]) is not str or value["split"] not in {"dev", "holdout"}:
        raise ValueError("result_split")
    if _timestamp(value["finished_at"]) < _timestamp(value["started_at"]):
        raise ValueError("result_time_window")
    if not isinstance(value["formal_quality_evaluation"], bool) or not isinstance(value["human_reviewed"], bool):
        raise ValueError("result_review_flags")
    if value["formal_quality_evaluation"] and not value["human_reviewed"]:
        raise ValueError("formal_quality_requires_human_review")
    if value["formal_quality_evaluation"]:
        # v1 records execution and retrieval metrics; it has no independently
        # bound review record for the generated answers.  Reviewing questions
        # and gold evidence cannot certify the answer's semantic quality.
        raise ValueError("result_v1_answer_quality_review_not_supported")

    cases_supplied = expected_cases is not None
    expected_cases = [] if expected_cases is None else copy.deepcopy(expected_cases)
    _strict_json(expected_cases)
    if not isinstance(expected_cases, list) or any(not isinstance(case, dict) for case in expected_cases):
        raise ValueError("invalid_expected_cases")
    for name in ("config_fingerprint", "dataset_fingerprint", "index_snapshot_fingerprint", "corpus_snapshot_fingerprint"):
        _require_digest(value.get(name), name)
    if type(value["owner_id"]) is not str or not value["owner_id"].strip():
        raise ValueError("invalid_owner_id")
    if expected_config is not None:
        identity = _expected_identity(expected_config)
        for key, expected in identity.items():
            if value.get(key) != expected:
                raise ValueError(f"result_{key}_drift")
    if cases_supplied and value["dataset_fingerprint"] != _fingerprint(expected_cases):
        raise ValueError("result_dataset_fingerprint_drift")

    case_ids = [case.get("id") for case in expected_cases]
    if any(not isinstance(case_id, str) or not case_id for case_id in case_ids) or len(set(case_ids)) != len(case_ids):
        raise ValueError("invalid_expected_cases")
    if any(case.get("split") != value["split"] for case in expected_cases):
        raise ValueError("result_case_split_drift")
    case_map = {case["id"]: case for case in expected_cases}
    for case in expected_cases:
        if "expected_chunk_ids" in case:
            gold = case["expected_chunk_ids"]
            if (type(gold) is not list or any(type(item) is not str or not item for item in gold)
                    or len(set(gold)) != len(gold)):
                raise ValueError("result_expected_gold")
    expected_keys = {(case_id, scheme) for case_id in case_ids for scheme in _SCHEMES}
    seen: set[tuple[str, str]] = set()
    for row in value["rows"]:
        if (not isinstance(row, dict) or not _REQUIRED_ROW_FIELDS <= set(row)
                or not set(row) <= _ROW_FIELDS):
            raise ValueError("result_row_schema")
        _check_sensitive({name: row[name] for name in ("errors", "error_type", "provider_calls") if name in row})
        case_id, scheme = row["case_id"], row["scheme"]
        if type(case_id) is not str or not case_id or type(scheme) is not str or scheme not in _SCHEMES:
            raise ValueError("result_case_scheme_matrix")
        key = (case_id, scheme)
        if key in seen:
            raise ValueError("result_case_scheme_matrix")
        seen.add(key)
        if not isinstance(row["retrieved_chunk_ids"], list) or not all(isinstance(item, str) for item in row["retrieved_chunk_ids"]):
            raise ValueError("result_chunk_ids")
        if (type(row["errors"]) is not list or any(type(error) is not str for error in row["errors"])
                or ("error_type" in row and type(row["error_type"]) is not str)):
            raise ValueError("result_audit_fields")
        if type(row["status"]) is not str or row["status"] not in {"completed", "partial", "failed", "timed_out", "cancelled"}:
            raise ValueError("result_status")
        metrics = (row["recall_at_10"], row["mrr"])
        if metrics != (None, None) and any(type(number) not in (int, float) or not 0 <= number <= 1 for number in metrics):
            raise ValueError("result_metrics")
        case = case_map.get(case_id)
        if case is not None and "expected_chunk_ids" in case:
            expected_metrics = retrieval_metrics(row["retrieved_chunk_ids"], case["expected_chunk_ids"], k=10)
            if any(row[name] != number for name, number in expected_metrics.items()):
                raise ValueError("result_metrics_drift")
        if not isinstance(row["usage_known"], bool):
            raise ValueError("result_usage_flag")
        usage = _usage(row["usage"])
        audited_usage = _provider_usage(row["provider_calls"], scheme=scheme)
        if usage != audited_usage or row["usage_known"] is not (audited_usage is not None):
            raise ValueError("result_provider_usage_drift")
        if "logical_provider_calls" in row:
            count = row["logical_provider_calls"]
            limit = 3 if scheme == "hybrid_rerank" else 2
            if type(count) is not int or count != len(row["provider_calls"]) or not 0 <= count <= limit:
                raise ValueError("result_logical_provider_calls")
        if "seconds" in row:
            _seconds(row["seconds"])
    if cases_supplied and seen != expected_keys:
        raise ValueError("result_case_scheme_matrix")
    return copy.deepcopy(value)


def _json_bytes(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False).encode("utf-8") + b"\n"


def _stage_file(path: Path, raw: bytes, owned: dict[str, tuple[int, int, bytes]]) -> None:
    with path.open("xb") as stream:
        identity = os.fstat(stream.fileno())
        owned[path.name] = (identity.st_dev, identity.st_ino, raw)
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())


def _still_owned(path: Path, identity: tuple[int, int, bytes], *, partial: bool = False) -> bool:
    try:
        before = path.lstat()
        if not stat.S_ISREG(before.st_mode) or (before.st_dev, before.st_ino) != identity[:2]:
            return False
        raw = path.read_bytes()
        after = path.lstat()
        return (after.st_dev, after.st_ino) == identity[:2] and (identity[2].startswith(raw) if partial else raw == identity[2])
    except OSError:
        return False


def _cleanup(directory: Path, owned: dict[str, tuple[int, int, bytes]], *, partial: bool = False) -> None:
    for name, identity in owned.items():
        path = directory / name
        if _still_owned(path, identity, partial=partial):
            try:
                path.unlink()
            except OSError:
                pass
    try:
        directory.rmdir()
    except OSError:
        pass


def write_experiment_result(value: dict[str, Any], output_dir: str | os.PathLike[str], *, expected_config=None, expected_cases=None) -> Path:
    """Validate and publish result.json plus a manifest with no overwrite."""
    requested = Path(output_dir)
    if requested.exists() or requested.is_symlink():
        raise FileExistsError("experiment result output exists")
    saved = validate_experiment_result(value, expected_config=expected_config, expected_cases=expected_cases)
    parent = requested.parent.resolve()
    parent.mkdir(parents=True, exist_ok=True)
    output = parent / requested.name
    if output.exists() or output.is_symlink():
        raise FileExistsError("experiment result output exists")
    result_raw = _json_bytes(saved)
    manifest = {
        "schema_version": "support-retrieval-experiment-result-manifest-v1",
        "status": "complete",
        "result_fingerprint": _fingerprint(saved),
        "files": {"result.json": {"sha256": hashlib.sha256(result_raw).hexdigest(), "byte_size": len(result_raw)}},
    }
    manifest_raw = _json_bytes(manifest)
    staging = Path(tempfile.mkdtemp(prefix=f".{output.name}.", dir=parent))
    staged: dict[str, tuple[int, int, bytes]] = {}
    published: dict[str, tuple[int, int, bytes]] = {}
    owns_output = False
    try:
        _stage_file(staging / "result.json", result_raw, staged)
        _stage_file(staging / "manifest.json", manifest_raw, staged)
        output.mkdir(exist_ok=False)
        owns_output = True
        for name in ("result.json", "manifest.json"):
            if name == "manifest.json" and not all(_still_owned(output / prior, identity) for prior, identity in published.items()):
                raise OSError("result changed before manifest commit")
            os.link(staging / name, output / name)
            published[name] = staged[name]
    except BaseException:
        if owns_output:
            _cleanup(output, published)
            try:
                output.rmdir()
            except OSError:
                pass
        _cleanup(staging, staged, partial=True)
        raise
    # The manifest link is the commit point. Temporary cleanup must not
    # retract a complete result or turn a committed publication into failure.
    _cleanup(staging, staged)
    return output

