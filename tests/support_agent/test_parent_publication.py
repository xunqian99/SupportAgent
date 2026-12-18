"""Paired checks for publication from a verified child, without vendor calls."""
from types import SimpleNamespace

import pytest

from scripts.replay_full_review import stream
from techresearch.support.full_review import AnswerAssembler, FullReview

from .test_s4_full_review import build_renderer, check, coverage

INTRO = "Use the archive.load_pages() method to select pages. "
BODY = "Relative paths are resolved in the working directory."
MIXED = "Then call locate_node() with the name of the active server."
CLAIM = "调用 locate_node 的第一个参数 server_name 是活动服务器的名称"


def parent(text, **kwargs):
    return build_renderer([(text, 0, "v")], parent_groups=[], **kwargs)


def prepare(text, claim, n=1):
    return parent(text).prepare(f"{claim} [D1.{n}]\nEND")[0]


def test_method_name_gets_its_own_receipt_and_ambiguous_context_is_excluded():
    intro = "Import from the current archive. " + INTRO + "\n\n"
    claim = "load_pages 的相对路径按工作目录解析"
    reviewer = prepare(intro + BODY, claim, 2)
    assert [s["quote"] for _, s in reviewer.bound["C1"].receipts] == [intro, BODY]
    for prefix in ("Use load_pages as a folder.", INTRO + " Or use save_pages().", "Use the unload_pages() method."):
        assert not prepare("Import from the current archive of selected pages. " + prefix + "\n\n" + BODY, claim, 2).bound
    assert not prepare(intro + "Use export_pages here.", claim, 2).bound
    assert not prepare(intro + BODY, "other.load_pages 的相对路径按工作目录解析", 2).bound
    assert not prepare(intro + "Wait for 5 seconds.", "load_pages 等待 5 秒", 2).bound
    other = build_renderer([(intro, 0, "v"), (BODY, len(intro), "v")], parent_groups=[["D1", "D2"]])
    assert not other.prepare(claim + " [D2.1]\nEND")[0].bound


async def test_unverified_argument_can_only_offer_one_unambiguous_original_sentence():
    renderer = parent("Manage an index. " + MIXED)
    reviewer, _ = renderer.prepare(CLAIM + " [D1.1]\nEND")
    assert "server_name" not in str(reviewer.packet)
    assert reviewer.bound["C1"].extract.text == MIXED
    assembler = AnswerAssembler(renderer.binder, reviewer)
    line = assembler.assemble(FullReview(checks=[check(1)], coverage=[coverage(1, 1)]))
    assert MIXED in line and "server_name" not in line
    assert assembler.witnesses[line][0][1]["quote"] == MIXED
    assert MIXED not in await renderer._fallback(reviewer)
    assert prepare(MIXED + " The server_name argument is required.", CLAIM).bound["C1"].extract is None
    for evidence in ("Specify an active server.", MIXED + " Next call locate_node() again."):
        assert not prepare(evidence, CLAIM).bound
    assert not prepare(MIXED, CLAIM + "，等待 15 秒").bound


@pytest.mark.parametrize("code", [
    "/Cold-start", "--Cold-start", "\x60Cold-start\x60", "Cold-start=true", "Cold-start()", "config.Cold-start",
])
def test_plain_phrase_cannot_use_case_folded_code_as_its_source(code):
    claim = "cold-start 模式不支持缓存"
    assert prepare("Cold-start mode excludes caching.", claim).bound
    assert not prepare(f"Set {code} to disable caching.", claim).bound


@pytest.mark.parametrize("bad", ["true or false", "false", "other_field=true"])
def test_adjacent_condition_cannot_borrow_a_different_value_or_field(bad):
    claim = "opt_in 设为 true 时保留旧记录"
    intro = "To preserve the existing records, set the option opt_in to true.\n\n"
    body = "When true, this preserves existing entries."
    assert prepare(intro + body, claim, 2).bound
    assert not prepare(intro + body.replace("true", bad), claim, 2).bound


def test_paragraph_boundary_is_not_a_member_access_operator():
    claim = "cold-start 模式不支持缓存"
    assert prepare("Cache status.\n\nCold-start mode excludes caching.", claim).bound
    assert not prepare("Options.Cold-start controls caching.", claim).bound


def test_composite_option_can_use_one_adjacent_delivered_heading_for_review():
    heading = "--worktree\n\n"
    body = "--staged\n\nSpecify the location. Both options together restore both areas."
    renderer = build_renderer(
        [(heading, 0, "v"), (body, len(heading), "v")],
        parent_groups=[["D1", "D2"]],
    )
    review, _ = renderer.prepare(
        "组合 --staged 与 --worktree 两个选项即可同时还原索引和工作区 [D2.1]\nEND"
    )
    claim = review.bound["C1"]
    assert claim.review_only and claim.extract is None
    assert claim.context[0].text == heading
    assert [key for key, _ in claim.receipts] == ["D1", "D2"]


def test_composite_number_can_use_one_adjacent_example_for_review():
    example = "Examples:\n\n10 becomes 10 .\n\n"
    body = "apnumber\n\nFor numbers 1-9, returns the number spelled out. Otherwise, returns the number."
    renderer = build_renderer(
        [(example, 0, "v"), (body, len(example), "v")],
        parent_groups=[["D1", "D2"]],
    )
    review, _ = renderer.prepare(
        "对 1 到 9 以外的数字（包括 10），apnumber 原样返回该数字本身 [D2.1]\nEND"
    )
    claim = review.bound["C1"]
    assert claim.review_only and claim.extract is None
    assert claim.context[0].text == example
    assert [key for key, _ in claim.receipts] == ["D1", "D2"]


def test_adaptive_review_drops_a_quote_from_another_candidate_without_losing_the_rest():
    renderer = build_renderer(
        [("The first value is safe.", 0, "v"),
         ("The second value is ready.", 100, "v")],
        parent_groups=[],
    )
    renderer.requirements = {"Q1": "第一值", "Q2": "第二值"}
    review, _ = renderer.prepare("第一值安全 [D1.1]\n第二值就绪 [D2.1]\nEND")
    verdict = FullReview(
        checks=[check(1), check(2, "partial", "quote", "S1")],
        coverage=[coverage(1, 1), coverage(2, 2)],
    )
    checked = review.evaluate(verdict)
    assert checked
    assert checked["review"]["checks"][1]["action"] == "drop"


async def test_named_callback_and_anaphoric_result_are_source_only_and_keep_conditions():
    source = ("Pass the accept_part callback to the reader. "
              "The reader advances only if the state is in valid_states and the callback returns True.")
    claim = "当 accept_part 返回 True 时可以继续"
    renderer = parent(source)
    reviewer, _ = renderer.prepare(claim + " [D1.1]\nEND")
    assert list(reviewer.bound) == ["C1"]
    assert reviewer.bound["C1"].extract.text == source
    assert claim not in str(reviewer.packet)
    assert "valid_states" not in await renderer._fallback(reviewer)
    versioned = "From v3.4.0, " + source
    for gaps, expected in (([], False), ([("v", "file", 6, 8)], True)):
        wrapped = build_renderer([("test()", 0, "v"), (versioned, 8, "v")], gaps, parent_groups=[])
        actual = wrapped.prepare(claim + " [D2.1]\nEND")[0].bound
        assert bool(actual) == expected
        if actual:
            assert actual["C1"].extract.text == versioned
    for changed in (
        source.replace("returns True", "returns False"),
        source.replace("the callback returns", "other_part returns"),
        source.replace("the reader.", "the reader with another callback."),
        source.replace("The reader", "A new section.\n\nThe reader"),
        source.replace("accept_part", "other_part"),
    ):
        assert not prepare(changed, claim).bound


@pytest.mark.parametrize("failure", ["timeout", "invalid", "revoked"])
async def test_no_unreviewed_text_after_downgrade_or_source_change(failure):
    async def revalidate():
        return [] if failure == "revoked" else entries

    renderer = parent("Use <workspace> to locate the project. " + MIXED, revalidate=revalidate)
    entries = list(renderer.binder.entries.values())
    draft = "使用 <workspace> 定位项目 [D1.1]\n" + CLAIM + " [D1.1]\nEND"
    requests = []

    async def generate(system, prompt, schema):
        requests.append(prompt)
        if failure == "timeout":
            raise TimeoutError
        if failure == "invalid":
            return schema(checks=[], coverage=[])
        return schema(checks=[check(1), check(2)], coverage=[coverage(1, 1, 2)])

    async def dispatch(category, key, request, work):
        return await work()

    agent = SimpleNamespace(counter=SimpleNamespace(count=len), dispatcher=None,
                            provider=SimpleNamespace(generate=generate), call_profile=lambda: {})
    output = "".join([part async for part in renderer.reviewed_stream(
        stream(draft), agent, dict(steps=1, max_steps=2), dispatch, None, lambda: False,
    )])
    assert len(requests) == 1 and "server_name" not in requests[0]
    assert "workspace" not in output and "locate_node" not in output
    assert not renderer.witnesses and renderer.gaps
    if failure == "revoked":
        assert renderer.summary["status"] == "source_changed"
