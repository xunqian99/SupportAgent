"""TC-S1-03/04/05: offline PDF contracts; not real Docling/OCR acceptance."""

from io import BytesIO
from types import SimpleNamespace as NS

import pytest
from pypdf import PdfWriter
from pypdf.generic import DictionaryObject, NameObject

from techresearch.support import pdf
from techresearch.support.chunking import split_document
from techresearch.support.parsers import ParseError
from techresearch.support.pdf import normalize_conversion, preflight_pdf


def pdf_bytes(pages=1, *, encrypted=False):
    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=200, height=400)
    if encrypted:
        writer.encrypt("test-password")
    stream = BytesIO()
    writer.write(stream)
    return stream.getvalue()


def box(left=20, top=40, right=180, bottom=80, origin="TOPLEFT"):
    return NS(l=left, t=top, r=right, b=bottom, coord_origin=origin)


def provenance(page=1, bbox=None):
    return NS(page_no=page, bbox=bbox or box(), charspan=(0, 7))


def item(label="text", text="原始正文😀", prov=None, **extra):
    return NS(label=label, text=text, prov=[provenance()] if prov is None else prov, **extra)


def page(number, *, cells=()):
    return NS(page_no=number, parsed_page=NS(textline_cells=list(cells)))


def cell(ocr, bbox=None):
    rect = NS(to_bounding_box=lambda: bbox or box())
    return NS(from_ocr=ocr, rect=rect)


def conversion(items, *, pages=None, status="success", count=1):
    document = NS(
        pages={i: NS(size=NS(width=200, height=400)) for i in range(1, count + 1)},
        iterate_items=lambda: iter((entry, 1) for entry in items),
    )
    return NS(document=document, pages=pages if pages is not None else [page(1)], status=status)


def test_pdf_preflight_accepts_exact_size_and_page_limits():
    raw = pdf_bytes(2)
    assert preflight_pdf(raw, max_bytes=len(raw), max_pages=2).page_count == 2


@pytest.mark.parametrize(
    "raw,limits,code",
    [
        (b"", {}, "empty_document"),
        (b"not a PDF", {}, "invalid_pdf"),
        (b"%PDF-1.7\ncorrupted", {}, "invalid_pdf"),
        (pdf_bytes(0), {}, "empty_document"),
        (pdf_bytes(encrypted=True), {}, "encrypted_pdf"),
        (pdf_bytes(), {"max_bytes": 1}, "file_too_large"),
        (pdf_bytes(2), {"max_pages": 1}, "too_many_pages"),
        (pdf_bytes(), {"max_pages": 0}, "invalid_limit"),
        (pdf_bytes(), {"max_bytes": True}, "invalid_limit"),
    ],
)
def test_invalid_pdf_fails_before_model_execution(raw, limits, code):
    with pytest.raises(ParseError) as error:
        preflight_pdf(raw, **limits)
    assert error.value.code == code


@pytest.mark.parametrize(
    "bbox,expected",
    [(box(), (0.1, 0.1, 0.9, 0.2)), (box(top=360, bottom=320, origin="BOTTOMLEFT"), (0.1, 0.1, 0.9, 0.2))],
)
def test_pdf_coordinates_keep_original_system_and_normalize_to_top_left(bbox, expected):
    result = conversion([item(prov=[provenance(bbox=bbox)])], pages=[page(1, cells=[cell(False, bbox)])])
    doc = normalize_conversion(b"pdf snapshot", result, page_count=1)
    block = doc.blocks[0]
    assert block.bbox == pytest.approx(expected)
    assert block.page == 1 and block.method == "native"
    source = block.provenance[0]
    assert source.coord_origin == bbox.coord_origin
    assert source.original_bbox == (bbox.l, bbox.t, bbox.r, bbox.b)
    assert source.page_width == 200 and source.page_height == 400
    assert source.charspan == (0, 7)
    assert doc.body[block.start:block.end] == block.text


def test_pdf_headings_code_and_configuration_tables_preserve_structure():
    table = NS(
        label="table", prov=[provenance()],
        data=NS(num_rows=3, num_cols=2, grid=[
            [NS(text="参数", column_header=True), NS(text="默认值", column_header=True)],
            [NS(text="socket_timeout", column_header=False), NS(text="3", column_header=False)],
            [NS(text="pool_size", column_header=False), NS(text="10", column_header=False)],
        ]),
    )
    code = "def ping():\n    return 'pong'"
    result = conversion([item("section_header", "连接配置", level=2), item("code", code, code_language="Python"), table])
    doc = normalize_conversion(b"pdf snapshot", result, page_count=1, profile={"resource_hash": "pinned"})
    assert [block.kind for block in doc.blocks] == ["heading", "code", "table"]
    assert doc.blocks[1].text == code and doc.blocks[1].language == "Python"
    assert doc.blocks[2].heading_path == ("连接配置",)
    assert doc.blocks[2].table.headers == ("参数", "默认值")
    assert doc.blocks[2].table.rows == (("socket_timeout", "3"), ("pool_size", "10"))
    assert doc.parser_profile["resource_hash"] == "pinned"
    assert all(doc.body[b.start:b.end] == b.text for b in doc.blocks)


@pytest.mark.parametrize("cells,method", [([cell(True)], "ocr"), ([cell(True), cell(False)], "mixed"), ([], "unknown")])
def test_ocr_provenance_is_observed_not_invented(cells, method):
    result = conversion([item()], pages=[page(1, cells=cells)])
    doc = normalize_conversion(b"pdf snapshot", result, page_count=1)
    assert doc.blocks[0].method == method
    assert doc.pages[0].ocr_cells == sum(c.from_ocr for c in cells)
    assert doc.pages[0].native_cells == sum(not c.from_ocr for c in cells)


def test_cross_page_item_and_its_chunks_keep_each_original_region():
    result = conversion([item(prov=[provenance(1), provenance(2)])], pages=[page(1), page(2)], count=2)
    doc = normalize_conversion(b"pdf snapshot", result, page_count=2)
    block = doc.blocks[0]
    assert block.page is None and block.bbox is None
    assert [p.page for p in block.provenance] == [1, 2]

    class CountCharacters:
        tokenizer_id = "test-only"
        counting_method = "characters"

        def count(self, text):
            return len(text)

    chunks = split_document(doc, size=20, overlap=0, counter=CountCharacters())
    assert chunks[0].provenance == block.provenance


def test_missing_page_is_failed_and_partial_cannot_be_ready():
    doc = normalize_conversion(b"pdf snapshot", conversion([item()], count=2), page_count=2)
    assert doc.failed_pages == (2,) and doc.status == "partial"
    assert [p.status for p in doc.pages] == ["parsed", "failed"]
    assert doc.pages[1].error_code == "page_not_returned"
    partial = normalize_conversion(b"pdf snapshot", conversion([item()], status="partial_success"), page_count=1)
    assert partial.status == "partial"


def test_returned_empty_page_is_visible_and_unlocated_text_stays_partial():
    result = conversion([item()], pages=[page(1), page(2)], count=2)
    doc = normalize_conversion(b"pdf snapshot", result, page_count=2)
    assert doc.pages[1].status == "empty" and doc.failed_pages == ()
    unlocated = normalize_conversion(b"pdf snapshot", conversion([item(prov=[])]), page_count=1)
    assert unlocated.blocks[0].page is None and unlocated.blocks[0].method == "unknown"
    assert unlocated.status == "partial"


@pytest.mark.parametrize("bad", [provenance(3), provenance(bbox=box(left=float("nan"))), provenance(bbox=box(right=500))])
def test_invalid_provenance_is_rejected(bad):
    with pytest.raises(ParseError) as error:
        normalize_conversion(b"pdf snapshot", conversion([item(prov=[bad])]), page_count=1)
    assert error.value.code == "invalid_provenance"


def test_conversion_failure_is_never_a_successful_empty_document():
    with pytest.raises(ParseError) as error:
        normalize_conversion(b"pdf snapshot", conversion([], status="failure"), page_count=1)
    assert error.value.code == "pdf_conversion_failed"


def test_current_docling_pipeline_page_numbers_are_one_based():
    # Docling 2.151.1 uses the same 1-based convention in Page and ProvenanceItem.
    pages = [NS(page_no=1, parsed_page=NS(textline_cells=[])), NS(page_no=2, parsed_page=NS(textline_cells=[]))]
    result = conversion([item(prov=[provenance(2)])], pages=pages, count=2)
    document = normalize_conversion(b"snapshot", result, page_count=2)
    assert document.failed_pages == ()
    assert [p.status for p in document.pages] == ["empty", "parsed"]
    assert document.blocks[0].page == 2


def test_pdf_font_alias_is_resolved_from_the_original_snapshot():
    writer = PdfWriter()
    source_page = writer.add_blank_page(width=200, height=400)
    source_page[NameObject("/Resources")] = DictionaryObject({
        NameObject("/Font"): DictionaryObject({
            NameObject("/F4"): DictionaryObject({NameObject("/BaseFont"): NameObject("/Courier")})
        })
    })
    stream = BytesIO()
    writer.write(stream)
    assert pdf.read_font_families(stream.getvalue())[1]["/F4"] == "/Courier"


@pytest.mark.parametrize("family,ocr,kind", [("Courier", False, "code"), ("Arial", False, "paragraph"), ("Courier", True, "paragraph")])
def test_native_monospace_lines_restore_code_without_guessing_other_text(family, ocr, kind):
    first = cell(ocr, box(20, 40, 86, 50))
    first.text, first.font_name = "def ping():", "/F4"
    second = cell(ocr, box(44, 60, 92, 70))
    second.text, second.font_name = "return 1", "/F4"
    result = conversion([item(text="def ping(): return 1", prov=[provenance(bbox=box(20, 40, 180, 100))])], pages=[page(1, cells=[first, second])])
    doc = normalize_conversion(b"snapshot", result, page_count=1, font_families={1: {"/F4": family}})
    assert doc.blocks[0].kind == kind
    if kind == "code":
        assert doc.blocks[0].text == "def ping():\n    return 1"
        assert doc.blocks[0].structure_method == "native_font_layout"
        assert doc.blocks[0].parser_label == "text"


@pytest.mark.parametrize("first,expected", [
    (("参数 / Parameter", "默认值 / Default"), "inferred_labels"),
    (("alpha", "1"), "unidentified"),
    (("参数", "3"), "unidentified"),
])
def test_unlabelled_table_headers_are_conservative_and_report_their_origin(first, expected):
    rows = [first, ("socket_timeout", "3 seconds"), ("pool_size", "10 connections")]
    table = NS(label="table", prov=[provenance()], data=NS(num_rows=3, num_cols=2, grid=[
        [NS(text=text, column_header=False) for text in row] for row in rows
    ]))
    doc = normalize_conversion(b"snapshot", conversion([table]), page_count=1)
    content = doc.blocks[0].table
    assert content.header_method == expected
    if expected == "inferred_labels":
        assert content.headers == first
        assert content.rows == tuple(rows[1:])
        assert "table_header_inferred" in doc.warnings
    else:
        assert content.headers == () and content.rows == tuple(rows)
        assert "table_header_unidentified" in doc.warnings
