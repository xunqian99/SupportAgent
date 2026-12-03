"""Metrics and gates. Human semantic labels are never inferred by this module."""

import hashlib
import json
from collections import Counter


def retrieval_metrics(retrieved: list[str], relevant: list[str], k: int = 10):
    gold = set(relevant)
    if not gold:
        return {f"recall_at_{k}": None, "mrr": None}
    unique = list(dict.fromkeys(retrieved))[:k]
    return {
        f"recall_at_{k}": len(set(unique) & gold) / len(gold),
        "mrr": next((1 / rank for rank, key in enumerate(unique, 1) if key in gold), 0.0),
    }


def validate_dataset(cases: list[dict], require_review=True):
    ids, families = set(), {}
    for case in cases:
        if case["id"] in ids:
            raise ValueError("题目ID重复")
        ids.add(case["id"])
        if case["split"] not in {"dev", "test"}:
            raise ValueError("无效数据划分")
        if case["family"] in families and families[case["family"]] != case["split"]:
            raise ValueError("问题家族跨集合泄漏")
        families[case["family"]] = case["split"]
    if require_review:
        for case in cases:
            if (
                not case.get("human_reviewed")
                or not case.get("reviewer")
                or not case.get("reviewed_at")
            ):
                raise ValueError("题目尚未完成人工核对与签署")
            if not case.get("required_points") or not case.get("reference_sources"):
                raise ValueError("缺少必答点或参考证据")
            if case.get("category") != "unanswerable" and not case.get("expected_chunk_ids"):
                raise ValueError("参考证据尚未绑定保存快照片段")


def fingerprint(value) -> str:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
    ).hexdigest()


def verify_freeze(freeze: dict | None, actual: dict):
    if not freeze or not freeze.get("frozen"):
        raise ValueError("保留测试集必须先冻结方案")
    if any(freeze.get(key) != value for key, value in actual.items()):
        raise ValueError("冻结配置与本次模型、资料或问题集不匹配")


def aggregate(rows: list[dict]) -> dict:
    def mean(key):
        values = [row[key] for row in rows if row.get(key) is not None]
        return sum(values) / len(values) if values else None

    human = [row["human_labels"] for row in rows if (row.get("human_labels") or {}).get("reviewer")]
    citations = sum(label.get("citations_judged", 0) for label in human)
    points = sum(label.get("points_total", 0) for label in human)
    return {
        "runs": len(rows),
        "completion_rate": sum(row["status"] == "completed" for row in rows) / len(rows)
        if rows
        else None,
        "mean_seconds": mean("seconds"),
        "mean_recall_at_10": mean("recall_at_10"),
        "mean_mrr": mean("mrr"),
        "known_tokens": sum(row["tokens"] for row in rows if row.get("tokens") is not None),
        "unknown_usage_runs": sum(row.get("tokens") is None for row in rows),
        "failure_reasons": dict(
            Counter(
                row.get("error", "unknown")
                for row in rows
                if row["status"] not in {"completed", "partial"}
            )
        ),
        "citation_support_rate": sum(label.get("citations_supported", 0) for label in human)
        / citations
        if citations
        else None,
        "required_point_coverage": sum(label.get("points_covered", 0) for label in human) / points
        if points
        else None,
        "human_labeled_runs": len(human),
    }
