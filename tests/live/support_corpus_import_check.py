"""B07-A4d: explicit acceptance assertions, written before the live driver.

The driver uses real official acquisition and the pinned Qwen sizing
tokenizer, an owned research_test:15434 schema, and a separate CLI process.
It retains its schema and evidence for subsequent review; it calls no model.
"""

import argparse
import asyncio
import hashlib
import json
import os
import re
import subprocess
import sys
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import psycopg
from sqlalchemy import func, inspect, select, text
from sqlalchemy.engine import make_url

from techresearch.acquisition import WebTools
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
from techresearch.support.parsers import ParsedDocument
from techresearch.support.review import SupportReviewService
from techresearch.support.tokenization import DEFAULT_RESOURCE_DIR, QwenSizingCounter

ROOT = Path(__file__).resolve().parents[2]
MANIFEST = ROOT / "data/support-agent/source-manifest.json"
DATASET = ROOT / "data/support-agent/evaluation/candidates-v2.jsonl"
TOKENIZER_SHA = "def76fb086971c7867b829c23a26261e38d9d74e02139253b38aeb9df8b4b50a"
DOC_ALIASES = {
    "celery-calling", "celery-configuration", "celery-monitoring", "celery-routing",
    "celery-tasks", "celery-workers", "postgresql-connection", "postgresql-monitoring",
    "postgresql-pgbasebackup", "redis-py-connect", "redis-py-connections",
}
MISSING_FULL60 = {*(f"supportlab-F0{i}-runbook" for i in range(5)), "supportlab-observation-policy"}
SAFE_FAILURES = {
    "fetch_failed": "公开资料获取失败，请核对来源后重试",
    "ingestion_failed": "公开资料导入失败，请核对导入任务后重试",
}


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def fingerprint(value):
    return sha(json.dumps(value, ensure_ascii=False, sort_keys=True,
                          separators=(",", ":"), allow_nan=False).encode("utf-8"))


def verify_fingerprint(value):
    assert value["fingerprint"] == fingerprint({k: v for k, v in value.items() if k != "fingerprint"})


def original_input_hashes():
    paths = (MANIFEST, DATASET, DEFAULT_RESOURCE_DIR / "manifest.json", DEFAULT_RESOURCE_DIR / "tokenizer.json")
    return {str(path): sha(path.read_bytes()) for path in paths}


def verify_original_inputs(expected):
    assert original_input_hashes() == expected, "Original input/resource bytes changed"


def verify_inputs(manifest, cases, counter):
    assert manifest["source_count"] == len(manifest["sources"]) == 15
    aliases = {row["source_id"] for row in manifest["sources"]}
    assert len(aliases) == 15 and len({row["url"] for row in manifest["sources"]}) == 15
    assert all(row["fetched"] is True and row["snapshot_path"] is None for row in manifest["sources"])
    assert len(cases) == len({row["id"] for row in cases}) == 60
    assert Counter(row["category"] for row in cases) == {
        "doc_qa": 24, "diagnosis": 24, "conflict": 6, "unanswerable": 6,
    }
    assert {a for row in cases if row["category"] == "doc_qa" for a in row["reference_sources"]} == DOC_ALIASES
    assert {a for row in cases for a in row["reference_sources"]} - aliases == MISSING_FULL60
    assert all(row["human_reviewed"] is False and row["reviewer"] is None
               and row["reviewed_at"] is None and row["expected_chunk_ids"] == [] for row in cases)
    assert isinstance(counter, QwenSizingCounter)
    assert sha((DEFAULT_RESOURCE_DIR / "tokenizer.json").read_bytes()) == TOKENIZER_SHA
    assert counter.tokenizer_id.endswith(":sha256:" + TOKENIZER_SHA)
    assert counter.counting_method == "qwen3-sizing-estimate"


def verify_record(record, manifest, owner_id, network_events):
    verify_fingerprint(record)
    assert record["schema_version"] == "support-corpus-import-v1"
    assert record["owner_id"] == owner_id and record["manifest_fingerprint"] == fingerprint(manifest)
    assert len(record["sources"]) == len(network_events) == 15
    assert datetime.fromisoformat(record["fetched_at"]).utcoffset() is not None
    for requested, saved, event in zip(manifest["sources"], record["sources"], network_events, strict=True):
        assert saved["alias"] == requested["source_id"]
        assert saved["url"] == event["url"] == requested["url"] and event["real_network"] is True
        assert saved["component"] == requested["component"]
        assert saved["declared_version"] == requested["version"]
        assert saved["attribution"] == requested["license_or_attribution"]
        assert datetime.fromisoformat(saved["fetched_at"]).utcoffset() is not None
        if event["status"] == "fetched":
            raw = Path(event["raw_path"]).read_bytes()
            assert raw and len(raw) == event["byte_size"] and sha(raw) == event["raw_hash"]
            if saved["status"] == "ready":
                assert saved["raw_hash"] == event["raw_hash"] and saved["index_status"] == "keyword_ready"
            else:
                assert saved["error_code"] == "ingestion_failed"
        else:
            assert event["status"] == saved["status"] == "failed"
            assert saved["error_code"] == "fetch_failed"
        if saved["status"] == "failed":
            assert saved["message"] == SAFE_FAILURES[saved["error_code"]]
        else:
            assert saved["status"] == "ready"
    ready = sum(row["status"] == "ready" for row in record["sources"])
    assert record["status"] == ("completed" if ready == 15 else "partial" if ready else "failed")


def verify_snapshot(snapshot, data_root, counter):
    verify_fingerprint(snapshot)
    assert snapshot["schema_version"] == "support-corpus-snapshot-v1"
    for version in snapshot["versions"]:
        assert version["index_status"] == "keyword_ready" and version["retrieval_ready"] is False
        assert version["embedding_profile"] is None and version["indexed_chunk_count"] == 0
        assert sha(version["body"].encode("utf-8")) == version["content_hash"]
        artifacts = version["artifacts"]
        assert set(artifacts) == {"original", "parsed"}
        for artifact in artifacts.values():
            path = (data_root / artifact["path"]).resolve(strict=True)
            expected = data_root / snapshot["owner_id"] / version["source_id"] / version["source_version_id"]
            assert path.is_relative_to(expected)
            raw = path.read_bytes()
            assert len(raw) == artifact["byte_size"] and sha(raw) == artifact["sha256"]
        assert artifacts["original"]["sha256"] == version["raw_hash"]
        document = ParsedDocument.model_validate_json((data_root / artifacts["parsed"]["path"]).read_bytes())
        assert document.raw_hash == version["raw_hash"] and document.content_hash == version["content_hash"]
        assert document.body == version["body"] and document.parser_profile == version["parser_profile"]
        assert version["chunks"]
        for ordinal, chunk in enumerate(version["chunks"]):
            assert chunk["ordinal"] == ordinal
            assert version["body"][chunk["start"]:chunk["end"]] == chunk["text"]
            assert chunk["metadata"]["tokenizer_id"] == counter.tokenizer_id
            assert chunk["metadata"]["counting_method"] == counter.counting_method
            assert chunk["metadata"]["token_count"] == counter.count(chunk["embedding_text"])


def verify_current_import(sessions, schema, data_root, owner_id, record, counter):
    ready = [row for row in record["sources"] if row["status"] == "ready"]
    stable_jobs = {}
    with sessions() as session:
        assert session.scalar(text("SELECT current_database()")) == "research_test"
        assert session.scalar(text("SELECT current_schema()")) == schema
        assert set(Base.metadata.tables) <= set(inspect(session.connection()).get_table_names(schema=schema))
        for model in (Source, SourceVersion, Research, SupportRun):
            assert session.scalar(select(func.count()).select_from(model)) == 0
        for saved in ready:
            source = session.get(SupportSource, saved["source_id"])
            version = session.get(SupportSourceVersion, saved["source_version_id"])
            job = session.get(SupportIngestionJob, saved["job_id"])
            assert source.owner_id == owner_id and source.uri == saved["url"] and source.deleted_at is None
            assert source.current_version_id == version.id == job.version_id
            assert version.source_id == source.id == job.source_id and job.owner_id == owner_id
            assert version.status == "ready" and version.index_status == saved["index_status"] == "keyword_ready"
            assert version.raw_hash == saved["raw_hash"] and version.content_hash == saved["content_hash"]
            assert job.status in {"ready", "deduplicated"} and job.stage == "completed"
            parsed = session.get(SupportArtifact, saved["parsed_artifact_id"])
            assert parsed.version_id == version.id and parsed.kind == "parsed"
            chunks = list(session.scalars(select(SupportChunk).where(SupportChunk.version_id == version.id)))
            assert chunks and all(chunk.embedding is None and chunk.terms is not None for chunk in chunks)
            stable_jobs[job.id] = {"attempt": job.attempt, "status": job.status, "stage": job.stage}
    snapshot = SupportReviewService(sessions, data_root).capture_snapshot(
        owner_id, [row["source_version_id"] for row in ready],
    ) if ready else None
    if snapshot is not None:
        verify_snapshot(snapshot, data_root, counter)
    return {"snapshot": snapshot, "jobs": stable_jobs}


def verify_same_bytes_replay(first, replay, before, after):
    verify_fingerprint(replay)
    wanted = {row["alias"]: row for row in first["sources"] if row["status"] == "ready"}
    actual = {row["alias"]: row for row in replay["sources"]}
    assert actual and actual.keys() == wanted.keys() and replay["status"] == "completed"
    for alias, saved in actual.items():
        assert saved["status"] == "ready"
        for key in ("source_id", "source_version_id", "job_id", "parsed_artifact_id", "raw_hash", "content_hash"):
            assert saved[key] == wanted[alias][key]
    assert before == after, "Same-byte replay changed saved versions, artifacts, chunks, or jobs"


def output_hashes(path):
    if path.is_file():
        return {path.name: sha(path.read_bytes())}
    return {str(item.relative_to(path)): sha(item.read_bytes()) for item in sorted(path.rglob("*")) if item.is_file()}


def verify_no_overwrite(path, before, result=None):
    assert path.exists() and output_hashes(path) == before
    if result is not None:
        assert result.returncode == 2 and "Traceback" not in result.stderr


def verify_full60_rejection(result, output, cases, record):
    assert {a for row in cases for a in row["reference_sources"]} - {row["alias"] for row in record["sources"]} == MISSING_FULL60
    assert result.returncode == 2 and not output.exists()
    assert "来源" in result.stderr and "Traceback" not in result.stderr


def verify_doc_export(output, cases, record, data_root, counter):
    manifest = json.loads((output / "manifest.json").read_text(encoding="utf-8"))
    snapshot = json.loads((output / "snapshot.json").read_text(encoding="utf-8"))
    exported = [json.loads(line) for line in (output / "cases.jsonl").read_text(encoding="utf-8").splitlines()]
    review = (output / "review.md").read_text(encoding="utf-8")
    selected = [row for row in cases if row["category"] == "doc_qa"]
    selection = {"category": "doc_qa", "input_case_ids": [row["id"] for row in cases],
                 "selected_case_ids": [row["id"] for row in selected],
                 "excluded_case_ids": [row["id"] for row in cases if row["category"] != "doc_qa"]}
    assert len(exported) == len(selection["selected_case_ids"]) == 24 and len(selection["excluded_case_ids"]) == 36
    assert manifest["selection"] == selection and manifest["import_fingerprint"] == record["fingerprint"]
    assert manifest["status"] == "unreviewed" and manifest["human_reviewed"] is False
    by_alias = {row["alias"]: row for row in record["sources"]}
    assert len(snapshot["versions"]) == 11 and snapshot["owner_id"] == record["owner_id"]
    assert set(snapshot["version_ids"]) == {by_alias[a]["source_version_id"] for a in DOC_ALIASES}
    verify_snapshot(snapshot, data_root, counter)
    for original, saved in zip(selected, exported, strict=True):
        aliases = original["reference_sources"]
        for key, value in original.items():
            if key != "reference_sources":
                assert saved[key] == value
        bindings = [{key: by_alias[a][key] for key in ("alias", "source_id", "source_version_id", "parsed_artifact_id")} for a in aliases]
        assert saved["reference_aliases"] == aliases and saved["source_bindings"] == bindings
        assert saved["reference_sources"] == list(dict.fromkeys(by_alias[a]["source_id"] for a in aliases))
        assert saved["gold_bindings"] == [] and saved["expected_chunk_ids"] == []
        assert manifest["case_source_bindings"][saved["id"]] == {key: saved[key] for key in ("reference_aliases", "source_bindings")}
    assert manifest["snapshot_fingerprint"] == snapshot["fingerprint"]
    packet = {"schema_version": "support-review-packet-v1", "status": "unreviewed", "human_reviewed": False,
              "snapshot": snapshot, "cases": exported, "selection": selection, "import_fingerprint": record["fingerprint"]}
    assert manifest["packet_fingerprint"] == fingerprint(packet)
    assert set(manifest["files"]) == {"snapshot.json", "cases.jsonl", "review.md"}
    for name, metadata in manifest["files"].items():
        raw = (output / name).read_bytes()
        assert metadata == {"sha256": sha(raw), "byte_size": len(raw)}
    assert all(value in review for value in ["doc_qa", record["fingerprint"], *selection["input_case_ids"], *DOC_ALIASES])
    assert all(by_alias[a]["source_version_id"] in review for a in DOC_ALIASES)
    return manifest


# The assertion-only stage above was saved before this acquisition fixture.
ASSERTION_STAGE_SHA = "127960d2ddd8f88b3304d03a8af019613e164eccdd566e0d69db1055e116c502"
ASSERTION_STAGE = ROOT / "artifacts/support-agent/S6/B07-A4-live-assertions.py"


def timestamp():
    return datetime.now(UTC).isoformat()


def write_json_exclusive(path, value):
    with path.open("x", encoding="utf-8") as stream:
        stream.write(json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n")


def guarded_database_url(value):
    try:
        url = make_url(value)
        valid = (url.drivername == "postgresql+psycopg" and url.host == "127.0.0.1"
                 and url.port == 15434 and url.database == "research_test" and not url.query)
    except Exception:
        valid = False
    if not valid:
        raise ValueError("Only explicit postgresql+psycopg research_test at 127.0.0.1:15434 without query overrides is allowed")
    return url


class ObservedWeb(WebTools):
    def __init__(self, config, manifest, output, progress):
        super().__init__(config)
        self.requested = {row["url"]: row for row in manifest["sources"]}
        self.output, self.progress, self.events = output, progress, []
        (output / "acquired-raw").mkdir(exist_ok=False)
        (output / "network-events.jsonl").touch(exist_ok=False)

    async def fetch(self, url):
        requested = self.requested[url]
        alias = requested["source_id"]
        assert re.fullmatch(r"[a-z0-9-]+", alias)
        event = {"alias": alias, "url": url, "real_network": True, "started_at": timestamp()}
        self.progress("fetch_started", alias=alias)
        try:
            raw, media_type = await super().fetch(url)
            path = self.output / "acquired-raw" / (alias + ".bin")
            with path.open("xb") as stream:
                stream.write(raw)
            event.update(status="fetched", media_type=media_type, byte_size=len(raw),
                         raw_hash=sha(raw), raw_path=str(path),
                         differs_from_historical_manifest=sha(raw) != requested["content_sha256"])
            return raw, media_type
        except Exception as exc:
            event.update(status="failed", error_type=type(exc).__name__)
            raise
        finally:
            event["finished_at"] = timestamp()
            self.events.append(event)
            with (self.output / "network-events.jsonl").open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(event, ensure_ascii=False, sort_keys=True) + "\n")
                stream.flush()
            self.progress("fetch_finished", alias=alias, status=event["status"],
                          **({"error_type": event["error_type"]} if "error_type" in event else {}))


class SavedBytesWeb:
    """Explicit local replay of bytes already acquired through real WebTools."""

    def __init__(self, events):
        self.saved = {event["url"]: event for event in events if event["status"] == "fetched"}
        self.calls = []

    async def fetch(self, url):
        event = self.saved[url]
        raw = Path(event["raw_path"]).read_bytes()
        assert sha(raw) == event["raw_hash"] and len(raw) == event["byte_size"]
        self.calls.append({"url": url, "raw_hash": sha(raw), "real_network": False})
        return raw, event["media_type"]


class CorpusAcceptance:
    def __init__(self, base_url, output):
        self.base_url, self.output = base_url, output
        self.owner_tag, self.owner_id = uuid4().hex, str(uuid4())
        self.schema = "b07a4_" + self.owner_tag
        self.username = "b07a4-corpus-" + self.owner_tag
        self.url = base_url.update_query_dict({"options": "-csearch_path=" + self.schema + ",public",
                                              "connect_timeout": "5"})
        self.data_root = (output / "support-data").resolve()
        self.stage, self.sessions, self.schema_created = "preflight", None, False
        self.result = {"schema_version": "support-corpus-live-acceptance-v1", "started_at": timestamp(),
                       "status": "running", "schema": self.schema, "database": "research_test",
                       "database_host": "127.0.0.1", "database_port": 15434,
                       "owner_id": self.owner_id, "username": self.username,
                       "model_calls_real": False, "models_called": False,
                       "schema_retained": True, "requires_serial_database_suites": True,
                       "assertion_stage_sha256": ASSERTION_STAGE_SHA,
                       "driver_sha256": sha(Path(__file__).read_bytes()), "checks": [], "cli_processes": []}

    def progress(self, event, **detail):
        print(json.dumps({"stage": self.stage, "event": event, **detail}, ensure_ascii=False), flush=True)

    def checked(self, name, **detail):
        self.result["checks"].append({"name": name, "status": "passed", **detail})
        self.progress("check_passed", name=name)

    def prepare(self):
        assert sha(ASSERTION_STAGE.read_bytes()) == ASSERTION_STAGE_SHA
        self.inputs = original_input_hashes()
        self.manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
        self.cases = [json.loads(line) for line in DATASET.read_text(encoding="utf-8").splitlines() if line.strip()]
        self.counter = QwenSizingCounter.from_directory(DEFAULT_RESOURCE_DIR)
        verify_inputs(self.manifest, self.cases, self.counter)
        validate_corpus_manifest(self.manifest)
        self.config = Settings(database_url=self.url.render_as_string(hide_password=False),
                               dashscope_api_key="", tavily_api_key="", github_personal_access_token="",
                               langfuse_public_key="", langfuse_secret_key="",
                               support_environments=[], support_mcp_connections=[])
        self.result["input_sha256"] = self.inputs
        self.result["tokenizer_id"] = self.counter.tokenizer_id
        write_json_exclusive(self.output / "ownership.json", {
            "owner_tag": self.owner_tag, "driver_pid": os.getpid(), "schema": self.schema,
            "owner_id": self.owner_id, "username": self.username, "created_at": timestamp(),
            "database": "research_test", "database_host": "127.0.0.1", "database_port": 15434,
            "data_root": str(self.data_root), "output": str(self.output), "retain_schema": True,
        })
        for source, name in ((MANIFEST, "input-source-manifest.json"), (DATASET, "input-candidates-v2.jsonl")):
            with (self.output / name).open("xb") as stream:
                stream.write(source.read_bytes())
        self.stage = "private_schema"
        with psycopg.connect(self.base_url.set(drivername="postgresql").render_as_string(hide_password=False),
                             autocommit=True, connect_timeout=5) as conn:
            assert conn.execute("SELECT current_database()").fetchone()[0] == "research_test"
            assert conn.execute("SELECT count(*) FROM pg_extension WHERE extname='vector'").fetchone()[0] == 1
            conn.execute(psycopg.sql.SQL("CREATE SCHEMA {} AUTHORIZATION CURRENT_USER").format(psycopg.sql.Identifier(self.schema)))
        self.schema_created = True
        self.sessions = make_sessions(self.config)
        engine = self.sessions.kw["bind"]
        with engine.connect() as conn:
            assert conn.scalar(text("SELECT current_database()")) == "research_test"
            assert conn.scalar(text("SELECT current_schema()")) == self.schema
            assert conn.scalar(text("SELECT schema_owner = current_user FROM information_schema.schemata WHERE schema_name = :schema"),
                               {"schema": self.schema}) is True
        Base.metadata.create_all(engine.execution_options(schema_translate_map={None: self.schema}))
        assert set(Base.metadata.tables) <= set(inspect(engine).get_table_names(schema=self.schema))
        with self.sessions.begin() as session:
            session.add(User(id=self.owner_id, username=self.username, password_hash="acceptance-account-no-login"))
        self.checked("owned_private_schema_materialized")

    def cli(self, name, record_path, output, *, category=None):
        env = {**os.environ, "DATABASE_URL": self.config.database_url,
               "RESEARCH_TEST_DATABASE_URL": self.config.database_url, "PYTHONUTF8": "1",
               "PYTHONUNBUFFERED": "1", "SUPPORT_ENVIRONMENTS": "[]", "SUPPORT_MCP_CONNECTIONS": "[]"}
        for key in ("DASHSCOPE_API_KEY", "TAVILY_API_KEY", "GITHUB_PERSONAL_ACCESS_TOKEN",
                    "LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY"):
            env[key] = ""
        executable = sys.executable
        if sys.platform == "win32":
            executable = sys._base_executable
            env["__PYVENV_LAUNCHER__"] = sys.executable
        command = [executable, "-X", "utf8", "-m", "techresearch.cli", "support-bind-candidates",
                   "--username", self.username, "--import-record", str(record_path), "--dataset", str(DATASET),
                   "--data-root", str(self.data_root), "--output", str(output)]
        if category is not None:
            command.extend(["--category", category])
        self.progress("cli_started", name=name)
        process = subprocess.Popen(command, cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   text=True, encoding="utf-8", errors="replace",
                                   creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0)
        try:
            stdout, stderr = process.communicate(timeout=60)
        except subprocess.TimeoutExpired:
            process.kill()
            process.communicate(timeout=10)
            self.result["cli_processes"].append({"name": name, "pid": process.pid, "status": "timed_out",
                                                 "exited": process.poll() is not None})
            raise TimeoutError("CLI acceptance exceeded its deadline") from None
        completed = subprocess.CompletedProcess(command, process.returncode, stdout, stderr)
        evidence = {"name": name, "pid": process.pid, "returncode": process.returncode, "exited": True,
                    "command": "python -m techresearch.cli support-bind-candidates", "category": category,
                    "stdout_sha256": sha(stdout.encode("utf-8")), "stderr_sha256": sha(stderr.encode("utf-8")),
                    "stderr_nonempty": bool(stderr), "contains_traceback": "Traceback" in stderr}
        self.result["cli_processes"].append(evidence)
        write_json_exclusive(self.output / (name + ".json"), evidence)
        self.progress("cli_finished", name=name, returncode=process.returncode)
        return completed

    async def exercise(self):
        self.prepare()
        self.stage = "real_acquisition"
        web = ObservedWeb(self.config, self.manifest, self.output, self.progress)
        importer = SupportCorpusImporter(self.sessions, self.data_root, web, counter=self.counter)
        imported = await importer.import_manifest(self.owner_id, self.manifest)
        record_path = self.output / "import-record.json"
        write_import_record(imported, record_path)
        verify_record(imported, self.manifest, self.owner_id, web.events)
        assert json.loads(record_path.read_text(encoding="utf-8")) == imported
        self.result["import_status"] = imported["status"]
        self.result["sources"] = imported["sources"]
        self.checked("all15_real_network_attempts_recorded", attempted=len(web.events))
        self.stage = "saved_support_verification"
        before = verify_current_import(self.sessions, self.schema, self.data_root, self.owner_id, imported, self.counter)
        self.checked("current_support_bytes_hashes_chunks_lexical_index")
        frozen_record = output_hashes(record_path)
        try:
            write_import_record(imported, record_path)
        except FileExistsError:
            pass
        else:
            raise AssertionError("Import record publication unexpectedly overwrote an existing file")
        verify_no_overwrite(record_path, frozen_record)
        self.checked("import_record_no_overwrite")
        ready_aliases = {row["alias"] for row in imported["sources"] if row["status"] == "ready"}
        self.stage = "explicit_saved_bytes_replay"
        if ready_aliases:
            replay_manifest = {**self.manifest, "sources": [row for row in self.manifest["sources"] if row["source_id"] in ready_aliases],
                               "source_count": len(ready_aliases)}
            write_json_exclusive(self.output / "saved-bytes-replay-manifest.json", replay_manifest)
            replay_web = SavedBytesWeb(web.events)
            replay = await SupportCorpusImporter(self.sessions, self.data_root, replay_web, counter=self.counter).import_manifest(self.owner_id, replay_manifest)
            write_import_record(replay, self.output / "saved-bytes-replay-record.json")
            after = verify_current_import(self.sessions, self.schema, self.data_root, self.owner_id, imported, self.counter)
            verify_same_bytes_replay(imported, replay, before, after)
            assert len(replay_web.calls) == len(ready_aliases) and all(not row["real_network"] for row in replay_web.calls)
            write_json_exclusive(self.output / "saved-bytes-replay-evidence.json", {"label": "local_replay_of_actual_acquired_bytes",
                                                                                   "real_network": False, "calls": replay_web.calls})
            self.checked("same_acquired_bytes_reused_without_version_artifact_chunk_job_changes")
        self.stage = "crossprocess_cli"
        full_output = self.output / "full60-rejected"
        verify_full60_rejection(self.cli("cli-full60-rejection", record_path, full_output), full_output, self.cases, imported)
        self.checked("full60_rejected_with_six_unavailable_runbook_policy_aliases")
        missing_docs = sorted(DOC_ALIASES - ready_aliases)
        if not missing_docs:
            docs_output = self.output / "doc-review-24"
            exported = self.cli("cli-doc24-export", record_path, docs_output, category="doc_qa")
            assert exported.returncode == 0 and "Traceback" not in exported.stderr
            payload = json.loads(exported.stdout)
            assert payload["status"] == "unreviewed" and payload["cases"] == 24 and payload["output"] == str(docs_output)
            verify_doc_export(docs_output, self.cases, imported, self.data_root, self.counter)
            hashes = output_hashes(docs_output)
            rejected = self.cli("cli-doc24-no-overwrite", record_path, docs_output, category="doc_qa")
            verify_no_overwrite(docs_output, hashes, rejected)
            self.checked("doc24_export_scope_binding_bytes_and_no_overwrite", selected=24, excluded=36, snapshot_versions=11)
            self.result["doc_review_output"] = str(docs_output)
        self.result["blockers"] = [{"alias": row["alias"], "error_code": row["error_code"], "message": row["message"]}
                                   for row in imported["sources"] if row["status"] == "failed"]
        if missing_docs:
            self.result["blockers"].append({"error_code": "doc_sources_unavailable", "aliases": missing_docs})
        self.result["status"] = "passed_actual_acquisition_and_cli" if imported["status"] == "completed" else "blocked_source_failures"

    async def run(self):
        try:
            await self.exercise()
        except BaseException as exc:
            self.result.update(status="failed", failed_stage=self.stage, error_type=type(exc).__name__)
            self.progress("driver_failed", error_type=type(exc).__name__)
        finally:
            try:
                if hasattr(self, "inputs"):
                    verify_original_inputs(self.inputs)
                    self.checked("original_manifest_candidates_tokenizer_bytes_unchanged")
            except Exception as exc:
                self.result.update(status="failed", failed_stage="original_input_integrity", error_type=type(exc).__name__)
            if self.sessions is not None:
                try:
                    self.sessions.kw["bind"].dispose()
                except Exception as exc:
                    self.result.update(status="failed", failed_stage="connection_disposal", error_type=type(exc).__name__)
            settings.cache_clear()
            self.result.update(finished_at=timestamp(), schema_created=self.schema_created,
                               schema_retained=self.schema_created, cleanup="connections_disposed_private_schema_and_artifacts_retained")
            write_json_exclusive(self.output / "acceptance.json", self.result)
        self.progress("driver_finished", status=self.result["status"])
        return 0 if self.result["status"] == "passed_actual_acquisition_and_cli" else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute", action="store_true", help="Perform isolated real acquisition; run after all ordinary DB suites")
    parser.add_argument("--database-url", help="Required with --execute: explicit research_test:15434 URL without query parameters")
    parser.add_argument("--output", type=Path, help="Required with --execute: a new exclusive evidence directory in this project")
    args = parser.parse_args()
    if not args.execute:
        print(json.dumps({"status": "dry_run", "sources_requested": 15, "network": False,
                          "database_mutations": False, "requires_execute": True}))
        return 0
    if not args.database_url or args.output is None:
        parser.error("--execute requires explicit --database-url and --output")
    try:
        base_url = guarded_database_url(args.database_url)
        output = args.output.resolve()
        if output == ROOT or not output.is_relative_to(ROOT):
            raise ValueError("Evidence output must be a new directory inside this project")
        output.mkdir(parents=True, exist_ok=False)
        acceptance = CorpusAcceptance(base_url, output)
        factory = asyncio.SelectorEventLoop if sys.platform == "win32" else asyncio.new_event_loop
        with asyncio.Runner(loop_factory=factory) as runner:
            return runner.run(acceptance.run())
    except BaseException as exc:
        print(json.dumps({"status": "failed_initialization", "error_type": type(exc).__name__}), flush=True)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
