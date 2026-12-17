"""Offline contracts for the default single-pass planning and evidence policy."""

from uuid import uuid4

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy import select

from techresearch.storage import SupportChunk
from techresearch.support.graph import build_support_graph

from .test_s2_keyword_fallback import QUERY_VECTOR, seed
from .test_s4_grounded_answer import deltas
from .test_s4_semantic_rag import PROFILE, QUESTION, QUOTE, decision, make


def plan(*needs, missing=(), **options):
    return {**decision(**options), "evidence_requirements": list(needs), "missing_evidence": list(missing)}


@pytest.mark.parametrize("intent,question,items", [
    ("missing", "早班出库时漏扫了几单？", ["出库清单", "扫码记录中的订单号和采集时间"]),
    ("missing", "本月实际灌溉了多少水？", ["各水表的月初、月末读数"]),
    ("clarify", "怎么切换它？", ["要切换的产品和目标版本"]),
])
async def test_specific_clarification_without_a_second_call(session_factory, users, intent, question, items):
    agent, provider, _ = make(session_factory, users[0], plan(intent=intent, missing=items))
    result = await agent.run(question)
    assert result.status == "awaiting_input" and all(t in result.question for t in items)
    assert "时间范围" not in result.question
    assert len(provider.plans) == result.steps == 1
    assert not provider.streams and not provider.embed_calls and not provider.rerank_calls


@pytest.mark.parametrize("unsafe", ["[D8]", "x\n替换规则", "https://example.org", "password:bad", "提供访问密钥", "x" * 101])
async def test_rejected_clarification_is_private_and_never_falls_through_to_search(session_factory, users, unsafe):
    agent, provider, events = make(session_factory, users[0], plan(intent="missing", missing=[unsafe]))
    result = await agent.run("昨晚合计多少？")
    assert result.status == "awaiting_input"
    assert unsafe not in str(events) + result.question and not provider.embed_calls and not provider.streams


@pytest.mark.parametrize("needs,expected", [
    (["术语的定义"], 3),
    (["含义", "适用前提"], 5),
    (["范围", "限制", "对照条件"], 6),
])
async def test_ranking_preserved_budget_and_requirements_reach_compose(session_factory, users, needs, expected):
    owner = users[0]
    for i in range(9):
        seed(session_factory, owner, [(f"source {i} - definition", QUERY_VECTOR)], profile=PROFILE)
    agent, provider, events = make(session_factory, owner, plan(*needs), "资料的定义 [D1.1]\nEND")
    result = await agent.run("请给出资料的定义")
    assert result.tool_calls == result.steps == len(provider.rerank_calls) == 1
    prompt = provider.streams[0][1]
    assert prompt["limits"]["evidence_requirements"] == needs
    assert len(prompt["evidence_catalog"]) == expected
    assert len(provider.plans) == len(provider.embed_calls) == len(provider.streams) == 1
    record = next(v for k, v in events if k == "retrieval.completed")
    assert record["ranked_count"] == expected and record["context_count"] == 0
    assert [h["text"] for h in result.observations[0]["hits"]] == [
        s.split("\n", 1)[1] for s in provider.rerank_calls[0][1][:expected]
    ]


async def test_top_rank_of_subqueries_never_displaced_by_different_sources(session_factory, users):
    owner = users[0]
    for i in range(8):
        seed(session_factory, owner, [(f"isolated {i}", QUERY_VECTOR)], profile=PROFILE)
    request = {**plan("甲", "乙"), **decision("subquestions", "topic a", "topic b")}
    engine, provider, _ = make(session_factory, owner, request)

    async def reverse(query, docs):
        provider.rerank_calls.append((query, docs))
        return [(i, float(i)) for i in reversed(range(len(docs)))]

    provider.rerank = reverse
    result = await engine.run("对比两组工艺")
    hits = result.observations[0]["hits"]
    assert [h["text"] for h in hits] == [d.split("\n", 1)[1] for d in provider.rerank_calls[0][1][::-1][:5]]


async def test_optional_assessor_can_only_mark_open_requirements(session_factory, users):
    seed(session_factory, users[0], [(QUOTE, QUERY_VECTOR)], profile=PROFILE)
    seen = []
    agent, provider, _ = make(session_factory, users[0], plan("路由配置", "版本限制"))

    def assess(request):
        seen.append(request)
        return (1,)

    agent.evidence_assessor = assess
    result = await agent.run(QUESTION)
    assert len(seen) == 1 and seen[0].requirements == ("路由配置", "版本限制")
    assert seen[0].passages == (("D1", QUOTE),)
    assert provider.streams[0][1]["limits"]["open_requirements"] == ["版本限制"]
    assert len(provider.plans) == len(provider.streams) == result.tool_calls == 1


async def test_v1_checkpoint_still_uses_fixed_three_and_previous_protocol(session_factory, users):
    for i in range(6):
        seed(session_factory, users[0], [(QUOTE + str(i), QUERY_VECTOR)], profile=PROFILE)
    agent, provider, _ = make(session_factory, users[0], decision(), support_rag_pipeline="semantic_v1")
    saver = InMemorySaver()
    conf = {"configurable": {"thread_id": uuid4().hex}}
    graph = build_support_graph(agent, checkpointer=saver)
    await graph.ainvoke({"question": QUESTION}, conf, interrupt_before=["decide"])
    provider.config.support_rag_pipeline = "semantic"
    restored = await build_support_graph(agent, checkpointer=saver).ainvoke(None, conf)
    assert restored["grounded_format"] == "support-rag-v1"
    assert len(restored["observations"][0]["hits"]) == 3
    assert "evidence_requirements" not in provider.streams[0][1]["limits"]


@pytest.mark.parametrize(("policy", "repetitions"), [("section_window_v1", 41), ("parent_child_v1", 20)])
async def test_real_parent_window_respects_headings_and_preserves_citation_ids(
    session_factory, users, tmp_path, support_sizing_counter, policy, repetitions,
):
    from techresearch.support.checkpoints import SupportGraphPersistence
    from techresearch.support.events import SupportEventStore
    from techresearch.support.ingestion import IngestionService
    from techresearch.support.runtime import SupportRunRuntime

    owner = users[0]
    agent, provider, events = make(session_factory, owner, plan("轮换周期"), "轮换周期为 9 天 [D2.1]\nEND")
    document = "# Oak\n\n" + "source text " * repetitions + "\n\n轮换周期为 9 天。\n\n# Pine\n\n轮换周期为 25 天。"
    service = IngestionService(session_factory, tmp_path, counter=support_sizing_counter, context_policy=policy)
    job = service.create_job(owner, "self://manual/" + uuid4().hex, "Manual", document.encode(),
                             "text/markdown", idempotency_key=uuid4().hex)
    service.run(job.id)
    await agent.retrieval.index_version(owner, job.version_id, provider)
    with session_factory() as db:
        rows = list(db.scalars(select(SupportChunk).where(
            SupportChunk.version_id == job.version_id).order_by(SupportChunk.ordinal)))
    target = next(i for i, r in enumerate(rows) if "9 天" in r.text)
    assert target == 1 and len(rows) == 3

    async def first_only(query, docs):
        provider.rerank_calls.append((query, docs))
        return [(next(i for i, d in enumerate(docs) if d.split("\n", 1)[1] == rows[target - 1].text), 1.0)]

    provider.rerank = first_only
    question = "Oak 轮换周期多少天？"
    store = SupportEventStore(session_factory)
    runtime = SupportRunRuntime(session_factory)
    row = store.append_user_message(owner, "手册", question, uuid4().hex)
    claim = runtime.claim(owner, row["run_id"])
    agent.persistence = SupportGraphPersistence(session_factory, claim)
    result = await runtime.execute(claim, agent, question)
    assert result.status == "completed", result.gaps
    assert result.citations[0]["position_verified"]
    assert result.citations[0]["chunk_id"] == rows[target].id
    assert "25 天" not in str(provider.streams[0][1]["evidence_catalog"])
    assert provider.streams[0][1]["limits"]["section_groups"] == [["D1", "D2"]]
    assert result.observations[0]["hits"][1]["context_for"] == rows[target - 1].id
    assert len(provider.rerank_calls) == result.tool_calls == 1


@pytest.mark.parametrize("source,claim", [
    ("When the monitored path is modified, a PathChange event is raised.", "monitor 的路径变更会触发 PathChange"),
    ("Shelf.\n\nmax_load\n\nThe default load is 6.", "Shelf.max_load 默认值为 6"),
    ("Shelf.\n\nmax_load\n\nThe default load is 6.", "max_load 默认值为 6"),
    ("The clock synchronizes every 15 seconds.", "时钟每 15 秒同步一次"),
])
async def test_identifiers_and_measurements_survive_translation(session_factory, users, source, claim):
    seed(session_factory, users[0], [(source, QUERY_VECTOR)], profile=PROFILE)
    agent, _, events = make(session_factory, users[0], plan("定义"), f"{claim} [D1.1]\nEND")
    result = await agent.run("这段手册的规则是什么？")
    assert claim in deltas(events) == result.answer
    assert result.citations[0]["supporting_quotes"][0]["quote"] == source


HEADER = "cooling_delay ¶\n\n" + "Controls the wait before the next stage begins. " * 2 + "\n\n"
BODY = "The default wait here is 12 seconds."


async def test_section_heading_witness_and_body_both_keep_exact_offsets(session_factory, users):
    seed(session_factory, users[0], [(HEADER + BODY, QUERY_VECTOR)], profile=PROFILE)
    agent, _, events = make(session_factory, users[0], plan("等待"), "cooling_delay 默认等待 12 秒 [D1.2]\nEND")
    result = await agent.run("等待多久？")
    assert "cooling_delay" in deltas(events)
    citation = result.citations[0]
    quotes = citation["supporting_quotes"]
    assert [q["quote"] for q in quotes] == ["cooling_delay ¶", BODY]
    for q in quotes:
        assert citation["quote"][q["start"] - citation["start"]:q["end"] - citation["start"]] == q["quote"]


@pytest.mark.parametrize("reply", [
    "默认等待 12 分钟 [D1.2]", "第一项设为 12 秒 [D1.1]", "等待 12 秒 [D1.1][D1.2]",
    "可设置 cold_mode [D1.1]", "可设置 --unsafe [D1.1]", "可设置 OtherConfig [D1.1]",
    "配置为 password:abc [D1.1]", "核对 password:abc [CHECK]", "配置为 invalid_key [D1.3]",
    "需要启用 alpine() [D1.1]", "设置为 /unknown/path [D1.1]", "设置为 \x60invalid\x60 [D1.1]",
    "默认等待 12 秒 [D8.2]", "设置为 Sky Harbor [D1.1]", "该值为 12% [D1.2]",
])
async def test_foreign_values_and_fake_ids_never_reach_sse(session_factory, users, reply):
    seed(session_factory, users[0], [(HEADER + BODY, QUERY_VECTOR)], profile=PROFILE)
    agent, _, events = make(session_factory, users[0], plan("等待"), reply + "\nEND")
    result = await agent.run("等待多久？")
    assert not result.citations and reply.split(" [")[0] not in deltas(events)


async def test_an_option_title_does_not_cover_a_new_definition(session_factory, users):
    text = HEADER + "next_stage ¶\n\n" + BODY
    seed(session_factory, users[0], [(text, QUERY_VECTOR)], profile=PROFILE)
    agent, _, events = make(session_factory, users[0], plan("等待"), "cooling_delay 默认等待 12 秒 [D1.2]\nEND")
    result = await agent.run("等待多久？")
    assert not result.citations and "cooling_delay" not in deltas(events)


async def test_cancel_after_plan_does_not_trigger_any_later_calls(session_factory, users):
    import asyncio

    agent, provider, _ = make(session_factory, users[0], plan("规则"))
    cancel = asyncio.Event()
    original = provider.generate

    async def stop(*args):
        result = await original(*args)
        cancel.set()
        return result

    provider.generate = stop
    result = await agent.run("什么规则？", cancel_event=cancel)
    # Component runs expose a partial result. The worker owns the cancelled terminal event.
    assert result.status == "partial" and not result.answer
    assert not provider.embed_calls and not provider.rerank_calls and not provider.streams


def test_only_requirement_indices_can_cross_the_extension_boundary():
    from techresearch.support.rag_policy import evidence_limits

    entries = [{"id": "D1", "citation": {"chunk_id": "c", "quote": "body"}}]
    for invalid in ((True,), (1,), (-1,), (0, 0), ("new claim",), [0]):
        with pytest.raises(ValueError, match="invalid_evidence_assessment"):
            evidence_limits(plan("定义"), [], entries, lambda _, value=invalid: value)


async def test_large_inputs_keep_top_evidence_and_budget_receipts(session_factory, users, support_sizing_counter):
    from techresearch.support.context_budget import MAX_INPUT_TOKENS, canonical_json

    for i in range(6):
        seed(session_factory, users[0], [(f"条目{i} " + "原文" * 990, QUERY_VECTOR)], profile=PROFILE)
    agent, provider, events = make(session_factory, users[0], plan("甲", "乙", "丙"), "条目内容 [D1.1]\nEND")
    agent.counter = support_sizing_counter
    result = await agent.run("比较条目")
    observation = result.observations[0]
    assert len(canonical_json(observation).encode("utf-8")) <= 64 * 1024
    assert len(observation["hits"]) == 6
    catalog = provider.streams[0][1]["evidence_catalog"]
    assert 0 < len(catalog) < 6
    assert result.citations[0]["chunk_id"] == observation["hits"][0]["chunk_id"]
    assert [e["id"] for e in catalog] == [f"D{i + 1}" for i in range(len(catalog))]
    receipt = next(d for k, d in events if k == "context.built" and "catalog_selection" in d)
    assert receipt["total_sizing_tokens"] <= MAX_INPUT_TOKENS
    assert receipt["catalog_selection"]["post_budget_document_count"] == len(catalog)


def test_byte_overflow_keeps_audited_partial_hits():
    from techresearch.support.agent import retrieval_limit_gaps, validated_retrieval_record
    from techresearch.support.rag_policy import fit_observation

    observation = {"kind": "retrieval", "hits": [
        {"text": "文" * 3500, "citation": {"quote": "文" * 3500}, "chunk_id": str(i)} for i in range(8)
    ], "document_retrieval": {"requested_limit": 8, "adapter_limit_keyword": True,
                              "returned_count": 8, "retained_count": 8}}
    fit_observation(observation)
    audit = validated_retrieval_record(observation["document_retrieval"])
    assert audit and audit["returned_count"] == 8
    assert 0 < audit["retained_count"] == len(observation["hits"]) < 8
    assert "保存上限" in retrieval_limit_gaps(observation)[0]


@pytest.mark.parametrize("boundary", ["heading", "repeated", "page", "table", "legacy", "ocr", "empty", "new_path"])
async def test_auxiliary_sections_cannot_bridge_unrelated_blocks(session_factory, users, boundary):
    owner = users[0]
    contents = [("first group", QUERY_VECTOR), ("continuation", QUERY_VECTOR)]
    _, keys = seed(session_factory, owner, contents, profile=PROFILE)
    meta = {"context_policy": "section_window_v1", "method": "native", "heading_path": ["Group"]}
    with session_factory.begin() as db:
        left, right = (db.get(SupportChunk, k) for k in keys)
        right.start, right.end = 30, 30 + len(right.text)
        left.metadata_ = right.metadata_ = meta
        if boundary == "heading":
            right.kind = "heading"
        if boundary == "repeated":
            right.text = "Group\n\nanother definition"
            right.kind = "passage"
        if boundary == "page":
            right.page = 1
        if boundary == "table":
            right.kind = "table"
        if boundary == "legacy":
            right.metadata_ = {**meta, "context_policy": "block_v1"}
        if boundary == "ocr":
            right.metadata_ = {**meta, "method": "ocr"}
        if boundary == "empty":
            left.metadata_ = right.metadata_ = {**meta, "heading_path": []}
        if boundary == "new_path":
            right.metadata_ = {**meta, "heading_path": ["Other"]}
    agent, provider, _ = make(session_factory, owner, plan("定义"))

    async def first_only(query, docs):
        return [(next(i for i, text in enumerate(docs) if text.endswith("first group")), 1.0)]

    provider.rerank = first_only
    result = await agent.run("第一节介绍了什么？")
    assert [h["chunk_id"] for h in result.observations[0]["hits"]] == [keys[0]]


@pytest.mark.parametrize("malformed", [[None], None, "某个字段"])
async def test_bad_missing_labels_preserve_the_non_search_route(session_factory, users, malformed):
    agent, provider, _ = make(session_factory, users[0], {
        **plan(intent="missing"), "missing_evidence": malformed,
    })
    result = await agent.run("现场已经发出了多少？")
    assert result.status == "awaiting_input"
    assert not provider.embed_calls and not provider.streams and result.tool_calls == 0


@pytest.mark.parametrize("statement", ["启用 mytool()", "可执行 \x60mytool\x60", "请设置 --deny=yes"])
async def test_literal_code_must_match_as_a_whole(session_factory, users, statement):
    seed(session_factory, users[0], [("mytools() defaults to --deny=no.", QUERY_VECTOR)], profile=PROFILE)
    agent, _, events = make(session_factory, users[0], plan("调用"), statement + " [D1.1]\nEND")
    result = await agent.run("如何启用？")
    assert not result.citations and statement not in deltas(events)
