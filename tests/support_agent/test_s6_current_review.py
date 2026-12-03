"""L4e current-index review packets: actual PG/files, explicit fake embeddings.

Historical receipt fingerprints detect content changes; they do not authenticate
past ingestion jobs. No provider/network or human-review service is used here.
"""

import hashlib
import struct
from copy import deepcopy
from uuid import uuid4

import pytest
from sqlalchemy import delete, func, select

from techresearch.storage import (
    SupportChunk,
    SupportIngestionJob,
    SupportIngestionOutbox,
    SupportSource,
    SupportSourceVersion,
    now,
)
from techresearch.support.current_review import SupportCurrentReviewService
from techresearch.support.indexing import SupportCorpusIndexService
from techresearch.support.ingestion import IngestionService
from techresearch.support.review import SupportReviewService, _fingerprint, _unsigned_identity

STAMP = "2026-11-29T10:00:00+00:00"
PROFILE = {"model": "test-current-review-embedding", "dimensions": 1024, "profile_version": "fixture-v1"}


def sealed(value):
    saved = deepcopy(value)
    saved["fingerprint"] = _fingerprint(_unsigned_identity(saved))
    return saved


class FixtureProvider:
    embedding_profile = PROFILE

    def __init__(self):
        self.calls = []

    async def embed(self, texts):
        self.calls.append(list(texts))
        return [[0.125 + index * 0.01] * 1024 for index, _ in enumerate(texts)]


def candidate(case_id, aliases, *, category="doc_qa"):
    return {
        "id": case_id, "family": "family-" + case_id, "split": "dev",
        "category": category, "question": "问题" + case_id + "：怎样核对资料和观察的边界？",
        "required_points": ["核对资料原文及其适用范围"], "reference_sources": list(aliases),
        "expected_chunk_ids": [], "gold_bindings": [], "candidate_generated": True,
        "human_reviewed": False, "reviewer": None, "reviewed_at": None,
    }


def mapping(rows):
    return sealed({"schema_version": "support-current-alias-map-v1", "mappings": rows})


def target(record, alias):
    return {"import_fingerprint": record["fingerprint"], "source_alias": alias}


def import_record(owner, sources, *, local=False):
    return sealed({
        "schema_version": "support-local-corpus-import-v1" if local else "support-corpus-import-v1",
        "owner_id": owner, "manifest_fingerprint": "a" * 64,
        "imported_at" if local else "fetched_at": STAMP,
        "status": "completed", "sources": deepcopy(sources),
    })


@pytest.fixture
async def current_corpus(session_factory, users, tmp_path, support_sizing_counter):
    owner, other = users
    root = tmp_path / "current-review-sources"
    ingestion = IngestionService(session_factory, root, counter=support_sizing_counter)
    review = SupportReviewService(session_factory, root)
    sources = []
    for alias, local, text in (
        ("worker-doc", False, "# Worker手册\n\n核对worker实际监听的队列。"),
        ("routing-doc", False, "# 路由手册\n\n路由声明不等同于消费者当前状态。"),
        ("read-only-policy", True, "# 只读政策\n\n没有运行证据时应保留判断缺口。"),
    ):
        uri = "support-manual://supportlab/" + alias if local else "https://docs.celeryq.dev/" + alias
        job = ingestion.create_job(owner, uri, alias, text.encode("utf-8"), "text/markdown", idempotency_key=uuid4().hex)
        ingestion.run(job.id)
        version = review.capture_snapshot(owner, [job.version_id])["versions"][0]
        source = {
            "alias": alias, "component": "SupportLab" if local else "Celery", "declared_version": "manual-1" if local else "5.5.3",
            "attribution": "Project-authored" if local else "BSD-3-Clause", "status": "ready",
            "source_id": job.source_id, "source_version_id": job.version_id, "job_id": job.id,
            "parsed_artifact_id": version["artifacts"]["parsed"]["id"],
            "raw_hash": version["raw_hash"], "content_hash": version["content_hash"],
            "index_status": "keyword_ready", "media_type": "text/markdown",
        }
        if local:
            source.update(uri=uri, imported_at=STAMP, title=alias,
                          code_references=[{"path": "src/techresearch/supportlab_tasks.py", "sha256": "b" * 64}])
        else:
            source.update(url=uri, fetched_at=STAMP)
        sources.append(source)
    official = import_record(owner, sources[:2])
    local_record = import_record(owner, sources[2:], local=True)
    records = [official, local_record]
    cases = [candidate("doc", ["technical", "policy"]),
             candidate("boundary", ["policy"], category="unanswerable"),
             candidate("diagnosis", ["unmapped-fault-runbook"], category="diagnosis")]
    aliases = mapping([
        {"reference_alias": "technical", "targets": [target(official, "routing-doc"), target(official, "worker-doc")]},
        {"reference_alias": "policy", "targets": [target(local_record, "read-only-policy")]},
    ])
    provider = FixtureProvider()
    ids = sorted(source["source_version_id"] for source in sources)
    indexed = await SupportCorpusIndexService(session_factory, root, profile=PROFILE).index_versions(owner, ids, provider)
    # This fixture models a saved-file restore: historical job identities remain
    # only in receipts. No queue row or job is fabricated for the new service.
    with session_factory.begin() as session:
        job_ids = [source["job_id"] for source in sources]
        session.execute(delete(SupportIngestionOutbox).where(SupportIngestionOutbox.job_id.in_(job_ids)))
        session.execute(delete(SupportIngestionJob).where(SupportIngestionJob.id.in_(job_ids)))
    return {
        "sessions": session_factory, "owner": owner, "other": other, "root": root,
        "ingestion": ingestion, "sources": sources, "records": records, "aliases": aliases,
        "cases": cases, "index_snapshot": indexed["index_snapshot"], "provider": provider,
        "service": SupportCurrentReviewService(session_factory, root),
    }


def build(case, *, records=None, index_snapshot=None, aliases=None, cases=None, case_ids=None, owner=None, service=None):
    return (service or case["service"]).build_packet(
        case["owner"] if owner is None else owner,
        case["records"] if records is None else records,
        case["index_snapshot"] if index_snapshot is None else index_snapshot,
        case["aliases"] if aliases is None else aliases,
        case["cases"] if cases is None else cases,
        case_ids=["doc", "boundary"] if case_ids is None else case_ids,
    )


def test_historical_keyword_receipts_bind_current_ready_index_without_current_jobs(current_corpus):
    corpus = current_corpus
    before = deepcopy((corpus["records"], corpus["index_snapshot"], corpus["aliases"], corpus["cases"]))
    calls = deepcopy(corpus["provider"].calls)
    packet = build(corpus, case_ids=["boundary", "doc"])
    assert packet["schema_version"] == "support-current-review-packet-v1"
    assert packet["owner_id"] == corpus["owner"]
    assert packet["status"] == "unreviewed" and packet["human_reviewed"] is False
    assert packet["import_records"] == corpus["records"]
    assert packet["alias_map"] == corpus["aliases"]
    assert packet["index_snapshot"] == corpus["index_snapshot"]
    assert packet["snapshot"]["fingerprint"] == corpus["index_snapshot"]["corpus_snapshot_fingerprint"]
    assert all(version["index_status"] == "ready" for version in packet["snapshot"]["versions"])
    assert packet["selection"]["input_case_ids"] == ["doc", "boundary", "diagnosis"]
    assert packet["selection"]["selected_case_ids"] == ["doc", "boundary"]
    assert packet["selection"]["excluded_case_ids"] == ["diagnosis"]
    assert packet["fingerprint"] == _fingerprint(_unsigned_identity(packet))
    with corpus["sessions"]() as session:
        assert session.scalar(select(func.count()).select_from(SupportIngestionJob).where(
            SupportIngestionJob.owner_id == corpus["owner"],
        )) == 0
        assert session.scalar(select(func.count()).select_from(SupportIngestionOutbox).where(
            SupportIngestionOutbox.job_id.in_([source["job_id"] for source in corpus["sources"]]),
        )) == 0
    assert (corpus["records"], corpus["index_snapshot"], corpus["aliases"], corpus["cases"]) == before
    assert corpus["provider"].calls == calls


def test_one_to_many_bindings_preserve_alias_and_target_order_with_history_only_jobs(current_corpus):
    corpus = current_corpus
    packet = build(corpus)
    case = packet["cases"][0]
    assert case["reference_aliases"] == ["technical", "policy"]
    assert [group["reference_alias"] for group in case["source_bindings"]] == ["technical", "policy"]
    bindings = case["source_bindings"][0]["targets"]
    assert [row["source_alias"] for row in bindings] == ["routing-doc", "worker-doc"]
    assert [row["source_id"] for row in bindings] == [corpus["sources"][1]["source_id"], corpus["sources"][0]["source_id"]]
    for group in case["source_bindings"]:
        for row in group["targets"]:
            declared = next(source for record in corpus["records"] for source in record["sources"]
                            if source["alias"] == row["source_alias"])
            assert row["historical_job_id"] == declared["job_id"]
            assert row["verification"] == "not_verified_in_current_database"
            assert row["source_version_id"] == declared["source_version_id"]
            assert row["parsed_artifact_id"] == declared["parsed_artifact_id"]
    assert case["reference_sources"] == [corpus["sources"][index]["source_id"] for index in (1, 0, 2)]


def test_many_aliases_can_reference_one_source_without_duplicate_reference_ids(current_corpus):
    corpus = current_corpus
    alias_map = mapping([
        {"reference_alias": name, "targets": [target(corpus["records"][0], "worker-doc")]}
        for name in ("first", "second")
    ])
    packet = build(corpus, aliases=alias_map, cases=[candidate("deduplicated", ["second", "first"])], case_ids=["deduplicated"])
    case = packet["cases"][0]
    assert case["reference_aliases"] == ["second", "first"]
    assert case["reference_sources"] == [corpus["sources"][0]["source_id"]]
    assert len(case["source_bindings"]) == 2


def test_packet_never_invents_gold_or_semantic_review(current_corpus):
    packet = build(current_corpus)
    for case in packet["cases"]:
        assert case["gold_bindings"] == case["expected_chunk_ids"] == []
        assert case["human_reviewed"] is False and case["reviewer"] is None and case["reviewed_at"] is None
        assert {"gold_not_selected", "semantic_support_not_reviewed", "source_coverage_unreviewed"} <= set(case["evidence_gaps"])


@pytest.mark.parametrize("case_ids", [[], ["unknown"], ["doc", "doc"], ["diagnosis"], "doc"])
def test_case_selection_is_explicit_nonempty_unique_known_and_non_diagnostic(current_corpus, case_ids):
    with pytest.raises(ValueError):
        build(current_corpus, case_ids=case_ids)


@pytest.mark.parametrize("change", ["signed", "reviewer", "gold", "expected"])
def test_signed_or_preselected_gold_input_is_rejected_without_clearing_it(current_corpus, change):
    cases = deepcopy(current_corpus["cases"])
    if change == "signed":
        cases[0]["human_reviewed"] = True
    elif change == "reviewer":
        cases[0]["reviewer"] = "someone"
    elif change == "gold":
        cases[0]["gold_bindings"] = [{"chunk_id": "preselected"}]
    else:
        cases[0]["expected_chunk_ids"] = ["preselected"]
    before = deepcopy(cases)
    with pytest.raises(ValueError):
        build(current_corpus, cases=cases)
    assert cases == before


@pytest.mark.parametrize("change", ["duplicate_alias", "duplicate_target", "empty_target", "missing_mapping", "unknown_receipt", "unknown_source"])
def test_alias_map_has_no_implicit_fallback_or_ambiguous_targets(current_corpus, change):
    aliases = deepcopy(current_corpus["aliases"])
    if change == "duplicate_alias":
        aliases["mappings"].append(deepcopy(aliases["mappings"][0]))
    elif change == "duplicate_target":
        aliases["mappings"][0]["targets"].append(deepcopy(aliases["mappings"][0]["targets"][0]))
    elif change == "empty_target":
        aliases["mappings"][0]["targets"] = []
    elif change == "missing_mapping":
        aliases["mappings"].pop(0)
    elif change == "unknown_receipt":
        aliases["mappings"][0]["targets"][0]["import_fingerprint"] = "f" * 64
    else:
        aliases["mappings"][0]["targets"][0]["source_alias"] = "same-title-is-not-a-binding"
    with pytest.raises(ValueError):
        build(current_corpus, aliases=sealed(aliases))


@pytest.mark.parametrize("change", ["owner", "uri", "raw_hash", "artifact", "media_type"])
def test_receipt_fingerprint_does_not_authorize_wrong_current_identity(current_corpus, change):
    records = deepcopy(current_corpus["records"])
    old_fingerprint = records[0]["fingerprint"]
    if change == "owner":
        records[0]["owner_id"] = current_corpus["other"]
    else:
        source = records[0]["sources"][0]
        field = {"uri": "url", "raw_hash": "raw_hash", "artifact": "parsed_artifact_id", "media_type": "media_type"}[change]
        source[field] = {"uri": "https://docs.celeryq.dev/different", "raw_hash": "e" * 64,
                         "artifact": str(uuid4()), "media_type": "text/plain"}[change]
    records[0] = sealed(records[0])
    aliases = deepcopy(current_corpus["aliases"])
    for group in aliases["mappings"]:
        for row in group["targets"]:
            if row["import_fingerprint"] == old_fingerprint:
                row["import_fingerprint"] = records[0]["fingerprint"]
    with pytest.raises(ValueError):
        build(current_corpus, records=records, aliases=sealed(aliases))


@pytest.mark.parametrize("field", ["embedding", "terms", "embedding_profile"])
def test_current_storage_change_invalidates_same_declared_index_snapshot(current_corpus, field):
    corpus = current_corpus
    with corpus["sessions"].begin() as session:
        if field == "embedding_profile":
            version = session.get(SupportSourceVersion, corpus["sources"][0]["source_version_id"])
            version.embedding_profile = {**PROFILE, "model": "different-model"}
        else:
            chunk = session.scalar(select(SupportChunk).where(
                SupportChunk.version_id == corpus["sources"][0]["source_version_id"],
            ))
            setattr(chunk, field, [0.75] * 1024 if field == "embedding" else "'changed':1")
    with pytest.raises(ValueError):
        build(corpus)


def test_current_source_soft_delete_or_foreign_owner_is_not_hidden_by_valid_receipts(current_corpus):
    corpus = current_corpus
    with corpus["sessions"].begin() as session:
        session.get(SupportSource, corpus["sources"][0]["source_id"]).deleted_at = now()
    with pytest.raises(ValueError):
        build(corpus)
    with pytest.raises(ValueError):
        build(corpus, owner=corpus["other"])


@pytest.mark.parametrize("change", ["http_masquerade", "code_refs_type", "source_alias_duplicate"])
def test_local_receipts_use_their_own_uri_and_metadata_contract(current_corpus, change):
    records = deepcopy(current_corpus["records"])
    old = records[1]["fingerprint"]
    row = records[1]["sources"][0]
    if change == "http_masquerade":
        row["url"] = row.pop("uri")
        row["fetched_at"] = row.pop("imported_at")
    elif change == "code_refs_type":
        row["code_references"] = "not-a-list"
    else:
        records[1]["sources"].append(deepcopy(row))
    records[1] = sealed(records[1])
    aliases = deepcopy(current_corpus["aliases"])
    for group in aliases["mappings"]:
        for item in group["targets"]:
            if item["import_fingerprint"] == old:
                item["import_fingerprint"] = records[1]["fingerprint"]
    with pytest.raises(ValueError):
        build(current_corpus, records=records, aliases=sealed(aliases))


def test_historical_job_declaration_is_never_upgraded_to_authenticated_execution(current_corpus):
    records = deepcopy(current_corpus["records"])
    old = records[0]["fingerprint"]
    declared_job = str(uuid4())
    records[0]["sources"][0]["job_id"] = declared_job
    records[0] = sealed(records[0])
    aliases = deepcopy(current_corpus["aliases"])
    for group in aliases["mappings"]:
        for item in group["targets"]:
            if item["import_fingerprint"] == old:
                item["import_fingerprint"] = records[0]["fingerprint"]
    packet = build(current_corpus, records=records, aliases=sealed(aliases))
    row = next(row for case in packet["cases"] for group in case["source_bindings"] for row in group["targets"]
               if row["source_alias"] == "worker-doc")
    assert row["historical_job_id"] == declared_job
    assert row["verification"] == "not_verified_in_current_database"


def test_unused_mapping_still_requires_a_matching_current_source(current_corpus):
    records = deepcopy(current_corpus["records"])
    # A ready historical declaration is not authorization, even when its map
    # entry is unused by the selected questions.
    extra = deepcopy(records[0]["sources"][0])
    extra.update(alias="unused-declaration", source_version_id=str(uuid4()))
    records[0]["sources"].append(extra)
    old = records[0]["fingerprint"]
    records[0] = sealed(records[0])
    aliases = deepcopy(current_corpus["aliases"])
    for group in aliases["mappings"]:
        for row in group["targets"]:
            if row["import_fingerprint"] == old:
                row["import_fingerprint"] = records[0]["fingerprint"]
    aliases["mappings"].append({"reference_alias": "unused", "targets": [target(records[0], "unused-declaration")]})
    with pytest.raises(ValueError):
        build(current_corpus, records=records, aliases=sealed(aliases))


@pytest.mark.parametrize("kind", ["official", "local"])
def test_malformed_historical_index_status_is_a_safe_value_error(current_corpus, kind):
    records = deepcopy(current_corpus["records"])
    position = 0 if kind == "official" else 1
    records[position]["sources"][0]["index_status"] = []
    records[position] = sealed(records[position])
    with pytest.raises(ValueError):
        build(current_corpus, records=records)


@pytest.mark.parametrize("field", ["split", "category"])
def test_malformed_case_enum_container_is_a_safe_value_error(current_corpus, field):
    cases = deepcopy(current_corpus["cases"])
    cases[0][field] = []
    with pytest.raises(ValueError):
        build(current_corpus, cases=cases)


def test_current_packet_witness_matches_actual_persisted_chunk_inputs_vectors_and_terms(current_corpus):
    corpus = current_corpus
    calls = deepcopy(corpus["provider"].calls)
    packet = build(corpus)
    witness = packet.get("index_witness")
    assert type(witness) is dict, "Current packets must carry the same-view index witness"
    ids = packet["snapshot"]["version_ids"]
    expected_versions = []
    with corpus["sessions"]() as session:
        for version_id in ids:
            chunks = list(session.scalars(select(SupportChunk).where(
                SupportChunk.version_id == version_id,
            ).order_by(SupportChunk.ordinal)))
            expected_versions.append({"version_id": version_id, "chunks": [
                {
                    "chunk_id": chunk.id,
                    "ordinal": chunk.ordinal,
                    "embedding_text_sha256": hashlib.sha256(chunk.embedding_text.encode("utf-8")).hexdigest(),
                    "vector_sha256": hashlib.sha256(b"".join(
                        struct.pack("<f", float(number)) for number in chunk.embedding
                    )).hexdigest(),
                    "terms": str(chunk.terms),
                }
                for chunk in chunks
            ]})
    assert witness == sealed({
        "schema_version": "support-index-chunk-witness-v1", "owner_id": corpus["owner"],
        "version_ids": ids, "versions": expected_versions,
    })
    assert corpus["provider"].calls == calls
