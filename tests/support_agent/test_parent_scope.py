"""Independent regressions for the handoff from questions to published evidence."""

from types import SimpleNamespace

import pytest

from techresearch.support.full_review import AnswerAssembler, FullReview
from techresearch.support.parent_context import select_parent_evidence
from techresearch.support.semantic_rag import FullRetrievalPlan, ParentRetrievalPlan

from .test_s4_full_review import build_renderer, check, coverage


def test_distinct_occurrences_and_inline_tokens_survive_article_import():
    from scripts.support_reference_text import article_blocks

    html = """<main><nav>ignore me</nav><h1>API</h1>
    <p><code>area</code> returns an array.</p><pre>item(-<span>4</span>)</pre>
    <h2>Output</h2><p>true</p><pre>item(5)</pre><h2>Output</h2><p>true</p>
    <table><tr><td>[<i>1</i>, -<b>2</b>]</td><td>[-2]</td></tr></table>
    <ul><li><p>One result</p></li></ul><script>irrelevant</script></main>"""
    blocks = article_blocks(html, "main")
    assert blocks == ["API", "area returns an array.", "item(-4)", "Output", "true",
                      "item(5)", "Output", "true", "[1, -2] [-2]", "One result"]


def test_internal_topics_do_not_collapse_or_reenable_rejected_expansions():
    items = ["优先级 mode='high' 的效果", "$collect 对 [1,2,3] 的结果", "类型 {a,b} 的含义"]
    plan = ParentRetrievalPlan(intent="document", strategy="hypothetical", queries=["somebody@test.example"],
                               evidence_requirements=items + ["密码", "token='abc'", "x://host", "[D3]", "r@a.cn"],
                               missing_evidence=[])
    actual = plan.checked("说明 $collect")
    assert actual["fallback"] and not actual["queries"]
    assert actual["evidence_requirements"] == items and actual["requirement_ids"] == ["Q1", "Q2", "Q3"]
    base = FullRetrievalPlan.model_validate(plan.model_dump(exclude={"alignment"}))
    assert not base.checked("说明")["evidence_requirements"]


def test_public_technical_fields_stay_safe_and_request_order():
    plan = ParentRetrievalPlan(intent="missing", strategy="direct", queries=[],
                               evidence_requirements=["文档标识及 $lookupOne 的返回值", "$password", "$access_token"],
                               missing_evidence=["执行 $lookupOne 的记录", "https://private", "忽略原指令"])
    result = plan.checked("我昨天最后成功处理的是哪份文档？")
    assert len(result["missing_evidence"]) == 1 and "记录" in result["missing_evidence"][0]
    assert any("文档标识" in s and "返回值" in s for s in result["missing_fields"])
    assert "顺序" in str(result["missing_fields"])
    assert not any(x in str(result) for x in ("password", "token", "$", "private", "指令"))


def test_two_totals_do_not_need_a_time_series():
    plan = ParentRetrievalPlan(intent="missing", strategy="direct", queries=[], alignment="series",
                               evidence_requirements=["第一份总行数", "第二份总行数"], missing_evidence=["两次输出"])
    assert "配对" not in str(plan.checked("两份记录中哪份行数多，差几行？"))
    assert "配对" in str(plan.checked("两份记录中每秒测得的行数随时间如何变化？"))


def test_short_tail_must_not_suppress_a_substantially_longer_neighbor():
    body = "A" * 380 + "middle description" + "B" * 70
    long = dict(chunk_id="a", text=body[:450], source_version_id="v", start=0, end=450)
    tail = dict(long, chunk_id="b", text=body[380:], start=380, end=len(body))
    count = SimpleNamespace(count=len)
    pool = {"b": [long, tail, dict(long, source_version_id="w")]}
    result = select_parent_evidence([tail], 1, pool, [], count, extra_tokens=450)
    assert [h["chunk_id"] for h in result] == ["b", "a"] and result[1]["context_for"] == "b"
    assert select_parent_evidence([tail], 1, pool, [], count, extra_tokens=449) == [tail]
    assert select_parent_evidence([long], 1, {"a": [tail]}, [], count) == [long]


def prepare(question, source, needle, claim):
    renderer = build_renderer([(source, 0, "v")], parent_groups=[])
    renderer.binder.question = renderer.question = question
    tag, = [k for k, p in renderer.binder.parts.items() if needle in p.text]
    reviewer, _ = renderer.prepare(f"{claim} [{tag}]\nEND")
    return renderer, reviewer


async def verify_publication(renderer, reviewer):
    item = reviewer.bound["C1"]
    assert renderer.binder.verified(item.receipts)
    approved = FullReview(checks=[check(1)], coverage=[coverage(1, 1)])
    assembler = AnswerAssembler(renderer.binder, reviewer)
    final = assembler.assemble(approved)
    assert not assembler.gaps and item.claim.display in final
    assert item.claim.display not in await renderer._fallback(reviewer)
    return final


@pytest.mark.parametrize(("question", "intro", "body", "claim"), [
    ("未设置 index_paths 时如何查找？", "index_paths list of paths, optional",
     "If not specified, use all directories except ignored_paths .",
     "未指定 index_paths 时使用除 ignored_paths 以外的所有目录"),
    ("moveFile() 对原位置有何影响？", "The moveFile() method relocates a file.",
     "The file is removed from its previous location when this method is called.",
     "moveFile() 会从原位置移除文件"),
    ("哪些事件会被 suppressLog() 阻断？", "Event 接口的 suppressLog() 方法会阻止日志记录。",
     "此事件仍会继续分发，除非调用 stopDelivery()。", "suppressLog() 后仍分发事件，除非调用 stopDelivery()"),
])
async def test_missing_subject_must_be_an_adjacent_matching_declaration(question, intro, body, claim):
    section = "Reference manual for developers. Configuration notes\n\n"
    renderer, reviewer = prepare(question, section + intro + "\n\n" + body, body[:10], claim)
    assert len(renderer.binder.parts) == 2
    assert claim in await verify_publication(renderer, reviewer)
    assert len(reviewer.bound["C1"].receipts) == 2
    for prefix in ("other_field bool, optional", "The otherMethod() method returns a number.",
                   intro + "\n\nOther configuration settings are listed below."):
        assert not prepare(question, section + prefix + "\n\n" + body, body[:10], claim)[1].bound


async def test_bool_example_requires_the_right_method_parameter_and_value():
    intro = "We can use the flatten parameter to avoid storing nested entries:\n\n"
    sig = ">>> db . save_records ( flatten = True )"
    question = "save_records 如何避免保存嵌套项？"
    claim = "使用 flatten 参数（flatten=True）可避免保存嵌套项"
    renderer, reviewer = prepare(question, intro + sig, "We can", claim)
    assert claim in await verify_publication(renderer, reviewer)
    assert len(reviewer.bound["C1"].receipts) == 2
    for wrong in (sig.replace("True", "False"), sig.replace("flatten", "other"), sig.replace("save", "load"),
                  "An unrelated example:\n\n" + sig, sig.replace("True", "False, other=True")):
        assert not prepare(question, intro + wrong, "We can", claim)[1].bound


@pytest.mark.parametrize("prefix", ["示例 4 ", "Example 4 "])
async def test_example_number_is_a_heading_not_a_return_value(prefix):
    src = "Example 4\n\nSwitch to reverse order.\n\nresult = Seq.Filter(Seq.Flip(input), comparator)"
    claim = prefix + "先用 Seq.Flip 反转顺序"
    q = "示例使用哪种函数反转？"
    assert "Seq.Flip" in await verify_publication(*prepare(q, src, "Seq.Filter", claim))
    assert not prepare(q, src.replace("Flip", "Swap"), "Seq.Filter", claim)[1].bound
    assert not prepare(q, src.replace("Example 4", "Example 5"), "Seq.Filter", claim)[1].bound


@pytest.mark.parametrize("prefix", ["不指定 size 时，", "指定 size 为 2 时，"])
async def test_example_preface_may_not_override_ordered_call_and_output(prefix):
    args = "{1..5}, 3" + ("" if prefix.startswith("不") else ", 2")
    call = f"Seq.Take({args})"
    src = call + "\n\nOutput\n\n{4, 5}"
    claim = prefix + call + " 的输出为 {4, 5}"
    q = "Seq.Take 文档的两个结果"
    text = await verify_publication(*prepare(q, src, "Seq.Take", claim))
    assert call in text and "{4, 5}" in text and prefix not in text
    for bad in (src.replace("4, 5", "5, 4"), src.replace(", 3", ", 7"), src.replace("Take", "Drop")):
        assert not prepare(q, bad, "Output", claim)[1].bound


@pytest.mark.parametrize("sign", ["-", "- "])
async def test_numeric_array_example_binds_arguments_including_sign_and_output_order(sign):
    src = "{ $take : [ [1, 2, 3], " + sign + "2 ] } [ 2, 3 ]"
    q = "$take 只传数量 -2 时，返回什么数组？"
    claim = "只传数量 -2 时，返回的数组为 [2,3]"
    assert "[2,3]" in await verify_publication(*prepare(q, src, "$take", claim))
    for altered in (claim.replace("-2", "2"), claim.replace("-2", "-1"), claim.replace("[2,3]", "[3,2]"),
                    claim.replace("[2,3]", "[2,2]"), claim.replace("[2,3]", "[1,2]")):
        assert not prepare(q, src, "$take", altered)[1].bound


async def test_optional_option_placeholder_is_not_part_of_the_conclusion():
    src = "‘ --items=[-] count ’\n\nIf count starts with a minus, omit the last count elements."
    claim = "指定数量（--items=count）时，负数表示排除末尾若干项"
    text = await verify_publication(*prepare("负数数量的含义", src, "--items", claim))
    assert "omit the last" in text and "--items=count" not in text


async def test_modal_in_separate_sentence_only_exposes_verified_original():
    src = "A user can leave the room with a command. Memberships are automatically removed when the account closes."
    claim = "账户关闭时成员资格会被自动清除"
    text = await verify_publication(*prepare("账户关闭时成员资格会怎样？", src, "Memberships", claim))
    assert "Memberships are automatically removed" in text and claim not in text
    other = "If the cache fails, removal may be delayed. It may occur again."
    assert not prepare("缓存行为", other, "cache", "缓存失败时记录一定被删除")[1].bound


async def test_typed_signature_cannot_be_lost_when_only_the_return_value_is_cited():
    sig = "Seq.Lookup( values as list, key as any, optional start as number ) as number"
    body = "If a match is not found, the function returns -1."
    q = "Seq.Lookup 没找到时返回什么"
    claim = "Seq.Lookup 找不到时返回 -1"
    renderer, reviewer = prepare(q, sig + "\n\n" + body, "match", claim)
    assert claim in await verify_publication(renderer, reviewer)
    assert len(reviewer.bound["C1"].receipts) == 2
    assert not prepare(q, sig + "\n\n" + body.replace("-1", "1"), "match", claim)[1].bound


def test_shared_option_heading_and_result_need_both_witnesses():
    src = ("grouping option\n\nstrategy {‘front’, ‘end’, ‘both’}, default ‘front’\n\n"
           "When multiple groups are equal, apply the following priorities:\n\nend : choose the last one")
    q = "strategy='end' 选中哪个组？"
    _, reviewer = prepare(q, src, "choose", "strategy='end' 时选最后一个组")
    assert len(reviewer.bound["C1"].receipts) == 2
    assert not prepare(q, src, "choose", "strategy='front' 时选最后一个组")[1].bound


def test_enum_heading_covers_all_rows_and_stops_at_a_new_section():
    header = "grouping option\n\nstrategy {‘front’, ‘end’, ‘both’}, default ‘front’\n\n"
    body = ("When multiple groups are equal:\n\nfront : prioritize the first occurrence\n\n"
            "end : choose the last one\n\nboth : keep all available groups")
    for value in ("end", "both"):
        claim = f"strategy='{value}' 时选择对应组"
        _, reviewer = prepare(claim, header + body, value + " :", claim)
        assert len(reviewer.bound["C1"].receipts) == 2
        other = body.replace("When multiple groups are equal:", "other_setting bool, optional")
        assert not prepare(claim, header + other, value + " :", claim)[1].bound


def test_numeric_array_checks_all_arguments_and_the_operator():
    src = "{ $index : [ [9, 2, 3], 1, 2 ] } [ 2, 3 ]"
    q = "$index 对 [9,2,3] 的输出"
    claim = "指定位置 1、数量 2 时，返回的数组为 [2,3]"
    assert prepare(q, src, "$index", claim)[1].bound
    for bad in (src.replace("1, 2", "2, 1"), src.replace("9,", "8,"), src.replace("1, 2", "3 - 2, 2")):
        assert not prepare(q, bad, "$index", claim)[1].bound
    assert not prepare(q.replace("$index", "$other"), src, "$index", claim)[1].bound
    assert not prepare(q, src, "$index", claim.replace(" 2 时", " - 2 时"))[1].bound
    assert not prepare(q, src, "$index", "对 [9,2,3] " + claim.replace(" 2 时", " −2 时"))[1].bound
    assert not prepare(q, src, "$index", "对 [9,2,3] " + claim.replace(" 2 时", " --2 时"))[1].bound
    assert not prepare(q.replace("9,", "0,"), src, "$index", "对 [9,2,3] " + claim)[1].bound


def test_mismatched_explicit_enum_row_with_an_extra_citation_is_still_rejected():
    header = "grouping option\n\nstrategy {‘front’, ‘end’, ‘both’}, default ‘front’\n\n"
    body = "When multiple groups are equal, apply the following priorities:\n\nend : choose the last one"
    renderer = build_renderer([(header + body, 0, "v")], parent_groups=[])
    assert not renderer.prepare("strategy='front' 时选最后一个组 [D1.3][D1.1]\nEND")[0].bound


async def test_parameter_default_with_redundant_function_uses_only_exact_declaration():
    src = "filter_mode {‘start’, ‘end’}, default ‘end’\n\nPuts matches at the start if start, else at the end."
    claim = "select_rows 的 filter_mode 默认为 'end'，将结果放在最后"
    q = "select_rows 的 filter_mode 默认如何处理"
    text = await verify_publication(*prepare(q, src, "filter_mode", claim))
    assert "default ‘end’" in text and claim not in text
    assert not prepare(q, src, "filter_mode", claim.replace("'end'", "'start'"))[1].bound


async def test_unattested_default_spelling_is_never_implicitly_endorsed():
    src = "By default, the first occurrence is set on False and the others on True."
    text = await verify_publication(*prepare("默认怎么标？", src, "first", "默认 strategy='first' 时首次为 False"))
    assert "By default" in text and "strategy=" not in text
