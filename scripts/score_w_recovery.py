"""Independently score the final W recovery answers against frozen gold points.

This is an exploratory replay scorer. It reads only the frozen W packet and the
new visible answers, sends batches to the configured reviewer model, and writes
an append-only scoring artifact outside the original run.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Annotated

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from pydantic import BaseModel, ConfigDict, Field

from scripts.support_usage_budget import UNITS, BudgetClient
from techresearch.config import settings, support_chat_settings
from techresearch.providers import Bailian

ROOT = Path(__file__).resolve().parents[1]
S6 = ROOT / "artifacts/support-agent/S6"
BASE = S6 / "parent-blind-w-1217"
RECOVERY = S6 / "parent-blind-w-recovery-1218-final"
OUT = S6 / "parent-blind-w-recovery-1218-score"


class ScoreRow(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    case_id: str
    points: Annotated[list[int], Field(min_length=2, max_length=2)]
    reason: str = Field(max_length=300)


class ScoreBatch(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    rows: list[ScoreRow]


SYSTEM = """你是冻结评测包的匿名答案评分员。只按每道题给出的 question、required_points、source excerpts 和 final answer 评分。
每道题有两个必答点。每个点只返回 1 或 0。只有最终用户可见答案明确回答该点、没有关键错误，并且具体事实能由给出的原文支持时才给 1。
引用标签不是答案本身。答案没有说出一个点，即使原文或草稿中存在，也给 0。保留原文的 may/可能、条件、范围、例外和否定，改变确定性或数值给 0。冲突题必须同时回答两个条件。
不要按 accepted、coverage、status 或任何运行字段评分。不要补全答案中没有写出的内容。只返回 JSON，不要返回 markdown。"""


def load() -> tuple[list[dict], dict[str, dict], dict[str, dict]]:
    gold = {row["case_id"]: row for row in json.loads((BASE / "registered/gold.json").read_bytes())}
    questions = {row["case_id"]: row for row in json.loads((BASE / "registered/questions.json").read_bytes())}
    rows = {row["case_id"]: row for row in json.loads((RECOVERY / "report.json").read_bytes())["results"]}
    return [gold[key] for key in rows], gold, questions


def source_excerpts(item: dict) -> list[str]:
    result = []
    for ref in item.get("references", []):
        source = json.loads((BASE / "sources" / f"{ref['document']}.json").read_bytes())
        text = source["blocks"][ref["block"]]
        result.append(f"[{ref['document']} block {ref['block']}] {text[:1800]}")
    return result


def packet(item: dict, row: dict, question: dict) -> dict:
    return {
        "case_id": item["case_id"],
        "question": question["question"],
        "required_points": item["points"],
        "source_excerpts": source_excerpts(item),
        "final_answer": row.get("answer") or "",
    }


async def main() -> None:
    OUT.mkdir(parents=False, exist_ok=False)
    cases, gold, questions = load()
    batches = [cases[i : i + 8] for i in range(0, len(cases), 8)]
    cfg = support_chat_settings(settings().model_copy(update=dict(
        support_quality_mode=True,
        support_faq_entries=[],
        support_faq_cache_ttl_seconds=0,
        support_query_cache_ttl_seconds=0,
        support_environments=[],
        support_mcp_connections=[],
        langfuse_public_key="",
        langfuse_secret_key="",
        tavily_api_key="",
        github_personal_access_token="",
    )))
    all_rows: dict[str, dict] = {}
    async with BudgetClient(OUT / "ledger.jsonl", cap=12 * UNITS) as client:
        for index, batch in enumerate(batches, 1):
            prompt = json.dumps(
                {"cases": [packet(item, json.loads((RECOVERY / f"{item['case_id']}.json").read_bytes()), questions[item["case_id"]]) for item in batch]},
                ensure_ascii=False,
                indent=2,
            )
            provider = Bailian(cfg, client=client)
            key = f"batch-{index:02d}"
            client.bind(key, provider.calls)
            try:
                result = await provider.generate(SYSTEM, prompt, ScoreBatch)
                for row in result.rows:
                    if row.case_id not in {item["case_id"] for item in batch}:
                        raise ValueError(f"unexpected case {row.case_id}")
                    if row.case_id in all_rows:
                        raise ValueError(f"duplicate case {row.case_id}")
                    all_rows[row.case_id] = row.model_dump()
                (OUT / f"{key}.json").write_text(json.dumps({"prompt": prompt, "result": result.model_dump(), "calls": provider.calls}, ensure_ascii=False, indent=2), encoding="utf-8")
            finally:
                client.settle()
            print(key, len(provider.calls), round(client.spent / UNITS, 4), flush=True)
    expected = {item["case_id"] for item in cases}
    if set(all_rows) != expected:
        raise ValueError(f"missing scores: {sorted(expected - set(all_rows))}")
    report = {
        "schema": "w-recovery-visible-score-v1",
        "source_run": str(RECOVERY.relative_to(ROOT)),
        "gold_run": str((BASE / "registered/gold.json").relative_to(ROOT)),
        "reviewer_kind": "AI",
        "formal": False,
        "human": False,
        "rows": all_rows,
        "spent": client.spent / UNITS,
        "requests": client.sent,
    }
    (OUT / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"rows": len(all_rows), "strict": sum(all(row == 1 for row in score["points"]) for score in all_rows.values()), "spent": report["spent"], "requests": report["requests"]}, ensure_ascii=False))


if __name__ == "__main__":
    asyncio.run(main())
