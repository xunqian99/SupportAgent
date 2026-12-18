"""Read-only P/T or V/VM audit. Reconstruct prompt-local bindings without a model."""

import argparse
import hashlib
import json
from pathlib import Path

from scripts.replay_full_review import restore
from techresearch.support.full_review import FullReviewAnswer
from techresearch.support.parent_context import verified_groups

ROOT = Path(__file__).resolve().parents[1]
POINTS = ROOT / "data/support-agent/evaluation/parent-draft-points.json"


def checked(path, digest):
    content = path.read_bytes()
    if hashlib.sha256(content).hexdigest() != digest:
        raise ValueError(f"Digest mismatch: {path}")
    return json.loads(content)


def compare(old, new):
    before, after = ({c["claim_id"]: c for c in claims} for claims in (old, new))
    if len(before) != len(old) or len(after) != len(new):
        raise ValueError("Duplicate claim id")
    for key, claim in before.items():
        if key not in after or any(claim[k] != after[key][k] for k in ("text", "evidence")):
            raise ValueError(f"Changed or lost draft claim {key}")
    return [k for k in after if k not in before]


def point_rows(points, mapping, marks, trace):
    rows = []
    for point, lines, mark in zip(points, mapping, marks, strict=True):
        if not lines or len(set(lines)) != len(lines) or any(n not in trace for n in lines):
            raise ValueError(f"Invalid claim mapping for {point}")
        rows.append(dict(point=point, claims=[trace[n] for n in lines],
                         historical_pass=bool(mark), new_pass=None))
    return rows


def renderer_for(row, versions):
    packet, entries, boundaries = restore(row, versions)
    parents = {}
    for entry in entries:
        citation = entry["citation"]
        vid, cid = citation["source_version_id"], citation["chunk_id"]
        chunk = next(c for c in versions[vid]["chunks"] if c["id"] == cid)
        if span := chunk["metadata"].get("parent_span"):
            parents[vid, citation["artifact_id"], cid] = tuple(span)
    groups = verified_groups(entries, parents)
    built = [e["payload"] for e in row["events"] if e["type"] == "context.built"][-1]
    if (built["catalog_selection"]["actual_document_ids"] != [e["id"] for e in entries]
            or groups != packet["limits"].get("parent_groups", [])):
        raise ValueError("Delivered evidence changed")
    preserved = {
        claim["claim_id"]: claim
        for review_input in row.get("review_inputs", [])
        for claim in review_input.get("claims", [])
    }
    return FullReviewAnswer(json.dumps(packet, ensure_ascii=False), entries,
                            boundaries=boundaries, parent_groups=groups,
                            preserve_claims=preserved)


def historical_lines(row, summary):
    """Reconstruct the exact historical display. Claim order need not equal display order."""
    packet = row["review_inputs"][0]
    claims = {c["claim_id"]: c for c in packet["claims"]}
    lines = {}
    for item in summary["decisions"]:
        n = item["line"]
        if n not in summary["accepted"]:
            continue
        claim = claims[f"C{n}"]
        text = packet["quotes"][item["quote_id"]] if item["action"] == "quote" else claim["text"]
        matches = [s for s in row["answer"].split("\n\n") if s.startswith(text + " [")]
        if len(matches) != 1:
            raise ValueError(f"Ambiguous archived line: {row['case_id']} / {n}")
        lines[n] = matches[0]
    if set(lines.values()) != set(row["answer"].split("\n\n")):
        raise ValueError("Incomplete archived answer trace")
    return lines


def audit_case(row, versions, gold, mapping, marks):
    renderer = renderer_for(row, versions)
    reviewer, finished = renderer.prepare(row["drafts"][0])
    if not finished:
        raise ValueError("Incomplete archived draft")
    added = compare(row["review_inputs"][0]["claims"], reviewer.packet["claims"])
    events = {e["type"]: e["payload"] for e in row["events"]}
    summary = events["answer.publication_review"]
    original = historical_lines(row, summary)
    prior = {c["line"]: c for c in events["answer.fact_checks"]["records"]}
    decisions = {d["line"]: d for d in summary["decisions"]}
    trace = {}
    for check in renderer.fact_checks:
        n = check["line"]
        bound = reviewer.bound.get(f"C{n}")
        spans = []
        if bound:
            if not renderer.binder.verified(bound.receipts):
                raise ValueError("Unverified source span")
            for key, span in bound.receipts:
                vid = renderer.binder.entries[key]["citation"]["source_version_id"]
                if versions[vid]["body"][span["start"]:span["end"]] != span["quote"]:
                    raise ValueError("Source text changed")
                spans.append(dict(id=key, version=vid, **span))
        trace[n] = dict(line=n, old_check=prior[n], old_review=decisions[n],
                        old_sentence=original.get(n), check=check, spans=spans,
                        new_review=None, new_sentence=None)
    return dict(case_id=row["case_id"], historical_answer=row["answer"],
                historical_citations=row["citations"], added=added, candidates=len(reviewer.bound),
                points=point_rows(gold["points"], mapping, marks, trace))


def cases(base):
    if not __debug__:
        raise RuntimeError("Source restoration requires assertions")
    manifest = json.loads(POINTS.read_bytes())
    if len(manifest["draft_lines"]) != 40 or any(len(lines) != 2 for lines in manifest["draft_lines"].values()):
        raise ValueError("Expected two annotated points per archived draft")
    seen = set()
    for name, pins in manifest["batches"].items():
        folder = base / name
        frozen = checked(folder / "freeze.json", pins["freeze"])
        plan = checked(folder / "plan.json", frozen["plan"])
        scores = checked(folder / "scored.json", pins["scored"])
        if scores["freeze"] != pins["freeze"] or frozen["stopped"] is not None:
            raise ValueError("Unbound scores or incomplete batch")
        inputs = {f: checked(folder / f, h) for f, h in (plan["inputs"] | plan["db_inputs"]).items()}
        versions = {v["source_version_id"]: v for v in inputs["B-snapshot.json"]["versions"]}
        for q, gold, marks in zip(inputs["questions.json"], inputs["gold.json"],
                                  scores["results"]["B"]["rows"], strict=True):
            key = q["case_id"] + "B"
            filename = key + ".json"
            row = checked(folder / "answers" / filename, frozen["answers"][filename])
            if (key in seen or key != marks["id"] or key != gold["case_id"] + "B"
                    or key != row["case_id"] or q["question"] != row["compose_inputs"][0]["question"]):
                raise ValueError(f"Case mismatch: {key}")
            seen.add(key)
            result = audit_case(row, versions, gold, manifest["draft_lines"][key], marks["points"])
            yield result, row, versions
    if seen != set(manifest["draft_lines"]):
        raise ValueError("Incomplete replay")


def replay(base):
    results = [record for record, _, _ in cases(base)]
    expected = json.loads(POINTS.read_bytes())["recovered"]
    changes = {r["case_id"]: r["added"] for r in results if r["added"]}
    if changes != {k: [f"C{v}"] for k, v in expected.items()}:
        raise ValueError(f"Unexpected candidate changes: {changes}")
    return dict(model_requests=0, answers_scored=False, drafts=len(results),
                points=sum(len(r["points"]) for r in results), recovered=changes,
                candidates=sum(r["candidates"] for r in results), cases=results)


def replay_transfer(folder):
    """Replay the frozen V/VM decisions. Newly eligible lines still require semantic review."""
    from techresearch.support.parent_site import site_notice
    from techresearch.support.semantic_rag import ParentRetrievalPlan, action_for

    root = folder / "live"
    audit = checked(folder / "audit/result.json", "fc1f814e316ea51c6d3ed833859937c2340c025a1a2b80ad304154ad1c28806d")
    receipt = checked(root / "freeze.json", audit["receipt"])
    plan = checked(root / "plan.json", receipt["plan"])
    snap = checked(root / "snapshot.json", plan["snapshot"])
    versions = {v["source_version_id"]: v for v in snap["versions"]}
    results = {}
    for key, score in audit["rows"].items():
        filename = key + "-on.json"
        row = checked(root / "answers" / filename, receipt["answers"][filename])
        question = score["question"]
        decision = ParentRetrievalPlan.model_validate(row["plans"][0]).checked(question)
        if decision["intent"] == "missing":
            followup = action_for("missing", question, missing=decision["missing_evidence"],
                                  fields=decision["missing_fields"], minimal=True).question
            results[key] = dict(original=row["question"], clarification=followup)
            continue
        renderer = renderer_for(row, versions)
        reviewer, finished = renderer.prepare(row["drafts"][0])
        if not finished or renderer.question != question or renderer.site != decision.get("site_need"):
            raise ValueError(f"Invalid archived question or draft: {key}")
        prior = [c for packet in row["review_inputs"] for c in packet["claims"]]
        claims = reviewer.packet["claims"]
        spans = {}
        for cid, bound in reviewer.bound.items():
            if not renderer.binder.verified(bound.receipts):
                raise ValueError(f"Invalid evidence in {key} / {cid}")
            spans[cid] = bound.receipts
        results[key] = dict(original=row["answer"], draft=row["drafts"][0], notice=site_notice(renderer.site),
                            claims=claims, checks=renderer.fact_checks, spans=spans, added=compare(prior, claims))
    eligible = sum(f"C{p['line']}" in results[p["case"]]["added"] for p in audit["points_lost"])
    return dict(model_requests=0, answers_scored=False, eligible=eligible,
                lost_points=len(audit["points_lost"]), cases=results)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", type=Path, default=ROOT / "artifacts/support-agent/S6")
    parser.add_argument("--transfer", action="store_true", help="Replay the pinned V and VM batches")
    args = parser.parse_args()
    result = replay_transfer(args.base / "parent-transfer-1217") if args.transfer else replay(args.base)
    print(json.dumps(result, ensure_ascii=False, indent=2))
