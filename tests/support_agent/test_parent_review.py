"""Parent retrieval, verified context and one-shot publication."""

import json

import pytest

from techresearch.support.chunking import PARENT_POLICY, split_document
from techresearch.support.parsers import parse_text

from .test_s1_section_source_validation import CharacterCounter


def hit(name, start, text, version="a", score=0.8):
    return dict(chunk_id=name, source_version_id=version, start=start, end=start + len(text), text=text,
                rerank_score=score, citation=dict(quote=text))


def test_subquestions_and_parent_budget_are_shared_even_when_one_seed_ranks_first():
    from techresearch.support.parent_context import select_parent_evidence

    pool = [hit("a", 0, "a", score=.99), hit("b", 100, "b"), hit("c", 200, "c"),
            hit("q", 50, "q", "second", .72)]
    ctx = {"a": [hit("a1", 3, "a1"), hit("a2", 7, "a2")],
           "q": [hit("q1", 54, "q1", "second")]}
    result = select_parent_evidence(pool, 3, ctx, [["a"], ["q"]], CharacterCounter(), slots=5)
    assert {r["chunk_id"] for r in result[:3]} == {"a", "b", "q"}
    assert {r["context_for"] for r in result[3:]} == {"a", "q"}
    assert len({r["chunk_id"] for r in result}) == 5


def test_skip_oversized_context_never_cross_versions_and_use_whole_snippets():
    from techresearch.support.parent_context import select_parent_evidence

    seed = hit("a", 0, "记录范围")
    ctx = {"a": [hit("too_big", 6, "例" * 700), hit("foreign", 6, "不可见", "v2"),
                 hit("next", 6, "它适用于休息日。")]}
    result = select_parent_evidence([seed], 3, ctx, [], CharacterCounter(), extra_tokens=100)
    assert [r["chunk_id"] for r in result] == ["a", "next"]
    assert result[1]["text"] == "它适用于休息日。"
    assert select_parent_evidence([seed], 3, ctx, [], CharacterCounter(), extra_tokens=0) == [seed]


@pytest.mark.parametrize("sentence", ["该条件只在审核完成后才会生效。", "Updates take effect after validation. "])
def test_prefer_whole_sentences_in_long_parent_paragraphs(sentence):
    doc = parse_text((sentence * 40).encode(), "text/plain")
    chunks = split_document(doc, counter=CharacterCounter(), context_policy=PARENT_POLICY)
    assert chunks[0].end < 256 and chunks[0].text.rstrip().endswith((".", "。"))
    assert all(c.text == doc.body[c.start:c.end] for c in chunks)
    assert all(c.start <= n.start <= c.end for c, n in zip(chunks, chunks[1:], strict=False))


def test_verified_groups_exclude_removed_or_unrelated_rows():
    from techresearch.support.parent_context import verified_groups

    rows = [dict(id=f"D{i+1}", citation=dict(chunk_id=str(i), source_version_id="v", artifact_id="f",
                                             start=start, end=start+5)) for i, start in enumerate([10, 0, 20, 40])]
    parents = {("v", "f", str(i)): (0, 35) for i in range(4)}
    assert verified_groups(rows, parents) == [["D2", "D1", "D3"]]
    rows[0]["citation"]["source_version_id"] = "other"
    rows[1]["citation"]["artifact_id"] = "other"
    assert not verified_groups(rows, parents)


def test_parent_review_keeps_unambiguous_prose_but_rejects_a_conflicting_assignment():
    from techresearch.support.full_review import FullReviewAnswer
    from techresearch.support.passages import numbered_entry

    def prepare(text, draft):
        entry = dict(id="D1", kind="document", observation_id="o", citation=dict(
            chunk_id="c", source_version_id="v", artifact_id="file", quote=text, position_verified=True,
            start=0, end=len(text)))
        packet = dict(question="条件？", limits={}, evidence_catalog=[numbered_entry(entry, {})])
        return FullReviewAnswer(json.dumps(packet), [entry], parent_groups=[]).prepare(draft+" [D1.1]\nEND")[0]

    body = "Use accept_item. Only proceed if it returns True."
    assert prepare(body, "仅在 accept_item 返回 True 时继续").bound
    assert not prepare(body, "仅在 accept_item 返回 False 时继续").bound
    assert not prepare("accept_item=False, other_item=True", "accept_item 为 True").bound
    assert not prepare("left_time is 7 seconds. right_time is 3 seconds.", "left_time 为 3 秒").bound


def notation_answer(text, *, adaptive=True):
    from techresearch.support.full_review import FullReviewAnswer
    from techresearch.support.passages import numbered_entry

    entries = [dict(id=f"D{i}", observation_id="o", kind="document", citation=dict(
        chunk_id=str(i), source_version_id="v", artifact_id="file", quote=body, position_verified=True,
        start=start, end=start+len(body))) for i, (body, start) in enumerate(
            [(text, 0), ("仅供背景 <elsewhere>。", len(text))], 1)]
    packet = dict(question="如何使用？", limits={}, evidence_catalog=[numbered_entry(e, {}) for e in entries])
    return FullReviewAnswer(json.dumps(packet), entries, parent_groups=[["D1", "D2"]] if adaptive else None)


@pytest.mark.parametrize("body", ["使用 <workspace>/bin。", "用 `<panel loop>` 标注 <panel>。", "使用 <工作区>。"])
async def test_parent_notation_keeps_exact_receipts_and_never_publishes_markup(body):
    from techresearch.support.full_review import AnswerAssembler, FullReview

    from .test_s4_full_review import check, coverage

    answer = notation_answer(body)
    draft = body+"[D1.1]\nEND"
    reviewer, _ = answer.prepare(draft)
    assert list(reviewer.bound) == ["C1"]
    displayed = body.rstrip("。").replace("<", "〈").replace(">", "〉")
    assert reviewer.packet["claims"][0]["text"] == displayed
    assembler = AnswerAssembler(answer.binder, reviewer)
    line = assembler.assemble(FullReview(checks=[check(1)], coverage=[coverage(1, 1)]))
    assert line == displayed+" [D1]。"
    assert assembler.witnesses[line] == [("D1", dict(quote=body, start=0, end=len(body)))]
    assert "<" not in await answer._fallback(reviewer)
    assert not notation_answer(body, adaptive=False).prepare(draft)[0].bound


@pytest.mark.parametrize("value", [
    "<elsewhere>", "<invented>", "<panel onclick>", "<img src=x onerror=alert(1)>", "<script>alert(1)</script>",
    "<<panel>>", "<panel> > 3", "<panel> [D3]", "<panel> https://example.org",
])
def test_parent_notation_requires_direct_evidence_and_safe_output(value):
    source = "使用 <panel>。" if value in ("<elsewhere>", "<invented>") else f"使用 {value}。"
    assert not notation_answer(source).prepare(f"使用 {value} [D1.1]\nEND")[0].bound


def test_sentence_capitalization_preserves_code_literals():
    from .test_s4_full_review import build_renderer

    parts = [("Read-only permissions exclude changes. Use --Read-only on /Read-only.", 0, "v")]
    answer = build_renderer(parts, parent_groups=[])
    assert answer.prepare("read-only 模式不允许修改 [D1.1]\nEND")[0].bound
    for wrong in ("Read-Only", "read-write", "`read-only`", "--read-only", "/read-only"):
        assert not answer.prepare(f"{wrong} 不允许修改 [D1.1]\nEND")[0].bound
    for code in ("Read-only=true", "Read-only()", "Mode.Read-only", "Read-only/file"):
        exact = build_renderer([(code, 0, "v")], parent_groups=[])
        assert not exact.prepare(f"传入 {code.lower()} [D1.1]\nEND")[0].bound
    assert not build_renderer(parts).prepare("read-only 不允许修改 [D1.1]\nEND")[0].bound


def test_subject_resolution_cites_the_verified_antecedent_but_never_supplies_the_value():
    from techresearch.support.full_review import AnswerAssembler, FullReview

    from .test_s4_full_review import build_renderer, check, coverage

    intro = "When the reader starts, the field config.track enables collection if set to true.\n\n"
    body = "This setting leaves old results unchanged. When true, it only tracks new items."
    draft = "config.track 设为 true 不改变历史结果 [D1.2]\nEND"
    answer = build_renderer([(intro+body, 0, "v")], parent_groups=[])
    reviewer, _ = answer.prepare(draft)
    assert list(reviewer.bound) == ["C1"]
    assert reviewer.packet["claims"][0]["evidence"] == ["D1.2"]
    assert list(reviewer.packet["context"].values()) == [intro]
    assembler = AnswerAssembler(answer.binder, reviewer)
    line = assembler.assemble(FullReview(checks=[check(1)], coverage=[coverage(1, 1)]))
    assert [span["quote"] for _, span in assembler.witnesses[line]] == [intro, body]
    for header, tail in (
        (intro, "This setting leaves old results unchanged."),
        (intro, body.replace("true", "false")),
        (intro.replace("true", "false"), body),
        (intro.replace("reader", "config.other"), body),
        (intro, body.replace("This setting", "config.other")),
        (intro, body.replace("true", "config.other=true")),
        (intro, body.replace("true", "true or false")),
    ):
        renderer = build_renderer([(header+tail, 0, "v")], parent_groups=[])
        assert not renderer.prepare(draft)[0].bound
    other = build_renderer([(intro, 0, "v"), (body, len(intro), "v")], parent_groups=[["D1", "D2"]])
    assert not other.prepare(draft.replace("D1.2", "D2.1"))[0].bound


def test_parent_context_never_borrows_other_sources_or_invents_quote_links():
    from techresearch.support.full_review import FullReviewAnswer
    from techresearch.support.passages import numbered_entry

    entries = [dict(id=f"D{i}", observation_id="o", kind="document", citation=dict(
        chunk_id=str(i), source_version_id=v, artifact_id=f, quote="另一个条件。", position_verified=True,
        start=0, end=6)) for i, (v, f) in enumerate([("v", "file"), ("v", "other"), ("old", "file")], 1)]
    entries[0]["citation"].update(quote="仅限已登记。")
    packet = dict(question="可用？", limits={"parent_groups": [["D1", "D2", "D3"]]},
                  evidence_catalog=[numbered_entry(e, {}) for e in entries])
    renderer = FullReviewAnswer(json.dumps(packet), entries, parent_groups=[["D1", "D2", "D3"]])
    reviewer, _ = renderer.prepare("仅限已登记 [D1.1]\n可以 [D1.1][D2.1]\nEND")
    assert list(reviewer.bound) == ["C1"] and "另一个条件" not in str(reviewer.packet)


def test_review_reads_delivered_parent_in_both_directions_without_borrowing_values():
    from techresearch.support.full_review import FullReviewAnswer
    from techresearch.support.passages import numbered_entry

    texts = ["线上预约登记适用范围。", "本办法仅对普通席位有效。", "它仅限窗口领取，须出示订单。", "例外允许延迟 7 天。", "其他规则。"]
    offsets = [sum(map(len, texts[:i])) for i in range(len(texts))]
    entries = [dict(id=f"D{i+1}", observation_id="o", kind="document", citation=dict(
        chunk_id=str(i), source_version_id="v", artifact_id="file", quote=text, position_verified=True,
        start=offsets[i], end=offsets[i]+len(text))) for i, text in enumerate(texts)]
    groups = [["D1", "D2", "D3", "D4"]]
    packet = dict(question="怎么领？", limits={"parent_groups": groups},
                  evidence_catalog=[numbered_entry(e, {}) for e in entries])
    answer = FullReviewAnswer(json.dumps(packet), entries, parent_groups=groups)
    reviewer, _ = answer.prepare("需要去窗口领取 [D3.1]\n可以等待 7 天 [D3.1]\nEND")
    assert list(reviewer.bound) == ["C1"]
    assert list(reviewer.packet["context"].values()) == [texts[0], texts[1], texts[3]]
    assert texts[4] not in str(reviewer.packet)
    assert reviewer.packet["claims"][0]["evidence"] == ["D3.1"]
    assert list(reviewer.packet["quotes"].values()) == ["原文写道“它仅限窗口领取，须出示订单。”"]


async def test_parent_review_in_production_graph_resumes_with_one_batch(session_factory, users, tmp_path,
                                                                       support_sizing_counter):
    from langgraph.checkpoint.memory import InMemorySaver

    from scripts.support_diagnosis_replay import MemoryAnswer
    from techresearch.support.answer import SupportEvidenceCatalog
    from techresearch.support.graph import build_support_graph
    from techresearch.support.ingestion import IngestionService

    from .test_s4_full_review import check, coverage
    from .test_s4_semantic_rag import decision, make

    owner = users[0]
    engine, provider, _ = make(session_factory, owner, {**decision(), "evidence_requirements": ["领取方式"]},
                               "[Q1] 需要到窗口领取 [D1.1]\nEND", support_rag_pipeline="semantic_review_parent")
    engine.counter = support_sizing_counter
    engine.answer_sink = MemoryAnswer(SupportEvidenceCatalog(session_factory, owner))
    service = IngestionService(session_factory, tmp_path, counter=support_sizing_counter, context_policy=PARENT_POLICY)
    doc = "# 预约\n\n" + "This section covers ordinary tickets. " * 37
    doc += "\n\n它只允许到窗口领取。\n\n# 预约\n\n此处使用邮寄。"
    job = service.create_job(owner, "self://counter", "手册", doc.encode(), "text/markdown", idempotency_key=None)
    service.run(job.id)
    await engine.retrieval.index_version(owner, job.version_id, provider)
    provider.embed_calls.clear()
    original = provider.generate
    reviews = []

    async def generate(system, prompt, schema):
        if schema.__name__ != "FullReview":
            return await original(system, prompt, schema)
        reviews.append(json.loads(prompt))
        return schema(checks=[check(1)], coverage=[coverage(1, 1)])

    async def rank(q, docs):
        provider.rerank_calls.append((q, docs))
        return [(next(i for i, item in enumerate(docs) if "窗口" in item), 1.0)]

    provider.generate, provider.rerank = generate, rank
    graph = build_support_graph(engine, checkpointer=InMemorySaver())
    cfg = {"configurable": {"thread_id": "parent-resume"}}
    state = await graph.ainvoke({"question": "如何领取预约的票？"}, cfg, interrupt_before=["compose_stream"])
    assert state["adaptive_context"] and state["rag_plan"]["context_policy"] == "adaptive_parent_v1"
    provider.config.support_rag_pipeline = "semantic"
    result = (await graph.ainvoke(None, cfg))["result"]
    assert result["status"] == "completed" and result["citations"][0]["position_verified"]
    assert len(provider.plans) == len(provider.embed_calls) == len(provider.rerank_calls) == len(reviews) == 1
    assert provider.streams[0][1]["limits"]["parent_groups"] == [["D2", "D1"]]
    assert "ordinary tickets" in str(reviews[0]["context"]) and "邮寄" not in str(reviews[0])
    assert "ordinary tickets" not in str(result["citations"][0]["supporting_quotes"])
