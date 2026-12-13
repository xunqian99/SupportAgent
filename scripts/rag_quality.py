"""Offline quality comparison for SupportAgent document retrieval."""

import argparse
import json
from fractions import Fraction
from hashlib import sha256
from pathlib import Path

ARMS = ["vector", "hybrid", "hybrid_rerank"]
SPLITS = ("dev", "holdout")
# Pin the two v24 manifests, not the answers or published aggregate numbers.
V24_MANIFEST = "9f731d4191a4253d2f0d28315d770613d606c143249978bb0fbb38b8703a152b"
V24_REVIEWS = "2c7f0d9c5b4b06eae15bd55d340823e1d6ae067c30cfdc42d2bfaf852582734a"


def _ids(items):
    if not isinstance(items, list) or any(not isinstance(v, str) or not v.strip() for v in items):
        raise ValueError("expected an array of non-empty string identifiers")
    return items


def _review(labels):
    reviewed = [label for label in labels if label is not None]
    positive = sum(reviewed)
    return {
        "positive": positive,
        "reviewed": len(reviewed),
        "unreviewed": len(labels) - len(reviewed),
        "rate": positive / len(reviewed) if reviewed else None,
    }


def _metrics(rows, k):
    recalls, reciprocal_ranks, support, unsupported = [], [], [], []
    for references, row in rows:
        unsupported.append(row["unsupported"])
        if references is None:
            continue
        support.append(row["citation_supported"])
        hits = list(dict.fromkeys(row["hits"]))[:k]
        ranks = [i for i, key in enumerate(hits, 1) if key in references]
        recalls.append(Fraction(len(ranks), len(references)))
        reciprocal_ranks.append(Fraction(1, ranks[0]) if ranks else 0)
    return {
        "answers": len(rows),
        "ranking_cases": len(recalls),
        "excluded_unanswerable": len(rows) - len(recalls),
        "recall_at_k": float(sum(recalls) / len(recalls)) if recalls else None,
        "mrr_at_k": float(sum(reciprocal_ranks) / len(recalls)) if recalls else None,
        "citation_support": _review(support),
        "unsupported_assertion": _review(unsupported),
    }


def summarize(data, *, k=10, split="all"):
    """Validate every case before applying a split. Never drop a missing arm silently."""
    if type(k) is not int or not 1 <= k <= 10 or split not in ("all", *SPLITS):
        raise ValueError("expected k in 1..10 and split all/dev/holdout")
    config = data["config_id"]
    arms = _ids(data["arms"])
    if not isinstance(config, str) or not config.strip() or not arms or len(set(arms)) != len(arms):
        raise ValueError("a configuration and distinct arms are required")
    selected = {arm: [] for arm in arms}
    seen = set()
    for case in data["cases"]:
        cid, group, category = case["id"], case["split"], case["category"]
        if not isinstance(cid, str) or not cid.strip() or cid in seen:
            raise ValueError("missing or duplicate case id")
        seen.add(cid)
        if group not in SPLITS or category not in ("doc_qa", "conflict", "unanswerable"):
            raise ValueError(f"{cid}: invalid split or category")
        references = set(_ids(case["references"])) if category != "unanswerable" else None
        if references == set():
            raise ValueError(f"{cid}: ranking needs reference chunk ids")
        results = case["results"]
        if len(results) != len(arms) or {r["arm"] for r in results} != set(arms):
            raise ValueError(f"{cid}: each declared arm must occur exactly once")
        for row in results:
            if row["config_id"] != config:
                raise ValueError(f"{cid}: different experimental configuration")
            _ids(row["hits"])
            for field in ("citation_supported", "unsupported"):
                if row[field] is not None and type(row[field]) is not bool:
                    raise ValueError(f"{cid}: {field} must be boolean or null")
            if references is None and row["citation_supported"] is not None:
                raise ValueError(
                    f"{cid}: citation support is not applicable for unanswerable cases"
                )
            if split in ("all", group):
                selected[row["arm"]].append((references, row))
    if not selected[arms[0]]:
        raise ValueError("no cases in selected split")
    return {
        "config_id": config,
        "split": split,
        "k": k,
        "formal_quality_evaluation": False,
        "arms": {arm: _metrics(rows, k) for arm, rows in selected.items()},
    }


def _verified(path, expected):
    raw = path.read_bytes()
    if sha256(raw).hexdigest() != expected:
        raise ValueError(f"{path.name}: SHA-256 mismatch")
    return json.loads(raw)


def load_v24(root):
    """Adapt one immutable AI regression. No imports or code execution from the archive."""
    runs = root / "B07-ai-v24-retrieval-regression-first"
    reviews = root / "B07-ai-benchmark-v24-execution-first" / "answer-review"
    manifest = _verified(runs / "manifest.json", V24_MANIFEST)
    quality = _verified(root / "B07-ai-v24-retrieval-quality-first.json", V24_REVIEWS)
    bindings = {item["file"]: item for item in quality["bindings"]}
    plan = _verified(runs / "plan.json", manifest["plan.json"])
    freeze = _verified(runs / "freeze.json", manifest["freeze.json"])
    config = freeze["configuration_sha256"]
    _verified(runs / "current-config.json", config)
    if (
        freeze["plan_sha256"] != manifest["plan.json"]
        or quality["protocol_sha256"] != plan["protocol_sha256"]
    ):
        raise ValueError("mismatched v24 planning and review files")

    cases = []
    for case in plan["case_manifest"]:
        cid, split, category = case["case_id"], case["split"], case["category"]
        results, refs = [], None
        for arm in ARMS:
            name = f"{cid}--{arm}.json"
            binding = bindings[name]
            row = _verified(runs / name, manifest[name])
            review = _verified(reviews / name, binding["review_sha256"])
            if (
                binding["source_sha256"] != manifest[name]
                or review["source_sha256"] != manifest[name]
                or review["answer_sha256"] != sha256(row["answer"].encode()).hexdigest()
                or review["protocol_sha256"] != plan["protocol_sha256"]
                or row["ranking_metric_eligible"] is not (category != "unanswerable")
                or any(
                    (r["case_id"], r["arm"], r["split"]) != (cid, arm, split) for r in (row, review)
                )
            ):
                raise ValueError(f"{name}: mismatched answer, review or protocol")
            if refs is not None and refs != row["ai_reference_chunk_ids"]:
                raise ValueError(f"{name}: inconsistent reference chunk ids")
            refs = row["ai_reference_chunk_ids"]
            results.append(
                {
                    "arm": arm,
                    "config_id": config,
                    "hits": [hit["chunk_id"] for hit in row["hits"]],
                    "citation_supported": review["whole_answer_citation_support"],
                    "unsupported": review["unsupported_assertion_present"],
                }
            )
        cases.append(
            {
                "id": cid,
                "split": split,
                "category": category,
                "references": refs,
                "results": results,
            }
        )
    return {"config_id": config, "arms": ARMS, "cases": cases}


def demo_input():
    """Small synthetic example, including a missing review and an unanswerable question."""

    def example(cid, split, category, references, labels):
        return {
            "id": cid,
            "split": split,
            "category": category,
            "references": references,
            "results": [
                {
                    "arm": arm,
                    "config_id": "synthetic-v1",
                    "hits": hits,
                    "citation_supported": support,
                    "unsupported": unsupported,
                }
                for arm, (hits, support, unsupported) in zip(ARMS, labels, strict=True)
            ],
        }

    return {
        "config_id": "synthetic-v1",
        "arms": ARMS,
        "cases": [
            example(
                "q1",
                "dev",
                "doc_qa",
                ["a", "b"],
                [
                    (["x", "a"], False, True),
                    (["b", "a"], True, False),
                    (["a", "b"], True, False),
                ],
            ),
            example(
                "q2",
                "holdout",
                "conflict",
                ["c"],
                [
                    (["c"], True, False),
                    ([], False, True),
                    (["x", "c"], None, None),
                ],
            ),
            example(
                "q3",
                "holdout",
                "unanswerable",
                [],
                [
                    ([], None, False),
                    (["x"], None, False),
                    ([], None, False),
                ],
            ),
        ],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--demo", action="store_true", help="score synthetic cases")
    group.add_argument("--example", action="store_true", help="print the demo input as JSON")
    group.add_argument("--input", type=Path, help="score one local JSON dataset")
    group.add_argument("--v24", type=Path, metavar="S6", help="verify and score the v24 archive")
    parser.add_argument("--k", type=int, default=10)
    parser.add_argument("--split", choices=["all", "dev", "holdout"], default="all")
    args = parser.parse_args()
    if args.example:
        print(json.dumps(demo_input(), indent=2))
        return
    try:
        if args.v24:
            data = load_v24(args.v24)
            metadata = {
                "source": "v24",
                "reviewer_kind": "AI",
                "human_reviewed": False,
                "holdout_exposed_regression": True,
            }
        elif args.input:
            data = json.loads(args.input.read_bytes())
            metadata = {"source": "local", "reviewer_kind": "unverified"}
        else:
            data = demo_input()
            metadata = {"source": "demo", "reviewer_kind": "synthetic"}
        report = summarize(data, k=args.k, split=args.split)
    except (OSError, KeyError, TypeError, ValueError) as exc:
        parser.error(f"invalid quality input: {exc}")
    print(json.dumps({**metadata, **report}, indent=2))


if __name__ == "__main__":
    main()
