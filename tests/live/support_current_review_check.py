"""Read-only actual export of unsigned current-index review material.

Assertions are frozen before resource-free fixture wiring. Never call a model.
"""
from __future__ import annotations

import argparse
import ast
import json
import os
import re
import subprocess
import sys
import time
from copy import deepcopy
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path

from sqlalchemy import create_engine, func, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker

from techresearch.storage import (
    SupportArtifact,
    SupportChunk,
    SupportIngestionJob,
    SupportIngestionOutbox,
    SupportSource,
    SupportSourceVersion,
    User,
)
from techresearch.support.current_review import (
    SupportCurrentReviewService,
    validate_current_review_packet,
    write_current_review_packet,
)
from techresearch.support.evaluation import load_support_cases
from techresearch.support.review import _fingerprint

ROOT = Path(__file__).resolve().parents[2]
ORIGIN = ROOT / "artifacts/support-agent/S6/B07-L4c-corpus-third"
INDEX_ORIGIN = ROOT / "artifacts/support-agent/S6/B07-L4d-index-first"
EXPECTED_OWNER = "1a1d8b3d-8bc7-413a-94c7-3a9e217a16ee"
EXPECTED_SCHEMA = "b07l4d_c78a9c36fc2f4ca2abc2ad5db44f524e"
EXPECTED_INDEX = "af1e43cab7b62ec6561af3aeb63779153652adac6b1fd4982cd4fba764424508"
EXPECTED_CORPUS = "a9e2c697f3193cf88e9e792bb406597dd487ff71947d0278916cb54b9382a75c"


def assert_current_inputs(facts, original_cases):
    assert facts["database"] == "research_test" and facts["port"] == 15434
    assert facts["schema"] == EXPECTED_SCHEMA and facts["owner_id"] == EXPECTED_OWNER
    assert facts["transaction_read_only"] == "on"
    assert facts["sources"] == facts["versions"] == 21 and facts["chunks"] == 7596
    assert facts["jobs"] == facts["outbox"] == 0
    assert len(original_cases) == 60
    assert sum(case["category"] == "diagnosis" for case in original_cases) == 24


def assert_unsigned_current_packet(packet, original_cases):
    assert packet["schema_version"] == "support-current-review-packet-v1"
    assert packet["status"] == "unreviewed" and packet["human_reviewed"] is False
    assert packet["owner_id"] == EXPECTED_OWNER
    assert packet["index_snapshot"]["fingerprint"] == EXPECTED_INDEX
    assert packet["snapshot"]["fingerprint"] == EXPECTED_CORPUS
    assert len(packet["snapshot"]["version_ids"]) == 21
    assert len(packet["cases"]) == 36
    assert sum(case["category"] == "doc_qa" for case in packet["cases"]) == 24
    assert sum(case["category"] in {"unanswerable", "conflict"} for case in packet["cases"]) == 12
    assert packet["selection"]["input_case_ids"] == [case["id"] for case in original_cases]
    assert packet["selection"]["excluded_case_ids"] == [case["id"] for case in original_cases if case["category"] == "diagnosis"]
    assert all(not case["human_reviewed"] and case["reviewer"] is None and case["reviewed_at"] is None
               and case["expected_chunk_ids"] == case["gold_bindings"] == [] for case in packet["cases"])
    assert all({"gold_not_selected", "semantic_support_not_reviewed", "source_coverage_unreviewed"}
               <= set(case["evidence_gaps"]) for case in packet["cases"])


def assert_explicit_sources_and_limits(packet, original_records):
    assert packet["import_records"] == original_records
    assert len(packet["alias_map"]["mappings"]) == 12
    policy = next(row for row in packet["alias_map"]["mappings"] if row["reference_alias"] == "supportlab-observation-policy")
    assert [target["source_alias"] for target in policy["targets"]] == [
        "read-only-observation-policy", "storage-access", "downstream-requests"]
    for case in packet["cases"]:
        for group in case["source_bindings"]:
            for target in group["targets"]:
                assert target["historical_job_id"] and target["verification"] == "not_verified_in_current_database"
    notes = {case["id"]: case.get("coverage_notes", []) for case in packet["cases"]}
    assert notes["holdout-doc-11"] and notes["holdout-gap-06"]


def assert_actual_export(packet, exported, manifest):
    assert packet == exported
    assert manifest["schema_version"] == "support-current-review-manifest-v1"
    assert manifest["status"] == "unreviewed" and manifest["human_reviewed"] is False
    assert manifest["packet_fingerprint"] == packet["fingerprint"]
    assert manifest["index_snapshot_fingerprint"] == EXPECTED_INDEX
    assert manifest["snapshot_fingerprint"] == EXPECTED_CORPUS
    assert set(manifest["files"]) == {"packet.json", "review.md"}


def assert_cli_export(receipt, expected, exported):
    assert receipt["returncode"] == 0 and receipt["exited"] is True
    assert receipt["pid"] != receipt["driver_pid"]
    assert expected == exported
    assert receipt["model_key_configured"] is False


def assert_no_side_effects(before, after, result):
    assert before == after
    assert result["database_read_only"] is True and result["connections_disposed"] is True
    assert result["models_called"] is False and result["human_review_signed"] is False
    assert result["original_receipts_and_sources_unchanged"] is True


ASSERTION_FILE = ROOT / "artifacts/support-agent/S6/B07-L4e-live-assertions.py"
ASSERTION_SHA256 = "2715537c6d77079b853a63bf4b08de6d118f34c92d26b8da4283939cc035de5d"
PURE_FUNCTIONS = (
    "assert_current_inputs", "assert_unsigned_current_packet", "assert_explicit_sources_and_limits",
    "assert_actual_export", "assert_cli_export", "assert_no_side_effects",
)
ORIGINAL_CASES = ROOT / "data/support-agent/evaluation/candidates-v2.jsonl"
OFFICIAL_RECORD = ORIGIN / "official-import-record.json"
LOCAL_RECORD = ORIGIN / "local-cli-import-record.json"
SOURCE_PATHS = (
    *(path.relative_to(ROOT).as_posix() for path in sorted((ROOT / "src").rglob("*.py"))),
    "pyproject.toml", "uv.lock",
)


def timestamp():
    return datetime.now(UTC).isoformat()


def prepared_proof():
    raw = ASSERTION_FILE.read_bytes()
    assert sha256(raw).hexdigest() == ASSERTION_SHA256
    frozen = ast.parse(raw.decode("utf-8"))
    current = ast.parse(Path(__file__).read_text(encoding="utf-8"))
    old = {node.name: node for node in frozen.body if isinstance(node, ast.FunctionDef)}
    new = {node.name: node for node in current.body if isinstance(node, ast.FunctionDef)}
    hashes = {}
    for name in PURE_FUNCTIONS:
        assert name in old and name in new
        expected = ast.dump(old[name], include_attributes=False)
        assert ast.dump(new[name], include_attributes=False) == expected
        hashes[name] = sha256(expected.encode("utf-8")).hexdigest()
    assert {ast.dump(node, include_attributes=False) for node in frozen.body if isinstance(node, ast.Assign)} <= {
        ast.dump(node, include_attributes=False) for node in current.body if isinstance(node, ast.Assign)
    }
    return {"status": "six_frozen_functions_and_original_constants_unchanged",
            "frozen_sha256": ASSERTION_SHA256, "functions": hashes,
            "fixture_implemented": True}


def guarded_database_url(value):
    try:
        url = make_url(value)
        valid = (url.drivername in {"postgresql", "postgresql+psycopg"}
                 and url.host == "127.0.0.1" and url.port == 15434
                 and url.database == "research_test" and url.username and not url.query)
    except Exception:
        valid = False
    if not valid:
        raise ValueError("explicit_research_test15434_without_query_overrides_required")
    return url.set(drivername="postgresql+psycopg")


def verify_checksums(directory, expected_count):
    checksums = json.loads((directory / "checksums.json").read_text(encoding="utf-8"))
    assert type(checksums) is dict and len(checksums) == expected_count
    facts = {}
    for name, expected in checksums.items():
        assert type(name) is str and type(expected) is str
        path = (directory / name).resolve(strict=True)
        assert path.is_relative_to(directory.resolve()) and path.is_file()
        raw = path.read_bytes()
        assert sha256(raw).hexdigest() == expected
        facts[path.relative_to(ROOT).as_posix()] = {
            "sha256": expected, "byte_size": len(raw), "mtime_ns": path.stat().st_mtime_ns,
        }
    own = directory / "checksums.json"
    facts[own.relative_to(ROOT).as_posix()] = {
        "sha256": sha256(own.read_bytes()).hexdigest(),
        "byte_size": own.stat().st_size, "mtime_ns": own.stat().st_mtime_ns,
    }
    return facts


def review_cases_with_coverage_notes(original_cases):
    cases = deepcopy(original_cases)
    notes = {
        "holdout-doc-11": [
            "待审核覆盖缺口：当前postgresql-monitoring仅为监控概览；monitoring-stats正文尚未作为独立来源导入，不能宣称统计语义已经核对。",
        ],
        "holdout-gap-06": [
            "待审核覆盖缺口：当前SupportLab手册不包含Agent流式草稿和运行终态规范，需要补充实际Agent资料后核对本题。",
        ],
        "dev-gap-04": [
            "待审核覆盖缺口：当前包未绑定两份给出不同预取建议的具体版本，政策性来源不能代替冲突原文。",
        ],
        "dev-gap-05": [
            "待审核覆盖缺口：当前包未绑定同一URI下两次不同正文的具体版本及获取时点，不能将假设性冲突当实测。",
        ],
        "holdout-gap-01": [
            "待审核覆盖缺口：本包没有足够的端到端时延样本与链路时间戳，不能计算或虚构分位数。",
        ],
        "holdout-gap-03": [
            "待审核边界：存储连接不可达不等于结果永久丢失；本包只提供政策和实现资料，仍需对应任务持久结果及恢复观察。",
        ],
    }
    for case in cases:
        if case["id"] in notes:
            case["coverage_notes"] = [*case.get("coverage_notes", []), *notes[case["id"]]]
    assert len(cases) == len(original_cases) == 60
    for old, new in zip(original_cases, cases, strict=True):
        assert all(new[key] == value for key, value in old.items())
    return cases


def build_alias_map(records, cases):
    official, local = records
    assert official["schema_version"] == "support-corpus-import-v1"
    assert local["schema_version"] == "support-local-corpus-import-v1"
    official_aliases = {row["alias"] for row in official["sources"] if row["status"] == "ready"}
    local_aliases = {row["alias"] for row in local["sources"] if row["status"] == "ready"}
    required = list(dict.fromkeys(alias for case in cases if case["category"] == "doc_qa"
                                  for alias in case["reference_sources"]))
    assert len(required) == 11 and set(required) <= official_aliases
    policy = ["read-only-observation-policy", "storage-access", "downstream-requests"]
    assert set(policy) <= local_aliases
    mappings = [{"reference_alias": alias, "targets": [
        {"import_fingerprint": official["fingerprint"], "source_alias": alias},
    ]} for alias in required]
    mappings.append({"reference_alias": "supportlab-observation-policy", "targets": [
        {"import_fingerprint": local["fingerprint"], "source_alias": alias} for alias in policy
    ]})
    value = {"schema_version": "support-current-alias-map-v1", "mappings": mappings}
    return {**value, "fingerprint": _fingerprint(value)}


class CurrentReviewAcceptance:
    def __init__(self, base_url, output):
        self.base_url, self.output = base_url, output
        self.engine, self.sessions = None, None
        self.before = None
        self.stage = "initialization"
        self.options = "-csearch_path=" + EXPECTED_SCHEMA + ",public -cdefault_transaction_read_only=on"
        self.driver_hash = sha256(Path(__file__).read_bytes()).hexdigest()
        self.result = {
            "schema_version": "support-current-review-live-acceptance-v1",
            "started_at": timestamp(), "status": "running", "schema": EXPECTED_SCHEMA,
            "owner_id": EXPECTED_OWNER, "database": "research_test", "database_host": "127.0.0.1",
            "database_port": 15434, "schema_created": False, "schema_dropped": False,
            "models_called": False, "human_review_signed": False, "database_read_only": False,
            "connections_disposed": False, "original_receipts_and_sources_unchanged": False,
            "driver_sha256": self.driver_hash, "frozen_assertion_sha256": ASSERTION_SHA256,
            "checks": [], "cli_processes": [], "scope": "unsigned_material_not_quality_or_human_acceptance",
        }

    def save(self, name, value):
        path = self.output / name
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("x", encoding="utf-8") as stream:
            json.dump(value, stream, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False)
            stream.write("\n")

    def progress(self, event, **detail):
        row = {"observed_at": timestamp(), "stage": self.stage, "event": event, **detail}
        with (self.output / "progress.jsonl").open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")
        print(json.dumps(row, ensure_ascii=False), flush=True)

    def checked(self, name, **details):
        self.result["checks"].append({"name": name, "status": "passed", **details})
        self.progress("check_passed", name=name)

    def original_file_facts(self):
        facts = {**verify_checksums(ORIGIN, 115), **verify_checksums(INDEX_ORIGIN, 77)}
        for path in [ORIGINAL_CASES, ASSERTION_FILE, Path(__file__),
                     *(ROOT / name for name in SOURCE_PATHS)]:
            raw = path.read_bytes()
            facts[path.relative_to(ROOT).as_posix()] = {
                "sha256": sha256(raw).hexdigest(), "byte_size": len(raw), "mtime_ns": path.stat().st_mtime_ns,
            }
        return facts

    def prepare(self):
        self.save("assertion-proof.json", prepared_proof())
        self.originals = self.original_file_facts()
        self.save("original-files-before.json", self.originals)
        ownership = json.loads((INDEX_ORIGIN / "ownership.json").read_text(encoding="utf-8"))
        assert ownership["owner_id"] == EXPECTED_OWNER and ownership["schema"] == EXPECTED_SCHEMA
        assert ownership["database"] == "research_test" and ownership["port"] == 15434
        self.username = ownership["username"]
        self.data_root = Path(ownership["data_root"]).resolve(strict=True)
        assert self.data_root.is_relative_to(INDEX_ORIGIN.resolve()) and self.data_root.is_dir()
        indexed = json.loads((INDEX_ORIGIN / "actual-index-build-record.json").read_text(encoding="utf-8"))
        assert indexed["status"] == "completed"
        self.index_snapshot = indexed["index_snapshot"]
        assert self.index_snapshot["fingerprint"] == EXPECTED_INDEX
        assert self.index_snapshot["corpus_snapshot_fingerprint"] == EXPECTED_CORPUS
        self.records = [json.loads(path.read_text(encoding="utf-8")) for path in (OFFICIAL_RECORD, LOCAL_RECORD)]
        assert all(record["owner_id"] == EXPECTED_OWNER for record in self.records)
        assert all(source["index_status"] == "keyword_ready" for record in self.records
                   for source in record["sources"] if source["status"] == "ready")
        self.original_cases = load_support_cases(ORIGINAL_CASES, require_review=False)
        self.cases = review_cases_with_coverage_notes(self.original_cases)
        self.case_ids = [case["id"] for case in self.cases if case["category"] != "diagnosis"]
        assert len(self.case_ids) == 36
        self.alias_map = build_alias_map(self.records, self.cases)
        self.save("inputs/index-snapshot.json", self.index_snapshot)
        self.save("inputs/alias-map.json", self.alias_map)
        self.case_path = self.output / "inputs/review-input.jsonl"
        with self.case_path.open("x", encoding="utf-8") as stream:
            for case in self.cases:
                stream.write(json.dumps(case, ensure_ascii=False, sort_keys=True, allow_nan=False) + "\n")
        self.generated_hashes = {
            path.relative_to(self.output).as_posix(): sha256(path.read_bytes()).hexdigest()
            for path in (self.case_path, self.output / "inputs/index-snapshot.json", self.output / "inputs/alias-map.json")
        }
        self.save("input-proof.json", {
            "official_checksum_count": 115, "index_checksum_count": 77,
            "original_cases_sha256": sha256(ORIGINAL_CASES.read_bytes()).hexdigest(),
            "original_cases": 60, "selected_non_diagnosis": 36,
            "import_fingerprints": [record["fingerprint"] for record in self.records],
            "index_snapshot_fingerprint": EXPECTED_INDEX, "corpus_snapshot_fingerprint": EXPECTED_CORPUS,
            "generated_inputs_sha256": self.generated_hashes,
        })
        source_hashes = {}
        for name in SOURCE_PATHS:
            path = ROOT / name
            target = self.output / "source" / name
            target.parent.mkdir(parents=True, exist_ok=True)
            raw = path.read_bytes()
            with target.open("xb") as stream:
                stream.write(raw)
            source_hashes[name] = sha256(raw).hexdigest()
        for name, path in [("driver.py", Path(__file__)), ("assertions-first.py", ASSERTION_FILE)]:
            with (self.output / "source" / name).open("xb") as stream:
                stream.write(path.read_bytes())
        self.save("source-hashes.json", source_hashes)
        self.stage = "read_only_existing_schema"
        self.engine = create_engine(self.base_url, pool_pre_ping=True,
                                   connect_args={"connect_timeout": 5, "options": self.options})
        self.sessions = sessionmaker(self.engine, expire_on_commit=False)
        self.before = self.capture_state()
        self.save("before-state.json", self.before)
        assert_current_inputs(self.before["facts"], self.original_cases)
        self.result["database_read_only"] = True
        self.checked("original115_and77_checksums_and_current_readonly_scope_verified")

    def capture_state(self):
        table_digests = {}
        with self.engine.connect() as connection:
            assert connection.scalar(text("SELECT current_database()")) == "research_test"
            assert connection.scalar(text("SELECT current_schema()")) == EXPECTED_SCHEMA
            assert connection.scalar(text("SHOW transaction_read_only")) == "on"
            tables = connection.execute(text(
                "SELECT table_name FROM information_schema.tables WHERE table_schema=:schema "
                "AND table_type='BASE TABLE' ORDER BY table_name"
            ), {"schema": EXPECTED_SCHEMA}).scalars().all()
            assert tables and "support_chunks" in tables
            preparer = self.engine.dialect.identifier_preparer
            for name in tables:
                assert re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name)
                statement = text("SELECT row_to_json(t)::text FROM " + preparer.quote(EXPECTED_SCHEMA)
                                 + "." + preparer.quote(name) + " AS t ORDER BY row_to_json(t)::text")
                digest, count = sha256(), 0
                rows = connection.execution_options(stream_results=True, max_row_buffer=100).execute(statement)
                for (row,) in rows:
                    raw = row.encode("utf-8")
                    digest.update(len(raw).to_bytes(8, "big"))
                    digest.update(raw)
                    count += 1
                rows.close()
                table_digests[name] = {"rows": count, "sha256": digest.hexdigest()}
        with self.sessions() as session:
            assert session.scalar(text("SHOW transaction_read_only")) == "on"
            account = session.get(User, EXPECTED_OWNER)
            assert account is not None and account.username == self.username
            source_count = session.scalar(select(func.count()).select_from(SupportSource).where(
                SupportSource.owner_id == EXPECTED_OWNER,
            ))
            facts = {"database": "research_test", "port": 15434, "schema": EXPECTED_SCHEMA,
                     "owner_id": account.id, "username": account.username, "transaction_read_only": "on",
                     "sources": source_count,
                     "versions": session.scalar(select(func.count()).select_from(SupportSourceVersion)),
                     "chunks": session.scalar(select(func.count()).select_from(SupportChunk)),
                     "jobs": session.scalar(select(func.count()).select_from(SupportIngestionJob)),
                     "outbox": session.scalar(select(func.count()).select_from(SupportIngestionOutbox))}
            file_facts = {}
            for artifact in session.scalars(select(SupportArtifact).order_by(SupportArtifact.id)):
                path = Path(artifact.path).resolve(strict=True)
                assert path.is_relative_to(self.data_root) and path.is_file()
                raw = path.read_bytes()
                assert sha256(raw).hexdigest() == artifact.sha256 and len(raw) == artifact.byte_size
                file_facts[artifact.id] = {"path": path.relative_to(self.data_root).as_posix(),
                    "sha256": artifact.sha256, "byte_size": len(raw), "mtime_ns": path.stat().st_mtime_ns}
            assert len(file_facts) == 42
        return {"facts": facts, "all_schema_table_digests": table_digests,
                "source_artifact_files": file_facts, "source_tree": data_tree_inventory(self.data_root),
                "original_receipts_sources_and_inputs": self.original_file_facts()}

    def load_export(self, directory):
        manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
        assert set(path.name for path in directory.iterdir()) == {"packet.json", "review.md", "manifest.json"}
        for name, expected in manifest["files"].items():
            path = directory / name
            raw = path.read_bytes()
            assert sha256(raw).hexdigest() == expected["sha256"] and len(raw) == expected["byte_size"]
        packet = json.loads((directory / "packet.json").read_text(encoding="utf-8"))
        validate_current_review_packet(packet)
        assert manifest["index_witness_fingerprint"] == packet["index_witness"]["fingerprint"]
        assert sum(len(row["chunks"]) for row in packet["index_witness"]["versions"]) == 7596
        return packet, manifest

    def cli_export(self, destination):
        env = {**os.environ, "DATABASE_URL": self.base_url.render_as_string(hide_password=False),
               "RESEARCH_TEST_DATABASE_URL": self.base_url.render_as_string(hide_password=False),
               "PGOPTIONS": self.options, "PGCONNECT_TIMEOUT": "5", "PYTHONUTF8": "1",
               "PYTHONUNBUFFERED": "1", "SUPPORT_ENVIRONMENTS": "[]", "SUPPORT_MCP_CONNECTIONS": "[]"}
        for key in ("DASHSCOPE_API_KEY", "TAVILY_API_KEY", "GITHUB_PERSONAL_ACCESS_TOKEN",
                    "LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY"):
            env[key] = ""
        proof_path = self.output / "cli-readonly-proof.json"
        arguments = ["--username", self.username]
        for path in (OFFICIAL_RECORD, LOCAL_RECORD):
            arguments.extend(["--import-record", str(path)])
        arguments.extend(["--index-snapshot", str(self.output / "inputs/index-snapshot.json"),
                          "--alias-map", str(self.output / "inputs/alias-map.json"),
                          "--dataset", str(self.case_path), "--data-root", str(self.data_root),
                          "--output", str(destination)])
        for case_id in self.case_ids:
            arguments.extend(["--case-id", case_id])
        # A same-process preflight proves the environment inherited by the real
        # CLI entrypoint; no application method or provider is replaced.
        wrapper = """import json, os, runpy, sys
from pathlib import Path
from sqlalchemy import text
from techresearch.config import settings
from techresearch.storage import make_sessions
proof_path, expected_schema, expected_owner = sys.argv[1:4]
config = settings()
assert not config.dashscope_api_key
assert not config.tavily_api_key and not config.github_personal_access_token
assert not config.langfuse_public_key and not config.langfuse_secret_key
assert config.support_environments == [] and config.support_mcp_connections == []
sessions = make_sessions(config)
try:
    with sessions() as session:
        assert session.scalar(text('SELECT current_database()')) == 'research_test'
        assert session.scalar(text('SELECT current_schema()')) == expected_schema
        assert session.scalar(text('SHOW transaction_read_only')) == 'on'
    value = {'database': 'research_test', 'schema': expected_schema, 'owner_id': expected_owner,
             'transaction_read_only': 'on', 'model_key_configured': False, 'pid': os.getpid(),
             'other_provider_keys_configured': False, 'mcp_environments_configured': False}
    with Path(proof_path).open('x', encoding='utf-8') as stream:
        json.dump(value, stream, ensure_ascii=False, sort_keys=True)
finally:
    sessions.kw['bind'].dispose()
sys.argv = ['techresearch.cli', 'support-current-review', *sys.argv[4:]]
runpy.run_module('techresearch.cli', run_name='__main__')
"""
        executable = sys.executable
        if sys.platform == "win32":
            executable = sys._base_executable
            env["__PYVENV_LAUNCHER__"] = sys.executable
        command = [executable, "-X", "utf8", "-c", wrapper,
                   str(proof_path), EXPECTED_SCHEMA, EXPECTED_OWNER, *arguments]
        self.progress("independent_cli_started")
        started, deadline = timestamp(), time.monotonic() + 180
        process = subprocess.Popen(command, cwd=ROOT, env=env, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace",
            creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0)
        try:
            while True:
                try:
                    stdout, stderr = process.communicate(timeout=min(30, max(1, deadline - time.monotonic())))
                    break
                except subprocess.TimeoutExpired:
                    if time.monotonic() >= deadline:
                        process.kill()
                        process.communicate(timeout=10)
                        self.result["cli_processes"].append({"pid": process.pid, "status": "timed_out",
                                                            "exited": process.poll() is not None})
                        raise TimeoutError("current_review_cli_deadline") from None
                    self.progress("independent_cli_still_running", pid=process.pid)
        finally:
            if process.poll() is None:
                process.kill()
                process.communicate(timeout=10)
        try:
            payload = json.loads(stdout) if stdout.strip() else None
        except ValueError:
            payload = None
        proof = json.loads(proof_path.read_text(encoding="utf-8")) if proof_path.is_file() else None
        receipt = {"command": "python [same-process readonly preflight] -m techresearch.cli support-current-review",
                   "pid": process.pid, "driver_pid": os.getpid(), "returncode": process.returncode,
                   "exited": True, "started_at": started, "finished_at": timestamp(),
                   "model_key_configured": bool(proof is None or proof.get("model_key_configured") is not False),
                   "stdout_json": payload, "stdout_sha256": sha256(stdout.encode("utf-8")).hexdigest(),
                   "stderr_sha256": sha256(stderr.encode("utf-8")).hexdigest(),
                   "stderr_nonempty": bool(stderr), "contains_traceback": "Traceback" in stderr}
        self.result["cli_processes"].append(receipt)
        self.save("cli-export-receipt.json", receipt)
        assert proof is not None and proof["pid"] == process.pid
        assert proof["schema"] == EXPECTED_SCHEMA and proof["transaction_read_only"] == "on"
        assert proof["model_key_configured"] is False and proof["other_provider_keys_configured"] is False
        assert process.returncode == 0 and not receipt["contains_traceback"]
        assert payload == {"status": "unreviewed", "output": str(destination),
                           "selected_cases": len(self.case_ids),
                           "excluded_cases": len(self.original_cases) - len(self.case_ids)}
        return receipt

    def exercise(self):
        self.prepare()
        self.stage = "actual_service_current_review"
        packet = SupportCurrentReviewService(self.sessions, self.data_root).build_packet(
            EXPECTED_OWNER, self.records, self.index_snapshot, self.alias_map, self.cases,
            case_ids=self.case_ids,
        )
        assert_unsigned_current_packet(packet, self.original_cases)
        assert_explicit_sources_and_limits(packet, self.records)
        output = write_current_review_packet(packet, self.output / "service-review-36")
        exported, manifest = self.load_export(output)
        assert_actual_export(packet, exported, manifest)
        self.checked("actual_service_exported36_unsigned_cases_with_explicit_historical_sources")
        self.stage = "actual_independent_cli_current_review"
        cli_output = self.output / "cli-review-36"
        receipt = self.cli_export(cli_output)
        cli_packet, cli_manifest = self.load_export(cli_output)
        assert_cli_export(receipt, packet, cli_packet)
        assert_actual_export(packet, cli_packet, cli_manifest)
        assert_unsigned_current_packet(cli_packet, self.original_cases)
        assert_explicit_sources_and_limits(cli_packet, self.records)
        self.checked("independent_readonly_cli_exports_the_exact_same_unsigned_packet")
        self.result.update(status="passed_actual_readonly_current_review_service_cli_unsigned36",
            selected_cases=36, excluded_diagnosis_cases=24, packet_fingerprint=packet["fingerprint"],
            index_witness_fingerprint=packet["index_witness"]["fingerprint"], witness_chunks=7596,
            index_snapshot_fingerprint=EXPECTED_INDEX, corpus_snapshot_fingerprint=EXPECTED_CORPUS,
            source_binding_aliases=12, gold_selected=False, review_complete=False)

    def run(self):
        try:
            self.exercise()
        except BaseException as exc:
            locations, trace = [], exc.__traceback__
            while trace is not None:
                if Path(trace.tb_frame.f_code.co_filename).resolve() == Path(__file__).resolve():
                    locations.append({"function": trace.tb_frame.f_code.co_name, "line": trace.tb_lineno})
                trace = trace.tb_next
            self.result.update(status="failed", failed_stage=self.stage,
                               error_type=type(exc).__name__, driver_locations=locations)
            self.progress("driver_failed", error_type=type(exc).__name__)
        finally:
            try:
                if self.before is not None:
                    self.stage = "final_readonly_integrity"
                    after = self.capture_state()
                    self.save("after-state.json", after)
                    self.save("original-files-after.json", self.original_file_facts())
                    for name, expected in self.generated_hashes.items():
                        assert sha256((self.output / name).read_bytes()).hexdigest() == expected
                    assert self.originals == self.original_file_facts()
                    assert sha256(Path(__file__).read_bytes()).hexdigest() == self.driver_hash
                    self.result["original_receipts_and_sources_unchanged"] = True
                    assert self.before == after
                else:
                    after = None
            except BaseException as exc:
                self.result.update(status="failed", failed_stage="final_readonly_integrity",
                                   error_type=type(exc).__name__)
                after = None
            try:
                if self.engine is not None:
                    try:
                        assert self.engine.pool.checkedout() == 0
                    finally:
                        self.engine.dispose()
                self.result["connections_disposed"] = True
            except BaseException as exc:
                self.result.update(status="failed", failed_stage="connection_disposal", error_type=type(exc).__name__)
            if self.before is not None and after is not None:
                try:
                    assert_no_side_effects(self.before, after, self.result)
                    self.checked("all_schema_rows_sources_historical_inputs_unchanged_and_connections_disposed")
                except BaseException as exc:
                    self.result.update(status="failed", failed_stage="side_effect_contract", error_type=type(exc).__name__)
            self.result.update(finished_at=timestamp(),
                cleanup="owned_connections_disposed_existing_schema_files_and_named_postgres_retained")
            self.progress("driver_finished", status=self.result["status"])
            self.save("acceptance.json", self.result)
            self.save("checksums.json", {
                path.relative_to(self.output).as_posix(): sha256(path.read_bytes()).hexdigest()
                for path in sorted(self.output.rglob("*"))
                if path.is_file() and path.name != "checksums.json"
            })
        return 0 if self.result["status"] == "passed_actual_readonly_current_review_service_cli_unsigned36" else 1


def guard_output_directory(requested, *, allowed, protected_roots):
    requested, allowed = Path(requested), Path(allowed).resolve()
    output = requested.resolve()
    if (output == allowed or not output.is_relative_to(allowed)
            or requested.exists() or requested.is_symlink()
            or any(output.is_relative_to(Path(root).resolve()) for root in protected_roots)):
        raise ValueError("output_must_be_fresh_within_S6_outside_preserved_inputs")
    return output


def data_tree_inventory(root):
    root = Path(root)
    facts = {}

    def visit(path):
        metadata = path.lstat()
        name = path.relative_to(root).as_posix()
        if path.is_symlink() or path.is_junction():
            facts[name] = {"type": "link", "target": os.readlink(path),
                           "mtime_ns": metadata.st_mtime_ns}
        elif path.is_dir():
            facts[name] = {"type": "directory", "mtime_ns": metadata.st_mtime_ns}
            for child in sorted(path.iterdir()):
                visit(child)
        elif path.is_file():
            raw = path.read_bytes()
            facts[name] = {"type": "file", "byte_size": len(raw),
                           "sha256": sha256(raw).hexdigest(), "mtime_ns": metadata.st_mtime_ns}
        else:
            facts[name] = {"type": "special", "mode": metadata.st_mode,
                           "mtime_ns": metadata.st_mtime_ns}

    visit(root)
    return facts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--database-url", help="Explicit isolated test URL; otherwise RESEARCH_TEST_DATABASE_URL")
    args = parser.parse_args()
    proof = prepared_proof()
    if not args.execute:
        print(json.dumps({"status": "dry_run_no_resources_created", "assertions": proof,
                          "planned_cases": 36, "excluded_diagnosis": 24,
                          "models_called": False, "database_mutations": False}))
        return 0
    value = args.database_url or os.environ.get("RESEARCH_TEST_DATABASE_URL")
    if not value or args.output is None:
        parser.error("--execute requires explicit research_test15434 and a fresh S6 --output")
    base_url = guarded_database_url(value)
    allowed = (ROOT / "artifacts/support-agent/S6").resolve()
    try:
        output = guard_output_directory(args.output, allowed=allowed, protected_roots=(ORIGIN, INDEX_ORIGIN))
    except ValueError:
        parser.error("--output must be fresh within S6 and outside preserved inputs")
    output.mkdir(parents=True, exist_ok=False)
    return CurrentReviewAcceptance(base_url, output).run()


if __name__ == "__main__":
    raise SystemExit(main())
