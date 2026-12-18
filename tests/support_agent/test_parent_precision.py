"""End-to-end selection and local validation on independent technical examples."""
from types import SimpleNamespace

import pytest

from techresearch.support.full_review import AnswerAssembler, FullReview
from techresearch.support.parent_context import POLICY
from techresearch.support.retrieval import SupportRetrievalService, merge_candidates

from .test_s2_keyword_fallback import FAR_VECTOR, PROFILE, QUERY_VECTOR, seed
from .test_s4_full_review import build_renderer, check, coverage


def test_overlapping_candidate_with_new_literal_survives_the_thirty_item_pool():
    rows = [dict(chunk_id=str(i), source_version_id="v", start=i * 100, end=i * 100 + 100,
                 text=f"ordinary entry {i}") for i in range(34)]
    key = dict(rows[0], chunk_id="new", start=20, end=120, text="Select FROZEN.")
    merged, _ = merge_candidates([[*rows, key]], literals=["FROZEN"])
    assert len(merged) == 30 and merged[-1]["chunk_id"] == "new"
    unchanged, _ = merge_candidates([[*rows, key]])
    assert [h["chunk_id"] for h in unchanged] == [str(i) for i in range(30)]


@pytest.mark.parametrize("expanded", [False, True])
async def test_rare_technical_match_survives_fusion_and_direct_limit(session_factory, users, expanded):
    owner = users[0]
    target = "Use @{-3} to return to the third workspace." if expanded else (
        "From version 4.5 the FROZEN argument makes the project FROZEN."
    )
    query = "工具的历史写法和新建方式" if expanded else "build_project 从何时支持 FROZEN 参数，有什么用"
    queries = ["切换到 @{-3} 的历史写法", "如何新建项目"] if expanded else []
    for n in range(34):
        seed(session_factory, owner, [(f"工具的历史写法和新建方式 build_project 参数 {n}", QUERY_VECTOR)])
    seed(session_factory, owner, [(target, FAR_VECTOR if not expanded else QUERY_VECTOR)])
    seed(session_factory, users[1], [(target * 2, QUERY_VECTOR)])
    ranked = []

    async def embed(texts):
        return [QUERY_VECTOR for _ in texts]

    def rerank(question, texts):
        ranked.extend(texts)
        order = sorted(range(len(texts)), key=lambda i: target in texts[i])
        return [(key, 1 / (i + 1)) for i, key in enumerate(order)]

    service = SupportRetrievalService(session_factory, profile=PROFILE)
    results = await service.search_plan(
        owner, query, SimpleNamespace(embed=embed, rerank=rerank),
        scheme="hybrid_rerank", limit=8, context_counter=SimpleNamespace(count=len),
        plan=dict(queries=queries, strategy="subquestions" if expanded else "direct",
                  ranked_limit=5, context_policy=POLICY),
    )
    assert len(ranked) == 30 and not any(target * 2 in s for s in ranked)
    assert any(target in s for s in ranked)
    assert len(results) == 5 and results[0]["rerank_score"] == 1
    assert target in [hit["text"] for hit in results if "context_for" not in hit]


def review_pair(text, first, needle, question, *, second="次要条件有说明"):
    renderer = build_renderer([(text, 0, "v"), ("次要条件有说明。", 5000, "v")], parent_groups=[])
    renderer.binder.question = renderer.question = question
    renderer.requirements = {"Q1": question, "Q2": "次要条件"}
    key = next(k for k, p in renderer.binder.parts.items() if needle in p.text)
    reviewer, _ = renderer.prepare(f"[Q1] {first} [{key}]\n[Q2] {second} [D2.1]\nEND")
    return renderer, reviewer


def publish(renderer, reviewer):
    assert list(reviewer.bound) == ["C1", "C2"]
    approved = FullReview(checks=[check(1), check(2)], coverage=[coverage(1, 1), coverage(2, 2)])
    assembler = AnswerAssembler(renderer.binder, reviewer)
    answer = assembler.assemble(approved)
    assert "次要条件" in answer and not assembler.gaps
    assert renderer.binder.verified(reviewer.bound["C1"].receipts)
    return answer


@pytest.mark.parametrize(("intro", "body", "claim", "question"), [
    ("Allowed verbs in the service must be in uppercase.\n\nonly_READ ()\n\n",
     "Decorator to require that a view only accepts the READ method.",
     "only_READ() 只接受 READ，不包含 WRITE", "only_READ 允许 WRITE 吗"),
    ("list_items()\n\nlist_items ( data , * args , ** kwargs ) [source]\n\n"
     "alist_items ( data , * args , ** kwargs )\n\nAsynchronous version : alist_items()\n\n",
     "Returns the result of select() on the current manager cast to a list, raising Empty if the result is empty.",
     "list_items 将 select() 的结果转换为 list", "list_items 返回什么集合"),
])
async def test_explicit_local_declaration_has_a_separate_witness(intro, body, claim, question):
    renderer, review = review_pair(intro + body, claim, body[:21], question)
    assert claim in publish(renderer, review)
    assert len(review.bound["C1"].receipts) == 2
    assert claim not in await renderer._fallback(review)
    for wrong in [intro.replace(question.split()[0], "other_method"), intro + "other_method ()\n\n"]:
        assert "C1" not in review_pair(wrong + body, claim, body[:21], question)[1].bound


def test_inline_qualified_declaration_never_lends_a_number_across_fields():
    src = ("Methods\n\nCollection. find_item ( number ) [source]\n\n"
           "Returns a record with the given 1-based index, while handling invalid record numbers.")
    claim = "Collection.find_item(number) 返回给定 1-based（从 1 开始）下标对应的记录"
    q = "Collection.find_item 的起始下标"
    assert "1-based" in publish(*review_pair(src, claim, "Returns", q))
    for bad in (src.replace("1-based", "0-based"), src.replace("Collection.", "Archive."),
                src.replace("Returns", "Collection. other ( number ) [source]\n\nReturns")):
        assert "C1" not in review_pair(bad, claim, "Returns", q)[1].bound


async def test_default_code_can_only_use_the_direct_sentence_with_verified_signature():
    intro = "route()\n\nroute ( path , keep_method = False , ** kwargs ) [source]\n\n"
    body = "By default, a temporary route uses status code 302. If fixed=True, it uses status code 301."
    claim = "不保留方法（keep_method=False）时，route() 默认使用状态码 302"
    q = "route 不保留方法时的默认状态码"
    renderer, review = review_pair(intro + body, claim, "By default", q)
    answer = publish(renderer, review)
    assert "302" in answer and "301" not in answer and "keep_method" not in answer
    assert "302" not in await renderer._fallback(review)
    for changed in (intro.replace("False", "True") + body, intro + body.replace("302", "308"),
                    intro.replace("route", "other") + body):
        assert "C1" not in review_pair(changed, claim, "By default", q)[1].bound


async def test_risk_quote_keeps_adjacent_cause_and_qualified_effect():
    before = "重复提交\n\n"
    risk = "在某些情况下，客户端可能重复发送同一个操作。这可能会导致同一条目被保存多次。"
    after = "例如，客户端可能在网络故障时重新启动。"
    claim = "重复发送同一个操作会使同一条目被保存多次"
    renderer, review = review_pair(before + risk + after, claim, "客户端可能重复", "重复发送的风险")
    answer = publish(renderer, review)
    assert risk in answer and claim not in answer and after not in answer
    assert review.bound["C1"].receipts[0][1]["quote"] == risk
    assert risk not in await renderer._fallback(review)
    unrelated = "在某些情况下，客户端可能取消任务。这可能会导致历史记录丢失。"
    assert "C1" not in review_pair(unrelated, claim, "客户端", "重复发送的风险")[1].bound


def test_overlapping_definition_and_usage_may_both_name_the_same_option():
    a = dict(chunk_id="a", source_version_id="v", start=0, end=120,
             text="run([STRICT])\n" + "a" * 106)
    b = dict(a, chunk_id="b", start=55, end=160, text=a["text"][55:] + " When STRICT is set, use STRICT parsing.")
    merged, _ = merge_candidates([[a, b]], literals=["STRICT"])
    assert [x["chunk_id"] for x in merged] == ["a", "b"]


async def test_rejected_expansion_uses_only_in_corpus_shorthand(session_factory, users):
    from techresearch.support.semantic_rag import ParentRetrievalPlan

    question = "工具切回工作区的历史简写是什么？"
    plan = ParentRetrievalPlan(intent="document", strategy="subquestions",
                               queries=["工作区 @{-2}", "owner@example.org"], missing_evidence=[],
                               evidence_requirements=["简写"], alignment="none").checked(question)
    assert plan["queries"] == [] and plan["fallback"]
    items = ["工作区操作指南" + str(i) for i in range(7)] + ["工作区 @{-2} 代表倒数第二个位置。"]
    vid, ids = seed(session_factory, users[0], [(text, QUERY_VECTOR) for text in items])
    from sqlalchemy import update

    from techresearch.storage import SupportChunk

    with session_factory.begin() as session:
        for i, key in enumerate(ids):
            session.execute(update(SupportChunk).where(SupportChunk.id == key)
                            .values(start=i * 60, end=i * 60 + len(items[i])))

    async def embed(texts):
        assert texts == [question]
        return [QUERY_VECTOR]

    def rerank(query, texts):
        assert query == question
        return [(n, 1) for n in sorted(range(len(texts)), key=lambda n: "@{" in texts[n])]

    hits = await SupportRetrievalService(session_factory, profile=PROFILE).search_plan(
        users[0], question, SimpleNamespace(embed=embed, rerank=rerank), scheme="hybrid_rerank",
        limit=8, context_counter=SimpleNamespace(count=len), plan=dict(plan, context_policy=POLICY, ranked_limit=3),
    )
    assert hits[-1]["source_version_id"] == vid and hits[-1]["chunk_id"] == ids[-1]


@pytest.mark.parametrize(("question", "expected"), [
    ("语法章节说明什么，我目前登录的账号有该权限吗？", "state"),
    ("设置选项有何影响，我现在的画笔是几像素？", "state"),
    ("表格怎么拆，我今天这份表有多少行？", "count"),
    ("如何调用，我这次给了什么值？", "state"),
    ("该方法的作用是啥，我当前事务有几个标记？", "count"),
    ("启用后会怎样，我刚才选的是这个吗？", "state"),
    ("手册说什么，我目前应该怎样选择？", None),
    ("手册中写了什么，当前版本支持这种模式吗？", None),
])
def test_site_scope_requires_a_personal_observation(question, expected):
    from techresearch.support.parent_site import site_need

    assert site_need(question) == expected


@pytest.mark.parametrize("output", ["{20, 30}", "20"])
async def test_preserve_explicit_example_output_only_for_the_same_call(output):
    source = f"Demo.Take({{10, 20, 30}}, 1)\n\nOutput\n\n{output}"
    claim = f"Demo.Take({{10, 20, 30}}, 1) 返回 {output}"
    question = "Demo.Take 示例的输出是什么"
    r, review = review_pair(source, claim, "Demo.Take", question)
    assert output in publish(r, review)
    assert review.bound["C1"].extract.text == source
    assert "Demo.Take" not in await r._fallback(review)
    for changed in [source.replace("Output", "Another example"), source.replace("Demo.Take", "Demo.Other"),
                    source.replace("Output", "Output\n\nDemo.Take(0)"), source.replace(", 1)", ", 2)")]:
        assert "C1" not in review_pair(changed, claim, "Demo.", question)[1].bound


def test_boolean_parameter_declaration_requires_exact_subject_and_default():
    source = "reverse bool or list of bool, default True\n\nReverse the current ordering."
    claim = '{"subject":"reverse","relation":"default_value","value":true,"evidence":"D1.1"}'
    for text, ok in [(source, True), (source.replace("True", "False"), False),
                     (source.replace("reverse", "inverse"), False), (source.replace("True", "True if ready"), False)]:
        r = build_renderer([(text, 0, "v")], parent_groups=[])
        review, _ = r.prepare(claim + "\nEND")
        assert bool(review.bound) == ok
        if ok:
            assert review.bound["C1"].typed_default


def test_qualified_method_heading_keeps_only_the_matching_direct_sentence():
    source = "API Item.popValue\n\nItem：popValue() 方法\n\nItem 接口的 popValue() 方法移除一个元素，并返回移除的元素。"
    claim = "Item.popValue() 返回移除的元素"
    q = "Item.popValue() 返回什么"
    r, review = review_pair(source, claim, "移除一个", q)
    assert "返回移除的元素" in publish(r, review)
    assert not review.bound["C1"].claim.text.startswith("Item.popValue")
    assert "C1" not in review_pair(source.replace("Item：", "Other："), claim, "移除一个", q)[1].bound


def test_result_on_the_next_line_requires_both_adjacent_citations():
    call = "Money.Format(3.456, 2, Mode.Up)"
    claim = call + " 向上舍入到两位小数的结果是 3.46"
    source = "Example illustrating a rounding rule\n\n" + call + "\n\n3.46"
    renderer = build_renderer([(source, 0, "v")], parent_groups=[])
    renderer.binder.question = "Money.Format 如何舍入"
    reviewer, _ = renderer.prepare(f"{claim} [D1.2][D1.1]\nEND")
    assert reviewer.bound["C1"].extract.text == call + "\n\n3.46"
    assert not renderer.prepare(claim.replace("3.46", "3.45") + " [D1.2][D1.1]\nEND")[0].bound
    assert not renderer.prepare(claim + " [D1.1]\nEND")[0].bound


def test_split_method_declaration_requires_the_same_namespace():
    intro = "Table. compact_rows ( subset = None , keep = 'first' , ** kwargs ) [source]\n\n"
    body = "Return table with duplicate rows removed. Indexes, including time indexes, are ignored."
    q = "Table.compact_rows 考虑索引吗"
    claim = "compact_rows 忽略索引"
    assert claim in publish(*review_pair(intro + body, claim, "Indexes", q))
    assert not review_pair(intro.replace("Table.", "Other.") + body, claim, "Indexes", q)[1].bound.get("C1")


def test_typed_logical_signature_may_name_but_not_supply_the_value():
    intro = "Logic.Found( items as list, target as any, optional context as any ) as logical\n\n"
    body = "If present, this returns true, otherwise false."
    claim = "Logic.Found 找到时返回 true，否则返回 false"
    q = "Logic.Found 的返回值"
    assert claim in publish(*review_pair(intro + body, claim, "If present", q))
    assert "C1" not in review_pair(intro + body.replace("false", "nothing"), claim, "If present", q)[1].bound
