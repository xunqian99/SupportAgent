"""Build unsigned reference navigation; never select gold or certify support."""

import hashlib
import json
import re
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "artifacts/support-agent/S6/B07-L4e-current-review-first/service-review-36/packet.json"
CANDIDATES = ROOT / "data/support-agent/evaluation/candidates-v2.jsonl"
TERMS = {
    "dev-doc-01": "-Q task_routes task_queues",
    "dev-doc-02": "destination inspect active",
    "dev-doc-03": "shutdown TERM QUIT warm cold",
    "dev-doc-04": "task_routes apply_async queue",
    "dev-doc-05": "task_queues task_routes Queue",
    "dev-doc-06": "routing_key exchange task_default_queue",
    "dev-doc-07": "from_url host port db redis://",
    "dev-doc-08": "socket_connect_timeout socket_timeout",
    "dev-doc-09": "ConnectionPool close disconnect",
    "dev-doc-10": "active reserved scheduled",
    "dev-doc-11": "worker_send_task_events task_send_sent_event enable_events",
    "dev-doc-12": "ping timeout remote control",
    "holdout-doc-01": "listen_addresses port",
    "holdout-doc-02": "max_connections connection",
    "holdout-doc-03": "reserved_connections superuser_reserved_connections",
    "holdout-doc-04": "soft hard time limit gevent",
    "holdout-doc-05": "expires time limit",
    "holdout-doc-06": "timeout time limit",
    "holdout-doc-07": "PENDING unknown",
    "holdout-doc-08": "result_expires",
    "holdout-doc-09": "task_ignore_result ignore_result",
    "holdout-doc-10": "pg_stat_activity statistics",
    "holdout-doc-11": "snapshot statistics transaction",
    "holdout-doc-12": "backup WAL",
}
MANUALS = {"F00": "任务身份", "F01": "消费者", "F02": "消息发布", "F03": "数据库访问", "F04": "下游请求"}


def prepare(output):
    packet = json.loads(SOURCE.read_text(encoding="utf-8"))
    cases = [json.loads(line) for line in CANDIDATES.read_text(encoding="utf-8").splitlines() if line.strip()]
    original = {c["id"]: c for c in packet["cases"]}
    versions = {v["source_version_id"]: v for v in packet["snapshot"]["versions"]}
    families, drafts = defaultdict(set), []
    lines = ["# 60题参考证据导航草稿", "", "这是程序生成的候选证据导航，未完成语义审核；不是gold，不可用于正式指标或freeze。原始60题及36题packet均未修改。", "",
             "逐题核对必答点、拒答边界与来源支持。候选片段仅按本地文字匹配排序；诊断题另需逐题独立观察变体。", ""]
    for case in cases:
        families[case["family"]].add(case["split"])
        if case["id"] in original:
            selected = {t["source_version_id"] for b in original[case["id"]]["source_bindings"] for t in b["targets"]}
        else:
            selected = {vid for vid, v in versions.items() if MANUALS[case["scenario"]] in v["title"]}
        needles = TERMS.get(case["id"], "").split() or re.findall(r"[A-Za-z_][A-Za-z_0-9-]{2,}", case["question"])
        if case["category"] != "doc_qa":
            needles += ["任务", "观察", "证据", "结果", "故障", "超时", "连接", "权限", "授权", "只读", "版本", "引用", "恢复"]
        ranked = []
        for vid in selected:
            for chunk in versions[vid]["chunks"]:
                score = sum((5 if "_" in term else 2) * chunk["text"].casefold().count(term.casefold()) for term in needles)
                if score:
                    ranked.append((score, vid, chunk))
        ranked.sort(key=lambda row: (-row[0], row[1], row[2]["ordinal"]))
        refs = []
        for _, vid, chunk in ranked[:3]:
            v = versions[vid]
            positions = [chunk["text"].casefold().find(t.casefold()) for t in needles]
            offset = max(0, min((n for n in positions if n >= 0), default=0) - 100)
            quote = chunk["text"][offset:offset + 800]
            start = chunk["start"] + offset
            if v["body"][start:start + len(quote)] != quote:
                raise ValueError("reference_range_mismatch")
            refs.append({"source_id": v["source_id"], "source_version_id": vid,
                         "artifact_id": v["artifacts"]["parsed"]["id"], "chunk_id": chunk["id"],
                         "start": start, "end": start + len(quote), "quote": quote, "page": chunk["page"],
                         "provenance": chunk["provenance"], "title": v["title"], "ranking": "lexical_navigation_only"})
        gaps = ["真人尚未逐点确认语义支持"]
        if case["category"] == "diagnosis":
            gaps.append("缺少该题独立观察变体和逐题工具证据绑定；F00-F04控制烟测不能替代")
        if case["category"] == "unanswerable":
            gaps.append("核对不可回答边界，不得为了可执行而填造gold")
        if not refs:
            gaps.append("文字导航未选到片段，须查阅完整来源")
        drafts.append({"case": case, "suggested_references": refs,
                       "point_reviews": [{"point": p, "review_decision": "pending", "reference_indices": [], "notes": ""} for p in case["required_points"]],
                       "reviewer": None, "reviewed_at": None, "human_reviewed": False,
                       "review_decision": "pending", "gaps": gaps})
        lines += [f"## {case['id']} · {case['split']} · {case['category']}", "", case["question"], "", f"family：{case['family']}", ""]
        lines += [f"- [ ] {point}：支持片段 / 缺口 / 备注：" for point in case["required_points"]]
        lines += ["", "候选参考（尚未认定支持结论）：", ""]
        for i, ref in enumerate(refs, 1):
            lines += [f"{i}. {ref['title']} | version={ref['source_version_id']} | chunk={ref['chunk_id']} | Unicode {ref['start']}:{ref['end']}", "",
                      "> " + ref["quote"][:350].replace("\n", "\n> "), ""]
        lines += ["缺口：" + "；".join(gaps), "", "审核人：____  带时区日期：____  决定：通过 / 改题 / 不通过 / 待补证据", ""]
    if len(drafts) != 60 or any(len(s) != 1 for s in families.values()):
        raise ValueError("candidate_count_or_family_split_invalid")
    output = Path(output)
    output.mkdir(exist_ok=False)
    result = {"schema_version": "support-review-navigation-draft-v1", "status": "unreviewed_navigation_only", "human_reviewed": False,
              "source_packet": str(SOURCE), "source_packet_sha256": hashlib.sha256(SOURCE.read_bytes()).hexdigest(),
              "candidate_file": str(CANDIDATES), "candidate_sha256": hashlib.sha256(CANDIDATES.read_bytes()).hexdigest(),
              "counts": dict(Counter(c["category"] for c in cases)), "split_counts": dict(Counter(c["split"] for c in cases)),
              "cross_split_family_overlap": [], "formal_ready": False, "cases": drafts}
    (output / "navigation.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (output / "review.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    (output / "manifest.json").write_text(json.dumps({p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in output.iterdir() if p.is_file()}, indent=2) + "\n", encoding="utf-8")
    return {"cases": 60, "suggested_references": sum(len(d["suggested_references"]) for d in drafts), "formal_ready": False}


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    print(json.dumps(prepare(parser.parse_args().output)))
