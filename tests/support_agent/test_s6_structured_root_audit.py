"""Supplier root shape is observable without retaining rejected content."""

import json

import httpx
import pytest
from pydantic import BaseModel

from techresearch.config import Settings
from techresearch.providers import Bailian, StructuredResponseError


class SingleAction(BaseModel):
    kind: str


@pytest.mark.parametrize("content,expected,valid", [
    ('{"kind":"fixture"}', "object", True),
    ('```json\n{"kind":"fixture"}\n```', "object", True),
    ('[{"kind":"PRIVATE_REJECTED_VALUE"}]', "array", False),
    (json.dumps('{"kind":"PRIVATE_REJECTED_VALUE"}'), "string", False),
    ("7", "number", False),
    ("false", "boolean", False),
    ("null", "null", False),
    ("PRIVATE_REJECTED_INVALID_JSON", "invalid_json", False),
])
async def test_sdk_root_shape_is_a_bounded_audit_not_a_coercion(content, expected, valid):
    def respond(_):
        return httpx.Response(200, json={"id": "fixture-root-shape", "object": "chat.completion", "model": "qwen4-max",
            "choices": [{"index": 0, "message": {"role": "assistant", "content": content}, "finish_reason": "stop"}]})

    config = Settings(_env_file=None, dashscope_api_key="explicit-fixture-key", model_base_url="https://fixture.invalid/v1")
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        provider = Bailian(config, client=client)
        if valid:
            assert (await provider.generate("fixture system", "fixture input", SingleAction)).kind == "fixture"
        else:
            with pytest.raises(StructuredResponseError):
                await provider.generate("fixture system", "fixture input", SingleAction)
    assert provider.calls[-1].get("response_root_type") == expected
    assert provider.calls[-1]["response_valid"] is valid
    assert "PRIVATE_REJECTED" not in repr(provider.calls)
