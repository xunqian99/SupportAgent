"""Visible current tool facts must remain citable within the run's tool budget.

Pure component/file checks: no database, provider, network or Lab operations.
"""

import json
import unittest
from copy import deepcopy
from pathlib import Path

from techresearch.support.answer import SupportEvidenceCatalog

ROOT = Path(__file__).resolve().parents[2]
SAVED_F03 = ROOT / "artifacts/support-agent/S6/B07-L6c-qwen4-live-sixth/F03-agent.json"


def observation(index):
    return {
        "kind": "tool", "observation_id": f"current-{index}",
        "environment_id": "test-environment", "observed_at": f"2026-12-01T00:00:{index:02d}Z",
        "tool_name": "get_worker_status", "arguments": {"environment_id": "test-environment"},
        "result": {"status": "ok", "ping_responded": index % 2 == 0},
    }


class RuntimeCatalogCapacityTests(unittest.TestCase):
    def test_saved_f03_latest_visible_worker_is_citable_with_all_other_visible_tools(self):
        saved = json.loads(SAVED_F03.read_text(encoding="utf-8"))
        request = [r for r in saved["model_requests"] if r["method"] == "stream_text"][-1]
        prompt = json.loads(next(m["content"] for m in request["messages"] if m["role"] == "user"))
        tools = [o for o in prompt["observations"] if o["kind"] == "tool"]
        before = deepcopy(tools)
        self.assertEqual(len(tools), 9, "retained public input reproduces the ninth-fact failure")
        self.assertEqual(tools[-1]["tool_name"], "get_worker_status")
        catalog = SupportEvidenceCatalog(object(), "component-owner")
        entries, gaps = catalog.build(tools, prompt["confirmed_context"])
        self.assertEqual({e["observation_id"] for e in entries}, {o["observation_id"] for o in tools})
        self.assertEqual(gaps, [], "valid retained tool facts must not lose citation eligibility")
        latest = next(e for e in entries if e["observation_id"] == tools[-1]["observation_id"])
        self.assertEqual(latest["observed_at"], tools[-1]["observed_at"])
        self.assertEqual(latest["environment_id"], tools[-1]["environment_id"])
        cited, errors = catalog.check_answer(f"该次worker回复情况[{latest['id']}]。", entries)
        self.assertEqual(errors, [])
        self.assertEqual(cited[0]["observation_id"], tools[-1]["observation_id"])
        self.assertEqual(tools, before, "source values and sampling identity cannot be rewritten")

    def test_all_twenty_authorized_current_observations_have_distinct_revalidated_references(self):
        tools = [observation(i) for i in range(20)]
        before = deepcopy(tools)
        catalog = SupportEvidenceCatalog(object(), "component-owner")
        entries, gaps = catalog.build(tools, {"environment_id": "test-environment"})
        self.assertEqual([e["id"] for e in entries], [f"O{i}" for i in range(1, 21)])
        self.assertEqual([e["observation_id"] for e in entries], [o["observation_id"] for o in tools])
        self.assertEqual(gaps, [])
        valid, errors = catalog.revalidate(entries, {"environment_id": "test-environment"})
        self.assertEqual(valid, entries)
        self.assertEqual(errors, [])
        cited, errors = catalog.check_answer("较早采样[O9]，最新采样[O20]。", valid)
        self.assertEqual([c["id"] for c in cited], ["O9", "O20"])
        self.assertEqual([c["observed_at"] for c in cited], [tools[8]["observed_at"], tools[-1]["observed_at"]])
        self.assertEqual(errors, [])
        self.assertEqual(tools, before)
        self.assertTrue(catalog.check_answer("未经提供的观察[O21]。", valid)[1])

    def test_capacity_overflow_remains_an_explicit_gap_and_is_not_called_validation_failure(self):
        tools = [observation(i) for i in range(21)]
        entries, gaps, audit = SupportEvidenceCatalog(object(), "owner").build_with_audit(
            tools, {"environment_id": "test-environment"})
        self.assertEqual(len(entries), 20)
        self.assertEqual(audit["selected_runtime_count"], 20)
        self.assertEqual(audit["omitted_runtime_count"], 1)
        self.assertEqual(audit["omitted_runtimes"][0]["observation_id"], tools[-1]["observation_id"])
        self.assertEqual(audit["omitted_runtimes"][0]["reason_code"], "runtime_limit")
        self.assertTrue(gaps)
        self.assertFalse(any("环境或采样时间" in gap for gap in gaps), "capacity is distinct from invalid provenance")

    def test_invalid_environment_or_timezone_cannot_take_a_slot_from_twenty_valid_facts(self):
        tools = [observation(i) for i in range(20)]
        foreign = {**deepcopy(tools[0]), "observation_id": "foreign", "environment_id": "another-environment"}
        naive = {**deepcopy(tools[0]), "observation_id": "naive-time", "observed_at": "2026-12-01T00:00:00"}
        entries, gaps, audit = SupportEvidenceCatalog(object(), "owner").build_with_audit(
            [foreign, naive, *tools], {"environment_id": "test-environment"})
        self.assertEqual([e["observation_id"] for e in entries], [o["observation_id"] for o in tools])
        self.assertEqual(audit["rejected_runtime_count"], 2)
        self.assertEqual(audit["omitted_runtime_count"], 0)
        self.assertTrue(all(v["reason_code"] == "runtime_invalid" for v in audit["rejected_runtimes"]))
        self.assertTrue(gaps, "invalid scope/time must continue blocking complete evidence")


if __name__ == "__main__":
    unittest.main()
