import asyncio
import hashlib
import json
import secrets
from datetime import timedelta
from pathlib import Path
from typing import Annotated
from urllib.parse import quote
from uuid import UUID

from fastapi import Depends, FastAPI, File, Header, HTTPException, Query, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response, StreamingResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field, StrictInt, model_validator
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import defer, load_only

from .acquisition import AcquisitionError, WebTools
from .config import Settings, settings
from .providers import Bailian, ProviderError
from .retrieval import Library
from .runtime import Coordinator, StateConflict
from .schemas import Plan
from .storage import (
    Event,
    Report,
    Research,
    SessionToken,
    Source,
    SourceVersion,
    SupportArtifact,
    SupportChunk,
    SupportSource,
    SupportSourceVersion,
    User,
    make_sessions,
    now,
)
from .support.context import ContextError, ContextPatch, EnvironmentCatalog
from .support.events import TERMINAL, EventConflict, SupportEventStore
from .support.ingestion import IngestionError, IngestionService
from .support.recovery import RecoveryUnavailable, SupportRunRecovery
from .support.reports import SupportReportService
from .support.retrieval import SupportRetrievalService


class Credentials(BaseModel):
    username: str = Field(min_length=3, max_length=80, pattern=r"^[\w.@-]+$")
    password: str = Field(min_length=12, max_length=128)


class ResearchInput(BaseModel):
    question: str = Field(min_length=2, max_length=4000)
    constraints: str = Field(default="", max_length=8000)


class PlanInput(BaseModel):
    plan: Plan
    expected_version: int = Field(ge=1)


class Confirmation(BaseModel):
    expected_version: int = Field(ge=1)


class Clarification(BaseModel):
    answer: str = Field(min_length=1, max_length=8000)


class SourceInput(BaseModel):
    uri: str = Field(min_length=1, max_length=2000)
    title: str = Field(min_length=1, max_length=300)
    text: str | None = Field(default=None, max_length=20 * 1024 * 1024 + 1)
    media_type: str = "text/markdown"


class SearchInput(BaseModel):
    query: str = Field(min_length=1, max_length=1000)
    mode: str = Field(default="hybrid", pattern=r"^(keyword|vector|hybrid)$")
    versions: list[str] | None = Field(default=None, max_length=100)


class ConversationInput(BaseModel):
    title: str = Field(min_length=1, max_length=200)


class MessageInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    content: str = Field(min_length=1, max_length=8000)
    client_message_id: str = Field(min_length=1, max_length=100)
    context_patch: ContextPatch | None = None
    expected_context_revision: StrictInt | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def explicit_context_change(self):
        if "context_patch" in self.model_fields_set and self.context_patch is None:
            raise ValueError("context_patch 必须为对象；清除时将对应字段设为 null")
        if self.context_patch is not None and self.context_patch.model_fields_set:
            if self.expected_context_revision is None:
                raise ValueError("条件更新必须携带 expected_context_revision")
        return self


class SupportReportInput(BaseModel):
    operation_key: str | None = Field(default=None, min_length=1, max_length=100)


class RetryInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    client_request_id: UUID


class ResumeInput(RetryInput):
    expected_attempt: StrictInt = Field(ge=1, le=2)


class SupportSearchInput(BaseModel):
    query: str = Field(min_length=1, max_length=1000)
    scheme: str = Field(default="hybrid", pattern=r"^(keyword|vector|hybrid|hybrid_rerank)$")
    version_ids: list[str] | None = Field(default=None, max_length=100)
    limit: int = Field(default=8, ge=1, le=100)


def hash_password(password: str, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=16384, r=8, p=1).hex()
    return salt.hex() + ":" + digest


def create_app(config: Settings | None = None, sessions=None):
    config = config or settings()
    sessions = sessions or make_sessions(config)
    app = FastAPI(title="TechResearch", version="0.1.0")
    app.add_middleware(
        CORSMiddleware,
        allow_origins=config.cors_origins,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
        allow_headers=["Authorization", "Content-Type", "Last-Event-ID", "Idempotency-Key"],
    )
    library = Library(sessions, config.data_dir)
    co = Coordinator(sessions, config.max_tool_calls, config.max_seconds)
    app.state.coordinator = co
    bearer = HTTPBearer(auto_error=False)
    prefix = "/api/v1"

    @app.exception_handler(LookupError)
    async def missing(_, exc):
        return JSONResponse({"detail": str(exc)}, status_code=404)

    @app.exception_handler(StateConflict)
    async def conflict(_, exc):
        return JSONResponse({"detail": str(exc)}, status_code=409)

    @app.exception_handler(ValueError)
    async def invalid(_, exc):
        return JSONResponse({"detail": str(exc)}, status_code=422)

    @app.exception_handler(ProviderError)
    @app.exception_handler(AcquisitionError)
    async def provider_error(_, exc):
        return JSONResponse({"detail": str(exc)}, status_code=503)

    @app.exception_handler(IngestionError)
    async def ingestion_error(_, exc):
        status = (
            404 if exc.code == "not_found" else
            409 if exc.code in {"idempotency_conflict", "invalid_transition"} else
            413 if exc.code == "file_too_large" else 422
        )
        return JSONResponse({"code": exc.code, "detail": str(exc)}, status_code=status)

    @app.exception_handler(EventConflict)
    async def event_conflict(_, exc):
        return JSONResponse(
            {"code": exc.code, "detail": str(exc)},
            status_code=404 if exc.code == "not_found" else 409,
        )

    @app.exception_handler(ContextError)
    async def context_error(_, exc):
        return JSONResponse(
            {"code": exc.code, "detail": str(exc)},
            status_code=404 if exc.code == "not_found" else 422,
        )

    @app.exception_handler(RecoveryUnavailable)
    async def recovery_unavailable(_, exc):
        return JSONResponse({"code": exc.code, "detail": str(exc)}, status_code=503)

    def owner(authorization: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)]):
        if not authorization:
            raise HTTPException(401, "请先登录")
        key = hashlib.sha256(authorization.credentials.encode()).hexdigest()
        with sessions() as session:
            token = session.get(SessionToken, key)
            if not token or token.expires_at <= now():
                raise HTTPException(401, "登录已过期")
            return token.user_id

    auth = Annotated[str, Depends(owner)]
    support_library = IngestionService(sessions, Path(config.data_dir).parent / "support-agent")
    support_catalog = EnvironmentCatalog(config.support_environments)
    support_events = SupportEventStore(sessions, catalog=support_catalog)
    support_reports = SupportReportService(sessions)
    support_recovery = SupportRunRecovery(sessions, catalog=support_catalog)
    support_retrieval = SupportRetrievalService.from_config(sessions, config)
    app.state.support_retrieval = support_retrieval
    app.state.support_events = support_events
    app.state.support_reports = support_reports
    app.state.support_recovery = support_recovery

    def require_services():
        missing = [
            name
            for name, value in [
                ("DASHSCOPE_API_KEY", config.dashscope_api_key),
                ("TAVILY_API_KEY", config.tavily_api_key),
            ]
            if not value
        ]
        if missing:
            raise HTTPException(503, "请先在项目 .env 配置 " + "、".join(missing))

    def issue_token(user_id):
        token = secrets.token_urlsafe(48)
        with sessions.begin() as session:
            session.add(
                SessionToken(
                    token_hash=hashlib.sha256(token.encode()).hexdigest(),
                    user_id=user_id,
                    expires_at=now() + timedelta(days=7),
                )
            )
        return {"token": token, "token_type": "bearer"}

    @app.post(prefix + "/auth/register")
    def register(body: Credentials):
        try:
            with sessions.begin() as session:
                user = User(username=body.username, password_hash=hash_password(body.password))
                session.add(user)
                session.flush()
                key = user.id
        except IntegrityError as exc:
            raise HTTPException(409, "用户名已存在") from exc
        return issue_token(key)

    @app.post(prefix + "/auth/login")
    def login(body: Credentials):
        with sessions() as session:
            user = session.scalar(select(User).where(User.username == body.username))
            encoded = user.password_hash if user else hash_password("timing-placeholder")
            salt = bytes.fromhex(encoded.split(":")[0])
            if not user or not secrets.compare_digest(encoded, hash_password(body.password, salt)):
                raise HTTPException(401, "用户名或密码不正确")
            return issue_token(user.id)

    @app.post(prefix + "/auth/logout")
    def logout(authorization: Annotated[HTTPAuthorizationCredentials, Depends(bearer)], user: auth):
        with sessions.begin() as session:
            session.delete(
                session.get(
                    SessionToken, hashlib.sha256(authorization.credentials.encode()).hexdigest()
                )
            )
        return {"ok": True}

    @app.get(prefix + "/configuration")
    def configuration():
        return config.public_config()

    @app.get(prefix + "/health")
    def health():
        with sessions() as session:
            session.execute(select(1))
        return {"status": "ok"}

    @app.post(prefix + "/sources")
    async def import_source(body: SourceInput, user: auth):
        if body.text is None:
            raw, kind = await WebTools(config).fetch(body.uri)
        else:
            raw, kind = body.text.encode(), body.media_type
        return await library.ingest(
            user,
            body.uri,
            body.title,
            raw,
            kind,
            Bailian(config) if config.dashscope_api_key else None,
        )

    upload_media_types = {
        ".md": "text/markdown",
        ".markdown": "text/markdown",
        ".txt": "text/plain",
        ".html": "text/html",
        ".htm": "text/html",
        ".pdf": "application/pdf",
    }

    @app.post("/api/v2/sources", status_code=202)
    async def support_import_source(
        body: SourceInput,
        user: auth,
        idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
    ):
        if body.text is None:
            raw, kind = await WebTools(config).fetch(body.uri)
        else:
            raw, kind = body.text.encode(), body.media_type
        job = await asyncio.to_thread(
            support_library.create_job,
            user, body.uri, body.title, raw, kind,
            idempotency_key=idempotency_key,
        )
        return {"job_id": job.id, "source_id": job.source_id, "version_id": job.version_id, "status": job.status}

    @app.post("/api/v2/sources/upload", status_code=202)
    async def support_upload_source(
        user: auth,
        file: Annotated[UploadFile, File()],
        idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
    ):
        raw = await file.read(20 * 1024 * 1024 + 1)
        name = (file.filename or "document").replace("\\", "/").split("/")[-1].strip() or "document"
        kind = upload_media_types.get(Path(name).suffix.lower()) or file.content_type or "application/octet-stream"
        uri = ("local:" + quote(name, safe=""))[:2000]
        job = await asyncio.to_thread(
            support_library.create_job,
            user,
            uri,
            name[:300],
            raw,
            kind,
            idempotency_key=idempotency_key,
        )
        return {"job_id": job.id, "source_id": job.source_id, "version_id": job.version_id, "status": job.status}

    def retrieval_status(version):
        if version is None or version.status != "ready":
            return "failed" if version is not None and version.status == "failed" else "pending"
        if version.index_status not in {"keyword_ready", "ready"}:
            return "pending"
        if not config.dashscope_api_key:
            return "model_unconfigured"
        if version.index_status == "keyword_ready":
            return "keyword_only"
        return "chat_ready" if version.embedding_profile == support_retrieval.profile else "profile_mismatch"

    @app.get("/api/v2/sources")
    def support_sources(user: auth):
        with sessions() as session:
            # Before the first successful publication show the latest import state.
            latest = (
                select(SupportSourceVersion.id)
                .where(SupportSourceVersion.source_id == SupportSource.id)
                .order_by(SupportSourceVersion.created_at.desc(), SupportSourceVersion.id.desc())
                .correlate(SupportSource).limit(1).scalar_subquery()
            )
            rows = session.execute(
                select(SupportSource, SupportSourceVersion)
                .options(load_only(
                    SupportSourceVersion.status, SupportSourceVersion.index_status,
                    SupportSourceVersion.embedding_profile, raiseload=True,
                ))
                .outerjoin(SupportSourceVersion, (
                    (SupportSourceVersion.id == func.coalesce(SupportSource.current_version_id, latest))
                    & (SupportSourceVersion.source_id == SupportSource.id)
                ))
                .where(SupportSource.owner_id == user, SupportSource.deleted_at.is_(None))
                .order_by(SupportSource.id)
            ).all()
            return [
                {"id": row.id, "uri": row.uri, "title": row.title, "current_version_id": row.current_version_id,
                 "retrieval_status": retrieval_status(version)}
                for row, version in rows
            ]

    @app.delete("/api/v2/sources/{source_id}")
    def support_delete_source(source_id: str, user: auth):
        return support_library.delete_source(user, source_id)

    @app.get("/api/v2/sources/{source_id}/versions")
    def support_source_versions(source_id: str, user: auth):
        with sessions() as session:
            source = session.scalar(
                select(SupportSource).where(
                    SupportSource.id == source_id,
                    SupportSource.owner_id == user,
                    SupportSource.deleted_at.is_(None),
                )
            )
            if source is None:
                raise HTTPException(404, "资料不存在")
            versions = session.scalars(
                select(SupportSourceVersion)
                .where(SupportSourceVersion.source_id == source.id)
                .order_by(SupportSourceVersion.created_at.desc(), SupportSourceVersion.id.desc())
            ).all()
            artifacts = {version.id: [] for version in versions}
            if artifacts:
                for artifact in session.scalars(
                    select(SupportArtifact)
                    .where(SupportArtifact.version_id.in_(list(artifacts)))
                    .order_by(SupportArtifact.version_id, SupportArtifact.kind)
                ):
                    artifacts[artifact.version_id].append(artifact_metadata(artifact))
            return [
                {
                    "id": version.id,
                    "source_id": version.source_id,
                    "content_hash": version.content_hash,
                    "raw_hash": version.raw_hash,
                    "media_type": version.media_type,
                    "status": version.status,
                    "parser_profile": version.parser_profile,
                    "page_count": version.page_count,
                    "index_status": version.index_status,
                    "retrieval_status": retrieval_status(version),
                    "embedding_profile": version.embedding_profile,
                    "indexed_chunk_count": version.indexed_chunk_count,
                    "error_code": version.error_code,
                    "created_at": version.created_at.isoformat(),
                    "is_current": version.id == source.current_version_id,
                    "artifacts": artifacts[version.id],
                }
                for version in versions
            ]

    def artifact_metadata(artifact: SupportArtifact) -> dict:
        return {
            "id": artifact.id,
            "version_id": artifact.version_id,
            "kind": artifact.kind,
            "media_type": artifact.media_type,
            "byte_size": artifact.byte_size,
            "sha256": artifact.sha256,
            "metadata": artifact.metadata_,
            "created_at": artifact.created_at.isoformat(),
        }

    @app.get("/api/v2/sources/{source_id}/artifacts/{artifact_id}")
    def support_artifact(source_id: str, artifact_id: str, user: auth):
        with sessions() as session:
            row = session.scalar(
                select(SupportArtifact)
                .join(SupportSourceVersion, SupportSourceVersion.id == SupportArtifact.version_id)
                .join(SupportSource, SupportSource.id == SupportSourceVersion.source_id)
                .where(
                    SupportArtifact.id == artifact_id,
                    SupportSource.id == source_id,
                    SupportSource.owner_id == user,
                    SupportSource.deleted_at.is_(None),
                )
            )
            if row is None:
                raise HTTPException(404, "解析资料不存在")
            path = Path(row.path).resolve()
            root = support_library.data_root.resolve()
            if not path.is_relative_to(root):
                raise HTTPException(500, "解析资料路径无效")
            metadata = artifact_metadata(row)
        try:
            with path.open("rb") as file:
                content = file.read(row.byte_size + 1)
        except OSError as exc:
            raise HTTPException(404, "解析资料文件不存在") from exc
        if len(content) != row.byte_size or hashlib.sha256(content).hexdigest() != row.sha256:
            raise IngestionError("artifact_mismatch", "资料快照与保存记录不符，无法预览")
        if row.media_type == "application/json":
            try:
                document = json.loads(content.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise HTTPException(500, "解析资料内容无效") from exc
            return {"artifact": metadata, "document": document}
        return Response(
            content,
            media_type=row.media_type,
            headers={"Content-Disposition": f'inline; filename="{row.id}"'},
        )

    @app.get("/api/v2/chunks/{chunk_id}")
    def support_chunk(chunk_id: str, user: auth):
        with sessions() as session:
            result = session.execute(
                select(SupportChunk, SupportSourceVersion, SupportSource)
                .options(defer(SupportChunk.embedding, raiseload=True), defer(SupportChunk.terms, raiseload=True))
                .join(SupportSourceVersion, SupportSourceVersion.id == SupportChunk.version_id)
                .join(SupportSource, SupportSource.id == SupportSourceVersion.source_id)
                .where(
                    SupportChunk.id == chunk_id,
                    SupportSource.owner_id == user,
                    SupportSource.deleted_at.is_(None),
                )
            ).one_or_none()
            if result is None:
                raise HTTPException(404, "分块不存在")
            row, version, source = result
            return {
                "chunk": {
                    "id": row.id,
                    "version_id": row.version_id,
                    "ordinal": row.ordinal,
                    "kind": row.kind,
                    "text": row.text,
                    "embedding_text": row.embedding_text,
                    "page": row.page,
                    "metadata": row.metadata_,
                    "provenance": row.provenance,
                },
                "citation": {
                    "chunk_id": row.id,
                    "version_id": row.version_id,
                    "quote": row.text,
                    "start": row.start,
                    "end": row.end,
                    "page": row.page,
                },
                "source": {
                    "id": source.id,
                    "title": source.title,
                    "uri": source.uri,
                    "version_id": version.id,
                    "content_hash": version.content_hash,
                    "raw_hash": version.raw_hash,
                    "media_type": version.media_type,
                },
            }

    @app.post("/api/v2/sample-pack/import", status_code=202)
    def support_import_sample_pack(user: auth):
        root = Path(__file__).resolve().parents[2] / "data" / "support-agent" / "sample-pack"
        manifest_path = root / "manifest.json"
        if not manifest_path.is_file():
            raise HTTPException(503, "示例资料包未安装")
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            if manifest.get("not_enterprise_data") is not True:
                raise ValueError("示例资料包缺少公开数据标记")
            items = manifest["items"]
        except (OSError, KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
            raise HTTPException(503, "示例资料包清单无效") from exc
        jobs = []
        for item in items:
            path = root / item["path"]
            try:
                raw = path.read_bytes()
            except OSError as exc:
                raise HTTPException(503, "示例资料缺失") from exc
            job = support_library.create_job(
                user,
                item["uri"],
                item["title"],
                raw,
                item["media_type"],
                idempotency_key=None,
            )
            jobs.append(
                {
                    "job_id": job.id,
                    "source_id": job.source_id,
                    "version_id": job.version_id,
                    "status": job.status,
                    "source_url": item.get("source_url"),
                }
            )
        return {"manifest": manifest["schema_version"], "jobs": jobs}

    @app.post("/api/v2/conversations", status_code=201)
    def support_create_conversation(body: ConversationInput, user: auth):
        return support_events.create_conversation(user, body.title)

    @app.patch("/api/v2/conversations/{conversation_id}")
    def support_rename_conversation(conversation_id: str, body: ConversationInput, user: auth):
        return support_events.rename_conversation(user, conversation_id, body.title)

    @app.delete("/api/v2/conversations/{conversation_id}")
    def support_delete_conversation(conversation_id: str, user: auth):
        return support_events.delete_conversation(user, conversation_id)

    @app.get("/api/v2/conversations")
    def support_list_conversations(user: auth):
        from .storage import SupportConversation

        with sessions() as session:
            rows = session.scalars(
                select(SupportConversation)
                .where(SupportConversation.owner_id == user)
                .order_by(SupportConversation.created_at.desc())
            ).all()
            return [
                {"id": row.id, "title": row.title, "created_at": row.created_at.isoformat()}
                for row in rows
            ]

    @app.get("/api/v2/conversations/{conversation_id}/snapshot")
    def support_snapshot(conversation_id: str, user: auth):
        return support_events.snapshot(user, conversation_id)

    @app.post("/api/v2/conversations/{conversation_id}/messages", status_code=202)
    def support_message(conversation_id: str, body: MessageInput, user: auth):
        changes = {}
        if "context_patch" in body.model_fields_set:
            changes = {
                "context_patch": body.context_patch,
                "expected_context_revision": body.expected_context_revision,
            }
        return support_events.append_user_message(
            user, "", body.content, body.client_message_id, conversation_id=conversation_id,
            **changes,
        )

    @app.get("/api/v2/environments")
    def support_environments(user: auth):
        return support_catalog.visible(user)

    @app.post("/api/v2/runs/{run_id}/cancel")
    def support_cancel_run(run_id: str, user: auth):
        return support_events.cancel(user, run_id)

    @app.post("/api/v2/runs/{run_id}/retry", status_code=202)
    def support_retry_run(run_id: str, body: RetryInput, user: auth):
        return support_recovery.retry(user, run_id, str(body.client_request_id))

    @app.post("/api/v2/runs/{run_id}/resume", status_code=202)
    def support_resume_run(run_id: str, body: ResumeInput, user: auth):
        return support_recovery.resume(user, run_id, str(body.client_request_id), body.expected_attempt)

    @app.get("/api/v2/runs/{run_id}/events")
    async def support_run_events(
        run_id: str,
        user: auth,
        request: Request,
        after_seq: int = Query(0, ge=0),
        last_event_id: Annotated[int, Header(alias="Last-Event-ID")] = 0,
        once: bool = False,
    ):
        cursor = max(after_seq, last_event_id)
        # Check ownership and the cursor before committing HTTP 200. Reuse the
        # first page, and keep blocking database reads off the event loop.
        async def read_page(through_seq=None):
            return await asyncio.to_thread(
                support_events.event_page, user, run_id, cursor, limit=64, through_seq=through_seq,
            )

        page = await read_page()
        # A one-shot replay ends at the cursor observed before headers were sent.
        replay_end = page.last_seq if once else None

        async def stream():
            nonlocal cursor, page
            polls = 0
            while True:
                for row in page.events:
                    cursor = row["seq"]
                    yield (
                        f"id: {row['seq']}\nevent: {row['type']}\n"
                        f"data: {json.dumps(row, ensure_ascii=False)}\n\n"
                    )
                caught_up = cursor >= (replay_end if once else page.last_seq)
                if caught_up and (once or page.status in TERMINAL):
                    break
                if await request.is_disconnected():
                    break
                if caught_up:
                    polls += 1
                    if not page.events:
                        yield ": heartbeat\n\n"
                    if polls >= 1200:
                        break
                    await asyncio.sleep(0.5)
                elif not page.events:
                    # Avoid a tight loop if the journal cannot supply its advertised tail.
                    break
                page = await read_page(replay_end)

        return StreamingResponse(
            stream(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @app.post("/api/v2/runs/{run_id}/reports")
    def support_create_report(run_id: str, body: SupportReportInput, user: auth):
        result = support_reports.create(user, run_id, body.operation_key)
        return JSONResponse(result, status_code=201 if result["created"] else 200)

    @app.get("/api/v2/runs/{run_id}/reports")
    def support_list_reports(run_id: str, user: auth):
        return support_reports.list_reports(user, run_id)

    @app.get("/api/v2/runs/{run_id}/reports/{version}")
    def support_get_report(run_id: str, version: int, user: auth):
        return support_reports.get(user, run_id, version)

    @app.get("/api/v2/runs/{run_id}/reports/{version}/download")
    def support_download_report(
        run_id: str,
        version: int,
        user: auth,
        format: str = Query("md", pattern="^(md|html)$"),
    ):
        report = support_reports.get(user, run_id, version)
        media_type = "text/markdown" if format == "md" else "text/html"
        return Response(
            report["markdown"] if format == "md" else report["html"],
            media_type=media_type,
            headers={
                "Content-Disposition": f'attachment; filename="support-run-{run_id}-v{version}.{format}"',
                "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'",
            },
        )

    @app.get("/api/v2/ingestions/{job_id}")
    def support_ingestion(job_id: str, user: auth):
        job = support_library.get_job(user, job_id)
        return {
            "job_id": job.id, "source_id": job.source_id, "version_id": job.version_id,
            "status": job.status, "stage": job.stage, "attempt": job.attempt, "error_code": job.error_code,
        }

    @app.post("/api/v2/ingestions/{job_id}/cancel")
    def support_cancel(job_id: str, user: auth):
        job = support_library.cancel(user, job_id)
        return {"job_id": job.id, "status": job.status}

    @app.post("/api/v2/ingestions/{job_id}/retry")
    def support_retry(job_id: str, user: auth):
        job = support_library.retry(user, job_id)
        return {"job_id": job.id, "source_id": job.source_id, "version_id": job.version_id, "status": job.status}

    @app.get("/api/v2/sources/{source_id}/versions/{version_id}/original")
    def support_original(source_id: str, version_id: str, request: Request, user: auth):
        size, media_type = support_library.original_info(user, source_id, version_id)
        header = request.headers.get("range")
        if header is None:
            start, end, status = 0, size, 200
        else:
            if not header.startswith("bytes=") or "," in header:
                return Response(status_code=416, headers={"Content-Range": f"bytes */{size}"})
            value = header[6:]
            try:
                left, right = value.split("-", 1)
                if left == "":
                    suffix = int(right)
                    if suffix <= 0:
                        raise ValueError
                    start, end = max(0, size - suffix), size
                else:
                    start = int(left)
                    end = size if right == "" else int(right) + 1
                    if start < 0 or start >= size or end <= start:
                        raise ValueError
                    end = min(end, size)
                status = 206
            except (ValueError, TypeError):
                return Response(status_code=416, headers={"Content-Range": f"bytes */{size}"})
        content = support_library.read_original(user, source_id, version_id, start, end)
        headers = {
            "Accept-Ranges": "bytes", "Content-Length": str(len(content)),
            "Content-Disposition": f'inline; filename="{version_id}.source"',
        }
        if status == 206:
            headers["Content-Range"] = f"bytes {start}-{end - 1}/{size}"
        return Response(content, status_code=status, media_type=media_type, headers=headers)

    @app.post("/api/v2/sources/{source_id}/index")
    async def support_index_source(source_id: str, user: auth, expected_version_id: str | None = None):
        if not config.dashscope_api_key:
            raise HTTPException(503, "向量索引服务暂不可用，请稍后重试。")
        with sessions() as session:
            source = session.scalar(
                select(SupportSource).where(
                    SupportSource.id == source_id,
                    SupportSource.owner_id == user,
                    SupportSource.deleted_at.is_(None),
                )
            )
            if source is None or source.current_version_id is None:
                raise HTTPException(404, "资料不存在或尚未解析")
            version_id = source.current_version_id
            if expected_version_id is not None and expected_version_id != version_id:
                raise HTTPException(409, "资料版本已更新，请刷新后再建索引")
        return await support_retrieval.index_version(user, version_id, Bailian(config))

    @app.post("/api/v2/search")
    async def support_search(body: SupportSearchInput, user: auth):
        if not config.dashscope_api_key and body.scheme != "keyword":
            raise HTTPException(503, "向量检索服务暂不可用，请稍后重试。")
        provider = Bailian(config) if config.dashscope_api_key else None
        return await support_retrieval.search(
            user,
            body.query,
            provider,
            scheme=body.scheme,
            version_ids=body.version_ids,
            limit=body.limit,
        )

    @app.post(prefix + "/sources/upload")
    async def upload_source(user: auth, file: Annotated[UploadFile, File()]):
        raw = await file.read(10 * 1024 * 1024 + 1)
        name = (file.filename or "document").replace("\\", "/").split("/")[-1]
        kind = (
            "text/markdown" if name.lower().endswith(".md") else file.content_type or "text/plain"
        )
        return await library.ingest(
            user,
            "local:" + name,
            name,
            raw,
            kind,
            Bailian(config) if config.dashscope_api_key else None,
        )

    @app.get(prefix + "/sources")
    def sources(user: auth, offset: int = Query(0, ge=0)):
        with sessions() as session:
            rows = session.execute(
                select(Source, SourceVersion)
                .join(SourceVersion, Source.current_version_id == SourceVersion.id)
                .where(Source.user_id == user, Source.deleted_at.is_(None))
                .order_by(SourceVersion.fetched_at.desc())
                .offset(offset)
                .limit(100)
            ).all()
            return [
                {
                    "id": source.id,
                    "uri": source.uri,
                    "title": source.title,
                    "version_id": version.id,
                    "status": version.status,
                    "fetched_at": version.fetched_at.isoformat(),
                    "content_hash": version.content_hash,
                }
                for source, version in rows
            ]

    @app.get(prefix + "/sources/{key}/versions")
    def versions(key: str, user: auth):
        with sessions() as session:
            source = session.scalar(select(Source).where(Source.id == key, Source.user_id == user))
            if not source:
                raise LookupError("资料不存在")
            return [
                {
                    "id": row.id,
                    "content_hash": row.content_hash,
                    "status": row.status,
                    "fetched_at": row.fetched_at.isoformat(),
                }
                for row in session.scalars(
                    select(SourceVersion)
                    .where(SourceVersion.source_id == key)
                    .order_by(SourceVersion.fetched_at.desc())
                )
            ]

    @app.delete(prefix + "/sources/{key}")
    def delete_source(key: str, user: auth):
        library.delete(user, key)
        return {"ok": True}

    @app.post(prefix + "/sources/{key}/index")
    async def index_source(key: str, user: auth):
        with sessions() as session:
            source = session.scalar(
                select(Source).where(
                    Source.id == key, Source.user_id == user, Source.deleted_at.is_(None)
                )
            )
            if not source:
                raise LookupError("资料不存在")
            version_id = source.current_version_id
        await library.index_version(user, version_id, Bailian(config))
        return {"status": "ready", "version_id": version_id}

    @app.get(prefix + "/evidence/{key}")
    def evidence(key: str, user: auth):
        result = library.evidence(user, key)
        result.pop("raw_path")
        return result

    @app.post(prefix + "/search")
    async def search(body: SearchInput, user: auth):
        return await library.search(
            user,
            body.query,
            Bailian(config) if config.dashscope_api_key else None,
            mode=body.mode,
            versions=body.versions,
        )

    @app.post(prefix + "/researches")
    def create_research(body: ResearchInput, user: auth):
        require_services()
        # Serialize quota check and insertion by user; includes queued and waiting tasks.
        from sqlalchemy import text

        with sessions.begin() as session:
            session.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 1))"), {"key": user}
            )
            active = session.scalar(
                select(func.count())
                .select_from(Research)
                .where(
                    Research.user_id == user,
                    Research.status.in_(["queued", "planning", "researching", "checking"]),
                )
            )
            recent = session.scalar(
                select(func.count())
                .select_from(Research)
                .where(Research.user_id == user, Research.created_at > now() - timedelta(minutes=1))
            )
            if active >= 3 or recent >= 5:
                raise HTTPException(429, "研究任务较多，请稍后重试")
            # Same connection transaction is used through a bound session to keep quota atomic.
            from sqlalchemy.orm import sessionmaker

            bound = Coordinator(
                sessionmaker(bind=session.connection(), expire_on_commit=False),
                config.max_tool_calls,
                config.max_seconds,
            )
            return bound.create(user, body.question, body.constraints)

    @app.get(prefix + "/researches")
    def researches(user: auth, offset: int = Query(0, ge=0)):
        with sessions() as session:
            return [
                co.serialize(row)
                for row in session.scalars(
                    select(Research)
                    .where(Research.user_id == user)
                    .order_by(Research.created_at.desc())
                    .offset(offset)
                    .limit(100)
                )
            ]

    @app.get(prefix + "/researches/{key}")
    def research(key: str, user: auth):
        return co.get(user, key)

    @app.put(prefix + "/researches/{key}/plan")
    def edit_plan(key: str, body: PlanInput, user: auth):
        return co.edit_plan(user, key, body.plan.model_dump(), body.expected_version)

    @app.post(prefix + "/researches/{key}/confirm")
    def confirm(key: str, body: Confirmation, user: auth):
        require_services()
        return co.confirm(user, key, body.expected_version)

    @app.post(prefix + "/researches/{key}/clarify")
    def clarify(key: str, body: Clarification, user: auth):
        require_services()
        return co.clarify(user, key, body.answer)

    @app.post(prefix + "/researches/{key}/cancel")
    def cancel(key: str, user: auth):
        return co.cancel(user, key)

    @app.post(prefix + "/researches/{key}/resume")
    def resume(key: str, user: auth):
        require_services()
        return co.resume(user, key)

    @app.get(prefix + "/researches/{key}/events")
    async def events(
        key: str,
        user: auth,
        request: Request,
        last_event_id: Annotated[int, Header()] = 0,
        once: bool = False,
    ):
        co.get(user, key)
        if last_event_id < 0:
            raise HTTPException(422, "无效事件游标")

        async def stream():
            cursor = last_event_id
            for _ in range(1200):
                with sessions() as session:
                    rows = session.scalars(
                        select(Event)
                        .where(Event.research_id == key, Event.id > cursor)
                        .order_by(Event.id)
                        .limit(100)
                    ).all()
                for row in rows:
                    cursor = row.id
                    yield f"id: {row.id}\nevent: {row.kind}\ndata: {json.dumps(row.payload, ensure_ascii=False)}\n\n"
                if once or await request.is_disconnected():
                    break
                if not rows:
                    yield ": heartbeat\n\n"
                await asyncio.sleep(1)

        return StreamingResponse(
            stream(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @app.get(prefix + "/researches/{key}/reports")
    def reports(key: str, user: auth):
        co.get(user, key)
        with sessions() as session:
            return [
                {"version": row.version, "created_at": row.created_at.isoformat()}
                for row in session.scalars(
                    select(Report).where(Report.research_id == key).order_by(Report.version.desc())
                )
            ]

    def get_report(user, key, version):
        co.get(user, key)
        with sessions() as session:
            report = session.scalar(
                select(Report).where(Report.research_id == key, Report.version == version)
            )
            if not report:
                raise LookupError("报告不存在")
            return report

    @app.get(prefix + "/researches/{key}/reports/{version}")
    def report(key: str, version: int, user: auth):
        return get_report(user, key, version).data

    @app.get(prefix + "/researches/{key}/reports/{version}/download")
    def download(
        key: str, version: int, user: auth, format: str = Query("md", pattern="^(md|html)$")
    ):
        report = get_report(user, key, version)
        return Response(
            report.markdown if format == "md" else report.html,
            media_type="text/markdown" if format == "md" else "text/html",
            headers={
                "Content-Disposition": f'attachment; filename="research-{key}-v{version}.{format}"',
                "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'",
            },
        )

    return app


app = create_app()
