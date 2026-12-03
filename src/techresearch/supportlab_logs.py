"""Small structured operational events for the isolated lab."""

import json
import math
import os
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

EVENTS = {
    "task.accepted", "broker.publish_confirmed", "broker.publish_error", "task.received", "task.started", "task.skipped",
    "downstream.request_started", "downstream.request_completed", "downstream.request_timeout", "downstream.request_error",
    "downstream.received", "downstream.completed", "result.write_started", "result.write_committed", "result.write_error",
    "probe.redis_read_timeout", "probe.redis_connect_timeout",
}
ERROR_CODES = {
    "downstream_timeout", "downstream_unavailable", "downstream_invalid_response", "result_store_unavailable",
    "broker_publish_unknown", "admission_store_unavailable", "publication_store_unavailable", "storage_unavailable",
    "worker_identity_missing", "invalid_input", "task_execution_failed", "not_found", "worker_conflict",
    "redis_read_timeout", "redis_connect_timeout",
}


class LabEventLogger:
    def __init__(self, log_dir, service):
        if service not in {"api", "worker", "downstream"}:
            raise ValueError("日志服务必须为登记名称")
        self.log_dir, self.service = Path(log_dir), service

    def emit(self, event, **fields):
        if event not in EVENTS or set(fields) - {"task_id", "worker_id", "duration_ms", "error_code"}:
            raise ValueError("日志只允许固定事件及公开定位字段")
        if "task_id" in fields:
            value = fields["task_id"]
            try:
                valid = isinstance(value, str) and str(UUID(value)) == value
            except ValueError:
                valid = False
            if not valid:
                raise ValueError("日志任务ID无效")
        if "worker_id" in fields and (
            not isinstance(fields["worker_id"], str) or not fields["worker_id"].strip()
            or len(fields["worker_id"]) > 200 or any(ord(char) < 32 for char in fields["worker_id"])
        ):
            raise ValueError("日志worker标识无效")
        if "duration_ms" in fields:
            duration = fields["duration_ms"]
            if type(duration) not in {int, float} or not math.isfinite(duration) or not 0 <= duration <= 86400000:
                raise ValueError("日志耗时必须为有限非负数")
        if "error_code" in fields and fields["error_code"] not in ERROR_CODES:
            raise ValueError("日志错误码无效")
        raw = (json.dumps({"observed_at": datetime.now(UTC).isoformat(), "service": self.service,
                           "event": event, **fields}, ensure_ascii=False, allow_nan=False) + "\n").encode("utf-8")
        if len(raw) > 2048:
            raise ValueError("日志事件超过大小限制")
        descriptor = None
        confirmed = False
        try:
            self.log_dir.mkdir(parents=True, exist_ok=True)
            descriptor = os.open(self.log_dir / (self.service + ".jsonl"), os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
            written = os.write(descriptor, raw)
            os.fsync(descriptor)
            confirmed = written == len(raw)
        except OSError:
            confirmed = False
        finally:
            if descriptor is not None:
                try:
                    os.close(descriptor)
                except OSError:
                    confirmed = False
        return confirmed
