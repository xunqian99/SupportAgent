import pytest

from techresearch.evidence import inspect_findings, render_report, validate_evidence
from techresearch.schemas import Evidence, Finding, Plan, ReportDraft, SubQuestion


def saved_chunk(user, key):
    if key != "c":
        raise LookupError()
    return {
        "chunk_id": "c",
        "version_id": "v",
        "body": "零一官方说明支持过滤。",
        "start": 2,
        "end": 11,
        "text": "官方说明支持过滤。",
        "uri": "https://example.test",
        "section": "过滤",
        "page": None,
        "fetched_at": "2026-11-21",
        "title": "文档",
    }


def test_rejects_missing_wrong_version_and_mismatched_quote():
    valid = Evidence(chunk_id="c", version_id="v", quote="官方说明", start=2, end=6)
    assert validate_evidence("u", valid, saved_chunk)["valid"]
    for changes in [
        {"chunk_id": "missing"},
        {"version_id": "v2"},
        {"quote": "支持所有过滤"},
        {"start": 0, "end": 4, "quote": "零一官方"},
    ]:
        assert not validate_evidence("u", valid.model_copy(update=changes), saved_chunk)["valid"]


def test_missing_required_points_and_conflicting_sources_trigger_gaps():
    plan = Plan(
        goal="比较",
        required_points=["维护成本", "迁移"],
        questions=[SubQuestion(id="a", question="比较")],
    )
    finding = Finding(
        summary="有约束",
        evidence=[Evidence(chunk_id="c", version_id="v", quote="官方说明", start=2, end=6)],
        covered_points=["维护成本"],
        conflicts=["版本支持范围不一致"],
    )
    checked = inspect_findings("u", plan, [finding], saved_chunk)
    assert "缺少必答点：迁移" in checked["gaps"]
    assert any("冲突" in gap for gap in checked["gaps"])
    broken = finding.model_copy(
        update={"evidence": [finding.evidence[0].model_copy(update={"version_id": "wrong"})]}
    )
    assert "维护成本" not in inspect_findings("u", plan, [broken], saved_chunk)["covered_points"]


def test_report_html_escapes_untrusted_content_and_locates_quote():
    report = ReportDraft(
        conclusion="<script>alert(1)</script>",
        constraints=["两人团队"],
        tradeoffs=["需要实测"],
        evidence=[Evidence(chunk_id="c", version_id="v", quote="官方说明", start=2, end=6)],
        information_date="2026-11-21",
        gaps=["未执行性能测试"],
    )
    md, html = render_report(report, [saved_chunk("u", "c")])
    assert "<script>" not in html and "&lt;script&gt;" in html
    assert "version=v" in md and "2:6" in md
    assert "未执行性能测试" in html


@pytest.mark.asyncio
async def test_report_versions_append_and_preserve_original(session_factory, users):
    from techresearch.evidence import save_report
    from techresearch.storage import Report, Research

    with session_factory.begin() as session:
        research = Research(user_id=users[0], question="测试", constraints="", status="checking")
        session.add(research)
        session.flush()
        key = research.id
    first = save_report(session_factory, key, {"conclusion": "第一版"}, "first", "first")
    second = save_report(session_factory, key, {"conclusion": "第二版"}, "second", "second")
    assert first == 1 and second == 2
    third = save_report(
        session_factory, key, {"conclusion": "第三版"}, "third", "third", operation_key="attempt-1"
    )
    repeated = save_report(
        session_factory, key, {"conclusion": "第三版"}, "third", "third", operation_key="attempt-1"
    )
    assert third == repeated == 3
    with session_factory() as session:
        from sqlalchemy import select

        rows = session.scalars(
            select(Report).where(Report.research_id == key).order_by(Report.version)
        ).all()
        assert rows[0].data["conclusion"] == "第一版"


@pytest.mark.asyncio
async def test_supplementation_stops_after_two_rounds_with_gaps():
    from langgraph.checkpoint.memory import InMemorySaver
    from langgraph.types import Command

    from techresearch.graph import Budget, ResearchGraph
    from techresearch.schemas import FollowupPlan, PlanDecision, ToolSelection

    class Model:
        followups = 0

        async def generate(self, system, prompt, schema):
            if schema is PlanDecision:
                return PlanDecision(
                    plan=Plan(
                        goal="比较",
                        required_points=["维护"],
                        questions=[SubQuestion(id="a", question="原问题")],
                    )
                )
            if schema is ToolSelection:
                return ToolSelection(tools=["local"], query="过滤")
            if schema is FollowupPlan:
                self.followups += 1
                return FollowupPlan(questions=[SubQuestion(id="a", question="定向缺口")])
            raise AssertionError(schema)

    class EmptyLibrary:
        async def search(self, *args, **kwargs):
            return []

        def evidence(self, *args):
            raise LookupError()

    model, budget = Model(), Budget()
    graph = ResearchGraph(model, EmptyLibrary(), None, None, "u", budget, InMemorySaver()).build()
    config = {"configurable": {"thread_id": "bounded-followups"}}
    paused = await graph.ainvoke({"question": "选型", "constraints": "两人"}, config)
    result = await graph.ainvoke(Command(resume=paused["decision"]["plan"]), config)
    assert model.followups == 2 and budget.calls == 3
    assert result["report"]["gaps"] and not result["report"]["evidence"]
