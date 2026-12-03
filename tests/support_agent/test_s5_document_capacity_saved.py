"""Real saved sixteen-document references retain quote identity through export."""

from uuid import uuid4

import pytest
from sqlalchemy import select

from techresearch.storage import SupportArtifact, SupportChunk
from techresearch.support.answer import SupportAnswerSink
from techresearch.support.events import SupportEventStore
from techresearch.support.ingestion import IngestionService
from techresearch.support.reports import SupportReportService
from techresearch.support.runtime import SupportRunRuntime


@pytest.mark.asyncio
async def test_sixteen_saved_documents_revalidate_snapshot_and_dual_export(session_factory, users, tmp_path, support_sizing_counter):
    owner, _ = users
    raw = "\n\n".join(f"# Setting {i}\n\nExact setting value {i}: {100 + i}." for i in range(16)).encode()
    ingestion = IngestionService(session_factory, tmp_path, counter=support_sizing_counter)
    job = ingestion.create_job(owner, "self://document-capacity/" + uuid4().hex, "Sixteen settings", raw,
                               "text/markdown", idempotency_key=uuid4().hex)
    ingestion.run(job.id)
    with session_factory() as session:
        chunks = list(session.scalars(select(SupportChunk).where(SupportChunk.version_id == job.version_id)
                                       .order_by(SupportChunk.ordinal)))
        artifact = session.scalar(select(SupportArtifact).where(SupportArtifact.version_id == job.version_id,
                                                                 SupportArtifact.kind == "parsed"))
    assert len(chunks) == 16
    hits = [{"citation": {"source_version_id": job.version_id, "artifact_id": artifact.id,
                           "chunk_id": row.id, "start": row.start, "end": row.end,
                           "quote": row.text, "page": row.page, "provenance": row.provenance}}
            for row in chunks]
    store = SupportEventStore(session_factory)
    accepted = store.append_user_message(owner, "资料目录", "核对第九与第十六项的原文", uuid4().hex)
    claim = SupportRunRuntime(session_factory).claim(owner, accepted["run_id"])
    sink = SupportAnswerSink(session_factory, claim)
    observations = [{"kind": "retrieval", "observation_id": "sixteen-saved", "hits": hits}]
    entries, gaps, audit = sink.catalog.build_with_audit(observations, {})
    assert not gaps and audit["document_limit"] == 16
    assert len(entries) == audit["selected_document_count"] == 16
    assert all(row["citation"]["position_verified"] is True for row in entries)
    answer = "第九项值108[D9]；第十六项值115[D16]。"

    async def source():
        yield answer

    composed = await sink.collect(source())
    valid, gaps = sink.catalog.revalidate(entries, {})
    assert not gaps
    citations, gaps = sink.catalog.check_answer(composed["content"], valid)
    assert not gaps and [row["id"] for row in citations] == ["D9", "D16"]
    assert [row["chunk_id"] for row in citations] == [chunks[8].id, chunks[15].id]
    store.finish_run(owner, claim.run_id, "completed", answer, {"citations": citations},
                     expected_attempt=claim.attempt, lease_token=claim.lease_token,
                     message_id=composed["message_id"])
    snapshot = store.snapshot(owner, accepted["conversation_id"])
    assert snapshot["messages"][-1]["citations"] == citations
    report = SupportReportService(session_factory).create(owner, claim.run_id)
    assert report["data"]["answer"] == answer and report["data"]["citations"] == citations
    for format_ in ("markdown", "html"):
        for row in citations:
            assert f"[{row['id']}]" in report[format_]
            assert row["chunk_id"] in report[format_]
            assert row["quote"] in report[format_]
            assert f"{row['start']}:{row['end']}" in report[format_]
