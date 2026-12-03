"""PDF preflight and Docling mapping; inference runs separately from this module."""

import hashlib
import json
import math
import os
import re
import signal
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from statistics import median
from typing import Any

from pydantic import ValidationError
from pypdf import PdfReader
from pypdf.errors import PdfReadError

from .parsers import (
    BlockProvenance,
    PageParseResult,
    ParsedDocument,
    ParseError,
    TableContent,
    _Builder,
)
from .pdf_resources import DEFAULT_RESOURCE_DIR, validate_pdf_resources


def _run_worker(command, *, timeout, log):
    process = subprocess.Popen(
        command, stdout=log, stderr=subprocess.STDOUT,
        env={**os.environ, "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1", "PYTHONUTF8": "1"},
        creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
        start_new_session=sys.platform != "win32",
    )
    try:
        returncode = process.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        if sys.platform == "win32":
            # The Windows venv launcher spawns a second Python process; kill the tree
            # while the launcher still exists, rather than orphaning its child.
            subprocess.run(
                ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False,
                creationflags=subprocess.CREATE_NO_WINDOW, timeout=10,
            )
        else:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        process.wait(timeout=10)
        raise
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=10)
    return subprocess.CompletedProcess(command, returncode)


def parse_pdf(
    raw: bytes,
    *,
    resource_dir: Path | str | None = None,
    timeout_seconds: float = 1200,
    max_bytes: int = 20 * 1024 * 1024,
    max_pages: int = 100,
) -> ParsedDocument:
    started = time.monotonic()
    if type(timeout_seconds) not in {int, float} or not math.isfinite(timeout_seconds) or not 0 < timeout_seconds <= 1200:
        raise ParseError("invalid_limit", "PDF 解析时限必须大于 0 且不超过 1200 秒")
    preflight = preflight_pdf(raw, max_bytes=max_bytes, max_pages=max_pages)
    resources = Path(resource_dir) if resource_dir is not None else DEFAULT_RESOURCE_DIR
    validate_pdf_resources(resources)
    remaining = timeout_seconds - (time.monotonic() - started)
    if remaining <= 0:
        raise ParseError("parse_timeout", "PDF 解析超过时限")
    with tempfile.TemporaryDirectory(prefix="support-pdf-") as temporary:
        temporary = Path(temporary)
        source, output = temporary / "input.pdf", temporary / "result.json"
        source.write_bytes(raw)
        command = [
            sys.executable, "-m", "techresearch.support.pdf_worker",
            "--input", str(source), "--output", str(output), "--resources", str(resources.resolve()),
            "--max-pages", str(max_pages), "--max-bytes", str(max_bytes),
            "--timeout-seconds", str(remaining),
        ]
        try:
            with (temporary / "worker.log").open("wb") as log:
                completed = _run_worker(command, timeout=remaining, log=log)
        except subprocess.TimeoutExpired as exc:
            raise ParseError("parse_timeout", "PDF 解析超过时限，解析进程已终止") from exc
        except OSError as exc:
            raise ParseError("parser_not_configured", "无法启动 PDF 解析进程") from exc
        try:
            if output.stat().st_size > 64 * 1024 * 1024:
                raise ValueError("oversized parser response")
            payload = json.loads(output.read_text(encoding="utf-8"))
            if completed.returncode:
                error = payload.get("error", {})
                code = error.get("code")
                if code in {"parser_not_configured", "pdf_conversion_failed", "empty_document", "parse_timeout", "invalid_provenance", "invalid_table_structure"}:
                    raise ParseError(code, str(error.get("message", "PDF 解析失败")))
                raise ValueError("unrecognized worker error")
            document = ParsedDocument.model_validate(payload)
            if (
                document.raw_hash != hashlib.sha256(raw).hexdigest()
                or document.page_count != preflight.page_count
                or not document.body.strip()
                or document.content_hash != hashlib.sha256(document.body.encode()).hexdigest()
                or any(
                    not 0 <= block.start < block.end <= len(document.body)
                    or document.body[block.start:block.end] != block.text
                    for block in document.blocks
                )
            ):
                raise ValueError("parser snapshot or ranges do not match")
        except ParseError:
            raise
        except (OSError, ValueError, TypeError, AttributeError, ValidationError) as exc:
            raise ParseError("invalid_parser_response", "PDF 解析进程返回无效或不匹配的资料") from exc
        return document


@dataclass(frozen=True)
class PdfPreflight:
    page_count: int


def preflight_pdf(
    raw: bytes, *, max_bytes: int = 20 * 1024 * 1024, max_pages: int = 100
) -> PdfPreflight:
    if type(max_bytes) is not int or type(max_pages) is not int or min(max_bytes, max_pages) <= 0:
        raise ParseError("invalid_limit", "文件大小和页数上限必须为正整数")
    if len(raw) > max_bytes:
        raise ParseError("file_too_large", "PDF 超过文件大小上限")
    if not raw:
        raise ParseError("empty_document", "PDF 为空")
    if not raw.startswith(b"%PDF-"):
        raise ParseError("invalid_pdf", "文件不是有效的 PDF")
    try:
        reader = PdfReader(BytesIO(raw), strict=False)
        encrypted = reader.is_encrypted
        count = 0 if encrypted else len(reader.pages)
    except (PdfReadError, OSError, ValueError, KeyError, TypeError, IndexError) as exc:
        raise ParseError("invalid_pdf", "PDF 文件损坏，无法读取页面") from exc
    if encrypted:
        raise ParseError("encrypted_pdf", "首版不支持加密 PDF，请先提供未加密副本")
    if count > max_pages:
        raise ParseError("too_many_pages", "PDF 超过页数上限")
    if not count:
        raise ParseError("empty_document", "PDF 没有页面")
    return PdfPreflight(count)


def read_font_families(raw: bytes) -> dict[int, dict[str, str]]:
    reader = PdfReader(BytesIO(raw), strict=False)
    families = {}
    for number, page in enumerate(reader.pages, 1):
        resources = page.get("/Resources", {})
        resources = resources.get_object() if hasattr(resources, "get_object") else resources
        fonts = resources.get("/Font", {})
        fonts = fonts.get_object() if hasattr(fonts, "get_object") else fonts
        families[number] = {}
        for alias, font in fonts.items():
            font = font.get_object() if hasattr(font, "get_object") else font
            families[number][str(alias)] = str(font.get("/BaseFont", ""))
    return families


def _value(value: Any) -> str:
    return str(getattr(value, "value", value))


def _coordinates(bbox, width: float, height: float) -> tuple[float, float, float, float]:
    original = (bbox.l, bbox.t, bbox.r, bbox.b)
    if not all(math.isfinite(v) for v in (*original, width, height)) or min(width, height) <= 0:
        raise ParseError("invalid_provenance", "PDF 来源坐标或页面尺寸无效")
    origin = _value(bbox.coord_origin)
    if origin == "TOPLEFT":
        normalized = (bbox.l / width, bbox.t / height, bbox.r / width, bbox.b / height)
    elif origin == "BOTTOMLEFT":
        normalized = (bbox.l / width, 1 - bbox.t / height, bbox.r / width, 1 - bbox.b / height)
    else:
        raise ParseError("invalid_provenance", "PDF 来源坐标原点未知")
    left, top, right, bottom = normalized
    if not all(-1e-6 <= v <= 1 + 1e-6 for v in normalized) or not (left < right and top < bottom):
        raise ParseError("invalid_provenance", "PDF 来源坐标越界或区域为空")
    return tuple(max(0.0, min(1.0, v)) for v in normalized)


def _sources(item, document, page_count: int) -> tuple[BlockProvenance, ...]:
    sources = []
    for prov in item.prov:
        if prov.page_no not in document.pages or not 1 <= prov.page_no <= page_count:
            raise ParseError("invalid_provenance", "PDF 来源页面不存在")
        size = document.pages[prov.page_no].size
        if not size:
            raise ParseError("invalid_provenance", "PDF 来源缺少页面尺寸")
        if len(prov.charspan) != 2 or not 0 <= prov.charspan[0] <= prov.charspan[1]:
            raise ParseError("invalid_provenance", "PDF 来源字符区间无效")
        sources.append(
            BlockProvenance(
                page=prov.page_no,
                bbox=_coordinates(prov.bbox, size.width, size.height),
                original_bbox=(prov.bbox.l, prov.bbox.t, prov.bbox.r, prov.bbox.b),
                coord_origin=_value(prov.bbox.coord_origin),
                page_width=size.width, page_height=size.height,
                charspan=prov.charspan,
            )
        )
    return tuple(sources)


def _cell_method(sources, page_map) -> str:
    origins = set()
    for source in sources:
        page = page_map.get(source.page)
        parsed_page = getattr(page, "parsed_page", None)
        for cell in getattr(parsed_page, "textline_cells", ()):
            area = _coordinates(cell.rect.to_bounding_box(), source.page_width, source.page_height)
            if (
                max(area[0], source.bbox[0]) < min(area[2], source.bbox[2])
                and max(area[1], source.bbox[1]) < min(area[3], source.bbox[3])
            ):
                origins.add("ocr" if cell.from_ocr else "native")
    return "mixed" if len(origins) > 1 else next(iter(origins), "unknown")


def _native_code(sources, page_map, font_families) -> str | None:
    if len(sources) != 1:
        return None
    source = sources[0]
    parsed = getattr(page_map.get(source.page), "parsed_page", None)
    lines = []
    for cell in getattr(parsed, "textline_cells", ()):
        text = getattr(cell, "text", "").strip()
        if not text:
            continue
        area = _coordinates(cell.rect.to_bounding_box(), source.page_width, source.page_height)
        center = ((area[0] + area[2]) / 2, (area[1] + area[3]) / 2)
        if not (source.bbox[0] <= center[0] <= source.bbox[2] and source.bbox[1] <= center[1] <= source.bbox[3]):
            continue
        font = getattr(cell, "font_name", "")
        family = font_families.get(source.page, {}).get(font, font).lower()
        if cell.from_ocr or not any(name in family for name in ("courier", "mono", "consolas", "cascadia", "menlo")):
            return None
        lines.append((area, text))
    if len(lines) < 2:
        return None
    lines.sort(key=lambda line: (line[0][1], line[0][0]))
    left = min(area[0] for area, _ in lines)
    char_width = median((area[2] - area[0]) / len(text) for area, text in lines)
    if char_width <= 0:
        return None
    return "\n".join(" " * min(128, max(0, round((area[0] - left) / char_width))) + text for area, text in lines)


def _table(item) -> TableContent:
    data = item.data
    if not 0 < data.num_rows <= 10000 or not 0 < data.num_cols <= 128:
        raise ParseError("invalid_table_structure", "PDF 表格尺寸不支持")
    grid = data.grid
    if len(grid) != data.num_rows or any(len(row) != data.num_cols for row in grid):
        raise ParseError("invalid_table_structure", "PDF 表格网格与尺寸不符")
    header_rows = 0
    for row in grid:
        if not any(cell.column_header for cell in row):
            break
        header_rows += 1
    header_method = "parser" if header_rows else "unidentified"
    if not header_rows and data.num_rows >= 2 and data.num_cols >= 2:
        labels = {
            "参数", "默认值", "名称", "类型", "说明", "描述", "取值", "字段", "配置项", "单位",
            "parameter", "parameters", "default", "name", "type", "description", "value", "values",
            "setting", "settings", "key", "option", "options", "field", "unit",
        }
        tokens = [re.findall(r"[a-z]+|[\u4e00-\u9fff]+", cell.text.casefold()) for cell in grid[0]]
        if all(parts and all(part in labels for part in parts) for parts in tokens):
            header_rows, header_method = 1, "inferred_labels"
    headers = []
    if header_rows:
        for column in range(data.num_cols):
            labels = []
            for row in grid[:header_rows]:
                value = row[column].text.strip()
                if value and (not labels or labels[-1] != value):
                    labels.append(value)
            headers.append(" / ".join(labels))
    return TableContent(
        headers=tuple(headers),
        rows=tuple(tuple(cell.text.strip() for cell in row) for row in grid[header_rows:]),
        header_method=header_method,
    )


def normalize_conversion(
    raw: bytes, result, *, page_count: int, profile: dict | None = None,
    font_families: dict[int, dict[str, str]] | None = None,
) -> ParsedDocument:
    status = _value(result.status)
    if status not in {"success", "partial_success"}:
        raise ParseError("pdf_conversion_failed", "PDF 解析失败，未生成可用结构")
    if type(page_count) is not int or page_count <= 0:
        raise ParseError("invalid_limit", "PDF 页数必须为正整数")
    builder = _Builder()
    page_map = {}
    for page in result.pages:
        number = page.page_no  # Docling 2.151.1 uses one-based pages and provenance.
        if number in page_map or not 1 <= number <= page_count:
            raise ParseError("invalid_provenance", "解析结果包含重复或越界页面")
        page_map[number] = page
    touched_pages, warnings = set(), set()
    partial = status == "partial_success"
    for item, depth in result.document.iterate_items():
        label = _value(item.label)
        if label in {"page_header", "page_footer", "picture"}:
            continue
        text = getattr(item, "text", "")
        table = _table(item) if label == "table" else None
        if table:
            if table.header_method != "parser":
                warnings.add("table_header_inferred" if table.header_method == "inferred_labels" else "table_header_unidentified")
            lines = []
            if table.headers:
                lines = [" | ".join(table.headers), " | ".join("---" for _ in table.headers)]
            lines.extend(" | ".join(row) for row in table.rows)
            text = "\n".join(lines)
        if not text.strip():
            continue
        sources = _sources(item, result.document, page_count)
        touched_pages.update(source.page for source in sources)
        partial |= not sources
        metadata = {
            "provenance": sources,
            "page": sources[0].page if len(sources) == 1 else None,
            "bbox": sources[0].bbox if len(sources) == 1 else None,
            "method": _cell_method(sources, page_map),
            "parser_label": label,
        }
        restored_code = _native_code(sources, page_map, font_families or {}) if label in {"text", "paragraph", "code"} else None
        if restored_code is not None:
            metadata["structure_method"] = "native_font_layout"
            text = restored_code
            label = "code"
        if label in {"title", "section_header"}:
            builder.add("heading", text, level=getattr(item, "level", depth) or 1, **metadata)
        elif label == "code":
            language = getattr(item, "code_language", None)
            builder.add("code", text, language=_value(language) if language else None, **metadata)
        elif table:
            builder.add("table", text, table=table, **metadata)
        else:
            builder.add("list_item" if label == "list_item" else "paragraph", text, **metadata)
    pages, failed_pages = [], []
    for number in range(1, page_count + 1):
        page = page_map.get(number)
        cells = getattr(getattr(page, "parsed_page", None), "textline_cells", ())
        if page is None or getattr(page, "parsed_page", None) is None:
            failed_pages.append(number)
            page_status, error = "failed", "page_not_returned" if page is None else "page_not_parsed"
        else:
            page_status, error = ("parsed" if number in touched_pages else "empty"), None
        pages.append(PageParseResult(
            page=number, status=page_status, error_code=error,
            native_cells=sum(not cell.from_ocr for cell in cells),
            ocr_cells=sum(cell.from_ocr for cell in cells),
        ))
    document = builder.finish(raw, {
        **(profile or {}), "parser": "docling", "conversion_status": status,
        "structure_profile": "pdf-structure-v2", "table_header_inference": "technical-labels-v1",
    })
    return document.model_copy(update={
        "page_count": page_count, "failed_pages": tuple(failed_pages), "pages": tuple(pages),
        "status": "partial" if partial or failed_pages else "ready",
        "warnings": tuple(sorted(warnings)),
    })
