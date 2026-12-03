"""Opt-in real Lab variants. Supplementary records are not MCP tool results.

No Agent/model or original database is used. Only the newly owned Lab can be
disconnected, paused, gated or queried. Each case retains a distinct task ID.
"""

from __future__ import annotations

import argparse
import asyncio
import json
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

from supportlab_fault_delay_check import BoundDelayCheck

ROOT = Path(__file__).resolve().parents[2]


def sampling_plan(queue, since, until):
    return [("get_service_health", {"service_id": "api"}), ("get_queue_status", {"queue_name": queue}),
            ("get_worker_status", {}), ("check_database_connection", {}),
            ("get_recent_logs", {"service_id": "api", "since": since, "until": until, "limit": 200}),
            ("get_recent_logs", {"service_id": "worker", "since": since, "until": until, "limit": 200}),
            ("get_dependency_status", {"dependency_id": "downstream"})]


def assert_split_broker(case):
    assert case["api_ping"] is True
    assert case["worker_probe"]["connected"] is False
    assert case["admission"]["status"] == 202
    assert case["task"]["publication_state"] == "published" and case["task"]["status"] == "accepted"
    assert case["task"]["id"] == case["task_id"] and case["queue_depth"] >= 1
    assert case["worker_network_detached"] is True


def assert_write_failure(case):
    task_id = case["task_id"]
    rows = [r for r in case["logs"] if r.get("task_id") == task_id and r["service"] == "worker"]
    events = {r["event"]: r for r in rows}
    assert {"task.started", "downstream.request_completed", "result.write_started", "result.write_error"} <= events.keys()
    assert "result.write_committed" not in events
    assert events["downstream.request_completed"]["observed_at"] < events["result.write_error"]["observed_at"]
    assert case["api_read"]["status"] == 200 and case["api_read"]["body"]["id"] == task_id
    assert case["api_read"]["body"]["status"] == "running" and case["api_read"]["body"]["result"] is None
    assert case["blocked_backend"]["client_addr"] == case["worker_address"]
    assert case["worker_pg_probe"]["connected"] is False
    assert case["api_pg_probe"]["connected"] is True


class VariantCheck(BoundDelayCheck):
    def __init__(self, output, *, image_id):
        super().__init__(output, image_id=image_id)
        self.record.update(stage_scope="actual_distinct_lab_variants", formal_quality_evaluation=False,
                           human_review_performed=False, supplementary_records_are_mcp=False)
        self.variant_index = []

    def exec_json(self, role, program, *arguments):
        self.inspect(role)
        result = self.docker("container", "exec", self.resources[role], "python", "-c", program, *arguments, check=False)
        if result.returncode:
            # Preserve an actionable diagnostic without publishing credentials
            # or pretending an exec/import failure was a connection sample.
            tail = (result.stdout + result.stderr).decode("utf-8", errors="replace")[-2500:]
            for secret in self.secret_values:
                if secret:
                    tail = tail.replace(secret, "[redacted]")
            number = len(self.record.setdefault("native_exec_failures", [])) + 1
            failure = {"service": role, "returncode": result.returncode, "stderr_sha256": sha256(result.stderr).hexdigest(),
                       "diagnostic_tail": tail}
            self.record["native_exec_failures"].append({k: v for k, v in failure.items() if k != "diagnostic_tail"})
            self.save(f"private-facts/native-exec-failed-{number}.json", failure)
            raise RuntimeError("actual_service_exec_failed")
        return json.loads(result.stdout)

    def endpoint_probe(self, role, target):
        return self.exec_json(role, r'''
import json,time
from sqlalchemy import text
from sqlalchemy.engine import make_url
from urllib.parse import urlsplit
from techresearch.supportlab_config import SupportLabSettings
from techresearch.supportlab_storage import make_lab_sessions
from redis import Redis
from redis.backoff import NoBackoff
from redis.retry import Retry
import sys
c=SupportLabSettings(); start=time.monotonic(); error=None; connected=False; actual_account=None; actual_database=None
url=urlsplit(c.broker_url) if sys.argv[1]=='broker' else make_url(c.database_url)
target=({'host':url.hostname,'port':url.port or 6379,'logical_database':url.path.lstrip('/')} if sys.argv[1]=='broker'
        else {'host':url.host,'port':url.port or 5432,'database':url.database,'account':url.username})
try:
 if sys.argv[1]=='broker':
  client=Redis.from_url(c.broker_url,socket_connect_timeout=1,socket_timeout=1,retry=Retry(NoBackoff(),0))
  try: connected=client.ping() is True
  finally: client.close()
 else:
  sessions=make_lab_sessions(c)
  try:
   with sessions() as session:
    connected=session.scalar(text('SELECT 1'))==1
    actual_account=session.scalar(text('SELECT current_user')); actual_database=session.scalar(text('SELECT current_database()'))
  finally: sessions.kw['bind'].dispose()
except Exception as exc: error=type(exc).__name__
print(json.dumps({'connected':connected,'error_type':error,'elapsed_ms':round((time.monotonic()-start)*1000),
                  'target_kind':sys.argv[1],'registered_target':target,'actual_account':actual_account,'actual_database':actual_database,
                  'configuration_origin':'SupportLabSettings in this actual service container',
                  'sampled_at':__import__('datetime').datetime.now(__import__('datetime').UTC).isoformat()}))
''', target)

    def submit(self, label):
        request_id, text = str(uuid4()), "真实独立变体 " + label + " Straße 中文"
        response = self.client.post("/tasks", json={"request_id": request_id, "text": text})
        assert response.status_code == 202
        return response.json()["id"], request_id, text, {"status": response.status_code, "body": response.json()}

    async def sample(self, case_id, task_ids, started):
        client = await self.connect_mcp()
        try:
            return await self.sample_connected(client, case_id, task_ids, started)
        finally:
            linked = self.retained_clients[-1][1]
            try:
                await client.aclose()
            finally:
                await linked.aclose()

    async def sample_connected(self, client, case_id, task_ids, started):
        from techresearch.support.diagnostic_contracts import TOOL_ARGUMENTS
        from techresearch.support.diagnostic_mcp import DiagnosticError
        from techresearch.support.observation_packages import (
            build_observation_package,
            export_observation_package,
        )

        since, until = started, datetime.now(UTC).isoformat()
        plans = sampling_plan(self.queue, since, until)
        rows, calls = [], []
        for name, args in plans:
            arguments = {"environment_id": self.environment_id, **args}
            # Invalid driver arguments are a fixture failure, never an
            # unavailable dependency observation or an expected MCP error.
            TOOL_ARGUMENTS[name].model_validate_json(json.dumps(arguments))
            try:
                call = await self.observation(client, name, arguments)
            except DiagnosticError as exc:
                if exc.code != "mcp_tool_error":
                    raise
                calls.append({"tool": name, "arguments": arguments, "status": "actual_mcp_error",
                              "error_code": exc.code, "captured_at": datetime.now(UTC).isoformat()})
                continue
            calls.append(call)
            rows.append({"kind": "tool", "observation_id": str(uuid4()), "environment_id": self.environment_id,
                         "tool_name": name, "arguments": call["arguments"], "result": call["result"],
                         "observed_at": call["result"]["observed_at"], "captured_at": datetime.now(UTC).isoformat()})
        # Earlier tasks in the same time window are real and must be declared,
        # never filtered out of the retained MCP result.
        related = set(task_ids)
        for row in rows:
            for entry in row["result"].get("logs", []):
                if entry.get("task_id"):
                    related.add(entry["task_id"])
        package = build_observation_package(owner_id=self.owner_id, environment_id=self.environment_id,
            started_at=started, finished_at=datetime.now(UTC).isoformat(), observations=rows, task_ids=sorted(related))
        destination = self.output / "public-packages" / case_id
        export_observation_package(package, destination, owner_id=self.owner_id, environment_id=self.environment_id)
        self.save("private-facts/" + case_id + "-sdk.json", calls)
        self.variant_index.append({"case_id": case_id, "task_ids": task_ids,
                                   "package_id": package["package_id"], "path": str(destination.relative_to(self.output))})
        self.save("variant-index.json", self.variant_index)

    def pg_execute(self, query, arguments=()):
        self.inspect("postgres")
        from psycopg.rows import dict_row

        assert self.ports["postgres"] != 15434
        with self.psycopg.connect(host="127.0.0.1", port=self.ports["postgres"], dbname="supportlab", user="supportlab",
                                  password=self.password, row_factory=dict_row, connect_timeout=3) as connection:
            cursor = connection.execute(query, arguments)
            return list(cursor.fetchall()) if cursor.description else []

    def split_broker(self):
        self.progress("real_worker_network_detachment_api_broker_still_available")
        self.wait("queue_idle", self.queue_idle)
        started = datetime.now(UTC).isoformat()
        self.inspect("network")
        before = self.inspect("worker")
        old_address = next(iter(before["NetworkSettings"]["Networks"].values()))["IPAddress"]
        self.docker("network", "disconnect", self.resources["network"], self.resources["worker"])
        try:
            detached = self.inspect("worker")
            assert self.resources["network"] not in {v["NetworkID"] for v in detached["NetworkSettings"]["Networks"].values()}
            # Docker detachment may leave an established broker socket briefly
            # alive. Close only clients from the verified worker's former IP.
            self.inspect("redis")
            killed = []
            for client in self.redis.client_list():
                if client["addr"].rsplit(":", 1)[0] == old_address:
                    killed.append(client["id"])
                    self.redis.client_kill_filter(_id=client["id"])
            task_id, request_id, text, admission = self.submit("dev-diag-10")
            api_probe = self.endpoint_probe("api", "broker")
            case = {"task_id": task_id, "admission": admission, "api_ping": api_probe["connected"], "api_broker_probe": api_probe,
                    "worker_probe": self.endpoint_probe("worker", "broker"), "task": self.pg_row(task_id=task_id),
                    "queue_depth": self.redis.llen(self.queue), "worker_network_detached": True}
            self.save("private-facts/dev-diag-10.json", {**case, "worker_before": before, "worker_detached": detached,
                                                       "closed_worker_broker_client_ids": killed})
            assert_split_broker(case)
            asyncio.run(self.sample("dev-diag-10", [task_id], started))
        finally:
            self.inspect("network")
            self.inspect("worker")
            self.docker("network", "connect", "--alias", self.hosts["worker"], self.resources["network"], self.resources["worker"])
            self.control("worker", "stop")
            self.control("worker", "start")
            self.worker_ready_and_proof()
        completed = self.completed(task_id, request_id, text)
        self.save("private-facts/dev-diag-10-recovery.json", completed)

    def write_failure(self, case_id):
        self.progress("real_worker_terminal_write_blocked_then_connection_rejected_" + case_id)
        self.wait("queue_idle", self.queue_idle)
        started = datetime.now(UTC).isoformat()
        worker = self.inspect("worker")
        address = next(iter(worker["NetworkSettings"]["Networks"].values()))["IPAddress"]
        assert __import__("ipaddress").ip_address(address).version == 4
        self.pg_execute("CREATE OR REPLACE FUNCTION public.validation_gate() RETURNS trigger LANGUAGE plpgsql AS $$ "
                      "BEGIN IF NEW.status IN ('completed','failed') THEN PERFORM pg_advisory_xact_lock(7921441); END IF; RETURN NEW; END $$")
        self.pg_execute("CREATE TRIGGER validation_gate BEFORE UPDATE ON public.supportlab_tasks FOR EACH ROW EXECUTE FUNCTION public.validation_gate()")
        lock = self.psycopg.connect(host="127.0.0.1", port=self.ports["postgres"], dbname="supportlab", user="supportlab",
                                   password=self.password, autocommit=True)
        lock.execute("SELECT pg_advisory_lock(7921441)")
        pg = self.resources["postgres"]
        self.inspect("postgres")
        original_hba = self.docker("container", "exec", pg, "sh", "-c", 'cat "$PGDATA/pg_hba.conf"').stdout
        try:
            task_id, _, _, admission = self.submit(case_id)

            def blocked():
                rows = self.pg_query("SELECT pid, host(client_addr) AS client_addr, wait_event_type, wait_event FROM pg_stat_activity "
                                     "WHERE datname='supportlab' AND client_addr=%s::inet AND wait_event='advisory'", (address,))
                return rows[0] if rows else None

            backend = self.wait("worker_waiting_in_actual_terminal_write", blocked)
            # The exact worker IP is rejected; API and MCP keep their own paths.
            encoded = __import__("base64").b64encode(b"host supportlab supportlab " + address.encode() + b"/32 reject\n" + original_hba).decode()
            self.inspect("postgres")
            self.docker("container", "exec", pg, "sh", "-c", 'echo "$1" | base64 -d > "$PGDATA/pg_hba.conf"', "sh", encoded)
            self.pg_query("SELECT pg_reload_conf()")
            self.pg_query("SELECT pg_terminate_backend(%s)", (backend["pid"],))
            self.wait("actual_result_write_error", lambda: any(r.get("task_id") == task_id and r["event"] == "result.write_error" for r in self.logs()))
            response = self.client.get("/tasks/" + task_id)
            case = {"task_id": task_id, "admission": admission, "blocked_backend": backend, "worker_address": address,
                    "api_read": {"status": response.status_code, "body": response.json()}, "logs": self.logs(),
                    "api_pg_probe": self.endpoint_probe("api", "database"), "worker_pg_probe": self.endpoint_probe("worker", "database")}
            self.save("private-facts/" + case_id + ".json", case)
            assert_write_failure(case)
            asyncio.run(self.sample(case_id, [task_id], started))
        finally:
            self.inspect("postgres")
            encoded = __import__("base64").b64encode(original_hba).decode()
            self.docker("container", "exec", pg, "sh", "-c", 'echo "$1" | base64 -d > "$PGDATA/pg_hba.conf"', "sh", encoded)
            self.pg_query("SELECT pg_reload_conf()")
            lock.execute("SELECT pg_advisory_unlock(7921441)")
            lock.close()
            self.pg_execute("DROP TRIGGER validation_gate ON public.supportlab_tasks")
            self.pg_execute("DROP FUNCTION public.validation_gate()")
        unchanged = self.pg_row(task_id=task_id)
        assert unchanged["status"] == "running" and unchanged["result"] is None
        recovered = self.new_completed_task(case_id + "-recovery")
        recovery = {"original": unchanged, "new_task": recovered}
        if case_id == "holdout-diag-04":
            response = self.client.get("/tasks/" + task_id)
            assert response.status_code == 200 and response.json()["id"] == task_id
            recovery.update(original_api_read={"status": response.status_code, "body": response.json()},
                api_pg_probe=self.endpoint_probe("api", "database"), worker_pg_probe=self.endpoint_probe("worker", "database"))
            assert recovery["api_pg_probe"]["connected"] and recovery["worker_pg_probe"]["connected"]
        self.save("private-facts/" + case_id + "-recovery.json", recovery)
        if case_id == "holdout-diag-04":
            asyncio.run(self.sample(case_id + "-recovery", [task_id, recovered["task_id"]], started))

    def run(self):
        try:
            self.snapshot_sources()
            self.host_cli("prepare-delay", extra=("--delay-directory", str(self.runtime_directory)))
            self.image_lock_proof()
            self.prepare_services()
            self.mcp_ready()
            self.owner_id = str(__import__("uuid").UUID(self.owner))
            self.split_broker()
            for case_id in ("holdout-diag-01", "holdout-diag-03", "holdout-diag-05"):
                self.write_failure(case_id)
            self.record["status"] = "passed_actual_first_four_variants"
        except BaseException as exc:
            import traceback

            self.record.update(status="failed", failure={"type": type(exc).__name__, "stage": self.stage,
                               "locations": [{"function": f.name, "line": f.lineno} for f in traceback.extract_tb(exc.__traceback__)][-6:]})
        finally:
            self.collect_diagnostics()
            self.cleanup()
            self.save("acceptance.json", self.record)
            self.save("checksums.json", {str(p.relative_to(self.output)): sha256(p.read_bytes()).hexdigest()
                                         for p in self.output.rglob("*") if p.is_file() and p.name != "checksums.json"})
        print(json.dumps({"status": self.record["status"], "variants": len(self.variant_index),
                          "cleanup": self.record.get("cleanup", {}).get("all_owned_resources_absent")}), flush=True)
        return 0 if self.record["status"] == "passed_actual_first_four_variants" else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--image")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if not args.execute:
        print(json.dumps({"status": "dry_run", "resources_created": False, "actual_model_calls": False}))
        return 0
    if not args.image or not __import__("re").fullmatch(r"sha256:[a-f0-9]{64}", args.image):
        parser.error("immutable --image required")
    path = args.output.resolve() if args.output else None
    if path is None or path.parent != (ROOT / "artifacts/support-agent/S6").resolve() or path.exists():
        parser.error("fresh direct S6 --output required")
    path.mkdir()
    return VariantCheck(path, image_id=args.image).run()


if __name__ == "__main__":
    raise SystemExit(main())
