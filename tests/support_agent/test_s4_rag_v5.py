"""Publication safety at the stream boundary, independent of provider behavior."""

import json

import pytest

from .test_s4_rag_v3 import publish

SOURCE = ("archive_files ¶\n\nDefault: Disabled.\n\nIf this is True, all exported files are archived.\n\n"
          "For example you could set archive_files to true for a daily export.")


def record(subject="archive_files", value=False, evidence="D1.1", **fields):
    return json.dumps({"subject": subject, "relation": "default_value", "value": value, "evidence": evidence, **fields})


@pytest.mark.parametrize("statement", [
    "archive_files 默认为 true", "archive_files 默认打开", "archive_files 默认值是 True",
    "archive_files 缺省启用", "archive_files 默认值为 \x60true\x60", "archive_files defaults to true",
    "archive_files 默认是 1", "archive_files 默认关闭，archive_files 默认为 true",
])
@pytest.mark.parametrize("labels", ["[D1.1]", "[D1.1][D1.2]", "[D1.1][D2.1]"])
async def test_inverted_default_never_reaches_stream(statement, labels):
    text, quotes = await publish(f"{statement} {labels}", SOURCE, "An example sets archive_files to true.")
    assert statement not in text and not quotes


async def test_old_json_and_plain_text_do_not_bypass_checks():
    bad = '["D1",1,"archive_files 默认为 true"]'
    text, quotes = await publish(bad + "\narchive_files 默认关闭 [D1.1]", SOURCE)
    assert "true" not in text and "默认关闭" in text and list(quotes) == ["D1"]


@pytest.mark.parametrize("source,subject,value,fields,display", [
    (SOURCE, "archive_files", False, {}, "false"),
    ("autoFocus ¶\n\nDefault: Enabled.", "autoFocus", True, {}, "true"),
    ("The default tile_count is 12.", "tile_count", 12, {}, "12"),
    ("sync.delay ¶\n\nDefault: 1.5 seconds.", "sync.delay", 1.5, {"unit": "s"}, "1.5 秒"),
    ("# checksum_type\n\nDefault: None.", "checksum_type", None, {}, "None"),
    ("preview_mode 默认开启。手动模式可以关闭。", "preview_mode", True, {}, "true"),
    ("sensor_gate (bool) – If false (default value), return immediately.", "sensor_gate", False, {}, "false"),
    ("retain_meta is disabled by default.", "retain_meta", False, {}, "false"),
    ("export-207 ¶\nDefault: Enabled.", "export-207", True, {}, "true"),
    ("sample_rate ¶\nDefault: 0.0000001.", "sample_rate", 1e-7, {}, "0.0000001"),
])
async def test_structured_defaults_render_from_the_verified_pair(source, subject, value, fields, display):
    text, quotes = await publish(record(subject, value, **fields), source)
    assert text == f"{subject} 默认值为 {display} [D1]。"
    assert all(q["quote"] in source for q in quotes["D1"])


@pytest.mark.parametrize("source,claim", [
    (SOURCE, record(value=True)),
    (SOURCE, record(value=0)),
    (SOURCE, record(value=None)),
    (SOURCE, record(value="false")),
    (SOURCE, record(value=False, unit="s")),
    (SOURCE, record(subject="files")),
    (SOURCE, record(evidence="D1.2")),
    (SOURCE, record(text="archive_files 默认为 true")),
    (SOURCE, record(evidence="D9.2")),
    (SOURCE, record(evidence=["D1.1", "D9.2"])),
    (SOURCE, record(evidence="D1.1 [D2.1]")),
    (SOURCE, record().replace("{", '{"value":true,')),
    ("archive_files ¶\n\nDefault: 0.", record()),
    ("archive_files ¶\n\nDefault: None.", record()),
    ("archive_files ¶\n\nDefault: False if the volume is full.", record()),
    ("archive_files ¶\n\nDefault: Disabled since version 4.", record()),
    ("archive_files ¶\n\nExample: false. Another setting defaults to false.", record()),
    ("archive_files ¶\n\nDefault: True.\ncopy_files ¶\n\nDefault: False.", record()),
    ("archive_files ¶\n\nDefault: True.\nDefault: False.", record()),
    ("archive_files ¶\n\nIf enabled, save data. Default: true.", record()),
    ("archive_files ¶\n\nDefault: false.\n\nOnly for batch processing.", record()),
    ("The default tile_count is 10. Example: 5.", record("tile_count", 5)),
    ("poll_period ¶\n\nDefault: 10 minutes. Minimum: 10 seconds.", record("poll_period", 10, unit="s")),
    ("poll_period ¶\n\nDefault: 10 seconds.", record("poll_period", 10)),
    ("poll_period ¶\n\nDefault: 10 seconds.", record("poll_period", 11, unit="s")),
    ("load_bytes ¶\n\nDefault: 10 bytes.", record("load_bytes", 10)),
    ("sample_rate ¶\nDefault: 1.", record("sample_rate", 1).replace('"value": 1', '"value": 1e100000000')),
    ("archive_files ¶\nDefault: Disabled.\nDefault: Enabled for servers.", record()),
    ("archive_files ¶\nDefault: Disabled.", "archive_files 默认关闭，另一个参数默认开启 [D1.1]"),
    ("archive_files ¶\nDefault: Disabled.", "archive_files 默认关闭，但默认值也可以为 true [D1.1]"),
])
async def test_schema_types_scope_and_parameter_associations_are_strict(source, claim):
    text, quotes = await publish(claim, source)
    assert not quotes and "default_value" not in text


async def test_conflicting_second_reference_cannot_be_ignored_or_override_the_primary():
    other = "archive_files ¶\n\nDefault: True."
    for versions in (("a", "a"), ("older", "current")):
        for line in (record(evidence=["D1.1", "D2.1"]), "archive_files 默认关闭 [D1.1][D2.1]"):
            _, quotes = await publish(line, SOURCE, other, versions=versions)
            assert not quotes


@pytest.mark.parametrize("line", [
    record(evidence=["D1.1", "D2.1"]),
    "archive_files 默认关闭 [D1.1][D2.1]",
    "archive_files 默认关闭，之后可以打开 [D1.1][D2.1]",
])
async def test_default_cannot_move_to_an_unrelated_reference_or_version(line):
    _, quotes = await publish(line, "Another system.", SOURCE)
    assert not quotes
    _, quotes = await publish(line, SOURCE, SOURCE, versions=("2024", "2026"))
    assert not quotes
    _, quotes = await publish(line, SOURCE, "Another system.")
    assert list(quotes) == ["D1"]


@pytest.mark.parametrize("source", [
    "archive_files ¶\n\nBy default, compress_files is disabled.",
    "archive_files ¶\n\nDefault: Disabled (in production).",
    "archive_files ¶\n\nDefault: Disabled. Only for batch processing.",
    "archive_files ¶\n\nDefault: Disabled. archive_files defaults to true.",
    "archive_files ¶\n\nDefault: Disabled.\nIf true (default value), save to the archive.",
    "archive_files defaults to false. archive_files defaults to true.",
    "archive_files ¶\n\nDefault: Disabled. If true (default value), save to the archive.",
])
async def test_do_not_infer_defaults_from_another_subject_or_a_partial_declaration(source):
    for draft in (record(), "archive_files 默认关闭 [D1.1]", record(value=True)):
        _, quotes = await publish(draft, source)
        assert not quotes


@pytest.mark.parametrize("source,bad,good", [
    ("flush_size ¶\nDefault: 16. Example: 32.", "32", "16"),
    ("flush_size ¶\nDefault: 16. Example: None.", "None", "16"),
    ("flush_size ¶\nDefault: 16 seconds. Minimum: 16 ms.", "16 毫秒", "16 秒"),
])
async def test_explanation_after_default_does_not_allow_example_values(source, bad, good):
    for value in (bad, good):
        line = f"flush_size 默认为 {value}，也可自行设置 [D1.1]"
        _, quotes = await publish(line, source)
        assert bool(quotes) == (value == good)


@pytest.mark.parametrize("claim,expected", [
    ("buffer_size 默认值为 16（可更改）", False),
    ("buffer_size 默认值为 8（可更改）", True),
    ("buffer_size 的默认值应该是 16", False),
    ("buffer_size 默认为 8，默认值为 16", False),
])
async def test_numeric_defaults_with_additional_prose(claim, expected):
    _, quotes = await publish(claim + " [D1.1]", "buffer_size ¶\nDefault: 8. Example: 16.")
    assert bool(quotes) == expected


async def test_tampered_quoted_value_never_binds():
    def damage(entries):
        entries[0]["citation"]["passages"]["D1.1"] = "archive_files ¶\n\nDefault: Enabled."

    _, quotes = await publish(record(value=True), SOURCE, damage=damage)
    assert not quotes


async def test_good_record_survives_invalid_lines():
    text, quotes = await publish(record(value=True) + "\n" + record() + "\n" + record(evidence="D1.9"), SOURCE)
    assert text == "archive_files 默认值为 false [D1]。" and list(quotes) == ["D1"]


async def test_declared_default_in_next_numbered_block_includes_the_verified_heading():
    heading = "export_mode ¶"
    body = heading + "\n\n" + "Controls the output format of generated files in the reporting service.\n\n"
    text, quotes = await publish(record("export_mode", True, ["D1.1", "D1.2"]), body + "Default: Enabled.")
    assert text == "export_mode 默认值为 true [D1]。"
    assert [q["quote"] for q in quotes["D1"]] == [heading, "Default: Enabled."]


async def test_earlier_format_and_fifth_format_are_separate():
    from techresearch.support.grounded_answer import RAG_V4_FORMAT, RAG_V5_FORMAT

    assert RAG_V4_FORMAT != RAG_V5_FORMAT
    line = "archive_files 默认为 true [D1.1]"
    _, old = await publish(line, SOURCE, version=RAG_V4_FORMAT)
    _, new = await publish(line, SOURCE, version=RAG_V5_FORMAT)
    assert old and not new


async def test_graph_exposes_only_reasons_for_rejected_claims_and_never_streams_them(session_factory, users):
    from .test_s2_keyword_fallback import QUERY_VECTOR, seed
    from .test_s4_grounded_answer import deltas
    from .test_s4_rag_v2 import plan
    from .test_s4_semantic_rag import PROFILE, make

    seed(session_factory, users[0], [(SOURCE, QUERY_VECTOR)], profile=PROFILE)
    draft = "\n".join([record(value=True), record(), record("secret_unverified"), "END"])
    agent, provider, events = make(session_factory, users[0], plan("默认值"), draft)
    result = await agent.run("archive_files 默认开吗？")
    assert result.answer == deltas(events) == "archive_files 默认值为 false [D1]。"
    assert len(provider.plans) == len(provider.streams) == len(provider.embed_calls) == len(provider.rerank_calls) == 1
    assert "default_value" in provider.streams[0][0]
    audit, = (v for k, v in events if k == "answer.fact_checks")
    assert [r["verdict"] for r in audit["records"]] == ["conflict", "supported", "unknown"]
    assert all(row["reason"] and row["line"] for row in audit["records"])
    assert "secret_unverified" not in str(events)
    assert result.status == "partial"


async def test_journal_replay_keeps_one_sanitized_fact_event(session_factory, users, tmp_path, support_sizing_counter):
    from uuid import uuid4

    from sqlalchemy import select

    from techresearch.storage import SupportGraphOperation, SupportRunEvent
    from techresearch.support.checkpoints import SupportGraphJournal
    from techresearch.support.events import SupportEventStore
    from techresearch.support.graph import build_support_graph
    from techresearch.support.ingestion import IngestionService
    from techresearch.support.runtime import SupportRunRuntime

    from .test_s4_rag_v2 import plan
    from .test_s4_semantic_rag import make

    owner = users[0]
    question = "archive_files 默认开吗？"
    reply = "\n".join([record("rejected_field"), record(), "END"])
    agent, provider, _ = make(session_factory, owner, plan("默认值"), reply)
    ingest = IngestionService(session_factory, tmp_path, counter=support_sizing_counter)
    job = ingest.create_job(owner, "self://manual/" + uuid4().hex, "Manual", SOURCE.encode(),
                            "text/plain", idempotency_key=uuid4().hex)
    ingest.run(job.id)
    await agent.retrieval.index_version(owner, job.version_id, provider)
    created = SupportEventStore(session_factory).append_user_message(owner, "核验", question, uuid4().hex)
    claim = SupportRunRuntime(session_factory).claim(owner, created["run_id"])
    agent.bind_storage(session_factory, claim)
    graph = build_support_graph(agent, journal=SupportGraphJournal(session_factory, claim))
    for _ in range(2):
        state = await graph.ainvoke({"question": question})
        assert state["result"]["answer"] == "archive_files 默认值为 false [D1]。"
        assert state["result"]["citations"][0]["position_verified"]
    assert len(provider.plans) == len(provider.streams) == 1
    with session_factory() as session:
        audit, = session.scalars(select(SupportRunEvent.payload).where(
            SupportRunEvent.run_id == claim.run_id, SupportRunEvent.type == "answer.fact_checks",
        ))
        result, = session.scalars(select(SupportGraphOperation.result).where(
            SupportGraphOperation.run_id == claim.run_id, SupportGraphOperation.operation_key.startswith("compose.result:"),
        ))
        assert result["fact_checks"] == audit["records"]
        assert [r["verdict"] for r in audit["records"]] == ["unknown", "supported"]
        assert "rejected_field" not in str(result)
