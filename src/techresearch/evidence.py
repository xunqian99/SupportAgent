from html import escape

from sqlalchemy import func, select

from .schemas import Evidence, Finding, Plan, ReportDraft
from .storage import Report, Research, now


def validate_evidence(user_id: str, evidence: Evidence, lookup) -> dict:
    try:
        saved = lookup(user_id, evidence.chunk_id)
    except LookupError:
        return {
            "valid": False,
            "reason": "引用不存在或无访问权限",
            "evidence": evidence.model_dump(),
        }
    if saved["version_id"] != evidence.version_id:
        reason = "资料版本不匹配"
    elif not (saved["start"] <= evidence.start < evidence.end <= saved["end"]):
        reason = "原文位置超出保存片段"
    elif saved["body"][evidence.start : evidence.end] != evidence.quote:
        reason = "引用原文不匹配"
    else:
        return {
            "valid": True,
            "evidence": evidence.model_dump(),
            "source": {
                key: saved[key]
                for key in [
                    "uri",
                    "title",
                    "section",
                    "page",
                    "fetched_at",
                    "version_id",
                    "chunk_id",
                ]
            },
        }
    return {"valid": False, "reason": reason, "evidence": evidence.model_dump()}


def inspect_findings(user_id: str, plan: Plan, findings: list[Finding], lookup) -> dict:
    covered, gaps, checks, conflicts = set(), [], [], []
    for finding in findings:
        validated = [validate_evidence(user_id, evidence, lookup) for evidence in finding.evidence]
        checks.extend(validated)
        if validated and all(item["valid"] for item in validated):
            covered.update(
                point for point in finding.covered_points if point in plan.required_points
            )
        gaps.extend(finding.gaps)
        gaps.extend("无效引用：" + item["reason"] for item in validated if not item["valid"])
        conflicts.extend(finding.conflicts)
    gaps.extend("缺少必答点：" + point for point in plan.required_points if point not in covered)
    gaps.extend("来源冲突待核对：" + conflict for conflict in conflicts)
    return {
        "covered_points": sorted(covered),
        "gaps": list(dict.fromkeys(gaps)),
        "conflicts": list(dict.fromkeys(conflicts)),
        "checks": checks,
    }


def render_report(report: ReportDraft, sources: list[dict]) -> tuple[str, str]:
    by_id = {source["chunk_id"]: source for source in sources}
    sections = [
        ("结论", [report.conclusion]),
        ("约束对照", report.constraints),
        ("方案取舍", report.tradeoffs),
        ("来源冲突", report.conflicts),
        ("证据缺口", report.gaps),
        ("待验证事项", report.verification),
    ]
    md = "# 技术调研报告\n\n资料日期：" + report.information_date + "\n"
    html = (
        '<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>技术调研报告</title><style>body{max-width:850px;margin:48px auto;padding:0 24px;font:16px/1.8 system-ui;color:#202b36}blockquote{border-left:3px solid #248477;padding-left:16px}small{color:#52606e}</style><main><h1>技术调研报告</h1><p>资料日期：'
        + escape(report.information_date)
        + "</p>"
    )
    for title, values in sections:
        md += (
            f"\n## {title}\n\n"
            + "\n".join("- " + value.replace("\n", " ") for value in values or ["无"])
            + "\n"
        )
        html += (
            "<h2>"
            + title
            + "</h2><ul>"
            + "".join("<li>" + escape(value) + "</li>" for value in values or ["无"])
            + "</ul>"
        )
    md += "\n## 引用与保存版本\n"
    html += "<h2>引用与保存版本</h2>"
    for i, evidence in enumerate(report.evidence, 1):
        source = by_id.get(evidence.chunk_id, {})
        location = f"version={evidence.version_id} chunk={evidence.chunk_id} {evidence.start}:{evidence.end} {source.get('section', '')} 页码={source.get('page') or '—'}"
        uri = source.get("uri", "")
        md += f"\n[{i}] {source.get('title', '')} {uri}\n\n> {evidence.quote}\n\n{location}，抓取日期 {source.get('fetched_at', '')}\n"
        html += f"<h3>[{i}] {escape(source.get('title', ''))}</h3><p>{escape(uri)}</p><blockquote>{escape(evidence.quote)}</blockquote><small>{escape(location)} · {escape(source.get('fetched_at', ''))}</small>"
    return md, html + "</main></html>"


def save_report(
    sessions,
    research_id: str,
    data: dict,
    markdown: str,
    html: str,
    lease_token=None,
    operation_key=None,
) -> int:
    with sessions.begin() as session:
        research = session.scalar(
            select(Research).where(Research.id == research_id).with_for_update()
        )
        if not research:
            raise LookupError("研究不存在")
        if lease_token is not None and (
            research.lease_token != lease_token
            or research.status not in {"planning", "researching", "checking"}
            or research.lease_until is None
            or research.lease_until <= now()
        ):
            raise RuntimeError("执行权已失效")
        if operation_key:
            existing = session.scalar(
                select(Report).where(
                    Report.research_id == research_id, Report.operation_key == operation_key
                )
            )
            if existing:
                return existing.version
        version = (
            session.scalar(
                select(func.max(Report.version)).where(Report.research_id == research_id)
            )
            or 0
        ) + 1
        session.add(
            Report(
                research_id=research_id,
                version=version,
                operation_key=operation_key,
                data=data,
                markdown=markdown,
                html=html,
            )
        )
        return version
