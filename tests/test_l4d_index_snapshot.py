"""L4d index snapshot digest contracts; no database or provider calls."""

from __future__ import annotations

import hashlib
import json
from copy import deepcopy

import pytest

from techresearch.support.index_snapshot import (
    IndexSnapshotError,
    build_index_snapshot,
    lexical_profile,
    validate_index_snapshot,
)

PROFILE = {"model": "test-embedding", "dimensions": 2, "profile_version": "test-v1"}
LEXICAL = {"language": "simple", "tokenizer": "jieba", "tokenizer_version": "test-tokenizer-v1"}


def chunks():
    return [
        {
            "chunk_id": "chunk-1", "ordinal": 0, "embedding_text": "A", "embedding": [1.0, 0.0],
            "terms": "'a':1",
        },
        {
            "chunk_id": "chunk-2", "ordinal": 1, "embedding_text": "B", "embedding": [0.0, 1.0],
            "terms": "'b':1",
        },
    ]


def make_snapshot():
    return build_index_snapshot(
        "owner-1", ["version-2", "version-1"], "c" * 64,
        PROFILE, LEXICAL,
        [
            {"version_id": "version-2", "chunks": chunks()},
            {"version_id": "version-1", "chunks": list(reversed(chunks()))},
        ],
    )


def single_version_snapshot(*, rows=None, profile=None, lexical=None, corpus_fingerprint=None):
    return build_index_snapshot(
        "owner-1", ["version-1"],
        "c" * 64 if corpus_fingerprint is None else corpus_fingerprint,
        deepcopy(PROFILE) if profile is None else profile,
        deepcopy(LEXICAL) if lexical is None else lexical,
        [{"version_id": "version-1", "chunks": chunks() if rows is None else rows}],
    )


def refingerprint(snapshot):
    unsigned = {key: value for key, value in snapshot.items() if key != "fingerprint"}
    snapshot["fingerprint"] = hashlib.sha256(
        json.dumps(unsigned, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                   allow_nan=False).encode("utf-8")
    ).hexdigest()
    return snapshot


def test_snapshot_is_canonical_and_validates_persisted_digests():
    snapshot = make_snapshot()
    assert snapshot["schema_version"] == "support-retrieval-index-snapshot-v1"
    assert snapshot["version_ids"] == ["version-1", "version-2"]
    assert snapshot["versions"][0]["chunk_count"] == 2
    assert validate_index_snapshot(snapshot, snapshot) == snapshot


@pytest.mark.parametrize("field", ["embedding", "terms", "embedding_text"])
def test_snapshot_detects_one_chunk_content_change(field):
    snapshot = make_snapshot()
    changed = chunks()
    if field == "embedding":
        changed[0]["embedding"] = [0.5, 0.5]
    elif field == "terms":
        changed[0]["terms"] = "'changed':1"
    else:
        changed[0]["embedding_text"] = "changed"
    current = build_index_snapshot(
        "owner-1", ["version-2", "version-1"], "c" * 64, PROFILE, LEXICAL,
        [{"version_id": "version-2", "chunks": changed},
         {"version_id": "version-1", "chunks": list(reversed(chunks()))}],
    )
    with pytest.raises(IndexSnapshotError, match="指纹"):
        validate_index_snapshot(snapshot, current)


@pytest.mark.parametrize("bad", [[float("nan"), 0.0], [float("inf"), 0.0], [True, 0.0], ["1", 0.0]])
def test_snapshot_rejects_invalid_vector_values(bad):
    rows = chunks()
    rows[0]["embedding"] = bad
    with pytest.raises(IndexSnapshotError, match="向量"):
        build_index_snapshot("owner-1", ["version-1"], "c" * 64, PROFILE, LEXICAL,
                             [{"version_id": "version-1", "chunks": rows}])


def test_snapshot_rejects_ordinal_gaps_and_duplicate_version_ids():
    rows = chunks()
    rows[1]["ordinal"] = 2
    with pytest.raises(IndexSnapshotError, match="ordinal"):
        build_index_snapshot("owner-1", ["version-1"], "c" * 64, PROFILE, LEXICAL,
                             [{"version_id": "version-1", "chunks": rows}])
    with pytest.raises(IndexSnapshotError, match="版本"):
        build_index_snapshot("owner-1", ["version-1", "version-1"], "c" * 64, PROFILE, LEXICAL,
                             [{"version_id": "version-1", "chunks": chunks()}])


@pytest.mark.parametrize(
    "versions",
    [
        [{"version_id": "version-1", "chunks": chunks()},
         {"version_id": "version-1", "chunks": chunks()}],
        [],
        [{"version_id": "unknown-version", "chunks": chunks()}],
        [{"version_id": "version-1", "chunks": chunks()},
         {"version_id": "unknown-version", "chunks": chunks()}],
        [None],
        ["version-1"],
        [{"version_id": ["version-1"], "chunks": chunks()}],
        ({"version_id": "version-1", "chunks": chunks()},),
    ],
    ids=["duplicate", "missing", "unknown", "extra", "null-row", "string-row",
         "non-scalar-id", "tuple"],
)
def test_explicit_version_rows_are_exactly_one_per_selected_version(versions):
    with pytest.raises(IndexSnapshotError):
        build_index_snapshot("owner-1", ["version-1"], "c" * 64, PROFILE, LEXICAL, versions)


@pytest.mark.parametrize("ordinal", [False, 0.0, "0", None])
def test_chunk_ordinal_requires_an_exact_integer(ordinal):
    rows = chunks()
    rows[0]["ordinal"] = ordinal
    with pytest.raises(IndexSnapshotError):
        single_version_snapshot(rows=rows)


@pytest.mark.parametrize("bad", [None, [None], ["chunk-1"], [{}], tuple(chunks())])
def test_invalid_chunk_containers_raise_a_safe_snapshot_error(bad):
    with pytest.raises(IndexSnapshotError):
        build_index_snapshot("owner-1", ["version-1"], "c" * 64, PROFILE, LEXICAL,
                             [{"version_id": "version-1", "chunks": bad}])


def test_snapshot_rejects_duplicate_chunk_identity_even_with_continuous_ordinals():
    rows = chunks()
    rows[1]["chunk_id"] = rows[0]["chunk_id"]
    with pytest.raises(IndexSnapshotError):
        single_version_snapshot(rows=rows)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("model", ""), ("model", None), ("model", True),
        ("dimensions", True), ("dimensions", 2.0), ("dimensions", 0),
        ("profile_version", ""), ("profile_version", None),
    ],
)
def test_embedding_profile_requires_a_real_model_dimension_and_version(field, value):
    profile = deepcopy(PROFILE)
    profile[field] = value
    with pytest.raises(IndexSnapshotError):
        single_version_snapshot(profile=profile)


@pytest.mark.parametrize(
    "lexical",
    [None, [], {}, {**LEXICAL, "language": ""}, {**LEXICAL, "tokenizer": None},
     {**LEXICAL, "tokenizer_version": ""}],
)
def test_lexical_profile_cannot_be_an_empty_or_unidentified_placeholder(lexical):
    with pytest.raises(IndexSnapshotError):
        build_index_snapshot("owner-1", ["version-1"], "c" * 64, PROFILE, lexical,
                             [{"version_id": "version-1", "chunks": chunks()}])


def test_snapshot_detaches_profiles_and_does_not_mutate_the_input_records():
    profile = {**PROFILE, "adapter": {"name": "fixture-adapter-v1"}}
    lexical = {**LEXICAL, "dictionary": {"sha256": "d" * 64}}
    rows = chunks()
    versions = [{"version_id": "version-1", "chunks": rows}]
    before = deepcopy((profile, lexical, versions))
    snapshot = build_index_snapshot("owner-1", ["version-1"], "c" * 64, profile, lexical, versions)
    assert (profile, lexical, versions) == before
    profile["adapter"]["name"] = "changed-after-build"
    lexical["dictionary"]["sha256"] = "e" * 64
    rows[0]["embedding"][0] = 0.25
    assert snapshot["embedding_profile"]["adapter"]["name"] == "fixture-adapter-v1"
    assert snapshot["lexical_profile"]["dictionary"]["sha256"] == "d" * 64
    assert validate_index_snapshot(snapshot, deepcopy(snapshot)) == snapshot


@pytest.mark.parametrize("fingerprint", ["g" * 64, "C" * 64, " " * 64, "c" * 63, "c" * 65])
def test_corpus_fingerprint_requires_canonical_lowercase_sha256(fingerprint):
    with pytest.raises(IndexSnapshotError):
        single_version_snapshot(corpus_fingerprint=fingerprint)


@pytest.mark.parametrize("value", [1e39, -1e39, 10**1000])
def test_float32_overflow_is_a_safe_snapshot_error(value):
    rows = chunks()
    rows[0]["embedding"] = [value, 0.0]
    with pytest.raises(IndexSnapshotError):
        single_version_snapshot(rows=rows)


def test_float32_digest_uses_the_persisted_precision_for_tiny_values():
    tiny, zero = chunks(), chunks()
    tiny[0]["embedding"] = [1e-50, 1.0]
    zero[0]["embedding"] = [0.0, 1.0]
    assert single_version_snapshot(rows=tiny) == single_version_snapshot(rows=zero)


def test_terms_digest_binds_each_chunk_boundary_including_empty_lexemes():
    first, second = chunks(), chunks()
    first[0]["terms"], first[1]["terms"] = "", "'a':1"
    second[0]["terms"], second[1]["terms"] = "'a':1", ""
    before = single_version_snapshot(rows=first)
    after = single_version_snapshot(rows=second)
    assert before["versions"][0]["terms_digest"] != after["versions"][0]["terms_digest"]
    with pytest.raises(IndexSnapshotError):
        validate_index_snapshot(before, after)


def test_snapshot_exports_only_digest_metadata_without_vectors_or_input_text():
    snapshot = make_snapshot()
    assert set(snapshot["versions"][0]) == {
        "version_id", "chunk_count", "vector_digest", "terms_digest", "chunk_digest",
    }
    assert all(
        len(version[field]) == 64 and set(version[field]) <= set("0123456789abcdef")
        for version in snapshot["versions"]
        for field in ("vector_digest", "terms_digest", "chunk_digest")
    )
    exported = json.dumps(snapshot, ensure_ascii=False)
    assert '"embedding":' not in exported and '"embedding_text":' not in exported
    assert '"terms":' not in exported


@pytest.mark.parametrize("change", ["missing-versions", "missing-profile", "bad-digest", "bad-count"])
def test_validator_rejects_self_fingerprinted_but_incomplete_schema(change):
    saved = make_snapshot()
    if change == "missing-versions":
        saved.pop("versions")
    elif change == "missing-profile":
        saved.pop("embedding_profile")
    elif change == "bad-digest":
        saved["versions"][0]["chunk_digest"] = "x" * 64
    else:
        saved["versions"][0]["chunk_count"] = True
    refingerprint(saved)
    with pytest.raises(IndexSnapshotError):
        validate_index_snapshot(saved, deepcopy(saved))


def test_lexical_profile_tracks_the_active_jieba_dictionary(monkeypatch):
    import jieba

    jieba.dt.initialize()
    before = lexical_profile()
    monkeypatch.setitem(jieba.dt.FREQ, "索引快照独有词条测试", 93211)
    monkeypatch.setattr(jieba.dt, "total", jieba.dt.total + 93211)
    assert lexical_profile() != before

