"""B04-B: actual PG graph/runtime, scripted supplier stream, no real model."""

import asyncio
import json
from uuid import uuid4

import pytest

from techresearch.providers import ProviderError
from techresearch.storage import SupportRun
from techresearch.support.agent import ReActError, SupportReActEngine
from techresearch.support.checkpoints import (
    CheckpointCompatibilityError,
    SupportGraphJournal,
    SupportGraphPersistence,
)
from techresearch.support.context_budget import ContextBudgetError, ContextBuilder
from techresearch.support.events import EventConflict, SupportEventStore
from techresearch.support.graph import build_support_graph
from techresearch.support.runtime import SupportRunRuntime

from .recovery_fixture import expire_run


class Supplier:
    def __init__(self, pieces=None, *, clarify=False, gate=None):
        self.pieces = ["来自回答供应商的片段。"] if pieces is None else pieces
        self.clarify = clarify
        self.gate = gate
        self.first = asyncio.Event()
        self.requests = []
        self.closed = False

    async def generate(self, system, prompt, schema):
        return schema.model_validate({"kind": "clarify", "question": "请确认环境。"} if self.clarify else {"kind": "finish", "answer": "不应发布的决策旧答案"})

    async def stream_text(self, system, prompt):
        self.requests.append((system, json.loads(prompt)))
        try:
            for piece in self.pieces:
                if isinstance(piece, BaseException):
                    raise piece
                yield piece
                self.first.set()
                if self.gate is not None:
                    await self.gate.wait()
        finally:
            self.closed = True


class NoRetrieval:
    async def search(self, *args, **kwargs):
        raise AssertionError("this case must not retrieve")


class NoTools:
    async def call(self, *args, **kwargs):
        raise AssertionError("this case must not call tools")


@pytest.fixture
def run_case(session_factory, users, support_sizing_counter):
    owner, _ = users
    store = SupportEventStore(session_factory)
    created = store.append_user_message(owner, "正式图流式", "检查任务", uuid4().hex)
    runtime = SupportRunRuntime(session_factory)
    claim = runtime.claim(owner, created["run_id"])

    def engine(provider, selected_claim=None):
        return SupportReActEngine(provider, NoRetrieval(), NoTools(), owner_id=owner,
            counter=support_sizing_counter, persistence=SupportGraphPersistence(session_factory, selected_claim or claim))

    return {"owner":owner, "store":store, "created":created, "runtime":runtime, "claim":claim, "engine":engine}


async def wait_first(task, provider):
    waiter = asyncio.create_task(provider.first.wait())
    try:
        await asyncio.wait({task, waiter}, timeout=5, return_when=asyncio.FIRST_COMPLETED)
        assert provider.first.is_set(), "formal graph finished without consuming supplier deltas"
    finally:
        waiter.cancel()
        await asyncio.gather(waiter, return_exceptions=True)


async def test_b04_formal_graph_commits_first_delta_before_supplier_finishes(run_case):
    case = run_case
    supplier = Supplier(["首段🙂", "尾段"], gate=asyncio.Event())
    task = asyncio.create_task(case["runtime"].execute(case["claim"], case["engine"](supplier), "检查任务"))
    try:
        await wait_first(task, supplier)
        snapshot = case["store"].snapshot(case["owner"], case["created"]["conversation_id"])
        assistant = next(row for row in snapshot["messages"] if row["role"] == "assistant")
        assert assistant["content"] == "首段🙂" and assistant["status"] == "streaming"
        assert snapshot["runs"][0]["status"] == "running" and not task.done()
        supplier.gate.set()
        result = await asyncio.wait_for(task, 5)
        assert result.answer == "首段🙂尾段" and result.status == "completed"
        events = case["store"].events_after(case["owner"], case["claim"].run_id)
        assert [row["type"] for row in events][-2:] == ["message.finalized", "run.completed"]
        assert "不应发布的决策旧答案" not in str(events)
    finally:
        supplier.gate.set()
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_b04_compose_audit_is_committed_before_stream_and_actual_request_is_bounded(run_case):
    case = run_case

    class Audited(Supplier):
        async def stream_text(self, system, prompt):
            latest = case["store"].events_after(case["owner"], case["claim"].run_id)[-1]
            assert latest["type"] == "context.built" and latest["payload"]["phase"] == "compose"
            text = json.dumps([{"role":"system","content":system},{"role":"user","content":prompt}], ensure_ascii=False, separators=(",", ":"))
            assert latest["payload"]["total_sizing_tokens"] == len(text) <= 12000
            async for piece in super().stream_text(system, prompt):
                yield piece

    provider = Audited()
    result = await case["runtime"].execute(case["claim"], case["engine"](provider), "检查任务")
    assert len(provider.requests) == 1 and result.answer != "不应发布的决策旧答案"


async def test_b04_clarification_never_starts_compose(run_case):
    case = run_case
    provider = Supplier(clarify=True)
    result = await case["runtime"].execute(case["claim"], case["engine"](provider), "检查任务")
    assert result.status == "awaiting_input" and not provider.requests


@pytest.mark.parametrize("text", ["引用不存在[D404]。", "未知运行证据[O404]。"])
async def test_b04_unknown_reference_is_partial_and_not_verified(run_case, text):
    case = run_case
    result = await case["runtime"].execute(case["claim"], case["engine"](Supplier([text])), "检查任务")
    assert result.status == "partial" and result.gaps
    events = case["store"].events_after(case["owner"], case["claim"].run_id)
    assert events[-2]["type"] == "message.partial"
    assert events[-2]["payload"]["citations"] == []


async def test_b04_stream_interruption_preserves_only_committed_partial(run_case):
    case = run_case
    provider = Supplier(["已保存片段", ProviderError("test interrupted")])
    result = await case["runtime"].execute(case["claim"], case["engine"](provider), "检查任务")
    assert result.status == "partial" and result.answer == "已保存片段"
    assert provider.closed and len(provider.requests) == 1
    snapshot = case["store"].snapshot(case["owner"], case["created"]["conversation_id"])
    assert snapshot["messages"][-1]["content"] == "已保存片段"
    assert snapshot["messages"][-1]["status"] == "partial"


@pytest.mark.parametrize("failure", ["budget", "audit", "delta"])
async def test_b04_failure_before_or_during_stream_never_uses_old_action_answer(run_case, monkeypatch, failure):
    case = run_case
    provider = Supplier()
    if failure == "budget":
        def fail(*args, **kwargs):
            raise ContextBudgetError()
        monkeypatch.setattr(ContextBuilder, "build_compose", fail)
        error = ContextBudgetError
    elif failure == "audit":
        original = SupportGraphJournal.commit
        def commit(self, key, *args):
            if key.startswith("compose.context:"):
                raise OSError("test compose audit unavailable")
            return original(self, key, *args)
        monkeypatch.setattr(SupportGraphJournal, "commit", commit)
        error = OSError
    else:
        def fail(*args, **kwargs):
            raise OSError("test delta commit unavailable")
        monkeypatch.setattr(SupportEventStore, "append_message_delta", fail)
        error = OSError
    with pytest.raises(error):
        await case["runtime"].execute(case["claim"], case["engine"](provider), "检查任务")
    if failure != "delta":
        assert not provider.requests
    else:
        assert provider.closed
    events = case["store"].events_after(case["owner"], case["claim"].run_id)
    assert "不应发布的决策旧答案" not in str(events)
    assert all(row["type"] != "message.finalized" for row in events)


async def test_b04_cancel_after_first_delta_closes_supplier_and_rejects_tail(run_case):
    case = run_case
    provider = Supplier(["已保存", "不应发布尾段"], gate=asyncio.Event())
    task = asyncio.create_task(case["runtime"].execute(case["claim"], case["engine"](provider), "检查任务"))
    try:
        await wait_first(task, provider)
        case["store"].cancel(case["owner"], case["claim"].run_id)
        provider.gate.set()
        with pytest.raises(EventConflict):
            await asyncio.wait_for(task, 5)
        assert provider.closed and len(provider.requests) == 1
        events = case["store"].events_after(case["owner"], case["claim"].run_id)
        assert events[-1]["type"] == "run.cancelled" and "不应发布尾段" not in str(events)
    finally:
        provider.gate.set()
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)


def test_b04_graph_has_explicit_compose_and_evidence_nodes(run_case):
    nodes = build_support_graph(run_case["engine"](Supplier())).get_graph().nodes
    assert {"compose_stream", "validate_evidence"} <= set(nodes)


async def test_b04_missing_supplier_stream_is_an_error_without_complete_answer_fallback(run_case):
    class ActionOnly:
        async def generate(self, system, prompt, schema):
            return schema.model_validate({"kind":"finish", "answer":"不能替代流"})
    case = run_case
    with pytest.raises(ReActError, match="流"):
        await case["runtime"].execute(case["claim"], case["engine"](ActionOnly()), "检查任务")


def reclaim(case, sessions):
    expire_run(sessions, case["claim"].run_id)
    claim = case["runtime"].claim(case["owner"], case["claim"].run_id)
    assert claim.attempt == 2
    return claim


async def test_b04_completed_compose_is_reused_after_checkpoint_failure(run_case, session_factory, monkeypatch):
    case = run_case
    first = Supplier(["完整回答"])
    original = SupportGraphJournal.commit

    def crash(self, key, *args):
        result = original(self, key, *args)
        if key.startswith("compose.result:"):
            raise OSError("test after compose result commit before checkpoint")
        return result

    monkeypatch.setattr(SupportGraphJournal, "commit", crash)
    with pytest.raises(OSError, match="compose result"):
        await case["engine"](first).run("检查任务")
    monkeypatch.setattr(SupportGraphJournal, "commit", original)
    before = case["store"].snapshot(case["owner"], case["created"]["conversation_id"])["messages"][-1]
    second = Supplier(["不应再次生成"])
    claim = reclaim(case, session_factory)
    result = await case["runtime"].execute(claim, case["engine"](second, claim), "检查任务")
    after = case["store"].snapshot(case["owner"], case["created"]["conversation_id"])["messages"][-1]
    assert result.answer == "完整回答" and not second.requests
    assert after["id"] == before["id"] and len(first.requests) == 1


async def test_b04_incomplete_stream_new_attempt_supersedes_without_concatenating(run_case, session_factory):
    class ProcessLoss(BaseException):
        pass
    case = run_case
    first = Supplier(["旧的已保存前缀", ProcessLoss()])
    with pytest.raises(ProcessLoss):
        await case["engine"](first).run("检查任务")
    old = case["store"].snapshot(case["owner"], case["created"]["conversation_id"])["messages"][-1]
    claim = reclaim(case, session_factory)
    result = await case["runtime"].execute(claim, case["engine"](Supplier(["新的完整回答"]), claim), "检查任务")
    snapshot = case["store"].snapshot(case["owner"], case["created"]["conversation_id"])
    assistants = [row for row in snapshot["messages"] if row["role"] == "assistant"]
    assert len(assistants) == 2 and assistants[0]["id"] == old["id"]
    assert assistants[0]["content"] == "旧的已保存前缀" and assistants[0]["status"] == "partial"
    assert assistants[1]["content"] == result.answer == "新的完整回答"
    assert assistants[1]["id"] != old["id"]
    assert any(row["type"] == "message.superseded" for row in case["store"].events_after(case["owner"], claim.run_id))


async def test_b04_old_graph_version_is_rejected_before_model_call(run_case, session_factory):
    case = run_case
    with session_factory.begin() as session:
        session.get(SupportRun, case["claim"].run_id).graph_version = "support-graph-v1"
    provider = Supplier()
    with pytest.raises(CheckpointCompatibilityError):
        await case["engine"](provider).run("检查任务")
    assert not provider.requests


def test_b04_recovered_attempt_cannot_append_to_old_assistant(run_case, session_factory):
    case = run_case
    old = case["store"].ensure_assistant_message(case["owner"], case["claim"].run_id, expected_attempt=1, lease_token=case["claim"].lease_token)
    case["store"].append_message_delta(case["owner"], case["claim"].run_id, old["id"], "旧片段", expected_attempt=1, lease_token=case["claim"].lease_token)
    claim = reclaim(case, session_factory)
    with pytest.raises(EventConflict):
        case["store"].append_message_delta(case["owner"], claim.run_id, old["id"], "禁止跨attempt追加", expected_attempt=2, lease_token=claim.lease_token)


def test_b04_recovered_attempt_cannot_finalize_old_draft_directly(run_case, session_factory):
    case = run_case
    old = case["store"].ensure_assistant_message(case["owner"], case["claim"].run_id, expected_attempt=1, lease_token=case["claim"].lease_token)
    claim = reclaim(case, session_factory)
    with pytest.raises(EventConflict):
        case["store"].finalize_message(case["owner"], claim.run_id, old["id"], "禁止覆盖", status="completed", expected_attempt=2, lease_token=claim.lease_token)


async def test_b04_nonempty_draft_same_attempt_requires_recovery(run_case):
    case = run_case
    draft = case["store"].ensure_assistant_message(case["owner"], case["claim"].run_id, expected_attempt=1, lease_token=case["claim"].lease_token)
    case["store"].append_message_delta(case["owner"], case["claim"].run_id, draft["id"], "已有正文", expected_attempt=1, lease_token=case["claim"].lease_token)
    provider = Supplier(["不能接着写"])
    with pytest.raises(EventConflict, match="attempt"):
        await case["engine"](provider).run("检查任务")
    assert not provider.requests


def test_b04_new_attempt_without_stream_id_does_not_overwrite_old_draft(run_case, session_factory):
    case = run_case
    old = case["store"].ensure_assistant_message(case["owner"], case["claim"].run_id, expected_attempt=1, lease_token=case["claim"].lease_token)
    case["store"].append_message_delta(case["owner"], case["claim"].run_id, old["id"], "旧正文", expected_attempt=1, lease_token=case["claim"].lease_token)
    claim = reclaim(case, session_factory)
    case["store"].finish_run(case["owner"], claim.run_id, "awaiting_input", "新的澄清", {}, expected_attempt=2, lease_token=claim.lease_token)
    snapshot = case["store"].snapshot(case["owner"], case["created"]["conversation_id"])
    assistants = [row for row in snapshot["messages"] if row["role"] == "assistant"]
    assert len(assistants) == 2 and assistants[0]["content"] == "旧正文"
    assert assistants[0]["status"] == "partial" and assistants[1]["content"] == "新的澄清"


async def test_b04_evidence_audit_is_durable_even_without_runtime_callback(run_case):
    case = run_case
    await case["engine"](Supplier()).run("检查任务")
    events = case["store"].events_after(case["owner"], case["claim"].run_id)
    checked = [row for row in events if row["type"] == "evidence.checked"]
    assert len(checked) == 1 and checked[0]["payload"]["semantic_support"] == "not_evaluated"
