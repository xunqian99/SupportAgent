"""L6b safe structured-output diagnosis before bounded graph correction.

Pydantic parsing is real. The SDK boundary below is a controlled ChatOpenAI
substitute, never a network/model/database request; root runs these checks.
"""

from __future__ import annotations

import asyncio
import json
from copy import deepcopy
from types import SimpleNamespace
from typing import Literal

import httpx
import pytest
from pydantic import BaseModel, ConfigDict, create_model, field_validator, model_validator
from pydantic_core import PydanticCustomError

from techresearch.config import Settings
from techresearch.providers import (
    Bailian,
    ProviderError,
    StructuredResponseError,
    parse_json_response,
)

PRIVATE_INPUT = "fixture-private-model-input-never-in-diagnostics"
PRIVATE_FIELD = "fixture-private-extra-field-token"
PRIVATE_CODE = "fixture-private-custom-error-type"
PRIVATE_BODY = "fixture-private-error-body"
FIXTURE_KEY = "fixture-provider-key-not-a-live-credential"
USAGE = {"input_tokens": 12, "output_tokens": 4, "total_tokens": 16}


class Reply(BaseModel):
    model_config = ConfigDict(extra="forbid")
    answer: str


class ActionReply(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["finish"]
    answer: str
    arguments: dict[str, int] | None = None


class CustomReply(BaseModel):
    answer: str

    @field_validator("answer")
    @classmethod
    def custom_failure(cls, value):
        raise PydanticCustomError(PRIVATE_CODE, PRIVATE_BODY + " {value}", {"value": value})


class RootFailureReply(BaseModel):
    answer: str

    @model_validator(mode="after")
    def fail_at_root(self):
        raise ValueError(PRIVATE_BODY)


def assert_safe(error, *, category):
    assert isinstance(error, StructuredResponseError) and isinstance(error, ProviderError)
    assert str(error) == "模型未返回符合规格的结构化结果"
    assert error.__cause__ is None and error.__context__ is None
    diagnostics = error.diagnostics
    assert set(diagnostics) == {"category", "errors"}
    assert diagnostics["category"] == category
    assert isinstance(diagnostics["errors"], list) and 0 < len(diagnostics["errors"]) <= 8
    assert len({json.dumps(row, sort_keys=True) for row in diagnostics["errors"]}) == len(diagnostics["errors"])
    assert all(set(row) == {"type", "path"} for row in diagnostics["errors"])
    serialized = json.dumps(diagnostics, ensure_ascii=False)
    for private in (PRIVATE_INPUT, PRIVATE_FIELD, PRIVATE_CODE, PRIVATE_BODY, FIXTURE_KEY):
        assert private not in serialized and private not in str(error)
    return diagnostics


@pytest.mark.parametrize("content", ['{"answer":"原样中文🚀"}', '```json\n{"answer":"原样中文🚀"}\n```'])
def test_valid_structured_response_preserves_existing_success_contract(content):
    assert parse_json_response(content, Reply).answer == "原样中文🚀"


@pytest.mark.parametrize("content,category", [("", "empty_response"), (" \n\t ", "empty_response"),
                                              ('{"answer":', "json_invalid"),
                                              (PRIVATE_INPUT, "json_invalid")])
def test_empty_or_invalid_json_gets_fixed_safe_diagnostics_without_raw_cause(content, category):
    with pytest.raises(StructuredResponseError) as caught:
        parse_json_response(content, Reply)
    assert assert_safe(caught.value, category=category)["errors"] == [{"type": category, "path": ["$"]}]


def test_schema_errors_retain_only_known_top_level_field_paths():
    content = json.dumps({"kind": "wrong-kind", "answer": {"private": PRIVATE_INPUT},
                          PRIVATE_FIELD: PRIVATE_INPUT})
    with pytest.raises(StructuredResponseError) as caught:
        parse_json_response(content, ActionReply)
    diagnostics = assert_safe(caught.value, category="schema_validation")
    assert {tuple((row["type"], *row["path"])) for row in diagnostics["errors"]} == {
        ("literal_error", "kind"), ("string_type", "answer"), ("extra_forbidden", "$"),
    }


def test_missing_declared_field_has_a_safe_missing_path():
    with pytest.raises(StructuredResponseError) as caught:
        parse_json_response("{}", Reply)
    assert assert_safe(caught.value, category="schema_validation")["errors"] == [
        {"type": "missing", "path": ["answer"]},
    ]


def test_nested_arbitrary_keys_are_not_recorded_and_repeated_errors_are_deduplicated():
    values = {PRIVATE_FIELD + str(index): PRIVATE_INPUT for index in range(20)}
    with pytest.raises(StructuredResponseError) as caught:
        parse_json_response(json.dumps({"kind": "finish", "answer": "公开正文", "arguments": values}), ActionReply)
    assert assert_safe(caught.value, category="schema_validation")["errors"] == [
        {"type": "int_parsing", "path": ["arguments"]},
    ]


def test_diagnostic_errors_are_bounded_to_eight_distinct_known_fields():
    many = create_model("ManyKnownFields", **{f"field_{index}": (str, ...) for index in range(12)})
    with pytest.raises(StructuredResponseError) as caught:
        parse_json_response("{}", many)
    diagnostics = assert_safe(caught.value, category="schema_validation")
    assert len(diagnostics["errors"]) == 8
    assert all(row["type"] == "missing" and len(row["path"]) == 1
               and row["path"][0] in many.model_fields for row in diagnostics["errors"])


def test_unknown_custom_error_code_is_normalized_without_its_type_message_or_context():
    with pytest.raises(StructuredResponseError) as caught:
        parse_json_response(json.dumps({"answer": PRIVATE_INPUT}), CustomReply)
    assert assert_safe(caught.value, category="schema_validation")["errors"] == [
        {"type": "validation_error", "path": ["answer"]},
    ]


def test_root_validator_error_uses_fixed_root_path_and_never_preserves_exception_chain():
    with pytest.raises(StructuredResponseError) as caught:
        parse_json_response(json.dumps({"answer": PRIVATE_INPUT}), RootFailureReply)
    assert assert_safe(caught.value, category="schema_validation")["errors"] == [
        {"type": "value_error", "path": ["$"]},
    ]


def test_safe_diagnostics_are_detached_from_constructor_input_and_returned_views():
    original = {"category": "schema_validation", "errors": [{"type": "missing", "path": ["answer"]}]}
    expected = deepcopy(original)
    error = StructuredResponseError(original)
    original["errors"][0]["path"][0] = "changed-input"
    assert error.diagnostics == expected
    returned = error.diagnostics
    returned["errors"][0]["path"].append("changed-view")
    returned["category"] = "json_invalid"
    assert error.diagnostics == expected


@pytest.fixture
def adapter(monkeypatch):
    state = {"content": '{"answer":"ok"}', "finish": "stop", "error": None,
             "requests": [], "entered": asyncio.Event(), "release": asyncio.Event(), "wait": False}

    class Model:
        def __init__(self, **kwargs):
            state["configuration"] = kwargs

        def bind(self, **kwargs):
            state["binding"] = kwargs
            return self

        async def ainvoke(self, messages, **kwargs):
            state["requests"].append(messages)
            state["entered"].set()
            if state["wait"]:
                await state["release"].wait()
            if state["error"] is not None:
                raise state["error"]
            return SimpleNamespace(content=state["content"], usage_metadata=deepcopy(USAGE),
                                   response_metadata={"finish_reason": state["finish"]})

    monkeypatch.setattr("techresearch.providers.ChatOpenAI", Model)
    state["provider"] = Bailian(Settings(_env_file=None, dashscope_api_key=FIXTURE_KEY,
                                         langfuse_public_key="", langfuse_secret_key=""))
    return state


def one_call(adapter, *, status, response_valid):
    assert len(adapter["requests"]) == 1
    assert len(adapter["provider"].calls) == 1
    assert adapter["configuration"]["max_retries"] == 0
    record = adapter["provider"].calls[0]
    assert record["kind"] == "chat" and record["status"] == status
    assert record["response_valid"] is response_valid
    assert FIXTURE_KEY not in json.dumps(record, ensure_ascii=False)
    assert PRIVATE_INPUT not in json.dumps(record, ensure_ascii=False)
    assert PRIVATE_BODY not in json.dumps(record, ensure_ascii=False)
    return record


async def test_generate_success_records_one_actual_call_usage_and_known_finish_reason(adapter):
    assert (await adapter["provider"].generate("system", "prompt", Reply)).answer == "ok"
    call = one_call(adapter, status="completed", response_valid=True)
    assert call["usage"] == USAGE and call["finish_reason"] == "stop"
    assert "structured_error" not in call
    assert adapter["configuration"]["http_async_client"].is_closed


async def test_generate_schema_error_keeps_usage_in_same_failed_call_and_does_not_retry(adapter):
    adapter["content"] = json.dumps({"answer": {"private": PRIVATE_INPUT}})
    with pytest.raises(StructuredResponseError) as caught:
        await adapter["provider"].generate("system", "prompt", Reply)
    diagnostics = assert_safe(caught.value, category="schema_validation")
    call = one_call(adapter, status="failed", response_valid=False)
    assert call["usage"] == USAGE and call["finish_reason"] == "stop"
    assert call["structured_error"] == diagnostics
    assert adapter["configuration"]["http_async_client"].is_closed


@pytest.mark.parametrize("content", ['{"answer":"valid-but-truncated"}', '{"answer":'])
async def test_actual_length_finish_is_truncated_even_when_json_happens_to_parse(adapter, content):
    adapter.update(content=content, finish="length")
    with pytest.raises(StructuredResponseError) as caught:
        await adapter["provider"].generate("system", "prompt", Reply)
    diagnostics = assert_safe(caught.value, category="truncated_response")
    assert diagnostics["errors"] == [{"type": "truncated_response", "path": ["$"]}]
    call = one_call(adapter, status="failed", response_valid=False)
    assert call["usage"] == USAGE and call["finish_reason"] == "length"
    assert call["structured_error"] == diagnostics


async def test_content_filter_is_an_ordinary_provider_failure_not_a_correctable_schema_error(adapter):
    adapter["finish"] = "content_filter"
    with pytest.raises(ProviderError) as caught:
        await adapter["provider"].generate("system", "prompt", Reply)
    assert not isinstance(caught.value, StructuredResponseError)
    assert len(adapter["requests"]) == len(adapter["provider"].calls) == 1
    call = adapter["provider"].calls[0]
    assert call["status"] == "failed" and call["finish_reason"] == "content_filter"
    assert call["usage"] == USAGE and "structured_error" not in call


async def test_unknown_finish_reason_is_not_persisted_as_untrusted_text(adapter):
    adapter["finish"] = PRIVATE_BODY
    assert (await adapter["provider"].generate("system", "prompt", Reply)).answer == "ok"
    call = one_call(adapter, status="completed", response_valid=True)
    assert call["finish_reason"] is None


async def test_generate_http_failure_remains_uncorrectable_and_has_one_safe_audit(adapter):
    request = httpx.Request("POST", "https://fixture.invalid/chat")
    adapter["error"] = httpx.HTTPStatusError(PRIVATE_BODY, request=request,
                                              response=httpx.Response(503, request=request))
    with pytest.raises(ProviderError) as caught:
        await adapter["provider"].generate("system", "prompt", Reply)
    assert not isinstance(caught.value, StructuredResponseError)
    assert PRIVATE_BODY not in str(caught.value)
    call = one_call(adapter, status="failed", response_valid=None)
    assert call["usage"] is None and call["finish_reason"] is None
    assert "structured_error" not in call
    assert adapter["configuration"]["http_async_client"].is_closed


async def test_generate_cancel_propagates_closes_client_and_records_cancelled_once(adapter):
    adapter["wait"] = True
    task = asyncio.create_task(adapter["provider"].generate("system", "prompt", Reply))
    try:
        await asyncio.wait_for(adapter["entered"].wait(), timeout=1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        call = one_call(adapter, status="cancelled", response_valid=None)
        assert call["usage"] is None and call["finish_reason"] is None
        assert "structured_error" not in call
        assert adapter["configuration"]["http_async_client"].is_closed
    finally:
        adapter["release"].set()
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)

