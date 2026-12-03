"""Opt-in read-only acceptance of the actual complete runtime v2 CLI.

The default command imports only the standard library, reads no configuration
or .env, and opens no database, model or network connection. Only root executes
the opt-in command against the explicitly retained research_test schema.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
S6 = ROOT / "artifacts/support-agent/S6"
OWNERSHIP = S6 / "B07-L4d-index-first/ownership.json"
PREVIOUS_CONFIG = S6 / "B07-L5b-runtime-config-first.json"
CANDIDATES = ROOT / "data/support-agent/evaluation/candidates-v2.jsonl"
UNSIGNED_PACKET = S6 / "B07-L4e-current-review-first/service-review-36/packet.json"
CHILD_TIMEOUT_SECONDS = 240


class CheckFailed(ValueError):
    """A fixed acceptance invariant failed; never carries provider/DB data."""


def check(condition, code):
    if not condition:
        raise CheckFailed(code)


def timestamp():
    return datetime.now(UTC).isoformat()


def link_like(path):
    return path.is_symlink() or getattr(path, "is_junction", lambda: False)()


def guard_output_directory(requested):
    """Create exactly one new output directory under the current S6 tree."""
    requested = Path(requested)
    if requested.exists() or link_like(requested):
        raise FileExistsError("fresh_output_required")
    root = S6.resolve(strict=True)
    destination = requested.resolve(strict=False)
    check(destination != root and destination.is_relative_to(root), "output_outside_s6")
    check(destination.parent.is_dir(), "output_parent_missing")
    # An acceptance output must not be hidden inside a preserved historical
    # package or its source tree. Fresh direct children make scope explicit.
    check(destination.parent == root, "output_must_be_direct_s6_child")
    current = requested.parent.absolute()
    while current != current.parent:
        check(not link_like(current), "output_ancestor_link")
        if current == root:
            break
        current = current.parent
    destination.mkdir(exist_ok=False)
    return destination


def file_identity(path):
    check(path.is_file() and not link_like(path), "input_not_regular_file")
    before = path.stat()
    raw = path.read_bytes()
    after = path.stat()
    check((before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns)
          == (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns),
          "input_changed_while_reading")
    return {"sha256": hashlib.sha256(raw).hexdigest(), "byte_size": len(raw),
            "mtime_ns": after.st_mtime_ns}


def tree_inventory(root):
    check(root.is_dir() and not link_like(root), "source_root_invalid")
    result = {}
    for parent, directories, filenames in os.walk(root, followlinks=False):
        for name in [*directories, *filenames]:
            check(not link_like(Path(parent) / name), "source_tree_contains_link")
        for name in filenames:
            path = Path(parent) / name
            result[path.relative_to(root).as_posix()] = file_identity(path)
    return dict(sorted(result.items()))


def source_hashes():
    inventory = tree_inventory(ROOT / "src")
    return {"src/" + name: row["sha256"] for name, row in inventory.items() if name.endswith(".py")}


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def child_environment(database_url):
    child = os.environ.copy()
    child.update({
        "DATABASE_URL": database_url, "REDIS_URL": "redis://127.0.0.1:1/0",
        "PYTHONIOENCODING": "utf-8", "PYTHONUNBUFFERED": "1",
        "DASHSCOPE_API_KEY": "", "TAVILY_API_KEY": "", "GITHUB_PERSONAL_ACCESS_TOKEN": "",
        "LANGFUSE_PUBLIC_KEY": "", "LANGFUSE_SECRET_KEY": "", "LANGFUSE_BASE_URL": "",
        "SUPPORT_MCP_CONNECTIONS": "[]", "SUPPORT_ENVIRONMENTS": "[]",
        "GITHUB_MCP_COMMAND": "", "GITHUB_MCP_URL": "", "GITHUB_MCP_TOKEN": "",
    })
    return child


def capture_database(sessions, snapshots, schema, ownership, expected):
    """Capture the full schema and actual index in one read-only RR view."""
    from sqlalchemy import select, text

    from techresearch.storage import User

    with sessions() as session:
        session.connection(execution_options={"isolation_level": "REPEATABLE READ"})
        session.execute(text("SET TRANSACTION READ ONLY"))
        check(session.scalar(text("SELECT current_database()")) == "research_test", "wrong_database")
        check(session.scalar(text("SELECT current_schema()")) == schema, "wrong_schema")
        check(session.scalar(text("SHOW transaction_read_only")) == "on", "database_not_read_only")
        check(session.scalar(text("SHOW transaction_isolation")) == "repeatable read", "wrong_isolation")
        user = session.scalar(select(User).where(User.id == ownership["owner_id"]))
        check(user is not None and user.username == ownership["username"], "owner_identity_mismatch")
        bundle = snapshots.capture_in_session(session, ownership["owner_id"], expected["version_ids"])
        check(bundle["index_snapshot"] == expected, "actual_index_changed")
        check(bundle["snapshot"]["fingerprint"] == expected["corpus_snapshot_fingerprint"],
              "actual_corpus_changed")
        tables = list(session.scalars(text(
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_schema=:schema AND table_type='BASE TABLE' ORDER BY table_name"
        ), {"schema": schema}))
        check(tables and "support_chunks" in tables, "private_schema_tables_missing")
        preparer = session.get_bind().dialect.identifier_preparer
        digests = {}
        for name in tables:
            check(re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name) is not None,
                  "unexpected_table_identifier")
            statement = text(
                "SELECT row_to_json(t)::text FROM " + preparer.quote(schema) + "."
                + preparer.quote(name) + " AS t ORDER BY row_to_json(t)::text"
            )
            digest, count = hashlib.sha256(), 0
            rows = session.execute(statement, execution_options={"stream_results": True, "max_row_buffer": 100})
            try:
                for (value,) in rows:
                    raw = value.encode("utf-8")
                    digest.update(len(raw).to_bytes(8, "big"))
                    digest.update(raw)
                    count += 1
            finally:
                rows.close()
            digests[name] = {"rows": count, "sha256": digest.hexdigest()}
        return {"database": "research_test", "schema": schema, "read_only": True,
                "isolation": "repeatable read", "owner_id": ownership["owner_id"],
                "index_snapshot": bundle["index_snapshot"],
                "corpus_snapshot_fingerprint": bundle["snapshot"]["fingerprint"],
                "table_digests": digests}


def execute(requested):
    output = guard_output_directory(requested)
    receipt = {
        "schema_version": "support-runtime-config-v2-live-acceptance-v1", "status": "running",
        "started_at": timestamp(), "scope": "One independent read-only CLI configuration collection; no model, gold or human review.",
        "human_review_performed": False, "formal_quality_evaluation": False,
        "provider_credentials_cleared": True, "child_invocation_count": 0,
        "child_timeout_seconds": CHILD_TIMEOUT_SECONDS, "checks": [],
    }
    engine = sessions = snapshots = None
    baseline = expected = ownership = data_root = None
    source_before = inputs_before = tree_before = None
    tracked = [OWNERSHIP, PREVIOUS_CONFIG, CANDIDATES, UNSIGNED_PACKET]
    step, failure = "preflight", None
    try:
        # Imports stay inside explicit execution. No Settings object or model
        # adapter is ever created by this acceptance driver.
        from sqlalchemy import URL, create_engine
        from sqlalchemy.orm import sessionmaker

        from techresearch.support.experiment_config_v2 import validate_bound_runtime_config
        from techresearch.support.index_snapshot import SupportIndexSnapshotService
        from techresearch.support.tokenization import DEFAULT_RESOURCE_DIR, QwenSizingCounter

        ownership = read_json(OWNERSHIP)
        previous = read_json(PREVIOUS_CONFIG)
        expected = previous["corpus"]["index_snapshot"]
        schema = ownership["schema"]
        check(ownership["database"] == "research_test" and type(ownership["port"]) is int
              and ownership["port"] == 15434
              and re.fullmatch(r"b07l4d_[a-f0-9]{32}", schema) is not None,
              "retained_database_identity_mismatch")
        check(len(expected["version_ids"]) == 21 and expected["owner_id"] == ownership["owner_id"],
              "retained_owner_or_versions_mismatch")
        data_root = Path(ownership["data_root"]).resolve(strict=True)
        check(data_root.is_relative_to(ROOT) and not link_like(Path(ownership["data_root"])),
              "retained_data_root_outside_project")
        inputs_before = {path.relative_to(ROOT).as_posix(): file_identity(path) for path in tracked}
        tree_before = tree_inventory(data_root)
        source_before = source_hashes()
        check(len(tree_before) == 42, "unexpected_corpus_file_count")
        candidate_cases = [json.loads(line) for line in CANDIDATES.read_text(encoding="utf-8").splitlines()
                           if line.strip()]
        unsigned = read_json(UNSIGNED_PACKET)
        check(len(candidate_cases) == 60 and all(case["human_reviewed"] is False for case in candidate_cases)
              and unsigned["status"] == "unreviewed" and unsigned["human_reviewed"] is False,
              "real_evaluation_material_must_remain_unreviewed")
        counter = QwenSizingCounter.from_directory(DEFAULT_RESOURCE_DIR)
        check("@" in counter.tokenizer_id and ":sha256:" in counter.tokenizer_id
              and counter.counting_method == "qwen3-sizing-estimate", "tokenizer_not_actual_pinned_resource")
        options = f"-csearch_path={schema},public -cdefault_transaction_read_only=on -cstatement_timeout=45000"
        url = URL.create("postgresql+psycopg", username="research", password="research",
                         host="127.0.0.1", port=15434, database="research_test",
                         query={"options": options, "connect_timeout": "5"})
        engine = create_engine(url, pool_pre_ping=True)
        sessions = sessionmaker(engine, expire_on_commit=False)
        snapshots = SupportIndexSnapshotService(sessions, data_root, profile=expected["embedding_profile"])
        step = "database_before"
        baseline = capture_database(sessions, snapshots, schema, ownership, expected)
        receipt["checks"].append("before_read_only_schema_index_and_full_table_snapshot")
        step = "independent_cli"
        destination = output / "config.json"
        arguments = [sys.executable, "-m", "techresearch.cli", "support-runtime-config-v2",
                     "--username", ownership["username"], "--data-root", str(data_root),
                     "--output", str(destination)]
        for version_id in expected["version_ids"]:
            arguments.extend(["--version-id", version_id])
        receipt["child_invocation_count"] = 1
        process = subprocess.run(
            arguments, cwd=ROOT, env=child_environment(url.render_as_string(hide_password=False)),
            capture_output=True, text=True, encoding="utf-8", timeout=CHILD_TIMEOUT_SECONDS,
            check=False,
        )
        receipt["child"] = {"returncode": process.returncode,
                            "stderr_nonempty": bool(process.stderr),
                            "stderr_sha256": hashlib.sha256(process.stderr.encode("utf-8")).hexdigest()}
        check(process.returncode == 0, "configuration_cli_failed")
        metadata = json.loads(process.stdout)
        check(metadata.get("status") == "configuration_validated"
              and metadata.get("versions") == 21 and metadata.get("output") == str(destination),
              "configuration_cli_stdout_invalid")
        receipt["child"]["stdout_metadata_valid"] = True
        step = "configuration_validation"
        saved = validate_bound_runtime_config(read_json(destination))
        base, runtime = saved["base_config"], saved["runtime"]
        check(base["owner_id"] == runtime["owner_id"] == ownership["owner_id"], "collected_owner_mismatch")
        check(base["corpus"]["index_snapshot"] == expected, "collected_index_mismatch")
        check(base["implementation"]["source_sha256"] == source_before, "collected_source_map_mismatch")
        check(runtime["tokenizer"] == {"tokenizer_id": counter.tokenizer_id,
                                        "counting_method": counter.counting_method},
              "collected_tokenizer_mismatch")
        check(runtime["answer_method"] == "stream_text", "collected_answer_method_mismatch")
        raw = destination.read_text(encoding="utf-8")
        check(not any(name in raw for name in ("dashscope_api_key", "Authorization", "DATABASE_URL")),
              "configuration_contains_private_field")
        receipt["configuration"] = {"file": "config.json", **file_identity(destination),
                                    "schema_version": saved["schema_version"],
                                    "owner_id": base["owner_id"], "version_count": 21,
                                    "source_file_count": len(source_before),
                                    "index_fingerprint": expected["fingerprint"],
                                    "tokenizer": runtime["tokenizer"], "answer_method": "stream_text"}
        receipt["checks"].append("independent_cli_complete_v2_owner_index_code_and_tokenizer_validated")
    except subprocess.TimeoutExpired:
        failure = {"step": step, "error_type": "TimeoutExpired", "reason": "single_cli_timed_out_no_retry"}
        receipt["child_timed_out"] = True
    except Exception as exc:
        failure = {"step": step, "error_type": type(exc).__name__}
        if isinstance(exc, CheckFailed):
            failure["reason"] = str(exc)
    finally:
        step = "preservation_after"
        preservation = {}
        try:
            if baseline is not None:
                after = capture_database(sessions, snapshots, ownership["schema"], ownership, expected)
                preservation["database_before"] = baseline
                preservation["database_after"] = after
                preservation["database_unchanged"] = baseline == after
                check(baseline == after, "private_schema_or_index_modified")
            if inputs_before is not None:
                after = {path.relative_to(ROOT).as_posix(): file_identity(path) for path in tracked}
                preservation.update(inputs_before=inputs_before, inputs_after=after,
                                    inputs_unchanged=inputs_before == after)
                check(inputs_before == after, "historical_inputs_modified")
            if tree_before is not None:
                after = tree_inventory(data_root)
                preservation.update(corpus_files_before=tree_before, corpus_files_after=after,
                                    corpus_files_unchanged=tree_before == after,
                                    corpus_file_count=len(tree_before))
                check(tree_before == after, "corpus_files_modified")
            if source_before is not None:
                after = source_hashes()
                preservation.update(source_hashes_before=source_before, source_hashes_after=after,
                                    source_files_unchanged=source_before == after)
                check(source_before == after, "source_files_modified")
            check(baseline is not None and inputs_before is not None and tree_before is not None,
                  "preservation_baseline_incomplete")
            receipt["checks"].append("after_read_only_schema_tables_index_files_and_inputs_unchanged")
        except Exception as exc:
            receipt["preservation_error"] = {"step": step, "error_type": type(exc).__name__}
            if isinstance(exc, CheckFailed):
                receipt["preservation_error"]["reason"] = str(exc)
            if failure is None:
                failure = receipt["preservation_error"]
        receipt["preservation"] = preservation
        if engine is not None:
            try:
                check(engine.pool.checkedout() == 0, "database_connections_not_returned")
                receipt["connections_returned"] = True
            except Exception as exc:
                if failure is None:
                    failure = {"step": "connection_cleanup", "error_type": type(exc).__name__}
            finally:
                try:
                    engine.dispose()
                except Exception as exc:
                    if failure is None:
                        failure = {"step": "engine_dispose", "error_type": type(exc).__name__}
    receipt.update(status="passed" if failure is None else "failed", finished_at=timestamp(),
                   production_model_budget_verified=False, model_calls_performed=False,
                   formal_freeze_created=False)
    if failure is not None:
        receipt["failure"] = failure
    with (output / "acceptance.json").open("x", encoding="utf-8") as stream:
        json.dump(receipt, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write("\n")
    print(json.dumps({"status": receipt["status"], "checks": len(receipt["checks"]),
                      "child_invocations": receipt["child_invocation_count"],
                      "error_type": None if failure is None else failure["error_type"]}, ensure_ascii=False))
    return 0 if failure is None else 1


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--output", type=Path)
    arguments = parser.parse_args()
    if not arguments.execute:
        print(json.dumps({"status": "dry_run_no_settings_or_db_or_models",
                          "child_invocations": 0, "formal_quality_evaluation": False}))
        return 0
    if arguments.output is None:
        parser.error("--execute requires a fresh --output directory directly under S6")
    try:
        return execute(arguments.output)
    except Exception as exc:
        # Output preflight/publication errors also remain safe: never print a
        # driver traceback, subprocess command/environment, or database DSN.
        print(json.dumps({"status": "failed", "error_type": type(exc).__name__}), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
