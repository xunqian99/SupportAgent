"""Offline-only sensitivity checks on frozen drafts and contrastive document pairs.

Run from the repository root with python -m scripts.audit_support_generalization.
The holdout reader only reports aggregate overlap. No holdout row goes to a renderer.
"""

import argparse
import asyncio
import csv
import json
import sys
from collections import defaultdict
from itertools import product
from pathlib import Path

from scripts.replay_support_answers import (
    DEFINITION_FORMAT,
    SEMANTIC_FORMAT,
    canonical_json,
    digest,
    packet,
    render,
    replay,
    require,
)
from scripts.verify_support_holdout import normalized, verify
from techresearch.support.passages import numbered_entry

ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / "artifacts/support-agent/S6"
CASES = ROOT / "docs/support-generalization-cases.json"
CURRENT = ("definitions-60-1215", "definitions-extra-12-1215")
PRIOR = ("fields-60-1214", "fields-extra-12-1214")
VERSIONS = (DEFINITION_FORMAT, SEMANTIC_FORMAT)


def read(path):
    return json.loads(path.read_bytes())


def fingerprint():
    src = ROOT / "src/techresearch"
    return {
        p.relative_to(src).as_posix(): digest(p.read_bytes()) for p in sorted(src.rglob("*.py"))
    }


def frozen_rows(names, corpus):
    rows = {}
    for name, size in zip(names, (60, 12), strict=True):
        folder = BASE / name
        freeze = read(folder / "freeze.json")
        raw = (folder / "plan.json").read_bytes()
        require(digest(raw) == freeze["plan"], "invalid frozen plan")
        plan = json.loads(raw)
        ids = plan["case_ids"]
        require(len(ids) == size == len(freeze["answers"]), "incomplete batch")
        require(plan["model"] == "qwen4-max", "model mismatch")
        require(plan["corpus"] == corpus, "corpus mismatch")
        for key in ids:
            filename = key + ".json"
            raw = (folder / "answers" / filename).read_bytes()
            require(digest(raw) == freeze["answers"][filename], "broken answer binding")
            row = json.loads(raw)
            require(key == row["case_id"] and key not in rows, "case identity")
            question = row["compose_inputs"][0]["question"]
            require(digest(question.encode()) == row["input_question_sha256"], "unbound question")
            rows[key] = row
    return rows


async def contrast(cases):
    rows = []
    for family in cases:
        for example, wording, form in product(range(2), repeat=3):
            a, b, c = family["examples"][example]

            def fill(template, a=a, b=b, c=c):
                return template.format(a=a, b=b, c=c)

            claim = fill(family["claims"][wording])
            draft = f"{claim} [D1.1]\nEND"
            for version in VERSIONS:
                outputs = []
                for template in family["evidence"][form]:
                    quote = fill(template)
                    doc = dict(
                        id="D1",
                        kind="document",
                        observation_id="one",
                        citation=dict(
                            quote=quote,
                            start=0,
                            end=len(quote),
                            source_version_id=digest(quote.encode()),
                            chunk_id="c",
                        ),
                    )
                    sent = numbered_entry(doc, titles={}, grouped=True)
                    require(len(sent["citation"]["passages"]) == 1, "split distractor")
                    prompt = canonical_json(
                        dict(question=fill(family["question"]), evidence_catalog=[sent])
                    )
                    outputs.append(await render(prompt, [doc], draft, version))
                positive, negative = outputs
                retained = f"{claim} [D1]。" in positive["answer"].split("\n\n") and bool(
                    positive["quotes"].get("D1")
                )
                false_accept = claim in negative["answer"]
                rows.append(
                    dict(
                        family=family["family"],
                        example=example,
                        wording=wording,
                        form=form,
                        version=version,
                        retained=retained,
                        false_accept=false_accept,
                        passed=retained and not false_accept,
                        claim=claim,
                        positive=positive["answer"],
                        negative=negative["answer"],
                    )
                )
    return rows


async def paraphrase(rows, changes):
    scores = list(
        csv.DictReader(
            (ROOT / "docs/answer-quality-semantic.csv").read_text(encoding="utf8").splitlines()
        )
    )
    wins = {s["case_id"] for s in scores if s["baseline"] == "0" and s["strict"] == "1"}
    require(set(changes) == wins, "missing improved cases")
    prior = {r["case_id"]: r for name in CURRENT async for r in replay(BASE / name)}
    require(len(prior) == len(scores) == len(rows), "missing baseline")
    for score in scores:
        key = score["case_id"]
        require(
            digest(canonical_json(prior[key]["output"]).encode()) == score["output_sha256"],
            "previous render did not reproduce",
        )
    results = []
    for key, variants in changes.items():
        prompt, catalog = packet(rows[key])
        draft = rows[key]["drafts"][0]["draft"]
        args = json.loads(prompt)
        require(
            len(variants) == 3 and len({normalized(q) for q in [*variants, args["question"]]}) == 4,
            "duplicate paraphrase",
        )
        before = prior[key]["output"]
        for i, q in enumerate(variants, 1):
            altered = canonical_json(dict(args, question=q))
            after = await render(altered, catalog, draft, SEMANTIC_FORMAT)
            item = dict(case_id=key, variant=i, same=before == after)
            if not item["same"]:
                item.update(before=before, after=after)
            results.append(item)
    return results


async def other_drafts(rows, prior):
    require(set(rows) == set(prior), "different evaluation sets")
    changes = []
    different_drafts = 0
    for key, row in prior.items():
        require(
            row["input_question_sha256"] == rows[key]["input_question_sha256"], "different question"
        )
        prompt, catalog = packet(row)
        draft = row["drafts"][0]["draft"]
        different_drafts += draft != rows[key]["drafts"][0]["draft"]
        before, after = [await render(prompt, catalog, draft, v) for v in VERSIONS]
        if before != after:
            changes.append(dict(case_id=key, before=before, after=after))
    return dict(rows=len(rows), different_drafts=different_drafts, changes=changes)


def coverage(ref, ranges):
    start, end = ref["start"], ref["end"]
    covered = set()
    for a, b in ranges.get(ref["source_version_id"], ()):
        covered.update(range(max(start, a), min(end, b)))
    return len(covered), end - start


def overlap(rows):
    """Only the audit process handles reference IDs and gold, after the rendering experiments."""
    stats = verify(BASE)
    package = BASE / "semantic-holdout-20-1215"
    rubrics = read(package / "review/rubric.json")
    questions = read(package / "inputs/questions.json")
    src = ROOT / "src/techresearch"
    code = normalized("\n".join(p.read_text(encoding="utf8") for p in sorted(src.rglob("*.py"))))
    stats["question_in_product"] = sum(normalized(row["question"]) in code for row in questions)
    stats["point_in_product"] = sum(
        normalized(p) in code for row in rubrics for p in row["required_points"]
    )
    delivered = defaultdict(list)
    cited = defaultdict(list)
    for row in rows.values():
        _, catalog = packet(row)
        for entry in catalog:
            if entry["kind"] == "document":
                c = entry["citation"]
                delivered[c["source_version_id"]].append((c["start"], c["end"]))
        for citation in row["citations"]:
            for span in citation.get("supporting_quotes", []):
                cited[citation["source_version_id"]].append((span["start"], span["end"]))
    for label, index in (("delivered", delivered), ("cited", cited)):
        refs = [
            [coverage(ref, index) for ref in row["references"]]
            for row in rubrics
            if row["references"]
        ]
        stats[label] = dict(
            document_questions=len(refs),
            cases_any=sum(any(hit for hit, _ in rr) for rr in refs),
            cases_full=sum(all(hit == size for hit, size in rr) for rr in refs),
            spans_any=sum(hit > 0 for rr in refs for hit, _ in rr),
            spans_full=sum(hit == size for rr in refs for hit, size in rr),
        )
    return stats


def reject_connections(event, args):
    if event in {"socket.connect", "socket.getaddrinfo", "socket.sendto", "subprocess.Popen"}:
        raise RuntimeError(f"offline audit blocked {event}")


def pair_statistics(paired):
    results = {}
    for version in VERSIONS:
        arm = [r for r in paired if r["version"] == version]

        def totals(arm):
            return {
                "count": len(arm),
                **{
                    field: sum(row[field] for row in arm)
                    for field in ("retained", "false_accept", "passed")
                },
            }

        results[version] = dict(
            **totals(arm),
            by_form={
                f"claim_{claim}_source_{source}": totals(
                    [row for row in arm if (row["wording"], row["form"]) == (claim, source)]
                )
                for claim, source in product(range(2), repeat=2)
            },
        )
    return results


async def audit(output, pairs_only):
    sys.addaudithook(reject_connections)
    sources = fingerprint()
    experiment = read(CASES)
    require(
        digest(CASES.read_text(encoding="utf8").encode())
        == "86969331f8253e86d209d85662c9984769e1ea436658ed5a0fa9e1d74bab185e",
        "case set changed since freeze",
    )
    paired = await contrast(experiment["pairs"])
    stats = {
        "source_sha256": digest(canonical_json(sources).encode()),
        "case_sha256": digest(CASES.read_bytes()),
        "script_sha256": digest(Path(__file__).read_bytes()),
        "pairs": pair_statistics(paired),
    }
    if pairs_only:
        save(output, stats, {"pairs": paired})
        return
    require(
        sources == read(BASE / "semantic-replay-final-1215/receipt.json")["source"],
        "product drift since v14 replay",
    )
    corpus = read(BASE / CURRENT[0] / "plan.json")["corpus"]
    rows = frozen_rows(CURRENT, corpus)
    rewritten = await paraphrase(rows, experiment["paraphrases"])
    prior = await other_drafts(rows, frozen_rows(PRIOR, corpus))
    exposure = overlap(rows)
    require(sources == fingerprint(), "product changed while auditing")
    stats.update(
        {
            "prior_rows": prior["rows"],
            "different_drafts": prior["different_drafts"],
            "prior_changes": [item["case_id"] for item in prior["changes"]],
            "questions_reworded": len(rewritten),
            "unchanged": sum(item["same"] for item in rewritten),
            "overlap": exposure,
        }
    )
    save(output, stats, dict(pairs=paired, paraphrases=rewritten, prior=prior))


def save(output, stats, payload):
    raw = canonical_json(payload).encode()
    stats["details_sha256"] = digest(raw)
    output.mkdir(parents=True, exist_ok=False)
    (output / "details.json").write_bytes(raw)
    (output / "summary.json").write_text(json.dumps(stats, indent=2), encoding="utf8")
    print(json.dumps(stats, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output", type=Path, required=True, help="New local directory for private data"
    )
    parser.add_argument(
        "--pairs-only", action="store_true", help="Use only committed synthetic examples"
    )
    args = parser.parse_args()
    asyncio.run(audit(args.output, args.pairs_only))
