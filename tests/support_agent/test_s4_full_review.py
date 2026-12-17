"""Full review uses an isolated SQL index and deterministic local providers."""
import json

import pytest

from techresearch.providers import ProviderError

from .test_s2_keyword_fallback import QUERY_VECTOR, seed
from .test_s4_grounded_answer import deltas
from .test_s4_semantic_rag import PROFILE, decision, make

MODE = "semantic_review_full"
SOURCE = "If monitoring is enabled, the recorder emits a ping immediately after opening a channel."
FACT = "开启监控时，记录器会发出探测信号"
DRAFT = f"[Q1] {FACT} [D1.1]\n[Q2] 只在第一次读取时发送 [D1.1]\nEND"


def check(n, verdict="supported", action="keep", quote=""):
    return dict(claim_id=f"C{n}", verdict=verdict, action=action, quote_id=quote)


def coverage(n, *ids, status="covered"):
    return dict(requirement_id=f"Q{n}", status=status, claim_ids=[f"C{i}" for i in ids])


def subject(sessions, owner, response, draft=DRAFT, material=SOURCE, requirements=("信号", "时机"), **options):
    seed(sessions, owner, [(material, QUERY_VECTOR)], profile=PROFILE)
    plan = {**decision(), "evidence_requirements": list(requirements)}
    agent, p, events = make(sessions, owner, plan, draft, support_rag_pipeline=MODE, **options)
    original = p.generate
    calls = []

    async def generate(system, prompt, schema):
        if "evidence_requirements" in schema.model_fields:
            return await original(system, prompt, schema)
        assert schema.__name__ == "FullReview"
        calls.append(json.loads(prompt))
        if isinstance(response, Exception):
            raise response
        return schema.model_validate(response)

    p.generate = generate
    return agent, p, calls, events


async def test_whole_answer_before_first_delta(session_factory, users):
    reply = dict(checks=[check(1), check(2, "partial", "quote", "S1")],
                 coverage=[coverage(1, 1), coverage(2, 2)])
    agent, p, calls, events = subject(session_factory, users[0], reply)
    agent.answer_review = "model"
    r = await agent.run("开启监控后发送什么，时机如何？")
    assert len(calls) == len(p.plans) == len(p.streams) == len(p.embed_calls) == len(p.rerank_calls) == 1
    packet, = calls
    assert packet["requirements"] == {"Q1": "信号", "Q2": "时机"}
    assert [c["claim_id"] for c in packet["claims"]] == ["C1", "C2"]
    assert r.status == "completed" and r.steps == 2
    assert FACT in r.answer == deltas(events) and SOURCE in r.answer
    assert "第一次" not in r.answer and "[Q" not in r.answer
    assert r.citations[0]["supporting_quotes"][0]["quote"] == SOURCE
    audit, = (v for k, v in events if k == "answer.publication_review")
    assert audit["version"] == "v3" and audit["accepted"] == [1, 2]
    assert FACT not in str(audit) and SOURCE not in str(audit)


async def test_public_fields_are_individual_and_grouped(session_factory, users):
    fields = ["项目编号", "项目编号", "密码", 23, "家庭住址"] + [f"记录{i}" for i in range(9)]
    plan = {**decision(intent="missing"), "evidence_requirements": fields, "missing_evidence": ["明细"]}
    a, p, _ = make(session_factory, users[0], plan, support_rag_pipeline=MODE)
    r = await a.run("项目总数有多少？")
    assert r.status == "awaiting_input" and r.question.count("项目编号") == 1
    assert "密码" not in r.question and "住址" not in r.question
    assert all(f"记录{i}" in r.question for i in range(9))
    assert not p.streams and len(p.plans) == 1 and not p.embed_calls


@pytest.mark.parametrize("failure", [
    TimeoutError(), ProviderError("offline"), dict(checks=[], coverage=[]),
    dict(checks=[dict(check(1), text="伪造"), check(2)], coverage=[coverage(1, 1), coverage(2, 2)]),
    dict(checks=[check(1), check(2, "partial", "quote", "S99")], coverage=[coverage(1, 1), coverage(2, 2)]),
    dict(checks=[check(1), check(1)], coverage=[coverage(1, 1), coverage(2, 1)]),
    dict(checks=[check(1), check(2)], coverage=[coverage(1, 1), coverage(2, 7)]),
])
async def test_review_failure_preserves_baseline_once(session_factory, users, failure):
    agent, _, calls, events = subject(session_factory, users[0], failure)
    r = await agent.run("信号？")
    assert len(calls) == 1 and r.status == "partial" and r.answer == deltas(events)
    assert FACT in r.answer and "伪造" not in r.answer and "复核" in str(r.gaps)


@pytest.mark.parametrize("text,claim", [
    ("Alarm triggers after 12 minutes.", "12 秒后触发警报 [D1.1]"),
    ("Alarm triggers after 12 minutes.", "13 分钟后触发警报 [D1.1]"),
    ("Return 0.", "返回 false [D1.1]"),
    ("Added in version 2.10.", "版本 2.1 引入 [D1.1]"),
    ("delay_left is 9 seconds. delay_right is 4 seconds.", "delay_left 等待 4 秒 [D1.1]"),
    ("delay_left ¶\nDefault: False.", "delay_left 默认值为 true [D1.1]"),
    ("Invoke --record.", "可用 --force [D1.1]"),
    (SOURCE, "正常 [D1.2]"), (SOURCE, "正常 [D9.1]"), (SOURCE, "password=hunter [D1.1]"),
    (SOURCE, "正常 [D1.1][D1.1]"), (SOURCE, "[Q8] 正常 [D1.1]"),
])
async def test_hard_conflicts_never_sent(session_factory, users, text, claim):
    a, _, calls, _ = subject(session_factory, users[0], {}, claim + "\nEND", text)
    result = await a.run("条件是什么？")
    assert not calls and not result.citations and result.status == "partial"


async def test_planned_topics_survive_invalid_expansion(session_factory, users):
    labels = ["@on_start", "-r 参数", "reconnect=False", "用户密码", "user@host", "版本", "条件"]
    reply = dict(checks=[check(1), check(2, "unsupported", "drop")],
                 coverage=[coverage(1, 1)] + [coverage(i, status="missing") for i in range(2, 6)])
    a, p, calls, _ = subject(session_factory, users[0], reply, requirements=labels)
    p.plan.update(strategy="hypothetical", queries=["reconnect=False"])
    result = await a.run("开启监控后发送什么？")
    assert list(calls[0]["requirements"].values()) == [*labels[:3], *labels[-2:]]
    assert p.streams[0][1]["limits"]["requirement_ids"] == list(calls[0]["requirements"])
    assert result.status == "partial" and "第一次" not in result.answer and FACT in result.answer
    assert "条件" in str(result.gaps) and "用户密码" not in str(result.gaps)


async def test_incomplete_generation_and_exhausted_step_use_fallback(session_factory, users):
    a, p, calls, _ = subject(session_factory, users[0], {}, draft=DRAFT)
    limited = await a.run("记录器？", max_steps=1)
    assert FACT in limited.answer and limited.status == "partial" and not calls
    p.reply = DRAFT.removesuffix("END")
    unfinished = await a.run("记录器会发送什么？")
    assert FACT in unfinished.answer and unfinished.status == "partial" and not calls


async def test_preserve_condition_and_order_and_remove_unsupported(session_factory, users):
    draft = "[Q2] 开启监控时打开通道后立即发出 [D1.1]\n" + DRAFT
    reply = dict(checks=[check(1), check(2), check(3, "unsupported", "drop")],
                 coverage=[coverage(1, 2), coverage(2, 1)])
    a, _, calls, events = subject(session_factory, users[0], reply, draft=draft)
    r = await a.run("发送什么，触发条件呢？")
    assert len(calls) == 1 and r.status == "completed"
    assert r.answer == deltas(events) and r.answer.startswith(FACT) and "第一次" not in r.answer
    assert r.answer.count("开启监控时") == 2


async def test_previous_version_does_not_override_full_checkpoint(session_factory, users):
    from langgraph.checkpoint.memory import InMemorySaver

    from techresearch.support.graph import build_support_graph

    reply = dict(checks=[check(1), check(2, "unsupported", "drop")],
                 coverage=[coverage(1, 1), coverage(2, status="missing")])
    a, p, calls, _ = subject(session_factory, users[0], reply)
    graph = build_support_graph(a, checkpointer=InMemorySaver())
    config = {"configurable": {"thread_id": "frozen-v3"}}
    state = await graph.ainvoke({"question": "发送什么？"}, config, interrupt_before=["compose_stream"])
    assert state["publication_review"] == "v3"
    p.config.support_rag_pipeline = "semantic_review"
    result = (await graph.ainvoke(None, config))["result"]
    assert len(calls) == 1 and result["status"] == "partial" and FACT in result["answer"]


async def test_full_journal_reuses_a_single_review_and_publication(session_factory, users, tmp_path, support_sizing_counter):
    from uuid import uuid4

    from sqlalchemy import select

    from techresearch.storage import SupportRunEvent
    from techresearch.support.checkpoints import SupportGraphJournal
    from techresearch.support.events import SupportEventStore
    from techresearch.support.graph import build_support_graph
    from techresearch.support.ingestion import IngestionService
    from techresearch.support.runtime import SupportRunRuntime

    owner = users[0]
    reply = dict(checks=[check(1), check(2, "unsupported", "drop")],
                 coverage=[coverage(1, 1), coverage(2, status="missing")])
    a, p, calls, _ = subject(session_factory, users[1], reply)
    a.owner_id = owner
    service = IngestionService(session_factory, tmp_path, counter=support_sizing_counter)
    job = service.create_job(owner, "self://manual/" + uuid4().hex, "Manual", SOURCE.encode(),
                             "text/plain", idempotency_key=uuid4().hex)
    service.run(job.id)
    await a.retrieval.index_version(owner, job.version_id, p)
    question = "记录器的信号和时机？"
    row = SupportEventStore(session_factory).append_user_message(owner, "记录", question, uuid4().hex)
    claim = SupportRunRuntime(session_factory).claim(owner, row["run_id"])
    a.bind_storage(session_factory, claim)
    graph = build_support_graph(a, journal=SupportGraphJournal(session_factory, claim))
    for _ in range(2):
        r = (await graph.ainvoke({"question": question}))["result"]
        assert FACT in r["answer"] and "第一次" not in r["answer"] and r["citations"][0]["position_verified"]
    assert len(calls) == len(p.plans) == len(p.streams) == 1
    with session_factory() as db:
        audit, = db.scalars(select(SupportRunEvent.payload).where(
            SupportRunEvent.run_id == claim.run_id, SupportRunEvent.type == "answer.publication_review",
        ))
        assert audit["accepted"] == [1] and FACT not in str(audit)


def build_renderer(parts, boundaries=(), **kwargs):
    from techresearch.support.full_review import FullReviewAnswer
    from techresearch.support.passages import numbered_entry

    entries = []
    for n, (text, pos, version) in enumerate(parts, 1):
        entries.append(dict(id=f"D{n}", observation_id="obs", kind="document",
                            citation=dict(source_version_id=version, artifact_id="file", chunk_id=str(n),
                                          quote=text, start=pos, end=pos + len(text), position_verified=True)))
    packet = dict(question="设置？", limits={}, evidence_catalog=[numbered_entry(e, {}) for e in entries])
    return FullReviewAnswer(json.dumps(packet), entries, boundaries=boundaries, **kwargs)


def test_cross_chunk_value_needs_a_verified_boundary_and_matching_subject():
    heading = "limit_days\n\n(\n\ninteger\n\n)\n\n#"
    body = "For restricted accounts, the setting must be zero."
    parts = [(heading, 0, "v"), (body, len(heading) + 2, "v")]
    draft = "受限账户中 limit_days 必须为 0 [D2.1]\nEND"
    assert not build_renderer(parts).prepare(draft)[0].bound
    bounds = {("v", "file", len(heading), len(heading) + 2)}
    review, _ = build_renderer(parts, bounds).prepare(draft)
    assert review.packet["context"] == {"H1": heading}
    assert [k for k, _ in review.bound["C1"].receipts] == ["D1", "D2"]
    assert not build_renderer(parts, bounds).prepare(draft.replace("limit_days", "limit_hour"))[0].bound
    parts[1] = (body, len(heading) + 2, "different")
    assert not build_renderer(parts, bounds).prepare(draft)[0].bound
    assert not build_renderer(parts, bounds).prepare("有使用限制 [D1.1][D2.1]\nEND")[0].bound


def test_review_cannot_launder_quotes_between_claims():
    r = build_renderer([(SOURCE, 0, "v"), ("The motor stops.", 0, "x")])
    review, _ = r.prepare(DRAFT.replace("时发送 [D1.1]", "时发送 [D2.1]"))
    assert not review.evaluate(dict(checks=[check(1), check(2, "partial", "quote", "S1")],
                                    coverage=[coverage(1, 1, 2)]))


def test_grouped_labels_resolve_individually_in_original_order():
    parts = [(SOURCE + "\n\nThe timestamp is returned in the response.", 0, "v")]
    renderer = build_renderer(parts)
    for labels in ("[D1.2,D1.1]", "[D1.2， D1.1]", "[D1.2][D1.1]"):
        review, _ = renderer.prepare(f"[Q1] 返回时间戳。{labels}\nEND")
        assert review.packet["claims"][0]["evidence"] == ["D1.2", "D1.1"]
    for invalid in ("[D1.1,D1.1]", "[D1.1,D1.3]", "[D1.1,O1]", "[D1.1,D1.2,D1.1]"):
        assert not renderer.prepare(f"返回时间戳 {invalid}\nEND")[0].bound


def test_direct_code_assignment_needs_one_complete_witness():
    first = "The save_item method allows callers to disable writes by passing skip_write.\n\n"
    code = "result = store.save_item(data, skip_write=True, poll_mode=False)"
    claim = "单次 save_item 调用可以传 skip_write=True [D1.1][D1.2]\nEND"
    review, _ = build_renderer([(first + code, 0, "v")]).prepare(claim)
    assert len(review.bound["C1"].receipts) == 2
    for invalid in ("other_item ¶\n\n" + code, code.replace("save_item", "other_item"),
                    code.replace("skip_write=True", "skip_write=False, archive=True")):
        assert not build_renderer([(first + invalid, 0, "v")]).prepare(claim)[0].bound
    assert not build_renderer([(first, 0, "v"), (code, len(first), "v")]).prepare(
        claim.replace("D1.2", "D2.1"))[0].bound


@pytest.mark.parametrize("wrong", [
    "skip_write=False", "poll_mode=True", "min_size=9", "max_size=2", "max_size 为 2", "fake=True",
])
def test_typed_arguments_cannot_swap_values_in_a_single_line(wrong):
    code = "store.save(skip_write=True, poll_mode=False, min_size=2, max_size=9)"
    assert not build_renderer([(code, 0, "v")]).prepare(f"可以传 {wrong} [D1.1]\nEND")[0].bound


def test_additional_numeric_literal_needs_its_own_proof_in_the_same_example():
    source = "@register(watch=True)\ndef job():\n    client.send_event({'level': 50})"
    draft = "示例使用 watch=True 注册后，调用 client.send_event 发送 level 50 [D1.1]\nEND"
    assert build_renderer([(source, 0, "v")]).prepare(draft)[0].bound
    assert not build_renderer([(source, 0, "v")]).prepare(draft.replace("50", "90"))[0].bound


@pytest.mark.parametrize("value,valid", [
    ("1 MiB", True), ("1024 KiB", True), ("1 MB", False), ("1 Mib", False), ("1%", False), ("1", False),
])
def test_size_is_not_a_unitless_number_or_percentage(value, valid):
    renderer = build_renderer([("The storage limit is 1 MiB.", 0, "v")])
    assert bool(renderer.prepare(f"存储上限为 {value} [D1.1]\nEND")[0].bound) is valid


def test_source_substitution_keeps_only_a_verified_local_heading():
    from techresearch.support.full_review import AnswerAssembler, FullReview

    sentence = "When enabled, the scanner processes delayed uploads."
    for heading in ("scan_late ¶\n\n", "scan_late ¶\n\nanother_field ¶\n\n", ""):
        renderer = build_renderer([(heading + sentence, 0, "v")])
        review, _ = renderer.prepare("scan_late 会扫描所有上传 [D1.1]\nEND")
        checked = FullReview(checks=[check(1, "partial", "quote", "S1")], coverage=[coverage(1, 1)])
        assembler = AnswerAssembler(renderer.binder, review)
        text = assembler.assemble(checked)
        assert sentence in text and "所有" not in text
        single = heading.count("¶") == 1
        assert ("scan_late" in review.packet["quotes"]["S1"]) == single
        assert ("scan_late" in text) == single
        receipts = assembler.witnesses[text]
        assert [p["quote"] for _, p in receipts] == (["scan_late", sentence] if single else [sentence])
        assert renderer.binder.verified(receipts)


def test_expansion_preserves_safe_boolean_values_and_rejects_credentials():
    from techresearch.support.semantic_rag import FullRetrievalPlan

    def plan(query):
        parsed = FullRetrievalPlan(**decision("hypothetical", query),
                                   evidence_requirements=["验证"], missing_evidence=[])
        return parsed.checked("配置说明？")

    assert plan("feature_x=True effect")["queries"] == ["feature_x True effect"]
    assert not plan("api_key=False")["queries"] and not plan("private@email.com")["queries"]


def test_option_identity_does_not_import_other_options_or_numbers():
    heading = "--archive-mode=\n\nmethod"
    content = "This option is ignored when streaming is enabled."
    part = [(heading, 0, "v"), (content, len(heading) + 2, "v")]
    bounds = {("v", "file", len(heading), len(heading) + 2)}
    text = "开启流式处理时 --archive-mode 被忽略 [D2.1]\nEND"
    review = build_renderer(part, bounds).prepare(text)[0]
    assert review.packet["context"] == {"H1": "--archive-mode"}
    assert not build_renderer(part).prepare(text)[0].bound
    assert not build_renderer(part, bounds).prepare(text.replace("被忽略", "需要 42 秒"))[0].bound
    part[1] = ("--archive-new\n\n" + content, len(heading) + 2, "v")
    assert not build_renderer(part, bounds).prepare(text)[0].bound


def test_assembly_limit_recomputes_coverage_and_prioritizes_questions():
    from techresearch.support.full_review import AnswerAssembler, FullReview

    r = build_renderer([(SOURCE, 0, "v")])
    r.requirements = {"Q1": "主体", "Q2": "补充信息"}
    draft = "".join(f"信号为{v} [D1.1]\n" for v in "甲乙丙丁戊己庚辛壬癸") + "END"
    review, _ = r.prepare(draft)
    checked = FullReview.model_validate(dict(checks=[check(i) for i in range(1, 11)],
                                             coverage=[coverage(1, *range(1, 10)), coverage(2, 10)]))
    assembler = AnswerAssembler(r.binder, review)
    text = assembler.assemble(checked)
    assert len(text.split("\n\n")) == 8 and "癸" in text
    assert assembler.coverage[0]["status"] == "partial" and assembler.gaps


def test_continuations_distinguish_identity_from_scalar_evidence():
    intro = "The switch named user_filter decides whether to export an eligible result to the new partition."
    tail = "This is done only if the switch returns True."
    source = intro + "\n\n" + tail
    text = "只有 user_filter 返回 True 才会导出 [D1.2]\nEND"
    review = build_renderer([(source, 0, "v")]).prepare(text)[0]
    assert review.packet["context"]["H1"].strip() == intro
    assert review.bound["C1"].primary[0].text == tail
    for invalid in [source.replace("True", "False"), source.replace("switch returns", "other_filter returns")]:
        assert not build_renderer([(invalid, 0, "v")]).prepare(text)[0].bound


def test_inline_punctuation_requires_evidence_and_does_not_allow_markdown_heading():
    text = "分隔符 # 表示两个词之间的边界 [D1.1]\nEND"
    source = "The separator # is used between two words."
    assert build_renderer([(source, 0, "v")]).prepare(text)[0].bound
    assert not build_renderer([(source.replace("#", "."), 0, "v")]).prepare(text)[0].bound
    assert not build_renderer([(source, 0, "v")]).prepare("# " + text)[0].bound


def test_uncertain_default_can_only_offer_the_exact_versioned_sentence():
    source = "The sensor is enabled by default since version 4.8."
    text = "传感器自 4.8 版起默认启用 [D1.1]\nEND"
    renderer = build_renderer([(source, 0, "v")])
    review, _ = renderer.prepare(text)
    assert review.bound["C1"].extract.text == source
    assert source in review.packet["claims"][0]["text"] and "传感器" not in str(review.packet)
    assert not build_renderer([(source, 0, "v")]).prepare(text.replace("4.8", "4.9"))[0].bound


def test_implicit_default_must_match_one_field_and_one_value():
    source = "Tool.\n\nbatch_limit\n\n¶\n\nSize of one batch. By default, this option is set to 8."
    text = '{"subject":"batch_limit","relation":"default_value","value":8,"evidence":"D1.1"}\nEND'
    review = build_renderer([(source, 0, "v")]).prepare(text)[0]
    assert "batch_limit 原文写道" in review.bound["C1"].claim.text
    for wrong in [text.replace("8", "7"), text.replace("batch_limit", "other_size")]:
        assert not build_renderer([(source, 0, "v")]).prepare(wrong)[0].bound


async def test_source_removal_before_delta_and_no_duplicate_on_ambiguous_send():
    from types import SimpleNamespace

    from scripts.replay_full_review import stream

    async def changed():
        return []

    class Journal:
        def load(self, key, request):
            return {"request": {"wire": "different"}} if key.endswith(".started") else None

    agent = SimpleNamespace(counter=SimpleNamespace(count=len), dispatcher=None, provider=SimpleNamespace(),
                            call_profile=lambda: {})
    renderer = build_renderer([(SOURCE, 0, "v")], revalidate=changed)
    output = [s async for s in renderer.reviewed_stream(
        stream(FACT + " [D1.1]\nEND"), agent, dict(steps=1, max_steps=2), None, Journal(), lambda: False,
    )]
    assert FACT not in str(output) and renderer.summary["status"] == "source_changed"
    assert renderer.summary["charged_step"] and not renderer.witnesses


async def test_journal_result_is_checked_again_before_publication():
    from types import SimpleNamespace

    from scripts.replay_full_review import stream

    async def dispatch(*args):
        # Restoring an outcome must not skip claim authorization.
        return dict(status="reviewed", charged_step=True,
                    review=dict(checks=[check(1, "partial", "quote", "S88")], coverage=[coverage(1, 1)]))

    agent = SimpleNamespace(counter=SimpleNamespace(count=len), dispatcher=None, provider=SimpleNamespace(),
                            call_profile=lambda: {})
    renderer = build_renderer([(SOURCE, 0, "v")])
    output = [s async for s in renderer.reviewed_stream(
        stream(FACT + " [D1.1]\nEND"), agent, dict(steps=1, max_steps=2), dispatch, None, lambda: False,
    )]
    assert FACT in output[0] and renderer.summary["status"] == "invalid_review"
    assert "复核" in str(renderer.gaps)
