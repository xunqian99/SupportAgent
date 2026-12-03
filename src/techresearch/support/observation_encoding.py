"""Lossless representations of already bounded current observations."""

import json
from copy import deepcopy

ENVIRONMENT_PATHS = (
    "/environment_id", "/arguments/environment_id", "/result/environment_id", "/result_metadata/environment_id",
)
TIME_PATHS = ("/result/observed_at", "/result_metadata/observed_at")
ENCODING_FIELDS = {"observation_encoding", "observation_common_fields", "observation_common_paths", "observation_aliases"}


def _json(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _parent(row, path):
    parts = path.split("/")[1:]
    value = row
    for part in parts[:-1]:
        if type(value) is not dict or part not in value:
            raise ValueError("invalid_observation_encoding")
        value = value[part]
    if type(value) is not dict:
        raise ValueError("invalid_observation_encoding")
    return value, parts[-1]


def _indices(value, length):
    if (type(value) is not list or not value
            or any(type(index) is not int or not 0 <= index < length for index in value)
            or value != sorted(set(value))):
        raise ValueError("invalid_observation_encoding")
    return value


def expand_compose_observations(data: dict) -> list[dict]:
    """Restore explicit fields in a copy of a complete prompt or codec region."""
    rows = deepcopy(data.get("observations", []))
    if not ENCODING_FIELDS.intersection(data):
        return rows
    version, common = data.get("observation_encoding"), data.get("observation_common_fields")
    if (type(rows) is not list or len(rows) < 2 or any(type(row) is not dict for row in rows)
            or type(common) is not dict or set(common) != {"environment_id"}
            or type(common["environment_id"]) is not str or not common["environment_id"]):
        raise ValueError("invalid_observation_encoding")
    if version == "shared-environment-v1":
        if ("observation_common_paths" in data or "observation_aliases" in data
                or any("environment_id" in row for row in rows)):
            raise ValueError("invalid_observation_encoding")
        for row in rows:
            row.update(common)
        return rows
    paths = data.get("observation_common_paths")
    if (version != "shared-environment-v2" or type(paths) is not dict
            or not set(paths) <= set(ENVIRONMENT_PATHS) or "/environment_id" not in paths):
        raise ValueError("invalid_observation_encoding")
    for path, indices in paths.items():
        _indices(indices, len(rows))
        if path == "/environment_id" and indices != list(range(len(rows))):
            raise ValueError("invalid_observation_encoding")
        for index in indices:
            parent, leaf = _parent(rows[index], path)
            if leaf in parent:
                raise ValueError("invalid_observation_encoding")
            parent[leaf] = common["environment_id"]
    if "observation_aliases" in data:
        aliases = data["observation_aliases"]
        if type(aliases) is not dict or not aliases or not set(aliases) <= set(TIME_PATHS):
            raise ValueError("invalid_observation_encoding")
        for path, declaration in aliases.items():
            if (type(declaration) is not dict or set(declaration) != {"from", "rows"}
                    or declaration["from"] != "/observed_at"):
                raise ValueError("invalid_observation_encoding")
            for index in _indices(declaration["rows"], len(rows)):
                value = rows[index].get("observed_at")
                parent, leaf = _parent(rows[index], path)
                if type(value) is not str or not value or leaf in parent:
                    raise ValueError("invalid_observation_encoding")
                parent[leaf] = value
    return rows


def compose_observation_view(rows, counter):
    """Select a strictly smaller complete representation; retain plain on ties."""
    plain = {"observations": rows}
    if (len(rows) < 2 or any(type(row.get("environment_id")) is not str or not row["environment_id"] for row in rows)
            or len({row["environment_id"] for row in rows}) != 1):
        return plain
    environment = rows[0]["environment_id"]
    v1 = {
        "observations": [{key: value for key, value in row.items() if key != "environment_id"} for row in rows],
        "observation_encoding": "shared-environment-v1",
        "observation_common_fields": {"environment_id": environment},
    }
    v2 = {
        "observations": deepcopy(rows), "observation_encoding": "shared-environment-v2",
        "observation_common_fields": {"environment_id": environment}, "observation_common_paths": {},
    }
    for path in ENVIRONMENT_PATHS:
        indices = []
        for index, row in enumerate(v2["observations"]):
            try:
                parent, leaf = _parent(row, path)
            except ValueError:
                continue
            if type(parent.get(leaf)) is str and parent[leaf] == environment:
                del parent[leaf]
                indices.append(index)
        if indices:
            v2["observation_common_paths"][path] = indices
    timed = deepcopy(v2)
    aliases = {}
    for path in TIME_PATHS:
        indices = []
        for index, row in enumerate(timed["observations"]):
            try:
                parent, leaf = _parent(row, path)
            except ValueError:
                continue
            if (type(row.get("observed_at")) is str and row["observed_at"]
                    and type(parent.get(leaf)) is str and parent[leaf] == row["observed_at"]):
                del parent[leaf]
                indices.append(index)
        if indices:
            aliases[path] = {"from": "/observed_at", "rows": indices}
    if aliases:
        timed["observation_aliases"] = aliases
    best, size = plain, counter.count(_json(plain))
    for candidate in (v1, v2, timed):
        candidate_size = counter.count(_json(candidate))
        if candidate_size < size:
            best, size = candidate, candidate_size
    return best
