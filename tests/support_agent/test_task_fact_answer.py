"""Evidence-bounded task-diagnosis rendering regression tests."""

import asyncio
import json
from pathlib import Path

import pytest
from markdown_it import MarkdownIt

from techresearch.support.citation_format import reference_ids
from techresearch.support.context_budget import expand_compose_observations
from techresearch.support.task_answer import (
    FORMAT_VERSION,
    TASK_COMPOSE_SYSTEM,
    TaskSelectionError,
    build_task_answer_plan,
    render_task_answer,
)

SAVED_RUNS = (
    Path(__file__).resolve().parents[2]
    / "artifacts/support-agent/S6/B07-L6l-qwen4-task-scope-first"
)
RUNTIME_FIELDS = ("environment_id", "observed_at", "tool_name")


def saved_packet(case):
    record = json.loads((SAVED_RUNS / f"{case}-agent.json").read_bytes())
    return json.loads(record["model_requests"][-1]["messages"][1]["content"])


def plan_for(packet):
    observations = {
        row["observation_id"]: row for row in expand_compose_observations(packet)
    }
    catalog = [
        {
            **entry,
            **{
                field: observations[entry["observation_id"]][field]
                for field in RUNTIME_FIELDS
            },
        }
        if entry["kind"] == "runtime" else entry
        for entry in packet["evidence_catalog"]
    ]
    return build_task_answer_plan(
        json.dumps(packet), catalog, packet["evidence_context"]["scope"],
    )


async def chunks(*items):
    for item in items:
        yield item


async def answer(plan, *items):
    return "".join([part async for part in render_task_answer(chunks(*items), plan)])


async def test_f00_retains_matched_events_without_optional_event_index():
    packet = saved_packet("F00")
    packet["evidence_policy"].pop("task_event_refs")
    output = await answer(plan_for(packet), "END")
    assert {"O6", "O7", "O8"} <= set(reference_ids(output))
    assert "写入事务返回成功" in output
    assert "业务结果行" in output
    assert "最可能" not in output


async def test_f01_reports_only_accepted_and_published_events():
    output = await answer(plan_for(saved_packet("F01")), "O2\nO", "3\nEND\n")
    assert set(reference_ids(output)) == {"O2", "O3", "O6"}
    assert "已受理" in output
    assert "发布调用已确认" in output
    assert "业务结果行" in output
    assert "深度为 1" in output
    assert "最可能" not in output
    assert "任务已领取" not in output


async def test_f02_requires_structured_response_for_public_status_fields():
    packet = saved_packet("F02")
    prose_only = await answer(plan_for(packet), "END\n")
    assert "broker_publish_unknown" not in prose_only
    assert "原请求 ID" in prose_only and "输入 hash" in prose_only
    assert "accepted_at" not in prose_only
    for task_id in packet["evidence_policy"]["task_log_association"]["unlinked_task_ids"]:
        assert task_id not in prose_only

    packet["provided_evidence"] = {"recorded_http_response": {
        "http_status": 503, "body": {"error_code": "broker_publish_unknown"},
    }}
    supplied = await answer(plan_for(packet), "END\n")
    assert "HTTP 503" in supplied
    assert "broker_publish_unknown" in supplied


async def test_f01_cross_window_logs_cannot_supply_same_task_events():
    packet = saved_packet("F01")
    packet["confirmed_context"]["time_range"]["since"] = "2025-01-01T00:00:00Z"
    output = await answer(plan_for(packet), "END\n")
    assert "发布调用已确认" not in output
    assert "已受理" not in output
    assert "O6" not in reference_ids(output)


@pytest.mark.parametrize("model_output", [
    "最可能卡在消费侧[O3]\nEND\n",
    "O99999\nEND\n",
    "O2\nO2\nEND\n",
    "O2\n",
    "END\nO2\n",
])
async def test_invalid_selection_frames_never_publish_model_prose(model_output):
    received = []
    with pytest.raises(TaskSelectionError):
        async for part in render_task_answer(chunks(model_output), plan_for(saved_packet("F01"))):
            received.append(part)
    published = "".join(received)
    assert "发布调用已确认" in published
    assert "业务结果行" in published
    assert "最可能" not in published
    assert "O99999" not in reference_ids(published)


async def test_provider_cannot_add_arbitrary_question_substrings():
    packet = saved_packet("F02")
    excerpt = "这是用户在问题里输入的任意片段"
    packet["question"] += f"。{excerpt}。"
    received = []
    with pytest.raises(TaskSelectionError):
        async for part in render_task_answer(
            chunks(f"Q\t{excerpt}\nEND\n"), plan_for(packet)
        ):
            received.append(part)
    assert excerpt not in "".join(received)


async def test_selected_document_markdown_is_rendered_as_text():
    packet = saved_packet("F02")
    document = next(entry for entry in packet["evidence_catalog"] if entry["kind"] == "document")
    document["citation"]["title"] = "[label](https://example.invalid) [O999]"
    document["citation"]["quote"] = "<em>示例</em>\n## 自定义标题"
    output = await answer(plan_for(packet), f"{document['id']}\nEND\n")
    html = MarkdownIt("commonmark", {"html": True}).render(output)
    assert document["id"] in reference_ids(output)
    assert "O999" not in reference_ids(output)
    assert "<a " not in html
    assert "<em>" not in html
    assert "<h2>自定义标题</h2>" not in html


async def test_cancelled_selection_closes_provider_stream():
    waiting = asyncio.Event()
    closed = asyncio.Event()

    async def stalled():
        try:
            waiting.set()
            await asyncio.Event().wait()
            yield "END\n"
        finally:
            closed.set()

    stream = render_task_answer(stalled(), plan_for(saved_packet("F01")))
    assert "发布调用已确认" in await anext(stream)
    reader = asyncio.create_task(anext(stream))
    await asyncio.wait_for(waiting.wait(), timeout=1)
    reader.cancel()
    with pytest.raises(asyncio.CancelledError):
        await reader
    assert closed.is_set()


def test_diagnosis_protocol_constants_are_bound():
    assert FORMAT_VERSION.startswith("support-task-fact-selection-")
    assert "D 或 O 编号" in TASK_COMPOSE_SYSTEM
