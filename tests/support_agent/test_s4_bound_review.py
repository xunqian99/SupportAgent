"""A model can judge a complete sentence. It cannot choose another citation or trim a condition."""
import json

import pytest

from .test_s2_keyword_fallback import QUERY_VECTOR, seed
from .test_s4_grounded_answer import deltas
from .test_s4_rag_v2 import plan
from .test_s4_semantic_rag import PROFILE, make


async def run(session_factory, users, material, draft, checks):
    owner = users[0]
    seed(session_factory, owner, [(material, QUERY_VECTOR)], profile=PROFILE)
    agent, provider, events = make(session_factory, owner, plan("操作行为"), draft + "\nEND",
                                   support_rag_pipeline="semantic_review")
    original = provider.generate
    packets = []

    async def respond(system, prompt, schema):
        if schema.__name__ == "RetrievalPlan":
            return await original(system, prompt, schema)
        packets.append(json.loads(prompt))
        return schema.model_validate({"checks": checks})

    provider.generate = respond
    result = await agent.run("这项操作会有什么结果？")
    assert result.answer == deltas(events)
    assert len(packets) <= 1 and len(provider.streams) == 1
    audit = [data for kind, data in events if kind == "answer.publication_review"]
    return result, packets, audit


YES = {"line": 1, "verdict": "supported"}
SOURCE = "The flight log contains every completed leg except diversions."
CLAIM = "flight_log 包括完成的航段，但不含备降航段"


async def test_review_can_only_decide_the_bound_sentence(session_factory, users):
    result, calls, audit = await run(session_factory, users, SOURCE, CLAIM + " [D1.1]", [YES])
    assert result.answer == CLAIM.replace("_", " ") + " [D1]。"
    one, = calls
    assert one["candidates"] == [{"line": 1, "claim": CLAIM.replace("_", " "), "evidence": ["D1.1"]}]
    assert one["passages"] == {"D1.1": SOURCE}
    assert audit[0]["decisions"] == [{"line": 1, "reason": "supported", "evidence": ["D1.1"]}]
    assert "备降" not in str(audit)


@pytest.mark.parametrize("checks", [
    [dict(YES, text="flight log 包括完成的航段", evidence=["D1.1"])],
    [dict(YES, evidence=["D1.1"])], [dict(YES, line=2)], [YES, YES], [],
    [dict(YES, verdict="unsupported")], [dict(YES, verdict="irrelevant")],
])
async def test_injected_rewrite_or_inconsistent_decision_fails_closed(session_factory, users, checks):
    result, calls, audit = await run(session_factory, users, SOURCE, CLAIM + " [D1.1]", checks)
    assert len(calls) == 1 and not result.citations and not audit[0]["accepted"]
    assert audit[0]["decisions"][0]["reason"] in {"invalid_review", "unsupported", "irrelevant", "unverified"}


@pytest.mark.parametrize("text,claim", [
    ("sensor_val ¶\nDefault: False. Set to True manually.", "sensor_val 默认为 true"),
    ("Delay is 12 minutes.", "延迟为 12 秒"),
    ("Optional: invoke runner --verbose for more output.", "必须使用 --verbose"),
    ("Select group by pressing --safe.", "选择 --unsafe"),
    ("A flight log is provided.", "使用 flight_log()"),
    ("The flight log is in the control panel.", "设置 \x60flight_log\x60"),
    ("The flight log is available for external audits.", "设置 flight_log=True"),
    ("archive_path ¶\nExample: True.", "archive_path 默认启用"),
    ("Defaults depend on the region.", "默认开启"),
    ("The new module arrived in version 4.3.", "在 4.4 新增"),
])
async def test_no_semantic_override_or_paid_request_for_hard_failures(session_factory, users, text, claim):
    result, calls, _ = await run(session_factory, users, text, claim + " [D1.1]", [YES])
    assert not calls and not result.citations


async def test_qualified_name_and_units_cannot_be_borrowed(session_factory, users):
    material = "threshold_left ¶\n\nThe first alarm activates after an interval of 80 minutes.\n\n" \
               "threshold_right ¶\n\nThe second alarm activates after an interval of 80 seconds."
    result, calls, _ = await run(session_factory, users, material, "threshold_left 在 80 秒后触发 [D1.2]", [YES])
    assert not calls and not result.citations
