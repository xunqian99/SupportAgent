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
from .chunking import CONTEXT_POLICIES, PARENT_LIMITS, PARENT_POLICY, ChunkingError, split_document
from .parsers import ParseError, parse_text
from .pdf import parse_pdf
from .retrieval import tokenize


class IngestionError(ValueError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


class IngestionService:
    def __init__(self, sessions, data_root: Path, *, counter=None, context_policy=None):
        self.sessions = sessions
        self.data_root = Path(data_root).resolve()
        self.counter = counter
        if context_policy is None:
            from ..config import settings

            context_policy = settings().support_chunk_policy
        if context_policy not in CONTEXT_POLICIES:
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
        idempotency_key: str | None,
        preserve_existing_title: bool = False,
    ) -> SupportIngestionJob:
        media_type = self._media_type(media_type)
        if not isinstance(uri, str) or not uri.strip() or len(uri) > 2000 or len(title.strip()) == 0:
            raise IngestionError("invalid_input", "资料地址和标题不能为空")
        if idempotency_key is not None and (
            not isinstance(idempotency_key, str) or not idempotency_key.strip() or len(idempotency_key) > 200
        ):
            raise IngestionError("invalid_input", "幂等键无效")
        if not self._supported(media_type):
            raise IngestionError("unsupported_media_type", "首版不支持此资料类型")
        if not isinstance(raw, bytes) or not raw or len(raw) > 20 * 1024 * 1024:
            raise IngestionError("file_too_large", "资料为空或超过20 MiB限制")
        raw_hash = hashlib.sha256(raw).hexdigest()
        automatic = idempotency_key is None
        if automatic:
            identity = f"{uri}\0{media_type}\0{raw_hash}".encode()
            idempotency_key = "upload:" + hashlib.sha256(identity).hexdigest()
        with self.sessions.begin() as session:
            # A new URI or request has no row to lock yet. Take transaction-scoped
            # locks in a fixed order before checking either unique constraint.
            for resource in (f"ingestion:{owner_id}:{idempotency_key}", f"source:{owner_id}:{uri}"):
                session.execute(select(func.pg_advisory_xact_lock(func.hashtextextended(resource, 0))))
            source = session.scalar(
                select(SupportSource).where(
                    SupportSource.owner_id == owner_id, SupportSource.uri == uri
                ).with_for_update()
            )
            existing_job = session.scalar(
                select(SupportIngestionJob).where(
                    SupportIngestionJob.owner_id == owner_id,
                    SupportIngestionJob.idempotency_key == idempotency_key,
                )
            )
            if existing_job:
                existing_version = session.get(SupportSourceVersion, existing_job.version_id)
                if (
                    source is None or source.id != existing_job.source_id or existing_version is None
                    or existing_version.raw_hash != raw_hash
                    or (existing_version.media_type != media_type and existing_job.error_code != "media_type_conflict")
                ):
                    raise IngestionError("idempotency_conflict", "相同幂等键对应了不同资料")
                if existing_job.error_code == "media_type_conflict":
                    return existing_job
                if source.deleted_at is not None:
                    if not automatic:
                        raise IngestionError("idempotency_conflict", "资料已删除，重新导入请使用新的幂等键")
                    source.deleted_at = None
                    source.current_version_id = existing_version.id if existing_version.status == "ready" else None
                return existing_job
            if source is None:
                source = SupportSource(owner_id=owner_id, uri=uri, title=title.strip())
                session.add(source)
                session.flush()
            version_row = session.scalar(
                select(SupportSourceVersion).where(
                    SupportSourceVersion.source_id == source.id,
                    SupportSourceVersion.raw_hash == raw_hash,
                )
            )
            if version_row is not None and version_row.media_type != media_type:
                # Retain a distinct audit record for this request without
                # reinterpreting the immutable version or publishing an outbox task.
                conflict = SupportIngestionJob(
                    owner_id=owner_id, source_id=source.id, version_id=version_row.id,
                    idempotency_key=idempotency_key, status="failed", stage="failed",
                    error_code="media_type_conflict", error_message="同一资料的相同内容已按其他格式导入",
                )
                session.add(conflict)
                session.flush()
                return conflict
            if source.deleted_at is not None:
                source.deleted_at = None
                source.current_version_id = None
            if not preserve_existing_title:
                source.title = title.strip()
            if version_row is not None and version_row.status == "ready" and source.current_version_id is None:
                source.current_version_id = version_row.id
            if version_row is None:
                version_row = SupportSourceVersion(
                    # Never put a raw digest in the normalized-content namespace.
                    source_id=source.id, content_hash="pending:" + raw_hash[:56], raw_hash=raw_hash,
                    media_type=media_type, status="queued",
                )
                session.add(version_row)
                session.flush()
                artifact_path = self._artifact_path(owner_id, source.id, version_row.id, "original.bin")
                self._atomic_write(artifact_path, raw)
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

    def _owned_job(self, session, owner_id: str, job_id: str, *, lock=False) -> SupportIngestionJob:
        query = select(SupportIngestionJob).where(
            SupportIngestionJob.id == job_id, SupportIngestionJob.owner_id == owner_id
        )
        job = session.scalar(query.with_for_update() if lock else query)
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

    @staticmethod
    def _finished(job: SupportIngestionJob) -> bool:
        if job.status == "cancelled" or job.cancel_requested:
            raise IngestionError("cancelled", "导入任务已取消")
        if job.status == "failed":
            raise IngestionError(job.error_code or "ingestion_failed", job.error_message or "导入失败")
        return job.status in {"ready", "deduplicated"}

    def _prepare_publication(self, version, original):
        if original is None:
            raise IngestionError("artifact_missing", "原始资料快照不存在")
        try:
            with Path(original.path).open("rb") as file:
                raw = file.read(original.byte_size + 1)
        except FileNotFoundError as exc:
            raise IngestionError("artifact_missing", "原始资料快照不存在") from exc
        if (
            len(raw) != original.byte_size or original.sha256 != version.raw_hash
            or hashlib.sha256(raw).hexdigest() != version.raw_hash
        ):
            raise IngestionError("artifact_mismatch", "原始资料与上传时的长度或摘要不符")

        document = parse_pdf(raw) if version.media_type == "application/pdf" else parse_text(raw, version.media_type)
        document = document.model_copy(update={"parser_profile": {
            **document.parser_profile, "chunking": {
                "context_policy": self.context_policy, "size": 512, "overlap": 64,
                "quote_character_limit": 2000 if self.context_policy != "block_v1" else None,
                "quote_character_limit_scope": "provable_native_pageless_text" if self.context_policy != "block_v1" else None,
                **({**PARENT_LIMITS, "boundary_preference": "sentence_v1"}
                   if self.context_policy == PARENT_POLICY else {}),
            },
        }})
        chunks = split_document(document, counter=self.counter, context_policy=self.context_policy)
        rows = [
            SupportChunk(
                version_id=version.id, ordinal=ordinal, kind=chunk.kind,
                text=chunk.text, embedding_text=chunk.embedding_text, start=chunk.start,
                end=chunk.end, page=chunk.page,
                metadata_={
                    "token_count": chunk.token_count, "tokenizer_id": chunk.tokenizer_id,
                    "counting_method": chunk.counting_method, "heading_path": list(chunk.heading_path),
                    "language": chunk.language, "method": chunk.method,
                    "table_header_method": chunk.table_header_method,
                    "context_policy": chunk.context_policy, "source_block_ids": list(chunk.source_block_ids),
                    **({"parent_span": list(chunk.parent_span)} if chunk.parent_span else {}),
                },
                provenance=[item.model_dump(mode="json") for item in chunk.provenance],
                terms=func.to_tsvector("simple", tokenize(chunk.text)),
            )
            for ordinal, chunk in enumerate(chunks)
        ]
        return document, document.model_dump_json(indent=2).encode("utf-8"), rows

    def run(self, job_id: str) -> SupportIngestionJob:
        with self.sessions.begin() as session:
            job = session.get(SupportIngestionJob, job_id, with_for_update=True)
            if job is None:
                raise IngestionError("not_found", "导入任务不存在")
            if self._finished(job):
                return job
            version = session.get(SupportSourceVersion, job.version_id)
            if version is None or version.source_id != job.source_id:
                raise IngestionError("not_found", "资料版本不存在")
            if version.status == "ready":
                job.status, job.stage, job.updated_at = "deduplicated", "completed", now()
                return job
            if job.status != "processing":
                job.status, job.stage, job.attempt, job.updated_at = "processing", "parsing", job.attempt + 1, now()
            original = session.scalar(
                select(SupportArtifact).where(
                    SupportArtifact.version_id == version.id, SupportArtifact.kind == "original"
                )
            )

        # Parsing and tokenization can take minutes. Hold no connection or lock here.
        error = None
        try:
            document, parsed_bytes, rows = self._prepare_publication(version, original)
        except (ParseError, ChunkingError, IngestionError) as exc:
            error = IngestionError(exc.code, str(exc))
        except (OSError, ValueError) as exc:
            error = IngestionError("ingestion_failed", str(exc))

        with self.sessions.begin() as session:
            job = self._owned_job(session, job.owner_id, job_id, lock=True)
            if self._finished(job):
                return job
            # Match the indexer's source -> version lock order. Another delivery
            # may have published the same version while this one was parsing.
            source = session.get(SupportSource, job.source_id, with_for_update=True)
            version = session.get(SupportSourceVersion, job.version_id, with_for_update=True)
            if source is None or source.owner_id != job.owner_id or version is None or version.source_id != source.id:
                raise IngestionError("not_found", "资料版本不存在")
            if version.status == "ready":
                job.status, job.stage, job.updated_at = "deduplicated", "completed", now()
                return job
            if source.deleted_at is not None:
                error = IngestionError("source_deleted", "资料已删除")
            if error is None and session.scalar(
                select(SupportSourceVersion.id).where(
                    SupportSourceVersion.source_id == source.id,
                    SupportSourceVersion.content_hash == document.content_hash,
                    SupportSourceVersion.id != version.id,
                )
            ):
                error = IngestionError("normalized_content_conflict", "归一化正文已属于其他原始资料版本，未覆盖已有版本")
            if error is None:
                try:
                    parsed_path = self._artifact_path(job.owner_id, source.id, version.id, "parsed.json")
                    self._atomic_write(parsed_path, parsed_bytes)
                except (OSError, IngestionError) as exc:
                    error = IngestionError("ingestion_failed", str(exc))
            if error is not None:
                version.status, version.error_code, version.error_message = "failed", error.code, str(error)
                job.status, job.stage, job.updated_at = "failed", "failed", now()
                job.error_code, job.error_message = error.code, str(error)
            else:
                session.add(SupportArtifact(
                    version_id=version.id, kind="parsed", path=str(parsed_path),
                    media_type="application/json", byte_size=len(parsed_bytes),
                    sha256=hashlib.sha256(parsed_bytes).hexdigest(),
                    metadata_={"page_count": document.page_count, "status": document.status},
                ))
                session.add_all(rows)
                version.content_hash = document.content_hash
                version.parser_profile, version.page_count = document.parser_profile, document.page_count
                version.status, version.index_status = "ready", "keyword_ready"
                version.error_code = version.error_message = None
                current = session.get(SupportSourceVersion, source.current_version_id) if source.current_version_id else None
                if current is None or (version.created_at, version.id) > (current.created_at, current.id):
                    source.current_version_id = version.id
                job.status, job.stage, job.updated_at = "ready", "completed", now()
        if error is not None:
            # Commit the failure before notifying the worker.
            raise error
        return job

    def cancel(self, owner_id: str, job_id: str) -> SupportIngestionJob:
        with self.sessions.begin() as session:
            job = self._owned_job(session, owner_id, job_id, lock=True)
            if job.status in {"ready", "deduplicated", "failed", "cancelled"}:
                return job
            job.cancel_requested, job.status, job.stage, job.updated_at = True, "cancelled", "cancelled", now()
            return job

    def retry(self, owner_id: str, job_id: str) -> SupportIngestionJob:
        with self.sessions.begin() as session:
            old = self._owned_job(session, owner_id, job_id, lock=True)
            if old.error_code == "media_type_conflict":
                raise IngestionError("invalid_transition", "请按原始资料格式重新导入")
            if old.status not in {"failed", "cancelled", "partial"}:
                raise IngestionError("invalid_transition", "只有失败或取消任务可以重试")
            key = f"{old.id}:retry:{old.attempt + 1}"
            existing = session.scalar(select(SupportIngestionJob).where(
                SupportIngestionJob.owner_id == owner_id, SupportIngestionJob.idempotency_key == key,
            ))
            if existing is not None:
                if existing.version_id != old.version_id or existing.source_id != old.source_id:
                    raise IngestionError("idempotency_conflict", "重试请求与已保存的资料不一致")
                return existing
            job = SupportIngestionJob(
                owner_id=owner_id, source_id=old.source_id, version_id=old.version_id,
                idempotency_key=key, status="queued", stage="queued",
            )
            session.add(job)
            session.flush()
            session.add(SupportIngestionOutbox(job_id=job.id, event_type="ingestion.retry"))
            return job

    def read_original(self, owner_id: str, source_id: str, version_id: str, start: int, end: int) -> bytes:
        if type(start) is not int or type(end) is not int or start < 0 or end < start:
            raise IngestionError("invalid_range", "原文范围无效")
        with self.sessions() as session:
            artifact = self._original(session, owner_id, source_id, version_id)
            if end > artifact.byte_size:
                raise IngestionError("invalid_range", "原文范围超出文件大小")
            path = Path(artifact.path)
        try:
            with path.open("rb") as file:
                if os.fstat(file.fileno()).st_size != artifact.byte_size:
                    raise IngestionError("artifact_mismatch", "原始资料大小与记录不符")
                file.seek(start)
                data = file.read(end - start)
        except OSError as exc:
            raise IngestionError("not_found", "原始资料文件不存在") from exc
        if len(data) != end - start:
            raise IngestionError("artifact_mismatch", "原始资料读取不完整")
        if start == 0 and end == artifact.byte_size and hashlib.sha256(data).hexdigest() != artifact.sha256:
            raise IngestionError("artifact_mismatch", "原始资料与保存记录不符")
        return data

    @staticmethod
    def _original(session, owner_id, source_id, version_id):
        artifact = session.scalar(
            select(SupportArtifact).join(SupportSourceVersion).join(SupportSource).where(
                SupportArtifact.version_id == version_id, SupportArtifact.kind == "original",
                SupportSource.id == source_id, SupportSource.owner_id == owner_id,
                SupportSource.deleted_at.is_(None),
            )
        )
        if artifact is None:
            raise IngestionError("not_found", "原始资料不存在")
        return artifact

    def original_info(self, owner_id: str, source_id: str, version_id: str) -> tuple[int, str]:
        with self.sessions() as session:
            artifact = self._original(session, owner_id, source_id, version_id)
            return artifact.byte_size, artifact.media_type
