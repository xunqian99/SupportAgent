"""Match broad manual terminology without using it as a factual source."""

import asyncio
import json

import pytest

from techresearch.support import answer_scope, source_queries
from techresearch.support.graph import build_support_graph

from .test_s4_quality_mode import quality, with_catalog


@pytest.mark.parametrize("question,terms", [
    ("How can I subscribe to a different queue with a celery worker?", ("task_queues", "-Q")),
    ("如何设定消息路由？", ("routing_key", "exchange")),
    ("PG 应用池快满了，怎么做连接容量规划？", ("pg_stat_activity", "reserved_connections")),
    ("postgresql 活动会话的来源怎么检查", ("client_addr", "datname")),
    ("如何估计接口的尾延迟", ("样本量", "超时")),
    ("worker 接到停止信号会怎样", ("shutdown", "REMAP_SIGTERM")),
])
def test_search_and_evidence_review_have_shared_vocabulary(question, terms):
    from techresearch.support import manual_terms

    state = {"question": question, "grounded_format": "support-grounded-v9"}
    guide = manual_terms.guide(question)
    assert all(t in guide and t in source_queries.instructions(state) for t in terms)
    assert source_queries.instructions({**state, "grounded_format": "support-grounded-v7.1"}) == source_queries.SYSTEM


def test_glossary_uses_only_fixed_terms_and_no_fallback_product():
    from techresearch.support import manual_terms

    assert not manual_terms.guide("天气预报")
    assert "private-value" not in manual_terms.guide("worker 的队列名是 private-value")
    assert "pg_stat_activity" not in manual_terms.guide("Redis 连接数怎么查")


@pytest.mark.parametrize("text,allowed", [
    ("核对默认队列名与队列映射是否重合", True),
    ("核对缺失队列自动创建开关与路由键", True),
    ("核对自动声明的开关状态和实际订阅", True),
    ("核对默认队列名是测试环境的队列", False),
    ("核对自动创建开关已启用", False),
    ("核对代理会自动创建队列", False),
    ("核对服务已成功自动恢复", False),
])
def test_config_name_vs_claim(text, allowed):
    assert answer_scope.advice_in_scope(text, set(), coverage=True, configuration=True) is allowed


@pytest.mark.parametrize("statement,source,kept", [
    ("查询参数始终优先", "Redis(host='local', port=6379)", False),
    ("查询参数始终优先", "In the case of conflicting arguments, querystring arguments always win.", True),
    ("仅在使用 Redis 时可以指定", "If using Redis you can specify this option.", False),
    ("该功能仅在使用 Redis 时生效", "Only supported with Redis.", True),
    ("设置 0 表示永不过期", "0 means never expire (depending on backend specifications).", False),
    ("设置 0 表示永不过期，依后端而定", "0 means never expire (depending on backend specifications).", True),
    ("提要中的编号指向其他内容", "A public description of files.", False),
])
async def test_rejects_unqualified_unsupported_claims(statement, source, kept):
    agent, _ = quality([statement + " [D1.1]", "END"])
    with_catalog(agent)
    hit = agent.retrieval.hits["manual"][0]
    hit.update(text=source)
    hit["citation"].update(quote=source, end=51 + len(source))
    result = await agent.run("请解释该选项")
    assert (statement in result.answer) == kept


async def test_cancel_between_outline_and_compose_stops_output():
    agent, _ = quality(["END"])
    with_catalog(agent)
    agent.provider.config.support_decision_json_schema = True
    original = agent.provider.generate
    cancelled = asyncio.Event()

    async def generate(system, prompt, schema):
        if schema.__name__ == "EvidenceBrief":
            cancelled.set()
            return schema(facts=[], boundary="", checks=[])
        return await original(system, prompt, schema)

    agent.provider.generate = generate
    graph = build_support_graph(agent, cancel_event=cancelled)
    state = await graph.ainvoke({"question": "如何核实超时时间？"})
    assert state["stop_reason"] == "cancelled" and not agent.provider.composed


@pytest.mark.parametrize("bad", ["", "timestamp", "scope", "status", "shape", "duplicate", "topic"])
async def test_archived_probe_has_a_real_time_and_a_document_quote(bad):
    sample = "2025-02-01T10:20:30+00:00"
    value = {
        "kind": "tool", "tool_name": "check_database_connection",
        "environment_id": "lab", "arguments": {"environment_id": "lab"},
        "observed_at": sample, "observation_id": "private-identifier",
        "result": {"status": "ok", "reachable": True, "read_only": True, "observed_at": sample},
    }
    if bad == "timestamp":
        value["result"]["observed_at"] = "2024-01-02T10:20:30+00:00"
    if bad == "scope":
        value["arguments"]["environment_id"] = "wrong"
    if bad == "status":
        value["result"]["status"] = "error"
    if bad == "shape":
        value["result"] = []
    text = json.dumps(value, separators=(",", ":"))
    if bad == "duplicate":
        text = '{"kind": "wrong", ' + text[1:]
    agent, _ = quality(["无法确认此刻是否可用 [LIMIT]", "END"])
    with_catalog(agent)
    hit = agent.retrieval.hits["manual"][0]
    hit.update(text=text, title="归档数据库记录")
    hit["citation"].update(title="归档数据库记录", quote=text, end=51 + len(text))
    result = await agent.run("单次查询能判断什么？" if bad == "topic" else "历史数据库采样有何变化？")
    assert (sample in result.answer) == (not bad)
    if not bad:
        assert "归档" in result.answer and "private-identifier" not in result.answer
        assert result.citations[0]["supporting_quotes"][0]["quote"] == text


def test_diagnostic_guidance_respects_what_was_already_attempted():
    from techresearch.support.evidence_brief import missing_samples

    state = dict(question="任务消费很慢", observations=[{"tool_name": "get_queue_status"}],
                 provided_evidence={"recorded_http_response": {}}, confirmed_context={"environment_id": "one"})
    tools = {"get_queue_status", "get_worker_status"}
    hint = missing_samples(state, tools)
    assert "get_worker_status" in hint and "get_queue_status" not in hint and "get_recent_logs" not in hint
    assert not missing_samples({**state, "question": "只查队列"}, tools)
    assert not missing_samples({**state, "provided_evidence": None}, tools)
