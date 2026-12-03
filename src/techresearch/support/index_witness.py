"""Per-chunk declarations connecting saved source inputs to an index digest."""

import hashlib
import json

from .index_snapshot import (
    IndexSnapshotError,
    _canonical,
    _digest_chunks,
    _fingerprint,
    _float32_bytes,
    _identity,
    _sha256,
    validate_index_snapshot,
)

SCHEMA = "support-index-chunk-witness-v1"


def _require(condition, message):
    if not condition:
        raise IndexWitnessError(message)


class IndexWitnessError(ValueError):
    """A serialized witness cannot establish internal index consistency."""


def build_index_witness(owner_id, version_ids, versions, *, dimensions):
    _require(_identity(owner_id) and type(dimensions) is int and dimensions > 0,
             "逐块见证归属或维度无效")
    _require(type(version_ids) is list and version_ids
             and all(_identity(item) for item in version_ids)
             and len(set(version_ids)) == len(version_ids), "逐块见证版本集无效")
    ids = sorted(version_ids)
    _require(type(versions) is list and len(versions) == len(ids)
             and all(type(row) is dict and _identity(row.get("version_id")) for row in versions),
             "逐块见证缺少完整版本")
    _require({row["version_id"] for row in versions} == set(ids), "逐块见证版本不匹配")
    by_id, saved = {row["version_id"]: row for row in versions}, []
    try:
        for version_id in ids:
            chunks = by_id[version_id].get("chunks")
            _digest_chunks(chunks, dimensions)
            saved.append({"version_id": version_id, "chunks": [{
                "chunk_id": chunk["chunk_id"], "ordinal": chunk["ordinal"],
                "embedding_text_sha256": hashlib.sha256(chunk["embedding_text"].encode("utf-8")).hexdigest(),
                "vector_sha256": hashlib.sha256(_float32_bytes(chunk["embedding"], dimensions)).hexdigest(),
                "terms": chunk["terms"],
            } for chunk in sorted(chunks, key=lambda item: item["ordinal"])]})
        value = {"schema_version": SCHEMA, "owner_id": owner_id, "version_ids": ids, "versions": saved}
        return json.loads(_canonical({**value, "fingerprint": _fingerprint(value)}))
    except (IndexSnapshotError, UnicodeError) as exc:
        raise IndexWitnessError("逐块见证原始索引数据无效") from exc


def validate_index_witness(witness, snapshot, index_snapshot):
    """Check input and digest linkage, without authenticating an external DB.

    Per-vector hashes cannot reproduce the digest of concatenated vector bytes.
    The caller must compare that digest against its actual database separately.
    """
    try:
        return _validate(witness, snapshot, index_snapshot)
    except IndexSnapshotError as exc:
        raise IndexWitnessError("逐块见证或关联索引不是有效数据") from exc


def _validate(witness, snapshot, indexed):
    _require(type(witness) is dict and set(witness) == {
        "schema_version", "owner_id", "version_ids", "versions", "fingerprint",
    }, "逐块见证字段不完整")
    saved = json.loads(_canonical(witness))
    _require(saved["schema_version"] == SCHEMA and _identity(saved["owner_id"])
             and _sha256(saved["fingerprint"])
             and saved["fingerprint"] == _fingerprint({
                 key: value for key, value in saved.items() if key != "fingerprint"
             }), "逐块见证版本、归属或指纹无效")
    validate_index_snapshot(indexed, indexed)
    _require(type(snapshot) is dict and snapshot.get("schema_version") == "support-corpus-snapshot-v1",
             "逐块见证缺少资料快照")
    _require(snapshot.get("fingerprint") == _fingerprint({
        key: value for key, value in snapshot.items() if key != "fingerprint"
    }) == indexed["corpus_snapshot_fingerprint"], "逐块见证资料与索引指纹不匹配")
    _require(saved["owner_id"] == snapshot.get("owner_id") == indexed["owner_id"]
             and saved["version_ids"] == snapshot.get("version_ids") == indexed["version_ids"],
             "逐块见证归属或版本集不匹配")
    ids = indexed["version_ids"]
    rows, sources = saved["versions"], snapshot.get("versions")
    _require(type(rows) is list and len(rows) == len(ids)
             and all(type(row) is dict and set(row) == {"version_id", "chunks"} for row in rows)
             and [row["version_id"] for row in rows] == ids, "逐块见证版本列表无效")
    _require(type(sources) is list and len(sources) == len(ids)
             and all(type(row) is dict for row in sources)
             and [row.get("source_version_id") for row in sources] == ids, "逐块见证资料版本不完整")
    chunk_ids = set()
    for row, source, summary in zip(rows, sources, indexed["versions"], strict=True):
        chunks, source_chunks = row["chunks"], source.get("chunks")
        _require(type(chunks) is list and type(source_chunks) is list
                 and len(chunks) == len(source_chunks) == summary["chunk_count"], "逐块见证片段不完整")
        chunk_digest, terms_digest = hashlib.sha256(), hashlib.sha256()
        for ordinal, (chunk, original) in enumerate(zip(chunks, source_chunks, strict=True)):
            _require(type(chunk) is dict and set(chunk) == {
                "chunk_id", "ordinal", "embedding_text_sha256", "vector_sha256", "terms",
            }, "逐块见证片段字段无效")
            _require(_identity(chunk["chunk_id"]) and chunk["chunk_id"] not in chunk_ids
                     and type(chunk["ordinal"]) is int and chunk["ordinal"] == ordinal
                     and _sha256(chunk["embedding_text_sha256"]) and _sha256(chunk["vector_sha256"])
                     and type(chunk["terms"]) is str, "逐块见证片段身份或摘要无效")
            chunk_ids.add(chunk["chunk_id"])
            _require(type(original) is dict and original.get("id") == chunk["chunk_id"]
                     and type(original.get("ordinal")) is int and original["ordinal"] == ordinal
                     and type(original.get("embedding_text")) is str, "逐块见证与资料片段不匹配")
            _require(hashlib.sha256(_utf8(original["embedding_text"])).hexdigest()
                     == chunk["embedding_text_sha256"], "逐块见证与embedding输入不匹配")
            chunk_digest.update(_canonical(chunk))
            terms_digest.update(_canonical([chunk["chunk_id"], ordinal, chunk["terms"]]))
        _require(chunk_digest.hexdigest() == summary["chunk_digest"]
                 and terms_digest.hexdigest() == summary["terms_digest"], "逐块见证与原索引摘要不匹配")
    return saved


def _utf8(value):
    try:
        return value.encode("utf-8")
    except UnicodeError as exc:
        raise IndexWitnessError("逐块见证embedding输入不是有效UTF8") from exc
