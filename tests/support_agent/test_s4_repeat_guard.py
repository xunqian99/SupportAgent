"""Do not spend the entire plan re-reading an unchanged probe."""

import asyncio
from uuid import uuid4

import pytest
from langgraph.checkpoint.memory import InMemorySaver

from techresearch.support.agent import SupportReActEngine
from techresearch.support.context import EnvironmentCatalog, RegisteredEnvironment
from techresearch.support.events import SupportEventStore
from techresearch.support.graph import build_support_graph
from techresearch.support.runtime import SupportRunRuntime

from .test_s4_evidence_coverage import CONTEXT, FINISH, Counter, Provider, call

QUESTION = "如何区分服务异常和控制探针无回应？"


class Samples:
    def __init__(self, results=()):
        self.calls = []
        self.results = iter(results)

    async def call(self, name, arguments):
        self.calls.append((name, arguments))
        return {
            "status": "ok",
            "reachable": False,
            "response_state": "no_response",
            "observed_at": f"2026-12-02T00:11:0{len(self.calls)}Z",
            **next(self.results, {}),
        }


def setup(*, results=(), actions=None, enabled=True, owner="owner"):
    engine = SupportReActEngine(
        Provider(actions or [call()] * 3 + [FINISH]),
        None,
        Samples(results),
        owner_id=owner,
        counter=Counter(),
        allowed_tools={"get_worker_status", "get_service_health"},
    )
    engine.repeat_guard = enabled
    return engine


@pytest.mark.parametrize(("same_time", "expected"), [(True, 2), (False, 3)])
async def test_comparison_needs_distinct_observation_times(same_time, expected):
    stamp = {"observed_at": "2026-12-02T00:11:00Z"}
    engine = setup(results=[stamp, stamp] if same_time else [])
    result = await engine.run("哪些事实必须重新采样才能定位变化？", confirmed_context=CONTEXT)
    assert result.tool_calls == expected
    assert result.status == ("partial" if same_time else "completed")


async def test_repeated_success_stops_before_third_call_and_composes():
    engine, events = setup(), []
    r = await engine.run(
        QUESTION,
        confirmed_context=CONTEXT,
        event_hook=lambda kind, data: events.append((kind, data)),
    )
    assert r.status == "partial" and r.steps == 3 and r.tool_calls == len(engine.tools.calls) == 2
    assert r.answer and len(r.citations) == 2 and "重复" in str(r.gaps)
    assert len(engine.provider.composed) == 1
    rejections = [data for kind, data in events if kind == "decision.rejected"]
    assert len(rejections) == 1 and rejections[0]["observation_ids"] == [
        o["observation_id"] for o in r.observations
    ]


@pytest.mark.parametrize(
    "options",
    [
        {"enabled": False},
        {"question": "请连续采样三次，观察趋势。"},
        {"question": "再查一次，比较前后变化"},
        {"question": "Poll worker status three times."},
        {"results": [{}, {"reachable": True, "response_state": "responding"}]},
        {"results": [{}, {"status": "error", "error_code": "probe_timeout"}]},
        {"results": [{}, {"truncated": True}]},
        {"actions": [call(), call(), call("get_service_health", service_id="api"), FINISH]},
    ],
)
async def test_keep_requested_or_distinct_reads(options):
    question = options.get("question", QUESTION)
    engine = setup(**{k: v for k, v in options.items() if k != "question"})
    r = await engine.run(question, confirmed_context=CONTEXT)
    assert r.tool_calls == 3 and r.status == "completed"


async def test_interleaved_configured_reads_and_recovery_preserve_route():
    api = call("get_service_health", service_id="api")
    engine = setup(actions=[call(), api, call(), api, call(), FINISH])
    saver = InMemorySaver()
    config = {"configurable": {"thread_id": "repeat"}}
    graph = build_support_graph(engine, checkpointer=saver)
    initial = {"question": QUESTION, "confirmed_context": CONTEXT}
    await graph.ainvoke(initial, config, interrupt_after=["persist_observation"])
    engine.repeat_guard = False
    state = await build_support_graph(engine, checkpointer=saver).ainvoke(None, config)
    assert state["result"]["status"] == "partial" and len(engine.tools.calls) == 4


async def test_cancel_after_repeat_does_not_compose():
    engine, cancel = setup(), asyncio.Event()
    r = await engine.run(
        QUESTION,
        confirmed_context=CONTEXT,
        cancel_event=cancel,
        event_hook=lambda kind, data: cancel.set() if kind == "decision.rejected" else None,
    )
    assert not r.answer and len(engine.tools.calls) == 2 and not engine.provider.composed


async def test_repeated_action_keeps_both_sql_observations(session_factory, users):
    owner = users[0]
    catalog = EnvironmentCatalog(
        [
            RegisteredEnvironment(
                id="imaging", title="图像服务", owner_ids=[owner], service_ids=["worker"]
            )
        ]
    )
    runtime = SupportRunRuntime(session_factory, catalog=catalog)
    events = SupportEventStore(session_factory, catalog=catalog)
    created = events.append_user_message(
        owner,
        "重复检查",
        QUESTION,
        uuid4().hex,
        context_patch={"environment_id": "imaging"},
        expected_context_revision=0,
    )
    claim = runtime.claim(owner, created["run_id"])
    engine = setup(owner=owner)
    result = await runtime.execute(claim, engine, QUESTION)
    assert result.status == "partial" and result.tool_calls == 2 and len(result.citations) == 2
    snapshot = events.snapshot(owner, created["conversation_id"])
    assert snapshot["runs"][0]["gaps"] == result.gaps
    assert snapshot["messages"][-1]["content"] == result.answer
