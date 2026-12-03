"""Current-Support retrieval comparison runner.

The runner is deliberately independent of the legacy Library/ResearchGraph
experiment path. It keeps one result row for every case and scheme so failures
remain in the denominator.
"""

from __future__ import annotations

import asyncio
import re
import time
from copy import deepcopy

from .experiment_answer import SupportVerifiedAnswerService
from .experiment_budget import BudgetedExperimentProvider, ExperimentCaseBudget
from .index_snapshot import validate_index_snapshot

SCHEMES = ("vector", "hybrid", "hybrid_rerank")


def _sha(value):
    return type(value) is str and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def _metrics(retrieved, gold):
    if not gold:
        return {"recall_at_10": None, "mrr": None}
    unique = list(dict.fromkeys(retrieved))[:10]
    relevant = set(gold)
    return {
        "recall_at_10": len(set(unique) & relevant) / len(relevant),
        "mrr": next((1 / rank for rank, key in enumerate(unique, 1) if key in relevant), 0.0),
    }


class SupportRetrievalExperimentRunner:
    def __init__(
        self, *, retrieval, provider, owner_id, version_ids,
        corpus_snapshot_fingerprint, index_snapshot_fingerprint,
        output_limit=10, model_context_limit=8, answer_service=None, counter=None,
    ):
        if retrieval is None or provider is None or type(owner_id) is not str or not owner_id.strip():
            raise ValueError("实验执行依赖或归属无效")
        if (type(version_ids) is not list or not version_ids
                or any(type(value) is not str or not value.strip() for value in version_ids)
                or len(set(version_ids)) != len(version_ids)):
            raise ValueError("实验必须绑定非空且不重复的资料版本")
        if not _sha(corpus_snapshot_fingerprint) or not _sha(index_snapshot_fingerprint):
            raise ValueError("实验必须绑定语料和索引指纹")
        if type(output_limit) is not int or output_limit != 10:
            raise ValueError("实验检索输出必须固定为top10")
        if type(model_context_limit) is not int or model_context_limit != 8:
            raise ValueError("实验模型上下文必须固定为8")
        self.retrieval = retrieval
        self.provider = provider
        self.owner_id = owner_id
        self.version_ids = list(version_ids)
        self.corpus_snapshot_fingerprint = corpus_snapshot_fingerprint
        self.index_snapshot_fingerprint = index_snapshot_fingerprint
        self.output_limit = output_limit
        self.model_context_limit = model_context_limit
        self.answer_service = answer_service if answer_service is not None else SupportVerifiedAnswerService(counter=counter)

    @staticmethod
    def _deduplicate(hits, allowed_versions):
        saved, seen = [], set()
        for hit in hits:
            if type(hit) is not dict or type(hit.get("chunk_id")) is not str:
                raise ValueError("检索结果格式无效")
            if hit.get("source_version_id") not in allowed_versions:
                raise ValueError("scope_drift")
            if hit["chunk_id"] not in seen:
                seen.add(hit["chunk_id"])
                saved.append(deepcopy(hit))
        return saved

    async def run_case(self, case, scheme):
        if scheme not in SCHEMES:
            raise ValueError("未知检索方案")
        if type(case) is not dict or type(case.get("id")) is not str or type(case.get("question")) is not str:
            raise ValueError("实验题目格式无效")
        started = time.monotonic()
        budget = ExperimentCaseBudget(
            max_logical_provider_calls=3 if scheme == "hybrid_rerank" else 2, timeout_seconds=300,
        )
        provider = BudgetedExperimentProvider(self.provider, budget)
        progress = {}
        row = {
            "case_id": case["id"], "scheme": scheme, "status": "failed",
            "human_quality": None, "usage": None, "retrieved_chunk_ids": [],
            "seconds": None, "errors": [],
            **_metrics([], case.get("expected_chunk_ids", [])),
        }
        try:
            async with asyncio.timeout(budget.remaining_seconds()):
                await self._execute(case, scheme, provider, budget, row, progress)
        except TimeoutError:
            row.update(status="partial" if progress.get("answer") else "timed_out", error_type="case_timeout",
                       gaps=[*progress.get("gaps", []), "案例执行达到时间上限，保留已完成部分"])
            if progress.get("answer"):
                row["answer"] = progress["answer"]
                row["citations"] = progress.get("citations", [])
        except Exception as exc:
            row["status"] = "failed"
            row["error_type"] = str(exc) if str(exc) in {"scope_drift", "unverified_retrieval"} else type(exc).__name__
            row.pop("answer", None)
        audit = provider.summary()
        row.update(usage=audit["usage"], usage_known=audit["usage_known"],
                   provider_calls=audit["calls"], logical_provider_calls=audit["logical_provider_calls"])
        if "error_type" in row:
            row["errors"] = [row["error_type"]]
        row["seconds"] = time.monotonic() - started
        return row

    async def _execute(self, case, scheme, provider, budget, row, progress):
        verified = getattr(self.retrieval, "search_verified", None)
        if not callable(verified):
            raise ValueError("unverified_retrieval")
        budget.check()
        batch = await verified(
            self.owner_id, case["question"], provider, scheme=scheme,
            version_ids=list(self.version_ids), limit=self.output_limit, budget=budget,
        )
        budget.check()
        try:
            if type(batch) is not dict or set(batch) != {"hits", "snapshot", "index_snapshot"}:
                raise ValueError("scope_drift")
            snapshot, indexed = batch["snapshot"], batch["index_snapshot"]
            validate_index_snapshot(indexed, indexed)
            if (indexed["fingerprint"] != self.index_snapshot_fingerprint
                    or snapshot["fingerprint"] != self.corpus_snapshot_fingerprint
                    or indexed["corpus_snapshot_fingerprint"] != self.corpus_snapshot_fingerprint
                    or snapshot["owner_id"] != self.owner_id or indexed["owner_id"] != self.owner_id
                    or snapshot["version_ids"] != sorted(self.version_ids)
                    or indexed["version_ids"] != sorted(self.version_ids)
                    or type(batch["hits"]) is not list):
                raise ValueError("scope_drift")
        except (KeyError, TypeError, ValueError):
            raise ValueError("scope_drift") from None
        selected = self._deduplicate(batch["hits"], set(self.version_ids))[:self.output_limit]
        row["retrieved_chunk_ids"] = [hit["chunk_id"] for hit in selected]
        row.update(_metrics(row["retrieved_chunk_ids"], case.get("expected_chunk_ids", [])))
        if not selected:
            row.update(status="failed" if case.get("expected_chunk_ids") else "partial",
                       error_type="no_retrieval_hits", gaps=["没有检索到可用于回答的证据"])
            return
        result = await self.answer_service.answer_verified(
            case["question"], selected[:self.model_context_limit], snapshot, indexed, provider,
            scheme=scheme, budget=budget, progress=progress,
        )
        if type(result) is not dict or type(result.get("answer")) is not str:
            raise ValueError("模型答案格式无效")
        for key in ("status", "answer", "citations", "gaps", "context_metadata", "error_type"):
            if key in result:
                row[key] = deepcopy(result[key])
        if row["status"] not in {"completed", "partial", "failed"}:
            raise ValueError("模型答案状态无效")
        if row["status"] == "completed" and not row.get("answer", "").strip():
            row.update(status="partial", gaps=[*row.get("gaps", []), "模型没有返回有效正文"])

    async def run(self, cases, *, schemes=SCHEMES):
        if type(schemes) is not list and type(schemes) is not tuple:
            raise ValueError("实验方案列表格式无效")
        if not schemes or any(scheme not in SCHEMES for scheme in schemes):
            raise ValueError("实验方案列表无效")
        rows = []
        for case in cases:
            for scheme in schemes:
                rows.append(await self.run_case(case, scheme))
        return rows
