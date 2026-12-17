"""Replay archived reference windows using local parsing and temporary PostgreSQL tables."""

import argparse
import hashlib
import json
import os
import re
from pathlib import Path
from types import SimpleNamespace

import jieba
from sqlalchemy import create_engine, select, text
from sqlalchemy.engine import make_url

from techresearch.storage import SupportChunk
from techresearch.support.chunking import structural_regions
from techresearch.support.ingestion import IngestionService
from techresearch.support.lexical import identifier_terms, tokenize
from techresearch.support.retrieval import keyword_rows
from techresearch.support.review import SupportReviewService, _check_parent_ranges
from techresearch.support.tokenization import DEFAULT_RESOURCE_DIR, QwenSizingCounter


def read(path):
    return json.loads(path.read_bytes())


def legacy(text):
    return " ".join(word for word in jieba.cut_for_search(text.lower()) if re.search(r"\w", word))


def rebuild(corpus, docs):
    sources = (corpus / "sources").resolve()
    counter = QwenSizingCounter.from_directory(DEFAULT_RESOURCE_DIR)
    service = IngestionService(None, sources, counter=counter, context_policy="parent_child_v1")
    chunks = {}
    for doc in docs:
        original = doc["artifacts"]["original"]
        path = (sources / original["path"]).resolve()
        if not path.is_relative_to(sources):
            raise ValueError("unexpected source path")
        version = SimpleNamespace(id=doc["source_version_id"], media_type=doc["media_type"], raw_hash=doc["raw_hash"])
        artifact = SimpleNamespace(path=path, sha256=original["sha256"], byte_size=original["byte_size"])
        parsed, _, rows = service._prepare_publication(version, artifact)
        if parsed.body != doc["body"]:
            raise ValueError("normalization drift")
        regions = structural_regions(parsed)
        for chunk in rows:
            # Stable tie breaking across runs. Old IDs belong only to old chunks.
            chunk.id = f"{version.id}/{chunk.ordinal:06d}"
            saved = SupportReviewService._chunk(parsed, chunk, regions)
            chunks[chunk.id] = dict(saved, source_version_id=version.id)
            if span := chunk.metadata_.get("parent_span"):
                if counter.count(parsed.body[slice(*span)]) > 768:
                    raise ValueError("oversized parent")
        _check_parent_ranges(rows)
    return chunks


def cases(batches, archived):
    for batch in batches:
        questions = {row["case_id"]: row["question"] for row in read(batch / "questions.json")}
        for row in read(batch / "rubric.json"):
            refs = row["references"]
            for ref in refs:
                original = archived[ref["chunk_id"]]
                if (any(original[k] != ref[k] for k in ("source_version_id", "start", "end"))
                        or original["text"] != ref["quote"]):
                    raise ValueError("reference does not match archived corpus")
            if refs:
                yield row["case_id"], questions[row["case_id"]], refs


def overlap(chunk, ref):
    # A location hit cannot establish that the text answers the question.
    if chunk["source_version_id"] != ref["source_version_id"]:
        return False
    common = min(chunk["end"], ref["end"]) - max(chunk["start"], ref["start"])
    return common * 2 >= min(len(chunk["text"]), len(ref["quote"]))


def replay(connection, chunks, questions, stored=None):
    connection.exec_driver_sql(
        "CREATE TEMP TABLE support_chunks (id text PRIMARY KEY, terms tsvector) ON COMMIT DROP"
    )
    connection.execute(
        text("INSERT INTO pg_temp.support_chunks VALUES (:key, to_tsvector('simple', :terms))"),
        [{"key": k, "terms": stored[k] if stored is not None else tokenize(c["text"])}
         for k, c in chunks.items()],
    )
    connection.exec_driver_sql("CREATE INDEX ON pg_temp.support_chunks USING gin(terms)")
    records = {}
    for key, question, refs in questions:
        query, names = (legacy(question), []) if stored is not None else (tokenize(question), identifier_terms(question))
        rows = keyword_rows(connection, select(SupportChunk.id), query, names, limit=None)
        ranked = [chunks[row.id] for row in rows]
        ranks = [next((i for i, c in enumerate(ranked, 1) if overlap(c, ref)), None) for ref in refs]
        records[key] = {
            "reference_ranks": ranks, "candidates": len(rows),
            "first": ranked[0]["id"] if ranked else None,
        }
    all_ranks = [r["reference_ranks"] for r in records.values()]
    return {
        "chunks": len(chunks),
        "sizing_tokens": sum(c["metadata"]["token_count"] for c in chunks.values()),
        "references": sum(map(len, all_ranks)),
        "reference_hits_at_20": sum(bool(i and i <= 20) for ranks in all_ranks for i in ranks),
        "questions": len(questions),
        "all_at_20": sum(all(i and i <= 20 for i in ranks) for ranks in all_ranks),
        "cases": records,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--corpus", type=Path, required=True)
    parser.add_argument("--vectors", type=Path, required=True)
    parser.add_argument("--batch", type=Path, action="append", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    url = make_url(os.environ["RESEARCH_TEST_DATABASE_URL"])
    if url.database != "research_test" or url.host not in {"127.0.0.1", "localhost", "::1"}:
        raise ValueError("use an isolated local research_test PostgreSQL database")
    path = args.corpus / "new-corpus-and-index.json"
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    docs = read(path)["snapshot"]["versions"]
    archived = {c["id"]: dict(c, source_version_id=d["source_version_id"]) for d in docs for c in d["chunks"]}
    stored = {}
    for file in args.vectors.glob("*.json"):
        part = read(file)
        if part["corpus_sha"] != digest:
            raise ValueError("archived term source mismatch")
        for key, words, _ in part["rows"]:
            stored[key] = words
    if stored.keys() != archived.keys() or any(legacy(c["text"]) != stored[k] for k, c in archived.items()):
        raise ValueError("legacy terms do not reproduce")
    questions = list(cases(args.batch, archived))
    if len({key for key, _, _ in questions}) != len(questions):
        raise ValueError("duplicate case IDs")
    rebuilt = rebuild(args.corpus, docs)
    result = {"corpus_sha256": digest, "documents": len(docs), "model_calls": 0}
    engine = create_engine(url)
    try:
        for name, chunks, terms in (
            ("archived", archived, stored), ("terms_only", archived, None), ("parent_child", rebuilt, None),
        ):
            with engine.begin() as conn:
                result[name] = replay(conn, chunks, questions, terms)
            print(name, {k: v for k, v in result[name].items() if k != "cases"})
    finally:
        engine.dispose()
    with args.output.open("x", encoding="utf8") as stream:
        json.dump(result, stream, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    main()
