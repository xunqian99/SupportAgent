"""Opt-in real Bailian retrieval against the retained, read-only Support corpus.

One query across three schemes verifies plumbing and frozen-index enforcement.
It never signs human review, invokes chat, or computes quality metrics.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import re
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import URL, create_engine, text
from sqlalchemy.orm import sessionmaker

from techresearch.cli import owner
from techresearch.config import settings
from techresearch.providers import Bailian
from techresearch.support.experiment_retrieval import SupportVerifiedRetrievalService
from techresearch.support.index_snapshot import SupportIndexSnapshotService

ROOT = Path(__file__).resolve().parents[2]
S6 = ROOT / "artifacts/support-agent/S6"
OWNERSHIP = S6 / "B07-L4d-index-first/ownership.json"
DECLARED = S6 / "B07-L5b-runtime-config-first.json"
QUERY = "Celery worker长时间没有完成任务时，如何核对当前消费队列和任务状态？"


def file_identity(path):
    raw = path.read_bytes()
    return {"sha256": hashlib.sha256(raw).hexdigest(), "byte_size": len(raw),
            "mtime_ns": path.stat().st_mtime_ns}


def corpus_files(data_root):
    saved = {}
    for parent, directories, filenames in os.walk(data_root, followlinks=False):
        for name in [*directories, *filenames]:
            if (Path(parent) / name).is_symlink():
                raise ValueError("unexpected_source_tree_link")
        for name in filenames:
            path = Path(parent) / name
            saved[path.relative_to(data_root).as_posix()] = file_identity(path)
    return saved


async def execute(output):
    ownership = json.loads(OWNERSHIP.read_text(encoding="utf-8"))
    expected = json.loads(DECLARED.read_text(encoding="utf-8"))["corpus"]["index_snapshot"]
    schema, port = ownership["schema"], ownership["port"]
    if (ownership["database"] != "research_test" or type(port) is not int or port != 15434
            or not re.fullmatch(r"b07l4d_[a-f0-9]{32}", schema)):
        raise ValueError("retained_test_database_identity_mismatch")
    data_root = Path(ownership["data_root"]).resolve()
    data_root.relative_to(ROOT)
    tracked = [OWNERSHIP, DECLARED,
               ROOT / "data/support-agent/evaluation/candidates-v2.jsonl",
               S6 / "B07-L4e-current-review-first/service-review-36/packet.json"]
    before = {path.relative_to(ROOT).as_posix(): file_identity(path) for path in tracked}
    before_files = corpus_files(data_root)
    result = {"schema_version": "support-verified-retrieval-live-v1", "status": "running",
              "started_at": datetime.now(UTC).isoformat(), "query": QUERY,
              "scope": "Actual query embedding/rerank and same-view retrieval only; no chat, gold or quality experiment.",
              "formal_quality_evaluation": False, "human_review_performed": False,
              "driver_guard_seconds_per_scheme": 120, "production_budget_verified": False,
              "expected_index_fingerprint": expected["fingerprint"], "rows": []}
    config = settings().model_copy(update={"langfuse_public_key": "", "langfuse_secret_key": ""})
    if not config.dashscope_api_key:
        result.update(status="blocked_configuration", reason="DASHSCOPE_API_KEY_missing")
        with output.open("x", encoding="utf-8") as stream:
            json.dump(result, stream, ensure_ascii=False, indent=2, allow_nan=False)
        return 2
    engine = create_engine(
        URL.create("postgresql+psycopg", username="research", password="research",
                   host="127.0.0.1", port=port, database="research_test"),
        connect_args={"connect_timeout": 5, "options":
                      f"-csearch_path={schema},public -cdefault_transaction_read_only=on -cstatement_timeout=45000"},
        pool_pre_ping=True,
    )
    sessions = sessionmaker(engine, expire_on_commit=False)
    provider = None
    try:
        with engine.connect() as connection:
            result["connection_read_only"] = connection.scalar(text("SHOW transaction_read_only")) == "on"
        assert result["connection_read_only"]
        user_id = owner(sessions, ownership["username"])
        assert user_id == ownership["owner_id"] == expected["owner_id"]
        snapshots = SupportIndexSnapshotService(sessions, data_root, profile=expected["embedding_profile"])
        assert snapshots.capture(user_id, expected["version_ids"]) == expected
        provider = Bailian(config)
        service = SupportVerifiedRetrievalService(sessions, data_root, expected_index=expected)
        for scheme in ("vector", "hybrid", "hybrid_rerank"):
            async with asyncio.timeout(120):
                batch = await service.search_verified(
                    user_id, QUERY, provider, scheme=scheme, version_ids=expected["version_ids"], limit=10,
                )
            assert batch["index_snapshot"] == expected
            assert batch["snapshot"]["fingerprint"] == expected["corpus_snapshot_fingerprint"]
            assert batch["hits"] and len(batch["hits"]) <= 10
            assert all(hit["source_version_id"] in expected["version_ids"] for hit in batch["hits"])
            result["rows"].append({"scheme": scheme, "status": "passed",
                                   "retrieved_chunk_ids": [hit["chunk_id"] for hit in batch["hits"]],
                                   "snapshot_fingerprint": batch["snapshot"]["fingerprint"],
                                   "index_fingerprint": batch["index_snapshot"]["fingerprint"]})
        assert snapshots.capture(user_id, expected["version_ids"]) == expected
        assert engine.pool.checkedout() == 0
        result.update(status="passed_actual_verified_retrieval", database_index_unchanged=True,
                      database_connections_returned=True)
    except Exception as exc:
        result.update(status="failed_actual_verified_retrieval", error_type=type(exc).__name__)
    finally:
        engine.dispose()
    result["provider_calls"] = [] if provider is None else [
        {key: call.get(key) for key in ("kind", "model", "usage", "response_valid", "seconds", "error")}
        for call in provider.calls
    ]
    assert all(call["kind"] in {"embedding", "rerank"} for call in result["provider_calls"])
    after = {path.relative_to(ROOT).as_posix(): file_identity(path) for path in tracked}
    after_files = corpus_files(data_root)
    result.update(finished_at=datetime.now(UTC).isoformat(), inputs_before=before, inputs_after=after,
                  corpus_file_count=len(before_files), corpus_files_before=before_files,
                  corpus_files_after=after_files, inputs_unchanged=before == after,
                  corpus_files_unchanged=before_files == after_files)
    if not result["inputs_unchanged"] or not result["corpus_files_unchanged"]:
        result["status"] = "failed_preservation_check"
    with output.open("x", encoding="utf-8") as stream:
        json.dump(result, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write("\n")
    print(json.dumps({"status": result["status"], "rows": len(result["rows"]),
                      "provider_attempts": len(result["provider_calls"]),
                      "error_type": result.get("error_type")}, ensure_ascii=False))
    return 0 if result["status"] == "passed_actual_verified_retrieval" else 1


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if not args.execute:
        print(json.dumps({"status": "dry_run_no_db_or_models", "formal_quality_evaluation": False}))
        return 0
    if args.output is None or args.output.exists() or not args.output.parent.is_dir():
        parser.error("--execute requires a fresh output with an existing parent directory")
    return asyncio.run(execute(args.output))


if __name__ == "__main__":
    raise SystemExit(main())
