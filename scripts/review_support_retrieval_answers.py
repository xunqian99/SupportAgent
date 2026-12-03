"""Export and validate independent answer reviews for a native retrieval result."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from collections import Counter
from datetime import datetime
from pathlib import Path
from statistics import mean, median
from tempfile import TemporaryDirectory

from finalize_support_diagnosis_metrics import validate_citation_pairs
from run_support_diagnosis_comparison import citation_review_slots

from techresearch.support.citation_format import reference_ids, reference_spans
from techresearch.support.evaluation import (
    load_support_reviewed_packet,
    support_dataset_fingerprint,
    support_evaluation_gate,
)
from techresearch.support.experiment_results import validate_experiment_result

REVIEW_SCHEMA = "support-retrieval-answer-review-v1"
METRICS_SCHEMA = "support-retrieval-reviewed-metrics-v1"
RESULT_MANIFEST_SCHEMA = "support-retrieval-experiment-result-manifest-v1"
OUTCOMES = ("conclusion_appropriate", "citation_support", "unsupported_claims", "business_completed")


def require(condition, code):
    if not condition:
        raise ValueError(code)


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def read(path):
    return json.loads(path.read_bytes())


def publish(path, value):
    raw = (json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")
    with TemporaryDirectory(dir=path.parent) as temporary:
        staged = Path(temporary) / path.name
        staged.write_bytes(raw)
        os.link(staged, path)


def load_result(bundle):
    directory = bundle.resolve(strict=True)
    manifest_path, result_path = (directory / name for name in ("manifest.json", "result.json"))
    require(not manifest_path.is_symlink() and not result_path.is_symlink(), "result_bundle_symlink")
    manifest_raw, result_raw = manifest_path.read_bytes(), result_path.read_bytes()
    manifest, result = json.loads(manifest_raw), json.loads(result_raw)
    require(
        manifest == {
            "schema_version": RESULT_MANIFEST_SCHEMA,
            "status": "complete",
            "result_fingerprint": support_dataset_fingerprint(result),
            "files": {"result.json": {"sha256": digest(result_raw), "byte_size": len(result_raw)}},
        },
        "result_bundle_modified_or_incomplete",
    )
    require(result.get("human_reviewed") is True and result.get("formal_quality_evaluation") is False,
            "native_result_with_reviewed_questions_required")
    return result, {"result_sha256": digest(result_raw), "result_manifest_sha256": digest(manifest_raw)}


def document_citations(row, chunks):
    answer = row.get("answer")
    saved = row.get("citations", [])
    require(answer is None or type(answer) is str, "saved_answer_invalid")
    require(type(saved) is list and all(type(item) is dict for item in saved), "saved_citations_invalid")
    retrieved = row["retrieved_chunk_ids"]
    require(len(set(retrieved)) == len(retrieved) <= 10 and set(retrieved) <= chunks.keys(),
            "retrieval_ranking_drift")
    if not saved:
        require(row["status"] != "completed", "completed_answer_missing_citations")
        # Interrupted answer streams do not publish citations. Review their local
        # labels as unbound occurrences, even if the prompt metadata was saved.
        return []
    metadata = row.get("context_metadata") or {}
    rank = {f"D{index}": chunk for index, chunk in enumerate(retrieved[:8], start=1)}
    kept = metadata.get("kept_citation_ids", [])
    require(isinstance(kept, list) and kept == list(rank)[:len(kept)], "saved_citation_catalog_invalid")
    referenced = [label for label in reference_ids(answer or "") if label in kept]
    require(len(referenced) == len(saved), "saved_citation_count_mismatch")
    logged = []
    for label, item in zip(referenced, saved, strict=True):
        version, chunk = chunks[rank[label]]
        expected = {
            "source_version_id": version["source_version_id"],
            "artifact_id": version["artifacts"]["parsed"]["id"],
            "chunk_id": chunk["id"],
            "start": chunk["start"], "end": chunk["end"], "quote": chunk["text"],
            "page": chunk["page"], "provenance": chunk["provenance"],
        }
        require(item == expected, "saved_citation_evidence_drift")
        logged.append({"id": label, **item})
    return logged


def build_workbook(result, cases, snapshot, identity):
    chunks = {chunk["id"]: (version, chunk)
              for version in snapshot["versions"] for chunk in version["chunks"]}
    by_id = {case["id"]: case for case in cases}
    rows = []
    for row in result["rows"]:
        case = by_id[row["case_id"]]
        citations = document_citations(row, chunks)
        answer = row.get("answer")
        rows.append({
            "case_id": row["case_id"], "scheme": row["scheme"],
            "question": case["question"], "category": case["category"], "status": row["status"],
            "row_sha256": support_dataset_fingerprint(row),
            "answer_sha256": support_dataset_fingerprint(answer),
            "answer": answer, "citations": citations, "gold_bindings": case["gold_bindings"],
            "required_points": [{"point": point, "covered": None, "notes": None}
                                for point in case["required_points"]],
            "citation_reviews": citation_review_slots({"answer": answer, "citations": citations}),
            "reviewer_kind": None, "reviewer": None, "reviewed_at": None, "notes": None,
            **dict.fromkeys(OUTCOMES),
        })
    return {"schema_version": REVIEW_SCHEMA, "split": result["split"], **identity,
            "human_reviewed": False, "rows": rows}


def load_inputs(args):
    result, identity = load_result(args.bundle)
    actual = read(args.actual)
    cases = load_support_reviewed_packet(args.reviewed_packet, args.source_packet, expected_config=actual)
    freeze = read(args.freeze) if args.freeze else None
    support_evaluation_gate(
        args.source_packet, split=result["split"], actual=actual, freeze=freeze,
        cases_override=cases, case_ids=args.case_id,
    )
    selected_ids = set(args.case_id or (case["id"] for case in cases))
    selected = [case for case in cases if case["split"] == result["split"] and case["id"] in selected_ids]
    result = validate_experiment_result(result, expected_config=actual, expected_cases=selected)
    require(all(row["human_quality"] is None for row in result["rows"]), "native_answer_quality_must_be_unset")
    require(all("seconds" in row for row in result["rows"]), "native_result_missing_elapsed_seconds")
    sources = read(args.source_packet)
    identity.update(
        input_packet_fingerprint=sources["fingerprint"],
        reviewed_packet_fingerprint=read(args.reviewed_packet)["fingerprint"],
        freeze_fingerprint=freeze["fingerprint"] if freeze else None,
        config_fingerprint=result["config_fingerprint"],
        dataset_fingerprint=result["dataset_fingerprint"],
    )
    return result, build_workbook(result, selected, sources["snapshot"], identity)


def text(value):
    return type(value) is str and bool(value.strip())


def approve(expected, reviewed):
    fields = {"reviewer_kind", "reviewer", "reviewed_at", "notes", "required_points", "citation_reviews", *OUTCOMES}
    require(
        reviewed.keys() == expected.keys()
        and all(reviewed[key] == expected[key] for key in expected.keys() - fields),
        "answer_evidence_or_row_changed",
    )
    require(reviewed["reviewer_kind"] == "human" and text(reviewed["reviewer"]) and text(reviewed["notes"]),
            "answer_human_declaration_required")
    timestamp = reviewed["reviewed_at"]
    require(text(timestamp) and datetime.fromisoformat(timestamp).utcoffset() is not None,
            "answer_review_timezone_required")
    require(all(type(reviewed[key]) is bool for key in OUTCOMES), "answer_outcomes_incomplete")
    points = reviewed["required_points"]
    require(type(points) is list and len(points) == len(expected["required_points"]),
            "answer_point_reviews_incomplete")
    for point, original in zip(points, expected["required_points"], strict=True):
        require(set(point) == set(original) and point["point"] == original["point"]
                and type(point["covered"]) is bool and text(point["notes"]), "answer_point_review_invalid")

    answer = expected["answer"] or ""
    if not answer.strip():
        require(not any(point["covered"] for point in points) and not any(reviewed[key] for key in OUTCOMES),
                "empty_answer_review_outcome_invalid")
    pair_support = validate_citation_pairs(
        {"answer": answer, "citations": expected["citations"]}, expected, reviewed,
    )
    references = reference_spans(answer)
    linked = []
    for slot in reviewed["citation_reviews"]:
        for claim in slot["claims"]:
            matches = [index for index, (label, start, end) in enumerate(references)
                       if label == slot["id"] and claim["start"] <= start and end <= claim["end"]]
            require(len(matches) == 1, "claim_must_cover_exactly_one_citation_occurrence")
            linked.extend(matches)
    require(sorted(linked) == list(range(len(references))), "citation_pair_denominator_mismatch")
    return pair_support


def proportion(numerator, denominator):
    return {"numerator": numerator, "denominator": denominator,
            "rate": numerator / denominator if denominator else None}


def metrics(rows):
    raw, reviews, citations = zip(*rows, strict=True)
    points = [point["covered"] for review in reviews for point in review["required_points"]]
    eligible = [review for review in reviews if review["category"] != "unanswerable"]
    pairs = [supported for row_pairs in citations for supported in row_pairs]
    gold_rows = [row for row in raw if row["recall_at_10"] is not None]
    times = [row["seconds"] for row in raw]
    statuses = Counter(row["status"] for row in raw)
    known_tokens = [row["usage"]["total_tokens"] for row in raw if row["usage_known"]]
    return {
        "answer_count": len(raw),
        "empty_answer_count": sum(not (row.get("answer") or "").strip() for row in raw),
        "required_point_coverage": proportion(sum(points), len(points)),
        "conclusion_appropriate": proportion(sum(review["conclusion_appropriate"] for review in reviews), len(reviews)),
        "unsupported_claim_answers": proportion(sum(review["unsupported_claims"] for review in reviews), len(reviews)),
        "citation_supported_answers": proportion(sum(review["citation_support"] for review in eligible), len(eligible)),
        "citation_claim_support": proportion(sum(pairs), len(pairs)),
        "business_completion": proportion(sum(review["business_completed"] for review in reviews), len(reviews)),
        "recall_at_10": mean(row["recall_at_10"] for row in gold_rows) if gold_rows else None,
        "mrr": mean(row["mrr"] for row in gold_rows) if gold_rows else None,
        "ranked_answer_count": len(gold_rows),
        "status_counts": dict(sorted(statuses.items())),
        "elapsed_seconds": {
            status: {"count": len(values), "mean": mean(values), "median": median(values)}
            for status in ["all", *sorted(statuses)]
            if (values := times if status == "all" else [row["seconds"] for row in raw if row["status"] == status])
        },
        "logical_provider_call_count": sum(len(row["provider_calls"]) for row in raw),
        "provider_attempt_count": sum(len(call["attempts"]) for row in raw for call in row["provider_calls"]),
        "reported_tokens": sum(known_tokens) if len(known_tokens) == len(raw) else None,
        "reported_tokens_known_subtotal": sum(known_tokens) if known_tokens else None,
        "unknown_usage_answer_count": len(raw) - len(known_tokens),
    }


def summarize(result, original, signed):
    require(
        signed.keys() == original.keys() and signed.get("human_reviewed") is True
        and all(signed[key] == original[key] for key in original.keys() - {"human_reviewed", "rows"}),
        "independent_bound_answer_review_required",
    )
    rows = signed["rows"]
    require(type(rows) is list and len(rows) == len(original["rows"]), "answer_reviews_missing_rows")
    assessed = [
        (raw, review, approve(expected, review))
        for raw, expected, review in zip(result["rows"], original["rows"], rows, strict=True)
    ]
    arms = {}
    for scheme in result["schemes"]:
        selected = [item for item in assessed if item[0]["scheme"] == scheme]
        categories = sorted({item[1]["category"] for item in selected})
        arms[scheme] = {
            "overall": metrics(selected),
            "by_category": {
                category: metrics([item for item in selected if item[1]["category"] == category])
                for category in categories
            },
        }
    return {
        **{key: value for key, value in original.items() if key not in {"rows", "schema_version", "human_reviewed"}},
        "schema_version": METRICS_SCHEMA, "human_answer_review_declarations_validated": True,
        "raw_formal_quality_evaluation": result["formal_quality_evaluation"],
        "answer_count": len(assessed),
        "case_count": len({row["case_id"] for row in result["rows"]}),
        "arms": arms,
        "definitions": {
            "citation_supported_answers": "All doc_qa and conflict rows, including blank and failed rows.",
            "citation_claim_support": "One judgment per parsed citation occurrence, including references in unanswerable rows.",
            "required_point_coverage": "Covered points over all required points for every selected answer.",
            "business_completion": "Reviewer judgment on meeting the reviewed case conditions, including appropriate refusal.",
            "ranking": "Macro average over rows with human gold. A missing hit scores zero; an absent gold is excluded.",
            "reported_tokens": "Provider-reported row totals. Null if any row in the group has unknown usage.",
            "scope": "Retrieval comparison only. The raw result describes execution; this report validates answer review declarations.",
        },
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("prepare", "finalize"))
    parser.add_argument("--bundle", type=Path, required=True)
    parser.add_argument("--source-packet", type=Path, required=True)
    parser.add_argument("--reviewed-packet", type=Path, required=True)
    parser.add_argument("--actual", type=Path, required=True)
    parser.add_argument("--case-id", action="append")
    parser.add_argument("--freeze", type=Path)
    parser.add_argument("--reviewed-answers", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    if (args.action == "finalize") != (args.reviewed_answers is not None):
        parser.error("--reviewed-answers is required only for finalize")
    try:
        require(not args.output.resolve().is_relative_to(args.bundle.resolve()),
                "output_must_be_outside_original_result_bundle")
        result, workbook = load_inputs(args)
        if args.action == "prepare":
            output = workbook
        else:
            review_raw = args.reviewed_answers.read_bytes()
            output = summarize(result, workbook, json.loads(review_raw))
            output["reviewed_answers_sha256"] = digest(review_raw)
            output["scoring_implementation_sha256"] = digest(Path(__file__).read_bytes())
        publish(args.output, output)
    except (ValueError, OSError, KeyError, TypeError, AttributeError) as error:
        parser.exit(2, f"rejected: {error}\n")
    print(f"saved {args.action} for {len(result['rows'])} retrieval answers")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
