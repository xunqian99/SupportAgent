"""Independent section-window source and boundary contracts; no provider or DB calls."""

import hashlib
import math

import pytest

from techresearch.support.chunking import ChunkingError, split_document
from techresearch.support.parsers import BlockProvenance, parse_text


class CharacterCounter:
    tokenizer_id = "section-boundaries-characters-v1"
    counting_method = "test-only-characters"

    def count(self, text):
        return len(text)


class SparseCounter:
    """Make the independent character cap binding before the token cap."""

    tokenizer_id = "section-boundaries-sparse-v1"
    counting_method = "test-only-ten-characters-per-token"

    def __init__(self):
        self.calls = 0

    def count(self, text):
        self.calls += 1
        assert self.calls < 10000, "a finite source must not spin while splitting"
        return math.ceil(len(text) / 10)


def markdown(text):
    return parse_text(text.encode(), "text/markdown")


def section_chunks(doc, *, counter=None, size=512, overlap=0):
    return split_document(
        doc,
        context_policy="section_window_v1",
        counter=counter or CharacterCounter(),
        size=size,
        overlap=overlap,
    )


def member_ids(chunk):
    return tuple(chunk.source_block_ids)


def assert_source_contract(doc, chunks, counter, *, size=512):
    blocks = {block.block_id: block for block in doc.blocks}
    assert len({chunk.chunk_id for chunk in chunks}) == len(chunks)
    assert [chunk.start for chunk in chunks] == sorted(chunk.start for chunk in chunks)
    for chunk in chunks:
        assert 0 <= chunk.start < chunk.end <= len(doc.body)
        assert chunk.text == doc.body[chunk.start:chunk.end]
        assert len(chunk.text) <= 2000
        assert counter.count(chunk.embedding_text) == chunk.token_count <= size
        assert chunk.context_policy == "section_window_v1"
        ids = member_ids(chunk)
        assert ids and len(ids) == len(set(ids))
        assert chunk.source_block_id == ids[0]
        assert all(block_id in blocks for block_id in ids)
        intersecting = tuple(
            block.block_id
            for block in doc.blocks
            if block.start < chunk.end and chunk.start < block.end
        )
        assert ids == intersecting
        if len(ids) > 1:
            assert chunk.kind == "passage"
            assert chunk.start == blocks[ids[0]].start
            assert chunk.end == blocks[ids[-1]].end
            for left_id, right_id in zip(ids, ids[1:], strict=False):
                assert not doc.body[blocks[left_id].end:blocks[right_id].start].strip()


def assert_non_table_blocks_covered(doc, chunks):
    for block in doc.blocks:
        if block.kind == "table":
            continue
        covered = set()
        for chunk in chunks:
            if block.block_id in member_ids(chunk):
                covered.update(range(max(block.start, chunk.start), min(block.end, chunk.end)))
        assert covered == set(range(block.start, block.end))


def test_complete_section_contains_original_heading_definition_code_and_limit():
    doc = markdown(
        "# Retries\n\nDefault: 3.\n\nUse this configuration:\n\n"
        "```python\nretry_limit = 3\n```\n\nOnly while the worker is running."
    )
    original = doc.model_dump(mode="json")
    counter = CharacterCounter()
    chunks = section_chunks(doc, counter=counter)
    assert len(chunks) == 1
    assert chunks[0].text == doc.body
    assert member_ids(chunks[0]) == tuple(block.block_id for block in doc.blocks)
    assert_source_contract(doc, chunks, counter)
    assert doc.model_dump(mode="json") == original


def test_same_spelling_headings_are_distinct_real_section_instances():
    doc = markdown("# Setting\n\nDefault: 1.\n\n# Setting\n\nDefault: 9.")
    assert doc.blocks[0].heading_path == doc.blocks[2].heading_path
    chunks = section_chunks(doc)
    assert len(chunks) == 2
    assert member_ids(chunks[0]) == tuple(block.block_id for block in doc.blocks[:2])
    assert member_ids(chunks[1]) == tuple(block.block_id for block in doc.blocks[2:])
    assert "Default: 9." not in chunks[0].text
    assert "Default: 1." not in chunks[1].text


def test_parent_child_and_sibling_headings_do_not_share_a_quote():
    doc = markdown(
        "# Parent\n\nParent definition.\n\n## Child\n\nChild definition.\n\n"
        "# Sibling\n\nSibling definition."
    )
    chunks = section_chunks(doc)
    assert len(chunks) == 3
    for chunk in chunks:
        paths = {block.heading_path for block in doc.blocks if block.block_id in member_ids(chunk)}
        assert len(paths) == 1
    assert_non_table_blocks_covered(doc, chunks)


def test_different_path_without_a_heading_cannot_be_crossed_then_rejoined():
    doc = markdown("# A\n\nFirst.\n\nOther.\n\nLast.")
    blocks = list(doc.blocks)
    blocks[2] = blocks[2].model_copy(update={"heading_path": ("B",)})
    doc = doc.model_copy(update={"blocks": tuple(blocks)})
    chunks = section_chunks(doc)
    for chunk in chunks:
        ids = member_ids(chunk)
        assert not (blocks[1].block_id in ids and blocks[3].block_id in ids)
        assert len({block.heading_path for block in blocks if block.block_id in ids}) == 1
    assert_non_table_blocks_covered(doc, chunks)


def test_table_remains_its_own_structured_evidence_and_blocks_merging_across_it():
    doc = markdown(
        "# A\n\nBefore.\n\n| parameter | default |\n| --- | --- |\n"
        "| timeout | 3 |\n\nAfter."
    )
    table = next(block for block in doc.blocks if block.kind == "table")
    before, after = doc.blocks[1], doc.blocks[-1]
    chunks = section_chunks(doc)
    table_chunks = [chunk for chunk in chunks if table.block_id in member_ids(chunk)]
    assert table_chunks and all(chunk.kind == "table" for chunk in table_chunks)
    assert all(member_ids(chunk) == (table.block_id,) for chunk in table_chunks)
    assert all(chunk.table_id == table.block_id for chunk in table_chunks)
    assert all("parameter | default" in chunk.embedding_text for chunk in table_chunks)
    assert all(
        not (before.block_id in member_ids(chunk) and after.block_id in member_ids(chunk))
        for chunk in chunks
    )
    assert_source_contract(doc, chunks, CharacterCounter())
    assert_non_table_blocks_covered(doc, chunks)


@pytest.mark.parametrize("method", ["ocr", "mixed", "unknown", "generated_description"])
def test_non_native_block_is_not_absorbed_or_skipped_to_merge_later_text(method):
    doc = markdown("# A\n\nBefore.\n\nObserved.\n\nAfter.")
    blocks = list(doc.blocks)
    blocks[2] = blocks[2].model_copy(update={"method": method})
    doc = doc.model_copy(update={"blocks": tuple(blocks)})
    chunks = section_chunks(doc)
    special = [chunk for chunk in chunks if blocks[2].block_id in member_ids(chunk)]
    assert special and all(member_ids(chunk) == (blocks[2].block_id,) for chunk in special)
    assert all(chunk.method == method for chunk in special)
    assert all(
        not (blocks[1].block_id in member_ids(chunk) and blocks[3].block_id in member_ids(chunk))
        for chunk in chunks
    )
    assert_non_table_blocks_covered(doc, chunks)


def test_picture_is_a_boundary_and_keeps_its_original_kind_and_text():
    doc = markdown("# A\n\nBefore.\n\nImage description.\n\nAfter.")
    blocks = list(doc.blocks)
    blocks[2] = blocks[2].model_copy(update={"kind": "picture"})
    doc = doc.model_copy(update={"blocks": tuple(blocks)})
    chunks = section_chunks(doc)
    picture = [chunk for chunk in chunks if blocks[2].block_id in member_ids(chunk)]
    assert len(picture) == 1 and picture[0].kind == "picture"
    assert picture[0].text == blocks[2].text
    assert member_ids(picture[0]) == (blocks[2].block_id,)
    assert all(
        not (blocks[1].block_id in member_ids(chunk) and blocks[3].block_id in member_ids(chunk))
        for chunk in chunks
    )


def test_page_numbered_blocks_keep_per_block_page_and_provenance():
    doc = markdown("# A\n\nFirst page.\n\nSecond page.")
    provenance = BlockProvenance(
        page=2, bbox=(0.1, 0.1, 0.8, 0.2), original_bbox=(10, 10, 80, 20),
        coord_origin="TOPLEFT", page_width=100, page_height=100, charspan=(0, 12),
    )
    blocks = tuple(
        block.model_copy(update={"page": 1 if index < 2 else 2,
                                 "provenance": () if index < 2 else (provenance,)})
        for index, block in enumerate(doc.blocks)
    )
    doc = doc.model_copy(update={"blocks": blocks, "page_count": 2})
    chunks = section_chunks(doc)
    assert len(chunks) == len(blocks)
    for chunk, block in zip(chunks, blocks, strict=True):
        assert member_ids(chunk) == (block.block_id,)
        assert chunk.page == block.page and chunk.provenance == block.provenance


@pytest.mark.parametrize("page_count", [1, 2])
def test_pdf_document_does_not_merge_even_when_unlocated_blocks_have_page_none(page_count):
    doc = markdown("# PDF heading\n\nUnlocated native text.\n\nMore native text.")
    regions = tuple(
        BlockProvenance(
            page=page, bbox=(0.1, 0.1, 0.8, 0.2), original_bbox=(10, 10, 80, 20),
            coord_origin="TOPLEFT", page_width=100, page_height=100, charspan=(0, 7),
        )
        for page in range(1, page_count + 1)
    )
    blocks = tuple(block.model_copy(update={"provenance": regions}) for block in doc.blocks)
    doc = doc.model_copy(update={
        "page_count": page_count, "parser_profile": {"parser": "docling"}, "blocks": blocks,
    })
    chunks = section_chunks(doc)
    assert len(chunks) == len(doc.blocks)
    assert all(len(member_ids(chunk)) == 1 for chunk in chunks)
    assert all(chunk.page is None and chunk.provenance == regions for chunk in chunks)
    assert_non_table_blocks_covered(doc, chunks)


def test_large_unlocated_native_pdf_block_keeps_legacy_split_boundaries():
    doc = parse_text(("pdf-text-" * 450).encode(), "text/plain")
    doc = doc.model_copy(update={"page_count": 2, "parser_profile": {"parser": "docling"}})
    old = split_document(doc, counter=SparseCounter(), size=512, overlap=0, context_policy="block_v1")
    new = section_chunks(doc, counter=SparseCounter())
    assert len(old) == 1 and len(old[0].text) > 2000
    assert [(chunk.start, chunk.end, chunk.text, chunk.embedding_text) for chunk in new] == [
        (chunk.start, chunk.end, chunk.text, chunk.embedding_text) for chunk in old
    ]
    assert all(chunk.provenance == doc.blocks[0].provenance for chunk in new)


@pytest.mark.parametrize("location", ["bbox", "provenance"])
def test_unpaged_native_text_with_page_location_keeps_legacy_split_boundaries(location):
    doc = markdown("# H\n\n" + "pdf-text-" * 450)
    region = BlockProvenance(
        page=1, bbox=(0.1, 0.1, 0.8, 0.2), original_bbox=(10, 10, 80, 20),
        coord_origin="TOPLEFT", page_width=100, page_height=100, charspan=(0, 12),
    )
    update = {"bbox": region.bbox} if location == "bbox" else {"provenance": (region,)}
    doc = doc.model_copy(update={
        "blocks": tuple(block.model_copy(update=update) for block in doc.blocks),
    })
    assert doc.page_count is None and all(block.page is None for block in doc.blocks)
    old = split_document(doc, counter=SparseCounter(), size=512, overlap=0, context_policy="block_v1")
    new = section_chunks(doc, counter=SparseCounter())
    assert any(len(chunk.text) > 2000 for chunk in new)
    assert [(chunk.start, chunk.end, chunk.text, chunk.provenance) for chunk in new] == [
        (chunk.start, chunk.end, chunk.text, chunk.provenance) for chunk in old
    ]
    assert all(len(member_ids(chunk)) == 1 for chunk in new)


def test_unheaded_text_does_not_gain_a_fabricated_section_heading():
    doc = markdown("First paragraph.\n\nSecond paragraph.")
    chunks = section_chunks(doc)
    assert len(chunks) == 2
    assert all(len(member_ids(chunk)) == 1 and not chunk.heading_path for chunk in chunks)
    assert_non_table_blocks_covered(doc, chunks)


def test_nonempty_heading_path_without_an_actual_heading_is_not_a_section_instance():
    doc = markdown("First paragraph.\n\nSecond paragraph.")
    doc = doc.model_copy(update={
        "blocks": tuple(block.model_copy(update={"heading_path": ("Unseen",)}) for block in doc.blocks),
    })
    chunks = section_chunks(doc)
    assert len(chunks) == len(doc.blocks)
    assert all(len(member_ids(chunk)) == 1 for chunk in chunks)
    assert all("Unseen" not in chunk.text for chunk in chunks)


def test_non_whitespace_between_blocks_is_never_smuggled_into_a_merged_quote():
    doc = markdown("# A\n\nFirst.\n\nSecond.")
    gap = doc.blocks[1].end
    body = doc.body[:gap] + "!!" + doc.body[gap + 2:]
    doc = doc.model_copy(update={
        "body": body, "content_hash": hashlib.sha256(body.encode()).hexdigest(),
    })
    try:
        chunks = section_chunks(doc)
    except ChunkingError:
        return  # Explicit rejection is also safe for a malformed parsed artifact.
    assert all(not (chunk.start <= gap and gap + 2 <= chunk.end) for chunk in chunks)
    assert_non_table_blocks_covered(doc, chunks)


@pytest.mark.parametrize("paragraph_length,expected_chunks", [(1997, 1), (1998, 2)])
def test_exact_character_cap_counts_real_inter_block_separators(paragraph_length, expected_chunks):
    doc = markdown("# H\n\n" + "x" * paragraph_length)
    counter = SparseCounter()
    chunks = section_chunks(doc, counter=counter)
    assert len(chunks) == expected_chunks
    assert_source_contract(doc, chunks, counter)
    assert_non_table_blocks_covered(doc, chunks)
    if paragraph_length == 1997:
        assert len(chunks[0].text) == 2000


@pytest.mark.parametrize("kind", ["paragraph", "code"])
def test_oversized_single_block_keeps_order_all_source_text_and_both_limits(kind):
    value = "😀ab" * 1600
    if kind == "code":
        value = "def run():\n    return 'ok'\n" + value
        doc = markdown("# H\n\n```python\n" + value + "\n```")
    else:
        doc = markdown("# H\n\n" + value)
    original = doc.model_dump(mode="json")
    counter = SparseCounter()
    chunks = section_chunks(doc, counter=counter)
    block = next(block for block in doc.blocks if block.kind == kind)
    pieces = [chunk for chunk in chunks if block.block_id in member_ids(chunk)]
    assert 2 < len(pieces) < 20
    assert all(member_ids(chunk) == (block.block_id,) for chunk in pieces)
    assert "".join(piece.text for piece in pieces) == block.text
    assert all(left.end == right.start for left, right in zip(pieces, pieces[1:], strict=False))
    if kind == "code":
        assert all(piece.language == "python" for piece in pieces)
        assert any("    return 'ok'" in piece.text for piece in pieces)
    assert_source_contract(doc, chunks, counter)
    assert_non_table_blocks_covered(doc, chunks)
    assert doc.model_dump(mode="json") == original


def test_full_embedding_context_is_counted_and_packing_is_deterministic():
    doc = markdown("# " + "Long title " * 7 + "\n\n" + "value " * 40 + "\n\nLimit: 3.")
    counter = CharacterCounter()
    chunks = section_chunks(doc, counter=counter, size=96)
    assert_source_contract(doc, chunks, counter, size=96)
    assert_non_table_blocks_covered(doc, chunks)
    assert chunks == section_chunks(doc, counter=CharacterCounter(), size=96)


def test_legacy_default_remains_explicit_block_policy_instead_of_silent_new_import_semantics():
    doc = markdown("# Config\n\nDefault: 3.\n\nOnly when enabled.")
    default = split_document(doc, counter=CharacterCounter(), overlap=0)
    explicit = split_document(doc, counter=CharacterCounter(), overlap=0, context_policy="block_v1")
    assert default == explicit
    assert len(default) == len(doc.blocks)
    assert [chunk.kind for chunk in default] == [block.kind for block in doc.blocks]
    assert [chunk.text for chunk in default] == [block.text for block in doc.blocks]
    assert len(section_chunks(doc)) == 1


@pytest.mark.parametrize("policy", ["section_window_v2", "", None, True, 1])
def test_unknown_or_untyped_context_policy_is_rejected(policy):
    with pytest.raises(ChunkingError):
        split_document(markdown("# H\n\nBody."), context_policy=policy, counter=CharacterCounter())
