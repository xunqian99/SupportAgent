import hashlib
import re
from dataclasses import dataclass
from io import BytesIO

from bs4 import BeautifulSoup
from pypdf import PdfReader

TOKEN_PATTERN = re.compile(r"[\u3400-\u9fff]|[\w]+|[^\w\s]")


@dataclass(frozen=True)
class Section:
    title: str
    page: int | None
    start: int
    end: int


@dataclass(frozen=True)
class Document:
    text: str
    sections: list[Section]
    digest: str


@dataclass(frozen=True)
class Chunk:
    text: str
    section: str
    page: int | None
    start: int
    end: int
    parent_start: int
    parent_end: int


def parse_document(raw: bytes, media_type: str) -> Document:
    pieces: list[tuple[str, int | None, str]] = []
    kind = media_type.split(";")[0]
    if kind == "application/pdf":
        try:
            reader = PdfReader(BytesIO(raw))
            for i, page in enumerate(reader.pages, 1):
                pieces.append((f"第{i}页", i, page.extract_text() or ""))
        except Exception as exc:
            raise ValueError("PDF 无法解析") from exc
    elif kind in ("text/html", "application/xhtml+xml"):
        soup = BeautifulSoup(raw, "html.parser")
        for node in soup(["script", "style", "nav", "footer", "noscript"]):
            node.decompose()
        title = "正文"
        lines: list[str] = []
        for node in soup.find_all(["h1", "h2", "h3", "h4", "p", "li", "pre", "td"]):
            if node.find_parent(["p", "li", "pre", "td"]):
                continue
            content = node.get_text(" ", strip=True)
            if node.name.startswith("h"):
                if lines:
                    pieces.append((title, None, "\n".join(lines)))
                title, lines = content, []
            elif content:
                lines.append(content)
        if lines:
            pieces.append((title, None, "\n".join(lines)))
        if not pieces:
            pieces = [(title, None, soup.get_text("\n", strip=True))]
    elif kind in ("text/plain", "text/markdown", "application/octet-stream"):
        text = raw.decode("utf-8-sig")
        title, lines = "正文", []
        for line in text.splitlines():
            heading = re.match(r"^#{1,6}\s+(.+)$", line)
            if heading:
                if lines:
                    pieces.append((title, None, "\n".join(lines)))
                title, lines = heading.group(1), []
            else:
                lines.append(line)
        pieces.append((title, None, "\n".join(lines)))
    else:
        raise ValueError(f"不支持的资料类型: {kind}")
    text, sections = "", []
    for title, page, body in pieces:
        body = body.replace("\r\n", "\n").strip()
        if not body:
            continue
        if text:
            text += "\n\n"
        start = len(text)
        text += body
        sections.append(Section(title, page, start, len(text)))
    if not text.strip():
        raise ValueError("无可提取文字；扫描 PDF 需要 OCR，首版不支持")
    return Document(text, sections, hashlib.sha256(text.encode()).hexdigest())


def chunk_document(doc: Document, size: int = 600, overlap: int = 80) -> list[Chunk]:
    if size <= overlap or overlap < 0:
        raise ValueError("分块大小必须大于重叠")
    chunks = []
    # Deterministic approximate tokens: each CJK character, word, or punctuation.
    for section in doc.sections:
        tokens = list(TOKEN_PATTERN.finditer(doc.text[section.start : section.end]))
        for index in range(0, len(tokens), size - overlap):
            window = tokens[index : index + size]
            if not window:
                break
            start, end = section.start + window[0].start(), section.start + window[-1].end()
            chunks.append(
                Chunk(
                    doc.text[start:end],
                    section.title,
                    section.page,
                    start,
                    end,
                    section.start,
                    section.end,
                )
            )
            if index + size >= len(tokens):
                break
    return chunks
