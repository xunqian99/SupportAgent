"""Actual single-window observation-package acceptance with frozen assertions.

Importing this module or using its default dry run creates no resources. Explicit
execution creates only a new owned Lab and calls its real read-only MCP tools;
package export runs on the host and does not call a model or the Agent database.
"""

from __future__ import annotations

import argparse
import ast
import asyncio
import json
import re
import time
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import supportlab_fault_delay_check as bound

PARENT_DRIVER_SHA256 = "300dac4f9867b05acc89f7a39f8c15e7961fdc3ec0877a0833528bf4aa0b53c2"
PROJECT_ROOT = Path(__file__).resolve().parents[2]
PACKAGE_SCHEMA = "support-observation-package-v1"
EXPORT_SCHEMA = "support-observation-export-v1"
TOOL_NAMES = frozenset({
    "get_service_health", "get_queue_status", "get_worker_status",
    "check_database_connection", "get_recent_logs", "get_dependency_status",
})
PACKAGE_FIELDS = frozenset({
    "schema_version", "package_id", "owner_id", "environment_id", "started_at",
    "finished_at", "task_ids", "observations", "fingerprint",
})
OBSERVATION_FIELDS = frozenset({
    "kind", "observation_id", "environment_id", "observed_at", "captured_at",
    "tool_name", "arguments", "result", "result_sha256",
})
PRIVATE_FIELDS = frozenset({
    "scenario", "fault_id", "oracle", "gold", "gold_answer", "controller",
    "control_root", "control_token", "manifest", "manifest_path", "binding",
    "binding_sha256", "delay_binding", "journal", "journal_path", "password",
    "token", "access_token", "api_key", "dashscope_api_key", "authorization",
    "database_url", "broker_url", "mcp_token", "supportlab_control_token",
    "client_instance_id", "session_instance_id", "mcp_container_id",
})
WORKER_LIFECYCLE = frozenset({
    "task.received", "task.started", "downstream.request_started",
    "downstream.request_completed", "result.write_started", "result.write_committed",
})
PURE_FUNCTIONS = (
    "_stamp", "_canonical", "_uuid", "_public_fields",
    "assert_package_matches_actual_sdk_calls", "assert_actual_sample_task",
    "assert_healthy_tools_and_sample_task_logs", "assert_task_and_times_belong_to_package",
    "assert_public_package_excludes_private_evidence", "assert_export_and_load_match_actual_package",
    "assert_observation_resources_and_volume_cleaned",
)
ASSERTION_FILE = PROJECT_ROOT / "artifacts/support-agent/S6/B07-L4a-live-assertions.py"
ASSERTION_SHA256 = "6f585c0f6ca22730210fe4944a0e859883f3f3bcf9aaebf1ebe0e19733406aa4"
PACKAGE_MODULE_PATH = "src/techresearch/support/observation_packages.py"


def _stamp(value: str) -> datetime:
    assert type(value) is str
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    assert parsed.tzinfo is not None and parsed.utcoffset() is not None
    return parsed


def _canonical(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def _uuid(value: str) -> str:
    assert type(value) is str and str(UUID(value)) == value
    return value


def _public_fields(value: Any) -> None:
    if isinstance(value, dict):
        assert all(type(key) is str for key in value)
        assert not {key.lower().replace("-", "_") for key in value} & PRIVATE_FIELDS
        for item in value.values():
            _public_fields(item)
    elif isinstance(value, list):
        for item in value:
            _public_fields(item)


def assert_package_matches_actual_sdk_calls(
    package: dict, calls: dict[str, dict], catalog: list[dict], *,
    owner_id: str, environment_id: str, mcp_container_id: str,
    secrets: list[str] | tuple[str, ...],
) -> None:
    """The future fixture must pass actual, retained SDK call receipts here."""
    l2 = bound.faults.l3a.l2
    l2.assert_mcp_catalog(catalog)
    assert set(package) == PACKAGE_FIELDS and package["schema_version"] == PACKAGE_SCHEMA
    _uuid(package["package_id"])
    assert package["owner_id"] == owner_id and package["environment_id"] == environment_id
    assert set(calls) == TOOL_NAMES and len(package["observations"]) == 6
    observations = package["observations"]
    assert [row["tool_name"] for row in observations] == list(calls)
    assert len({row["observation_id"] for row in observations}) == 6
    connections = set()
    for observation, (tool, call) in zip(observations, calls.items(), strict=True):
        l2.assert_observation_metadata(call, environment_id=environment_id, secrets=secrets)
        connections.add(l2._connection(call))
        assert call["tool"] == tool and call["mcp_container_id"] == mcp_container_id
        assert set(observation) == OBSERVATION_FIELDS and observation["kind"] == "tool"
        _uuid(observation["observation_id"])
        assert observation["environment_id"] == environment_id
        assert observation["arguments"]["environment_id"] == environment_id
        assert _canonical(observation["arguments"]) == _canonical(call["arguments"])
        assert _canonical(observation["result"]) == _canonical(call["result"])
        assert observation["result_sha256"] == sha256(_canonical(call["result"])).hexdigest()
        assert call["result"]["status"] == "ok"
        assert _stamp(observation["observed_at"]) == _stamp(call["result"]["observed_at"])
        assert _stamp(call["finished_at"]) <= _stamp(observation["captured_at"])
    assert len(connections) == 1
    fingerprint_input = {key: value for key, value in package.items() if key != "fingerprint"}
    assert package["fingerprint"] == sha256(_canonical(fingerprint_input)).hexdigest()


def assert_actual_sample_task(task: dict, *, worker_name: str) -> None:
    """HTTP and PG must describe the same newly submitted, completed task."""
    _uuid(task["task_id"])
    _uuid(task["request_id"])
    bound.faults.l3a.l2.l1.assert_successful_task(
        task["http_status"], task["http_body"], task["pg_row"], task["logs"],
        task_id=task["task_id"], request_id=task["request_id"], text=task["text"], worker_name=worker_name,
    )
    assert task["http_body"]["input_hash"] == sha256(task["text"].encode("utf-8")).hexdigest()
    assert task["pg_row"]["result"]["task_id"] == task["task_id"]


def assert_healthy_tools_and_sample_task_logs(
    calls: dict[str, dict], *, catalog: list[dict], environment_id: str, queue: str,
    task: dict, direct_queue_depth: int, readonly_catalog: dict, direct_logs: list[dict],
    dependency_http: dict, secrets: list[str] | tuple[str, ...],
) -> None:
    """Ordinary F00 requires real operational facts, including this task's logs."""
    bound.faults.l3a.l2.assert_actual_six_tools(
        calls, catalog=catalog, environment_id=environment_id, queue=queue,
        direct_queue_depth=direct_queue_depth, readonly_catalog=readonly_catalog,
        direct_logs=direct_logs, dependency_http=dependency_http, secrets=secrets,
    )
    logs = calls["get_recent_logs"]
    assert logs["arguments"]["service_id"] == "worker"
    assert _stamp(logs["arguments"]["since"]) <= _stamp(task["pg_row"]["accepted_at"])
    assert _stamp(logs["arguments"]["until"]) >= _stamp(task["pg_row"]["finished_at"])
    assert logs["result"]["truncated"] is False
    same_task = [row for row in logs["result"]["logs"] if row.get("task_id") == task["task_id"]]
    assert {row["event"] for row in same_task} == WORKER_LIFECYCLE
    assert len(same_task) == len(WORKER_LIFECYCLE)
    assert all(row["service"] == "worker" and row["worker_id"] == task["pg_row"]["worker_id"] for row in same_task)
    expected = [row for row in direct_logs if row["service"] == "worker" and row.get("task_id") == task["task_id"]]
    assert sorted(same_task, key=_canonical) == sorted(expected, key=_canonical)


def assert_task_and_times_belong_to_package(package: dict, task: dict) -> None:
    assert package["task_ids"] == [task["task_id"]]
    start, finish = _stamp(package["started_at"]), _stamp(package["finished_at"])
    assert 0 <= (finish - start).total_seconds() <= 3600
    assert start <= _stamp(task["pg_row"]["accepted_at"])
    assert _stamp(task["pg_row"]["finished_at"]) <= finish
    for observation in package["observations"]:
        assert start <= _stamp(observation["observed_at"]) <= _stamp(observation["captured_at"]) <= finish
        assert observation["environment_id"] == package["environment_id"]
        assert observation["arguments"]["environment_id"] == package["environment_id"]
        if observation["tool_name"] == "get_recent_logs":
            assert start <= _stamp(observation["arguments"]["since"]) <= _stamp(observation["arguments"]["until"]) <= finish


def assert_public_package_excludes_private_evidence(
    package: dict, package_bytes: bytes, manifest_bytes: bytes, *,
    secrets: list[str] | tuple[str, ...], private_markers: list[str] | tuple[str, ...],
) -> None:
    assert type(package_bytes) is bytes and type(manifest_bytes) is bytes
    assert len(secrets) >= 3 and all(type(value) is str and len(value) >= 16 for value in secrets)
    assert private_markers and all(type(value) is str and value for value in private_markers)
    _public_fields(package)
    raw = package_bytes + manifest_bytes + _canonical(package)
    for value in (*secrets, *private_markers):
        assert value.encode("utf-8") not in raw
    assert _canonical(json.loads(package_bytes)) == _canonical(package)


def assert_export_and_load_match_actual_package(
    package: dict, loaded: dict, package_bytes: bytes, manifest_bytes: bytes, *, directory_entries: list[str],
) -> None:
    assert set(directory_entries) == {"package.json", "manifest.json"} and len(directory_entries) == 2
    assert 0 < len(package_bytes) <= 2 * 1024 * 1024 and 0 < len(manifest_bytes) <= 4096
    assert _canonical(loaded) == _canonical(package) == _canonical(json.loads(package_bytes))
    manifest = json.loads(manifest_bytes)
    assert set(manifest) == {"schema_version", "package_id", "package_sha256", "byte_size"}
    assert manifest["schema_version"] == EXPORT_SCHEMA and manifest["package_id"] == package["package_id"]
    assert manifest["package_sha256"] == sha256(package_bytes).hexdigest()
    assert type(manifest["byte_size"]) is int and manifest["byte_size"] == len(package_bytes)


def assert_observation_resources_and_volume_cleaned(
    cleanup: dict, resources: dict, *, postgres_volume_id: str,
) -> None:
    bound.assert_delay_resources_and_volume_cleaned(cleanup, resources, postgres_volume_id=postgres_volume_id)


def prepared_proof() -> dict:
    parent = Path(bound.__file__).resolve()
    assert sha256(parent.read_bytes()).hexdigest() == PARENT_DRIVER_SHA256
    raw = ASSERTION_FILE.read_bytes()
    assert sha256(raw).hexdigest() == ASSERTION_SHA256
    original = ast.parse(raw)
    current = ast.parse(Path(__file__).read_text(encoding="utf-8"))
    old_nodes = {node.name: node for node in original.body if isinstance(node, ast.FunctionDef)}
    new_nodes = {node.name: node for node in current.body if isinstance(node, ast.FunctionDef)}
    assert set(PURE_FUNCTIONS) <= old_nodes.keys() and set(PURE_FUNCTIONS) <= new_nodes.keys()
    hashes = {}
    for name in PURE_FUNCTIONS:
        old_ast = ast.dump(old_nodes[name], include_attributes=False)
        assert ast.dump(new_nodes[name], include_attributes=False) == old_ast
        hashes[name] = sha256(old_ast.encode()).hexdigest()
    old_constants = {ast.dump(node, include_attributes=False) for node in original.body if isinstance(node, ast.Assign)}
    new_constants = {ast.dump(node, include_attributes=False) for node in current.body if isinstance(node, ast.Assign)}
    assert old_constants <= new_constants
    return {
        "status": "frozen_asts_and_constants_unchanged", "snapshot_sha256": ASSERTION_SHA256,
        "parent_driver_sha256": PARENT_DRIVER_SHA256,
        "parent_assertions": bound.prepared_proof(),
        "function_ast_sha256": hashes,
        "assertion_functions": 7, "helper_functions": 4,
        "fixture_implemented": True, "assertions_frozen": True,
    }


class ObservationPackageCheck(bound.BoundDelayCheck):
    def __init__(self, output: Path, *, image_id: str):
        super().__init__(output, image_id=image_id)
        self.package_module_hash = sha256((PROJECT_ROOT / PACKAGE_MODULE_PATH).read_bytes()).hexdigest()
        self.package_driver_hash = sha256(Path(__file__).read_bytes()).hexdigest()
        self.public_directory = output / "public-package"
        self.owner_id = str(UUID(self.owner))
        self.record.update(
            stage_scope="B07-L4a_actual_single_healthy_observation_package",
            quality_scope="real SDK observation package and task correlation; no Agent diagnosis or model quality claim",
            actual_package_export_checked=False,
            host_package_module_sha256=self.package_module_hash,
            driver_sha256=self.package_driver_hash,
            image_scope="existing immutable Lab runtime with current lock/source proof; observation package module runs on host",
        )

    def progress(self, stage: str) -> None:
        self.stage = stage
        with (self.output / "progress.jsonl").open("a", encoding="utf-8") as stream:
            stream.write(json.dumps({"observed_at": datetime.now(UTC).isoformat(), "stage": stage}) + "\n")
        print("L4a stage: " + stage, flush=True)

    def snapshot_sources(self) -> None:
        super().snapshot_sources()
        self.save("l4a-assertion-proof.json", prepared_proof())
        self.save("l4a-source-hashes.json", {
            "host_package_module": self.package_module_hash, "driver": self.package_driver_hash,
        })
        target = self.output / "source/l4a" / PACKAGE_MODULE_PATH
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes((PROJECT_ROOT / PACKAGE_MODULE_PATH).read_bytes())
        assert sha256(target.read_bytes()).hexdigest() == self.package_module_hash
        (self.output / "source/driver-l4a.py").write_bytes(Path(__file__).read_bytes())
        (self.output / "source/assertions-l4a-first.py").write_bytes(ASSERTION_FILE.read_bytes())

    def direct_observation_facts(self) -> dict:
        started = time.monotonic()
        with self.httpx.Client(timeout=2, trust_env=False) as direct:
            response = direct.get("http://127.0.0.1:" + str(self.ports["downstream"]) + "/probe")
        dependency_http = {
            "status_code": response.status_code, "body": response.json(),
            "elapsed_ms": (time.monotonic() - started) * 1000,
        }
        return {
            "direct_queue_depth": self.redis.llen(self.queue),
            "readonly_catalog": self.probe_role_catalog(),
            "direct_logs": self.logs(), "dependency_http": dependency_http,
        }

    async def collect_and_export_package(self) -> None:
        from techresearch.support import observation_packages

        assert Path(observation_packages.__file__).resolve() == (PROJECT_ROOT / PACKAGE_MODULE_PATH).resolve()
        assert sha256(Path(observation_packages.__file__).read_bytes()).hexdigest() == self.package_module_hash
        self.progress("new_actual_task_inside_the_package_sampling_window")
        started_at = datetime.now(UTC).isoformat()
        task = self.new_completed_task("l4a-sample")
        assert_actual_sample_task(task, worker_name=self.worker_name)
        self.save("private-facts/sample-task.json", task)
        until = datetime.now(UTC).isoformat()
        arguments = {
            "get_service_health": {"environment_id": self.environment_id, "service_id": "api"},
            "get_queue_status": {"environment_id": self.environment_id, "queue_name": self.queue},
            "get_worker_status": {"environment_id": self.environment_id},
            "check_database_connection": {"environment_id": self.environment_id},
            "get_recent_logs": {
                "environment_id": self.environment_id, "service_id": "worker",
                "since": started_at, "until": until, "limit": 50,
            },
            "get_dependency_status": {"environment_id": self.environment_id, "dependency_id": "downstream"},
        }
        try:
            self.progress("real_mcp_sdk_catalog_and_six_observations_for_the_sample_task")
            client = await self.connect_mcp()
            assert client.session is not None
            listed = await client.session.list_tools()
            catalog = [{"name": tool.name, "inputSchema": tool.inputSchema} for tool in listed.tools]
            self.save("private-facts/actual-mcp-catalog.json", catalog)
            calls, observations = {}, []
            for tool, values in arguments.items():
                call = await self.observation(client, tool, values)
                calls[tool] = call
                observations.append({
                    "kind": "tool", "observation_id": str(uuid4()), "tool_name": tool,
                    "arguments": values, "result": call["result"],
                    "observed_at": call["result"]["observed_at"],
                    "captured_at": datetime.now(UTC).isoformat(), "environment_id": self.environment_id,
                })
            direct_facts = self.direct_observation_facts()
            assert_healthy_tools_and_sample_task_logs(
                calls, catalog=catalog, environment_id=self.environment_id, queue=self.queue,
                task=task, secrets=self.secret_values, **direct_facts,
            )
            self.save("private-facts/six-tool-correlations.json", {
                "calls": calls, "direct_facts": direct_facts, "sample_task_id": task["task_id"],
                "mcp_container_id": self.resources["mcp"],
            })
            finished_at = datetime.now(UTC).isoformat()
            package = observation_packages.build_observation_package(
                owner_id=self.owner_id, environment_id=self.environment_id,
                started_at=started_at, finished_at=finished_at,
                task_ids=[task["task_id"]], observations=observations,
            )
            validated = observation_packages.validate_observation_package(
                package, owner_id=self.owner_id, environment_id=self.environment_id,
            )
            assert _canonical(validated) == _canonical(package)
            assert_package_matches_actual_sdk_calls(
                package, calls, catalog, owner_id=self.owner_id, environment_id=self.environment_id,
                mcp_container_id=self.resources["mcp"], secrets=self.secret_values,
            )
            assert_task_and_times_belong_to_package(package, task)
            self.progress("product_package_export_and_offline_reload")
            destination = observation_packages.export_observation_package(
                package, self.public_directory, owner_id=self.owner_id, environment_id=self.environment_id,
            )
            assert Path(destination).resolve() == self.public_directory.resolve()
            loaded = observation_packages.load_observation_package(
                self.public_directory, owner_id=self.owner_id, environment_id=self.environment_id,
            )
            package_bytes = (self.public_directory / "package.json").read_bytes()
            manifest_bytes = (self.public_directory / "manifest.json").read_bytes()
            assert_export_and_load_match_actual_package(
                package, loaded, package_bytes, manifest_bytes,
                directory_entries=[path.name for path in self.public_directory.iterdir()],
            )
            assert_public_package_excludes_private_evidence(
                package, package_bytes, manifest_bytes, secrets=self.secret_values,
                private_markers=[
                    str(self.control_root), str(self.runtime_directory), self.binding_hash,
                    *self.resources.values(),
                ],
            )
            self.record["actual_package_export_checked"] = True
            self.record["cases"]["single_window_real_sdk_package"] = {
                "passed": True, "package_id": package["package_id"],
                "package_fingerprint": package["fingerprint"], "observation_count": 6,
                "sample_task_id": task["task_id"], "started_at": started_at, "finished_at": finished_at,
                "public_directory": "public-package", "actual_sdk_results_preserved": True,
                "human_review_signed": False, "candidate_binding_changed": False,
            }
            self.save("private-facts/package-export-correlation.json", {
                "package_id": package["package_id"], "task_id": task["task_id"],
                "package_sha256": sha256(package_bytes).hexdigest(),
                "manifest_sha256": sha256(manifest_bytes).hexdigest(),
                "host_package_module_sha256": self.package_module_hash,
                "mcp_container_id": self.resources["mcp"], "real_mcp_transport": True,
            })
        finally:
            for client, http_client in reversed(self.retained_clients):
                try:
                    await client.aclose()
                finally:
                    await http_client.aclose()

    def run(self) -> int:
        try:
            self.snapshot_sources()
            self.source_proof("initial")
            self.progress("private_prepare_delay_before_creating_any_lab_service")
            prepared = self.host_cli("prepare-delay", extra=("--delay-directory", str(self.runtime_directory)))
            assert prepared["stdout_json"] == {
                "schema_version": "supportlab-delay-preparation-v1", "instance_id": self.owner,
                "delay_ms": 0, "created": True,
            }
            assert self.actual_delay_ms() == 0 and not self.resources and not self.control_root.exists()
            self.image_lock_proof()
            self.prepare_services()
            self.register_and_bind()
            assert self.actual_delay_ms() == 0
            asyncio.run(self.collect_and_export_package())
            self.mcp_runtime_proof("final")
            self.source_proof("final")
            assert sha256((PROJECT_ROOT / PACKAGE_MODULE_PATH).read_bytes()).hexdigest() == self.package_module_hash
            assert sha256(Path(__file__).read_bytes()).hexdigest() == self.package_driver_hash
            self.record["status"] = "passed_actual_single_healthy_observation_package"
        except BaseException as exc:
            blocked = isinstance(exc, bound.faults.l3a.l2.l1.LiveCheckBlocked)
            self.record["status"] = "blocked_precondition" if blocked else "failed"
            self.record["failure"] = {"stage": self.stage, "error_type": type(exc).__name__}
            if blocked:
                self.record["failure"]["code"] = str(exc)
            if hasattr(exc, "code") and re.fullmatch(r"[a-z][a-z0-9_]{0,99}", str(exc.code)):
                self.record["failure"]["code"] = exc.code
            trace, locations = exc.__traceback__, []
            while trace is not None:
                path = Path(trace.tb_frame.f_code.co_filename).resolve()
                if path in {Path(__file__).resolve(), (PROJECT_ROOT / PACKAGE_MODULE_PATH).resolve()}:
                    locations.append({"file": path.name, "function": trace.tb_frame.f_code.co_name, "line": trace.tb_lineno})
                trace = trace.tb_next
            self.record["failure"]["locations"] = locations
        finally:
            self.collect_diagnostics()
            self.cleanup()
            if self.record["status"] == "passed_actual_single_healthy_observation_package":
                try:
                    assert_observation_resources_and_volume_cleaned(
                        self.record["cleanup"], self.resources, postgres_volume_id=self.volumes["postgres"][0],
                    )
                except (AssertionError, KeyError, IndexError) as exc:
                    self.record["status"] = "failed_cleanup"
                    self.record["cleanup_assertion_error"] = type(exc).__name__
            self.record["finished_at"] = datetime.now(UTC).isoformat()
            self.save("acceptance.json", self.record)
            self.save("checksums.json", {
                path.relative_to(self.output).as_posix(): sha256(path.read_bytes()).hexdigest()
                for path in sorted(self.output.rglob("*")) if path.is_file() and path.name != "checksums.json"
            })
        print(json.dumps({
            "status": self.record["status"], "output": str(self.output),
            "cleanup": self.record["cleanup"]["all_owned_resources_absent"],
        }), flush=True)
        return 0 if self.record["status"] == "passed_actual_single_healthy_observation_package" else 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--image", help="Explicit complete immutable Linux app image identity")
    arguments = parser.parse_args()
    if arguments.image is not None and re.fullmatch(r"sha256:[0-9a-f]{64}", arguments.image) is None:
        parser.error("--image must be a complete immutable sha256 identity")
    proof = prepared_proof()
    if not arguments.execute:
        print(json.dumps({
            "status": "dry_run_no_resources_created", "assertions": proof,
            "planned_tools": sorted(TOOL_NAMES), "planned_package_schema": PACKAGE_SCHEMA,
            "planned_image": arguments.image, "actual_mcp_checked": False,
            "actual_package_export_checked": False, "actual_model_calls": False,
        }))
        return 0
    if arguments.image is None or arguments.output is None:
        parser.error("--execute requires explicit --image and fresh S6 --output")
    allowed = (PROJECT_ROOT / "artifacts/support-agent/S6").resolve()
    output = arguments.output.resolve()
    if output == allowed or not output.is_relative_to(allowed) or output.exists():
        parser.error("--output must be fresh and strictly inside S6")
    output.mkdir(parents=True, exist_ok=False)
    try:
        driver = ObservationPackageCheck(output, image_id=arguments.image)
    except Exception as exc:
        (output / "acceptance.json").write_text(json.dumps({
            "status": "blocked_precondition", "stage": "initialization",
            "error_type": type(exc).__name__, "resources_created": False,
        }) + "\n", encoding="utf-8")
        return 1
    return driver.run()


if __name__ == "__main__":
    raise SystemExit(main())
