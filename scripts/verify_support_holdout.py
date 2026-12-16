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


TRIALS = ["pilot21", "signature22", "review23", "window24", "plan25", "repeat25", "fields26", "anchor27", "quote28", "metric29"]


def verify(base, *, batch="semantic"):
    suites = {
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
    }
    if batch in TRIALS:
        history = (*suites["proof20"][2], "proof20-combined-1216")
        earlier = tuple(f"{key}-blind-20-1216" for key in TRIALS[: TRIALS.index(batch)])
        suites[batch] = (
            f"{batch}-holdout-20-1216",
            ROOT / f"docs/answer-quality-{batch}-holdout.json",
            (*history, *earlier),
        )
    name, manifest, history = suites[batch]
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


def interrupted_charge(events, call, spent, cap):
    """Audit the one archived interruption. Never authorize dispatch or estimate missing usage."""
    identity = dict(n=77, case="H07")
    cost = dict(**identity, model="qwen4-max", reserved=825380)
    expected = [
        dict(**cost, event="reserve", spent=2223904),
        dict(**cost, event="settle", spent=3049284, charge=None),
        dict(**identity, event="stop", spent=3049284, reason="unknown_usage"),
    ]
    require(
        events == expected
        and spent == 2223904
        and spent + cost["reserved"] <= cap
        and call["model"] == cost["model"]
        and call["kind"] == "chat_stream"
        and call["error"] == "OpenAIConnectionError"
        and call["status"] == "failed"
        and call["usage"] is None,
        "interrupted request",
    )
    return spent + cost["reserved"]


def verify_segments(base, report, frozen, plan, ledger_bytes):
    """Verify the aggregate is a byte-for-byte union with no repeated question."""
    segments = frozen["segments"]
    first, second = base / "proof20-blind-20-1216", base / "proof20-remaining-1216"
    require(segments == report["segments"] and len(segments) == 2, "segment list")
    combined = b""
    for folder, ids in ((first, plan["ids"][:7]), (second, plan["ids"][7:])):
        raw = (folder / "freeze.json").read_bytes()
        require(sha(raw) == segments[folder.name], "segment freeze")
        part = json.loads(raw)
        config = (folder / "plan.json").read_bytes()
        ledger = (folder / "ledger.jsonl").read_bytes()
        require(sha(config) == part["plan"] and sha(ledger) == part["ledger"], "segment hashes")
        combined += ledger
        for sub in ("answers", "started"):
            hashes = {p.name: sha(p.read_bytes()) for p in (folder / sub).glob("*.json")}
            require(
                hashes == part[sub] == {i + ".json": frozen[sub][i + ".json"] for i in ids},
                "segment cases",
            )
        if folder == first:
            require(
                part["plan"] == frozen["plan"]
                and sha((folder / "run.py").read_bytes()) == plan["script"]
                and part["stop"] == "unknown_usage"
                and part["requests"] == 77
                and part["spent"] == 3049284
                and len(ledger.splitlines()) == 155
                and json.loads(ledger.splitlines()[-1])
                == frozen["interruption"]
                == report["interruption"],
                "interrupted segment",
            )
        else:
            resume = json.loads(config)
            require(
                resume["runner"] == sha((folder / "remaining.py").read_bytes())
                and resume["parent_freeze"] == part["parent"] == segments[first.name]
                and resume["plan"] == frozen["plan"]
                and resume["unstarted"] == ids
                and resume["reserved_before"] == 3049284
                and resume["remaining"] == 6750716
                and part["stop"] is None
                and part["requests"] == frozen["requests"]
                and part["spent"] == frozen["spent"],
                "continuation",
            )
    require(ledger_bytes == combined, "combined ledger")


def review(base, *, batch):
    """Check a historical run against its own frozen files, even after HEAD changes."""
    from scripts.support_usage_budget import UNITS

    metadata = verify(base, batch=batch)
    key = {"semantic": "relations", "bound": "context19"}.get(batch, batch)
    combined = batch == "proof20"
    folder = base / ("proof20-combined-1216" if combined else f"{key}-blind-20-1216")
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
    raw = sealed("ledger.jsonl", frozen["ledger"])
    if combined:
        verify_segments(base, report, frozen, plan, raw)
    ledger = [json.loads(line) for line in raw.splitlines()]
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
    passed = points = n = spent = cursor = 0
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
            n += 1
            if combined and n == 77:
                require(case == "H07" and not answer and not value, "interrupted answer")
                spent = interrupted_charge(ledger[cursor : cursor + 3], call, spent, cap)
                cursor += 3
            else:
                spent = verify_charge(ledger[cursor : cursor + 2], call, case, n, spent, cap)
                cursor += 2
        require(spent == row["spent"], "per-case cost")
    totals = report["totals"]
    require(
        passed == totals.get("strict", totals.get("passed")) and points == totals["points"],
        "scores",
    )
    require(report["threshold_met"] == (passed >= manifest["threshold"]), "target")
    require(n == frozen["requests"] == report["requests"] and len(ledger) == cursor, "requests")
    require(
        frozen["spent"] == spent
        and spent / UNITS == frozen["estimated_yuan"] == report["estimated_yuan"],
        "cost",
    )
    if batch in ("bound", "proof20", *TRIALS):
        chain = ["intent", "bound", "proof20", *TRIALS]
        earlier = review(base, batch=chain[chain.index(batch) - 1])
        limit = 100 if batch in TRIALS else 12
        if batch in TRIALS:
            cap_by_size = {20: 6, 40: 10}
            require(plan["cap_yuan"] == cap_by_size.get(manifest["case_count"]), "trial cap")
        prior = round(earlier.get("cumulative_yuan", earlier["estimated_yuan"]) * UNITS)
        require(
            prior == plan["previous_charge"]
            and report["previous_yuan"] == prior / UNITS
            and report["cumulative_budget_yuan"] == plan["cumulative_cap_yuan"] == limit
            and prior + cap <= limit * UNITS
            and report["cumulative_yuan"] == (spent + prior) / UNITS,
            "cumulative budget",
        )
        metadata["cumulative_yuan"] = report["cumulative_yuan"]
        if combined:
            require(
                cap == 9800000
                and frozen["reserved_unknown"] == 825380
                and report["retained_yuan"] == 825380 / UNITS
                and report["known_usage_yuan"] == (spent - 825380) / UNITS
                and report["known_cumulative_yuan"] == (prior + spent - 825380) / UNITS
                and report["usage"]["unknown_usage"] == 1,
                "retained reserve",
            )
            metadata["retained_yuan"] = report["retained_yuan"]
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
        "--batch", choices=["semantic", "intent", "bound", "proof20", *TRIALS], default="semantic"
    )
    parser.add_argument(
        "--review", action="store_true", help="Also verify sealed answers, labels and cost"
    )
    args = parser.parse_args()
    print((review if args.review else verify)(args.base, batch=args.batch))
