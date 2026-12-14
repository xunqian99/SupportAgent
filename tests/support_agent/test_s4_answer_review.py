"""Exercise evidence checks with real graph routing and controlled suppliers."""

import json
from uuid import uuid4

import pytest
from sqlalchemy import select

from techresearch.providers import ProviderError
from techresearch.storage import SupportCallReservation
from techresearch.support.agent import SupportReActEngine
from techresearch.support.answer_review import review_packet, rule_gaps
from techresearch.support.checkpoints import SupportGraphJournal
from techresearch.support.events import SupportEventStore
from techresearch.support.graph import build_support_graph
from techresearch.support.reports import SupportReportService
from techresearch.support.runtime import SupportRunRuntime

from .test_s4_document_retrieval_plan import FINISH, Retrieval, batch, retrieve
from .test_s4_structured_repair import Provider

CHECK = {"kind": "call_tool", "tool_name": "get_worker_status", "arguments": {"environment_id": "lab"}}
QUESTION = "检查采样依据"
GOOD = {"paragraph": 1, "verdict": "supported"}


class Tools:
    async def call(self, name, arguments):
        return {"status": "ok", "observed_at": "2026-12-10T10:00:00Z", "response_state": "no_response"}


class Model(Provider):
    async def stream_text(self, system, prompt):
        self.stream_requests.append(json.loads(prompt))
        yield self.answer


def subject(counter, answer, actions, mode="rules", owner="owner"):
    provider = Model(actions)
    provider.answer = answer
    events = []
    engine = SupportReActEngine(
        provider, Retrieval({"手册": batch("manual", 1)}), Tools(), owner_id=owner, counter=counter,
        allowed_tools={"get_worker_status"}, event_hook=lambda kind, payload: events.append((kind, payload)),
    )
    engine.answer_review = mode
    return engine, events


@pytest.mark.parametrize(("claim", "gap"), [
    ("Worker 进程已经停止 [O1]。", "探针"),
    ("进程已宕机 [O1]。", "探针"),
    ("未收到控制响应，不能断言 Worker 进程已经停止 [O1]。", None),
    ("尚需区分是进程崩溃、网络隔离，还是探针超时 [O1]。", None),
    ("进程退出时探针通常返回空结构 [O1]。", None),
    ("检查失败（如探针服务宕机、配置缺失）[O1]。", None),
    ("本次未收到 Worker 响应 [O1]。", None),
])
async def test_probe_scope(claim, gap, support_sizing_counter):
    engine, events = subject(support_sizing_counter, claim, [CHECK, FINISH])
    result = await engine.run(QUESTION)
    assert result.answer == claim and result.citations[0]["id"] == "O1"
    assert result.status == ("partial" if gap else "completed")
    if gap:
        assert any(gap in reason and "第 1 段" in reason for reason in result.gaps)
    assert len(engine.provider.requests) == 2
    assert events[-1][1]["semantic_support"] == "not_evaluated"


@pytest.mark.parametrize("claim", ["根据历史归档，当前服务不可用。", "当前 API 服务已宕机 [D1]。"])
async def test_old_or_document_evidence_cannot_confirm_live_status(claim, support_sizing_counter):
    actions = [retrieve("手册"), FINISH] if "D1" in claim else [FINISH]
    engine, _ = subject(support_sizing_counter, claim, actions)
    result = await engine.run(QUESTION)
    assert result.status == "partial" and "当前" in result.gaps[0]


@pytest.mark.parametrize("review", [
    ProviderError("private-error"), {"checks": [GOOD, GOOD]}, {"checks": []},
    {"checks": [{"paragraph": 2, "verdict": "supported"}]},
    {"checks": [{"paragraph": True, "verdict": "supported"}]},
])
async def test_invalid_review_is_not_approval(review, support_sizing_counter):
    engine, events = subject(support_sizing_counter, "摘要。", [FINISH, review], "model")
    result = await engine.run(QUESTION)
    assert result.answer == "摘要。" and result.status == "partial"
    assert events[-1][1]["semantic_support"] == "unverified"
    assert "复核" in result.gaps[0] and "private-error" not in str(events)


async def test_model_checks_only_current_evidence_and_each_paragraph(support_sizing_counter):
    answer = "本次未响应 [O1]。\n\n总耗时 4.22 秒。"
    review = {"checks": [GOOD, {"paragraph": 2, "verdict": "time"}]}
    engine, events = subject(support_sizing_counter, answer, [CHECK, FINISH, review], "model")
    result = await engine.run(QUESTION, messages=[{"role": "user", "content": "private-history"}])
    assert result.answer == answer and result.status == "partial"
    assert "第 2 段" in result.gaps[0] and "时间" in result.gaps[0]
    assert events[-1][1]["semantic_support"] == "flagged"
    sent = engine.provider.requests[-1][-1]["content"]
    assert "private-history" not in sent and "no_response" in sent and "O1" in sent
    assert len(engine.provider.requests) == 3


async def test_no_budget_or_oversized_input_keeps_draft(support_sizing_counter):
    for answer, steps in [("第一段", 1), ("工" * 30000, 2)]:
        engine, events = subject(support_sizing_counter, answer, [FINISH], "model")
        result = await engine.run(QUESTION, max_steps=steps)
        assert result.answer == answer and result.status == "partial"
        assert events[-1][1]["semantic_support"] == "unverified"
        assert len(engine.provider.requests) == 1


async def test_review_replay_charges_one_decision(session_factory, users, support_sizing_counter):
    owner = users[0]
    created = SupportEventStore(session_factory).append_user_message(owner, "复核", QUESTION, uuid4().hex)
    claim = SupportRunRuntime(session_factory).claim(owner, created["run_id"])
    engine, _ = subject(support_sizing_counter, "未能判断。", [FINISH, {"checks": [GOOD]}], "model", owner)
    engine.bind_storage(session_factory, claim)
    journal = SupportGraphJournal(session_factory, claim)
    graph = build_support_graph(engine, journal=journal)
    for _ in range(2):
        assert (await graph.ainvoke({"question": QUESTION}))["result"]["status"] == "completed"
    assert len(engine.provider.requests) == 2
    assert (await engine.dispatcher.snapshot())["decision_calls"] == 2
    with session_factory() as session:
        rows = list(session.scalars(select(SupportCallReservation).where(SupportCallReservation.run_id == claim.run_id)))
        assert len(rows) == 3 and all(row.status == "succeeded" for row in rows)


async def test_review_warning_in_partial_snapshot_and_exports(session_factory, users, support_sizing_counter):
    owner = users[0]
    created = SupportEventStore(session_factory).append_user_message(owner, "复核", QUESTION, uuid4().hex)
    runtime = SupportRunRuntime(session_factory)
    claim = runtime.claim(owner, created["run_id"])
    engine, _ = subject(support_sizing_counter, "总耗时 4.22 秒。", [
        FINISH, {"checks": [{"paragraph": 1, "verdict": "time"}]},
    ], "model", owner)
    result = await runtime.execute(claim, engine, QUESTION)
    snapshot = SupportEventStore(session_factory).snapshot(owner, created["conversation_id"])
    report = SupportReportService(session_factory).create(owner, claim.run_id)
    assert result.status == "partial" and result.gaps
    assert report["data"]["gaps"] == snapshot["runs"][0]["gaps"] == result.gaps
    assert all(result.gaps[0] in report[key] for key in ("html", "markdown"))


def test_unrelated_task_and_missing_finish_are_independent_checks():
    first, second = str(uuid4()), str(uuid4())
    entry = {"observation_id": "a", "id": "O1", "kind": "runtime"}
    row = {"kind": "tool", "observation_id": "a", "tool_name": "get_recent_logs",
           "log_entries": [{"value": {"task_id": second, "event": "task.started"}}]}
    answer = f"任务 {first} 已开始执行 [O1]。\n\n总耗时约 4.22 秒 [O1]。"
    gaps = rule_gaps(review_packet(QUESTION, answer, [entry], [row]))
    assert len(gaps) == 2 and "任务" in gaps[0] and "时间" in gaps[1]
    row["log_entries"].append({"value": {"task_id": first, "event": "task.finished"}})
    assert not rule_gaps(review_packet(QUESTION, answer, [entry], [row]))


def test_worker_summary_and_read_only_connection_do_not_prove_business_outcomes():
    entries = [{"observation_id": str(i), "id": f"O{i}", "kind": "runtime"} for i in range(1, 4)]
    tools = [("get_worker_status", {"response_state": "no_response"}),
             ("check_database_connection", {"read_only": True, "reachable": True}),
             ("get_queue_status", {"depth": 1})]
    observations = [{"kind": "tool", "observation_id": str(i), "tool_name": name, "result": result}
                    for i, (name, result) in enumerate(tools, 1)]
    draft = ("当前已有明确证据表明 Worker 不可用。\n\n本次无控制响应 [O1]。\n"
             "数据库只读连接成功 [O2]，说明结果写入通路未中断，但无法确认任务是否已运行。\n"
             "队列深度为 1 [O3]，证实消息已成功入队。")
    gaps = rule_gaps(review_packet(QUESTION, draft, entries, observations))
    assert len(gaps) == 3 and "探针" in gaps[0] and "写入" in gaps[1] and "入队" in gaps[2]
    safe = "本次未取得 Worker 回复 [O1]。\n仅验证了数据库只读连接 [O2]。\n队列深度为 1 [O3]。"
    assert not rule_gaps(review_packet(QUESTION, safe, entries, observations))


async def test_model_cannot_turn_a_historical_comparison_into_a_claim_about_now(support_sizing_counter):
    review = {"checks": [{"paragraph": 1, "verdict": "historical"}]}
    engine, events = subject(support_sizing_counter, "根据历史观察，任务总耗时约 4.22 秒。", [FINISH, review], "model")
    result = await engine.run(QUESTION)
    assert result.status == "partial" and events[-1][1]["semantic_support"] == "flagged"
    assert "当前状态" not in str(result.gaps)


async def test_review_can_resume_without_prior_tokenizer(support_sizing_counter):
    from langgraph.checkpoint.memory import InMemorySaver

    engine, _ = subject(support_sizing_counter, "证据不足。", [FINISH, {"checks": [GOOD]}], "model")
    saver = InMemorySaver()
    config = {"configurable": {"thread_id": "resume-check"}}
    graph = build_support_graph(engine, checkpointer=saver)
    await graph.ainvoke({"question": QUESTION}, config, interrupt_before=["validate_evidence"])
    engine.counter = None
    state = await build_support_graph(engine, checkpointer=saver).ainvoke(None, config)
    assert state["result"]["status"] == "completed" and len(engine.provider.requests) == 2


async def test_unknown_review_result_is_never_resent(session_factory, users, support_sizing_counter):
    from techresearch.support.errors import CallStorageUnavailable

    class LostReceipt(SupportGraphJournal):
        def commit(self, key, request, result, events):
            if key == "answer.review":
                raise CallStorageUnavailable()
            return super().commit(key, request, result, events)

    owner = users[0]
    created = SupportEventStore(session_factory).append_user_message(owner, "恢复复核", QUESTION, uuid4().hex)
    claim = SupportRunRuntime(session_factory).claim(owner, created["run_id"])
    engine, _ = subject(support_sizing_counter, "缺少直接证据。", [FINISH, {"checks": [GOOD]}], "model", owner)
    engine.bind_storage(session_factory, claim)
    graph = build_support_graph(engine, journal=LostReceipt(session_factory, claim))
    with pytest.raises(CallStorageUnavailable):
        await graph.ainvoke({"question": QUESTION})
    restored = build_support_graph(engine, journal=SupportGraphJournal(session_factory, claim))
    result = (await restored.ainvoke({"question": QUESTION}))["result"]
    assert result["status"] == "partial" and "复核" in result["gaps"][0]
    assert len(engine.provider.requests) == 2 and (await engine.dispatcher.snapshot())["decision_calls"] == 2


@pytest.mark.parametrize("citation", ["[provided_history, package_id=abc]", "[O1, index=2]", "[observation_id=abc]"])
async def test_non_catalog_labels_cannot_certify_claims(citation, support_sizing_counter):
    engine, _ = subject(support_sizing_counter, f"本次无响应 [O1]。\n\n历史上发生故障 {citation}。", [CHECK, FINISH])
    result = await engine.run(QUESTION)
    assert result.status == "partial" and any("第 2 段" in gap and "编号" in gap for gap in result.gaps)
    assert len(result.citations) == 1
