"""L3a Linux ManifestStore file-boundary assertions, frozen before the fixture.

Only synthetic files in an owned container's temporary filesystem are checked.
This is not a diagnosis, model, corpus-quality or host-CLI acceptance test.
"""

from __future__ import annotations

import argparse
import ast
import json
import re
import subprocess
import sys
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path, PureWindowsPath
from uuid import uuid4

IMAGE_ID = "sha256:1daacebfaf5a744a11bf9ab75b3477809ba0e56c0ddfdc116c779b057a45607a"
OWNER_LABEL = "techresearch.acceptance_owner"
PROJECT_LABEL = "com.docker.compose.project"
ROLE_LABEL = "techresearch.acceptance_role"
ROLE = "manifest-file-boundary"
MODULE_PATHS = {
    "techresearch.supportlab_manifest": "src/techresearch/supportlab_manifest.py",
    "techresearch.supportlab_control_files": "src/techresearch/supportlab_control_files.py",
}
CASE_CODES = {
    "publish_load_complete": None, "duplicate_keeps_bytes": "manifest_exists",
    "root_symlink_rejected": "control_path_invalid", "ancestor_symlink_rejected": "control_path_invalid",
    "manifest_symlink_rejected": "control_path_invalid", "directory_rejected": "control_path_invalid",
    "fifo_rejected": "control_path_invalid", "oversize_rejected": "manifest_invalid",
    "path_escape_rejected": "control_path_invalid",
}


def _full_id(value):
    assert type(value) is str and re.fullmatch(r"[0-9a-f]{64}", value)
    return value


def _source_options(source):
    path = Path(source).resolve()
    options = {str(path), path.as_posix()}
    windows = PureWindowsPath(str(path))
    if len(windows.drive) == 2 and windows.drive[1] == ":":
        suffix = windows.drive[0].lower() + "/" + "/".join(windows.parts[1:])
        options.update(prefix + suffix for prefix in ("/run/desktop/mnt/host/", "/host_mnt/", "/mnt/"))
    return options


def assert_fixed_linux_image(inspection):
    assert inspection == {"Id": IMAGE_ID, "Os": "linux"}


def assert_owned_container(inspection, *, resource_id, owner, project, source, program_sha256):
    assert inspection["Id"] == _full_id(resource_id) and inspection["Image"] == IMAGE_ID
    assert re.fullmatch(r"[0-9a-f]{32}", owner) and project == "supportlab-file-" + owner[:12]
    assert inspection["labels"] == {OWNER_LABEL: owner, PROJECT_LABEL: project, ROLE_LABEL: ROLE}
    host = inspection["host"]
    assert host["readonly"] is True and host["network"] == "none" and host["restart"] in {"no", ""}
    assert host["privileged"] is False and not host["devices"] and not host["volumes_from"]
    assert host["pid_mode"] != "host" and not host["cap_add"] and not host["binds"]
    assert set(host["tmpfs"]) == {"/tmp"}
    assert {"rw", "nosuid", "nodev", "noexec", "size=16777216"} <= set(host["tmpfs"]["/tmp"].split(","))
    mounts = inspection["mounts"]
    assert not any(row["Type"] == "volume" for row in mounts)
    binds = [row for row in mounts if row["Type"] == "bind"]
    assert len(binds) == 1 and binds[0]["Destination"] == "/app/src" and binds[0]["RW"] is False
    assert binds[0]["Source"] in _source_options(source)
    assert all(row["Type"] == "bind" or (row["Type"] == "tmpfs" and row["Destination"] == "/tmp") for row in mounts)
    assert not inspection["ports"]
    # This immutable image carries a public GPG fingerprint. Require its exact
    # observed base metadata and the three explicitly injected Python settings.
    assert set(inspection["environment_names"]) == {
        "GPG_KEY", "LANG", "PATH", "PYTHONUNBUFFERED", "PYTHON_SHA256", "PYTHON_VERSION",
        "PYTHONPATH", "PYTHONDONTWRITEBYTECODE", "PYTHONUTF8",
    }
    assert len(inspection["environment_names"]) == 9
    command = inspection["command"]
    assert len(command) == 3 and command[:2] == ["python", "-c"]
    assert sha256(command[2].encode()).hexdigest() == program_sha256


def assert_linux_file_report(report, *, expected_hashes):
    assert report["schema_version"] == "supportlab-manifest-file-boundary-v1"
    assert report["purpose"] == "synthetic_linux_file_io_only" and report["platform"] == "linux"
    assert report["real_model_calls"] is False and report["agent_database_access"] is False
    assert set(report["cases"]) == set(CASE_CODES)
    for name, code in CASE_CODES.items():
        assert report["cases"][name] == {"passed": True, "error_code": code}
    assert report["outside_unchanged"] is True and report["temporary_roots_removed"] is True
    assert set(report["modules"]) == set(MODULE_PATHS)
    for name, relative in MODULE_PATHS.items():
        assert report["modules"][name] == {"path": "/app/" + relative, "sha256": expected_hashes[name]}


def assert_owned_container_removed(cleanup, *, resource_id):
    assert cleanup == {"resource_id": _full_id(resource_id), "ownership_checked": True,
                       "removed": True, "absence_verified": True}


# The assertions above were copied and hashed before adding this fixture.
PROJECT_ROOT = Path(__file__).resolve().parents[2]
ASSERTION_FILE = PROJECT_ROOT / "artifacts/support-agent/S6/B07-L3a-file-assertions-v2.py"
ASSERTION_SHA256 = "233df1983ee7092f766020d4aac4a76a15e8b14e2a39e2f6ad82efae297ab291"
PROGRAM = r'''
import importlib, json, os, sys, tempfile
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from uuid import uuid4
from techresearch.supportlab_manifest import LabControlError, LabManifest
from techresearch.supportlab_control_files import ManifestStore

report = {"schema_version":"supportlab-manifest-file-boundary-v1", "purpose":"synthetic_linux_file_io_only",
          "platform":sys.platform, "real_model_calls":False, "agent_database_access":False, "cases":{}}
stage = "start"

def item():
    return LabManifest.model_validate_json(json.dumps({
        "schema_version":"supportlab-control-manifest-v1", "instance_id":uuid4().hex,
        "project":"supportlab-file-check", "environment_id":"supportlab-file-check", "owner_id":str(uuid4()),
        "queue":"supportlab.file-check", "worker_name":"supportlab@file-check", "daemon_id":"synthetic-file-fixture",
        "network_id":"f"*64, "created_at":datetime.now(UTC).isoformat(),
        "resources":{role:{"container_id":format(i,"064x"),"image_id":"sha256:"+format(i+20,"064x")}
                     for i,role in enumerate(("api","mcp","worker","redis","postgres","downstream"),1)},
    }))

def rejected(name, operation, expected):
    global stage
    stage = name
    try:
        operation()
    except LabControlError as exc:
        assert exc.code == expected
        report["cases"][name] = {"passed":True,"error_code":exc.code}
        return
    raise AssertionError("file_boundary_was_not_rejected")

try:
    assert sys.platform == "linux" and hasattr(os,"O_NOFOLLOW")
    report["modules"] = {}
    for name in ("techresearch.supportlab_manifest","techresearch.supportlab_control_files"):
        module = importlib.import_module(name)
        report["modules"][name] = {"path":module.__file__,"sha256":sha256(Path(module.__file__).read_bytes()).hexdigest()}
    with tempfile.TemporaryDirectory(prefix="supportlab-manifest-file-") as temporary:
        root = Path(temporary)
        stage = "publish_load_complete"
        manifest = item()
        store = ManifestStore(root/"valid")
        store.save(manifest)
        target = root/"valid"/manifest.instance_id/"manifest.json"
        original, modified = target.read_bytes(), target.stat().st_mtime_ns
        assert json.loads(original) == manifest.model_dump(mode="json")
        assert store.load(manifest.instance_id) == manifest
        assert [p.name for p in target.parent.iterdir()] == ["manifest.json"]
        report["cases"][stage] = {"passed":True,"error_code":None}
        rejected("duplicate_keeps_bytes", lambda:store.save(manifest), "manifest_exists")
        assert target.read_bytes() == original and target.stat().st_mtime_ns == modified

        outside = root/"outside"
        outside.mkdir()
        alias = root/"linked-root"
        alias.symlink_to(outside,target_is_directory=True)
        rejected("root_symlink_rejected",lambda:ManifestStore(alias).save(item()),"control_path_invalid")
        assert list(outside.iterdir()) == []
        rejected("ancestor_symlink_rejected",lambda:ManifestStore(alias/"nested-root").save(item()),"control_path_invalid")
        assert list(outside.iterdir()) == []

        external = root/"external.json"
        external.write_bytes(original)
        external_before = external.read_bytes(), external.stat().st_mtime_ns
        linked = root/"linked-manifest"/manifest.instance_id
        linked.mkdir(parents=True)
        (linked/"manifest.json").symlink_to(external)
        rejected("manifest_symlink_rejected",lambda:ManifestStore(linked.parent).load(manifest.instance_id),"control_path_invalid")
        assert (external.read_bytes(),external.stat().st_mtime_ns) == external_before

        for kind in ("directory","fifo","oversize"):
            invalid = root/kind/manifest.instance_id/"manifest.json"
            invalid.parent.mkdir(parents=True)
            if kind == "directory": invalid.mkdir()
            elif kind == "fifo": os.mkfifo(invalid)
            else: invalid.write_bytes(b"x"*65537)
            code = "manifest_invalid" if kind == "oversize" else "control_path_invalid"
            rejected(kind+"_rejected",lambda p=invalid:ManifestStore(p.parent.parent).load(manifest.instance_id),code)
        rejected("path_escape_rejected",lambda:store.load("../outside"),"control_path_invalid")
        assert list(outside.iterdir()) == []
        report["outside_unchanged"] = True
    report["temporary_roots_removed"] = not root.exists()
    assert report["temporary_roots_removed"] is True
    print(json.dumps(report,allow_nan=False))
except BaseException as exc:
    print(json.dumps({"status":"failed","stage":stage,"error_type":type(exc).__name__}))
    raise SystemExit(2)
'''

INSPECT = r'''{"Id":{{json .Id}},"Image":{{json .Image}},"running":{{json .State.Running}},"exit_code":{{json .State.ExitCode}},"labels":{"techresearch.acceptance_owner":{{json (index .Config.Labels "techresearch.acceptance_owner")}},"com.docker.compose.project":{{json (index .Config.Labels "com.docker.compose.project")}},"techresearch.acceptance_role":{{json (index .Config.Labels "techresearch.acceptance_role")}}},"host":{"readonly":{{json .HostConfig.ReadonlyRootfs}},"network":{{json .HostConfig.NetworkMode}},"restart":{{json .HostConfig.RestartPolicy.Name}},"privileged":{{json .HostConfig.Privileged}},"devices":{{json .HostConfig.Devices}},"volumes_from":{{json .HostConfig.VolumesFrom}},"pid_mode":{{json .HostConfig.PidMode}},"cap_add":{{json .HostConfig.CapAdd}},"binds":{{json .HostConfig.Binds}},"tmpfs":{{json .HostConfig.Tmpfs}}},"mounts":{{json .Mounts}},"ports":{{json .NetworkSettings.Ports}},"environment_names":[{{range $i,$value := .Config.Env}}{{if $i}},{{end}}{{json (index (split $value "=") 0)}}{{end}}],"command":{{json .Config.Cmd}}}'''


def frozen_proof():
    raw = ASSERTION_FILE.read_bytes()
    assert sha256(raw).hexdigest() == ASSERTION_SHA256
    before, after = ast.parse(raw), ast.parse(Path(__file__).read_bytes())
    functions = {node.name: ast.dump(node,include_attributes=False) for node in after.body if isinstance(node,ast.FunctionDef)}
    original = {node.name: ast.dump(node,include_attributes=False) for node in before.body if isinstance(node,ast.FunctionDef)}
    assert all(functions[name] == value for name,value in original.items())
    constants = {ast.dump(node,include_attributes=False) for node in after.body if isinstance(node,ast.Assign)}
    assert all(ast.dump(node,include_attributes=False) in constants for node in before.body if isinstance(node,ast.Assign))
    return {"snapshot_sha256":ASSERTION_SHA256,"frozen_functions":len(original),"asts_unchanged":True}


class FileCheck:
    def __init__(self, output):
        self.output, self.owner = output, uuid4().hex
        self.project = "supportlab-file-"+self.owner[:12]
        self.name, self.resource_id = self.project+"-io", None
        self.source = PROJECT_ROOT/"src"
        self.create_attempted = False
        self.hashes = {name:sha256((PROJECT_ROOT/path).read_bytes()).hexdigest() for name,path in MODULE_PATHS.items()}
        self.record = {"status":"running","owner":self.owner,"project":self.project,"role":ROLE,
                       "created_at":datetime.now(UTC).isoformat(),"real_model_calls":False,"agent_database_access":False}

    def save(self, name, value):
        target = self.output/name
        target.parent.mkdir(parents=True,exist_ok=True)
        target.write_text(json.dumps(value,ensure_ascii=False,indent=2,allow_nan=False)+"\n",encoding="utf-8")

    def docker(self, *args, check=True):
        result = subprocess.run(["docker",*args],capture_output=True,timeout=30,
                                creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0)
        if len(result.stdout)>1024*1024 or len(result.stderr)>8192:
            raise RuntimeError("owned_docker_output_exceeded")
        if check and result.returncode:
            self.save("docker-failure.json",{"operation":list(args[:2]),"returncode":result.returncode,
                                             "stdout_sha256":sha256(result.stdout).hexdigest(),"stderr_sha256":sha256(result.stderr).hexdigest()})
            raise RuntimeError("owned_docker_command_failed")
        return result

    def inspect(self, identity):
        value = json.loads(self.docker("container","inspect","--format",INSPECT,identity).stdout)
        assert_owned_container(value,resource_id=value["Id"] if self.resource_id is None else self.resource_id,
                               owner=self.owner,project=self.project,source=self.source,program_sha256=sha256(PROGRAM.encode()).hexdigest())
        return value

    def recover_identity(self):
        # A create CLI timeout does not establish that the daemon did nothing.
        # The generated name is used only to recover this run's verified full ID.
        value = self.inspect(self.name)
        self.resource_id = value["Id"]
        self.record["resource_id"] = self.resource_id
        self.save("identity-recovered.json",value)

    def cleanup(self):
        if self.resource_id is None:
            if self.create_attempted:
                self.recover_identity()
            else:
                self.record["cleanup"] = {"created":False,"absence_verified":True}
                return
        before = self.inspect(self.resource_id)
        self.save("inspection-before-cleanup.json",before)
        if before["running"]:
            self.docker("container","kill",self.resource_id,check=False)
        stopped = self.inspect(self.resource_id)
        assert stopped["running"] is False
        self.docker("container","rm",self.resource_id)
        absent = self.docker("container","ls","--all","--no-trunc","--filter","id="+self.resource_id,"--format","{{.ID}}")
        assert absent.stdout.strip() == b""
        self.record["cleanup"] = {"resource_id":self.resource_id,"ownership_checked":True,"removed":True,"absence_verified":True}
        assert_owned_container_removed(self.record["cleanup"],resource_id=self.resource_id)

    def run(self):
        try:
            self.save("assertion-proof.json",frozen_proof())
            image = json.loads(self.docker("image","inspect","--format",'{"Id":{{json .Id}},"Os":{{json .Os}}}',IMAGE_ID).stdout)
            assert_fixed_linux_image(image)
            self.save("image.json",image)
            self.save("source-hashes.json",self.hashes)
            self.create_attempted = True
            args = ["container","create","--pull=never","--name",self.name,"--restart=no","--network=none","--read-only",
                    "--tmpfs","/tmp:rw,nosuid,nodev,noexec,size=16777216","--pids-limit","64","--memory","256m",
                    "--mount","type=bind,source="+str(self.source)+",target=/app/src,readonly",
                    "--env","PYTHONPATH=/app/src","--env","PYTHONDONTWRITEBYTECODE=1","--env","PYTHONUTF8=1"]
            for key,value in ((OWNER_LABEL,self.owner),(PROJECT_LABEL,self.project),(ROLE_LABEL,ROLE)):
                args.extend(("--label",key+"="+value))
            result = self.docker(*args,IMAGE_ID,"python","-c",PROGRAM)
            self.resource_id = _full_id(result.stdout.decode().strip())
            self.record["resource_id"] = self.resource_id
            self.save("inspection-created.json",self.inspect(self.resource_id))
            self.docker("container","start",self.resource_id)
            result = self.docker("container","wait",self.resource_id)
            self.save("container-exit.json",{"wait_exit_code":result.stdout.decode().strip()})
            finished = self.inspect(self.resource_id)
            self.save("inspection-finished.json",finished)
            logs = self.docker("container","logs",self.resource_id)
            self.save("container-log.json",{"stdout_sha256":sha256(logs.stdout).hexdigest(),"stderr_sha256":sha256(logs.stderr).hexdigest(),
                                             "stderr_bytes":len(logs.stderr)})
            report = json.loads(logs.stdout)
            self.save("file-boundaries.json",report)
            assert result.stdout.strip() == b"0" and finished["exit_code"] == 0 and not logs.stderr
            assert_linux_file_report(report,expected_hashes=self.hashes)
            assert self.hashes == {name:sha256((PROJECT_ROOT/path).read_bytes()).hexdigest() for name,path in MODULE_PATHS.items()}
            self.record["status"] = "passed_actual_linux_manifest_file_boundaries"
        except BaseException as exc:
            self.record["status"] = "failed"
            self.record["failure"] = {"error_type":type(exc).__name__}
        finally:
            try:
                self.cleanup()
            except BaseException as exc:
                self.record["status"] = "failed_cleanup"
                self.record["cleanup"] = {"error_type":type(exc).__name__,"absence_verified":False,"resource_id":self.resource_id}
            self.record["finished_at"] = datetime.now(UTC).isoformat()
            self.save("acceptance.json",self.record)
            self.save("checksums.json",{path.relative_to(self.output).as_posix():sha256(path.read_bytes()).hexdigest()
                                        for path in sorted(self.output.rglob("*")) if path.is_file() and path.name != "checksums.json"})
        print(json.dumps({"status":self.record["status"],"output":str(self.output),"cleanup":self.record["cleanup"]["absence_verified"]}))
        return 0 if self.record["status"] == "passed_actual_linux_manifest_file_boundaries" else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute",action="store_true")
    parser.add_argument("--output",type=Path)
    args = parser.parse_args()
    proof = frozen_proof()
    if not args.execute:
        print(json.dumps({"status":"dry_run_no_resources_created","assertions":proof,"fixed_image":IMAGE_ID,
                          "planned_containers":1,"network":"none","real_model_calls":False,"agent_database_access":False}))
        return 0
    allowed = (PROJECT_ROOT/"artifacts/support-agent/S6").resolve()
    if args.output is None:
        parser.error("--execute requires a new --output directory inside S6")
    output = args.output.resolve()
    if output == allowed or not output.is_relative_to(allowed) or output.exists():
        parser.error("--output must be a fresh directory strictly inside S6")
    output.mkdir(parents=True,exist_ok=False)
    return FileCheck(output).run()


if __name__ == "__main__":
    raise SystemExit(main())
