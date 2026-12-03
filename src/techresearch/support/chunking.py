"""Bounded chunks with separate source quotes and embedding-only context."""

from typing import Protocol

from pydantic import BaseModel, ConfigDict

from .parsers import BlockProvenance, ContentBlock, ParsedDocument


class ChunkingError(ValueError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


class TokenCounter(Protocol):
    tokenizer_id: str
    counting_method: str

    def count(self, text: str) -> int: ...


class DocumentChunk(BaseModel):
    model_config = ConfigDict(frozen=True)
    chunk_id: str
    source_block_id: str
    source_block_ids: tuple[str, ...] = ()
    context_policy: str = "block_v1"
    kind: str
    text: str
    embedding_text: str
    start: int
    end: int
    heading_path: tuple[str, ...]
    page: int | None
    bbox: tuple[float, float, float, float] | None
    language: str | None
    method: str
    provenance: tuple[BlockProvenance, ...] = ()
    token_count: int
    tokenizer_id: str
    counting_method: str
    context_truncated: bool = False
    table_id: str | None = None
    table_header_method: str | None = None
    header_start: int | None = None
    header_end: int | None = None


def _fit(text: str, budget: int, counter: TokenCounter, prefix: str = "") -> int:
    """Find a fitting Unicode prefix, then verify the actual concatenated count."""
    low, high = 0, len(text)
    while low < high:
        mid = (low + high + 1) // 2
        if counter.count(prefix + text[:mid]) <= budget:
            low = mid
        else:
            high = mid - 1
    while low and counter.count(prefix + text[:low]) > budget:
        low -= 1
    return low


def _context(block: ContentBlock, size: int, counter: TokenCounter) -> tuple[str, bool]:
    if block.kind == "heading":
        return "", False
    text = " / ".join(block.heading_path)
    if block.language:
        text += f"\nlanguage:{block.language}"
    if text:
        text += "\n\n"
    end = _fit(text, size // 3, counter)
    return text[:end], end < len(text)


def is_native_unpaged_text(document: ParsedDocument, block: ContentBlock) -> bool:
    """Only unlocated native text can use the section quote character limit."""
    return (
        document.page_count is None and not document.pages and not document.failed_pages
        and block.page is None and block.bbox is None and not block.provenance
        and block.method == "native"
        and block.kind in {"heading", "paragraph", "list_item", "code"}
    )


def _section_windows(document, size, counter):
    """Create temporary contiguous native windows without changing the parser."""
    views, membership, pending = [], {}, []
    active_heading = None

    def native(block):
        return is_native_unpaged_text(document, block) and bool(block.heading_path)

    def view(rows):
        first, last = rows[0], rows[-1]
        if len(rows) == 1:
            return first
        provenance = []
        for block in rows:
            for item in block.provenance:
                if item not in provenance:
                    provenance.append(item)
        return first.model_copy(update={
            "kind": "paragraph", "text": document.body[first.start:last.end], "end": last.end,
            "language": None, "bbox": None, "provenance": tuple(provenance),
        })

    def flush():
        if pending:
            result = view(pending)
            views.append(result)
            membership[result.block_id] = tuple(row.block_id for row in pending)
            pending.clear()

    for block in document.blocks:
        if block.kind == "heading":
            flush()
            active_heading = block.heading_path if native(block) else None
        if not native(block) or block.heading_path != active_heading:
            flush()
            views.append(block)
            membership[block.block_id] = (block.block_id,)
            continue
        if pending:
            gap = document.body[pending[-1].end:block.start]
            candidate = view([*pending, block])
            prefix, _ = _context(candidate, size, counter)
            if (block.start < pending[-1].end or gap.strip() or len(candidate.text) > 2000
                    or counter.count(prefix + candidate.text) > size):
                flush()
        pending.append(block)
    flush()
    return views, membership


def split_document(
    document: ParsedDocument,
    *,
    size: int = 512,
    overlap: int = 64,
    counter: TokenCounter | None = None,
    context_policy: str = "block_v1",
) -> list[DocumentChunk]:
    if type(size) is not int or type(overlap) is not int or not 0 <= overlap < size:
        raise ChunkingError("invalid_chunking_limits", "分块大小必须为正整数，重叠必须非负且小于大小")
    if context_policy not in {"block_v1", "section_window_v1"}:
        raise ChunkingError("invalid_context_policy", "未知文档上下文分块策略")
    if counter is None:
        from . import tokenization

        counter = tokenization.QwenSizingCounter.from_directory(tokenization.DEFAULT_RESOURCE_DIR)
    chunks = []
    blocks, membership = (list(document.blocks), {}) if context_policy == "block_v1" else _section_windows(document, size, counter)

    def emit(block, start, end, prefix, truncated, **extra):
        text = document.body[start:end]
        embedding_text = prefix + text
        count = counter.count(embedding_text)
        if count > size or start >= end:
            raise ChunkingError("chunk_too_large", "无法在当前长度限制内保留原文")
        chunks.append(
            DocumentChunk(
                chunk_id=f"{block.block_id}-c{len(chunks):06d}",
                source_block_id=block.block_id,
                source_block_ids=membership.get(block.block_id, (block.block_id,)),
                context_policy=context_policy,
                kind="passage" if len(membership.get(block.block_id, ())) > 1 else block.kind,
                text=text,
                embedding_text=embedding_text,
                start=start,
                end=end,
                heading_path=block.heading_path,
                page=block.page,
                bbox=block.bbox,
                language=block.language,
                method=block.method,
                provenance=block.provenance,
                token_count=count,
                tokenizer_id=counter.tokenizer_id,
                counting_method=counter.counting_method,
                context_truncated=truncated,
                **extra,
            )
        )

    for block in blocks:
        context, truncated = _context(block, size, counter)
        if block.kind == "table" and block.table and block.table.rows:
            table = block.table
            header = (
                " | ".join(table.headers)
                + "\n"
                + " | ".join("---" for _ in table.headers)
                if table.headers
                else ""
            )
            prefix = context + (header + "\n" if header else "")
            if counter.count(prefix) >= size:
                raise ChunkingError("table_header_too_large", "表头超过分块限制，需要调整大小")
            offset = len(header) + (1 if header else 0)
            spans = []
            for row in table.rows:
                row_text = " | ".join(row)
                if counter.count(prefix + row_text) > size:
                    raise ChunkingError("table_row_too_large", "单行表格超过分块限制，无法保持字段关系")
                spans.append((block.start + offset, block.start + offset + len(row_text)))
                offset += len(row_text) + 1
            index = 0
            while index < len(spans):
                start, end = spans[index]
                index += 1
                while index < len(spans):
                    next_end = spans[index][1]
                    if counter.count(prefix + document.body[start:next_end]) > size:
                        break
                    end = next_end
                    index += 1
                emit(
                    block, start, end, prefix, truncated,
                    table_id=block.block_id,
                    table_header_method=table.header_method,
                    header_start=block.start if header else None,
                    header_end=block.start + len(header) if header else None,
                )
            continue
        offset = 0
        while offset < len(block.text):
            remaining = block.text[offset:]
            fitting = remaining[:2000] if context_policy == "section_window_v1" and is_native_unpaged_text(document, block) else remaining
            length = _fit(fitting, size, counter, context)
            if not length:
                raise ChunkingError("chunk_too_large", "单个字符及上下文超过长度限制")
            if block.kind == "code" and length < len(remaining):
                last_line = remaining.rfind("\n", 0, length)
                if last_line >= 0:
                    length = last_line + 1
            emit(block, block.start + offset, block.start + offset + length, context, truncated)
            if offset + length == len(block.text):
                break
            repeat = 0
            if block.kind not in {"code", "heading"} and overlap:
                low, high = 0, length - 1
                while low < high:
                    mid = (low + high + 1) // 2
                    suffix = remaining[length - mid : length]
                    if counter.count(suffix) <= overlap:
                        low = mid
                    else:
                        high = mid - 1
                repeat = low
            offset += length - repeat
    return chunks
