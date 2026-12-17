"""Verify claims against delivered evidence, not document or question names."""

import pytest

from techresearch.support.grounded_answer import RAG_V3_FORMAT
from techresearch.support.passages import numbered_passages

from .test_s4_rag_v3 import publish

START = ("retain_frames ( bool ) – Save all completed frames.\nIf true (default value), "
         "the preview will retain the original image data for later exports. "
         "The images will still be available after the window is closed and will be stored in the local archive. ")
END = ("It removes blank images when their source files have been archived. "
       "For portable previews it is best to set this option to false.")
BODY = START + END


@pytest.mark.parametrize("statement", [
    "便携预览建议把 retain_frames 设为 false",
    "为 true（默认）时移除已归档的空白图像",
])
@pytest.mark.parametrize("tags", ["[D1.2]", "[D1.2][D1.1]", "[D1.1][D1.2]"])
async def test_only_one_continuous_definition_can_support_a_split_claim(statement, tags):
    assert list(numbered_passages(BODY).values()) == [START, END]
    text, quotes = await publish(f"{statement} {tags}", BODY)
    assert statement in text and text.count("[D1]") == 1
    assert [s["quote"] for s in quotes["D1"]] == [START, END]


@pytest.mark.parametrize("claim,source", [
    ("retain_frames 设为 true", BODY),
    ("为 false（默认）时移除空白图像", BODY),
    ("retain_frames 默认是 false", BODY),
    ("retain_frames 必须设为 false", BODY),
    ("retain_frames 设为 false", START + "\n\n" + END),
    ("retain_frames 设为 false", START + "\nrotate_preview ( bool ) – " + END),
    ("retain_frames 设为 false", START + "\n# Another group\n" + END),
    ("retain_frames 设为 false", START + "\nrotate_preview: " + END),
    ("retain_frames 为 70 秒", START + "It expires after 70 seconds. " + END),
    ("retain_frames 设为 false", START.replace("retain_frames", "new_retain_frames") + END),
    ("retain_frames 设为 false", START.replace("retain_frames ( bool )", "See retain_frames") + END),
])
async def test_no_rebinding_of_another_field_value_or_obligation(claim, source):
    text, quotes = await publish(f"{claim} [D1.2]", source)
    assert claim not in text and not quotes


async def test_previous_passage_must_also_have_been_delivered_intact():
    def damage(entries):
        entries[0]["citation"]["passages"]["D1.1"] = "edited"

    _, quotes = await publish("retain_frames 设为 false [D1.2]", BODY, damage=damage)
    assert not quotes


@pytest.mark.parametrize("pipeline,expected", [
    ("semantic", "support-rag-v5"), ("semantic_v4", "support-rag-v4"), ("semantic_v3", "support-rag-v3"),
])
async def test_resumption_preserves_publication_and_call_counts(session_factory, users, pipeline, expected):
    from uuid import uuid4

    from langgraph.checkpoint.memory import InMemorySaver

    from techresearch.support.graph import build_support_graph

    from .test_s2_keyword_fallback import QUERY_VECTOR, seed
    from .test_s4_rag_v2 import plan
    from .test_s4_semantic_rag import PROFILE, make

    seed(session_factory, users[0], [("Sampling period is 180 (3 minutes).", QUERY_VECTOR)], profile=PROFILE)
    agent, provider, events = make(
        session_factory, users[0], plan("采样周期"), "采样周期为 180 秒 [D1.1]\nEND", support_rag_pipeline=pipeline,
    )
    saver = InMemorySaver()
    config = {"configurable": {"thread_id": uuid4().hex}}
    first = await build_support_graph(agent, checkpointer=saver).ainvoke(
        {"question": "采样周期是多少？"}, config, interrupt_before=["decide"],
    )
    assert first["grounded_format"] == expected
    provider.config.support_rag_pipeline = "semantic_v3" if pipeline == "semantic" else "semantic"
    final = await build_support_graph(agent, checkpointer=saver).ainvoke(None, config)
    assert final["grounded_format"] == expected
    assert bool(final["result"]["citations"]) == (pipeline != "semantic_v3")
    assert len(provider.plans) == len(provider.embed_calls) == len(provider.rerank_calls) == len(provider.streams) == 1


@pytest.mark.parametrize("claim,quote", [
    ("烘干时间是 120 秒（2 分钟）", "The drying time is 120 (2 minutes)."),
    ("延迟为 750 毫秒", "Latency is 750 (0.75 seconds)."),
    ("保留时间为 48 小时", "Retention is 48 (2 days)."),
    ("检测周期为 1.5 分钟", "检测周期为 1.5（90 秒）。"),
])
async def test_inline_equivalent_duration_keeps_raw_coordinates(claim, quote):
    text, quotes = await publish(f"{claim} [D1.1]", quote)
    assert claim in text and quotes["D1"][0]["quote"] == quote


@pytest.mark.parametrize("claim,quote", [
    ("延迟是 120 秒", "Latency is 120 (2 milliseconds)."),
    ("延迟是 120 秒", "Latency is 120 (2.001 minutes)."),
    ("延迟是 120 秒", "Latency is 120. Timeout is 2 minutes."),
    ("延迟是 120 秒", "Latency is -120 (2 minutes)."),
    ("延迟是 120 秒", "Latency is 120 (at most 2 minutes)."),
    ("延迟是 120 秒", "Latency is 120 (2 minutes per batch)."),
    ("延迟是 120 秒", "Latency is 120 minutes (2 hours)."),
    ("延迟是 120 秒", "Latency is 2 minutes."),
    ("延迟是 120 秒（2 小时）", "Latency is 120 (2 minutes). Another window is 2 hours."),
    ("延迟是 120 秒", "Version 1.120 (2 minutes)."),
    ("延迟是 120 秒", "Latency is 120\n\n(2 minutes)."),
    ("delay_limit 是 120 秒", "See delay_limit. lock_timeout is 120 (2 minutes)."),
])
async def test_not_an_exact_inline_equivalence(claim, quote):
    text, quotes = await publish(f"{claim} [D1.1]", quote)
    assert claim not in text and not quotes


async def test_old_checkpoint_keeps_the_prior_publication_contract():
    _, quotes = await publish("采样周期为 180 秒 [D1.1]", "Sampling period is 180 (3 minutes).", version=RAG_V3_FORMAT)
    assert not quotes
