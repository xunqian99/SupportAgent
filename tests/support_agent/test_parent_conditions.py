"""New domains, exact conditional witnesses and protected document scope."""

from dataclasses import replace
from types import SimpleNamespace

import pytest
from sqlalchemy import update

from techresearch.storage import SupportChunk, SupportSource, SupportSourceVersion
from techresearch.support.full_review import AnswerAssembler, FullReview
from techresearch.support.parent_context import POLICY
from techresearch.support.parent_site import site_need, site_notice
from techresearch.support.retrieval import SupportRetrievalService, merge_candidates
from techresearch.support.semantic_rag import ParentRetrievalPlan

from .test_parent_scope import prepare, verify_publication
from .test_s2_keyword_fallback import FAR_VECTOR, PROFILE, QUERY_VECTOR, seed
from .test_s4_full_review import build_renderer, check, coverage


@pytest.mark.parametrize(("clause", "word"), [
    ("我的导出操作花了多少毫秒", "计时"),
    ("我们昨日的进程运行的是哪个版本", "版本"),
    ("我上次运行实际分出了几组", "计数"),
    ("刚才那一帧它处在哪个位置", "位置"),
    ("我今天一共花了几分钟", "计时"),
])
def test_mixed_fields_match_requested_observation(clause, word):
    assert word in site_notice(site_need("导出方式有哪些？" + clause + "？"))
    assert not site_need("导出方式有哪些？文档中默认生成几组？")


def test_identifying_the_first_batch_requires_order():
    plan = ParentRetrievalPlan(intent="missing", strategy="direct", queries=[],
                               missing_evidence=["逐批输出"], evidence_requirements=["各批是否变化的标记"])
    assert "顺序" in str(plan.checked("昨晚处理的第一批发生变化的记录是哪批？"))
    assert "顺序" not in str(plan.checked("昨晚处理的记录有几批发生变化？"))


def titled(title, question, source, part, claim):
    renderer = build_renderer([(source, 0, "v")], parent_groups=[])
    renderer.question = renderer.binder.question = question
    for label, p in renderer.binder.parts.items():
        renderer.binder.parts[label] = replace(p, title=title)
    tag, = [k for k, p in renderer.binder.parts.items() if part in p.text]
    review, _ = renderer.prepare(f"{claim} [{tag}]\nEND")
    return renderer, review


async def test_version_note_can_supply_exact_quote_without_transferring_the_version():
    text = "Changed in version 3.7.4: Numeric IDs now select the columns directly, not rows 0 and 1."
    claim = "Table.load 从 3.7.4 版改成按列选择，不再使用行 0 和 1"
    args = ("Reference Table.load", "Table.load 从哪个版本改变？", text, "Numeric")
    assert "Changed in version" in await verify_publication(*titled(*args, claim))
    for bad in (claim.replace("3.7.4", "3.7.5"), claim.replace("Table.", "Row.")):
        assert not titled(*args, bad)[1].bound


async def test_flag_for_an_optional_result_cannot_be_taken_from_another_field():
    source = "reverse_map ndarray, optional\n\nIndices for original order. Only provided if keep_order is True."
    claim = "keep_order 为 True 时才返回 reverse_map"
    assert "keep_order" in await verify_publication(*prepare("如何取得恢复顺序的索引？", source, "provided", claim))
    for bad in (claim.replace("True", "False"), claim.replace("order", "count"), claim.replace("map", "ids")):
        assert not prepare("如何取得索引？", source, "provided", bad)[1].bound


async def test_english_comparison_requires_both_operands_and_direction():
    text = "When upper_edge is less than lower_edge, all values are set to upper_edge."
    claim = "当 upper_edge 小于 lower_edge 时所有值为 upper_edge"
    assert "upper_edge" in await verify_publication(*prepare("范围非法时？", text, "When", claim))
    for bad in (text.replace("less", "greater"), text.replace("is", "is not"),
                text.replace("lower", "bound"), text.replace("lower_edge,", "lower_edge + margin,")):
        assert not prepare("范围非法时？", bad, "When", claim)[1].bound


def test_zeros_can_be_bound_to_direct_fill_action_only():
    text = "By contrast buffer.expand(new_size) fills with zeros instead of repeating copies."
    claim = "buffer.expand(new_size) 用零填充"
    assert prepare("buffer.expand 用什么填充？", text, "expand", claim)[1].bound["C1"].claim.text == claim
    for bad in (text.replace("zeros", "ones"), text.replace("buffer", "array"), text.replace("fills", "never fills")):
        assert not prepare("buffer.expand 如何填充？", bad, "expand", claim)[1].bound


def test_numeric_range_needs_identical_bounds_in_same_order_and_named_parameter():
    text = ("描述\n\n参数 ratio 被限制在范围 [0, 1] 内。"
            "如果 ratio 等于 0 则 Seq.Mix(a,b,ratio) 返回第一项。")
    claim = "Seq.Mix 的 ratio 限制在范围 [0, 1] 内"
    assert prepare("Seq.Mix 的 ratio 范围", text, "限制", claim)[1].bound["C1"].claim.text == claim
    for bad in (claim.replace("0, 1", "1, 0"), claim.replace("0, 1", "0, 2"), claim.replace("ratio", "amount")):
        assert not prepare("Seq.Mix 的 ratio 范围", text, "限制", bad)[1].bound


def test_question_does_not_prove_an_unquoted_typed_signature():
    source = "Returns a point between the lower and upper bounds of the interval."
    claim = "Mix(float width, float limit) 返回区间内的点"
    assert not prepare("Mix 的返回值", source, "Returns", claim)[1].bound
    declaration = "public static float Mix(float width, float limit);\n\n"
    _, review = prepare("Mix 的返回值", declaration + source, "Returns", claim)
    assert "float width" in str(review.bound["C1"].receipts)


async def test_option_quote_preserves_the_actual_heading_and_both_spans():
    src = "记录项\n\n-Hold\n\n指示命令等待所有结果。允许调用方等待管道完全排空。"
    rr, review = prepare("什么选项可以等待？", src, "指示", "使用 Hold 参数可以等待所有结果")
    sid = next(key for key, t in review.packet["quotes"].items() if "指示" in t)
    reply = FullReview(checks=[check(1, "partial", "quote", sid)], coverage=[coverage(1, 1)])
    assembler = AnswerAssembler(rr.binder, review)
    assert "-Hold" in assembler.assemble(reply)
    witnesses, = assembler.witnesses.values()
    assert len(witnesses) == 2 and rr.binder.verified(witnesses)


async def test_named_default_in_a_parameter_section_keeps_the_exact_number():
    src = "开关: False\n\n-Levels\n\n指定要显示的项数。有效范围是 0 到 60。默认值是 4。"
    raw = '{"subject":"Levels","relation":"default_value","value":4,"evidence":"D1.1"}\nEND'
    rr = build_renderer([(src, 0, "v")], parent_groups=[])
    rv, _ = rr.prepare(raw)
    assert "4" in await verify_publication(rr, rv)
    for bad in (raw.replace(":4", ":0"), raw.replace("Levels", "Scale")):
        assert not rr.prepare(bad)[0].bound
    for msg in ("仅在低负载下。", "仅在版本 1 中。", "如果流式处理已启用。"):
        limited = build_renderer([(src.replace("默认值是", msg + "默认值是"), 0, "v")], parent_groups=[])
        assert not limited.prepare(raw)[0].bound


async def test_command_pronoun_and_option_have_to_keep_their_origin():
    intro = "说明\n\nRead-Map cmdlet 专门用于映射文件或数据库导出结果， 从自定义映射集合读取属性，输出每一个记录中的可选属性和数据。\n\n"
    body = "如果出现同名字段，此 cmdlet 只保留最后一项。"
    q = "Read-Map 同名字段的处理规则"
    claim = "Read-Map 对同名字段只保留最后一项"
    rr, rv = prepare(q, intro + body, "如果", claim)
    assert claim in await verify_publication(rr, rv)
    assert len(rv.bound["C1"].receipts) == 2
    assert not prepare(q, intro.replace("Read", "Set") + body, "如果", claim)[1].bound


async def test_labelled_chain_is_bound_to_the_correct_row_or_rejected():
    intro = "For mode lower, the first valid point is chosen. For upper, choose the last valid point."
    lower = "lower val[j-1] < t <= val[j]"
    upper = "upper val[j-1] <= t < val[j]"
    claim = "mode='lower' 时取首个位置，满足 val[j-1] < t <= val[j]"
    rr = build_renderer([(intro, 0, "v"), (lower, len(intro) + 2, "v"),
                         (upper, len(intro) + len(lower) + 4, "v")], parent_groups=[])
    assert len(rr.binder.parts) == 3
    rv, _ = rr.prepare(claim + " [D2.1][D1.1]\nEND")
    final = await verify_publication(rr, rv)
    assert "首个" in final and "<" not in final
    for bad in [claim.replace("mode", "other"), claim.replace("lower", "upper"), claim.replace("j-1", "j-2"),
                claim.replace(" < ", " > "), claim + "<script>"]:
        assert not rr.prepare(bad + " [D2.1][D1.1]\nEND")[0].bound


async def test_option_label_in_previous_numbered_passage_has_its_own_receipt():
    src = ("-Distinct\n\n指示 Order-Items 从表中删除重复项，只返回集合中的唯一元素。第一个实例包含在排序输出中。\n\n"
           "唯一模式不区分大小写。仅按字符大小写不同的两个字符串被视为相同。")
    claim = "Order-Items -Distinct 不区分大小写"
    q = "Order-Items -Distinct 如何区分大小写？"
    rr, rv = prepare(q, src, "唯一模式", claim)
    assert claim in await verify_publication(rr, rv)
    assert len(rv.bound["C1"].receipts) == 2
    for bad in (src.replace("-Distinct", "-Simple"), src.replace("Order-", "Select-")):
        assert not prepare(q, bad, "唯一模式", claim)[1].bound


@pytest.mark.parametrize("release", ["", "\n\nAvailable since:\n\nProject version 1.0.0"])
async def test_version_note_with_implicit_command_gets_one_slot_inside_the_cap(session_factory, users, release):
    owner = users[0]
    question = "EXPORT 从哪个版本开始支持 range 参数？"
    target = "History\n\nStarting with release 4.2.0: Added the range argument."
    for who, deleted in ((owner, False), (users[1], False), (owner, True)):
        body = [("EXPORT range 参数常规说明" + release, QUERY_VECTOR),
                (target + (" hidden" if who != owner or deleted else ""), FAR_VECTOR)]
        version, ids = seed(session_factory, who, body, deleted=deleted)
        with session_factory.begin() as s:
            s.execute(update(SupportSource).where(SupportSource.id == s.get(SupportSourceVersion, version).source_id)
                      .values(title="Manual EXPORT"))
            s.execute(update(SupportChunk).where(SupportChunk.id == ids[1]).values(start=130, end=130+len(body[1][0])))
    for i in range(31):
        seed(session_factory, owner, [(f"EXPORT reference {i}", QUERY_VECTOR)])
    ranked = []

    async def embed(texts):
        return [QUERY_VECTOR for _ in texts]

    def rerank(question, texts):
        ranked.extend(texts)
        order = sorted(range(len(texts)), key=lambda i: (target in texts[i], "常规说明" not in texts[i]))
        return [(i, 1 / (j+1)) for j, i in enumerate(order)]

    result = await SupportRetrievalService(session_factory, profile=PROFILE).search_plan(
        owner, question, SimpleNamespace(embed=embed, rerank=rerank),
        scheme="hybrid_rerank", limit=8, context_counter=SimpleNamespace(count=len),
        plan=dict(queries=[], strategy="direct", ranked_limit=5, context_policy=POLICY),
    )
    assert len(ranked) <= 30 and all("hidden" not in t for t in ranked)
    assert target in [h["text"] for h in result if "context_for" not in h]


def test_version_branch_preserves_history_outside_the_overlapping_passage():
    shared = "Most of this text occurs in both chunks. " * 8
    head = "Existing command. "
    history = "Starting with release 4.2.0: Added an argument."

    def hit(key, start, text):
        return dict(chunk_id=key, source_version_id="manual", start=start, end=start + len(text), text=text)

    lead = hit("a", 0, head + shared)
    tail = hit("b", len(head), shared + history)
    batches = [[lead], [lead], [tail]]
    # A plain overlapping result still collapses onto a stronger representative.
    assert merge_candidates(batches)[1][-1] == ["a"]
    hits, leaders = merge_candidates(batches, version_notes={"b"})
    assert [h["chunk_id"] for h in hits] == ["a", "b"]
    assert leaders[-1] == ["b"]
    # A longer result containing the complete note needs no second slot.
    full = hit("a", 0, head + shared + history)
    hits, leaders = merge_candidates([[full], [full], [tail]], version_notes={"b"})
    assert [h["chunk_id"] for h in hits] == ["a"]
    assert leaders[-1] == ["a"]


def test_signature_in_earlier_passage_requires_exact_argument_order_and_nearest_declaration():
    q = "Mix 函数返回什么？"
    decl = "public static float Mix(float left, float right);\n\n"
    intro = "Parameters\n\nleft The lower limit of the interval and the starting value of the interpolation.\n\n"
    effect = "Returns the midpoint of the interval."
    claim = "Mix(float left, float right) 返回区间中点"
    rr, rv = prepare(q, decl + intro + effect, "Returns", claim)
    assert len(rv.bound["C1"].receipts) == 2 and rr.binder.verified(rv.bound["C1"].receipts)
    for src in (decl.replace("left, float right", "right, float left") + intro,
                decl + intro + decl.replace("Mix", "Scale")):
        assert not prepare(q, src + effect, "Returns", claim)[1].bound


async def test_declared_range_may_have_its_function_in_a_later_sentence():
    text = "参数 size 限制在范围 [0, 4] 内。 If size = 0, Data.Trim(items, size) returns no items."
    q = "Data.Trim 的 size 范围"
    claim = "Data.Trim 的参数 size 限制在范围 [0, 4] 内"
    rr, rv = prepare(q, text, "限制", claim)
    assert "[0, 4]" in await verify_publication(rr, rv)
    for bad in [claim.replace("size", "index"), claim.replace("[0, 4]", "[4, 0]"), claim.replace("Trim", "Sort")]:
        assert not prepare(q, text, "限制", bad)[1].bound


def test_bad_quote_action_on_unsupported_row_cannot_discard_a_valid_sibling_or_publish_the_quote():
    rr = build_renderer([("All invalid requests are rejected. Empty arguments are ignored.", 0, "v")],
                        parent_groups=[])
    rv, _ = rr.prepare("非法请求被拒绝 [D1.1]\n空参数会报错 [D1.1]\nEND")
    result = rv.evaluate(FullReview(checks=[check(1), check(2, "unsupported", "quote", "S2")],
                                    coverage=[coverage(1, 1, 2)]))
    review = FullReview.model_validate(result["review"])
    assert review.coverage[0].status == "partial" and review.coverage[0].claim_ids == ["C1"]
    body = AnswerAssembler(rr.binder, rv).assemble(review)
    assert "非法请求" in body and "空参数" not in body and "Empty" not in body


def test_option_heading_does_not_cross_a_different_option_or_a_new_section():
    intro = "-Hold\n\n指示 Read-Map 等待所有结果，随后输出全部记录，默认按请求顺序返回。每个请求单独跟踪执行进度和失败情况，所有请求结束后关闭通道。\n\n"
    body = "仅返回最近一次的结果。"
    for boundary in ("-Other\n\n", "参数属性\n\n", "不同的含义在这个独立的选项组中说明，不能向上查找其他选项。本组描述独立的选项行为，不应借用上一组的语义。\n\n"):
        assert not prepare("Read-Map -Hold 的含义", intro + boundary + body, "仅返回", "Read-Map -Hold 仅返回最近一次结果")[1].bound


async def test_mismatched_command_cannot_prove_a_default_choice():
    prefix = "-Engine\n\n指定要使用的计算引擎。可以选择合适类型的引擎进行处理，处理性能和参数配置要求参见各自的文档。下面列出可以选择的计算引擎类型以及省略参数时的行为。\n\n"
    source = prefix + "ABC\n\nDEF\n\n如果省略此参数，则默认值为 ABC。"
    q, c = "Read-Tags 默认使用什么？", "Read-Tags 的 -Engine 默认使用 ABC"
    rr, rv = titled("Read-Tags", q, source, "如果省略", c)
    assert "默认值为 ABC" in await verify_publication(rr, rv)
    assert not titled("Write-Tags", q, source, "如果省略", c)[1].bound
    assert not titled("Read-Tags", q, source, "如果省略", c.replace("ABC", "DEF"))[1].bound
