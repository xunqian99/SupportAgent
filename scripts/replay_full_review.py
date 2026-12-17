"""Offline mechanics test for two immutable SupportAgent draft sets. No network or database."""

import argparse
import asyncio
import hashlib
import json
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

from techresearch.support.full_review import FullReviewAnswer
from techresearch.support.grounded_answer import RAG_V5_FORMAT, GroundedAnswer
from techresearch.support.rag_policy import review_requirements
from techresearch.support.section_context import verified_breaks
from techresearch.support.semantic_rag import FullRetrievalPlan, action_for
from techresearch.support.tokenization import DEFAULT_RESOURCE_DIR, QwenSizingCounter


def load(path):
    return json.loads(path.read_bytes())


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def restore(row, versions):
    packet = row["compose_inputs"][0]
    entries = []
    grouped = {}
    for hit, e in zip(row["observations"][0]["hits"], packet["evidence_catalog"], strict=True):
        c = hit["citation"]
        doc = versions[c["source_version_id"]]
        chunk = next(chunk for chunk in doc["chunks"] if chunk["id"] == c["chunk_id"])
        grouped.setdefault(c["source_version_id"], []).append(SimpleNamespace(**chunk))
        assert c["quote"] == doc["body"][c["start"]:c["end"]]
        text = c["quote"][:2000]
        assert text == "".join(e["citation"]["passages"].values())
        entries.append({**e, "citation": {**c, "title": hit["title"], "uri": hit["uri"],
                                         "artifact_id": doc["artifacts"]["parsed"]["id"],
                                         "quote": text, "end": c["start"] + len(text), "position_verified": True}})
    boundaries = {b for vid, chunks in grouped.items()
                  for b in verified_breaks(versions[vid]["body"], vid, versions[vid]["artifacts"]["parsed"]["id"], chunks)}
    return packet, entries, boundaries


async def stream(text):
    for i in range(0, len(text), 17):
        yield text[i:i + 17]


async def baseline(packet, entries, draft):
    original = GroundedAnswer.from_format(json.dumps(packet, ensure_ascii=False), entries, RAG_V5_FORMAT)
    text = "".join([s async for s in original.stream(stream(draft))])
    return text, original.quotes_for(text)


async def replay(folder, corpus, counter):
    frozen, plan = load(folder / "freeze.json"), load(folder / "plan.json")
    assert sha(folder / "plan.json") == frozen["plan"]
    assert sha(corpus) == plan["corpus"]
    assert all(sha(folder / name) == value for name, value in plan["inputs"].items())
    versions = {v["source_version_id"]: v for v in load(corpus)["snapshot"]["versions"]}
    counts, results = Counter(), []
    for q in load(folder / "questions.json"):
        key = q["case_id"]
        path = folder / "answers" / (key + ".json")
        assert sha(path) == frozen["answers"][path.name]
        row = load(path)
        assert row["case_id"] == key
        original = FullRetrievalPlan.model_validate(row["plans"][0])
        new = original.checked(q["question"])
        if not row["drafts"]:
            assert new["intent"] == "missing"
            question = action_for("missing", q["question"], missing=new["missing_evidence"],
                                  fields=new["missing_fields"]).question
            assert all(field in question for field in new["missing_fields"])
            counts["clarifications"] += 1
            results.append(dict(id=key, question=question, fields=len(new["missing_fields"])))
            continue
        packet, entries, boundaries = restore(row, versions)
        assert packet["question"] == q["question"]
        text, quotes = await baseline(packet, entries, row["drafts"][0])
        assert text == row["answer"] and quotes == {c["id"]: c["supporting_quotes"] for c in row["citations"]}
        counts["exact_baselines"] += 1
        counts["old_requirements"] += len(packet["limits"]["evidence_requirements"])
        counts["planned"] += len(original.evidence_requirements)
        counts["new_requirements"] += len(new["evidence_requirements"])
        packet["limits"]["evidence_requirements"] = new["evidence_requirements"]
        renderer = FullReviewAnswer(json.dumps(packet, ensure_ascii=False), entries, boundaries=boundaries)
        seen = []

        async def generate(system, prompt, schema, seen=seen):
            # Simulate an adversarial accept-all verdict. It cannot certify any answer.
            request = json.loads(prompt)
            seen.append(request)
            ids = [r["claim_id"] for r in request["claims"]]
            return schema.model_validate(dict(
                checks=[dict(claim_id=c, verdict="supported", action="keep", quote_id="") for c in ids],
                coverage=[dict(requirement_id=r, status="covered", claim_ids=ids[:1])
                          for r in request["requirements"]],
            ))

        async def dispatch(category, key, request, work):
            return await work()

        engine = SimpleNamespace(counter=counter, provider=SimpleNamespace(generate=generate), dispatcher=None,
                                 call_profile=lambda: {})
        generated = renderer.reviewed_stream(stream(row["drafts"][0]), engine, {"steps": 1, "max_steps": 12},
                                             dispatch, None, lambda: False)
        result = "".join([s async for s in generated])
        assert len(seen) == 1 and renderer.summary["status"] == "reviewed"
        assert seen[0]["requirements"] == review_requirements(new["evidence_requirements"])
        assert len(result.split("\n\n")) <= 8
        for label, spans in renderer.quotes_for(result).items():
            body = versions[renderer.binder.entries[label]["citation"]["source_version_id"]]["body"]
            for span in spans:
                assert body[span["start"]:span["end"]] == span["quote"]
                counts["verified_spans"] += 1
        counts["mock_reviews"] += 1
        counts["candidates"] += len(seen[0]["claims"])
        results.append(dict(id=key, checks=renderer.fact_checks, mock=renderer.summary))
    return dict(freeze=sha(folder / "freeze.json"), counts=dict(counts), results=results)


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folders", nargs="+", type=Path)
    parser.add_argument("--corpus", required=True, type=Path)
    args = parser.parse_args()
    counter = QwenSizingCounter.from_directory(DEFAULT_RESOURCE_DIR)
    report = [await replay(folder, args.corpus, counter) for folder in args.folders]
    print(json.dumps(dict(mock_only=True, reports=report), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("Replay requires assertions")
    asyncio.run(main())
