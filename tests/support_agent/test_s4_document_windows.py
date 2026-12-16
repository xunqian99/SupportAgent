"""Out-of-domain fixtures for the document-only v24 protocol."""

import pytest

from techresearch.support import answer_quality, evidence_brief, source_queries

from .test_s4_section_scope import packet, publish

VERSION = "support-grounded-v24"


def test_uncovered_identifier_must_be_in_both_the_request_and_safe_plan():
    state = {
        "question": "比较 print_duration 和 dry_period，另有 secret_field",
        "observations": [
            {"query": "manual print_duration", "hits": [make_hit("print_duration ¶")]}
        ],
    }
    queries = ["manual print_duration", "manual dry_period", "printer usage", "typical values"]
    assert source_queries.uncovered_term(state, queries) == "dry_period"
    state["observations"].append({"query": "dry_period", "hits": []})
    assert source_queries.uncovered_term(state, queries) is None


def make_hit(text, key="id"):
    return dict(
        text=text,
        start=17,
        end=17 + len(text),
        citation=dict(
            source_version_id="s", chunk_id=key, quote=text, start=17, end=17 + len(text)
        ),
    )


def test_exact_tail_gets_a_continuous_bounded_verified_window():
    text = "sample\n" * 300 + "print_duration | total time in seconds.\n"
    hit = make_hit(text)
    focused = answer_quality.focus_hit(hit, "print_duration 的单位？")
    c = focused["citation"]
    assert "total time" in c["quote"] and len(c["quote"]) <= 2000
    assert text[c["start"] - 17 : c["end"] - 17] == c["quote"] == focused["text"]
    assert c["start"] == focused["start"] and c["end"] == focused["end"]
    assert hit == make_hit(text)
    assert answer_quality.focus_hit(hit, "duration 是什么？") == hit
    hit["citation"]["end"] += 1
    assert answer_quality.focus_hit(hit, "print_duration 是什么？") == hit


def test_neighbor_order_prefers_title_over_example():
    hits = [
        make_hit("e.g. 'print-ready' in a handler", "example"),
        make_hit("print-ready ¶\n\nEmitted after a job.", "entry"),
    ]
    obs = [dict(kind="retrieval", hits=hits)]
    assert answer_quality.neighbors(obs, 2)["seeds"][0] == ("s", "example")
    plan = answer_quality.neighbors(obs, 2, question="print-ready 和 print-failed 呢？")
    assert plan["limit"] == 2 and plan["seeds"][0] == ("s", "entry")


@pytest.mark.parametrize(
    "damage",
    [
        "none",
        "boundary",
        "version",
        "artifact",
        "page",
        "forged",
        "omitted",
        "wrong_field",
        "different_section",
        "value",
    ],
)
async def test_explicit_joint_definition_must_have_a_single_verified_owner(damage):
    label = "station_id" if damage != "wrong_field" else "route_id"
    left = "station_id\n\n:\n\nThe other field.\n\n" + label + "\n\n:"
    right = "Usually the same as the ticket id. Valid for 7 days."
    if damage == "different_section":
        right = "other_id ¶\n\n" + right
    data, entries = packet(left, right, question="station_id 和票据编号的关系？")
    line = "station_id 通常与票据编号相同"
    if damage == "value":
        line += "，有效期 9 天"
    draft = line + " [D1.1][D2.1]\nEND"
    c = entries[1]["citation"]
    if damage in ("version", "page", "artifact"):
        c[
            damage
            if damage == "page"
            else ("source_version_id" if damage == "version" else "artifact_id")
        ] = "other"
    if damage == "forged":
        c["position_verified"] = False
    if damage == "omitted":
        data["evidence_catalog"].pop()
    bound = [] if damage == "boundary" else [("ver", "file", len(left), len(left) + 2)]
    answer, quotes = await publish(data, entries, draft, boundaries=bound, version=VERSION)
    if damage == "none":
        assert line in answer and set(quotes) == {"D1", "D2"}
        assert all(q["quote"] in left + "\n\n" + right for items in quotes.values() for q in items)
    else:
        assert line not in answer


@pytest.mark.parametrize(
    "header, value, valid",
    [("Default", "45", True), ("Maximum", "45", False), ("Default", "46", False)],
)
async def test_table_needs_the_right_header_and_own_value(header, value, valid):
    source = (
        f"Name | Type | {header} | Description\n--- | --- | --- | ---\n"
        "dry_period | int | 45 | Time (in seconds) to wait for drying.\n"
        "rest_period | int | 46 | Time (in seconds) to wait for cooling."
    )
    data, entries = packet(source, question="dry_period 的默认值多长？")
    line = f"dry_period 默认值为 {value} 秒"
    draft = line + " [D1.1]"
    data["limits"] = {"brief": {"facts": [draft]}}
    answer, _ = await publish(data, entries, draft + "\nEND", version=VERSION)
    assert (line in answer) == valid


@pytest.mark.parametrize(
    "question, words",
    [
        ("只拿到售票指南，昨天的出票失败率能算出吗？怎么排查？", ("失败", "总", "重试", "缺失")),
        ("只有对接指南，这周哪些会话是由对端主动中断的？需要怎么排查？", ("两端", "原因", "网络")),
    ],
)
async def test_unobserved_measurements(question, words):
    assert (
        evidence_brief.document_system(VERSION, dict(question=question))
        == evidence_brief.MEASUREMENT_DOCUMENT
    )
    data, entries = packet("An unrelated manual.", question=question)
    data["limits"] = {"needs_observations": True}
    answer, quotes = await publish(data, entries, "无法判断 [LIMIT]\nEND", version=VERSION)
    assert "无法" in answer and not quotes and all(w in answer for w in words)


@pytest.mark.parametrize(
    "changes",
    [
        {"provided_evidence": "ticket log"},
        {"confirmed_context": {"id": 1}},
        {"messages": [{"role": "user", "content": "此前的询问"}]},
        {"question": "只拿到手册，昨天的出票失败率？另请说明如何设置超时"},
        {"question": "只拿到手册，昨天的出票失败率的定义是什么？"},
    ],
)
def test_mixed_request_is_not_silenced(changes):
    state = {"question": "只拿到手册，昨天的出票失败率？", **changes}
    assert evidence_brief.document_system(VERSION, state) != evidence_brief.MEASUREMENT_DOCUMENT
