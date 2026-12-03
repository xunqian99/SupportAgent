"""Opt-in real Bailian plain-text answer smoke on one verified retrieval batch."""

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
from techresearch.support.answer import COMPOSE_SYSTEM
from techresearch.support.experiment_answer import SupportVerifiedAnswerService
from techresearch.support.experiment_retrieval import SupportVerifiedRetrievalService
from techresearch.support.tokenization import DEFAULT_RESOURCE_DIR, QwenSizingCounter

ROOT = Path(__file__).resolve().parents[2]
S6 = ROOT / "artifacts/support-agent/S6"
OWNERSHIP = S6 / "B07-L4d-index-first/ownership.json"
DECLARED = S6 / "B07-L5b-runtime-config-first.json"
QUERY = "Celery worker长时间没有完成任务时，如何核对当前消费队列和任务状态？"


def identity(path):
    raw = path.read_bytes()
    return {"sha256": hashlib.sha256(raw).hexdigest(), "byte_size": len(raw),
            "mtime_ns": path.stat().st_mtime_ns}


def tree(root):
    result = {}
    for parent, directories, filenames in os.walk(root, followlinks=False):
        if any((Path(parent) / item).is_symlink() for item in [*directories, *filenames]):
            raise ValueError("unexpected_source_tree_link")
        for filename in filenames:
            path = Path(parent) / filename
            result[path.relative_to(root).as_posix()] = identity(path)
    return result


async def execute(output):
    ownership = json.loads(OWNERSHIP.read_text(encoding="utf-8"))
    expected = json.loads(DECLARED.read_text(encoding="utf-8"))["corpus"]["index_snapshot"]
    schema, port = ownership["schema"], ownership["port"]
    if ownership["database"] != "research_test" or port != 15434 or not re.fullmatch(
        r"b07l4d_[a-f0-9]{32}", schema,
    ):
        raise ValueError("retained_test_database_identity_mismatch")
    data_root = Path(ownership["data_root"]).resolve()
    data_root.relative_to(ROOT)
    tracked = [OWNERSHIP, DECLARED,
               ROOT / "data/support-agent/evaluation/candidates-v2.jsonl",
               S6 / "B07-L4e-current-review-first/service-review-36/packet.json"]
    before = {path.relative_to(ROOT).as_posix(): identity(path) for path in tracked}
    before_tree = tree(data_root)
    result = {"schema_version": "support-verified-answer-live-v1", "status": "running",
              "started_at": datetime.now(UTC).isoformat(), "question": QUERY,
              "system_prompt_sha256": hashlib.sha256(COMPOSE_SYSTEM.encode()).hexdigest(),
              "formal_quality_evaluation": False, "human_review_performed": False,
              "production_budget_verified": False, "rows": []}
    config = settings().model_copy(update={"langfuse_public_key": "", "langfuse_secret_key": ""})
    if not config.dashscope_api_key:
        result.update(status="blocked_configuration", reason="DASHSCOPE_API_KEY_missing")
        output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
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
            assert connection.scalar(text("SHOW transaction_read_only")) == "on"
        user_id = owner(sessions, ownership["username"])
        assert user_id == ownership["owner_id"] == expected["owner_id"]
        provider = Bailian(config)
        retrieval = SupportVerifiedRetrievalService(sessions, data_root, expected_index=expected)
        batch = await asyncio.wait_for(
            retrieval.search_verified(user_id, QUERY, provider,
                                      scheme="vector", version_ids=expected["version_ids"], limit=10),
            timeout=120,
        )
        answer = await asyncio.wait_for(
            SupportVerifiedAnswerService(counter=QwenSizingCounter.from_directory(DEFAULT_RESOURCE_DIR)).answer_verified(
                QUERY, batch["hits"], batch["snapshot"], batch["index_snapshot"], provider,
                scheme="vector",
            ),
            timeout=120,
        )
        assert batch["hits"] and batch["index_snapshot"] == expected
        assert answer["status"] in {"completed", "partial"}
        result["rows"].append({"scheme": "vector", "retrieved_chunk_ids": [
            hit["chunk_id"] for hit in batch["hits"]
        ], "answer_status": answer["status"], "answer_chars": len(answer["answer"]),
                                  "citation_count": len(answer["citations"]),
                                  "gaps": answer["gaps"], "usage": answer["usage"]})
        result.update(status="passed_actual_verified_answer", index_fingerprint=batch["index_snapshot"]["fingerprint"],
                      connection_read_only=True, database_index_unchanged=True)
    except Exception as exc:
        result.update(status="failed_actual_verified_answer", error_type=type(exc).__name__)
    finally:
        if engine.pool.checkedout() != 0:
            result["connection_pool_before_dispose"] = engine.pool.checkedout()
        engine.dispose()
    result["provider_calls"] = [] if provider is None else [
        {key: call.get(key) for key in ("kind", "model", "usage", "status", "response_valid", "seconds", "error")}
        for call in provider.calls
    ]
    assert all(call["kind"] in {"embedding", "chat_stream"} for call in result["provider_calls"])
    after = {path.relative_to(ROOT).as_posix(): identity(path) for path in tracked}
    after_tree = tree(data_root)
    result.update(finished_at=datetime.now(UTC).isoformat(), inputs_before=before,
                  inputs_after=after, source_tree_before=before_tree, source_tree_after=after_tree,
                  inputs_unchanged=before == after, source_tree_unchanged=before_tree == after_tree)
    if not result["inputs_unchanged"] or not result["source_tree_unchanged"]:
        result["status"] = "failed_preservation_check"
    output.write_text(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    print(json.dumps({"status": result["status"], "provider_attempts": len(result["provider_calls"]),
                      "answer_status": result["rows"][0]["answer_status"] if result["rows"] else None,
                      "error_type": result.get("error_type")}, ensure_ascii=False))
    return 0 if result["status"] == "passed_actual_verified_answer" else 1


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if not args.execute:
        print(json.dumps({"status": "dry_run_no_db_or_chat", "formal_quality_evaluation": False}))
        return 0
    if args.output is None or args.output.exists() or not args.output.parent.is_dir():
        parser.error("--execute requires a fresh output with an existing parent directory")
    return asyncio.run(execute(args.output))


if __name__ == "__main__":
    raise SystemExit(main())
