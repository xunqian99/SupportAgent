"""TC-S1-03/05: resource publication contract; tiny files are test-only weights."""

import json

import httpx
import pytest

from techresearch.support import pdf_resources
from techresearch.support.parsers import ParseError


def prepare_fixture(tmp_path):
    with httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(200, content=b"test-only"))) as client:
        return pdf_resources.prepare_pdf_resources(tmp_path, client=client)


def test_pdf_resources_are_complete_versioned_and_reused_offline(tmp_path):
    calls = []

    def download(request):
        calls.append(str(request.url))
        return httpx.Response(200, content=b"test-only")

    with httpx.Client(transport=httpx.MockTransport(download)) as client:
        first = pdf_resources.prepare_pdf_resources(tmp_path, client=client)
        second = pdf_resources.prepare_pdf_resources(tmp_path, client=client)
    assert len(calls) == len(pdf_resources.RESOURCE_FILES)
    assert first == second == pdf_resources.validate_pdf_resources(tmp_path)
    assert first["layout_revision"] == pdf_resources.LAYOUT_REVISION
    assert first["table_revision"] == pdf_resources.TABLE_REVISION
    assert first["ocr_language"] == "iso:zh"
    assert set(first["files"]) == set(pdf_resources.RESOURCE_FILES)
    assert all(len(entry["sha256"]) == 64 for entry in first["files"].values())


@pytest.mark.parametrize("broken", ["missing", "content", "identity", "traversal"])
def test_invalid_pdf_resources_are_not_ready(tmp_path, broken):
    prepare_fixture(tmp_path)
    manifest_path = tmp_path / "manifest.json"
    manifest = json.loads(manifest_path.read_text())
    relative = next(iter(pdf_resources.RESOURCE_FILES))
    if broken == "missing":
        (tmp_path / relative).unlink()
    elif broken == "content":
        (tmp_path / relative).write_bytes(b"corrupted")
    elif broken == "identity":
        manifest["layout_revision"] = "main"
        manifest_path.write_text(json.dumps(manifest))
    else:
        manifest["files"]["../outside"] = manifest["files"].pop(relative)
        manifest_path.write_text(json.dumps(manifest))
    with pytest.raises(ParseError) as error:
        pdf_resources.validate_pdf_resources(tmp_path)
    assert error.value.code == "parser_not_configured"


@pytest.mark.parametrize("problem", ["server_error", "timeout", "oversized"])
def test_failed_preparation_does_not_publish_resource_manifest(tmp_path, problem):
    def respond(request):
        if problem == "timeout":
            raise httpx.ReadTimeout("test-only", request=request)
        return httpx.Response(503 if problem == "server_error" else 200, content=b"x" * 100)

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        with pytest.raises(ParseError) as error:
            pdf_resources.prepare_pdf_resources(tmp_path, client=client, max_bytes=10)
    assert error.value.code == "parser_not_configured"
    assert not (tmp_path / "manifest.json").exists()


def test_missing_manifest_never_triggers_implicit_network(tmp_path):
    with pytest.raises(ParseError) as error:
        pdf_resources.validate_pdf_resources(tmp_path)
    assert error.value.code == "parser_not_configured"
