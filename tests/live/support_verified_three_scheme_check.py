"""Real v2 three-scheme answer smoke; plumbing evidence only."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import URL, create_engine, text
from sqlalchemy.orm import sessionmaker

from techresearch.cli import owner
from techresearch.config import settings
from techresearch.providers import Bailian
from techresearch.support.experiment_answer import SupportVerifiedAnswerService
from techresearch.support.experiment_budget import BudgetedExperimentProvider, ExperimentCaseBudget
from techresearch.support.experiment_config_v2 import validate_bound_runtime_config
from techresearch.support.experiment_retrieval import SupportVerifiedRetrievalService
from techresearch.support.tokenization import DEFAULT_RESOURCE_DIR, QwenSizingCounter

ROOT = Path(__file__).resolve().parents[2]
S6 = ROOT / "artifacts/support-agent/S6"
OWNERSHIP = S6 / "B07-L4d-index-first/ownership.json"
CONFIG = S6 / "B07-L5d4-current-config-first/config.json"
QUESTION = "Celery worker长时间没有完成任务时，如何核对当前消费队列和任务状态？"


def identity(path):
    raw = path.read_bytes()
    return {"sha256": hashlib.sha256(raw).hexdigest(), "byte_size": len(raw),
            "mtime_ns": path.stat().st_mtime_ns}


def tree(root):
    result = {}
    for parent, directories, filenames in os.walk(root, followlinks=False):
        if any((Path(parent) / item).is_symlink() for item in [*directories, *filenames]):
            raise ValueError("source_tree_link")
        for filename in filenames:
            result[(Path(parent) / filename).relative_to(root).as_posix()] = identity(Path(parent) / filename)
    return result


async def execute(output):
    ownership = json.loads(OWNERSHIP.read_text(encoding="utf-8"))
    declared = validate_bound_runtime_config(json.loads(CONFIG.read_text(encoding="utf-8")))
    base, runtime = declared["base_config"], declared["runtime"]
    schema, port = ownership["schema"], ownership["port"]
    if ownership["database"] != "research_test" or port != 15434:
        raise ValueError("retained_database_identity_mismatch")
    data_root = Path(ownership["data_root"]).resolve()
    data_root.relative_to(ROOT)
    tracked = [OWNERSHIP, CONFIG, ROOT / "data/support-agent/evaluation/candidates-v2.jsonl",
               S6 / "B07-L4e-current-review-first/service-review-36/packet.json"]
    before = {path.relative_to(ROOT).as_posix(): identity(path) for path in tracked}
    before_tree = tree(data_root)
    result = {"schema_version": "support-three-scheme-answer-live-v1", "status": "running",
              "started_at": datetime.now(UTC).isoformat(), "question": QUESTION,
              "formal_quality_evaluation": False, "human_review_performed": False,
              "gold_selected": False, "config_sha256": identity(CONFIG)["sha256"], "rows": []}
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
    try:
        with engine.connect() as connection:
            if connection.scalar(text("SHOW transaction_read_only")) != "on":
                raise ValueError("database_not_read_only")
        user_id = owner(sessions, ownership["username"])
        if user_id != base["owner_id"] == ownership["owner_id"]:
            raise ValueError("owner_mismatch")
        expected = base["corpus"]["index_snapshot"]
        provider_raw = Bailian(config)
        retrieval = SupportVerifiedRetrievalService(sessions, data_root, expected_index=expected)
        counter = QwenSizingCounter.from_directory(DEFAULT_RESOURCE_DIR)
        answer = SupportVerifiedAnswerService(counter=counter)
        limits = runtime["execution_policy"]["logical_call_limits"]
        for scheme in ("vector", "hybrid", "hybrid_rerank"):
            budget = ExperimentCaseBudget(
                max_logical_provider_calls=limits[scheme],
                timeout_seconds=runtime["execution_policy"]["case_timeout_seconds"],
            )
            provider = BudgetedExperimentProvider(provider_raw, budget)
            try:
                batch = await retrieval.search_verified(
                    user_id, QUESTION, provider, scheme=scheme,
                    version_ids=expected["version_ids"], limit=10, budget=budget,
                )
                row = await answer.answer_verified(
                    QUESTION, batch["hits"], batch["snapshot"], batch["index_snapshot"],
                    provider, scheme=scheme, budget=budget,
                )
                row.update({"scheme": scheme, "retrieved_chunk_ids": [hit["chunk_id"] for hit in batch["hits"]],
                            "index_fingerprint": batch["index_snapshot"]["fingerprint"],
                            "corpus_fingerprint": batch["snapshot"]["fingerprint"],
                            "usage": provider.summary()["usage"],
                            "usage_known": provider.summary()["usage_known"],
                            "provider_calls": provider.summary()["calls"],
                            "logical_provider_calls": provider.summary()["logical_provider_calls"]})
            except Exception as exc:
                audit = provider.summary()
                row = {"scheme": scheme, "status": "failed", "error_type": type(exc).__name__,
                       "retrieved_chunk_ids": [], "citations": [], "gaps": ["scheme_failed"],
                       "usage": audit["usage"], "usage_known": audit["usage_known"],
                       "provider_calls": audit["calls"], "logical_provider_calls": audit["logical_provider_calls"]}
            result["rows"].append(row)
        if not all(row["index_fingerprint"] == expected["fingerprint"] for row in result["rows"] if "index_fingerprint" in row):
            raise ValueError("index_drift")
        result["status"] = "passed_actual_three_scheme_answer_smoke"
    except Exception as exc:
        result.update(status="failed_actual_three_scheme_answer_smoke", error_type=type(exc).__name__)
    finally:
        if engine.pool.checkedout() != 0:
            result["pool_checkedout_before_dispose"] = engine.pool.checkedout()
        engine.dispose()
    result.update(finished_at=datetime.now(UTC).isoformat(),
                  provider_attempts=[{key: call.get(key) for key in ("kind", "model", "usage", "status", "error")}
                                     for call in provider_raw.calls],
                  inputs_before=before, inputs_after={path.relative_to(ROOT).as_posix(): identity(path) for path in tracked},
                  source_tree_before=before_tree, source_tree_after=tree(data_root))
    result["inputs_unchanged"] = result["inputs_before"] == result["inputs_after"]
    result["source_tree_unchanged"] = result["source_tree_before"] == result["source_tree_after"]
    if not result["inputs_unchanged"] or not result["source_tree_unchanged"]:
        result["status"] = "failed_preservation_check"
    output.write_text(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    print(json.dumps({"status": result["status"], "rows": len(result["rows"]),
                      "provider_attempts": len(result["provider_attempts"])}, ensure_ascii=False))
    return 0 if result["status"] == "passed_actual_three_scheme_answer_smoke" else 1


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if not args.execute:
        print(json.dumps({"status": "dry_run_no_db_or_models", "formal_quality_evaluation": False}))
        return 0
    if args.output is None or args.output.exists() or not args.output.parent.is_dir():
        parser.error("--execute requires a fresh output path")
    return asyncio.run(execute(args.output))


if __name__ == "__main__":
    raise SystemExit(main())
