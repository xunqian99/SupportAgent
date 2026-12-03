"""Create clearly self-made parser fixtures; these are not lab manuals or gold labels."""

import argparse
import hashlib
import json
from importlib.metadata import version
from pathlib import Path

import pypdfium2 as pdfium
from reportlab.lib.pagesizes import A4
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas


def build(output: Path, font: Path):
    if not font.is_file():
        raise ValueError("请用 --font 指定包含中文字符的 TrueType 字体")
    output.mkdir(parents=True, exist_ok=True)
    pdfmetrics.registerFont(TTFont("FixtureCJK", str(font)))
    width, height = A4
    native = output / "native-reference.pdf"
    canvas = Canvas(str(native), pagesize=A4, invariant=True, pageCompression=1)
    canvas.setTitle("Self-made parser fixture - not production documentation")
    canvas.setFont("FixtureCJK", 20)
    canvas.drawString(48, height - 58, "连接配置 / Connection settings")
    canvas.setFont("FixtureCJK", 12)
    for line, text in enumerate([
        "自建解析样本，仅用于检查文字、表格和来源定位。",
        "Connection timeout controls how long a client waits.",
        "Check the configured endpoint before changing pool limits.",
    ]):
        canvas.drawString(48, height - 98 - line * 24, text)
    top, row_height, columns = height - 205, 34, [48, 280, width - 48]
    rows = [("参数 / Parameter", "默认值 / Default"), ("socket_timeout", "3 seconds"), ("pool_size", "10 connections")]
    for row_index, row in enumerate(rows):
        bottom = top - (row_index + 1) * row_height
        canvas.setFillColorRGB(0.92, 0.94, 0.96) if row_index == 0 else canvas.setFillColorRGB(1, 1, 1)
        canvas.rect(columns[0], bottom, columns[-1] - columns[0], row_height, fill=1, stroke=0)
        canvas.setFillColorRGB(0, 0, 0)
        for column_index, text in enumerate(row):
            canvas.drawString(columns[column_index] + 10, bottom + 11, text)
    canvas.setLineWidth(0.5)
    for row_index in range(len(rows) + 1):
        y = top - row_index * row_height
        canvas.line(columns[0], y, columns[-1], y)
    for x in columns:
        canvas.line(x, top, x, top - len(rows) * row_height)
    canvas.setFont("FixtureCJK", 10)
    canvas.drawString(48, 45, "Self-made fixture / Page 1")
    canvas.showPage()
    canvas.setFont("FixtureCJK", 20)
    canvas.drawString(48, height - 58, "Two-column checklist")
    for x, title, lines in [
        (48, "Queue checks", ["1. Inspect the queue depth.", "2. Check worker responses.", "3. Record the observation time."]),
        (316, "Database checks", ["4. Check the connection status.", "5. Inspect recent write errors.", "6. Compare configured timeouts."]),
    ]:
        canvas.setFont("Helvetica-Bold", 14)
        canvas.drawString(x, height - 112, title)
        canvas.setFont("Helvetica", 10)
        for line, text in enumerate(lines):
            canvas.drawString(x, height - 145 - line * 22, text)
    canvas.showPage()
    canvas.setFont("FixtureCJK", 20)
    canvas.drawString(48, height - 58, "Python configuration example")
    canvas.setFont("Courier", 13)
    for line, text in enumerate([
        "def connection_options():", "    return {", '        "socket_timeout": 3,',
        '        "max_connections": 10,', "    }",
    ]):
        canvas.drawString(48, height - 110 - line * 24, text)
    for page_number in range(4, 21):
        canvas.showPage()
        canvas.setFont("FixtureCJK", 20)
        canvas.drawString(48, height - 58, f"Configuration reference page {page_number}")
        canvas.setFont("FixtureCJK", 11)
        canvas.drawString(48, height - 92, f"Self-made page {page_number}: a distinct parser layout and configuration example.")
        canvas.drawString(48, height - 116, f"The queue_timeout_{page_number} setting is documented for this sample page.")
        canvas.setFont("Courier", 11)
        canvas.drawString(48, height - 158, "def inspect_configuration():")
        canvas.drawString(72, height - 180, f"    return 'page-{page_number}-observation'")
        top, row_height, columns = height - 238, 30, [48, 290, width - 48]
        rows = [("parameter", "default"), (f"queue_timeout_{page_number}", f"{page_number} seconds"), (f"worker_limit_{page_number}", str(page_number + 2))]
        for row_index, row in enumerate(rows):
            bottom = top - (row_index + 1) * row_height
            canvas.setFillColorRGB(0.92, 0.94, 0.96) if row_index == 0 else canvas.setFillColorRGB(1, 1, 1)
            canvas.rect(columns[0], bottom, columns[-1] - columns[0], row_height, fill=1, stroke=0)
            canvas.setFillColorRGB(0, 0, 0)
            for column_index, value in enumerate(row):
                canvas.drawString(columns[column_index] + 10, bottom + 10, value)
        canvas.setLineWidth(0.5)
        for row_index in range(len(rows) + 1):
            y = top - row_index * row_height
            canvas.line(columns[0], y, columns[-1], y)
        for x in columns:
            canvas.line(x, top, x, top - len(rows) * row_height)
    canvas.save()
    rendered = pdfium.PdfDocument(str(native))
    bitmap = rendered[0].render(scale=2)
    image = bitmap.to_pil()
    scanned = output / "scanned-reference.pdf"
    scan_canvas = Canvas(str(scanned), pagesize=A4, invariant=True, pageCompression=1)
    scan_canvas.setTitle("Self-made raster-only variant of native-reference page 1")
    scan_canvas.drawImage(ImageReader(image), 0, 0, width=width, height=height)
    scan_canvas.save()
    image.close()
    bitmap.close()
    rendered.close()
    manifest = {
        "origin": "self-made-parser-fixture", "not_enterprise_data": True,
        "family": "parser-connection-reference", "split": "development-fixture-not-reviewed-gold",
        "generator": "scripts/build_support_pdf_fixtures.py", "reportlab_version": version("reportlab"),
        "font_sha256": hashlib.sha256(font.read_bytes()).hexdigest(),
        "files": [
            {"path": native.name, "pages": 20, "sha256": hashlib.sha256(native.read_bytes()).hexdigest(), "variant": "native-text-multicolumn-table-code-20-distinct-pages"},
            {"path": scanned.name, "pages": 1, "sha256": hashlib.sha256(scanned.read_bytes()).hexdigest(), "variant": "raster-only-native-page-1"},
        ],
        "expected_terms": ["socket_timeout", "pool_size", "3 seconds", "10 connections"],
        "quality_status": "unreviewed_fixture_expectations_not_human_evaluation",
    }
    (output / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(manifest, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("data/support-agent/parser-fixtures"))
    parser.add_argument("--font", type=Path, default=Path("C:/Windows/Fonts/simhei.ttf"))
    arguments = parser.parse_args()
    build(arguments.output, arguments.font)
