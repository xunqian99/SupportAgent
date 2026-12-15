"""High-quality diagnosis must retain individual clocks and source identities."""

import json
from copy import deepcopy

import pytest

from techresearch.support.grounded_answer import GroundedAnswer

from .test_s4_grounded_answer import deltas
from .test_s4_quality_mode import quality, with_catalog

ENV = "qa"
BEFORE = "2026-01-05T01:01:01+00:00"
AFTER = "2026-01-05T01:04:01+00:00"
OBSERVED = "2026-01-05T01:04:04+00:00"
TARGET = "pending"


def sample(tool, stamp=OBSERVED, ref="obs"):
    row = {
        "environment_id": ENV,
        "kind": "tool",
        "tool_name": tool,
        "observation_id": ref,
        "observed_at": stamp,
        "arguments": {"environment_id": ENV},
        "result": {"status": "ok", "observed_at": stamp},
    }
    if tool == "get_queue_status":
        row["arguments"].update(queue_name=TARGET)
        row["result"].update(queue=TARGET, depth=4, reachable=True)
    elif tool == "get_recent_logs":
        row["arguments"].update(service_id="api", since=BEFORE, until=AFTER)
        row["result"]["logs"] = [
            dict(service="api", event="probe." + event, error_code=event, observed_at=time)
            for event, time in [("redis_connect_timeout", AFTER), ("redis_read_timeout", BEFORE)]
        ]
    return row


def renderer(row, *, prior=None, question="对比两次日志中超时的处理阶段", strict=True, claims=False):
    entry = {k: row[k] for k in ("environment_id", "observed_at", "tool_name", "observation_id")}
    entry.update(kind="runtime", id="O1")
    data = {
        "question": question, "observations": [row], "evidence_catalog": [entry],
        "confirmed_context": {"environment_id": ENV, "time_range": {"since": BEFORE, "until": AFTER}},
    }
    if prior is not None:
        data["provided_history"] = prior
    return GroundedAnswer(
        json.dumps(data), [entry], quality=True, planned=True, conditional=True, complete=strict,
        indexed=claims, publish=claims, fields=claims, claims=claims, manual=claims,
    )


def prior_sample():
    old = sample("get_queue_status", BEFORE, "earlier")
    old["result"]["depth"] = 17
    return [{
        "origin": "actual_preceding_mcp_package_historical_attachment",
        "environment_id": ENV, "started_at": BEFORE, "finished_at": AFTER,
        "observations": [old],
    }]


def test_history_keeps_a_separate_attributed_queue_reading():
    current = sample("get_queue_status")
    r = renderer(current, prior=prior_sample(), question="历史队列变化说明什么？")
    assert BEFORE in r.response and "17" in r.response and "历史" in r.response
    assert "17" not in r.runtime["O1"] and "深度为 4" in r.runtime["O1"]
    assert "[O" not in r.response
    assert not renderer(current, prior=prior_sample(), strict=False).response


@pytest.mark.parametrize("key", ["target", "scope", "mismatch", "timestamp", "status", "repeated", "type", "origin"])
def test_history_ignores_unusable_values(key):
    history = prior_sample()
    row = history[0]["observations"][0]
    if key == "target":
        row["arguments"]["queue_name"] = row["result"]["queue"] = "elsewhere"
    if key == "scope":
        history[0]["environment_id"] = "another"
    if key == "mismatch":
        row["environment_id"] = "unrelated"
    if key == "timestamp":
        row["result"]["observed_at"] = AFTER
    if key == "status":
        row["result"]["status"] = "error"
    if key == "repeated":
        history.append(deepcopy(history[0]))
    if key == "type":
        row["result"]["depth"] = True
    if key == "origin":
        history[0].pop("origin")
    r = renderer(sample("get_queue_status"), prior=history, question="历史队列如何变化？")
    assert not r.response


def test_unattached_probe_log_events_are_independent_and_chronological():
    row = sample("get_recent_logs")
    value = renderer(row).runtime["O1"]
    assert value.index(BEFORE) < value.index(AFTER)
    assert "读取超时" in value and "建立连接超时" in value and "独立探测" in value
    assert "读取超时" not in renderer(row, strict=False).runtime["O1"]
    assert not renderer(row).samples.linked


def test_malformed_log_payload_cannot_supply_a_probe():
    row = sample("get_recent_logs")
    row["result"] = ["invalid"]
    assert renderer(row).runtime["O1"] is None


@pytest.mark.parametrize("bad", [
    {"error_code": "unexpected"}, {"service": "worker"}, {"task_id": "unverified"},
    {"observed_at": OBSERVED}, {"observed_at": None}, {"event": "probe.custom_timeout"},
])
def test_probe_log_checks_service_window_identity_and_tag(bad):
    row = sample("get_recent_logs")
    for event in row["result"]["logs"]:
        event.update(bad)
    assert "独立探测" not in renderer(row).runtime["O1"]


async def test_retry_checklist_survives_generated_steps():
    agent, events = quality(["O1", "核对原任务标识与服务端状态 [CHECK]", "END"], tool=True)
    with_catalog(agent)
    result = await agent.run("可以重试这个任务吗？")
    assert "幂等" in result.answer and result.answer == deltas(events)


async def test_qualification_selects_additional_required_terms_from_same_span():
    agent, _ = quality(["调用时用 apply_now 指定队列 [D1.1][D1.2]", "END"])
    with_catalog(agent)
    text = "Simple routing with the queue option can be requested when sending a task:\n\nitem.apply_now(queue='named')"
    hit = agent.retrieval.hits["manual"][0]
    hit.update(text=text)
    hit["citation"].update(quote=text, end=51 + len(text))
    result = await agent.run("传参如何发送？")
    assert "apply_now" in result.answer and result.citations[0]["supporting_quotes"][0]["quote"] == text


def archive_line(stamp):
    return (
        '历史采样\n\n{"status":"ok","observed_at":"' + stamp
        + '","read_only":true,"reachable":true}'
    )


@pytest.mark.parametrize("requested,accepted", [
    ("17:51:09", True), ("17:51:19", False), ("17:51:09.951", False),
    ("17:51:09+05:00", False), ("2026-05-04T17:51:09", False),
])
async def test_clock_abbreviations_match_only_the_observed_time(requested, accepted):
    agent, _ = quality([f"归档中 {requested} 连接可达 [D1.1]", "END"])
    with_catalog(agent)
    hit = agent.retrieval.hits["manual"][0]
    text = archive_line("2026-04-05T17:51:09.713000+00:00")
    hit.update(text=text)
    hit["citation"].update(quote=text, end=51 + len(text))
    result = await agent.run("如何对照历史信息？")
    assert (requested in result.answer) is accepted


async def test_checked_advice_allows_readonly_deployment_comparisons():
    agent, _ = quality([
        "核对实际部署的主机与端口和加密协议 [CHECK]",
        "核对部署中默认队列与实际订阅的名称 [CHECK]", "END"
    ])
    with_catalog(agent)
    result = await agent.run("当前的连接与订阅应如何核查？")
    assert "实际部署的主机" in result.answer and "默认队列" in result.answer


@pytest.mark.parametrize("line", [
    "核对后已确认部署正常 [CHECK]", "核对实际部署已成功 [CHECK]",
    "核对默认队列为目标队列 [CHECK]", "核对实际部署的默认值是 5 [CHECK]",
])
async def test_advice_cannot_supply_findings(line):
    agent, _ = quality([line, "END"])
    with_catalog(agent)
    result = await agent.run("默认设置如何核实？")
    assert line.split(" [")[0] not in result.answer


async def test_document_preparation_is_counted_and_bounded_and_never_used_as_a_quote():
    agent, events = quality(["与原文不符 wrong_name_2 [D1.1]", "END"])
    with_catalog(agent)
    original = agent.provider.generate
    calls = []

    async def generate(system, prompt, schema):
        if schema.__name__ == "EvidenceBrief":
            calls.append(json.loads(prompt))
            return schema(facts=["D1.1 wrong_name_2", "D99.1 错误来源"], boundary="范围", checks=[])
        return await original(system, prompt, schema)

    agent.provider.generate = generate
    agent.provider.config.support_decision_json_schema = True
    result = await agent.run("如何查看等候期限？")
    assert len(calls) == 1 and calls[0]["question"] == "如何查看等候期限？"
    assert result.steps == 6 and result.tool_calls == 4
    assert "wrong_name_2" not in result.answer and not result.citations
    assert "D99.1" not in str(agent.provider.composed[0]["limits"])
    built = [v for k, v in events if k == "context.built"]
    assert len(built) == 3 and all(m["total_sizing_tokens"] <= 12000 for m in built)


async def test_no_preparation_without_decision_capacity():
    agent, _ = quality(["END"])
    with_catalog(agent)
    agent.provider.config.support_decision_json_schema = True
    result = await agent.run("请解释这项配置", max_steps=5)
    assert result.steps == 5
    assert "brief" not in agent.provider.composed[0]["limits"]


async def test_failed_outline_does_not_lose_original_evidence():
    from techresearch.providers import ProviderError

    agent, _ = quality(["task_timeout 默认 5 秒 [D1.1]", "END"])
    with_catalog(agent)
    agent.provider.config.support_decision_json_schema = True
    original = agent.provider.generate

    async def generate(system, prompt, schema):
        if schema.__name__ == "EvidenceBrief":
            raise ProviderError("private value")
        return await original(system, prompt, schema)

    agent.provider.generate = generate
    result = await agent.run("请解释默认超时")
    assert result.steps == 6 and "task_timeout" in result.answer
    assert "private value" not in str(result)
    assert "brief" not in agent.provider.composed[0]["limits"]


def test_long_outline_never_displaces_any_original_passage():
    from techresearch.support.context_budget import BuiltContext, canonical_json
    from techresearch.support.evidence_brief import with_outline

    catalog = [{"id": "D8", "citation": {"passages": {"D8.4": "重要条件"}}}]
    data = {"step": 4, "limits": {}, "evidence_catalog": catalog}
    original = BuiltContext(canonical_json(data), {}, ["existing"], catalog)

    class Counter:
        def count(self, prompt):
            return 12001 if "brief" in prompt else 11988

    actual = with_outline(original, {"facts": ["D8.4 提示"]}, Counter(), "system")
    assert json.loads(actual.prompt) == {**data, "step": 5}
    assert actual.metadata["outline_included"] is False
    assert actual.evidence_catalog == catalog and actual.gaps == original.gaps
