"""Pure component checks of catalog selection in the actual graph event."""

import json
import unittest

from techresearch.support.agent import SupportReActEngine


class FixtureCounter:
    tokenizer_id = "fixture-catalog-audit"
    counting_method = "fixture-only-eighth-characters"

    def count(self, value):
        return max(1, len(value) // 8)


class Model:
    def __init__(self, batches=2):
        self.actions = iter([
            {"kind": "retrieve", "query": "first topic"},
            {"kind": "retrieve", "query": "second topic"},
            *([{"kind": "retrieve", "query": "third topic"}] if batches == 3 else []),
            {"kind": "finish", "answer": "summarize available evidence"},
        ])
        self.prompt = None

    async def generate(self, system, prompt, schema):
        return schema.model_validate(next(self.actions))

    async def stream_text(self, system, prompt):
        self.prompt = json.loads(prompt)
        yield "仅说明本轮证据 [D1]。"


class Retrieval:
    def __init__(self, count):
        self.count = count

    async def search(self, owner, query, provider, **kwargs):
        return [
            {"text": "fixture evidence", "citation": {
                "source_version_id": "fixture-version",
                "chunk_id": f"{query}:{index}", "start": 0,
                "end": 16, "quote": "fixture evidence",
            }}
            for index in range(self.count)
        ]


class CatalogAuditGraphTests(unittest.IsolatedAsyncioTestCase):
    async def execute_fixture(self, count, *, batches=2):
        model, events = Model(batches), []
        engine = SupportReActEngine(
            model, Retrieval(count), object(), owner_id="fixture-owner",
            counter=FixtureCounter(), event_hook=lambda kind, payload: events.append((kind, payload)),
        )
        result = await engine.run("解释两个资料主题")
        metadata = next(
            payload for kind, payload in events
            if kind == "context.built" and payload.get("phase") == "compose"
        )
        return model, metadata, result

    async def test_compose_event_records_actual_catalog_selection(self):
        model, metadata, result = await self.execute_fixture(2)
        self.assertIn("catalog_selection", metadata)
        audit = metadata["catalog_selection"]
        self.assertEqual(audit["policy"], "retrieval_round_robin_v1")
        actual = [entry["id"] for entry in model.prompt["evidence_catalog"] if entry["kind"] == "document"]
        self.assertEqual(audit["actual_document_ids"], actual)
        self.assertEqual(audit["post_budget_document_count"], 4)
        self.assertEqual(result.status, "completed")

    async def test_cap_audit_retains_omission_and_partial(self):
        model, metadata, result = await self.execute_fixture(8, batches=3)
        self.assertIn("catalog_selection", metadata)
        audit = metadata["catalog_selection"]
        self.assertEqual(audit["verified_unique_document_count"], 24)
        self.assertEqual(audit["selected_document_count"], 16)
        self.assertEqual(audit["omitted_document_count"], 8)
        self.assertEqual(audit["post_budget_document_count"], 16)
        self.assertEqual(len({entry["observation_id"] for entry in model.prompt["evidence_catalog"]}), 3)
        self.assertEqual(result.status, "partial")


if __name__ == "__main__":
    unittest.main()
