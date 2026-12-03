"""Saved source validation for section chunks, without database or provider calls."""

from copy import deepcopy
from types import SimpleNamespace

import pytest

from techresearch.support.chunking import split_document
from techresearch.support.parsers import BlockProvenance, PageParseResult, parse_text
from techresearch.support.review import SupportReviewService

PROFILE = {
    "context_policy": "section_window_v1",
    "size": 512,
    "overlap": 64,
    "quote_character_limit": 2000,
    "quote_character_limit_scope": "provable_native_pageless_text",
}


class CharacterCounter:
    tokenizer_id = "section-source-test-characters-v1"
    counting_method = "test-only-characters"

    def count(self, text):
        return len(text)


def document(text):
    parsed = parse_text(text.encode(), "text/markdown")
    return parsed.model_copy(update={
        "parser_profile": {**parsed.parser_profile, "chunking": deepcopy(PROFILE)},
    })


def saved(chunk, ordinal=0):
    """Match the actual ingestion fields rather than a new citation protocol."""
    return SimpleNamespace(
        id=f"saved-{ordinal}", ordinal=ordinal, kind=chunk.kind, text=chunk.text,
        embedding_text=chunk.embedding_text, start=chunk.start, end=chunk.end, page=chunk.page,
        metadata_={
            "token_count": chunk.token_count, "tokenizer_id": chunk.tokenizer_id,
            "counting_method": chunk.counting_method, "heading_path": list(chunk.heading_path),
            "language": chunk.language, "method": chunk.method,
            "table_header_method": chunk.table_header_method, "context_policy": chunk.context_policy,
            "source_block_ids": list(chunk.source_block_ids),
        },
        provenance=[item.model_dump(mode="json") for item in chunk.provenance],
    )


def actual_rows(doc):
    return [saved(chunk, index) for index, chunk in enumerate(split_document(
        doc, counter=CharacterCounter(), context_policy="section_window_v1",
    ))]


def coherent_forgery(doc, *, first=0, last=None):
    """Make a body-exact range that still must prove its structural membership."""
    last = len(doc.blocks) - 1 if last is None else last
    start, end = doc.blocks[first].start, doc.blocks[last].end
    quote = doc.body[start:end]
    return SimpleNamespace(
        id="forged-range", ordinal=0, kind="passage", start=start, end=end,
        text=quote, embedding_text=quote, page=None, provenance=[],
        metadata_={
            "token_count": len(quote), "tokenizer_id": CharacterCounter.tokenizer_id,
            "counting_method": CharacterCounter.counting_method,
            "heading_path": list(doc.blocks[first].heading_path), "language": None,
            "method": "native", "table_header_method": None,
            "context_policy": "section_window_v1",
            "source_block_ids": [block.block_id for block in doc.blocks[first:last + 1]],
        },
    )


@pytest.fixture
def valid():
    doc = document(
        "# Retry policy\n\nDefault: 3.\n\nUse this setting:\n\n"
        "```python\nretry_limit = 3\n```\n\nOnly while enabled."
    )
    rows = actual_rows(doc)
    assert len(rows) == 1 and rows[0].kind == "passage"
    return doc, rows[0]


def reject(doc, row):
    with pytest.raises(ValueError):
        SupportReviewService._chunk(doc, row)


def test_real_new_passage_survives_the_saved_source_validation_boundary(valid):
    doc, row = valid
    before_doc, before_row = doc.model_dump(mode="json"), deepcopy(vars(row))
    result = SupportReviewService._chunk(doc, row)
    assert result == {
        "id": row.id, "ordinal": row.ordinal, "kind": "passage", "text": row.text,
        "embedding_text": row.embedding_text, "start": row.start, "end": row.end,
        "page": None, "metadata": row.metadata_, "provenance": [],
    }
    assert result["metadata"]["source_block_ids"] == [block.block_id for block in doc.blocks]
    assert doc.model_dump(mode="json") == before_doc and vars(row) == before_row
    result["metadata"]["source_block_ids"].clear()
    assert vars(row) == before_row  # Returned JSON must not mutate the saved record.


def test_legitimate_continuation_window_does_not_need_to_repeat_its_heading():
    doc = document("# Retry\n\n" + "a" * 300 + "\n\n" + "b" * 250 + "\n\n" + "c" * 50)
    rows = actual_rows(doc)
    assert len(rows) == 2
    row = rows[1]
    assert row.kind == "passage"
    assert row.metadata_["source_block_ids"] == [block.block_id for block in doc.blocks[2:]]
    assert row.start > doc.blocks[0].end and not row.text.startswith("Retry")
    assert SupportReviewService._chunk(doc, row)["text"] == doc.body[row.start:row.end]


@pytest.mark.parametrize("mutation", ["text", "range"])
def test_continuation_requires_a_real_body_exact_preceding_heading(mutation):
    doc = document("# Retry\n\n" + "a" * 300 + "\n\n" + "b" * 250 + "\n\n" + "c" * 50)
    row = actual_rows(doc)[1]
    heading = doc.blocks[0]
    if mutation == "text":
        heading = heading.model_copy(update={"text": "forged anchor"})
    else:
        heading = heading.model_copy(update={
            "start": row.start, "end": row.start + len(heading.text),
            "text": doc.body[row.start:row.start + len(heading.text)],
        })
    reject(doc.model_copy(update={"blocks": (heading, *doc.blocks[1:])}), row)


@pytest.mark.parametrize("mutation", ["absent", "empty", "missing-middle", "reordered", "duplicate", "unknown"])
def test_member_ids_must_be_complete_unique_real_and_in_source_order(valid, mutation):
    doc, row = valid
    ids = row.metadata_["source_block_ids"]
    if mutation == "absent":
        del row.metadata_["source_block_ids"]
    elif mutation == "empty":
        row.metadata_["source_block_ids"] = []
    elif mutation == "missing-middle":
        row.metadata_["source_block_ids"] = ids[:2] + ids[3:]
    elif mutation == "reordered":
        row.metadata_["source_block_ids"] = [ids[1], ids[0], *ids[2:]]
    elif mutation == "duplicate":
        row.metadata_["source_block_ids"] = [ids[0], *ids]
    else:
        row.metadata_["source_block_ids"] = [*ids[:-1], "block-from-another-source"]
    reject(doc, row)


@pytest.mark.parametrize("members", [None, "b000000", [True, "b000001"], ["", "b000001"], [1, 2]])
def test_member_identity_schema_cannot_be_replaced_by_labels_or_truthy_values(valid, members):
    doc, row = valid
    row.metadata_["source_block_ids"] = members
    reject(doc, row)


@pytest.mark.parametrize("second_heading", ["# Same", "# Other", "## Child"])
def test_new_heading_inside_a_body_exact_range_is_a_section_boundary(second_heading):
    doc = document("# Same\n\nFirst.\n\n" + second_heading + "\n\nSecond.")
    row = coherent_forgery(doc)
    assert doc.body[row.start:row.end] == row.text
    reject(doc, row)


def test_member_ids_cannot_skip_a_real_intervening_heading_even_if_path_matches():
    doc = document("# Same\n\nFirst.\n\n# Same\n\nSecond.")
    row = coherent_forgery(doc)
    row.metadata_["source_block_ids"] = [doc.blocks[index].block_id for index in (0, 1, 3)]
    reject(doc, row)


def test_equal_heading_paths_without_any_real_heading_are_not_provenance():
    doc = document("First.\n\nSecond.")
    doc = doc.model_copy(update={
        "blocks": tuple(block.model_copy(update={"heading_path": ("Unseen heading",)}) for block in doc.blocks),
    })
    reject(doc, coherent_forgery(doc))


def test_different_member_path_is_rejected_even_when_the_outer_range_is_correct(valid):
    doc, row = valid
    blocks = list(doc.blocks)
    blocks[2] = blocks[2].model_copy(update={"heading_path": ("Another section",)})
    reject(doc.model_copy(update={"blocks": tuple(blocks)}), row)


def test_non_whitespace_gap_cannot_be_laundered_as_part_of_a_valid_passage(valid):
    doc, row = valid
    gap = doc.blocks[1].end
    body = doc.body[:gap] + "!?" + doc.body[gap + 2:]
    doc = doc.model_copy(update={"body": body})
    row.text = body[row.start:row.end]
    row.embedding_text = row.text
    assert doc.body[row.start:row.end] == row.text
    reject(doc, row)


def test_member_block_text_must_match_its_own_saved_body_range(valid):
    doc, row = valid
    blocks = list(doc.blocks)
    blocks[2] = blocks[2].model_copy(update={"text": "Not the saved source text."})
    reject(doc.model_copy(update={"blocks": tuple(blocks)}), row)


def test_overlapping_member_ranges_are_not_made_valid_by_an_exact_outer_quote(valid):
    doc, row = valid
    blocks = list(doc.blocks)
    start = blocks[1].end - 1
    blocks[2] = blocks[2].model_copy(update={
        "start": start, "text": doc.body[start:blocks[2].end],
    })
    reject(doc.model_copy(update={"blocks": tuple(blocks)}), row)


@pytest.mark.parametrize("kind", ["table", "picture"])
def test_non_text_member_inside_an_exact_range_is_not_a_passage(valid, kind):
    doc, row = valid
    blocks = list(doc.blocks)
    blocks[2] = blocks[2].model_copy(update={"kind": kind})
    reject(doc.model_copy(update={"blocks": tuple(blocks)}), row)


@pytest.mark.parametrize("method", ["ocr", "mixed", "unknown", "generated_description"])
def test_ineligible_member_method_cannot_be_hidden_by_native_chunk_metadata(valid, method):
    doc, row = valid
    blocks = list(doc.blocks)
    blocks[1] = blocks[1].model_copy(update={"method": method})
    reject(doc.model_copy(update={"blocks": tuple(blocks)}), row)


@pytest.mark.parametrize("update", [
    {"page_count": 1},
    {"pages": (PageParseResult(page=1, status="parsed"),)},
    {"failed_pages": (1,)},
])
def test_document_page_signals_reject_unlocated_native_passage(valid, update):
    doc, row = valid
    assert all(block.page is None and block.method == "native" for block in doc.blocks)
    reject(doc.model_copy(update=update), row)


@pytest.mark.parametrize("position_field", ["page", "bbox", "provenance"])
def test_page_location_on_any_member_is_not_replaced_by_empty_chunk_provenance(valid, position_field):
    doc, row = valid
    provenance = BlockProvenance(
        page=1, bbox=(0.1, 0.1, 0.8, 0.2), original_bbox=(10, 10, 80, 20),
        coord_origin="TOPLEFT", page_width=100, page_height=100, charspan=(0, 7),
    )
    values = {"page": 1, "bbox": (0.1, 0.1, 0.8, 0.2), "provenance": (provenance,)}
    blocks = list(doc.blocks)
    blocks[1] = blocks[1].model_copy(update={position_field: values[position_field]})
    reject(doc.model_copy(update={"blocks": tuple(blocks)}), row)


@pytest.mark.parametrize("field,value", [
    ("page", 1), ("provenance", [{"page": 1}]),
])
def test_new_passage_cannot_claim_page_or_provenance_not_present_in_members(valid, field, value):
    doc, row = valid
    setattr(row, field, value)
    reject(doc, row)


@pytest.mark.parametrize("declaration", [
    None, {}, {"context_policy": "block_v1"}, {"context_policy": "section_window_v2"},
])
def test_passage_requires_an_explicit_current_document_profile(valid, declaration):
    doc, row = valid
    profile = dict(doc.parser_profile)
    if declaration is None:
        profile.pop("chunking")
    else:
        profile["chunking"] = declaration
    reject(doc.model_copy(update={"parser_profile": profile}), row)


@pytest.mark.parametrize("key,value", [
    ("context_policy", "block_v1"), ("context_policy", True),
    ("quote_character_limit", None), ("quote_character_limit", 4096),
    ("quote_character_limit_scope", "all_documents"),
])
def test_document_policy_or_limit_scope_cannot_be_misrepresented(valid, key, value):
    doc, row = valid
    profile = deepcopy(doc.parser_profile)
    profile["chunking"][key] = value
    reject(doc.model_copy(update={"parser_profile": profile}), row)


@pytest.mark.parametrize("key,value", [
    ("context_policy", None), ("context_policy", "block_v1"),
    ("context_policy", "section_window_v2"), ("heading_path", ["Other"]),
    ("method", "ocr"), ("language", "python"),
])
def test_saved_chunk_metadata_must_match_the_validated_passage(valid, key, value):
    doc, row = valid
    row.metadata_[key] = value
    reject(doc, row)


def test_missing_chunk_policy_cannot_inherit_the_document_policy(valid):
    doc, row = valid
    del row.metadata_["context_policy"]
    reject(doc, row)


@pytest.mark.parametrize("edge", ["start-inside", "end-inside", "outside", "boolean", "wrong-text", "wrong-embedding"])
def test_range_and_text_checks_remain_strict_for_new_passages(valid, edge):
    doc, row = valid
    if edge == "start-inside":
        row.start += 1
        row.text = doc.body[row.start:row.end]
        row.embedding_text = row.text
    elif edge == "end-inside":
        row.end -= 1
        row.text = doc.body[row.start:row.end]
        row.embedding_text = row.text
    elif edge == "outside":
        row.end = len(doc.body) + 1
    elif edge == "boolean":
        row.start = False
    elif edge == "wrong-text":
        row.text = "invented" + row.text
        row.embedding_text = row.text
    else:
        row.embedding_text = "does not contain the original quote"
    reject(doc, row)


def test_single_original_block_cannot_be_relabelled_as_passage():
    doc = document("# A\n\nOnly this paragraph.")
    row = coherent_forgery(doc, first=1, last=1)
    reject(doc, row)


def test_oversized_body_exact_passage_is_not_accepted_just_because_its_members_are_real():
    doc = document("# A\n\n" + "x" * 1100 + "\n\n" + "y" * 1100)
    row = coherent_forgery(doc)
    assert len(row.text) > 2000
    reject(doc, row)


def test_legacy_single_block_subrange_with_no_section_metadata_stays_valid():
    doc = parse_text("旧资料😀原文尾部".encode(), "text/plain")
    block = doc.blocks[0]
    row = SimpleNamespace(
        id="legacy", ordinal=0, kind=block.kind, start=1, end=7,
        text=doc.body[1:7], embedding_text="context\n\n" + doc.body[1:7], page=block.page,
        metadata_={"method": block.method, "heading_path": []}, provenance=[],
    )
    result = SupportReviewService._chunk(doc, row)
    assert result["text"] == doc.body[1:7] and result["metadata"] == row.metadata_
    row.kind = "passage"
    reject(doc, row)


def test_legacy_pdf_single_block_keeps_its_real_page_and_provenance():
    doc = parse_text("旧PDF来源😀正文".encode(), "text/plain")
    provenance = BlockProvenance(
        page=2, bbox=(0.1, 0.1, 0.8, 0.2), original_bbox=(10, 10, 80, 20),
        coord_origin="TOPLEFT", page_width=100, page_height=100, charspan=(0, 9),
    )
    block = doc.blocks[0].model_copy(update={"page": 2, "provenance": (provenance,)})
    doc = doc.model_copy(update={
        "blocks": (block,), "page_count": 2, "parser_profile": {"parser": "docling"},
    })
    row = SimpleNamespace(
        id="legacy-pdf", ordinal=0, kind=block.kind, start=1, end=7,
        text=doc.body[1:7], embedding_text=doc.body[1:7], page=2,
        metadata_={"method": "native", "heading_path": []},
        provenance=[provenance.model_dump(mode="json")],
    )
    result = SupportReviewService._chunk(doc, row)
    assert result["page"] == 2 and result["provenance"] == row.provenance
    row.provenance = []
    reject(doc, row)


def test_real_new_single_block_declaration_remains_accepted():
    doc = document("Only one native paragraph.")
    rows = actual_rows(doc)
    assert len(rows) == 1 and rows[0].kind == "paragraph"
    assert SupportReviewService._chunk(doc, rows[0])["text"] == doc.body


def test_new_single_block_cannot_strip_both_declarations_to_impersonate_legacy():
    doc = document("Only one native paragraph.")
    row = actual_rows(doc)[0]
    del row.metadata_["context_policy"]
    del row.metadata_["source_block_ids"]
    reject(doc, row)


@pytest.mark.parametrize("members", [[], ["unknown"], ["b000000", "b000000"]])
def test_new_single_block_cannot_use_invalid_member_metadata(members):
    doc = document("Only one native paragraph.")
    row = actual_rows(doc)[0]
    row.metadata_["source_block_ids"] = members
    reject(doc, row)


@pytest.mark.parametrize("key,value", [
    ("context_policy", "block_v1"), ("heading_path", ["Invented heading"]),
    ("method", "ocr"), ("language", "python"),
])
def test_new_single_block_cannot_bypass_its_section_declaration(key, value):
    doc = document("Only one native paragraph.")
    row = actual_rows(doc)[0]
    row.metadata_[key] = value
    reject(doc, row)
