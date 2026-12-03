"""Opt-in L6a diagnosis-corpus preparation acceptance entry point."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from pathlib import Path
from uuid import UUID, uuid4

ROOT = Path(__file__).resolve().parents[2]
S6 = ROOT / "artifacts" / "support-agent" / "S6"


class CheckFailed(ValueError):
    """Stable local acceptance failure code."""


def check(condition, code):
    if not condition:
        raise CheckFailed(code)


def guard_output_directory(requested):
    requested = Path(requested)
    if requested.exists() or _link_like(requested):
        raise FileExistsError("fresh_output_required")
    root = S6.resolve(strict=True)
    destination = requested.resolve(strict=False)
    if destination.parent != root or destination == root:
        raise ValueError("output_must_be_direct_s6_child")
    if not destination.parent.is_dir():
        raise ValueError("output_parent_missing")
    for item in (requested.parent.absolute(), *requested.parent.absolute().parents):
        check(not _link_like(item), "output_ancestor_link")
    destination.mkdir(exist_ok=False)
    return destination


def check_prepared(value):
    if type(value) is not dict or value.get("schema_version") != "support-diagnosis-prepare-v1":
        raise ValueError("prepare_receipt_schema")
    if value.get("status") != "prepared" or value.get("complete") is not True or value.get("no_models") is not True:
        raise ValueError("prepare_receipt_incomplete")
    owner = value.get("owner_id")
    try:
        if str(UUID(owner)) != owner:
            raise ValueError
    except (TypeError, ValueError):
        raise ValueError("prepare_owner") from None
    physical = value.get("physical_instance_id")
    if type(physical) is not str or not physical or physical == owner:
        raise ValueError("prepare_physical_instance")
    source, target, checkpoint, counts = (value.get(name) for name in ("source", "target", "checkpoint", "counts"))
    if not all(type(item) is dict for item in (source, target, checkpoint, counts)):
        raise ValueError("prepare_receipt_fields")
    if source.get("owner_id") != owner or target.get("owner_id") != owner:
        raise ValueError("prepare_owner_scope")
    for field in ("corpus_snapshot_fingerprint", "index_snapshot_fingerprint"):
        if (not re.fullmatch(r"[0-9a-f]{64}", source.get(field, ""))
                or target.get(field) != source.get(field)):
            raise ValueError("prepare_snapshot_binding")
    if target.get("physical_instance_id") != physical:
        raise ValueError("prepare_physical_binding")
    if target.get("schema", "") != checkpoint.get("schema") or checkpoint.get("schema_version") != "support-diagnosis-checkpoint-v1":
        raise ValueError("prepare_checkpoint_binding")
    expected = {"versions": 21, "chunks": 7596, "files": 42, "tables": 30}
    if counts != expected or target.get("counts") != expected or source.get("counts") != {key: expected[key] for key in ("versions", "chunks", "files")}:
        raise ValueError("prepare_counts")
    if checkpoint.get("table_count") != 30:
        raise ValueError("prepare_checkpoint_tables")
    return None


def _link_like(path):
    return path.is_symlink() or getattr(path, "is_junction", lambda: False)()


def _timestamp():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _failure(step, exc):
    value = {"step": step, "error_type": type(exc).__name__}
    if isinstance(exc, CheckFailed):
        value["reason"] = str(exc)
    return value


def _write_json(path, value):
    with path.open("x", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())


def _source_root(requested, facts):
    requested = Path(requested)
    check(requested.is_absolute(), "retained_data_root_not_absolute")
    for item in (requested, *requested.parents):
        check(not facts.link_like(item), "retained_data_root_link")
    root = requested.resolve(strict=True)
    check(root.is_dir() and root != ROOT.resolve(strict=True)
          and root.is_relative_to(ROOT.resolve(strict=True)), "retained_data_root_outside_project")
    return root


def _counts(expected):
    versions = expected.get("version_ids")
    rows = expected.get("versions")
    check(type(versions) is list and len(versions) == 21
          and all(type(item) is str and item for item in versions)
          and len(set(versions)) == 21, "retained_version_count")
    check(type(rows) is list and len(rows) == 21
          and all(type(row) is dict and type(row.get("chunk_count")) is int
                  and row["chunk_count"] > 0 for row in rows), "retained_chunk_counts")
    chunks = sum(row["chunk_count"] for row in rows)
    check(chunks == 7596, "retained_chunk_count")
    return {"versions": len(versions), "chunks": chunks}


def execute(requested, *, config_path=None):
    """Prepare a new PG scope; retain uncertain resources for reconciliation."""
    output = guard_output_directory(requested)
    target_schema = "b07l6a_" + uuid4().hex
    target_root = output / "sources"
    receipt = {
        "schema_version": "support-diagnosis-prepare-v1", "status": "running",
        "started_at": _timestamp(),
        "actual_model_calls": False, "no_models": True, "complete": False,
        "resources_created": False, "resources_creation_attempted": False,
        "reconciliation_required": False,
        "scope_kind": "postgresql_schema", "lab_instance_id": None,
        "target_schema": target_schema, "target_data_root": str(target_root),
        "formal_quality_evaluation": False, "human_review_performed": False,
        "gold_selected": False,
    }
    facts = engine = target_engine = sessions = snapshots = None
    ownership = expected = data_root = before = None
    files_before = inputs_before = sources_before = None
    candidate = handoff = None
    tracked, failure = {}, None
    stage = "preflight"
    try:
        import support_diagnosis_corpus as clone_helper
        import support_runtime_config_v2_check as facts
        from sqlalchemy import URL, create_engine, inspect
        from sqlalchemy.orm import sessionmaker

        from techresearch.support.experiment_config_v2 import validate_bound_runtime_config
        from techresearch.support.index_snapshot import SupportIndexSnapshotService

        config_path = Path(config_path) if config_path is not None else S6 / "B07-L5d5-current-config-second" / "config.json"
        tracked = {
            "ownership": facts.OWNERSHIP, "config": config_path,
            "candidates": facts.CANDIDATES, "unsigned_packet": facts.UNSIGNED_PACKET,
            "uv_lock": ROOT / "uv.lock", "pyproject": ROOT / "pyproject.toml",
            "prepare_driver": Path(__file__).resolve(),
            "clone_helper": Path(clone_helper.__file__).resolve(),
            "facts_helper": Path(facts.__file__).resolve(),
        }
        inputs_before = {name: facts.file_identity(path) for name, path in tracked.items()}
        sources_before = facts.source_hashes()
        ownership = facts.read_json(facts.OWNERSHIP)
        declared = validate_bound_runtime_config(facts.read_json(config_path))
        expected = declared["base_config"]["corpus"]["index_snapshot"]
        check(type(ownership) is dict and ownership.get("database") == "research_test"
              and type(ownership.get("port")) is int and ownership["port"] == 15434
              and type(ownership.get("schema")) is str
              and re.fullmatch(r"b07l4d_[0-9a-f]{32}", ownership["schema"]) is not None,
              "retained_database_identity_mismatch")
        owner_id = ownership.get("owner_id")
        check(type(owner_id) is str and str(UUID(owner_id)) == owner_id,
              "retained_owner_invalid")
        check(owner_id == declared["base_config"]["owner_id"] == expected.get("owner_id"),
              "retained_owner_config_index_mismatch")
        username = ownership.get("username")
        check(type(username) is str and 1 <= len(username) <= 120
              and username == username.strip() and all(ord(char) >= 32 for char in username),
              "retained_username_invalid")
        data_root = _source_root(ownership["data_root"], facts)
        source_counts = _counts(expected)
        files_before = facts.tree_inventory(data_root)
        check(len(files_before) == 42, "retained_source_file_count")
        source_counts["files"] = len(files_before)
        receipt["owner_id"] = owner_id
        # The shared engine permits the explicitly scoped clone transaction.
        # Source facts themselves always use facts.capture_database's read-only
        # RR transaction. No source table is written by this driver.
        options = (f"-csearch_path={ownership['schema']},public "
                   "-cdefault_transaction_read_only=off -cstatement_timeout=45000")
        url = URL.create("postgresql+psycopg", username="research", password="research",
                         host="127.0.0.1", port=15434, database="research_test",
                         query={"options": options, "connect_timeout": "5"})
        stage = "source_baseline"
        engine = create_engine(url, pool_pre_ping=True)
        sessions = sessionmaker(engine, expire_on_commit=False)
        snapshots = SupportIndexSnapshotService(sessions, data_root, profile=expected["embedding_profile"])
        before = facts.capture_database(sessions, snapshots, ownership["schema"], ownership, expected)
        check(len(before["table_digests"]) == 26, "retained_source_table_count")
        receipt["source_before"] = {"schema": ownership["schema"], "owner_id": ownership["owner_id"],
                                     "corpus_files": len(files_before),
                                     "tables": len(before["table_digests"]),
                                     "index_fingerprint": expected["fingerprint"],
                                     "corpus_snapshot_fingerprint": expected["corpus_snapshot_fingerprint"]}
        stage = "clone"
        receipt.update(resources_creation_attempted=True, resources_created=None,
                       reconciliation_required=True)
        cloned = clone_helper.clone_diagnosis_corpus(
            engine, source_schema=ownership["schema"], source_data_root=data_root,
            target_schema=target_schema, target_data_root=target_root,
            owner_id=ownership["owner_id"], username=ownership["username"], expected_index=expected,
        )
        receipt["resources_created"] = True
        check(type(cloned) is dict and cloned.get("schema") == target_schema
              and cloned.get("owner_id") == owner_id
              and cloned.get("corpus_snapshot_fingerprint") == expected["corpus_snapshot_fingerprint"]
              and cloned.get("index_snapshot_fingerprint") == expected["fingerprint"]
              and all(type(cloned.get(key)) is int and cloned[key] == number
                      for key, number in {**source_counts, "tables": 26, "jobs": 0, "outbox": 0}.items()),
              "clone_receipt_scope_or_counts_mismatch")
        # The official checkpoint saver must see only this private schema and
        # therefore cannot silently reuse public tables.
        stage = "checkpoint_setup"
        from langgraph.checkpoint.postgres import PostgresSaver

        saver_url = URL.create("postgresql+psycopg", username="research", password="research",
                               host="127.0.0.1", port=15434, database="research_test",
                               query={"options": f"-csearch_path={target_schema}", "connect_timeout": "5"})
        with PostgresSaver.from_conn_string(saver_url.render_as_string(hide_password=False).replace(
            "postgresql+psycopg", "postgresql", 1)) as saver:
            saver.setup()
        stage = "target_verification"
        verification_url = saver_url.update_query_dict({
            "options": (f"-csearch_path={target_schema},public "
                        "-cdefault_transaction_read_only=on -cstatement_timeout=45000"),
        })
        target_engine = create_engine(verification_url, pool_pre_ping=True)
        target_sessions = sessionmaker(target_engine, expire_on_commit=False)
        target_service = SupportIndexSnapshotService(target_sessions, target_root,
                                                     profile=expected["embedding_profile"])
        target_bundle = target_service.capture_bundle(ownership["owner_id"], expected["version_ids"])
        check(target_bundle["index_snapshot"] == expected, "target_index_fingerprint_mismatch")
        check(target_bundle["snapshot"]["fingerprint"] == expected["corpus_snapshot_fingerprint"],
              "target_corpus_fingerprint_mismatch")
        table_names = inspect(target_engine).get_table_names(schema=target_schema)
        check(len(table_names) == len(set(table_names)) == 30
              and {"checkpoints", "checkpoint_blobs", "checkpoint_writes", "checkpoint_migrations"} <= set(table_names),
              "target_checkpoint_table_count")
        target_files = facts.tree_inventory(target_root)
        check(len(target_files) == 42 and set(target_files) == set(files_before)
              and all(target_files[name][field] == files_before[name][field]
                      for name in files_before for field in ("sha256", "byte_size")),
              "target_source_file_identity_mismatch")
        target_counts = {**source_counts, "files": len(target_files), "tables": len(table_names)}
        candidate = dict(owner_id=ownership["owner_id"],
                       physical_instance_id="pg-instance-" + target_schema,
                       source={"owner_id": ownership["owner_id"],
                               "physical_instance_id": "pg-scope-" + ownership["schema"],
                               "corpus_snapshot_fingerprint": expected["corpus_snapshot_fingerprint"],
                               "index_snapshot_fingerprint": expected["fingerprint"],
                               "counts": source_counts},
                       target={"owner_id": ownership["owner_id"], "physical_instance_id": "pg-instance-" + target_schema,
                               "schema": target_schema, "corpus_snapshot_fingerprint": target_bundle["snapshot"]["fingerprint"],
                               "index_snapshot_fingerprint": target_bundle["index_snapshot"]["fingerprint"],
                               "counts": target_counts},
                       checkpoint={"schema_version": "support-diagnosis-checkpoint-v1", "schema": target_schema, "table_count": 30},
                       counts=target_counts)
        handoff = {
            "schema_version": "support-diagnosis-scope-ownership-v1",
            "database": "research_test", "port": 15434, "schema": target_schema,
            "checkpoint_schema": target_schema, "data_root": str(target_root),
            "owner_id": owner_id, "username": username,
            "scope_kind": "postgresql_schema", "lab_instance_id": None,
            "physical_instance_id": "pg-instance-" + target_schema,
            "corpus_snapshot_fingerprint": expected["corpus_snapshot_fingerprint"],
            "index_snapshot_fingerprint": expected["fingerprint"],
            "version_ids": list(expected["version_ids"]),
            "acceptance_file": "acceptance.json",
        }
    except Exception as exc:
        failure = _failure(stage, exc)
    finally:
        preservation, errors = {}, []
        if before is not None:
            try:
                after = facts.capture_database(sessions, snapshots, ownership["schema"], ownership, expected)
                preservation.update(database_before=before, database_after=after,
                                    database_unchanged=before == after)
                check(before == after, "retained_source_database_changed")
            except Exception as exc:
                errors.append(_failure("database_after", exc))
        if files_before is not None:
            try:
                after = facts.tree_inventory(data_root)
                preservation.update(corpus_files_before=files_before, corpus_files_after=after,
                                    corpus_files_unchanged=files_before == after)
                check(files_before == after, "retained_source_files_changed")
            except Exception as exc:
                errors.append(_failure("corpus_files_after", exc))
        if inputs_before is not None:
            try:
                after = {name: facts.file_identity(path) for name, path in tracked.items()}
                preservation.update(inputs_before=inputs_before, inputs_after=after,
                                    inputs_unchanged=inputs_before == after)
                check(inputs_before == after, "tracked_inputs_changed")
            except Exception as exc:
                errors.append(_failure("inputs_after", exc))
        if sources_before is not None:
            try:
                after = facts.source_hashes()
                preservation.update(source_hashes_before=sources_before, source_hashes_after=after,
                                    source_files_unchanged=sources_before == after)
                check(sources_before == after, "implementation_sources_changed")
            except Exception as exc:
                errors.append(_failure("source_hashes_after", exc))
        receipt["preservation"] = preservation
        if errors:
            receipt["preservation_errors"] = errors
            failure = failure or errors[0]
        connection_results = []
        for label, selected_engine in (("target", target_engine), ("source_copy", engine)):
            if selected_engine is None:
                continue
            try:
                returned = selected_engine.pool.checkedout() == 0
                receipt[label + "_connections_returned"] = returned
                connection_results.append(returned)
                check(returned, "database_connections_not_returned")
            except Exception as exc:
                failure = failure or _failure(label + "_connection_cleanup", exc)
            finally:
                try:
                    selected_engine.dispose()
                    receipt[label + "_engine_disposed"] = True
                except Exception as exc:
                    receipt[label + "_engine_disposed"] = False
                    failure = failure or _failure(label + "_engine_dispose", exc)
        receipt["connections_returned"] = bool(connection_results) and all(connection_results)
    if failure is None:
        try:
            check(candidate is not None and handoff is not None, "preparation_candidate_incomplete")
            receipt.update(candidate, status="prepared", complete=True)
            check_prepared(receipt)
            _write_json(output / "ownership.json", handoff)
            receipt["reconciliation_required"] = False
        except Exception as exc:
            failure = _failure("preparation_handoff", exc)
    if failure is not None:
        receipt.update(status="failed", complete=False, failure=failure)
        if receipt["resources_creation_attempted"]:
            receipt["reconciliation_required"] = True
    receipt["finished_at"] = _timestamp()
    _write_json(output / "acceptance.json", receipt)
    print(json.dumps({"status": receipt["status"], "actual_model_calls": False,
                      "resources_created": receipt["resources_created"]}, ensure_ascii=False))
    return 0 if failure is None else 1


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--config", type=Path)
    args = parser.parse_args(argv)
    if not args.execute:
        print(json.dumps({
            "status": "dry_run_no_resources_created",
            "actual_model_calls": False,
            "resources_created": False,
            "formal_quality_evaluation": False,
            "human_review_performed": False,
            "gold_selected": False,
        }, ensure_ascii=False))
        return 0
    if args.output is None:
        parser.error("--execute requires --output")
    try:
        return execute(args.output) if args.config is None else execute(args.output, config_path=args.config)
    except Exception as exc:
        print(json.dumps({"status": "failed", "error_type": type(exc).__name__}), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

