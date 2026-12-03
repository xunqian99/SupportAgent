"""Actual standalone preparation CLI and existing-container read projection.

No lab binding, delay fault, model, database access or new Docker resource is
claimed. The runtime fixture is retained inside the fresh evidence directory.
"""

from __future__ import annotations

import argparse
import ast
import asyncio
import json
import os
import subprocess
import sys
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

from techresearch.supportlab_delay import DelayFile
from techresearch.supportlab_delay_host import DelayMountInspector
from techresearch.supportlab_host import DockerInspector, _full_id


def assert_cli_prepared(receipt, *, instance_id, driver_pid, runtime, control):
    assert receipt["exit_code"] == 0 and receipt["spawn_pid"] != driver_pid
    assert receipt["command"][1:5] == ["-m", "techresearch.cli", "support-lab-host", "prepare-delay"]
    assert receipt["stdout_json"] == {
        "schema_version": "supportlab-delay-preparation-v1", "instance_id": instance_id,
        "delay_ms": 0, "created": True,
    }
    assert receipt["stderr"] == "" and str(runtime) not in receipt["stdout"]
    assert str(control) not in receipt["stdout"]


def assert_duplicate_keeps_runtime(receipt, *, before, after, runtime, control):
    assert receipt["exit_code"] == 2 and receipt["stdout"] == ""
    assert receipt["stderr"].strip() == "下游配置当前不可用"
    assert str(runtime) not in receipt["stderr"] and str(control) not in receipt["stderr"]
    assert before == after and json.loads(after)["delay_ms"] == 5000
    assert not control.exists()


# Assertions above are frozen before adding the executable fixture below.
PROJECT_ROOT = Path(__file__).resolve().parents[2]
ASSERTIONS = PROJECT_ROOT / "artifacts/support-agent/S6/B07-L3c2-cli-assertions.py"
ASSERTION_HASH = "8906605bf2e04b501225ec3a81422cfcbfc9c56f335929b41d8f898cd628a6d1"


def frozen_proof():
    raw = ASSERTIONS.read_bytes()
    assert sha256(raw).hexdigest() == ASSERTION_HASH
    old, current = ast.parse(raw), ast.parse(Path(__file__).read_bytes())
    functions = {node.name: ast.dump(node, include_attributes=False)
                 for node in current.body if isinstance(node, ast.FunctionDef)}
    original = {node.name: ast.dump(node, include_attributes=False)
                for node in old.body if isinstance(node, ast.FunctionDef)}
    assert len(original) == 2 and all(functions[name] == value for name, value in original.items())
    return {"snapshot_sha256": ASSERTION_HASH, "assertion_functions": 2, "asts_unchanged": True}


def save(path, value):
    with path.open("x", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2)
        stream.write("\n")


def run_cli(instance, runtime, control):
    arguments = [sys.executable, "-m", "techresearch.cli", "support-lab-host", "prepare-delay",
                 "--instance-id", instance, "--delay-directory", str(runtime), "--control-root", str(control)]
    environment = dict(os.environ, PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1")
    process = subprocess.Popen(arguments, cwd=PROJECT_ROOT, env=environment, shell=False,
                               stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0)
    try:
        stdout, stderr = process.communicate(timeout=20)
    except BaseException:
        process.kill()
        process.communicate()
        raise
    return {"command": arguments, "spawn_pid": process.pid, "exit_code": process.returncode,
            "stdout": stdout.decode("utf-8"), "stderr": stderr.decode("utf-8"),
            "stdout_json": json.loads(stdout) if stdout.strip() else None}


async def actual_projection(identity):
    inspector = DockerInspector()
    before = await inspector.inspect_container(identity)
    value = await DelayMountInspector().inspect_mounts(identity)
    after = await inspector.inspect_container(identity)
    assert before == after and value["Id"] == identity
    return {"container_id": identity, "resource_state_preserved": True,
            "purpose": "existing_container_read_only_not_a_new_lab_binding",
            "mounts": [{"Type": item["Type"], "RW": item["RW"],
                        "source_sha256": sha256(item["Source"].encode()).hexdigest(),
                        "destination_sha256": sha256(item["Destination"].encode()).hexdigest()}
                       for item in value["Mounts"]]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--read-container-id")
    args = parser.parse_args()
    proof = frozen_proof()
    if not args.execute:
        print(json.dumps({"status": "dry_run_no_resources_created", "assertions": proof,
                          "actual_binding": False, "actual_F04": False}))
        return 0
    allowed = (PROJECT_ROOT / "artifacts/support-agent/S6").resolve()
    if args.output is None or args.read_container_id is None:
        parser.error("execution requires fresh S6 --output and explicit --read-container-id")
    output = args.output.resolve()
    if output == allowed or not output.is_relative_to(allowed) or output.exists():
        parser.error("--output must be fresh and strictly inside S6")
    identity = _full_id(args.read_container_id)
    output.mkdir(parents=True, exist_ok=False)
    driver_bytes = Path(__file__).read_bytes()
    (output / "driver.py").write_bytes(driver_bytes)
    (output / "assertions-first.py").write_bytes(ASSERTIONS.read_bytes())
    report = {"checked_at": datetime.now(UTC).isoformat(), "driver_pid": os.getpid(), "assertions": proof,
              "actual_new_binding_checked": False, "actual_F04_checked": False,
              "new_docker_resources": 0, "model_calls": False, "database_access": False,
              "runtime_fixture": "retained inside this evidence directory, never mounted"}
    try:
        instance, runtime, control = uuid4().hex, output / "runtime", output / "private-control"
        first = run_cli(instance, runtime, control)
        save(output / "first-cli.json", first)
        assert_cli_prepared(first, instance_id=instance, driver_pid=os.getpid(), runtime=runtime, control=control)
        assert DelayFile(runtime, instance).read() == 0 and not control.exists()
        DelayFile(runtime, instance).set(5000)
        before = (runtime / "delay.json").read_bytes()
        second = run_cli(instance, runtime, control)
        save(output / "duplicate-cli.json", second)
        assert_duplicate_keeps_runtime(second, before=before, after=(runtime / "delay.json").read_bytes(),
                                      runtime=runtime, control=control)
        report["projection"] = asyncio.run(actual_projection(identity))
        module_paths = ["src/techresearch/cli.py", "src/techresearch/supportlab_delay.py",
                        "src/techresearch/supportlab_delay_binding.py", "src/techresearch/supportlab_delay_host.py"]
        report["module_sha256"] = {rel: sha256((PROJECT_ROOT / rel).read_bytes()).hexdigest() for rel in module_paths}
        assert Path(__file__).read_bytes() == driver_bytes
        report["status"] = "passed_actual_preparation_cli_and_readonly_projection"
    except BaseException as exc:
        report["status"] = "failed"
        report["failure"] = {"error_type": type(exc).__name__}
    report["finished_at"] = datetime.now(UTC).isoformat()
    save(output / "acceptance.json", report)
    save(output / "checksums.json", {path.relative_to(output).as_posix(): sha256(path.read_bytes()).hexdigest()
                                    for path in sorted(output.rglob("*")) if path.is_file()})
    print(json.dumps({"status": report["status"], "output": str(output), "new_docker_resources": 0,
                      "actual_new_binding_checked": False, "actual_F04_checked": False}))
    return 0 if report["status"].startswith("passed_") else 1


if __name__ == "__main__":
    raise SystemExit(main())
