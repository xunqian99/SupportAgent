"""Each visible assertion needs its own delivered evidence, including its qualifiers."""

from copy import deepcopy

import pytest

from .test_s4_complete_evidence import renderer, sample
from .test_s4_grounded_answer import deltas
from .test_s4_quality_mode import quality, with_catalog


async def show(line, *quotes, question="手册怎么说明这项功能？"):
    agent, events = quality([line, "END"])
    with_catalog(agent)
    hits = agent.retrieval.hits["manual"]
    for n, text in enumerate(quotes):
        hit = deepcopy(hits[0])
        hit.update(text=text)
        hit["citation"].update(quote=text, chunk_id=f"part{n}", end=51 + len(text))
        hits[n:n+1] = [hit]
    result = await agent.run(question)
    assert result.answer == deltas(events)
    return result


@pytest.mark.parametrize("kind", ["priority", "event"])
async def test_explicit_lead_in_is_part_of_quote(kind):
    if kind == "priority":
        title = "Destination selection ¶\n\nThe following values are used (in order):\n\n"
        body = "The overrides from dispatch_options.\n\nThe defaults in the profile."
        claim = "按顺序先使用 dispatch_options，再使用配置文件的默认值"
    else:
        title = "job-created ¶\n\nsignature : job-created(uuid, origin, session, timestamp, source)\n\n"
        body = "Sent when a job is created."
        claim = "job-created 在创建时发送"
    result = await show(claim + " [D1.2]", title + body)
    assert claim in result.answer
    quotes = result.citations[0]["supporting_quotes"]
    assert "".join(s["quote"] for s in quotes) == title + body


@pytest.mark.parametrize("name", ["job-dropped", "job-resumed"])
async def test_event_name_cannot_be_borrowed_from_another_heading(name):
    title = "job-created ¶\n\nsignature : job-created(uuid, origin, session, timestamp, source)\n\n"
    result = await show(name + " 在创建时发送 [D1.2]", title + "Sent when a job is created.")
    assert name not in result.answer and not result.citations


@pytest.mark.parametrize("claim,source,retained", [
    ("该倍数建议为 1", "You want the multiplier value to be one.", True),
    ("该倍数建议为 1", "You want the multiplier value to be one hundred.", False),
    ("该倍数应为 1", "You want the multiplier value to be one hundred.", False),
    ("每天 7 点半运行", "The task runs daily at 7am.", False),
    ("每天 7 点运行", "The task runs daily at 7am.", True),
    ("每天下午 7 点运行", "The task runs daily at 7am.", False),
    ("每天 7 点运行", "The task runs daily at 8am.", False),
    ("每天 7 点运行", "The task runs daily at 7:45am.", False),
    ("每天 7 点运行，重试 7 次", "The task runs daily at 7am.", False),
    ("该池支持 prefork，可用 --cap 设置", "Use the --cap option.", False),
    ("该池支持 prefork，可用 --cap 设置", "pool support: prefork\nUse the --cap option.", True),
])
async def test_qualifiers_need_matching_evidence(claim, source, retained):
    result = await show(claim + " [D1.1]", source)
    assert (claim in result.answer) == retained


async def test_both_halves_of_comparison_have_their_own_witness():
    left = "read_limit 约束读取时间"
    right = "write_limit 约束写入时间"
    result = await show(
        f"{left}，而{right} [D1.1][D2.1]",
        "read_limit limits time spent reading.", "write_limit limits time spent writing.",
    )
    assert left + " [D1]" in result.answer and right + " [D2]" in result.answer
    assert len(result.citations) == 2


@pytest.mark.parametrize("claim", [
    "read_limit 取 50，而 write_limit 取 25",
    "若 read_limit 未配置，而 write_limit 始终生效",
    "read_limit 取 25，除非 write_limit 取 50",
    "read_limit 取 25，而 write_limit 取 999",
])
async def test_comparison_must_not_mix_values_or_drop_conditions(claim):
    result = await show(claim + " [D1.1][D2.1]", "read_limit = 25", "write_limit = 50")
    assert not result.citations


def test_confirmed_probe_phases_do_not_refute_missing_business_causality():
    row = sample("get_recent_logs")
    r = renderer(row, claims=True)
    assert r._accept("O1")
    assert not r._accept("无法判定探针的两次超时分别发生在建立连接还是命令读取阶段 [LIMIT]")
    both = "无法判断探针发生在读取还是连接阶段，也不能据此确认因果关系 [LIMIT]"
    assert r._accept(both).strip() == "不能据此确认因果关系。"
    assert r._accept("无法判定两次探针超时与业务写入失败之间的因果关系 [LIMIT]")
    row["result"]["logs"].pop()
    only_one = renderer(row, claims=True)
    assert only_one._accept("O1")
    assert only_one._accept("无法判定探针的两次超时分别发生在建立连接还是命令读取阶段 [LIMIT]")


async def test_keep_named_default_when_heading_and_user_match():
    result = await show(
        "默认不启用该功能 [D1.1]", "send_receipts ¶\n\nDefault: Disabled.",
        question="send_receipts 默认开着吗？",
    )
    assert "send_receipts" in result.answer and len(result.citations) == 1


async def test_event_guard_keeps_positive_condition_but_not_exclusivity():
    title = "job-ended ¶\n\nsignature : job-ended(uuid, origin, session, timestamp, source)\n\n"
    result = await show(
        "job-ended 仅在 report_events 开启时发送 [D1.2]",
        title + "Sent when the report_events setting is enabled.",
    )
    assert "report_events 开启时发送" in result.answer and "仅在" not in result.answer


async def test_independently_bounded_list_does_not_hide_main_fact():
    result = await show(
        "控制信号可以经广播队列发出，broker 仅支持 redis [D1.1]",
        "broker support : redis\n\nControl signals can be sent via a broadcast queue.",
    )
    assert "广播队列发出" in result.answer and "仅支持" not in result.answer


@pytest.mark.parametrize("setting,expected", [
    ("service_default_timeout", True),
    ("service_default_method", False),
    ("user_default_token", False),
])
async def test_link_explicit_call_option_to_default_name_but_never_an_example_value(setting, expected):
    text = f"Client example ¶\n\napp.conf.{setting} = 'example-private-value'\n\n"
    text += "The timeout option applies to requests."
    result = await show("请求可指定 timeout 选项 [D1.2]", text, question="调用时 timeout 和默认值的关系？")
    assert (setting in result.answer) is expected
    assert "example-private-value" not in result.answer
    if expected:
        assert any(setting in s["quote"] for s in result.citations[0]["supporting_quotes"])


async def test_no_invented_requirement_from_unrelated_mandate():
    result = await show(
        "客户端须删除任务 [D1.1]",
        "Make sure you check your credentials. The client connects on demand.",
    )
    assert "删除" not in result.answer


def test_earlier_protocol_does_not_change_existing_output():
    row = sample("get_recent_logs")
    previous = renderer(row)
    assert previous._accept("O1")
    assert previous._accept("无法判定探针的两次超时分别发生在建立连接还是命令读取阶段 [LIMIT]")
