"""Only the delivered passage may support a number, field, time or keyword argument."""

import pytest

from .test_s4_quality_mode import quality, with_catalog


@pytest.mark.parametrize("line,source,valid", [
    ("该乘数应为 1", "You want the multiplier value to be one.", True),
    ("该乘数应为 1", "One example uses a multiplier of ten.", False),
    ("视图报告当前活动，可用于核对实际会话", "View of current activity of the session.", True),
    ("归档保存于09时11分02秒001005微秒", 'Saved at "2024-05-01T09:11:02.001005+00:00"', True),
    ("归档保存于09时11分02秒001003微秒", 'Saved at "2024-05-01T09:11:02.001005+00:00"', False),
    ("软限制以秒计，超时抛出异常", "Raises an exception when exceeded.", False),
    ("限制以秒计", "The timeout, in seconds.", True),
    ("执行期间默认重试", "By default the task will retry.", True),
    ("统计值滞后于实际活动", "The activity is always up to date.", False),
])
async def test_measures_and_translations(line, source, valid):
    engine, _ = quality([line + " [D1.1]", "END"])
    with_catalog(engine)
    hit = engine.retrieval.hits["manual"][0]
    hit.update(text=source)
    hit["citation"].update(quote=source, end=51 + len(source))
    result = await engine.run("如何阅读该记录？")
    assert (line in result.answer) == valid


@pytest.mark.parametrize("line,valid", [
    ("核对客户端地址和改动后是否已重启生效", True),
    ("核对客户端设定并重启生效", False),
    ("核对服务是否已重启，随后删除记录", False),
    ("核对是否开启自动创建队列开关", True),
    ("核对是否开启自动创建队列开关，功能已启用", False),
])
async def test_read_only_configuration_checks(line, valid):
    agent, _ = quality([line + " [CHECK]", "END"])
    with_catalog(agent)
    result = await agent.run("如何核对配置？")
    assert (line in result.answer) == valid


async def test_two_consecutive_passages_with_update_time_not_parameter_override():
    line = "归档修订号为 37，更新于 10:11:12"
    agent, _ = quality([line + " [D1.1][D1.2]", "END"])
    with_catalog(agent)
    hit = agent.retrieval.hits["manual"][0]
    text = 'The revision is 37. ' + "n " * 134 + '\n\n"updated_at": "2025-04-03T10:11:12.123000Z"'
    hit.update(text=text)
    hit["citation"].update(quote=text, end=51 + len(text))
    result = await agent.run("归档中修改的时间？")
    assert line in result.answer
    assert result.citations[0]["supporting_quotes"][0]["quote"] == text


@pytest.mark.parametrize("source,expected", [
    ("There is a region option:\n\nclient.submit(region='west')", True),
    ("The region option. client.submit(region='west')", True),
    ("The region option. client.submit(other='west')", False),
    ("The region option. client.submit(region=secret_key)", False),
    ("The region option. client.submit(region='https://example.org/')", False),
])
async def test_keyword_argument_from_selected_manual(source, expected):
    agent, _ = quality(["调用时可用 region 选项 [D1.1]", "END"])
    with_catalog(agent)
    hit = agent.retrieval.hits["manual"][0]
    hit.update(text=source)
    hit["citation"].update(quote=source, end=51 + len(source))
    result = await agent.run("调用时怎样传入 region 参数？")
    assert ("submit" in result.answer) is expected
    assert "west" not in result.answer
    if expected:
        assert "client.submit(" in result.citations[0]["supporting_quotes"][-1]["quote"]


@pytest.mark.parametrize("quote,valid", [
    ("task = state.tasks.get(event['uuid'])", True),
    ("print(task.name, task.uuid, task.info())", False),
])
async def test_print_is_not_a_lookup(quote, valid):
    line = "按任务标识从状态中取出任务"
    agent, _ = quality([line + " [D1.1]", "END"])
    with_catalog(agent)
    hit = agent.retrieval.hits["manual"][0]
    hit.update(text=quote)
    hit["citation"].update(quote=quote, end=51 + len(quote))
    assert (line in (await agent.run("怎样查状态？")).answer) is valid


def test_timeout_planning_is_scoped():
    from techresearch.support import evidence_brief

    state = dict(question="如何区分建连和读取阶段的超时？", observations=[],
                 confirmed_context={"environment_id": "lab", "time_range": {"since": "s", "until": "t"}})
    tools = {"get_recent_logs"}
    assert evidence_brief.stage_hint(state, tools)
    assert not evidence_brief.stage_hint(state, set())
    assert not evidence_brief.stage_hint({**state, "confirmed_context": {}}, tools)
    assert not evidence_brief.stage_hint({**state, "question": "只查执行日志的超时阶段"}, tools)
    state["observations"] = [{"tool_name": "get_recent_logs", "arguments": {"service_id": "worker"}}]
    assert "接口" in evidence_brief.stage_hint(state, tools)
    state["observations"].append({"tool_name": "get_recent_logs", "arguments": {"service_id": "api"}})
    assert not evidence_brief.stage_hint(state, tools)


def test_column_definitions_need_explicit_names_types_and_descriptions():
    from techresearch.support import manual_terms

    text = "db_name name Name of the database this backend is connected to\nlogin name Name of the user logged in"
    assert manual_terms.column_names(text) == ["db_name", "login"]
    assert not manual_terms.column_names("db_name = abc\nlogin administrator\n# login name Name of the user")
    assert not manual_terms.column_names("password text Name of the user")
