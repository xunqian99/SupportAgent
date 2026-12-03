"""L3b actual Linux journal/flock assertions, frozen before the fixture.

Only synthetic observations and temporary files are used. This gate establishes
file/OS-lock behavior, not Docker fault recovery, model or diagnosis quality.
"""

from __future__ import annotations

import argparse
import ast
import json
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path

import supportlab_manifest_file_check as files

PARENT_DRIVER_SHA256 = "f3d43bd20afbc1ff3a1615d9723bc98c7e163d2f7843969889c61fd27c926396"
MODULE_PATHS = {
    "techresearch.supportlab_manifest": "src/techresearch/supportlab_manifest.py",
    "techresearch.supportlab_control_files": "src/techresearch/supportlab_control_files.py",
    "techresearch.supportlab_fault_journal": "src/techresearch/supportlab_fault_journal.py",
}
CASE_NAMES = {
    "four_events_published", "raw_hash_chain_matches", "parent_lock_blocks_real_child",
    "killed_child_reaped_and_lock_released", "persistent_lock_inode", "bad_tail_rejected",
    "earlier_event_bytes_preserved", "lock_symlink_rejected", "outside_unchanged",
}


def assert_linux_journal_report(report, *, expected_hashes):
    assert report["schema_version"] == "supportlab-fault-journal-linux-v1"
    assert report["purpose"] == "synthetic_linux_file_and_flock_only" and report["platform"] == "linux"
    assert report["real_model_calls"] is False and report["agent_database_access"] is False
    assert set(report["cases"]) == CASE_NAMES and all(value is True for value in report["cases"].values())
    assert report["event_kinds"] == ["operation.intent", "step.intent", "step.observed", "operation.succeeded"]
    assert report["event_sequences"] == [1, 2, 3, 4]
    assert len(report["event_hashes"]) == 4
    assert all(type(value) is str and len(value) == 64 and set(value) <= set("0123456789abcdef")
               for value in report["event_hashes"])
    assert report["tail_sha256"] == report["event_hashes"][-1]
    assert report["busy_error_code"] == "control_busy" and report["bad_tail_error_code"] == "journal_invalid"
    assert report["symlink_error_code"] == "control_path_invalid"
    child = report["child_exit"]
    assert type(child["pid"]) is int and child["pid"] > 0 and child["pid"] != report["parent_pid"]
    assert child["reported_pid"] == child["pid"] and child["reaped"] is True and child["returncode"] != 0
    assert report["temporary_roots_removed"] is True
    assert set(report["modules"]) == set(MODULE_PATHS)
    for name, relative in MODULE_PATHS.items():
        assert report["modules"][name] == {"path": "/app/" + relative, "sha256": expected_hashes[name]}


def assert_single_owned_container_cleaned(cleanup, *, resource_id):
    files.assert_owned_container_removed(cleanup, resource_id=resource_id)


# The two assertions above were frozen before this owned fixture was added.
PROJECT_ROOT = files.PROJECT_ROOT
ASSERTION_FILE = PROJECT_ROOT / "artifacts/support-agent/S6/B07-L3b-file-assertions.py"
ASSERTION_SHA256 = "444ed82ac530884c730816dd7cdf8975d1113a731354f91b6a541444062b6627"
PROGRAM = r'''
import importlib,json,os,queue,subprocess,sys,tempfile,threading
from datetime import UTC,datetime
from hashlib import sha256
from pathlib import Path
from uuid import uuid4
from techresearch.supportlab_manifest import LabControlError,LabManifest,ManifestStore
from techresearch.supportlab_fault_journal import FaultJournal,build_plan

report={"schema_version":"supportlab-fault-journal-linux-v1","purpose":"synthetic_linux_file_and_flock_only",
        "platform":sys.platform,"parent_pid":os.getpid(),"real_model_calls":False,"agent_database_access":False,"cases":{}}
stage="start"
CHILD="""
import json,os,sys
from pathlib import Path
from techresearch.supportlab_manifest import LabControlError,ManifestStore
from techresearch.supportlab_fault_journal import FaultJournal
root=Path(sys.argv[1]); manifest=ManifestStore(root).load(sys.argv[2])
try:
    with FaultJournal(root).locked(manifest):
        print(json.dumps({'status':'locked','pid':os.getpid()}),flush=True)
        if sys.argv[3]=='hold': sys.stdin.readline()
except LabControlError as exc:
    print(json.dumps({'status':'error','code':exc.code,'pid':os.getpid()}),flush=True)
"""

def item():
    return LabManifest.model_validate_json(json.dumps({
        "schema_version":"supportlab-control-manifest-v1","instance_id":uuid4().hex,
        "project":"supportlab-linux-journal","environment_id":"supportlab-journal","owner_id":str(uuid4()),
        "queue":"supportlab.journal","worker_name":"supportlab@journal","daemon_id":"synthetic-linux-journal",
        "network_id":"f"*64,"created_at":datetime.now(UTC).isoformat(),
        "resources":{role:{"container_id":format(index,"064x"),"image_id":"sha256:"+format(index+20,"064x")}
                     for index,role in enumerate(("api","mcp","worker","redis","postgres","downstream"),1)},
    }))

def observed(manifest, stopped=False):
    return {"schema_version":"supportlab-control-inspection-v1","observed_at":datetime.now(UTC).isoformat(),
            "instance_id":manifest.instance_id,"daemon_id":manifest.daemon_id,
            "network":{"network_id":manifest.network_id,"name":"supportlab-linux-journal-network",
                       "member_ids":sorted(value.container_id for role,value in manifest.resources.items()
                                           if not(stopped and role=='worker'))},
            "resources":{role:{"container_id":value.container_id,"image_id":value.image_id,
                               "running":not(stopped and role=='worker'),
                               "status":"exited" if stopped and role=='worker' else "running"}
                         for role,value in manifest.resources.items()}}

try:
    assert sys.platform=='linux'
    import fcntl
    report['modules']={}
    for name in ('techresearch.supportlab_manifest','techresearch.supportlab_control_files','techresearch.supportlab_fault_journal'):
        module=importlib.import_module(name)
        report['modules'][name]={'path':module.__file__,'sha256':sha256(Path(module.__file__).read_bytes()).hexdigest()}
    with tempfile.TemporaryDirectory(prefix='supportlab-journal-linux-') as temporary:
        root=Path(temporary); control=root/'control'; manifest=item(); ManifestStore(control).save(manifest)
        journal=FaultJournal(control); stage='four_events_published'
        with journal.locked(manifest) as session:
            values={'request_id':str(uuid4()),'action':'setup','scenario':'F01','plan':build_plan('setup','F01',manifest)}
            session.append(**values,kind='operation.intent',observation=observed(manifest))
            session.append(**values,kind='step.intent',step_index=0,observation=observed(manifest))
            session.append(**values,kind='step.observed',step_index=0,observation=observed(manifest,True),sent=False)
            session.append(**values,kind='operation.succeeded',observation=observed(manifest,True))
            snapshot=session.read()
        folder=control/manifest.instance_id/'journal'
        paths=sorted(folder.glob('*.json'))
        original={path.name:path.read_bytes() for path in paths}
        assert [path.name for path in paths]==[f'{i:08d}.json' for i in range(1,5)]
        assert len(snapshot.events)==4
        report['event_kinds']=[event.kind for event in snapshot.events]
        report['event_sequences']=[event.seq for event in snapshot.events]
        report['event_hashes']=[sha256(original[path.name]).hexdigest() for path in paths]
        assert snapshot.events[0].previous_sha256 is None
        assert all(snapshot.events[i].previous_sha256==report['event_hashes'][i-1] for i in range(1,4))
        assert snapshot.tail_sha256==report['event_hashes'][-1]
        report['tail_sha256']=snapshot.tail_sha256
        report['cases'].update(four_events_published=True,raw_hash_chain_matches=True)

        stage='parent_lock_blocks_real_child'
        arguments=[sys.executable,'-X','utf8','-c',CHILD,str(control),manifest.instance_id]
        with journal.locked(manifest):
            child=subprocess.run([*arguments,'once'],capture_output=True,timeout=5)
        assert child.returncode==0 and not child.stderr
        response=json.loads(child.stdout)
        assert response['status']=='error' and response['code']=='control_busy' and response['pid']!=os.getpid()
        report['busy_error_code']=response['code']; report['cases'][stage]=True

        stage='killed_child_reaped_and_lock_released'
        child=subprocess.Popen([*arguments,'hold'],stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE)
        responses=queue.Queue(maxsize=1)
        reader=threading.Thread(target=lambda:responses.put(child.stdout.readline()),daemon=True)
        reader.start()
        try:
            response=json.loads(responses.get(timeout=5))
            assert response=={'status':'locked','pid':child.pid}
            lock=control/manifest.instance_id/'control.lock'; before=lock.stat()
            try:
                with journal.locked(manifest):
                    raise AssertionError('busy_lock_was_acquired')
            except LabControlError as exc:
                assert exc.code=='control_busy'
            child.kill(); _stdout,stderr=child.communicate(timeout=5)
            assert child.returncode is not None and child.returncode!=0 and not stderr
            assert lock.is_file() and lock.stat().st_size==1
            with journal.locked(manifest) as session:
                assert len(session.read().events)==4
            after=lock.stat()
            assert (before.st_dev,before.st_ino)==(after.st_dev,after.st_ino)
            report['child_exit']={'pid':child.pid,'reported_pid':response['pid'],'returncode':child.returncode,'reaped':True}
            report['cases'].update(killed_child_reaped_and_lock_released=True,persistent_lock_inode=True)
        finally:
            if child.poll() is None:
                child.kill(); child.communicate(timeout=5)
            reader.join(timeout=1)
            assert not reader.is_alive()

        stage='bad_tail_rejected'
        paths[-1].write_bytes(b'{')
        try:
            with journal.locked(manifest) as session:
                session.read()
        except LabControlError as exc:
            assert exc.code=='journal_invalid'
            report['bad_tail_error_code']=exc.code; report['cases'][stage]=True
        else:
            raise AssertionError('damaged_tail_was_accepted')
        assert paths[-1].read_bytes()==b'{' and all(path.read_bytes()==original[path.name] for path in paths[:-1])
        report['cases']['earlier_event_bytes_preserved']=True

        stage='lock_symlink_rejected'
        other=item(); linked_root=root/'linked-control'; ManifestStore(linked_root).save(other)
        outside=root/'outside-lock'; outside.write_bytes(b'outside-must-not-change')
        previous=outside.read_bytes(),outside.stat().st_mtime_ns
        (linked_root/other.instance_id/'control.lock').symlink_to(outside)
        try:
            with FaultJournal(linked_root).locked(other):
                raise AssertionError('lock_symlink_was_accepted')
        except LabControlError as exc:
            assert exc.code=='control_path_invalid'
            report['symlink_error_code']=exc.code; report['cases'][stage]=True
        assert (outside.read_bytes(),outside.stat().st_mtime_ns)==previous
        report['cases']['outside_unchanged']=True
    report['temporary_roots_removed']=not root.exists()
    assert report['temporary_roots_removed'] is True
    print(json.dumps(report,allow_nan=False))
except BaseException as exc:
    print(json.dumps({'status':'failed','stage':stage,'error_type':type(exc).__name__}))
    raise SystemExit(2)
'''


def frozen_proof():
    raw = ASSERTION_FILE.read_bytes()
    assert sha256(raw).hexdigest() == ASSERTION_SHA256
    assert sha256(Path(files.__file__).read_bytes()).hexdigest() == PARENT_DRIVER_SHA256
    original, current = ast.parse(raw), ast.parse(Path(__file__).read_bytes())
    functions = {node.name: ast.dump(node, include_attributes=False) for node in current.body if isinstance(node, ast.FunctionDef)}
    before = {node.name: ast.dump(node, include_attributes=False) for node in original.body if isinstance(node, ast.FunctionDef)}
    assert all(functions[name] == value for name, value in before.items())
    constants = {ast.dump(node, include_attributes=False) for node in current.body if isinstance(node, ast.Assign)}
    assert all(ast.dump(node, include_attributes=False) in constants for node in original.body if isinstance(node, ast.Assign))
    return {"snapshot_sha256": ASSERTION_SHA256, "assertions": len(before), "asts_unchanged": True,
            "parent_driver_sha256": PARENT_DRIVER_SHA256, "parent_assertions": files.frozen_proof()}


class JournalFileCheck(files.FileCheck):
    def __init__(self, output):
        super().__init__(output)
        self.hashes = {name: sha256((PROJECT_ROOT / path).read_bytes()).hexdigest() for name, path in MODULE_PATHS.items()}
        self.record["stage_scope"] = "B07-L3b_linux_journal_and_flock_only"

    def inspect(self, identity):
        value = json.loads(self.docker("container", "inspect", "--format", files.INSPECT, identity).stdout)
        files.assert_owned_container(value, resource_id=value["Id"] if self.resource_id is None else self.resource_id,
                                     owner=self.owner, project=self.project, source=self.source,
                                     program_sha256=sha256(PROGRAM.encode()).hexdigest())
        return value

    def run(self):
        try:
            self.save("assertion-proof.json", frozen_proof())
            image = json.loads(self.docker("image", "inspect", "--format", '{"Id":{{json .Id}},"Os":{{json .Os}}}', files.IMAGE_ID).stdout)
            files.assert_fixed_linux_image(image)
            self.save("image.json", image)
            self.save("source-hashes.json", self.hashes)
            source = self.output / "source"
            source.mkdir()
            for relative in MODULE_PATHS.values():
                target = source / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes((PROJECT_ROOT / relative).read_bytes())
            (source / "driver.py").write_bytes(Path(__file__).read_bytes())
            (source / "assertions-first.py").write_bytes(ASSERTION_FILE.read_bytes())
            self.create_attempted = True
            args = ["container", "create", "--pull=never", "--name", self.name, "--restart=no", "--network=none", "--read-only",
                    "--tmpfs", "/tmp:rw,nosuid,nodev,noexec,size=16777216", "--pids-limit", "64", "--memory", "256m",
                    "--mount", "type=bind,source=" + str(self.source) + ",target=/app/src,readonly",
                    "--env", "PYTHONPATH=/app/src", "--env", "PYTHONDONTWRITEBYTECODE=1", "--env", "PYTHONUTF8=1"]
            for key, value in ((files.OWNER_LABEL, self.owner), (files.PROJECT_LABEL, self.project), (files.ROLE_LABEL, files.ROLE)):
                args.extend(("--label", key + "=" + value))
            result = self.docker(*args, files.IMAGE_ID, "python", "-c", PROGRAM)
            self.resource_id = files._full_id(result.stdout.decode().strip())
            self.record["resource_id"] = self.resource_id
            self.save("inspection-created.json", self.inspect(self.resource_id))
            self.docker("container", "start", self.resource_id)
            waited = self.docker("container", "wait", self.resource_id)
            finished = self.inspect(self.resource_id)
            self.save("inspection-finished.json", finished)
            logs = self.docker("container", "logs", self.resource_id)
            self.save("container-log.json", {"stdout_sha256": sha256(logs.stdout).hexdigest(),
                                             "stderr_sha256": sha256(logs.stderr).hexdigest(), "stderr_bytes": len(logs.stderr)})
            report = json.loads(logs.stdout)
            self.save("journal-boundaries.json", report)
            assert waited.stdout.strip() == b"0" and finished["exit_code"] == 0 and not logs.stderr
            assert_linux_journal_report(report, expected_hashes=self.hashes)
            assert self.hashes == {name: sha256((PROJECT_ROOT / path).read_bytes()).hexdigest() for name, path in MODULE_PATHS.items()}
            self.record["status"] = "passed_actual_linux_fault_journal_and_flock"
        except BaseException as exc:
            self.record["status"] = "failed"
            self.record["failure"] = {"error_type": type(exc).__name__}
        finally:
            try:
                self.cleanup()
                if self.resource_id is not None:
                    assert_single_owned_container_cleaned(self.record["cleanup"], resource_id=self.resource_id)
            except BaseException as exc:
                self.record["status"] = "failed_cleanup"
                self.record["cleanup"] = {"error_type": type(exc).__name__, "absence_verified": False, "resource_id": self.resource_id}
            self.record["finished_at"] = datetime.now(UTC).isoformat()
            self.save("acceptance.json", self.record)
            self.save("checksums.json", {path.relative_to(self.output).as_posix(): sha256(path.read_bytes()).hexdigest()
                                        for path in sorted(self.output.rglob("*")) if path.is_file() and path.name != "checksums.json"})
        print(json.dumps({"status": self.record["status"], "output": str(self.output),
                          "cleanup": self.record["cleanup"]["absence_verified"]}))
        return 0 if self.record["status"] == "passed_actual_linux_fault_journal_and_flock" else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    proof = frozen_proof()
    if not args.execute:
        print(json.dumps({"status": "dry_run_no_resources_created", "assertions": proof,
                          "fixed_image": files.IMAGE_ID, "planned_containers": 1, "network": "none",
                          "real_model_calls": False, "agent_database_access": False}))
        return 0
    allowed = (PROJECT_ROOT / "artifacts/support-agent/S6").resolve()
    if args.output is None:
        parser.error("--execute requires a new --output directory inside S6")
    output = args.output.resolve()
    if output == allowed or not output.is_relative_to(allowed) or output.exists():
        parser.error("--output must be a fresh directory strictly inside S6")
    output.mkdir(parents=True, exist_ok=False)
    return JournalFileCheck(output).run()


if __name__ == "__main__":
    raise SystemExit(main())
