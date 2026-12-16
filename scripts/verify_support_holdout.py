"""Verify the local holdout, without printing questions, reading credentials or running an agent."""

import argparse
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


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", type=Path, default=ROOT / "artifacts/support-agent/S6")
    parser.add_argument("--batch", choices=["semantic", "intent", "bound"], default="semantic")
    args = parser.parse_args()
    print(verify(args.base, batch=args.batch))
