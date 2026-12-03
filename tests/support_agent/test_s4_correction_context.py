"""A correction is part of the exact bounded model request, never raw output."""

import json
from copy import deepcopy
from hashlib import sha256

import pytest

from techresearch.providers import structured_chat_messages
from techresearch.support.agent import AgentAction
from techresearch.support.context_budget import ContextBudgetError, ContextBuilder, canonical_json


class Counter:
    tokenizer_id = "explicit-character-counter"
    counting_method = "fixture-characters"

    def count(self, value):
        return len(value)


def inputs():
    return dict(system="Fixed schema instruction", schema=AgentAction, question="它现在怎么样？",
                messages=[], confirmed_context={"environment_id": "test-env"}, context_revision=1,
                observations=[], allowed_tools=[], step=2,
                limits={"max_steps": 12, "max_tool_calls": 20})


def correction():
    return {"code": "structured_response_invalid", "failed_step": 1,
            "failed_request_sha256": "a" * 64,
            "diagnostics": {"category": "schema_validation", "errors": [
                {"type": "missing", "path": ["answer"]},
            ]}}


def test_correction_is_detached_in_full_prompt_and_exact_message_hash():
    value, given = correction(), inputs()
    before = deepcopy(value)
    plain = ContextBuilder(Counter()).build(**given)
    built = ContextBuilder(Counter()).build(**given, correction=value)
    data = json.loads(built.prompt)
    assert data["correction"] == before
    assert value == before
    assert data["question"] == given["question"] and data["confirmed_context"] == given["confirmed_context"]
    wire = canonical_json(structured_chat_messages(given["system"], built.prompt, AgentAction))
    assert built.metadata["request_sha256"] == sha256(wire.encode()).hexdigest()
    assert built.metadata["request_sha256"] != plain.metadata["request_sha256"]
    assert built.metadata["total_sizing_tokens"] == len(wire)
    value["diagnostics"]["errors"][0]["path"].append("changed")
    assert json.loads(built.prompt)["correction"] == before


def test_correction_must_fit_the_original_request_limit():
    given = inputs()
    counter = Counter()
    baseline = ContextBuilder(counter).build(**given)
    room = 12000 - baseline.metadata["total_sizing_tokens"]
    given["question"] += "x" * room
    assert ContextBuilder(counter).build(**given).metadata["total_sizing_tokens"] == 12000
    with pytest.raises(ContextBudgetError):
        ContextBuilder(counter).build(**given, correction=correction())


@pytest.mark.parametrize("change", [
    {"raw_response": "private-raw-must-not-enter-request"},
    {"failed_step": True}, {"code": "untrusted-code"},
    {"failed_request_sha256": "not-a-hash"},
])
def test_invalid_or_raw_correction_metadata_is_rejected(change):
    value = {**correction(), **change}
    with pytest.raises(ValueError):
        ContextBuilder(Counter()).build(**inputs(), correction=value)

