"""L3c1 Linux delay-file assertions prepared before their owned fixture.

Only synthetic file I/O is in scope. This does not establish a five-second
HTTP delay, worker timeout, F04 control, model quality or deployment success.
The default entry point is a dry-run; execution requires an explicit switch
and a fresh evidence directory, and creates only one owned file-I/O container.
"""

from __future__ import annotations

import argparse
import ast
import json
import math
import re
from hashlib import sha256
from pathlib import Path, PurePosixPath

import supportlab_manifest_file_check as files

PARENT_DRIVER_SHA256 = "f3d43bd20afbc1ff3a1615d9723bc98c7e163d2f7843969889c61fd27c926396"
MODULE_PATHS = {
    "techresearch.supportlab_delay": "src/techresearch/supportlab_delay.py",
}
CASE_CODES = {
    "create_zero_complete": None,
    "same_reader_observes_zero_fault_reset": None,
    "duplicate_keeps_bytes": "delay_exists",
    "directory_symlink_rejected": "delay_path_invalid",
    "ancestor_symlink_rejected": "delay_path_invalid",
    "file_symlink_rejected": "delay_path_invalid",
    "hardlink_rejected": "delay_path_invalid",
    "fifo_rejected": "delay_path_invalid",
    "maximum_bytes_accepted": None,
    "oversize_rejected": "delay_config_invalid",
    "pre_replace_sync_error_keeps_old_bytes": "delay_storage_error",
    "pre_replace_error_keeps_old_bytes": "delay_storage_error",
    "post_replace_sync_error_keeps_new_bytes": "delay_storage_error",
    "read_descriptors_closed": None,
    "write_descriptors_closed": None,
    "temporary_files_removed": None,
}
DESCRIPTOR_CASES = {
    "read_success", "read_invalid_json", "read_oversize",
    "write_success", "write_before_publish_error", "write_after_publish_error",
}


def _sha256(value):
    assert type(value) is str and re.fullmatch(r"[0-9a-f]{64}", value)
    return value


def _assert_closed_descriptors(observation):
    opened, closed = observation["opened_descriptor_ids"], observation["verified_closed_descriptor_ids"]
    assert type(opened) is list and opened and all(type(value) is int and value >= 0 for value in opened)
    # A closed numeric descriptor may be reused by a later open in one call.
    assert type(closed) is list and sorted(closed) == sorted(opened)
    before, after = observation["process_fd_count_before"], observation["process_fd_count_after"]
    assert type(before) is int and before >= 3 and type(after) is int and after == before


def assert_linux_delay_file_report(report, *, expected_hashes):
    assert report["schema_version"] == "supportlab-delay-file-linux-v1"
    assert report["purpose"] == "synthetic_linux_delay_file_io_only" and report["platform"] == "linux"
    assert report["real_model_calls"] is False and report["agent_database_access"] is False
    assert report["actual_http_delay_checked"] is False and report["actual_worker_timeout_checked"] is False
    assert type(report["process_id"]) is int and report["process_id"] > 0
    assert set(report["cases"]) == set(CASE_CODES)
    for name, code in CASE_CODES.items():
        assert report["cases"][name] == {"passed": True, "error_code": code}

    assert report["same_reader_object"] is True and report["observed_values_ms"] == [0, 5000, 0]
    assert all(type(value) is int for value in report["observed_values_ms"])
    assert type(report["instance_id"]) is str and re.fullmatch(r"[0-9a-f]{32}", report["instance_id"])
    assert report["final_config"] == {
        "schema_version": "supportlab-delay-v1", "instance_id": report["instance_id"], "delay_ms": 0,
    }
    assert report["published_file_names"] == ["delay.json"]

    duplicate = report["duplicate_observation"]
    assert duplicate["error_code"] == "delay_exists" and duplicate["delay_ms_after"] == 5000
    assert _sha256(duplicate["before_sha256"]) == _sha256(duplicate["after_sha256"])
    assert type(duplicate["mtime_ns_before"]) is int and duplicate["mtime_ns_before"] > 0
    assert duplicate["mtime_ns_after"] == duplicate["mtime_ns_before"]

    assert report["byte_limits"] == {
        "accepted_bytes": 1024, "accepted_delay_ms": 0,
        "rejected_bytes": 1025, "rejected_error_code": "delay_config_invalid",
    }
    fifo = report["fifo_observation"]
    assert fifo["error_code"] == "delay_path_invalid" and fifo["path_remains_fifo"] is True
    elapsed = fifo["elapsed_seconds"]
    assert type(elapsed) in {int, float} and math.isfinite(elapsed) and 0 <= elapsed < 1

    failures = report["failure_observations"]
    assert set(failures) == {"file_fsync_before_replace", "replace_before_publish", "directory_fsync_after_replace"}
    for name, observation in failures.items():
        assert observation["error_code"] == "delay_storage_error"
        assert observation["delay_ms_before"] == 0 and type(observation["delay_ms_before"]) is int
        before = _sha256(observation["before_sha256"])
        after = _sha256(observation["after_sha256"])
        if name == "directory_fsync_after_replace":
            assert observation["delay_ms_after"] == 5000 and before != after
        else:
            assert observation["delay_ms_after"] == 0 and before == after
        assert type(observation["delay_ms_after"]) is int
        assert observation["temporary_files_remaining"] == 0

    assert set(report["descriptor_observations"]) == DESCRIPTOR_CASES
    for observation in report["descriptor_observations"].values():
        _assert_closed_descriptors(observation)

    before, after = report["outside_before"], report["outside_after"]
    assert type(before) is dict and before and before == after
    for relative, observation in before.items():
        path = PurePosixPath(relative)
        assert type(relative) is str and relative and not path.is_absolute() and ".." not in path.parts
        _sha256(observation["sha256"])
        assert type(observation["mtime_ns"]) is int and observation["mtime_ns"] > 0
    assert report["outside_unchanged"] is True and report["temporary_roots_removed"] is True
    assert report["temporary_files_remaining"] == 0

    assert set(report["modules"]) == set(MODULE_PATHS) and set(expected_hashes) == set(MODULE_PATHS)
    for name, relative in MODULE_PATHS.items():
        assert report["modules"][name] == {"path": "/app/" + relative, "sha256": _sha256(expected_hashes[name])}


def assert_single_owned_delay_container_cleaned(cleanup, *, resource_id):
    files.assert_owned_container_removed(cleanup, resource_id=resource_id)


# Pure assertion section ends here. Freeze this prefix before adding a fixture.
PROJECT_ROOT = files.PROJECT_ROOT
ASSERTION_FILE = PROJECT_ROOT / "artifacts/support-agent/S6/B07-L3c1-file-assertions.py"
ASSERTION_SHA256 = "0f15933e6c235318f5d8be03f8a874c930b50f3340661182dd6940d403c2ef4c"
PROGRAM = r'''
import errno,importlib,json,os,stat,sys,tempfile,time
from contextlib import contextmanager,nullcontext
from hashlib import sha256
from pathlib import Path
from uuid import uuid4
from techresearch.supportlab_delay import DelayConfigError,DelayFile

report={"schema_version":"supportlab-delay-file-linux-v1","purpose":"synthetic_linux_delay_file_io_only",
        "platform":sys.platform,"process_id":os.getpid(),"real_model_calls":False,"agent_database_access":False,
        "actual_http_delay_checked":False,"actual_worker_timeout_checked":False,"cases":{},
        "descriptor_observations":{},"failure_observations":{}}
stage="start"
PRIVATE="synthetic-private-linux-delay-error"

def body(instance,value=0):
    return json.dumps({"schema_version":"supportlab-delay-v1","instance_id":instance,"delay_ms":value},
                      separators=(',',':')).encode('utf-8')

def file_hash(path):
    return sha256(path.read_bytes()).hexdigest()

def refuse(operation,expected):
    try:
        operation()
    except DelayConfigError as exc:
        assert exc.code==expected and PRIVATE not in str(exc) and '/tmp/' not in str(exc)
        return exc.code
    raise AssertionError('delay_boundary_was_accepted')

def rejected(name,operation,expected):
    global stage
    stage=name
    code=refuse(operation,expected)
    report['cases'][name]={'passed':True,'error_code':code}
    return code

def fd_count():
    return len(os.listdir('/proc/self/fd'))

@contextmanager
def capture_descriptors(name):
    before=fd_count()
    original_open=os.open
    opened=[]
    def recording_open(*args,**kwargs):
        descriptor=original_open(*args,**kwargs)
        opened.append(descriptor)
        return descriptor
    os.open=recording_open
    try:
        yield
    finally:
        os.open=original_open
        closed=[]
        for descriptor in opened:
            try:
                os.fstat(descriptor)
            except OSError as exc:
                assert exc.errno==errno.EBADF
                closed.append(descriptor)
            else:
                raise AssertionError('product_descriptor_remained_open')
        after=fd_count()
        assert opened and after==before
        report['descriptor_observations'][name]={
            'opened_descriptor_ids':opened,'verified_closed_descriptor_ids':closed,
            'process_fd_count_before':before,'process_fd_count_after':after,
        }

def outside_snapshot(directory):
    return {path.relative_to(directory).as_posix():{'sha256':file_hash(path),'mtime_ns':path.stat().st_mtime_ns}
            for path in sorted(directory.rglob('*')) if path.is_file()}

try:
    assert sys.platform=='linux' and hasattr(os,'O_NOFOLLOW') and hasattr(os,'O_NONBLOCK')
    module=importlib.import_module('techresearch.supportlab_delay')
    report['modules']={'techresearch.supportlab_delay':{'path':module.__file__,'sha256':file_hash(Path(module.__file__))}}
    with tempfile.TemporaryDirectory(prefix='supportlab-delay-linux-') as temporary:
        root=Path(temporary)
        instance=uuid4().hex
        report['instance_id']=instance
        directory=root/'valid'
        target=directory/'delay.json'
        item=DelayFile(directory,instance)
        stage='create_zero_complete'
        item.create()
        assert json.loads(target.read_bytes())=={'schema_version':'supportlab-delay-v1','instance_id':instance,'delay_ms':0}
        assert sorted(path.name for path in directory.iterdir())==['delay.json']
        report['cases'][stage]={'passed':True,'error_code':None}

        stage='same_reader_observes_zero_fault_reset'
        selected_reader=id(item)
        with capture_descriptors('read_success'):
            first=item.read()
        with capture_descriptors('write_success'):
            item.set(5000)
        second=item.read()
        before=file_hash(target),target.stat().st_mtime_ns
        code=rejected('duplicate_keeps_bytes',item.create,'delay_exists')
        report['duplicate_observation']={
            'error_code':code,'delay_ms_after':item.read(),
            'before_sha256':before[0],'after_sha256':file_hash(target),
            'mtime_ns_before':before[1],'mtime_ns_after':target.stat().st_mtime_ns,
        }
        assert (file_hash(target),target.stat().st_mtime_ns)==before
        stage='same_reader_observes_zero_fault_reset'
        item.set(0)
        third=item.read()
        assert [first,second,third]==[0,5000,0] and all(type(value) is int for value in (first,second,third))
        report['observed_values_ms']=[first,second,third]
        report['same_reader_object']=id(item)==selected_reader
        report['cases']['same_reader_observes_zero_fault_reset']={'passed':True,'error_code':None}

        outside=root/'outside'
        outside.mkdir()
        external=outside/'external.json'
        external.write_bytes(body(instance))
        (outside/'sentinel.txt').write_bytes(b'outside-file-must-remain-unchanged')
        outside_names=sorted(path.relative_to(outside).as_posix() for path in outside.rglob('*'))
        report['outside_before']=outside_snapshot(outside)
        linked=root/'linked-directory'
        linked.symlink_to(outside,target_is_directory=True)
        for name,location in (('directory_symlink_rejected',linked),('ancestor_symlink_rejected',linked/'nested')):
            rejected(name,lambda p=location:DelayFile(p,instance).read(),'delay_path_invalid')
            rejected(name,lambda p=location:DelayFile(p,instance).set(5000),'delay_path_invalid')
            rejected(name,lambda p=location:DelayFile(p,instance).create(),'delay_path_invalid')

        link_root=root/'linked-file'
        link_root.mkdir()
        (link_root/'delay.json').symlink_to(external)
        linked_item=DelayFile(link_root,instance)
        rejected('file_symlink_rejected',linked_item.read,'delay_path_invalid')
        rejected('file_symlink_rejected',lambda:linked_item.set(5000),'delay_path_invalid')
        rejected('file_symlink_rejected',linked_item.create,'delay_path_invalid')

        hard_root=root/'hard-file'
        hard_root.mkdir()
        os.link(external,hard_root/'delay.json')
        hard_item=DelayFile(hard_root,instance)
        assert external.stat().st_nlink==2
        rejected('hardlink_rejected',hard_item.read,'delay_path_invalid')
        rejected('hardlink_rejected',lambda:hard_item.set(5000),'delay_path_invalid')

        fifo_root=root/'fifo'
        fifo_root.mkdir()
        fifo=fifo_root/'delay.json'
        os.mkfifo(fifo)
        fifo_item=DelayFile(fifo_root,instance)
        started=time.monotonic()
        code=rejected('fifo_rejected',fifo_item.read,'delay_path_invalid')
        rejected('fifo_rejected',lambda:fifo_item.set(5000),'delay_path_invalid')
        rejected('fifo_rejected',fifo_item.create,'delay_path_invalid')
        elapsed=time.monotonic()-started
        assert 0<=elapsed<1 and stat.S_ISFIFO(fifo.lstat().st_mode)
        report['fifo_observation']={'error_code':code,'elapsed_seconds':elapsed,'path_remains_fifo':stat.S_ISFIFO(fifo.lstat().st_mode)}

        limit_root=root/'byte-limits'
        limit_root.mkdir()
        limit=limit_root/'delay.json'
        limit_item=DelayFile(limit_root,instance)
        raw=body(instance)
        limit.write_bytes(b' '*(1024-len(raw))+raw)
        accepted_size=limit.stat().st_size
        accepted=limit_item.read()
        assert accepted_size==1024 and accepted==0
        report['cases']['maximum_bytes_accepted']={'passed':True,'error_code':None}
        limit.write_bytes(b' '*(1025-len(raw))+raw)
        rejected_size=limit.stat().st_size
        with capture_descriptors('read_oversize'):
            code=rejected('oversize_rejected',limit_item.read,'delay_config_invalid')
        report['byte_limits']={'accepted_bytes':accepted_size,'accepted_delay_ms':accepted,
                               'rejected_bytes':rejected_size,'rejected_error_code':code}
        stage='read_invalid_json_descriptor_cleanup'
        limit.write_bytes(b'{')
        with capture_descriptors('read_invalid_json'):
            refuse(limit_item.read,'delay_config_invalid')

        for case_name,name,mode,descriptor_name in (
            ('pre_replace_sync_error_keeps_old_bytes','file_fsync_before_replace','file',None),
            ('pre_replace_error_keeps_old_bytes','replace_before_publish','replace','write_before_publish_error'),
            ('post_replace_sync_error_keeps_new_bytes','directory_fsync_after_replace','directory','write_after_publish_error'),
        ):
            stage=case_name
            failure_root=root/name
            failure_item=DelayFile(failure_root,instance)
            failure_item.create()
            failure_target=failure_root/'delay.json'
            before_hash,before_value=file_hash(failure_target),failure_item.read()
            original_sync,original_replace=os.fsync,os.replace
            def failing_sync(descriptor,selected_mode=mode):
                selected=(stat.S_ISREG if selected_mode=='file' else stat.S_ISDIR)(os.fstat(descriptor).st_mode)
                if selected:
                    raise OSError(PRIVATE)
                return original_sync(descriptor)
            def failing_replace(*args,**kwargs):
                raise OSError(PRIVATE)
            try:
                if mode=='replace':
                    os.replace=failing_replace
                else:
                    os.fsync=failing_sync
                with capture_descriptors(descriptor_name) if descriptor_name is not None else nullcontext():
                    code=rejected(case_name,lambda:failure_item.set(5000),'delay_storage_error')
            finally:
                os.fsync,os.replace=original_sync,original_replace
            after_value=failure_item.read()
            observation={
                'error_code':code,'delay_ms_before':before_value,'delay_ms_after':after_value,
                'before_sha256':before_hash,'after_sha256':file_hash(failure_target),
                'temporary_files_remaining':len([path for path in failure_root.iterdir() if path.name!='delay.json']),
            }
            assert before_value==0 and observation['temporary_files_remaining']==0
            if mode=='directory':
                assert after_value==5000 and before_hash!=observation['after_sha256']
            else:
                assert after_value==0 and before_hash==observation['after_sha256']
            report['failure_observations'][name]=observation

        assert set(report['descriptor_observations'])=={
            'read_success','read_invalid_json','read_oversize','write_success','write_before_publish_error','write_after_publish_error',
        }
        report['cases']['read_descriptors_closed']={'passed':True,'error_code':None}
        report['cases']['write_descriptors_closed']={'passed':True,'error_code':None}
        stage='outside_unchanged'
        report['outside_after']=outside_snapshot(outside)
        assert report['outside_after']==report['outside_before']
        assert sorted(path.relative_to(outside).as_posix() for path in outside.rglob('*'))==outside_names
        report['outside_unchanged']=True
        report['temporary_files_remaining']=len(list(root.rglob('.delay-*.tmp')))
        assert report['temporary_files_remaining']==0
        report['cases']['temporary_files_removed']={'passed':True,'error_code':None}
        report['final_config']=json.loads(target.read_bytes())
        report['published_file_names']=sorted(path.name for path in directory.iterdir())
        stage='temporary_root_cleanup'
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
    functions = {
        node.name: ast.dump(node, include_attributes=False)
        for node in current.body if isinstance(node, ast.FunctionDef)
    }
    before = {node.name: ast.dump(node, include_attributes=False) for node in original.body if isinstance(node, ast.FunctionDef)}
    assert all(functions[name] == value for name, value in before.items())
    constants = {ast.dump(node, include_attributes=False) for node in current.body if isinstance(node, ast.Assign)}
    assert all(ast.dump(node, include_attributes=False) in constants for node in original.body if isinstance(node, ast.Assign))
    return {
        "snapshot_sha256": ASSERTION_SHA256, "function_ast_sha256": {
            name: sha256(value.encode()).hexdigest() for name, value in before.items()
        },
        "assertion_functions": sum(name.startswith("assert_") for name in before),
        "helper_functions": sum(not name.startswith("assert_") for name in before),
        "asts_unchanged": True,
        "parent_driver_sha256": PARENT_DRIVER_SHA256, "parent_assertions": files.frozen_proof(),
    }


class DelayFileCheck(files.FileCheck):
    def __init__(self, output):
        super().__init__(output)
        self.hashes = {name: sha256((PROJECT_ROOT / path).read_bytes()).hexdigest() for name, path in MODULE_PATHS.items()}
        self.record.update({
            "stage_scope": "B07-L3c1_linux_delay_file_io_only",
            "actual_http_delay_checked": False, "actual_worker_timeout_checked": False,
        })

    def inspect(self, identity):
        value = json.loads(self.docker("container", "inspect", "--format", files.INSPECT, identity).stdout)
        files.assert_owned_container(
            value, resource_id=value["Id"] if self.resource_id is None else self.resource_id,
            owner=self.owner, project=self.project, source=self.source,
            program_sha256=sha256(PROGRAM.encode()).hexdigest(),
        )
        return value

    def run(self):
        from datetime import UTC, datetime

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
            args = [
                "container", "create", "--pull=never", "--name", self.name,
                "--restart=no", "--network=none", "--read-only",
                "--tmpfs", "/tmp:rw,nosuid,nodev,noexec,size=16777216", "--pids-limit", "64", "--memory", "256m",
                "--mount", "type=bind,source=" + str(self.source) + ",target=/app/src,readonly",
                "--env", "PYTHONPATH=/app/src", "--env", "PYTHONDONTWRITEBYTECODE=1", "--env", "PYTHONUTF8=1",
            ]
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
            self.save("container-log.json", {
                "stdout_sha256": sha256(logs.stdout).hexdigest(), "stderr_sha256": sha256(logs.stderr).hexdigest(),
                "stderr_bytes": len(logs.stderr),
            })
            report = json.loads(logs.stdout)
            self.save("delay-file-boundaries.json", report)
            assert waited.stdout.strip() == b"0" and finished["exit_code"] == 0 and not logs.stderr
            assert_linux_delay_file_report(report, expected_hashes=self.hashes)
            assert self.hashes == {name: sha256((PROJECT_ROOT / path).read_bytes()).hexdigest() for name, path in MODULE_PATHS.items()}
            self.record["status"] = "passed_actual_linux_delay_file_boundaries"
        except BaseException as exc:
            self.record["status"] = "failed"
            self.record["failure"] = {"error_type": type(exc).__name__}
        finally:
            try:
                self.cleanup()
                if self.resource_id is not None:
                    assert_single_owned_delay_container_cleaned(self.record["cleanup"], resource_id=self.resource_id)
            except BaseException as exc:
                self.record["status"] = "failed_cleanup"
                self.record["cleanup"] = {"error_type": type(exc).__name__, "absence_verified": False, "resource_id": self.resource_id}
            self.record["finished_at"] = datetime.now(UTC).isoformat()
            self.save("acceptance.json", self.record)
            self.save("checksums.json", {
                path.relative_to(self.output).as_posix(): sha256(path.read_bytes()).hexdigest()
                for path in sorted(self.output.rglob("*")) if path.is_file() and path.name != "checksums.json"
            })
        print(json.dumps({
            "status": self.record["status"], "output": str(self.output),
            "cleanup": self.record["cleanup"]["absence_verified"],
        }))
        return 0 if self.record["status"] == "passed_actual_linux_delay_file_boundaries" else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    proof = frozen_proof()
    if not args.execute:
        print(json.dumps({
            "status": "dry_run_no_resources_created", "assertions": proof,
            "fixed_image": files.IMAGE_ID, "planned_containers": 1, "network": "none",
            "rootfs": "read_only", "source": "read_only", "tmpfs_bytes": 16777216,
            "planned_case_names": sorted(CASE_CODES), "real_model_calls": False,
            "agent_database_access": False, "actual_http_delay_checked": False,
            "actual_worker_timeout_checked": False,
        }))
        return 0
    allowed = (PROJECT_ROOT / "artifacts/support-agent/S6").resolve()
    if args.output is None:
        parser.error("--execute requires a fresh --output directory inside S6")
    output = args.output.resolve()
    if output == allowed or not output.is_relative_to(allowed) or output.exists():
        parser.error("--output must be a fresh directory strictly inside S6")
    output.mkdir(parents=True, exist_ok=False)
    return DelayFileCheck(output).run()


if __name__ == "__main__":
    raise SystemExit(main())
