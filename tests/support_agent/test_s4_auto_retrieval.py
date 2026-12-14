"""Online graph contracts for adaptive retrieval and saved search decisions."""

import unittest
from types import SimpleNamespace
from unittest.mock import patch

from langgraph.checkpoint.memory import InMemorySaver

from techresearch.config import Settings
from techresearch.support.agent import ReActError
from techresearch.support.graph import build_support_graph

from .test_s4_document_retrieval_plan import FINISH, Retrieval, batch, engine, retrieve
from .test_s4_plan_matching import FOCUSED, FOLLOWUP, MERGED, QUESTION

COUNTER = SimpleNamespace(tokenizer_id="test-character-sizing-v1", counting_method="test-only-characters", count=len)
CONFIG = {"configurable": {"thread_id": "auto-retrieval"}, "recursion_limit": 150}


class ObservationJournal:
    def __init__(self):
        self.reads = {}
        self.writes = {}
        self.events = []

    def load(self, key, request):
        self.reads[key] = request

    def commit(self, key, request, value, events):
        self.writes[key] = request
        self.events.extend(events)
        return value


class OnlineRetrievalTests(unittest.IsolatedAsyncioTestCase):
    def test_settings_accept_opt_in_auto(self):
        config = Settings(_env_file=None, support_retrieval_scheme="auto")
        self.assertEqual(config.support_retrieval_scheme, "auto")

    async def test_real_smoke_phrasing_cannot_spend_all_slots_on_the_first_two_topics(self):
        # The third action simulates another merged search after the two recorded ones.
        queries = ["task_routes 如何配置", FOCUSED, "worker_concurrency 如何设置"]
        for first_limit, expected in ((8, [5, 5, 6]), (4, [4, 6, 6])):
            with self.subTest(first_limit=first_limit):
                retrieval = Retrieval({q: batch(str(i), 8) for i, q in enumerate(queries)})
                events = []
                product = engine([
                    retrieve(MERGED, document_limit=first_limit), retrieve(FOCUSED, document_limit=8),
                    retrieve(MERGED, document_limit=8), FINISH,
                ], retrieval, COUNTER, events, query_planning=True)
                result = await product.run(QUESTION)
                self.assertEqual([q for _, q, _ in retrieval.calls], queries)
                self.assertEqual([options["limit"] for _, _, options in retrieval.calls], expected)
                self.assertEqual([e["document_limit"] for k, e in events if k == "decision" and e["kind"] == "retrieve"],
                                 expected)
                self.assertEqual(result.status, "completed")
                self.assertEqual(len(product.provider.compose[0]["evidence_catalog"]), 16)

    async def test_effective_scheme_in_request_search_and_completion(self):
        conflict = "两份手册对默认值的描述有冲突，应如何判断？"
        history = [{"role": "user", "content": "result_expires 如何配置？"}]
        for question, query, messages, tools, expected, strategy in (
            (FOLLOWUP, FOCUSED, history, set(), "hybrid", "rewrite"),
            (conflict, conflict, [], set(), "hybrid_rerank", "direct"),
            (conflict, conflict, [], {"check_database_connection"}, "hybrid", "direct"),
        ):
            with self.subTest(question=question, tools=tools):
                retrieval = Retrieval({query: batch("source", 1)})
                product = engine([retrieve(query, document_limit=8), FINISH], retrieval, COUNTER,
                                 retrieval_scheme="auto", query_planning=True, allowed_tools=tools)
                journal = ObservationJournal()
                graph = build_support_graph(product, journal=journal)
                state = await graph.ainvoke({"question": question, "messages": messages})
                self.assertEqual(state["retrieval_scheme"], expected)
                self.assertEqual(retrieval.calls, [("owner", query, {"scheme": expected, "limit": 8})])
                request = journal.writes["observation:1"]
                self.assertEqual(request, journal.reads["observation:1"])
                self.assertEqual(request["scheme"], expected)
                self.assertEqual(request["retrieval_profile_sha256"], state["retrieval_profile_sha256"])
                completed = [e for k, e in journal.events if k == "retrieval.completed"]
                self.assertEqual([(e["scheme"], e["strategy"]) for e in completed], [(expected, strategy)])

    async def test_auto_resume_uses_saved_scheme_limit_and_plan(self):
        retrieval = Retrieval({"task_routes 如何配置": batch("source", 8)})
        saver = InMemorySaver()
        first = engine([retrieve(MERGED, document_limit=8)], retrieval, COUNTER,
                       retrieval_scheme="auto", query_planning=True)
        graph = build_support_graph(first, checkpointer=saver)
        await graph.ainvoke({"question": QUESTION}, CONFIG, interrupt_before=["execute"], durability="sync")
        checkpoint = (await graph.aget_state(CONFIG)).values
        self.assertEqual(checkpoint["retrieval_scheme"], "hybrid_rerank")
        self.assertEqual(checkpoint["action"]["document_limit"], 5)
        second = engine([FINISH], retrieval, COUNTER, retrieval_scheme="auto", query_planning=False)
        with patch("techresearch.support.graph.resolve_scheme", side_effect=AssertionError("replanned")):
            state = await build_support_graph(second, checkpointer=saver).ainvoke(None, CONFIG, durability="sync")
        self.assertEqual(state["result"]["status"], "completed")
        self.assertEqual(retrieval.calls, [("owner", "task_routes 如何配置", {"scheme": "hybrid_rerank", "limit": 5})])

    async def test_changed_auto_profile_fails_before_any_search_even_for_a_simple_query(self):
        retrieval = Retrieval({FOCUSED: batch("source", 1)})
        saver = InMemorySaver()
        first = engine([retrieve(FOCUSED)], retrieval, COUNTER, retrieval_scheme="auto")
        graph = build_support_graph(first, checkpointer=saver)
        await graph.ainvoke({"question": FOCUSED}, CONFIG, interrupt_before=["execute"], durability="sync")
        for change in ("rerank_model", "rerank_url", "model_base_url", "scheme"):
            with self.subTest(change=change):
                scheme = "hybrid" if change == "scheme" else "auto"
                second = engine([FINISH], retrieval, COUNTER, retrieval_scheme=scheme)
                if change != "scheme":
                    second.provider.config = SimpleNamespace(**{change: "changed"})
                restored = build_support_graph(second, checkpointer=saver)
                with self.assertRaisesRegex(ReActError, "检索"):
                    await restored.ainvoke(None, CONFIG, durability="sync")
                self.assertEqual(retrieval.calls, [])
