"""Opt-in current-source, three-scheme result-bundle smoke acceptance.

The default command imports only the standard library and does not read a
configuration, credentials or retained data. Explicit execution is implemented
only after the acceptance contracts have produced observable failures.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import inspect
import json
import os
import re
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
S6 = ROOT / "artifacts/support-agent/S6"
SCHEMES = ("vector", "hybrid", "hybrid_rerank")
QUESTION = "Celery worker长时间没有完成任务时，如何核对当前消费队列和任务状态？"
CASE_ID = "live-bundle-smoke-1"


class CheckFailed(ValueError):
    """A fixed acceptance code; never includes an upstream exception body."""


def check(condition, code):
    if not condition:
        raise CheckFailed(code)


def timestamp():
    return datetime.now(UTC).isoformat()


def fingerprint(value):
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                     allow_nan=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def check_rows(rows):
    """Reject plumbing failures without claiming semantic answer quality."""
    check(type(rows) is list and len(rows) == 3, "three_scheme_rows_required")
    seen = set()
    for row in rows:
        check(type(row) is dict, "row_not_object")
        scheme = row.get("scheme")
        check(type(scheme) is str and scheme in SCHEMES and scheme not in seen,
              "scheme_matrix_mismatch")
        seen.add(scheme)
        check(row.get("case_id") == CASE_ID, "unexpected_case_id")
        check(row.get("status") == "completed", "scheme_did_not_complete")
        check(type(row.get("answer")) is str and bool(row["answer"].strip()), "answer_empty")
        hits = row.get("retrieved_chunk_ids")
        check(type(hits) is list and 1 <= len(hits) <= 10
              and all(type(item) is str and item for item in hits)
              and len(set(hits)) == len(hits), "retrieval_hits_invalid")
        citations = row.get("citations")
        check(type(citations) is list and 1 <= len(citations) <= 8, "citations_missing")
        check(all(type(item) is dict and item.get("chunk_id") in hits for item in citations),
              "citation_not_retrieved")
        check(all(name in row and row[name] is None
                  for name in ("recall_at_10", "mrr", "human_quality")), "smoke_quality_must_be_unknown")
        expected_calls = ["embedding", "rerank", "chat_stream"] if scheme == "hybrid_rerank" else ["embedding", "chat_stream"]
        calls = row.get("provider_calls")
        check(type(calls) is list and all(type(call) is dict for call in calls), "provider_calls_invalid")
        check([call.get("kind") for call in calls] == expected_calls
              and all(call.get("status") == "completed" for call in calls), "required_provider_phases_missing")
        check(type(row.get("logical_provider_calls")) is int
              and row["logical_provider_calls"] == len(expected_calls), "logical_calls_invalid")
    check(seen == set(SCHEMES), "scheme_matrix_mismatch")
    return None


def guard_output_directory(requested):
    """Create and return one fresh direct child of S6 after scope validation."""
    requested = Path(requested)

    def link_like(path):
        return path.is_symlink() or getattr(path, "is_junction", lambda: False)()

    if requested.exists() or link_like(requested):
        raise FileExistsError("fresh_output_required")
    root = S6.resolve(strict=True)
    destination = requested.resolve(strict=False)
    check(destination.parent == root and destination != root, "output_must_be_direct_s6_child")
    current = requested.parent.absolute()
    while current != current.parent:
        check(not link_like(current), "output_ancestor_link")
        if current == root:
            break
        current = current.parent
    destination.mkdir(exist_ok=False)
    return destination


def _failure(stage, exc):
    failure = {"step": stage, "error_type": type(exc).__name__}
    # Only fixed local codes may leave this boundary. In particular, do not
    # write str(SQLAlchemyError/ProviderError) or provider credentials.
    if isinstance(exc, CheckFailed):
        failure["reason"] = str(exc)
    return failure


def _write_json(path, value):
    with path.open("x", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())


def execute(config_path, requested):
    """Run real adapters with frozen inputs; publish smoke and preservation facts."""
    output = guard_output_directory(requested)
    receipt = {
        "schema_version": "support-result-bundle-live-acceptance-v1", "status": "running",
        "started_at": timestamp(), "question": QUESTION, "rows": [], "checks": [],
        "formal_quality_evaluation": False, "human_review_performed": False,
        "gold_selected": False, "actual_model_calls": False,
        "scope": "One current-source, read-only, three-scheme result-bundle smoke; not a quality evaluation.",
    }
    stage, failure, blocked = "preflight", None, False
    engine = sessions = snapshots = provider = None
    ownership = expected = data_root = baseline = None
    inputs_before = files_before = source_before = None
    tracked = {}
    try:
        # All product and third-party imports remain behind explicit execute.
        import support_runtime_config_v2_check as facts
        from sqlalchemy import URL, create_engine
        from sqlalchemy.orm import sessionmaker

        from techresearch.config import settings
        from techresearch.providers import Bailian
        from techresearch.support import experiment_answer
        from techresearch.support.experiment_answer import SupportVerifiedAnswerService
        from techresearch.support.experiment_config_v2 import (
            assemble_runtime_experiment_config,
            collect_runtime_experiment_config,
            validate_bound_runtime_config,
        )
        from techresearch.support.experiment_results import SCHEMA_VERSION, write_experiment_result
        from techresearch.support.experiment_retrieval import SupportVerifiedRetrievalService
        from techresearch.support.experiment_runner import SupportRetrievalExperimentRunner
        from techresearch.support.index_snapshot import SupportIndexSnapshotService
        from techresearch.support.runtime_config import collect_retrieval_experiment_config
        from techresearch.support.tokenization import DEFAULT_RESOURCE_DIR, QwenSizingCounter

        config_path = Path(config_path).resolve(strict=True)
        tracked = {"config": config_path, "ownership": facts.OWNERSHIP,
                   "candidates": facts.CANDIDATES, "unsigned_packet": facts.UNSIGNED_PACKET,
                   "uv_lock": ROOT / "uv.lock", "pyproject": ROOT / "pyproject.toml",
                   "driver": Path(__file__).resolve()}
        inputs_before = {name: facts.file_identity(path) for name, path in tracked.items()}
        source_before = facts.source_hashes()
        declared = validate_bound_runtime_config(facts.read_json(config_path))
        base = declared["base_config"]
        expected = base["corpus"]["index_snapshot"]
        check(base["implementation"]["source_sha256"] == source_before, "declared_source_map_is_stale")
        check(base["implementation"]["uv_lock_sha256"] == inputs_before["uv_lock"]["sha256"]
              and base["implementation"]["pyproject_sha256"] == inputs_before["pyproject"]["sha256"],
              "declared_dependency_files_are_stale")
        ownership = facts.read_json(facts.OWNERSHIP)
        schema = ownership["schema"]
        check(ownership["database"] == "research_test" and type(ownership["port"]) is int
              and ownership["port"] == 15434
              and re.fullmatch(r"b07l4d_[a-f0-9]{32}", schema) is not None,
              "retained_database_identity_mismatch")
        check(len(expected["version_ids"]) == 21
              and expected["owner_id"] == base["owner_id"] == ownership["owner_id"],
              "retained_owner_or_versions_mismatch")
        data_root = Path(ownership["data_root"]).resolve(strict=True)
        check(data_root.is_relative_to(ROOT) and not facts.link_like(Path(ownership["data_root"])),
              "retained_data_root_outside_project")
        files_before = facts.tree_inventory(data_root)
        check(len(files_before) == 42, "unexpected_corpus_file_count")
        candidates = [json.loads(line) for line in facts.CANDIDATES.read_text(encoding="utf-8").splitlines()
                      if line.strip()]
        unsigned = facts.read_json(facts.UNSIGNED_PACKET)
        check(len(candidates) == 60 and all(case["human_reviewed"] is False for case in candidates)
              and unsigned["status"] == "unreviewed" and unsigned["human_reviewed"] is False,
              "evaluation_material_must_remain_unreviewed")
        config = settings().model_copy(update={"langfuse_public_key": "", "langfuse_secret_key": ""})
        receipt["model_key_configured"] = bool(config.dashscope_api_key)
        if not config.dashscope_api_key:
            blocked = True
            raise CheckFailed("DASHSCOPE_API_KEY_missing")
        options = f"-csearch_path={schema},public -cdefault_transaction_read_only=on -cstatement_timeout=45000"
        url = URL.create("postgresql+psycopg", username="research", password="research",
                         host="127.0.0.1", port=15434, database="research_test",
                         query={"options": options, "connect_timeout": "5"})
        engine = create_engine(url, pool_pre_ping=True)
        sessions = sessionmaker(engine, expire_on_commit=False)
        snapshots = SupportIndexSnapshotService(sessions, data_root, profile=expected["embedding_profile"])
        stage = "database_before"
        baseline = facts.capture_database(sessions, snapshots, schema, ownership, expected)
        check(len(baseline["table_digests"]) == 26, "unexpected_private_table_count")
        receipt["checks"].append("before_read_only_schema_index_and_all26_tables")
        stage = "current_runtime_recollection"
        bundle = snapshots.capture_bundle(ownership["owner_id"], expected["version_ids"])
        check(bundle["index_snapshot"] == expected, "runtime_index_changed")
        counter = QwenSizingCounter.from_directory(DEFAULT_RESOURCE_DIR)
        citation_code = inspect.getsource(experiment_answer)
        current_base = collect_retrieval_experiment_config(
            config, bundle, ROOT, compose_system=experiment_answer.COMPOSE_SYSTEM,
            citation_validation=citation_code,
        )
        current_runtime = collect_runtime_experiment_config(
            config, source_root=ROOT, citation_validation=citation_code,
            tokenizer_metadata={"tokenizer_id": counter.tokenizer_id,
                                "counting_method": counter.counting_method},
            owner_id=ownership["owner_id"],
        )
        current = assemble_runtime_experiment_config(current_base, current_runtime)
        check(current == declared, "declared_configuration_is_stale")
        receipt["configuration"] = {
            "fingerprint": fingerprint(declared), "file_identity": inputs_before["config"],
            "version_count": len(expected["version_ids"]), "source_file_count": len(source_before),
            "index_fingerprint": expected["fingerprint"],
            "corpus_fingerprint": expected["corpus_snapshot_fingerprint"],
        }
        receipt["checks"].append("complete_current_config_recollected_before_provider")
        stage = "actual_three_scheme_runner"
        cases = [{"id": CASE_ID, "split": "dev", "question": QUESTION,
                  "expected_chunk_ids": [], "human_reviewed": False}]
        provider = Bailian(config)
        runner = SupportRetrievalExperimentRunner(
            retrieval=SupportVerifiedRetrievalService(sessions, data_root, expected_index=expected),
            provider=provider, owner_id=ownership["owner_id"], version_ids=expected["version_ids"],
            corpus_snapshot_fingerprint=expected["corpus_snapshot_fingerprint"],
            index_snapshot_fingerprint=expected["fingerprint"],
            answer_service=SupportVerifiedAnswerService(counter=counter),
        )
        started_at = timestamp()
        rows = asyncio.run(runner.run(cases, schemes=list(SCHEMES)))
        receipt["rows"] = rows
        result = {
            "schema_version": SCHEMA_VERSION, "config_fingerprint": fingerprint(declared),
            "dataset_fingerprint": fingerprint(cases), "index_snapshot_fingerprint": expected["fingerprint"],
            "corpus_snapshot_fingerprint": expected["corpus_snapshot_fingerprint"],
            "owner_id": ownership["owner_id"], "split": "dev", "schemes": list(SCHEMES),
            "rows": rows, "started_at": started_at, "finished_at": timestamp(),
            "human_reviewed": False, "formal_quality_evaluation": False,
        }
        stage = "result_bundle_publication"
        destination = write_experiment_result(result, output / "results", expected_config=declared,
                                              expected_cases=cases)
        manifest = facts.read_json(destination / "manifest.json")
        result_identity = facts.file_identity(destination / "result.json")
        check(set(manifest["files"]) == {"result.json"}
              and manifest["files"]["result.json"] == {name: result_identity[name] for name in ("sha256", "byte_size")},
              "published_result_manifest_mismatch")
        receipt["result_bundle"] = {"directory": "results", "manifest_verified": True,
                                    "result_sha256": result_identity["sha256"],
                                    "manifest_sha256": facts.file_identity(destination / "manifest.json")["sha256"]}
        # Retain a valid partial bundle for inspection, but never turn its
        # presence into a passed actual-model acceptance result.
        stage = "actual_answer_acceptance"
        check_rows(rows)
        receipt["checks"].append("all_three_schemes_have_actual_answers_citations_and_call_phases")
    except Exception as exc:
        failure = _failure(stage, exc)
    finally:
        preservation = {}
        preservation_errors = []
        if baseline is not None:
            try:
                after = facts.capture_database(sessions, snapshots, ownership["schema"], ownership, expected)
                preservation.update(database_before=baseline, database_after=after,
                                    database_unchanged=baseline == after)
                check(baseline == after, "private_schema_or_index_modified")
            except Exception as exc:
                preservation_errors.append(_failure("database_after", exc))
        if inputs_before is not None:
            try:
                after = {name: facts.file_identity(path) for name, path in tracked.items()}
                preservation.update(inputs_before=inputs_before, inputs_after=after,
                                    inputs_unchanged=inputs_before == after)
                check(inputs_before == after, "tracked_inputs_modified")
            except Exception as exc:
                preservation_errors.append(_failure("input_files_after", exc))
        if files_before is not None:
            try:
                after = facts.tree_inventory(data_root)
                preservation.update(corpus_files_before=files_before, corpus_files_after=after,
                                    corpus_files_unchanged=files_before == after,
                                    corpus_file_count=len(files_before))
                check(files_before == after, "corpus_files_modified")
            except Exception as exc:
                preservation_errors.append(_failure("corpus_files_after", exc))
        if source_before is not None:
            try:
                after = facts.source_hashes()
                preservation.update(source_hashes_before=source_before, source_hashes_after=after,
                                    source_files_unchanged=source_before == after)
                check(source_before == after, "source_files_modified")
            except Exception as exc:
                preservation_errors.append(_failure("source_files_after", exc))
        receipt["preservation"] = preservation
        if preservation_errors:
            receipt["preservation_errors"] = preservation_errors
            failure = failure or preservation_errors[0]
        if engine is not None:
            try:
                receipt["connections_returned"] = engine.pool.checkedout() == 0
                check(receipt["connections_returned"], "database_connections_not_returned")
            except Exception as exc:
                failure = failure or _failure("connection_cleanup", exc)
            finally:
                try:
                    engine.dispose()
                    receipt["engine_disposed"] = True
                except Exception as exc:
                    receipt["engine_disposed"] = False
                    failure = failure or _failure("engine_dispose", exc)
        if provider is not None:
            receipt["actual_model_calls"] = bool(provider.calls)
            receipt["provider_attempts"] = [{name: call[name] for name in
                                             ("kind", "model", "usage", "status", "response_valid") if name in call}
                                            for call in provider.calls]
        receipt["finished_at"] = timestamp()
        if failure is None:
            receipt["status"] = "passed_actual_current_source_three_scheme_result_bundle_smoke"
        else:
            receipt["status"] = "blocked_configuration" if blocked else "failed_actual_result_bundle_smoke"
            receipt["failure"] = failure
        _write_json(output / "receipt.json", receipt)
    print(json.dumps({"status": receipt["status"], "rows": len(receipt["rows"]),
                      "actual_model_calls": receipt["actual_model_calls"],
                      "formal_quality_evaluation": False}, ensure_ascii=False))
    return 0 if failure is None else (2 if blocked else 1)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--config", type=Path)
    parser.add_argument("--output", type=Path)
    arguments = parser.parse_args(argv)
    if not arguments.execute:
        print(json.dumps({
            "status": "dry_run_no_resources_created",
            "planned_schemes": list(SCHEMES),
            "actual_model_calls": False,
            "formal_quality_evaluation": False,
            "human_review_performed": False,
            "gold_selected": False,
            "resources_created": False,
        }))
        return 0
    if arguments.config is None or arguments.output is None:
        parser.error("--execute requires explicit --config and fresh S6 --output")
    return execute(arguments.config, arguments.output)


if __name__ == "__main__":
    raise SystemExit(main())
