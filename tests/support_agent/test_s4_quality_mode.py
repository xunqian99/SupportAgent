"""Quality mode should improve coverage without relaxing evidence boundaries."""

from copy import deepcopy
from types import SimpleNamespace
from uuid import uuid4

import pytest
from langgraph.checkpoint.memory import InMemorySaver

from techresearch import config
from techresearch.support.graph import build_support_graph
from techresearch.support.submitted_evidence import attached_records

from .test_s4_grounded_answer import CLAIM, DOC, QUESTION, deltas, make


def quality(records, **kwargs):
    engine, events = make(records, **kwargs)
    engine.provider.config = SimpleNamespace(support_quality_mode=True)
    engine.query_planning = True
    engine.retrieval_scheme = "hybrid_rerank"
    return engine, events


def test_quality_is_explicit_and_local_to_support():
    default = config.Settings(_env_file=None, support_quality_mode=False)
    assert config.support_chat_settings(default) is default
    cfg = config.Settings(_env_file=None, chat_model="existing", support_quality_mode=True)
    original = cfg.model_dump()
    chat = config.support_chat_settings(cfg)
    assert cfg.model_dump() == original
    assert chat.chat_model == "qwen4-max"
    assert chat.support_retrieval_scheme == "hybrid_rerank"
    assert config.compose_stream_parameters(chat)["thinking_budget"] == 1024
    assert config.decision_response_mode(chat) == "json_schema"
    assert chat.support_grounded_answers and chat.support_query_planning


def attach_neighbors(engine):
    calls = []

    async def neighbors(owner, seeds, *, limit):
        calls.append((owner, seeds, limit))
        hit = deepcopy(engine.retrieval.hits["manual"][0])
        text = "The deadline excludes processing time."
        hit["text"] = text
        hit["citation"].update(chunk_id="next", quote=text, start=200, end=200 + len(text))
        return [hit]

    engine.retrieval.neighbors = neighbors
    return calls


async def test_finish_extends_verified_context_with_remaining_slots_and_no_extra_decision():
    engine, events = quality([CLAIM + " [D1.1]", "时限不包括处理耗时 [D2.1]", "END"])
    calls = attach_neighbors(engine)
    result = await engine.run(QUESTION)
    assert calls == [("owner", [("v", "c")], 8)]
    assert result.steps == 2 and result.tool_calls == 2
    assert not any("数量审计" in gap for gap in result.gaps)
    assert result.answer == deltas(events) and "时限不包括处理耗时 [D2]" in result.answer
    assert result.citations[1]["supporting_quotes"][0]["start"] == 200
    assert any(p.get("strategy") == "adjacent" for k, p in events if k == "retrieval.completed")
    assert any(
        p.get("compose_format") == "support-grounded-v6" for k, p in events if k == "context.built"
    )


@pytest.mark.parametrize("mode", ["disabled", "exhausted", "tool", "no_query"])
async def test_no_new_neighbor_read_without_scope_or_budget(mode):
    engine, _ = quality([DOC, "END"], tool=mode == "tool")
    if mode == "disabled":
        engine.provider.config.support_quality_mode = False
    if mode == "no_query":
        engine.query_planning = False
    calls = attach_neighbors(engine)
    await engine.run(QUESTION, max_tool_calls=1 if mode == "exhausted" else 20)
    assert not calls


async def test_resume_retains_saved_context_with_original_answer_protocol():
    agent, _ = quality([CLAIM + " [D1.1]", "END"])
    calls = attach_neighbors(agent)
    saver = InMemorySaver()
    conf = {"configurable": {"thread_id": "quality-resume"}}
    graph = build_support_graph(agent, checkpointer=saver)
    await graph.ainvoke({"question": QUESTION}, conf, interrupt_before=["compose_stream"])
    agent.provider.config.support_quality_mode = False
    recovered = await build_support_graph(agent, checkpointer=saver).ainvoke(None, conf)
    assert len(calls) == 1
    assert recovered["grounded_format"] == "support-grounded-v6"
    assert recovered["tool_calls"] == 2
    assert CLAIM in recovered["result"]["answer"]


async def test_database_settings_do_not_inherit_defaults_from_an_unrelated_client():
    engine, _ = quality(
        ["连接池默认最多一百个连接 [D1.1]", "核对实际池容量和服务器连接限制 [CHECK]", "END"]
    )
    hit = engine.retrieval.hits["manual"][0]
    text = "Since redis-py 8.0, a ConnectionPool holds at most 100 connections by default."
    hit.update(title="redis-py / client", text=text)
    hit["citation"].update(quote=text, end=51 + len(text))
    result = await engine.run("数据库的 max_connections 和应用连接池大小如何对应？")
    assert "一百" not in result.answer and not result.citations
    assert "核对实际" in result.answer and result.gaps


async def test_requested_client_keeps_its_own_default():
    engine, _ = quality(["连接池默认最多 100 个连接 [D1.1]", "END"])
    hit = engine.retrieval.hits["manual"][0]
    text = "Since redis-py 8.0, a ConnectionPool holds at most 100 connections by default."
    hit.update(title="redis-py / client", text=text)
    hit["citation"].update(quote=text, end=51 + len(text))
    result = await engine.run("redis-py 8.0 的连接池默认容量？")
    assert "100" in result.answer and result.citations


async def test_conditional_default_value_cannot_become_a_universal_deadline():
    engine, _ = quality(["三百秒内无人接收则命令被丢弃 [D1.1]", "END"])
    hit = engine.retrieval.hits["manual"][0]
    text = "If using the default of 300 seconds, commands not picked up within 300 seconds are discarded."
    hit["text"] = text
    hit["citation"].update(quote=text, end=51 + len(text))
    result = await engine.run("控制命令会被丢弃吗？")
    assert "三百秒" not in result.answer and not result.citations


async def test_diagnostic_advice_survives_excess_manual_lines():
    lines = [
        f"配置项 task_timeout 用于{term} [D1.1]"
        for term in ("设置", "核查", "检查", "配置", "比对", "查看", "读取", "确认")
    ]
    engine, _ = quality(
        [*lines, "核对请运维补充服务日志 [CHECK]", "无法推断本次故障的原因 [LIMIT]", "END"]
    )
    task = str(uuid4())
    result = await engine.run(
        "怎样核对任务的执行进度？",
        provided_evidence={
            "recorded_http_response": {
                "http_status": 202,
                "body": {"id": task, "status": "accepted"},
            }
        },
    )
    assert "补充服务日志" in result.answer and "核对请" not in result.answer
    assert "无法推断" in result.answer and result.gaps
    assert len(result.answer.split("\n\n")) <= 8


TASK = "219077cd-6023-4fa9-8ed5-e23169c8f0a5"
LOG = f"2026-10-12T01:45:19.678190123Z [2026-10-12 01:45:19,678: ERROR/MainProcess] Hard time limit (9s) exceeded for sample.execute[{TASK}]"


def user_log(lines):
    return {
        "question": "任务超时前后发生了什么？",
        "confirmed_context": {"environment_id": "lab"},
        "provided_evidence": {
            "recorded_http_response": {
                "http_status": 202,
                "body": {"id": TASK, "status": "accepted", "accepted_at": "2026-10-12T01:44:59Z"},
            },
            "recorded_native_worker_error_lines": lines,
        },
    }


def test_native_deadline_has_its_own_timestamp_and_identity():
    text = attached_records(user_log([LOG]), quality=True)
    assert "据你提供" in text and "01:45:19.678190123Z" in text and "9 秒" in text
    assert "硬时间限制" in text and "因果" in text
    assert "sample.execute" not in text and "[O" not in text
    assert "硬时间限制" not in attached_records(user_log([LOG]))


@pytest.mark.parametrize(
    "line",
    [
        None,
        {},
        LOG + " exit",
        LOG.replace(TASK, str(uuid4())),
        LOG.replace("10-12", "02-30"),
        LOG.replace("01:45", "00:45"),
        LOG.replace("9s", "0s"),
        LOG.replace("9s", "9s [D3]"),
        LOG.replace("sample.execute", "x\nfoo"),
    ],
)
def test_unattributed_logs_are_not_used(line):
    assert not attached_records(user_log([line]), quality=True)


def test_mismatched_user_environment_cannot_set_a_deadline():
    packet = user_log([LOG])
    packet["provided_evidence"]["environment_id"] = "other"
    assert not attached_records(packet, quality=True)


async def test_excess_neighbors_still_report_the_true_count():
    engine, _ = quality([CLAIM + " [D1.1]", "END"])

    async def excess(owner, seeds, *, limit):
        return engine.retrieval.hits["manual"] * (limit + 2)

    engine.retrieval.neighbors = excess
    result = await engine.run(QUESTION)
    assert result.observations[-1]["document_retrieval"]["returned_count"] == 10
    assert any("实际返回超过" in gap for gap in result.gaps)


QUERIES = ["manual", "worker -Q", "timeout option", "execution time"]


def with_catalog(engine, queries=QUERIES):
    import json

    lookups = []
    original = engine.provider.generate

    async def titles(owner):
        lookups.append(owner)
        return ["Queues", "Queues", "https://private/page", "secret\nkey", "Clients"]

    async def generate(system, prompt, schema):
        if schema.__name__ == "QuerySet":
            engine.provider.prompts.append(json.loads(prompt))
            return schema(queries=queries)
        return await original(system, prompt, schema)

    engine.provider.generate = generate
    engine.retrieval.titles = titles
    for q in QUERIES[1:]:
        engine.retrieval.hits[q] = engine.retrieval.hits["manual"]
    return lookups


async def test_catalog_uses_one_decision_and_resumes_without_replanning():
    agent, events = quality([CLAIM + " [D1.1]", "END"])
    lookups = with_catalog(agent)
    saver = InMemorySaver()
    cfg = {"configurable": {"thread_id": "plan-resume"}}
    graph = build_support_graph(agent, checkpointer=saver)
    messages = [{"role": "user", "content": QUESTION, "message_id": "current"}]
    await graph.ainvoke({"question": QUESTION, "messages": messages}, cfg, interrupt_before=["execute"])
    agent.provider.config.support_quality_mode = False
    final = await build_support_graph(agent, checkpointer=saver).ainvoke(None, cfg)
    assert lookups == ["owner"]
    assert agent.provider.prompts == [{"question": QUESTION, "titles": ["Clients", "Queues"]}]
    assert [q for _, q, _ in agent.retrieval.calls] == QUERIES
    assert all(opts["limit"] == 6 and opts["include_titles"] for _, _, opts in agent.retrieval.calls)
    assert final["steps"] == 5 and final["tool_calls"] == 4
    assert final["grounded_format"] == "support-grounded-v9.2"
    assert CLAIM in final["result"]["answer"]
    assert sum(k == "decision" for k, _ in events) == 5
    assert all(v["total_sizing_tokens"] <= 12000 for k, v in events if k == "context.built")


async def test_catalog_reserves_slots_for_the_last_query_within_sixteen_hits():
    agent, _ = quality(["无法确定队列 [LIMIT]", "END"])
    with_catalog(agent)
    for q in QUERIES:
        hits = [deepcopy(agent.retrieval.hits["manual"][0]) for _ in range(6)]
        for n, hit in enumerate(hits):
            hit["citation"]["chunk_id"] = q + str(n)
        agent.retrieval.hits[q] = hits
    result = await agent.run(QUESTION)
    assert [opts.get("limit") for _, _, opts in agent.retrieval.calls] == [6, 6, 2, 2]
    assert result.steps == 5 and result.tool_calls == 4


@pytest.mark.parametrize("query", ["", "manual", "http://private", "x\nt", "pwd=secret", TASK])
async def test_invalid_expansions_never_reach_search(query):
    agent, _ = quality([CLAIM + " [D1.1]", "END"])
    lookups = with_catalog(agent, [*QUERIES[:3], query])
    result = await agent.run(QUESTION)
    assert lookups and agent.provider.prompts[0].get("titles")
    assert [q for _, q, _ in agent.retrieval.calls] == ["manual"]
    assert CLAIM in result.answer


@pytest.mark.parametrize("kwargs", [
    {"max_steps": 4}, {"max_tool_calls": 3}, {"provided_evidence": {}},
    {"messages": [{"role": "user", "content": "上个问题"}]},
    {"confirmed_context": {"environment_id": "confirmed"}},
])
async def test_no_title_lookup_for_unsupported_scope(kwargs):
    agent, _ = quality([CLAIM + " [D1.1]", "END"])
    lookups = with_catalog(agent)
    await agent.run(QUESTION, **kwargs)
    assert not lookups


@pytest.mark.parametrize("statement", ["仅能使用 -Q 参数", "必须设置 -Q"])
async def test_an_option_is_not_mandatory_or_exclusive(statement):
    agent, _ = quality([statement + " [D1.1]", "可使用 -Q 选择队列 [D1.1]", "END"])
    with_catalog(agent)
    result = await agent.run(QUESTION)
    assert "可使用 -Q" in result.answer
    assert statement not in result.answer and result.gaps


@pytest.mark.parametrize("code,accepted", [
    ("item.run_later(queue='main')", True), ("item.run_later ()", True),
    ("item.run_later_opt()", False), ("item.run_later = 1", False), ("item.run_Later()", False),
])
async def test_method_name_needs_the_exact_member_call_in_the_quote(code, accepted):
    agent, _ = quality(["可调用 run_later 指定队列 [D1.1]", "END"])
    with_catalog(agent)
    hit = agent.retrieval.hits["manual"][0]
    hit.update(text=code)
    hit["citation"].update(quote=code, end=51 + len(code))
    result = await agent.run("怎样延迟执行？")
    assert ("run_later" in result.answer) is accepted


async def test_forced_shutdown_is_a_mechanism_and_not_a_requirement():
    agent, _ = quality(["可用信号强制终止进程 [D1.1]", "强制要求使用此信号 [D1.1]", "END"])
    with_catalog(agent)
    hit = agent.retrieval.hits["manual"][0]
    text = "You can use a signal to force terminate a process."
    hit.update(text=text)
    hit["citation"].update(quote=text, end=51 + len(text))
    result = await agent.run("怎样结束进程？")
    assert "强制终止" in result.answer and "强制要求" not in result.answer


@pytest.mark.parametrize("question", ["请查询当前服务日志", "现在服务正常吗", "check live status"])
async def test_live_requests_keep_the_clarification_path(question):
    agent, _ = quality(["END"], actions=[{"kind": "clarify", "question": "请提供采样结果。"}])
    lookups = with_catalog(agent)
    result = await agent.run(question)
    assert not lookups and result.status == "awaiting_input"


async def test_request_noun_and_unknown_attribution_are_preserved():
    agent, _ = quality([
        "不能仅凭现有材料判断本次故障由谁引起 [LIMIT]",
        "核对请求环境与所属服务 [CHECK]", "核对请求编号与响应时间 [CHECK]", "END"
    ])
    with_catalog(agent)
    result = await agent.run("缺少变更记录时能判断是谁引起的吗？")
    assert "核对请求环境" in result.answer and "核对请求编号" in result.answer
    assert "不能仅凭现有材料判断本次故障由谁引起" in result.answer


async def test_automatic_effects_require_the_option_dependency():
    agent, _ = quality([
        "队列不存在则自动创建 [D1.1]",
        "能否自动创建取决于所选配置 [D1.1]", "END",
    ])
    with_catalog(agent)
    hit = agent.retrieval.hits["manual"][0]
    text = "It will automatically generate a queue (depending on the configured option)."
    hit.update(text=text)
    hit["citation"].update(quote=text, end=51 + len(text))
    result = await agent.run("未配置时会新建队列吗？")
    assert "不存在则自动" not in result.answer and "取决于" in result.answer


@pytest.mark.parametrize("use_brief", [True, False])
async def test_persisted_catalog_plan_uses_real_permits_and_verified_quotes(
    session_factory, users, tmp_path, support_sizing_counter, use_brief,
):
    from techresearch.support.checkpoints import SupportGraphPersistence
    from techresearch.support.events import SupportEventStore
    from techresearch.support.ingestion import IngestionService
    from techresearch.support.retrieval import SupportRetrievalService
    from techresearch.support.runtime import SupportRunRuntime

    from .test_s2_retrieval import FakeProvider
    from .test_s4_grounded_answer import QUOTE

    owner = users[0]
    ingestion = IngestionService(session_factory, tmp_path, counter=support_sizing_counter)
    job = ingestion.create_job(owner, "self://manual/" + uuid4().hex, "Manual",
                               QUOTE.encode(), "text/plain", idempotency_key=uuid4().hex)
    ingestion.run(job.id)
    store = SupportEventStore(session_factory)
    runtime = SupportRunRuntime(session_factory)
    run = store.append_user_message(owner, "手册", QUESTION, uuid4().hex)
    claim = runtime.claim(owner, run["run_id"])
    agent, _ = quality([CLAIM + " [D1.1]", "END"], owner=owner, counter=support_sizing_counter)
    with_catalog(agent)

    adapter = FakeProvider()
    if use_brief:
        agent.provider.config.support_decision_json_schema = True
        original = agent.provider.generate

        async def generate(system, prompt, schema):
            if schema.__name__ == "EvidenceBrief":
                return schema(facts=["D1.1 " + CLAIM], checks=[], boundary="")
            return await original(system, prompt, schema)

        agent.provider.generate = generate
    agent.provider.embed, agent.provider.rerank = adapter.embed, adapter.rerank
    agent.retrieval = SupportRetrievalService(session_factory, profile={
        "model": "test-embedding", "dimensions": 1024, "profile_version": "test-v1",
    })
    await agent.retrieval.index_version(owner, job.version_id, adapter)
    agent.persistence = SupportGraphPersistence(session_factory, claim)
    question, history = runtime.load_question(owner, run["run_id"], include_history=True)
    result = await runtime.execute(claim, agent, question, messages=history)
    assert agent.provider.prompts == [{"question": QUESTION, "titles": ["Manual"]}]
    assert result.answer == CLAIM + " [D1]。" and result.tool_calls == 5
    assert result.steps == 5 + int(use_brief)
    assert ("brief" in agent.provider.composed[0]["limits"]) == use_brief
    assert len(adapter.rerank_calls) == 4
    assert result.citations[0]["supporting_quotes"][0]["quote"] == QUOTE
