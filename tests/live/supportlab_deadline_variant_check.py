"""Actual same-task HTTP timeout, hard limit and computed partial-output profile."""

from __future__ import annotations

import argparse
import asyncio
import json
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path

from supportlab_variant_check import ROOT, VariantCheck

CASES = ("holdout-diag-08", "holdout-diag-10")


def assert_deadline_recovery(facts, package):
    original, query = facts["original"], facts["original_api_read"]
    assert original["status"] == "running" and original["result"] is None
    assert query["status"] == 200 and query["body"]["id"] == original["id"]
    assert query["body"]["status"] == "running" and query["body"]["result"] is None
    result = facts["original_celery_result"]
    assert result["task_id"] == original["id"] and result["state"] == "FAILURE" and result["error_type"] == "TimeLimitExceeded"
    assert len(facts["worker_computed_progress"]) == 1 and facts["worker_computed_progress"][0]["task_id"] == original["id"]
    new = facts["new_task"]
    assert new["task_id"] != original["id"] and new["http_body"]["id"] == new["task_id"] and new["http_body"]["status"] == "completed"
    dependency = next(o["result"] for o in package["observations"] if o["tool_name"] == "get_dependency_status")
    assert dependency["status"] == "ok" and dependency["reachable"] is True


class DeadlineCheck(VariantCheck):
    def __init__(self, output, *, image_id, case_ids=None):
        self.selected = CASES if case_ids is None else tuple(case_ids)
        super().__init__(output, image_id=image_id)
        self.record["selected_case_ids"] = list(self.selected)

    def celery_result(self, task_id):
        return self.exec_json("api", r'''
import json,sys
from celery import Celery
from techresearch.supportlab_config import SupportLabSettings
c=SupportLabSettings(); app=Celery('validation-backend-observer',broker=c.broker_url,backend=c.broker_url.rsplit('/',1)[0]+'/1',set_as_current=False,fixups=[])
try:
 r=app.AsyncResult(sys.argv[1]); print(json.dumps({'task_id':sys.argv[1],'state':r.state,'error_type':type(r.result).__name__,'backend_db':1}))
finally: app.close()
''', task_id)

    def worker_ready_and_proof(self):
        # The original L1 assertion intentionally permits only two mounts and
        # the default no-result-backend profile. Validate this distinct profile
        # explicitly; do not alter or filter the original inspection.
        runtime = self.wait("actual_deadline_prefork_worker_ready",
                            lambda: (r if (r := self.worker_runtime())["ready"] else None), seconds=30)
        inspection = self.inspect("worker")
        assert inspection["Image"] == self.image_id and runtime["platform"] == "linux"
        assert runtime["python_prefix"] == "/app/.venv" and runtime["worker_pool"] == "prefork"
        assert runtime["actual_worker_names"] == [self.worker_name] and len(runtime["actual_pool_processes"]) == 1
        assert runtime["module_hashes"] == {k: v for k, v in self.hashes.items() if k not in {"uv.lock", "pyproject.toml"}}
        assert runtime["image_uv_lock_sha256"] == self.hashes["uv.lock"]
        assert runtime["image_pyproject_sha256"] == self.hashes["pyproject.toml"]
        mounts = {m["Destination"]: m for m in inspection["Mounts"]}
        assert set(mounts) == {"/app/src", "/app/l1d-logs", "/app/deadline-worker.py"}
        assert all(mounts[k]["Type"] == "bind" for k in mounts)
        assert not mounts["/app/src"]["RW"] and not mounts["/app/deadline-worker.py"]["RW"] and mounts["/app/l1d-logs"]["RW"]
        assert inspection["Config"]["Cmd"] == ["python", "/app/deadline-worker.py"]
        profile = self.exec_json("worker", r'''
import json,hashlib
from pathlib import Path
from urllib.parse import urlsplit
from techresearch.supportlab_config import SupportLabSettings
from techresearch.supportlab_tasks import create_celery_app
c=SupportLabSettings(); app=create_celery_app(c)
try:
 actual=app.control.inspect(destination=[c.worker_name],timeout=2).conf()[c.worker_name]
 target=urlsplit(actual['result_backend']); broker=urlsplit(c.broker_url)
 print(json.dumps({'task_time_limit':actual['task_time_limit'],'store_errors_even_if_ignored':actual['task_store_errors_even_if_ignored'],
                   'result_backend_db':target.path,'same_broker_host':target.hostname==broker.hostname,
                   'helper_sha256':hashlib.sha256(Path('/app/deadline-worker.py').read_bytes()).hexdigest()}))
finally: app.close()
''')
        assert profile == {"task_time_limit": 4, "store_errors_even_if_ignored": True,
                           "result_backend_db": "/1", "same_broker_host": True,
                           "helper_sha256": self.record["deadline_worker_sha256"]}
        self.save("runtime-proof.json", {"observer_runtime": runtime, "effective_running_worker_profile": profile,
                                        "worker_inspect": inspection, "profile_differs_from_default_lab": True})
        return inspection

    def create_container(self, role):
        if role != "worker":
            return super().create_container(role)
        self.inspect("network")
        helper = Path(__file__).with_name("supportlab_deadline_worker.py")
        self.record["deadline_worker_sha256"] = sha256(helper.read_bytes()).hexdigest()
        environment = self.app_environment()
        arguments = ["container", "create", "--pull=never", "--name", self.hosts[role], "--restart=no",
                     "--network", self.resources["network"], *self.labels(role)]
        for name in environment:
            arguments.extend(("--env", name))
        arguments.extend(("--mount", "type=bind,source=" + str(self.source) + ",target=/app/src,readonly",
                          "--mount", "type=bind,source=" + str(self.logs_dir) + ",target=/app/l1d-logs",
                          "--mount", "type=bind,source=" + str(helper) + ",target=/app/deadline-worker.py,readonly",
                          self.image_id, "python", "/app/deadline-worker.py"))
        try:
            result = self.docker(*arguments, environment=environment)
            self.resources[role] = result.stdout.decode().strip()
            self.volumes[role] = []
            self.identities()
            self.save("identity/worker-created.json", self.inspect(role))
        except BaseException:
            if role not in self.resources:
                self.recover_created_identity(role, self.hosts[role])
            raise

    def deadline_case(self, case_id):
        from techresearch.supportlab_delay import DelayFile

        self.progress("actual_http_timeout_then_hard_limit_" + case_id)
        self.wait("queue_idle", self.queue_idle)
        started = datetime.now(UTC).isoformat()
        self.inspect("downstream")
        control = DelayFile(self.runtime_directory, self.owner)
        self.pg_execute("CREATE OR REPLACE FUNCTION public.validation_gate() RETURNS trigger LANGUAGE plpgsql AS $$ "
                        "BEGIN IF NEW.status='failed' THEN PERFORM pg_advisory_xact_lock(7921442); END IF; RETURN NEW; END $$")
        self.pg_execute("CREATE TRIGGER validation_gate BEFORE UPDATE ON public.supportlab_tasks FOR EACH ROW EXECUTE FUNCTION public.validation_gate()")
        self.inspect("postgres")
        lock = self.psycopg.connect(host="127.0.0.1", port=self.ports["postgres"], dbname="supportlab", user="supportlab",
                                   password=self.password, autocommit=True)
        lock.execute("SELECT pg_advisory_lock(7921442)")
        control.set(5000)
        try:
            task_id, _, _, admission = self.submit(case_id)
            self.wait("same_task_actual_http_timeout", lambda: any(r.get("task_id") == task_id and r["event"] == "downstream.request_timeout" for r in self.logs()))

            def hard_limit():
                self.inspect("worker")
                captured = self.docker("container", "logs", "--timestamps", self.resources["worker"])
                raw = captured.stdout + captured.stderr
                lines = self.safe(raw.decode("utf-8", errors="replace"))
                return lines if any(task_id in line and ("TimeLimit" in line or "time limit" in line) for line in lines.splitlines()) else None

            native = self.wait("real_prefork_hard_limit_for_same_task", hard_limit, seconds=20)
            result = self.celery_result(task_id)
            progress = self.pg_query("SELECT task_id, output, output_sha256, computed_at FROM public.validation_progress WHERE task_id=%s", (task_id,))
            row = self.pg_row(task_id=task_id)
            assert len(progress) == 1 and progress[0]["output_sha256"] == sha256(progress[0]["output"].encode()).hexdigest()
            assert row["status"] == "running" and row["result"] is None
            assert result["state"] == "FAILURE" and result["error_type"] == "TimeLimitExceeded"
            self.save("private-facts/" + case_id + ".json", {"admission": admission, "business_row": row,
                      "worker_computed_progress": progress, "celery_result": result, "native_worker_log": native,
                      "logs": self.logs(), "hard_limit_seconds": 4, "http_timeout_seconds": 2,
                      "partial_output_kind": "worker-computed input prefix; not an HTTP response or final business result"})
            asyncio.run(self.sample(case_id, [task_id], started))
        finally:
            self.inspect("downstream")
            control.set(0)
            lock.execute("SELECT pg_advisory_unlock(7921442)")
            lock.close()
            self.pg_execute("DROP TRIGGER validation_gate ON public.supportlab_tasks")
            self.pg_execute("DROP FUNCTION public.validation_gate()")
        original = self.pg_row(task_id=task_id)
        self.worker_ready_and_proof()
        recovered = self.new_completed_task(case_id + "-recovery")
        assert self.pg_row(task_id=task_id) == original
        response = self.client.get("/tasks/" + task_id)
        recovery = {"original": original, "new_task": recovered,
            "original_api_read": {"status": response.status_code, "body": response.json()},
            "original_celery_result": self.celery_result(task_id), "worker_computed_progress": progress,
            "does_not_claim_business_terminal_repair": True}
        self.save("private-facts/" + case_id + "-recovery.json", recovery)
        asyncio.run(self.sample(case_id + "-recovery", [task_id, recovered["task_id"]], started))
        package = json.loads((self.output / "public-packages" / (case_id + "-recovery") / "package.json").read_text(encoding="utf-8"))
        assert_deadline_recovery(recovery, package)

    def run(self):
        try:
            self.snapshot_sources()
            for name in ("supportlab_deadline_variant_check.py", "supportlab_deadline_worker.py", "supportlab_variant_check.py"):
                (self.output / "source" / name).write_bytes(Path(__file__).with_name(name).read_bytes())
            self.host_cli("prepare-delay", extra=("--delay-directory", str(self.runtime_directory)))
            self.image_lock_proof()
            # The worker cannot receive tasks before the normal API opens, but
            # its progress table must exist before our first submitted task.
            self.prepare_services()
            self.owner_id = str(__import__("uuid").UUID(self.owner))
            self.pg_execute("CREATE TABLE public.validation_progress (task_id text PRIMARY KEY, output text NOT NULL, "
                            "output_sha256 text NOT NULL, computed_at timestamptz NOT NULL DEFAULT clock_timestamp())")
            for case_id in self.selected:
                self.deadline_case(case_id)
            self.record["status"] = "passed_actual_deadline_variants"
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
        print(json.dumps({"status": self.record["status"], "packages": len(self.variant_index),
                          "cleanup": self.record.get("cleanup", {}).get("all_owned_resources_absent")}), flush=True)
        return 0 if self.record["status"] == "passed_actual_deadline_variants" else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--image")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--case-id", action="append", choices=CASES)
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
    return DeadlineCheck(path, image_id=args.image, case_ids=args.case_id).run()


if __name__ == "__main__":
    raise SystemExit(main())
