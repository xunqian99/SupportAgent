"""New manual answers must cover independent subquestions without broadening proof."""

import pytest

from .test_s4_claim_binding import show
from .test_s4_grounded_answer import CLAIM, QUESTION
from .test_s4_quality_mode import quality, with_catalog
from .test_s4_section_scope import BODY, packet, publish
from .test_s4_section_scope import CLAIM as OPTION

VERSION = "support-grounded-v17"


async def test_brief_does_not_starve_later_subquestions_or_invent_evidence():
    agent, events = quality([CLAIM + " [D1.1]", "END"])
    with_catalog(agent)
    agent.provider.config.support_decision_json_schema = True
    original = agent.provider.generate
    seen = []

    async def generate(system, prompt, schema):
        if schema.__name__ != "EvidenceBrief":
            return await original(system, prompt, schema)
        seen.append(system)
        return schema(
            facts=[
                "问1 定义 D1.1 队列",
                "问2 条件 D88.1 伪造",
                *[f"问1 条件 D1.1 条件{i}" for i in range(6)],
                "问2 例外 D1.1 例外",
            ],
            checks=[],
            boundary="",
        )

    agent.provider.generate = generate
    result = await agent.run(QUESTION)
    facts = agent.provider.composed[0]["limits"]["brief"]["facts"]
    assert len(facts) == 6 and facts[:2] == ["问1 定义 D1.1 队列", "问2 例外 D1.1 例外"]
    assert len(seen) == 1 and "问1" in seen[0]
    assert result.answer == CLAIM + " [D1]。"
    assert all(v["total_sizing_tokens"] <= 12000 for k, v in events if k == "context.built")


@pytest.mark.parametrize(
    "heading,allowed",
    [
        ("-V, --verbose-summary", True),
        ("-V / --verbose-summary", True),
        ("-V --verbose-summary", True),
        ("-V = --verbose-summary", False),
        ("-V, --verbose-summary VALUE", False),
        ("-V, --other-summary", False),
    ],
)
async def test_inline_heading_requires_verified_alias_pair(heading, allowed):
    data, entries = packet(heading, BODY)
    result, quotes = await publish(
        data,
        entries,
        OPTION,
        version=VERSION,
        boundaries=[("ver", "file", len(heading), len(heading) + 2)],
    )
    assert ("report.log" in result) == allowed
    if allowed:
        assert quotes["D1"][0]["quote"] == heading and quotes["D2"][0]["quote"] == BODY


@pytest.mark.parametrize(
    "behavior,tail,ok",
    [
        ("always", ".", True),
        ("sometimes", ".", False),
        ("always", " only when cached.", False),
        ("always", ". Never set enable_rows=True.", False),
    ],
)
async def test_only_unconditional_behavior_can_be_rephrased(behavior, tail, ok):
    result = await show(
        "默认所有结果以 arrays 返回，设 enable_rows=True 才得到行 [D1.1]",
        f"The results are {behavior} returned as arrays. For rows, set enable_rows=True{tail}",
    )
    assert ("enable_rows=True" in result.answer) == ok
    assert "默认" not in result.answer


@pytest.mark.parametrize(
    "s,ok",
    [
        ("Use the render_options setting:\nrender_options={'line_style': 'dotted'}", True),
        ("Set via render_options option:\nrender_options={'line_style': 12}", True),
        ("Use the render_options setting:\nrender_options={'line_style': 12}  # points", True),
        ("Use render_options option:\nrender_options={'line_style': get_secret()}", False),
        ("Use render_options option:\nrender_options={'line_style': 'private'}", False),
        ("Use render_options option:\nrender_options={'line_style': 'red'} or other", False),
        ("Use render_options option:\nother={'line_style': 'dotted'}", False),
    ],
)
async def test_anchored_literal_example_releases_only_key(s, ok):
    result = await show(
        "使用 render_options 设置 [D1.1]", "Line Style ¶\n\n" + s, question="line style 怎么配置？"
    )
    assert ("line_style" in result.answer) == ok
    assert "dotted" not in result.answer and "12" not in result.answer


@pytest.mark.parametrize(
    "q,rate",
    [
        ("一天能装几箱，怎么根据读数计算？", True),
        ("一小时能送多少份？", True),
        ("一天定时检查几次？", False),
        ("一个请求耗时多少秒？", False),
        ("每小时调度几次备份？", False),
    ],
)
async def test_measurement_advice_distinguishes_rates_schedules_and_latency(q, rate):
    result = await show("无法确认实际情况 [LIMIT]", "No observations.", question=q)
    assert ("累计计数" in result.answer) == rate


async def test_field_definition_does_not_turn_into_listing_unrelated_columns():
    source = (
        "label text Name of the file\nowner name Name of the user\nregion text Name of the region"
    )
    r = await show("label 表示文件名 [D1.1]", source, question="视图字段 label 表示什么？")
    assert "label" in r.answer and "region" not in r.answer


def test_outline_uses_a_compact_index_when_the_full_brief_does_not_fit():
    import json

    from techresearch.support.context_budget import BuiltContext, canonical_json
    from techresearch.support.evidence_brief import INTENT_DOCUMENT, with_outline

    catalog = [{"id": "D1"}]
    data = dict(step=3, limits={}, evidence_catalog=catalog)
    original = BuiltContext(canonical_json(data), {}, [], catalog)
    facts = ["问1 定义 D1.2 行", "问2 条件 D1.3 列"]

    class Counter:
        def count(self, wire):
            return 12001 if "补充建议" in wire else 11995

    actual = with_outline(
        original, dict(facts=facts, checks=["补充建议"]), Counter(), INTENT_DOCUMENT
    )
    assert json.loads(actual.prompt)["limits"]["brief"]["facts"] == facts
    assert actual.evidence_catalog == catalog
