"""Check actual outcomes, observation gaps and conditional table fields."""

import pytest

from techresearch.support import evidence_brief

from .test_s4_section_scope import packet, publish

VERSION = "support-grounded-v30"


@pytest.mark.parametrize(
    "question,plan",
    [
        ("只有交通指南，最近一周哪些线路中断过？要怎么核实？", True),
        ("只给了客服手册，近三天有多少次转接失败？怎么核查？", True),
        ("只给文档，最近七天多少邮件没有被签收，还需哪些数据？", True),
        ("只看资料，近三个月订单总量是多少？另外说明导出步骤。", False),
        ("只有报表，最近两日共有六千笔下单，三千笔取消，占比多少？", False),
        ("只有手册，最近六小时哪个安装选项可以改？", False),
    ],
)
def test_measurements_keep_the_time_range_and_other_requests(question, plan):
    system = evidence_brief.document_system(VERSION, dict(question=question))
    assert ("[CHECK]" in system and "evidence_catalog" not in system) == plan


@pytest.mark.parametrize(
    "phrase,ok",
    [
        ("核对缺少收货记录的订单，须确认观察期已满、记录完整并去重", True),
        ("核对派送事件，确认采样窗口已满", True),
        ("核对订单，已完成签收", False),
        ("核对预约记录，当前已满", False),
    ],
)
async def test_audit_duration_vs_assertion(phrase, ok):
    data, entries = packet("Information.", question="只有指南，昨天哪些订单没有签收记录？")
    data["limits"] = {"needs_observations": True}
    text, _ = await publish(data, entries, phrase + " [CHECK]\nEND", version=VERSION)
    assert ("已满" in text or "已完成" in text) == ok


@pytest.mark.parametrize(
    "field,claim,ok",
    [
        ("trace_time", "仅在启用 trace_time 时有值，否则为零", True),
        ("trace_duration", "仅在启用 trace_time 时有值，否则为零", False),
        ("trace_time", "仅在关闭 trace_time 时有值，否则为零", False),
        ("trace_time", "仅在启用 trace_time 时有值，否则为空", False),
    ],
)
async def test_tabular_condition_must_have_the_right_switch(field, claim, ok):
    q = f"queue_delay double precision Time spent waiting in milliseconds (if {field} is enabled, otherwise zero)"
    data, entries = packet(q, question="queue_delay 统计什么，单位如何，什么条件下为零？")
    line = f"queue_delay 统计等待耗时，单位毫秒，{claim} [D1.1]"
    data["limits"] = {"brief": {"facts": [q + " || " + line]}}
    text, spans = await publish(data, entries, line + "\nEND", version=VERSION)
    assert bool(spans) == ok
    if ok:
        assert "零" in text and "trace_time" in text and spans["D1"][0]["quote"] == q
