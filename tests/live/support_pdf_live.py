"""Explicit real-model PDF check: pytest tests/live/support_pdf_live.py -q.

The non-default filename prevents an ordinary offline suite from running OCR.
"""

import json
import time
from io import BytesIO
from pathlib import Path

import pytest
from pypdf import PdfReader

from techresearch.support.pdf import parse_pdf

FIXTURES = Path(__file__).resolve().parents[2] / "data/support-agent/parser-fixtures"
ARTIFACTS = Path(__file__).resolve().parents[2] / "artifacts/support-agent/S1"


@pytest.fixture(scope="module")
def documents():
    results = {}

    def load(name):
        if name in results:
            return results[name]
        raw = (FIXTURES / f"{name}.pdf").read_bytes()
        if name.startswith("scanned"):
            assert not PdfReader(BytesIO(raw)).pages[0].extract_text().strip(), "Scan must have no hidden text layer"
        started = time.monotonic()
        document = parse_pdf(raw)
        (ARTIFACTS / f"C3-{name}.json").write_text(document.model_dump_json(indent=2), encoding="utf-8")
        results[name] = document
        (ARTIFACTS / f"C3-{name}-timing.json").write_text(json.dumps({
            "seconds": time.monotonic() - started, "scope": "self-made-parser-fixture-only",
            "source_hash": document.raw_hash, "parser_profile": document.parser_profile,
            "full_20_page_gate": "not_completed", "human_evaluation": "not_performed",
        }, ensure_ascii=False, indent=2), encoding="utf-8")
        return document

    return load


def test_real_native_pdf_preserves_table_code_columns_and_positions(documents):
    doc = documents("native-reference")
    assert doc.page_count == 20 and doc.failed_pages == () and doc.status == "ready"
    assert all(doc.body[b.start:b.end] == b.text and b.provenance for b in doc.blocks)
    assert "自建解析样本" in doc.body
    table = next(block.table for block in doc.blocks if block.kind == "table")
    assert any("Parameter" in header for header in table.headers)
    assert ("socket_timeout", "3 seconds") in table.rows
    assert ("pool_size", "10 connections") in table.rows
    page2 = "\n".join(block.text for block in doc.blocks if block.page == 2)
    assert page2.index("Queue checks") < page2.index("Database checks")
    assert page2.index("Record the observation time") < page2.index("Check the connection status")
    assert any(block.kind == "code" and "    return {" in block.text for block in doc.blocks)


def test_real_raster_pdf_runs_ocr_and_maps_text_back_to_page(documents):
    doc = documents("scanned-reference")
    assert doc.page_count == 1 and doc.status == "ready"
    assert doc.pages[0].ocr_cells > 0 and doc.pages[0].native_cells == 0
    assert all(block.method == "ocr" for block in doc.blocks)
    for term in ["socket_timeout", "pool_size", "3 seconds", "10 connections"]:
        assert term in doc.body
    assert all(block.page == 1 and block.bbox for block in doc.blocks)
