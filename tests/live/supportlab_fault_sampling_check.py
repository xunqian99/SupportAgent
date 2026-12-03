"""Actual F02 sampling diagnostic; not a fault-control acceptance result.

The wrapper returns every actual DockerInspector super() value unchanged and
captures only selected facts, ordered calls and safe project guard locations.
Importing this driver creates no resources. Parent fixtures remain unchanged.
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from uuid import UUID

import supportlab_fault_check as l3b

PARENT_SHA256 = "0dda811b91fc9abf95a106b76170737b01b0e127222cc8721445c552584bb469"
SCHEMA = "supportlab-f02-sampling-diagnostic-v1"
SOURCES = (
    "techresearch.supportlab_manifest", "techresearch.supportlab_host",
    "techresearch.supportlab_fault_control", "techresearch.supportlab_fault_docker",
)


def assert_sampling_report(report, *, manifest, resources, secrets):
    assert report["schema_version"] == SCHEMA and report["scenario"] == "F02"
    assert report["adapter_policy"] == "actual_super_values_returned_unmodified"
    assert str(UUID(report["request_id"])) == report["request_id"]
    assert report["calls"] and report["calls"][0]["kind"] == "daemon"
    for number, call in enumerate(report["calls"], 1):
        assert call["order"] == number and call["kind"] in {"daemon", "container", "network"}
        assert l3b.l3a._stamp(call["finished_at"]) >= l3b.l3a._stamp(call["started_at"])
        if call["kind"] == "container":
            assert call["identity"] in resources.values() and call["value"]["container_id"] == call["identity"]
            assert set(call["value"]) == {"container_id", "image_id", "state", "labels", "network_mode", "restart_policy", "networks"}
        elif call["kind"] == "network":
            assert call["identity"] == resources["network"] and call["value"]["network_id"] == resources["network"]
        else:
            assert call["value"] == manifest["daemon_id"]
    assert report["outcome"]["status"] in {"returned", "raised"}
    for frame in report["outcome"]["guard_frames"]:
        assert frame["module"] in {"techresearch/" + name.rsplit(".", 1)[1] + ".py" for name in SOURCES}
        assert type(frame["line"]) is int and frame["line"] > 0
        assert re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", frame["function"])
    assert set(report["sources"]) == set(SOURCES)
    l3b.l3a._public(report, secrets)


def assert_diagnostic_is_not_acceptance(record):
    assert record["diagnostic_only"] is True and record["fault_control_accepted"] is False
    assert record["real_model_calls"] is False and record["agent_database_access"] is False
    assert record["cleanup"]["all_owned_resources_absent"] is True


PROJECT_ROOT = l3b.PROJECT_ROOT
ASSERTION_FILE = PROJECT_ROOT / "artifacts/support-agent/S6/B07-L3b-sampling-assertions.py"
ASSERTION_SHA256 = "f72dc6679aced0639eb67307271f4f70a2d18a3546a37bfc6ab95ba2c74b47e2"
PROGRAM = r'''
import asyncio,hashlib,importlib,json,sys
from datetime import UTC,datetime
from pathlib import Path
from techresearch.supportlab_control_files import ManifestStore
from techresearch.supportlab_fault_journal import FaultJournal
from techresearch.supportlab_fault_control import FaultController
from techresearch.supportlab_host import DockerInspector
from techresearch.supportlab_manifest import LabControlError

calls,failed_reads=[],[]
names=("techresearch.supportlab_manifest","techresearch.supportlab_host",
       "techresearch.supportlab_fault_control","techresearch.supportlab_fault_docker")
modules={name:importlib.import_module(name) for name in names}
source_root=Path(modules["techresearch.supportlab_manifest"].__file__).resolve().parent.parent
guards={"_require","_object","_labels_match","_network_fact","_container_fact","verify_manifest",
        "_preflight","_observe","apply_step","_run","_sample","_locked_call","_inspect"}
labels=("techresearch.acceptance_owner","techresearch.acceptance_role","com.docker.compose.project")
def now():return datetime.now(UTC).isoformat()
def selected(kind,value):
    if kind=="daemon":return value
    if kind=="network":
        return {"network_id":value.get("Id"),"name":value.get("Name"),
                "labels":{key:(value.get("Labels") or {}).get(key) for key in labels},
                "member_ids":sorted((value.get("Containers") or {}).keys())}
    config,host=value.get("Config") or {},value.get("HostConfig") or {}
    return {"container_id":value.get("Id"),"image_id":value.get("Image"),
            "state":{key:(value.get("State") or {}).get(key) for key in ("Status","Running","Paused","Restarting","Dead")},
            "labels":{key:(config.get("Labels") or {}).get(key) for key in labels},
            "network_mode":host.get("NetworkMode"),"restart_policy":(host.get("RestartPolicy") or {}).get("Name"),
            "networks":[{"name":key,"network_id":item.get("NetworkID"),"endpoint_id":item.get("EndpointID"),
                         "ip_address":item.get("IPAddress")} for key,item in
                         ((value.get("NetworkSettings") or {}).get("Networks") or {}).items()]}
class CapturingInspector(DockerInspector):
    async def capture(self,kind,identity,operation):
        started=now()
        try:
            value=await operation()
        except BaseException as exc:
            failed_reads.append({"kind":kind,"identity":identity,"started_at":started,"finished_at":now(),
                                 "error_type":type(exc).__name__,"error_code":exc.code if isinstance(exc,LabControlError) else None})
            raise
        calls.append({"order":len(calls)+1,"kind":kind,"identity":identity,"started_at":started,
                      "finished_at":now(),"value":selected(kind,value)})
        return value
    async def daemon_id(self):
        return await self.capture("daemon",None,super().daemon_id)
    async def inspect_container(self,identity):
        return await self.capture("container",identity,lambda:super(CapturingInspector,self).inspect_container(identity))
    async def inspect_network(self,identity):
        return await self.capture("network",identity,lambda:super(CapturingInspector,self).inspect_network(identity))
async def main():
    report={"schema_version":"supportlab-f02-sampling-diagnostic-v1","scenario":"F02","request_id":sys.argv[3],
            "adapter_policy":"actual_super_values_returned_unmodified","calls":calls,"failed_reads":failed_reads,
            "sources":{name:{"path":module.__file__,"sha256":hashlib.sha256(Path(module.__file__).read_bytes()).hexdigest()}
                       for name,module in modules.items()},"result":None}
    try:
        report["result"]=await FaultController(manifest_store=ManifestStore(sys.argv[1]),journal=FaultJournal(sys.argv[1]),
                                               inspector=CapturingInspector()).setup(sys.argv[2],"F02",sys.argv[3])
        report["outcome"]={"status":"returned","error_type":None,"error_code":None,"guard_frames":[]}
    except BaseException as exc:
        frames=[]
        current=exc.__traceback__
        while current is not None:
            frame=current.tb_frame
            try:relative=Path(frame.f_code.co_filename).resolve().relative_to(source_root).as_posix()
            except ValueError:relative=None
            if relative in {"techresearch/"+name.rsplit(".",1)[1]+".py" for name in names} and frame.f_code.co_name in guards:
                frames.append({"module":relative,"function":frame.f_code.co_name,"line":current.tb_lineno})
            current=current.tb_next
        report["outcome"]={"status":"raised","error_type":type(exc).__name__,
                           "error_code":exc.code if isinstance(exc,LabControlError) else None,"guard_frames":frames}
    print(json.dumps(report,ensure_ascii=False,allow_nan=False),flush=True)
asyncio.run(main())
'''


def frozen_proof():
    import ast

    raw = ASSERTION_FILE.read_bytes()
    assert sha256(raw).hexdigest() == ASSERTION_SHA256
    assert sha256(Path(l3b.__file__).read_bytes()).hexdigest() == PARENT_SHA256
    old, new = ast.parse(raw), ast.parse(Path(__file__).read_bytes())
    current = {node.name: ast.dump(node, include_attributes=False) for node in new.body if isinstance(node, ast.FunctionDef)}
    original = {node.name: ast.dump(node, include_attributes=False) for node in old.body if isinstance(node, ast.FunctionDef)}
    assert all(current[name] == value for name, value in original.items())
    constants = {ast.dump(node, include_attributes=False) for node in new.body if isinstance(node, ast.Assign)}
    assert all(ast.dump(node, include_attributes=False) in constants for node in old.body if isinstance(node, ast.Assign))
    return {"snapshot_sha256": ASSERTION_SHA256, "frozen_assertions": 2,
            "function_asts_unchanged": True, "parent_sha256": PARENT_SHA256}


class SamplingCheck(l3b.FaultCheck):
    def __init__(self, output, *, image_id):
        super().__init__(output, image_id=image_id)
        self.record.update(stage_scope="B07-L3b_actual_F02_sampling_diagnostic",
                           diagnostic_only=True, fault_control_accepted=False)

    def run(self):
        from uuid import uuid4

        try:
            self.snapshot_sources()
            self.save("sampling-assertion-proof.json", frozen_proof())
            (self.output / "source/driver-f02-sampling.py").write_bytes(Path(__file__).read_bytes())
            (self.output / "source/assertions-f02-sampling.py").write_bytes(ASSERTION_FILE.read_bytes())
            self.fault_source_proof("diagnostic-initial")
            self.image_lock_proof()
            self.prepare_services()
            registered = super().cli("register")
            self.manifest = registered["stdout_json"]
            self.manifest_path = self.control_root / self.owner / "manifest.json"
            self.manifest_bytes = self.manifest_path.read_bytes()
            before = self.direct_facts()
            self.save("direct-before-setup.json", before)
            self.progress("actual_F02_setup_with_transparent_ordered_capture")
            request_id = str(uuid4())
            started = datetime.now(UTC).isoformat()
            process, executable = self.spawn_child(["-c", PROGRAM, str(self.control_root), self.owner, request_id])
            stdout, stderr = self.finish_child(process)
            self.save("sampling-child-metadata.json", {
                "spawn_pid": process.pid, "driver_pid": self.driver_process_id, "executable": executable,
                "exit_code": process.returncode, "program_sha256": sha256(PROGRAM.encode()).hexdigest(),
                "started_at": started, "finished_at": datetime.now(UTC).isoformat(),
                "stdout_bytes": len(stdout), "stdout_sha256": sha256(stdout).hexdigest(),
                "stderr_bytes": len(stderr), "stderr_sha256": sha256(stderr).hexdigest(),
            })
            assert process.returncode == 0 and len(stdout) <= 1024 * 1024 and len(stderr) <= 8192
            assert b"Traceback" not in stderr and all(secret.encode() not in stderr for secret in self.secret_values)
            report = json.loads(stdout)
            l3b.l3a._public(report, self.secret_values)
            self.save("ordered-sampling-report.json", report)
            assert_sampling_report(report, manifest=self.manifest, resources=self.resources, secrets=self.secret_values)
            self.save("direct-after-setup.json", self.direct_facts())
            self.save_journal("F02-after-diagnostic")
            self.fault_source_proof("diagnostic-final")
            self.record["diagnostic_outcome"] = report["outcome"]
            self.record["captured_calls"] = len(report["calls"])
            self.record["status"] = "captured_actual_F02_sampling_diagnostic"
        except BaseException as exc:
            self.record["status"] = "diagnostic_failed"
            self.record["failure"] = {"stage": self.stage, "error_type": type(exc).__name__}
        finally:
            self.collect_diagnostics()
            self.cleanup()
            if self.record["status"] == "captured_actual_F02_sampling_diagnostic":
                try:
                    assert_diagnostic_is_not_acceptance(self.record)
                except AssertionError:
                    self.record["status"] = "failed_cleanup"
            self.record["finished_at"] = datetime.now(UTC).isoformat()
            self.save("acceptance.json", self.record)
            self.save("checksums.json", {path.relative_to(self.output).as_posix(): sha256(path.read_bytes()).hexdigest()
                                         for path in sorted(self.output.rglob("*")) if path.is_file() and path.name != "checksums.json"})
        print(json.dumps({"status": self.record["status"], "output": str(self.output),
                          "cleanup": self.record["cleanup"]["all_owned_resources_absent"]}), flush=True)
        return 0 if self.record["status"] == "captured_actual_F02_sampling_diagnostic" else 1


def main():
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    proof = frozen_proof()
    if not args.execute:
        print(json.dumps({"status": "dry_run_no_resources_created", "assertions": proof,
                          "scenario": "F02", "diagnostic_only": True, "real_model_calls": False}))
        return 0
    allowed = (PROJECT_ROOT / "artifacts/support-agent/S6").resolve()
    if args.output is None:
        parser.error("--execute requires a fresh S6 directory")
    output = args.output.resolve()
    if output == allowed or not output.is_relative_to(allowed) or output.exists():
        parser.error("--output must be a fresh directory strictly inside S6")
    output.mkdir(parents=True, exist_ok=False)
    return SamplingCheck(output, image_id=l3b.l3a.l2.l1.APP_IMAGE).run()


if __name__ == "__main__":
    raise SystemExit(main())
