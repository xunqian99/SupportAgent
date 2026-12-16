"""Offline, paired rendering of exposed drafts. No provider, gold or new predictions."""

import argparse
import asyncio
import json
import sys
from pathlib import Path
from types import SimpleNamespace

from scripts.audit_support_generalization import (
    BASE,
    CURRENT,
    PRIOR,
    ROOT,
    fingerprint,
    frozen_rows,
    read,
    reject_connections,
    save,
)
from scripts.replay_support_answers import canonical_json, digest, packet, render, require
from techresearch.support.citation_format import checked_quotes, reference_ids
from techresearch.support.grounded_answer import (
    BOUND_FORMAT,
    INTENT_FORMAT,
    MAX_RECORDS,
    RELATION_FORMAT,
    SECTION_FORMAT,
    GroundedAnswer,
)
from techresearch.support.section_context import verified_breaks


def corpus():
    path = BASE / "B07-section-corpus-second/new-corpus-and-index.json"
    checksum = digest(path.read_bytes())
    require(
        checksum == "ef34ad7a8a83b200214097cc5c8573e2fe0f2d5e7f6db41deb77fcd3d708caa6",
        "corpus drift",
    )
    return checksum, {v["source_version_id"]: v for v in read(path)["snapshot"]["versions"]}


def exposed(checksum, *, intent=False):
    batch = "intent" if intent else "relations"
    folder = BASE / f"{batch}-blind-20-1216"
    manifest = read(ROOT / f"docs/answer-quality-{batch}.json")
    require(digest((folder / "freeze.json").read_bytes()) == manifest["freeze"], "changed freeze")
    require(digest((folder / "plan.json").read_bytes()) == manifest["plan"], "changed plan")
    require(read(folder / "plan.json")["corpus"] == checksum, "different corpus")
    rows = {}
    for file, expected in manifest["answers"].items():
        data = (folder / "answers" / file).read_bytes()
        require(digest(data) == expected, "changed archived answer")
        row = json.loads(data)
        require(file == row["case_id"] + ".json", "identity")
        rows[row["case_id"]] = row
    require(len(rows) == 20, "incomplete sample")
    return rows


def restore(row, versions):
    prompt, catalog = packet(row)
    boundaries = set()
    for item in catalog:
        if item["kind"] != "document":
            continue
        c = item["citation"]
        version = c["source_version_id"]
        source = versions[version]
        body = source["body"]
        chunks = [SimpleNamespace(**x) for x in source["chunks"]]
        chunk = next(z for z in chunks if z.id == c["chunk_id"])
        lo, hi = c["start"], c["end"]
        artifact = source["artifacts"]["parsed"]["id"]
        require(
            chunk.start <= lo < hi <= chunk.end
            and c["quote"] == body[lo:hi] == chunk.text[lo - chunk.start : hi - chunk.start],
            "unverified span",
        )
        c.update(artifact_id=artifact, position_verified=True, page=chunk.page)
        boundaries.update(verified_breaks(body, version, artifact, chunks))
    return prompt, catalog, boundaries


async def candidate(prompt, catalog, draft, boundaries, version=SECTION_FORMAT):
    async def chunks():
        for i in range(0, len(draft), 13):
            yield draft[i : i + 13]

    viewer = GroundedAnswer.from_format(prompt, catalog, version, boundaries=boundaries)
    answer = "".join([piece async for piece in viewer.stream(chunks())])
    quotes = viewer.quotes_for(answer)
    require(len(answer.split("\n\n")) <= MAX_RECORDS and viewer.checks <= 2, "record limit")
    require(
        {k for k in reference_ids(answer) if k.startswith("D")} == set(quotes), "citation mismatch"
    )
    for key, spans in quotes.items():
        c = viewer.entries[key]["citation"]
        require(
            checked_quotes(c, spans) == spans and all(len(s["quote"]) <= 600 for s in spans),
            "unverified quote",
        )
    return dict(answer=answer, quotes=quotes)


async def run(output, *, intent=False, bound=False):
    sys.addaudithook(reject_connections)
    before = fingerprint()
    checksum, versions = corpus()
    details = {}
    summary = dict(
        source=digest(canonical_json(before).encode()),
        corpus=checksum,
        script=digest(Path(__file__).read_bytes()),
        provider_calls=0,
        baseline=INTENT_FORMAT if bound else SECTION_FORMAT if intent else RELATION_FORMAT,
        candidate=BOUND_FORMAT if bound else INTENT_FORMAT if intent else SECTION_FORMAT,
    )
    batches = [("intent", exposed(checksum, intent=True))] if bound else []
    for name, rows in (
        *batches,
        ("exposed", exposed(checksum)),
        ("current", frozen_rows(CURRENT, checksum)),
        ("older", frozen_rows(PRIOR, checksum)),
    ):
        changes = []
        records = {}
        for key, row in rows.items():
            prompt, catalog, boundaries = restore(row, versions)
            draft = row["drafts"][0]["draft"]
            if not row["answer"]:
                require(not draft and row["status"] == "partial", "expected original interruption")
                old = new = dict(answer="", quotes={})
            elif bound:
                old = await candidate(prompt, catalog, draft, boundaries, INTENT_FORMAT)
                new = await candidate(prompt, catalog, draft, boundaries, BOUND_FORMAT)
            else:
                old = await render(prompt, catalog, draft, RELATION_FORMAT)
                new = await candidate(prompt, catalog, draft, boundaries)
            if name == ("intent" if bound else "exposed"):
                require(
                    old
                    == dict(
                        answer=row["answer"],
                        quotes={
                            c["id"]: c["supporting_quotes"]
                            for c in row["citations"]
                            if c.get("supporting_quotes")
                        },
                    ),
                    "archived renderer mismatch",
                )
            if intent and row["answer"]:
                old, new = new, await candidate(prompt, catalog, draft, boundaries, INTENT_FORMAT)
            if old != new:
                changes.append(key)
            records[key] = dict(before=old, after=new)
        summary[name] = dict(rows=len(records), changed=changes)
        details[name] = records
    require(before == fingerprint(), "implementation drift")
    save(output, summary, details)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    pair = parser.add_mutually_exclusive_group()
    pair.add_argument("--intent", action="store_true", help="Compare v16 with v17")
    pair.add_argument("--bound", action="store_true", help="Compare v17 with v18")
    args = parser.parse_args()
    asyncio.run(run(args.output, intent=args.intent, bound=args.bound))
