"""Offline v14/v15 comparisons. No provider, holdout questions or scoring data."""

import argparse
import asyncio
import csv
import json
import sys
from itertools import product
from pathlib import Path

from scripts.audit_support_generalization import (
    BASE,
    CASES,
    CURRENT,
    PRIOR,
    ROOT,
    fingerprint,
    frozen_rows,
    read,
    reject_connections,
    save,
)
from scripts.replay_support_answers import (
    SEMANTIC_FORMAT,
    canonical_json,
    digest,
    packet,
    render,
    replay,
    require,
)
from techresearch.support.grounded_answer import RELATION_FORMAT
from techresearch.support.passages import numbered_entry

VERSIONS = SEMANTIC_FORMAT, RELATION_FORMAT
VALIDATION = ROOT / "docs/relation-validation.json"


def development(families):
    for group in families:
        for (a, b, c), draft, evidence in product(
            group["examples"], group["claims"], group["evidence"]
        ):
            values = dict(a=a, b=b, c=c)
            yield dict(
                topic=group["family"],
                question=group["question"].format(**values),
                claim=draft.format(**values),
                positive=evidence[0].format(**values),
                negative=evidence[1].format(**values),
            )


async def pair(case, version):
    claim = case["claim"]
    answers = []
    for kind in ("positive", "negative"):
        quote = case[kind]
        doc = dict(
            id="D1",
            observation_id="one",
            kind="document",
            citation=dict(
                quote=quote,
                start=0,
                end=len(quote),
                source_version_id=digest(quote.encode()),
                chunk_id="c",
            ),
        )
        entry = numbered_entry(doc, titles={}, grouped=True)
        require(len(entry["citation"]["passages"]) == 1, "split comparison source")
        prompt = canonical_json(
            dict(question=case.get("question", "手册对此如何说明？"), evidence_catalog=[entry])
        )
        answers.append(await render(prompt, [doc], claim + " [D1.1]\nEND", version))
    pos, neg = answers
    retained = f"{claim} [D1]。" in pos["answer"].split("\n\n") and bool(pos["quotes"].get("D1"))
    error = claim in neg["answer"]
    return dict(
        topic=case["topic"],
        claim=claim,
        retained=retained,
        false_accept=error,
        passed=retained and not error,
        positive=pos,
        negative=neg,
    )


async def historical(variants):
    corpus = read(BASE / CURRENT[0] / "plan.json")["corpus"]
    saved = {r["case_id"]: r["output"] for folder in CURRENT async for r in replay(BASE / folder)}
    with (ROOT / "docs/answer-quality-semantic.csv").open(encoding="utf8") as scores:
        expected = {r["case_id"]: r["output_sha256"] for r in csv.DictReader(scores)}
    require(
        len(saved) == 72
        and expected == {key: digest(canonical_json(out).encode()) for key, out in saved.items()},
        "legacy v14 changed",
    )
    diffs = {"current": [], "prior": [], "reworded": []}
    for name, folders in (("current", CURRENT), ("prior", PRIOR)):
        rows = frozen_rows(folders, corpus)
        require(rows.keys() == saved.keys(), "historical ids")
        for key, row in rows.items():
            prompt, catalog = packet(row)
            draft = row["drafts"][0]["draft"]
            if not row["answer"]:
                # An interrupted provider never handed a completed stream to
                # either renderer. Preserve the original empty result.
                require(
                    name == "current"
                    and not draft
                    and not saved[key]["answer"]
                    and not variants.get(key)
                    and "供应商文本流未正常结束" in row["gaps"],
                    "unverified interruption",
                )
                diffs.setdefault("interrupted", []).append(key)
                continue
            before, after = [await render(prompt, catalog, draft, v) for v in VERSIONS]
            if name == "current":
                require(before == saved[key], "historical mismatch")
                for i, q in enumerate(variants.get(key, []), 1):
                    updated = canonical_json(dict(json.loads(prompt), question=q))
                    output = await render(updated, catalog, draft, RELATION_FORMAT)
                    diffs["reworded"].append(
                        dict(
                            case_id=key,
                            variant=i,
                            changed=output != before,
                            before=before,
                            after=output,
                        )
                    )
            if before != after:
                diffs[name].append(dict(case_id=key, before=before, after=after))
    return diffs


async def audit(output, history):
    sys.addaudithook(reject_connections)
    hashes = fingerprint()
    summary = dict(
        source=digest(canonical_json(hashes).encode()), script=digest(Path(__file__).read_bytes())
    )
    details = {}
    experiment = read(CASES)
    groups = [
        (
            "development",
            CASES,
            "86969331f8253e86d209d85662c9984769e1ea436658ed5a0fa9e1d74bab185e",
            list(development(experiment["pairs"])),
            32,
        ),
        (
            "validation",
            VALIDATION,
            "51a3232db0533f7180d509952e670c818d02d9ed7be304958ba892ce38880967",
            read(VALIDATION),
            12,
        ),
    ]
    for name, path, sha, cases, n in groups:
        require(
            digest(path.read_text(encoding="utf8").encode()) == sha and len(cases) == n,
            "changed set",
        )
        details[name] = {}
        summary[name] = dict(sha256=sha, pairs=n)
        for version in VERSIONS:
            rows = [await pair(case, version) for case in cases]
            details[name][version] = rows
            summary[name][version] = {
                k: sum(r[k] for r in rows) for k in ("retained", "false_accept", "passed")
            }
    if history:
        changes = await historical(experiment["paraphrases"])
        summary["history"] = {
            key: [r["case_id"] for r in changes[key]] for key in ("current", "prior")
        }
        summary["interrupted"] = changes.get("interrupted", [])
        summary["reworded"] = dict(
            count=len(changes["reworded"]), changed=sum(x["changed"] for x in changes["reworded"])
        )
        details["history"] = changes
    require(hashes == fingerprint(), "source changed")
    save(output, summary, details)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument(
        "--history", action="store_true", help="requires the historical answer archives"
    )
    args = parser.parse_args()
    asyncio.run(audit(args.output, args.history))
