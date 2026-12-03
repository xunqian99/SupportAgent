"""Actual saved-file recovery and complete real Bailian index acceptance.

Default dry-run has no external side effects. Assertions are frozen before fixtures.
"""
from __future__ import annotations

import argparse
import ast
import asyncio
import json
import math
import os
import subprocess
import sys
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

import psycopg
from sqlalchemy import DateTime, func, inspect, select, text
from sqlalchemy.engine import make_url

from techresearch.config import Settings
from techresearch.providers import Bailian
from techresearch.storage import (
    Base,
    Source,
    SupportArtifact,
    SupportChunk,
    SupportIngestionJob,
    SupportIngestionOutbox,
    SupportRun,
    SupportSource,
    SupportSourceVersion,
    User,
    make_sessions,
)
from techresearch.support.index_snapshot import SupportIndexSnapshotService
from techresearch.support.indexing import (
    IndexBuildError,
    SupportCorpusIndexService,
    write_index_build_record,
)
from techresearch.support.retrieval import SupportRetrievalService
from techresearch.support.review import SupportReviewService

ROOT = Path(__file__).resolve().parents[2]
ORIGINAL = ROOT / "artifacts/support-agent/S6/B07-L4c-corpus-third"
EXPECTED_OWNER = "1a1d8b3d-8bc7-413a-94c7-3a9e217a16ee"
EXPECTED_CORPUS = "7bf2a59ea88b1268253e7312b5825c7152a19864df08503a08264d1789c6b23d"
EXPECTED_COUNTS = {"sources": 21, "versions": 21, "artifacts": 42, "chunks": 7596}
ASSERTION_FILE = ROOT / "artifacts/support-agent/S6/B07-L4d-index-live-assertions.py"
ASSERTION_SHA256 = "0ee43eca1aefc6a0b1e85aeef3cf15f088355cf83a7e858b8362fec071ff82f1"
PURE_ASSERTIONS = (
    "assert_saved_inputs", "assert_saved_restore", "assert_actual_index", "assert_actual_calls",
    "assert_reuse_without_new_calls", "assert_actual_retrieval", "assert_cli_reuse",
    "assert_final_retention",
)
SOURCE_PATHS = (
    "src/techresearch/providers.py", "src/techresearch/config.py", "src/techresearch/storage.py",
    "src/techresearch/cli.py", "src/techresearch/support/indexing.py",
    "src/techresearch/support/index_snapshot.py", "src/techresearch/support/retrieval.py",
    "src/techresearch/support/review.py", "src/techresearch/support/parsers.py",
    "src/techresearch/support/tokenization.py", "src/techresearch/support/ingestion.py",
    "pyproject.toml", "uv.lock",
)


def assert_saved_inputs(snapshot, state, receipt, *, checksum_count):
    assert receipt["status"] == "passed_actual_official15_local6_cli_replay_and_keyword"
    assert checksum_count == 115
    assert snapshot["owner_id"] == receipt["owner_id"] == EXPECTED_OWNER
    assert snapshot["fingerprint"] == EXPECTED_CORPUS
    assert len(snapshot["version_ids"]) == 21
    assert {name: len(state[name]) for name in EXPECTED_COUNTS} == EXPECTED_COUNTS
    assert all(row["embedding"] is None and row["terms"] is not None for row in state["chunks"])
    assert all(row["index_status"] == "keyword_ready" for row in state["versions"])


def assert_saved_restore(before, after, facts):
    assert before == after and after["fingerprint"] == EXPECTED_CORPUS
    assert facts["recovery_kind"] == "saved_files_and_persisted_metadata_restore"
    assert facts["real_network_acquisition"] is False
    assert facts["database"] == "research_test" and facts["port"] == 15434
    assert facts["schema"].startswith("b07l4d_")
    assert facts["counts"] == EXPECTED_COUNTS
    assert facts["legacy_sources"] == facts["support_runs"] == facts["restored_jobs"] == 0
    assert facts["original_files_unchanged"] is True


def assert_actual_index(record, facts, *, expected_profile):
    assert record["status"] == "completed"
    assert len(record["version_ids"]) == len(record["versions"]) == 21
    assert all(row["status"] == "ready" and row["embedding_profile"] == expected_profile for row in record["versions"])
    assert record["embedding_profile"] == expected_profile
    assert facts["ready_versions"] == 21 and facts["vector_chunks"] == facts["terms_chunks"] == 7596
    assert facts["all_vectors_finite_1024"] is True and facts["all_profiles_equal"] is True
    assert record["index_snapshot"]["embedding_profile"] == expected_profile
    assert sum(row["chunk_count"] for row in record["index_snapshot"]["versions"]) == 7596


def assert_actual_calls(calls, *, expected_profile):
    embeddings = [call for call in calls if call["kind"] == "embedding"]
    assert embeddings and all(call["model"] == expected_profile["model"] for call in embeddings)
    valid = [call for call in embeddings if call.get("response_valid") is True]
    assert sum(call["input_count"] for call in valid) == 7596
    assert all(call["dimensions"] == 1024 and 1 <= call["input_count"] <= 10 for call in valid)
    assert all(len(call["input_sha256"]) == 64 for call in valid)


def assert_reuse_without_new_calls(record, calls_before, calls_after):
    assert record["status"] == "completed" and len(record["versions"]) == 21
    assert all(row["status"] == "reused" for row in record["versions"])
    assert calls_after == calls_before


def assert_actual_retrieval(results, current_snapshot, other_owner_results, calls):
    assert set(results) == {"vector", "hybrid", "hybrid_rerank"}
    versions = set(current_snapshot["version_ids"])
    assert all(hits for hits in results.values())
    assert all(hit["source_version_id"] in versions for hits in results.values() for hit in hits)
    assert other_owner_results == []
    assert any(call["kind"] == "rerank" and call.get("response_valid") is True for call in calls)


def assert_cli_reuse(receipt, record):
    assert receipt["returncode"] == 0 and receipt["exited"] is True
    assert receipt["pid"] != receipt["driver_pid"]
    assert record["status"] == "completed" and len(record["versions"]) == 21
    assert all(row["status"] == "reused" for row in record["versions"])
    assert record["adapter_calls"] == []


def assert_final_retention(result):
    assert result["schema_retained"] is True and result["connections_disposed"] is True
    assert result["original_inputs_unchanged"] is True
    assert result["human_review_signed"] is False and result["candidate_binding_changed"] is False
    assert result["scope"] == "real_complete_index_smoke_not_quality_metrics"


def prepared_proof():
    raw = ASSERTION_FILE.read_bytes()
    assert sha256(raw).hexdigest() == ASSERTION_SHA256
    frozen = ast.parse(raw.decode("utf-8"))
    current = ast.parse(Path(__file__).read_text(encoding="utf-8"))
    frozen_functions = {
        node.name: node for node in frozen.body if isinstance(node, ast.FunctionDef)
    }
    current_functions = {
        node.name: node for node in current.body if isinstance(node, ast.FunctionDef)
    }
    hashes = {}
    for name in PURE_ASSERTIONS:
        expected = ast.dump(frozen_functions[name], include_attributes=False)
        assert ast.dump(current_functions[name], include_attributes=False) == expected
        hashes[name] = sha256(expected.encode("utf-8")).hexdigest()
    assert {
        ast.dump(node, include_attributes=False)
        for node in frozen.body if isinstance(node, ast.Assign)
    } <= {
        ast.dump(node, include_attributes=False)
        for node in current.body if isinstance(node, ast.Assign)
    }
    return {
        "status": "frozen_asts_and_constants_unchanged", "snapshot_sha256": ASSERTION_SHA256,
        "assertion_functions": len(PURE_ASSERTIONS), "function_ast_sha256": hashes,
    }


def timestamp():
    return datetime.now(UTC).isoformat()


def guarded_database_url(value):
    url = make_url(value)
    if (
        url.drivername not in {"postgresql", "postgresql+psycopg"}
        or url.host != "127.0.0.1" or url.port != 15434 or url.database != "research_test"
        or url.query or not url.username
    ):
        raise ValueError("explicit_isolated_research_test15434_required")
    return url.set(drivername="postgresql+psycopg")


class ObservedBailian(Bailian):
    """Use only the product adapter and expose bounded safe progress."""

    def __init__(self, config, progress):
        super().__init__(config)
        self.progress = progress

    async def _post(self, url, data, *, validate=None):
        try:
            return await super()._post(url, data, validate=validate)
        finally:
            count = len(self.calls)
            if count and (count % 20 == 0 or self.calls[-1].get("error")):
                self.progress(
                    "supplier_progress", attempts=count,
                    kind=self.calls[-1]["kind"],
                    valid_responses=sum(row.get("response_valid") is True for row in self.calls),
                )


class CorpusIndexAcceptance:
    def __init__(self, base_url, output):
        self.base_url, self.output = base_url, output
        self.tag = uuid4().hex
        self.schema = "b07l4d_" + self.tag
        self.username = "b07l4d-index-" + self.tag
        self.other_owner = str(uuid4())
        self.data_root = (output / "support-data").resolve()
        self.url = base_url.update_query_dict({
            "options": "-csearch_path=" + self.schema + ",public", "connect_timeout": "5",
        })
        self.stage = "initialization"
        self.sessions = self.provider = self.config = None
        self.original_facts = self.source_hashes = None
        self.schema_created = self.connections_disposed = False
        self.driver_hash = sha256(Path(__file__).read_bytes()).hexdigest()
        self.result = {
            "schema_version": "support-corpus-index-live-acceptance-v1",
            "started_at": timestamp(), "status": "running",
            "scope": "real_complete_index_smoke_not_quality_metrics",
            "schema": self.schema, "owner_id": EXPECTED_OWNER,
            "database": "research_test", "database_host": "127.0.0.1", "database_port": 15434,
            "human_review_signed": False, "candidate_binding_changed": False,
            "real_network_acquisition": False, "requires_serial_database_suites": True,
            "driver_sha256": self.driver_hash, "assertion_stage_sha256": ASSERTION_SHA256,
            "checks": [], "cli_processes": [],
        }

    def save(self, name, value):
        path = self.output / name
        path.parent.mkdir(parents=True, exist_ok=True)
        raw = (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n").encode("utf-8")
        if self.config is not None and self.config.dashscope_api_key:
            assert self.config.dashscope_api_key.encode("utf-8") not in raw, "sensitive_output"
        with path.open("xb") as stream:
            stream.write(raw)

    def progress(self, event, **details):
        row = {"observed_at": timestamp(), "stage": self.stage, "event": event, **details}
        with (self.output / "progress.jsonl").open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")
        print(json.dumps(row, ensure_ascii=False), flush=True)

    def checked(self, name, **details):
        self.result["checks"].append({"name": name, "status": "passed", **details})
        self.progress("check_passed", name=name)

    def original_file_facts(self):
        paths = [ORIGINAL / name for name in self.original_checksums]
        paths.extend((ORIGINAL / "checksums.json", ROOT / "artifacts/support-agent/S6/acceptance-B07-L4c.json"))
        facts = {}
        for path in paths:
            raw = path.read_bytes()
            facts[path.relative_to(ROOT).as_posix()] = {
                "sha256": sha256(raw).hexdigest(), "byte_size": len(raw),
                "mtime_ns": path.stat().st_mtime_ns,
            }
        return facts

    def prepare(self):
        self.save("assertion-proof.json", prepared_proof())
        self.stage = "saved_inputs_preflight"
        checksum_path = ORIGINAL / "checksums.json"
        old_seal = json.loads((ROOT / "artifacts/support-agent/S6/acceptance-B07-L4c.json").read_text(encoding="utf-8"))
        assert old_seal["logs_sha256"][checksum_path.relative_to(ROOT).as_posix()] == sha256(checksum_path.read_bytes()).hexdigest()
        self.original_checksums = json.loads(checksum_path.read_text(encoding="utf-8"))
        assert len(self.original_checksums) == 115
        for name, expected in self.original_checksums.items():
            path = (ORIGINAL / name).resolve(strict=True)
            assert path.is_relative_to(ORIGINAL.resolve())
            assert sha256(path.read_bytes()).hexdigest() == expected
        self.saved_snapshot = json.loads((ORIGINAL / "combined-support-snapshot.json").read_text(encoding="utf-8"))
        self.state = json.loads((ORIGINAL / "persisted-state-after-local-replay.json").read_text(encoding="utf-8"))
        old_receipt = json.loads((ORIGINAL / "acceptance.json").read_text(encoding="utf-8"))
        assert_saved_inputs(self.saved_snapshot, self.state, old_receipt,
                            checksum_count=len(self.original_checksums))
        self.ids = list(self.saved_snapshot["version_ids"])
        assert {row["id"] for row in self.state["versions"]} == set(self.ids)
        assert all(row["owner_id"] == EXPECTED_OWNER for row in self.state["sources"])
        self.artifact_bytes = {}
        original_root = (ORIGINAL / "support-data").resolve(strict=True)
        for artifact in self.state["artifacts"]:
            path = Path(artifact["path"]).resolve(strict=True)
            assert path.is_relative_to(original_root)
            relative = path.relative_to(original_root)
            assert relative.parts[0] == EXPECTED_OWNER and relative.parts[2] == artifact["version_id"]
            raw = path.read_bytes()
            assert len(raw) == artifact["byte_size"] and sha256(raw).hexdigest() == artifact["sha256"]
            self.artifact_bytes[artifact["id"]] = (relative, raw)
        assert len(self.artifact_bytes) == 42
        self.original_facts = self.original_file_facts()
        self.save("original-files-before.json", self.original_facts)
        self.source_hashes = {name: sha256((ROOT / name).read_bytes()).hexdigest() for name in SOURCE_PATHS}
        self.save("source-hashes.json", self.source_hashes)
        for name in SOURCE_PATHS:
            target = self.output / "source" / name
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("xb") as stream:
                stream.write((ROOT / name).read_bytes())
        self.save("saved-input-identity.json", {
            "recovery_kind": "saved_files_and_persisted_metadata_restore",
            "original_snapshot_fingerprint": self.saved_snapshot["fingerprint"],
            "original_checksum_count": len(self.original_checksums),
            "counts": {name: len(self.state[name]) for name in EXPECTED_COUNTS},
            "real_network_acquisition": False, "restored_jobs": 0, "restored_outbox": 0,
        })
        source_dir = self.output / "source"
        with (source_dir / "driver.py").open("xb") as stream:
            stream.write(Path(__file__).read_bytes())
        with (source_dir / "assertions-first.py").open("xb") as stream:
            stream.write(ASSERTION_FILE.read_bytes())
        configured = Settings()
        self.config = configured.model_copy(update={
            "database_url": self.url.render_as_string(hide_password=False),
            "langfuse_public_key": "", "langfuse_secret_key": "",
            "support_environments": [], "support_mcp_connections": [],
        })
        self.save("provider-configuration.json", {
            "key_configured": bool(self.config.dashscope_api_key),
            "embedding_model": self.config.embedding_model,
            "dimensions": self.config.embedding_dimensions, "rerank_model": self.config.rerank_model,
            "tracing_enabled": False,
        })
        self.checked("all_saved115_checksums_files_and_source_inputs_verified")
        return bool(self.config.dashscope_api_key)

    @staticmethod
    def restored_rows(model, rows, *, artifacts=None):
        restored = []
        for row in rows:
            assert set(row) == {column.name for column in model.__table__.columns}
            saved = dict(row)
            for column in model.__table__.columns:
                value = saved[column.name]
                if isinstance(column.type, DateTime) and value is not None:
                    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
                    assert parsed.tzinfo is not None
                    saved[column.name] = parsed
            if artifacts is not None:
                saved["path"] = str(artifacts[saved["id"]])
            restored.append(saved)
        return restored

    def restore(self):
        self.stage = "owned_saved_file_restore"
        ownership = {
            "schema": self.schema, "owner_tag": self.tag, "owner_id": EXPECTED_OWNER,
            "username": self.username, "other_owner_id": self.other_owner,
            "driver_pid": os.getpid(), "database": "research_test", "port": 15434,
            "data_root": str(self.data_root), "output": str(self.output),
            "recovery_kind": "saved_files_and_persisted_metadata_restore", "retain_schema": True,
            "real_network_acquisition": False, "created_at": timestamp(),
        }
        self.save("ownership.json", ownership)
        with psycopg.connect(self.base_url.set(drivername="postgresql").render_as_string(hide_password=False),
                             autocommit=True, connect_timeout=5) as connection:
            assert connection.execute("SELECT current_database()").fetchone()[0] == "research_test"
            assert connection.execute("SELECT count(*) FROM pg_extension WHERE extname='vector'").fetchone()[0] == 1
            connection.execute(psycopg.sql.SQL("CREATE SCHEMA {} AUTHORIZATION CURRENT_USER").format(
                psycopg.sql.Identifier(self.schema),
            ))
        self.schema_created = True
        self.sessions = make_sessions(self.config)
        engine = self.sessions.kw["bind"]
        with engine.connect() as connection:
            assert connection.scalar(text("SELECT current_database()")) == "research_test"
            assert connection.scalar(text("SELECT current_schema()")) == self.schema
        Base.metadata.create_all(engine.execution_options(schema_translate_map={None: self.schema}))
        assert set(Base.metadata.tables) <= set(inspect(engine).get_table_names(schema=self.schema))
        paths = {}
        for artifact_id, (relative, raw) in self.artifact_bytes.items():
            destination = self.data_root / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            with destination.open("xb") as stream:
                stream.write(raw)
            paths[artifact_id] = destination
        with self.sessions.begin() as session:
            session.execute(User.__table__.insert(), [
                {"id": EXPECTED_OWNER, "username": self.username, "password_hash": "acceptance-restored-account-no-login"},
                {"id": self.other_owner, "username": "b07l4d-isolation-" + self.tag,
                 "password_hash": "acceptance-isolation-account-no-login"},
            ])
            for name, model in (("sources", SupportSource), ("versions", SupportSourceVersion),
                                ("artifacts", SupportArtifact), ("chunks", SupportChunk)):
                rows = self.restored_rows(model, self.state[name], artifacts=paths if name == "artifacts" else None)
                session.execute(model.__table__.insert(), rows)
        restored = SupportReviewService(self.sessions, self.data_root).capture_snapshot(EXPECTED_OWNER, self.ids)
        with self.sessions() as session:
            facts = {
                "recovery_kind": "saved_files_and_persisted_metadata_restore",
                "real_network_acquisition": False, "database": session.scalar(text("SELECT current_database()")),
                "schema": session.scalar(text("SELECT current_schema()")), "port": 15434,
                "counts": {name: session.scalar(select(func.count()).select_from(model))
                           for name, model in (("sources", SupportSource), ("versions", SupportSourceVersion),
                                               ("artifacts", SupportArtifact), ("chunks", SupportChunk))},
                "legacy_sources": session.scalar(select(func.count()).select_from(Source)),
                "support_runs": session.scalar(select(func.count()).select_from(SupportRun)),
                "restored_jobs": session.scalar(select(func.count()).select_from(SupportIngestionJob)),
                "restored_outbox": session.scalar(select(func.count()).select_from(SupportIngestionOutbox)),
                "original_files_unchanged": self.original_facts == self.original_file_facts(),
            }
        assert_saved_restore(self.saved_snapshot, restored, facts)
        assert facts["restored_outbox"] == 0
        self.save("restored-corpus-snapshot.json", restored)
        self.save("restore-facts.json", facts)
        self.checked("saved_metadata_files_restored_with_identical_corpus_fingerprint")

    def index_facts(self, profile):
        with self.sessions() as session:
            versions = list(session.scalars(select(SupportSourceVersion).order_by(SupportSourceVersion.id)))
            chunks = list(session.scalars(select(SupportChunk).order_by(SupportChunk.version_id, SupportChunk.ordinal)))
            return {
                "ready_versions": sum(version.index_status == "ready" for version in versions),
                "vector_chunks": sum(chunk.embedding is not None for chunk in chunks),
                "terms_chunks": sum(chunk.terms is not None for chunk in chunks),
                "all_vectors_finite_1024": all(
                    chunk.embedding is not None and len(chunk.embedding) == 1024
                    and all(math.isfinite(float(value)) for value in chunk.embedding) for chunk in chunks
                ),
                "all_profiles_equal": all(version.embedding_profile == profile for version in versions),
            }

    def cli_reuse(self):
        self.stage = "standalone_cli_reuse"
        output = self.output / "cli-index-reuse-record.json"
        env = {**os.environ, "DATABASE_URL": self.config.database_url,
               "RESEARCH_TEST_DATABASE_URL": self.config.database_url,
               "PYTHONUTF8": "1", "PYTHONUNBUFFERED": "1",
               "DASHSCOPE_API_KEY": self.config.dashscope_api_key,
               "MODEL_BASE_URL": self.config.model_base_url,
               "EMBEDDING_MODEL": self.config.embedding_model,
               "EMBEDDING_DIMENSIONS": str(self.config.embedding_dimensions),
               "RERANK_MODEL": self.config.rerank_model, "RERANK_URL": self.config.rerank_url,
               "LANGFUSE_PUBLIC_KEY": "", "LANGFUSE_SECRET_KEY": "",
               "SUPPORT_ENVIRONMENTS": "[]", "SUPPORT_MCP_CONNECTIONS": "[]"}
        executable = sys.executable
        if sys.platform == "win32":
            executable = sys._base_executable
            env["__PYVENV_LAUNCHER__"] = sys.executable
        command = [executable, "-X", "utf8", "-m", "techresearch.cli", "support-index-corpus",
                   "--username", self.username, "--data-root", str(self.data_root), "--output", str(output)]
        for version_id in self.ids:
            command.extend(("--version-id", version_id))
        started = timestamp()
        self.progress("cli_started")
        process = subprocess.Popen(command, cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   text=True, encoding="utf-8", errors="replace",
                                   creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0)
        try:
            stdout, stderr = process.communicate(timeout=240)
        except subprocess.TimeoutExpired:
            process.kill()
            process.communicate(timeout=10)
            self.result["cli_processes"].append({"pid": process.pid, "exited": process.poll() is not None,
                                                  "status": "timed_out"})
            raise TimeoutError("index_reuse_cli_deadline") from None
        receipt = {
            "pid": process.pid, "driver_pid": os.getpid(), "exited": True,
            "returncode": process.returncode, "started_at": started, "finished_at": timestamp(),
            "command": "python -m techresearch.cli support-index-corpus --version-id(21)",
            "stdout_sha256": sha256(stdout.encode("utf-8")).hexdigest(),
            "stderr_sha256": sha256(stderr.encode("utf-8")).hexdigest(),
            "stderr_nonempty": bool(stderr), "contains_traceback": "Traceback" in stderr,
        }
        self.result["cli_processes"].append(receipt)
        self.save("cli-reuse-receipt.json", receipt)
        assert output.is_file()
        record = json.loads(output.read_text(encoding="utf-8"))
        assert_cli_reuse(receipt, record)
        self.checked("standalone_cli_reuses_all21_versions_without_adapter_calls")

    @staticmethod
    def verify_hit_locations(results, snapshot):
        versions = {row["source_version_id"]: row for row in snapshot["versions"]}
        count = 0
        for hits in results.values():
            for hit in hits:
                version = versions[hit["source_version_id"]]
                chunk = next(row for row in version["chunks"] if row["id"] == hit["chunk_id"])
                citation = hit["citation"]
                assert hit["source_id"] == version["source_id"]
                assert hit["text"] == chunk["text"] == citation["quote"]
                assert citation["source_version_id"] == version["source_version_id"]
                assert citation["chunk_id"] == chunk["id"]
                assert hit["start"] == citation["start"] == chunk["start"]
                assert hit["end"] == citation["end"] == chunk["end"]
                assert version["body"][chunk["start"]:chunk["end"]] == chunk["text"]
                assert hit["page"] == citation["page"] == chunk["page"]
                assert hit["provenance"] == citation["provenance"] == chunk["provenance"]
                count += 1
        return {"validated_hits": count, "scope": "programmatic_existence_and_location_only_not_semantic_review"}

    async def exercise(self):
        if not self.prepare():
            self.result.update(status="blocked_configuration", missing_configuration="DASHSCOPE_API_KEY")
            return
        self.restore()
        self.stage = "actual_complete_bailian_index"
        self.provider = ObservedBailian(self.config, self.progress)
        profile = self.provider.embedding_profile
        service = SupportCorpusIndexService(self.sessions, self.data_root, profile=profile)
        record = await service.index_versions(EXPECTED_OWNER, self.ids, self.provider)
        write_index_build_record(record, self.output / "actual-index-build-record.json")
        facts = self.index_facts(profile)
        assert_actual_index(record, facts, expected_profile=profile)
        index_calls = json.loads(json.dumps(self.provider.calls, allow_nan=False))
        assert_actual_calls(index_calls, expected_profile=profile)
        self.save("actual-index-calls.json", index_calls)
        self.save("actual-index-facts.json", facts)
        self.checked("all21_versions_and7596_vectors_actual_bailian_published_and_digest_checked")
        snapshots = SupportIndexSnapshotService(self.sessions, self.data_root, profile=profile)
        assert snapshots.validate(EXPECTED_OWNER, record["index_snapshot"]) == record["index_snapshot"]
        self.stage = "same_profile_zero_call_reuse"
        before = json.loads(json.dumps(self.provider.calls, allow_nan=False))
        reused = await service.index_versions(EXPECTED_OWNER, self.ids, self.provider)
        assert_reuse_without_new_calls(reused, before, self.provider.calls)
        assert reused["index_snapshot"] == record["index_snapshot"]
        write_index_build_record(reused, self.output / "service-index-reuse-record.json")
        self.checked("all21_complete_same_profile_reused_without_new_calls")
        self.cli_reuse()
        self.stage = "actual_vector_hybrid_and_rerank_smoke"
        current = SupportReviewService(self.sessions, self.data_root).capture_snapshot(EXPECTED_OWNER, self.ids)
        retrieval = SupportRetrievalService(self.sessions, profile=profile)
        query = "消息队列积压时应检查消费者的哪些状态？"
        results = {}
        for scheme in ("vector", "hybrid", "hybrid_rerank"):
            results[scheme] = await retrieval.search(EXPECTED_OWNER, query, self.provider,
                                                      scheme=scheme, version_ids=self.ids, limit=8)
        with self.sessions() as session:
            assert session.get(User, self.other_owner) is not None
            assert session.scalar(select(func.count()).select_from(SupportSource).where(
                SupportSource.owner_id == self.other_owner,
            )) == 0
        other = await retrieval.search(self.other_owner, query, self.provider,
                                       scheme="vector", version_ids=self.ids, limit=8)
        assert_actual_retrieval(results, current, other, self.provider.calls)
        locations = self.verify_hit_locations(results, current)
        self.save("actual-retrieval-smoke.json", {"query": query, "results": results,
                                                   "other_owner_results": other, "location_validation": locations})
        self.save("current-corpus-summary.json", {"fingerprint": current["fingerprint"],
                                                    "version_ids": current["version_ids"],
                                                    "owner_id": current["owner_id"]})
        self.checked("actual_three_scheme_smoke_locations_and_registered_owner_isolation")
        assert snapshots.validate(EXPECTED_OWNER, record["index_snapshot"]) == record["index_snapshot"]
        self.result.update(status="passed_actual_saved_restore_complete_index_reuse_and_retrieval_smoke",
                           embedding_profile=profile, index_call_count=len(index_calls),
                           total_adapter_call_count=len(self.provider.calls),
                           source_count=21, chunk_count=7596, retrieval_hit_counts={
                               scheme: len(hits) for scheme, hits in results.items()},
                           real_model_calls=True, new_network_acquisition=False)

    async def run(self):
        try:
            await self.exercise()
        except IndexBuildError as exc:
            if exc.record is not None:
                self.save("failed-index-build-record.json", exc.record)
            self.result.update(status="failed", failed_stage=self.stage, error_type=type(exc).__name__)
            self.progress("index_build_failed", error_code=(exc.record or {}).get("error_code", "unknown"))
        except BaseException as exc:
            self.result.update(status="failed", failed_stage=self.stage, error_type=type(exc).__name__)
            self.progress("driver_failed", error_type=type(exc).__name__)
        finally:
            if self.provider is not None:
                self.save("all-actual-adapter-calls.json", self.provider.calls)
            original_unchanged = False
            try:
                if self.original_facts is not None:
                    after = self.original_file_facts()
                    assert after == self.original_facts
                    self.save("original-files-after.json", after)
                    original_unchanged = True
                if self.source_hashes is not None:
                    assert self.source_hashes == {
                        name: sha256((ROOT / name).read_bytes()).hexdigest() for name in SOURCE_PATHS
                    }
                assert sha256(Path(__file__).read_bytes()).hexdigest() == self.driver_hash
            except BaseException as exc:
                self.result.update(status="failed", failed_stage="final_source_integrity", error_type=type(exc).__name__)
            if self.sessions is not None:
                try:
                    self.sessions.kw["bind"].dispose()
                    self.connections_disposed = True
                except BaseException as exc:
                    self.result.update(status="failed", failed_stage="connection_disposal", error_type=type(exc).__name__)
            self.result.update(finished_at=timestamp(), schema_created=self.schema_created,
                               schema_retained=self.schema_created, connections_disposed=self.connections_disposed,
                               original_inputs_unchanged=original_unchanged,
                               cleanup="connections_disposed_private_schema_and_artifacts_retained")
            if self.result["status"].startswith("passed_"):
                try:
                    assert_final_retention(self.result)
                except AssertionError:
                    self.result.update(status="failed", failed_stage="final_retention_contract", error_type="AssertionError")
            self.progress("driver_finished", status=self.result["status"])
            self.save("acceptance.json", self.result)
            self.save("checksums.json", {
                path.relative_to(self.output).as_posix(): sha256(path.read_bytes()).hexdigest()
                for path in sorted(self.output.rglob("*")) if path.is_file() and path.name != "checksums.json"
            })
        return 0 if self.result["status"].startswith("passed_") else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--database-url")
    args = parser.parse_args()
    proof = prepared_proof()
    if not args.execute:
        print(json.dumps({"status": "dry_run_no_resources_created", "assertions": proof,
                          "planned_saved_versions": 21, "planned_chunks": 7596,
                          "actual_database_mutations": False, "actual_model_calls": False,
                          "actual_network_acquisition": False}))
        return 0
    value = args.database_url or os.environ.get("RESEARCH_TEST_DATABASE_URL")
    if not value or args.output is None:
        parser.error("explicit_test_database_and_fresh_output_required")
    base_url = guarded_database_url(value)
    allowed, output = (ROOT / "artifacts/support-agent/S6").resolve(), args.output.resolve()
    if output == allowed or not output.is_relative_to(allowed) or output.exists():
        parser.error("fresh_output_strictly_inside_S6_required")
    output.mkdir(parents=True, exist_ok=False)
    factory = asyncio.SelectorEventLoop if sys.platform == "win32" else asyncio.new_event_loop
    with asyncio.Runner(loop_factory=factory) as runner:
        return runner.run(CorpusIndexAcceptance(base_url, output).run())


if __name__ == "__main__":
    raise SystemExit(main())
