"""Contrastive checks through the public streaming graph with no network."""

import json

import pytest

from techresearch.support.grounded_answer import SEMANTIC_FORMAT, GroundedAnswer
from techresearch.support.passages import numbered_entry

from .test_s4_claim_binding import show


@pytest.mark.parametrize(
    "claim,good,bad",
    [
        (
            "pixel_reader 可以支持 mode_gray",
            "pixel_reader supports mode_gray.",
            "pixel_reader does not support mode_gray.",
        ),
        (
            "disk_reader 不支持 mode_zip",
            "mode_zip is not supported by disk_reader.",
            "mode_zip is supported by disk_reader.",
        ),
        (
            "app_server 支持 client_api",
            "The client_api extension is supported by app_server.",
            "The app_server extension is supported by client_api.",
        ),
        (
            "data_mask 兼容 csv_mode",
            "data_mask is compatible with csv_mode.",
            "data_mask is incompatible with csv_mode.",
        ),
        (
            "运行 work_unit 离不开 runtime_lib",
            "work_unit cannot run without runtime_lib.",
            "work_unit can run without runtime_lib.",
        ),
        ("raw_buffer 是必要条件", "raw_buffer is mandatory.", "raw_buffer is optional."),
        (
            "job_span 默认采用 8 分钟",
            "By default, job_span is 8 minutes and api_span is 8 hours.",
            "By default, job_span is 8 hours and api_span is 8 minutes.",
        ),
        (
            "retry_window 的默认值是 60 秒",
            "The default value of retry_window is 60 seconds. other_window defaults to 64 seconds.",
            "The default value of retry_window is 64 seconds. other_window defaults to 60 seconds.",
        ),
        (
            "run_limit 默认取值是 11",
            "run_limit ¶\n\nDefault: 11.\n\npeer_cap ¶\n\nDefault: 12.",
            "run_limit ¶\n\nDefault: 12.\n\npeer_cap ¶\n\nDefault: 11.",
        ),
        (
            "send_cap 默认设为 7",
            "send_cap 的默认值是 7。recv_cap 的默认值是 8。",
            "send_cap 的默认值是 8。recv_cap 的默认值是 7。",
        ),
    ],
)
async def test_same_draft_opposite_evidence(claim, good, bad):
    positive = await show(claim + " [D1.1]", good)
    assert (
        claim in positive.answer and positive.citations[0]["supporting_quotes"][0]["quote"] == good
    )
    negative = await show(claim + " [D1.1]", bad)
    assert claim not in negative.answer


@pytest.mark.parametrize(
    "source",
    [
        "app_code supports res_type only if legacy mode is on.",
        "If configured, app_code supports res_type.",
        "app_code could support res_type.",
        "app_code does not support res_type. app_code supports res_type.",
        "app_code supports another_type. other_app supports res_type.",
        "Other systems may support res_type. app_code is available.",
        "app_code supports res_type in older versions only.",
    ],
)
async def test_no_unconditional_support_from_qualified_or_unrelated_text(source):
    result = await show("app_code 可以支持 res_type [D1.1]", source)
    assert "可以支持" not in result.answer


async def test_no_opposite_defaults_in_a_single_answer():
    result = await show(
        "手册说明两项设置 [D1.1]\nrun_limit 默认取值为 28 [D2.1]",
        "This manual describes both options.",
        "run_limit ¶\n\nDefault: 7.\n\npeer_cap ¶\n\nDefault: 28.",
        question="run_limit 默认值是多少？",
    )
    assert "28" not in result.answer and "7" in result.answer


@pytest.mark.parametrize("question", ["batch_size 不设置时是多少？", "batch_size 留空用什么值？"])
async def test_implicit_default_intent(question):
    result = await show(
        "手册列出该项 [D1.1]",
        "Available options.",
        "batch_size ¶\n\nDefault: 171.",
        question=question,
    )
    assert "171" in result.answer


async def test_no_duplicate_after_exact_value_with_different_word_order():
    result = await show(
        "手册中 batch_size 默认取值为 171 [D1.1]",
        "batch_size ¶\n\nDefault: 171.",
        question="batch_size 默认值？",
    )
    assert result.answer.count("171") == 1


async def test_legacy_stream_uses_saved_contract():
    source = "job_group does not support input_type."
    doc = dict(
        id="D1",
        observation_id="one",
        kind="document",
        citation=dict(quote=source, start=0, end=len(source), source_version_id="v", chunk_id="c"),
    )
    packet = json.dumps(
        dict(question="功能如何？", evidence_catalog=[numbered_entry(doc, titles={}, grouped=True)])
    )
    renderer = GroundedAnswer.from_format(packet, [doc], SEMANTIC_FORMAT)

    async def chunks():
        yield "job_group 可以支持 input_type [D1.1]\nEND"

    text = "".join([s async for s in renderer.stream(chunks())])
    assert "可以支持" in text


@pytest.mark.parametrize(
    "claim,source",
    [
        (
            "proc_cap 默认无上限",
            "proc_cap ¶\n\nLimits the number of subprocesses. Default is no limit.",
        ),
        ("proc_cap 支持 src_a 和 src_b", "proc_cap supports src_a. proc_cap supports src_b."),
    ],
)
async def test_multiple_complete_declarations(claim, source):
    assert claim in (await show(claim + " [D1.1]", source)).answer


@pytest.mark.parametrize(
    "claim,source",
    [
        (
            "proc_cap 支持 src_a 和 src_b",
            "proc_cap supports src_a. proc_cap does not support src_b.",
        ),
        ("proc_cap 支持 src_a，并且不支持 src_b", "proc_cap supports src_a and src_b."),
        ("proc_cap 支持 src_a", "proc_cap is not supported by src_a."),
        ("src_b 可选", "src_b is not optional."),
        ("src_b 是必要条件", "src_b is not optional."),
        ("proc_cap 默认取值为 3", "proc_cap ¶\n\nExample: Default is 3."),
        ("proc_cap 默认取值为 3", "proc_cap ¶\n\nDefault: 3. Default: 9."),
        ("proc_cap 默认取值为 3", "proc_cap ¶\n\nDefault: 3 when started."),
        ("proc_cap 默认取值为 3", "proc_cap ¶\n\nDefault: 3.\nOnly for tests."),
    ],
)
async def test_incomplete_support_never_confirms_the_whole_claim(claim, source):
    assert claim not in (await show(claim + " [D1.1]", source)).answer
