"""Check that question scope, history and rendering agree before and after packing."""

import pytest

from techresearch.support import evidence_brief

from .test_s4_grounded_answer import CLAIM, deltas
from .test_s4_quality_mode import quality, with_catalog
from .test_s4_section_scope import packet, publish

QUESTION = "只给了指南，昨天实际执行了多少次？应该怎样核实？"
HISTORY = [{"role": "user", "content": "上一轮有测量记录"}]


@pytest.mark.parametrize(
    "question,kwargs,gap",
    [
        (QUESTION, {}, True),
        (QUESTION, {"messages": [{"role": "user", "content": QUESTION}]}, True),
        (QUESTION, {"messages": HISTORY}, False),
        (QUESTION, {"confirmed_context": {"environment_id": "archive"}}, False),
        ("仅凭文档，今天能报出机器实际产量是多少吗？应补哪些证据？", {}, True),
        ("只给一份指南，今天实际完成了多少？如何验证？", {}, True),
        ("只有运维说明，能给出这周的实际利用率吗？", {}, True),
        ("光靠销售指南，单价怎样计算？能知道昨晚实际销量是多少吗？", {}, False),
        ("只有说明书，今天实际开机几次？另请提供卸载步骤。", {}, False),
        ("只给资料，上周实际返修了几次？该如何核实？", {}, True),
        ("只知道今天总长 350 公里，其中 75 公里是高速公路，实际占比是多少？", {}, False),
        ("只知道昨日成功 320，失败 80，实际失败率是多少？", {}, False),
        ("只知道今天总计三千，其中销毁了两百，实际剩余多少？", {}, False),
        ("我们只知道今天汇总（合格=214，返工=6），合格占比是多少？", {}, False),
        ("只有操作指南，实际用量有多少？配置入口在哪？", {}, False),
        ("只有操作指南，在哪里改，今天实际使用了多少？", {}, False),
        ("只有操作指南，列出可选参数，并判断上周峰值。", {}, False),
        ("没有实际记录，能确定现场具体清单吗？为什么有这个限制？", {}, False),
    ],
)
async def test_scope_matches_the_actual_prompt_and_stream(question, kwargs, gap):
    agent, events = quality(
        [CLAIM + " [D1.1]", "无法确认实际次数 [LIMIT]", "核对原始执行记录及时间范围 [CHECK]", "END"]
    )
    with_catalog(agent)
    systems = []
    original = agent.provider.stream_text

    async def capture(system, prompt):
        systems.append(system)
        async for piece in original(system, prompt):
            yield piece

    agent.provider.stream_text = capture
    result = await agent.run(question, **kwargs)
    assert systems == [evidence_brief.MEASUREMENT_DOCUMENT if gap else evidence_brief.DECLARATION_DOCUMENT]
    assert result.answer == deltas(events)
    assert (CLAIM in result.answer) != gap
    assert bool(result.citations) != gap
    assert agent.provider.composed[0]["limits"].get("needs_observations", False) is gap
    assert all(v["total_sizing_tokens"] <= 12000 for k, v in events if k == "context.built")


async def test_old_scope_and_new_scope_replay_after_history_was_trimmed():
    data, entries = packet("State information.", question=QUESTION)
    line = "可查看状态信息 [D1.1]\nEND"
    data["limits"] = {"brief": {"needs_observations": True}}
    v18 = await publish(data, entries, line, version="support-grounded-v18")
    v19 = await publish(data, entries, line, version="support-grounded-v19")
    assert not v18[1] and v19[1]
    data["limits"]["needs_observations"] = True
    assert not (await publish(data, entries, line, version="support-grounded-v19"))[1]
