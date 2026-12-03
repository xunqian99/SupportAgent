"""Fixed HTTP processing dependency for real task execution."""

import asyncio
import hashlib
import json
import math
import os
from uuid import UUID

import httpx
from fastapi import FastAPI, HTTPException

from .supportlab_contracts import WorkInput
from .supportlab_delay import DelayConfigError, DelayFile
from .supportlab_storage import LabTaskError


def create_downstream_app(*, delay_seconds=0, logger=None, delay_directory=None, instance_id=None):
    if type(delay_seconds) not in {int, float} or not math.isfinite(delay_seconds) or not 0 <= delay_seconds <= 30:
        raise ValueError("下游延迟必须为0至30秒的有限数")
    directory = delay_directory if delay_directory is not None else os.getenv("SUPPORTLAB_DELAY_DIR")
    runtime = None
    if directory is not None:
        if not directory or delay_seconds != 0:
            raise ValueError("动态下游配置必须完整且不能混用静态延迟")
        selected_instance = instance_id if instance_id is not None else os.getenv("SUPPORTLAB_INSTANCE_ID")
        runtime = DelayFile(directory, selected_instance)
    if logger is None:
        from .supportlab_logs import LabEventLogger

        logger = LabEventLogger(os.getenv("SUPPORTLAB_LOG_DIR", "data/supportlab/logs"), "downstream")
    app = FastAPI(title="Supportlab downstream")

    async def wait_for_dependency():
        try:
            seconds = runtime.read() / 1000 if runtime is not None else delay_seconds
        except DelayConfigError:
            raise HTTPException(status_code=503, detail={
                "code": "dependency_configuration_unavailable", "message": "下游配置当前不可用",
            }) from None
        if seconds:
            await asyncio.sleep(seconds)

    def log(event, task_id):
        if logger is not None:
            try:
                logger.emit(event, task_id=task_id)
            except Exception:
                pass

    @app.get("/health")
    def health():
        return {"status": "alive", "service": "supportlab-downstream"}

    @app.post("/work")
    async def work(body: WorkInput):
        task_id = str(body.task_id)
        log("downstream.received", task_id)
        await wait_for_dependency()
        value = {"task_id": task_id, "processed_text": body.text.upper(),
                 "input_sha256": hashlib.sha256(body.text.encode("utf-8")).hexdigest()}
        log("downstream.completed", task_id)
        return value

    @app.get("/probe")
    async def probe():
        await wait_for_dependency()
        return {"status": "ok", "service": "supportlab-downstream"}

    return app


class DownstreamClient:
    def __init__(self, config):
        self.config = config

    def process(self, text, *, task_id):
        try:
            body = WorkInput(text=text, task_id=task_id)
            if str(UUID(task_id)) != task_id:
                raise ValueError
        except (ValueError, TypeError):
            raise LabTaskError("invalid_input", "下游任务输入无效") from None
        try:
            with asyncio.Runner() as runner:
                raw = runner.run(self._request(body.text, task_id))
        except (TimeoutError, httpx.TimeoutException):
            raise LabTaskError("downstream_timeout", "下游请求超时") from None
        except httpx.HTTPError:
            raise LabTaskError("downstream_unavailable", "下游连接当前不可用") from None
        expected = {"task_id": task_id, "processed_text": body.text.upper(),
                    "input_sha256": hashlib.sha256(body.text.encode("utf-8")).hexdigest()}
        try:
            value = json.loads(raw)
        except (ValueError, UnicodeError, RecursionError):
            raise LabTaskError("downstream_invalid_response", "下游响应不符合本次任务契约") from None
        if value != expected:
            raise LabTaskError("downstream_invalid_response", "下游响应不符合本次任务契约")
        return value

    async def _request(self, text, task_id):
        async with asyncio.timeout(self.config.downstream_timeout_seconds):
            async with httpx.AsyncClient(timeout=self.config.downstream_timeout_seconds, trust_env=False, follow_redirects=False) as client:
                async with client.stream("POST", self.config.downstream_url, json={"task_id": task_id, "text": text}) as response:
                    if response.status_code != 200:
                        raise LabTaskError("downstream_unavailable", "下游服务当前不可用")
                    raw = bytearray()
                    async for part in response.aiter_bytes():
                        raw.extend(part)
                        if len(raw) > 65536:
                            raise LabTaskError("downstream_invalid_response", "下游响应不符合本次任务契约")
                    return raw
