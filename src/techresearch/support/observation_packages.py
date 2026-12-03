"""Portable, scoped diagnostic observations, without inferred answers or reviews."""

import hashlib
import json
import math
from datetime import datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

from .diagnostic_contracts import TOOL_ARGUMENTS

PACKAGE_SCHEMA = "support-observation-package-v1"
EXPORT_SCHEMA = "support-observation-export-v1"
MAX_PACKAGE_BYTES = 2 * 1024 * 1024
_PACKAGE_FIELDS = {
    "schema_version", "package_id", "owner_id", "environment_id", "started_at",
    "finished_at", "task_ids", "observations", "fingerprint",
}
_OBSERVATION_FIELDS = {
    "kind", "observation_id", "environment_id", "observed_at", "captured_at",
    "tool_name", "arguments", "result", "result_sha256",
}
_PRIVATE_FIELDS = {
    "scenario", "fault_id", "oracle", "gold", "gold_answer", "expected_root_cause",
    "controller", "control_root", "control_token", "manifest", "manifest_path",
    "binding", "binding_sha256", "delay_binding", "journal", "journal_path",
    "password", "token", "access_token", "api_key", "dashscope_api_key",
    "authorization", "database_url", "broker_url", "mcp_token", "supportlab_control_token",
    "supportlab_mcp_token", "supportlab_database_password", "supportlab_probe_database_password",
    "supportlab_database_url", "supportlab_database_probe_url", "supportlab_broker_url",
    "supportlab_broker_probe_url",
    "client_instance_id", "session_instance_id", "mcp_container_id",
}
_INVALID = "observation_package_invalid"
_CORRUPT = "observation_package_corrupt"
_SCOPE = "observation_scope_mismatch"


class ObservationPackageError(ValueError):
    def __init__(self, code: str):
        super().__init__("诊断观察包操作失败")
        self.code = code


def _require(condition, code=_INVALID):
    if not condition:
        raise ObservationPackageError(code)


def _json_bytes(value):
    """Reject non-JSON values before encoding can coerce keys or recurse deeply."""
    def visit(item, depth, active):
        kind = type(item)
        if kind in {dict, list}:
            _require(depth <= 32 and id(item) not in active)
            active.add(id(item))
            if kind is dict:
                for key, child in item.items():
                    _require(type(key) is str)
                    visit(child, depth + 1, active)
            else:
                for child in item:
                    visit(child, depth + 1, active)
            active.remove(id(item))
        else:
            _require(item is None or kind in {str, bool, int, float})
            _require(kind is not float or math.isfinite(item))

    try:
        visit(value, 0, set())
        return json.dumps(value, ensure_ascii=False, sort_keys=True,
                          separators=(",", ":"), allow_nan=False).encode("utf-8")
    except (TypeError, ValueError, OverflowError, RecursionError, UnicodeError) as exc:
        if isinstance(exc, ObservationPackageError):
            raise
        raise ObservationPackageError(_INVALID) from None


def _hash(value):
    return hashlib.sha256(_json_bytes(value)).hexdigest()


def _identifier(value):
    _require(type(value) is str and 1 <= len(value) <= 100 and value == value.strip())


def _uuid(value):
    try:
        _require(type(value) is str and str(UUID(value)) == value)
    except (ValueError, TypeError, AttributeError):
        raise ObservationPackageError(_INVALID) from None


def _time(value):
    try:
        _require(type(value) is str and len(value) <= 64)
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        _require(parsed.tzinfo is not None and parsed.utcoffset() is not None)
        return parsed
    except (ValueError, TypeError, OverflowError):
        raise ObservationPackageError(_INVALID) from None


def _result_scope(value, *, environment_id, task_ids):
    if type(value) is dict:
        for key, child in value.items():
            _require(key.casefold().replace("-", "_") not in _PRIVATE_FIELDS)
            if key == "environment_id":
                _require(child == environment_id, _SCOPE)
            elif key == "task_id":
                _require(type(child) is str and child in task_ids, _SCOPE)
            _result_scope(child, environment_id=environment_id, task_ids=task_ids)
    elif type(value) is list:
        for child in value:
            _result_scope(child, environment_id=environment_id, task_ids=task_ids)


def _validate_observation(row, *, environment_id, task_ids, start, finish):
    _require(type(row) is dict and set(row) == _OBSERVATION_FIELDS)
    _uuid(row["observation_id"])
    _require(row["kind"] == "tool")
    _require(row["environment_id"] == environment_id, _SCOPE)
    observed, captured = _time(row["observed_at"]), _time(row["captured_at"])
    _require(start <= observed <= captured <= finish)
    tool, arguments, result = row["tool_name"], row["arguments"], row["result"]
    _require(type(tool) is str and tool in TOOL_ARGUMENTS and type(arguments) is dict)
    _require(arguments.get("environment_id") == environment_id, _SCOPE)
    encoded_arguments = _json_bytes(arguments)
    _require(len(encoded_arguments) <= 8192)
    try:
        TOOL_ARGUMENTS[tool].model_validate_json(encoded_arguments)
    except ValueError:
        raise ObservationPackageError(_INVALID) from None
    if tool == "get_recent_logs":
        since, until = _time(arguments["since"]), _time(arguments["until"])
        _require(start <= since <= until <= finish and until - since <= timedelta(hours=1))
    _require(type(result) is dict and type(result.get("status")) is str
             and result["status"] in {"ok", "error"})
    _require(_time(result.get("observed_at")) == observed)
    if result["status"] == "error":
        _require(type(result.get("error_code")) is str and bool(result["error_code"].strip()))
    _require(len(_json_bytes(result)) <= 64 * 1024)
    _result_scope(result, environment_id=environment_id, task_ids=task_ids)
    _require(row["result_sha256"] == _hash(result), _CORRUPT)


def build_observation_package(*, owner_id, environment_id, started_at, finished_at,
                              observations, task_ids=None, package_id=None):
    """Copy already captured observations, preserving their JSON values and order."""
    _require(type(observations) is list and 1 <= len(observations) <= 32)
    rows = json.loads(_json_bytes(observations))
    for row in rows:
        _require(type(row) is dict and set(row) == _OBSERVATION_FIELDS - {"result_sha256"})
        row["result_sha256"] = _hash(row["result"])
    package = {
        "schema_version": PACKAGE_SCHEMA, "package_id": str(uuid4()) if package_id is None else package_id,
        "owner_id": owner_id, "environment_id": environment_id,
        "started_at": started_at, "finished_at": finished_at,
        "task_ids": [] if task_ids is None else task_ids, "observations": rows,
    }
    package["fingerprint"] = _hash(package)
    return validate_observation_package(package, owner_id=owner_id, environment_id=environment_id)


def validate_observation_package(package, *, owner_id, environment_id):
    """Check data integrity and explicit scope; hashes do not authenticate a probe."""
    encoded = _json_bytes(package)
    _require(len(encoded) <= MAX_PACKAGE_BYTES)
    _require(type(package) is dict and set(package) == _PACKAGE_FIELDS)
    _require(package["schema_version"] == PACKAGE_SCHEMA)
    _identifier(package["owner_id"])
    _identifier(package["environment_id"])
    _identifier(owner_id)
    _identifier(environment_id)
    _require(package["owner_id"] == owner_id and package["environment_id"] == environment_id, _SCOPE)
    _uuid(package["package_id"])
    tasks, rows = package["task_ids"], package["observations"]
    _require(type(tasks) is list and len(tasks) <= 32)
    for task in tasks:
        _uuid(task)
    _require(len(set(tasks)) == len(tasks))
    _require(type(rows) is list and 1 <= len(rows) <= 32)
    start, finish = _time(package["started_at"]), _time(package["finished_at"])
    _require(timedelta(0) <= finish - start <= timedelta(hours=1))
    seen = set()
    for row in rows:
        _validate_observation(row, environment_id=environment_id, task_ids=set(tasks), start=start, finish=finish)
        _require(row["observation_id"] not in seen)
        seen.add(row["observation_id"])
    _require(package["fingerprint"] == _hash({k: v for k, v in package.items() if k != "fingerprint"}), _CORRUPT)
    return json.loads(encoded)


def export_observation_package(package, output, *, owner_id, environment_id):
    """Manifest-last publication in a new local directory; existing data is kept."""
    saved = validate_observation_package(package, owner_id=owner_id, environment_id=environment_id)
    output = Path(output)
    raw = _json_bytes(saved)
    manifest = {
        "schema_version": EXPORT_SCHEMA, "package_id": saved["package_id"],
        "package_sha256": hashlib.sha256(raw).hexdigest(), "byte_size": len(raw),
    }
    created = False
    published = []
    try:
        output.parent.mkdir(parents=True, exist_ok=True)
        try:
            output.mkdir(exist_ok=False)
        except FileExistsError:
            raise ObservationPackageError("observation_export_exists") from None
        created = True
        for name, data in (("package.json", raw), ("manifest.json", _json_bytes(manifest))):
            with (output / name).open("xb") as stream:
                published.append(name)
                stream.write(data)
    except BaseException as exc:
        if created:
            for name in published:
                try:
                    (output / name).unlink(missing_ok=True)
                except OSError:
                    pass
            try:
                output.rmdir()
            except OSError:
                pass
        if isinstance(exc, OSError):
            raise ObservationPackageError("observation_export_failed") from None
        raise
    return output


def _strict_load(raw):
    def pairs(items):
        value = {}
        for key, item in items:
            _require(key not in value, _CORRUPT)
            value[key] = item
        return value

    def constant(_):
        raise ObservationPackageError(_CORRUPT)

    try:
        return json.loads(raw, object_pairs_hook=pairs, parse_constant=constant)
    except (ValueError, TypeError, RecursionError):
        raise ObservationPackageError(_CORRUPT) from None


def load_observation_package(directory, *, owner_id, environment_id):
    """Load only committed fixed files, checking actual bytes before semantics."""
    directory = Path(directory)
    try:
        _require(directory.exists() and directory.is_dir(), "observation_package_missing")
        _require(not directory.is_symlink(), _CORRUPT)
        entries = {p.name for p in directory.iterdir()}
        _require({"package.json", "manifest.json"} <= entries, "observation_package_missing")
        _require(entries == {"package.json", "manifest.json"}, _CORRUPT)
        contents = {}
        for name, maximum in (("package.json", MAX_PACKAGE_BYTES), ("manifest.json", 4096)):
            file = directory / name
            _require(not file.is_symlink() and file.is_file(), _CORRUPT)
            with file.open("rb") as stream:
                raw = stream.read(maximum + 1)
            _require(0 < len(raw) <= maximum, _CORRUPT)
            contents[name] = raw
    except OSError:
        raise ObservationPackageError(_CORRUPT) from None
    manifest = _strict_load(contents["manifest.json"])
    _require(type(manifest) is dict and set(manifest) == {
        "schema_version", "package_id", "package_sha256", "byte_size",
    }, _CORRUPT)
    raw = contents["package.json"]
    _require(manifest["schema_version"] == EXPORT_SCHEMA
             and type(manifest["byte_size"]) is int and manifest["byte_size"] == len(raw)
             and manifest["package_sha256"] == hashlib.sha256(raw).hexdigest(), _CORRUPT)
    package = _strict_load(raw)
    _require(type(package) is dict and package.get("package_id") == manifest["package_id"], _CORRUPT)
    return validate_observation_package(package, owner_id=owner_id, environment_id=environment_id)
