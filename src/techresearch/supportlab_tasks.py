"""Independent publication and execution for persisted supportlab tasks."""

from __future__ import annotations

import hashlib
import re
from math import ceil
from time import monotonic
from typing import TYPE_CHECKING, Any
from uuid import UUID

from celery import Celery
from kombu import Queue

from .supportlab_storage import LabTaskError

if TYPE_CHECKING:
    from .supportlab_config import SupportLabSettings
    from .supportlab_downstream import DownstreamClient
    from .supportlab_logs import LabEventLogger
    from .supportlab_storage import LabTaskStore

TASK_NAME = "supportlab.execute"
DOWNSTREAM_ERRORS = frozenset({
    "downstream_timeout", "downstream_unavailable", "downstream_invalid_response",
})
SAFE_MESSAGES = {
    "invalid_input": "任务输入不合法",
    "worker_identity_missing": "任务缺少真实执行者身份",
    "worker_conflict": "任务执行者不匹配",
    "not_found": "任务不存在",
    "broker_publish_unknown": "消息发送结果尚未确认",
    "result_store_unavailable": "任务结果存储暂不可用",
    "task_execution_failed": "任务执行暂不可用",
}


def _allowed_task_name(name: str) -> bool:
    return name == TASK_NAME or name.startswith("celery.")


class _LabCelery(Celery):
    def _task_from_fun(self, fun, name=None, **options):
        task_name = name or self.gen_task_name(fun.__name__, fun.__module__)
        if not _allowed_task_name(task_name):
            # Celery's shared-task finalizers and broadcasts target every app.
            # Ignore their foreign functions without changing another app or
            # the process-wide callback registry (Celery 5.x registration hook).
            return None
        return super()._task_from_fun(fun, name=task_name, **options)


def _error(code: str) -> LabTaskError:
    return LabTaskError(code, SAFE_MESSAGES[code])


def _task_identity(task_id: str) -> str:
    try:
        if type(task_id) is not str or str(UUID(task_id)) != task_id:
            raise ValueError
    except (TypeError, ValueError, AttributeError):
        raise _error("invalid_input") from None
    return task_id


def _worker_identity(worker_id: str) -> str:
    if type(worker_id) is not str or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9@_.:-]{0,199}", worker_id) is None:
        raise _error("worker_identity_missing") from None
    return worker_id


def _emit(logger: LabEventLogger | None, event: str, **fields: Any) -> None:
    if logger is not None:
        try:
            logger.emit(event, **fields)
        except Exception:
            # Operational logs are best effort; PG remains the task fact source.
            pass


def create_celery_app(config: SupportLabSettings) -> Celery:
    """Construct an isolated app without connecting or loading Agent settings."""
    timeout = config.broker_timeout_seconds
    app = _LabCelery("supportlab", broker=config.broker_url, set_as_current=False, fixups=[])
    app.conf.update(
        broker_connection_timeout=timeout,
        broker_connection_retry=False,
        broker_connection_retry_on_startup=False,
        broker_connection_max_retries=0,
        broker_transport_options={
            "socket_connect_timeout": timeout,
            "socket_timeout": timeout,
            "max_retries": 0,
        },
        task_default_queue=config.queue,
        task_default_exchange=config.queue,
        task_default_routing_key=config.queue,
        task_queues=(Queue(config.queue, routing_key=config.queue),),
        task_routes={TASK_NAME: {"queue": config.queue}},
        task_create_missing_queues=False,
        task_publish_retry=False,
        task_always_eager=False,
        task_store_eager_result=False,
        task_ignore_result=True,
        result_backend=None,
        task_serializer="json",
        accept_content=["json"],
        worker_prefetch_multiplier=1,
        task_acks_late=True,
    )
    app.finalize()
    for name in tuple(app.tasks):
        if not _allowed_task_name(name):
            app.tasks.unregister(name)
    return app


class LabTaskPublisher:
    def __init__(self, app: Celery, config: SupportLabSettings):
        self.app, self.config = app, config

    def publish(self, task_id: str) -> None:
        """Publish once; a failed response may still mean a delivered message."""
        task_id = _task_identity(task_id)
        timeout = self.config.broker_timeout_seconds
        try:
            with self.app.connection_for_write(
                connect_timeout=timeout,
                transport_options={
                    "socket_connect_timeout": timeout,
                    "socket_timeout": timeout,
                    "max_retries": 0,
                },
            ) as connection:
                self.app.send_task(
                    TASK_NAME,
                    args=[task_id],
                    task_id=task_id,
                    queue=self.config.queue,
                    connection=connection,
                    retry=False,
                    retry_policy={"max_retries": 0},
                    ignore_result=True,
                )
        except Exception:
            raise _error("broker_publish_unknown") from None


def execute_lab_task(
    store: LabTaskStore,
    task_id: str,
    worker_id: str,
    downstream: DownstreamClient,
    logger: LabEventLogger | None = None,
) -> dict[str, Any]:
    """Claim before HTTP, then persist exactly one conditional terminal write."""
    task_id, worker_id = _task_identity(task_id), _worker_identity(worker_id)
    fields = {"task_id": task_id, "worker_id": worker_id}
    _emit(logger, "task.received", **fields)
    try:
        row = store.start(task_id, worker_id)
    except Exception as exc:
        code = (
            exc.code
            if isinstance(exc, LabTaskError) and exc.code in {"not_found", "worker_conflict"}
            else "result_store_unavailable"
        )
        _emit(logger, "result.write_error", **fields, error_code=code)
        raise _error(code) from None
    if row is None:
        _emit(logger, "task.skipped", **fields)
        return {"task_id": task_id, "status": "skipped"}
    _emit(logger, "task.started", **fields)
    text = row.get("input_text") if isinstance(row, dict) else None
    if type(text) is not str or not text.strip() or "\x00" in text or len(text) > 2000:
        raise _error("invalid_input") from None
    try:
        input_hash = hashlib.sha256(text.encode("utf-8")).hexdigest()
    except UnicodeEncodeError:
        raise _error("invalid_input") from None
    if row.get("input_hash") != input_hash:
        raise _error("invalid_input") from None

    error_code = None
    _emit(logger, "downstream.request_started", **fields)
    started = monotonic()
    try:
        result = downstream.process(text, task_id=task_id)
    except Exception as exc:
        elapsed_ms = ceil(max(0.0, (monotonic() - started) * 1000))
        if isinstance(exc, LabTaskError) and exc.code in DOWNSTREAM_ERRORS:
            error_code = exc.code
            event = "downstream.request_timeout" if error_code == "downstream_timeout" else "downstream.request_error"
            _emit(logger, event, **fields, duration_ms=elapsed_ms, error_code=error_code)
        else:
            _emit(
                logger, "downstream.request_error", **fields,
                duration_ms=elapsed_ms, error_code="task_execution_failed",
            )
            raise _error("task_execution_failed") from None
    else:
        elapsed_ms = ceil(max(0.0, (monotonic() - started) * 1000))
        _emit(logger, "downstream.request_completed", **fields, duration_ms=elapsed_ms)

    _emit(logger, "result.write_started", **fields)
    try:
        if error_code is None:
            committed = store.succeed(task_id, worker_id, result, elapsed_ms)
        else:
            committed = store.fail(task_id, worker_id, error_code, elapsed_ms)
    except Exception as exc:
        code = (
            "worker_conflict"
            if isinstance(exc, LabTaskError) and exc.code == "worker_conflict"
            else "result_store_unavailable"
        )
        _emit(logger, "result.write_error", **fields, error_code=code)
        # An exception may follow a committed write. Never try a second outcome.
        raise _error(code) from None
    if not committed:
        _emit(logger, "result.write_error", **fields, error_code="worker_conflict")
        raise _error("worker_conflict") from None
    _emit(logger, "result.write_committed", **fields, duration_ms=elapsed_ms)
    if error_code is not None:
        return {"task_id": task_id, "status": "failed", "error_code": error_code}
    return {"task_id": task_id, "status": "completed"}


def register_lab_task(
    app: Celery,
    store: LabTaskStore,
    downstream: DownstreamClient,
    logger: LabEventLogger | None = None,
):
    @app.task(bind=True, name=TASK_NAME, shared=False, lazy=False, ignore_result=True)
    def execute(task, task_id):
        worker_id = _worker_identity(getattr(task.request, "hostname", None))
        return execute_lab_task(store, task_id, worker_id, downstream, logger)

    return execute
