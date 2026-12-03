"""Calculate diagnosis metrics only from an explicitly reviewed answer bundle.

No model, database, gold selection or reviewer signature is created here.
The declarations describe answer support; software cannot authenticate a human.
"""

from __future__ import annotations

import argparse
import math
from datetime import datetime
from pathlib import Path
from statistics import mean, median

from run_support_diagnosis_comparison import (
    citation_review_slots,
    fingerprint,
    read,
    sha,
    write_new,
)


def require(condition, code):
    if not condition:
        raise ValueError(code)


def validate_citation_pairs(row, original, approval):
    from techresearch.support.citation_format import reference_spans

    expected = citation_review_slots(row)
    declared, template = approval.get("citation_reviews", []), original.get("citation_reviews", [])
    def identity(values):
        return [{"id": v["id"], "citation_sha256": v["citation_sha256"]} for v in values]
    require(identity(declared) == identity(template) == identity(expected), "citation_review_identity_changed")
    answer, reviewed = row.get("answer") or "", []
    for slot in declared:
        require(set(slot) == {"id", "citation_sha256", "claims"} and isinstance(slot["claims"], list)
                and slot["claims"], "citation_claim_reviews_required")
        for claim in slot["claims"]:
            require(set(claim) == {"start", "end", "supported", "notes"}
                    and type(claim["start"]) is int and type(claim["end"]) is int
                    and 0 <= claim["start"] < claim["end"] <= len(answer)
                    and type(claim["supported"]) is bool and isinstance(claim["notes"], str) and claim["notes"].strip(),
                    "citation_claim_range_or_review_invalid")
            require(slot["citation_sha256"] is not None or claim["supported"] is False, "uncatalogued_citation_cannot_be_supported")
            matches = [name for name, _, _ in reference_spans(answer[claim["start"]:claim["end"]]) if name == slot["id"]]
            require(matches, "citation_claim_must_include_its_reference")
            reviewed.append((slot["id"], claim))
    for name, start, end in reference_spans(answer):
        require(any(name == label and claim["start"] <= start < end <= claim["end"]
                    for label, claim in reviewed), "citation_reference_not_reviewed")
    if approval["citation_support"]:
        require(reviewed and all(c["supported"] for _, c in reviewed), "citation_answer_support_inconsistent")
    return [claim["supported"] for _, claim in reviewed]


def summarize(result, template, review, *, result_sha256):
    require(review.get("schema_version") == template.get("schema_version") == "support-diagnosis-answer-review-draft-v1"
            and review.get("human_reviewed") is True
            and review.get("result_sha256") == template.get("result_sha256") == result_sha256,
            "independent_answer_review_required")
    rows = result["rows"]
    keys = {(r["case_id"], r["arm"]) for r in rows}
    require(len(keys) == len(rows) and keys
            and {arm for _, arm in keys} == {"fixed_workflow", "react"}
            and all((case_id, arm) in keys for case_id, _ in keys for arm in ("fixed_workflow", "react")),
            "result_denominator_invalid")
    approvals = {(r["case_id"], r["arm"]): r for r in review["rows"]}
    originals = {(r["case_id"], r["arm"]): r for r in template["rows"]}
    require(len(approvals) == len(review["rows"]) == len(rows) == len(originals)
            and set(approvals) == set(originals) == keys, "answer_review_denominator_mismatch")
    pairs = {}
    for row in rows:
        key = (row["case_id"], row["arm"])
        approval, original = approvals[key], originals[key]
        require(set(approval) == set(original) and approval["answer_sha256"] == original["answer_sha256"] == fingerprint(row.get("answer")),
                "answer_review_identity_changed")
        require(all(isinstance(approval.get(k), str) and approval[k].strip() for k in ("reviewer", "notes")),
                "answer_reviewer_required")
        try:
            date = datetime.fromisoformat(approval["reviewed_at"].replace("Z", "+00:00"))
            require(date.utcoffset() is not None, "answer_review_timezone_required")
        except (TypeError, AttributeError, KeyError, ValueError):
            raise ValueError("answer_review_timestamp_required") from None
        for k in ("citation_support", "scope_respected", "unsupported_claims", "conclusion_appropriate"):
            require(type(approval[k]) is bool, "answer_review_boolean_required")
        points = approval["required_points"]
        require(isinstance(points, list) and points and len(points) == len(original["required_points"]), "answer_point_reviews_required")
        for point, expected in zip(points, original["required_points"], strict=True):
            require(set(point) == {"point", "covered", "notes"} and point["point"] == expected["point"]
                    and type(point["covered"]) is bool and isinstance(point["notes"], str) and point["notes"].strip(),
                    "answer_point_review_incomplete")
        if not row.get("answer"):
            require(not any(p["covered"] for p in points) and not approval["citation_support"]
                    and not approval["conclusion_appropriate"], "empty_answer_cannot_receive_quality_credit")
        pairs[key] = validate_citation_pairs(row, original, approval)
    arms = {}
    for arm in ("fixed_workflow", "react"):
        selected = [r for r in rows if r["arm"] == arm]
        signed = [approvals[(r["case_id"], arm)] for r in selected]
        points = [p for r in signed for p in r["required_points"]]
        times = [r["seconds"] for r in selected]
        require(all(type(v) in (int, float) and math.isfinite(v) and v >= 0 for v in times), "elapsed_time_invalid")
        calls = [c for r in selected for c in r.get("provider_calls", [])]
        known = []
        for call in calls:
            usage = call.get("usage")
            if isinstance(usage, dict):
                if type(usage.get("total_tokens")) is int and usage["total_tokens"] >= 0:
                    known.append(usage["total_tokens"])
                elif all(type(usage.get(k)) is int and usage[k] >= 0 for k in ("input_tokens", "output_tokens")):
                    known.append(usage["input_tokens"] + usage["output_tokens"])
        tool_counts = [r.get("tool_calls") for r in selected]
        citation_pairs = [supported for row in selected for supported in pairs[(row["case_id"], arm)]]
        arms[arm] = {"answer_count": len(selected), "required_point_count": len(points),
            "required_point_coverage": mean(p["covered"] for p in points),
            "all_points_covered_rate": mean(all(p["covered"] for p in r["required_points"]) for r in signed),
            "conclusion_appropriate_rate": mean(r["conclusion_appropriate"] for r in signed),
            "citation_supported_answer_rate": mean(r["citation_support"] for r in signed),
            "reviewed_citation_claim_pairs": len(citation_pairs),
            "citation_claim_support_rate": mean(citation_pairs) if citation_pairs else None,
            "scope_respected_rate": mean(r["scope_respected"] for r in signed),
            "unsupported_claim_answer_rate": mean(r["unsupported_claims"] for r in signed),
            "completed_rate": mean(r["status"] == "completed" for r in selected),
            "failed_count": sum(r["status"] == "failed" for r in selected),
            "status_counts": {status: sum(r["status"] == status for r in selected) for status in sorted({r["status"] for r in selected})},
            "seconds_mean": mean(times), "seconds_median": median(times),
            "tool_calls_mean": mean(tool_counts) if all(type(v) is int and v >= 0 for v in tool_counts) else None,
            "provider_attempts": len(calls), "known_usage_calls": len(known), "unknown_usage_calls": len(calls) - len(known),
            "reported_tokens": sum(known) if calls and len(known) == len(calls) else None,
            "reported_tokens_known_subtotal": sum(known) if known else None}
    return {"schema_version": "support-diagnosis-reviewed-metrics-v1", "split": result["split"],
            "mode": "frozen_observation_replay", "case_count": len(keys) // 2, "answer_count": len(rows),
            "human_declarations_validated": True, "result_sha256": result_sha256, "arms": arms,
            "definitions": {"denominator": "All selected case x arm rows, including failed, partial and awaiting_input.",
                "required_point_coverage": "Reviewed covered points / all required points.",
                "citation_supported_answer_rate": "Answers whose cited claims the reviewer declares supported / all answers.",
                "citation_claim_support_rate": "Supported reviewed claim/reference pairs / all reviewed pairs; every reference occurrence is covered. Null with no pairs.",
                "conclusion_appropriate_rate": "Reviewer judgement of the evidence-bounded conclusion, not a proxy from completed status.",
                "reported_tokens": "Provider-reported total, or input+output; null if any recorded attempt is unknown.",
                "scope": "24 diagnosis cases only; no Recall/MRR, live-MCP latency or full 60-case claim."}}


def finalize(bundle, reviewed, output):
    bundle = Path(bundle).resolve(strict=True)
    manifest = read(bundle / "manifest.json")
    require(set(manifest) == {"result.json", "answer-review.json"}, "result_manifest_invalid")
    require(all(not (bundle / name).is_symlink() and sha(bundle / name) == value for name, value in manifest.items()),
            "result_bundle_modified")
    result = read(bundle / "result.json")
    require(result.get("schema_version") == "support-diagnosis-raw-comparison-v1"
            and result.get("actual_model_calls") is True and result.get("actual_mcp_transport_calls") == 0
            and result.get("conditions_fingerprint") == fingerprint(result.get("conditions")), "actual_comparison_result_required")
    report = summarize(result, read(bundle / "answer-review.json"), read(reviewed), result_sha256=sha(bundle / "result.json"))
    report["reviewed_answers_sha256"] = sha(reviewed)
    report["scoring_implementation_sha256"] = sha(Path(__file__))
    write_new(output, report)
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle", type=Path, required=True)
    parser.add_argument("--reviewed-answers", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        report = finalize(args.bundle, args.reviewed_answers, args.output)
    except (ValueError, OSError, KeyError, TypeError):
        print("rejected: invalid, incomplete or unreviewed answer bundle")
        return 2
    print(f"saved reviewed diagnosis metrics: {report['case_count']} cases / {report['answer_count']} answers")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
