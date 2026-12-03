import json
import time
from uuid import uuid4

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from .evaluation import aggregate, retrieval_metrics
from .evidence import validate_evidence
from .graph import SYSTEM, Budget, ResearchGraph
from .providers import Bailian
from .retrieval import Library
from .schemas import Plan, ReportDraft, SubQuestion
from .storage import Experiment


class SnapshotLibrary:
    """Every arm uses identical immutable versions, including all agent subqueries."""

    def __init__(self, library, versions):
        self.library, self.versions = library, versions
        self.retrieved = []

    async def search(self, user_id, query, provider, mode="hybrid", **kwargs):
        hits = await self.library.search(
            user_id,
            query,
            provider,
            mode=mode,
            versions=self.versions,
            limit=10,
        )
        self.retrieved.extend(hit["chunk_id"] for hit in hits)
        return hits[:8]

    def evidence(self, user_id, key):
        saved = self.library.evidence(user_id, key)
        if saved["version_id"] not in self.versions:
            raise LookupError("资料不在固定快照中")
        return saved


def tokens(calls):
    counts = []
    for call in calls:
        usage = call.get("usage")
        if usage is None:
            return None
        total = usage.get("total_tokens")
        if total is None:
            total = usage.get("input_tokens", 0) + usage.get("output_tokens", 0)
            if not total:
                return None
        counts.append(total)
    return sum(counts) if counts else None


async def run_experiment(config, sessions, user_id, cases, frozen, args):
    from .cli import write_json

    if args.split == "test" and args.ablation != "none":
        raise ValueError("消融只在开发集运行")
    schemes = ["vector", "hybrid", "agent"] if args.scheme == "all" else [args.scheme]
    run_id, rows = str(uuid4()), []
    for case in cases:
        for scheme in schemes:
            provider = Bailian(config)
            library = SnapshotLibrary(Library(sessions, config.data_dir), frozen["versions"])
            started = time.monotonic()
            row = {
                "case_id": case["id"],
                "scheme": scheme,
                "ablation": args.ablation,
                "status": "failed",
                "human_labels": None,
            }
            try:
                if scheme != "agent":
                    hits = await library.search(user_id, case["question"], provider, mode=scheme)
                    if not hits:
                        raise ValueError("没有召回资料")
                    report = await provider.generate(
                        SYSTEM,
                        "回答问题并列出证据。quote只能为连续原文；start/end是正文绝对位置。无依据必须说明缺口。\n问题："
                        + case["question"]
                        + "\n资料："
                        + json.dumps(hits, ensure_ascii=False),
                        ReportDraft,
                    )
                else:
                    runner = ResearchGraph(
                        provider,
                        library,
                        None,
                        None,
                        user_id,
                        Budget(config.max_tool_calls, config.max_seconds),
                        InMemorySaver(),
                        allowed_tools={"local"},
                        max_followups=0 if args.ablation == "no-followup" else 2,
                        compress_context=args.ablation != "no-compression",
                    )
                    no_decompose = args.ablation == "no-decomposition"
                    graph = runner.build(start_research=no_decompose)
                    graph_config = {"configurable": {"thread_id": run_id + ":" + case["id"]}}
                    if no_decompose:
                        # Does not expose gold answer labels or reference evidence to the model.
                        plan = Plan(
                            goal=case["question"],
                            required_points=["回答用户原问题"],
                            questions=[SubQuestion(id="whole", question=case["question"])],
                        )
                        state = await graph.ainvoke(
                            {"question": case["question"], "plan": plan.model_dump(), "round": 0},
                            graph_config,
                        )
                    else:
                        state = await graph.ainvoke(
                            {
                                "question": case["question"],
                                "constraints": "固定资料快照评测，只用local工具；缺约束应说明，不能访问外网。",
                            },
                            graph_config,
                        )
                        if not state.get("__interrupt__"):
                            raise ValueError("研究需要澄清，未完成")
                        state = await graph.ainvoke(
                            Command(resume=state["decision"]["plan"]), graph_config
                        )
                    report = ReportDraft.model_validate(state["report"])
                checks = [
                    validate_evidence(user_id, evidence, library.evidence)
                    for evidence in report.evidence
                ]
                row.update(
                    {
                        "status": "partial" if report.gaps else "completed",
                        "report": report.model_dump(),
                        "citation_location_checks": checks,
                    }
                )
                if (not report.evidence and case.get("category") != "unanswerable") or not all(
                    check["valid"] for check in checks
                ):
                    row["status"], row["error"] = "failed", "citation_location"
            except Exception as exc:
                row["error"] = f"{type(exc).__name__}: {str(exc)[:200]}"
            row.update(
                {
                    "seconds": time.monotonic() - started,
                    "tokens": tokens(provider.calls),
                    "calls": provider.calls,
                    "retrieved_chunk_ids": list(dict.fromkeys(library.retrieved)),
                    **retrieval_metrics(library.retrieved, case["expected_chunk_ids"]),
                }
            )
            with sessions.begin() as session:
                session.add(
                    Experiment(
                        user_id=user_id,
                        run_id=run_id,
                        case_id=case["id"],
                        scheme=scheme,
                        config=frozen,
                        result=row,
                    )
                )
            rows.append(row)
            write_json(
                args.output,
                {
                    "run_id": run_id,
                    "config": frozen,
                    "runs": rows,
                    "summary": {
                        s: aggregate([r for r in rows if r["scheme"] == s]) for s in schemes
                    },
                },
            )
            print(case["id"], scheme, row["status"])
