"""Document retrieval budgets through the production graph and adapters."""

import json
from copy import deepcopy
from types import SimpleNamespace

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from pydantic import ValidationError

from techresearch.support.agent import AgentAction, ReActError, SupportReActEngine
from techresearch.support.context_budget import canonical_json
from techresearch.support.graph import build_support_graph

QUERY = "任务时间限制与结果过期如何区分？"
FINISH = {"kind": "finish", "answer": "根据实际资料说明。"}


class Provider:
    def __init__(self, actions):
        self.actions = iter(actions)
        self.decisions = []
        self.compose = []

    async def generate(self, system, prompt, schema):
        self.decisions.append(json.loads(prompt))
        return schema.model_validate(next(self.actions))

    async def stream_text(self, system, prompt):
        packet = json.loads(prompt)
        self.compose.append(packet)
        yield "根据实际资料说明。" + "".join(f"[{row['id']}]" for row in packet["evidence_catalog"])


class Retrieval:
    def __init__(self, hits, *, honor=True):
        self.hits = hits
        self.honor = honor
        self.calls = []

    async def search(self, owner, query, provider, **options):
        self.calls.append((owner, query, options))
        hits = self.hits[query]
        return deepcopy(hits[:options.get("limit", 8)] if self.honor else hits)


class LegacyRetrieval(Retrieval):
    async def search(self, owner, query, provider, *, scheme):
        self.calls.append((owner, query, {"scheme": scheme}))
        return deepcopy(self.hits[query])


def engine(actions, retrieval, counter, events=None, **options):
    def record(kind, payload):
        if events is not None:
            events.append((kind, deepcopy(payload)))

    return SupportReActEngine(
        Provider(actions), retrieval, None, owner_id="owner", counter=counter, event_hook=record, **options,
    )


def section(label, *, text_size=0):
    quote = f"Excerpt from the {label} paragraph."
    return {"text": quote + "材" * text_size, "citation": {
        "source_version_id": "manual", "chunk_id": label, "start": 0,
        "end": len(quote), "quote": quote, "page": None,
    }}


def batch(topic, size, **options):
    return [section(f"{topic}-{index}", **options) for index in range(size)]


def retrieve(query, **options):
    return {"kind": "retrieve", "query": query, **options}


def budget(product, index=-1):
    return product.provider.decisions[index]["limits"]["document_retrieval"]


def test_action_accepts_a_retrieval_document_limit():
    action = AgentAction.model_validate(retrieve("expiration", document_limit=6))
    assert action.document_limit == 6


@pytest.mark.parametrize("invalid", [0, 9, True, 2.0, "5"])
def test_document_limit_is_a_strict_bounded_integer(invalid):
    with pytest.raises(ValidationError):
        AgentAction.model_validate(retrieve("expiration", document_limit=invalid))


def test_finish_cannot_carry_a_retrieval_limit():
    with pytest.raises(ValidationError):
        AgentAction.model_validate({**FINISH, "document_limit": 5})


def test_chat_scheme_is_server_controlled():
    with pytest.raises(ValidationError):
        AgentAction.model_validate(retrieve("expiration", scheme="hybrid_rerank"))
    with pytest.raises(ReActError):
        engine([], Retrieval({}), None, retrieval_scheme="keyword")


async def test_chat_rerank_uses_one_retrieval_and_the_requested_limit(support_sizing_counter):
    retrieval = Retrieval({"expiration": batch("expiration", 8)})
    events = []
    product = engine([retrieve("expiration", document_limit=3), FINISH], retrieval,
                     support_sizing_counter, events, retrieval_scheme="hybrid_rerank")
    result = await product.run(QUERY, max_tool_calls=1)

    assert result.status == "completed" and result.tool_calls == 1
    assert retrieval.calls == [("owner", "expiration", {"scheme": "hybrid_rerank", "limit": 3})]
    assert budget(product)["remaining_document_slots"] == 13
    assert next(data for kind, data in events if kind == "retrieval.completed")["scheme"] == "hybrid_rerank"


@pytest.mark.parametrize("change", [
    "enable", "disable", "rerank_model", "rerank_url", "embedding_model", "model_base_url", None,
])
async def test_retrieval_checkpoint_binds_strategy_and_reranker(support_sizing_counter, change):
    retrieval = Retrieval({"expiration": batch("expiration", 2)})
    checkpointer = InMemorySaver()
    config = {"configurable": {"thread_id": "strategy"}, "recursion_limit": 150}
    initial = {"question": QUERY, "max_steps": 12, "max_tool_calls": 20}
    default = change in {"embedding_model", "model_base_url"}
    first = engine([retrieve("expiration")], retrieval, support_sizing_counter,
                   retrieval_scheme="hybrid" if default or change == "enable" else "hybrid_rerank")
    first.provider.config = SimpleNamespace(rerank_model="rank-a", rerank_url="https://endpoint.invalid/rank")
    graph = build_support_graph(first, checkpointer=checkpointer)
    await graph.ainvoke(initial, config, interrupt_before=["execute"], durability="sync")

    second = engine([FINISH], retrieval, support_sizing_counter,
                    retrieval_scheme="hybrid" if default or change == "disable" else "hybrid_rerank")
    second.provider.config = deepcopy(first.provider.config)
    if default or change in {"rerank_model", "rerank_url"}:
        setattr(second.provider.config, change, "changed")
    restored = build_support_graph(second, checkpointer=checkpointer)
    if change is not None:
        with pytest.raises(ReActError, match="检索"):
            await restored.ainvoke(None, config, durability="sync")
        assert not retrieval.calls
    else:
        result = await restored.ainvoke(None, config, durability="sync")
        assert result["result"]["status"] == "completed"
        assert retrieval.calls == [("owner", "expiration", {"scheme": "hybrid_rerank"})]


async def test_document_plan_carries_actual_slots_and_preserves_sixth_ranked_direct_evidence(
    support_sizing_counter,
):
    hits = {topic: batch(topic, 8) for topic in ("soft", "hard", "expiration")}
    hits["expiration"][5] = section("result-expires-exact")
    retrieval = Retrieval(hits)
    product = engine([
        retrieve("soft", document_limit=5), retrieve("hard", document_limit=5),
        retrieve("expiration", document_limit=6), FINISH,
    ], retrieval, support_sizing_counter)

    result = await product.run(QUERY)

    assert result.status == "completed" and result.tool_calls == 3
    assert result.gaps == []
    assert [options for _, _, options in retrieval.calls] == [
        {"scheme": "hybrid", "limit": value} for value in (5, 5, 6)
    ]
    assert [budget(product, i)["remaining_document_slots"] for i in range(4)] == [16, 11, 6, 0]
    packet = product.provider.compose[0]
    assert [entry["id"] for entry in packet["evidence_catalog"]] == [
        f"D{index}" for index in range(1, 17)
    ]
    assert packet["evidence_catalog"][-1]["citation"]["chunk_id"] == "result-expires-exact"
    assert "document_retrieval" not in packet["limits"]


async def test_omitted_limit_uses_legacy_call_and_overflow_is_still_partial(support_sizing_counter):
    first = batch("soft", 8)
    hard = batch("hard", 8)
    third = [first[0], hard[0], *batch("expiration", 6)]
    retrieval = Retrieval({"soft": first, "hard": hard, "expiration": third})
    product = engine([retrieve("soft"), retrieve("hard"), retrieve("expiration"), FINISH],
                     retrieval, support_sizing_counter)

    result = await product.run(QUERY)

    assert result.status == "partial"
    assert [options for _, _, options in retrieval.calls] == [{"scheme": "hybrid"}] * 3
    assert budget(product)["returned_candidate_count"] == 24
    assert budget(product)["unique_candidate_slots"] == 22
    assert budget(product)["remaining_document_slots"] == 0
    assert len(product.provider.compose[0]["evidence_catalog"]) == 16


@pytest.mark.parametrize("retrieval_class,supports_limit", [(Retrieval, True), (LegacyRetrieval, False)])
async def test_limit_ignored_preserves_adapter_return_count_and_evidence(
    support_sizing_counter, retrieval_class, supports_limit,
):
    retrieval = retrieval_class({"expiration": batch("expiration", 9)}, honor=False)
    events = []
    product = engine([retrieve("expiration", document_limit=5), FINISH], retrieval,
                     support_sizing_counter, events)

    result = await product.run(QUERY)

    assert result.status == "partial" and result.tool_calls == 1
    assert len(retrieval.calls) == 1
    assert ("limit" in retrieval.calls[0][2]) is supports_limit
    observation = result.observations[0]
    assert len(observation["hits"]) == 8
    assert observation["document_retrieval"] == {
        "requested_limit": 5, "adapter_limit_keyword": supports_limit,
        "returned_count": 9, "retained_count": 8,
    }
    assert budget(product)["returned_candidate_count"] == 9
    assert budget(product)["unique_candidate_slots"] == 9
    assert budget(product)["remaining_document_slots"] == 7
    assert next(data for kind, data in events if kind == "retrieval.completed")["count"] == 9
    assert any("检索适配器实际返回超过" in gap for gap in result.gaps)


async def test_large_retrieval_witness_stays_bounded_and_survives_checkpoint(support_sizing_counter):
    retrieval = Retrieval({"expiration": batch("expiration", 9, text_size=4_000)}, honor=False)
    events = []
    first = engine([retrieve("expiration", document_limit=5)], retrieval,
                   support_sizing_counter, events)
    checkpointer = InMemorySaver()
    graph = build_support_graph(first, checkpointer=checkpointer)
    config = {"configurable": {"thread_id": "retrieval-witness"}, "recursion_limit": 150}
    initial = {"question": QUERY, "max_steps": 12, "max_tool_calls": 20}

    await graph.ainvoke(initial, config, interrupt_after=["persist_observation"], durability="sync")

    checkpoint = await graph.aget_state(config)
    observation = checkpoint.values["observations"][0]
    assert observation["result"]["status"] == "truncated"
    assert observation["result"]["raw_bytes"] > 64 * 1024
    assert len(canonical_json(observation).encode("utf-8")) <= 64 * 1024
    assert "hits" not in observation
    assert observation["document_retrieval"]["returned_count"] == 9
    assert next(data for kind, data in events if kind == "observation.recorded") == observation

    second = engine([FINISH], retrieval, support_sizing_counter, events)
    restored = build_support_graph(second, checkpointer=checkpointer)
    outcome = await restored.ainvoke(None, config, durability="sync")

    assert outcome["result"]["status"] == "partial"
    assert len(retrieval.calls) == 1
    assert budget(second)["returned_candidate_count"] == 9
    assert budget(second)["unverified_reserved_slots"] == 9
    assert budget(second)["remaining_document_slots"] == 7
    assert [kind for kind, _ in events].count("observation.recorded") == 1


async def test_adapter_internal_type_error_is_not_retried(support_sizing_counter):
    class BrokenRetrieval(Retrieval):
        async def search(self, owner, query, provider, **options):
            self.calls.append(options)
            raise TypeError("adapter error inside search")

    retrieval = BrokenRetrieval({})
    product = engine([retrieve("expiration", document_limit=5)], retrieval, support_sizing_counter)

    with pytest.raises(TypeError, match="adapter error inside search"):
        await product.run(QUERY)

    assert retrieval.calls == [{"scheme": "hybrid", "limit": 5}]
