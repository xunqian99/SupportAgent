"""Rejected local MCP parameters never become successful runtime evidence."""

import json

import pytest

from techresearch.support.agent import SupportReActEngine
from techresearch.support.diagnostic_mcp import DiagnosticError
from techresearch.support.mcp_client import ScopedDiagnosticTools

CONTEXT = {"environment_id": "demo", "service_id": "worker", "time_range": {
    "since": "2026-11-30T00:00:00Z", "until": "2026-11-30T01:00:00Z",
}}
BAD = {"kind": "call_tool", "tool_name": "get_recent_logs", "arguments": {
    "environment_id": "demo", "service_id": "worker", "since": "2026-11-30T00:30:00Z",
    "until": "2026-11-30T02:00:00Z", "limit": 50,
}}
GOOD = {**BAD, "arguments": {**BAD["arguments"], "until": "2026-11-30T00:59:00Z"}}


class Tools:
    handles_call_budget = True
    context = CONTEXT

    def __init__(self, error=None):
        self.external = []
        self.error = error

    async def call_bounded(self, name, arguments, **kwargs):
        if self.error:
            raise self.error
        clean = ScopedDiagnosticTools._arguments(self, name, arguments)
        self.external.append(clean)
        return {"status": "ok", "observed_at": "2026-11-30T00:59:00Z", "attempts": 1,
                "environment_id": "demo", "entries": []}


class Provider:
    def __init__(self, actions):
        self.actions, self.prompts, self.composed = iter(actions), [], []

    async def generate(self, system, prompt, schema):
        self.prompts.append(json.loads(prompt))
        return schema.model_validate(next(self.actions))

    async def stream_text(self, system, prompt):
        data = json.loads(prompt)
        self.composed.append(data)
        yield "当前授权时间窗内没有日志条目" + "".join(f"[{item['id']}]" for item in data["evidence_catalog"])


def product(counter, actions, tools):
    return SupportReActEngine(Provider(actions), None, tools, owner_id="owner",
                             allowed_tools={"get_recent_logs"}, counter=counter)


async def test_scope_rejection_can_be_corrected_without_external_unauthorized_attempt(support_sizing_counter):
    tools = Tools()
    engine = product(support_sizing_counter, [BAD, GOOD, {"kind": "finish", "answer": "已取得当前允许范围内的日志。"}], tools)
    result = await engine.run("检查日志", confirmed_context=CONTEXT)
    assert result.status == "completed" and len(tools.external) == 1 and result.tool_calls == 1
    assert len(engine.provider.prompts) == 3
    feedback = engine.provider.prompts[1]["action_feedback"]
    assert feedback["code"] == "mcp_scope_mismatch" and feedback["failed_step"] == 1
    errors = [o for o in result.observations if o["kind"] == "action_error"]
    assert len(errors) == 1 and feedback["observation_id"] == errors[0]["observation_id"]
    assert engine.provider.prompts[1]["confirmed_context"] == CONTEXT
    catalog = engine.provider.composed[0]["evidence_catalog"]
    assert len(catalog) == 1 and catalog[0]["observation_id"] != errors[0]["observation_id"]


@pytest.mark.parametrize("max_steps,actions", [(1, [BAD]), (12, [BAD, BAD])])
async def test_no_budget_or_second_scope_error_still_fails_closed(support_sizing_counter, max_steps, actions):
    tools = Tools()
    engine = product(support_sizing_counter, actions, tools)
    with pytest.raises(DiagnosticError, match="时间窗"):
        await engine.run("检查日志", confirmed_context=CONTEXT, max_steps=max_steps)
    assert tools.external == [] and len(engine.provider.prompts) == len(actions)


@pytest.mark.parametrize("code", ["mcp_tool_forbidden", "mcp_scope_unconfirmed", "mcp_auth_failed"])
async def test_other_permission_failures_are_never_recast_as_runtime_observations(support_sizing_counter, code):
    error = DiagnosticError(code, "fixed permission test")
    tools = Tools(error)
    engine = product(support_sizing_counter, [BAD], tools)
    with pytest.raises(DiagnosticError) as caught:
        await engine.run("检查日志", confirmed_context=CONTEXT)
    assert caught.value is error and len(engine.provider.prompts) == 1 and not tools.external


@pytest.mark.parametrize("corrected", [False, True])
async def test_pg_scope_rejection_commit_before_checkpoint_keeps_feedback_once(
    session_factory, users, support_sizing_counter, monkeypatch, corrected,
):
    from uuid import uuid4

    from sqlalchemy import select

    from techresearch.storage import SupportCallReservation
    from techresearch.support.checkpoints import SupportGraphJournal, SupportGraphPersistence
    from techresearch.support.events import SupportEventStore
    from techresearch.support.runtime import SupportRunRuntime

    from .recovery_fixture import expire_run

    store, runtime = SupportEventStore(session_factory), SupportRunRuntime(session_factory)
    question = "日志参数拒绝恢复"
    created = store.append_user_message(users[0], question, question, uuid4().hex)
    claim = runtime.claim(users[0], created["run_id"])

    def durable(selected, actions):
        engine = product(support_sizing_counter, actions, Tools())
        engine.owner_id = selected.owner_id
        engine.persistence = SupportGraphPersistence(session_factory, selected)
        return engine

    class WindowCrash(BaseException):
        pass

    original = SupportGraphJournal.commit

    def crash_after_commit(self, key, *args):
        value = original(self, key, *args)
        if key == "observation:1":
            raise WindowCrash()
        return value

    first = durable(claim, [BAD])
    monkeypatch.setattr(SupportGraphJournal, "commit", crash_after_commit)
    with pytest.raises(WindowCrash):
        await first.run(question, confirmed_context=CONTEXT)
    assert first.tools.external == [] and len(first.provider.prompts) == 1
    monkeypatch.setattr(SupportGraphJournal, "commit", original)
    expire_run(session_factory, claim.run_id)
    replacement = runtime.claim(claim.owner_id, claim.run_id)
    second = durable(replacement, [GOOD, {"kind": "finish", "answer": "说明允许范围内的采样。"}] if corrected else [BAD])
    if corrected:
        result = await second.run(question, confirmed_context=CONTEXT)
        assert result.status == "completed" and len(second.tools.external) == 1
        assert all(c["observation_id"] != second.provider.prompts[0]["action_feedback"]["observation_id"]
                   for c in second.provider.composed[0]["evidence_catalog"])
    else:
        with pytest.raises(DiagnosticError, match="时间窗"):
            await second.run(question, confirmed_context=CONTEXT)
        assert second.tools.external == []
    assert second.provider.prompts[0]["action_feedback"]["code"] == "mcp_scope_mismatch"
    events = store.events_after(claim.owner_id, claim.run_id)
    assert len([e for e in events if e["type"] == "decision.rejected"]) == 1
    errors = [e["payload"] for e in events if e["type"] == "observation.recorded"
              and e["payload"]["kind"] == "action_error"]
    assert len(errors) == 1 and errors[0]["observation_id"] == second.provider.prompts[0]["action_feedback"]["observation_id"]
    with session_factory() as session:
        rows = list(session.scalars(select(SupportCallReservation).where(SupportCallReservation.run_id == claim.run_id)))
    assert len([r for r in rows if r.category == "decide"]) == (3 if corrected else 2)
    assert not any(r.category == "mcp" for r in rows), "Local fixture performs no MCP transport call"


@pytest.mark.asyncio
async def test_invalid_arguments_feedback_allows_single_correction(support_sizing_counter):
    bad_args = {**GOOD, "arguments": {**GOOD["arguments"], "task_id": "extra-field"}}
    tools = Tools()
    engine = product(support_sizing_counter, [bad_args, GOOD, {"kind": "finish", "answer": "已按正确参数查询日志。"}], tools)
    result = await engine.run("检查日志", confirmed_context=CONTEXT)
    assert result.status == "completed" and len(tools.external) == 1
    assert engine.provider.prompts[1]["action_feedback"]["code"] == "mcp_invalid_arguments"

    repeated = product(support_sizing_counter, [bad_args, bad_args], Tools())
    with pytest.raises(DiagnosticError, match="只读契约"):
        await repeated.run("检查日志", confirmed_context=CONTEXT)
