"""Compose facts and current citation identities share one bounded plan.

These pure checks use saved public observations and a pinned local tokenizer;
component catalogs do not assert saved-source provenance or real-model success.
"""

import json
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

from techresearch.support.agent import SupportReActEngine
from techresearch.support.answer import COMPOSE_SYSTEM, SupportEvidenceCatalog
from techresearch.support.context_budget import (
    ContextBuilder,
    canonical_json,
    expand_compose_observations,
)
from techresearch.support.tokenization import DEFAULT_RESOURCE_DIR, QwenSizingCounter

ROOT = Path(__file__).resolve().parents[2]
F03 = ROOT / "artifacts/support-agent/S6/B07-L6c-qwen4-live-sixth/F03-agent.json"


def document_observation():
    quote = "Only this saved excerpt states the supported worker behavior."
    return {"kind": "retrieval", "observation_id": "retrieval", "environment_id": "env", "query": "worker behavior",
            "hits": [{"text": quote, "citation": {"source_version_id": "version", "chunk_id": "chunk",
                       "start": 0, "end": len(quote), "quote": quote, "page": None}}]}


def expanded(data):
    return expand_compose_observations(data)


class ComposePlanTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.counter = QwenSizingCounter.from_directory(DEFAULT_RESOURCE_DIR)

    def build(self, observations, entries, **overrides):
        inputs = dict(system=COMPOSE_SYSTEM, question="worker behavior", messages=[], confirmed_context={"environment_id": "env"},
                      context_revision=1, observations=observations, allowed_tools=[], step=1, limits={"max_steps": 12, "max_tool_calls": 20},
                      evidence_catalog=entries)
        inputs.update(overrides)
        return ContextBuilder(self.counter).build_compose(**inputs)

    def test_actual_f03_retrieval_and_all_nine_current_tools_fit_one_compose_plan(self):
        saved = json.loads(F03.read_text(encoding="utf-8"))
        raw = [e["payload"] for e in saved["events"] if e["type"] == "observation.recorded"]
        self.assertEqual([o["kind"] for o in raw].count("retrieval"), 1)
        self.assertEqual([o["kind"] for o in raw].count("tool"), 9)
        before = deepcopy(raw)
        request = [r for r in saved["model_requests"] if r["method"] == "stream_text"][-1]
        original = json.loads(next(m["content"] for m in request["messages"] if m["role"] == "user"))
        entries, gaps = SupportEvidenceCatalog(None, "component-owner").build(raw, original["confirmed_context"])
        self.assertEqual(gaps, [], "component fixture verifies structure, not DB provenance")
        built = self.build(raw, entries, question=original["question"], confirmed_context=original["confirmed_context"],
                           step=original["step"], provided_evidence=original.get("provided_evidence"))
        data = json.loads(built.prompt)
        self.assertEqual(set(built.metadata["observation_ids"]), {o["observation_id"] for o in raw})
        self.assertEqual(built.metadata["omitted_observation_ids"], [])
        self.assertEqual(built.gaps, [])
        self.assertEqual(len([e for e in data["evidence_catalog"] if e["kind"] == "document"]), 8)
        self.assertEqual(len([e for e in data["evidence_catalog"] if e["kind"] == "runtime"]), 9)
        views = {o["observation_id"]: o for o in expanded(data)}
        for source in raw:
            if source["kind"] == "tool" and self.counter.count(canonical_json(source)) <= 1000:
                self.assertEqual(views[source["observation_id"]], source)
        self.assertLessEqual(built.metadata["part_sizing_tokens"]["observations"], 4000)
        self.assertLessEqual(built.metadata["total_sizing_tokens"], 12000)
        self.assertEqual(raw, before)

    def test_document_quote_only_appears_in_actual_catalog_and_keeps_its_current_identity(self):
        source = document_observation()
        entries, _ = SupportEvidenceCatalog(None, "owner").build([source], {"environment_id": "env"})
        built = self.build([source], entries)
        data = json.loads(built.prompt)
        quote = entries[0]["citation"]["quote"]
        self.assertEqual(built.prompt.count(quote), 1)
        self.assertEqual(data["observations"][0]["document_ids"], ["D1"])
        self.assertEqual(data["observations"][0]["query"], source["query"])
        self.assertEqual(data["evidence_catalog"][0]["citation"]["quote"], quote)
        self.assertEqual(data["evidence_policy"]["allowed_ids"], ["D1"])

    def test_catalog_quote_not_from_the_original_hit_is_rejected_before_request(self):
        source = document_observation()
        entries, _ = SupportEvidenceCatalog(None, "owner").build([source], {})
        entries[0]["citation"]["quote"] = "fabricated evidence"
        entries[0]["citation"]["end"] = len("fabricated evidence")
        with self.assertRaisesRegex(ValueError, "compose_document_binding"):
            self.build([source], entries)

    def test_ignored_malformed_hit_cannot_hide_a_later_valid_document(self):
        for malformed in (None, "not-a-citation", []):
            with self.subTest(malformed=malformed):
                source = document_observation()
                source["hits"].insert(0, {"citation": malformed})
                entries, gaps, audit = SupportEvidenceCatalog(None, "owner").build_with_audit([source], {})
                self.assertEqual(audit["ignored_document_count"], 1)
                self.assertEqual(gaps, [])
                built = self.build([source], entries)
                data = json.loads(built.prompt)
                self.assertEqual(data["observations"][0]["document_ids"], ["D1"])
                self.assertEqual(data["evidence_catalog"], entries)

    def test_explicit_empty_catalog_does_not_send_unusable_document_text(self):
        source = document_observation()
        built = self.build([source], [])
        data = json.loads(built.prompt)
        self.assertNotIn(source["hits"][0]["text"], built.prompt)
        self.assertEqual(data["observations"][0]["document_ids"], [])
        self.assertEqual(data["evidence_catalog"], [])
        self.assertFalse(data["evidence_policy"]["document_citations_allowed"])

    def test_shared_environment_never_changes_results_arguments_time_or_source_order(self):
        tools = [{"kind": "tool", "observation_id": f"o{i}", "tool_name": "get_worker_status",
                  "environment_id": "a-long-registered-environment-identity", "observed_at": f"2026-12-01T00:00:0{i}Z",
                  "arguments": {"environment_id": "a-long-registered-environment-identity", "limit": 100},
                  "result": {"status": "ok", "reachable": bool(i), "count": i, "measurement": float(i)}} for i in range(3)]
        before = deepcopy(tools)
        entries, _ = SupportEvidenceCatalog(None, "owner").build(tools, {"environment_id": tools[0]["environment_id"]})
        built = self.build(tools, entries, confirmed_context={"environment_id": tools[0]["environment_id"]})
        data = json.loads(built.prompt)
        self.assertEqual(data.get("observation_encoding"), "shared-environment-v2")
        self.assertEqual(expanded(data), tools)
        self.assertEqual(tools, before)
        self.assertEqual(expanded(data)[0]["result"], tools[0]["result"])
        self.assertNotIn("environment_id", data["observations"][0])
        size = self.counter.count(canonical_json({k: data[k] for k in ("observations", "observation_encoding", "observation_common_fields", "observation_common_paths", "observation_aliases") if k in data}))
        self.assertEqual(built.metadata["part_sizing_tokens"]["observations"], size)


class ComposeGraphPlanTests(unittest.IsolatedAsyncioTestCase):
    async def test_graph_builds_final_prompt_once_after_all_raw_sources_are_selected(self):
        source = document_observation()
        events, builds = [], []

        class Provider:
            def __init__(self):
                self.actions = iter([{"kind": "retrieve", "query": "worker behavior"}, *[
                    {"kind": "call_tool", "tool_name": "get_worker_status", "arguments": {"environment_id": "env"}}
                    for _ in range(9)], {"kind": "finish", "answer": "compose actual evidence"}])
                self.prompt = None

            async def generate(self, system, prompt, schema):
                return schema.model_validate(next(self.actions))

            async def stream_text(self, system, prompt):
                self.prompt = json.loads(prompt)
                yield "文档只说明该摘录[D1]；最后一次worker采样[O9]。"

        class Retrieval:
            async def search(self, *args, **kwargs):
                return source["hits"]

        class Tools:
            async def call(self, name, arguments):
                return {"status": "ok", "observed_at": "2026-12-01T00:00:00Z", "reachable": True}

        original_build = ContextBuilder.build_compose

        def record_build(builder, **kwargs):
            builds.append(deepcopy(kwargs))
            return original_build(builder, **kwargs)

        model = Provider()
        engine = SupportReActEngine(model, Retrieval(), Tools(), owner_id="owner",
                                   allowed_tools={"get_worker_status"}, counter=QwenSizingCounter.from_directory(DEFAULT_RESOURCE_DIR),
                                   event_hook=lambda kind, payload: events.append((kind, payload)))
        with patch.object(ContextBuilder, "build_compose", record_build):
            result = await engine.run("worker behavior", confirmed_context={"environment_id": "env"}, max_steps=12, max_tool_calls=20)
        self.assertEqual(result.status, "completed")
        self.assertEqual(len(builds), 1)
        self.assertEqual(len(builds[0]["observations"]), 10)
        self.assertEqual(len(builds[0]["evidence_catalog"]), 10)
        self.assertEqual(len(model.prompt["observations"]), 10)
        self.assertEqual(model.prompt["evidence_policy"]["allowed_ids"], ["D1", *[f"O{i}" for i in range(1, 10)]])
        self.assertEqual([r["id"] for r in result.citations], ["D1", "O9"])
        self.assertEqual(model.prompt["observations"][0]["document_ids"], ["D1"])
        metadata = next(payload for kind, payload in events if kind == "context.built" and payload.get("phase") == "compose")
        self.assertEqual(metadata["catalog_selection"]["document_candidate_count"], 1)
        self.assertEqual(metadata["omitted_observation_ids"], [])


if __name__ == "__main__":
    unittest.main()
