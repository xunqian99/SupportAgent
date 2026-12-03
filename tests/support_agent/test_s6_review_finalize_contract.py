"""Original-bound manual review contracts; reviewer statements here are fixtures.

No real packet, candidate, human signature, or database is changed by this file.
The source snapshots supply position data only, never a claim of semantic gold.
"""

from __future__ import annotations

from copy import deepcopy

import pytest

from techresearch.support.review_finalize import validate_reviewed_packet, write_reviewed_packet

from .test_s6_review_finalize import digest, reviewed_packet
from .test_s6_review_finalize import unsigned_packet as unsigned_packet


def resign(packet):
    packet["fingerprint"] = digest({key: value for key, value in packet.items() if key != "fingerprint"})
    return packet


def binding_for_version(version, chunk=None):
    chunk = version["chunks"][0] if chunk is None else chunk
    return {
        "source_id": version["source_id"], "source_version_id": version["source_version_id"],
        "artifact_id": version["artifacts"]["parsed"]["id"], "chunk_id": chunk["id"],
        "start": chunk["start"], "end": chunk["end"], "quote": chunk["text"],
        "page": chunk["page"], "provenance": deepcopy(chunk["provenance"]), "position_verified": True,
    }


def set_gold(case, bindings):
    case["gold_bindings"] = bindings
    case["expected_chunk_ids"] = [binding["chunk_id"] for binding in bindings]
    case["point_reviews"] = [
        {"point": point, "chunk_ids": list(case["expected_chunk_ids"]), "gap": ""}
        for point in case["required_points"]
    ]


def test_review_requires_an_independently_supplied_unsigned_original(unsigned_packet, tmp_path):
    packet = reviewed_packet(unsigned_packet)
    with pytest.raises(ValueError):
        validate_reviewed_packet(packet)
    with pytest.raises(ValueError):
        write_reviewed_packet(packet, tmp_path / "missing-original")
    assert not (tmp_path / "missing-original").exists()


@pytest.mark.parametrize("mutation", ["missing", "wrong", "reviewed-source"])
def test_source_fingerprint_and_source_unsigned_state_are_required(unsigned_packet, mutation):
    packet = reviewed_packet(unsigned_packet)
    source = deepcopy(unsigned_packet)
    if mutation == "missing":
        packet.pop("source_packet_fingerprint")
    elif mutation == "wrong":
        packet["source_packet_fingerprint"] = "0" * 64
    else:
        source = deepcopy(packet)
    resign(packet)
    with pytest.raises(ValueError):
        validate_reviewed_packet(packet, source_packet=source)


@pytest.mark.parametrize("field", ["question", "required_points", "family", "coverage_notes"])
def test_resigning_edits_cannot_change_the_original_case_contract(unsigned_packet, field):
    packet = reviewed_packet(unsigned_packet)
    case = packet["cases"][0]
    if field == "required_points":
        case[field] = [*case[field], "Fixture-added requirement"]
        case["point_reviews"].append({"point": case[field][-1],
                                      "chunk_ids": case["expected_chunk_ids"], "gap": ""})
    elif field == "coverage_notes":
        case[field] = ["Replacement fixture coverage statement"]
    else:
        case[field] += "-fixture-altered"
    resign(packet)
    with pytest.raises(ValueError):
        validate_reviewed_packet(packet, source_packet=unsigned_packet)


@pytest.mark.parametrize("schema", ["support-current-review-packet-v1", "support-reviewed-packet-v0", None])
def test_only_explicit_reviewed_schema_is_accepted(unsigned_packet, schema):
    packet = reviewed_packet(unsigned_packet)
    packet["schema_version"] = schema
    resign(packet)
    with pytest.raises(ValueError):
        validate_reviewed_packet(packet, source_packet=unsigned_packet)


@pytest.mark.parametrize("field", ["review_decision", "review_notes", "point_reviews"])
def test_case_review_declarations_are_required_without_defaults(unsigned_packet, field):
    packet = reviewed_packet(unsigned_packet)
    del packet["cases"][0][field]
    resign(packet)
    with pytest.raises(ValueError):
        validate_reviewed_packet(packet, source_packet=unsigned_packet)


@pytest.mark.parametrize("value", [None, "", " ", "approved", True, []])
def test_review_decision_is_a_strict_known_string(unsigned_packet, value):
    packet = reviewed_packet(unsigned_packet)
    packet["cases"][0]["review_decision"] = value
    resign(packet)
    with pytest.raises(ValueError):
        validate_reviewed_packet(packet, source_packet=unsigned_packet)


@pytest.mark.parametrize("malformed", [None, {}, [], "chunk-id", {"source_id": "missing-chunk-id"}])
def test_malformed_gold_entries_raise_validation_errors_without_key_errors(unsigned_packet, malformed):
    packet = reviewed_packet(unsigned_packet)
    packet["cases"][0]["gold_bindings"] = [deepcopy(malformed)]
    resign(packet)
    with pytest.raises(ValueError):
        validate_reviewed_packet(packet, source_packet=unsigned_packet)


def test_existing_corpus_source_outside_this_questions_bindings_is_rejected(unsigned_packet):
    packet = reviewed_packet(unsigned_packet)
    case = packet["cases"][0]
    allowed = {target["source_version_id"] for group in case["source_bindings"]
               for target in group["targets"]}
    other = next(version for version in packet["snapshot"]["versions"]
                 if version["source_version_id"] not in allowed)
    set_gold(case, [binding_for_version(other)])
    resign(packet)
    with pytest.raises(ValueError):
        validate_reviewed_packet(packet, source_packet=unsigned_packet)


@pytest.mark.parametrize("field,value", [
    ("source_id", []), ("source_version_id", {}), ("artifact_id", True), ("chunk_id", []),
    ("start", False), ("end", 1.0), ("page", True), ("page", 1.0),
])
def test_gold_identity_and_position_values_use_strict_types(unsigned_packet, field, value):
    packet = reviewed_packet(unsigned_packet)
    packet["cases"][0]["gold_bindings"][0][field] = value
    resign(packet)
    with pytest.raises(ValueError):
        validate_reviewed_packet(packet, source_packet=unsigned_packet)


@pytest.mark.parametrize("edge", ["leading", "trailing"])
def test_meaningful_quotes_can_preserve_original_whitespace(unsigned_packet, edge):
    packet = reviewed_packet(unsigned_packet)
    case = packet["cases"][0]
    target_id = case["source_bindings"][0]["targets"][0]["source_version_id"]
    version = next(row for row in packet["snapshot"]["versions"]
                   if row["source_version_id"] == target_id)
    chunk = next(chunk for chunk in version["chunks"]
                 if "\n" in chunk["text"][1:-1]
                 and chunk["text"][:chunk["text"].index("\n", 1)].strip()
                 and chunk["text"][chunk["text"].index("\n", 1) + 1:].strip())
    binding = binding_for_version(version, chunk)
    set_gold(case, [binding])
    text = binding["quote"]
    newline = text.index("\n", 1)
    if edge == "leading":
        binding["start"] += newline
    else:
        binding["end"] = binding["start"] + newline + 1
    binding["quote"] = version["body"][binding["start"]:binding["end"]]
    assert binding["quote"].strip() and binding["quote"] != binding["quote"].strip()
    resign(packet)
    assert validate_reviewed_packet(packet, source_packet=unsigned_packet) == packet


@pytest.mark.parametrize("mutation", ["missing", "extra", "reordered", "unknown-chunk", "duplicate-chunk", "unknown-field"])
def test_point_reviews_cover_exact_original_points_and_only_this_questions_gold(unsigned_packet, mutation):
    packet = reviewed_packet(unsigned_packet)
    case = packet["cases"][0]
    points = case["point_reviews"]
    if mutation == "missing":
        points.pop()
    elif mutation == "extra":
        points.append(deepcopy(points[0]))
    elif mutation == "reordered":
        assert len(points) > 1
        points[0], points[1] = points[1], points[0]
    elif mutation == "unknown-chunk":
        points[0]["chunk_ids"] = ["not-this-case-gold"]
    elif mutation == "duplicate-chunk":
        points[0]["chunk_ids"] *= 2
    else:
        points[0]["untrusted_extension"] = True
    resign(packet)
    with pytest.raises(ValueError):
        validate_reviewed_packet(packet, source_packet=unsigned_packet)


def test_supported_doc_cannot_hide_a_required_point_gap(unsigned_packet):
    packet = reviewed_packet(unsigned_packet)
    packet["cases"][0]["point_reviews"][0] = {
        "point": packet["cases"][0]["required_points"][0], "chunk_ids": [], "gap": "Missing fixture evidence",
    }
    resign(packet)
    with pytest.raises(ValueError):
        validate_reviewed_packet(packet, source_packet=unsigned_packet)


def test_incomplete_document_review_preserves_partial_evidence_and_gap(unsigned_packet):
    packet = reviewed_packet(unsigned_packet)
    case = packet["cases"][0]
    case["review_decision"] = "insufficient_evidence"
    case["point_reviews"][0]["gap"] = "Fixture evidence covers only part of this requirement."
    resign(packet)
    assert validate_reviewed_packet(packet, source_packet=unsigned_packet) == packet


def test_insufficient_evidence_requires_an_explicit_point_gap(unsigned_packet):
    packet = reviewed_packet(unsigned_packet)
    packet["cases"][0]["review_decision"] = "insufficient_evidence"
    resign(packet)
    with pytest.raises(ValueError):
        validate_reviewed_packet(packet, source_packet=unsigned_packet)


@pytest.mark.parametrize("mutation", ["wrong-decision", "gold", "missing-gap"])
def test_unanswerable_review_cannot_be_mislabeled_as_supported_or_given_gold(unsigned_packet, mutation):
    packet = reviewed_packet(unsigned_packet)
    case = next(case for case in packet["cases"] if case["category"] == "unanswerable")
    if mutation == "wrong-decision":
        case["review_decision"] = "supported"
    elif mutation == "missing-gap":
        case["point_reviews"][0]["gap"] = ""
    else:
        target_id = case["source_bindings"][0]["targets"][0]["source_version_id"]
        version = next(row for row in packet["snapshot"]["versions"]
                       if row["source_version_id"] == target_id)
        set_gold(case, [binding_for_version(version)])
    resign(packet)
    with pytest.raises(ValueError):
        validate_reviewed_packet(packet, source_packet=unsigned_packet)


def test_conflict_review_requires_at_least_two_version_evidence_positions(unsigned_packet):
    packet = reviewed_packet(unsigned_packet)
    case = next(case for case in packet["cases"] if case["category"] == "conflict")
    targets = case["source_bindings"][0]["targets"]
    versions = {row["source_version_id"]: row for row in packet["snapshot"]["versions"]}
    case["review_decision"] = "conflict"
    set_gold(case, [binding_for_version(versions[targets[0]["source_version_id"]])])
    resign(packet)
    with pytest.raises(ValueError):
        validate_reviewed_packet(packet, source_packet=unsigned_packet)

    # These are real snapshot positions under two allowed versions, but their
    # conflict semantics are deliberately synthetic declarations in this test.
    set_gold(case, [binding_for_version(versions[target["source_version_id"]]) for target in targets[:2]])
    assert len({gold["source_version_id"] for gold in case["gold_bindings"]}) == 2
    resign(packet)
    assert validate_reviewed_packet(packet, source_packet=unsigned_packet) == packet
