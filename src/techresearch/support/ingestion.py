"""Durable source import and parse persistence for SupportAgent."""

import hashlib
import os
import tempfile
from pathlib import Path

from sqlalchemy import func, select

from ..storage import (
    SupportArtifact,
    SupportChunk,
    SupportIngestionJob,
    SupportIngestionOutbox,
    SupportSource,
    SupportSourceVersion,
    now,
)
from .chunking import ChunkingError, split_document
from .parsers import ParseError, parse_text
from .pdf import parse_pdf
from .retrieval import tokenize


class IngestionError(ValueError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


class IngestionService:
    def __init__(self, sessions, data_root: Path, *, counter=None, context_policy="section_window_v1"):
        self.sessions = sessions
        self.data_root = Path(data_root).resolve()
        self.counter = counter
        if context_policy not in {"block_v1", "section_window_v1"}:
            raise ValueError("invalid_context_policy")
        self.context_policy = context_policy

    @staticmethod
    def _media_type(value: str) -> str:
        return value.split(";", 1)[0].strip().lower()

    @staticmethod
    def _supported(media_type: str) -> bool:
        return media_type in {"text/plain", "text/markdown", "text/html", "application/pdf"}

    def _atomic_write(self, path: Path, data: bytes) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".upload-", delete=False) as file:
                temporary = Path(file.name)
                file.write(data)
                file.flush()
                os.fsync(file.fileno())
            os.replace(temporary, path)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)

    def _artifact_path(self, owner_id: str, source_id: str, version_id: str, name: str) -> Path:
        # ``data_root`` is already the shared SupportAgent root.  Appending
        # another ``support-agent`` segment makes API and worker containers
        # disagree about the file location (for example
        # ``/app/data/support-agent/support-agent/...``).
        path = self.data_root / owner_id / source_id / version_id / name
        if not path.resolve().is_relative_to(self.data_root):
            raise IngestionError("invalid_path", "资料保存路径越界")
        return path

    def create_job(
        self,
        owner_id: str,
        uri: str,
        title: str,
        raw: bytes,
        media_type: str,
        *,
        idempotency_key: str,
        preserve_existing_title: bool = False,
    ) -> SupportIngestionJob:
        media_type = self._media_type(media_type)
        if not isinstance(uri, str) or not uri.strip() or len(uri) > 2000 or len(title.strip()) == 0:
            raise IngestionError("invalid_input", "资料地址和标题不能为空")
        if not isinstance(idempotency_key, str) or not idempotency_key.strip() or len(idempotency_key) > 200:
            raise IngestionError("invalid_input", "幂等键无效")
        if not self._supported(media_type):
            raise IngestionError("unsupported_media_type", "首版不支持此资料类型")
        if not isinstance(raw, bytes) or not raw or len(raw) > 20 * 1024 * 1024:
            raise IngestionError("file_too_large", "资料为空或超过20 MiB限制")
        raw_hash = hashlib.sha256(raw).hexdigest()
        with self.sessions.begin() as session:
            existing_job = session.scalar(
                select(SupportIngestionJob).where(
                    SupportIngestionJob.owner_id == owner_id,
                    SupportIngestionJob.idempotency_key == idempotency_key,
                )
            )
            if existing_job:
                existing_version = session.get(SupportSourceVersion, existing_job.version_id)
                if existing_version.raw_hash != raw_hash:
                    raise IngestionError("idempotency_conflict", "相同幂等键对应了不同资料")
                return existing_job
            source = session.scalar(
                select(SupportSource).where(SupportSource.owner_id == owner_id, SupportSource.uri == uri)
            )
            if source is None:
                source = SupportSource(owner_id=owner_id, uri=uri, title=title.strip())
                session.add(source)
                session.flush()
            else:
                if source.deleted_at is not None:
                    source.deleted_at = None
                if not preserve_existing_title:
                    source.title = title.strip()
            version_row = session.scalar(
                select(SupportSourceVersion).where(
                    SupportSourceVersion.source_id == source.id,
                    SupportSourceVersion.raw_hash == raw_hash,
                )
            )
            if version_row is not None and version_row.status == "ready" and source.current_version_id is None:
                source.current_version_id = version_row.id
            if version_row is None:
                version_row = SupportSourceVersion(
                    source_id=source.id, content_hash="pending", raw_hash=raw_hash,
                    media_type=media_type, status="queued",
                )
                session.add(version_row)
                session.flush()
                artifact_path = self._artifact_path(owner_id, source.id, version_row.id, "original.bin")
                self._atomic_write(artifact_path, raw)
                version_row.content_hash = raw_hash
                session.add(SupportArtifact(
                    version_id=version_row.id, kind="original", path=str(artifact_path),
                    media_type=media_type, byte_size=len(raw), sha256=raw_hash,
                    metadata_={"source_uri": uri},
                ))
            elif version_row.content_hash == "pending":
                raise IngestionError("version_incomplete", "资料版本正在初始化，请稍后重试")
            status = "deduplicated" if version_row.status == "ready" else "queued"
            job = SupportIngestionJob(
                owner_id=owner_id, source_id=source.id, version_id=version_row.id,
                idempotency_key=idempotency_key, status=status,
                stage="completed" if status == "deduplicated" else "queued",
            )
            session.add(job)
            session.flush()
            if status == "queued":
                session.add(SupportIngestionOutbox(job_id=job.id, event_type="ingestion.requested"))
            return job

    def _owned_job(self, session, owner_id: str, job_id: str) -> SupportIngestionJob:
        job = session.scalar(
            select(SupportIngestionJob).where(
                SupportIngestionJob.id == job_id, SupportIngestionJob.owner_id == owner_id
            )
        )
        if job is None:
            raise IngestionError("not_found", "导入任务不存在")
        return job

    def get_job(self, owner_id: str, job_id: str) -> SupportIngestionJob:
        with self.sessions() as session:
            return self._owned_job(session, owner_id, job_id)

    def get_source(self, owner_id: str, source_id: str) -> SupportSource:
        with self.sessions() as session:
            source = session.scalar(
                select(SupportSource).where(
                    SupportSource.id == source_id, SupportSource.owner_id == owner_id,
                    SupportSource.deleted_at.is_(None),
                )
            )
            if source is None:
                raise IngestionError("not_found", "资料不存在")
            return source

    def delete_source(self, owner_id: str, source_id: str) -> dict:
        with self.sessions.begin() as session:
            source = session.scalar(
                select(SupportSource)
                .where(
                    SupportSource.id == source_id,
                    SupportSource.owner_id == owner_id,
                    SupportSource.deleted_at.is_(None),
                )
                .with_for_update()
            )
            if source is None:
                raise IngestionError("not_found", "资料不存在")
            deleted_at = now()
            source.deleted_at = deleted_at
            return {"id": source.id, "deleted": True, "deleted_at": deleted_at.isoformat()}

    def run(self, job_id: str) -> SupportIngestionJob:
        deferred_error: IngestionError | None = None
        with self.sessions.begin() as session:
            job = session.get(SupportIngestionJob, job_id)
            if job is None:
                raise IngestionError("not_found", "导入任务不存在")
            if job.status == "cancelled" or job.cancel_requested:
                raise IngestionError("cancelled", "导入任务已取消")
            version_row = session.get(SupportSourceVersion, job.version_id)
            source = session.get(SupportSource, job.source_id)
            if version_row is None or source is None:
                raise IngestionError("not_found", "资料版本不存在")
            if version_row.status == "ready":
                job.status, job.stage, job.updated_at = "deduplicated", "completed", now()
                return job
            job.status, job.stage, job.attempt, job.updated_at = "processing", "parsing", job.attempt + 1, now()
            original = session.scalar(
                select(SupportArtifact).where(
                    SupportArtifact.version_id == version_row.id, SupportArtifact.kind == "original"
                )
            )
            if original is None:
                raise IngestionError("artifact_missing", "原始资料快照不存在")
            try:
                raw = Path(original.path).read_bytes()
                if version_row.media_type == "application/pdf":
                    document = parse_pdf(raw)
                else:
                    document = parse_text(raw, version_row.media_type)
                normalized_conflict = session.scalar(
                    select(SupportSourceVersion).where(
                        SupportSourceVersion.source_id == version_row.source_id,
                        SupportSourceVersion.content_hash == document.content_hash,
                        SupportSourceVersion.id != version_row.id,
                    )
                )
                if normalized_conflict is not None:
                    code = "normalized_content_conflict"
                    message = "归一化正文已属于其他原始资料版本，未覆盖已有版本"
                    version_row.status, version_row.error_code, version_row.error_message = "failed", code, message
                    job.status, job.stage, job.error_code, job.error_message, job.updated_at = (
                        "failed", "failed", code, message, now()
                    )
                    deferred_error = IngestionError(code, message)
                if deferred_error is None:
                    version_row.content_hash = document.content_hash
                    job.stage = "chunking"
                    document = document.model_copy(update={"parser_profile": {
                        **document.parser_profile, "chunking": {
                            "context_policy": self.context_policy, "size": 512, "overlap": 64,
                            "quote_character_limit": 2000 if self.context_policy == "section_window_v1" else None,
                            "quote_character_limit_scope": "provable_native_pageless_text" if self.context_policy == "section_window_v1" else None,
                        },
                    }})
                    chunks = split_document(document, counter=self.counter, context_policy=self.context_policy)
            except ParseError as exc:
                version_row.status, version_row.error_code, version_row.error_message = "failed", exc.code, str(exc)
                job.status, job.stage, job.error_code, job.error_message, job.updated_at = "failed", "failed", exc.code, str(exc), now()
                deferred_error = IngestionError(exc.code, str(exc))
            except (ChunkingError, OSError, ValueError) as exc:
                code = getattr(exc, "code", "ingestion_failed")
                version_row.status, version_row.error_code, version_row.error_message = "failed", code, str(exc)
                job.status, job.stage, job.error_code, job.error_message, job.updated_at = "failed", "failed", code, str(exc), now()
                deferred_error = IngestionError(code, str(exc))
            if deferred_error is not None:
                # Leave the failure transition committed so the job can be inspected or retried.
                session.flush()
                session.commit()
                raise deferred_error
            parsed_path = self._artifact_path(job.owner_id, source.id, version_row.id, "parsed.json")
            parsed_bytes = document.model_dump_json(indent=2).encode("utf-8")
            self._atomic_write(parsed_path, parsed_bytes)
            session.add(SupportArtifact(
                version_id=version_row.id, kind="parsed", path=str(parsed_path),
                media_type="application/json", byte_size=len(parsed_bytes),
                sha256=hashlib.sha256(parsed_bytes).hexdigest(),
                metadata_={"page_count": document.page_count, "status": document.status},
            ))
            for ordinal, chunk in enumerate(chunks):
                session.add(SupportChunk(
                    version_id=version_row.id, ordinal=ordinal, kind=chunk.kind,
                    text=chunk.text, embedding_text=chunk.embedding_text, start=chunk.start,
                    end=chunk.end, page=chunk.page,
                    metadata_={
                        "token_count": chunk.token_count, "tokenizer_id": chunk.tokenizer_id,
                        "counting_method": chunk.counting_method, "heading_path": list(chunk.heading_path),
                        "language": chunk.language, "method": chunk.method,
                        "table_header_method": chunk.table_header_method,
                        "context_policy": chunk.context_policy, "source_block_ids": list(chunk.source_block_ids),
                    },
                    provenance=[item.model_dump(mode="json") for item in chunk.provenance],
                    terms=func.to_tsvector("simple", tokenize(chunk.text)),
                ))
            # Publish the lexical index with the parsed artifact.  This is a
            # useful, honest intermediate state for installations without an
            # embedding credential: keyword search can work while vector and
            # rerank indexes remain pending.
            session.flush()
            version_row.status, version_row.parser_profile, version_row.page_count = "ready", document.parser_profile, document.page_count
            version_row.index_status = "keyword_ready"
            source.current_version_id = version_row.id
            job.status, job.stage, job.updated_at = "ready", "completed", now()
        return job

    def cancel(self, owner_id: str, job_id: str) -> SupportIngestionJob:
        with self.sessions.begin() as session:
            job = self._owned_job(session, owner_id, job_id)
            if job.status in {"ready", "deduplicated", "failed", "cancelled"}:
                return job
            job.cancel_requested, job.status, job.stage, job.updated_at = True, "cancelled", "cancelled", now()
            return job

    def retry(self, owner_id: str, job_id: str) -> SupportIngestionJob:
        with self.sessions.begin() as session:
            old = self._owned_job(session, owner_id, job_id)
            if old.status not in {"failed", "cancelled", "partial"}:
                raise IngestionError("invalid_transition", "只有失败或取消任务可以重试")
            job = SupportIngestionJob(
                owner_id=owner_id, source_id=old.source_id, version_id=old.version_id,
                idempotency_key=f"{old.id}:retry:{old.attempt + 1}", status="queued", stage="queued",
            )
            session.add(job)
            session.flush()
            session.add(SupportIngestionOutbox(job_id=job.id, event_type="ingestion.retry"))
            return job

    def read_original(self, owner_id: str, source_id: str, version_id: str, start: int, end: int) -> bytes:
        if type(start) is not int or type(end) is not int or start < 0 or end < start:
            raise IngestionError("invalid_range", "原文范围无效")
        with self.sessions() as session:
            source = session.scalar(
                select(SupportSource).where(SupportSource.id == source_id, SupportSource.owner_id == owner_id)
            )
            artifact = session.scalar(
                select(SupportArtifact).join(SupportSourceVersion).where(
                    SupportArtifact.version_id == version_id, SupportArtifact.kind == "original",
                    SupportSourceVersion.id == version_id, SupportSourceVersion.source_id == source_id,
                )
            )
            if source is None or artifact is None:
                raise IngestionError("not_found", "原始资料不存在")
            data = Path(artifact.path).read_bytes()
            if end > len(data):
                raise IngestionError("invalid_range", "原文范围超出文件大小")
            return data[start:end]

    def original_info(self, owner_id: str, source_id: str, version_id: str) -> tuple[int, str]:
        with self.sessions() as session:
            artifact = session.scalar(
                select(SupportArtifact).join(SupportSourceVersion).join(SupportSource).where(
                    SupportArtifact.version_id == version_id,
                    SupportArtifact.kind == "original",
                    SupportSourceVersion.id == version_id,
                    SupportSourceVersion.source_id == source_id,
                    SupportSource.id == source_id,
                    SupportSource.owner_id == owner_id,
                    SupportSource.deleted_at.is_(None),
                )
            )
            if artifact is None:
                raise IngestionError("not_found", "原始资料不存在")
            return artifact.byte_size, artifact.media_type
