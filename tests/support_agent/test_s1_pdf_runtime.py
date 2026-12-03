"""TC-S1-03/05: subprocess boundary and failure propagation, without model inference."""

import hashlib
import json
from pathlib import Path
from subprocess import CompletedProcess, TimeoutExpired

import pytest

from techresearch.support import pdf
from techresearch.support.parsers import ParseError, parse_text

from .test_s1_pdf import pdf_bytes


@pytest.fixture
def prepared(monkeypatch, tmp_path):
    monkeypatch.setattr(pdf, "validate_pdf_resources", lambda _: {"profile_version": 1})
    return tmp_path


def test_pdf_worker_result_preserves_snapshot_and_source_ranges(prepared, monkeypatch):
    raw = pdf_bytes()
    document = parse_text(b"worker result", "text/plain").model_copy(update={
        "raw_hash": hashlib.sha256(raw).hexdigest(), "page_count": 1,
    })
    temporary_paths = []

    def run(args, **kwargs):
        assert kwargs["timeout"] > 0 and kwargs.get("shell", False) is False
        output = Path(args[args.index("--output") + 1])
        temporary_paths.append(output.parent)
        output.write_text(document.model_dump_json(), encoding="utf-8")
        return CompletedProcess(args, 0)

    monkeypatch.setattr(pdf, "_run_worker", run)
    parsed = pdf.parse_pdf(raw, resource_dir=prepared)
    assert parsed.body == document.body and parsed.raw_hash == document.raw_hash
    assert all(not path.exists() for path in temporary_paths)


def test_pdf_timeout_is_explicit_and_temporary_files_are_cleaned(prepared, monkeypatch):
    temporary_paths = []

    def run(args, **kwargs):
        temporary_paths.append(Path(args[args.index("--input") + 1]).parent)
        raise TimeoutExpired(args, kwargs["timeout"])

    monkeypatch.setattr(pdf, "_run_worker", run)
    with pytest.raises(ParseError) as error:
        pdf.parse_pdf(pdf_bytes(), resource_dir=prepared, timeout_seconds=0.5)
    assert error.value.code == "parse_timeout"
    assert temporary_paths and all(not path.exists() for path in temporary_paths)


@pytest.mark.parametrize("broken", ["missing", "json", "snapshot", "failed"])
def test_invalid_worker_result_cannot_publish_success(prepared, monkeypatch, broken):
    def run(args, **kwargs):
        output = Path(args[args.index("--output") + 1])
        if broken == "json":
            output.write_text("not json")
        elif broken == "snapshot":
            output.write_text(parse_text(b"wrong snapshot", "text/plain").model_dump_json())
        elif broken == "failed":
            output.write_text(json.dumps({"error": {"code": "pdf_conversion_failed", "message": "转换失败"}}), encoding="utf-8")
        return CompletedProcess(args, 1 if broken == "failed" else 0)

    monkeypatch.setattr(pdf, "_run_worker", run)
    with pytest.raises(ParseError) as error:
        pdf.parse_pdf(pdf_bytes(), resource_dir=prepared)
    assert error.value.code == ("pdf_conversion_failed" if broken == "failed" else "invalid_parser_response")


def test_missing_pdf_resources_fails_without_starting_inference(tmp_path, monkeypatch):
    def unavailable(_):
        raise ParseError("parser_not_configured", "资源未准备")

    monkeypatch.setattr(pdf, "validate_pdf_resources", unavailable)
    with pytest.raises(ParseError) as error:
        pdf.parse_pdf(pdf_bytes(), resource_dir=tmp_path)
    assert error.value.code == "parser_not_configured"


@pytest.mark.parametrize("code", ["invalid_table_structure", "invalid_provenance", "parser_not_configured"])
def test_known_parser_failure_retains_actionable_code(prepared, monkeypatch, code):
    def run(args, **kwargs):
        output = Path(args[args.index("--output") + 1])
        output.write_text(json.dumps({"error": {"code": code, "message": "解析失败"}}), encoding="utf-8")
        return CompletedProcess(args, 2)

    monkeypatch.setattr(pdf, "_run_worker", run)
    with pytest.raises(ParseError) as error:
        pdf.parse_pdf(pdf_bytes(), resource_dir=prepared)
    assert error.value.code == code


@pytest.mark.parametrize("timeout", [0, -1, True, float("nan"), 1201])
def test_invalid_pdf_timeout_is_rejected(prepared, timeout):
    with pytest.raises(ParseError) as error:
        pdf.parse_pdf(pdf_bytes(), resource_dir=prepared, timeout_seconds=timeout)
    assert error.value.code == "invalid_limit"
