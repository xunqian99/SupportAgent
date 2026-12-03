"""Opt-in real-model smoke for the new current-Support retrieval runner.

This is one demonstration question, not a quality evaluation or human-reviewed
dataset run. It reads the retained Support schema and calls the configured
Bailian adapter only when ``--execute`` and a key are present.
"""

from __future__ import annotations

import argparse
import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import text

from techresearch.cli import owner
from techresearch.config import settings
from techresearch.providers import Bailian
from techresearch.storage import make_sessions
from techresearch.support.answer import COMPOSE_SYSTEM
from techresearch.support.experiment_config import validate_retrieval_experiment_config
from techresearch.support.experiment_runner import SupportRetrievalExperimentRunner
from techresearch.support.graph import SYSTEM
from techresearch.support.index_snapshot import SupportIndexSnapshotService
from techresearch.support.runtime_config import collect_retrieval_experiment_config

ROOT = Path(__file__).resolve().parents[2]
OWNERSHIP = ROOT / "artifacts/support-agent/S6/B07-L4d-index-first/ownership.json"
CONFIG_PATH = ROOT / "artifacts/support-agent/S6/B07-L5b-runtime-config-first.json"
QUESTION = "请从当前资料中说明检查 Celery worker 长时间未完成任务时应先核对哪些状态。"


class ExperimentProvider:
    def __init__(self, provider):
        self.provider = provider
        self.embedding_profile = provider.embedding_profile

    @property
    def calls(self):
        return self.provider.calls

    async def embed(self, texts):
        return await self.provider.embed(texts)

    async def rerank(self, query, documents):
        return await self.provider.rerank(query, documents)

    async def generate(self, question, context):
        from techresearch.schemas import ReportDraft

        prompt = "问题：" + question + "\n证据：" + json.dumps(context, ensure_ascii=False)
        report = await self.provider.generate(COMPOSE_SYSTEM, prompt, ReportDraft)
        usage = self.provider.calls[-1].get("usage") if self.provider.calls else None
        return {"answer": report.conclusion, "gaps": report.gaps, "usage": usage}


def stamp():
    return datetime.now(UTC).isoformat()


async def execute(output: Path):
    ownership = json.loads(OWNERSHIP.read_text(encoding="utf-8"))
    declared = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    validate_retrieval_experiment_config(declared)
    config = settings()
    result = {
        "schema_version": "support-retrieval-executor-live-smoke-v1",
        "started_at": stamp(), "status": "running", "question": QUESTION,
        "model_key_configured": bool(config.dashscope_api_key),
        "model_calls": False, "formal_quality_evaluation": False,
        "human_review_signed": False, "gold_selected": False,
        "schemes": ["vector", "hybrid", "hybrid_rerank"], "rows": [],
    }
    if not config.dashscope_api_key:
        result.update(status="blocked_configuration", reason="DASHSCOPE_API_KEY_missing", finished_at=stamp())
        output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return 2
    sessions = make_sessions(config)
    engine = getattr(sessions, "kw", {}).get("bind")
    try:
        with engine.connect() as connection:
            result["transaction_read_only"] = connection.scalar(text("SHOW transaction_read_only")) == "on"
        user_id = owner(sessions, ownership["username"])
        if user_id != declared["owner_id"]:
            raise ValueError("runtime_owner_mismatch")
        index = declared["corpus"]["index_snapshot"]
        bundle = SupportIndexSnapshotService(
            sessions, ownership["data_root"], profile=index["embedding_profile"],
        ).capture_bundle(user_id, index["version_ids"])
        current = collect_retrieval_experiment_config(
            config, bundle, ROOT, compose_system=SYSTEM + COMPOSE_SYSTEM,
            citation_validation="runtime citation location validation",
        )
        if current["corpus"]["index_snapshot"]["fingerprint"] != declared["corpus"]["index_snapshot"]["fingerprint"]:
            raise ValueError("runtime_index_fingerprint_drift")
        provider = ExperimentProvider(Bailian(config))
        runner = SupportRetrievalExperimentRunner(
            retrieval=__import__("techresearch.support.retrieval", fromlist=["SupportRetrievalService"]).SupportRetrievalService.from_config(sessions, config),
            provider=provider, owner_id=user_id, version_ids=index["version_ids"],
            corpus_snapshot_fingerprint=index["corpus_snapshot_fingerprint"],
            index_snapshot_fingerprint=index["fingerprint"],
        )
        case = {"id": "live-executor-smoke", "question": QUESTION,
                "category": "unanswerable", "expected_chunk_ids": []}
        for scheme in result["schemes"]:
            result["rows"].append(await runner.run_case(case, scheme))
        result["model_calls"] = bool(provider.calls)
        result["provider_calls"] = [{key: call.get(key) for key in ("kind", "model", "usage", "status")}
                                     for call in provider.calls]
        result["status"] = "passed_actual_executor_smoke" if all(
            row["status"] in {"completed", "partial"} for row in result["rows"]
        ) else "failed_actual_executor_smoke"
    except Exception as exc:
        result.update(status="failed_actual_executor_smoke", error_type=type(exc).__name__)
    finally:
        if engine is not None:
            engine.dispose()
    result["finished_at"] = stamp()
    output.write_text(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    return 0 if result["status"] == "passed_actual_executor_smoke" else 1


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if not args.execute:
        print(json.dumps({"status": "dry_run_no_model_or_db", "schemes": ["vector", "hybrid", "hybrid_rerank"],
                          "formal_quality_evaluation": False}))
        return 0
    if args.output is None or args.output.exists():
        parser.error("--execute requires a fresh output path")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    return asyncio.run(execute(args.output))


if __name__ == "__main__":
    raise SystemExit(main())
