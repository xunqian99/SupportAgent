"""L5c manual review/gold validation contract.

The fixture is the real unsigned L4e packet saved by the read-only acceptance.
These tests never sign it, call a model, or connect to PostgreSQL; they exercise
the mechanical boundary a human-edited packet must pass before formal freeze.
"""

from __future__ import annotations

import hashlib
import json
from copy import deepcopy
from pathlib import Path

import pytest

from techresearch.support.review_finalize import validate_reviewed_packet, write_reviewed_packet

ROOT = Path(__file__).resolve().parents[2]
SOURCE_PACKET = ROOT / "artifacts/support-agent/S6/B07-L4e-current-review-first/service-review-36/packet.json"


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                    separators=(",", ":"), allow_nan=False).encode("utf-8")).hexdigest()


def gold_for(case, packet):
    target = case["source_bindings"][0]["targets"][0]
    version = next(row for row in packet["snapshot"]["versions"]
                   if row["source_version_id"] == target["source_version_id"])
    chunk = version["chunks"][0]
    return {
        "source_id": version["source_id"],
        "source_version_id": version["source_version_id"],
        "artifact_id": version["artifacts"]["parsed"]["id"],
        "chunk_id": chunk["id"],
        "start": chunk["start"], "end": chunk["end"],
        "quote": chunk["text"], "page": chunk["page"],
        "provenance": deepcopy(chunk["provenance"]),
        "position_verified": True,
    }


@pytest.fixture
def unsigned_packet():
    return json.loads(SOURCE_PACKET.read_text(encoding="utf-8"))


def reviewed_packet(unsigned_packet):
    """Build an explicitly synthetic reviewer fixture, never a real signature."""
    packet = deepcopy(unsigned_packet)
    packet["schema_version"] = "support-reviewed-packet-v1"
    packet["source_packet_fingerprint"] = unsigned_packet["fingerprint"]
    packet["status"] = "reviewed"
    packet["human_reviewed"] = True
    for case in packet["cases"]:
        case["human_reviewed"] = True
        case["reviewer"] = "fixture-human-reviewer"
        case["reviewed_at"] = "2026-11-29T14:00:00+00:00"
        case["review_notes"] = "Synthetic test declaration; does not establish semantic support."
        if case["category"] == "doc_qa":
            binding = gold_for(case, packet)
            case["gold_bindings"] = [binding]
            case["expected_chunk_ids"] = [binding["chunk_id"]]
            case["review_decision"] = "supported"
            case["point_reviews"] = [
                {"point": point, "chunk_ids": [binding["chunk_id"]], "gap": ""}
                for point in case["required_points"]
            ]
        else:
            case["gold_bindings"] = []
            case["expected_chunk_ids"] = []
            case["review_decision"] = (
                "unanswerable" if case["category"] == "unanswerable" else "insufficient_evidence"
            )
            case["point_reviews"] = [
                {"point": point, "chunk_ids": [], "gap": "Synthetic fixture preserves missing evidence."}
                for point in case["required_points"]
            ]
    packet.pop("fingerprint", None)
    packet["fingerprint"] = digest({key: value for key, value in packet.items() if key != "fingerprint"})
    return packet


def test_unreviewed_packet_cannot_be_treated_as_formal_review(unsigned_packet):
    with pytest.raises(ValueError):
        validate_reviewed_packet(unsigned_packet, source_packet=unsigned_packet)


def test_reviewed_doc_and_unanswerable_cases_validate_without_auto_signing(unsigned_packet):
    packet = reviewed_packet(unsigned_packet)
    before = deepcopy(packet)
    validated = validate_reviewed_packet(packet, source_packet=unsigned_packet)
    assert validated == packet == before
    assert all(case["human_reviewed"] is True for case in validated["cases"])
    assert all(case["reviewer"] == "fixture-human-reviewer" for case in validated["cases"])
    assert all(case["gold_bindings"] or case["category"] in {"unanswerable", "conflict"}
               for case in validated["cases"])


@pytest.mark.parametrize("field", ["reviewer", "reviewed_at"])
def test_each_case_requires_explicit_human_reviewer_metadata(unsigned_packet, field):
    packet = reviewed_packet(unsigned_packet)
    packet["cases"][0][field] = None
    packet["fingerprint"] = digest({key: value for key, value in packet.items() if key != "fingerprint"})
    with pytest.raises(ValueError):
        validate_reviewed_packet(packet, source_packet=unsigned_packet)


@pytest.mark.parametrize("mutation", ["quote", "start", "end", "page", "provenance", "source_version_id", "artifact_id"])
def test_gold_must_match_current_snapshot_unicode_location_and_provenance(unsigned_packet, mutation):
    packet = reviewed_packet(unsigned_packet)
    binding = packet["cases"][0]["gold_bindings"][0]
    if mutation == "quote":
        binding["quote"] += " altered"
    elif mutation == "start":
        binding["start"] += 1
    elif mutation == "end":
        binding["end"] += 1
    elif mutation == "page":
        binding["page"] = (binding["page"] or 0) + 1
    elif mutation == "provenance":
        binding["provenance"] = [{"altered": True}]
    elif mutation == "source_version_id":
        binding["source_version_id"] = "wrong-version"
    else:
        binding["artifact_id"] = "wrong-artifact"
    packet["fingerprint"] = digest({key: value for key, value in packet.items() if key != "fingerprint"})
    with pytest.raises(ValueError):
        validate_reviewed_packet(packet, source_packet=unsigned_packet)


@pytest.mark.parametrize("mutation", ["duplicate", "expected_mismatch", "unknown_chunk"])
def test_gold_bindings_are_unique_and_must_match_expected_chunk_ids(unsigned_packet, mutation):
    packet = reviewed_packet(unsigned_packet)
    case = packet["cases"][0]
    if mutation == "duplicate":
        case["gold_bindings"].append(deepcopy(case["gold_bindings"][0]))
    elif mutation == "expected_mismatch":
        case["expected_chunk_ids"] = []
    else:
        case["gold_bindings"][0]["chunk_id"] = "not-in-snapshot"
    packet["fingerprint"] = digest({key: value for key, value in packet.items() if key != "fingerprint"})
    with pytest.raises(ValueError):
        validate_reviewed_packet(packet, source_packet=unsigned_packet)


def test_diagnosis_case_cannot_be_smuggled_into_retrieval_review(unsigned_packet):
    packet = reviewed_packet(unsigned_packet)
    diagnosis = deepcopy(packet["cases"][0])
    diagnosis["id"] = "diagnosis-smuggled"
    diagnosis["category"] = "diagnosis"
    packet["cases"].append(diagnosis)
    packet["selection"]["input_case_ids"].append(diagnosis["id"])
    packet["selection"]["selected_case_ids"].append(diagnosis["id"])
    packet["selection"]["excluded_case_ids"].remove(packet["selection"]["excluded_case_ids"][0])
    packet["fingerprint"] = digest({key: value for key, value in packet.items() if key != "fingerprint"})
    with pytest.raises(ValueError):
        validate_reviewed_packet(packet, source_packet=unsigned_packet)


@pytest.mark.parametrize("change", ["unknown_field", "nan", "top_status"])
def test_reviewed_packet_rejects_unknown_or_nonfinite_or_inconsistent_state(unsigned_packet, change):
    packet = reviewed_packet(unsigned_packet)
    if change == "unknown_field":
        packet["untrusted_extension"] = "must not be ignored"
    elif change == "nan":
        packet["cases"][0]["coverage_notes"] = [float("nan")]
    else:
        packet["status"] = "unreviewed"
    if change != "nan":
        packet["fingerprint"] = digest({key: value for key, value in packet.items() if key != "fingerprint"})
    with pytest.raises(ValueError):
        validate_reviewed_packet(packet, source_packet=unsigned_packet)


def test_reviewed_writer_publishes_complete_packet_without_overwriting(tmp_path, unsigned_packet):
    packet = reviewed_packet(unsigned_packet)
    output = write_reviewed_packet(packet, tmp_path / "reviewed", source_packet=unsigned_packet)
    assert output == tmp_path / "reviewed"
    assert {path.name for path in output.iterdir()} == {"packet.json", "review.md", "manifest.json"}
    assert json.loads((output / "packet.json").read_text(encoding="utf-8")) == packet
    with pytest.raises(FileExistsError):
        write_reviewed_packet(packet, output, source_packet=unsigned_packet)

