"""Real Redis command-read and connection timeouts against one paused Lab Redis.

The network fixture reduces only the newly created Redis listen backlog. Native
redis-py errors come from the API container's fixed registered broker target.
The executing probe emits distinct operational events; the controller never
writes observation facts or error log entries.
"""

from __future__ import annotations

import argparse
import asyncio
import json
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path

from supportlab_task_check import REDIS_IMAGE
from supportlab_variant_check import ROOT, VariantCheck

PROGRAM = r'''
import json,socket,time
from datetime import datetime,UTC
from pathlib import Path
from urllib.parse import urlsplit
from redis import Connection
from redis.backoff import NoBackoff
from redis.retry import Retry
from redis.exceptions import TimeoutError
from techresearch.supportlab_config import SupportLabSettings
from techresearch.supportlab_logs import LabEventLogger
c=SupportLabSettings(); target=urlsplit(c.broker_url); root=Path(c.log_dir)
logger=LabEventLogger(root,'api')
def stamp(): return datetime.now(UTC).isoformat()
def connection():
 return Connection(host=target.hostname,port=target.port or 6379,db=0,socket_connect_timeout=.4,socket_timeout=.4,
                   lib_name=None,lib_version=None,retry=Retry(NoBackoff(),0))
read=connection(); read.connect(); read.send_command('PING'); assert read.read_response()==b'PONG'
(root/'tcp-ready.json').write_text(json.dumps({'connected':True,'sampled_at':stamp()}))
deadline=time.monotonic()+30
while not (root/'tcp-go').exists():
 if time.monotonic()>deadline: raise RuntimeError('controller_pause_not_received')
 time.sleep(.05)
rows=[]; sockets=[]
try:
 start=time.monotonic(); began=stamp()
 try:
  read.send_command('PING'); read.read_response(); raise RuntimeError('paused_command_unexpectedly_succeeded')
 except TimeoutError as exc:
  duration=round((time.monotonic()-start)*1000)
  rows.append({'phase':'command_read','started_at':began,'finished_at':stamp(),'duration_ms':duration,'error_type':type(exc).__name__,'error_text':str(exc)})
  logger.emit('probe.redis_read_timeout',error_code='redis_read_timeout',duration_ms=duration)
 read.disconnect()
 consecutive=0
 for _ in range(64):
  try:
   sock=socket.create_connection((target.hostname,target.port or 6379),timeout=.1); sockets.append(sock); consecutive=0
  except socket.timeout:
   consecutive+=1
   if consecutive==3: break
 assert consecutive==3, 'listen_backlog_not_saturated'
 start=time.monotonic(); began=stamp(); connecting=connection()
 try:
  connecting.connect(); raise RuntimeError('saturated_connection_unexpectedly_succeeded')
 except TimeoutError as exc:
  duration=round((time.monotonic()-start)*1000)
  rows.append({'phase':'connection_establishment','started_at':began,'finished_at':stamp(),'duration_ms':duration,'error_type':type(exc).__name__,'error_text':str(exc)})
  logger.emit('probe.redis_connect_timeout',error_code='redis_connect_timeout',duration_ms=duration)
 finally: connecting.disconnect()
 (root/'tcp-results.json').write_text(json.dumps({'origin':'actual_redis_py_probe_in_api_container','phase_records':rows,'open_sockets':len(sockets),'target_kind':'registered_lab_redis'}))
finally:
 read.disconnect()
 for sock in sockets: sock.close()
'''


def assert_two_actual_phases(value):
    rows = value["phase_records"]
    assert value["origin"] == "actual_redis_py_probe_in_api_container" and value["open_sockets"] >= 1
    assert [r["phase"] for r in rows] == ["command_read", "connection_establishment"]
    assert "reading" in rows[0]["error_text"].lower() and "connecting" in rows[1]["error_text"].lower()
    assert all(r["error_type"] == "TimeoutError" and 250 <= r["duration_ms"] < 5000 for r in rows)
    assert rows[0]["finished_at"] <= rows[1]["started_at"]


class TCPCheck(VariantCheck):
    def logs(self):
        from types import SimpleNamespace

        from techresearch.supportlab_probes import SupportLabProbes

        probe = object.__new__(SupportLabProbes)
        probe.config = SimpleNamespace(worker_name=self.worker_name)
        rows = []
        for service in ("api", "worker", "downstream"):
            path = self.logs_dir / (service + ".jsonl")
            if not path.exists():
                continue
            raw = path.read_bytes()
            assert not raw or raw.endswith(b"\n")
            for line in raw.splitlines():
                probe._log_record(line, service, datetime.min.replace(tzinfo=UTC), datetime.max.replace(tzinfo=UTC))
                rows.append(json.loads(line))
        return rows

    def create_container(self, role):
        if role != "redis":
            return super().create_container(role)
        self.inspect("network")
        try:
            result = self.docker("container", "create", "--pull=never", "--name", self.hosts[role], "--restart=no",
                "--network", self.resources["network"], *self.labels(role), "--publish", "127.0.0.1::6379",
                "--tmpfs", "/data:rw,nosuid,noexec,size=67108864", REDIS_IMAGE,
                "redis-server", "--save", "", "--appendonly", "no", "--tcp-backlog", "1")
            self.resources[role] = result.stdout.decode().strip()
            self.volumes[role] = []
            self.identities()
            self.save("identity/redis-created.json", self.inspect(role))
        except BaseException:
            if role not in self.resources:
                self.recover_created_identity(role, self.hosts[role])
            raise

    def actual_phases(self):
        case_id = "dev-diag-12"
        self.progress("actual_redis_read_timeout_then_saturated_connect_timeout")
        started = datetime.now(UTC).isoformat()
        task = self.new_completed_task(case_id)
        self.control("worker", "stop")
        self.inspect("api")
        self.inspect("redis")
        backlog = self.redis.config_get("tcp-backlog")
        assert backlog.get("tcp-backlog", backlog.get(b"tcp-backlog")) in {"1", b"1"}
        self.docker("container", "exec", "-d", self.resources["api"], "python", "-c", PROGRAM)
        paused = False
        try:
            self.wait("real_probe_connected_before_pause", lambda: (self.logs_dir / "tcp-ready.json").exists())
            self.inspect("redis")
            self.docker("container", "pause", self.resources["redis"])
            paused = True
            assert self.inspect("redis")["State"]["Paused"] is True
            (self.logs_dir / "tcp-go").write_text("continue_after_actual_pause", encoding="utf-8")
            self.wait("two_actual_redis_client_errors", lambda: (self.logs_dir / "tcp-results.json").exists(), seconds=20)
            result = json.loads((self.logs_dir / "tcp-results.json").read_text(encoding="utf-8"))
            self.save("private-facts/" + case_id + ".json", {"task": task, "actual_tcp_errors": result,
                      "redis_pause": self.inspect("redis"), "backlog": backlog})
            assert_two_actual_phases(result)
            emitted = [r for r in self.logs() if r["event"].startswith("probe.redis_")]
            assert {r["event"] for r in emitted} == {"probe.redis_read_timeout", "probe.redis_connect_timeout"}
            asyncio.run(self.sample(case_id, [task["task_id"]], started))
        finally:
            if paused:
                self.inspect("redis")
                self.docker("container", "unpause", self.resources["redis"])
            self.control("worker", "start")
            self.refresh_data_clients_and_wait()
        self.save("private-facts/" + case_id + "-recovery.json", self.new_completed_task(case_id + "-recovery"))

    def run(self):
        try:
            self.snapshot_sources()
            (self.output / "source/tcp-variant.py").write_bytes(Path(__file__).read_bytes())
            self.host_cli("prepare-delay", extra=("--delay-directory", str(self.runtime_directory)))
            self.image_lock_proof()
            self.prepare_services()
            self.owner_id = str(__import__("uuid").UUID(self.owner))
            self.actual_phases()
            self.record["status"] = "passed_actual_tcp_timeout_variant"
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
        return 0 if self.record["status"] == "passed_actual_tcp_timeout_variant" else 1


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
    return TCPCheck(path, image_id=args.image).run()


if __name__ == "__main__":
    raise SystemExit(main())
