"""Independently verify saved review inputs; no DB, inference or human signature."""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

from prepare_support_conflict_index import ROOT, digest, read, write


def verify(bundle, proposals, output):
    sys.path.insert(0, str(ROOT / "tests/live"))
    from supportlab_deadline_variant_check import assert_deadline_recovery
    from supportlab_remaining_variant_check import assert_queue_growth

    from techresearch.support.observation_packages import load_observation_package

    manifest = read(bundle / "manifest.json")
    files = {p.relative_to(bundle).as_posix() for p in bundle.rglob("*") if p.is_file() and p != bundle / "manifest.json"}
    assert set(manifest) == files and all(digest(bundle / p) == value for p, value in manifest.items())
    workbook, suggestions = read(bundle / "review.json"), read(proposals / "proposals.json")
    assert suggestions["source_bundle_sha256"] == digest(bundle / "review.json")
    assert suggestions["human_reviewed"] is False and suggestions["gold_selected"] is False
    original = (ROOT / "data/support-agent/evaluation/candidates-v2.jsonl").read_bytes()
    assert original == (bundle / "original-candidates.jsonl").read_bytes()
    candidates = [json.loads(line) for line in original.decode().splitlines() if line.strip()]
    assert [c["case"] for c in workbook["cases"]] == candidates
    assert [c["case"] for c in suggestions["cases"]] == candidates
    source_ref = read(bundle / "source-packet-reference.json")
    packet = read(Path(source_ref["path"]))
    assert source_ref["sha256"] == digest(Path(source_ref["path"]))
    versions = {v["source_version_id"]: v for v in packet["snapshot"]["versions"]}
    sources = {p.stem: read(p) for p in (bundle / "sources").glob("*.json")}
    assert sources == versions
    for version in sources.values():
        for chunk in version["chunks"]:
            assert version["body"][chunk["start"]:chunk["end"]] == chunk["text"]
    packages, primary, historical, quotes, points = {}, [], 0, 0, 0
    for item, proposal in zip(workbook["cases"], suggestions["cases"], strict=True):
        case_id = item["case"]["id"]
        assert item["review"]["human_reviewed"] is False and item["review"]["reviewer"] is None
        assert [p["point"] for p in proposal["points"]] == item["case"]["required_points"]
        points += len(proposal["points"])
        current = None
        phases = {}
        for material in item["actual_runtime_packages"]:
            directory = bundle / material["path"]
            raw = read(directory / "package.json")
            actual = load_observation_package(directory, owner_id=raw["owner_id"], environment_id=raw["environment_id"])
            assert actual == raw and material["source_sha256"] == digest(directory / "package.json")
            packages[raw["package_id"]] = raw
            phases[material["phase"]] = raw
            if material["phase"] == case_id:
                primary.append(material["task_ids"][-1])
            if material["phase"] == item["evaluation_package_phase"]:
                current = raw
        allowed_observations = {o["observation_id"] for o in current["observations"]} if current else set()
        for old in item["provided_evidence"].get("historical_mcp_packages", []):
            raw = packages[old["package_id"]]
            assert current is not None and old["environment_id"] == current["environment_id"]
            def date(value):
                return datetime.fromisoformat(value.replace("Z", "+00:00"))
            assert date(old["finished_at"]) <= min(date(o["captured_at"]) for o in current["observations"])
            assert old["fingerprint"] == raw["fingerprint"]
            for observation in old["observations"]:
                actual = next(o for o in raw["observations"] if o["observation_id"] == observation["observation_id"])
                assert all(actual[k] == v for k, v in observation.items())
                allowed_observations.add(observation["observation_id"])
            historical += 1
        refs = [*item["suggested_document_references"], *(r for p in proposal["points"] for r in p.get("candidate_references", []))]
        for ref in refs:
            assert sources[ref["source_version_id"]]["body"][ref["start"]:ref["end"]] == ref["quote"]
            quotes += 1
        for point in proposal["points"]:
            assert all(o["observation_id"] in allowed_observations for o in point.get("candidate_observations", []))
        if case_id == "dev-diag-07":
            assert item["evaluation_package_phase"] == case_id + "-growth"
            facts = read(bundle / "reviewer-only" / (case_id + "-growth.json"))
            assert_queue_growth([phases[p] for p in (case_id + "-before", case_id, case_id + "-growth")],
                                [facts["task_id"], facts["additional_task_id"]], facts["actual_envelopes"])
        if case_id == "holdout-diag-10":
            assert item["evaluation_package_phase"] == case_id + "-recovery"
            assert_deadline_recovery(read(bundle / "reviewer-only" / (case_id + "-recovery.json")), current)
    assert len(packages) == 36 and len(set(primary)) == len(primary) == 24 and points == 120
    from run_support_diagnosis_comparison import load_reviewed

    rejected = None
    try:
        load_reviewed(bundle, bundle / "review.json")
    except ValueError as exc:
        rejected = str(exc)
    assert rejected == "human_review_required", rejected
    result = {"status": "passed_saved_material_mechanical_verification", "human_reviewed": False,
        "formal_quality_evaluation": False, "bundle_sha256": digest(bundle / "review.json"),
        "proposals_sha256": digest(proposals / "proposals.json"), "files_hashed": len(manifest),
        "cases": 60, "ai_point_proposals": points, "source_versions": len(sources), "actual_packages": len(packages),
        "independent_primary_tasks": len(primary), "historical_attachments": historical,
        "quote_range_checks_including_duplicates": quotes, "unsigned_rejected_before_configuration": rejected,
        "pending_human_question_interpretation": suggestions["pending_question_interpretation"]}
    write(output, result)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle", type=Path, required=True)
    parser.add_argument("--proposals", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(verify(args.bundle, args.proposals, args.output)))
