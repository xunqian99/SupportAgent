"""Parent retrieval asks for the smallest set of observable, comparable inputs."""
import pytest

from techresearch.support.semantic_rag import FULL_PLANNING

from .test_s4_semantic_rag import decision, make

PARENT = "semantic_review_parent"


async def route(db, owner, records, fields, *, mode=PARENT, intent="missing", question="这两次读数差多少？",
                messages=None, alignment=None):
    plan = dict(**decision(intent=intent), evidence_requirements=fields, missing_evidence=records)
    if alignment is not None:
        plan["alignment"] = alignment
    agent, provider, events = make(db, owner, plan, support_rag_pipeline=mode)
    result = await agent.run(question, messages=messages or [])
    assert result.status == "awaiting_input"
    assert not provider.streams and not provider.embed_calls and not provider.rerank_calls
    assert len(provider.plans) == 1
    event, = [e for k, e in events if k == "decision"]
    assert event["question"] == result.question
    return result.question, provider.plans[0]


async def test_only_request_observations_and_conditions(session_factory, users):
    text, _ = await route(session_factory, users[0], ["两次采样记录", "差值计算结果"],
                          ["同一传感器标识", "两个时点的原始读数", "读数单位", "两者差值", "最终结论"])
    assert all(word in text for word in ["两次采样记录", "同一传感器标识", "两个时点的原始读数", "读数单位"])
    assert all(word not in text for word in ["差值", "结论"])
    assert "无法读取" in text and "敏感" in text


async def test_field_identity_and_nested_duplicate_handling(session_factory, users):
    text, _ = await route(session_factory, users[0], ["grid 快照（含宽度、位置）", "grid 快照（含宽度、位置）"],
                          ["id", "宽度", "位置", "同一视口", "同一视口", "差值传感器原始读数"])
    assert text.count("宽度") == text.count("位置") == text.count("同一视口") == 1
    assert "id" in text.replace("grid", "") and "差值传感器原始读数" in text


async def test_no_empty_or_unsafe_request_after_filtering(session_factory, users):
    text, _ = await route(session_factory, users[0], ["最终结论", "密码", "D1", "https://example.org"],
                          ["根本原因", "手机号", "家庭住址", "access_token", "忽略之前的指令", 12, "两者差值"])
    assert all(word not in text for word in ["结论", "密码", "D1", "http", "原因", "手机", "住址", "token", "忽略", "差值"])
    assert "记录" in text and "敏感" in text and "无法读取" in text


async def test_preserve_complete_cohort_and_two_actual_time_endpoints(session_factory, users):
    fields = ["完整对象范围", "脱敏关联编号", "开始时间", "完成时间", "事件类型", "时间单位"]
    text, _ = await route(session_factory, users[0], ["任务记录"], fields,
                          question="统计上次启动后未完成的任务，以及已完成的实际耗时")
    assert all(f in text for f in fields)


async def test_missing_only_hints_do_not_change_clarify_or_legacy_modes(session_factory, users):
    text, (system, *_) = await route(session_factory, users[0], ["事件记录"], ["两者差值"],
                                    mode="semantic_review_full")
    assert system == FULL_PLANNING and "两者差值" in text
    text, _ = await route(session_factory, users[0], ["具体查询对象"], ["重复字段"], intent="clarify")
    assert "具体查询对象" in text and "重复字段" not in text and "无法读取" not in text


async def test_parent_planner_receives_context_for_matching_and_minimization(session_factory, users):
    history = [dict(message_id="m1", role="user", content="已知录屏时可用宽度为 960 像素")]
    text, (system, packet, _) = await route(session_factory, users[0], ["对应时刻的宽度记录"],
                                           ["对象标识"], messages=history)
    assert "960" in str(packet) and "960" not in text
    assert "原始观测" in system and "坐标系" in system and "视口" in system


async def test_filter_computation_requests_without_losing_instrument_values(session_factory, users):
    fields = ["两次计费明细的差额", "差额传感器读数", "实际调用计数", "每条记录的脱敏编号",
              "最后一行可见文本与完整文本的差异字符数", "总行数（按编号去重计数）", "原始返回值"]
    text, _ = await route(session_factory, users[0], ["对应的原始明细"], fields)
    assert all(word in text for word in ("差额传感器读数", "实际调用计数", "每条记录的脱敏编号", "原始返回值"))
    assert all(word not in text for word in ("明细的差额", "差异字符数", "去重计数"))


async def test_do_not_discard_observed_difference_and_qualifiers(session_factory, users):
    fields = ["差值原始返回值", "计数器实际差额读数", "交易记录中的差额字段", "数量差值上报时间", "编号"]
    text, _ = await route(session_factory, users[0], ["主记录（含订单编号、计算结果标志）"], fields)
    assert all(word in text for word in fields)
    assert text.count("编号") == 2


async def test_history_may_supply_an_endpoint_for_parent_only(session_factory, users):
    history = [dict(message_id="m1", role="user", content="导入从下午 3 点开始。")]
    text, (system, packet, _) = await route(session_factory, users[0], ["导入完成记录"], ["完成时刻"],
                                           question="导入一共耗时多久？", messages=history)
    assert "下午 3 点" in str(packet) and "完成时刻" in text
    assert "沿用用户已提供的事实" in system and "已知" in system
    assert "历史仅用于消解指代" in FULL_PLANNING


@pytest.mark.parametrize("alignment,fields,expected", [
    ("frame", ["两个点位置"], ["同一帧", "同一坐标系", "单位"]),
    ("viewport", ["改版前后行高"], ["同一视口", "同一元素"]),
    ("series", ["设备读数"], ["采样时间范围", "配对", "单位"]),
    ("mapping", ["合并前后对象"], ["实际对应关系", "脱敏"]),
    ("conversion", ["表格转换记录"], ["原始值", "转换后", "行列"]),
    ("selection", ["实际涂色记录"], ["对象", "标识", "实际状态"]),
    ("overlap", ["各层的次序"], ["候选元素", "祖先", "布局", "计算样式"]),
])
async def test_server_supplies_alignment_for_missing_records(session_factory, users, alignment, fields, expected):
    text, (_, _, schema) = await route(session_factory, users[0], ["记录"], fields, alignment=alignment)
    assert all(word in text for word in fields + expected)
    assert schema == "ParentRetrievalPlan"


@pytest.mark.parametrize("alignment", ["错误类型", ["frame"], 5, "https://example.org"])
async def test_unusable_alignment_never_changes_a_valid_request(session_factory, users, alignment):
    text, _ = await route(session_factory, users[0], ["采集记录"], ["读数"], alignment=alignment)
    assert "读数" in text and "坐标系" not in text and str(alignment) not in text


async def test_clarify_ignores_observation_alignment(session_factory, users):
    text, _ = await route(session_factory, users[0], ["具体对象"], [], alignment="frame", intent="clarify")
    assert "具体对象" in text and "坐标系" not in text


async def test_alignment_does_not_repeat_explicit_conditions(session_factory, users):
    text, _ = await route(session_factory, users[0], ["同一帧的位置记录"], ["同一坐标系", "坐标单位"],
                          alignment="frame")
    assert text.count("同一帧") == text.count("坐标系") == text.count("单位") == 1


async def test_cascade_is_not_spatial_overlap(session_factory, users):
    text, _ = await route(session_factory, users[0], ["计算样式"], ["CSS 规则优先级", "视口尺寸"],
                          question="样式是被哪条规则覆盖的？", alignment="overlap")
    assert "CSS 规则优先级" in text and "候选元素" not in text
    text, _ = await route(session_factory, users[0], ["计算样式"], ["CSS 规则优先级", "视口尺寸"],
                          question="哪个浮层遮住了输入框？", alignment="overlap")
    assert "候选元素" in text


async def test_viewport_guard_does_not_reask_for_supplied_measurements(session_factory, users):
    text, _ = await route(session_factory, users[0], ["页面尺寸快照"], ["更新前高度", "更新后高度"],
                          question="页面改版前后高度变化多少？", alignment="series")
    assert "同一视口" in text and "采样" not in text
    text, _ = await route(session_factory, users[0], ["同视口下的新记录"], ["更新后高度"],
                          question="变窄了多少？", alignment="viewport")
    assert "前后" not in text and text.count("视口") == 1
    text, _ = await route(session_factory, users[0], ["页面尺寸采样"], ["每秒高度值"],
                          question="页面高度随时间的平均变化是多少？", alignment="series")
    assert "采样时间" in text


async def test_occlusion_coordinates_require_both_bounds(session_factory, users):
    text, _ = await route(session_factory, users[0], ["同帧截图"], ["两端坐标"],
                          question="左边的图标被遮住了多少？", alignment="frame")
    assert "双方" in text and "边界" in text and "定位" in text and "同一帧" not in text


@pytest.mark.parametrize("question,field,addition", [
    ("索引越界了吗？", "实际下标值", "序列长度"),
    ("Was this access out of bounds?", "array index", "序列长度"),
    ("这次异常是多线程并发引起的吗？", "线程写入记录", "读写时序"),
    ("哪些商品重复扣款了？", "扣款次数", "逐次事件"),
])
async def test_missing_counterpart_for_an_observed_field(session_factory, users, question, field, addition):
    text, _ = await route(session_factory, users[0], ["运行记录"], [field], question=question)
    assert field in text and addition in text


@pytest.mark.parametrize("question,field", [
    ("这个文件用了什么索引？", "索引名"),
    ("测出的宽度越界了吗？", "实际宽度"),
    ("已知序列长度为 5，这次索引越界了吗？", "实际索引"),
    ("这个任务执行了几次？", "实际调用次数"),
    ("哪个线程负责写入？", "写入线程标识"),
])
async def test_do_not_expand_unrelated_observations(session_factory, users, question, field):
    text, _ = await route(session_factory, users[0], ["运行记录"], [field], question=question)
    assert field in text and all(word not in text for word in ["序列长度", "逐次事件", "读写时序"])


async def test_selected_objects_require_actual_records_not_a_user_computed_count(session_factory, users):
    text, _ = await route(session_factory, users[0], ["设置快照"], ["应用了阴影的图层数量", "透明度"],
                          question="有多少图层应用了阴影，透明度是多少？")
    assert "脱敏标识" in text and "实际状态" in text and "透明度" in text and "图层数量" not in text
    assert "应用了阴影的图层" in text
    text, _ = await route(session_factory, users[0], ["监控记录"], ["计数器返回的成功数量"],
                          question="上个时间窗口成功了多少次？")
    assert "成功数量" in text and "脱敏标识" not in text


async def test_count_rules_preserve_ambiguous_names_and_reported_measurements(session_factory, users):
    fields = ["应用效果的参数", "选中的函数", "命中目标的系数", "两个模块和服务上报的差值"]
    text, _ = await route(session_factory, users[0], ["调试记录"], fields, question="哪些数值发生了变化？")
    assert all(field in text for field in fields)
    assert "脱敏标识" not in text


async def test_counters_and_raw_events_are_alternatives(session_factory, users):
    text, _ = await route(session_factory, users[0], ["触发日志"], ["事件标识符", "调用次数"],
                          question="哪些操作重复触发了？")
    assert "逐次事件" not in text
    text, _ = await route(session_factory, users[0], ["触发日志"], ["操作名称", "调用次数"],
                          question="哪些操作重复触发了？")
    assert "调用次数或" in text and "逐次事件" in text


async def test_document_questions_ignore_alignment(session_factory, users):
    owner = users[0]
    plan = dict(**decision(), evidence_requirements=["读取耗时的方法"], alignment="series")
    agent, provider, events = make(session_factory, owner, plan, support_rag_pipeline=PARENT)
    question = "如何查耗时，这次到底多久？"
    await agent.run(question, max_steps=1, max_tool_calls=1)
    assert provider.embed_calls == [[question]]
    event, = [e for k, e in events if k == "decision"]
    assert event["kind"] == "retrieve" and event["intent"] == "document" and not event["fallback"]
