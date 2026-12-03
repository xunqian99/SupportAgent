"""The live audit retains safe structured-output failure metadata only.

All calls are explicit declarations on a SimpleNamespace. This tests the
driver's public projection, without invoking a model, HTTP adapter, database
or actual acceptance run. Request recording keeps its separate existing schema.
"""

from __future__ import annotations

import importlib
import json
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import pytest


@pytest.fixture
def driver(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "live"))
    return importlib.import_module("support_bailian_three_round_check")


def failed_call():
    return {
        "kind": "chat", "model": "controlled-chat-model", "seconds": .03,
        "usage": {"input_tokens": 21, "output_tokens": 9, "total_tokens": 30},
        "status": "failed", "response_valid": False, "finish_reason": "stop",
        "error": "ValidationError",
        "structured_error": {"category": "schema_validation", "errors": [
            {"type": "literal_error", "path": ["kind"]},
        ]},
    }


@pytest.mark.parametrize("diagnostics", [
    {"category": "schema_validation", "errors": [{"type": "literal_error", "path": ["kind"]}]},
    {"category": "json_decode", "errors": [{"type": "json_invalid", "path": ["$"]}]},
])
def test_public_audit_keeps_structured_failure_finish_reason_and_billing_metadata(driver, diagnostics):
    call = failed_call()
    call["structured_error"] = deepcopy(diagnostics)
    before = deepcopy(call)
    result = driver._public_provider_calls(SimpleNamespace(calls=[call]))
    assert result == [before]
    assert result[0]["structured_error"] == diagnostics
    assert result[0]["finish_reason"] == "stop" and result[0]["response_valid"] is False
    assert result[0]["status"] == "failed" and result[0]["usage"]["total_tokens"] == 30
    assert call == before


def test_public_structured_metadata_and_paths_are_deeply_detached_from_adapter_calls(driver):
    call = failed_call()
    before = deepcopy(call)
    provider = SimpleNamespace(calls=[call])
    first = driver._public_provider_calls(provider)
    first[0]["structured_error"]["errors"][0]["path"].append("controlled-change")
    first[0]["structured_error"]["category"] = "changed-public-copy"
    first[0]["usage"]["input_tokens"] = 999
    assert call == before
    assert driver._public_provider_calls(provider) == [before]


def test_public_audit_excludes_raw_response_configuration_keys_and_private_error_bodies(driver):
    private = "controlled-private-response-and-credential-marker"
    call = failed_call()
    safe = deepcopy(call)
    call.update({
        "response": {"content": private}, "raw_response": private, "raw_content": private,
        "raw": private, "config": {"api_key": private}, "key": private, "api_key": private,
        "authorization": private, "private_error": private, "exception": private,
        "exception_message": private, "traceback": private,
    })
    result = driver._public_provider_calls(SimpleNamespace(calls=[call]))
    assert result == [safe]
    assert private not in json.dumps(result, ensure_ascii=False)
    assert set(result[0]["structured_error"]) == {"category", "errors"}
    assert set(result[0]["structured_error"]["errors"][0]) == {"type", "path"}


def test_existing_embedding_and_rerank_safe_fields_are_unchanged(driver):
    calls = [{"kind": "embedding", "model": "controlled-embedding", "seconds": .1,
              "usage": {"input_tokens": 4, "output_tokens": 0, "total_tokens": 4},
              "reported_usage": {"prompt_tokens": 4, "total_tokens": 4}, "status": "completed",
              "response_valid": True, "input_count": 1, "input_sha256": "a" * 64,
              "dimensions": 1024},
             {"kind": "rerank", "model": "controlled-rerank", "seconds": .2,
              "usage": None, "response_valid": True, "input_count": 2,
              "input_sha256": "b" * 64}]
    assert driver._public_provider_calls(SimpleNamespace(calls=deepcopy(calls))) == calls
