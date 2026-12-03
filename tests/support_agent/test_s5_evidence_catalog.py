"""B04-B / TC-S2-06, TC-S5-02/07: saved evidence and compose citations."""

from copy import deepcopy

import pytest
from sqlalchemy import select

from techresearch.storage import SupportArtifact, SupportChunk, SupportSource, SupportSourceVersion
from techresearch.support.context_budget import ContextBuilder
from techresearch.support.ingestion import IngestionService
from techresearch.support.retrieval import SupportRetrievalService


@pytest.fixture
def evidence(session_factory, users, tmp_path, support_sizing_counter):
    from techresearch.support.answer import SupportEvidenceCatalog

    owner, other = users
    service = IngestionService(session_factory, tmp_path, counter=support_sizing_counter)
    job = service.create_job(owner, "self://b04/manual", "演示手册", "# 队列🙂\n\nworker需要监听正确队列。".encode(), "text/markdown", idempotency_key="b04-manual")
    service.run(job.id)
    with session_factory() as session:
        chunk = session.scalar(select(SupportChunk).where(SupportChunk.version_id == job.version_id).order_by(SupportChunk.ordinal))
        version = session.get(SupportSourceVersion, job.version_id)
        source = session.get(SupportSource, job.source_id)
        hit = SupportRetrievalService._hit((chunk, version, source))
        artifact = session.scalar(select(SupportArtifact).where(SupportArtifact.version_id == job.version_id, SupportArtifact.kind == "parsed"))
    observation = {"kind":"retrieval", "observation_id":"saved-observation", "hits":[hit]}
    return {"catalog":SupportEvidenceCatalog(session_factory, owner),"owner":owner,"other":other,"observation":observation,"artifact":artifact,"job":job}


def test_b04_catalog_document_matches_saved_version_and_original_location(evidence):
    entries, gaps = evidence["catalog"].build([evidence["observation"]], {})
    assert not gaps and len(entries) == 1
    entry = entries[0]
    assert entry["id"] == "D1" and entry["observation_id"] == "saved-observation"
    assert entry["citation"]["artifact_id"] == evidence["artifact"].id
    assert entry["citation"]["source_version_id"] == evidence["job"].version_id
    assert entry["citation"]["quote"] == evidence["observation"]["hits"][0]["citation"]["quote"]


@pytest.mark.parametrize("field,value", [
    ("quote","伪造的原文"), ("start",-1), ("end",999999), ("start",True),
    ("source_version_id","wrong-version"), ("chunk_id","wrong-chunk"),
    ("artifact_id","wrong-artifact"), ("page",999),
])
def test_b04_catalog_rejects_fabricated_document_location(evidence, field, value):
    observation = deepcopy(evidence["observation"])
    observation["hits"][0]["citation"][field] = value
    entries, gaps = evidence["catalog"].build([observation], {})
    assert entries == [] and gaps


def test_b04_catalog_rejects_foreign_source(evidence, session_factory):
    from techresearch.support.answer import SupportEvidenceCatalog
    entries, gaps = SupportEvidenceCatalog(session_factory, evidence["other"]).build([evidence["observation"]], {})
    assert entries == [] and gaps


def test_b04_catalog_rechecks_artifact_hash_after_generation(evidence):
    from pathlib import Path
    entries, _ = evidence["catalog"].build([evidence["observation"]], {})
    Path(evidence["artifact"].path).write_text('{"body":"altered"}', encoding="utf-8")
    valid, gaps = evidence["catalog"].revalidate(entries, {})
    assert valid == [] and gaps


def test_b04_answer_requires_existing_references_when_evidence_was_provided(evidence):
    entries, _ = evidence["catalog"].build([evidence["observation"]], {})
    valid, gaps = evidence["catalog"].check_answer("请核对队列[D1]。", entries)
    assert len(valid) == 1 and valid[0]["id"] == "D1" and not gaps
    assert evidence["catalog"].check_answer("无引用的结论。", entries)[1]
    assert evidence["catalog"].check_answer("伪造引用[D99]。", entries)[1]


@pytest.mark.parametrize("context,observed_at", [
    ({"environment_id":"different"}, "2026-11-22T00:00:00Z"),
    ({"environment_id":"demo"}, "2026-11-22T00:00:00"),
])
def test_b04_runtime_evidence_cannot_change_environment_or_omit_timezone(evidence, context, observed_at):
    observation = {"kind":"tool","observation_id":"tool-o","environment_id":"demo","observed_at":observed_at,"tool_name":"get_worker_status","result":{"status":"ok"}}
    entries, gaps = evidence["catalog"].build([observation], context)
    assert entries == [] and gaps


def test_b04_runtime_evidence_preserves_sample_time(evidence):
    observation = {"kind":"tool","observation_id":"tool-o","environment_id":"demo","observed_at":"2026-11-22T00:00:00Z","tool_name":"get_worker_status","result":{"status":"unavailable"}}
    entries, gaps = evidence["catalog"].build([observation], {"environment_id":"demo"})
    assert entries
    assert entries[0]["id"] == "O1" and not gaps
    assert entries[0]["observed_at"] == observation["observed_at"]


@pytest.mark.parametrize("repeats", [2, 9])
def test_d3_repeated_verified_document_uses_one_slot_and_latest_observation(evidence, repeats):
    observations = [{**deepcopy(evidence["observation"]), "observation_id": f"repeated:{i}"} for i in range(repeats)]
    entries, gaps = evidence["catalog"].build(observations, {})
    assert len(entries) == 1 and not gaps, "repeated retrieval cannot exhaust a distinct-evidence catalog"
    assert entries[0]["id"] == "D1" and entries[0]["observation_id"] == f"repeated:{repeats - 1}"


def test_d3_repeated_identity_does_not_skip_provenance_validation(evidence):
    bad = deepcopy(evidence["observation"])
    bad["observation_id"] = "tampered:2"
    bad["hits"][0]["citation"]["provenance"] = {"forged": "location"}
    entries, gaps = evidence["catalog"].build([evidence["observation"], bad], {})
    assert len(entries) == 1 and gaps
    assert entries[0]["observation_id"] == evidence["observation"]["observation_id"]


def test_d3_different_verified_ranges_in_same_chunk_remain_distinct(evidence):
    changed = deepcopy(evidence["observation"])
    citation = changed["hits"][0]["citation"]
    assert len(citation["quote"]) >= 2
    citation["end"] -= 1
    citation["quote"] = citation["quote"][:-1]
    changed["observation_id"] = "range:2"
    entries, gaps = evidence["catalog"].build([evidence["observation"], changed], {})
    assert len(entries) == 2 and not gaps
    assert [entry["id"] for entry in entries] == ["D1", "D2"]


def test_d3_repeated_runtime_samples_are_not_document_duplicates(evidence):
    observations = [{"kind": "tool", "observation_id": f"sample:{i}", "environment_id": "demo",
                     "observed_at": f"2026-11-22T00:00:0{i}Z", "tool_name": "get_worker_status", "result": {"status": "ok"}} for i in (1, 2)]
    entries, gaps = evidence["catalog"].build(observations, {"environment_id": "demo"})
    assert len(entries) == 2 and not gaps and [entry["id"] for entry in entries] == ["O1", "O2"]


@pytest.mark.parametrize("unique", [16, 17])
def test_d3_distinct_evidence_limit_remains_bounded_in_component_catalog(unique):
    from techresearch.support.answer import SupportEvidenceCatalog

    # Explicit component documents cannot prove saved-source verification.
    observation = {"kind": "retrieval", "observation_id": "component:1", "hits": [
        {"citation": {"source_version_id": "component-version", "chunk_id": f"c{i}",
                      "start": i, "end": i + 1, "quote": "x"}} for i in range(unique)
    ]}
    entries, gaps = SupportEvidenceCatalog(None, "component-owner").build([observation], {})
    assert len(entries) == 16 and bool(gaps) == (unique == 17)


def test_b04_compose_catalog_only_contains_observations_kept_in_request(support_sizing_counter):
    observations = [{"observation_id":f"o{i}","kind":"tool","result":{"logs":"队列日志"*3000}} for i in range(9)]
    catalog = [{"id":f"O{i+1}","kind":"runtime","observation_id":f"o{i}","observed_at":"2026-11-22T00:00:00Z"} for i in range(9)]
    built = ContextBuilder(support_sizing_counter).build_compose(system="回答并引用目录编号",question="检查队列",messages=[],confirmed_context={},context_revision=0,observations=observations,allowed_tools=[],step=2,limits={},evidence_catalog=catalog)
    import json
    data = json.loads(built.prompt)
    assert data.get("evidence_catalog")
    kept = set(built.metadata["observation_ids"])
    assert all(row["observation_id"] in kept for row in data["evidence_catalog"])
    assert kept != {row["observation_id"] for row in observations}


@pytest.mark.parametrize("mode", ["valid", "missing", "damaged"])
async def test_b04_saved_document_graph_citations_survive_snapshot_and_report(evidence, session_factory, support_sizing_counter, mode):
    from pathlib import Path
    from uuid import uuid4

    from techresearch.support.agent import SupportReActEngine
    from techresearch.support.checkpoints import SupportGraphPersistence
    from techresearch.support.events import SupportEventStore
    from techresearch.support.reports import SupportReportService
    from techresearch.support.runtime import SupportRunRuntime

    class Model:
        def __init__(self):
            self.calls = 0

        async def generate(self, system, prompt, schema):
            self.calls += 1
            return schema.model_validate({"kind":"retrieve", "query":"队列"} if self.calls == 1 else {"kind":"finish", "answer":"旧答案不得发布"})

        async def stream_text(self, system, prompt):
            import json
            catalog = json.loads(prompt)["evidence_catalog"]
            assert catalog and catalog[0]["citation"]["position_verified"]
            if mode == "damaged":
                Path(evidence["artifact"].path).write_text('{"body":"altered"}', encoding="utf-8")
            yield "核对监听的队列。" if mode == "missing" else "核对监听的队列[D1]。"

    class Retrieval:
        async def search(self, *args, **kwargs):
            return evidence["observation"]["hits"]

    owner = evidence["owner"]
    store = SupportEventStore(session_factory)
    created = store.append_user_message(owner, "证据闭环", "队列如何配置", uuid4().hex)
    runtime = SupportRunRuntime(session_factory)
    claim = runtime.claim(owner, created["run_id"])
    engine = SupportReActEngine(Model(), Retrieval(), object(), owner_id=owner, counter=support_sizing_counter,
        persistence=SupportGraphPersistence(session_factory, claim))
    result = await runtime.execute(claim, engine, "队列如何配置")
    assert result.status == ("completed" if mode == "valid" else "partial")
    assert bool(result.citations) == (mode == "valid")
    snapshot = store.snapshot(owner, created["conversation_id"])
    assert snapshot["messages"][-1]["citations"] == result.citations
    report = SupportReportService(session_factory).create(owner, claim.run_id)
    assert report["data"]["citations"] == result.citations
    if mode == "valid":
        assert "[D1]" in report["markdown"] and evidence["artifact"].id == result.citations[0]["artifact_id"]
