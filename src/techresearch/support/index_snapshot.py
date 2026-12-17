"""Digest-only, reproducible snapshots for a published Support index."""

from __future__ import annotations

import hashlib
import json
import math
import re
import struct
from importlib.metadata import version as package_version
from inspect import getsource
from typing import Any

import jieba
from sqlalchemy import select

from ..storage import SupportChunk, SupportSourceVersion
from . import lexical
from .retrieval import SupportRetrievalService, validate_embedding_profile
from .review import SupportReviewService, _version_ids

SCHEMA = "support-retrieval-index-snapshot-v1"


class IndexSnapshotError(ValueError):
    """The persisted retrieval index cannot be represented or verified."""


class SupportIndexSnapshotService:
    """Read source metadata, actual vectors and terms from one database view."""

    def __init__(self, sessions, data_root, *, profile):
        self.sessions = sessions
        self.review = SupportReviewService(sessions, data_root)
        self.profile = validate_embedding_profile(profile)

    def capture_bundle(self, owner_id, version_ids, *, include_witness=False):
        try:
            ids = _version_ids(version_ids)
            with self.sessions() as session:
                session.connection(execution_options={"isolation_level": "REPEATABLE READ"})
                return self.capture_in_session(session, owner_id, ids, include_witness=include_witness)
        except IndexSnapshotError:
            raise
        except Exception as exc:
            raise IndexSnapshotError("无法核对当前资料或检索索引") from exc

    def capture_in_session(self, session, owner_id, version_ids, *, include_witness=False):
        """Capture in the caller's existing repeatable-read transaction."""
        _require(session.connection().get_isolation_level() == "REPEATABLE READ",
                 "索引核验要求调用方使用REPEATABLE READ事务")
        ids = _version_ids(version_ids)
        corpus = self.review.capture_in_session(session, owner_id, ids)
        versions = []
        retrieval = SupportRetrievalService(self.sessions, profile=self.profile)
        for version_id in ids:
            version = session.get(SupportSourceVersion, version_id)
            chunks = list(session.scalars(select(SupportChunk).where(
                SupportChunk.version_id == version_id,
            ).order_by(SupportChunk.ordinal)))
            if not retrieval._complete_index(session, version, chunks, self.profile):
                raise IndexSnapshotError("版本没有完整的同profile向量与词项索引")
            versions.append({"version_id": version_id, "chunks": [
                {"chunk_id": chunk.id, "ordinal": chunk.ordinal,
                 "embedding_text": chunk.embedding_text,
                 "embedding": [float(value) for value in chunk.embedding],
                 "terms": str(chunk.terms)} for chunk in chunks
            ]})
        indexed = build_index_snapshot(owner_id, ids, corpus["fingerprint"],
                                       self.profile, lexical_profile(), versions)
        bundle = {"snapshot": corpus, "index_snapshot": indexed}
        if include_witness:
            from .index_witness import build_index_witness

            bundle["index_witness"] = build_index_witness(
                owner_id, ids, versions, dimensions=self.profile["dimensions"],
            )
        return bundle

    def validate(self, owner_id, snapshot):
        _require(type(snapshot) is dict and snapshot.get("owner_id") == owner_id, "索引快照归属无效")
        _validate_shape(snapshot)
        return validate_index_snapshot(snapshot, self.capture(owner_id, snapshot["version_ids"]))

    def capture(self, owner_id, version_ids):
        return self.capture_bundle(owner_id, version_ids)["index_snapshot"]


def lexical_profile() -> dict:
    """Describe the actual dictionary and implementation used for tsvectors."""
    jieba.dt.initialize()
    with jieba.get_dict_file() as stream:
        dictionary_digest = hashlib.file_digest(stream, "sha256").hexdigest()
    return {
        "language": "simple",
        "tokenizer": "jieba",
        "tokenizer_version": package_version("jieba"),
        "dictionary_sha256": dictionary_digest,
        "active_dictionary_sha256": hashlib.sha256(_canonical(jieba.dt.FREQ)).hexdigest(),
        "active_dictionary_total": jieba.dt.total,
        "implementation_sha256": hashlib.sha256(getsource(lexical).encode("utf-8")).hexdigest(),
    }


def _canonical(value: Any) -> bytes:
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                          allow_nan=False).encode("utf-8")
    except (TypeError, ValueError, UnicodeError) as exc:
        raise IndexSnapshotError("索引快照不是有效JSON") from exc


def _fingerprint(value: dict) -> str:
    return hashlib.sha256(_canonical(value)).hexdigest()


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise IndexSnapshotError(message)


def _identity(value) -> bool:
    return type(value) is str and bool(value.strip()) and value == value.strip()


def _sha256(value) -> bool:
    return type(value) is str and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def _profiles(embedding_profile, lexical_profile) -> None:
    _require(type(embedding_profile) is dict and type(lexical_profile) is dict, "索引profile无效")
    _require(_identity(embedding_profile.get("model"))
             and _identity(embedding_profile.get("profile_version"))
             and type(embedding_profile.get("dimensions")) is int
             and embedding_profile["dimensions"] > 0, "索引embedding profile无效")
    _require(all(_identity(lexical_profile.get(key)) for key in
                 ("language", "tokenizer", "tokenizer_version")), "索引分词profile无效")
    _canonical([embedding_profile, lexical_profile])


def _float32_bytes(values: Any, dimensions: int) -> bytes:
    _require(type(values) is list and len(values) == dimensions, "索引向量维度不符")
    packed = bytearray()
    for value in values:
        _require(type(value) in (int, float) and not isinstance(value, bool), "索引向量数值无效")
        try:
            number = float(value)
        except (ValueError, OverflowError) as exc:
            raise IndexSnapshotError("索引向量数值无效") from exc
        _require(math.isfinite(number), "索引向量包含非有限值")
        try:
            packed.extend(struct.pack("<f", number))
        except (OverflowError, struct.error) as exc:
            raise IndexSnapshotError("索引向量无法编码为float32") from exc
    return bytes(packed)


def _digest_chunks(chunks: list[dict], dimensions: int) -> dict:
    _require(type(chunks) is list and chunks, "索引片段不能为空")
    _require(all(type(item) is dict and type(item.get("ordinal")) is int for item in chunks),
             "索引片段ordinal无效")
    ordered = sorted(chunks, key=lambda item: item["ordinal"])
    _require([item.get("ordinal") for item in ordered] == list(range(len(ordered))),
             "索引片段ordinal不连续")
    ids = [item.get("chunk_id") for item in ordered]
    _require(all(type(item) is str and item for item in ids) and len(set(ids)) == len(ids),
             "索引片段ID无效")
    vectors = hashlib.sha256()
    terms = hashlib.sha256()
    chunks_digest = hashlib.sha256()
    for item in ordered:
        _require(type(item.get("embedding_text")) is str and item["embedding_text"],
                 "索引片段缺少embedding_text")
        _require(type(item.get("terms")) is str, "索引片段terms无效")
        vector_bytes = _float32_bytes(item.get("embedding"), dimensions)
        vectors.update(vector_bytes)
        terms.update(_canonical([item["chunk_id"], item["ordinal"], item["terms"]]))
        chunks_digest.update(_canonical({
            "chunk_id": item["chunk_id"],
            "ordinal": item["ordinal"],
            "embedding_text_sha256": hashlib.sha256(item["embedding_text"].encode("utf-8")).hexdigest(),
            "vector_sha256": hashlib.sha256(vector_bytes).hexdigest(),
            "terms": item["terms"],
        }))
    return {
        "chunk_count": len(ordered),
        "vector_digest": vectors.hexdigest(),
        "terms_digest": terms.hexdigest(),
        "chunk_digest": chunks_digest.hexdigest(),
    }


def build_index_snapshot(
    owner_id: str,
    version_ids: list[str],
    corpus_snapshot_fingerprint: str,
    embedding_profile: dict,
    lexical_profile: dict,
    versions: list[dict],
) -> dict:
    _require(_identity(owner_id), "索引快照归属无效")
    _require(type(version_ids) is list and version_ids and all(_identity(item) for item in version_ids),
             "索引版本集无效")
    _require(len(set(version_ids)) == len(version_ids), "索引版本不能重复")
    ids = sorted(version_ids)
    _require(_sha256(corpus_snapshot_fingerprint), "资料快照指纹无效")
    _profiles(embedding_profile, lexical_profile)
    _require(type(versions) is list and len(versions) == len(ids)
             and all(type(row) is dict and _identity(row.get("version_id")) for row in versions),
             "索引版本摘要不完整")
    _require({row["version_id"] for row in versions} == set(ids),
             "索引版本摘要不完整")
    by_id = {row["version_id"]: row for row in versions}
    summaries = []
    dimensions = embedding_profile.get("dimensions")
    _require(type(dimensions) is int and dimensions > 0, "索引向量维度无效")
    for version_id in ids:
        summary = _digest_chunks(by_id[version_id].get("chunks"), dimensions)
        summaries.append({"version_id": version_id, **summary})
    unsigned = {
        "schema_version": SCHEMA,
        "owner_id": owner_id,
        "version_ids": ids,
        "corpus_snapshot_fingerprint": corpus_snapshot_fingerprint,
        "embedding_profile": embedding_profile,
        "lexical_profile": lexical_profile,
        "versions": summaries,
    }
    return json.loads(_canonical({**unsigned, "fingerprint": _fingerprint(unsigned)}))


def _validate_shape(value):
    _require(set(value) == {"schema_version", "owner_id", "version_ids", "corpus_snapshot_fingerprint",
                           "embedding_profile", "lexical_profile", "versions", "fingerprint"},
             "索引快照字段不完整")
    _require(value["schema_version"] == SCHEMA and _identity(value["owner_id"]), "索引快照版本或归属无效")
    ids = value["version_ids"]
    _require(type(ids) is list and ids and all(_identity(item) for item in ids)
             and len(set(ids)) == len(ids) and ids == sorted(ids), "索引快照版本集无效")
    _require(_sha256(value["corpus_snapshot_fingerprint"]) and _sha256(value["fingerprint"]),
             "索引快照指纹无效")
    _profiles(value["embedding_profile"], value["lexical_profile"])
    rows = value["versions"]
    _require(type(rows) is list and len(rows) == len(ids), "索引版本摘要不完整")
    _require(all(type(row) is dict and set(row) == {"version_id", "chunk_count", "vector_digest",
                 "terms_digest", "chunk_digest"} for row in rows), "索引版本摘要字段无效")
    _require([row["version_id"] for row in rows] == ids, "索引版本摘要顺序不符")
    for row in rows:
        _require(type(row["chunk_count"]) is int and row["chunk_count"] > 0, "索引片段计数无效")
        _require(all(_sha256(row[key]) for key in ("vector_digest", "terms_digest", "chunk_digest")),
                 "索引摘要格式无效")


def validate_index_snapshot(snapshot: dict, current: dict) -> dict:
    _require(type(snapshot) is dict and type(current) is dict, "索引快照格式无效")
    for value in (snapshot, current):
        _validate_shape(value)
        unsigned = {key: item for key, item in value.items() if key != "fingerprint"}
        _require(value.get("fingerprint") == _fingerprint(unsigned), "索引快照指纹不匹配")
    _require(snapshot == current, "索引快照与当前索引指纹不匹配")
    return current
