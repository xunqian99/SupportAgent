"""Check scope, negation, and named parameters at publication, independent of prompts."""

import pytest

from .test_s4_quality_mode import quality, with_catalog


@pytest.mark.parametrize("line,allowed", [
    ("无法判断订单记录已经彻底丢失 [LIMIT]", True),
    ("不能确认所在分区的备份已经损坏 [LIMIT]", True),
    ("无法确认执行已经完成，所以可以重试 [LIMIT]", False),
    ("无法确认状态，记录已经全部丢失 [LIMIT]", False),
    ("核对是否存在独立日志，其中操作人和变更时点是否完整 [CHECK]", True),
    ("核对部署记录，其中变更已经生效 [CHECK]", False),
    ("核对当前查询开关的实际生效值与连接来源 [CHECK]", True),
    ("核对当前系统实际正常 [CHECK]", False),
    ("核对当前告警开关的实际生效值为开启 [CHECK]", False),
])
async def test_read_only_requests_and_uncertainty(line, allowed):
    agent, _ = quality([line, "END"])
    with_catalog(agent)
    result = await agent.run("如何确认原始状态？")
    assert (line.split(" [")[0] in result.answer) is allowed


@pytest.mark.parametrize("line,source,allowed", [
    ("在备用节点上该参数需要调整", "On a replica, set this parameter to the same value.", False),
    ("该参数在启动时设定", "A specific example about this parameter.", False),
    ("listen_addresses 控制接口，该参数在启动时设置",
     "listen_addresses controls the interfaces. This parameter can only be set at server start.", True),
    ("port 设定端口，该参数在启动时设置",
     "port ( integer ) # The TCP port. This parameter can only be set at server start.", True),
    ("port 设定端口，该参数在启动时设置",
     "integer ) # The TCP port. This parameter can only be set at server start.", True),
    ("该参数需要在主备间核对",
     "This parameter should be the same. reserved_limit ( integer ) next heading.", False),
    ("在 replica 上该参数需要核对", "On a replica, set this parameter to the same value.", False),
    ("timeout_max 只能在启动时设定", "timeout_max can only be set at startup.", True),
    ("乘数取 1", "Set the multiplier value to one.", True),
    ("乘数取 1", "One possible setting is a multiplier of twenty.", False),
    ("每次保留 1 个项目", "Reserve one item on each call.", True),
])
async def test_heading_or_count_must_be_explicit(line, source, allowed):
    agent, _ = quality([line + " [D1.1]", "END"])
    with_catalog(agent)
    hit = agent.retrieval.hits["manual"][0]
    hit.update(text=source)
    hit["citation"].update(quote=source, end=51 + len(source))
    result = await agent.run("这些选项分别控制哪些方面？")
    assert (line in result.answer) is allowed


def test_only_use_same_task_start_as_stage_evidence():
    from techresearch.support.manual_terms import ambiguous_stage

    statement = "无法确认活跃状态属于排队还是执行"
    assert not ambiguous_stage(statement, {"task.accepted"})
    assert ambiguous_stage(statement, {"task.started"})
    assert not ambiguous_stage("无法判断此前的排队时长", {"task.started"})
