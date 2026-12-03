"""Admission and immutable execution results for the independent supportlab."""

import re
from contextlib import contextmanager
from copy import deepcopy
from datetime import UTC, datetime
from hashlib import sha256
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    String,
    Text,
    UniqueConstraint,
    create_engine,
    func,
    select,
)
from sqlalchemy.dialects.postgresql import JSONB, insert
from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker

_UUID_PATTERN = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
_WORKER_PATTERN = r"[A-Za-z0-9][A-Za-z0-9@_.:-]{0,199}"
_FAILURE_CODES = frozenset({
    "downstream_timeout", "downstream_unavailable", "downstream_invalid_response",
})
_TERMINAL_STATES = frozenset({"completed", "failed"})
_VIEW_FIELDS = (
    "id", "request_id", "input_hash", "input_text", "status", "publication_state",
    "accepted_at", "started_at", "finished_at", "worker_id", "result", "error_code",
    "downstream_elapsed_ms",
)


class LabBase(DeclarativeBase):
    pass


class LabTask(LabBase):
    __tablename__ = "supportlab_tasks"
    __table_args__ = (
        UniqueConstraint("request_id", name="supportlab_tasks_request_id_key"),
        CheckConstraint(f"id ~ '^{_UUID_PATTERN}$'", name="supportlab_tasks_id_uuid"),
        CheckConstraint(f"request_id ~ '^{_UUID_PATTERN}$'", name="supportlab_tasks_request_uuid"),
        CheckConstraint("input_hash ~ '^[0-9a-f]{64}$'", name="supportlab_tasks_input_hash"),
        CheckConstraint(
            "char_length(input_text) BETWEEN 1 AND 2000 AND input_text !~ '^[[:space:]]*$'",
            name="supportlab_tasks_input_text",
        ),
        CheckConstraint(
            "status IN ('accepted', 'running', 'completed', 'failed')",
            name="supportlab_tasks_status",
        ),
        CheckConstraint(
            "publication_state IN ('pending', 'published', 'unknown')",
            name="supportlab_tasks_publication_state",
        ),
        CheckConstraint(
            "started_at IS NULL OR started_at >= accepted_at",
            name="supportlab_tasks_started_order",
        ),
        CheckConstraint(
            "finished_at IS NULL OR (started_at IS NOT NULL AND finished_at >= started_at)",
            name="supportlab_tasks_finished_order",
        ),
        CheckConstraint(
            f"worker_id IS NULL OR worker_id ~ '^{_WORKER_PATTERN}$'",
            name="supportlab_tasks_worker_id",
        ),
        CheckConstraint(
            "result IS NULL OR jsonb_typeof(result) = 'object'",
            name="supportlab_tasks_result_object",
        ),
        CheckConstraint(
            "error_code IS NULL OR error_code IN "
            "('downstream_timeout', 'downstream_unavailable', 'downstream_invalid_response')",
            name="supportlab_tasks_error_code",
        ),
        CheckConstraint(
            "downstream_elapsed_ms IS NULL OR downstream_elapsed_ms >= 0",
            name="supportlab_tasks_elapsed",
        ),
        CheckConstraint(
            "(status = 'accepted' AND started_at IS NULL AND finished_at IS NULL "
            "AND worker_id IS NULL AND result IS NULL AND error_code IS NULL "
            "AND downstream_elapsed_ms IS NULL) OR "
            "(status = 'running' AND started_at IS NOT NULL AND finished_at IS NULL "
            "AND worker_id IS NOT NULL AND result IS NULL AND error_code IS NULL "
            "AND downstream_elapsed_ms IS NULL) OR "
            "(status = 'completed' AND started_at IS NOT NULL AND finished_at IS NOT NULL "
            "AND worker_id IS NOT NULL AND result IS NOT NULL AND error_code IS NULL "
            "AND downstream_elapsed_ms IS NOT NULL) OR "
            "(status = 'failed' AND started_at IS NOT NULL AND finished_at IS NOT NULL "
            "AND worker_id IS NOT NULL AND result IS NULL AND error_code IS NOT NULL "
            "AND downstream_elapsed_ms IS NOT NULL)",
            name="supportlab_tasks_execution_fields",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    request_id: Mapped[str] = mapped_column(String(36))
    input_hash: Mapped[str] = mapped_column(String(64))
    input_text: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(20), default="accepted", server_default="accepted")
    publication_state: Mapped[str] = mapped_column(
        String(20), default="pending", server_default="pending",
    )
    accepted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.clock_timestamp(),
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    worker_id: Mapped[str | None] = mapped_column(String(200))
    result: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    error_code: Mapped[str | None] = mapped_column(String(80))
    downstream_elapsed_ms: Mapped[int | None] = mapped_column(BigInteger)


class LabTaskError(RuntimeError):
    def __init__(self, code: str, message: str):
        self.code = code
        self.message = message
        super().__init__(message)


class LabTaskStore:
    def __init__(self, sessions: sessionmaker):
        self.sessions = sessions

    @contextmanager
    def _transaction(self):
        try:
            with self.sessions.begin() as session:
                yield session
        except (SQLAlchemyError, OSError):
            raise LabTaskError("storage_unavailable", "Supportlab task storage is unavailable") from None

    @staticmethod
    def _uuid(value: str, kind: str) -> str:
        try:
            if not isinstance(value, str) or str(UUID(value)) != value:
                raise ValueError
        except (ValueError, AttributeError, TypeError):
            raise LabTaskError(f"invalid_{kind}", "A canonical UUID is required") from None
        return value

    @staticmethod
    def _input(text: str) -> None:
        if not isinstance(text, str) or not 1 <= len(text) <= 2000 or not text.strip() or "\x00" in text:
            raise LabTaskError("invalid_input", "Task text must contain 1 to 2000 valid characters")
        try:
            text.encode("utf-8")
        except UnicodeError:
            raise LabTaskError("invalid_input", "Task text must contain valid Unicode") from None

    @staticmethod
    def _worker(worker_id: str) -> None:
        if not isinstance(worker_id, str) or re.fullmatch(_WORKER_PATTERN, worker_id) is None:
            raise LabTaskError("invalid_worker_id", "A valid worker identity is required")

    @staticmethod
    def _elapsed(elapsed_ms: int) -> None:
        if type(elapsed_ms) is not int or not 0 <= elapsed_ms <= 2**63 - 1:
            raise LabTaskError("invalid_elapsed_ms", "Elapsed time must be a nonnegative integer")

    @staticmethod
    def _view(row: LabTask) -> dict:
        result = {}
        for key in _VIEW_FIELDS:
            value = getattr(row, key)
            result[key] = value.astimezone(UTC).isoformat() if isinstance(value, datetime) else deepcopy(value)
        return result

    @staticmethod
    def _task(session, task_id: str, *, lock: bool = False) -> LabTask:
        statement = select(LabTask).where(LabTask.id == task_id)
        if lock:
            statement = statement.with_for_update()
        row = session.scalar(statement)
        if row is None:
            raise LabTaskError("not_found", "Supportlab task was not found")
        return row

    @classmethod
    def _owned_running(cls, row: LabTask, worker_id: str) -> None:
        cls._worker(worker_id)
        if row.status != "running":
            raise LabTaskError("task_state_conflict", "Task has not started execution")
        if row.worker_id != worker_id:
            raise LabTaskError("worker_conflict", "Task belongs to another worker")

    def admit(self, request_id: str, text: str) -> dict:
        self._uuid(request_id, "request_id")
        self._input(text)
        input_hash = sha256(text.encode("utf-8")).hexdigest()
        with self._transaction() as session:
            session.execute(insert(LabTask).values(
                id=str(uuid4()), request_id=request_id, input_hash=input_hash, input_text=text,
                status="accepted", publication_state="pending",
            ).on_conflict_do_nothing(index_elements=[LabTask.request_id]))
            row = session.scalar(select(LabTask).where(
                LabTask.request_id == request_id,
            ).with_for_update())
            if row is None:
                raise LabTaskError("storage_unavailable", "Supportlab admission could not be verified")
            if row.input_text != text or row.input_hash != input_hash:
                raise LabTaskError("request_conflict", "Request identity belongs to different task text")
            return self._view(row)

    def get(self, task_id: str) -> dict:
        self._uuid(task_id, "task_id")
        with self._transaction() as session:
            return self._view(self._task(session, task_id))

    def mark_publication(self, task_id: str, state: str) -> dict:
        self._uuid(task_id, "task_id")
        if not isinstance(state, str) or state not in {"pending", "published", "unknown"}:
            raise LabTaskError("invalid_publication_state", "Publication state is invalid")
        with self._transaction() as session:
            row = self._task(session, task_id, lock=True)
            if row.publication_state != "published":
                row.publication_state = state
                session.flush()
            return self._view(row)

    def start(self, task_id: str, worker_id: str) -> dict | None:
        self._uuid(task_id, "task_id")
        with self._transaction() as session:
            row = self._task(session, task_id, lock=True)
            if row.status != "accepted":
                return None
            self._worker(worker_id)
            started_at = session.scalar(select(func.clock_timestamp()))
            row.status = "running"
            row.worker_id = worker_id
            row.started_at = started_at
            session.flush()
            return self._view(row)

    def succeed(self, task_id: str, worker_id: str, result: dict, elapsed_ms: int) -> bool:
        self._uuid(task_id, "task_id")
        with self._transaction() as session:
            row = self._task(session, task_id, lock=True)
            if row.status in _TERMINAL_STATES:
                return False
            self._owned_running(row, worker_id)
            self._elapsed(elapsed_ms)
            expected = {
                "task_id": row.id, "processed_text": row.input_text.upper(),
                "input_sha256": row.input_hash,
            }
            if not isinstance(result, dict) or result != expected:
                raise LabTaskError("invalid_result", "Downstream result does not match the task")
            finished_at = session.scalar(select(func.clock_timestamp()))
            row.status = "completed"
            row.result = deepcopy(expected)
            row.downstream_elapsed_ms = elapsed_ms
            row.finished_at = finished_at
            session.flush()
            return True

    def fail(self, task_id: str, worker_id: str, error_code: str, elapsed_ms: int) -> bool:
        self._uuid(task_id, "task_id")
        with self._transaction() as session:
            row = self._task(session, task_id, lock=True)
            if row.status in _TERMINAL_STATES:
                return False
            self._owned_running(row, worker_id)
            self._elapsed(elapsed_ms)
            if not isinstance(error_code, str) or error_code not in _FAILURE_CODES:
                raise LabTaskError("invalid_error_code", "A fixed downstream failure code is required")
            finished_at = session.scalar(select(func.clock_timestamp()))
            row.status = "failed"
            row.error_code = error_code
            row.downstream_elapsed_ms = elapsed_ms
            row.finished_at = finished_at
            session.flush()
            return True


def make_lab_sessions(config: Any):
    """Construct independent connections; schema setup is always explicit."""
    try:
        url = make_url(config.database_url)
        timeout = config.db_connect_timeout_seconds
        if url.drivername != "postgresql+psycopg" or url.database != "supportlab" or url.query:
            raise ValueError
        if type(timeout) is not int or not 1 <= timeout <= 10:
            raise ValueError
    except (AttributeError, TypeError, ValueError, SQLAlchemyError):
        raise LabTaskError("invalid_config", "Independent supportlab database configuration is required") from None
    try:
        return sessionmaker(create_engine(
            config.database_url, pool_pre_ping=True, connect_args={"connect_timeout": timeout},
        ), expire_on_commit=False)
    except (SQLAlchemyError, OSError):
        raise LabTaskError("storage_unavailable", "Supportlab task storage is unavailable") from None


def bootstrap_lab_database(config: Any) -> None:
    """Create only LabBase tables without dropping or migrating Agent data."""
    sessions = make_lab_sessions(config)
    engine = sessions.kw["bind"]
    try:
        LabBase.metadata.create_all(engine)
    except (SQLAlchemyError, OSError):
        raise LabTaskError("storage_unavailable", "Supportlab database bootstrap failed") from None
    finally:
        engine.dispose()
