"""L4e per-chunk witnesses join corpus inputs to existing index digests.

Fixtures are independent and deterministic. A witness proves digest linkage;
it cannot reconstruct the concatenated raw-vector digest from vector hashes.
"""

from __future__ import annotations

import hashlib
import json
import struct
from copy import deepcopy

import pytest

from techresearch.support.index_snapshot import build_index_snapshot
from techresearch.support.index_witness import (
    IndexWitnessError,
    build_index_witness,
    validate_index_witness,
)

OWNER = "owner-witness"
IDS = ["version-a", "version-b"]
PROFILE = {"model": "fixture-embedding", "dimensions": 2, "profile_version": "fixture-v1"}
LEXICAL = {"language": "simple", "tokenizer": "fixture", "tokenizer_version": "fixture-v1"}


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                      allow_nan=False).encode("utf-8")


def reseal(value):
    value["fingerprint"] = hashlib.sha256(canonical({
        key: item for key, item in value.items() if key != "fingerprint"
    })).hexdigest()
    return value


def raw_versions():
    return [{"version_id": version_id, "chunks": [
        {"chunk_id": version_id + ":chunk-0", "ordinal": 0,
         "embedding_text": "标题\n\n消息队列", "embedding": [0.25, 0.5],
         "terms": "'消息':1 '队列':2"},
        {"chunk_id": version_id + ":chunk-1", "ordinal": 1,
         "embedding_text": "标题\n\nworker queue", "embedding": [0.5, 0.25],
         "terms": "'queue':2 'worker':1"},
    ]} for version_id in IDS]


def corpus_snapshot(versions):
    snapshot = {
        "schema_version": "support-corpus-snapshot-v1", "owner_id": OWNER,
        "version_ids": sorted(row["version_id"] for row in versions),
        "versions": [{
            "source_version_id": version["version_id"],
            "source_id": "source-" + version["version_id"],
            "chunks": [{"id": chunk["chunk_id"], "ordinal": chunk["ordinal"],
                        "embedding_text": chunk["embedding_text"]} for chunk in version["chunks"]],
        } for version in sorted(versions, key=lambda row: row["version_id"])],
    }
    return reseal(snapshot)


def artifacts():
    raw = raw_versions()
    source = corpus_snapshot(raw)
    index = build_index_snapshot(OWNER, IDS, source["fingerprint"], PROFILE, LEXICAL, raw)
    witness = build_index_witness(OWNER, IDS, raw, dimensions=2)
    return raw, source, index, witness


def test_witness_is_canonical_for_shuffled_raw_versions_and_chunks():
    raw, source, index, witness = artifacts()
    shuffled = deepcopy(list(reversed(raw)))
    for version in shuffled:
        version["chunks"].reverse()
    assert build_index_witness(OWNER, list(reversed(IDS)), shuffled, dimensions=2) == witness
    assert validate_index_witness(witness, source, index) == witness
    assert witness["schema_version"] == "support-index-chunk-witness-v1"
    assert witness["version_ids"] == IDS
    assert set(witness) == {"schema_version", "owner_id", "version_ids", "versions", "fingerprint"}
    first = witness["versions"][0]
    assert set(first) == {"version_id", "chunks"}
    assert set(first["chunks"][0]) == {
        "chunk_id", "ordinal", "embedding_text_sha256", "vector_sha256", "terms",
    }


def test_witness_uses_actual_float32_hashes_and_prior_digest_definition():
    raw, source, index, witness = artifacts()
    for original, version, summary in zip(raw, witness["versions"], index["versions"], strict=True):
        chunk_digest, terms_digest = hashlib.sha256(), hashlib.sha256()
        for chunk, seen in zip(original["chunks"], version["chunks"], strict=True):
            expected_vector = hashlib.sha256(struct.pack("<ff", *chunk["embedding"])).hexdigest()
            assert seen["vector_sha256"] == expected_vector
            assert seen["embedding_text_sha256"] == hashlib.sha256(chunk["embedding_text"].encode("utf-8")).hexdigest()
            assert seen["terms"] == chunk["terms"]
            chunk_digest.update(canonical(seen))
            terms_digest.update(canonical([seen["chunk_id"], seen["ordinal"], seen["terms"]]))
        assert chunk_digest.hexdigest() == summary["chunk_digest"]
        assert terms_digest.hexdigest() == summary["terms_digest"]
    assert validate_index_witness(witness, source, index) == witness
    exported = json.dumps(witness, ensure_ascii=False)
    assert '"embedding":' not in exported and '"embedding_text":' not in exported


def test_witness_does_not_claim_to_recompute_raw_concatenated_vector_digest():
    _, source, index, witness = artifacts()
    changed = deepcopy(index)
    changed["versions"][0]["vector_digest"] = "1" * 64
    reseal(changed)
    assert validate_index_witness(witness, source, changed) == witness


def test_witness_detaches_input_without_mutating_or_retaining_raw_vectors():
    raw = raw_versions()
    before = deepcopy(raw)
    witness = build_index_witness(OWNER, IDS, raw, dimensions=2)
    assert raw == before
    frozen = deepcopy(witness)
    raw[0]["chunks"][0]["embedding"][0] = 0.875
    raw[0]["chunks"][0]["embedding_text"] = "changed"
    raw[0]["chunks"][0]["terms"] = "'changed':1"
    assert witness == frozen


@pytest.mark.parametrize("mode", ["foreign-owner", "missing-version", "duplicate-version", "unknown-version"])
def test_witness_owner_and_exact_version_scope_cannot_be_resealed_away(mode):
    _, source, index, witness = artifacts()
    changed = deepcopy(witness)
    if mode == "foreign-owner":
        changed["owner_id"] = "other-owner"
    elif mode == "missing-version":
        changed["version_ids"].pop()
        changed["versions"].pop()
    elif mode == "duplicate-version":
        changed["versions"][1] = deepcopy(changed["versions"][0])
    else:
        changed["version_ids"][1] = "unknown-version"
        changed["versions"][1]["version_id"] = "unknown-version"
    reseal(changed)
    with pytest.raises(IndexWitnessError):
        validate_index_witness(changed, source, index)


@pytest.mark.parametrize("mode", ["missing-chunk", "duplicate-id", "ordinal-gap", "negative-ordinal", "bool-ordinal"])
def test_witness_requires_each_chunk_once_in_continuous_exact_ordinal_order(mode):
    _, source, index, witness = artifacts()
    changed = deepcopy(witness)
    chunks = changed["versions"][0]["chunks"]
    if mode == "missing-chunk":
        chunks.pop()
    elif mode == "duplicate-id":
        chunks[1]["chunk_id"] = chunks[0]["chunk_id"]
    else:
        chunks[0]["ordinal"] = {"ordinal-gap": 2, "negative-ordinal": -1, "bool-ordinal": False}[mode]
    reseal(changed)
    with pytest.raises(IndexWitnessError):
        validate_index_witness(changed, source, index)


@pytest.mark.parametrize("field", ["embedding_text_sha256", "vector_sha256"])
@pytest.mark.parametrize("value", ["g" * 64, "A" * 64, "a" * 63, None])
def test_witness_hash_fields_are_canonical_sha256(field, value):
    _, source, index, witness = artifacts()
    changed = deepcopy(witness)
    changed["versions"][0]["chunks"][0][field] = value
    reseal(changed)
    with pytest.raises(IndexWitnessError):
        validate_index_witness(changed, source, index)


@pytest.mark.parametrize("value", [None, [], {"term": 1}, 1, True])
def test_witness_terms_must_be_a_saved_tsvector_string(value):
    _, source, index, witness = artifacts()
    changed = deepcopy(witness)
    changed["versions"][0]["chunks"][0]["terms"] = value
    reseal(changed)
    with pytest.raises(IndexWitnessError):
        validate_index_witness(changed, source, index)


@pytest.mark.parametrize("level", ["top", "version", "chunk"])
def test_witness_rejects_extra_fields_even_with_a_new_fingerprint(level):
    _, source, index, witness = artifacts()
    changed = deepcopy(witness)
    target = {"top": changed, "version": changed["versions"][0],
              "chunk": changed["versions"][0]["chunks"][0]}[level]
    target["unverified_extension"] = "must not be silently ignored"
    reseal(changed)
    with pytest.raises(IndexWitnessError):
        validate_index_witness(changed, source, index)


@pytest.mark.parametrize("field,value", [
    ("chunk_id", "different-valid-id"),
    ("embedding_text_sha256", "1" * 64),
    ("vector_sha256", "2" * 64),
    ("terms", "'changed':1"),
])
def test_resealed_valid_looking_chunk_tampering_still_breaks_cross_artifact_linkage(field, value):
    _, source, index, witness = artifacts()
    changed = deepcopy(witness)
    changed["versions"][0]["chunks"][0][field] = value
    reseal(changed)
    with pytest.raises(IndexWitnessError):
        validate_index_witness(changed, source, index)


@pytest.mark.parametrize("field", ["id", "embedding_text"])
def test_resealed_corpus_input_change_cannot_reuse_an_old_chunk_witness(field):
    _, source, index, witness = artifacts()
    source = deepcopy(source)
    source["versions"][0]["chunks"][0][field] += " changed"
    reseal(source)
    index = deepcopy(index)
    index["corpus_snapshot_fingerprint"] = source["fingerprint"]
    reseal(index)
    with pytest.raises(IndexWitnessError):
        validate_index_witness(witness, source, index)


@pytest.mark.parametrize("mode", ["missing-version", "duplicate-version", "bad-ordinal", "bad-vector"])
def test_witness_builder_rejects_incomplete_raw_index_inputs(mode):
    raw = raw_versions()
    if mode == "missing-version":
        raw.pop()
    elif mode == "duplicate-version":
        raw[1] = deepcopy(raw[0])
    elif mode == "bad-ordinal":
        raw[0]["chunks"][0]["ordinal"] = False
    else:
        raw[0]["chunks"][0]["embedding"] = [float("nan"), 0.0]
    with pytest.raises(IndexWitnessError):
        build_index_witness(OWNER, IDS, raw, dimensions=2)


def test_witness_builder_reports_invalid_utf8_as_its_declared_value_error():
    raw = raw_versions()
    raw[0]["chunks"][0]["embedding_text"] = "invalid-utf8-\ud800"
    with pytest.raises(IndexWitnessError):
        build_index_witness(OWNER, IDS, raw, dimensions=2)
