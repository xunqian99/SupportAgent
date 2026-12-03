"""Pure component/file cases for bounded cross-retrieval citation selection.

These unittest cases never create database sessions or call a model. Saved
browser hits are public input; component validation does not claim provenance.
"""

import json
import unittest
from copy import deepcopy
from pathlib import Path

from techresearch.support.answer import SupportEvidenceCatalog

ROOT = Path(__file__).resolve().parents[2]
SAVED_BROWSER = ROOT / "output/playwright/support-bailian-v14-first/execution-4.json"


def hit(name, *, start=0, quote=None):
    quote = quote or f"Public source {name}"
    return {"citation": {"source_version_id": "component-version", "artifact_id": None,
                         "chunk_id": name, "start": start, "end": start + len(quote),
                         "quote": quote, "page": None}}


def batch(name, count):
    return {"kind": "retrieval", "observation_id": name,
            "hits": [hit(f"{name}-{index}") for index in range(count)]}


class DocumentProbeCatalog(SupportEvidenceCatalog):
    """Expose candidate validation order, without saved-source/DB claims."""

    def __init__(self):
        super().__init__(None, "component-owner")
        self.checked = []

    def _document(self, candidate):
        self.checked.append(candidate["citation"]["chunk_id"])
        if candidate.get("invalid"):
            raise ValueError("private validation detail must never enter audit")
        return super()._document(candidate)


class CatalogSelectionBehaviorTests(unittest.TestCase):
    def test_later_retrieval_shares_slots_with_first_eight(self):
        observations = [batch("old", 8), batch("new", 8)]
        before = deepcopy(observations)
        catalog = DocumentProbeCatalog()
        entries, gaps = catalog.build(observations, {})
        self.assertEqual([entry["citation"]["chunk_id"] for entry in entries],
                         [value for index in range(8)
                          for value in (f"new-{index}", f"old-{index}")])
        self.assertEqual(gaps, [], "all sixteen distinct documents fit the new catalog")
        self.assertEqual(len(catalog.checked), 16, "all candidates still need validation")
        self.assertEqual(observations, before)

    def test_saved_browser_second_topic_is_present_in_bounded_catalog(self):
        saved = json.loads(SAVED_BROWSER.read_text(encoding="utf-8"))
        observations = [event["payload"] for event in saved["events"]
                        if event["type"] == "observation.recorded"
                        and event["payload"].get("kind") == "retrieval"]
        self.assertEqual([len(item["hits"]) for item in observations], [8, 8])
        expected = [observations[group]["hits"][rank]["citation"]["chunk_id"]
                    for rank in range(8) for group in (1, 0)]
        entries, gaps = SupportEvidenceCatalog(None, "component-owner").build(observations, {})
        self.assertEqual([entry["citation"]["chunk_id"] for entry in entries], expected)
        self.assertEqual({entry["observation_id"] for entry in entries},
                         {observation["observation_id"] for observation in observations})
        self.assertTrue(any("expires=" in entry["citation"]["quote"] for entry in entries))
        self.assertEqual(gaps, [])
        self.assertTrue(all(entry["citation"]["position_verified"] is False for entry in entries))

    def test_three_batches_rotate_from_latest_with_original_rank(self):
        entries, gaps = SupportEvidenceCatalog(None, "owner").build(
            [batch("first", 3), batch("second", 3), batch("third", 3)], {})
        self.assertEqual([entry["citation"]["chunk_id"] for entry in entries],
                         ["third-0", "second-0", "first-0", "third-1", "second-1",
                          "first-1", "third-2", "second-2", "first-2"])
        self.assertEqual(gaps, [])

    def test_single_batch_keeps_original_rank_and_seventeenth_stays_a_gap(self):
        for count in (16, 17):
            with self.subTest(count=count):
                entries, gaps = SupportEvidenceCatalog(None, "owner").build([batch("one", count)], {})
                self.assertEqual([entry["citation"]["chunk_id"] for entry in entries],
                                 [f"one-{index}" for index in range(16)])
                self.assertEqual([entry["id"] for entry in entries], [f"D{i}" for i in range(1, 17)])
                self.assertEqual(bool(gaps), count == 17)

    def test_duplicate_is_validated_each_time_and_keeps_latest_valid_source(self):
        original = hit("same")
        observations = [{"kind": "retrieval", "observation_id": f"source-{index}",
                         "hits": [deepcopy(original)]} for index in range(9)]
        catalog = DocumentProbeCatalog()
        entries, gaps = catalog.build(observations, {})
        self.assertEqual(len(catalog.checked), 9)
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["observation_id"], "source-8")
        self.assertEqual(gaps, [])

    def test_invalid_duplicate_cannot_steal_valid_source(self):
        first = {"kind": "retrieval", "observation_id": "valid", "hits": [hit("same")]}
        second = deepcopy(first)
        second["observation_id"] = "invalid-later"
        second["hits"][0]["invalid"] = True
        catalog = DocumentProbeCatalog()
        entries, gaps = catalog.build([first, second], {})
        self.assertEqual(catalog.checked, ["same", "same"])
        self.assertEqual(entries[0]["observation_id"], "valid")
        self.assertTrue(gaps)

    def test_distinct_ranges_of_one_chunk_are_not_duplicates(self):
        observations = [{"kind": "retrieval", "observation_id": "ranges", "hits": [
            hit("same", start=0, quote="alpha"), hit("same", start=5, quote="beta")]}]
        entries, gaps = SupportEvidenceCatalog(None, "owner").build(observations, {})
        self.assertEqual(len(entries), 2)
        self.assertEqual(gaps, [])

    def test_tool_samples_keep_tool_budget_capacity_and_numbering(self):
        observations = [{"kind": "tool", "observation_id": f"tool-{i}", "environment_id": "env",
                         "observed_at": "2026-12-01T00:00:00Z", "tool_name": "get_worker_status"}
                        for i in range(21)]
        entries, gaps = SupportEvidenceCatalog(None, "owner").build(observations, {"environment_id": "env"})
        self.assertEqual([entry["id"] for entry in entries], [f"O{i}" for i in range(1, 21)])
        self.assertEqual([entry["observation_id"] for entry in entries], [f"tool-{i}" for i in range(20)])
        self.assertTrue(gaps)

    def test_validation_still_checks_candidates_beyond_capacity(self):
        observations = [batch("first", 16), batch("last", 1)]
        observations[-1]["hits"][0]["invalid"] = True
        catalog = DocumentProbeCatalog()
        entries, gaps = catalog.build(observations, {})
        self.assertEqual(len(catalog.checked), 17)
        self.assertEqual(len(entries), 16)
        self.assertTrue(gaps)

    def test_missing_observation_identity_remains_a_gap(self):
        observation = batch("absent", 1)
        del observation["observation_id"]
        catalog = DocumentProbeCatalog()
        entries, gaps = catalog.build([observation], {})
        self.assertEqual(entries, [])
        self.assertEqual(catalog.checked, [])
        self.assertTrue(gaps)


class CatalogSelectionAuditTests(unittest.TestCase):
    def test_audit_counts_selected_omitted_and_verified_candidates(self):
        catalog = DocumentProbeCatalog()
        entries, gaps, audit = catalog.build_with_audit([batch("old", 9), batch("new", 9)], {})
        self.assertEqual(audit["policy"], "retrieval_round_robin_v1")
        self.assertEqual(audit["document_candidate_count"], 18)
        self.assertEqual(audit["verified_document_candidate_count"], 18)
        self.assertEqual(audit["verified_unique_document_count"], 18)
        self.assertEqual(audit["selected_document_count"], 16)
        self.assertEqual(audit["omitted_document_count"], 2)
        self.assertEqual(audit["rejected_document_count"], 0)
        self.assertEqual([item["catalog_id"] for item in audit["selected_documents"]],
                         [entry["id"] for entry in entries])
        self.assertTrue(all(item["reason_code"] == "document_limit"
                            for item in audit["omitted_documents"]))
        self.assertTrue(gaps)

    def test_audit_preserves_valid_duplicate_sources_and_rejected_later_source(self):
        old = {"kind": "retrieval", "observation_id": "old", "hits": [hit("same")]}
        new = {**deepcopy(old), "observation_id": "new"}
        invalid = {**deepcopy(old), "observation_id": "invalid"}
        invalid["hits"][0]["invalid"] = True
        entries, gaps, audit = DocumentProbeCatalog().build_with_audit([old, new, invalid], {})
        self.assertEqual(entries[0]["observation_id"], "new")
        self.assertEqual(audit["duplicate_document_count"], 1)
        self.assertEqual(audit["rejected_document_count"], 1)
        self.assertEqual(audit["omitted_document_count"], 0)
        self.assertEqual([source["observation_id"]
                          for source in audit["selected_documents"][0]["sources"]], ["old", "new"])
        rejected = audit["rejected_documents"][0]
        self.assertEqual(rejected["observation_id"], "invalid")
        self.assertEqual(rejected["reason_code"], "document_invalid")
        self.assertTrue(gaps)

    def test_audit_does_not_include_quote_query_or_exception_body(self):
        quote = "DO_NOT_COPY_PUBLIC_TEXT_INTO_SELECTION_AUDIT"
        observation = {"kind": "retrieval", "observation_id": "source",
                       "query": "DO_NOT_COPY_QUERY_INTO_SELECTION_AUDIT",
                       "hits": [hit("good", quote=quote), {**hit("bad", quote=quote), "invalid": True}]}
        _, _, audit = DocumentProbeCatalog().build_with_audit([observation], {})
        encoded = json.dumps(audit)
        self.assertNotIn(quote, encoded)
        self.assertNotIn(observation["query"], encoded)
        self.assertNotIn("private validation detail", encoded)
        self.assertEqual(len(audit["selected_documents"][0]["identity"]["quote_sha256"]), 64)

    def test_build_still_has_exactly_two_compatible_return_values(self):
        observations = [batch("old", 5), batch("new", 5)]
        legacy = SupportEvidenceCatalog(None, "owner").build(observations, {})
        detailed = SupportEvidenceCatalog(None, "owner").build_with_audit(observations, {})
        self.assertEqual(len(legacy), 2)
        self.assertEqual(legacy, detailed[:2])

    def test_shared_fragment_has_latest_source_even_when_selected_on_old_batch_turn(self):
        old = {"kind": "retrieval", "observation_id": "old",
               "hits": [hit("shared"), hit("old-only")]}
        new = {"kind": "retrieval", "observation_id": "new",
               "hits": [hit("new-only"), hit("shared")]}
        entries, gaps, audit = DocumentProbeCatalog().build_with_audit([old, new], {})
        self.assertEqual([entry["citation"]["chunk_id"] for entry in entries],
                         ["new-only", "shared", "old-only"])
        self.assertEqual(entries[1]["observation_id"], "new")
        self.assertEqual([item["observation_id"]
                          for item in audit["selected_documents"][1]["sources"]], ["old", "new"])
        self.assertEqual(gaps, [])

    def test_all_invalid_candidates_remain_rejected_not_capacity_omissions(self):
        observation = batch("invalid", 9)
        for candidate in observation["hits"]:
            candidate["invalid"] = True
        catalog = DocumentProbeCatalog()
        entries, gaps, audit = catalog.build_with_audit([observation], {})
        self.assertEqual(len(catalog.checked), 9)
        self.assertEqual(entries, [])
        self.assertEqual(audit["verified_unique_document_count"], 0)
        self.assertEqual(audit["omitted_document_count"], 0)
        self.assertEqual(audit["rejected_document_count"], 9)
        self.assertTrue(gaps)

    def test_runtime_audit_preserves_numbering_and_legacy_mixed_kind_order(self):
        def runtime(index):
            return {"kind": "tool", "observation_id": f"runtime-{index}", "environment_id": "env",
                    "observed_at": "2026-12-01T00:00:00Z", "tool_name": "get_worker_status"}

        observations = [runtime(0), batch("docs", 1), *[runtime(i) for i in range(1, 21)]]
        entries, gaps, audit = SupportEvidenceCatalog(None, "owner").build_with_audit(
            observations, {"environment_id": "env"})
        self.assertEqual([entry["id"] for entry in entries],
                         ["O1", "D1", *[f"O{i}" for i in range(2, 21)]])
        self.assertEqual(audit["selected_runtime_count"], 20)
        self.assertEqual(audit["omitted_runtime_count"], 1)
        self.assertEqual(audit["rejected_runtime_count"], 0)
        self.assertEqual(audit["omitted_runtimes"][0]["reason_code"], "runtime_limit")
        self.assertTrue(gaps)

    def test_distinct_quote_identity_and_missing_source_are_auditable(self):
        observation = {"kind": "retrieval", "observation_id": "same-chunk",
                       "hits": [hit("chunk", quote="alpha"), hit("chunk", quote="bravo")]}
        entries, gaps, audit = SupportEvidenceCatalog(None, "owner").build_with_audit(
            [observation, {"kind": "retrieval", "hits": [hit("missing-source")]}], {})
        self.assertEqual(len(entries), 2)
        identities = [item["identity"] for item in audit["selected_documents"]]
        self.assertNotEqual(identities[0]["quote_sha256"], identities[1]["quote_sha256"])
        self.assertEqual(audit["missing_observation_count"], 1)
        self.assertEqual(audit["missing_observations"][0]["reason_code"], "missing_observation_id")
        self.assertTrue(gaps)


if __name__ == "__main__":
    unittest.main()
