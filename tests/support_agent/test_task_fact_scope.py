"""Never fill in missing HTTP fields or transfer another task's events."""

import json
from uuid import uuid4

import pytest

from techresearch.support.task_answer import build_task_answer_plan

from .test_task_semantic_boundaries import _base_packet, _log_obs, _runtime_entry


def task_output(
    body, *, status=200, event="result.write_committed", second_task=False, profile="task-lifecycle"
):
    tid = str(uuid4())
    observed = str(uuid4()) if second_task else tid
    question = f"任务编号是 {tid} 的写入情况？"
    if second_task:
        question += f" 还请对比任务编号 {observed}。"
    obs = _log_obs(
        "worker", "worker", observed, [{"observed_at": "2026-12-03T04:46:43.01Z", "event": event}]
    )
    catalog = [_runtime_entry("O1", obs)]
    packet = _base_packet(
        question=question,
        task_id=tid,
        observations=[obs],
        catalog=catalog,
        provided_evidence={
            "recorded_http_response": {"http_status": status, "body": {"id": tid, **body}}
        },
    )
    plan = build_task_answer_plan(json.dumps(packet), catalog, {"profile_id": profile})
    return plan.lead + plan.followup


@pytest.mark.parametrize(
    ("body", "event", "absent"),
    [
        (
            {"status": "failed"},
            "result.write_committed",
            ["downstream_timeout", "published", "下游执行阶段"],
        ),
        ({"error_code": "storage_unavailable"}, "result.write_committed", ["HTTP 503"]),
        (
            {"error_code": "downstream_timeout"},
            "downstream.request_timeout",
            ['status="failed"', 'publication_state="published"'],
        ),
        ({"status": "completed"}, "result.write_committed", ["published"]),
        (
            {"status": "accepted", "publication_state": "pending"},
            "task.accepted",
            ['publication_state="published"'],
        ),
    ],
)
def test_missing_response_facts_are_never_inferred(body, event, absent):
    output = task_output(body, event=event)
    assert "HTTP 200" in output and "[O1]" in output
    assert all(phrase not in output for phrase in absent)


def test_cross_task_matches_cannot_establish_the_origin_of_a_user_response():
    output = task_output({"status": "completed"}, second_task=True)
    assert "写入事务返回成功" in output
    assert "状态一致" not in output
    assert "缺少可引用" in output


@pytest.mark.parametrize("profile", [None, "external"])
def test_other_task_contracts_do_not_inherit_lab_routes_or_event_semantics(profile):
    output = task_output({"error_code": "storage_unavailable"}, profile=profile)
    assert "result.write_committed" in output and "storage_unavailable" in output
    assert "GET /tasks/" not in output and "写入提交记录" not in output
