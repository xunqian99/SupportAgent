"""L1d real task-chain acceptance; default dry-run creates no resources.

The assertion functions were frozen before this owned-resource driver existed.
Execution uses real HTTP, PostgreSQL, Redis, and Linux prefork Celery processes;
it never opens an Agent database, calls a model, or uses a scripted provider.
"""

from __future__ import annotations

import argparse
import ast
import base64
import json
import math
import os
import re
import secrets
import subprocess
import sys
import time
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path, PureWindowsPath
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID, uuid4

OWNER_LABEL = "techresearch.acceptance_owner"
ROLE_LABEL = "techresearch.acceptance_role"
PROJECT_LABEL = "com.docker.compose.project"
SOURCE_MODULES = frozenset({
    "supportlab_config", "supportlab_contracts", "supportlab_storage", "supportlab_tasks", "supportlab_api",
    "supportlab_downstream", "supportlab_logs", "supportlab_worker",
})
ROW_FIELDS = frozenset({
    "id", "request_id", "input_hash", "input_text", "status", "publication_state",
    "accepted_at", "started_at", "finished_at", "worker_id", "result", "error_code",
    "downstream_elapsed_ms",
})
LOG_FIELDS = frozenset({
    "observed_at", "service", "event", "task_id", "worker_id", "duration_ms", "error_code",
})
LOG_EVENTS = frozenset({
    "task.accepted", "broker.publish_confirmed", "broker.publish_error", "task.received",
    "task.started", "task.skipped", "downstream.request_started",
    "downstream.request_completed", "downstream.request_timeout", "downstream.request_error",
    "downstream.received", "downstream.completed", "result.write_started",
    "result.write_committed", "result.write_error",
})
LOG_ERRORS = frozenset({
    "downstream_timeout", "downstream_unavailable", "downstream_invalid_response",
    "result_store_unavailable", "broker_publish_unknown", "admission_store_unavailable",
    "publication_store_unavailable", "storage_unavailable", "worker_identity_missing",
    "invalid_input", "task_execution_failed", "not_found", "worker_conflict",
})


def _uuid(value: Any) -> str:
    assert type(value) is str and str(UUID(value)) == value
    return value


def _utc(value: Any) -> datetime:
    stamp = datetime.fromisoformat(value) if isinstance(value, str) else value
    assert isinstance(stamp, datetime) and stamp.utcoffset() is not None
    return stamp.astimezone(UTC)


def _row(value: dict) -> dict:
    """Normalize only PG datetime representation, preserving every table field."""
    assert set(value) == ROW_FIELDS
    return {
        key: _utc(item).isoformat() if isinstance(item, datetime) else item
        for key, item in value.items()
    }


def _events(rows: list[dict], task_id: str, service: str, event: str) -> list[dict]:
    return [row for row in rows if row.get("task_id") == task_id
            and row.get("service") == service and row.get("event") == event]


def _count(rows: list[dict], task_id: str, service: str, event: str) -> int:
    return len(_events(rows, task_id, service, event))


def assert_owned_resource(
    inspection: dict, *, resource_id: str, owner: str, role: str, project: str,
) -> None:
    """Use actual Docker inspect output immediately before any control action."""
    assert re.fullmatch(r"[0-9a-f]{64}", resource_id)
    assert re.fullmatch(r"[0-9a-f]{32}", owner)
    assert project == "supportlab-l1d-" + owner[:12]
    assert role in {"network", "redis", "postgres", "api", "downstream", "worker"}
    assert inspection["Id"] == resource_id
    labels = inspection["Labels"] if role == "network" else inspection["Config"]["Labels"]
    assert labels.get(OWNER_LABEL) == owner
    assert labels.get(ROLE_LABEL) == role
    assert labels.get(PROJECT_LABEL) == project
    if role != "network":
        assert inspection["HostConfig"]["RestartPolicy"]["Name"] in {"", "no"}


def assert_loopback_publication(inspection: dict, container_port: int) -> int:
    """The actual Docker-assigned port must be loopback and avoid preserved PG."""
    entries = inspection["NetworkSettings"]["Ports"][f"{container_port}/tcp"]
    assert len(entries) == 1 and entries[0]["HostIp"] == "127.0.0.1"
    port = int(entries[0]["HostPort"])
    assert 1024 <= port <= 65535 and port != 15434
    return port


def assert_lab_configuration(config: dict, *, owner: str, hosts: dict) -> None:
    """Observe effective settings; URLs must target this round's internal DNS."""
    database, broker, downstream = (
        urlsplit(config[key]) for key in ("database_url", "broker_url", "downstream_url")
    )
    assert database.scheme == "postgresql+psycopg"
    assert (database.hostname, database.port, database.path) == (hosts["postgres"], 5432, "/supportlab")
    assert not database.query and not database.fragment
    assert broker.scheme == "redis"
    assert (broker.hostname, broker.port, broker.path) == (hosts["redis"], 6379, "/0")
    assert not broker.query and not broker.fragment
    assert downstream.scheme == "http"
    assert (downstream.hostname, downstream.port, downstream.path) == (hosts["downstream"], 8000, "/work")
    assert not downstream.username and not downstream.password
    assert not downstream.query and not downstream.fragment
    assert config["queue"] == "supportlab.l1d." + owner
    assert config["worker_name"] == "supportlab@l1d-" + owner
    assert 0 < config["broker_timeout_seconds"] <= 5
    assert 0 < config["downstream_timeout_seconds"] <= 30
    assert type(config["db_connect_timeout_seconds"]) is int
    assert 1 <= config["db_connect_timeout_seconds"] <= 10


def assert_linux_runtime_and_source_proof(
    inspection: dict, runtime: dict, *, image_id: str, expected_hashes: dict,
    source_path: str, logs_path: str,
) -> None:
    """runtime hashes must be read inside the actual service container.

    expected_hashes contains local uv.lock/pyproject.toml and all SOURCE_MODULES;
    runtime contains actual image file hashes, imported module paths/hashes,
    sys.platform/prefix/version, and effective Celery configuration.
    """
    assert re.fullmatch(r"sha256:[0-9a-f]{64}", image_id)
    assert inspection["Image"] == image_id == runtime["image_id"]
    assert runtime["platform"] == "linux" and runtime["python_prefix"] == "/app/.venv"
    assert tuple(runtime["python_version"][:2]) == (3, 12)
    assert runtime["image_uv_lock_sha256"] == expected_hashes["uv.lock"]
    assert runtime["image_pyproject_sha256"] == expected_hashes["pyproject.toml"]
    assert set(runtime["module_hashes"]) == SOURCE_MODULES
    assert set(runtime["module_paths"]) == SOURCE_MODULES
    for name in SOURCE_MODULES:
        assert runtime["module_paths"][name] == "/app/src/techresearch/" + name + ".py"
        assert runtime["module_hashes"][name] == expected_hashes[name]
        assert re.fullmatch(r"[0-9a-f]{64}", expected_hashes[name])
    mounts = inspection["Mounts"]
    by_target = {mount["Destination"]: mount for mount in mounts}
    assert set(by_target) == {"/app/src", "/app/l1d-logs"}
    assert by_target["/app/src"]["Type"] == "bind"
    assert by_target["/app/src"]["Source"] == source_path
    assert by_target["/app/src"]["RW"] is False
    assert by_target["/app/l1d-logs"]["Type"] == "bind"
    assert by_target["/app/l1d-logs"]["Source"] == logs_path
    assert by_target["/app/l1d-logs"]["RW"] is True
    environment = dict(item.split("=", 1) for item in inspection["Config"]["Env"])
    assert environment["PYTHONPATH"] == "/app/src"
    assert environment["PYTHONDONTWRITEBYTECODE"] == "1"
    assert not {"DATABASE_URL", "REDIS_URL", "DASHSCOPE_API_KEY", "SUPPORTLAB_CONTROL_TOKEN"} & environment.keys()
    assert runtime["worker_pool"] == "prefork"
    assert runtime["task_always_eager"] is False and runtime["result_backend"] is None
    assert runtime["task_name"] == "supportlab.execute"


def assert_independent_database(database: dict) -> None:
    """Supply direct PostgreSQL catalog observations after explicit bootstrap."""
    assert database["current_database"] == "supportlab"
    assert database["tables_before_bootstrap"] == []
    assert database["tables_after_bootstrap"] == ["supportlab_tasks"]
    assert database["foreign_keys"] == []


def assert_safe_service_logs(rows: list[dict]) -> None:
    for row in rows:
        assert {"observed_at", "service", "event"} <= row.keys() <= LOG_FIELDS
        assert row["service"] in {"api", "worker", "downstream"}
        assert row["event"] in LOG_EVENTS
        _utc(row["observed_at"])
        if "task_id" in row:
            _uuid(row["task_id"])
        if "worker_id" in row:
            assert re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9@_.:-]{0,199}", row["worker_id"])
        if "duration_ms" in row:
            duration = row["duration_ms"]
            assert type(duration) in {int, float} and math.isfinite(duration) and 0 <= duration <= 86400000
        if "error_code" in row:
            assert row["error_code"] in LOG_ERRORS
        assert len((json.dumps(row, ensure_ascii=False, allow_nan=False) + "\n").encode("utf-8")) <= 2048


def assert_http_admission(status: int, body: dict, *, request_id: str, text: str) -> str:
    assert status == 202
    task_id = _uuid(body["id"])
    assert body["request_id"] == _uuid(request_id)
    assert body["input_text"] == text
    assert body["input_hash"] == sha256(text.encode("utf-8")).hexdigest()
    assert body["publication_state"] == "published" or body["status"] in {"running", "completed", "failed"}
    return task_id


def assert_successful_task(
    status: int, body: dict, pg_row: dict, rows: list[dict], *, task_id: str,
    request_id: str, text: str, worker_name: str,
) -> None:
    assert status == 200 and _row(body) == _row(pg_row)
    assert body["id"] == _uuid(task_id) and body["request_id"] == _uuid(request_id)
    assert body["input_text"] == text
    assert body["input_hash"] == sha256(text.encode("utf-8")).hexdigest()
    assert body["status"] == "completed" and body["publication_state"] == "published"
    assert body["worker_id"] == worker_name
    assert body["result"] == {"task_id": task_id, "processed_text": text.upper(),
                              "input_sha256": sha256(text.encode("utf-8")).hexdigest()}
    assert body["error_code"] is None
    assert _utc(body["accepted_at"]) <= _utc(body["started_at"]) <= _utc(body["finished_at"])
    assert type(body["downstream_elapsed_ms"]) is int and body["downstream_elapsed_ms"] > 0
    required = (
        ("worker", "task.received"), ("worker", "task.started"),
        ("worker", "downstream.request_started"), ("worker", "downstream.request_completed"),
        ("worker", "result.write_started"), ("worker", "result.write_committed"),
        ("downstream", "downstream.received"), ("downstream", "downstream.completed"),
    )
    for service, event in required:
        found = _events(rows, task_id, service, event)
        assert len(found) == 1, (task_id, service, event)
        if service == "worker":
            assert found[0]["worker_id"] == worker_name
    worker_trace = [_events(rows, task_id, "worker", event)[0] for service, event in required if service == "worker"]
    assert [_utc(row["observed_at"]) for row in worker_trace] == sorted(_utc(row["observed_at"]) for row in worker_trace)
    received = _events(rows, task_id, "downstream", "downstream.received")[0]
    completed = _events(rows, task_id, "downstream", "downstream.completed")[0]
    assert _utc(received["observed_at"]) <= _utc(completed["observed_at"])


def assert_celery_queue_message(raw: bytes | str | dict, *, task_id: str, queue: str) -> None:
    envelope = json.loads(raw) if isinstance(raw, (str, bytes)) else raw
    assert envelope["headers"]["task"] == "supportlab.execute"
    assert envelope["headers"]["id"] == _uuid(task_id)
    assert envelope["properties"]["correlation_id"] == task_id
    assert envelope["properties"]["delivery_info"]["routing_key"] == queue
    assert envelope["content-type"] == "application/json"
    assert envelope["content-encoding"] == "utf-8"
    assert envelope["properties"]["body_encoding"] == "base64"
    args, kwargs, embed = json.loads(base64.b64decode(envelope["body"], validate=True))
    assert args == [task_id] and kwargs == {} and isinstance(embed, dict)


def assert_stopped_worker_retains_queued_task(
    samples: list[dict], *, worker_id: str, owner: str, project: str,
    task_id: str, request_id: str, text: str, queue: str,
) -> None:
    """Each sample is a fresh PG/Redis/log/Docker observation after HTTP202."""
    assert len(samples) >= 2
    assert samples[0]["elapsed_seconds"] >= 0
    assert samples[-1]["elapsed_seconds"] - samples[0]["elapsed_seconds"] >= 1
    admitted = _row(samples[0]["pg_row"])
    for sample in samples:
        inspection = sample["worker_inspect"]
        assert_owned_resource(inspection, resource_id=worker_id, owner=owner, role="worker", project=project)
        assert inspection["State"]["Running"] is False
        assert _row(sample["pg_row"]) == admitted
        assert admitted["id"] == _uuid(task_id) and admitted["request_id"] == _uuid(request_id)
        assert admitted["input_text"] == text
        assert admitted["input_hash"] == sha256(text.encode("utf-8")).hexdigest()
        assert admitted["status"] == "accepted" and admitted["publication_state"] == "published"
        for field in ("started_at", "finished_at", "worker_id", "result", "error_code", "downstream_elapsed_ms"):
            assert admitted[field] is None
        assert len(sample["queue_envelopes"]) == 1
        assert_celery_queue_message(sample["queue_envelopes"][0], task_id=task_id, queue=queue)
        assert not [row for row in sample["logs"] if row.get("task_id") == task_id
                    and row["service"] in {"worker", "downstream"}]


def assert_same_worker_restart(
    before: dict, after: dict, *, worker_id: str, owner: str, project: str,
    queued_row: dict, completed_row: dict,
) -> None:
    for inspection in (before, after):
        assert_owned_resource(inspection, resource_id=worker_id, owner=owner, role="worker", project=project)
    assert before["State"]["Running"] is False and after["State"]["Running"] is True
    assert _utc(after["State"]["StartedAt"]) > _utc(before["State"]["StartedAt"])
    assert queued_row["id"] == completed_row["id"]
    for field in ("request_id", "input_text", "input_hash", "accepted_at"):
        assert queued_row[field] == completed_row[field]
    assert queued_row["status"] == "accepted" and completed_row["status"] == "completed"


def assert_real_duplicate_is_skipped(
    before_row: dict, after_row: dict, before_logs: list[dict], after_logs: list[dict],
    *, task_id: str, worker_name: str, published_envelope: bytes | str | dict, queue: str,
) -> None:
    """Supply a captured actual broker envelope, then wait for received+skipped."""
    assert_celery_queue_message(published_envelope, task_id=task_id, queue=queue)
    assert before_row["id"] == task_id and before_row["status"] == "completed"
    assert _row(before_row) == _row(after_row)
    for event in ("task.received", "task.skipped"):
        assert _count(after_logs, task_id, "worker", event) == _count(before_logs, task_id, "worker", event) + 1
        assert _events(after_logs, task_id, "worker", event)[-1]["worker_id"] == worker_name
    for service, event in (("worker", "task.started"), ("worker", "result.write_committed"),
                           ("downstream", "downstream.received"), ("downstream", "downstream.completed")):
        assert _count(after_logs, task_id, service, event) == _count(before_logs, task_id, service, event)


def assert_http_idempotence_and_conflict(
    *, replay_status: int, replay_body: dict, conflict_status: int, before_row: dict,
    after_row: dict, before_logs: list[dict], after_logs: list[dict],
) -> None:
    assert replay_status == 202 and _row(replay_body) == _row(before_row)
    assert conflict_status == 409 and _row(after_row) == _row(before_row)
    task_id = before_row["id"]
    for service, event in (("api", "broker.publish_confirmed"), ("worker", "task.received"),
                           ("downstream", "downstream.received")):
        assert _count(after_logs, task_id, service, event) == _count(before_logs, task_id, service, event)


def assert_broker_offline_is_real_unknown(
    *, status: int, body_text: str, pg_row: dict, redis_inspection: dict,
    redis_id: str, owner: str, project: str, request_id: str, text: str, logs: list[dict],
) -> None:
    assert_owned_resource(redis_inspection, resource_id=redis_id, owner=owner, role="redis", project=project)
    assert redis_inspection["State"]["Running"] is False and status == 503
    assert pg_row["request_id"] == request_id and pg_row["input_text"] == text
    assert pg_row["input_hash"] == sha256(text.encode("utf-8")).hexdigest()
    assert pg_row["status"] == "accepted" and pg_row["publication_state"] == "unknown"
    assert all(pg_row[field] is None for field in (
        "started_at", "finished_at", "worker_id", "result", "error_code", "downstream_elapsed_ms",
    ))
    assert "redis://" not in body_text and "postgresql" not in body_text and "Traceback" not in body_text
    assert _count(logs, pg_row["id"], "api", "broker.publish_error") >= 1
    assert _count(logs, pg_row["id"], "api", "broker.publish_confirmed") == 0
    assert not [row for row in logs if row.get("task_id") == pg_row["id"]
                and row["service"] in {"worker", "downstream"}]


# Driver implementation begins below the independently frozen assertions.
ASSERTION_SNAPSHOT_SHA256 = "8f7aa99f6daaa467d8a0ca60f168f6feccc5f8597066ac51474cde2267289ee2"
APP_IMAGE = "sha256:1daacebfaf5a744a11bf9ab75b3477809ba0e56c0ddfdc116c779b057a45607a"
REDIS_IMAGE = "sha256:520775a41a63e77e06c73e35d2fd9cc15921a609516818796b4ecbb813078bc7"
POSTGRES_IMAGE = "sha256:b513c48566e4777cd3370451400000c78eda6a08131d68f4c31d4a76f27bd8fd"
PROJECT_ROOT = Path(__file__).resolve().parents[2]
ASSERTION_SNAPSHOT = PROJECT_ROOT / "artifacts/support-agent/S6/B07-L1-live-assertions.py"

# This program runs inside the actual worker container. Remote inspect obtains
# the running worker's pool implementation/child PIDs, rather than assuming the
# factory's default pool proves which process actually consumed a message.
RUNTIME_PROGRAM = r'''
import hashlib, importlib, json, sys
from pathlib import Path
from sqlalchemy.engine import make_url
from urllib.parse import urlsplit
from techresearch.supportlab_config import SupportLabSettings
from techresearch.supportlab_tasks import create_celery_app
names = json.loads(sys.argv[1])
modules = {name: importlib.import_module("techresearch." + name) for name in names}
config = SupportLabSettings(_env_file=None)
app = create_celery_app(config)
try:
    inspector = app.control.inspect(destination=[config.worker_name], timeout=2)
    stats = inspector.stats() or {}
    registered = inspector.registered() or {}
finally:
    app.close()
worker = stats.get(config.worker_name, {})
pool = worker.get("pool", {})
implementation = pool.get("implementation", "")
database = make_url(config.database_url)
broker = urlsplit(config.broker_url)
value = {
    "ready": bool(worker),
    "platform": sys.platform,
    "python_prefix": sys.prefix,
    "python_version": list(sys.version_info[:3]),
    "image_uv_lock_sha256": hashlib.sha256(Path("/app/uv.lock").read_bytes()).hexdigest(),
    "image_pyproject_sha256": hashlib.sha256(Path("/app/pyproject.toml").read_bytes()).hexdigest(),
    "module_paths": {name: module.__file__ for name, module in modules.items()},
    "module_hashes": {name: hashlib.sha256(Path(module.__file__).read_bytes()).hexdigest() for name, module in modules.items()},
    "worker_pool": "prefork" if "celery.concurrency.prefork" in implementation else implementation,
    "actual_pool_implementation": implementation,
    "actual_worker_pid": worker.get("pid"),
    "actual_pool_processes": pool.get("processes", []),
    "actual_worker_names": list(stats),
    "actual_registered_tasks": registered.get(config.worker_name, []),
    "task_always_eager": app.conf.task_always_eager,
    "result_backend": app.conf.result_backend,
    "task_name": "supportlab.execute" if "supportlab.execute" in registered.get(config.worker_name, []) else None,
    "config": {
        "database_url": database.drivername + "://" + database.host + ":" + str(database.port) + "/" + database.database,
        "broker_url": broker.scheme + "://" + broker.hostname + ":" + str(broker.port) + broker.path,
        "downstream_url": config.downstream_url,
        "queue": config.queue,
        "worker_name": config.worker_name,
        "downstream_timeout_seconds": config.downstream_timeout_seconds,
        "broker_timeout_seconds": config.broker_timeout_seconds,
        "db_connect_timeout_seconds": config.db_connect_timeout_seconds,
    },
}
print(json.dumps(value, ensure_ascii=False))
'''


class LiveCheckBlocked(RuntimeError):
    """A provenance/environment precondition failed before business acceptance."""


def frozen_assertion_proof() -> dict:
    frozen = ASSERTION_SNAPSHOT.read_bytes()
    if sha256(frozen).hexdigest() != ASSERTION_SNAPSHOT_SHA256:
        raise LiveCheckBlocked("assertion_snapshot_hash_mismatch")
    original = ast.parse(frozen)
    current = ast.parse(Path(__file__).read_bytes())
    old_nodes = {node.name: node for node in original.body if isinstance(node, ast.FunctionDef)}
    new_nodes = {node.name: node for node in current.body if isinstance(node, ast.FunctionDef)}
    hashes = {}
    for name, node in old_nodes.items():
        before = ast.dump(node, include_attributes=False)
        after = ast.dump(new_nodes[name], include_attributes=False)
        if before != after:
            raise LiveCheckBlocked("frozen_assertion_ast_changed")
        hashes[name] = sha256(before.encode("utf-8")).hexdigest()
    old_constants = [ast.dump(node, include_attributes=False) for node in original.body if isinstance(node, ast.Assign)]
    new_constants = {ast.dump(node, include_attributes=False) for node in current.body if isinstance(node, ast.Assign)}
    if not set(old_constants) <= new_constants:
        raise LiveCheckBlocked("frozen_assertion_constants_changed")
    assert sum(name.startswith("assert_") for name in hashes) == 14
    return {"snapshot_sha256": ASSERTION_SNAPSHOT_SHA256, "function_ast_sha256": hashes,
            "assertion_functions": 14, "all_original_function_asts_unchanged": True}


def expected_mount_path(path: Path, observed: str) -> str:
    """Match only independently derived native/known Docker Desktop spellings."""
    resolved = path.resolve()
    candidates = {str(resolved), resolved.as_posix()}
    windows = PureWindowsPath(str(resolved))
    if windows.drive and len(windows.drive) == 2 and windows.drive[1] == ":":
        suffix = windows.drive[0].lower() + "/" + "/".join(windows.parts[1:])
        candidates.update(prefix + suffix for prefix in (
            "/run/desktop/mnt/host/", "/host_mnt/", "/mnt/",
        ))
    for candidate in candidates:
        if observed == candidate:
            return candidate
    raise LiveCheckBlocked("docker_bind_path_not_verified")


class OwnedLabCheck:
    def __init__(self, output: Path, *, image_id: str, broker_offline: bool):
        # Third-party and product imports occur only after explicit --execute.
        import httpx
        import psycopg
        import redis

        self.httpx, self.psycopg, self.redis_module = httpx, psycopg, redis
        self.output, self.image_id, self.broker_offline = output, image_id, broker_offline
        self.owner = uuid4().hex
        self.project = "supportlab-l1d-" + self.owner[:12]
        self.hosts = {role: self.project + "-" + role for role in ("postgres", "redis", "api", "downstream", "worker")}
        self.queue, self.worker_name = "supportlab.l1d." + self.owner, "supportlab@l1d-" + self.owner
        self.password = secrets.token_hex(24)
        self.resources, self.ports, self.volumes = {}, {}, {}
        self.stage, self.client, self.redis = "created", None, None
        self.source = PROJECT_ROOT / "src"
        self.logs_dir = output / "service-logs"
        self.logs_dir.mkdir()
        self.record = {
            "owner": self.owner, "project": self.project, "driver_pid": os.getpid(),
            "status": "running", "created_at": datetime.now(UTC).isoformat(),
            "real_model_calls": False, "scripted_provider": False,
            "agent_database_access": False, "cases": {}, "controls": [],
        }
        self.hashes = {name: sha256((self.source / "techresearch" / (name + ".py")).read_bytes()).hexdigest()
                       for name in SOURCE_MODULES}
        self.hashes.update({name: sha256((PROJECT_ROOT / name).read_bytes()).hexdigest()
                            for name in ("uv.lock", "pyproject.toml")})

    def safe(self, value):
        if isinstance(value, dict):
            return {key: self.safe(item) for key, item in value.items()}
        if isinstance(value, (list, tuple)):
            return [self.safe(item) for item in value]
        if isinstance(value, datetime):
            return value.astimezone(UTC).isoformat()
        if isinstance(value, Path):
            return str(value)
        if isinstance(value, bytes):
            return value.decode("utf-8", errors="replace")
        if isinstance(value, str):
            text = value.replace(self.password, "<redacted-password>")
            text = re.sub(r"(?i)(?:postgres(?:ql)?(?:\+psycopg)?|redis)://[^\s\"'<>]+", "<redacted-connection-url>", text)
            if "=" in text:
                key = text.split("=", 1)[0]
                if re.search(r"(?i)(?:password|secret|token|api_key)", key):
                    return key + "=<redacted>"
            return text
        return value

    def save(self, name: str, value) -> None:
        target = self.output / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(self.safe(value), ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")

    def progress(self, stage: str) -> None:
        self.stage = stage
        event = {"observed_at": datetime.now(UTC).isoformat(), "stage": stage}
        with (self.output / "progress.jsonl").open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(event) + "\n")
        print("L1d stage: " + stage, flush=True)

    def docker(self, *arguments: str, environment: dict | None = None, check: bool = True):
        child_environment = os.environ.copy()
        if environment:
            child_environment.update(environment)
        result = subprocess.run(
            ["docker", *arguments], capture_output=True, timeout=30,
            env=child_environment, creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
        )
        if check and result.returncode:
            self.record.setdefault("docker_errors", []).append({
                "stage": self.stage, "operation": arguments[:2], "returncode": result.returncode,
                "stdout_sha256": sha256(result.stdout).hexdigest(), "stderr_sha256": sha256(result.stderr).hexdigest(),
            })
            raise RuntimeError("owned_docker_operation_failed")
        return result

    def inspect(self, role: str) -> dict:
        resource_id = self.resources[role]
        kind = "network" if role == "network" else "container"
        result = self.docker(kind, "inspect", resource_id)
        inspection = json.loads(result.stdout)[0]
        assert_owned_resource(inspection, resource_id=resource_id, owner=self.owner, role=role, project=self.project)
        return inspection

    def identities(self) -> None:
        self.save("resources.json", {"owner": self.owner, "project": self.project,
                                    "ids": self.resources, "ports": self.ports, "volumes": self.volumes,
                                    "queue": self.queue, "worker_name": self.worker_name})

    def labels(self, role: str) -> list[str]:
        return ["--label", OWNER_LABEL + "=" + self.owner, "--label", ROLE_LABEL + "=" + role,
                "--label", PROJECT_LABEL + "=" + self.project]

    def wait(self, label: str, predicate, *, seconds: float = 25):
        started, notified = time.monotonic(), time.monotonic()
        while True:
            value = predicate()
            if value:
                return value
            current = time.monotonic()
            if current - started >= seconds:
                raise TimeoutError("owned_lab_observation_timeout:" + label)
            if current - notified >= 5:
                print("L1d waiting: " + label, flush=True)
                notified = current
            time.sleep(0.15)

    def recover_created_identity(self, role: str, name: str) -> None:
        # A CLI timeout may follow successful creation. Recover only our labels,
        # then retain the full ID for the normal ownership-guarded cleanup path.
        kind = "network" if role == "network" else "container"
        result = self.docker(kind, "inspect", name, check=False)
        if result.returncode == 0:
            inspection = json.loads(result.stdout)[0]
            resource_id = inspection["Id"]
            assert_owned_resource(inspection, resource_id=resource_id, owner=self.owner, role=role, project=self.project)
            self.resources[role] = resource_id
            self.identities()

    def create_network(self) -> None:
        try:
            result = self.docker("network", "create", *self.labels("network"), self.project)
            self.resources["network"] = result.stdout.decode().strip()
            self.identities()
            self.inspect("network")
        except BaseException:
            if "network" not in self.resources:
                self.recover_created_identity("network", self.project)
            raise

    def app_environment(self) -> dict:
        return {
            "SUPPORTLAB_DATABASE_URL": "postgresql+psycopg://supportlab:" + self.password + "@" + self.hosts["postgres"] + ":5432/supportlab",
            "SUPPORTLAB_BROKER_URL": "redis://" + self.hosts["redis"] + ":6379/0",
            "SUPPORTLAB_DOWNSTREAM_URL": "http://" + self.hosts["downstream"] + ":8000/work",
            "SUPPORTLAB_QUEUE": self.queue, "SUPPORTLAB_WORKER_NAME": self.worker_name,
            "SUPPORTLAB_LOG_DIR": "/app/l1d-logs", "SUPPORTLAB_BROKER_TIMEOUT_SECONDS": "1",
            "SUPPORTLAB_DOWNSTREAM_TIMEOUT_SECONDS": "2", "SUPPORTLAB_DB_CONNECT_TIMEOUT_SECONDS": "3",
            "PYTHONPATH": "/app/src", "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUTF8": "1", "PYTHONUNBUFFERED": "1",
        }

    def create_container(self, role: str) -> None:
        self.inspect("network")
        arguments = ["container", "create", "--pull=never", "--name", self.hosts[role],
                     "--restart=no", "--network", self.resources["network"], *self.labels(role)]
        environment = {}
        if role in {"api", "worker", "downstream"}:
            environment = self.app_environment()
            for key in environment:
                arguments.extend(("--env", key))
            arguments.extend(("--mount", "type=bind,source=" + str(self.source) + ",target=/app/src,readonly",
                              "--mount", "type=bind,source=" + str(self.logs_dir) + ",target=/app/l1d-logs"))
            if role in {"api", "downstream"}:
                arguments.extend(("--publish", "127.0.0.1::8000"))
            arguments.append(self.image_id)
            if role == "worker":
                arguments.extend(("python", "-m", "techresearch.supportlab_worker"))
            else:
                module = "supportlab_api:create_api_app" if role == "api" else "supportlab_downstream:create_downstream_app"
                arguments.extend(("python", "-m", "uvicorn", "techresearch." + module, "--factory",
                                  "--host", "0.0.0.0", "--port", "8000", "--no-access-log"))
        elif role == "redis":
            arguments.extend(("--publish", "127.0.0.1::6379", "--tmpfs", "/data:rw,nosuid,noexec,size=67108864",
                              REDIS_IMAGE, "redis-server", "--save", "", "--appendonly", "no"))
        else:
            assert role == "postgres"
            environment = {"POSTGRES_DB": "supportlab", "POSTGRES_USER": "supportlab", "POSTGRES_PASSWORD": self.password}
            for key in environment:
                arguments.extend(("--env", key))
            arguments.extend(("--publish", "127.0.0.1::5432", "--tmpfs",
                              "/var/lib/postgresql/data:rw,nosuid,noexec,size=536870912", POSTGRES_IMAGE))
        try:
            result = self.docker(*arguments, environment=environment)
            self.resources[role] = result.stdout.decode().strip()
            self.identities()
            inspection = self.inspect(role)
            mounts = inspection.get("Mounts", [])
            self.volumes[role] = [item["Name"] for item in mounts if item["Type"] == "volume"]
            assert all(re.fullmatch(r"[0-9a-f]{64}", item) for item in self.volumes[role])
            self.save("identity/" + role + "-created.json", inspection)
            self.identities()
        except BaseException:
            if role not in self.resources:
                self.recover_created_identity(role, self.hosts[role])
            raise

    def control(self, role: str, operation: str) -> dict:
        assert operation in {"start", "stop"}
        before = self.inspect(role)
        arguments = ["container", operation]
        if operation == "stop":
            arguments.extend(("--time", "8"))
        self.docker(*arguments, self.resources[role])
        after = self.inspect(role)
        assert after["State"]["Running"] is (operation == "start")
        entry = {"role": role, "id": self.resources[role], "operation": operation,
                 "before": before, "after": after, "observed_at": datetime.now(UTC).isoformat()}
        self.record["controls"].append(entry)
        self.save("controls.json", self.record["controls"])
        return after

    def image_lock_proof(self) -> None:
        self.progress("immutable_image_lock_proof")
        images = {}
        for role, image in (("app", self.image_id), ("redis", REDIS_IMAGE), ("postgres", POSTGRES_IMAGE)):
            result = self.docker("image", "inspect", image, check=False)
            if result.returncode:
                raise LiveCheckBlocked("required_local_immutable_image_missing")
            inspected = json.loads(result.stdout)[0]
            if inspected["Id"] != image or inspected["Os"] != "linux":
                raise LiveCheckBlocked("required_local_image_identity_mismatch")
            images[role] = {key: inspected[key] for key in ("Id", "Os", "Architecture", "RepoTags")}
        self.save("images.json", images)
        self.create_network()
        self.create_container("api")
        copied = self.output / "image-lock"
        copied.mkdir()
        observed = {}
        for name in ("uv.lock", "pyproject.toml"):
            self.inspect("api")
            self.docker("container", "cp", self.resources["api"] + ":/app/" + name, str(copied / name))
            observed[name] = sha256((copied / name).read_bytes()).hexdigest()
        self.save("image-lock-proof.json", {"image_id": self.image_id, "expected": {key: self.hashes[key] for key in observed},
                                            "observed": observed, "api_not_started": self.inspect("api")["State"]["Running"] is False})
        if any(observed[name] != self.hashes[name] for name in observed):
            raise LiveCheckBlocked("existing_image_dependency_lock_mismatch")

    def pg_query(self, query: str, arguments: tuple = ()) -> list[dict]:
        from psycopg.rows import dict_row

        with self.psycopg.connect(
            host="127.0.0.1", port=self.ports["postgres"], dbname="supportlab", user="supportlab",
            password=self.password, connect_timeout=3, row_factory=dict_row,
            options="-c statement_timeout=3000 -c lock_timeout=2000",
        ) as connection:
            assert connection.info.dbname == "supportlab" and connection.info.port != 15434
            return list(connection.execute(query, arguments).fetchall())

    def pg_row(self, *, task_id: str | None = None, request_id: str | None = None) -> dict:
        assert (task_id is None) != (request_id is None)
        field, identity = ("id", task_id) if task_id is not None else ("request_id", request_id)
        _uuid(identity)
        rows = self.pg_query("SELECT * FROM public.supportlab_tasks WHERE " + field + " = %s", (identity,))
        assert len(rows) == 1
        return _row(rows[0])

    def logs(self) -> list[dict]:
        rows = []
        for service in ("api", "worker", "downstream"):
            path = self.logs_dir / (service + ".jsonl")
            if path.exists():
                raw = path.read_bytes()
                # Writers append each small complete JSON line in one os.write.
                # A concurrently incomplete tail is retried, never fabricated.
                if raw and not raw.endswith(b"\n"):
                    raise RuntimeError("incomplete_structured_log_line")
                service_rows = [json.loads(line) for line in raw.splitlines()]
                assert all(row["service"] == service for row in service_rows)
                rows.extend(service_rows)
        assert_safe_service_logs(rows)
        return rows

    def prepare_services(self) -> None:
        self.progress("owned_postgres_redis_and_explicit_bootstrap")
        for role, port in (("postgres", 5432), ("redis", 6379)):
            self.create_container(role)
            inspection = self.control(role, "start")
            self.ports[role] = assert_loopback_publication(inspection, port)
        self.identities()

        def pg_ready():
            try:
                return self.pg_query("SELECT current_database() AS name")[0]["name"] == "supportlab"
            except self.psycopg.OperationalError:
                return False

        self.wait("owned_postgres_ready", pg_ready)
        self.redis = self.redis_module.Redis(host="127.0.0.1", port=self.ports["redis"], db=0,
                                            socket_connect_timeout=1, socket_timeout=1)

        def redis_ready():
            try:
                return self.redis.ping()
            except self.redis_module.RedisError:
                return False

        self.wait("owned_redis_ready", redis_ready)
        catalog = {"current_database": self.pg_query("SELECT current_database() AS name")[0]["name"],
                   "tables_before_bootstrap": [row["tablename"] for row in self.pg_query(
                       "SELECT tablename FROM pg_tables WHERE schemaname = 'public' ORDER BY tablename")],
                   "foreign_keys": []}
        sys.path.insert(0, str(self.source))
        from techresearch import supportlab_storage
        from techresearch.supportlab_config import SupportLabSettings

        assert Path(supportlab_storage.__file__).resolve() == (self.source / "techresearch/supportlab_storage.py").resolve()
        config = SupportLabSettings(
            _env_file=None, database_url="postgresql+psycopg://supportlab:" + self.password + "@127.0.0.1:"
            + str(self.ports["postgres"]) + "/supportlab", broker_url="redis://127.0.0.1:"
            + str(self.ports["redis"]) + "/0", downstream_url="http://" + self.hosts["downstream"] + ":8000/work",
            queue=self.queue, worker_name=self.worker_name, log_dir=self.logs_dir,
        )
        supportlab_storage.bootstrap_lab_database(config)
        catalog["tables_after_bootstrap"] = [row["tablename"] for row in self.pg_query(
            "SELECT tablename FROM pg_tables WHERE schemaname = 'public' ORDER BY tablename")]
        catalog["foreign_keys"] = self.pg_query("SELECT conname FROM pg_constraint WHERE contype = 'f'")
        assert_independent_database(catalog)
        self.save("database-bootstrap.json", catalog)
        for role in ("downstream", "api", "worker"):
            if role not in self.resources:
                self.create_container(role)
            inspection = self.control(role, "start")
            if role in {"api", "downstream"}:
                self.ports[role] = assert_loopback_publication(inspection, 8000)
        self.identities()
        self.client = self.httpx.Client(base_url="http://127.0.0.1:" + str(self.ports["api"]), timeout=10, trust_env=False)

        def api_ready():
            try:
                response = self.client.get("/health")
                return response.status_code == 200 and response.json() == {"status": "alive", "service": "supportlab-api"}
            except self.httpx.HTTPError:
                return False

        self.wait("owned_api_alive", api_ready)

        def downstream_ready():
            try:
                with self.httpx.Client(timeout=2, trust_env=False) as client:
                    response = client.get("http://127.0.0.1:" + str(self.ports["downstream"]) + "/health")
                return response.status_code == 200 and response.json() == {"status": "alive", "service": "supportlab-downstream"}
            except self.httpx.HTTPError:
                return False

        self.wait("owned_downstream_alive", downstream_ready)
        self.worker_ready_and_proof()

    def worker_runtime(self) -> dict:
        self.inspect("worker")
        result = self.docker("container", "exec", self.resources["worker"], "python", "-c", RUNTIME_PROGRAM,
                             json.dumps(sorted(SOURCE_MODULES)))
        return json.loads(result.stdout)

    def worker_ready_and_proof(self) -> dict:
        def observe():
            runtime = self.worker_runtime()
            return runtime if runtime["ready"] else None

        runtime = self.wait("actual_prefork_worker_ready", observe, seconds=30)
        inspection = self.inspect("worker")
        runtime["image_id"] = inspection["Image"]
        mounts = {item["Destination"]: item for item in inspection["Mounts"]}
        expected_source = expected_mount_path(self.source, mounts["/app/src"]["Source"])
        expected_logs = expected_mount_path(self.logs_dir, mounts["/app/l1d-logs"]["Source"])
        assert_linux_runtime_and_source_proof(inspection, runtime, image_id=self.image_id,
                                             expected_hashes=self.hashes, source_path=expected_source, logs_path=expected_logs)
        assert_lab_configuration(runtime["config"], owner=self.owner, hosts=self.hosts)
        assert runtime["actual_worker_names"] == [self.worker_name]
        assert type(runtime["actual_worker_pid"]) is int and runtime["actual_worker_pid"] > 0
        assert len(runtime["actual_pool_processes"]) == 1
        assert all(type(pid) is int and pid > 0 for pid in runtime["actual_pool_processes"])
        assert not any("techresearch." in name for name in runtime["actual_registered_tasks"])
        self.save("runtime-proof.json", {"runtime": runtime, "worker_inspect": inspection,
                                          "independently_derived_source_mount": expected_source,
                                          "independently_derived_logs_mount": expected_logs})
        return inspection

    def queue_envelopes(self) -> list[dict]:
        return [json.loads(item) for item in self.redis.lrange(self.queue, 0, -1)]

    def queue_idle(self) -> bool:
        return self.redis.llen(self.queue) == 0 and self.redis.hlen("unacked") == 0

    def completed(self, task_id: str, request_id: str, text: str) -> dict:
        def observe():
            response = self.client.get("/tasks/" + task_id)
            assert response.status_code == 200
            body, row, logs = response.json(), self.pg_row(task_id=task_id), self.logs()
            assert row["status"] != "failed", "actual_task_failed"
            if row["status"] != "completed" or body["status"] != "completed":
                return None
            # result.write_committed is emitted after the PG transaction commits.
            if _count(logs, task_id, "worker", "result.write_committed") < 1:
                return None
            assert_successful_task(response.status_code, body, row, logs, task_id=task_id,
                                   request_id=request_id, text=text, worker_name=self.worker_name)
            return {"http_status": response.status_code, "http_body": body, "pg_row": row, "logs": logs}

        result = self.wait("actual_task_completed_and_postcommit_logs", observe)
        self.wait("actual_queue_and_unacked_drained", self.queue_idle)
        return result

    def healthy_case(self) -> None:
        self.progress("healthy_actual_http_broker_worker_downstream_postgres")
        request_id, text = str(uuid4()), "L1真实任务 Straße e\u0301 😀"
        response = self.client.post("/tasks", json={"request_id": request_id, "text": text})
        task_id = assert_http_admission(response.status_code, response.json(), request_id=request_id, text=text)
        result = self.completed(task_id, request_id, text)
        self.save("healthy.json", {"admission": response.json(), **result})
        self.record["cases"]["healthy"] = {"passed": True, "task_id": task_id, "request_id": request_id}

    def queued_case(self) -> dict:
        self.progress("original_worker_stopped_actual_queue_retained")
        self.wait("queue_idle_before_worker_stop", self.queue_idle)
        stopped = self.control("worker", "stop")
        request_id, text = str(uuid4()), "排队后由原worker处理 ß 中文 🚀"
        response = self.client.post("/tasks", json={"request_id": request_id, "text": text})
        task_id = assert_http_admission(response.status_code, response.json(), request_id=request_id, text=text)
        started, samples = time.monotonic(), []
        for offset in (0, 0.55, 1.15):
            while time.monotonic() - started < offset:
                time.sleep(0.05)
            samples.append({"elapsed_seconds": time.monotonic() - started,
                            "pg_row": self.pg_row(task_id=task_id), "queue_envelopes": self.queue_envelopes(),
                            "logs": self.logs(), "worker_inspect": self.inspect("worker")})
        assert_stopped_worker_retains_queued_task(samples, worker_id=self.resources["worker"], owner=self.owner,
                                                 project=self.project, task_id=task_id, request_id=request_id,
                                                 text=text, queue=self.queue)
        self.save("stopped-worker-queue.json", {"admission": response.json(), "samples": samples})
        self.progress("same_exact_worker_id_restarted_consumes_same_task")
        self.control("worker", "start")
        restarted = self.worker_ready_and_proof()
        result = self.completed(task_id, request_id, text)
        assert_same_worker_restart(stopped, restarted, worker_id=self.resources["worker"], owner=self.owner,
                                   project=self.project, queued_row=samples[0]["pg_row"], completed_row=result["pg_row"])
        self.save("same-worker-restart.json", {"before": stopped, "after": restarted, **result})
        self.record["cases"]["stopped_queued_same_worker_restart"] = {
            "passed": True, "task_id": task_id, "request_id": request_id, "worker_id": self.resources["worker"],
        }
        return {"task_id": task_id, "request_id": request_id, "text": text, "completed": result}

    def duplicate_case(self, case: dict) -> None:
        self.progress("real_duplicate_broker_message_is_received_and_skipped")
        from techresearch.supportlab_config import SupportLabSettings
        from techresearch.supportlab_tasks import LabTaskPublisher, create_celery_app

        self.wait("queue_idle_before_duplicate", self.queue_idle)
        self.control("worker", "stop")
        before_row, before_logs = self.pg_row(task_id=case["task_id"]), self.logs()
        config = SupportLabSettings(
            _env_file=None, database_url="postgresql+psycopg://supportlab:" + self.password + "@127.0.0.1:"
            + str(self.ports["postgres"]) + "/supportlab", broker_url="redis://127.0.0.1:"
            + str(self.ports["redis"]) + "/0", downstream_url="http://" + self.hosts["downstream"] + ":8000/work",
            queue=self.queue, worker_name=self.worker_name, log_dir=self.logs_dir,
        )
        app = create_celery_app(config)
        try:
            LabTaskPublisher(app, config).publish(case["task_id"])
        finally:
            app.close()
        envelopes = self.queue_envelopes()
        assert len(envelopes) == 1
        assert_celery_queue_message(envelopes[0], task_id=case["task_id"], queue=self.queue)
        self.save("duplicate-actual-queue.json", {"envelopes": envelopes, "worker_stopped": self.inspect("worker")})
        self.control("worker", "start")
        self.worker_ready_and_proof()

        def skipped():
            logs = self.logs()
            return logs if _count(logs, case["task_id"], "worker", "task.skipped") == _count(
                before_logs, case["task_id"], "worker", "task.skipped") + 1 else None

        after_logs = self.wait("duplicate_actual_received_and_skipped", skipped)
        self.wait("duplicate_queue_drained", self.queue_idle)
        after_row = self.pg_row(task_id=case["task_id"])
        assert_real_duplicate_is_skipped(before_row, after_row, before_logs, after_logs,
                                        task_id=case["task_id"], worker_name=self.worker_name,
                                        published_envelope=envelopes[0], queue=self.queue)
        self.save("duplicate-skipped.json", {"before_row": before_row, "after_row": after_row,
                                              "before_logs": before_logs, "after_logs": after_logs})
        self.record["cases"]["actual_duplicate_skipped"] = {"passed": True, "task_id": case["task_id"]}

    def http_idempotence_case(self, case: dict) -> None:
        self.progress("actual_http_idempotence_and_text_conflict")
        before_row, before_logs = self.pg_row(task_id=case["task_id"]), self.logs()
        replay = self.client.post("/tasks", json={"request_id": case["request_id"], "text": case["text"]})
        conflict = self.client.post("/tasks", json={"request_id": case["request_id"], "text": case["text"] + "changed"})
        self.wait("queue_stays_idle_after_http_replay", self.queue_idle)
        time.sleep(1)
        after_row, after_logs = self.pg_row(task_id=case["task_id"]), self.logs()
        assert_http_idempotence_and_conflict(replay_status=replay.status_code, replay_body=replay.json(),
                                             conflict_status=conflict.status_code, before_row=before_row,
                                             after_row=after_row, before_logs=before_logs, after_logs=after_logs)
        self.save("http-idempotence-conflict.json", {"replay_status": replay.status_code, "replay_body": replay.json(),
                                                     "conflict_status": conflict.status_code, "conflict_body": conflict.json(),
                                                     "before_row": before_row, "after_row": after_row,
                                                     "before_logs": before_logs, "after_logs": after_logs})
        self.record["cases"]["http_idempotence_and_conflict"] = {"passed": True, "task_id": case["task_id"]}

    def broker_offline_case(self) -> None:
        if not self.broker_offline:
            self.record["cases"]["broker_offline"] = {"status": "not_requested_optional_case"}
            return
        self.progress("owned_redis_stopped_actual_503_unknown")
        self.wait("queue_idle_before_optional_broker_stop", self.queue_idle)
        self.control("worker", "stop")
        stopped = self.control("redis", "stop")
        request_id, text = str(uuid4()), "真实broker离线保留身份 retry ß"
        response = self.client.post("/tasks", json={"request_id": request_id, "text": text})
        row, logs = self.pg_row(request_id=request_id), self.logs()
        assert_broker_offline_is_real_unknown(status=response.status_code, body_text=response.text, pg_row=row,
                                             redis_inspection=stopped, redis_id=self.resources["redis"],
                                             owner=self.owner, project=self.project, request_id=request_id, text=text, logs=logs)
        self.save("broker-offline-unknown.json", {"status": response.status_code, "body": response.json(),
                                                  "pg_row": row, "logs": logs, "redis": stopped})
        restarted = self.control("redis", "start")
        self.ports["redis"] = assert_loopback_publication(restarted, 6379)
        self.redis.close()
        self.redis = self.redis_module.Redis(host="127.0.0.1", port=self.ports["redis"], db=0,
                                            socket_connect_timeout=1, socket_timeout=1)

        def ready():
            try:
                return self.redis.ping()
            except self.redis_module.RedisError:
                return False

        self.wait("same_owned_redis_ready", ready)
        self.control("worker", "start")
        self.worker_ready_and_proof()
        retry = self.client.post("/tasks", json={"request_id": request_id, "text": text})
        task_id = assert_http_admission(retry.status_code, retry.json(), request_id=request_id, text=text)
        assert task_id == row["id"]
        result = self.completed(task_id, request_id, text)
        assert result["pg_row"]["accepted_at"] == row["accepted_at"]
        self.save("broker-restored-same-identity.json", {"retry": retry.json(), **result})
        self.record["cases"]["broker_offline"] = {"passed": True, "task_id": task_id, "request_id": request_id,
                                                  "redis_id_unchanged": True, "worker_id_unchanged": True}
        self.identities()

    def snapshot_sources(self) -> None:
        self.save("assertion-proof.json", frozen_assertion_proof())
        self.save("source-hashes.json", self.hashes)
        target = self.output / "source"
        target.mkdir()
        for name in SOURCE_MODULES:
            (target / (name + ".py")).write_bytes((self.source / "techresearch" / (name + ".py")).read_bytes())
        for name in ("uv.lock", "pyproject.toml"):
            (target / name).write_bytes((PROJECT_ROOT / name).read_bytes())
        (target / "assertions-first.py").write_bytes(ASSERTION_SNAPSHOT.read_bytes())
        (target / "driver.py").write_bytes(Path(__file__).read_bytes())

    def collect_diagnostics(self) -> None:
        for role in ("api", "worker", "downstream", "redis", "postgres"):
            if role not in self.resources:
                continue
            try:
                inspection = self.inspect(role)
                self.save("final/" + role + "-inspect.json", inspection)
                result = self.docker("container", "logs", "--timestamps", self.resources[role], check=False)
                raw = result.stdout + result.stderr
                self.save("final/" + role + "-diagnostic-log.json", {
                    "returncode": result.returncode, "raw_sha256": sha256(raw).hexdigest(), "raw_bytes": len(raw),
                    "redacted_text": self.safe(raw.decode("utf-8", errors="replace")),
                })
            except Exception as exc:
                self.record.setdefault("diagnostic_errors", []).append({"role": role, "error_type": type(exc).__name__})
        try:
            self.save("final/structured-logs.json", self.logs())
            if "postgres" in self.ports:
                self.save("final/task-rows.json", self.pg_query("SELECT * FROM public.supportlab_tasks ORDER BY accepted_at, id"))
        except Exception as exc:
            self.record.setdefault("diagnostic_errors", []).append({"role": "business_snapshot", "error_type": type(exc).__name__})

    def absent(self, kind: str, identity: str) -> bool:
        result = self.docker(kind, "inspect", identity, check=False)
        if result.returncode == 0:
            return False
        text = (result.stdout + result.stderr).decode("utf-8", errors="replace").lower()
        expected = "no such volume" if kind == "volume" else "no such network" if kind == "network" else "no such container"
        if expected in text and identity.lower() in text:
            return True
        if kind == "network" and "network " + identity.lower() + " not found" in text:
            return True
        raise RuntimeError("owned_resource_absence_not_confirmed")

    def cleanup(self) -> None:
        self.progress("ownership_guarded_cleanup")
        errors, removed = [], []
        for role in ("worker", "api", "downstream", "redis", "postgres"):
            if role not in self.resources:
                continue
            try:
                inspection = self.inspect(role)
                if inspection["State"]["Running"]:
                    self.control(role, "stop")
                inspection = self.inspect(role)
                actual_volumes = [item["Name"] for item in inspection["Mounts"] if item["Type"] == "volume"]
                assert actual_volumes == self.volumes.get(role, [])
                assert all(re.fullmatch(r"[0-9a-f]{64}", name) for name in actual_volumes)
                self.docker("container", "rm", "--volumes", self.resources[role])
                self.wait("owned_container_removed", lambda role=role: self.absent("container", self.resources[role]), seconds=10)
                for volume in actual_volumes:
                    self.wait("owned_anonymous_volume_removed", lambda volume=volume: self.absent("volume", volume), seconds=10)
                removed.append({"role": role, "id": self.resources[role], "absence_verified": True,
                                "anonymous_volumes_removed": actual_volumes})
            except Exception as exc:
                errors.append({"role": role, "error_type": type(exc).__name__})
        if "network" in self.resources:
            try:
                inspection = self.inspect("network")
                assert not inspection.get("Containers")
                self.docker("network", "rm", self.resources["network"])
                self.wait("owned_network_removed", lambda: self.absent("network", self.resources["network"]), seconds=10)
                removed.append({"role": "network", "id": self.resources["network"], "absence_verified": True})
            except Exception as exc:
                errors.append({"role": "network", "error_type": type(exc).__name__})
        if self.client is not None:
            self.client.close()
        if self.redis is not None:
            self.redis.close()
        self.record["cleanup"] = {"errors": errors, "removed": removed, "all_owned_resources_absent": not errors and len(removed) == len(self.resources)}
        self.save("cleanup.json", self.record["cleanup"])
        if errors:
            self.record["status"] = "failed_cleanup"

    def run(self) -> int:
        try:
            self.snapshot_sources()
            self.image_lock_proof()
            self.prepare_services()
            self.healthy_case()
            case = self.queued_case()
            self.duplicate_case(case)
            self.http_idempotence_case(case)
            self.broker_offline_case()
            for name in SOURCE_MODULES:
                assert sha256((self.source / "techresearch" / (name + ".py")).read_bytes()).hexdigest() == self.hashes[name]
            self.record["status"] = "passed_actual_l1_task_chain"
        except BaseException as exc:
            self.record["status"] = "blocked_precondition" if isinstance(exc, LiveCheckBlocked) else "failed"
            self.record["failure"] = {"stage": self.stage, "error_type": type(exc).__name__}
            if isinstance(exc, LiveCheckBlocked):
                self.record["failure"]["code"] = str(exc)
            if isinstance(exc, AssertionError):
                traceback = exc.__traceback__
                locations = []
                while traceback is not None:
                    if Path(traceback.tb_frame.f_code.co_filename).resolve() == Path(__file__).resolve():
                        locations.append({"function": traceback.tb_frame.f_code.co_name, "line": traceback.tb_lineno})
                    traceback = traceback.tb_next
                self.record["failure"]["assertion_locations"] = locations
        finally:
            self.collect_diagnostics()
            self.cleanup()
            self.record["finished_at"] = datetime.now(UTC).isoformat()
            self.save("acceptance.json", self.record)
            checksums = {str(path.relative_to(self.output)): sha256(path.read_bytes()).hexdigest()
                         for path in sorted(self.output.rglob("*")) if path.is_file() and path.name != "checksums.json"}
            self.save("checksums.json", checksums)
        print(json.dumps({"status": self.record["status"], "output": str(self.output),
                          "cleanup_verified": self.record["cleanup"]["all_owned_resources_absent"]}), flush=True)
        return 0 if self.record["status"] == "passed_actual_l1_task_chain" else 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute", action="store_true", help="Create only the owned resources and run real acceptance")
    parser.add_argument("--output", type=Path, help="Fresh output directory within this project's artifacts/support-agent/S6")
    parser.add_argument("--image", default=APP_IMAGE, help="Existing full immutable Linux application image ID")
    parser.add_argument("--broker-offline", action="store_true", help="Also stop owned Redis and verify503/unknown then same-ID retry")
    args = parser.parse_args()
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", args.image):
        parser.error("--image must be a full immutable sha256 image ID")
    proof = frozen_assertion_proof()
    if not args.execute:
        print(json.dumps({"status": "dry_run_no_resources_created", "assertions": proof,
                          "planned_resources": ["owned_network", "postgres_supportlab", "redis", "api", "downstream", "linux_prefork_worker"],
                          "image_id": args.image, "optional_broker_offline": args.broker_offline,
                          "required_execution": "--execute --output <fresh S6 artifact directory>"}, ensure_ascii=False, indent=2))
        return 0
    if args.output is None:
        parser.error("--execute requires a fresh --output directory")
    output = args.output.resolve()
    allowed = (PROJECT_ROOT / "artifacts/support-agent/S6").resolve()
    if output == allowed or not output.is_relative_to(allowed) or output.exists():
        parser.error("--output must be a new directory strictly within artifacts/support-agent/S6")
    output.mkdir(parents=True, exist_ok=False)
    try:
        driver = OwnedLabCheck(output, image_id=args.image, broker_offline=args.broker_offline)
    except Exception as exc:
        (output / "acceptance.json").write_text(json.dumps({"status": "blocked_precondition", "stage": "driver_initialization",
                                                          "error_type": type(exc).__name__, "resources_created": False}) + "\n", encoding="utf-8")
        print(json.dumps({"status": "blocked_precondition", "error_type": type(exc).__name__}), flush=True)
        return 1
    return driver.run()


if __name__ == "__main__":
    raise SystemExit(main())
