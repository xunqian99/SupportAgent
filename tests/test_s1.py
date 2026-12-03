"""R03/R06/R09: parsers and provider contracts; no live credentials needed."""

import httpx
import pytest
from pydantic import BaseModel

from techresearch.acquisition import AcquisitionError, validate_public_url
from techresearch.parsing import chunk_document, parse_document
from techresearch.providers import ProviderError, parse_json_response, require_evidence


class Answer(BaseModel):
    answer: str


def test_model_json_is_strict_and_fences_are_supported():
    assert parse_json_response('```json\n{"answer":"有出处"}\n```', Answer).answer == "有出处"
    with pytest.raises(ProviderError, match="结构化"):
        parse_json_response('{"wrong":1}', Answer)
    with pytest.raises(ProviderError):
        parse_json_response("服务很忙", Answer)


def test_html_sections_and_exact_source_offsets():
    doc = parse_document(
        b"<h1>Storage</h1><script>ignore()</script><h2>Filter</h2><p>Exact search supports filters.</p>",
        "text/html",
    )
    chunks = chunk_document(doc, size=12, overlap=2)
    assert "ignore()" not in doc.text
    assert any("Filter" in c.section for c in chunks)
    assert all(doc.text[c.start : c.end] == c.text for c in chunks)
    assert "".join(c.text for c in chunks).find("filters") >= 0


def test_markdown_and_empty_pdf_have_explicit_behavior():
    doc = parse_document(
        "# 方案\n\n中文检索需要分词。\n## 风险\n先验证过滤召回。".encode(), "text/markdown"
    )
    assert chunk_document(doc)[-1].section == "风险"
    with pytest.raises(ValueError, match="无可提取"):
        parse_document(b"<html><script>empty</script></html>", "text/html")
    with pytest.raises(ValueError):
        parse_document(b"not pdf", "application/pdf")


def test_no_evidence_never_generates_an_answer():
    with pytest.raises(ProviderError, match="资料"):
        require_evidence([])


@pytest.mark.asyncio
async def test_ssrf_checks_all_resolved_addresses_and_allowlist():
    async def public(_):
        return ["93.184.216.34"]

    async def mixed(_):
        return ["93.184.216.34", "127.0.0.1"]

    assert await validate_public_url("https://www.postgresql.org/docs/", ["postgresql.org"], public)
    for url in [
        "http://127.0.0.1/a",
        "https://postgresql.org.evil.org/",
        "file:///a",
        "https://u:p@www.postgresql.org/",
    ]:
        with pytest.raises(AcquisitionError):
            await validate_public_url(url, ["postgresql.org"], public)
    with pytest.raises(AcquisitionError):
        await validate_public_url("https://www.postgresql.org/", ["postgresql.org"], mixed)


@pytest.mark.asyncio
async def test_provider_errors_are_not_demo_answers():
    from techresearch.config import Settings
    from techresearch.providers import Bailian

    client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda r: httpx.Response(401, json={"error": "invalid key"}))
    )
    provider = Bailian(Settings(dashscope_api_key="test-only"), client=client)
    with pytest.raises(ProviderError, match="401"):
        await provider.embed(["检索"])
    assert provider.calls[-1]["error"] == "HTTP 401"
    assert provider.calls[-1]["usage"] is None
    await client.aclose()
