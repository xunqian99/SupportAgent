"""Saved official examples must provide names, definitions and limits together.

File/tokenizer-only business cases. No remote document fetch, DB or model calls.
"""

import json
import unittest
from pathlib import Path

from techresearch.support.chunking import split_document
from techresearch.support.parsers import ParsedDocument
from techresearch.support.tokenization import DEFAULT_RESOURCE_DIR, QwenSizingCounter

ROOT = Path(__file__).resolve().parents[2]
SOURCES = ROOT / "artifacts/support-agent/S6/B07-L6a-prepare-second/sources"


class SavedSectionContextTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.counter = QwenSizingCounter.from_directory(DEFAULT_RESOURCE_DIR)

    def source(self, version):
        paths = list(SOURCES.glob(f"*/*/{version}/parsed.json"))
        self.assertEqual(len(paths), 1)
        return ParsedDocument.model_validate(json.loads(paths[0].read_text(encoding="utf-8")))

    def chunks(self, document):
        return split_document(document, counter=self.counter, context_policy="section_window_v1")

    def assert_saved_chunk(self, document, chunk):
        self.assertEqual(document.body[chunk.start:chunk.end], chunk.text)
        self.assertLessEqual(len(chunk.text), 2000)
        self.assertLessEqual(chunk.token_count, 512)
        self.assertEqual(self.counter.count(chunk.embedding_text), chunk.token_count)

    def test_result_expiry_name_default_units_backend_and_beat_conditions_share_a_real_chunk(self):
        document = self.source("0d1b50b1-6ef5-4659-9032-4713ccab1171")
        matches = [c for c in self.chunks(document) if "result_expires" in c.text and "Default:" in c.text]
        self.assertTrue(matches, "setting name and its default are currently isolated chunks")
        chunk = matches[0]
        self.assertIn("timedelta", chunk.text)
        self.assertIn("celery beat", chunk.text)
        self.assertIn("database", chunk.text)
        self.assertIn("filesystem", chunk.text)
        self.assertIn("backend", chunk.text)
        self.assert_saved_chunk(document, chunk)
        self.assertGreaterEqual(len(chunk.source_block_ids), 8)

    def test_active_queue_definition_and_destination_example_share_its_original_section(self):
        document = self.source("c82ba9ee-9ba7-452d-b0eb-8b39f2db78d8")
        matches = [c for c in self.chunks(document) if "active_queues" in c.text and "destination" in c.text]
        self.assertTrue(matches, "an isolated inspect command cannot establish its return meaning")
        chunk = next(c for c in matches if "queues" in c.text and "consum" in c.text)
        self.assertIn("inspect active_queues", chunk.text)
        self.assert_saved_chunk(document, chunk)

    def test_expiration_definition_and_revoked_disposition_share_actual_contiguous_text(self):
        document = self.source("0b1754e2-d9d1-41ef-aaa1-f1c1c5a3958e")
        matches = [c for c in self.chunks(document) if "expires" in c.text and "REVOKED" in c.text]
        self.assertTrue(matches, "an expiration syntax example alone cannot establish expired-task handling")
        self.assertIn("datetime", matches[0].text)
        self.assert_saved_chunk(document, matches[0])

    def test_manual_routing_preserves_producer_mapping_and_worker_selection_in_one_bounded_window(self):
        document = self.source("2fe3ee1b-aa49-4761-83e9-808b71269f72")
        matches = [c for c in self.chunks(document) if "task_routes" in c.text and "-Q" in c.text]
        self.assertTrue(matches, "producer routing and consumer selection were split across isolated fragments")
        for chunk in matches:
            self.assert_saved_chunk(document, chunk)
            self.assertIn("routing", " / ".join(chunk.heading_path).lower())


if __name__ == "__main__":
    unittest.main()
