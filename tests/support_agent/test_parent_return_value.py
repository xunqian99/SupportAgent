"""A return section may need the method signature from the same delivered document excerpt."""
import json

import pytest

from techresearch.support.full_review import AnswerAssembler, FullReview, FullReviewAnswer
from techresearch.support.passages import numbered_entry

from .test_s4_full_review import check, coverage

TITLE = "Collection.prototype.pick() - Reference"
SYNTAX = "Syntax\n\npick() pick(rule)\n\nParameters\n\nrule is a predicate applied to each entry.\n\n"
PARAM = "entry\n\nThe current entry in the collection being processed by the predicate.\n\n"
INTRO = "This is the original collection on which the pick() method has been invoked.\n\n"
RESULT = "Return value\n\nThe first element for which the predicate is satisfied."
FACT = "pick() 返回第一个符合条件的元素"


def render(parts, title=TITLE, *, adaptive=True):
    entries = []
    pos = 0
    for k, text in enumerate(parts, 1):
        entries.append(dict(id=f"D{k}", observation_id="obs", kind="document",
                            citation=dict(title=title, source_version_id="v", artifact_id="file",
                                          chunk_id=str(k), quote=text, start=pos, end=pos + len(text),
                                          position_verified=True)))
        pos += len(text)
    packet = dict(question="返回什么元素？", limits={}, evidence_catalog=[numbered_entry(e, {}) for e in entries])
    return FullReviewAnswer(json.dumps(packet), entries, parent_groups=[["D1", "D2"]] if adaptive else None)


@pytest.mark.parametrize(("prefix", "body", "n"), [
    (SYNTAX + PARAM, RESULT, 3),
    (INTRO, "返回值\n\n第一个符合条件的元素。", 2),
])
async def test_return_value_needs_two_real_spans_and_semantic_approval(prefix, body, n):
    renderer = render([prefix + body])
    reviewer, _ = renderer.prepare(f"{FACT} [D1.{n}]\nEND")
    assert list(reviewer.bound) == ["C1"]
    assert set(reviewer.packet["claims"][0]["evidence"]) == {"D1.1", f"D1.{n}"}
    assert all(q.text in body for q in reviewer.quotes.values())
    assembler = AnswerAssembler(renderer.binder, reviewer)
    text = assembler.assemble(FullReview(checks=[check(1)], coverage=[coverage(1, 1)]))
    assert FACT in text
    assert {s["quote"] for _, s in assembler.witnesses[text]} == {prefix.removesuffix(PARAM), body}
    assert FACT not in await renderer._fallback(reviewer)


@pytest.mark.parametrize(("prefix", "title", "claim"), [
    (PARAM, TITLE, FACT),
    (INTRO, "Collection.prototype.Pick()", FACT),
    (INTRO, "Collection.pick() / Collection.select()", FACT),
    (INTRO.replace("pick()", "Pick()"), TITLE, FACT),
    (INTRO.replace("pick()", "pick() or select()"), TITLE, FACT),
    (INTRO.replace("pick()", "pick() or select ()"), TITLE, FACT),
    (INTRO, TITLE, FACT + "，参考 select()"),
    (SYNTAX + PARAM.replace("current entry", "select() entry"), TITLE, FACT),
    (SYNTAX + PARAM.replace("entry\n\n", "Return value\n\n"), TITLE, FACT),
    (INTRO, TITLE, FACT + "，默认取 3 个"),
    (INTRO, TITLE, FACT + "，支持 input_type"),
    (INTRO, TITLE, "other." + FACT),
])
def test_title_alone_or_conflicting_method_does_not_prove_a_return_value(prefix, title, claim):
    renderer = render([prefix + RESULT], title)
    label = next(k for k, p in renderer.binder.parts.items() if p.text == RESULT)
    assert not renderer.prepare(f"{claim} [{label}]\nEND")[0].bound


def test_return_value_cannot_cross_child_or_change_non_parent_mode():
    assert not render([INTRO, RESULT]).prepare(f"{FACT} [D2.1]\nEND")[0].bound
    legacy = render([INTRO + RESULT], adaptive=False).prepare(f"{FACT} [D1.2]\nEND")[0]
    assert legacy.packet["claims"][0]["evidence"] == ["D1.2"]
    assert legacy.packet["context"] == {"H1": INTRO}
    assert not render([INTRO + RESULT.replace("Return value", "Example")]).prepare(
        f"{FACT} [D1.2]\nEND"
    )[0].bound
    other = "Return value\n\nThe result of select()."
    assert not render([INTRO + other]).prepare(f"{FACT} [D1.2]\nEND")[0].bound
