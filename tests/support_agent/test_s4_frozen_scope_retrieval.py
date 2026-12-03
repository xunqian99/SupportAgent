"""Proposed graph regression for optional document retrieval after scope freeze."""

import pytest

from techresearch.support.evidence_coverage import fingerprint

from .test_s4_evidence_coverage import CONTEXT, FINISH, Retrieval, call, product, scope

QUESTION_QUOTE = "核对影像处理任务的 worker 状态，并参考手册解释判断边界。"
QUERY = "影像任务手册的 worker 响应与处理状态"
TOPICS = ["影像任务手册"]
FROZEN = scope("component_status", question_quote=QUESTION_QUOTE)


def document_descriptor():
    return scope("document_question", question_quote=QUESTION_QUOTE, document_topics=TOPICS)


def retrieve(descriptor):
    return {
        "kind": "retrieve", "query": QUERY, "document_limit": 2,
        "evidence_scope": descriptor,
    }


def assert_original_scope(engine, events):
    [planned] = [data for kind, data in events if kind == "coverage.planned"]
    assert planned["scope"] == FROZEN
    assert planned["scope_sha256"] == fingerprint(FROZEN)
    [checked] = [data for kind, data in events if kind == "coverage.checked"]
    assert checked["scope_sha256"] == planned["scope_sha256"]
    assert checked["mode"] == "component_status" and checked["profile_id"] is None
    assert [row["capability_id"] for row in checked["capabilities"]] == ["worker"]
    assert checked["capabilities"][0]["attempt_state"] == "attempted"
    assert checked["documents"]["required"] is False
    assert engine.provider.composed[0]["evidence_context"]["scope"] == FROZEN
    return checked


@pytest.mark.parametrize("descriptor", [
    pytest.param(document_descriptor(), id="document-only-descriptor"),
    pytest.param({**FROZEN, "document_topics": TOPICS}, id="frozen-runtime-with-topics"),
])
async def test_optional_manual_lookup_keeps_the_frozen_component_plan(descriptor):
    engine, tools, events = product([call(plan=FROZEN), retrieve(descriptor), FINISH])
    engine.retrieval = Retrieval()

    result = await engine.run(QUESTION_QUOTE, confirmed_context=CONTEXT)

    assert result.status == "completed" and result.steps == 3 and result.tool_calls == 2
    assert engine.retrieval.calls == [QUERY]
    assert tools.calls == [("get_worker_status", {"environment_id": "imaging"})]
    assert not [data for kind, data in events if kind == "coverage.feedback"]
    checked = assert_original_scope(engine, events)
    assert checked["documents"]["attempted"] is True
    assert {row["id"] for row in result.citations} == {"D1", "O1"}


@pytest.mark.parametrize("rejected_action", [
    pytest.param(retrieve({
        **FROZEN, "capability_ids": ["worker", "conversion"], "document_topics": TOPICS,
    }), id="additional-runtime-capability"),
    pytest.param(retrieve(scope(
        "task_diagnosis", question_quote=QUESTION_QUOTE, document_topics=TOPICS,
    )), id="switched-profile"),
    pytest.param(call(
        "get_dependency_status", plan=document_descriptor(), dependency_id="converter",
    ), id="document-descriptor-on-runtime-action"),
])
async def test_retrieval_compatibility_does_not_expand_runtime_scope(rejected_action):
    engine, tools, events = product([call(plan=FROZEN), rejected_action, FINISH])
    engine.retrieval = Retrieval()

    result = await engine.run(QUESTION_QUOTE, confirmed_context=CONTEXT)

    assert result.status == "completed" and result.steps == 3 and result.tool_calls == 1
    assert engine.retrieval.calls == []
    assert tools.calls == [("get_worker_status", {"environment_id": "imaging"})]
    [feedback] = [data for kind, data in events if kind == "coverage.feedback"]
    assert feedback["code"] == "coverage_scope_changed"
    assert feedback["scope_sha256"] == fingerprint(FROZEN)
    checked = assert_original_scope(engine, events)
    assert checked["documents"]["attempted"] is False
