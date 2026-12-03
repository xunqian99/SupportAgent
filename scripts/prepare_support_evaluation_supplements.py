"""Import missing official explanations into the owned evaluation-only scope.

Old packets/configurations remain unchanged. This creates a new unreviewed
packet and configuration; it never selects gold or signs a human declaration.
"""

from __future__ import annotations

import argparse
import asyncio
import inspect
import json
import re
from datetime import UTC, datetime
from pathlib import Path

from prepare_support_conflict_index import ROOT, S6, digest, read, write

SUPPLEMENTS = [
    {"source_id": "postgresql-statistics-detail", "component": "PostgreSQL", "version": "17",
     "url": "https://www.postgresql.org/docs/17/monitoring-stats.html", "license_or_attribution": "PostgreSQL License; official PostgreSQL 17 documentation"},
    {"source_id": "redis-py-timeout-guide", "component": "Redis redis-py", "version": "latest at actual fetch time",
     "url": "https://redis.io/docs/latest/develop/clients/redis-py/produsage/", "license_or_attribution": "Redis official public client documentation; version applicability requires review"},
]


async def execute(args):
    from sqlalchemy import create_engine
    from sqlalchemy.engine import URL
    from sqlalchemy.orm import sessionmaker

    from techresearch import cli
    from techresearch.acquisition import WebTools
    from techresearch.config import settings
    from techresearch.providers import Bailian
    from techresearch.support import experiment_answer, tokenization
    from techresearch.support.corpus_import import SupportCorpusImporter, write_import_record
    from techresearch.support.current_review import (
        SupportCurrentReviewService,
        validate_current_review_packet,
        write_current_review_packet,
    )
    from techresearch.support.experiment_config_v2 import validate_bound_runtime_config
    from techresearch.support.index_snapshot import SupportIndexSnapshotService
    from techresearch.support.indexing import SupportCorpusIndexService, write_index_build_record
    from techresearch.support.review import _fingerprint

    output = args.output.resolve()
    if output.exists() or output.parent != S6.resolve():
        raise ValueError("fresh_direct_s6_output_required")
    source = args.archive_scope.resolve(strict=True)
    # Only the newly created, explicitly retained archive scope is writable.
    acceptance, ownership = read(source / "archive-acceptance.json"), read(source / "evaluation-ownership.json")
    packet = validate_current_review_packet(read(source / "current-review-36/packet.json"))
    actual = validate_bound_runtime_config(read(source / "current-config.json"))
    if (acceptance.get("status") != "passed_actual_archived_input_index" or ownership.get("database") != "research_test"
            or ownership.get("port") != 15434 or not re.fullmatch(r"b07l6a_[a-f0-9]{32}", ownership.get("schema", ""))
            or ownership["owner_id"] != packet["owner_id"] or ownership["owner_id"] != actual["base_config"]["owner_id"]
            or ownership["index_snapshot_fingerprint"] != packet["index_snapshot"]["fingerprint"]):
        raise ValueError("owned_archive_scope_required")
    data_root = Path(ownership["data_root"]).resolve(strict=True)
    if data_root != (source / "sources").resolve() or data_root.is_symlink():
        raise ValueError("archive_data_root_mismatch")
    output.mkdir(exist_ok=False)
    receipt = {"schema_version": "support-official-supplement-acceptance-v1", "status": "running",
               "human_reviewed": False, "gold_selected": False, "formal_quality_evaluation": False,
               "started_at": datetime.now(UTC).isoformat(), "source_packet_sha256": digest(source / "current-review-36/packet.json")}
    url = URL.create("postgresql+psycopg", username="research", password="research", host="127.0.0.1", port=15434,
        database="research_test", query={"options": f"-csearch_path={ownership['schema']},public -cstatement_timeout=45000"})
    engine = create_engine(url, pool_pre_ping=True)
    sessions = sessionmaker(engine, expire_on_commit=False)
    try:
        current = settings().model_copy(update={"database_url": url.render_as_string(hide_password=False)})
        provider = Bailian(current)
        profile, old_ids = packet["index_snapshot"]["embedding_profile"], ownership["version_ids"]
        snapshots = SupportIndexSnapshotService(sessions, data_root, profile=profile)
        before = snapshots.capture_bundle(ownership["owner_id"], old_ids)
        if before["index_snapshot"] != packet["index_snapshot"] or before["snapshot"]["fingerprint"] != packet["snapshot"]["fingerprint"]:
            raise ValueError("archive_source_changed_before_import")
        manifest = {"schema_version": "support-agent.source-manifest.v1", "source_count": len(SUPPLEMENTS), "sources": SUPPLEMENTS}
        write(output / "supplement-manifest.json", manifest)
        imported = await SupportCorpusImporter(sessions, data_root, WebTools(current)).import_manifest(ownership["owner_id"], manifest)
        write_import_record(imported, output / "supplement-import.json")
        if imported["status"] != "completed":
            raise ValueError("official_supplement_acquisition_incomplete")
        ids = sorted([*old_ids, *(s["source_version_id"] for s in imported["sources"])])
        indexed = await SupportCorpusIndexService(sessions, data_root, profile=profile).index_versions(ownership["owner_id"], ids, provider)
        write_index_build_record(indexed, output / "supplement-index.json")
        aliases = packet["alias_map"]
        for reference, alias in (("postgresql-monitoring", "postgresql-statistics-detail"),
                                  ("postgresql-connection", "postgresql-statistics-detail"),
                                  ("redis-py-connections", "redis-py-timeout-guide")):
            row = next(r for r in aliases["mappings"] if r["reference_alias"] == reference)
            row["targets"].append({"import_fingerprint": imported["fingerprint"], "source_alias": alias})
        aliases["fingerprint"] = _fingerprint({k: v for k, v in aliases.items() if k != "fingerprint"})
        candidates = [json.loads(line) for line in (ROOT / "data/support-agent/evaluation/candidates-v2.jsonl").read_text(encoding="utf-8").splitlines()]
        selected = [c["id"] for c in candidates if c["category"] != "diagnosis"]
        updated = SupportCurrentReviewService(sessions, data_root).build_packet(ownership["owner_id"],
            [*packet["import_records"], imported], indexed["index_snapshot"], aliases, candidates, case_ids=selected)
        write_current_review_packet(updated, output / "current-review-36")
        counter = tokenization.QwenSizingCounter.from_directory(tokenization.DEFAULT_RESOURCE_DIR)
        code = inspect.getsource(experiment_answer)
        base = cli.collect_retrieval_experiment_config(current, {"snapshot": updated["snapshot"], "index_snapshot": updated["index_snapshot"]},
            ROOT, compose_system=cli.COMPOSE_SYSTEM, citation_validation=code)
        runtime = cli.collect_runtime_experiment_config(current, source_root=ROOT, citation_validation=code,
            tokenizer_metadata={"tokenizer_id": counter.tokenizer_id, "counting_method": counter.counting_method}, owner_id=ownership["owner_id"])
        write(output / "current-config.json", cli.assemble_runtime_experiment_config(base, runtime))
        write(output / "evaluation-ownership.json", {**ownership, "version_ids": ids,
            "index_snapshot_fingerprint": indexed["index_snapshot"]["fingerprint"],
            "corpus_snapshot_fingerprint": updated["snapshot"]["fingerprint"]})
        after = snapshots.capture_bundle(ownership["owner_id"], old_ids)
        if before != after:
            raise ValueError("prior_31_versions_changed")
        receipt.update(status="passed_actual_official_supplement_index", official_sources=imported["sources"],
            total_version_count=len(ids), prior_31_versions_unchanged=True, provider_calls=provider.calls,
            resources_retained_for_human_review=True)
    except Exception as exc:
        receipt.update(status="failed", error_type=type(exc).__name__)
        raise
    finally:
        engine.dispose()
        receipt.update(engine_disposed=True, finished_at=datetime.now(UTC).isoformat())
        write(output / "acceptance.json", receipt)
    print(json.dumps({k: receipt[k] for k in ("status", "total_version_count", "prior_31_versions_unchanged", "human_reviewed")}))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--archive-scope", type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)
    if not args.execute:
        print(json.dumps({"status": "dry_run_no_resources_created", "actual_model_calls": False}))
        return 0
    if args.output is None or args.archive_scope is None:
        parser.error("--execute requires --archive-scope and fresh --output")
    try:
        asyncio.run(execute(args))
    except Exception as exc:
        print(json.dumps({"status": "failed", "error_type": type(exc).__name__}))
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
