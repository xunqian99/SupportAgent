"""Verify the local holdout, without printing questions, reading credentials or running an agent."""

import argparse
import csv
import hashlib
import json
import re
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "docs/answer-quality-holdout.json"


def sha(data):
    return hashlib.sha256(data).hexdigest()


def normalized(question):
    return re.sub(r"[\W_]+", "", question).casefold()


def require(condition, message):
    if not condition:
        raise ValueError(message)


def verify(base, *, batch="semantic"):
    name, manifest, history = {
        "semantic": ("semantic-holdout-20-1215", MANIFEST, ()),
        "intent": (
            "intent-holdout-20-1216",
            ROOT / "docs/answer-quality-intent-holdout.json",
            ("relations-blind-20-1216",),
        ),
        "bound": (
            "bound-holdout-20-1216",
            ROOT / "docs/answer-quality-bound-holdout.json",
            ("relations-blind-20-1216", "intent-blind-20-1216"),
        ),
        "proof20": (
            "proof20-holdout-20-1216",
            ROOT / "docs/answer-quality-proof20-holdout.json",
            ("relations-blind-20-1216", "intent-blind-20-1216", "context19-blind-20-1216"),
        ),
    }[batch]
    package = base / name
    frozen = json.loads(manifest.read_bytes())
    require(frozen == json.loads((package / "manifest.json").read_bytes()), "manifest changed")

    def read_sealed(name):
        data = (package / name).read_bytes()
        require(sha(data) == frozen["files"][name], f"changed file {name}")
        return json.loads(data)

    questions = read_sealed("inputs/questions.json")
    rubric = read_sealed("review/rubric.json")
    require(len(questions) == len(rubric) == frozen["case_count"], "incomplete set")
    require(
        Counter(r["category"] for r in rubric)
        == {k: frozen[k] for k in ("doc_qa", "unanswerable")},
        "group counts",
    )
    known = [
        json.loads(path.read_bytes())["compose_inputs"][0]["question"]
        for prior in ("definitions-60-1215", "definitions-extra-12-1215", *history)
        for path in sorted((base / prior / "answers").glob("*.json"))
    ]
    encoded = (json.dumps(known, indent=2, ensure_ascii=False) + "\n").encode()
    require(sha(encoded) == frozen["known_questions_sha256"], "known questions changed")
    seen = {normalized(q) for q in known}
    sources = {
        f.parent.name: json.loads(f.read_bytes())["body"]
        for f in (base / "B07-section-corpus-second/sources").rglob("parsed.json")
    }
    points = spans = 0
    for i, (row, gold) in enumerate(zip(questions, rubric, strict=True), 1):
        key = f"H{i:02d}"
        require(set(row) == {"case_id", "question"}, f"unexpected model input fields {key}")
        require(row["case_id"] == key == gold["case_id"], f"incorrect id {key}")
        q = row["question"]
        require(sha(q.encode()) == gold["question_sha256"], f"unbound reference {key}")
        require(normalized(q) and normalized(q) not in seen, f"duplicate question {key}")
        seen.add(normalized(q))
        require(len(gold["required_points"]) == 2 and all(gold["required_points"]), f"points {key}")
        require(
            bool(gold["references"]) == (gold["category"] == "doc_qa"), f"reference scope {key}"
        )
        points += len(gold["required_points"])
        for ref in gold["references"]:
            body = sources[ref["source_version_id"]]
            a, b = ref["start"], ref["end"]
            require(sha(body.encode()) == ref["body_sha256"], f"version mismatch {key}")
            require(0 <= a < b <= len(body) and b - a <= 600, f"span bounds {key}")
            require(sha(body[a:b].encode()) == ref["span_sha256"], f"span mismatch {key}")
            spans += 1
    require((points, spans) == (frozen["points"], frozen["spans"]), "unexpected totals")
    return {"questions": len(questions), "points": points, "references": spans, "duplicates": 0}


def strict_score(row, *, document, answer):
    """Recompute from the sealed reviewer labels, without replacing semantic review."""
    for key in ("point1", "point2", "conclusion", "unsupported"):
        require(row[key] in ("0", "1"), f"invalid label {key}")
    require(row["cited"] in (("0", "1") if document else ("",)), "citation label")
    return int(
        bool(answer.strip())
        and row["point1"] == row["point2"] == row["conclusion"] == "1"
        and row["unsupported"] == "0"
        and (not document or row["cited"] == "1")
    )


def verify_charge(pair, call, case_id, number, spent, cap):
    from scripts.support_usage_budget import charge

    require(len(pair) == 2, "missing ledger event")
    reserve, settle = pair
    for event, row in zip(("reserve", "settle"), pair, strict=True):
        require(
            row["event"] == event
            and row["n"] == number
            and row["case"] == case_id
            and row["model"] == call["model"],
            "ledger sequence",
        )
    fee = charge(call["model"], call.get("usage"))
    amount = reserve["reserved"]
    require(
        type(amount) is int
        and reserve["spent"] == spent
        and spent + amount <= cap
        and fee is not None
        and 0 < fee <= amount
        and settle["reserved"] == amount
        and settle["charge"] == fee
        and settle["spent"] == spent + fee,
        "ledger amount",
    )
    return spent + fee


def review(base, *, batch):
    """Check a historical run against its own frozen files, even after HEAD changes."""
    from scripts.support_usage_budget import UNITS

    metadata = verify(base, batch=batch)
    key = {"semantic": "relations", "bound": "context19"}.get(batch, batch)
    folder = base / f"{key}-blind-20-1216"
    package = base / (
        "semantic-holdout-20-1215" if batch == "semantic" else f"{batch}-holdout-20-1216"
    )
    report = json.loads((ROOT / f"docs/answer-quality-{key}.json").read_bytes())
    manifest = json.loads((package / "manifest.json").read_bytes())
    gold = json.loads((package / "review/rubric.json").read_bytes())

    def sealed(path, expected):
        data = (folder / path).read_bytes()
        require(sha(data) == expected, f"changed file {path}")
        return data

    frozen = json.loads(sealed("freeze.json", report["freeze"]))
    plan = json.loads(sealed("plan.json", frozen["plan"]))
    require(
        frozen["plan"] == report["plan"]
        and plan["questions"] == manifest["files"]["inputs/questions.json"],
        "plan",
    )
    require(
        plan["attempts"] == report["attempts_per_case"] == 1 and plan["retries"] == 0, "attempts"
    )
    require(
        frozen["answers"] == report["answers"] and frozen["ledger"] == report["ledger"],
        "report hashes",
    )
    require(frozen["stop"] is None and plan["cap_yuan"] == report["budget_yuan"], "incomplete run")
    ledger = [json.loads(line) for line in sealed("ledger.jsonl", frozen["ledger"]).splitlines()]
    score_text = (ROOT / f"docs/answer-quality-{key}.csv").read_text(encoding="utf8")
    require(sha(score_text.encode()) == report["scores_lf_sha256"], "changed labels")
    scores = list(csv.DictReader(score_text.splitlines()))
    names = {g["case_id"] + ".json" for g in gold}
    require(plan["ids"] == [g["case_id"] for g in gold], "order")
    for subdir in ("started", "answers"):
        require(
            names == set(frozen[subdir]) == {p.name for p in (folder / subdir).glob("*.json")},
            "case files",
        )
    passed = points = n = spent = 0
    cap = int(plan["cap_yuan"] * UNITS)
    for g, score, item in zip(gold, scores, report["rows"], strict=True):
        case = g["case_id"]
        name = case + ".json"
        row = json.loads(sealed("answers/" + name, frozen["answers"][name]))
        start = json.loads(sealed("started/" + name, frozen["started"][name]))
        require(
            case == start["case_id"] == score["case_id"] == item["case_id"] == row["case_id"],
            "identity",
        )
        require(start["sha256"] == g["question_sha256"] == row["input_question_sha256"], "question")
        answer = row["answer"]
        require(
            sha(answer.encode()) == item["answer_sha256"] == score["answer_sha256"],
            "visible answer",
        )
        require(
            row["status"] == item["status"] == score["status"] and item["group"] == score["group"],
            "status",
        )
        document = g["category"] == "doc_qa"
        require(document == (score["group"] != "gap"), "category")
        value = strict_score(score, document=document, answer=answer)
        require(str(value) == score["strict"], "strict result")
        passed += value
        points += int(score["point1"]) + int(score["point2"])
        for call in row["calls"]:
            spent = verify_charge(ledger[2 * n : 2 * n + 2], call, case, n + 1, spent, cap)
            n += 1
        require(spent == row["spent"], "per-case cost")
    totals = report["totals"]
    require(
        passed == totals.get("strict", totals.get("passed")) and points == totals["points"],
        "scores",
    )
    require(report["threshold_met"] == (passed >= manifest["threshold"]), "target")
    require(n == frozen["requests"] == report["requests"] and len(ledger) == n * 2, "requests")
    require(
        frozen["spent"] == spent
        and spent / UNITS == frozen["estimated_yuan"] == report["estimated_yuan"],
        "cost",
    )
    if batch in ("bound", "proof20"):
        earlier = review(base, batch="intent" if batch == "bound" else "bound")
        prior = round(earlier.get("cumulative_yuan", earlier["estimated_yuan"]) * UNITS)
        require(
            prior == plan["previous_charge"]
            and report["previous_yuan"] == prior / UNITS
            and report["cumulative_budget_yuan"] == plan["cumulative_cap_yuan"] == 12
            and prior + cap <= 12 * UNITS
            and report["cumulative_yuan"] == (spent + prior) / UNITS,
            "cumulative budget",
        )
        metadata["cumulative_yuan"] = report["cumulative_yuan"]
    return {
        **metadata,
        "passed": passed,
        "covered": points,
        "requests": n,
        "estimated_yuan": spent / UNITS,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", type=Path, default=ROOT / "artifacts/support-agent/S6")
    parser.add_argument(
        "--batch", choices=["semantic", "intent", "bound", "proof20"], default="semantic"
    )
    parser.add_argument(
        "--review", action="store_true", help="Also verify sealed answers, labels and cost"
    )
    args = parser.parse_args()
    print((review if args.review else verify)(args.base, batch=args.batch))
