"""Task admission API, separate from read-only diagnostic MCP."""

from contextlib import asynccontextmanager
from uuid import UUID

from fastapi import FastAPI, HTTPException

from .supportlab_contracts import TaskInput
from .supportlab_storage import LabTaskError


class LabTaskService:
    def __init__(self, store, publisher, logger=None):
        self.store, self.publisher, self.logger = store, publisher, logger

    def submit(self, request_id, text):
        try:
            row = self.store.admit(request_id, text)
        except LabTaskError:
            raise
        except Exception:
            raise LabTaskError("admission_store_unavailable", "暂时无法保存任务，请用原request_id重试") from None
        if row["publication_state"] == "published" or row["status"] in {"running", "completed", "failed"}:
            return row
        task_id = row["id"]
        self._log("task.accepted", task_id=task_id)
        try:
            self.publisher.publish(task_id)
        except Exception:
            self._log("broker.publish_error", task_id=task_id, error_code="broker_publish_unknown")
            try:
                self.store.mark_publication(task_id, "unknown")
            except Exception:
                pass
            raise LabTaskError("broker_publish_unknown", "投递结果未确认，请用原request_id重试") from None
        self._log("broker.publish_confirmed", task_id=task_id)
        try:
            return self.store.mark_publication(task_id, "published")
        except Exception:
            raise LabTaskError("publication_store_unavailable", "投递已确认但保存状态未确认，请用原request_id查询或重试") from None

    def _log(self, event, **fields):
        if self.logger is not None:
            try:
                self.logger.emit(event, **fields)
            except Exception:
                pass


def create_api_app(service=None, *, config=None):
    sessions = celery = None
    if service is None:
        from .supportlab_config import SupportLabSettings
        from .supportlab_logs import LabEventLogger
        from .supportlab_storage import LabTaskStore, make_lab_sessions
        from .supportlab_tasks import LabTaskPublisher, create_celery_app

        config = config or SupportLabSettings()
        sessions = make_lab_sessions(config)
        celery = create_celery_app(config)
        service = LabTaskService(LabTaskStore(sessions), LabTaskPublisher(celery, config), LabEventLogger(config.log_dir, "api"))

    @asynccontextmanager
    async def lifespan(app):
        try:
            yield
        finally:
            if sessions is not None:
                sessions.kw["bind"].dispose()
            if celery is not None:
                celery.close()

    app = FastAPI(title="Supportlab task API", lifespan=lifespan)
    app.state.task_service = service

    def safe_http_error(exc):
        code = exc.code if isinstance(exc, LabTaskError) else "storage_unavailable"
        if code == "request_conflict":
            return HTTPException(409, detail={"error_code": code, "message": "相同request_id对应不同文本"})
        if code == "not_found":
            return HTTPException(404, detail={"error_code": code, "message": "任务不存在"})
        if code.startswith("invalid_"):
            return HTTPException(422, detail={"error_code": code, "message": "任务输入无效"})
        return HTTPException(503, detail={"error_code": code, "message": "任务服务暂时不可用，请保留原request_id查询或重试"})

    @app.get("/health")
    def health():
        return {"status": "alive", "service": "supportlab-api"}

    @app.post("/tasks", status_code=202)
    def submit(body: TaskInput):
        try:
            return service.submit(str(body.request_id), body.text)
        except Exception as exc:
            raise safe_http_error(exc) from None

    @app.get("/tasks/{task_id}")
    def get(task_id: UUID):
        try:
            return service.store.get(str(task_id))
        except Exception as exc:
            raise safe_http_error(exc) from None

    return app
