"""Persist two-digit runtime references and export their original identities.

Uses an explicit scripted stream and local test PostgreSQL, not a real model.
"""

from uuid import uuid4

import pytest

from techresearch.support.answer import SupportAnswerSink
from techresearch.support.events import SupportEventStore
from techresearch.support.reports import SupportReportService
from techresearch.support.runtime import SupportRunRuntime

from .test_s5_runtime_catalog_capacity import observation


@pytest.mark.asyncio
async def test_twenty_current_tool_references_survive_persistence_snapshot_and_both_exports(session_factory, users):
    owner, _ = users
    store = SupportEventStore(session_factory)
    accepted = store.append_user_message(owner, "运行证据引用", "分别核对较早与最新工具采样", uuid4().hex)
    claim = SupportRunRuntime(session_factory).claim(owner, accepted["run_id"])
    sink = SupportAnswerSink(session_factory, claim)
    tools = [observation(i) for i in range(20)]
    entries, gaps = sink.catalog.build(tools, {"environment_id": "test-environment"})
    assert not gaps and len(entries) == 20
    for item in tools:
        store.append_event(owner, claim.run_id, "observation.recorded", item,
                           expected_attempt=claim.attempt, lease_token=claim.lease_token)

    answer = "较早工具采样[O9]；最新工具采样[O20]。"

    async def source():
        yield answer[:12]
        yield answer[12:]

    composed = await sink.collect(source())
    valid, gaps = sink.catalog.revalidate(entries, {"environment_id": "test-environment"})
    assert not gaps
    citations, gaps = sink.catalog.check_answer(composed["content"], valid)
    assert not gaps and [c["id"] for c in citations] == ["O9", "O20"]
    store.finish_run(owner, claim.run_id, "completed", answer, {"citations": citations},
                     expected_attempt=claim.attempt, lease_token=claim.lease_token,
                     message_id=composed["message_id"])
    snapshot = store.snapshot(owner, accepted["conversation_id"])
    saved = snapshot["messages"][-1]
    assert saved["content"] == answer and saved["citations"] == citations
    assert [c["observation_id"] for c in saved["citations"]] == [tools[8]["observation_id"], tools[19]["observation_id"]]
    assert [c["observed_at"] for c in saved["citations"]] == [tools[8]["observed_at"], tools[19]["observed_at"]]
    report = SupportReportService(session_factory).create(owner, claim.run_id)
    assert report["data"]["answer"] == answer and report["data"]["citations"] == citations
    assert all(ref in report["markdown"] and ref in report["html"] for ref in ("[O9]", "[O20]"))
    for format_name in ("markdown", "html"):
        assert all(str(c[field]) in report[format_name]
                   for c in citations for field in ("observation_id", "observed_at", "tool_name"))
