"""Cross-check suggested evidence gaps without changing the model's request."""

import json

import pytest
from langgraph.checkpoint.memory import InMemorySaver

from techresearch.support.graph import build_support_graph
from techresearch.support.grounded_answer import MAX_RECORDS, GroundedAnswer

from .test_s4_answer_passages import STAMP, TASK, log_row, packet, row
from .test_s4_answer_scope import EARLIER, queue
from .test_s4_answer_sources import container_record
from .test_s4_grounded_answer import CLAIM, QUESTION, make


async def complete(data, rows):
    answer = GroundedAnswer(json.dumps(data), data["evidence_catalog"])

    async def chunks():
        for line in rows:
            yield line + "\n"
        yield "END"

    text = "".join([c async for c in answer.stream(chunks())])
    return answer, text


@pytest.mark.parametrize("depth", [0, 1, 280])
@pytest.mark.parametrize(
    "claim",
    [
        "无法从本次观察确认队列积压的具体长度或增长趋势",
        "无法确认队列中是否存在未消费消息",
        "无法判断队列深度",
    ],
)
async def test_known_depth_and_denial_cannot_coexist_in_either_order(depth, claim):
    probe = queue()
    probe["result"]["depth"] = depth
    data = packet([probe])
    for records in (["O1", claim + " [LIMIT]"], [claim + " [LIMIT]", "O1"]):
        answer, text = await complete(data, records)
        assert claim not in text and f"深度为 {depth}" in text
        assert answer.gaps


@pytest.mark.parametrize(
    "claim",
    [
        "无法确认队列是否长期积压",
        "无法仅凭队列深度确认任务已执行",
        "无法判断另一队列的深度",
        "无法判断当前实时队列深度",
        "无法判断故障发生时队列深度",
        "无法确认备用队列深度",
        "无法根据队列深度判断业务是否成功",
        "无法从队列深度推断消费者数量",
        "无法确认队列深度是否持续增长",
        "无法从本次采样判断队列深度变化趋势",
        "无法确定指定任务是否还在队列中",
    ],
)
async def test_point_sample_does_not_preclude_real_uncertainty(claim):
    _, text = await complete(packet([queue()]), ["O1", claim + " [LIMIT]"])
    assert claim in text


@pytest.mark.parametrize("change", ["queue", "time", "conflict", "duplicate"])
async def test_only_a_single_unambiguous_reading_can_disprove_a_missing_depth(change):
    second = queue()
    if change == "queue":
        second["arguments"]["queue_name"] = "preview"
    elif change == "time":
        second["observed_at"] = EARLIER
    elif change == "conflict":
        second["result"]["depth"] = 0
    data = packet([queue(), second])
    claim = "无法判断队列深度"
    _, text = await complete(data, [claim + " [LIMIT]", "O1", "O2"])
    assert (claim in text) == (change != "duplicate")
    assert text.count("深度为") == (1 if change == "duplicate" else 2)


@pytest.mark.parametrize("malformed", ["timeout", ["not", "a", "sample"], True])
async def test_malformed_result_does_not_hide_other_valid_readings(malformed):
    invalid = queue()
    invalid["result"] = malformed
    _, text = await complete(packet([invalid, queue()]), ["O1", "O2"])
    assert "[O1]" not in text and "[O2]" in text and "深度为 2" in text


@pytest.mark.parametrize("invalid", ["error", "other", "missing"])
async def test_only_a_verified_queue_sample_can_rule_out_a_missing_depth(invalid):
    probe = queue()
    if invalid == "error":
        probe["result"] = {"status": "error", "error_code": "probe_timeout"}
    elif invalid == "other":
        probe["environment_id"] = "another"
    else:
        del probe["result"]["depth"]
    _, text = await complete(packet([probe]), ["无法判断队列深度 [LIMIT]"])
    assert "无法判断队列深度" in text


def received():
    sample = log_row()
    sample["result"]["logs"] = [
        {"task_id": TASK, "event": "task.received", "service": "worker", "observed_at": STAMP}
    ]
    return sample


async def test_original_task_receipt_does_not_prove_retries_or_persistence():
    answer, text = await complete(
        packet([received()], {"id": TASK}),
        [
            "无法确认该任务对应的消息是否已被消费或重试 [LIMIT]",
            "无法判断该任务是否重试 [LIMIT]",
            "无法判断原任务结果是否已保存 [LIMIT]",
            "O1",
        ],
    )
    assert "已被消费" not in text and "task.received" in text and answer.gaps
    assert "是否重试" in text and "是否已保存" in text


@pytest.mark.parametrize("change", ["different", "stale", "invalid"])
async def test_receipt_of_another_message_or_out_of_window_is_not_evidence(change):
    sample = received()
    event = sample["result"]["logs"][0]
    if change == "different":
        event["task_id"] = "10101010-0101-1010-1010-223344556677"
    elif change == "stale":
        event["observed_at"] = "2025-01-01T00:00:00Z"
    else:
        sample["result"]["status"] = "error"
        sample["result"]["error_code"] = "probe_timeout"
    _, text = await complete(
        packet([sample], {"id": TASK}), ["O1", "无法确认该任务是否已被消费 [LIMIT]"]
    )
    assert "是否已被消费" in text


@pytest.mark.parametrize("source", ["LIMIT", "D1.1"])
async def test_measured_difference_cannot_be_relabelled_as_exact_queue_time(source):
    agent, _ = make(
        ["核对受理和领取事件的时间差为排队时间 [" + source + "]", CLAIM + " [D1.1]", "END"]
    )
    ans = await agent.run(QUESTION)
    assert ans.answer == CLAIM + " [D1]。" and ans.gaps


async def test_observed_early_client_target_cannot_be_said_to_be_unavailable():
    data = packet([], {"id": TASK})
    probes = {
        "api_broker_probe": container_record(False),
        "worker_broker_probe": container_record(None, probe_available=False),
        "worker_broker_probe_before": container_record(True, sampled_at=EARLIER),
    }
    data["provided_evidence"]["recorded_service_native_probes"] = probes
    claim = "无法确认 Worker 在退出前是否使用相同登记地址"
    _, text = await complete(data, [claim + " [LIMIT]", "USER"])
    assert claim not in text and EARLIER in text
    del probes["worker_broker_probe_before"]
    _, text = await complete(data, [claim + " [LIMIT]", "USER"])
    assert claim in text


async def test_busy_answer_reserves_only_distinct_verified_original_records():
    data = packet([received(), received(), row()], {"id": TASK, "status": "running"})
    items = ["无法判断" + chr(0x5210 + i) + "的实际情况 [LIMIT]" for i in range(MAX_RECORDS)]
    renderer, text = await complete(data, items)
    assert "running" in text and text.count("task.received") == 1 and "O1" in text
    assert "O2" not in text and len(text.split("\n\n")) == MAX_RECORDS and renderer.gaps
    assert items[5].split()[0] in text
    _, text = await complete(data, ["USER", "O2", *items])
    assert text.count("running") == 1 and text.count("task.received") == 1
    assert len(text.split("\n\n")) == MAX_RECORDS and items[5].split()[0] in text


async def test_full_draft_interrupted_before_end_is_never_supplemented():
    data = packet([received()], {"id": TASK, "status": "running"})
    renderer = GroundedAnswer(json.dumps(data), data["evidence_catalog"])

    async def source():
        yield "无法判断客户实际查询时间 [LIMIT]\n"
        raise RuntimeError("interrupted")

    pieces = []
    with pytest.raises(RuntimeError):
        async for piece in renderer.stream(source()):
            pieces.append(piece)
    assert len(pieces) == 1 and TASK not in pieces[0]


async def test_checkpointed_v4_uses_the_identical_model_prompt_and_previous_renderer():
    line = "核对受理和领取事件的时间差为排队时间 [D1.1]"
    agent, _ = make([line, "END"])
    memory = InMemorySaver()
    config = {"configurable": {"thread_id": "resume-original-scoped"}}
    graph = build_support_graph(agent, checkpointer=memory)
    await graph.ainvoke({"question": QUESTION}, config, interrupt_before=["compose_stream"])
    await graph.aupdate_state(config, {"grounded_format": "support-grounded-v4"})
    old = await build_support_graph(agent, checkpointer=memory).ainvoke(None, config)
    fresh, events = make([line, "END"])
    result = await fresh.run(QUESTION)
    assert "排队时间" in old["composed"]["content"] and "排队时间" not in result.answer
    assert (
        agent.provider.composed[0]["answer_format"] == fresh.provider.composed[0]["answer_format"]
    )
    assert any(
        v.get("compose_format") == "support-grounded-v4.1"
        for k, v in events
        if k == "context.built"
    )
