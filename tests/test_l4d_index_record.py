"""Index receipts must be complete and must never replace prior evidence."""

import json
from copy import deepcopy

import pytest

from techresearch.support.index_snapshot import build_index_snapshot
from techresearch.support.indexing import write_index_build_record

PROFILE = {"model": "fixture-embedding", "dimensions": 1024, "profile_version": "fixture-v1"}


def record():
    snapshot = build_index_snapshot("owner", ["version"], "c" * 64, PROFILE,
        {"language": "simple", "tokenizer": "jieba", "tokenizer_version": "fixture-v1"},
        [{"version_id": "version", "chunks": [{"chunk_id": "chunk", "ordinal": 0,
          "embedding_text": "fixture", "embedding": [0.25] * 1024, "terms": "'fixture':1"}]}])
    return {"schema_version": "support-retrieval-index-build-v1", "owner_id": "owner",
            "version_ids": ["version"], "embedding_profile": deepcopy(PROFILE),
            "status": "completed", "versions": [{"version_id": "version", "status": "ready",
             "indexed_chunk_count": 1, "embedding_profile": deepcopy(PROFILE)}],
            "corpus_snapshot_fingerprint": "b" * 64, "index_snapshot": snapshot, "adapter_calls": []}


def test_receipt_writer_seals_whole_json_without_changing_input_or_existing_output(tmp_path):
    requested, path = record(), tmp_path / "receipt.json"
    before = deepcopy(requested)
    assert write_index_build_record(requested, path) == path
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["index_snapshot"] == requested["index_snapshot"]
    assert len(saved["fingerprint"]) == 64 and requested == before
    raw = path.read_bytes()
    with pytest.raises(FileExistsError):
        write_index_build_record(requested, path)
    assert path.read_bytes() == raw


@pytest.mark.parametrize("change", ["no_snapshot", "snapshot_owner", "snapshot_versions", "not_run", "missing_version"])
def test_completed_receipt_cannot_hide_an_incomplete_index(tmp_path, change):
    requested = record()
    if change == "no_snapshot":
        requested.pop("index_snapshot")
    elif change == "snapshot_owner":
        requested["index_snapshot"]["owner_id"] = "other"
    elif change == "snapshot_versions":
        requested["index_snapshot"]["version_ids"] = ["other"]
    elif change == "not_run":
        requested["versions"][0]["status"] = "not_run"
    else:
        requested["versions"] = []
    with pytest.raises(ValueError):
        write_index_build_record(requested, tmp_path / "not-written.json")
    assert not (tmp_path / "not-written.json").exists()


def test_failure_receipt_keeps_not_run_and_does_not_invent_a_vector_snapshot(tmp_path):
    requested = record()
    requested.update(status="failed", error_code="index_version_failed")
    requested["versions"] = [{"version_id": "version", "status": "failed"}]
    requested.pop("index_snapshot")
    path = write_index_build_record(requested, tmp_path / "failed.json")
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["status"] == "failed" and "index_snapshot" not in saved
