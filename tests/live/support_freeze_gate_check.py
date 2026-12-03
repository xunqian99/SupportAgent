"""Opt-in real CLI checks on the unchanged, unreviewed 60-case dataset.

Default execution only prints the plan. Explicit execution starts five isolated
CLI children with unusable DB settings and empty provider/MCP configuration.
No dataset is signed and no valid freeze or quality result is generated.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from collections import Counter
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path

ROOT = Path(__file__).absolute().parents[2]
CANDIDATES = ROOT / "data/support-agent/evaluation/candidates-v2.jsonl"
CHILD_DEADLINE_SECONDS = 90
EXPECTED_SUMMARY_FIELDS = {
    "status", "schema_version", "dataset", "split", "cases", "freeze_checked",
    "formal_ready", "runtime_verified",
}


def stamp():
    return datetime.now(UTC).isoformat()


def digest(raw):
    return sha256(raw).hexdigest()


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                      allow_nan=False).encode("utf-8")


def assert_real_candidates_unreviewed(cases):
    assert type(cases) is list and len(cases) == 60
    assert Counter(case["split"] for case in cases) == {"dev": 30, "holdout": 30}
    assert sum(case["category"] == "doc_qa" for case in cases) == 24
    assert sum(case["category"] == "diagnosis" for case in cases) == 24
    assert all(case.get("candidate_generated") is True and case.get("human_reviewed") is False
               and case.get("reviewer") is None and case.get("reviewed_at") is None
               and case.get("expected_chunk_ids") == [] and not case.get("gold_bindings") for case in cases)


def assert_candidate_gate_summary(value, dataset_fingerprint):
    assert type(value) is dict and set(value) == EXPECTED_SUMMARY_FIELDS
    assert value["status"] == "candidate_validated" and value["schema_version"] == "support-agent-eval-v1"
    assert value["dataset"] == dataset_fingerprint and value["split"] == "dev"
    assert type(value["cases"]) is int and value["cases"] == 30
    assert value["formal_ready"] is False and value["runtime_verified"] is False
    assert value["freeze_checked"] is False


def assert_expected_rejection(returncode, stdout, stderr, rejection):
    assert returncode == 2 and stdout.strip() == b""
    assert b"Traceback" not in stderr and stderr.strip()
    message = stderr.decode("utf-8", errors="strict")
    if rejection == "human_review_required":
        assert "人工" in message or "未人审" in message
        assert "尚未接通" not in message
    else:
        assert rejection == "existing_output" and "已存在" in message


def file_fact(path):
    raw, metadata = path.read_bytes(), path.stat()
    return {"sha256": digest(raw), "byte_size": len(raw), "mtime_ns": metadata.st_mtime_ns}


def implementation_facts():
    paths = [CANDIDATES, Path(__file__).absolute(), ROOT / "pyproject.toml", ROOT / "uv.lock",
             *sorted((ROOT / "src").rglob("*.py"))]
    facts = {path.relative_to(ROOT).as_posix(): file_fact(path) for path in paths}
    assert {
        "src/techresearch/cli.py", "src/techresearch/support/evaluation.py",
        "src/techresearch/support/experiment_config.py",
    } <= facts.keys()
    return facts


def child_environment():
    # An allowlist prevents inheriting arbitrary provider, tracing, MCP/control
    # directories or application connection settings from the invoking shell.
    allowed = {
        "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "PATH", "TEMP", "TMP",
        "USERPROFILE", "APPDATA", "LOCALAPPDATA", "PROGRAMDATA",
        "PROCESSOR_ARCHITECTURE", "NUMBER_OF_PROCESSORS", "LANG", "LC_ALL",
    }
    env = {key: value for key, value in os.environ.items() if key.upper() in allowed}
    for key in (
        "DASHSCOPE_API_KEY", "TAVILY_API_KEY", "GITHUB_PERSONAL_ACCESS_TOKEN",
        "LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY", "OPENAI_API_KEY", "ANTHROPIC_API_KEY",
    ):
        env[key] = ""
    env.update({
        "DATABASE_URL": "unavailable-freeze-gate-sentinel",
        "RESEARCH_TEST_DATABASE_URL": "unavailable-freeze-gate-sentinel",
        "REDIS_URL": "unavailable-freeze-gate-sentinel",
        "SUPPORT_ENVIRONMENTS": "[]", "SUPPORT_MCP_CONNECTIONS": "[]",
        "GITHUB_MCP_COMMAND": "", "LANGFUSE_TRACING_ENABLED": "false",
        "OTEL_SDK_DISABLED": "true", "PYTHONUTF8": "1", "PYTHONUNBUFFERED": "1",
        "PYTHONDONTWRITEBYTECODE": "1", "PYTHONPATH": str(ROOT / "src"),
    })
    return env


def guarded_output(requested):
    allowed = (ROOT / "artifacts/support-agent/S6").resolve(strict=True)
    original = Path(requested)
    output = original.resolve()
    # Direct children keep the run outside every previously preserved S6 tree.
    if (output.parent != allowed or output == allowed or original.exists()
            or original.is_symlink() or original.is_junction()):
        raise ValueError("fresh_direct_child_of_S6_required")
    return output


class FreezeGateAcceptance:
    def __init__(self, output):
        self.output = output
        self.children = []
        self.before = None
        self.inputs_before = None
        self.stage = "initialization"
        self.result = {
            "schema_version": "support-freeze-gate-live-acceptance-v1",
            "status": "running", "started_at": stamp(),
            "scope": "real_cli_gates_on_unreviewed_candidates_not_quality_or_runtime_verification",
            "valid_database_configuration_supplied": False,
            "provider_environment_keys": "empty", "registered_mcp_configuration": "empty",
            "human_signatures_created": False, "valid_freeze_created": False,
            "checks": [], "cli_processes": [], "children_exited": False,
        }

    def save(self, name, value):
        path = self.output / name
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("x", encoding="utf-8") as stream:
            json.dump(value, stream, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False)
            stream.write("\n")

    def progress(self, event, **facts):
        value = {"observed_at": stamp(), "stage": self.stage, "event": event, **facts}
        with (self.output / "progress.jsonl").open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(value, ensure_ascii=False, sort_keys=True) + "\n")
        print(json.dumps(value, ensure_ascii=False), flush=True)

    def checked(self, name):
        self.result["checks"].append({"name": name, "status": "passed"})
        self.progress("check_passed", name=name)

    def run_cli(self, name, arguments, *, expected_rejection=None):
        env = child_environment()
        executable = sys.executable
        if sys.platform == "win32":
            executable = sys._base_executable
            env["__PYVENV_LAUNCHER__"] = sys.executable
        command = [executable, "-X", "utf8", "-m", "techresearch.cli", *arguments]
        started, deadline = stamp(), time.monotonic() + CHILD_DEADLINE_SECONDS
        self.progress("independent_cli_started", name=name)
        process = subprocess.Popen(
            command, cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
        )
        self.children.append(process)
        stdout = stderr = b""
        timed_out = False
        try:
            while True:
                try:
                    stdout, stderr = process.communicate(timeout=min(15, max(1, deadline - time.monotonic())))
                    break
                except subprocess.TimeoutExpired:
                    if time.monotonic() >= deadline:
                        timed_out = True
                        process.kill()
                        stdout, stderr = process.communicate(timeout=10)
                        break
                    self.progress("independent_cli_still_running", name=name, pid=process.pid)
        finally:
            if process.poll() is None:
                process.kill()
                stdout, stderr = process.communicate(timeout=10)
        receipt = {
            "name": name, "entrypoint": "python -m techresearch.cli", "arguments": arguments,
            "pid": process.pid, "driver_pid": os.getpid(), "returncode": process.returncode,
            "exited": process.poll() is not None, "timed_out": timed_out,
            "started_at": started, "finished_at": stamp(),
            "stdout_sha256": digest(stdout), "stderr_sha256": digest(stderr),
            "stdout_bytes": len(stdout), "stderr_bytes": len(stderr),
            "stdout_json": None, "stderr_contains_traceback": b"Traceback" in stderr,
            "expected_classification": expected_rejection or "candidate_validated",
            "observed_classification": "unverified",
        }
        # Persist only recognized candidate-summary fields. Unexpected output
        # and all stderr remain in memory; their raw bytes are represented by hashes.
        try:
            assert not timed_out and receipt["exited"] and process.pid != os.getpid()
            if expected_rejection is not None:
                assert_expected_rejection(process.returncode, stdout, stderr, expected_rejection)
                receipt["observed_classification"] = expected_rejection
            else:
                assert process.returncode == 0 and b"Traceback" not in stderr
                value = json.loads(stdout.decode("utf-8", errors="strict"))
                assert_candidate_gate_summary(value, self.dataset_fingerprint)
                receipt["stdout_json"] = value
                receipt["observed_classification"] = "candidate_validated"
        finally:
            self.result["cli_processes"].append(receipt)
            self.save("receipts/" + name + ".json", receipt)
        return receipt

    def input_facts(self):
        return {path.relative_to(self.output).as_posix(): file_fact(path)
                for path in (self.empty_actual, self.marker)}

    def exercise(self):
        self.stage = "original_inputs"
        self.before = implementation_facts()
        self.save("original-files-before.json", self.before)
        raw = CANDIDATES.read_text(encoding="utf-8")
        cases = [json.loads(line) for line in raw.splitlines() if line.strip()]
        assert_real_candidates_unreviewed(cases)
        self.dataset_fingerprint = digest(canonical(cases))
        self.result.update(candidate_cases=60, dev_cases=30, holdout_cases=30,
                           dataset_fingerprint=self.dataset_fingerprint,
                           candidate_sha256=self.before[CANDIDATES.relative_to(ROOT).as_posix()]["sha256"],
                           implementation_python_files=sum(name.startswith("src/") for name in self.before))
        self.empty_actual = self.output / "inputs/empty-actual.json"
        self.save("inputs/empty-actual.json", {})
        self.marker = self.output / "existing-output.json"
        with self.marker.open("xb") as stream:
            stream.write(b"pre-existing output for no-overwrite CLI gate\n")
        self.inputs_before = self.input_facts()
        self.save("owned-inputs-before.json", self.inputs_before)
        self.forbidden_outputs = [self.output / name for name in (
            "candidate-must-not-write.json", "execute-must-not-write.json",
            "freeze-must-not-write.json", "holdout-must-not-write.json",
        )]
        dataset_args = ["--dataset", str(CANDIDATES)]

        self.stage = "candidate_dev_preflight"
        self.run_cli("01-candidate-dev", ["support-evaluate", *dataset_args, "--split", "dev",
                     "--allow-unreviewed", "--output", str(self.forbidden_outputs[0])])
        assert not self.forbidden_outputs[0].exists()
        self.checked("real60_dev30_candidate_only_not_formal_or_runtime_ready")

        self.stage = "execute_human_review_gate"
        self.run_cli("02-execute-human-review", ["support-evaluate", *dataset_args, "--split", "dev",
                     "--execute", "--username", "isolated-gate-no-db",
                     "--output", str(self.forbidden_outputs[1])], expected_rejection="human_review_required")
        assert not self.forbidden_outputs[1].exists()
        self.checked("execute_refuses_real_unreviewed_cases_before_unconnected_executor")

        self.stage = "freeze_human_review_gate"
        self.run_cli("03-freeze-human-review", ["support-freeze", *dataset_args,
                     "--actual", str(self.empty_actual), "--output", str(self.forbidden_outputs[2])],
                     expected_rejection="human_review_required")
        assert not self.forbidden_outputs[2].exists()
        self.checked("freeze_refuses_unreviewed_dataset_not_a_test_of_empty_config_schema")

        self.stage = "holdout_candidate_gate"
        self.run_cli("04-holdout-unreviewed", ["support-evaluate", *dataset_args, "--split", "holdout",
                     "--allow-unreviewed", "--output", str(self.forbidden_outputs[3])],
                     expected_rejection="human_review_required")
        assert not self.forbidden_outputs[3].exists()
        self.checked("holdout_refuses_unreviewed_candidate_mode")

        self.stage = "existing_output_preflight"
        absent_dataset = self.output / "nonexistent-dataset.jsonl"
        absent_config = self.output / "nonexistent-config.json"
        assert not absent_dataset.exists() and not absent_config.exists()
        self.run_cli("05-existing-output", ["support-freeze", "--dataset", str(absent_dataset),
                     "--actual", str(absent_config), "--output", str(self.marker)],
                     expected_rejection="existing_output")
        assert not absent_dataset.exists() and not absent_config.exists()
        assert self.input_facts() == self.inputs_before
        self.checked("existing_output_rejected_before_missing_inputs_marker_hash_and_mtime_preserved")
        self.result["status"] = "passed_real_cli_unreviewed_and_no_overwrite_gates"

    def run(self):
        try:
            self.exercise()
        except BaseException as exc:
            self.result.update(status="failed", failed_stage=self.stage, error_type=type(exc).__name__)
            self.progress("driver_failed", error_type=type(exc).__name__)
        finally:
            cleanup_errors = []
            for child in self.children:
                try:
                    if child.poll() is None:
                        child.kill()
                    child.communicate(timeout=10)
                except BaseException as exc:
                    cleanup_errors.append(type(exc).__name__)
            self.result["children_exited"] = all(child.poll() is not None for child in self.children)
            if cleanup_errors or not self.result["children_exited"]:
                self.result.update(status="failed", cleanup_error_types=cleanup_errors)
            try:
                if self.before is not None:
                    after = implementation_facts()
                    self.save("original-files-after.json", after)
                    assert after == self.before
                    self.result["candidate_and_implementation_hashes_mtimes_unchanged"] = True
                if self.inputs_before is not None:
                    after_inputs = self.input_facts()
                    self.save("owned-inputs-after.json", after_inputs)
                    assert after_inputs == self.inputs_before
                if hasattr(self, "forbidden_outputs"):
                    assert all(not path.exists() and not path.is_symlink() for path in self.forbidden_outputs)
            except BaseException as exc:
                self.result.update(status="failed", integrity_error_type=type(exc).__name__)
            self.result.update(finished_at=stamp(),
                               cleanup="only_owned_children_reaped_no_existing_sources_or_services_modified")
            self.progress("driver_finished", status=self.result["status"])
            self.save("acceptance.json", self.result)
            self.save("checksums.json", {
                path.relative_to(self.output).as_posix(): digest(path.read_bytes())
                for path in sorted(self.output.rglob("*"))
                if path.is_file() and path.name != "checksums.json"
            })
        return 0 if self.result["status"] == "passed_real_cli_unreviewed_and_no_overwrite_gates" else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if not args.execute:
        print(json.dumps({
            "status": "dry_run_plan_only_no_files_read_or_written_no_children_started",
            "planned_cli_children": 5, "candidate_source": "data/support-agent/evaluation/candidates-v2.jsonl",
            "plan": ["dev_candidate_summary", "execute_human_review_rejection", "freeze_human_review_rejection",
                     "holdout_candidate_rejection", "existing_output_before_missing_inputs"],
            "runtime_configuration_verification": False, "quality_experiment": False,
        }))
        return 0
    if args.output is None:
        parser.error("--execute requires a fresh S6 --output directory")
    try:
        output = guarded_output(args.output)
        output.mkdir(exist_ok=False)
    except (OSError, ValueError) as exc:
        print(json.dumps({"status": "output_preflight_failed", "error_type": type(exc).__name__}))
        return 2
    return FreezeGateAcceptance(output).run()


if __name__ == "__main__":
    raise SystemExit(main())
