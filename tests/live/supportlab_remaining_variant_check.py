"""Collect distinct tasks for the remaining basic 60-question diagnosis cases.

These are real SDK observations and controller witnesses, without a model or
human signature. Deadline/partial-output and two-stage TCP timeout cases are
separate profiles and are not marked covered by this driver.
"""

from __future__ import annotations

import argparse
import asyncio
import json
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

from supportlab_variant_check import ROOT, VariantCheck

NORMAL = [f"dev-diag-{n:02}" for n in range(1, 5)]
QUEUED = [f"dev-diag-{n:02}" for n in range(5, 9)]
DOWNSTREAM = ["holdout-diag-07", "holdout-diag-09", "holdout-diag-11", "holdout-diag-12"]
BASIC_CASES = NORMAL + QUEUED + ["dev-diag-09", "dev-diag-11", "holdout-diag-02", "holdout-diag-04", "holdout-diag-06"] + DOWNSTREAM
CRITICAL_CASES = ["dev-diag-10", "holdout-diag-01", "holdout-diag-03", "holdout-diag-05"]
ALL_CASES = BASIC_CASES + CRITICAL_CASES


def assert_queue_growth(packages, queued_task_ids, actual_envelopes):
    assert len(packages) >= 3 and len({p["environment_id"] for p in packages}) == 1
    samples = [next(o for o in p["observations"] if o["tool_name"] == "get_queue_status") for p in packages]
    assert all(o["result"]["status"] == "ok" and o["result"]["reachable"] is True for o in samples)
    assert len({o["result"]["queue"] for o in samples}) == 1
    times = [datetime.fromisoformat(o["captured_at"].replace("Z", "+00:00")) for o in samples]
    depths = [o["result"]["depth"] for o in samples]
    assert all(a < b for a, b in zip(times, times[1:], strict=False))
    assert all(type(d) is int and d >= 0 for d in depths)
    assert all(a < b for a, b in zip(depths, depths[1:], strict=False))
    worker = next(o["result"] for o in packages[-1]["observations"] if o["tool_name"] == "get_worker_status")
    assert worker["ping_responded"] is False and worker["response_state"] == "no_response"
    assert len(set(queued_task_ids)) >= 2
    # Task identity comes from the native envelopes, never the aggregate depth.
    assert set(queued_task_ids) <= {e["headers"]["id"] for e in actual_envelopes}


def assert_recovery_active(value):
    task_id, active, completed = value["task_id"], value["active_observation"], value["completed_response"]
    assert completed["id"] == task_id and completed["status"] == "completed"
    assert any(task.get("id") == task_id for tasks in (active.get("active") or {}).values() for task in tasks)
    def date(value):
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    assert date(completed["started_at"]) <= date(active["sampled_at"]) < date(completed["finished_at"])


def exited_service_probe(previous, state):
    assert state["Running"] is False
    return {"connected": None, "probe_available": False, "unavailable_reason": "actual service container is not running",
            "registered_target": previous["registered_target"], "target_kind": previous["target_kind"],
            "configuration_origin": "earlier actual service-container settings probe; not a current connection measurement",
            "prior_sampled_at": previous["sampled_at"], "sampled_at": datetime.now(UTC).isoformat(),
            "process_state": {k: state[k] for k in ("Status", "Running", "ExitCode", "FinishedAt") if k in state}}


class RemainingCheck(VariantCheck):
    def __init__(self, output, *, image_id, case_ids=None, long_timeout=False, include_critical=False):
        self.long_timeout = long_timeout
        self.selected = set(BASIC_CASES if case_ids is None else case_ids)
        self.include_critical = include_critical
        if include_critical:
            self.selected.update(CRITICAL_CASES)
        self.http_timeout = 8 if long_timeout and "dev-diag-08" in self.selected else 4 if long_timeout else 2
        super().__init__(output, image_id=image_id)
        self.record.update(selected_case_ids=sorted(self.selected), http_timeout_seconds=self.http_timeout,
                           recovery_active_delay_ms=5000 if self.http_timeout == 8 else None)

    def app_environment(self):
        environment = super().app_environment()
        if self.long_timeout:
            environment["SUPPORTLAB_DOWNSTREAM_TIMEOUT_SECONDS"] = str(self.http_timeout)
        return environment

    def normal(self, case_id):
        self.progress("actual_healthy_task_" + case_id)
        started = datetime.now(UTC).isoformat()
        first = self.new_completed_task(case_id)
        self.save("private-facts/" + case_id + ".json", first)
        asyncio.run(self.sample(case_id, [first["task_id"]], started))
        if case_id == "dev-diag-04":
            after = self.new_completed_task(case_id + "-fresh-second-round")
            asyncio.run(self.sample(case_id + "-fresh", [first["task_id"], after["task_id"]], started))

    def queued(self, case_id):
        from techresearch.supportlab_delay import DelayFile

        self.progress("actual_queued_then_same_task_consumed_" + case_id)
        self.wait("idle_before_stopping_worker", self.queue_idle)
        started = datetime.now(UTC).isoformat()
        previous = self.new_completed_task(case_id + "-before")
        if case_id == "dev-diag-07":
            asyncio.run(self.sample(case_id + "-before", [previous["task_id"]], started))
        self.control("worker", "stop")
        delay, growing_task = None, None
        try:
            task_id, request_id, text, admission = self.submit(case_id)
            before = self.pg_row(task_id=task_id)
            envelopes = self.queue_envelopes()
            assert before["status"] == "accepted" and self.redis.llen(self.queue) >= 1
            self.save("private-facts/" + case_id + ".json", {"previous": previous, "admission": admission,
                       "queued_row": before, "actual_envelopes": envelopes, "worker": self.inspect("worker")})
            asyncio.run(self.sample(case_id, [previous["task_id"], task_id], started))
            if case_id == "dev-diag-07":
                extra_id, extra_request, extra_text, extra_admission = self.submit(case_id + "-second-queued")
                growing_task = (extra_id, extra_request, extra_text)
                growth_envelopes = self.queue_envelopes()
                self.save("private-facts/" + case_id + "-growth.json", {"admission": extra_admission,
                    "task_id": task_id, "additional_task_id": extra_id, "actual_envelopes": growth_envelopes})
                asyncio.run(self.sample(case_id + "-growth", [previous["task_id"], extra_id, task_id], started))
                packages = [json.loads((self.output / "public-packages" / phase / "package.json").read_text(encoding="utf-8"))
                            for phase in (case_id + "-before", case_id, case_id + "-growth")]
                assert_queue_growth(packages, [task_id, extra_id], growth_envelopes)
            if case_id == "dev-diag-08":
                assert self.http_timeout == 8, "recovery active capture requires declared long-timeout profile"
                delay = DelayFile(self.runtime_directory, self.owner)
                delay.set(5000)
        finally:
            self.control("worker", "start")
            if case_id != "dev-diag-08":
                self.worker_ready_and_proof()
        try:
            active = None
            if case_id == "dev-diag-08":
                self.wait("same_recovered_task_running", lambda: self.pg_row(task_id=task_id)["status"] == "running")
                active = self.exec_json("api", r'''
import json
from datetime import UTC,datetime
from techresearch.supportlab_config import SupportLabSettings
from techresearch.supportlab_tasks import create_celery_app
c=SupportLabSettings(); app=create_celery_app(c)
try:
 print(json.dumps({'sampled_at':datetime.now(UTC).isoformat(),'active':app.control.inspect(destination=[c.worker_name],timeout=1).active()}))
finally: app.close()
''')
                assert any(task.get("id") == task_id for tasks in (active.get("active") or {}).values() for task in tasks)
                asyncio.run(self.sample(case_id + "-active", [task_id], started))
                self.worker_ready_and_proof()
            completed = self.completed(task_id, request_id, text)
            if growing_task is not None:
                completed["additional_queued_task_completed"] = self.completed(*growing_task)
            if active is not None:
                assert_recovery_active({"task_id": task_id, "active_observation": active, "completed_response": completed["http_body"]})
                completed["active_observation"] = active
            self.save("private-facts/" + case_id + "-recovery.json", completed)
            asyncio.run(self.sample(case_id + "-recovery", [task_id], started))
        finally:
            if delay is not None:
                delay.set(0)

    def broker(self, case_id):
        self.progress("actual_broker_disconnect_and_recovery_" + case_id)
        self.wait("idle_before_broker_stop", self.queue_idle)
        started = datetime.now(UTC).isoformat()
        before_worker = self.endpoint_probe("worker", "broker")
        self.control("redis", "stop")
        request_id, text = str(uuid4()), "实际消息代理不可达 " + case_id
        try:
            response = self.client.post("/tasks", json={"request_id": request_id, "text": text})
            assert response.status_code == 503
            row = self.pg_row(request_id=request_id)
            assert row["publication_state"] == "unknown"
            worker_state = self.inspect("worker")["State"]
            try:
                worker_probe = self.endpoint_probe("worker", "broker") if worker_state["Running"] else exited_service_probe(before_worker, worker_state)
            except RuntimeError:
                worker_state = self.inspect("worker")["State"]
                if worker_state["Running"]:
                    raise
                worker_probe = exited_service_probe(before_worker, worker_state)
            native = self.docker("container", "logs", "--since", started, self.resources["worker"], check=False)
            errors = [line for line in (native.stdout + native.stderr).decode("utf-8", errors="replace").splitlines()
                      if any(word in line.lower() for word in ("cannot connect", "connectionerror", "connection to broker lost", "connection refused"))]
            for secret in self.secret_values:
                errors = [line.replace(secret, "[redacted]") if secret else line for line in errors]
            self.save("private-facts/" + case_id + ".json", {"response": {"status": response.status_code, "body": response.json()},
                      "original": row, "redis_stopped": not self.inspect("redis")["State"]["Running"],
                      "api_broker_probe": self.endpoint_probe("api", "broker"), "worker_broker_probe": worker_probe,
                      "worker_broker_probe_before": before_worker, "worker_native_broker_errors": errors[-40:]})
            asyncio.run(self.sample(case_id, [row["id"]], started))
        finally:
            self.control("redis", "start")
            self.control("worker", "stop")
            self.control("worker", "start")
            self.refresh_data_clients_and_wait()
        if case_id == "dev-diag-11":
            self.control("worker", "stop")
            try:
                task_id, task_request, task_text, _ = self.submit(case_id + "-after-broker-recovery")
                assert self.endpoint_probe("api", "broker")["connected"] and self.redis.llen(self.queue) >= 1
                asyncio.run(self.sample(case_id + "-broker-recovered-worker-still-stopped", [row["id"], task_id], started))
            finally:
                self.control("worker", "start")
                self.worker_ready_and_proof()
            final = self.completed(task_id, task_request, task_text)
        else:
            final = self.new_completed_task(case_id + "-recovery")
        self.save("private-facts/" + case_id + "-recovery.json", {"original": self.pg_row(task_id=row["id"]), "new_task": final})

    def database(self):
        case_id = "holdout-diag-02"
        self.progress("actual_pg_unavailable_with_prior_result_preserved")
        started = datetime.now(UTC).isoformat()
        original = self.new_completed_task(case_id)
        self.control("postgres", "stop")
        try:
            response = self.client.get("/tasks/" + original["task_id"])
            assert response.status_code == 503
            self.save("private-facts/" + case_id + ".json", {"original": original, "query_status": response.status_code,
                      "query_body": response.json(), "postgres": self.inspect("postgres")})
            asyncio.run(self.sample(case_id, [original["task_id"]], started))
        finally:
            self.control("postgres", "start")
            self.refresh_data_clients_and_wait()
        after = self.pg_row(task_id=original["task_id"])
        assert after == original["pg_row"]
        self.save("private-facts/" + case_id + "-recovery.json", after)

    def pending(self):
        case_id = "holdout-diag-06"
        self.progress("actual_pending_from_separate_celery_query_backend")
        started = datetime.now(UTC).isoformat()
        task = self.new_completed_task(case_id)
        query = self.exec_json("api", r'''
import json,sys
from celery import Celery
from techresearch.supportlab_config import SupportLabSettings
c=SupportLabSettings(); base=c.broker_url.rsplit('/',1)[0]
app=Celery('validation-query-observer',broker=c.broker_url,backend=base+'/1',set_as_current=False,fixups=[])
result=app.AsyncResult(sys.argv[1])
print(json.dumps({'task_id':sys.argv[1],'state':result.state,'observer_backend_kind':'redis','observer_backend_db':1,
                  'business_worker_result_backend':None,'business_worker_ignore_result':True}))
app.close()
''', task["task_id"])
        assert query["state"] == "PENDING" and task["pg_row"]["status"] == "completed" and self.queue_idle()
        self.save("private-facts/" + case_id + ".json", {"task": task, "query_observer": query,
                  "meaning": "PENDING is from a real, separate result observer with no stored result; business PG is completed"})
        asyncio.run(self.sample(case_id, [task["task_id"]], started))

    def downstream(self, case_id):
        from techresearch.supportlab_delay import DelayFile

        self.progress("actual_active_http_timeout_" + case_id)
        self.wait("idle_before_downstream_delay", self.queue_idle)
        started = datetime.now(UTC).isoformat()
        self.inspect("downstream")
        control = DelayFile(self.runtime_directory, self.owner)
        control.set(5000)
        try:
            task_id, _, _, admission = self.submit(case_id)
            self.wait("actual_task_running", lambda: self.pg_row(task_id=task_id)["status"] == "running")
            active = self.exec_json("api", r'''
import json
from techresearch.supportlab_config import SupportLabSettings
from techresearch.supportlab_tasks import create_celery_app
c=SupportLabSettings(); app=create_celery_app(c)
try:
 result=app.control.inspect(destination=[c.worker_name],timeout=1).active()
 print(json.dumps({'sampled_at':__import__('datetime').datetime.now(__import__('datetime').UTC).isoformat(),'active':result}))
finally: app.close()
''')
            # A one-second control query may finish after the two-second HTTP
            # timeout. Preserve this race explicitly instead of inventing active.
            row = self.wait("actual_task_timeout_terminal", lambda: (r if (r := self.pg_row(task_id=task_id))["status"] == "failed" else None))
            assert row["error_code"] == "downstream_timeout" and row["result"] is None
            self.save("private-facts/" + case_id + ".json", {"admission": admission, "active_observation": active,
                       "task": row, "logs": self.logs(), "downstream_config_ms": control.read()})
            asyncio.run(self.sample(case_id, [task_id], started))
        finally:
            self.inspect("downstream")
            control.set(0)
        original = self.pg_row(task_id=task_id)
        recovered = self.new_completed_task(case_id + "-recovery")
        assert self.pg_row(task_id=task_id) == original
        self.save("private-facts/" + case_id + "-recovery.json", {"original": original, "new_task": recovered})

    def run(self):
        try:
            self.snapshot_sources()
            (self.output / "source/remaining-variants.py").write_bytes(Path(__file__).read_bytes())
            (self.output / "source/variant-base.py").write_bytes((Path(__file__).parent / "supportlab_variant_check.py").read_bytes())
            self.host_cli("prepare-delay", extra=("--delay-directory", str(self.runtime_directory)))
            self.image_lock_proof()
            self.prepare_services()
            self.owner_id = str(__import__("uuid").UUID(self.owner))
            if "dev-diag-10" in self.selected:
                self.split_broker()
            for case_id in ("holdout-diag-01", "holdout-diag-03", "holdout-diag-05"):
                if case_id in self.selected:
                    self.write_failure(case_id)
            for case_id in NORMAL:
                if case_id in self.selected and case_id != "dev-diag-01":
                    self.normal(case_id)
            for case_id in ["dev-diag-01", *QUEUED]:
                if case_id in self.selected:
                    self.queued(case_id)
            for case_id in ("dev-diag-09", "dev-diag-11"):
                if case_id in self.selected:
                    self.broker(case_id)
            if "holdout-diag-02" in self.selected:
                self.database()
            if "holdout-diag-04" in self.selected:
                self.write_failure("holdout-diag-04")
            if "holdout-diag-06" in self.selected:
                self.pending()
            for case_id in DOWNSTREAM:
                if case_id in self.selected:
                    self.downstream(case_id)
            self.record["status"] = "passed_actual_basic_remaining_variants"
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
        return 0 if self.record["status"] == "passed_actual_basic_remaining_variants" else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--image")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--case-id", action="append", choices=ALL_CASES)
    parser.add_argument("--long-timeout-profile", action="store_true", help="Four-second real HTTP timeout to capture active tasks before failure")
    parser.add_argument("--include-critical", action="store_true", help="Also collect the API/worker split and three terminal-write variants")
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
    return RemainingCheck(path, image_id=args.image, case_ids=args.case_id, long_timeout=args.long_timeout_profile,
                          include_critical=args.include_critical).run()


if __name__ == "__main__":
    raise SystemExit(main())
