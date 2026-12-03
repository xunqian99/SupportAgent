"""Internal, isolated PDF converter. Public entry points use support.pdf.parse_pdf."""

import argparse
import hashlib
import json
from io import BytesIO
from pathlib import Path

from .parsers import ParseError
from .pdf import normalize_conversion, preflight_pdf, read_font_families
from .pdf_resources import LAYOUT_REVISION, validate_pdf_resources


def convert(args):
    raw = args.input.read_bytes()
    metadata = preflight_pdf(raw, max_bytes=args.max_bytes, max_pages=args.max_pages)
    manifest = validate_pdf_resources(args.resources)
    # Import the optional inference stack only after validating input and local resources.
    from docling.datamodel.accelerator_options import AcceleratorDevice, AcceleratorOptions
    from docling.datamodel.base_models import DocumentStream, InputFormat
    from docling.datamodel.pipeline_options import (
        LayoutObjectDetectionOptions,
        PdfPipelineOptions,
        RapidOcrOptions,
        TableFormerMode,
        TableStructureOptions,
    )
    from docling.document_converter import DocumentConverter, PdfFormatOption

    layout = LayoutObjectDetectionOptions()
    layout.model_spec = layout.model_spec.model_copy(update={"revision": LAYOUT_REVISION})
    options = PdfPipelineOptions(
        artifacts_path=args.resources,
        document_timeout=args.timeout_seconds,
        enable_remote_services=False,
        generate_page_images=False,
        generate_parsed_pages=True,
        do_ocr=True,
        do_table_structure=True,
        ocr_options=RapidOcrOptions(backend="onnxruntime", lang=["iso:zh"], model_size="small"),
        table_structure_options=TableStructureOptions(mode=TableFormerMode.FAST),
        layout_options=layout,
        accelerator_options=AcceleratorOptions(device=AcceleratorDevice.CPU, num_threads=2),
    )
    converter = DocumentConverter(
        allowed_formats=[InputFormat.PDF],
        format_options={InputFormat.PDF: PdfFormatOption(pipeline_options=options)},
    )
    result = converter.convert(
        DocumentStream(name="input.pdf", stream=BytesIO(raw)), raises_on_error=False,
        max_num_pages=args.max_pages, max_file_size=args.max_bytes,
    )
    document = normalize_conversion(raw, result, page_count=metadata.page_count, font_families=read_font_families(raw), profile={
        "versions": manifest["versions"],
        "resource_manifest_sha256": hashlib.sha256(json.dumps(manifest, sort_keys=True).encode()).hexdigest(),
        "layout_revision": manifest["layout_revision"], "table_revision": manifest["table_revision"],
        "table_mode": manifest["table_mode"], "ocr_engine": "rapidocr-onnxruntime",
        "ocr_version": manifest["ocr_version"], "ocr_language": manifest["ocr_language"],
        "ocr_model_size": "small", "ocr_scale": 3.0, "device": "cpu",
        "native_code_restoration": "font-layout-v1",
    })
    args.output.write_text(document.model_dump_json(), encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--resources", type=Path, required=True)
    parser.add_argument("--max-pages", type=int, required=True)
    parser.add_argument("--max-bytes", type=int, required=True)
    parser.add_argument("--timeout-seconds", type=float, required=True)
    args = parser.parse_args()
    try:
        convert(args)
    except Exception as exc:
        # Never expose input text, local paths or a model traceback through the public API.
        if isinstance(exc, ParseError):
            code, message = exc.code, str(exc)
        elif isinstance(exc, (ImportError, FileNotFoundError)):
            code, message = "parser_not_configured", "PDF 解析依赖或模型资源未准备"
        else:
            code, message = "pdf_conversion_failed", "PDF 解析失败，请检查文件或解析器配置"
        args.output.write_text(json.dumps({"error": {"code": code, "message": message}}, ensure_ascii=False), encoding="utf-8")
        raise SystemExit(2) from exc


if __name__ == "__main__":
    main()
