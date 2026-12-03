"""L4d supplier contract tests; real HTTP is exercised separately."""

from __future__ import annotations

import json
from hashlib import sha256

import httpx
import pytest

from techresearch.config import Settings
from techresearch.providers import Bailian, ProviderError

DIMENSIONS = 1024


def _provider(payload=None, *, raw=None):
    client = httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda request: httpx.Response(
                200,
                content=raw if raw is not None else json.dumps(payload).encode("utf-8"),
                headers={"content-type": "application/json"},
            )
        ),
    )
    provider = Bailian(
        Settings(
            _env_file=None,
            dashscope_api_key="fixture-only",
            model_base_url="https://fixture.invalid/v1",
        ),
        client=client,
    )
    return provider, client


def _embedding_payload(rows):
    return {
        "data": [
            {
                "index": index,
                "embedding": [float(index + 1) if type(index) is int else 1.0] * DIMENSIONS,
            }
            for index in rows
        ],
        "usage": {"total_tokens": len(rows)},
    }


@pytest.mark.asyncio
async def test_embedding_accepts_only_a_per_batch_permutation_and_restores_order():
    provider, client = _provider(_embedding_payload([1, 0]))
    try:
        vectors = await provider.embed(["first", "second"])
    finally:
        await client.aclose()
    assert vectors[0][0] == 1.0 and vectors[1][0] == 2.0


@pytest.mark.asyncio
@pytest.mark.parametrize("indices", [[0, 0], [0, 2], [-1, 1], [True, 1], [0.0, 1], ["0", 1]])
async def test_embedding_rejects_invalid_index_identity(indices):
    provider, client = _provider(_embedding_payload(indices))
    try:
        with pytest.raises(ProviderError, match="Embedding"):
            await provider.embed(["first", "second"])
    finally:
        await client.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("value", [True, "0.1", float("nan"), float("inf"), -float("inf")])
async def test_embedding_rejects_non_finite_or_non_numeric_vector_values(value):
    payload = _embedding_payload([0])
    payload["data"][0]["embedding"] = [value] + [0.0] * (DIMENSIONS - 1)
    raw = None
    if isinstance(value, float) and (value != value or value in {float("inf"), -float("inf")}):
        raw = json.dumps(payload, allow_nan=True).encode("utf-8")
        provider, client = _provider(raw=raw)
    else:
        provider, client = _provider(payload)
    try:
        with pytest.raises(ProviderError, match="Embedding"):
            await provider.embed(["first"])
    finally:
        await client.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("payload", [[], None])
async def test_embedding_success_response_must_be_an_object(payload):
    provider, client = _provider(payload)
    try:
        with pytest.raises(ProviderError, match="响应"):
            await provider.embed(["first"])
    finally:
        await client.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "rows",
    [
        [{"index": True, "relevance_score": 0.5}],
        [{"index": 0.0, "relevance_score": 0.5}],
        [{"index": 0, "relevance_score": True}],
        [{"index": 0, "relevance_score": "0.5"}],
        [{"index": 0, "relevance_score": float("nan")}],
        [{"index": 0, "relevance_score": 1.1}],
    ],
)
async def test_rerank_rejects_invalid_index_or_score(rows):
    provider, client = _provider({"output": {"results": rows}})
    try:
        with pytest.raises(ProviderError, match="Rerank"):
            await provider.rerank("query", ["document"])
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_rerank_allows_a_valid_top_n_prefix_in_provider_order():
    provider, client = _provider({
        "output": {"results": [
            {"index": 1, "relevance_score": 0.9},
            {"index": 0, "relevance_score": 0.2},
        ]},
    })
    try:
        assert await provider.rerank("query", ["first", "second", "third"]) == [(1, 0.9), (0, 0.2)]
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_embedding_maps_each_batch_from_zero_for_eleven_inputs():
    calls = []

    def transport(request):
        payload = json.loads(request.read())
        calls.append(payload["input"])
        count = len(payload["input"])
        return httpx.Response(200, json={"data": [
            {"index": index, "embedding": [float(payload["input"][index])] * DIMENSIONS}
            for index in reversed(range(count))
        ]})

    client = httpx.AsyncClient(transport=httpx.MockTransport(transport))
    provider = Bailian(
        Settings(_env_file=None, dashscope_api_key="fixture-only", model_base_url="https://fixture.invalid/v1"),
        client=client,
    )
    try:
        vectors = await provider.embed([str(index) for index in range(11)])
    finally:
        await client.aclose()
    assert [len(batch) for batch in calls] == [10, 1]
    assert vectors == [[float(index)] * DIMENSIONS for index in range(11)]


@pytest.mark.parametrize("kind", ["embedding", "rerank"])
async def test_extremely_large_json_integer_is_a_safe_provider_error(kind):
    if kind == "embedding":
        payload = _embedding_payload([0])
        payload["data"][0]["embedding"][0] = 10**400
    else:
        payload = {"output": {"results": [{"index": 0, "relevance_score": 10**400}]}}
    provider, client = _provider(payload)
    try:
        with pytest.raises(ProviderError):
            if kind == "embedding":
                await provider.embed(["document"])
            else:
                await provider.rerank("query", ["document"])
    finally:
        await client.aclose()


async def test_rerank_rejects_results_exceeding_requested_top_n():
    provider, client = _provider({"output": {"results": [
        {"index": index, "relevance_score": 0.5} for index in range(31)
    ]}})
    try:
        with pytest.raises(ProviderError):
            await provider.rerank("query", ["document"] * 31)
    finally:
        await client.aclose()


async def test_rerank_rejects_bool_index_even_when_its_integer_value_is_in_range():
    provider, client = _provider({"output": {"results": [
        {"index": True, "relevance_score": 0.5},
    ]}})
    try:
        with pytest.raises(ProviderError, match="Rerank"):
            await provider.rerank("query", ["first", "second"])
    finally:
        await client.aclose()


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"data": None},
        {"data": {"index": 0, "embedding": [0.1] * DIMENSIONS}},
        {"data": [None]},
        {"data": [{"embedding": [0.1] * DIMENSIONS}]},
        {"data": [{"index": 0}]},
    ],
)
async def test_embedding_rejects_malformed_containers_and_missing_fields(payload):
    provider, client = _provider(payload)
    try:
        with pytest.raises(ProviderError, match="Embedding"):
            await provider.embed(["first"])
    finally:
        await client.aclose()


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"output": None},
        {"output": {"results": {"index": 0, "relevance_score": 0.5}}},
        {"output": {"results": [None]}},
        {"output": {"results": [{"index": 0}]}},
    ],
)
async def test_rerank_rejects_malformed_containers_and_missing_fields(payload):
    provider, client = _provider(payload)
    try:
        with pytest.raises(ProviderError, match="Rerank"):
            await provider.rerank("query", ["first"])
    finally:
        await client.aclose()


def test_embedding_profile_uses_actual_configuration_and_returns_no_secrets():
    config = Settings(
        _env_file=None,
        dashscope_api_key="fixture-profile-credential",
        embedding_model="fixture-custom-embedding-model",
        model_base_url="https://fixture.invalid/v1",
    )
    provider = Bailian(config)
    expected = {
        "model": "fixture-custom-embedding-model",
        "dimensions": DIMENSIONS,
        "profile_version": "bailian-v1",
    }
    assert provider.embedding_profile == expected
    changed = provider.embedding_profile
    changed["model"] = "mutated-outside-provider"
    assert provider.embedding_profile == expected
    assert "fixture-profile-credential" not in json.dumps(provider.embedding_profile)
    assert "https://fixture.invalid" not in json.dumps(provider.embedding_profile)


@pytest.mark.parametrize("kind", ["embedding", "rerank"])
async def test_call_audit_marks_success_and_retains_only_safe_usage_counters(kind):
    usage = {
        "prompt_tokens": 2,
        "total_tokens": 3,
        "completion_tokens": 0,
        "input_tokens": True,
        "output_tokens": -1,
        "authorization": "fixture-response-credential",
        "details": {"prompt": "fixture-response-private-text"},
    }
    payload = _embedding_payload([0]) if kind == "embedding" else {
        "output": {"results": [{"index": 0, "relevance_score": 0.5}]},
    }
    payload["usage"] = usage
    provider, client = _provider(payload)
    try:
        if kind == "embedding":
            await provider.embed(["fixture-private-input"])
        else:
            await provider.rerank("fixture-private-query", ["fixture-private-input"])
    finally:
        await client.aclose()
    assert len(provider.calls) == 1
    record = provider.calls[0]
    assert record["response_valid"] is True
    assert record["usage"] == {"prompt_tokens": 2, "total_tokens": 3, "completion_tokens": 0}
    assert record["input_count"] == 1
    assert record["model"] == (provider.config.embedding_model if kind == "embedding" else provider.config.rerank_model)
    if kind == "embedding":
        assert record["dimensions"] == DIMENSIONS
    audit_json = json.dumps(record, ensure_ascii=False)
    for private in (
        "fixture-private-input", "fixture-private-query", "fixture-response-credential",
        "fixture-response-private-text", "fixture-only",
    ):
        assert private not in audit_json


@pytest.mark.parametrize("usage", [None, [], "unknown", {}, {"total_tokens": True}, {"total_tokens": -1}, {"total_tokens": "3"}])
async def test_call_audit_keeps_missing_or_invalid_usage_unknown(usage):
    payload = _embedding_payload([0])
    payload["usage"] = usage
    provider, client = _provider(payload)
    try:
        await provider.embed(["first"])
    finally:
        await client.aclose()
    assert provider.calls[0]["response_valid"] is True
    assert provider.calls[0]["usage"] is None


@pytest.mark.parametrize(
    ("kind", "payload"),
    [
        ("embedding", None),
        ("embedding", []),
        ("embedding", {"data": [{"index": 1, "embedding": [0.1] * DIMENSIONS}]}),
        ("rerank", {"output": {"results": [{"index": 0, "relevance_score": 1.5}]}}),
    ],
)
async def test_call_audit_does_not_treat_http_success_as_valid_business_response(kind, payload):
    provider, client = _provider(payload)
    try:
        with pytest.raises(ProviderError):
            if kind == "embedding":
                await provider.embed(["first"])
            else:
                await provider.rerank("query", ["first"])
    finally:
        await client.aclose()
    assert len(provider.calls) == 1
    assert provider.calls[0]["response_valid"] is False


async def test_call_audit_marks_http_failure_response_validation_unknown():
    client = httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(
        401, json={"message": "fixture-response-credential"},
    )))
    provider = Bailian(Settings(_env_file=None, dashscope_api_key="fixture-request-credential"), client=client)
    try:
        with pytest.raises(ProviderError) as caught:
            await provider.embed(["fixture-private-input"])
    finally:
        await client.aclose()
    assert len(provider.calls) == 1
    assert provider.calls[0]["response_valid"] is None
    assert provider.calls[0]["usage"] is None
    public_error_and_record = str(caught.value) + json.dumps(provider.calls)
    for private in ("fixture-request-credential", "fixture-response-credential", "fixture-private-input"):
        assert private not in public_error_and_record


async def test_embedding_batch_audit_records_input_identity_without_raw_text():
    inputs = ["fixture-private-doc-" + str(index) for index in range(11)]

    def transport(request):
        body = json.loads(request.read())
        return httpx.Response(200, json=_embedding_payload(list(range(len(body["input"])))))

    client = httpx.AsyncClient(transport=httpx.MockTransport(transport))
    provider = Bailian(Settings(_env_file=None, dashscope_api_key="fixture-only"), client=client)
    try:
        await provider.embed(inputs)
    finally:
        await client.aclose()
    assert len(provider.calls) == 2
    for record, batch in zip(provider.calls, [inputs[:10], inputs[10:]], strict=True):
        canonical = json.dumps(batch, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
        assert record["input_count"] == len(batch)
        assert record["dimensions"] == DIMENSIONS
        assert record["input_sha256"] == sha256(canonical.encode("utf-8")).hexdigest()
        assert record["response_valid"] is True
    assert all(text not in json.dumps(provider.calls) for text in inputs)
