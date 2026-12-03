from datetime import UTC, datetime
from uuid import uuid4

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    create_engine,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, TSVECTOR
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker

from .config import Settings


def now():
    return datetime.now(UTC)


def uid():
    return str(uuid4())


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    username: Mapped[str] = mapped_column(String(120), unique=True)
    password_hash: Mapped[str] = mapped_column(Text)


class Source(Base):
    __tablename__ = "sources"
    __table_args__ = (UniqueConstraint("user_id", "uri"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    uri: Mapped[str] = mapped_column(Text)
    title: Mapped[str] = mapped_column(Text)
    current_version_id: Mapped[str | None] = mapped_column(String(36))
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class SourceVersion(Base):
    __tablename__ = "source_versions"
    __table_args__ = (UniqueConstraint("source_id", "content_hash"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    source_id: Mapped[str] = mapped_column(ForeignKey("sources.id"), index=True)
    content_hash: Mapped[str] = mapped_column(String(64))
    raw_hash: Mapped[str] = mapped_column(String(64))
    raw_path: Mapped[str] = mapped_column(Text)
    body: Mapped[str] = mapped_column(Text)
    media_type: Mapped[str] = mapped_column(String(100))
    status: Mapped[str] = mapped_column(String(30), default="text_ready")
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class ChunkRow(Base):
    __tablename__ = "chunks"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    version_id: Mapped[str] = mapped_column(ForeignKey("source_versions.id"), index=True)
    text: Mapped[str] = mapped_column(Text)
    section: Mapped[str] = mapped_column(Text)
    page: Mapped[int | None] = mapped_column(Integer)
    start: Mapped[int] = mapped_column(Integer)
    end: Mapped[int] = mapped_column(Integer)
    parent_start: Mapped[int | None] = mapped_column(Integer)
    parent_end: Mapped[int | None] = mapped_column(Integer)
    embedding: Mapped[list | None] = mapped_column(Vector(1024))
    terms: Mapped[str] = mapped_column(TSVECTOR)


class Research(Base):
    __tablename__ = "researches"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    question: Mapped[str] = mapped_column(Text)
    constraints: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(40), default="queued")
    phase: Mapped[str] = mapped_column(String(20), default="planning")
    plan: Mapped[dict | None] = mapped_column(JSONB)
    clarifications: Mapped[list] = mapped_column(JSONB, default=list)
    plan_version: Mapped[int] = mapped_column(Integer, default=0)
    confirmed_version: Mapped[int | None] = mapped_column(Integer)
    attempt: Mapped[int] = mapped_column(Integer, default=1)
    tool_calls: Mapped[int] = mapped_column(Integer, default=0)
    lease_token: Mapped[str | None] = mapped_column(String(36))
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    deadline: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    state_data: Mapped[dict] = mapped_column(JSONB, default=dict)
    metrics: Mapped[dict] = mapped_column(JSONB, default=dict)
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class SessionToken(Base):
    __tablename__ = "session_tokens"
    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class Event(Base):
    __tablename__ = "events"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    research_id: Mapped[str] = mapped_column(ForeignKey("researches.id"), index=True)
    kind: Mapped[str] = mapped_column(String(60))
    payload: Mapped[dict] = mapped_column(JSONB, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class Outbox(Base):
    __tablename__ = "outbox"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    research_id: Mapped[str] = mapped_column(ForeignKey("researches.id"), index=True)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class Experiment(Base):
    __tablename__ = "experiments"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    run_id: Mapped[str] = mapped_column(String(36), index=True)
    case_id: Mapped[str] = mapped_column(String(100))
    scheme: Mapped[str] = mapped_column(String(40))
    config: Mapped[dict] = mapped_column(JSONB)
    result: Mapped[dict] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class Report(Base):
    __tablename__ = "reports"
    __table_args__ = (
        UniqueConstraint("research_id", "version"),
        UniqueConstraint(
            "research_id", "operation_key", name="reports_research_id_operation_key_key"
        ),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    research_id: Mapped[str] = mapped_column(ForeignKey("researches.id"), index=True)
    version: Mapped[int] = mapped_column(Integer)
    operation_key: Mapped[str | None] = mapped_column(String(100))
    data: Mapped[dict] = mapped_column(JSONB)
    markdown: Mapped[str] = mapped_column(Text)
    html: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


# SupportAgent tables are additive. The original TechResearch tables above remain
# unchanged so old demo data and migrations keep their historical shape.
class SupportSource(Base):
    __tablename__ = "support_sources"
    __table_args__ = (UniqueConstraint("owner_id", "uri"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    owner_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    uri: Mapped[str] = mapped_column(Text)
    title: Mapped[str] = mapped_column(Text)
    current_version_id: Mapped[str | None] = mapped_column(String(36))
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class SupportSourceVersion(Base):
    __tablename__ = "support_source_versions"
    __table_args__ = (UniqueConstraint("source_id", "content_hash"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    source_id: Mapped[str] = mapped_column(ForeignKey("support_sources.id"), index=True)
    content_hash: Mapped[str] = mapped_column(String(64))
    raw_hash: Mapped[str] = mapped_column(String(64))
    media_type: Mapped[str] = mapped_column(String(100))
    status: Mapped[str] = mapped_column(String(30), default="queued")
    parser_profile: Mapped[dict] = mapped_column(JSONB, default=dict)
    page_count: Mapped[int | None] = mapped_column(Integer)
    index_status: Mapped[str] = mapped_column(String(30), default="pending", server_default="pending")
    embedding_profile: Mapped[dict | None] = mapped_column(JSONB)
    indexed_chunk_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    error_code: Mapped[str | None] = mapped_column(String(80))
    error_message: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class SupportArtifact(Base):
    __tablename__ = "support_artifacts"
    __table_args__ = (UniqueConstraint("version_id", "kind"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    version_id: Mapped[str] = mapped_column(ForeignKey("support_source_versions.id"), index=True)
    kind: Mapped[str] = mapped_column(String(30))
    path: Mapped[str] = mapped_column(Text)
    media_type: Mapped[str] = mapped_column(String(100))
    byte_size: Mapped[int] = mapped_column(Integer)
    sha256: Mapped[str] = mapped_column(String(64))
    metadata_: Mapped[dict] = mapped_column("metadata", JSONB, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class SupportChunk(Base):
    __tablename__ = "support_chunks"
    __table_args__ = (UniqueConstraint("version_id", "ordinal"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    version_id: Mapped[str] = mapped_column(ForeignKey("support_source_versions.id"), index=True)
    ordinal: Mapped[int] = mapped_column(Integer)
    kind: Mapped[str] = mapped_column(String(30))
    text: Mapped[str] = mapped_column(Text)
    embedding_text: Mapped[str] = mapped_column(Text)
    start: Mapped[int] = mapped_column(Integer)
    end: Mapped[int] = mapped_column(Integer)
    page: Mapped[int | None] = mapped_column(Integer)
    metadata_: Mapped[dict] = mapped_column("metadata", JSONB, default=dict)
    provenance: Mapped[list] = mapped_column(JSONB, default=list)
    embedding: Mapped[list | None] = mapped_column(Vector(1024))
    terms: Mapped[str | None] = mapped_column(TSVECTOR)


class SupportIngestionJob(Base):
    __tablename__ = "support_ingestion_jobs"
    __table_args__ = (
        UniqueConstraint("owner_id", "idempotency_key"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    owner_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    source_id: Mapped[str] = mapped_column(ForeignKey("support_sources.id"), index=True)
    version_id: Mapped[str] = mapped_column(ForeignKey("support_source_versions.id"), index=True)
    idempotency_key: Mapped[str] = mapped_column(String(200))
    status: Mapped[str] = mapped_column(String(30), default="queued")
    stage: Mapped[str] = mapped_column(String(30), default="queued")
    attempt: Mapped[int] = mapped_column(Integer, default=0)
    cancel_requested: Mapped[bool] = mapped_column(default=False)
    error_code: Mapped[str | None] = mapped_column(String(80))
    error_message: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class SupportIngestionOutbox(Base):
    __tablename__ = "support_ingestion_outbox"
    __table_args__ = (UniqueConstraint("job_id"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    job_id: Mapped[str] = mapped_column(ForeignKey("support_ingestion_jobs.id"), index=True)
    event_type: Mapped[str] = mapped_column(String(50), default="ingestion.requested")
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class SupportConversation(Base):
    __tablename__ = "support_conversations"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    owner_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    title: Mapped[str] = mapped_column(Text)
    confirmed_context: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")
    context_revision: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class SupportRun(Base):
    __tablename__ = "support_runs"
    __table_args__ = (
        Index("ix_support_runs_recovery", "status", "lease_until"),
        UniqueConstraint("conversation_id", "retry_request_id", name="uq_support_run_retry_request"),
        CheckConstraint("active_ms >= 0", name="ck_support_run_active_ms"),
        CheckConstraint("decision_calls >= 0", name="ck_support_run_decisions"),
        CheckConstraint("budget_state IN ('tracked', 'legacy_unknown')", name="ck_support_run_budget_state"),
        CheckConstraint("call_budget_state IN ('tracked', 'legacy_unknown')", name="ck_support_run_call_budget_state"),
        CheckConstraint("(lease_token IS NULL) = (lease_until IS NULL)", name="ck_support_run_lease_pair"),
        CheckConstraint(
            "max_attempts BETWEEN 1 AND 2 AND max_active_ms BETWEEN 1 AND 300000 "
            "AND max_wall_ms BETWEEN 1 AND 900000 AND max_decisions BETWEEN 1 AND 12 "
            "AND max_tool_calls BETWEEN 0 AND 20",
            name="ck_support_run_limits",
        ),
        CheckConstraint(
            "(parent_run_id IS NULL AND retry_request_id IS NULL AND retry_fingerprint IS NULL) OR "
            "(parent_run_id IS NOT NULL AND retry_request_id IS NOT NULL AND retry_fingerprint IS NOT NULL)",
            name="ck_support_run_retry_identity",
        ),
        CheckConstraint("parent_run_id IS NULL OR parent_run_id <> id", name="ck_support_run_retry_parent"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    conversation_id: Mapped[str] = mapped_column(ForeignKey("support_conversations.id"), index=True)
    context_snapshot: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")
    context_revision: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    request_fingerprint: Mapped[str | None] = mapped_column(String(64))
    graph_thread_id: Mapped[str | None] = mapped_column(String(160))
    graph_checkpoint_id: Mapped[str | None] = mapped_column(String(64))
    graph_version: Mapped[str | None] = mapped_column(String(40))
    status: Mapped[str] = mapped_column(String(30), default="queued")
    attempt: Mapped[int] = mapped_column(Integer, default=1)
    next_seq: Mapped[int] = mapped_column(Integer, default=0)
    tool_calls: Mapped[int] = mapped_column(Integer, default=0)
    lease_token: Mapped[str | None] = mapped_column(String(64))
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    first_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    active_ms: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    decision_calls: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    budget_state: Mapped[str] = mapped_column(String(24), default="tracked", server_default="tracked")
    call_budget_state: Mapped[str] = mapped_column(String(24), default="tracked", server_default="tracked")
    max_attempts: Mapped[int] = mapped_column(Integer, default=2, server_default="2")
    max_active_ms: Mapped[int] = mapped_column(BigInteger, default=300000, server_default="300000")
    max_wall_ms: Mapped[int] = mapped_column(BigInteger, default=900000, server_default="900000")
    max_decisions: Mapped[int] = mapped_column(Integer, default=12, server_default="12")
    max_tool_calls: Mapped[int] = mapped_column(Integer, default=20, server_default="20")
    parent_run_id: Mapped[str | None] = mapped_column(ForeignKey("support_runs.id", name="fk_support_run_parent"))
    retry_request_id: Mapped[str | None] = mapped_column(String(100))
    retry_fingerprint: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class SupportRunAttempt(Base):
    __tablename__ = "support_run_attempts"
    __table_args__ = (
        UniqueConstraint("lease_token", name="uq_support_attempt_lease_token"),
        CheckConstraint("attempt >= 1", name="ck_support_attempt_positive"),
        CheckConstraint("active_ms >= 0", name="ck_support_attempt_active_ms"),
        CheckConstraint(
            "status IN ('running', 'completed', 'partial', 'failed', 'cancelled', 'timed_out', 'expired', 'awaiting_input')",
            name="ck_support_attempt_status",
        ),
        CheckConstraint(
            "heartbeat_at >= started_at AND lease_until >= heartbeat_at "
            "AND (ended_at IS NULL OR ended_at >= heartbeat_at)",
            name="ck_support_attempt_clock_order",
        ),
    )
    run_id: Mapped[str] = mapped_column(ForeignKey("support_runs.id"), primary_key=True)
    attempt: Mapped[int] = mapped_column(Integer, primary_key=True)
    lease_token: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(30))
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    heartbeat_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    lease_until: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    active_ms: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")


class SupportResumeRequest(Base):
    """Immutable acceptance of an owner-requested same-run continuation."""

    __tablename__ = "support_resume_requests"
    __table_args__ = (
        ForeignKeyConstraint(
            ["run_id", "from_attempt"], ["support_run_attempts.run_id", "support_run_attempts.attempt"],
            name="fk_support_resume_attempt",
        ),
        ForeignKeyConstraint(
            ["run_id", "source_event_seq"], ["support_run_events.run_id", "support_run_events.seq"],
            name="fk_support_resume_source_event",
        ),
        ForeignKeyConstraint(
            ["run_id", "queued_event_seq"], ["support_run_events.run_id", "support_run_events.seq"],
            name="fk_support_resume_queued_event",
        ),
        UniqueConstraint("run_id", "client_request_id", name="uq_support_resume_request"),
        UniqueConstraint("run_id", "target_attempt", name="uq_support_resume_target"),
        CheckConstraint("from_attempt >= 1 AND target_attempt = from_attempt + 1 AND target_attempt <= 2", name="ck_support_resume_attempts"),
        CheckConstraint("source_status IN ('failed', 'partial', 'timed_out')", name="ck_support_resume_source_status"),
        CheckConstraint("source_event_seq >= 1 AND queued_event_seq = source_event_seq + 1", name="ck_support_resume_event_order"),
        CheckConstraint("request_fingerprint ~ '^[0-9a-f]{64}$'", name="ck_support_resume_fingerprint"),
        CheckConstraint("client_request_id ~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'", name="ck_support_resume_request_id"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    run_id: Mapped[str] = mapped_column(String(36))
    client_request_id: Mapped[str] = mapped_column(String(36))
    from_attempt: Mapped[int] = mapped_column(Integer)
    target_attempt: Mapped[int] = mapped_column(Integer)
    request_fingerprint: Mapped[str] = mapped_column(String(64))
    source_status: Mapped[str] = mapped_column(String(30))
    source_event_seq: Mapped[int] = mapped_column(Integer)
    queued_event_seq: Mapped[int] = mapped_column(Integer)
    accepted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=text("clock_timestamp()"))


class SupportCallReservation(Base):
    """A consumed reservation may have been sent even without a saved outcome."""

    __tablename__ = "support_call_reservations"
    __table_args__ = (
        ForeignKeyConstraint(
            ["run_id", "attempt"],
            ["support_run_attempts.run_id", "support_run_attempts.attempt"],
            name="fk_support_call_attempt",
        ),
        UniqueConstraint("run_id", "invocation_key", name="uq_support_call_invocation"),
        Index("ix_support_calls_operation", "run_id", "operation_key"),
        Index("uq_support_call_compose_attempt", "run_id", "attempt", unique=True,
              postgresql_where=text("category = 'compose'")),
        CheckConstraint("invocation_key ~ '^[A-Za-z0-9][A-Za-z0-9:._-]{0,99}$'", name="ck_support_call_invocation_key"),
        CheckConstraint("operation_key ~ '^[A-Za-z0-9][A-Za-z0-9:._-]{0,99}$'", name="ck_support_call_operation_key"),
        CheckConstraint("request_fingerprint ~ '^[0-9a-f]{64}$'", name="ck_support_call_fingerprint"),
        CheckConstraint("category IN ('decide', 'compose', 'retrieve', 'mcp')", name="ck_support_call_category"),
        CheckConstraint("status IN ('reserved', 'succeeded', 'failed')", name="ck_support_call_status"),
        CheckConstraint(
            "(status = 'reserved' AND finished_at IS NULL) OR "
            "(status IN ('succeeded', 'failed') AND finished_at IS NOT NULL AND finished_at >= reserved_at)",
            name="ck_support_call_finished",
        ),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    run_id: Mapped[str] = mapped_column(String(36))
    attempt: Mapped[int] = mapped_column(Integer)
    invocation_key: Mapped[str] = mapped_column(String(100))
    operation_key: Mapped[str] = mapped_column(String(100))
    request_fingerprint: Mapped[str] = mapped_column(String(64))
    category: Mapped[str] = mapped_column(String(20))
    status: Mapped[str] = mapped_column(String(20), default="reserved", server_default="reserved")
    reserved_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class SupportGraphOperation(Base):
    __tablename__ = "support_graph_operations"
    run_id: Mapped[str] = mapped_column(ForeignKey("support_runs.id"), primary_key=True)
    operation_key: Mapped[str] = mapped_column(String(100), primary_key=True)
    request_fingerprint: Mapped[str] = mapped_column(String(64))
    result: Mapped[dict] = mapped_column(JSONB)
    attempt: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class SupportRunOutbox(Base):
    __tablename__ = "support_run_outbox"
    __table_args__ = (UniqueConstraint("run_id"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    run_id: Mapped[str] = mapped_column(ForeignKey("support_runs.id"), index=True)
    event_type: Mapped[str] = mapped_column(String(50), default="run.requested")
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class SupportMessage(Base):
    __tablename__ = "support_messages"
    __table_args__ = (UniqueConstraint("conversation_id", "client_message_id"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    conversation_id: Mapped[str] = mapped_column(ForeignKey("support_conversations.id"), index=True)
    run_id: Mapped[str] = mapped_column(ForeignKey("support_runs.id"), index=True)
    role: Mapped[str] = mapped_column(String(20))
    content: Mapped[str] = mapped_column(Text)
    client_message_id: Mapped[str] = mapped_column(String(100))
    status: Mapped[str] = mapped_column(String(30), default="accepted")
    revision: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class SupportRunEvent(Base):
    __tablename__ = "support_run_events"
    __table_args__ = (UniqueConstraint("run_id", "seq"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    run_id: Mapped[str] = mapped_column(ForeignKey("support_runs.id"), index=True)
    attempt: Mapped[int] = mapped_column(Integer, default=1)
    seq: Mapped[int] = mapped_column(Integer)
    type: Mapped[str] = mapped_column(String(60))
    payload: Mapped[dict] = mapped_column(JSONB, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class SupportReport(Base):
    __tablename__ = "support_reports"
    __table_args__ = (
        UniqueConstraint("run_id", "version"),
        UniqueConstraint("run_id", "operation_key"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    run_id: Mapped[str] = mapped_column(ForeignKey("support_runs.id"), index=True)
    conversation_id: Mapped[str] = mapped_column(
        ForeignKey("support_conversations.id"), index=True
    )
    version: Mapped[int] = mapped_column(Integer)
    operation_key: Mapped[str | None] = mapped_column(String(100))
    data: Mapped[dict] = mapped_column(JSONB, default=dict)
    markdown: Mapped[str] = mapped_column(Text)
    html: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


Index("chunks_terms_gin", ChunkRow.terms, postgresql_using="gin")
Index(
    "chunks_vector_hnsw",
    ChunkRow.embedding,
    postgresql_using="hnsw",
    postgresql_ops={"embedding": "vector_cosine_ops"},
)
Index("support_chunks_terms_gin", SupportChunk.terms, postgresql_using="gin")
Index(
    "support_chunks_vector_hnsw",
    SupportChunk.embedding,
    postgresql_using="hnsw",
    postgresql_ops={"embedding": "vector_cosine_ops"},
)


def make_sessions(config: Settings):
    return sessionmaker(
        create_engine(config.database_url, pool_pre_ping=True), expire_on_commit=False
    )
