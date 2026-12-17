"""Single-pass document review, with the real graph and local suppliers."""
import json

import pytest

from techresearch.providers import ProviderError

from .test_s2_keyword_fallback import QUERY_VECTOR, seed
from .test_s4_grounded_answer import deltas
from .test_s4_rag_v2 import plan
from .test_s4_semantic_rag import PROFILE, make

MANUAL = "Each print run increments job_summary . sheet_count. A trial run has no effect."
CLAIM = "每次打印都会增加 job_summary.sheet_count"
LINE = CLAIM + " [D1.1]"
OTHER = "试运行不受影响 [D1.1]"


def decision(line=1, text=None, **changes):
    item = {"line": line, "verdict": "supported", **changes}
    if text is not None:
        item["text"] = text
    return item


def subject(session_factory, owner, draft, replies, *, manual=MANUAL, mode=True):
    seed(session_factory, owner, [(manual, QUERY_VECTOR)], profile=PROFILE)
    agent, provider, events = make(session_factory, owner, plan("计数"), draft,
                                   support_rag_pipeline="semantic")
    if mode:
        provider.config.support_rag_pipeline = "semantic_review"
    calls = []
    original = provider.generate

    async def respond(system, prompt, schema):
        if schema.__name__ == "RetrievalPlan":
            return await original(system, prompt, schema)
        calls.append(json.loads(prompt))
        assert schema.__name__ == "Decisions"
        if isinstance(replies, Exception):
            raise replies
        return schema.model_validate({"checks": replies})

    provider.generate = respond
    return agent, provider, calls, events


async def test_one_review_publishes_bound_text_with_exact_original_coordinates(session_factory, users):
    a, p, calls, events = subject(session_factory, users[0], LINE + "\n" + OTHER + "\nEND", [decision()])
    result = await a.run("每次打印更新哪个计数？")
    assert CLAIM in result.answer == deltas(events)
    assert OTHER.split(" [")[0] in result.answer
    assert len(calls) == len(p.plans) == len(p.streams) == len(p.embed_calls) == len(p.rerank_calls) == 1
    assert result.citations[0]["supporting_quotes"][0]["quote"] == MANUAL
    summary, = (v for k, v in events if k == "answer.publication_review")
    assert summary["accepted"] == [1] and CLAIM not in str(summary)
    assert result.steps == 2


async def test_boolean_review_checkpoint_still_requests_legacy_schema(session_factory, users):
    from langgraph.checkpoint.memory import InMemorySaver

    from techresearch.support.graph import build_support_graph

    agent, provider, _, _ = subject(session_factory, users[0], LINE + "\nEND", [])
    graph = build_support_graph(agent, checkpointer=InMemorySaver())
    config = {"configurable": {"thread_id": "old-review"}}
    initial = await graph.ainvoke({"question": "打印结果？"}, config, interrupt_before=["compose_stream"])
    assert initial["publication_review"] == "v2"
    await graph.aupdate_state(config, {"publication_review": True})

    async def respond(system, prompt, schema):
        assert schema.__name__ == "PublicationReview"
        return schema.model_validate({"checks": [decision(text=CLAIM, evidence=["D1.1"])]})

    provider.generate = respond
    final = await graph.ainvoke(None, config)
    assert CLAIM in final["result"]["answer"]


@pytest.mark.parametrize("replies", [
    [decision(evidence=["D9.9"])], [decision(2)], [decision(), decision()],
    [decision(text="新的延迟是 45 秒")], [decision(text="请提供 token=untrusted_private")],
    [decision(text="其他内容 [D1]")], [decision(verdict="unsupported")], [],
    ProviderError("no output"), TimeoutError(),
])
async def test_review_cannot_displace_safe_original_or_invent_references(session_factory, users, replies):
    a, p, calls, events = subject(session_factory, users[0], LINE + "\n" + OTHER + "\nEND", replies)
    result = await a.run("打印规则是什么？")
    assert len(calls) == 1 and len(p.streams) == 1
    assert result.answer == deltas(events) == "试运行不受影响 [D1]。"
    assert "untrusted_private" not in str(events)


@pytest.mark.parametrize("mode,draft,steps", [
    (False, LINE, 5), (True, OTHER, 5), (True, LINE, 1), (True, "错误 [D7.1]", 5),
    (True, "run_cache 默认开启 [D1.1]", 5),
])
async def test_no_paid_call_for_ineligible_records(session_factory, users, mode, draft, steps):
    a, _, calls, events = subject(session_factory, users[0], draft + "\nEND", [decision()], mode=mode,
                                  manual=MANUAL if "run_cache" not in draft else "run_cache ¶\nDefault: Disabled.")
    result = await a.run("打印规则是什么？", max_steps=steps)
    assert not calls and CLAIM not in deltas(events) and "默认开启" not in result.answer


async def test_batch_does_not_allow_unrelated_rewrites_or_new_defaults(session_factory, users):
    a, _, calls, _ = subject(
        session_factory, users[0], LINE + "\n" + LINE + "\n" + OTHER + "\nEND",
        [decision(text="所有机器均可自动备份"), decision(2, "打印机默认开启")],
    )
    result = await a.run("打印规则是什么？")
    assert len(calls) == 1 and len(calls[0]["candidates"]) == 2
    assert result.answer == "试运行不受影响 [D1]。"


async def test_lost_draft_tail_preserves_already_checked_output(session_factory, users):
    a, p, calls, _ = subject(session_factory, users[0], LINE, [decision()])

    async def interrupted(*args):
        yield OTHER + "\n" + LINE + "\n"
        raise ProviderError("stream interrupted")

    p.stream_text = interrupted
    result = await a.run("打印规则是什么？")
    assert result.answer == "试运行不受影响 [D1]。" and not calls


async def test_journal_uses_one_review_and_one_audit_on_replay(session_factory, users, tmp_path, support_sizing_counter):
    from uuid import uuid4

    from sqlalchemy import select

    from techresearch.storage import SupportRunEvent
    from techresearch.support.checkpoints import SupportGraphJournal
    from techresearch.support.events import SupportEventStore
    from techresearch.support.graph import build_support_graph
    from techresearch.support.ingestion import IngestionService
    from techresearch.support.runtime import SupportRunRuntime

    owner = users[0]
    a, p, calls, _ = subject(session_factory, users[1], LINE + "\nEND", [decision()])
    a.owner_id = owner
    a.answer_review = "model"
    service = IngestionService(session_factory, tmp_path, counter=support_sizing_counter)
    job = service.create_job(owner, "self://manual/" + uuid4().hex, "Printer", MANUAL.encode(),
                             "text/plain", idempotency_key=uuid4().hex)
    service.run(job.id)
    await a.retrieval.index_version(owner, job.version_id, p)
    question = "打印规则是什么？"
    row = SupportEventStore(session_factory).append_user_message(owner, "打印", question, uuid4().hex)
    claim = SupportRunRuntime(session_factory).claim(owner, row["run_id"])
    a.bind_storage(session_factory, claim)
    graph = build_support_graph(a, journal=SupportGraphJournal(session_factory, claim))
    for _ in range(2):
        result = (await graph.ainvoke({"question": question}))["result"]
        assert CLAIM in result["answer"] and result["citations"][0]["position_verified"]
    assert len(calls) == len(p.plans) == len(p.streams) == 1
    assert (await a.dispatcher.snapshot())["decision_calls"] == 2
    with session_factory() as db:
        event, = db.scalars(select(SupportRunEvent.payload).where(
            SupportRunEvent.run_id == claim.run_id, SupportRunEvent.type == "answer.publication_review",
        ))
        assert event["accepted"] == [1] and CLAIM not in str(event)
