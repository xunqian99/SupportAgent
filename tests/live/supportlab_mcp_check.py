"""L2d assertion stage: real, separately running read-only diagnostic MCP.

These assertions precede the owned-resource fixture. They accept actual Docker,
MCP, HTTP, Redis, PostgreSQL and JSONL observations; no scenario fixture or model
can supply the underlying facts. Importing this file creates no resources.
"""

from __future__ import annotations

import argparse
import ast
import asyncio
import json
import math
import re
import secrets
import time
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID, uuid4

import supportlab_task_check as l1
from supportlab_task_check import (
    assert_owned_resource as assert_l1_owned_resource,
)
from supportlab_task_check import (
    assert_same_worker_restart as assert_l1_same_worker_restart,
)
from supportlab_task_check import (
    assert_stopped_worker_retains_queued_task as assert_l1_stopped_worker_retains_queued_task,
)
from supportlab_task_check import (
    assert_successful_task as assert_l1_successful_task,
)

OWNER_LABEL = "techresearch.acceptance_owner"
ROLE_LABEL = "techresearch.acceptance_role"
PROJECT_LABEL = "com.docker.compose.project"
L1_DRIVER_SHA256 = "6ab782a655fd10d8192eeae122845e5f54f23b94e595d3d759c38da213775de1"
L1_ASSERTION_SHA256 = "8f7aa99f6daaa467d8a0ca60f168f6feccc5f8597066ac51474cde2267289ee2"
RESOURCE_ROLES = frozenset({"network", "postgres", "redis", "api", "downstream", "worker", "mcp"})
L2_MODULE_PATHS = {
    "techresearch.supportlab_config": "/app/src/techresearch/supportlab_config.py",
    "techresearch.supportlab_app": "/app/src/techresearch/supportlab_app.py",
    "techresearch.supportlab_probes": "/app/src/techresearch/supportlab_probes.py",
    "techresearch.supportlab_bootstrap": "/app/src/techresearch/supportlab_bootstrap.py",
    "techresearch.supportlab_downstream": "/app/src/techresearch/supportlab_downstream.py",
    "techresearch.support.diagnostic_mcp": "/app/src/techresearch/support/diagnostic_mcp.py",
    "techresearch.support.diagnostic_contracts": "/app/src/techresearch/support/diagnostic_contracts.py",
}
TOOL_ARGUMENTS = {
    "get_service_health": {"environment_id": "string", "service_id": "string"},
    "get_queue_status": {"environment_id": "string", "queue_name": "string"},
    "get_worker_status": {"environment_id": "string"},
    "check_database_connection": {"environment_id": "string"},
    "get_recent_logs": {
        "environment_id": "string", "service_id": "string", "since": "string",
        "until": "string", "limit": "integer",
    },
    "get_dependency_status": {"environment_id": "string", "dependency_id": "string"},
}
REJECTION_CASES = frozenset({
    "foreign_environment", "unregistered_service", "unregistered_queue",
    "unregistered_dependency", "log_path", "naive_time", "wide_time", "invalid_limit",
    "arbitrary_sql", "arbitrary_shell", "arbitrary_url_tool",
})
SAFE_PROBE_ERRORS = frozenset({"probe_timeout", "probe_unavailable", "probe_contract_error", "probe_failed"})


def _stamp(value: str) -> datetime:
    assert type(value) is str
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    assert parsed.tzinfo is not None and parsed.utcoffset() == timedelta(0)
    return parsed.astimezone(UTC)


def _sha256(value: Any) -> str:
    assert type(value) is str and re.fullmatch(r"[0-9a-f]{64}", value)
    return value


def _latency(value: Any, *, positive: bool = False) -> None:
    assert type(value) in {int, float} and math.isfinite(value)
    assert value > 0 if positive else value >= 0


def _safe_json(value: Any, secrets: list[str] | tuple[str, ...]) -> bytes:
    assert len(secrets) >= 3 and len(set(secrets)) == len(secrets)
    assert all(type(secret) is str and len(secret) >= 24 for secret in secrets)
    raw = json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf-8")
    assert len(raw) <= 65536
    text = raw.decode("utf-8")
    assert all(type(secret) is str and secret and secret not in text for secret in secrets)
    lowered = text.casefold()
    assert not any(marker in lowered for marker in (
        "postgresql://", "postgresql+psycopg://", "redis://", "traceback", "fault_id", "oracle",
        '"scenario"', "supportlab_control_token", "dashscope_api_key", "gold_answer", "runbook",
    ))
    return raw


def _connection(call: dict) -> tuple[int, int, str]:
    for key in ("client_instance_id", "session_instance_id"):
        assert type(call[key]) is int and call[key] > 0
    _sha256(call["mcp_container_id"])
    return call["client_instance_id"], call["session_instance_id"], call["mcp_container_id"]


def _worker_fact(result: dict, *, responding: bool) -> None:
    assert result["status"] == "ok"
    assert type(result["ping_responded"]) is bool and type(result["queues_responded"]) is bool
    assert result["reachable"] is (result["ping_responded"] or result["queues_responded"])
    if responding:
        assert result["ping_responded"] is True and result["queues_responded"] is True
        assert result["response_state"] == "responding" and result["queue_subscribed"] is True
        assert result["unregistered_queue_count"] == 0
    else:
        assert result["ping_responded"] is False and result["queues_responded"] is False
        assert result["response_state"] == "no_response" and result["reachable"] is False
        assert result["queue_subscribed"] is None and result["unregistered_queue_count"] is None
    assert not {"stopped", "scenario", "fault_id", "worker_pid", "raw_queues"} & result.keys()


def assert_owned_l2_resource(
    inspection: dict, *, resource_id: str, owner: str, role: str, project: str,
) -> None:
    """L1 roles keep their original guard; only MCP adds an independent guard."""
    assert role in RESOURCE_ROLES
    if role != "mcp":
        assert_l1_owned_resource(inspection, resource_id=resource_id, owner=owner, role=role, project=project)
        return
    _sha256(resource_id)
    assert re.fullmatch(r"[0-9a-f]{32}", owner) and project == "supportlab-l1d-" + owner[:12]
    assert inspection["Id"] == resource_id
    labels = inspection["Config"]["Labels"]
    assert labels[OWNER_LABEL] == owner and labels[ROLE_LABEL] == "mcp" and labels[PROJECT_LABEL] == project
    assert inspection["HostConfig"]["RestartPolicy"]["Name"] in {"", "no"}


def assert_mcp_container_isolation(
    inspection: dict, *, resource_id: str, owner: str, project: str, image_id: str,
    source_path: str, logs_path: str, writer_password: str,
) -> None:
    assert_owned_l2_resource(inspection, resource_id=resource_id, owner=owner, role="mcp", project=project)
    assert re.fullmatch(r"sha256:[0-9a-f]{64}", image_id) and inspection["Image"] == image_id
    mounts = {row["Destination"]: row for row in inspection["Mounts"]}
    assert set(mounts) == {"/app/src", "/app/l1d-logs"}
    for target, source in (("/app/src", source_path), ("/app/l1d-logs", logs_path)):
        assert mounts[target]["Type"] == "bind" and mounts[target]["Source"] == source
        assert mounts[target]["RW"] is False
    environment = dict(item.split("=", 1) for item in inspection["Config"]["Env"])
    required = {
        "SUPPORTLAB_ENVIRONMENT_ID", "SUPPORTLAB_OWNER_ID", "SUPPORTLAB_MCP_TOKEN", "SUPPORTLAB_API_URL",
        "SUPPORTLAB_BROKER_PROBE_URL", "SUPPORTLAB_DATABASE_PROBE_URL", "SUPPORTLAB_DEPENDENCY_URL",
        "SUPPORTLAB_QUEUE", "SUPPORTLAB_WORKER_NAME", "SUPPORTLAB_LOG_DIR", "SUPPORTLAB_NETWORK_TIMEOUT_SECONDS",
        "SUPPORTLAB_PROBE_TIMEOUT_SECONDS", "SUPPORTLAB_ALLOWED_HOSTS",
    }
    assert required <= environment.keys()
    assert not {"DATABASE_URL", "REDIS_URL", "SUPPORTLAB_DATABASE_URL", "SUPPORTLAB_BROKER_URL",
                "SUPPORTLAB_DOWNSTREAM_URL", "SUPPORTLAB_CONTROL_TOKEN", "SUPPORTLAB_PROBE_DATABASE_PASSWORD"} & environment.keys()
    assert not any(re.search(r"(?:API_KEY|MODEL|CONTROL|DOCKER|WRITER|POSTGRES_PASSWORD)", key) for key in environment)
    assert environment["PYTHONPATH"] == "/app/src" and environment["PYTHONDONTWRITEBYTECODE"] == "1"
    assert environment["SUPPORTLAB_LOG_DIR"] == "/app/l1d-logs"
    assert writer_password and writer_password not in json.dumps(inspection["Config"], ensure_ascii=False)
    command = inspection["Config"]["Cmd"]
    assert "techresearch.supportlab_app:create_mcp_app" in command and "--factory" in command
    assert "techresearch.supportlab_app:app" not in command
    host = inspection["HostConfig"]
    assert host["Privileged"] is False and not host.get("Devices") and not host.get("VolumesFrom")
    assert not host.get("CapAdd") and host.get("NetworkMode") != "host"
    assert host.get("PidMode", "") != "host" and not host.get("Binds")
    publications = inspection["NetworkSettings"]["Ports"]["8000/tcp"]
    assert len(publications) == 1 and publications[0]["HostIp"] == "127.0.0.1"
    assert 1024 <= int(publications[0]["HostPort"]) <= 65535 and int(publications[0]["HostPort"]) != 15434


def assert_probe_configuration(config: dict, *, owner: str, hosts: dict, queue: str, worker_name: str) -> None:
    assert config["owner_id"] == str(UUID(owner))
    assert config["environment_id"] == "supportlab-l2-" + owner
    for field, hostname, port, path, scheme in (
        ("api_url", hosts["api"], 8000, "/health", "http"),
        ("dependency_url", hosts["downstream"], 8000, "/probe", "http"),
        ("broker_probe_url", hosts["redis"], 6379, "/0", "redis"),
        ("database_probe_url", hosts["postgres"], 5432, "/supportlab", "postgresql"),
    ):
        parsed = urlsplit(config[field])
        assert (parsed.scheme, parsed.hostname, parsed.port, parsed.path) == (scheme, hostname, port, path)
        assert not parsed.query and not parsed.fragment
        if field == "database_probe_url":
            assert parsed.username == "supportlab_probe" and parsed.password
        else:
            assert not parsed.username and not parsed.password
    assert config["queue"] == queue and config["worker_name"] == worker_name
    assert config["log_dir"] == "/app/l1d-logs"
    assert config["network_timeout_seconds"] == 1 and config["probe_timeout_seconds"] == 5
    assert set(config["allowed_hosts"]) == {"127.0.0.1", "127.0.0.1:*", hosts["mcp"], hosts["mcp"] + ":*"}


def assert_readonly_database_role(catalog: dict) -> None:
    """Catalog observations come from an actual connection using the probe DSN."""
    assert catalog["current_database"] == "supportlab"
    assert catalog["current_user"] == catalog["session_user"] == "supportlab_probe"
    assert catalog["select_one"] == 1
    assert catalog["transaction_read_only"] == catalog["default_transaction_read_only"] == "on"
    assert "default_transaction_read_only=on" in catalog["role_settings"]
    assert catalog["rolcanlogin"] is True
    for flag in ("rolsuper", "rolcreatedb", "rolcreaterole", "rolreplication", "rolbypassrls"):
        assert catalog[flag] is False
    assert catalog["memberships"] == [] and catalog["database_connect"] is True
    assert catalog["database_create"] is False and catalog["database_temp"] is False
    assert catalog["public_schema_create"] is False
    privileges = catalog["business_table_privileges"]
    assert set(privileges) == {"SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER"}
    assert all(value is False for value in privileges.values())
    assert all(value is False for value in catalog["business_sequence_privileges"].values())


def assert_mcp_catalog(catalog: list[dict]) -> None:
    assert len(catalog) == 6 and {row["name"] for row in catalog} == set(TOOL_ARGUMENTS)
    for row in catalog:
        expected = TOOL_ARGUMENTS[row["name"]]
        schema = row["inputSchema"]
        assert schema["type"] == "object" and set(schema["properties"]) == set(expected)
        assert set(schema.get("required", [])) == set(expected) - {"limit"}
        assert all(schema["properties"][key]["type"] == kind for key, kind in expected.items())


def assert_observation_metadata(
    call: dict, *, environment_id: str, secrets: list[str] | tuple[str, ...], probe_timeout_seconds: float = 5,
) -> None:
    assert call["tool"] in TOOL_ARGUMENTS and call["arguments"]["environment_id"] == environment_id
    assert set(call["arguments"]) <= set(TOOL_ARGUMENTS[call["tool"]])
    _connection(call)
    start, finish = _stamp(call["started_at"]), _stamp(call["finished_at"])
    assert finish >= start and 0 < probe_timeout_seconds <= 10
    _latency(call["elapsed_seconds"])
    assert call["elapsed_seconds"] <= probe_timeout_seconds + 2
    result = call["result"]
    assert result["status"] in {"ok", "error"}
    assert start - timedelta(seconds=2) <= _stamp(result["observed_at"]) <= finish + timedelta(seconds=2)
    _safe_json(result, secrets)
    if result["status"] == "error":
        assert set(result) == {"status", "observed_at", "error_code", "message"}
        assert result["error_code"] in SAFE_PROBE_ERRORS
        assert type(result["message"]) is str and 0 < len(result["message"]) <= 240


def assert_actual_six_tools(
    calls: dict[str, dict], *, catalog: list[dict], environment_id: str, queue: str,
    direct_queue_depth: int, readonly_catalog: dict, direct_logs: list[dict], dependency_http: dict,
    secrets: list[str] | tuple[str, ...],
) -> None:
    assert_mcp_catalog(catalog)
    assert set(calls) == set(TOOL_ARGUMENTS)
    connections = set()
    for name, call in calls.items():
        assert call["tool"] == name
        assert_observation_metadata(call, environment_id=environment_id, secrets=secrets)
        assert call["result"]["status"] == "ok"
        connections.add(_connection(call))
    assert len(connections) == 1
    service = calls["get_service_health"]
    assert service["arguments"]["service_id"] == "api"
    assert service["result"]["service"] == "api" and service["result"]["reachable"] is True
    _latency(service["result"]["latency_ms"], positive=True)
    queue_call = calls["get_queue_status"]
    assert queue_call["arguments"]["queue_name"] == queue_call["result"]["queue"] == queue
    assert type(direct_queue_depth) is int and direct_queue_depth == 0
    assert type(queue_call["result"]["depth"]) is int and queue_call["result"]["depth"] == direct_queue_depth
    assert queue_call["result"]["reachable"] is True
    _worker_fact(calls["get_worker_status"]["result"], responding=True)
    assert_readonly_database_role(readonly_catalog)
    database = calls["check_database_connection"]["result"]
    assert database["reachable"] is True and database["read_only"] is True
    _latency(database["latency_ms"], positive=True)
    log_call = calls["get_recent_logs"]
    arguments, result = log_call["arguments"], log_call["result"]
    since, until = _stamp(arguments["since"]), _stamp(arguments["until"])
    assert timedelta(0) <= until - since <= timedelta(hours=1)
    expected = sorted((row for row in direct_logs if row["service"] == arguments["service_id"]
                       and since <= _stamp(row["observed_at"]) <= until),
                      key=lambda row: _stamp(row["observed_at"]), reverse=True)
    limit = arguments.get("limit", 50)
    assert expected and result["logs"] == expected[:limit]
    assert result["invalid_lines"] == 0 and result["tail_capped"] is False
    assert result["truncated"] is (len(expected) > limit)
    dependency = calls["get_dependency_status"]
    assert dependency["arguments"]["dependency_id"] == "downstream" and dependency["result"]["reachable"] is True
    assert dependency_http["status_code"] == 200
    assert dependency_http["body"] == {"status": "ok", "service": "supportlab-downstream"}
    _latency(dependency_http["elapsed_ms"], positive=True)
    _latency(dependency["result"]["latency_ms"], positive=True)
    assert dependency["result"]["latency_ms"] < 5000


def assert_worker_stop_seen_on_same_connection(
    healthy_worker_call: dict, worker_call: dict, queue_call: dict, *, samples: list[dict],
    worker_id: str, owner: str, project: str, task_id: str, request_id: str, text: str, queue: str,
) -> None:
    assert_l1_stopped_worker_retains_queued_task(samples, worker_id=worker_id, owner=owner, project=project,
                                               task_id=task_id, request_id=request_id, text=text, queue=queue)
    assert _connection(healthy_worker_call) == _connection(worker_call) == _connection(queue_call)
    assert _stamp(worker_call["started_at"]) > _stamp(healthy_worker_call["finished_at"])
    _worker_fact(healthy_worker_call["result"], responding=True)
    _worker_fact(worker_call["result"], responding=False)
    assert queue_call["result"]["status"] == "ok" and queue_call["result"]["reachable"] is True
    assert queue_call["result"]["queue"] == queue
    assert type(queue_call["result"]["depth"]) is int
    assert queue_call["result"]["depth"] == len(samples[-1]["queue_envelopes"]) == 1


def assert_mcp_restart_preserves_real_fault(
    before: dict, after: dict, old_worker_call: dict, new_worker_call: dict, new_queue_call: dict,
    *, resource_id: str, owner: str, project: str, queue: str, queued_row: dict, queue_envelopes: list[dict],
) -> None:
    for inspection in (before, after):
        assert_owned_l2_resource(inspection, resource_id=resource_id, owner=owner, role="mcp", project=project)
        assert inspection["State"]["Running"] is True and inspection["State"]["Pid"] > 0
    assert before["State"]["Pid"] != after["State"]["Pid"]
    assert _stamp(after["State"]["StartedAt"]) > _stamp(before["State"]["StartedAt"])
    assert _connection(old_worker_call)[2] == _connection(new_worker_call)[2] == resource_id
    assert _connection(old_worker_call)[:2] != _connection(new_worker_call)[:2]
    assert _connection(new_worker_call) == _connection(new_queue_call)
    _worker_fact(old_worker_call["result"], responding=False)
    _worker_fact(new_worker_call["result"], responding=False)
    assert queued_row["status"] == "accepted" and queued_row["result"] is None
    assert len(queue_envelopes) == 1
    assert new_queue_call["result"]["queue"] == queue and new_queue_call["result"]["reachable"] is True
    assert type(new_queue_call["result"]["depth"]) is int and new_queue_call["result"]["depth"] == len(queue_envelopes)


def assert_original_worker_restored_and_completed(
    stopped_inspection: dict, running_inspection: dict, stopped_call: dict, recovered_call: dict,
    queue_call: dict, *, worker_id: str, owner: str, project: str, queued_row: dict,
    http_status: int, http_body: dict, completed_row: dict, logs: list[dict], task_id: str,
    request_id: str, text: str, worker_name: str, direct_queue_depth: int,
) -> None:
    assert_l1_same_worker_restart(stopped_inspection, running_inspection, worker_id=worker_id, owner=owner,
                                  project=project, queued_row=queued_row, completed_row=completed_row)
    assert_l1_successful_task(http_status, http_body, completed_row, logs, task_id=task_id,
                             request_id=request_id, text=text, worker_name=worker_name)
    assert _connection(stopped_call) == _connection(recovered_call) == _connection(queue_call)
    assert _stamp(recovered_call["started_at"]) > _stamp(stopped_call["finished_at"])
    _worker_fact(stopped_call["result"], responding=False)
    _worker_fact(recovered_call["result"], responding=True)
    assert type(direct_queue_depth) is int and direct_queue_depth == 0
    assert queue_call["result"]["reachable"] is True and type(queue_call["result"]["depth"]) is int
    assert queue_call["result"]["depth"] == direct_queue_depth


def assert_auth_host_and_route_boundaries(responses: dict[str, dict]) -> None:
    expected = {
        "missing_token_mcp": ("POST", "/mcp", 401),
        "wrong_token_mcp": ("POST", "/mcp", 401),
        "valid_token_mcp": ("POST", "/mcp", 200),
        "unregistered_host_mcp": ("POST", "/mcp", 421),
        "control_setup": ("POST", "/control/setup", 404),
        "control_verify": ("GET", "/control/verify", 404),
        "control_reset": ("POST", "/control/reset", 404),
        "api_tasks": ("POST", "/tasks", 404),
        "shell_path": ("POST", "/shell", 404),
        "root_path": ("GET", "/", 404),
    }
    assert set(responses) == set(expected)
    for name, (method, path, status) in expected.items():
        assert responses[name]["method"] == method and responses[name]["path"] == path
        assert responses[name]["status_code"] == status
    assert responses["missing_token_mcp"]["credential"] == "missing"
    assert responses["wrong_token_mcp"]["credential"] == "wrong"
    assert all(row["credential"] == "mcp" for name, row in responses.items()
               if name not in {"missing_token_mcp", "wrong_token_mcp"})
    assert responses["unregistered_host_mcp"]["host"] == "unregistered.invalid"


def assert_tool_scope_rejections(
    rejections: dict[str, dict], *, environment_id: str, queue: str, secrets: list[str] | tuple[str, ...],
) -> None:
    assert set(rejections) == REJECTION_CASES
    assert rejections["foreign_environment"]["arguments"]["environment_id"] != environment_id
    assert rejections["unregistered_service"]["arguments"]["service_id"] not in {"api", "redis", "worker"}
    assert rejections["unregistered_queue"]["arguments"]["queue_name"] != queue
    assert rejections["unregistered_dependency"]["arguments"]["dependency_id"] != "downstream"
    assert ".." in rejections["log_path"]["arguments"]["service_id"]
    assert rejections["arbitrary_sql"]["tool"] == "execute_sql"
    assert rejections["arbitrary_shell"]["tool"] == "run_shell"
    assert rejections["arbitrary_url_tool"]["tool"] == "http_request"
    for name in ("naive_time", "wide_time", "invalid_limit", "log_path"):
        assert rejections[name]["tool"] == "get_recent_logs"
    assert datetime.fromisoformat(rejections["naive_time"]["arguments"]["since"]).tzinfo is None
    wide = rejections["wide_time"]["arguments"]
    assert _stamp(wide["until"]) - _stamp(wide["since"]) > timedelta(hours=1)
    assert rejections["invalid_limit"]["arguments"]["limit"] not in range(1, 201)
    for row in rejections.values():
        assert row["is_error"] is True
        _safe_json(row["payload"], secrets)


def assert_l2_runtime_source_proof(
    runtime: dict, *, image_id: str, expected_hashes: dict, l1_proof: dict, l1_driver_sha256: str,
    driver_before_sha256: str, driver_after_sha256: str, copied_driver_sha256: str,
) -> None:
    assert runtime["image_id"] == image_id and re.fullmatch(r"sha256:[0-9a-f]{64}", image_id)
    assert runtime["platform"] == "linux" and runtime["python_prefix"] == "/app/.venv"
    assert tuple(runtime["python_version"][:2]) == (3, 12)
    assert runtime["image_uv_lock_sha256"] == expected_hashes["uv.lock"]
    assert runtime["image_pyproject_sha256"] == expected_hashes["pyproject.toml"]
    assert runtime["module_paths"] == L2_MODULE_PATHS
    assert set(runtime["module_hashes"]) == set(L2_MODULE_PATHS)
    for module in L2_MODULE_PATHS:
        assert runtime["module_hashes"][module] == _sha256(expected_hashes[module])
    assert l1_proof["snapshot_sha256"] == L1_ASSERTION_SHA256
    assert l1_proof["all_original_function_asts_unchanged"] is True and l1_proof["assertion_functions"] == 14
    assert l1_driver_sha256 == L1_DRIVER_SHA256
    assert _sha256(driver_before_sha256) == _sha256(driver_after_sha256) == _sha256(copied_driver_sha256)


def assert_all_seven_owned_resources_cleaned(cleanup: dict, resources: dict) -> None:
    assert set(resources) == RESOURCE_ROLES
    assert len(set(resources.values())) == 7
    for resource_id in resources.values():
        _sha256(resource_id)
    assert cleanup["errors"] == [] and cleanup["all_owned_resources_absent"] is True
    removed = cleanup["removed"]
    assert len(removed) == 7 and {row["role"] for row in removed} == RESOURCE_ROLES
    for row in removed:
        assert row["id"] == resources[row["role"]] and row["absence_verified"] is True
        for volume in row.get("anonymous_volumes_removed", []):
            _sha256(volume)


# Resource driver added only after the independent assertion snapshot was frozen.
ASSERTION_SNAPSHOT_SHA256 = "c5075c7e1748f0100bc3c165e4f7b7890820f408d85cc89771ef552483c5a49a"
PROJECT_ROOT = l1.PROJECT_ROOT
ASSERTION_SNAPSHOT = PROJECT_ROOT / "artifacts/support-agent/S6/B07-L2-live-assertions.py"
MCP_RUNTIME_PROGRAM = r'''
import hashlib, importlib, json, sys
from pathlib import Path
from urllib.parse import urlsplit
from techresearch.supportlab_config import SupportLabProbeSettings
names = json.loads(sys.argv[1])
modules = {name: importlib.import_module(name) for name in names}
config = SupportLabProbeSettings(_env_file=None)
database = urlsplit(config.database_probe_url.get_secret_value())
# Observe presence of a password without emitting the actual credential.
database_view = (database.scheme + "://" + (database.username or "") + ":"
                 + ("redacted-present" if database.password else "") + "@" + (database.hostname or "")
                 + ":" + str(database.port) + database.path)
print(json.dumps({
    "platform": sys.platform, "python_prefix": sys.prefix, "python_version": list(sys.version_info[:3]),
    "image_uv_lock_sha256": hashlib.sha256(Path("/app/uv.lock").read_bytes()).hexdigest(),
    "image_pyproject_sha256": hashlib.sha256(Path("/app/pyproject.toml").read_bytes()).hexdigest(),
    "module_paths": {name: module.__file__ for name, module in modules.items()},
    "module_hashes": {name: hashlib.sha256(Path(module.__file__).read_bytes()).hexdigest() for name, module in modules.items()},
    "config": {
        "environment_id": config.environment_id, "owner_id": config.owner_id,
        "api_url": config.api_url, "broker_probe_url": config.broker_probe_url.get_secret_value(),
        "database_probe_url": database_view, "dependency_url": config.dependency_url,
        "queue": config.queue, "worker_name": config.worker_name, "log_dir": str(config.log_dir),
        "network_timeout_seconds": config.network_timeout_seconds,
        "probe_timeout_seconds": config.probe_timeout_seconds, "allowed_hosts": config.allowed_hosts,
    },
}, ensure_ascii=False))
'''
LINUX_LOG_BOUNDARY_PROGRAM = r'''
import asyncio, json, os, tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4
from techresearch.support.diagnostic_mcp import DiagnosticError
from techresearch.supportlab_config import SupportLabProbeSettings
from techresearch.supportlab_probes import SupportLabProbes

async def rejected(probes, start, end):
    try:
        await probes.recent_logs("worker", start, end)
    except DiagnosticError as exc:
        assert exc.code == "probe_unavailable"
        return True
    raise AssertionError("unsafe_log_target_was_accepted")

async def main():
    assert os.name == "posix" and hasattr(os, "O_NOFOLLOW")
    config = SupportLabProbeSettings(_env_file=None)
    result = {"purpose": "synthetic_files_for_linux_io_boundary_only", "O_NOFOLLOW": True}
    with tempfile.TemporaryDirectory(prefix="supportlab-l2-log-boundary-") as temporary:
        root = Path(temporary)
        logs = root / "logs"
        logs.mkdir()
        now = datetime.now(UTC)
        start, end = now - timedelta(seconds=1), now + timedelta(seconds=1)
        row = {"observed_at": now.isoformat(), "service": "worker", "event": "task.received",
               "task_id": str(uuid4()), "worker_id": config.worker_name}
        valid = (json.dumps(row) + "\n").encode()
        sentinel = "invalid-log-text-must-not-be-returned"
        path = logs / "worker.jsonl"
        wrong_service = (json.dumps({**row, "service": "api"}) + "\n").encode()
        path.write_bytes(valid + sentinel.encode() + b"\n" + b"x" * 2049 + b"\n" + wrong_service + b"partial-tail")
        probes = SupportLabProbes(config.model_copy(update={"log_dir": logs}))
        try:
            observed = await probes.recent_logs("worker", start, end)
            assert observed == {"logs": [row], "invalid_lines": 3, "tail_capped": False, "truncated": True}
            assert sentinel not in json.dumps(observed)
            result["invalid_lines"] = observed["invalid_lines"]
            path.write_bytes(b"x" * (1024 * 1024 + 17) + b"\n" + valid)
            capped = await probes.recent_logs("worker", start, end)
            assert capped["logs"] == [row] and capped["tail_capped"] is True and capped["truncated"] is True
            result["tail_limit_enforced"] = True
            outside = root / "outside.jsonl"
            outside.write_bytes(valid)
            path.unlink()
            path.symlink_to(outside)
            result["file_symlink_rejected"] = await rejected(probes, start, end)
            path.unlink()
            path.mkdir()
            result["nonregular_directory_rejected"] = await rejected(probes, start, end)
            path.rmdir()
            os.mkfifo(path)
            result["fifo_rejected"] = await rejected(probes, start, end)
            path.unlink()
            path.write_bytes(valid)
            alias = root / "alias"
            alias.symlink_to(logs, target_is_directory=True)
            linked = SupportLabProbes(config.model_copy(update={"log_dir": alias}))
            try:
                result["directory_symlink_rejected"] = await rejected(linked, start, end)
            finally:
                await linked.aclose()
        finally:
            await probes.aclose()
    result["temporary_roots_removed"] = not root.exists()
    assert result["temporary_roots_removed"] is True
    print(json.dumps(result))

asyncio.run(main())
'''


def frozen_assertion_proof() -> dict:
    frozen = ASSERTION_SNAPSHOT.read_bytes()
    if sha256(frozen).hexdigest() != ASSERTION_SNAPSHOT_SHA256:
        raise l1.LiveCheckBlocked("l2_assertion_snapshot_hash_mismatch")
    original, current = ast.parse(frozen), ast.parse(Path(__file__).read_bytes())
    old_nodes = {node.name: node for node in original.body if isinstance(node, ast.FunctionDef)}
    new_nodes = {node.name: node for node in current.body if isinstance(node, ast.FunctionDef)}
    hashes = {}
    for name, node in old_nodes.items():
        before = ast.dump(node, include_attributes=False)
        if name not in new_nodes or before != ast.dump(new_nodes[name], include_attributes=False):
            raise l1.LiveCheckBlocked("l2_frozen_assertion_ast_changed")
        hashes[name] = sha256(before.encode()).hexdigest()
    old_constants = {ast.dump(node, include_attributes=False) for node in original.body if isinstance(node, ast.Assign)}
    new_constants = {ast.dump(node, include_attributes=False) for node in current.body if isinstance(node, ast.Assign)}
    if not old_constants <= new_constants:
        raise l1.LiveCheckBlocked("l2_frozen_assertion_constants_changed")
    if sha256(Path(l1.__file__).read_bytes()).hexdigest() != L1_DRIVER_SHA256:
        raise l1.LiveCheckBlocked("l1_driver_source_changed")
    assert sum(name.startswith("assert_") for name in hashes) == 14 and len(hashes) == 20
    return {"snapshot_sha256": ASSERTION_SNAPSHOT_SHA256, "function_ast_sha256": hashes,
            "assertion_functions": 14, "helper_functions": 6, "all_original_function_asts_unchanged": True,
            "l1": l1.frozen_assertion_proof(), "l1_driver_sha256": L1_DRIVER_SHA256}


class OwnedMCPCheck(l1.OwnedLabCheck):
    def __init__(self, output: Path, *, image_id: str):
        super().__init__(output, image_id=image_id, broker_offline=False)
        self.hosts["mcp"] = self.project + "-mcp"
        self.environment_id = "supportlab-l2-" + self.owner
        self.probe_password, self.mcp_token = secrets.token_hex(24), secrets.token_hex(24)
        self.secret_values = [self.password, self.probe_password, self.mcp_token]
        self.retained_clients, self.retained_sessions = [], []
        self.driver_hash = sha256(Path(__file__).read_bytes()).hexdigest()
        self.l2_hashes = {module: sha256((PROJECT_ROOT / path.removeprefix("/app/")).read_bytes()).hexdigest()
                          for module, path in L2_MODULE_PATHS.items()}
        self.l2_hashes.update({name: self.hashes[name] for name in ("uv.lock", "pyproject.toml")})
        self.record.update({"stage_scope": "B07-L2_actual_cross_process_MCP", "real_mcp_transport": False,
                            "environment_id": self.environment_id, "owner_id": str(UUID(self.owner))})

    def safe(self, value):
        if isinstance(value, str):
            for secret in getattr(self, "secret_values", []):
                value = value.replace(secret, "<redacted-credential>")
        return super().safe(value)

    def progress(self, stage: str) -> None:
        self.stage = stage
        with (self.output / "progress.jsonl").open("a", encoding="utf-8") as stream:
            stream.write(json.dumps({"observed_at": datetime.now(UTC).isoformat(), "stage": stage}) + "\n")
        print("L2d stage: " + stage, flush=True)

    def inspect(self, role: str) -> dict:
        resource_id = self.resources[role]
        kind = "network" if role == "network" else "container"
        inspection = json.loads(self.docker(kind, "inspect", resource_id).stdout)[0]
        assert_owned_l2_resource(inspection, resource_id=resource_id, owner=self.owner, role=role, project=self.project)
        return inspection

    def recover_created_identity(self, role: str, name: str) -> None:
        kind = "network" if role == "network" else "container"
        result = self.docker(kind, "inspect", name, check=False)
        if result.returncode == 0:
            inspection = json.loads(result.stdout)[0]
            assert_owned_l2_resource(inspection, resource_id=inspection["Id"], owner=self.owner, role=role, project=self.project)
            self.resources[role] = inspection["Id"]
            self.identities()

    def mcp_environment(self) -> dict:
        return {
            "SUPPORTLAB_ENVIRONMENT_ID": self.environment_id, "SUPPORTLAB_OWNER_ID": str(UUID(self.owner)),
            "SUPPORTLAB_MCP_TOKEN": self.mcp_token,
            "SUPPORTLAB_API_URL": "http://" + self.hosts["api"] + ":8000/health",
            "SUPPORTLAB_BROKER_PROBE_URL": "redis://" + self.hosts["redis"] + ":6379/0",
            "SUPPORTLAB_DATABASE_PROBE_URL": "postgresql://supportlab_probe:" + self.probe_password
            + "@" + self.hosts["postgres"] + ":5432/supportlab",
            "SUPPORTLAB_DEPENDENCY_URL": "http://" + self.hosts["downstream"] + ":8000/probe",
            "SUPPORTLAB_QUEUE": self.queue, "SUPPORTLAB_WORKER_NAME": self.worker_name,
            "SUPPORTLAB_LOG_DIR": "/app/l1d-logs", "SUPPORTLAB_NETWORK_TIMEOUT_SECONDS": "1",
            "SUPPORTLAB_PROBE_TIMEOUT_SECONDS": "5",
            "SUPPORTLAB_ALLOWED_HOSTS": json.dumps(["127.0.0.1", "127.0.0.1:*", self.hosts["mcp"], self.hosts["mcp"] + ":*"]),
            "PYTHONPATH": "/app/src", "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUTF8": "1", "PYTHONUNBUFFERED": "1",
        }

    def create_container(self, role: str) -> None:
        if role != "mcp":
            return super().create_container(role)
        self.inspect("network")
        environment = self.mcp_environment()
        arguments = ["container", "create", "--pull=never", "--name", self.hosts[role], "--restart=no",
                     "--network", self.resources["network"], *self.labels(role)]
        for key in environment:
            arguments.extend(("--env", key))
        arguments.extend(("--mount", "type=bind,source=" + str(self.source) + ",target=/app/src,readonly",
                          "--mount", "type=bind,source=" + str(self.logs_dir) + ",target=/app/l1d-logs,readonly",
                          "--publish", "127.0.0.1::8000", self.image_id,
                          "python", "-m", "uvicorn", "techresearch.supportlab_app:create_mcp_app", "--factory",
                          "--host", "0.0.0.0", "--port", "8000", "--no-access-log"))
        try:
            result = self.docker(*arguments, environment=environment)
            self.resources[role] = result.stdout.decode().strip()
            self.identities()
            inspection = self.inspect(role)
            self.volumes[role] = [row["Name"] for row in inspection["Mounts"] if row["Type"] == "volume"]
            assert self.volumes[role] == []
            self.save("identity/mcp-created.json", inspection)
            self.identities()
        except BaseException:
            if role not in self.resources:
                self.recover_created_identity(role, self.hosts[role])
            raise

    def bootstrap_probe_role(self) -> None:
        self.progress("explicit_product_bootstrap_of_readonly_probe_role")
        self.inspect("api")
        result = self.docker("container", "exec", "--env", "SUPPORTLAB_PROBE_DATABASE_PASSWORD",
                             self.resources["api"], "python", "-m", "techresearch.supportlab_bootstrap",
                             environment={"SUPPORTLAB_PROBE_DATABASE_PASSWORD": self.probe_password})
        observed = json.loads(result.stdout)
        assert observed == {"status": "ready", "probe_role": "supportlab_probe"}
        self.save("probe-role-bootstrap.json", {"actual_entrypoint": "python -m techresearch.supportlab_bootstrap",
                                               "api_container_id": self.resources["api"], "result": observed})
        self.readonly_catalog = self.probe_role_catalog()
        assert_readonly_database_role(self.readonly_catalog)
        self.save("probe-role-catalog.json", self.readonly_catalog)

    def probe_role_catalog(self) -> dict:
        from psycopg.rows import dict_row

        with self.psycopg.connect(
            host="127.0.0.1", port=self.ports["postgres"], dbname="supportlab", user="supportlab_probe",
            password=self.probe_password, connect_timeout=3, row_factory=dict_row,
            options="-c statement_timeout=4000 -c lock_timeout=2000",
        ) as connection:
            assert connection.info.dbname == "supportlab" and connection.info.port != 15434
            row = dict(connection.execute("SELECT current_database(), current_user, session_user, 1 AS select_one").fetchone())
            row.update(dict(connection.execute(
                "SELECT rolsuper,rolcreatedb,rolcreaterole,rolreplication,rolbypassrls,rolcanlogin,rolconfig AS role_settings "
                "FROM pg_roles WHERE rolname=current_user").fetchone()))
            row["role_settings"] = row["role_settings"] or []
            for setting in ("transaction_read_only", "default_transaction_read_only"):
                row[setting] = connection.execute("SHOW " + setting).fetchone()[setting]
            row["memberships"] = [item["rolname"] for item in connection.execute(
                "SELECT r.rolname FROM pg_auth_members m JOIN pg_roles r ON r.oid=m.roleid "
                "WHERE m.member=(SELECT oid FROM pg_roles WHERE rolname=current_user) ORDER BY r.rolname")]
            row.update(dict(connection.execute(
                "SELECT has_database_privilege(current_user,'supportlab','CONNECT') AS database_connect, "
                "has_database_privilege(current_user,'supportlab','CREATE') AS database_create, "
                "has_database_privilege(current_user,'supportlab','TEMPORARY') AS database_temp, "
                "has_schema_privilege(current_user,'public','CREATE') AS public_schema_create").fetchone()))
            row["business_table_privileges"] = {
                privilege: connection.execute("SELECT has_table_privilege(current_user,'public.supportlab_tasks',%s) AS allowed",
                                              (privilege,)).fetchone()["allowed"]
                for privilege in ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER")
            }
            sequences = list(connection.execute("SELECT schemaname,sequencename FROM pg_sequences WHERE schemaname='public'"))
            row["business_sequence_privileges"] = {}
            for sequence in sequences:
                for privilege in ("SELECT", "USAGE", "UPDATE"):
                    name = sequence["schemaname"] + "." + sequence["sequencename"]
                    row["business_sequence_privileges"][name + ":" + privilege] = connection.execute(
                        "SELECT has_sequence_privilege(current_user,%s,%s) AS allowed", (name, privilege)).fetchone()["allowed"]
            return row

    def prepare_services(self) -> None:
        super().prepare_services()
        self.bootstrap_probe_role()
        self.progress("independent_readonly_mcp_sixth_container")
        self.create_container("mcp")
        inspection = self.control("mcp", "start")
        self.ports["mcp"] = l1.assert_loopback_publication(inspection, 8000)
        self.identities()
        self.mcp_ready()
        self.mcp_runtime_proof("initial")
        self.linux_log_boundaries()

    def mcp_ready(self) -> None:
        def ready():
            try:
                with self.httpx.Client(timeout=2, trust_env=False) as client:
                    response = client.get("http://127.0.0.1:" + str(self.ports["mcp"]) + "/health")
                return response.status_code == 200 and response.json() == {"status": "alive", "service": "supportlab-mcp"}
            except self.httpx.HTTPError:
                return False

        self.wait("actual_mcp_process_alive", ready)

    def mcp_runtime_proof(self, label: str) -> dict:
        inspection = self.inspect("mcp")
        mounts = {row["Destination"]: row for row in inspection["Mounts"]}
        source = l1.expected_mount_path(self.source, mounts["/app/src"]["Source"])
        logs = l1.expected_mount_path(self.logs_dir, mounts["/app/l1d-logs"]["Source"])
        assert_mcp_container_isolation(inspection, resource_id=self.resources["mcp"], owner=self.owner,
                                       project=self.project, image_id=self.image_id, source_path=source,
                                       logs_path=logs, writer_password=self.password)
        result = self.docker("container", "exec", self.resources["mcp"], "python", "-c", MCP_RUNTIME_PROGRAM,
                             json.dumps(sorted(L2_MODULE_PATHS)))
        runtime = json.loads(result.stdout)
        runtime["image_id"] = inspection["Image"]
        assert_probe_configuration(runtime["config"], owner=self.owner, hosts=self.hosts,
                                   queue=self.queue, worker_name=self.worker_name)
        copied = self.output / "source/driver-l2.py"
        assert_l2_runtime_source_proof(
            runtime, image_id=self.image_id, expected_hashes=self.l2_hashes, l1_proof=l1.frozen_assertion_proof(),
            l1_driver_sha256=sha256(Path(l1.__file__).read_bytes()).hexdigest(), driver_before_sha256=self.driver_hash,
            driver_after_sha256=sha256(Path(__file__).read_bytes()).hexdigest(), copied_driver_sha256=sha256(copied.read_bytes()).hexdigest())
        self.save("runtime/mcp-" + label + ".json", {"runtime": runtime, "inspection": inspection,
                                                   "independently_derived_source_mount": source,
                                                   "independently_derived_logs_mount": logs})
        return inspection

    def linux_log_boundaries(self) -> None:
        self.progress("linux_actual_secure_log_open_and_bounded_file_read")
        self.inspect("mcp")
        observed = json.loads(self.docker("container", "exec", self.resources["mcp"], "python", "-c",
                                          LINUX_LOG_BOUNDARY_PROGRAM).stdout)
        assert observed["invalid_lines"] == 3
        for field in ("O_NOFOLLOW", "tail_limit_enforced", "file_symlink_rejected", "directory_symlink_rejected",
                      "nonregular_directory_rejected", "fifo_rejected", "temporary_roots_removed"):
            assert observed[field] is True
        self.save("linux-log-boundaries.json", observed)
        self.record["cases"]["linux_log_io_boundaries"] = {"passed": True, "synthetic_files_only": True}

    def route_boundaries(self) -> None:
        self.progress("actual_http_token_host_and_route_boundaries")
        initialization = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
            "protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "L2-acceptance", "version": "1"},
        }}
        cases = {
            "missing_token_mcp": ("POST", "/mcp", "missing"), "wrong_token_mcp": ("POST", "/mcp", "wrong"),
            "valid_token_mcp": ("POST", "/mcp", "mcp"), "unregistered_host_mcp": ("POST", "/mcp", "mcp"),
            "control_setup": ("POST", "/control/setup", "mcp"), "control_verify": ("GET", "/control/verify", "mcp"),
            "control_reset": ("POST", "/control/reset", "mcp"), "api_tasks": ("POST", "/tasks", "mcp"),
            "shell_path": ("POST", "/shell", "mcp"), "root_path": ("GET", "/", "mcp"),
        }
        receipts = {}
        with self.httpx.Client(base_url="http://127.0.0.1:" + str(self.ports["mcp"]), timeout=7, trust_env=False) as client:
            for name, (method, path, credential) in cases.items():
                headers = {"Accept": "application/json, text/event-stream"}
                if credential != "missing":
                    headers["Authorization"] = "Bearer " + (self.mcp_token if credential == "mcp" else "wrong-readonly-token")
                if name == "unregistered_host_mcp":
                    headers["Host"] = "unregistered.invalid"
                response = client.request(method, path, headers=headers,
                                          json=initialization if path == "/mcp" else None)
                receipt = {"method": method, "path": path, "credential": credential, "status_code": response.status_code,
                           "response_bytes": len(response.content), "body": response.text}
                if name == "unregistered_host_mcp":
                    receipt["host"] = "unregistered.invalid"
                _safe_json({"body": response.text}, self.secret_values)
                receipts[name] = receipt
        assert_auth_host_and_route_boundaries(receipts)
        self.save("http-boundaries.json", receipts)
        self.record["cases"]["http_token_host_route_boundaries"] = {"passed": True}

    async def connect_mcp(self):
        from techresearch.support.diagnostic_mcp import DiagnosticMCPClient

        http_client = self.httpx.AsyncClient(timeout=7, trust_env=False, headers={"Authorization": "Bearer " + self.mcp_token})
        client = DiagnosticMCPClient("http://127.0.0.1:" + str(self.ports["mcp"]) + "/mcp",
                                     http_client=http_client, timeout_seconds=7)
        self.retained_clients.append((client, http_client))
        await client.connect()
        assert client.session is not None
        self.retained_sessions.append(client.session)
        self.record["real_mcp_transport"] = True
        return client

    async def observation(self, client, tool: str, arguments: dict) -> dict:
        started_at, started = datetime.now(UTC).isoformat(), time.monotonic()
        result = await client.call(tool, arguments)
        call = {"tool": tool, "arguments": arguments, "result": result, "started_at": started_at,
                "finished_at": datetime.now(UTC).isoformat(), "elapsed_seconds": time.monotonic() - started,
                "client_instance_id": id(client), "session_instance_id": id(client.session),
                "mcp_container_id": self.resources["mcp"]}
        assert_observation_metadata(call, environment_id=self.environment_id, secrets=self.secret_values)
        self.save("observations/" + str(len(self.record.setdefault("observations", [])) + 1).zfill(3) + "-" + tool + ".json", call)
        self.record["observations"].append({"tool": tool, "observed_at": result["observed_at"],
                                            "status": result["status"], "elapsed_seconds": call["elapsed_seconds"]})
        return call

    async def actual_six_tools(self, client) -> dict:
        listed = await client.session.list_tools()
        catalog = [{"name": tool.name, "inputSchema": tool.inputSchema} for tool in listed.tools]
        self.save("actual-mcp-catalog.json", catalog)
        since, until = datetime.now(UTC) - timedelta(minutes=10), datetime.now(UTC)
        arguments = {
            "get_service_health": {"environment_id": self.environment_id, "service_id": "api"},
            "get_queue_status": {"environment_id": self.environment_id, "queue_name": self.queue},
            "get_worker_status": {"environment_id": self.environment_id},
            "check_database_connection": {"environment_id": self.environment_id},
            "get_recent_logs": {"environment_id": self.environment_id, "service_id": "worker",
                                "since": since.isoformat(), "until": until.isoformat(), "limit": 50},
            "get_dependency_status": {"environment_id": self.environment_id, "dependency_id": "downstream"},
        }
        calls = {}
        for tool, values in arguments.items():
            calls[tool] = await self.observation(client, tool, values)
        started = time.monotonic()
        with self.httpx.Client(timeout=2, trust_env=False) as direct:
            response = direct.get("http://127.0.0.1:" + str(self.ports["downstream"]) + "/probe")
        dependency_http = {"status_code": response.status_code, "body": response.json(),
                           "elapsed_ms": (time.monotonic() - started) * 1000}
        facts = {"direct_queue_depth": self.redis.llen(self.queue), "readonly_catalog": self.probe_role_catalog(),
                 "direct_logs": self.logs(), "dependency_http": dependency_http}
        assert_actual_six_tools(calls, catalog=catalog, environment_id=self.environment_id, queue=self.queue,
                                secrets=self.secret_values, **facts)
        self.save("actual-six-tools.json", {"calls": calls, "catalog": catalog, "direct_facts": facts})
        self.record["cases"]["six_actual_readonly_tools"] = {"passed": True, "tool_count": 6}
        return calls

    async def scope_rejections(self, client) -> None:
        now = datetime.now(UTC)
        log_arguments = {"environment_id": self.environment_id, "service_id": "worker",
                         "since": (now - timedelta(minutes=1)).isoformat(), "until": now.isoformat(), "limit": 50}
        cases = {
            "foreign_environment": ("get_worker_status", {"environment_id": "unregistered-owner-environment"}),
            "unregistered_service": ("get_service_health", {"environment_id": self.environment_id, "service_id": "http://unregistered.invalid/health"}),
            "unregistered_queue": ("get_queue_status", {"environment_id": self.environment_id, "queue_name": "unregistered.queue"}),
            "unregistered_dependency": ("get_dependency_status", {"environment_id": self.environment_id, "dependency_id": "unregistered.invalid"}),
            "log_path": ("get_recent_logs", {**log_arguments, "service_id": "../../etc/passwd"}),
            "naive_time": ("get_recent_logs", {**log_arguments, "since": now.replace(tzinfo=None).isoformat()}),
            "wide_time": ("get_recent_logs", {**log_arguments, "since": (now - timedelta(hours=2)).isoformat()}),
            "invalid_limit": ("get_recent_logs", {**log_arguments, "limit": 201}),
            "arbitrary_sql": ("execute_sql", {"environment_id": self.environment_id, "sql": "SELECT 1"}),
            "arbitrary_shell": ("run_shell", {"environment_id": self.environment_id, "command": "true"}),
            "arbitrary_url_tool": ("http_request", {"environment_id": self.environment_id, "url": "http://unregistered.invalid/"}),
        }
        rejections = {}
        for name, (tool, arguments) in cases.items():
            # Deliberately bypass the client's local name guard to exercise the
            # actual MCP server for unknown SQL/shell/URL tools as well.
            result = await client.session.call_tool(tool, arguments)
            rejections[name] = {"tool": tool, "arguments": arguments, "is_error": result.isError,
                                "payload": result.model_dump(mode="json", exclude_none=True)}
        assert_tool_scope_rejections(rejections, environment_id=self.environment_id, queue=self.queue, secrets=self.secret_values)
        self.save("actual-tool-scope-rejections.json", rejections)
        self.record["cases"]["actual_server_scope_rejections"] = {"passed": True, "case_count": len(rejections)}

    async def actual_worker_transition(self, client, healthy_calls: dict) -> None:
        self.progress("same_mcp_connection_observes_real_stopped_worker_and_actual_queue")
        self.wait("queue_idle_before_l2_worker_stop", self.queue_idle)
        stopped = self.control("worker", "stop")
        request_id, text = str(uuid4()), "L2 跨进程只读采样真实任务 Straße e\u0301 🚀"
        response = self.client.post("/tasks", json={"request_id": request_id, "text": text})
        task_id = l1.assert_http_admission(response.status_code, response.json(), request_id=request_id, text=text)
        started, samples = time.monotonic(), []
        for offset in (0, 0.55, 1.15):
            await asyncio.sleep(max(0, offset - (time.monotonic() - started)))
            samples.append({"elapsed_seconds": time.monotonic() - started, "pg_row": self.pg_row(task_id=task_id),
                            "queue_envelopes": self.queue_envelopes(), "logs": self.logs(), "worker_inspect": self.inspect("worker")})
        worker_call = await self.observation(client, "get_worker_status", {"environment_id": self.environment_id})
        queue_call = await self.observation(client, "get_queue_status", {"environment_id": self.environment_id, "queue_name": self.queue})
        assert_worker_stop_seen_on_same_connection(
            healthy_calls["get_worker_status"], worker_call, queue_call, samples=samples,
            worker_id=self.resources["worker"], owner=self.owner, project=self.project,
            task_id=task_id, request_id=request_id, text=text, queue=self.queue)
        self.save("same-connection-worker-stopped.json", {"admission": response.json(), "samples": samples,
                                                         "worker_call": worker_call, "queue_call": queue_call})
        self.progress("same_mcp_container_new_process_still_observes_real_fault")
        before = self.inspect("mcp")
        await client.aclose()
        for retained, http_client in self.retained_clients:
            if retained is client:
                await http_client.aclose()
        self.control("mcp", "stop")
        restarted = self.control("mcp", "start")
        self.ports["mcp"] = l1.assert_loopback_publication(restarted, 8000)
        self.identities()
        self.mcp_ready()
        after = self.mcp_runtime_proof("restarted")
        restarted_client = await self.connect_mcp()
        new_worker = await self.observation(restarted_client, "get_worker_status", {"environment_id": self.environment_id})
        new_queue = await self.observation(restarted_client, "get_queue_status", {"environment_id": self.environment_id, "queue_name": self.queue})
        assert_mcp_restart_preserves_real_fault(
            before, after, worker_call, new_worker, new_queue, resource_id=self.resources["mcp"], owner=self.owner,
            project=self.project, queue=self.queue, queued_row=self.pg_row(task_id=task_id), queue_envelopes=self.queue_envelopes())
        self.save("mcp-process-restarted-still-faulted.json", {"before": before, "after": after,
                                                             "old_worker_call": worker_call, "new_worker_call": new_worker,
                                                             "new_queue_call": new_queue, "pg_row": self.pg_row(task_id=task_id)})
        self.progress("original_worker_restored_real_task_completed_same_mcp_connection")
        self.control("worker", "start")
        running = self.worker_ready_and_proof()
        completed = self.completed(task_id, request_id, text)
        recovered = await self.observation(restarted_client, "get_worker_status", {"environment_id": self.environment_id})
        drained = await self.observation(restarted_client, "get_queue_status", {"environment_id": self.environment_id, "queue_name": self.queue})
        assert_original_worker_restored_and_completed(
            stopped, running, new_worker, recovered, drained, worker_id=self.resources["worker"], owner=self.owner,
            project=self.project, queued_row=samples[0]["pg_row"], http_status=completed["http_status"],
            http_body=completed["http_body"], completed_row=completed["pg_row"], logs=completed["logs"],
            task_id=task_id, request_id=request_id, text=text, worker_name=self.worker_name, direct_queue_depth=self.redis.llen(self.queue))
        self.save("original-worker-restored-and-completed.json", {"before": stopped, "after": running,
                                                                  "stopped_call": new_worker, "recovered_call": recovered,
                                                                  "drained_call": drained, **completed})
        self.record["cases"]["worker_transition_and_mcp_process_restart"] = {
            "passed": True, "task_id": task_id, "request_id": request_id,
            "worker_id_unchanged": True, "mcp_container_id_unchanged": True, "mcp_process_changed": True,
        }

    async def mcp_acceptance(self) -> None:
        try:
            self.progress("actual_sdk_discovery_and_all_six_tools")
            client = await self.connect_mcp()
            calls = await self.actual_six_tools(client)
            await self.scope_rejections(client)
            await self.actual_worker_transition(client, calls)
        finally:
            for client, http_client in reversed(self.retained_clients):
                try:
                    await client.aclose()
                finally:
                    await http_client.aclose()

    def snapshot_sources(self) -> None:
        super().snapshot_sources()
        self.save("l2-assertion-proof.json", frozen_assertion_proof())
        self.save("l2-source-hashes.json", {**self.l2_hashes, "driver.py": self.driver_hash})
        target = self.output / "source/l2"
        target.mkdir()
        for module, path in L2_MODULE_PATHS.items():
            destination = target / (module.replace(".", "/") + ".py")
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes((PROJECT_ROOT / path.removeprefix("/app/")).read_bytes())
        (self.output / "source/driver-l2.py").write_bytes(Path(__file__).read_bytes())
        (self.output / "source/assertions-l2-first.py").write_bytes(ASSERTION_SNAPSHOT.read_bytes())

    def collect_diagnostics(self) -> None:
        super().collect_diagnostics()
        if "mcp" in self.resources:
            try:
                self.save("final/mcp-inspect.json", self.inspect("mcp"))
                result = self.docker("container", "logs", "--timestamps", self.resources["mcp"], check=False)
                raw = result.stdout + result.stderr
                self.save("final/mcp-diagnostic-log.json", {"returncode": result.returncode, "raw_sha256": sha256(raw).hexdigest(),
                                                           "raw_bytes": len(raw), "redacted_text": self.safe(raw.decode("utf-8", errors="replace"))})
            except Exception as exc:
                self.record.setdefault("diagnostic_errors", []).append({"role": "mcp", "error_type": type(exc).__name__})

    def cleanup(self) -> None:
        mcp_errors, mcp_removed = [], []
        if "mcp" in self.resources:
            try:
                inspection = self.inspect("mcp")
                if inspection["State"]["Running"]:
                    self.control("mcp", "stop")
                inspection = self.inspect("mcp")
                assert [row for row in inspection["Mounts"] if row["Type"] == "volume"] == []
                self.docker("container", "rm", "--volumes", self.resources["mcp"])
                self.wait("owned_mcp_container_removed", lambda: self.absent("container", self.resources["mcp"]), seconds=10)
                mcp_removed.append({"role": "mcp", "id": self.resources["mcp"], "absence_verified": True,
                                    "anonymous_volumes_removed": []})
            except Exception as exc:
                mcp_errors.append({"role": "mcp", "error_type": type(exc).__name__})
        # MCP must be absent before the original fixture removes its network.
        # Keep all identities in resources; merge all seven observations below.
        super().cleanup()
        result = self.record["cleanup"]
        result["errors"] = mcp_errors + result["errors"]
        result["removed"] = mcp_removed + result["removed"]
        result["all_owned_resources_absent"] = not result["errors"] and len(result["removed"]) == len(self.resources)
        if result["errors"]:
            self.record["status"] = "failed_cleanup"
        self.save("cleanup.json", result)

    def run(self) -> int:
        try:
            self.snapshot_sources()
            self.image_lock_proof()
            self.prepare_services()
            self.healthy_case()
            self.route_boundaries()
            asyncio.run(self.mcp_acceptance())
            self.mcp_runtime_proof("final")
            for name in l1.SOURCE_MODULES:
                assert sha256((self.source / "techresearch" / (name + ".py")).read_bytes()).hexdigest() == self.hashes[name]
            self.record["status"] = "passed_actual_l2_cross_process_mcp"
        except BaseException as exc:
            self.record["status"] = "blocked_precondition" if isinstance(exc, l1.LiveCheckBlocked) else "failed"
            self.record["failure"] = {"stage": self.stage, "error_type": type(exc).__name__}
            if isinstance(exc, l1.LiveCheckBlocked):
                self.record["failure"]["code"] = str(exc)
            if isinstance(exc, AssertionError):
                trace, locations = exc.__traceback__, []
                while trace is not None:
                    if Path(trace.tb_frame.f_code.co_filename).resolve() in {Path(__file__).resolve(), Path(l1.__file__).resolve()}:
                        locations.append({"file": Path(trace.tb_frame.f_code.co_filename).name,
                                          "function": trace.tb_frame.f_code.co_name, "line": trace.tb_lineno})
                    trace = trace.tb_next
                self.record["failure"]["assertion_locations"] = locations
        finally:
            self.collect_diagnostics()
            self.cleanup()
            if self.record["status"] == "passed_actual_l2_cross_process_mcp":
                try:
                    assert_all_seven_owned_resources_cleaned(self.record["cleanup"], self.resources)
                except AssertionError:
                    self.record["status"] = "failed_cleanup"
            self.record["finished_at"] = datetime.now(UTC).isoformat()
            self.save("acceptance.json", self.record)
            checksums = {str(path.relative_to(self.output)): sha256(path.read_bytes()).hexdigest()
                         for path in sorted(self.output.rglob("*")) if path.is_file() and path.name != "checksums.json"}
            self.save("checksums.json", checksums)
        print(json.dumps({"status": self.record["status"], "output": str(self.output),
                          "cleanup_verified": self.record["cleanup"]["all_owned_resources_absent"]}), flush=True)
        return 0 if self.record["status"] == "passed_actual_l2_cross_process_mcp" else 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute", action="store_true", help="Create only new owned lab resources for actual MCP acceptance")
    parser.add_argument("--output", type=Path, help="Fresh directory strictly within artifacts/support-agent/S6")
    parser.add_argument("--image", default=l1.APP_IMAGE, help="Existing full immutable Linux application image ID")
    args = parser.parse_args()
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", args.image):
        parser.error("--image must be a full immutable sha256 image ID")
    proof = frozen_assertion_proof()
    if not args.execute:
        print(json.dumps({"status": "dry_run_no_resources_created", "assertions": proof,
                          "planned_resources": sorted(RESOURCE_ROLES), "image_id": args.image,
                          "agent_database_access": False, "real_model_calls": False,
                          "required_execution": "--execute --output <fresh S6 artifact directory>"}, ensure_ascii=False, indent=2))
        return 0
    if args.output is None:
        parser.error("--execute requires a fresh --output directory")
    output, allowed = args.output.resolve(), (PROJECT_ROOT / "artifacts/support-agent/S6").resolve()
    if output == allowed or not output.is_relative_to(allowed) or output.exists():
        parser.error("--output must be a new directory strictly within artifacts/support-agent/S6")
    output.mkdir(parents=True, exist_ok=False)
    try:
        driver = OwnedMCPCheck(output, image_id=args.image)
    except Exception as exc:
        (output / "acceptance.json").write_text(json.dumps({"status": "blocked_precondition", "stage": "driver_initialization",
                                                          "error_type": type(exc).__name__, "resources_created": False}) + "\n", encoding="utf-8")
        return 1
    return driver.run()


if __name__ == "__main__":
    raise SystemExit(main())
