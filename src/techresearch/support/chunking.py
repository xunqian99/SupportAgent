"""Bounded chunks with separate source quotes and embedding-only context."""

from typing import Protocol

from pydantic import BaseModel, ConfigDict

from .parsers import BlockProvenance, ContentBlock, ParsedDocument

PARENT_POLICY = "parent_child_v1"
CONTEXT_POLICIES = {"block_v1", "section_window_v1", PARENT_POLICY}
PARENT_LIMITS = {"child_size": 256, "parent_size": 768, "max_children": 3}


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
    parent_span: tuple[int, int] | None = None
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


def structural_regions(document: ParsedDocument) -> dict[str, tuple[int, int]]:
    """Contiguous source regions, separated by heading *occurrence* and definition."""
    regions, rows = {}, []

    def flush():
        if rows:
            span = (rows[0].start, rows[-1].end)
            regions.update((row.block_id, span) for row in rows)
            rows.clear()

    for block in document.blocks:
        if not is_native_unpaged_text(document, block):
            flush()
            continue
        if rows:
            prev = rows[-1]
            if (block.kind == "heading" or block.heading_path != prev.heading_path
                    or block.parser_label != prev.parser_label
                    or (not block.heading_path and not block.parser_label)
                    or block.start < prev.end or document.body[prev.end:block.start].strip()):
                flush()
        rows.append(block)
    flush()
    return regions


def _assign_parents(document, chunks, regions, counter):
    """Store only parent coordinates. Do not index or quote a synthetic parent."""
    index = 0
    while index < len(chunks):
        first = chunks[index]
        region = regions.get(first.source_block_id)
        if region is None:
            index += 1
            continue
        stop = index + 1
        while stop < min(len(chunks), index + PARENT_LIMITS["max_children"]):
            other = chunks[stop]
            if (regions.get(other.source_block_id) != region
                    or counter.count(document.body[first.start:other.end]) > PARENT_LIMITS["parent_size"]):
                break
            stop += 1
        span = (first.start, chunks[stop - 1].end)
        for pos in range(index, stop):
            chunks[pos] = chunks[pos].model_copy(update={"parent_span": span})
        index = stop


def _complete_prefix(text, length):
    """Prefer paragraph or sentence ends, with bounded fallback for long runs."""
    for i in range(length, max(1, length // 2), -1):
        if text[i-1] in "。！？\n" or (text[i-1] in ".!?" and text[i].isspace()):
            return i
    return length


def _section_windows(document, size, counter, regions=None):
    """Create temporary contiguous native windows without changing the parser."""
    views, membership, pending = [], {}, []
    active_heading = None

    def native(block):
        if regions is not None:
            return block.block_id in regions and block.kind != "code"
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
        if not native(block) or (regions is None and block.heading_path != active_heading):
            flush()
            views.append(block)
            membership[block.block_id] = (block.block_id,)
            continue
        if pending and regions is not None and regions[block.block_id] != regions[pending[-1].block_id]:
            flush()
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
    if context_policy not in CONTEXT_POLICIES:
        raise ChunkingError("invalid_context_policy", "未知文档上下文分块策略")
    if counter is None:
        from . import tokenization

        counter = tokenization.QwenSizingCounter.from_directory(tokenization.DEFAULT_RESOURCE_DIR)
    chunks = []
    regions = structural_regions(document) if context_policy == PARENT_POLICY else None
    child_size = min(size, PARENT_LIMITS["child_size"]) if regions is not None else size
    blocks, membership = (list(document.blocks), {}) if context_policy == "block_v1" else _section_windows(
        document, child_size, counter, regions,
    )

    def emit(block, start, end, prefix, truncated, **extra):
        text = document.body[start:end]
        embedding_text = prefix + text
        count = counter.count(embedding_text)
        if count > budget or start >= end:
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
        native = context_policy != "block_v1" and is_native_unpaged_text(document, block)
        budget = child_size if native else size
        context, truncated = _context(block, budget, counter)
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
            fitting = remaining[:2000] if native else remaining
            length = _fit(fitting, budget, counter, context)
            if not length:
                raise ChunkingError("chunk_too_large", "单个字符及上下文超过长度限制")
            if regions is not None and native and block.kind in ("paragraph", "list_item") and length < len(remaining):
                cut = _complete_prefix(remaining, length)
                if cut < length and counter.count(context + remaining[:cut]) <= budget:
                    length = cut
            if block.kind == "code" and length < len(remaining):
                last_line = remaining.rfind("\n", 0, length)
                if last_line >= 0:
                    length = last_line + 1
            emit(block, block.start + offset, block.start + offset + length, context, truncated)
            if offset + length == len(block.text):
                break
            repeat = 0
            if block.kind not in {"code", "heading"} and overlap:
                repeat_budget = min(overlap, budget // 4) if regions is not None and native else overlap
                low, high = 0, length - 1
                while low < high:
                    mid = (low + high + 1) // 2
                    suffix = remaining[length - mid : length]
                    if counter.count(suffix) <= repeat_budget:
                        low = mid
                    else:
                        high = mid - 1
                repeat = low
            offset += length - repeat
    if regions is not None:
        _assign_parents(document, chunks, regions, counter)
    return chunks
