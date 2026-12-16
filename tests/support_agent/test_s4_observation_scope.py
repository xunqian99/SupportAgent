"""Test observable outcomes and quantity binding without relying on any live questions."""

import pytest

from techresearch.support import evidence_brief

from .test_s4_section_scope import packet, publish

VERSION = "support-grounded-v29"


@pytest.mark.parametrize(
    "question,gap",
    [
        ("单凭医院操作指南，昨天哪些预约未看诊？该怎样查？", True),
        ("只有节能手册，今天各户的电表比零点增加多少？怎么测？", True),
        ("只给车辆说明书，上个星期哪条线路的中位行驶时间最长？如何复核？", True),
        ("仅看产品资料，能知道昨天下午每家商店退货的次数吗？", True),
        ("只有灯具指南，昨天每层的中位耗电量是多少？如何计算？", True),
        ("只有手册，昨天一共有多少？如何查询可选参数？", False),
        ("仅凭课本，昨天销量最高的门店是哪家？还请解释分成规则。", False),
        ("只有手册，今天客流量怎么统计？如何设置摄像头？", False),
        ("只有车载指南，今天行驶了 35 公里，耗油 4 升，油耗多大？", False),
        ("单凭采购手册，如何查询供货地址？", False),
        ("只给了手册，昨天哪个窗口慢？需要哪些配置参数？", False),
    ],
)
def test_scope_preserves_non_observation_requests(question, gap):
    assert (
        evidence_brief.document_system(VERSION, dict(question=question))
        != evidence_brief.QUOTE_DOCUMENT
    ) == gap


@pytest.mark.parametrize(
    "amount,unit,claim,expected",
    [
        ("32.", "seconds", "gate_wait 默认 32 秒，控制入场等待时长", True),
        ("6.0", "minutes", "gate_wait 控制入场等待时长，默认 6 分钟", True),
        ("1.5.", "hours", "默认 1.5 小时", True),
        ("32.", "seconds", "gate_wait 默认 32 毫秒", False),
        ("6.0", "minutes", "gate_wait 默认 60 分钟", False),
        ("4.0.", "minutes", "other_wait 默认 4 分钟", False),
    ],
)
async def test_time_binding_uses_only_the_named_option(amount, unit, claim, expected):
    quote = f"gate_wait ¶\n\nDefault: {amount}\n\nTime in {unit} before entry."
    data, entries = packet(quote, question="gate_wait 的默认时长是多少？")
    line = claim + " [D1.1]"
    data["limits"] = {
        "brief": {
            "facts": [
                "Time in " + unit + " before entry. || " + line,
                "gate_wait ¶ || gate_wait 说明 [D1.1]",
            ]
        }
    }
    text, spans = await publish(data, entries, line + "\nEND", version=VERSION)
    assert (claim in text) == expected
    if expected:
        assert spans["D1"][0]["quote"] == quote
