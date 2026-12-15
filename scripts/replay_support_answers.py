"""Re-render a frozen v13 evaluation without building an agent or contacting a provider."""

import argparse
import asyncio
import hashlib
import json
import re
from copy import deepcopy
from pathlib import Path

from techresearch.support.answer_scope import ANSWER_HINT
from techresearch.support.context_budget import canonical_json
from techresearch.support.grounded_answer import (
    DEFINITION_FORMAT,
    MAX_RECORDS,
    SEMANTIC_FORMAT,
    GroundedAnswer,
)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def require(value, message):
    if not value:
        raise ValueError(message)


def packet(row):
    (prompt,) = row["compose_inputs"]
    require(prompt["answer_format"] == ANSWER_HINT, "unexpected answer format")
    catalog = deepcopy(prompt["evidence_catalog"])
    observations = {item["observation_id"]: item for item in row["observations"]}
    selected = {
        item["catalog_id"]: item
        for event in row["events"]
        for item in event["payload"].get("catalog_selection", {}).get("selected_documents", [])
    }
    for entry in catalog:
        if entry["kind"] != "document":
            obs = observations[entry["observation_id"]]
            entry.update({k: obs[k] for k in ("environment_id", "observed_at", "tool_name")})
            continue
        key = entry["id"]
        citation = entry["citation"]
        parts = citation.pop("passages")
        quote = "".join(parts[f"{key}.{i + 1}"] for i in range(len(parts)))
        identity = selected[key]["identity"]
        require(
            selected[key]["observation_id"] == entry["observation_id"]
            and identity["source_version_id"] == citation["source_version_id"]
            and digest(quote.encode()) == identity["quote_sha256"]
            and identity["end"] - identity["start"] == len(quote),
            f"document mismatch for {key}",
        )
        citation.update(
            quote=quote, start=identity["start"], end=identity["end"], chunk_id=identity["chunk_id"]
        )
    return canonical_json(prompt), catalog


async def render(prompt, catalog, draft, version):
    async def chunks():
        for index in range(0, len(draft), 13):
            yield draft[index : index + 13]

    renderer = GroundedAnswer.from_format(prompt, catalog, version)
    answer = "".join([piece async for piece in renderer.stream(chunks())])
    quotes = renderer.quotes_for(answer)
    require(len(answer.split("\n\n")) <= MAX_RECORDS and renderer.checks <= 2, "too many records")
    require(set(re.findall(r"\[(D\d+)\]", answer)) == set(quotes), "citation mismatch")
    for key, spans in quotes.items():
        doc = next(entry["citation"] for entry in catalog if entry["id"] == key)
        for span in spans:
            start = span["start"] - doc["start"]
            end = span["end"] - doc["start"]
            require(
                0 <= start < end <= len(doc["quote"])
                and end - start <= 600
                and doc["quote"][start:end] == span["quote"],
                f"bad span for {key}",
            )
    for key in re.findall(r"\[(O\d+)\]", answer):
        require(f"{renderer.runtime[key]} [{key}]。" in answer, f"incorrect reading for {key}")
    return {"answer": answer, "quotes": quotes}


async def replay(base):
    freeze = json.loads((base / "freeze.json").read_bytes())
    raw = (base / "plan.json").read_bytes()
    require(digest(raw) == freeze["plan"], "plan hash mismatch")
    ids = json.loads(raw)["case_ids"]
    require(ids and len(set(ids)) == len(ids) == len(freeze["answers"]), "incomplete batch")
    for case_id in ids:
        require(re.fullmatch("[a-zA-Z0-9_-]+", case_id), "invalid case id")
        filename = f"{case_id}.json"
        data = (base / "answers" / filename).read_bytes()
        require(digest(data) == freeze["answers"][filename], f"hash mismatch for {case_id}")
        row = json.loads(data)
        require(row["case_id"] == case_id, "wrong case id")
        result = {"case_id": case_id, "original_sha256": digest(data)}
        saved = {
            "answer": row["answer"],
            "quotes": {
                z["id"]: z["supporting_quotes"]
                for z in row["citations"]
                if z.get("supporting_quotes")
            },
        }
        if not saved["answer"]:
            require(
                row["status"] == "partial"
                and not saved["quotes"]
                and "供应商文本流未正常结束" in row["gaps"],
                "unexpected empty answer",
            )
            yield dict(result, interrupted=True, changed=False, output=saved)
            continue
        prompt, catalog = packet(row)
        (draft,) = row["drafts"]
        original = await render(prompt, catalog, draft["draft"], DEFINITION_FORMAT)
        require(original == saved, f"baseline failed to reproduce {case_id}")
        output = await render(prompt, catalog, draft["draft"], SEMANTIC_FORMAT)
        yield dict(result, interrupted=False, changed=original != output, output=output)


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("batches", nargs="+", type=Path)
    parser.add_argument(
        "--output", type=Path, required=True, help="New local directory for sensitive replay data"
    )
    args = parser.parse_args()
    sources = Path(__file__).resolve().parents[1] / "src" / "techresearch"
    rows = [row for base in args.batches async for row in replay(base)]
    require(len({r["case_id"] for r in rows}) == len(rows), "duplicate ids")
    receipt = {
        "source": {
            p.relative_to(sources).as_posix(): digest(p.read_bytes())
            for p in sorted(sources.rglob("*.py"))
        },
        "script": digest(Path(__file__).read_bytes()),
        "inputs": [digest((b / "freeze.json").read_bytes()) for b in args.batches],
        "baseline": DEFINITION_FORMAT,
        "candidate": SEMANTIC_FORMAT,
        "rows": len(rows),
        "interrupted": sum(r["interrupted"] for r in rows),
        "changed": [r["case_id"] for r in rows if r["changed"]],
        "quotes": sum(len(spans) for r in rows for spans in r["output"]["quotes"].values()),
        "observations": sum(len(re.findall(r"\[O\d+\]", r["output"]["answer"])) for r in rows),
        "output_sha256": digest(canonical_json(rows).encode()),
    }
    args.output.mkdir(parents=True, exist_ok=False)
    (args.output / "answers.json").write_bytes(canonical_json(rows).encode())
    (args.output / "receipt.json").write_text(json.dumps(receipt, indent=2), encoding="utf-8")
    print({k: v for k, v in receipt.items() if k != "source"})


if __name__ == "__main__":
    asyncio.run(main())
