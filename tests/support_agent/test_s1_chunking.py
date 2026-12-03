"""TC-S1-04: bounded chunks preserve source ranges, tables and code structure."""

import pytest

from techresearch.support.chunking import ChunkingError, split_document
from techresearch.support.parsers import parse_text


class CharacterCounter:
    tokenizer_id = "test-character-counter-v1"
    counting_method = "test-only-characters"

    def count(self, text):
        return len(text)


def assert_chunk_positions(doc, chunks, size):
    for chunk in chunks:
        assert chunk.text == doc.body[chunk.start : chunk.end]
        assert len(chunk.embedding_text) <= size
        assert chunk.token_count == len(chunk.embedding_text)
        assert chunk.tokenizer_id == "test-character-counter-v1"
        assert chunk.counting_method == "test-only-characters"
        assert chunk.page is None and chunk.bbox is None
        assert chunk.source_block_id in {block.block_id for block in doc.blocks}
    assert len({chunk.chunk_id for chunk in chunks}) == len(chunks)


def test_long_unicode_paragraphs_have_bounded_overlap_and_no_missing_characters():
    doc = parse_text(("# 超时排障\n" + "连接失败😀需检查。" * 35).encode(), "text/markdown")
    chunks = split_document(doc, size=80, overlap=10, counter=CharacterCounter())
    assert len(chunks) > 2
    assert_chunk_positions(doc, chunks, 80)
    paragraph = next(block for block in doc.blocks if block.kind == "paragraph")
    pieces = [c for c in chunks if c.source_block_id == paragraph.block_id]
    covered = set()
    for piece in pieces:
        covered.update(range(piece.start, piece.end))
    assert covered == set(range(paragraph.start, paragraph.end))
    assert all(left.start < right.start < left.end for left, right in zip(pieces, pieces[1:], strict=False))
    assert chunks == split_document(doc, size=80, overlap=10, counter=CharacterCounter())


def test_table_row_groups_repeat_headers_without_forging_contiguous_source_quotes():
    text = "# 配置\n| 参数 | 默认值 |\n| --- | --- |\n" + "\n".join(
        f"| timeout_{i} | {i} |" for i in range(8)
    )
    doc = parse_text(text.encode(), "text/markdown")
    table = next(block for block in doc.blocks if block.kind == "table")
    chunks = split_document(doc, size=65, overlap=8, counter=CharacterCounter())
    table_chunks = [c for c in chunks if c.kind == "table"]
    assert len(table_chunks) > 1
    assert_chunk_positions(doc, chunks, 65)
    for chunk in table_chunks:
        assert chunk.table_id == table.block_id
        assert "参数 | 默认值" in chunk.embedding_text
        assert chunk.header_start is not None
        assert "参数 | 默认值" in doc.body[chunk.header_start : chunk.header_end]
        assert "参数 | 默认值" not in chunk.text
        assert chunk.start >= chunk.header_end
    joined = "\n".join(chunk.text for chunk in table_chunks)
    for index in range(8):
        assert joined.count(f"timeout_{index}") == 1


def test_code_chunks_preserve_line_indentation_and_language_and_split_giant_lines():
    code = "def ping():\n    value = 1\n    return value\n" + "    x = '" + "😀" * 120 + "'"
    doc = parse_text(("# 示例\n```python\n" + code + "\n```").encode(), "text/markdown")
    chunks = split_document(doc, size=60, overlap=5, counter=CharacterCounter())
    assert_chunk_positions(doc, chunks, 60)
    pieces = [c for c in chunks if c.kind == "code"]
    assert len(pieces) > 2
    assert all(c.language == "python" for c in pieces)
    assert "".join(c.text for c in pieces) == code
    assert any("    return value" in c.text for c in pieces)


def test_long_heading_context_is_explicitly_truncated_without_losing_original_metadata():
    title = "很长标题" * 50
    doc = parse_text(("# " + title + "\n实际正文").encode(), "text/markdown")
    chunks = split_document(doc, size=60, overlap=5, counter=CharacterCounter())
    assert_chunk_positions(doc, chunks, 60)
    paragraph = next(c for c in chunks if c.kind == "paragraph")
    assert tuple(paragraph.heading_path) == (title,)
    assert paragraph.context_truncated is True


def test_oversized_table_header_or_single_row_fails_explicitly():
    for text in [
        "| " + "h" * 100 + " |\n| --- |\n| v |",
        "| h |\n| --- |\n| " + "v" * 100 + " |",
    ]:
        doc = parse_text(text.encode(), "text/markdown")
        with pytest.raises(ChunkingError) as error:
            split_document(doc, size=40, overlap=4, counter=CharacterCounter())
        assert error.value.code in {"table_header_too_large", "table_row_too_large"}


@pytest.mark.parametrize("size,overlap", [(0, 0), (-1, 0), (10, -1), (10, 10), (10, 11)])
def test_invalid_chunking_limits_never_loop_or_drop_content(size, overlap):
    doc = parse_text(b"hello", "text/plain")
    with pytest.raises(ChunkingError) as error:
        split_document(doc, size=size, overlap=overlap, counter=CharacterCounter())
    assert error.value.code == "invalid_chunking_limits"


def test_inferred_pdf_table_headers_remain_explicit_in_retrieval_chunks():
    doc = parse_text(b"| parameter | default |\n| --- | --- |\n| timeout | 3 |", "text/markdown")
    block = doc.blocks[0]
    inferred = block.model_copy(update={"table": block.table.model_copy(update={"header_method": "inferred_labels"})})
    doc = doc.model_copy(update={"blocks": (inferred,)})
    chunks = split_document(doc, size=80, overlap=0, counter=CharacterCounter())
    assert chunks[0].table_header_method == "inferred_labels"
    assert "parameter | default" in chunks[0].embedding_text
    assert chunks[0].text == doc.body[chunks[0].start:chunks[0].end]
