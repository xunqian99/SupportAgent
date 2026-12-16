"""Offline paired controls for manual publication. Does not run retrieval or generation."""

import argparse
import asyncio
import sys
from pathlib import Path

from scripts.audit_support_generalization import ROOT, fingerprint, read, reject_connections, save
from scripts.replay_section_context import candidate
from scripts.replay_support_answers import canonical_json, digest, require
from techresearch.support.grounded_answer import CLAUSE_FORMAT, DECLARATION_FORMAT
from techresearch.support.passages import numbered_entry

CASES = ROOT / "docs/manual-clause-validation.json"
TRANSFER = ROOT / "docs/manual-clause-transfer.json"


async def check(row, version, polarity):
    entries = []
    position = 0
    quotes = [row[polarity]]
    boundaries = set()
    if name := row.get("heading"):
        title = f"{name}\n\n(\n\nstring\n\n)\n\n#"
        quotes.insert(0, title)
        boundaries.add(("version", "manual", len(title), len(title) + 2))
    for i, quote in enumerate(quotes, 1):
        entries.append(
            dict(
                id=f"D{i}",
                kind="document",
                observation_id=f"obs{i}",
                citation=dict(
                    start=position,
                    end=position + len(quote),
                    source_version_id="version",
                    artifact_id="manual",
                    chunk_id=f"part{i}",
                    position_verified=True,
                    page=None,
                    quote=quote,
                ),
            )
        )
        position += len(quote) + 2
    prompt = canonical_json(
        dict(
            question=row["question"],
            evidence_catalog=[numbered_entry(e, titles={}, grouped=True) for e in entries],
        )
    )
    draft = f"{row['claim']} [D{len(entries)}.1]\nEND"
    result = await candidate(prompt, entries, draft, boundaries, version)
    shown = row["phrase"] in result["answer"]
    cited = set(result["quotes"]) == {entry["id"] for entry in entries}
    return dict(shown=shown, cited=cited, **result)


async def run(output, *, transfer=False):
    sys.addaudithook(reject_connections)
    path = TRANSFER if transfer else CASES
    cases = read(path)
    if transfer:
        known = {case["topic"] for case in read(CASES)}
        require(not known.intersection(r["topic"] for r in cases), "reused topic")
    require(len(cases) == len({c["topic"] for c in cases}) == 24, "case list")
    before = fingerprint()
    summary = dict(
        source=digest(canonical_json(before).encode()),
        cases=digest(path.read_text(encoding="utf8").encode()),
        count=len(cases),
        provider_calls=0,
    )
    results = {}
    for version in (DECLARATION_FORMAT, CLAUSE_FORMAT):
        records = {}
        dropped = []
        leaked = []
        for row in cases:
            topic = row["topic"]
            require(row["phrase"] in row["claim"], "missing target phrase")
            require(row["positive"] != row["negative"], "unchanged control")
            positive = await check(row, version, "positive")
            negative = await check(row, version, "negative")
            if not (positive["shown"] and positive["cited"]):
                dropped.append(topic)
            if negative["shown"]:
                leaked.append(topic)
            records[topic] = dict(positive=positive, negative=negative)
        results[version] = records
        summary[version] = dict(
            both=len(cases) - len(set(dropped + leaked)), dropped=dropped, leaked=leaked
        )
    require(before == fingerprint(), "implementation drift")
    save(output, summary, results)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--transfer", action="store_true", help="Run the second set of controls")
    args = parser.parse_args()
    asyncio.run(run(args.output, transfer=args.transfer))
