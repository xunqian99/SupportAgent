"""Protect on-site statements while recognizing restrictive record selections."""

import pytest

from techresearch.support import evidence_brief

from .test_s4_section_scope import packet, publish

VERSION = "support-grounded-v32"


@pytest.mark.parametrize(
    "method,keep",
    [
        ("只取季度内已完成的核销记录，按账本分组，相同单号去重计数", True),
        ("按站点分组，只取有效且已完成的交接，按交接编号去重", True),
        ("按编号去重，已完成所有交接", False),
        ("按站点分组，只取有效记录，当前已完成年度审计", False),
        ("按门店分组，只取当日已完成的记录，昨日已完成全部发货", False),
    ],
)
async def test_filtered_records_only(method, keep):
    data, entries = packet("Information.", question="只有指南，昨天有哪些记录？")
    data["limits"] = {"needs_observations": True}
    text, _ = await publish(data, entries, "核对" + method + " [CHECK]\nEND", version=VERSION)
    assert (method in text) == keep


@pytest.mark.parametrize(
    "q,expects",
    [
        ("只有手册，能查到本月场内人数最多是什么时刻吗？怎么统计？", True),
        ("仅凭制度说明，昨天哪些门店的收款占比最高？如何核实？", True),
        ("只有手册，目前的默认值是什么？上周销售占比呢？", False),
        ("只有说明书，哪个参数是设置峰值的？", False),
    ],
)
def test_time_of_maximum_is_an_observation(q, expects):
    system = evidence_brief.document_system(VERSION, dict(question=q))
    assert ("[CHECK]" in system and "evidence_catalog" not in system) == expects
