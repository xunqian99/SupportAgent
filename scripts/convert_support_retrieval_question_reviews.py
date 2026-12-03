"""Prepare retrieval question review notes and publish the declared human review."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from review_support_retrieval_answers import publish

from techresearch.support.current_review import validate_current_review_packet
from techresearch.support.evaluation import support_dataset_fingerprint
from techresearch.support.review_finalize import SCHEMA, write_reviewed_packet

NOTES_SCHEMA = "support-retrieval-question-review-notes-v1"
REFERENCE_SCHEMA = "support-current-ai-reference-rebinding-v1"
DECISIONS = {"doc_qa": "supported", "conflict": "conflict", "unanswerable": "unanswerable"}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def read(path):
    def unique_fields(pairs):
        fields = dict(pairs)
        require(len(fields) == len(pairs), "duplicate JSON field")
        return fields

    return json.loads(path.read_bytes(), object_pairs_hook=unique_fields)


def document_chunks(source):
    return {chunk["id"]: (version, chunk)
            for version in source["snapshot"]["versions"] for chunk in version["chunks"]}


def allowed_versions(case):
    return {target["source_version_id"]
            for group in case["source_bindings"] for target in group["targets"]}


def excerpt(selection, chunks, versions):
    require(isinstance(selection, dict) and set(selection) == {"chunk_id", "start", "end"},
            "an evidence selection needs chunk_id, start and end")
    chunk_id, start, end = (selection[key] for key in ("chunk_id", "start", "end"))
    require(isinstance(chunk_id, str) and chunk_id in chunks, "unknown evidence chunk")
    version, chunk = chunks[chunk_id]
    require(version["source_version_id"] in versions, "evidence version is outside the question's sources")
    require(type(start) is int and type(end) is int and chunk["start"] <= start < end <= chunk["end"],
            "evidence range must use Unicode offsets inside the chosen chunk")
    return {
        "source_id": version["source_id"], "source_version_id": version["source_version_id"],
        "artifact_id": version["artifacts"]["parsed"]["id"], "chunk_id": chunk_id,
        "start": start, "end": end, "quote": version["body"][start:end],
        "page": chunk["page"], "provenance": chunk["provenance"], "position_verified": True,
    }


def ai_suggestions(source, reference):
    if reference is None:
        return {}
    require(reference["schema_version"] == REFERENCE_SCHEMA and reference["human_reviewed"] is False
            and reference["current_index_fingerprint"] == source["index_snapshot"]["fingerprint"]
            and reference["current_corpus_fingerprint"] == source["snapshot"]["fingerprint"],
            "candidate excerpts belong to a different source snapshot")
    chunks = document_chunks(source)
    candidates = {row["case"]["id"]: row for row in reference["cases"]}
    require(len(candidates) == len(reference["cases"]), "duplicate case in candidate excerpts")
    suggestions = {}
    for case in source["cases"]:
        row = candidates[case["id"]]
        require(row["case"]["question"] == case["question"]
                and [point["point"] for point in row["points"]] == case["required_points"],
                f"candidate question or points changed: {case['id']}")
        versions = allowed_versions(case)
        for point in row["points"]:
            refs = []
            for candidate in point["document_references"]:
                selection = {key: candidate[key] for key in ("chunk_id", "start", "end")}
                bound = excerpt(selection, chunks, versions)
                require(all(bound[key] == candidate[key] for key in
                            ("quote", "source_id", "source_version_id", "artifact_id")),
                        f"candidate excerpt differs from the source: {case['id']}")
                version, _ = chunks[bound["chunk_id"]]
                refs.append({**selection, "quote": bound["quote"],
                             "title": version["title"], "uri": version["uri"]})
            suggestions[case["id"], point["point"]] = refs
    return suggestions


def prepare_notes(source, reference=None):
    source = validate_current_review_packet(source)
    suggestions = ai_suggestions(source, reference)
    return {
        "schema_version": NOTES_SCHEMA,
        "source_packet_fingerprint": source["fingerprint"],
        "reviewer": None,
        "reviewed_at": None,
        "human_reviewed": False,
        "cases": [
            {
                "id": case["id"], "question": case["question"], "category": case["category"],
                "decision_options": [DECISIONS[case["category"]], "insufficient_evidence"],
                "decision": None, "notes": None,
                "points": [
                    {"point": point, "candidate_excerpts": suggestions.get((case["id"], point), []),
                     "evidence": [], "gap": ""}
                    for point in case["required_points"]
                ],
            }
            for case in source["cases"]
        ],
    }


def question_approvals(source, notes):
    require(notes["schema_version"] == NOTES_SCHEMA
            and notes["source_packet_fingerprint"] == source["fingerprint"]
            and notes["human_reviewed"] is True, "explicit human review declaration for this packet required")
    originals = {case["id"]: case for case in source["cases"]}
    approvals = {case["id"]: case for case in notes["cases"]}
    require(len(approvals) == len(notes["cases"]) and approvals.keys() == originals.keys(),
            "reviewer must supply exactly one decision for every question")
    return approvals


def reviewed_case(case, approval, notes, chunks):
    for field in ("question", "category"):
        require(field not in approval or approval[field] == case[field], "reviewed question was changed")
    require([entry["point"] for entry in approval["points"]] == case["required_points"],
            "reviewed points differ from the source")
    versions = allowed_versions(case)
    gold, point_reviews = {}, []
    for point in approval["points"]:
        selections = point["evidence"]
        require(type(selections) is list, "point evidence must be a list of selected excerpts")
        bindings = [excerpt(selection, chunks, versions) for selection in selections]
        for bound in bindings:
            existing = gold.setdefault(bound["chunk_id"], bound)
            require(bound == existing, "choose one canonical excerpt range per chunk for each question")
        point_reviews.append({"point": point["point"], "chunk_ids": [bound["chunk_id"] for bound in bindings],
                              "gap": point["gap"]})
    return {
        **case, "human_reviewed": notes["human_reviewed"],
        "reviewer": notes["reviewer"], "reviewed_at": notes["reviewed_at"],
        "review_decision": approval["decision"], "review_notes": approval["notes"],
        "point_reviews": point_reviews, "gold_bindings": list(gold.values()), "expected_chunk_ids": list(gold),
    }


def convert(source, notes, output):
    source = validate_current_review_packet(source)
    approvals = question_approvals(source, notes)
    chunks = document_chunks(source)
    reviewed = {
        **source, "schema_version": SCHEMA, "status": "reviewed",
        "human_reviewed": notes["human_reviewed"], "source_packet_fingerprint": source["fingerprint"],
        "cases": [reviewed_case(case, approvals[case["id"]], notes, chunks) for case in source["cases"]],
    }
    reviewed.pop("fingerprint")
    reviewed["fingerprint"] = support_dataset_fingerprint(reviewed)
    return write_reviewed_packet(reviewed, output, source_packet=source)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    for action in ("prepare", "convert"):
        command = commands.add_parser(action)
        command.add_argument("--source-packet", type=Path, required=True)
        command.add_argument("--output", type=Path, required=True)
    commands.choices["prepare"].add_argument("--candidate-excerpts", type=Path)
    commands.choices["convert"].add_argument("--notes", type=Path, required=True)
    args = parser.parse_args(argv)

    try:
        source = read(args.source_packet)
        if args.action == "prepare":
            reference = read(args.candidate_excerpts) if args.candidate_excerpts else None
            publish(args.output, prepare_notes(source, reference))
        else:
            convert(source, read(args.notes), args.output)
    except (ValueError, OSError, KeyError, TypeError, AttributeError) as error:
        parser.exit(2, f"rejected: {error}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
