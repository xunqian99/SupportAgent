"""Cross-topic contrasts through the same streaming API as production."""

import json
from copy import deepcopy

import pytest

from techresearch.support import grounded_answer
from techresearch.support.passages import numbered_entry

from .test_s4_claim_binding import show


def packet(*quotes, question="如何使用 -V？"):
    entries = []
    start = 0
    for i, quote in enumerate(quotes, 1):
        entries.append(
            dict(
                id=f"D{i}",
                observation_id=f"s{i}",
                kind="document",
                citation=dict(
                    quote=quote,
                    start=start,
                    end=start + len(quote),
                    source_version_id="ver",
                    artifact_id="file",
                    chunk_id=f"part{i}",
                    page=None,
                    position_verified=True,
                ),
            )
        )
        start += len(quote) + 2
    data = dict(
        question=question,
        evidence_catalog=[numbered_entry(d, titles={}, grouped=True) for d in entries],
    )
    return data, entries


async def publish(data, entries, draft, *, boundaries=(), version=None):
    viewer = grounded_answer.GroundedAnswer.from_format(
        json.dumps(data), entries, version or grounded_answer.SECTION_FORMAT, boundaries=boundaries
    )

    async def chunks():
        for i in range(0, len(draft), 7):
            yield draft[i : i + 7]

    output = "".join([piece async for piece in viewer.stream(chunks())])
    return output, viewer.quotes_for(output)


HEAD = "Display options\n\n-V\n\n--verbose-summary"
BODY = "Writes report.log to the output folder."
CLAIM = "-V/--verbose-summary 将 report.log 写入输出目录 [D2.1]\nEND"
BORDER = ("ver", "file", len(HEAD), len(HEAD) + 2)


async def test_source_verified_option_heading_and_description_keep_separate_coordinates():
    data, entries = packet(HEAD, BODY)
    result, quotes = await publish(data, entries, CLAIM, boundaries=[BORDER])
    assert "report.log" in result and "[D1]" in result and "[D2]" in result
    assert quotes["D1"][0]["quote"] == "-V\n\n--verbose-summary"
    assert quotes["D2"][0]["quote"] == BODY
    assert quotes["D1"][0]["end"] == len(HEAD)
    assert quotes["D2"][0]["start"] == len(HEAD) + 2
    assert (
        "report.log"
        not in (
            await publish(
                data, entries, CLAIM, boundaries=[BORDER], version=grounded_answer.RELATION_FORMAT
            )
        )[0]
    )


@pytest.mark.parametrize(
    "issue",
    [
        "no proof",
        "version",
        "artifact",
        "page",
        "unverified",
        "tampered",
        "missing",
        "ambiguous",
        "new title",
        "other marker",
    ],
)
async def test_heading_is_never_an_unverified_shortcut(issue):
    data, entries = packet(HEAD, ("another_key ¶\n\n" if issue == "new title" else "") + BODY)
    doc = entries[0]["citation"]
    if issue == "version":
        doc["source_version_id"] = "other"
    if issue == "artifact":
        doc["artifact_id"] = "other"
    if issue == "page":
        doc["page"] = 2
    if issue == "unverified":
        doc["position_verified"] = False
    if issue == "tampered":
        data["evidence_catalog"][0]["citation"]["passages"]["D1.1"] = "bad"
    if issue == "missing":
        data["evidence_catalog"].pop(0)
    if issue == "ambiguous":
        other = deepcopy(entries[0])
        other["id"] = "D3"
        other["citation"]["chunk_id"] = "other"
        entries.append(other)
        data["evidence_catalog"].append(numbered_entry(other, titles={}, grouped=True))
    draft = (
        CLAIM.replace("report.log", "report.log 和 other.log") if issue == "other marker" else CLAIM
    )
    answer, quotes = await publish(
        data, entries, draft, boundaries=[] if issue == "no proof" else [BORDER]
    )
    assert "report.log" not in answer and not quotes


async def test_anaphora_keeps_antecedent_but_does_not_copy_example_code():
    intro = "A recurring timer refreshes the index every day before the scheduler starts."
    src = (
        intro
        + "\n\nExample implementation:\n\n"
        + "x = 0\n" * 29
        + "\nThis is used by every service except the offline exporter."
    )
    data, entries = packet(src, question="说明更新方式")
    index = next(
        key
        for key, v in data["evidence_catalog"][0]["citation"]["passages"].items()
        if "This is used" in v
    )
    text, quotes = await publish(
        data, entries, "离线导出以外的服务使用定时更新 [" + index + "]\nEND"
    )
    assert "定时更新" in text and any(intro in s["quote"] for s in quotes["D1"])
    assert all("x = 0" not in s["quote"] for s in quotes["D1"])


@pytest.mark.parametrize(
    "source,ok",
    [
        ("All records are returned as tuples. To receive objects, set use_objects=True.", True),
        ("All records are returned as tuples. To receive objects, set use_objects=False.", False),
        ("Some records are returned as tuples. Set use_objects=True.", False),
        ("Example: all records are returned as tuples. Set use_objects=True.", False),
        (
            "All records are returned as lists. Some tuples are shown below. Set use_objects=True.",
            False,
        ),
    ],
)
async def test_universal_behavior_can_be_stated_without_an_inferred_default(source, ok):
    result = await show("默认所有记录以 tuples 返回，设 use_objects=True 才得到对象 [D1.1]", source)
    assert ("tuples" in result.answer) == ok
    if ok:
        assert "默认" not in result.answer and "才" not in result.answer


@pytest.mark.parametrize("text,ok", [("仅含变更部分", False), ("部分文件可能只含变更部分", True)])
async def test_subset_must_not_turn_into_a_universal(text, ok):
    r = await show(
        "导出文件" + text + " [D1.1]",
        "Some files may be replaced by versions containing only changed parts.",
    )
    assert (text in r.answer) == ok


@pytest.mark.parametrize(
    "question,required",
    [
        ("缺少记录，能直接算出当前每分钟处理多少票据吗？", ("计数", "时间", "差")),
        ("请求重复发送是否会导致订单重复扣款？怎么确认？", ("幂等", "业务", "成功")),
    ],
)
async def test_insufficient_evidence_needs_measurable_checks(question, required):
    result = await show("无法确认实际情况 [LIMIT]", "Unrelated notes.", question=question)
    assert all(key in result.answer for key in required)


async def test_configuration_key_from_verified_example_not_the_example_value():
    quote = (
        "Polling Period ¶\n\nThis option is set via the driver_options setting:\n\n"
        "app.config.driver_options = {'polling_period': 1789}\n\nSome additional information."
    )
    result = await show(
        "通过 driver_options 配置 [D1.1]", quote, question="Polling period 的设置入口是什么？"
    )
    assert "polling_period" in result.answer and "1789" not in result.answer


@pytest.mark.parametrize(
    "item",
    [
        "Other Control ¶\n\nThis option is set via the driver_options setting:\n\napp.driver_options = {'polling_period': 55}",
        "This option is set via the driver_options setting:\n\napp.other_options = {'polling_period': 55}",
        "This option is set via the driver_options setting:\n\napp.driver_options = {'polling_period': 'private'}",
    ],
)
async def test_misplaced_dictionary_example_is_not_a_definition(item):
    result = await show(
        "通过 driver_options 配置 [D1.1]",
        "Polling Period ¶\n\n" + item,
        question="Polling period 的设置入口是什么？",
    )
    assert "polling_period" not in result.answer


async def test_no_unrelated_recovery_advice_or_supplements_for_a_format_question():
    quote = (
        "Full backups copy files. An incremental backup cannot be used directly; "
        "instead, pg_combinebackup must first be used to combine it with the prior backups."
    )
    r = await show("全量备份复制文件 [D1.1]", quote, question="备份输出的文件放在哪里？")
    assert "pg_combinebackup" not in r.answer and "故障窗口" not in r.answer


@pytest.mark.parametrize(
    "line,source",
    [
        (
            "默认所有记录以 tuples 返回，设 use_objects=True 才得到管理员权限",
            "All records are returned as tuples. To receive objects, set use_objects=True.",
        ),
        (
            "默认所有记录以 tuples 返回，设 use_objects=True 才得到对象",
            "All records are returned as tuples. To receive objects, set use_objects=True only if supported.",
        ),
        (
            "默认所有记录以 tuples 返回，设 use_objects=True 才得到对象",
            "All records are returned as tuples. To receive objects, set use_objects=True. Never set use_objects=True.",
        ),
    ],
)
async def test_literal_restoration_never_certifies_a_new_effect_or_condition(line, source):
    r = await show(line + " [D1.1]", source)
    assert "管理员权限" not in r.answer
    if "管理员权限" not in line:
        assert "use_objects" not in r.answer


@pytest.mark.parametrize("separator,allowed", [("\n\n", True), ("X\n", False)])
async def test_real_catalog_keeps_only_source_verified_boundaries(
    session_factory, users, tmp_path, separator, allowed
):
    from hashlib import sha256

    from scripts.support_diagnosis_replay import MemoryAnswer
    from techresearch.storage import (
        SupportArtifact,
        SupportChunk,
        SupportSource,
        SupportSourceVersion,
    )
    from techresearch.support.answer import SupportEvidenceCatalog
    from techresearch.support.retrieval import SupportRetrievalService

    from .test_s4_quality_mode import quality, with_catalog

    owner, _ = users
    body = HEAD + separator + BODY
    content = json.dumps({"body": body}).encode()
    path = tmp_path / "manual.json"
    path.write_bytes(content)
    digest = sha256(content).hexdigest()
    hits = []
    with session_factory.begin() as session:
        src = SupportSource(owner_id=owner, uri="self://tool", title="tool")
        session.add(src)
        session.flush()
        ver = SupportSourceVersion(
            source_id=src.id,
            content_hash=digest,
            raw_hash=digest,
            media_type="text/plain",
            status="ready",
        )
        session.add(ver)
        session.flush()
        src.current_version_id = ver.id
        session.add(
            SupportArtifact(
                version_id=ver.id,
                kind="parsed",
                path=str(path),
                media_type="application/json",
                byte_size=len(content),
                sha256=digest,
            )
        )
        for ordinal, (offset, text) in enumerate(((0, HEAD), (len(HEAD) + 2, BODY))):
            chunk = SupportChunk(
                version_id=ver.id,
                ordinal=ordinal,
                kind="paragraph",
                text=text,
                embedding_text=text,
                start=offset,
                end=offset + len(text),
                page=1,
                provenance=[{"block": ordinal}],
            )
            session.add(chunk)
            session.flush()
            hits.append(SupportRetrievalService._hit((chunk, ver, src)))
    engine, _ = quality(CLAIM.splitlines())
    with_catalog(engine)
    engine.retrieval.hits["manual"] = hits
    engine.answer_sink = MemoryAnswer(SupportEvidenceCatalog(session_factory, owner))
    result = await engine.run("如何使用 -V？")
    assert ("report.log" in result.answer) == allowed
    if allowed:
        assert len(result.citations) == 2
        for c in result.citations:
            assert c["position_verified"]
            for span in c["supporting_quotes"]:
                assert body[span["start"] : span["end"]] == span["quote"]


@pytest.mark.parametrize(
    "extra,ok",
    [
        ("client = Store(rows_as_objects=True)", True),
        ("client = Store(rows_as_objects=False)", False),
        ("Do not set rows_as_objects=True in old versions.", False),
        ("An alternative is to set rows_as_objects=True for the archive.", False),
    ],
)
async def test_identical_example_confirms_the_assignment_without_overriding_prose(extra, ok):
    quote = (
        "All rows are returned as tuples. To obtain objects, set rows_as_objects=True.\n" + extra
    )
    result = await show(
        "默认所有行以 tuples 返回，设置 rows_as_objects=True 才得到对象 [D1.1]", quote
    )
    assert ("rows_as_objects=True" in result.answer) == ok


async def test_generic_schedule_does_not_need_counter_arithmetic():
    result = await show(
        "无法判断作业执行状态 [LIMIT]", "Definitions.", question="每天重复的计划会阻塞吗？"
    )
    assert "累计计数" not in result.answer


@pytest.mark.parametrize("name,ok", [("merge", True), ("split", False)])
async def test_named_mode_cannot_borrow_a_neighboring_mode(name, ok):
    title = "Page styles\n\nm\n\nmerge"
    data, entries = packet(
        title, "Combines both pages into one.", question=f"{name} 操作有什么作用？"
    )
    border = ("ver", "file", len(title), len(title) + 2)
    answer, _ = await publish(
        data, entries, f"{name} 合并两个页面 [D2.1]\nEND", boundaries=[border]
    )
    assert ("合并两个页面" in answer) == ok


@pytest.mark.parametrize("spelling", ["默认", "缺省"])
async def test_default_synonyms_need_identical_support(spelling):
    result = await show(f"导出表格{spelling}按列分组 [D1.1]", "Some reports group columns.")
    assert "按列分组" not in result.answer
