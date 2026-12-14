"""Replay the real model's search phrasing without a provider or a database."""

import unittest

from techresearch.support import query_plan

QUESTION = "task_routes 如何配置？result_expires 默认多久？worker_concurrency 如何设置？"
MERGED = "task_routes result_expires worker_concurrency 配置 默认值"
FOCUSED = "result_expires 默认值"
FOLLOWUP = "它的默认值呢？"


def choose(query, *, question=QUESTION, messages=(), environment=None, prior=(), remaining=16):
    hint = query_plan.plan({
        "question": question, "messages": messages, "confirmed_context": {"environment_id": environment},
    }, 3)
    observations = [{"kind": "retrieval", "query": item} for item in prior]
    budget = {"remaining_document_slots": remaining, "default_per_query_limit": 8}
    return query_plan.select_query(query, question, hint, observations, budget)


class PlanMatchingTests(unittest.TestCase):
    def test_smoke_merged_and_focused_queries_share_remaining_slots(self):
        first = "task_routes 如何配置"
        self.assertEqual(choose(MERGED), (first, "split", 5))
        self.assertEqual(choose(FOCUSED, prior=[first], remaining=11), (FOCUSED, "split", 5))
        self.assertEqual(
            choose(MERGED, prior=[first, FOCUSED], remaining=6),
            ("worker_concurrency 如何设置", "split", 6),
        )

    def test_smoke_followup_keeps_the_models_own_wording(self):
        messages = [{"role": "user", "content": "result_expires 如何配置？"}]
        self.assertEqual(
            choose(FOCUSED, question=FOLLOWUP, messages=messages), (FOCUSED, "rewrite", None),
        )

    def test_appending_the_confirmed_name_can_exceed_the_original_question_limit(self):
        question = FOLLOWUP.ljust(240, "呢")
        messages = [{"role": "user", "content": "result_expires 如何配置？"}]
        planned = f"result_expires {question}"
        self.assertEqual(choose(planned, question=question, messages=messages), (planned, "rewrite", None))

    def test_matched_subset_does_not_target_an_unrelated_setting(self):
        merged = "worker_concurrency result_expires 配置"
        self.assertEqual(choose(merged), ("result_expires 默认多久", "split", 5))
        self.assertEqual(
            choose(merged, prior=[" result_expires default "], remaining=14),
            ("worker_concurrency 如何设置", "split", 7),
        )

    def test_finished_topics_reuse_a_previous_query_for_the_repeat_guard(self):
        prior = ["task_routes 路由", FOCUSED, "worker_concurrency 默认"]
        query, _, _ = choose(MERGED, prior=prior, remaining=0)
        self.assertIn(query, prior)

    def test_unknown_settings_or_unsafe_queries_do_not_change_the_plan(self):
        for query in (
            "task_routes extra_setting", "task_routes_extra", "result_expires worker_concurrency foo.bar",
            "https://example.org/task_routes", "task_routes = result_expires", "默认多久",
        ):
            with self.subTest(query=query):
                self.assertEqual(choose(query), (query, "direct", None))
        self.assertEqual(choose(MERGED, prior=["task_routes extra_setting"]), ("task_routes 如何配置", "split", 5))

    def test_followup_requires_one_confirmed_setting_in_the_same_environment(self):
        for previous, environment, query in (
            ("result_expires 如何配置？", "another", FOCUSED),
            ("task_routes 和 result_expires 如何配置？", "current", FOCUSED),
            ("result_expires 如何配置？", "current", "task_routes 默认值"),
            ("result_expires 如何配置？", "current", "result_expires other_setting"),
        ):
            messages = [{"role": "user", "content": previous, "environment_id": environment}]
            with self.subTest(previous=previous, environment=environment, query=query):
                self.assertEqual(
                    choose(query, question=FOLLOWUP, messages=messages, environment="current"),
                    (query, "direct", None),
                )


class SchemeTests(unittest.TestCase):
    def test_explicit_configuration_is_unchanged(self):
        for scheme in ("hybrid", "hybrid_rerank"):
            self.assertEqual(query_plan.resolve_scheme(scheme, QUESTION, None, has_tools=True), scheme)

    def test_auto_reranks_multi_topic_and_explicit_comparison_or_conflict(self):
        hint = query_plan.plan({"question": QUESTION}, 3)
        self.assertEqual(query_plan.resolve_scheme("auto", QUESTION, hint, has_tools=False), "hybrid_rerank")
        for question in (
            "task_routes 和 result_expires 怎么配置？", "队列与结果存储有什么区别？",
            "两份手册说法冲突，应该怎样处理？", "比较 Redis 和 RabbitMQ", "Compare Redis and RabbitMQ", "优雅退出 vs 强制退出",
        ):
            with self.subTest(question=question):
                self.assertEqual(
                    query_plan.resolve_scheme("auto", question, None, has_tools=False), "hybrid_rerank",
                )

    def test_auto_keeps_simple_followup_and_live_tool_sessions_on_hybrid(self):
        messages = [{"role": "user", "content": "result_expires 如何配置？"}]
        rewrite = query_plan.plan({"question": FOLLOWUP, "messages": messages}, 3)
        for question, hint, tools in (
            (FOLLOWUP, rewrite, False), (FOCUSED, None, False), ("任务执行比较慢怎么办？", None, False),
            ("比较慢的任务如何处理？", None, False),
            ("任务状态与日志有冲突", None, True), (QUESTION, query_plan.plan({"question": QUESTION}, 3), True),
        ):
            with self.subTest(question=question):
                self.assertEqual(query_plan.resolve_scheme("auto", question, hint, has_tools=tools), "hybrid")


if __name__ == "__main__":
    unittest.main()
