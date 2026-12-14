"""Only evidence-bound records can reach the user-facing stream."""

import asyncio
import json
from uuid import uuid4

import pytest
from langgraph.checkpoint.memory import InMemorySaver

from techresearch.support.agent import SupportReActEngine
from techresearch.support.events import SupportEventStore
from techresearch.support.graph import build_support_graph
from techresearch.support.reports import SupportReportService
from techresearch.support.runtime import SupportRunRuntime

from .test_s4_document_retrieval_plan import FINISH, Retrieval, retrieve
from .test_s4_evidence_coverage import CONTEXT, Counter, Provider, call

QUOTE = "A list of routers.\nThe default is 5 seconds for task_timeout.\nUse -Q to select queues."
PHRASE = "The default is 5 seconds for task_timeout."
CLAIM = "配置项 task_timeout 默认是 5 秒"
DOC = ["D1", PHRASE, CLAIM]
QUESTION = "task_timeout 的默认值和队列选择方式是什么？"


class LineProvider(Provider):
    def __init__(self, actions, records, *, interrupt=False):
        super().__init__(actions)
        self.records = records
        self.interrupt = interrupt
        self.closed = False

    async def stream_text(self, system, prompt):
        self.composed.append(json.loads(prompt))
        try:
            body = "\n".join(
                json.dumps(r, ensure_ascii=False) if type(r) is list else r for r in self.records
            )
            for i in range(0, len(body), 5):
                yield body[i : i + 5]
            if self.interrupt:
                raise RuntimeError("supplier private exception")
        finally:
            self.closed = True


class WorkerProbe:
    async def call(self, name, args):
        return {
            "status": "ok",
            "ping_responded": False,
            "queues_responded": False,
            "reachable": False,
            "response_state": "no_response",
            "queue_subscribed": None,
            "observed_at": "2026-12-10T10:00:00Z",
        }


def make(records, *, tool=False, interrupt=False, owner="owner", actions=None, counter=None):
    hits = {
        "manual": [
            {
                "text": QUOTE,
                "citation": {
                    "source_version_id": "v",
                    "chunk_id": "c",
                    "start": 51,
                    "end": 51 + len(QUOTE),
                    "page": None,
                    "quote": QUOTE,
                },
            }
        ]
    }
    actions = actions or [call() if tool else retrieve("manual"), FINISH]
    events = []
    provider = LineProvider(actions, records, interrupt=interrupt)
    agent = SupportReActEngine(
        provider,
        Retrieval(hits),
        WorkerProbe() if tool else None,
        owner_id=owner,
        counter=counter or Counter(),
        allowed_tools={"get_worker_status"} if tool else set(),
        event_hook=lambda k, v: events.append((k, v)),
    )
    agent.grounded_answers = True
    return agent, events


def deltas(events):
    return "".join(v["text"] for k, v in events if k == "message.delta")


async def test_stream_preserves_precise_witness_offsets_and_never_emits_the_protocol():
    engine, events = make([DOC, ["D1", "Use -Q to select queues.", "可用 -Q 选择队列"], "END"])
    result = await engine.run(QUESTION)
    assert result.status == "completed" and not result.gaps
    assert result.answer == deltas(events) and CLAIM in result.answer and "可用 -Q" in result.answer
    assert (
        '"D1"' not in result.answer and PHRASE not in result.answer and "END" not in result.answer
    )
    assert result.answer.count("[D1]") == 2
    assert len(result.citations) == 1 and result.citations[0]["quote"] == QUOTE
    citation = result.citations[0]
    assert len(citation["supporting_quotes"]) == 2
    for span in citation["supporting_quotes"]:
        assert QUOTE[span["start"] - 51 : span["end"] - 51] == span["quote"]
    assert engine.provider.closed and len(engine.provider.composed) == 1
    assert events[-1][1]["semantic_support"] == "not_evaluated"


@pytest.mark.parametrize(
    "bad",
    [
        ["D8", PHRASE, "危险片段"],
        ["D1", "invented words", "危险片段"],
        ["D1", "The default is 5 seconds", "危险片段 99 秒"],
        ["D1", PHRASE, "危险片段 -X"],
        ["D1", PHRASE, "危险片段 other_timeout"],
        ["D1", PHRASE, "危险片段 [O9]"],
        ["D1", PHRASE, "危险片段 [链接](https://invalid.test)"],
        ["D1", PHRASE, "危险片段，所以一定能成功投递"],
        ["D1", PHRASE, "危险片段\n另一个结论"],
        ["CHECK", "已证明危险片段"],
        ["LIMIT", "根因已确定为危险片段"],
        ["O1", "危险片段"],
        "危险片段",
        "危险片段" * 1400,
    ],
)
async def test_bad_claim_is_suppressed_before_delta_and_does_not_hide_valid_lines(bad):
    engine, events = make([bad, DOC, "END"])
    result = await engine.run(QUESTION)
    assert result.status == "partial" and result.gaps
    assert result.answer == deltas(events) and "危险片段" not in result.answer
    assert CLAIM in result.answer and len(result.citations) == 1
    assert "危险片段" not in str(events)


@pytest.mark.parametrize(
    "records",
    [
        [DOC],
        [DOC, "END", "private extra"],
        ['["D1", "private truncated'],
        ["END"],
        ["private text", "END"],
    ],
)
async def test_missing_terminal_untrusted_or_empty_output_is_not_a_success(records):
    agent, events = make(records)
    result = await agent.run(QUESTION)
    assert result.status == "partial" and result.gaps and result.answer
    assert "private" not in deltas(events)
    assert bool(result.citations) == (DOC in records)


async def test_interruption_cannot_publish_half_a_claim_or_retry():
    agent, events = make([DOC, '["D1","private'], interrupt=True)
    result = await agent.run(QUESTION)
    assert result.status == "partial" and result.gaps
    assert CLAIM in result.answer == deltas(events) and "private" not in str(events)
    assert agent.provider.closed and len(agent.provider.composed) == 1


async def test_runtime_summary_is_rendered_from_actual_data_and_cannot_include_model_conclusions():
    agent, events = make(
        [["O1", "停机"], ["O1"], ["CHECK", "核对同一任务的处理日志"], "END"], tool=True
    )
    result = await agent.run("Worker 没有返回，如何排查？", confirmed_context=CONTEXT)
    assert result.status == "partial" and "停机" not in deltas(events)
    assert "2026-12-10" in result.answer and "未收到" in result.answer
    assert "[O1]" in result.answer and "核对同一任务" in result.answer
    assert len(result.citations) == 1 and "supporting_quotes" not in result.citations[0]


async def test_resume_uses_saved_format_and_legacy_optout():
    memory = InMemorySaver()
    config = {"configurable": {"thread_id": "bounded-answer"}}
    engine, _ = make([DOC, "END"])
    graph = build_support_graph(engine, checkpointer=memory)
    await graph.ainvoke({"question": QUESTION}, config, interrupt_before=["compose_stream"])
    engine.grounded_answers = False
    resumed = await build_support_graph(engine, checkpointer=memory).ainvoke(None, config)
    assert CLAIM in resumed["result"]["answer"] and "END" not in resumed["result"]["answer"]
    plain, _ = make(["旧正文 [D1]。"])
    plain.grounded_answers = False
    assert (await plain.run(QUESTION)).answer == "旧正文 [D1]。"


async def test_cancel_stops_the_structured_stream():
    engine, _ = make([DOC, ["D1", "Use -Q to select queues.", "追加第二行"], "END"])
    cancel = asyncio.Event()
    result = await engine.run(
        QUESTION,
        cancel_event=cancel,
        event_hook=lambda k, v: cancel.set() if k == "message.delta" else None,
    )
    assert engine.provider.closed and not result.answer


async def test_runtime_selection_is_independent_of_supplier_prose():
    # Some providers copy a document's three-column format for a probe. Only
    # the selected ID is meaningful, never either string from the model.
    agent, events = make([["O1", "false data", "虚构状态"], "END"], tool=True)
    r = await agent.run("检查控制通道", confirmed_context=CONTEXT)
    assert "未收到" in r.answer and "[O1]" in r.answer
    assert "虚构" not in deltas(events) and "false data" not in deltas(events)


@pytest.mark.parametrize(
    "record",
    [
        ["CHECK", "请核对 abc_unknown=99，服务已经宕机"],
        ["LIMIT", "已证实服务宕机，无法确定何时重启"],
        ["D1", "Use -Q to select queues.", "队列选择保证成功投递"],
        ["D1", PHRASE, "支持 5 秒超时。根据经验一定会启动"],
    ],
)
async def test_auxiliary_records_cannot_smuggle_unsupported_claims(record):
    engine, events = make([DOC, record, "END"])
    result = await engine.run(QUESTION)
    assert result.status == "partial" and result.gaps
    assert all(value not in deltas(events) for value in ("宕机", "成功投递", "一定会"))


async def test_runtime_only_model_selects_ids_and_does_not_emit_language_or_wire_prefixes():
    engine, events = make(["O1", "END"], tool=True)
    r = await engine.run("检查控制通道", confirmed_context=CONTEXT)
    assert r.status == "completed" and r.answer == deltas(events)
    assert r.answer.count("[O1]") == 1 and "未收到" in r.answer


async def test_sql_report_and_snapshot_do_not_expose_raw_selection(
    session_factory, users, support_sizing_counter
):
    owner = users[0]
    store = SupportEventStore(session_factory)
    runtime = SupportRunRuntime(session_factory)
    question = "Worker 情况如何？"
    created = store.append_user_message(owner, "只读采样", question, uuid4().hex)
    claim = runtime.claim(owner, created["run_id"])
    agent, _ = make(
        [["O1", "private false"], ["O1"], "END"],
        tool=True,
        owner=owner,
        counter=support_sizing_counter,
    )
    result = await runtime.execute(claim, agent, question)
    report = SupportReportService(session_factory).create(owner, claim.run_id)
    snapshot = store.snapshot(owner, created["conversation_id"])
    assert result.status == "partial" and "[O1]" in result.answer
    assert report["data"]["answer"] == result.answer == snapshot["messages"][-1]["content"]
    assert "private false" not in str([report, snapshot, store.events_after(owner, claim.run_id)])
    assert result.gaps == report["data"]["gaps"]


@pytest.mark.parametrize(
    "record",
    [
        ["CHECK", "请核对 abc_unknown=99 的值"],
        ["CHECK", "核对 -X 参数"],
        ["CHECK", "请检查服务，服务已退出"],
        ["CHECK", "需要重启所有实例"],
        ["CHECK", "可直接运行 resetdb 命令"],
        ["LIMIT", "目前服务已恢复，无法确定是否为原任务"],
        ["LIMIT", "无法确认状态，因为队列已满"],
        ["LIMIT", "无法核实原因，可能是网络阻塞"],
        ["LIMIT", "无法判断。实际已宕机"],
        ["D1", PHRASE, "超时为 5 毫秒"],
        ["D1", PHRASE, "超时为 -5 秒"],
        ["D1", PHRASE, "超时为 5 分钟"],
        ["D1", PHRASE, "支持 task.retry 命令"],
        ["D1", PHRASE, "当前服务已恢复"],
        ["D1", PHRASE, "超时限额 5 秒。现场实际已超时"],
        ["D1", PHRASE, "超时为 5s 或 99ms"],
    ],
)
async def test_invalid_scope_unit_or_advice_is_filtered_before_writing(record):
    engine, events = make([record, DOC, "END"])
    result = await engine.run(QUESTION)
    assert result.status == "partial" and result.gaps
    assert deltas(events) == result.answer == CLAIM + " [D1]。"


@pytest.mark.parametrize(
    ("excerpt", "translation"),
    [
        ("Returns HTTP202 on success", "成功后返回 HTTP 202"),
        ("Default: 120.0 seconds.", "默认为 120 秒"),
        ("Wait at most 15 ms", "最多等待 15 毫秒"),
        ("Use a one second timeout.", "使用 1 秒超时"),
    ],
)
def test_equivalent_display_of_http_codes_and_time_intervals(excerpt, translation):
    from techresearch.support.grounded_answer import _document

    entry = {"citation": {"quote": excerpt, "start": 100}}
    assert _document(entry, excerpt, translation) == {
        "start": 100,
        "end": 100 + len(excerpt),
        "quote": excerpt,
    }


async def test_helpful_advice_deduplication_and_partial_for_advice_only():
    check = ["CHECK", "请核对 task_timeout 配置"]
    agent, _ = make([check, check, ["CHECK", "查看相关日志"], "END"])
    result = await agent.run(QUESTION)
    assert result.status == "partial" and result.gaps
    assert result.answer == "建议核对 task_timeout 配置。\n\n建议查看相关日志。"


async def test_runtime_tool_errors_describe_the_probe_only():
    engine, _ = make(["O1", "END"], tool=True)

    async def failure(*_):
        return {
            "status": "error",
            "error_code": "probe_timeout",
            "message": "私有信息",
            "observed_at": "2026-12-10T10:00:00Z",
        }

    engine.tools.call = failure
    result = await engine.run("Worker 有没有响应？", confirmed_context=CONTEXT)
    assert "探针超时" in result.answer and "私有" not in result.answer
    assert "无法" in result.answer and "[O1]" in result.answer


async def test_saved_document_span_matches_sql_snapshot_and_dual_export(
    session_factory, users, tmp_path, support_sizing_counter
):
    from sqlalchemy import select

    from techresearch.storage import SupportArtifact, SupportChunk
    from techresearch.support.ingestion import IngestionService

    owner = users[0]
    ingestion = IngestionService(session_factory, tmp_path, counter=support_sizing_counter)
    job = ingestion.create_job(
        owner,
        "self://span/" + uuid4().hex,
        "Manual",
        ("📕 Manual\n" + QUOTE).encode(),
        "text/plain",
        idempotency_key=uuid4().hex,
    )
    ingestion.run(job.id)
    with session_factory() as session:
        row = session.scalar(select(SupportChunk).where(SupportChunk.version_id == job.version_id))
        artifact = session.scalar(
            select(SupportArtifact).where(
                SupportArtifact.version_id == job.version_id, SupportArtifact.kind == "parsed"
            )
        )
    hit = {
        "text": row.text,
        "citation": {
            "source_version_id": job.version_id,
            "artifact_id": artifact.id,
            "chunk_id": row.id,
            "start": row.start,
            "end": row.end,
            "quote": row.text,
            "page": row.page,
            "provenance": row.provenance,
        },
    }
    store = SupportEventStore(session_factory)
    runtime = SupportRunRuntime(session_factory)
    created = store.append_user_message(owner, "原句取证", QUESTION, uuid4().hex)
    claim = runtime.claim(owner, created["run_id"])
    agent, _ = make([DOC, "END"], owner=owner, counter=support_sizing_counter)
    agent.retrieval = Retrieval({"manual": [hit]})
    result = await runtime.execute(claim, agent, QUESTION)
    assert result.status == "completed" and result.answer == CLAIM + " [D1]。"
    report = SupportReportService(session_factory).create(owner, claim.run_id)
    message = store.snapshot(owner, created["conversation_id"])["messages"][-1]
    assert message["citations"] == report["data"]["citations"] == result.citations
    start = row.start + row.text.index(PHRASE)
    assert result.citations[0]["supporting_quotes"] == [
        {"start": start, "end": start + len(PHRASE), "quote": PHRASE}
    ]
    for fmt in ("markdown", "html"):
        exported = report[fmt]
        assert "引用原句" in exported and f"{start}:{start + len(PHRASE)}" in exported
        assert PHRASE in exported and "A list of routers." in exported


def test_export_checks_span_against_context_and_escapes_markup():
    from techresearch.support.reports import _render_html, _render_markdown

    citation = {
        "kind": "document",
        "quote": "📗<b>line\nnext</b>",
        "start": 0,
        "end": 17,
        "supporting_quotes": [
            {"quote": "<b>line\nnext</b>", "start": 1, "end": 17},
            {"quote": "伪造", "start": 1, "end": 3},
            None,
            {"start": 0},
        ],
    }
    data = {
        "question": "?",
        "answer": "回答",
        "status": "completed",
        "observations": [],
        "citations": [citation],
    }
    html = _render_html("测试", data, "now")
    md = _render_markdown("测试", data, "now")
    assert "引用原句" in html and "&lt;b&gt;" in html and "<b>" not in html
    assert "引用原句" in md and "1:17" in md
    assert "伪造" not in html + md
    assert "范围：0:17" in html


async def test_only_scoped_response_identity_and_explicit_times_are_published():
    task_id = str(uuid4())
    stamp = "2026-12-02T00:08:00+08:00"
    engine, events = make(["USER", "END"], actions=[FINISH])
    response = {
        "http_status": 200,
        "body": {
            "id": task_id,
            "accepted_at": stamp,
            "started_at": "2026-12-02T00:00:01",
            "finished_at": "2026-12-02T00:09:00Z[O99]",
            "result": "私有字段",
        },
    }
    answer = await engine.run(
        "如何核对业务时间？", provided_evidence={"recorded_http_response": response}
    )
    assert task_id in answer.answer and stamp in answer.answer == deltas(events)
    assert all(
        phrase not in answer.answer
        for phrase in ("复核通过", "00:00:01", "00:09", "O99", "私有字段")
    )
    engine, _ = make(["USER", "END"], actions=[FINISH])
    response["body"]["id"] = "伪造编号"
    answer = await engine.run(
        "如何核对业务时间？", provided_evidence={"recorded_http_response": response}
    )
    assert (
        "HTTP 200" in answer.answer and "伪造" not in answer.answer and stamp not in answer.answer
    )


async def test_unknowns_and_negative_conditions_are_not_treated_as_positive_claims():
    agent, _ = make(
        [
            "O1",
            ["LIMIT", "无法确认原任务是否已完成"],
            ["CHECK", "建议核对同一任务是否已恢复"],
            "END",
        ],
        tool=True,
    )
    answer = await agent.run("如何看原任务状态？", confirmed_context=CONTEXT)
    assert "是否已完成" in answer.answer and "核对同一任务是否已恢复" in answer.answer


@pytest.mark.parametrize(
    "overrides",
    [
        {"queue_subscribed": True},
        {"observed_at": "2026-12-01T00:09:00+08:00"},
        {"environment_id": "outside"},
        {"error_code": "probe_timeout"},
    ],
)
async def test_inconsistent_worker_samples_cannot_produce_a_state_statement(overrides):
    from techresearch.support.answer_observations import _sample

    sample = await WorkerProbe().call(None, {})
    entry = {
        "tool_name": "get_worker_status",
        "environment_id": "demo",
        "observed_at": sample["observed_at"],
    }
    assert _sample(entry, {**entry, "result": {**sample, **overrides}}, []) is None


async def test_failed_probe_is_never_published_as_a_complete_diagnosis():
    engine, _ = make(["O1", "END"], tool=True)

    async def unavailable(*_):
        return {
            "status": "error",
            "error_code": "probe_unavailable",
            "observed_at": "2026-12-10T10:00:00Z",
        }

    engine.tools.call = unavailable
    result = await engine.run("检查 Worker 控制响应", confirmed_context=CONTEXT)
    assert result.status == "partial" and result.gaps and "[O1]" in result.answer


@pytest.mark.parametrize("planning", [False, True])
async def test_manual_query_planning_reuses_the_decision_and_preserves_original_names(planning):
    engine, _ = make([DOC, "END"])
    engine.query_planning = planning
    systems = []
    generate, stream = engine.provider.generate, engine.provider.stream_text

    async def decide(system, prompt, schema):
        systems.append(system)
        return await generate(system, prompt, schema)

    def compose(system, prompt):
        assert "O2" not in system and "recorded_http_response" not in system
        return stream(system, prompt)

    engine.provider.generate, engine.provider.stream_text = decide, compose
    answer = await engine.run(QUESTION)
    assert answer.status == "completed" and len(systems) == 2
    assert all(("英文术语" in system) is planning for system in systems)
    assert len(engine.retrieval.calls) == 1


async def test_pair_of_anchors_must_resolve_to_one_continuous_span():
    engine, _ = make([["D1", "The default", "task_timeout.", CLAIM], "END"])
    result = await engine.run(QUESTION)
    assert result.status == "completed" and CLAIM in result.answer
    first = result.citations[0]["supporting_quotes"][0]
    assert first["quote"] == PHRASE and first["start"] == QUOTE.index(PHRASE) + 51
    assert first["end"] == first["start"] + len(PHRASE)


@pytest.mark.parametrize(
    "first,last",
    [
        ("The default", "timeout is wrong"),
        ("task_timeout.", "The default"),
        ("list", "task_timeout."),
        ("The default", "default is"),
        ("The default", "task_timeout."),
    ],
)
async def test_invalid_ambiguous_or_reversed_anchors_never_fill_the_gap(first, last):
    engine, events = make([["D1", first, last, "未验证的内容"], "END"])
    hit = engine.retrieval.hits["manual"][0]
    hit["text"] = QUOTE + "\n" + QUOTE
    hit["citation"].update(quote=hit["text"], end=51 + len(hit["text"]))
    result = await engine.run(QUESTION)
    assert result.status == "partial" and "未验证的内容" not in deltas(events)
    assert not result.citations


@pytest.mark.parametrize(
    "record",
    [
        ["CHECK", "检查进程（如 ps aux | grep app ）"],
        ["CHECK", "查看目标（如 celery inspect registered）"],
        ["CHECK", "核对结果后重启实例"],
        ["D1", "Use -Q to select queues.", "worker 省略参数时使用默认配置"],
        ["D1", "Use -Q to select queues.", "必须使用 -Q 才能消费队列"],
        ["D1", "Use -Q to select queues.", "运行 worker -Xfoo=42"],
    ],
)
async def test_example_code_cannot_become_a_required_setting_or_an_unsupported_command(record):
    engine, _ = make([record, DOC, "END"])
    result = await engine.run(QUESTION)
    assert result.status == "partial" and result.answer == CLAIM + " [D1]。"


async def test_omitted_probes_stay_attributable_without_model_guesses():
    engine, events = make([["CHECK", "核对目标进程和诊断时间"], "END"], tool=True)
    result = await engine.run(
        "查询 Worker 状态",
        confirmed_context=CONTEXT,
        provided_evidence={
            "recorded_http_response": {"http_status": 202, "body": {"status": "pending"}}
        },
    )
    assert result.status == "partial" and result.gaps
    assert "未收到" in result.answer == deltas(events) and "[O1]" in result.answer
    assert "HTTP 202" in result.answer and len(result.citations) == 1
    assert result.citations[0]["tool_name"] == "get_worker_status"
    assert len(engine.provider.composed) == 1


async def test_worker_service_and_control_tool_have_the_same_evidence_boundary():
    from techresearch.support.answer_observations import _sample

    result = await WorkerProbe().call(None, {})
    service = {
        "tool_name": "get_service_health",
        "environment_id": "imaging",
        "observed_at": result["observed_at"],
        "kind": "runtime",
        "id": "O1",
    }
    args = {"service_id": "worker", "environment_id": "imaging"}
    observation = {**service, "arguments": args, "result": {**result, "service": "worker"}}
    text = _sample(service, observation, None)
    assert "未收到" in text and "控制" in text and "不可达" not in text
    observation["result"]["queue_subscribed"] = True
    assert _sample(service, observation, None) is None


async def test_duplicate_statement_only_keeps_the_span_actually_displayed():
    engine, events = make([DOC, ["D1", QUOTE, CLAIM], "END"])
    result = await engine.run(QUESTION)
    assert result.answer == deltas(events) == CLAIM + " [D1]。"
    assert [q["quote"] for q in result.citations[0]["supporting_quotes"]] == [PHRASE]


async def test_incomplete_stream_does_not_attach_a_quote_to_an_unpublished_statement():
    # The same document may supply several claims. Only one makes it to the sink.
    engine, _ = make([DOC, ["D1", "Use -Q to select queues.", "用 -Q 选择队列"], "END"])

    from techresearch.support.answer import SupportEvidenceCatalog

    class HalfSink:
        catalog = SupportEvidenceCatalog(None, "owner")

        async def collect(self, source):
            first = await anext(source)
            await anext(source)
            await source.aclose()
            return {"content": first, "status": "partial", "gaps": ["中断"], "message_id": "m"}

    engine.answer_sink = HalfSink()
    result = await engine.run(QUESTION)
    assert result.status == "partial" and result.answer == CLAIM + " [D1]。"
    assert [q["quote"] for q in result.citations[0]["supporting_quotes"]] == [PHRASE]
