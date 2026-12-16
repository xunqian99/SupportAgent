"""Verify split function and option declarations without using measured questions."""

import pytest

from .test_s4_section_scope import packet, publish

NEW = "support-grounded-v22"
PREV = "support-grounded-v21"
PREFIX = "Previous material about unrelated objects.\n\n"
METHOD = "item_count()"
BODY = "Return the number of items.\n\nother_count()\n\nReturn the number of errors."
CALL = "item_count() 返回项目数"
FLAG = "-k {paper|film}\n\n--medium={paper|film}"
CHOICE = "Sets the medium to paper (manual) or film (the default).\n\n--other\n\nDefault: paper."
DEFAULT = "省略 --medium 时采用 film 模式，即默认值"


async def render(head, body, claim, *, version=NEW, forge=False, same=True):
    # Force the heading to end a passage, even for the short alias.
    prefix = "A " + PREFIX if head.endswith("()") else "Earlier unrelated details.\n\n"
    sources = [prefix + head + "\n\n" + body] if same else [prefix + head, body]
    data, entries = packet(*sources, question="item_count() 或 --medium 是什么？")
    k = 0 if same else 1
    key = next(
        label
        for label, value in data["evidence_catalog"][k]["citation"]["passages"].items()
        if body[:10] in value
    )
    if forge:
        entries[0]["citation"]["position_verified"] = False
    edges = [] if same else [("ver", "file", len(sources[0]), len(sources[0]) + 2)]
    return await publish(data, entries, f"{claim} [{key}]\nEND", version=version, boundaries=edges)


@pytest.mark.parametrize("head,body,claim", [(METHOD, BODY, CALL), (FLAG, CHOICE, DEFAULT)])
@pytest.mark.parametrize("same", [True, False])
async def test_signature_supplies_just_the_missing_identity(head, body, claim, same):
    result, quotes = await render(head, body, claim, same=same)
    assert claim in result
    assert quotes["D1"][0]["quote"] == head
    assert quotes["D1" if same else "D2"][-1]["quote"] == body.split("\n\n")[0]
    assert claim not in (await render(head, body, claim, same=same, version=PREV))[0]
    assert claim not in (await render(head, body, claim, same=same, forge=True))[0]


@pytest.mark.parametrize(
    "head,body,claim",
    [
        ("other_count()", BODY, CALL),
        (METHOD, "Example:\n\n" + BODY, CALL),
        (METHOD, BODY, "item_count() 默认返回 42"),
        (FLAG, CHOICE, DEFAULT.replace("film", "paper")),
        (FLAG, CHOICE.replace("the default", "not the default"), DEFAULT),
        (FLAG, CHOICE.replace("the default", "the default if available"), DEFAULT),
        (FLAG.replace("-k {paper|film}", "-k {paper|steel}"), CHOICE, DEFAULT),
        (FLAG, CHOICE, DEFAULT + "，会清除原始图片"),
        (FLAG, "Sets a different option.\n\n" + CHOICE, DEFAULT),
        (FLAG, CHOICE, DEFAULT.replace("--medium", "--label")),
    ],
)
async def test_cannot_borrow_a_value_or_title(head, body, claim):
    text, _ = await render(head, body, claim)
    assert claim not in text


@pytest.mark.parametrize("ask,unit", [("多少个订单被重试过", "对象"), ("重试了几次", "次数")])
async def test_planned_attempt_is_not_an_execution(ask, unit):
    data, entries = packet("Operations.", question=f"只有说明，昨天{ask}？怎么核对？")
    data["limits"] = {"needs_observations": True}
    claim = "无法判断 [LIMIT]\n核对安排重试的事件条数直接计入 [CHECK]\nEND"
    text, quotes = await publish(data, entries, claim, version=NEW)
    assert all(s in text for s in [unit, "实际", "标识", "去重", "安排"])
    assert "直接计入" not in text and not quotes
