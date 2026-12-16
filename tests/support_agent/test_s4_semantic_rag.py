"""The production graph and candidate SQL with deterministic, offline suppliers."""

import json

import pytest
from langgraph.checkpoint.memory import InMemorySaver

from techresearch.config import Settings, support_chat_settings
from techresearch.support.agent import SupportReActEngine
from techresearch.support.graph import build_support_graph
from techresearch.support.retrieval import SupportRetrievalService

from .test_s2_keyword_fallback import QUERY_VECTOR, LocalQueryProvider, seed
from .test_s4_evidence_coverage import Counter
from .test_s4_grounded_answer import deltas

PROFILE = SupportRetrievalService.profile
QUESTION = "React Router 的路由怎么配置？"
QUOTE = "React Router uses routes and nested layouts."
FACT = "React Router 支持嵌套路由 [D1.1]\nEND"


def decision(strategy="direct", *queries, intent="document"):
    return {"intent": intent, "strategy": strategy, "queries": list(queries)}


class Provider(LocalQueryProvider):
    embedding_profile = PROFILE

    def __init__(self, config, plan, reply):
        super().__init__()
        self.config, self.plan, self.reply = config, plan, reply
        self.plans, self.streams = [], []

    async def generate(self, system, prompt, schema):
        self.plans.append((system, json.loads(prompt), schema.__name__))
        if "evidence_requirements" in schema.model_fields:
            return schema.model_validate({"evidence_requirements": [], "missing_evidence": [], **self.plan})
        return schema.model_validate(self.plan)

    async def stream_text(self, system, prompt):
        self.streams.append((system, json.loads(prompt)))
        for index in range(0, len(self.reply), 6):
            yield self.reply[index:index + 6]


def make(sessions, owner, plan, reply=FACT, **options):
    cfg = support_chat_settings(Settings(_env_file=None, **{"support_quality_mode": True, **options}))
    provider = Provider(cfg, plan, reply)
    events = []
    agent = SupportReActEngine(
        provider, SupportRetrievalService.from_config(sessions, cfg), None,
        owner_id=owner, counter=Counter(), event_hook=lambda kind, payload: events.append((kind, payload)),
        retrieval_scheme=cfg.support_retrieval_scheme, query_planning=cfg.support_query_planning,
        grounded_answers=cfg.support_grounded_answers, answer_review=cfg.support_answer_review,
    )
    return agent, provider, events


@pytest.mark.parametrize("question,plan", [
    (QUESTION, decision()),
    ("Celery 的 control_exchange 缺省值是啥？", decision("hypothetical", "control_exchange default")),
    ("Celery 的 control_exchange 默认值是什么？", decision("hypothetical", "control_exchange default")),
    ("How are the two APIs related?", decision("subquestions", "create API", "read API")),
    ("这个页面为什么会空白？", decision("step_back", "React Router nested layouts")),
])
async def test_one_decision_batch_and_rerank_with_original_question(session_factory, users, question, plan):
    owner = users[0]
    seed(session_factory, owner, [(QUOTE, QUERY_VECTOR)], profile=PROFILE)
    engine, provider, events = make(session_factory, owner, plan)
    result = await engine.run(question, max_steps=1, max_tool_calls=1)
    assert len(provider.plans) == 1 and provider.plans[0][2] == "RetrievalPlan"
    assert provider.embed_calls == [[question, *plan["queries"]]]
    assert len(provider.rerank_calls) == 1 and provider.rerank_calls[0][0] == question
    assert result.steps == result.tool_calls == 1
    assert result.answer == deltas(events)
    assert result.observations[0]["retrieval_strategy"] == plan["strategy"]
    assert all(q not in str(provider.streams) for q in plan["queries"])
    if question == QUESTION:
        assert "celery" not in str([provider.plans, provider.streams, provider.embed_calls]).lower()
        assert result.status == "completed" and "嵌套路由 [D1]" in result.answer
        assert result.citations[0]["supporting_quotes"][0]["quote"] == QUOTE


async def test_general_turn_with_history_does_not_query_corpus(session_factory, users):
    agent, provider, _ = make(session_factory, users[0], decision(intent="general"), "欢迎回来！")
    history = [{"role": "user", "content": "你好", "message_id": "m1"}]
    result = await agent.run("又见面了", messages=history)
    assert result.answer == "欢迎回来！" and not result.citations
    assert not provider.embed_calls and not provider.rerank_calls
    assert all("你好" in str(data) for data in [provider.plans, provider.streams])


@pytest.mark.parametrize("intent", ["missing", "clarify"])
async def test_unavailable_observation_or_ambiguous_referent_asks_before_calling_tools(session_factory, users, intent):
    agent, provider, _ = make(session_factory, users[0], decision(intent=intent))
    result = await agent.run("刚才那个指标的最大值是多少？")
    assert result.status == "awaiting_input" and result.question
    assert not provider.streams and not provider.embed_calls


@pytest.mark.parametrize("bad", [
    decision("subquestions", "abc", "ABC"), decision("direct", "override"),
    decision("step_back", "password:abc"), decision("hypothetical", "a", "b"),
    decision("invalid"), {"queries": ["bad"]},
])
async def test_invalid_expansion_falls_back_to_original_once(session_factory, users, bad):
    agent, provider, _ = make(session_factory, users[0], bad)
    result = await agent.run(QUESTION)
    assert len(provider.plans) == 1 and provider.embed_calls == [[QUESTION]]
    assert not provider.streams and not provider.rerank_calls
    assert result.status == "partial" and result.gaps and not result.citations


async def test_checkpoint_preserves_plan_and_avoids_second_decision(session_factory, users):
    agent, provider, _ = make(session_factory, users[0], decision("step_back", "nested layouts"))
    saver = InMemorySaver()
    conf = {"configurable": {"thread_id": "semantic-replay"}}
    graph = build_support_graph(agent, checkpointer=saver)
    await graph.ainvoke({"question": QUESTION}, conf, interrupt_before=["execute"])
    provider.config.support_rag_pipeline = "legacy"
    restored = await build_support_graph(agent, checkpointer=saver).ainvoke(None, conf)
    assert len(provider.plans) == 1 and provider.embed_calls == [[QUESTION, "nested layouts"]]
    assert restored["result"]["status"] == "partial"


@pytest.mark.parametrize("plan,reranks", [
    (decision(), 0),
    (decision("subquestions", "layout routes", "index routes"), 1),
])
async def test_auto_rerank_uses_actual_plan_not_topic_dictionary(session_factory, users, plan, reranks):
    owner = users[0]
    seed(session_factory, owner, [(QUOTE, QUERY_VECTOR)], profile=PROFILE)
    agent, provider, _ = make(session_factory, owner, plan, support_quality_mode=False, support_retrieval_scheme="auto")
    await agent.run(QUESTION)
    assert len(provider.rerank_calls) == reranks


async def test_code_syntax_does_not_trigger_privacy_clarification(session_factory, users):
    agent, provider, _ = make(session_factory, users[0], decision())
    question = 'React Router 里面\n<Route path="a"> 怎么写？'
    await agent.run(question)
    assert provider.embed_calls == [[question]]


async def test_suspected_credential_never_enters_model_or_retrieval(session_factory, users):
    engine, provider, _ = make(session_factory, users[0], decision())
    result = await engine.run("连接失败，password:abc，帮我看看")
    assert result.status == "awaiting_input"
    assert not provider.plans and not provider.streams and not provider.embed_calls


async def test_fake_reference_in_general_reply_never_reaches_stream(session_factory, users):
    agent, provider, events = make(session_factory, users[0], decision(intent="general"), "错误答案 [D1]")
    result = await agent.run("Hi")
    assert "[D1]" not in deltas(events) and result.status == "partial" and not result.citations


async def test_default_worker_uses_validated_passage_and_no_legacy_planner(
    session_factory, users, tmp_path, support_sizing_counter, monkeypatch,
):
    from uuid import uuid4

    from techresearch.support import evidence_brief, graph, manual_terms, source_queries
    from techresearch.support.checkpoints import SupportGraphPersistence
    from techresearch.support.events import SupportEventStore
    from techresearch.support.ingestion import IngestionService
    from techresearch.support.runtime import SupportRunRuntime

    def forbidden(*args, **kwargs):
        pytest.fail("unexpected legacy query or evidence selection")

    for module, name in [(graph, "plan"), (graph, "select_query"), (manual_terms, "focus"),
                         (source_queries, "local_queries"), (evidence_brief, "document_system")]:
        monkeypatch.setattr(module, name, forbidden)
    owner = users[0]
    agent, provider, _ = make(session_factory, owner, decision("hypothetical", "nested routes"),
                               support_quality_mode=False)
    ingest = IngestionService(session_factory, tmp_path, counter=support_sizing_counter)
    job = ingest.create_job(owner, "self://router/" + uuid4().hex, "React Router",
                            QUOTE.encode(), "text/plain", idempotency_key=uuid4().hex)
    ingest.run(job.id)
    await agent.retrieval.index_version(owner, job.version_id, provider)
    provider.embed_calls.clear()
    store = SupportEventStore(session_factory)
    runtime = SupportRunRuntime(session_factory)
    run = store.append_user_message(owner, "路由", QUESTION, uuid4().hex)
    claim = runtime.claim(owner, run["run_id"])
    agent.counter = support_sizing_counter
    agent.persistence = SupportGraphPersistence(session_factory, claim)
    result = await runtime.execute(claim, agent, QUESTION, messages=runtime.load_question(
        owner, claim.run_id, include_history=True)[1])
    assert result.status == "completed" and result.citations[0]["position_verified"]
    assert result.citations[0]["supporting_quotes"][0]["quote"] == QUOTE
    assert not provider.rerank_calls and provider.embed_calls == [[QUESTION, "nested routes"]]
    assert len(provider.plans) == len(provider.streams) == 1


async def test_real_redis_only_missing_queries_are_sent_in_one_batch(session_factory, users):
    import os

    url = os.environ.get("SUPPORT_TEST_REDIS_URL")
    if not url:
        pytest.skip("requires isolated redis")
    owner = users[0]
    plan = decision("subquestions", "nested routes", "first layout")
    engine, provider, _ = make(session_factory, owner, plan, support_query_cache_ttl_seconds=60, redis_url=url)
    await engine.run(QUESTION)
    await engine.run(QUESTION)
    provider.plan = decision("subquestions", "second layout", "nested routes")
    await engine.run(QUESTION)
    assert provider.embed_calls == [[QUESTION, *plan["queries"]], ["second layout"]]


def document(key, parent, start):
    return {"chunk_id": key, "source_version_id": parent, "text": key * 100, "start": start, "end": start + 100}


def test_parent_overlap_removed_before_rerank_and_subtopics_retained():
    from techresearch.support.retrieval import merge_candidates, select_evidence

    a, overlap, b = document("a", "one", 0), document("o", "one", 20), document("b", "one", 500)
    c, d = document("c", "two", 0), document("d", "three", 0)
    merged, leaders = merge_candidates([[a, overlap, b, c, d], [a], [b]])
    assert {h["chunk_id"] for h in merged} == set("abcd")
    assert select_evidence([a, c, d, b], leaders[1:], 3) == [a, c, b]
    assert select_evidence([a, b, c, d], [], 3) == [a, c, d]
    assert select_evidence([a, b], [], 3) == [a, b]


async def test_empty_retrieval_budget_never_issues_plan_search(session_factory, users):
    engine, provider, _ = make(session_factory, users[0], decision())
    result = await engine.run(QUESTION, max_tool_calls=0)
    assert not provider.embed_calls and not provider.streams
    assert result.status == "partial" and result.tool_calls == 0


@pytest.mark.parametrize("reply", ["无据的值 75 [D1.1]\nEND", "冒充未提供的段落 [D7.1]\nEND"])
async def test_unsupported_values_or_invented_references_blocked_before_stream(session_factory, users, reply):
    seed(session_factory, users[0], [(QUOTE, QUERY_VECTOR)], profile=PROFILE)
    agent, _, events = make(session_factory, users[0], decision(), reply)
    result = await agent.run(QUESTION)
    assert result.status == "partial"
    assert not result.citations and "75" not in deltas(events) and "D7" not in deltas(events)


async def test_foreign_named_subject_is_not_justified_by_a_different_manual(session_factory, users):
    seed(session_factory, users[0], [("Unrelated library uses different paths.", QUERY_VECTOR)], profile=PROFILE)
    engine, _, events = make(session_factory, users[0], decision())
    result = await engine.run(QUESTION)
    assert not result.citations and "React Router" not in deltas(events)


async def test_tool_scope_change_on_resume_refuses_plain_document_path(session_factory, users):
    from techresearch.support.agent import ReActError

    agent, provider, _ = make(session_factory, users[0], decision())
    saver = InMemorySaver()
    conf = {"configurable": {"thread_id": "scope"}}
    await build_support_graph(agent, checkpointer=saver).ainvoke({"question": QUESTION}, conf, interrupt_before=["execute"])
    agent.allowed_tools = {"get_worker_status"}
    with pytest.raises(ReActError, match="工具范围"):
        await build_support_graph(agent, checkpointer=saver).ainvoke(None, conf)
    assert not provider.embed_calls


async def test_legacy_switch_keeps_old_checkpoint_format(session_factory, users):
    agent, _, _ = make(session_factory, users[0], decision(), support_rag_pipeline="legacy")
    graph = build_support_graph(agent)
    state = await graph.ainvoke({"question": QUESTION}, interrupt_before=["decide"])
    assert state["grounded_format"] == "support-grounded-v32" and not state.get("rag_plan")


def test_overlap_does_not_exhaust_global_candidate_budget():
    from techresearch.support.retrieval import merge_candidates

    repeated = [document(f"k{n}", "one", n) for n in range(30)]
    merged, groups = merge_candidates([repeated, [*repeated[1:5], document("last", "another", 0)]])
    assert {item["source_version_id"] for item in merged} == {"one", "another"}
    assert all(set(group) == {merged[0]["chunk_id"]} for group in groups)
