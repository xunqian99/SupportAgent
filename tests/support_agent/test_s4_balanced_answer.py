"""Answer composition reserves actionable scope and verifies local definitions."""

import pytest

from .test_s4_claim_binding import show
from .test_s4_quality_mode import quality, with_catalog


async def test_facts_cannot_displace_limits_and_checks():
    facts = [f"选项 {name} 可用 [D1.1]" for name in "abcdefgh"]
    engine, _ = quality([*facts, "无法确认实际取值 [LIMIT]", "核对应用设置 [CHECK]",
                         "核对服务端日志 [CHECK]", "END"])
    with_catalog(engine)
    result = await engine.run("怎么检查应用参数？")
    assert "选项 a" in result.answer
    assert "实际取值" in result.answer and "应用设置" in result.answer and "服务端日志" in result.answer
    assert len(result.answer.split("\n\n")) == 8


async def test_technical_exception_is_eligible_when_other_facts_consumed_the_initial_budget():
    facts = [f"选项 {name} 可用 [D1.1]" for name in "abcde"]
    engine, _ = quality([*facts, "阻塞时不执行时限 [D1.1]", "核对应用设置 [CHECK]", "END"])
    with_catalog(engine)
    hit = engine.retrieval.hits["manual"][0]
    quote = "Does not enforce time limits on blocking tasks."
    hit.update(text=quote)
    hit["citation"].update(quote=quote, end=51 + len(quote))
    r = await engine.run("该执行池在什么情况下有时限？")
    assert "阻塞" in r.answer and "应用设置" in r.answer


async def test_count_still_checked_after_reordering_the_predicate():
    source = "If an operation takes a long time you want the multiplier value to be one : use care."
    r = await show("长操作建议乘数为 1 [D1.1]", source)
    assert "为 1" in r.answer
    wrong = await show("长操作建议乘数为 2 [D1.1]", source)
    assert not wrong.citations


async def test_narrowed_pair_still_has_both_witnesses():
    src = "The default location takes the value stored in the configuration file.\n\nUsed when no path is given."
    r = await show("默认目录取配置值，仅用于未给路径时 [D1.1][D1.2]", src)
    assert "默认目录取配置值，用于" in r.answer
    assert r.citations[0]["supporting_quotes"][0]["quote"] == src


async def test_prior_list_marker_in_two_step_translation():
    title = "Lookup parameters ¶\n\nThe algorithm examines these records (in order):\n\n"
    body = "The user configuration.\n\nThe system configuration."
    r = await show("先取用户配置，再取系统配置 [D1.2]", title + body)
    assert r.citations[0]["supporting_quotes"][0]["quote"] == title + body


async def test_column_from_prior_paragraph_needs_its_exact_coordinates():
    source = ("dbid oid OID of the database in use\n"
              "location name Name of the office this application is connected to\n\n"
              "login name Name of the user logged in\napp_name text Name of the application")
    r = await show("字段为 location、login、app_name [D1.2]", source)
    assert "".join(s["quote"] for s in r.citations[0]["supporting_quotes"]) == source


@pytest.mark.parametrize("claim,quote,want", [
    ("先按任务配置取值，仅用于未指定键的情况", "Used when no custom key is specified.", "用于未指定"),
    ("READY 表示就绪，准备完的项目一律为 READY", "READY means ready.", "READY 表示就绪"),
    ("归档仅一条失败记录", 'The status is failed.', ""),
    ("该选项只影响返回值", "Store return values or not.", ""),
    ("乘数建议为 1，短任务可试其他值", "Set the multiplier value to be one : default.", "为 1"),
    ("乘数建议为 1，短任务可试其他值", "Set the multiplier value to be one hundred.", ""),
    ("用 queue 和 routing_key 都可覆盖路由", "Override using the routing_key argument.\n\nf(queue='a')", ""),
    ("传输记录有最后一帧的时刻", '"forwarded_at": "20', ""),
])
async def test_unsupported_qualifiers_are_not_published(claim, quote, want):
    r = await show(claim + " [D1.1]", quote)
    if want:
        assert want in r.answer and "一律" not in r.answer and "仅用于" not in r.answer
    else:
        assert not r.citations


async def test_latency_check_is_about_sampling_not_new_claims():
    r = await show("核对统计窗口内的原始记录 [CHECK]", "Example.", question="如何衡量接口尾延迟？")
    assert "样本量" in r.answer and "超时" in r.answer and not r.citations
    assert "样本量" not in (await show("核对统计窗口内的原始记录 [CHECK]", "Example.")).answer


async def test_dont_use_one_applications_run_as_the_count_of_backups():
    r = await show("归档运行状态为 failed [D1.1]", '{"status": "failed", "created_at": "t"}',
                   question="怎样检查备份是否可以还原？")
    assert not r.citations


async def test_backup_dependency_from_explicit_prerequisite_in_selected_manual():
    text = ("A full backup copies files. An incremental backup cannot be used directly; instead, "
            "pg_combinebackup must first be used to combine it with the previous backups upon which it depends.")
    r = await show("全量备份复制文件 [D1.1]", text, question="备份使用时有什么限制？")
    assert "pg_combinebackup" in r.answer and "增量" in r.answer
    r = await show("全量备份复制文件 [D1.1]", text.replace("must first", "need not"),
                   question="备份使用时有什么限制？")
    assert "pg_combinebackup" not in r.answer


@pytest.mark.parametrize("state", ["true", "false"])
async def test_transport_flags_are_read_from_one_record(state):
    source = '{"upstream_requests":1, "stop_observed":true, "stop_forwarded":' + state + ', "tcp_aborted":true}'
    r = await show("上游请求 1 次 [D1.1]", source, question="生成流中断时如何核对终止帧？")
    assert ("未转发" if state == "false" else "已转发") in r.answer
    assert "上游" in r.answer and "已完成" not in r.answer


def test_distinct_search_for_platform_constraints():
    from techresearch.support import source_queries

    q = ["Celery routing", "queue", "worker", "d"]
    state = dict(question="队列路由受哪些传输限制？", observations=[{"kind": "retrieval", "hits": []}] * 3,
                 tool_calls=3, steps=4, max_tool_calls=20, max_steps=12, grounded_format="support-grounded-v12")
    assert "non-AMQP" in source_queries.action(state, q).query
    assert source_queries.action({**state, "grounded_format":"support-grounded-v11"}, q).query == "d"
