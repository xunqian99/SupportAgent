"""Avoid a model call for named lookups without allowing arbitrary input as a search plan."""

import pytest

from techresearch.support import evidence_brief, source_queries

from .test_s4_quality_mode import quality, with_catalog
from .test_s4_section_scope import packet, publish

VERSION = "support-grounded-v31"


@pytest.mark.parametrize(
    "q",
    [
        "客户这周哪个订单退款了？",
        "请帮我查看生产环境当前状态，entry_limit 如何？",
        "entry_limit 是多少？https://test.invalid",
        "access_token 是哪个配置？",
        "a_one b_two c_three d_four 之间怎么选？",
        "调查 gate_limit 后的异常原因和实际影响",
    ],
)
def test_fallback_keeps_sensitive_or_complex_questions_off_the_short_path(q):
    assert not source_queries.local_queries(dict(question="Clients " + q), ["Clients"])


async def test_local_plan_does_not_call_planner():
    agent, _ = quality(["无法确认 [LIMIT]", "END"])
    with_catalog(agent)
    q = "Clients 配置 office_clock 和 work_time 的默认值分别是多少？"
    queries = source_queries.local_queries(dict(question=q), ["Clients"])
    assert not source_queries.local_queries(dict(question=q), ["Other"])
    assert set(queries) >= {"office_clock", "work_time"} and len(queries) <= 4
    for key in queries:
        agent.retrieval.hits[key] = agent.retrieval.hits["manual"]
    await agent.run(q)
    assert not any("titles" in prompt for prompt in agent.provider.prompts)
    assert [q for _, q, _ in agent.retrieval.calls][:2] == ["office_clock", "work_time"]
    assert not source_queries.local_queries(dict(question=q, provided_evidence={}), ["Clients"])
    assert not source_queries.local_queries(
        dict(question=q, messages=[{"role": "user", "content": "追问"}]), ["Clients"]
    )


@pytest.mark.parametrize(
    "method,keep",
    [
        ("按车型分组，筛已完成且通过复检的交接记录，按车架号去重计数", True),
        ("按班级分组，按学号去重计数，其中及格者为分子，零分母单列", True),
        ("按学校汇总当日已完成的付款金额，按金额排序", True),
        ("按学生分组，取首次考试，其成绩为及格的按学号去重计数", True),
        ("记录显示现场已完成付款", False),
        ("按学号去重，其中所有人已完成报名", False),
        ("按机器分组，当前所有工作站已完成恢复", False),
    ],
)
async def test_grouped_filters_are_not_assertions(method, keep):
    data, entries = packet("Notes.", question="只有指南，今天有哪些需要核对？")
    data["limits"] = {"needs_observations": True}
    text, _ = await publish(data, entries, "核对" + method + " [CHECK]\nEND", version=VERSION)
    assert (method in text) == keep


def test_group_total_is_a_measurement():
    assert (
        evidence_brief.document_system(
            VERSION, dict(question="只有手册，能查到本周每天进出场的总量吗？如何核实？")
        )
        != evidence_brief.QUOTE_DOCUMENT
    )
