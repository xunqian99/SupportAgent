"""Count actual PostgreSQL queries and parsed-file reads in both evidence checks."""

import json
from collections import Counter
from copy import deepcopy
from hashlib import sha256
from pathlib import Path

import pytest
from sqlalchemy import event

from techresearch.storage import (
    SupportArtifact,
    SupportChunk,
    SupportSource,
    SupportSourceVersion,
    now,
)
from techresearch.support.answer import SupportEvidenceCatalog
from techresearch.support.retrieval import SupportRetrievalService


@pytest.fixture
def manuals(session_factory, users, tmp_path):
    owner, other = users
    docs = {}
    with session_factory.begin() as session:
        for name in ("queue", "worker", "private"):
            source = SupportSource(
                owner_id=other if name == "private" else owner,
                uri=f"self://{name}",
                title=name,
            )
            session.add(source)
            session.flush()
            texts = [f"{name} 排查步骤 🙂 {i}" for i in range(3)]
            raw = json.dumps({"body": "".join(texts)}, ensure_ascii=False).encode()
            digest = sha256(raw).hexdigest()
            version = SupportSourceVersion(
                source_id=source.id,
                content_hash=digest,
                raw_hash=digest,
                media_type="text/plain",
                status="ready",
            )
            session.add(version)
            session.flush()
            source.current_version_id = version.id
            path = tmp_path / f"{name}.json"
            path.write_bytes(raw)
            session.add(
                SupportArtifact(
                    version_id=version.id,
                    kind="parsed",
                    path=str(path),
                    media_type="application/json",
                    byte_size=len(raw),
                    sha256=digest,
                )
            )
            hits = []
            offset = 0
            for ordinal, text in enumerate(texts):
                chunk = SupportChunk(
                    version_id=version.id,
                    ordinal=ordinal,
                    kind="paragraph",
                    text=text,
                    embedding_text=text,
                    start=offset,
                    end=offset + len(text),
                    page=1,
                    provenance=[{"block": ordinal}],
                )
                session.add(chunk)
                session.flush()
                offset += len(text)
                hits.append(SupportRetrievalService._hit((chunk, version, source)))
            docs[name] = {"hits": hits, "path": path, "source_id": source.id}
    return SupportEvidenceCatalog(session_factory, owner), docs


@pytest.fixture
def io_counts(manuals, session_factory, monkeypatch):
    _, docs = manuals
    files = {doc["path"] for doc in docs.values()}
    reads, selects = Counter(), []
    original = Path.read_bytes

    def read(path):
        if path in files:
            reads[path.stem] += 1
        return original(path)

    def query(_conn, _cursor, statement, _params, _context, _many):
        if statement.lstrip().upper().startswith("SELECT"):
            selects.append(statement)

    monkeypatch.setattr(Path, "read_bytes", read)
    engine = session_factory.kw["bind"]
    event.listen(engine, "before_cursor_execute", query)
    try:
        yield reads, selects
    finally:
        event.remove(engine, "before_cursor_execute", query)


def observation(hits, name="first"):
    return {"kind": "retrieval", "observation_id": name, "hits": hits}


def test_catalog_queries_and_reads_once_per_phase(manuals, io_counts):
    catalog, docs = manuals
    reads, selects = io_counts
    queue, worker = docs["queue"]["hits"], docs["worker"]["hits"]
    observations = [observation(queue + worker), observation(queue, "latest")]
    before = deepcopy(observations)
    entries, gaps, audit = catalog.build_with_audit(observations, {})
    assert not gaps and len(entries) == 6 and observations == before
    assert audit["duplicate_document_count"] == 3
    assert entries[0]["observation_id"] == "latest"
    assert len(selects) == 1
    assert "embedding" not in selects[0] and "terms" not in selects[0]
    assert reads == {"queue": 1, "worker": 1}
    assert catalog.revalidate(entries, {}) == (entries, [])
    assert len(selects) == 2 and reads == {"queue": 2, "worker": 2}


def test_catalog_validates_each_occurrence_and_filters_owner_before_read(manuals, io_counts):
    catalog, docs = manuals
    reads, selects = io_counts
    queue = docs["queue"]["hits"]
    bad = deepcopy(queue)
    bad[0]["citation"]["provenance"] = [{"block": 99}]
    bad[1]["citation"]["quote"] = "伪造"
    bad[2]["citation"]["source_version_id"] = "wrong"
    entries, gaps, audit = catalog.build_with_audit(
        [
            observation(queue),
            observation(bad + docs["private"]["hits"], "invalid"),
        ],
        {},
    )
    assert gaps and len(entries) == 3
    assert all(entry["observation_id"] == "first" for entry in entries)
    assert audit["rejected_document_count"] == 6 and audit["duplicate_document_count"] == 0
    assert reads == {"queue": 1} and len(selects) == 1


@pytest.mark.parametrize("change", ["tamper", "delete"])
def test_catalog_rechecks_files_and_access_without_invalidating_other_sources(
    manuals,
    io_counts,
    session_factory,
    change,
):
    catalog, docs = manuals
    queue, worker = docs["queue"], docs["worker"]
    entries, gaps = catalog.build([observation(queue["hits"] + worker["hits"])], {})
    assert len(entries) == 6 and not gaps
    if change == "tamper":
        # Same parsed text, different bytes. Only the digest detects this change.
        with queue["path"].open("ab") as file:
            file.write(b" ")
    else:
        with session_factory.begin() as session:
            session.get(SupportSource, queue["source_id"]).deleted_at = now()
    reads, selects = io_counts
    reads.clear()
    selects.clear()
    valid, gaps = catalog.revalidate(entries, {})
    assert valid == entries[3:] and gaps
    assert reads == ({"worker": 1, "queue": 1} if change == "tamper" else {"worker": 1})
    assert len(selects) == 1


def test_catalog_no_file_or_query_for_runtime_only(manuals, io_counts):
    catalog, _ = manuals
    entries, gaps = catalog.build(
        [
            {
                "kind": "tool",
                "observation_id": "probe",
                "observed_at": "2026-12-01T00:00:00Z",
            }
        ],
        {},
    )
    assert len(entries) == 1 and not gaps
    assert catalog.revalidate(entries, {}) == (entries, [])
    assert io_counts == ({}, [])
