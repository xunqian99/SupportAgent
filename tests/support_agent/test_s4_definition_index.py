"""A matching concept alone cannot fill an answer. Require a positive definition."""

import pytest

from .test_s4_claim_binding import show


@pytest.mark.parametrize("term,question,definition,wrong", [
    ("audit_view", "怎样用 audit_view 查询？",
     "The audit_view view will have one row per server process, showing information related to the current activity of that process.",
     "The audit_view view will not have one row per server process."),
    ("project_routes", "怎样用 project_routes？",
     "project_routes ¶\n\nA list of routers, or a single router used to route tasks to queues.",
     "project_routes ¶\n\nThis option must not be used to route tasks to queues."),
    ("TCP 端口", "如何对照服务监听端口？",
     "The TCP port the server listens on; 1234 by default.",
     "Setting the TCP port the server listens on will not be possible."),
])
async def test_definition_requires_positive_source_and_question_scope(term, question, definition, wrong):
    premise = "这是手册的说明 [D1.1]"
    r = await show(premise, "Manual reference.\n\n" + definition, question=question)
    assert term in r.answer and definition.strip() in r.citations[0]["supporting_quotes"][0]["quote"]
    assert term not in (await show(premise, wrong, question=question)).answer
    assert term not in (await show(premise, definition, question="怎么使用其他工具？")).answer


async def test_definition_backed_by_a_different_delivered_chunk():
    r = await show("上限由设置决定 [D1.1]", "The limit is determined by a setting.",
                   "The pg_stat_activity view will have one row per server process, "
                   "showing information related to the current activity of that process.",
                   question="数据库 max_connections 连接槽怎么核查？")
    assert "pg_stat_activity" in r.answer and r.citations[-1]["id"] == "D2"


@pytest.mark.parametrize("statement", [
    "核对这个任务被省略的运行日志 [CHECK]",
    "无法从无响应窗口推出该任务已经消费 [LIMIT]",
    "核对无响应时段缺失的报告 [CHECK]",
])
async def test_missing_window_is_not_assumed(statement):
    r = await show(statement, "A description of the expected output.")
    assert "无响应" not in r.answer and "被省略" not in r.answer


@pytest.mark.parametrize("statement,source", [
    ("归档草稿状态为失败，引用为空", '{"status":"failed","role":"assistant"}'),
    ("资料只有归档观察可以引用", "保留采样时点。"),
    ("旧版本才需手动启用", "In previous versions, it was advised to enable this option."),
    ("归档运行记录状态为 partial", '{"status":"partial"}'),
])
async def test_unsupported_scope(statement, source):
    r = await show(statement + " [D1.1]", source, question="为什么要保留变更记录？")
    assert statement not in r.answer


async def test_caption_applies_to_an_ordered_pair_despite_different_connective():
    intro = "Lookup order ¶\n\nThe algorithm selects a record using these steps (in order):\n\n"
    r = await show("先看配置，其次是请求参数 [D1.2]", intro + "The settings.\n\nThe request parameters.")
    assert r.citations[0]["supporting_quotes"][0]["quote"].startswith(intro)


async def test_snapshot_keeps_precise_measurement_and_time_and_nothing_else():
    source = ('{"saved_at":"2026-01-07T09:10:11.000005+00:00",'
              '"body":"配置说明\\n任务超时为37秒。\\n"}')
    r = await show("归档保存了超时配置 [D1.1]", source, question="如何对照资料快照版本？")
    assert "37秒" in r.answer and "09:10:11.000005" in r.answer
    r = await show("归档保存了超时配置 [D1.1]", source.replace("为37", "可能为37"), question="如何核对快照？")
    assert "37秒" not in r.answer


async def test_check_to_identify_an_omission_remains_allowed():
    r = await show("核对是否存在无响应时段或日志截断 [CHECK]", "A manual.")
    assert "是否存在" in r.answer


@pytest.mark.parametrize("word,keep", [("one", True), ("one hundred", False), ("large", False)])
async def test_manual_recommendation_requires_actual_condition_and_count(word, keep):
    source = f"If you have many tasks with a long duration you want the multiplier value to be {word} : details."
    r = await show("手册讨论乘数设置 [D1.1]", source, question="预取选项如何选择？")
    assert ("长任务" in r.answer and "乘数" in r.answer) is keep


@pytest.mark.parametrize("can", ["can", "cannot"])
async def test_contrast_preserves_transport_support_polarity(can):
    source = (f"The non-AMQP backends like Redis or SQS {can} support exchanges, "
              "so they require the exchange to have the same name as the queue.")
    r = await show("手册说明传输方式 [D1.1]", source, question="路由限制有哪些？")
    assert ("同名" in r.answer) is (can == "cannot")
