"""Focused tests for the offline retrieval review-notes converter."""

import importlib
import json
from pathlib import Path

import pytest

from .test_s6_review_finalize import gold_for
from .test_s6_review_finalize import unsigned_packet as unsigned_packet

ROOT = Path(__file__).resolve().parents[2]
S6 = ROOT / "artifacts/support-agent/S6"


@pytest.fixture
def converter(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    return importlib.import_module("convert_support_retrieval_question_reviews")


def submitted_notes(converter, source):
    notes = converter.prepare_notes(source)
    notes.update(human_reviewed=True, reviewer="synthetic unit test", reviewed_at="2026-12-02T12:00:00+08:00")
    for original, approval in zip(source["cases"], notes["cases"], strict=True):
        approval["notes"] = "Synthetic declaration for exercising the document converter."
        if original["category"] == "doc_qa":
            approval["decision"] = "supported"
            reference = gold_for(original, source)
            for point in approval["points"]:
                point["evidence"] = [{key: reference[key] for key in ("chunk_id", "start", "end")}]
        else:
            approval["decision"] = (
                "unanswerable" if original["category"] == "unanswerable" else "insufficient_evidence"
            )
            for point in approval["points"]:
                point["gap"] = "Synthetic evidence gap."
    return notes


def test_current_36_question_template_adopts_only_verified_candidate_excerpts(converter):
    source = converter.read(S6 / "B07-current-section-review-36-first/packet.json")
    reference = converter.read(S6 / "B07-ai-benchmark-v18-prepare/reference-rebound.json")
    notes = converter.prepare_notes(source, reference)
    assert len(notes["cases"]) == 36
    assert notes["human_reviewed"] is False and notes["reviewer"] is notes["reviewed_at"] is None
    assert all(case["decision"] is None for case in notes["cases"])
    points = [point for case in notes["cases"] for point in case["points"]]
    assert len(points) == 72
    assert any(point["candidate_excerpts"] for point in points)
    assert all(point["evidence"] == [] and point["gap"] == "" for point in points)
    first = next(point for row in reference["cases"] if row["case"]["category"] != "diagnosis"
                 for point in row["points"] if point["document_references"])
    first["document_references"][0]["quote"] += "changed"
    with pytest.raises(ValueError, match="candidate excerpt differs"):
        converter.prepare_notes(source, reference)


def test_offline_converter_publishes_native_packet_and_retains_gaps(converter, unsigned_packet, tmp_path):
    source = tmp_path / "source.json"
    original = json.dumps(unsigned_packet).encode("utf-8")
    source.write_bytes(original)
    notes = submitted_notes(converter, unsigned_packet)
    notes_file = tmp_path / "notes.json"
    notes_file.write_text(json.dumps(notes), encoding="utf-8")
    output = tmp_path / "reviewed"
    args = ["convert", "--source-packet", str(source), "--notes", str(notes_file), "--output", str(output)]
    assert converter.main(args) == 0
    result = converter.read(output / "packet.json")
    assert result["schema_version"] == "support-reviewed-packet-v1"
    assert result["source_packet_fingerprint"] == unsigned_packet["fingerprint"]
    assert result["human_reviewed"] is True
    assert len(result["cases"]) == len(unsigned_packet["cases"])
    first = next(case for case in result["cases"] if case["category"] == "doc_qa")
    assert first["gold_bindings"] == [gold_for(first, unsigned_packet)]
    assert all(point["chunk_ids"] == first["expected_chunk_ids"] for point in first["point_reviews"])
    uncertain = next(case for case in result["cases"] if case["review_decision"] == "insufficient_evidence")
    assert all(point["gap"] == "Synthetic evidence gap." for point in uncertain["point_reviews"])
    assert source.read_bytes() == original
    with pytest.raises(SystemExit) as error:
        converter.main(args)
    assert error.value.code == 2


@pytest.mark.parametrize("change", ["unsigned", "bad_source", "missing", "bad_range", "unassessed"])
def test_converter_requires_human_approval_of_every_selected_point(converter, unsigned_packet, tmp_path, change):
    notes = submitted_notes(converter, unsigned_packet)
    first = next(case for case in notes["cases"] if case["category"] == "doc_qa")
    if change == "unsigned":
        notes["human_reviewed"] = False
    elif change == "bad_source":
        notes["source_packet_fingerprint"] = "other"
    elif change == "missing":
        notes["cases"].pop()
    elif change == "bad_range":
        first["points"][0]["evidence"][0]["end"] = 100_000_000
    else:
        first["points"][0]["evidence"] = []
    output = tmp_path / "reviewed"
    with pytest.raises(ValueError):
        converter.convert(unsigned_packet, notes, output)
    assert not output.exists()
