"""Actual local-manual and official-source imports with frozen assertions.

Import and the default dry run create no resources. Explicit execution uses a
new owned research_test schema, real official acquisition and a local import
CLI; no model is called and the new corpus is retained for later review.
"""

from __future__ import annotations

import argparse
import ast
import asyncio
import json
import os
import re
import subprocess
import sys
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import psycopg
import support_corpus_import_check as official
from sqlalchemy import func, inspect, select, text

from techresearch.config import Settings, settings
from techresearch.storage import (
    Base,
    Research,
    Source,
    SourceVersion,
    SupportArtifact,
    SupportChunk,
    SupportIngestionJob,
    SupportRun,
    SupportSource,
    SupportSourceVersion,
    User,
    make_sessions,
)
from techresearch.support.corpus_import import (
    SupportCorpusImporter,
    validate_corpus_manifest,
    write_import_record,
)
from techresearch.support.local_corpus import (
    SupportLocalCorpusImporter,
    prepare_local_manifest,
    validate_local_manifest,
    write_local_import_record,
)
from techresearch.support.retrieval import SupportRetrievalService
from techresearch.support.review import SupportReviewService
from techresearch.support.tokenization import DEFAULT_RESOURCE_DIR, QwenSizingCounter

ROOT = Path(__file__).resolve().parents[2]
PARENT_DRIVER_SHA256 = "63107dd5c93a4ce2883b2fe564652ca91e166ef183a1466f70fb40b9d386cffc"
OFFICIAL_MANIFEST = "data/support-agent/source-manifest.json"
LOCAL_MANIFEST = "data/support-agent/manuals/manifest.json"
DATASET = "data/support-agent/evaluation/candidates-v2.jsonl"
OLD_A4_SCHEMA = "b07a4_cd33730f1e884b8ab6e8539aef0bb39c"
OLD_A4_OWNER = "9c925806-dde0-4370-9802-574debaf8bf7"
OLD_A4_OWNERSHIP = "artifacts/support-agent/S6/B07-A4-official-first/ownership.json"
MANUAL_ALIASES = frozenset({
    "task-lifecycle", "worker-consumption", "message-publication", "storage-access",
    "downstream-requests", "read-only-observation-policy",
})
READY_FIELDS = frozenset({
    "status", "source_id", "source_version_id", "job_id", "parsed_artifact_id",
    "raw_hash", "content_hash", "index_status", "media_type",
})
LOCAL_SOURCE_FIELDS = frozenset({
    "alias", "uri", "component", "declared_version", "title", "attribution",
    "code_references", "imported_at", *READY_FIELDS,
})
REQUIRED_INPUTS = frozenset({
    OFFICIAL_MANIFEST, LOCAL_MANIFEST, DATASET,
    "data/support-agent/models/qwen3-sizing/manifest.json",
    "data/support-agent/models/qwen3-sizing/tokenizer.json",
    *("data/support-agent/manuals/" + alias + ".md" for alias in MANUAL_ALIASES),
})
PURE_FUNCTIONS = (
    "_stamp", "_canonical", "_uuid", "_fingerprint", "_ready",
    "assert_manual_inputs_and_source_references", "assert_new_owned_schema",
    "assert_old_a4_readonly_preserved", "assert_actual_official_acquisition",
    "assert_local_record_and_saved_bytes", "assert_combined_current_support_corpus",
    "assert_local_replay_preserves_persisted_state", "assert_keyword_hits_and_isolation",
    "assert_standalone_local_cli", "assert_cli_output_not_overwritten",
    "assert_original_input_bytes_preserved", "assert_retained_schema_and_disposed_connections",
)
ASSERTION_FILE = ROOT / "artifacts/support-agent/S6/B07-L4c-live-assertions-v3.py"
ASSERTION_SHA256 = "93ad52dbd316d6150928aae31f31dd7e919c6e84f6ae477acc95b9f10aea7e73"
SOURCE_PATHS = (
    "src/techresearch/support/local_corpus.py", "src/techresearch/support/corpus_import.py",
    "src/techresearch/support/ingestion.py", "src/techresearch/support/review.py",
    "src/techresearch/support/parsers.py", "src/techresearch/support/chunking.py",
    "src/techresearch/support/retrieval.py", "src/techresearch/support/tokenization.py",
    "src/techresearch/cli.py", "src/techresearch/storage.py", "src/techresearch/config.py",
    "src/techresearch/acquisition.py", "pyproject.toml", "uv.lock",
)


def _stamp(value: str) -> datetime:
    assert type(value) is str
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    assert parsed.tzinfo is not None and parsed.utcoffset() is not None
    return parsed


def _canonical(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False).encode("utf-8")


def _uuid(value: str) -> str:
    assert type(value) is str and str(UUID(value)) == value
    return value


def _fingerprint(value: dict) -> None:
    assert type(value) is dict
    assert value["fingerprint"] == sha256(_canonical({
        key: item for key, item in value.items() if key != "fingerprint"
    })).hexdigest()


def _ready(record: dict) -> list[dict]:
    return [row for row in record["sources"] if row["status"] == "ready"]


def assert_manual_inputs_and_source_references(
    manifest: dict, manual_bytes: dict[str, bytes], code_bytes: dict[str, bytes],
) -> None:
    """Input declarations name actual neutral UTF8 files and current source bytes."""
    assert set(manifest) == {"schema_version", "source_count", "sources"}
    assert manifest["schema_version"] == "support-local-corpus-manifest-v1"
    assert manifest["source_count"] == len(manifest["sources"]) == 6
    assert {row["source_id"] for row in manifest["sources"]} == MANUAL_ALIASES
    assert set(manual_bytes) == {row["path"] for row in manifest["sources"]}
    assert len({row["uri"] for row in manifest["sources"]}) == 6
    references = set()
    for item in manifest["sources"]:
        alias, raw = item["source_id"], manual_bytes[item["path"]]
        assert item["path"] == alias + ".md"
        assert item["source_type"] == "project_manual" and item["media_type"] == "text/markdown"
        assert item["uri"] == "support-manual://supportlab/" + alias
        assert item["component"] == "SupportLab" and item["version"] == "manual-1"
        assert type(raw) is bytes and raw and len(raw) == item["byte_size"] <= 256 * 1024
        assert sha256(raw).hexdigest() == item["raw_sha256"]
        text = raw.decode("utf-8")
        assert text.strip() and item["title"] in text
        public = _canonical({"title": item["title"], "uri": item["uri"], "text": text}).decode("utf-8")
        assert re.search(r"\bF0[0-4]\b|oracle|gold_answer|--scenario|--control-root|control\.lock|journal/", public) is None
        assert re.search(r"(?<![A-Za-z0-9_])[A-Za-z]:[\\/]", item["title"] + "\n" + text) is None
        assert len(item["code_references"]) >= 1
        for reference in item["code_references"]:
            path = reference["path"]
            assert path.startswith("src/") and path.endswith(".py")
            assert type(code_bytes[path]) is bytes and sha256(code_bytes[path]).hexdigest() == reference["sha256"]
            references.add(path)
    assert set(code_bytes) == references
    assert sum(len(raw) for raw in manual_bytes.values()) == sum(row["byte_size"] for row in manifest["sources"])


def assert_new_owned_schema(ownership: dict, facts: dict, *, driver_pid: int) -> None:
    """Only a new, explicitly owned research_test schema may receive this corpus."""
    assert re.fullmatch(r"b07l4c_[0-9a-f]{32}", ownership["schema"])
    assert ownership["schema"] != OLD_A4_SCHEMA
    _uuid(ownership["owner_id"])
    assert ownership["owner_id"] != OLD_A4_OWNER
    assert ownership["driver_pid"] == driver_pid
    assert ownership["database"] == facts["database"] == "research_test"
    assert ownership["database_host"] == "127.0.0.1" and ownership["database_port"] == 15434
    assert facts["schema"] == ownership["schema"] and facts["schema_owner_is_current_user"] is True
    assert facts["registered_user_id"] == ownership["owner_id"]
    assert facts["registered_username"] == ownership["username"]
    assert facts["vector_extension_exists"] is True
    assert ownership["retain_schema"] is True
    assert Path(ownership["data_root"]).is_relative_to(Path(ownership["output"]))


def assert_old_a4_readonly_preserved(before: dict, after: dict) -> None:
    """Old evidence and old tables are sampled read-only, never copied into this run."""
    assert before == after
    assert before["schema"] == OLD_A4_SCHEMA and before["owner_id"] == OLD_A4_OWNER
    assert before["transaction_read_only"] == "on"
    assert before["source_count"] == before["version_count"] == 15
    assert before["source_version_digest"] and before["artifact_digest"]
    assert before["ownership_sha256"] and before["ownership_path"] == OLD_A4_OWNERSHIP


def assert_actual_official_acquisition(record: dict, manifest: dict, owner_id: str, events: list[dict]) -> None:
    """Real WebTools attempts are required; saved-byte replay cannot satisfy this gate."""
    official.verify_record(record, manifest, owner_id, events)
    assert len(events) == 15 and all(event["real_network"] is True for event in events)
    assert record["schema_version"] == "support-corpus-import-v1"
    assert all("url" in source and "fetched_at" in source and "uri" not in source for source in record["sources"])
    for event in events:
        assert _stamp(event["started_at"]) <= _stamp(event["finished_at"])


def assert_local_record_and_saved_bytes(
    record: dict, manifest: dict, owner_id: str, snapshot: dict, manual_bytes: dict[str, bytes],
) -> None:
    _fingerprint(record)
    assert set(record) == {"schema_version", "owner_id", "manifest_fingerprint", "imported_at", "status", "sources", "fingerprint"}
    assert record["schema_version"] == "support-local-corpus-import-v1" and record["owner_id"] == owner_id
    assert record["manifest_fingerprint"] == sha256(_canonical(manifest)).hexdigest()
    _stamp(record["imported_at"])
    assert record["status"] == "completed" and len(record["sources"]) == 6
    versions = {version["source_version_id"]: version for version in snapshot["versions"]}
    for selected, saved in zip(manifest["sources"], record["sources"], strict=True):
        assert set(saved) == LOCAL_SOURCE_FIELDS
        assert saved["alias"] == selected["source_id"] and saved["uri"] == selected["uri"]
        assert saved["title"] == selected["title"] and saved["component"] == selected["component"]
        assert saved["declared_version"] == selected["version"]
        assert saved["attribution"] == selected["license_or_attribution"]
        assert saved["code_references"] == selected["code_references"]
        assert "url" not in saved and "fetched_at" not in saved
        assert _stamp(record["imported_at"]) <= _stamp(saved["imported_at"])
        assert saved["status"] == "ready" and saved["media_type"] == "text/markdown"
        assert saved["index_status"] == "keyword_ready"
        for key in ("source_id", "source_version_id", "job_id", "parsed_artifact_id"):
            _uuid(saved[key])
        raw = manual_bytes[selected["path"]]
        assert saved["raw_hash"] == selected["raw_sha256"] == sha256(raw).hexdigest()
        actual = versions[saved["source_version_id"]]
        assert actual["uri"] == saved["uri"] and actual["title"] == saved["title"]
        assert actual["source_id"] == saved["source_id"]
        assert actual["raw_hash"] == saved["raw_hash"] and actual["content_hash"] == saved["content_hash"]
        assert actual["artifacts"]["parsed"]["id"] == saved["parsed_artifact_id"]
        assert actual["artifacts"]["original"]["byte_size"] == len(raw)


def assert_combined_current_support_corpus(
    official_record: dict, local_record: dict, snapshot: dict, db_facts: dict, *,
    owner_id: str, schema: str, data_root: Path, counter,
) -> None:
    """Current source pointers, formal jobs, actual files and all21 keyword indexes agree."""
    assert official_record["status"] == local_record["status"] == "completed"
    assert len(_ready(official_record)) == 15 and len(_ready(local_record)) == 6
    rows = [*_ready(official_record), *_ready(local_record)]
    assert len({row["source_id"] for row in rows}) == len({row["source_version_id"] for row in rows}) == 21
    assert snapshot["owner_id"] == owner_id and len(snapshot["versions"]) == 21
    assert set(snapshot["version_ids"]) == {row["source_version_id"] for row in rows}
    official.verify_snapshot(snapshot, data_root, counter)
    assert isinstance(counter, official.QwenSizingCounter)
    assert db_facts["database"] == "research_test" and db_facts["schema"] == schema
    assert db_facts["counts"]["support_sources"] == db_facts["counts"]["support_versions"] == 21
    assert db_facts["counts"]["support_jobs"] == 21 and db_facts["counts"]["support_artifacts"] == 42
    assert db_facts["counts"]["support_chunks"] >= 21
    assert db_facts["counts"]["embedding_chunks"] == 0
    assert db_facts["counts"]["terms_chunks"] == db_facts["counts"]["support_chunks"]
    assert all(db_facts["counts"][name] == 0 for name in ("legacy_sources", "legacy_versions", "research", "support_runs"))
    versions = {version["source_version_id"]: version for version in snapshot["versions"]}
    assert set(db_facts["sources"]) == {row["source_id"] for row in rows}
    assert set(db_facts["jobs"]) == {row["job_id"] for row in rows}
    for row in rows:
        version, current, job = versions[row["source_version_id"]], db_facts["sources"][row["source_id"]], db_facts["jobs"][row["job_id"]]
        uri = row.get("uri", row.get("url"))
        assert current == {"owner_id": owner_id, "uri": uri, "current_version_id": row["source_version_id"], "deleted_at": None}
        assert job["owner_id"] == owner_id and job["source_id"] == row["source_id"]
        assert job["version_id"] == row["source_version_id"]
        assert job["status"] in {"ready", "deduplicated"} and job["stage"] == "completed"
        assert version["raw_hash"] == row["raw_hash"] and version["content_hash"] == row["content_hash"]
        assert version["artifacts"]["parsed"]["id"] == row["parsed_artifact_id"]
        assert version["embedding_profile"] is None and version["indexed_chunk_count"] == 0


def assert_local_replay_preserves_persisted_state(first: dict, replay: dict, before: dict, after: dict) -> None:
    _fingerprint(first)
    _fingerprint(replay)
    assert first["schema_version"] == replay["schema_version"] == "support-local-corpus-import-v1"
    assert first["status"] == replay["status"] == "completed"
    assert first["owner_id"] == replay["owner_id"] and first["manifest_fingerprint"] == replay["manifest_fingerprint"]
    assert len(first["sources"]) == len(replay["sources"]) == 6
    for original, repeated in zip(first["sources"], replay["sources"], strict=True):
        assert {k: v for k, v in original.items() if k != "imported_at"} == {
            k: v for k, v in repeated.items() if k != "imported_at"
        }
    assert before == after
    assert set(before) == {"sources", "versions", "jobs", "artifacts", "chunks", "file_facts"}
    assert len(before["sources"]) == len(before["versions"]) == len(before["jobs"]) == 21
    assert len(before["artifacts"]) == len(before["file_facts"]) == 42
    assert before["chunks"]
    assert all(set(fact) == {"sha256", "byte_size", "mtime_ns"} for fact in before["file_facts"].values())


def assert_keyword_hits_and_isolation(case: dict, snapshot: dict, local_record: dict, *, owner_id: str) -> None:
    assert case["scheme"] == "keyword" and case["provider"] is None and case["query"] == "队列"
    assert case["owner_id"] == owner_id and case["limit"] == 10
    worker = next(row for row in local_record["sources"] if row["alias"] == "worker-consumption")
    assert case["version_ids"] == [worker["source_version_id"]]
    assert 1 <= len(case["hits"]) <= 10 and case["other_owner_hits"] == []
    assert case["other_owner_id"] != owner_id
    version = next(row for row in snapshot["versions"] if row["source_version_id"] == worker["source_version_id"])
    chunks = {row["id"]: row for row in version["chunks"]}
    for hit in case["hits"]:
        assert hit["source_id"] == worker["source_id"] and hit["source_version_id"] == worker["source_version_id"]
        chunk = chunks[hit["chunk_id"]]
        assert hit["start"] == chunk["start"] and hit["end"] == chunk["end"]
        assert hit["text"] == chunk["text"] == version["body"][hit["start"]:hit["end"]]
        assert hit["citation"]["quote"] == hit["text"]
        assert hit["citation"]["source_version_id"] == worker["source_version_id"]
        assert hit["citation"]["chunk_id"] == hit["chunk_id"]


def assert_standalone_local_cli(receipt: dict, record: dict, output: Path, *, driver_pid: int) -> None:
    assert receipt["command"] == "python -m techresearch.cli support-import-manuals"
    assert type(receipt["pid"]) is int and receipt["pid"] != driver_pid
    assert receipt["driver_pid"] == driver_pid and receipt["exited"] is True
    assert receipt["returncode"] == 0 and receipt["contains_traceback"] is False
    assert _stamp(receipt["started_at"]) <= _stamp(receipt["finished_at"])
    assert receipt["stdout_json"] == {
        "status": "completed", "output": str(output), "sources": 6, "fingerprint": record["fingerprint"],
    }
    assert re.fullmatch(r"[0-9a-f]{64}", receipt["stdout_sha256"])
    assert re.fullmatch(r"[0-9a-f]{64}", receipt["stderr_sha256"])
    assert json.loads(output.read_text(encoding="utf-8")) == record


def assert_cli_output_not_overwritten(before: dict, after: dict, receipt: dict, *, driver_pid: int) -> None:
    assert before == after and set(before) == {"sha256", "byte_size", "mtime_ns"}
    assert receipt["pid"] != driver_pid and receipt["driver_pid"] == driver_pid
    assert receipt["returncode"] == 2 and receipt["exited"] is True and receipt["contains_traceback"] is False


def assert_original_input_bytes_preserved(before: dict[str, str], after: dict[str, str]) -> None:
    assert before == after and REQUIRED_INPUTS <= set(before)
    assert all(re.fullmatch(r"[0-9a-f]{64}", value) for value in before.values())


def assert_retained_schema_and_disposed_connections(final: dict, ownership: dict) -> None:
    assert final["schema"] == ownership["schema"] and final["owner_id"] == ownership["owner_id"]
    assert final["schema_created"] is True and final["schema_retained"] is True
    assert final["connections_disposed"] is True
    assert final["cleanup"] == "connections_disposed_private_schema_and_artifacts_retained"
    assert final["models_called"] is False and final["model_calls_real"] is False
    assert final["human_review_signed"] is False and final["candidate_binding_changed"] is False
    assert final["symlink_boundary_scope"] == "normal_local_paths_only_linux_link_gate_pending"


def prepared_proof() -> dict:
    assert sha256(Path(official.__file__).read_bytes()).hexdigest() == PARENT_DRIVER_SHA256
    raw = ASSERTION_FILE.read_bytes()
    assert sha256(raw).hexdigest() == ASSERTION_SHA256
    frozen = ast.parse(raw.decode("utf-8"))
    current = ast.parse(Path(__file__).read_text(encoding="utf-8"))
    old = {node.name: node for node in frozen.body if isinstance(node, ast.FunctionDef)}
    nodes = {node.name: node for node in current.body if isinstance(node, ast.FunctionDef)}
    assert set(PURE_FUNCTIONS) <= set(old) and set(PURE_FUNCTIONS) <= set(nodes)
    hashes = {}
    for name in PURE_FUNCTIONS:
        expected = ast.dump(old[name], include_attributes=False)
        assert ast.dump(nodes[name], include_attributes=False) == expected
        hashes[name] = sha256(expected.encode()).hexdigest()
    assert {ast.dump(node, include_attributes=False) for node in frozen.body if isinstance(node, ast.Assign)} <= {
        ast.dump(node, include_attributes=False) for node in current.body if isinstance(node, ast.Assign)
    }
    return {
        "status": "frozen_asts_and_original_constants_unchanged", "snapshot_sha256": ASSERTION_SHA256,
        "parent_driver_sha256": PARENT_DRIVER_SHA256,
        "function_ast_sha256": hashes,
        "assertion_functions": 12, "helper_functions": 5,
        "assertions_frozen": True, "fixture_implemented": True,
    }


class LocalCorpusAcceptance:
    def __init__(self, base_url, output: Path):
        self.base_url, self.output = base_url, output
        self.owner_tag, self.owner_id = uuid4().hex, str(uuid4())
        self.other_owner_id = str(uuid4())
        self.schema = "b07l4c_" + self.owner_tag
        self.username = "b07l4c-corpus-" + self.owner_tag
        self.url = base_url.update_query_dict({"options": "-csearch_path=" + self.schema + ",public", "connect_timeout": "5"})
        self.data_root = (output / "support-data").resolve()
        self.stage, self.sessions, self.schema_created = "initialization", None, False
        self.connections_disposed = False
        self.driver_hash = sha256(Path(__file__).read_bytes()).hexdigest()
        self.source_hashes = {path: sha256((ROOT / path).read_bytes()).hexdigest() for path in SOURCE_PATHS}
        self.result = {
            "schema_version": "support-local-corpus-live-acceptance-v1", "started_at": official.timestamp(),
            "status": "running", "schema": self.schema, "owner_id": self.owner_id,
            "database": "research_test", "database_host": "127.0.0.1", "database_port": 15434,
            "username": self.username, "models_called": False, "model_calls_real": False,
            "human_review_signed": False, "candidate_binding_changed": False,
            "symlink_boundary_scope": "normal_local_paths_only_linux_link_gate_pending",
            "requires_serial_database_suites": True, "driver_sha256": self.driver_hash,
            "assertion_stage_sha256": ASSERTION_SHA256, "checks": [], "cli_processes": [],
        }

    def save(self, name, value):
        path = self.output / name
        path.parent.mkdir(parents=True, exist_ok=True)
        official.write_json_exclusive(path, value)

    def progress(self, event, **detail):
        entry = {"observed_at": official.timestamp(), "stage": self.stage, "event": event, **detail}
        with (self.output / "progress.jsonl").open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(entry, ensure_ascii=False, sort_keys=True) + "\n")
        print(json.dumps(entry, ensure_ascii=False), flush=True)

    def checked(self, name, **detail):
        self.result["checks"].append({"name": name, "status": "passed", **detail})
        self.progress("check_passed", name=name)

    def input_hashes(self):
        paths = set(REQUIRED_INPUTS) | {OLD_A4_OWNERSHIP}
        paths.update(ref["path"] for item in self.local_manifest["sources"] for ref in item["code_references"])
        return {name: sha256((ROOT / name).read_bytes()).hexdigest() for name in sorted(paths)}

    @staticmethod
    def serializable(value):
        if isinstance(value, datetime):
            return value.astimezone(UTC).isoformat()
        if isinstance(value, dict):
            return {str(key): LocalCorpusAcceptance.serializable(item) for key, item in value.items()}
        if isinstance(value, (tuple, list)):
            return [LocalCorpusAcceptance.serializable(item) for item in value]
        return value

    @staticmethod
    def table_digest(connection, schema, table):
        statement = psycopg.sql.SQL("SELECT row_to_json(t)::text FROM {}.{} AS t ORDER BY row_to_json(t)::text").format(
            psycopg.sql.Identifier(schema), psycopg.sql.Identifier(table),
        )
        digest, count = sha256(), 0
        with connection.cursor() as cursor:
            cursor.execute(statement)
            for (row,) in cursor:
                raw = row.encode("utf-8")
                digest.update(len(raw).to_bytes(8, "big"))
                digest.update(raw)
                count += 1
        return {"rows": count, "sha256": digest.hexdigest()}

    def old_a4_and_public(self):
        ownership_path = ROOT / OLD_A4_OWNERSHIP
        ownership = json.loads(ownership_path.read_text(encoding="utf-8"))
        assert ownership["schema"] == OLD_A4_SCHEMA and ownership["owner_id"] == OLD_A4_OWNER
        old_root = Path(ownership["data_root"]).resolve(strict=True)
        assert old_root.is_relative_to((ROOT / "artifacts/support-agent/S6/B07-A4-official-first").resolve())
        readonly = self.base_url.update_query_dict({
            "options": "-cdefault_transaction_read_only=on -cstatement_timeout=10000", "connect_timeout": "5",
        }).set(drivername="postgresql")
        with psycopg.connect(readonly.render_as_string(hide_password=False), autocommit=True) as connection:
            assert connection.execute("SELECT current_database()").fetchone()[0] == "research_test"
            assert connection.execute("SHOW transaction_read_only").fetchone()[0] == "on"
            source = self.table_digest(connection, OLD_A4_SCHEMA, "support_sources")
            versions = self.table_digest(connection, OLD_A4_SCHEMA, "support_source_versions")
            artifacts = self.table_digest(connection, OLD_A4_SCHEMA, "support_artifacts")
            paths = connection.execute(psycopg.sql.SQL("SELECT path, sha256, byte_size FROM {}.support_artifacts ORDER BY id").format(
                psycopg.sql.Identifier(OLD_A4_SCHEMA),
            )).fetchall()
            file_facts = {}
            for name, expected_sha, expected_size in paths:
                path = Path(name).resolve(strict=True)
                assert path.is_relative_to(old_root)
                raw = path.read_bytes()
                assert len(raw) == expected_size and sha256(raw).hexdigest() == expected_sha
                file_facts[path.relative_to(old_root).as_posix()] = {
                    "sha256": expected_sha, "byte_size": len(raw), "mtime_ns": path.stat().st_mtime_ns,
                }
            tables = connection.execute("SELECT table_name FROM information_schema.tables WHERE table_schema='public' AND table_type='BASE TABLE' ORDER BY table_name").fetchall()
            public = {name: self.table_digest(connection, "public", name) for (name,) in tables}
        return {
            "schema": OLD_A4_SCHEMA, "owner_id": OLD_A4_OWNER, "transaction_read_only": "on",
            "source_count": source["rows"], "version_count": versions["rows"],
            "source_version_digest": sha256(_canonical({"sources": source, "versions": versions})).hexdigest(),
            "artifact_digest": sha256(_canonical({"metadata": artifacts, "files": file_facts})).hexdigest(),
            "ownership_path": OLD_A4_OWNERSHIP, "ownership_sha256": sha256(ownership_path.read_bytes()).hexdigest(),
            "public_table_digests": public,
        }

    def prepare(self):
        self.save("assertion-proof.json", prepared_proof())
        self.official_manifest = json.loads((ROOT / OFFICIAL_MANIFEST).read_text(encoding="utf-8"))
        self.local_manifest = json.loads((ROOT / LOCAL_MANIFEST).read_text(encoding="utf-8"))
        validate_corpus_manifest(self.official_manifest)
        validate_local_manifest(self.local_manifest)
        self.manual_root = ROOT / "data/support-agent/manuals"
        self.manual_bytes = {item["path"]: (self.manual_root / item["path"]).read_bytes() for item in self.local_manifest["sources"]}
        self.code_bytes = {reference["path"]: (ROOT / reference["path"]).read_bytes()
                           for item in self.local_manifest["sources"] for reference in item["code_references"]}
        assert_manual_inputs_and_source_references(self.local_manifest, self.manual_bytes, self.code_bytes)
        prepare_local_manifest(self.local_manifest, self.manual_root, ROOT)
        self.inputs = self.input_hashes()
        self.counter = QwenSizingCounter.from_directory(DEFAULT_RESOURCE_DIR)
        assert isinstance(self.counter, QwenSizingCounter)
        tokenizer_hash = sha256((DEFAULT_RESOURCE_DIR / "tokenizer.json").read_bytes()).hexdigest()
        assert tokenizer_hash == official.TOKENIZER_SHA and self.counter.tokenizer_id.endswith(":sha256:" + tokenizer_hash)
        self.result.update(tokenizer_id=self.counter.tokenizer_id, tokenizer_sha256=tokenizer_hash,
                           counting_method=self.counter.counting_method)
        self.config = Settings(
            _env_file=None, database_url=self.url.render_as_string(hide_password=False),
            dashscope_api_key="", tavily_api_key="", github_personal_access_token="",
            langfuse_public_key="", langfuse_secret_key="", support_environments=[], support_mcp_connections=[],
        )
        self.ownership = {
            "owner_tag": self.owner_tag, "driver_pid": os.getpid(), "schema": self.schema,
            "owner_id": self.owner_id, "username": self.username, "created_at": official.timestamp(),
            "database": "research_test", "database_host": "127.0.0.1", "database_port": 15434,
            "data_root": str(self.data_root), "output": str(self.output), "retain_schema": True,
        }
        self.save("ownership.json", self.ownership)
        self.save("source-hashes.json", self.source_hashes)
        self.save("input-hashes.json", self.inputs)
        for name in {OFFICIAL_MANIFEST, LOCAL_MANIFEST, DATASET, *SOURCE_PATHS,
                     *("data/support-agent/manuals/" + item for item in self.manual_bytes), *self.code_bytes}:
            target = self.output / "source" / name
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("xb") as stream:
                stream.write((ROOT / name).read_bytes())
        (self.output / "source/driver.py").write_bytes(Path(__file__).read_bytes())
        (self.output / "source/assertions-first.py").write_bytes(ASSERTION_FILE.read_bytes())
        self.stage = "read_only_old_a4_and_public_before"
        self.old_before = self.old_a4_and_public()
        self.save("old-a4-public-before.json", self.old_before)
        self.stage = "owned_private_schema"
        with psycopg.connect(self.base_url.set(drivername="postgresql").render_as_string(hide_password=False),
                             autocommit=True, connect_timeout=5) as connection:
            assert connection.execute("SELECT current_database()").fetchone()[0] == "research_test"
            assert connection.execute("SELECT count(*) FROM pg_extension WHERE extname='vector'").fetchone()[0] == 1
            connection.execute(psycopg.sql.SQL("CREATE SCHEMA {} AUTHORIZATION CURRENT_USER").format(psycopg.sql.Identifier(self.schema)))
        self.schema_created = True
        self.sessions = make_sessions(self.config)
        engine = self.sessions.kw["bind"]
        with engine.connect() as connection:
            assert connection.scalar(text("SELECT current_database()")) == "research_test"
            assert connection.scalar(text("SELECT current_schema()")) == self.schema
            schema_owned = connection.scalar(text("SELECT schema_owner=current_user FROM information_schema.schemata WHERE schema_name=:schema"), {"schema": self.schema})
            assert schema_owned is True
        Base.metadata.create_all(engine.execution_options(schema_translate_map={None: self.schema}))
        assert set(Base.metadata.tables) <= set(inspect(engine).get_table_names(schema=self.schema))
        with self.sessions.begin() as session:
            session.add(User(id=self.owner_id, username=self.username, password_hash="acceptance-account-no-login"))
            session.add(User(id=self.other_owner_id, username="b07l4c-isolation-" + self.owner_tag,
                             password_hash="acceptance-isolation-account-no-login"))
        facts = {"database": "research_test", "schema": self.schema,
                 "schema_owner_is_current_user": schema_owned, "registered_user_id": self.owner_id,
                 "registered_username": self.username, "vector_extension_exists": True}
        assert_new_owned_schema(self.ownership, facts, driver_pid=os.getpid())
        self.save("new-schema-facts.json", facts)
        self.checked("new_owned_schema_user_and_manual_inputs")

    def cli(self, name, record_path):
        self.progress("cli_started", name=name)
        env = {**os.environ, "DATABASE_URL": self.config.database_url,
               "RESEARCH_TEST_DATABASE_URL": self.config.database_url, "PYTHONUTF8": "1",
               "PYTHONUNBUFFERED": "1", "SUPPORT_ENVIRONMENTS": "[]", "SUPPORT_MCP_CONNECTIONS": "[]"}
        for key in ("DASHSCOPE_API_KEY", "TAVILY_API_KEY", "GITHUB_PERSONAL_ACCESS_TOKEN", "LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY"):
            env[key] = ""
        executable = sys.executable
        if sys.platform == "win32":
            executable = sys._base_executable
            env["__PYVENV_LAUNCHER__"] = sys.executable
        command = [executable, "-X", "utf8", "-m", "techresearch.cli", "support-import-manuals",
                   "--username", self.username, "--manifest", str(ROOT / LOCAL_MANIFEST),
                   "--manual-root", str(self.manual_root), "--code-root", str(ROOT),
                   "--data-root", str(self.data_root), "--output", str(record_path)]
        started = official.timestamp()
        process = subprocess.Popen(command, cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   text=True, encoding="utf-8", errors="replace",
                                   creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0)
        try:
            stdout, stderr = process.communicate(timeout=60)
        except subprocess.TimeoutExpired:
            process.kill()
            process.communicate(timeout=10)
            self.result["cli_processes"].append({"name": name, "pid": process.pid, "status": "timed_out", "exited": process.poll() is not None})
            raise TimeoutError("manual_import_cli_deadline") from None
        try:
            payload = json.loads(stdout) if stdout.strip() else None
        except ValueError:
            payload = None
        receipt = {
            "name": name, "pid": process.pid, "driver_pid": os.getpid(),
            "command": "python -m techresearch.cli support-import-manuals", "returncode": process.returncode,
            "exited": True, "started_at": started, "finished_at": official.timestamp(),
            "stdout_json": payload, "stdout_sha256": sha256(stdout.encode("utf-8")).hexdigest(),
            "stderr_sha256": sha256(stderr.encode("utf-8")).hexdigest(),
            "stderr_nonempty": bool(stderr), "contains_traceback": "Traceback" in stderr,
        }
        self.result["cli_processes"].append(receipt)
        self.save("cli/" + name + ".json", receipt)
        self.progress("cli_finished", name=name, returncode=process.returncode)
        return receipt

    def persisted_state(self):
        state = {}
        with self.sessions() as session:
            models = {"sources": SupportSource, "versions": SupportSourceVersion, "jobs": SupportIngestionJob,
                      "artifacts": SupportArtifact, "chunks": SupportChunk}
            for name, model in models.items():
                rows = session.execute(select(model.__table__).order_by(model.id)).mappings().all()
                state[name] = [self.serializable(dict(row)) for row in rows]
            artifacts = list(session.scalars(select(SupportArtifact).order_by(SupportArtifact.id)))
        state["file_facts"] = {}
        for artifact in artifacts:
            path = Path(artifact.path).resolve(strict=True)
            assert path.is_relative_to(self.data_root)
            state["file_facts"][artifact.id] = {
                "sha256": sha256(path.read_bytes()).hexdigest(), "byte_size": path.stat().st_size,
                "mtime_ns": path.stat().st_mtime_ns,
            }
        return state

    def db_facts(self):
        with self.sessions() as session:
            counts = {name: session.scalar(select(func.count()).select_from(model)) for name, model in {
                "support_sources": SupportSource, "support_versions": SupportSourceVersion,
                "support_jobs": SupportIngestionJob, "support_artifacts": SupportArtifact,
                "support_chunks": SupportChunk, "legacy_sources": Source, "legacy_versions": SourceVersion,
                "research": Research, "support_runs": SupportRun,
            }.items()}
            counts["embedding_chunks"] = session.scalar(select(func.count()).select_from(SupportChunk).where(SupportChunk.embedding.is_not(None)))
            counts["terms_chunks"] = session.scalar(select(func.count()).select_from(SupportChunk).where(SupportChunk.terms.is_not(None)))
            sources = {row.id: {"owner_id": row.owner_id, "uri": row.uri, "current_version_id": row.current_version_id,
                                "deleted_at": self.serializable(row.deleted_at)} for row in session.scalars(select(SupportSource))}
            jobs = {row.id: {"owner_id": row.owner_id, "source_id": row.source_id, "version_id": row.version_id,
                             "status": row.status, "stage": row.stage} for row in session.scalars(select(SupportIngestionJob))}
            return {"database": session.scalar(text("SELECT current_database()")),
                    "schema": session.scalar(text("SELECT current_schema()")), "counts": counts, "sources": sources, "jobs": jobs}

    def snapshot(self, records):
        ids = sorted({row["source_version_id"] for record in records for row in _ready(record)})
        if not ids:
            return None
        snapshot = SupportReviewService(self.sessions, self.data_root).capture_snapshot(self.owner_id, ids)
        official.verify_snapshot(snapshot, self.data_root, self.counter)
        return snapshot

    async def exercise(self):
        self.prepare()
        self.stage = "real_official_acquisition"
        web = official.ObservedWeb(self.config, self.official_manifest, self.output, self.progress)
        imported = await SupportCorpusImporter(self.sessions, self.data_root, web, counter=self.counter).import_manifest(self.owner_id, self.official_manifest)
        write_import_record(imported, self.output / "official-import-record.json")
        assert_actual_official_acquisition(imported, self.official_manifest, self.owner_id, web.events)
        self.result.update(official_import_status=imported["status"], real_network_attempts=len(web.events))
        self.checked("all15_actual_official_attempts_saved", successful=sum(event["status"] == "fetched" for event in web.events))
        self.stage = "standalone_first_local_import"
        local_path = self.output / "local-cli-import-record.json"
        receipt = self.cli("manuals-first", local_path)
        if not local_path.is_file():
            self.result.update(status="blocked_source_failures", local_import_status="record_missing",
                               blockers=[{"source": "local_cli", "code": "local_record_missing"}])
            return
        local = json.loads(local_path.read_text(encoding="utf-8"))
        self.result["local_import_status"] = local["status"]
        snapshot = self.snapshot([imported, local])
        if snapshot is not None:
            self.save("snapshot-after-first-import.json", snapshot)
        self.save("db-after-first-import.json", self.db_facts())
        if receipt["returncode"] != 0 or local["status"] != "completed":
            self.result.update(status="blocked_source_failures", blockers=[
                {"source": "local", "alias": row["alias"], "code": row.get("error_code", "not_ready")}
                for row in local["sources"] if row["status"] != "ready"
            ])
            return
        assert snapshot is not None
        assert_standalone_local_cli(receipt, local, local_path, driver_pid=os.getpid())
        assert_local_record_and_saved_bytes(local, self.local_manifest, self.owner_id, snapshot, self.manual_bytes)
        self.checked("standalone_cli_imported_six_project_manuals_with_actual_sizing")
        self.stage = "same_manual_bytes_replay"
        before = self.persisted_state()
        self.save("persisted-state-before-local-replay.json", before)
        repeated = SupportLocalCorpusImporter(self.sessions, self.data_root, self.manual_root, ROOT,
                                             counter=self.counter).import_manifest(self.owner_id, self.local_manifest)
        write_local_import_record(repeated, self.output / "local-service-replay-record.json")
        after = self.persisted_state()
        self.save("persisted-state-after-local-replay.json", after)
        if imported["status"] == "completed":
            assert_local_replay_preserves_persisted_state(local, repeated, before, after)
        else:
            assert before == after
        snapshot = self.snapshot([imported, repeated])
        assert snapshot is not None
        assert_local_record_and_saved_bytes(repeated, self.local_manifest, self.owner_id, snapshot, self.manual_bytes)
        self.checked("local_repeat_preserves_all_existing_rows_files_and_mtimes")
        self.stage = "existing_cli_output_rejected"
        file_before = {"sha256": sha256(local_path.read_bytes()).hexdigest(), "byte_size": local_path.stat().st_size,
                       "mtime_ns": local_path.stat().st_mtime_ns}
        rejected = self.cli("manuals-existing-output", local_path)
        file_after = {"sha256": sha256(local_path.read_bytes()).hexdigest(), "byte_size": local_path.stat().st_size,
                      "mtime_ns": local_path.stat().st_mtime_ns}
        assert_cli_output_not_overwritten(file_before, file_after, rejected, driver_pid=os.getpid())
        assert self.persisted_state() == after
        self.save("cli-existing-output-file-facts.json", {"before": file_before, "after": file_after})
        self.checked("existing_cli_record_rejected_without_file_or_database_change")
        self.stage = "actual_chinese_keyword_retrieval"
        worker = next(row for row in repeated["sources"] if row["alias"] == "worker-consumption")
        retrieval = SupportRetrievalService(self.sessions)
        other_owner = self.other_owner_id
        with self.sessions() as session:
            other_user = session.get(User, other_owner)
            assert other_user is not None and other_user.id != self.owner_id
            assert session.scalar(select(func.count()).select_from(SupportSource).where(SupportSource.owner_id == other_owner)) == 0
            isolation_user = {"id": other_user.id, "username": other_user.username, "owned_sources": 0}
        self.save("registered-keyword-isolation-user.json", isolation_user)
        hits = await retrieval.search(self.owner_id, "队列", None, scheme="keyword", version_ids=[worker["source_version_id"]], limit=10)
        other = await retrieval.search(other_owner, "队列", None, scheme="keyword", version_ids=[worker["source_version_id"]], limit=10)
        keyword = {"owner_id": self.owner_id, "other_owner_id": other_owner, "query": "队列", "provider": None,
                   "scheme": "keyword", "version_ids": [worker["source_version_id"]], "limit": 10,
                   "hits": hits, "other_owner_hits": other}
        assert_keyword_hits_and_isolation(keyword, snapshot, repeated, owner_id=self.owner_id)
        self.save("chinese-keyword-and-owner-isolation.json", keyword)
        self.checked("actual_chinese_keyword_hits_preserve_version_and_unicode_positions")
        self.stage = "combined_current_support_verification"
        facts = self.db_facts()
        self.save("combined-support-db-facts.json", facts)
        self.save("combined-support-snapshot.json", snapshot)
        self.result["support_source_count"] = facts["counts"]["support_sources"]
        self.result["ready_version_count"] = len(snapshot["version_ids"])
        if imported["status"] == "completed":
            assert_combined_current_support_corpus(imported, repeated, snapshot, facts,
                                                   owner_id=self.owner_id, schema=self.schema,
                                                   data_root=self.data_root, counter=self.counter)
            self.checked("all21_current_support_versions_keyword_only_and_no_legacy_writes")
            self.result["status"] = "passed_actual_official15_local6_cli_replay_and_keyword"
        else:
            self.result.update(status="blocked_source_failures", blockers=[
                {"source": "official", "alias": row["alias"], "code": row["error_code"]}
                for row in imported["sources"] if row["status"] == "failed"
            ])

    async def run(self):
        try:
            await self.exercise()
        except BaseException as exc:
            self.result.update(status="failed", failed_stage=self.stage, error_type=type(exc).__name__)
            locations, trace = [], exc.__traceback__
            while trace is not None:
                if Path(trace.tb_frame.f_code.co_filename).resolve() == Path(__file__).resolve():
                    locations.append({"function": trace.tb_frame.f_code.co_name, "line": trace.tb_lineno})
                trace = trace.tb_next
            self.result["driver_locations"] = locations
            self.progress("driver_failed", error_type=type(exc).__name__)
        finally:
            try:
                if hasattr(self, "old_before"):
                    after = self.old_a4_and_public()
                    assert_old_a4_readonly_preserved(self.old_before, after)
                    self.save("old-a4-public-after.json", after)
                    self.checked("old_a4_and_public_tables_readonly_unchanged")
                if hasattr(self, "inputs"):
                    assert_original_input_bytes_preserved(self.inputs, self.input_hashes())
                    for path, expected in self.source_hashes.items():
                        assert sha256((ROOT / path).read_bytes()).hexdigest() == expected
                    assert sha256(Path(__file__).read_bytes()).hexdigest() == self.driver_hash
                    self.checked("original_inputs_and_host_sources_unchanged")
            except BaseException as exc:
                self.result.update(status="failed", failed_stage="final_readonly_integrity", error_type=type(exc).__name__)
            if self.sessions is not None:
                try:
                    self.sessions.kw["bind"].dispose()
                    self.connections_disposed = True
                except BaseException as exc:
                    self.result.update(status="failed", failed_stage="connection_disposal", error_type=type(exc).__name__)
            settings.cache_clear()
            self.result.update(finished_at=official.timestamp(), schema_created=self.schema_created,
                               schema_retained=self.schema_created, connections_disposed=self.connections_disposed,
                               cleanup="connections_disposed_private_schema_and_artifacts_retained")
            if self.result["status"] == "passed_actual_official15_local6_cli_replay_and_keyword":
                try:
                    assert_retained_schema_and_disposed_connections(self.result, self.ownership)
                except AssertionError:
                    self.result.update(status="failed", failed_stage="final_retention_contract", error_type="AssertionError")
            self.progress("driver_finished", status=self.result["status"])
            self.save("acceptance.json", self.result)
            self.save("checksums.json", {path.relative_to(self.output).as_posix(): sha256(path.read_bytes()).hexdigest()
                                         for path in sorted(self.output.rglob("*")) if path.is_file() and path.name != "checksums.json"})
        return 0 if self.result["status"] == "passed_actual_official15_local6_cli_replay_and_keyword" else 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--database-url", help="Optional explicit test URL; otherwise use RESEARCH_TEST_DATABASE_URL")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    proof = prepared_proof()
    if not args.execute:
        print(json.dumps({
            "status": "dry_run_no_resources_created", "assertions": proof,
            "planned_official_sources": 15, "planned_local_sources": 6,
            "planned_total_support_versions": 21, "actual_network": False,
            "actual_database_mutations": False, "actual_model_calls": False,
        }))
        return 0
    database_url = args.database_url or os.environ.get("RESEARCH_TEST_DATABASE_URL")
    if not database_url or args.output is None:
        parser.error("--execute requires explicit RESEARCH_TEST_DATABASE_URL or --database-url and fresh S6 --output")
    base_url = official.guarded_database_url(database_url)
    output, allowed = args.output.resolve(), (ROOT / "artifacts/support-agent/S6").resolve()
    if output == allowed or not output.is_relative_to(allowed) or output.exists():
        parser.error("--output must be fresh and strictly inside S6")
    output.mkdir(parents=True, exist_ok=False)
    driver = LocalCorpusAcceptance(base_url, output)
    factory = asyncio.SelectorEventLoop if sys.platform == "win32" else asyncio.new_event_loop
    with asyncio.Runner(loop_factory=factory) as runner:
        return runner.run(driver.run())


if __name__ == "__main__":
    raise SystemExit(main())
