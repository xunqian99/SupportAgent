"""Only documented comparisons and unambiguous, delivered subjects may reach review."""
import json

import pytest

from techresearch.support.full_review import AnswerAssembler, FullReview

from .test_parent_return_value import PARAM, SYNTAX, render
from .test_s4_full_review import build_renderer, check, coverage


def review(renderer, text, label="D1.1"):
    return renderer.prepare(f"{text} [{label}]\nEND")[0]


def approved(renderer, reviewer):
    assembler = AnswerAssembler(renderer.binder, reviewer)
    text = assembler.assemble(FullReview(checks=[check(1)], coverage=[coverage(1, 1)]))
    return text, [s["quote"] for _, s in assembler.witnesses[text]]


@pytest.mark.parametrize("expr", [
    "key < -items.length", "key >= items.length", "key <= 0", "key > -1", "key<0",
    "key 大于等于 items.length", "key ≥ items.length",
])
async def test_comparison_is_verifiable_and_displayed_as_plain_text(expr):
    source = "If key < -items.length or key >= items.length or key <= 0 or key > -1 or key < 0, stop."
    r = render([source])
    rv = review(r, f"当 {expr} 时停止")
    assert list(rv.bound) == ["C1"]
    text, spans = approved(r, rv)
    assert "<" not in text and ">" not in text and "key" in text
    assert spans == [source]
    assert "key" not in await r._fallback(rv)


@pytest.mark.parametrize("expr", [
    "key > 0", "key 大于 0", "key 小于等于 0", "key ≤ 0", "key >= -items.length",
    "other < 0", "key < items.length", "key < 0.5", "key < 0 + 1", "key < 0<script>",
    "key >> 0", "key<svg onload=alert(1)>", "key < 0 [D8]", "key &lt; 0",
])
def test_direction_and_operands_cannot_change(expr):
    r = render(["If key < 0 or key >= items.length, stop."])
    assert not review(r, f"当 {expr} 时停止").bound


def test_comparison_cannot_borrow_a_condition_from_the_other_citation():
    r = render(["A key below the boundary is invalid.", "If key >= items.length, stop."])
    assert not review(r, "当 key 大于等于 items.length 时停止", "D1.1][D2.1").bound


async def test_syntax_and_boundary_come_from_two_separate_passages():
    body = "If key >= items.length, nothing is returned."
    r = render([SYNTAX + PARAM + body])
    rv = review(r, "当 key >= items.length 时，pick() 返回空", "D1.3")
    assert list(rv.bound) == ["C1"]
    assert set(rv.bound["C1"].claim.labels) == {"D1.1", "D1.3"}
    assert set(approved(r, rv)[1]) == {body, SYNTAX}
    assert "pick()" not in await r._fallback(rv)
    for text in ("pick() 支持 other_name", "pick() 支持 42 项", "当 key <= items.length 时，pick() 返回空"):
        assert not review(r, text, "D1.3").bound
    assert not review(render([SYNTAX + PARAM + body], title="Another()"), "pick() 返回空", "D1.3").bound


HEADER = "定义了以下函数：\n\nlibrary. pick_item ( entries , key , hi = len(entries) )\n\n"
PROSE = "若存在同名项则返回第一次匹配的位置。"
SUBJECT = "pick_item 会返回第一次匹配的位置"


def cross(prefix=HEADER, *, version="v", offset=0, groups=True):
    return build_renderer([(prefix, 0, version), (PROSE, len(prefix) + offset, "v")],
                          parent_groups=[["D1", "D2"]] if groups else [])


async def test_verified_parent_can_supply_the_unique_function_signature():
    r = cross()
    rv = review(r, SUBJECT, "D2.1")
    assert list(rv.bound) == ["C1"]
    text, spans = approved(r, rv)
    assert "[D1]" in text and "[D2]" in text and set(spans) == {HEADER, PROSE}
    assert "pick_item" not in await r._fallback(rv)
    for renderer in [cross(version="other"), cross(offset=1), cross(groups=False),
                     cross(HEADER + "other_item (x)\n\n"), cross("For example, use pick_item(entries).")]:
        assert not review(renderer, SUBJECT, "D2.1").bound
    for statement in (SUBJECT + "，支持 new_key", SUBJECT.replace("pick_item", "Pick_item"),
                      SUBJECT + "，上限为 9", SUBJECT + "，计数为 true"):
        assert not review(cross(), statement, "D2.1").bound


PROPERTY = "line-flow"
TITLE = "line-flow CSS property - Reference"
INTRO = "Description\n\nThe line-flow property controls the distribution of space between lines."
VALUE = "<number>\n\nSee <number> . Negative values are invalid. Defaults to 1.\n\n"


def numeric(r, subject, value, unit=None):
    rec = dict(subject=subject, value=value, relation="default_value", evidence="D1.1")
    if unit:
        rec["unit"] = unit
    return r.prepare(json.dumps(rec) + "\nEND")[0]


async def test_adjacent_property_witness_does_not_supply_the_default_value():
    r = render([VALUE + INTRO], TITLE)
    for rv in [numeric(r, PROPERTY, 1), review(r, "line-flow 的 <number> 不允许负数")]:
        assert list(rv.bound) == ["C1"]
        assert set(approved(r, rv)[1]) == {VALUE, INTRO}
        assert PROPERTY not in await r._fallback(rv)
    for changed in [INTRO.replace(PROPERTY, "other-flow"), "An example of line-flow.", ""]:
        assert not numeric(render([VALUE + changed], TITLE), PROPERTY, 1).bound
    assert not numeric(render([VALUE + INTRO], "other-flow - Reference"), PROPERTY, 1).bound
    for bad in (0, 2, True, None):
        assert not numeric(r, PROPERTY, bad).bound
    assert not numeric(r, PROPERTY, 1, "ms").bound
    for changed in ("If enabled, defaults to 1.", "Defaults to 1 only in mode X.", "Defaults to 1. Defaults to 2."):
        assert not numeric(render([VALUE.replace("Defaults to 1.", changed) + INTRO], TITLE), PROPERTY, 1).bound


def test_property_name_from_preceding_values_introduction():
    intro = "值\n\nline-flow 属性可以被指定为从下面的值列表中选择的单个关键字，或者是两个值的简写。其他属性不能用于此处。\n\n"
    body = "normal\n\n连续的空白符会被合并。"
    r = render([intro + body], TITLE)
    rv = review(r, "line-flow: normal 下连续的空白符会被合并", "D1.2")
    assert list(rv.bound) == ["C1"]
    assert set(approved(r, rv)[1]) == {intro, body}
    assert not review(r, "line-flow: normal 时有 3 个空格", "D1.2").bound


async def test_optional_parameter_requires_matching_unconditional_typed_default():
    doc = "语法\n\nopen(depth)\n\n参数\n\ndepth 可选\n\n指定深度，默认值为 1。"
    r = render([doc])
    rv = numeric(r, "depth", 1)
    assert list(rv.bound) == ["C1"]
    assert approved(r, rv)[1] == [doc]
    assert "depth" not in await r._fallback(rv)
    for bad in ("其他字段默认值为 1。", "仅在本地，默认值为 1。", "默认值为 1 秒。", "默认值为 10。", "默认值为 1。默认值为 2。"):
        assert not numeric(render([doc.replace("指定深度，默认值为 1。", bad)]), "depth", 1).bound
    assert not numeric(r, "width", 1).bound
    assert not numeric(r, "depth", True).bound


def test_named_panel_cannot_be_replaced_by_unrelated_sentence():
    src = "可以配置此节点。可在编辑器的“事件”面板中连接此信号："
    r = render([src])
    rv = review(r, "在编辑器的“事件”面板中连接信号")
    assert list(rv.bound) == ["C1"]
    assert not any("可以配置" in rv.quote_text(s) for s in rv.allowed["C1"])
    assert "事件" in approved(r, rv)[0]


def test_method_signature_requires_namespace_identity_and_no_intervening_heading():
    header = "archive. choose ( data )\n\nThis selects a single eligible entry from the sequence of values.\n\n"
    desc = "If two entries tie, the smaller entry is returned."
    statement = "archive.choose() 并列时取较小一项"
    r = render([header + desc], title="archive — API")
    rv = review(r, statement, "D1.2")
    assert list(rv.bound) == ["C1"]
    assert set(approved(r, rv)[1]) == {header, desc}
    assert not review(r, statement.replace("archive", "other"), "D1.2").bound
    swapped = header.replace("This selects", "archive. other ( data )\nThis selects")
    assert not review(render([swapped + desc], "archive — API"), statement, "D1.2").bound


async def test_boolean_choice_quotes_entire_condition_only_with_paired_accessors():
    head = "bool use_curve = true 🔗\n\nvoid set_use_curve (value: bool )\n\n"
    body = "bool get_use_curve ()\n\nIf true, use a curve, and interpolate linearly otherwise."
    r = render([head + body])
    statement = "use_curve 为 false 时使用三次插值"
    rv = review(r, statement, "D1.2][D1.1")
    assert list(rv.bound) == ["C1"]
    text, spans = approved(r, rv)
    assert "use_curve" in text and "If true, use a curve, and interpolate linearly otherwise." in text
    assert "三次" not in text and set(spans) == {head, body}
    assert "interpolate" not in await r._fallback(rv)
    for wrong in (body.replace("get_use_curve", "get_other"), body.replace("otherwise", "in some versions"),
                  body.replace("true", "false")):
        assert not review(render([head + wrong]), statement, "D1.2][D1.1").bound
    assert not review(render([head, body]), statement, "D2.1][D1.1").bound


def test_no_numeric_or_condition_borrowing():
    doc = "depth 可选\n\n指定级数，默认值为 1。"
    assert not numeric(render([doc.replace("指定级数", "如果设置")]), "depth", 1).bound
    assert not numeric(render([doc.replace("指定级数", "width 的值")]), "depth", 1).bound
    assert not numeric(render([doc.replace("指定级数", "当某个条件成立")]), "depth", 1).bound
    assert not review(render(["If key < 0.5, stop."]), "当 key < 0 时停止").bound
    assert not review(render(["If key < 0 + 1, stop."]), "当 key < 0 时停止").bound
    assert not review(render(["If key < 0, stop."]), "当 key < 0 或 key > 1 时停止").bound


def test_conflict_and_missing_evidence_are_distinct_and_both_blocked():
    r = render(["If key < 0, stop."])
    assert not review(r, "当 key >= 0 时停止").bound
    assert r.fact_checks[-1]["verdict"] == "conflict"
    assert not review(r, "当 other < 0 时停止").bound
    assert r.fact_checks[-1]["verdict"] == "unknown"
    r = render([VALUE + INTRO], TITLE)
    assert not numeric(r, PROPERTY, 2).bound
    assert r.fact_checks[-1]["verdict"] == "conflict"


def test_repaired_default_cannot_be_replaced_with_an_unrelated_sentence():
    r = render([VALUE + INTRO], TITLE)
    rv = numeric(r, PROPERTY, 1)
    assert not rv.allowed["C1"]


def test_ambiguous_properties_and_numeric_qualifiers_are_blocked():
    assert not numeric(render([VALUE + INTRO.replace("line-flow", "other-flow")], TITLE), PROPERTY, 1).bound
    for description in ("use width, defaults to 1.", "指定上限 3，默认值为 1。", "指定深度，默认值为 1 秒。"):
        assert not numeric(render(["depth 可选\n\n" + description]), "depth", 1).bound


def test_ellipsis_is_not_a_complete_answer_about_iteration():
    src = "def stream ( ): # sample → 1 2 3 ... while True : yield data"
    r = render([src])
    rv = review(r, "stream() 的实现使用 while True 循环，不会自行停止")
    assert list(rv.bound) == ["C1"] and not rv.allowed["C1"]
    wrong = FullReview(checks=[check(1, "partial", "quote", "S1")], coverage=[coverage(1, 1)])
    assert not rv.evaluate(wrong)
    rv = review(render(["Example: 1, 2, ... Repeats indefinitely."]), "会无限重复")
    assert [rv.quotes[s].text for s in rv.allowed["C1"]] == ["Repeats indefinitely."]


BOOL_INTRO = "bool use_cache = false 🔗\n\nvoid set_use_cache (value: bool )\n\nbool is_use_cache ()\n\n"
BOOL_EFFECT = "如果为 true ，则使用缓存。否则默认情况下会重新读取。\n\nbool another_flag = true 🔗\n\n"


@pytest.mark.parametrize(("claim", "effect"), [
    ("use_cache 为 true 时使用缓存", BOOL_EFFECT),
    ("use_cache 关闭（false）时，默认会重新读取", BOOL_EFFECT),
    ("use_cache 为 true 时使用缓存", "If true, the cache is used.\n\nbool next_flag = false 🔗\n\n"),
])
async def test_default_does_not_determine_the_active_boolean_branch(claim, effect):
    r = render([BOOL_INTRO + effect])
    rv = review(r, claim, "D1.2")
    assert list(rv.bound) == ["C1"]
    _, spans = approved(r, rv)
    assert len(spans) == 2 and "".join(reversed(spans)) == BOOL_INTRO + effect
    assert not rv.allowed["C1"] and "use_cache" not in await r._fallback(rv)


def test_boolean_origin_cannot_borrow_initial_value_or_a_different_flag():
    sentence = "use_cache 为 false 时会重新读取"
    for head, body in [
        (BOOL_INTRO, "If true, the cache is used.\n\nbool next_flag = false 🔗\n\n"),
        (BOOL_INTRO.replace("set_use_cache", "set_other"), BOOL_EFFECT),
        (BOOL_INTRO.replace("is_use_cache", "is_other"), BOOL_EFFECT),
        (BOOL_INTRO.replace("is_use_cache", "is_use_other_cache"), BOOL_EFFECT),
        (BOOL_INTRO, "If true, the cache is used.\n\nbool other = false\n\nOtherwise it is loaded."),
        (BOOL_INTRO, "If true, the cache is used.\n\n"),
    ]:
        assert not review(render([head + body]), sentence, "D1.2").bound
    r = render([BOOL_INTRO + BOOL_EFFECT])
    for text in ("use_cache 为 true 时最多用 3 秒", "use_cache 默认为 true", "use_cache 为 true 时启用 wrong_flag"):
        assert not review(r, text, "D1.2").bound


def test_getter_can_be_the_first_line_of_the_condition():
    intro = "bool ignore_owner = true 🔗\n\nvoid set_ignore_owner_body (value: bool )\n\n"
    effect = "bool get_ignore_owner_body ()\n\n如果为 true ，则跳过所属节点。"
    r = render([intro + effect])
    assert review(r, "ignore_owner 为 true 时跳过所属节点", "D1.2").bound
    see_also = effect + "仅在父节点可见时有效。另见 Node.get_owner() 、 add_exception() 。"
    assert review(render([intro + see_also]), "ignore_owner 为 true 时跳过所属节点", "D1.2").bound
    assert not review(render([intro + effect.replace("get_ignore_owner_body", "get_other")]),
                      "ignore_owner 为 true 时跳过所属节点", "D1.2").bound
