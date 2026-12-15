"""The same binding rules apply across different manual styles and task stages."""

import pytest

from .test_s4_claim_binding import show
from .test_s4_complete_evidence import renderer, sample


@pytest.mark.parametrize("intro", ["Sent if", "Sent when", "Emitted when", "Published after"])
async def test_signature_bound_to_description(intro):
    header = "item-saved ¶\n\nsignature : item-saved(identifier, queue, argument, runtime, source)\n\n"
    source = header + intro + " the item was successfully saved."
    r = await show("item-saved 在保存成功后发送 [D1.2]", source)
    assert "item-saved" in r.answer
    assert r.citations[0]["supporting_quotes"][0]["quote"] == source
    wrong = await show("item-deleted 在保存成功后发送 [D1.2]", source)
    assert not wrong.citations


async def test_preceding_list_caption_can_verify_an_ordered_pair():
    intro = "Client Parameters ¶\n\nThe arguments are evaluated as follows (in order):\n\n"
    first = "The method on the request object, defined by request_method in the call.\n\n"
    last = "The global setting, fallback_method."
    r = await show(
        "依次采用 request_method 和 fallback_method [D1.2][D1.3]", intro + first + last
    )
    assert len(r.citations) == 1
    assert "".join(s["quote"] for s in r.citations[0]["supporting_quotes"]) == intro + first + last


@pytest.mark.parametrize("claim,valid", [
    ("核对是否自动补建的开关状态", True),
    ("核对自动创建缺失队列的开关是否生效", True),
    ("核对配置重启后的加载记录", True),
    ("核对引用的缺口说明与补充材料", True),
    ("核对这个开关已启用且自动补建成功", False),
    ("核对启动配置并重启后查看运行状态", False),
    ("核对新服务只影响部署之后的流量", False),
    ("核对设置说明了故障原因", False),
])
async def test_checklist_has_no_new_claim_or_operation(claim, valid):
    r = await show(claim + " [CHECK]", "Some documents have settings.")
    assert (claim in r.answer) == valid


@pytest.mark.parametrize("value,expected", [
    ("2024年8月3日12时01分15秒", True),
    ("2024年8月4日12时01分15秒", False),
    ("2024年8月3日12时01分11秒", False),
])
async def test_archive_clock_checks_the_date_as_well(value, expected):
    r = await show(f"归档保存于{value} [D1.1]", 'Saved on "2024-08-03T12:01:15.028901Z"')
    assert (value in r.answer) == expected


async def test_unrelated_compatibility_must_not_suppress_the_documented_mechanism():
    quote = "broker support: redis, amqp\n\nCommands use a broadcast channel."
    r = await show("控制面仅支持 amqp、redis 两种代理，命令使用广播通道 [D1.1]", quote)
    assert "命令使用广播通道" in r.answer and "仅支持" not in r.answer


async def test_unrelated_deployment_state_cannot_define_archive_completion():
    r = await show(
        "completed 是业务表里已保存结果的终态 [D1.1]",
        "completed | 已保存业务结果。failed | 失败终态。pending | 等待发布。",
        question="生成流中断时，草稿和终止帧如何关联？",
    )
    assert not r.citations


def test_stage_contradiction_does_not_suppress_a_valid_duration_question():
    r = renderer(sample("get_recent_logs"), claims=True)
    r.samples.event_names.add("task.started")
    assert not r._accept("无法判断该任务当时是排队等待还是已在执行 [LIMIT]")
    assert r._accept("无法判断该任务此前的排队等待时长 [LIMIT]")


async def test_source_qualifier_can_be_recovered_but_an_arbitrary_number_cannot():
    quote = "Flushes happen at intervals of 3 seconds unless altered while building the server."
    right = await show("刷新间隔为 3 秒 [D1.1]", quote)
    assert "3 秒" in right.answer and "构建" in right.answer
    wrong = await show("刷新间隔为 6 秒 [D1.1]", quote)
    assert not wrong.citations


async def test_document_record_with_scope_is_not_allowed_to_register_a_handler():
    quote = "def show(event):\n    item = state.tasks.get(event['uuid'])\n    print(item)"
    r = await show("接收器可注册处理器并取出任务 [D1.1]", quote)
    assert not r.citations


async def test_call_site_keeps_timeout_names_without_assigning_example_values():
    source = "The task has a time limit.\n\nresponse = requests.get(URL, timeout=(connect_timeout, read_timeout))"
    r = await show("任务有时间限制 [D1.1]", source, question="HTTP 请求的超时怎么设置？")
    assert "requests.get" in r.answer and "read_timeout" in r.answer
    assert "示例" in r.answer and "URL" not in r.answer


@pytest.mark.parametrize("other_version", [True, False])
async def test_fields_in_a_different_chunk_require_an_exact_source_version(other_version):
    from copy import deepcopy

    from .test_s4_quality_mode import quality, with_catalog

    engine, _ = quality(["视图给出进程信息 [D1.1]", "END"])
    with_catalog(engine)
    hits = engine.retrieval.hits["manual"]
    source = "View of process information."
    fields = "db_name name Name of the connected database\nlogin name Name of the user logged in"
    for i, quote in enumerate((source, fields)):
        hit = deepcopy(hits[0])
        hit.update(text=quote)
        hit["citation"].update(quote=quote, chunk_id=f"hit{i}", end=51 + len(quote))
        if i and other_version:
            hit["citation"]["source_version_id"] = "other"
        hits[i:i+1] = [hit]
    result = await engine.run("如何选择监控视图字段？")
    assert ("db_name" in result.answer) is not other_version
    if not other_version:
        assert result.citations[-1]["supporting_quotes"][0]["quote"] == fields


async def test_expiration_in_one_section_cannot_define_another():
    r = await show("expires 可以用发布后的秒数表示 [D1.1]", "An expired job is marked as revoked.")
    assert not r.citations


@pytest.mark.parametrize("topic,needed", [
    ("连接池与连接槽的容量规划", ("每个应用实例", "实例数")),
    ("文档和采样不一致", ("预期", "实际")),
    ("队列名与路由", ("开关", "绑定")),
])
def test_manual_guidance_covers_operational_scope(topic, needed):
    from techresearch.support import manual_terms

    hint = manual_terms.review_focus(topic + " private-value")
    assert all(word in hint for word in needed)
    assert "private-value" not in hint


@pytest.mark.parametrize("text", [
    "核对开关已开启并重启后查看配置记录",
    "核对任务设置只影响运行前的记录",
    "核对配置重启后配置已加载",
])
async def test_no_claim_from_a_completed_operation(text):
    r = await show(text + " [CHECK]", "The documentation describes this parameter.")
    assert text not in r.answer


async def test_preserve_independent_part_of_a_failed_check():
    r = await show("核对客户端与服务端的目标端口是否对应，并确认重启后已加载 [CHECK]", "Settings.")
    assert "目标端口" in r.answer and "已加载" not in r.answer
