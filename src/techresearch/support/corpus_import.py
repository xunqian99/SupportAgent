"""Explicit official-source imports into current Support storage."""

import hashlib
import json
import os
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

from sqlalchemy import select

from ..config import settings
from ..storage import SupportIngestionJob, SupportSource, SupportSourceVersion
from .ingestion import IngestionService
from .review import SupportReviewService, _fingerprint, _json_copy

IMPORT_SCHEMA = "support-corpus-import-v1"


def _required_text(value, label: str, *, limit: int = 2000) -> str:
    if (
        not isinstance(value, str) or not value.strip() or value != value.strip()
        or len(value) > limit or any(ord(char) < 32 for char in value)
    ):
        raise ValueError(f"资料清单{label}无效")
    return value


def validate_corpus_manifest(manifest: dict) -> dict:
    """Validate a complete source request before any acquisition or storage."""
    if not isinstance(manifest, dict) or manifest.get("schema_version") != "support-agent.source-manifest.v1":
        raise ValueError("资料清单格式无效")
    saved = _json_copy(manifest)
    sources = saved.get("sources")
    if not isinstance(sources, list) or not sources:
        raise ValueError("资料清单必须包含非空来源集")
    if type(saved.get("source_count")) is not int or saved["source_count"] != len(sources):
        raise ValueError("资料清单来源数量不匹配")
    aliases = set()
    domains = settings().allowed_domains
    for item in sources:
        if not isinstance(item, dict):
            raise ValueError("资料清单来源格式无效")
        alias = _required_text(item.get("source_id"), "别名", limit=200)
        if alias in aliases:
            raise ValueError("资料清单来源别名重复")
        aliases.add(alias)
        for field in ("component", "version", "license_or_attribution"):
            _required_text(item.get(field), field)
        url = _required_text(item.get("url"), "URL")
        try:
            parts = urlsplit(url)
            host = (parts.hostname or "").lower().rstrip(".")
            valid = (
                parts.scheme in {"http", "https"} and bool(host)
                and not parts.username and not parts.password
                and parts.port in {None, 80, 443}
                and not any(char.isspace() for char in url)
                and any(host == domain or host.endswith("." + domain) for domain in domains)
            )
        except ValueError:
            valid = False
        if not valid:
            raise ValueError("资料清单URL必须是无凭据的官方公开HTTP(S)地址")
    return saved


class SupportCorpusImporter:
    def __init__(self, sessions, data_root: Path, web, *, counter=None):
        self.sessions = sessions
        self.data_root = Path(data_root).resolve()
        self.web = web
        self.ingestion = IngestionService(sessions, self.data_root, counter=counter)
        self.review = SupportReviewService(sessions, self.data_root)

    def _latest_job(self, owner_id: str, job):
        # Formal retry jobs preserve their parent identity in the existing
        # idempotency key. Follow that chain rather than retrying a failed
        # original again after a later retry already completed.
        seen = set()
        while job.id not in seen:
            seen.add(job.id)
            with self.sessions() as session:
                child = session.scalar(select(SupportIngestionJob).where(
                    SupportIngestionJob.owner_id == owner_id,
                    SupportIngestionJob.source_id == job.source_id,
                    SupportIngestionJob.version_id == job.version_id,
                    SupportIngestionJob.idempotency_key == f"{job.id}:retry:{job.attempt + 1}",
                ))
            if child is None:
                return job
            job = child
        raise ValueError("资料重试记录无效")

    def _ingest(self, owner_id: str, item: dict, raw: bytes, media_type: str, *, title: str | None = None) -> dict:
        media = self.ingestion._media_type(media_type)
        identity = {
            "alias": item["source_id"], "url": item["url"], "media_type": media,
            "raw_hash": hashlib.sha256(raw).hexdigest(),
        }
        # Source titles are part of existing review snapshots. Declarations
        # belong to this new import record, not to an earlier source identity.
        with self.sessions() as session:
            existing_title = session.scalar(select(SupportSource.title).where(
                SupportSource.owner_id == owner_id, SupportSource.uri == item["url"],
                SupportSource.deleted_at.is_(None),
            ))
        title = existing_title if existing_title is not None else (
            title if title is not None else f"{item['component']} {item['version']} / {item['source_id']}"
        )
        job = self.ingestion.create_job(
            owner_id, item["url"], title,
            raw, media, idempotency_key="support-corpus:" + _fingerprint(identity),
            preserve_existing_title=True,
        )
        job = self._latest_job(owner_id, job)
        with self.sessions() as session:
            version = session.get(SupportSourceVersion, job.version_id)
            if version is None or version.media_type != media:
                # The current ingestion store deduplicates raw versions by
                # source and hash. A changed media type gets a distinct job,
                # but cannot relabel that immutable version's parser input.
                raise ValueError("资料媒体类型与已保存版本不匹配")
        if job.status in {"failed", "cancelled", "partial"}:
            job = self.ingestion.retry(owner_id, job.id)
        if job.status not in {"ready", "deduplicated"}:
            job = self.ingestion.run(job.id)
        if job.status not in {"ready", "deduplicated"}:
            raise ValueError("资料尚未完成解析")
        snapshot = self.review.capture_snapshot(owner_id, [job.version_id])
        saved = snapshot["versions"][0]
        if saved["uri"] != item["url"] or saved["raw_hash"] != identity["raw_hash"]:
            raise ValueError("资料快照与本次获取内容不匹配")
        return {
            "status": "ready", "source_id": saved["source_id"],
            "source_version_id": saved["source_version_id"], "job_id": job.id,
            "parsed_artifact_id": saved["artifacts"]["parsed"]["id"],
            "raw_hash": saved["raw_hash"], "content_hash": saved["content_hash"],
            "index_status": saved["index_status"], "media_type": saved["media_type"],
        }

    async def import_manifest(self, owner_id: str, manifest: dict) -> dict:
        requested = validate_corpus_manifest(manifest)
        _required_text(owner_id, "归属", limit=36)
        started = datetime.now(UTC).isoformat()
        sources = []
        for item in requested["sources"]:
            result = {
                "alias": item["source_id"], "url": item["url"],
                "component": item["component"], "declared_version": item["version"],
                "attribution": item["license_or_attribution"],
            }
            try:
                raw, media_type = await self.web.fetch(item["url"])
            except Exception:
                result.update(status="failed", error_code="fetch_failed", message="公开资料获取失败，请核对来源后重试")
            else:
                try:
                    result.update(self._ingest(owner_id, item, raw, media_type))
                except Exception:
                    # Exceptions can contain database URLs, parser paths or
                    # upstream bodies. Only fixed messages enter export files.
                    result.update(status="failed", error_code="ingestion_failed", message="公开资料导入失败，请核对导入任务后重试")
            result["fetched_at"] = datetime.now(UTC).isoformat()
            sources.append(result)
        ready = sum(item["status"] == "ready" for item in sources)
        record = {
            "schema_version": IMPORT_SCHEMA, "owner_id": owner_id,
            "manifest_fingerprint": _fingerprint(requested), "fetched_at": started,
            "status": "completed" if ready == len(sources) else "partial" if ready else "failed",
            "sources": sources,
        }
        return {**record, "fingerprint": _fingerprint(record)}


def write_import_record(record: dict, path: Path) -> Path:
    """Publish a complete import record without overwriting another record."""
    return _write_complete_import_record(record, path, schema=IMPORT_SCHEMA)


def _write_complete_import_record(record: dict, path: Path, *, schema: str) -> Path:
    """Shared byte publication; each caller supplies its distinct record schema."""
    saved = _json_copy(record)
    if (
        not isinstance(saved, dict) or saved.get("schema_version") != schema
        or saved.get("fingerprint") != _fingerprint({
            key: value for key, value in saved.items() if key != "fingerprint"
        })
    ):
        raise ValueError("资料导入记录格式或指纹无效")
    data = (json.dumps(saved, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n").encode("utf-8")
    output = Path(path)
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.exists() or output.is_symlink():
        raise FileExistsError("资料导入输出已存在，拒绝覆盖")
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=output.parent, prefix=f".{output.name}.", delete=False) as file:
            temporary = Path(file.name)
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
        # An exclusive hard-link publishes fully written bytes atomically on
        # the same filesystem, including under concurrent writers. Unlike
        # replace/rename it cannot overwrite an existing destination on POSIX.
        os.link(temporary, output)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return output
