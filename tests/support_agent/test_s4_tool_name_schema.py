"""The provider sees the six-tool domain; schema correction grants no authority."""

import json

import pytest

from techresearch.providers import StructuredResponseError, parse_json_response
from techresearch.support.agent import AgentAction
from techresearch.support.diagnostic_contracts import TOOL_ARGUMENTS
from techresearch.support.graph import build_support_graph

from .test_s4_structured_repair import FINISH, Dispatcher, initial, product


def test_decision_schema_enumerates_exactly_the_registered_domain_tools():
    name = AgentAction.model_json_schema()["properties"]["tool_name"]
    assert set(name["anyOf"][0].get("enum", [])) == set(TOOL_ARGUMENTS)


def test_nonexistent_model_tool_is_a_safe_structured_error():
    raw = json.dumps({"kind": "call_tool", "tool_name": "get_database_records", "arguments": {}})
    with pytest.raises(StructuredResponseError) as caught:
        parse_json_response(raw, AgentAction)
    assert caught.value.diagnostics == {"category": "schema_validation", "errors": [{"type": "literal_error", "path": ["tool_name"]}]}
    assert "get_database_records" not in str(caught.value.diagnostics)


async def test_existing_one_repair_can_finish_after_nonexistent_tool_without_any_tool_call(support_sizing_counter):
    try:
        parse_json_response(json.dumps({"kind": "call_tool", "tool_name": "get_database_records", "arguments": {}}), AgentAction)
    except StructuredResponseError as exc:
        error = exc
    else:
        raise AssertionError("The nonexistent tool must fail the declared response contract")
    dispatcher = Dispatcher()
    engine = product(support_sizing_counter, [error, FINISH], dispatcher=dispatcher)
    result = await build_support_graph(engine).ainvoke(initial())
    assert result["result"]["status"] == "completed" and engine.tools.calls == []
    assert len(engine.provider.requests) == 2 and sum(row["repair"] for row in dispatcher.calls) == 1
