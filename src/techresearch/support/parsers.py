"""Structure-preserving text parsers; all offsets address saved Unicode text."""

import hashlib
from collections.abc import Iterable
from importlib.metadata import version
from typing import Literal

from bs4 import BeautifulSoup, Comment, Doctype, Tag
from markdown_it import MarkdownIt
from markdown_it.token import Token
from pydantic import BaseModel, ConfigDict


class ParseError(ValueError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


class TableContent(BaseModel):
    model_config = ConfigDict(frozen=True)
    headers: tuple[str, ...] = ()
    rows: tuple[tuple[str, ...], ...] = ()
    header_method: Literal["parser", "inferred_labels", "unidentified"] = "parser"


class BlockProvenance(BaseModel):
    model_config = ConfigDict(frozen=True)
    page: int
    bbox: tuple[float, float, float, float]
    original_bbox: tuple[float, float, float, float]
    coord_origin: Literal["TOPLEFT", "BOTTOMLEFT"]
    page_width: float
    page_height: float
    charspan: tuple[int, int]


class PageParseResult(BaseModel):
    model_config = ConfigDict(frozen=True)
    page: int
    status: Literal["parsed", "empty", "failed"]
    error_code: str | None = None
    native_cells: int = 0
    ocr_cells: int = 0


class ContentBlock(BaseModel):
    model_config = ConfigDict(frozen=True)
    block_id: str
    kind: Literal["heading", "paragraph", "list_item", "code", "table", "picture"]
    text: str
    heading_path: tuple[str, ...] = ()
    start: int
    end: int
    language: str | None = None
    table: TableContent | None = None
    page: int | None = None
    bbox: tuple[float, float, float, float] | None = None
    method: Literal["native", "ocr", "mixed", "unknown", "generated_description"] = "native"
    provenance: tuple[BlockProvenance, ...] = ()
    structure_method: Literal["parser", "native_font_layout"] = "parser"
    parser_label: str | None = None


class ParsedDocument(BaseModel):
    model_config = ConfigDict(frozen=True)
    body: str
    blocks: tuple[ContentBlock, ...]
    content_hash: str
    raw_hash: str
    parser_profile: dict
    page_count: int | None = None
    failed_pages: tuple[int, ...] = ()
    pages: tuple[PageParseResult, ...] = ()
    status: Literal["ready", "partial"] = "ready"
    warnings: tuple[str, ...] = ()


class _Builder:
    def __init__(self):
        self.parts: list[str] = []
        self.blocks: list[ContentBlock] = []
        self.headings: list[tuple[int, str]] = []
        self.definition: str | None = None
        self.length = 0

    def add(self, kind: str, text: str, *, level: int = 0, **metadata):
        text = text.strip("\n") if kind == "code" else text.strip()
        if not text:
            return
        if kind == "heading":
            self.headings = [(rank, title) for rank, title in self.headings if rank < level]
            self.headings.append((level, text))
        start = self.length + (2 if self.parts else 0)
        if self.definition:
            metadata.setdefault("parser_label", self.definition)
        self.blocks.append(
            ContentBlock(
                block_id=f"b{len(self.blocks):06d}",
                kind=kind,
                text=text,
                heading_path=tuple(title for _, title in self.headings),
                start=start,
                end=start + len(text),
                **metadata,
            )
        )
        self.parts.append(text)
        self.length = start + len(text)

    def table(self, headers: Iterable[str], rows: Iterable[Iterable[str]]):
        table = TableContent(headers=tuple(headers), rows=tuple(tuple(row) for row in rows))
        lines = []
        if table.headers:
            lines.extend([" | ".join(table.headers), " | ".join("---" for _ in table.headers)])
        lines.extend(" | ".join(row) for row in table.rows)
        self.add("table", "\n".join(lines), table=table)

    def finish(self, raw: bytes, profile: dict) -> ParsedDocument:
        body = "\n\n".join(self.parts)
        if not body.strip():
            raise ParseError("empty_document", "资料中没有可提取正文")
        return ParsedDocument(
            body=body,
            blocks=tuple(self.blocks),
            content_hash=hashlib.sha256(body.encode()).hexdigest(),
            raw_hash=hashlib.sha256(raw).hexdigest(),
            parser_profile=profile,
        )


def _inline(tokens: Iterable[Token] | None) -> str:
    return "".join(
        "\n" if token.type in ("softbreak", "hardbreak") else token.content
        for token in tokens or []
        if token.type in ("text", "code_inline", "softbreak", "hardbreak", "image")
    )


def _markdown(text: str, builder: _Builder):
    tokens = MarkdownIt("commonmark", {"html": False}).enable("table").parse(text)
    index, list_depth = 0, 0
    while index < len(tokens):
        token = tokens[index]
        if token.type == "heading_open":
            builder.add("heading", _inline(tokens[index + 1].children), level=int(token.tag[1:]))
        elif token.type in ("fence", "code_block"):
            language = token.info.strip().split(maxsplit=1)[0] if token.info.strip() else None
            builder.add("code", token.content, language=language)
        elif token.type == "list_item_open":
            list_depth += 1
        elif token.type == "list_item_close":
            list_depth -= 1
        elif token.type == "paragraph_open":
            builder.add(
                "list_item" if list_depth else "paragraph", _inline(tokens[index + 1].children)
            )
        elif token.type == "table_open":
            headers, rows, row = [], [], []
            is_header = False
            index += 1
            while tokens[index].type != "table_close":
                item = tokens[index]
                if item.type == "thead_open":
                    is_header = True
                elif item.type == "thead_close":
                    is_header = False
                elif item.type == "tr_open":
                    row = []
                elif item.type == "inline":
                    row.append(_inline(item.children))
                elif item.type == "tr_close":
                    if is_header:
                        headers = row
                    else:
                        rows.append(row)
                index += 1
            builder.table(headers, rows)
        index += 1


def _html_table(node: Tag, builder: _Builder):
    source_rows = [tr for tr in node.find_all("tr") if tr.find_parent("table") is node]
    if len(source_rows) > 10000:
        raise ParseError("invalid_table_structure", "表格行数超过限制")
    grid: dict[tuple[int, int], str] = {}
    header_rows = 0
    width = 0
    for rank, tr in enumerate(source_rows):
        cells = tr.find_all(["th", "td"], recursive=False)
        if rank == header_rows and cells and all(cell.name == "th" for cell in cells):
            header_rows += 1
        column = 0
        for cell in cells:
            while (rank, column) in grid:
                column += 1
            try:
                rowspan, colspan = int(cell.get("rowspan", 1)), int(cell.get("colspan", 1))
            except (TypeError, ValueError) as exc:
                raise ParseError("invalid_table_structure", "表格合并单元格参数无效") from exc
            if not (1 <= colspan <= 128 and 1 <= rowspan <= 128):
                raise ParseError("invalid_table_structure", "表格单元格跨度超过限制")
            if column + colspan > 128 or rank + rowspan > len(source_rows):
                raise ParseError("invalid_table_structure", "表格合并单元格超出有效范围")
            value = cell.get_text(" ", strip=True)
            for row_rank in range(rank, rank + rowspan):
                for col_rank in range(column, column + colspan):
                    if (row_rank, col_rank) in grid:
                        raise ParseError("invalid_table_structure", "表格合并单元格互相重叠")
                    grid[row_rank, col_rank] = value
            column += colspan
            width = max(width, column)
    headers = []
    if header_rows:
        for column in range(width):
            labels = []
            for rank in range(header_rows):
                value = grid.get((rank, column), "")
                if value and (not labels or value != labels[-1]):
                    labels.append(value)
            headers.append(" / ".join(labels))
    rows = [
        [grid.get((rank, column), "") for column in range(width)]
        for rank in range(header_rows, len(source_rows))
    ]
    builder.table(headers, rows)


def _html(text: str, builder: _Builder):
    soup = BeautifulSoup(text, "html.parser")
    for comment in soup.find_all(string=lambda value: isinstance(value, (Comment, Doctype))):
        comment.extract()
    for node in list(soup.find_all(True)):
        if node.parent is None:
            continue
        if (
            node.name in {"head", "script", "style", "nav", "footer", "header", "noscript", "svg", "form"}
            or node.has_attr("hidden")
            or node.get("aria-hidden", "").lower() == "true"
        ):
            node.decompose()
    root = soup.find("main") or soup.find("article") or soup.body or soup

    def visit(node: Tag):
        if node.name in {"h1", "h2", "h3", "h4", "h5", "h6"}:
            builder.add("heading", node.get_text(" ", strip=True), level=int(node.name[1:]))
        elif node.name == "pre":
            code = node.find("code")
            classes = code.get("class", []) if code else []
            language = next((c[9:] for c in classes if c.startswith("language-")), None)
            builder.add("code", node.get_text("", strip=False), language=language)
        elif node.name == "table":
            _html_table(node, builder)
        elif node.name == "li":
            inline = []

            def flush():
                builder.add("list_item", " ".join(inline))
                inline.clear()

            for child in node.children:
                if isinstance(child, Tag) and child.name in {"pre", "ul", "ol", "table", "p"}:
                    flush()
                    if child.name == "p":
                        builder.add("list_item", child.get_text(" ", strip=True))
                    else:
                        visit(child)
                else:
                    value = child.get_text(" ", strip=True) if isinstance(child, Tag) else str(child).strip()
                    if value:
                        inline.append(value)
            flush()
        elif node.name == "p":
            builder.add("paragraph", node.get_text(" ", strip=True))
        else:
            enclosing = builder.definition
            for child in node.children:
                if isinstance(child, Tag):
                    # Keep the exact normalized text, including inline signature
                    # fragments. Nested field lists belong to the outer definition
                    # unless they declare a separately addressable definition.
                    if (node.name == "dl" and child.name == "dt"
                            and (not enclosing or child.has_attr("id"))):
                        builder.definition = f"definition:b{len(builder.blocks):06d}"
                    visit(child)
                elif str(child).strip():
                    builder.add("paragraph", str(child))
            builder.definition = enclosing

    visit(root)


def parse_text(
    raw: bytes, media_type: str, *, max_bytes: int = 20 * 1024 * 1024
) -> ParsedDocument:
    if max_bytes <= 0:
        raise ParseError("invalid_limit", "文件大小限制必须为正数")
    if len(raw) > max_bytes:
        raise ParseError("file_too_large", "文件超过允许大小")
    kind = media_type.split(";", 1)[0].strip().lower()
    if kind not in {"text/plain", "text/markdown", "text/html", "application/xhtml+xml"}:
        raise ParseError("unsupported_media_type", "此入口不支持该资料类型")
    try:
        text = raw.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")
    except UnicodeDecodeError as exc:
        raise ParseError("invalid_encoding", "文本必须使用 UTF-8 编码") from exc
    if "\x00" in text:
        raise ParseError("invalid_text", "文本含有 NUL 字节，可能不是文字文件")
    builder = _Builder()
    if kind == "text/markdown":
        _markdown(text, builder)
        parser = {"name": "markdown-it-py", "version": version("markdown-it-py")}
    elif kind in {"text/html", "application/xhtml+xml"}:
        _html(text, builder)
        parser = {"name": "beautifulsoup4", "version": version("beautifulsoup4"), "definitions": "dl_v1"}
    else:
        builder.add("paragraph", text.rstrip("\n"))
        parser = {"name": "plain-text", "version": "1"}
    return builder.finish(raw, {**parser, "schema_version": "1", "normalization": "unicode-lf-v1"})
