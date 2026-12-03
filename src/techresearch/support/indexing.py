"""Explicit full-corpus indexing orchestration for SupportAgent."""

from __future__ import annotations

from pathlib import Path

from .corpus_import import _write_complete_import_record
from .retrieval import SupportRetrievalService
from .review import SupportReviewService, _fingerprint, _json_copy, _version_ids


def write_index_build_record(record, path):
    """Seal a complete receipt and publish it without replacing prior bytes."""
    from .index_snapshot import validate_index_snapshot
    from .retrieval import validate_embedding_profile

    saved = _json_copy(record)
    if type(saved) is not dict or saved.get("schema_version") != "support-retrieval-index-build-v1":
        raise ValueError("索引记录格式无效")
    ids = _version_ids(saved.get("version_ids"))
    profile = validate_embedding_profile(saved.get("embedding_profile"))
    rows = saved.get("versions")
    if (type(saved.get("owner_id")) is not str or not saved["owner_id"].strip()
            or saved["version_ids"] != ids or type(rows) is not list
            or any(type(row) is not dict for row in rows)
            or [row.get("version_id") for row in rows] != ids):
        raise ValueError("索引记录归属或版本集不完整")
    if saved.get("status") == "completed":
        if any(row.get("status") not in {"ready", "reused"}
               or type(row.get("indexed_chunk_count")) is not int or row["indexed_chunk_count"] <= 0
               or row.get("embedding_profile") != profile for row in rows):
            raise ValueError("索引完成记录包含未完成的版本")
        snapshot = saved.get("index_snapshot")
        validate_index_snapshot(snapshot, snapshot)
        if (snapshot["owner_id"] != saved["owner_id"] or snapshot["version_ids"] != ids
                or snapshot["embedding_profile"] != profile):
            raise ValueError("索引快照与完成记录不匹配")
        if [row["indexed_chunk_count"] for row in rows] != [row["chunk_count"] for row in snapshot["versions"]]:
            raise ValueError("索引快照片段计数不匹配")
    elif saved.get("status") == "failed":
        if any(row.get("status") not in {"ready", "reused", "failed", "not_run"} for row in rows):
            raise ValueError("索引失败记录状态无效")
    else:
        raise ValueError("索引记录状态无效")
    unsigned = {key: value for key, value in saved.items() if key != "fingerprint"}
    digest = _fingerprint(unsigned)
    if "fingerprint" in saved and saved["fingerprint"] != digest:
        raise ValueError("索引记录指纹不匹配")
    saved["fingerprint"] = digest
    return _write_complete_import_record(saved, path, schema="support-retrieval-index-build-v1")


class IndexBuildError(ValueError):
    """The requested index build cannot be safely published."""

    def __init__(self, message: str, *, record: dict | None = None):
        super().__init__(message)
        self.record = _json_copy(record) if record is not None else None


class SupportCorpusIndexService:
    """Validate one immutable version set, then index it version by version."""

    def __init__(self, sessions, data_root, *, profile: dict):
        from .retrieval import validate_embedding_profile

        profile = validate_embedding_profile(profile)
        self.sessions = sessions
        self.data_root = Path(data_root).resolve()
        self.profile = dict(profile)
        self.retrieval = SupportRetrievalService(sessions, profile=self.profile)
        self.review = SupportReviewService(sessions, self.data_root)

    async def index_versions(self, owner_id: str, version_ids: list[str], provider) -> dict:
        record = {
            "schema_version": "support-retrieval-index-build-v1",
            "owner_id": owner_id,
            "embedding_profile": _json_copy(self.profile),
            "version_ids": [],
            "versions": [],
            "status": "failed",
        }
        try:
            ids = _version_ids(version_ids)
            record["version_ids"] = ids
            record["versions"] = [{"version_id": version_id, "status": "not_run"} for version_id in ids]
            if getattr(provider, "embedding_profile", None) != self.profile:
                record["error_code"] = "provider_profile_mismatch"
                raise IndexBuildError("实际provider与embedding profile不一致", record=record)
            snapshot = self.review.capture_snapshot(owner_id, ids)
        except IndexBuildError:
            raise
        except Exception as exc:
            record["error_code"] = "preflight_failed"
            raise IndexBuildError("索引全批预检失败", record=record) from exc

        record["corpus_snapshot_fingerprint"] = snapshot["fingerprint"]
        inputs = {version["source_version_id"]: {
            key: version[key] for key in (
                "source_version_id", "source_id", "raw_hash", "content_hash", "parser_profile",
                "page_count", "media_type", "chunks",
            )
        } for version in snapshot["versions"]}
        for position, version_id in enumerate(ids):
            try:
                result = await self.retrieval.index_version(
                    owner_id, version_id, provider, expected_input_signature=inputs[version_id],
                )
            except Exception as exc:
                record["versions"][position] = {"version_id": version_id, "status": "failed"}
                record["error_code"] = "index_version_failed"
                raise IndexBuildError("索引版本处理失败，已完成索引保留", record=record) from exc
            record["versions"][position] = result
        from .index_snapshot import SupportIndexSnapshotService

        try:
            record["index_snapshot"] = SupportIndexSnapshotService(
                self.sessions, self.data_root, profile=self.profile,
            ).capture(owner_id, ids)
        except Exception as exc:
            record["error_code"] = "index_snapshot_failed"
            raise IndexBuildError("索引已保存，但当前完整索引快照核对失败", record=record) from exc
        record["status"] = "completed"
        return _json_copy(record)
