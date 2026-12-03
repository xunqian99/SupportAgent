"""Per case×scheme execution budget shared by retrieval and answer calls."""

from __future__ import annotations

import asyncio
import math
import time
from copy import deepcopy


class ExperimentCaseBudget:
    def __init__(self, *, max_logical_provider_calls=3, timeout_seconds=300.0, clock=None):
        if type(max_logical_provider_calls) is not int or max_logical_provider_calls < 0:
            raise ValueError("budget call limit invalid")
        if (type(timeout_seconds) not in {int, float} or not math.isfinite(timeout_seconds)
                or timeout_seconds <= 0):
            raise ValueError("budget timeout invalid")
        self.max_logical_provider_calls = max_logical_provider_calls
        self.timeout_seconds = float(timeout_seconds)
        self.clock = time.monotonic if clock is None else clock
        self.started_at = self.clock()
        self.logical_provider_calls = 0

    def remaining_seconds(self):
        return max(0.0, min(self.timeout_seconds, self.timeout_seconds - (self.clock() - self.started_at)))

    def check(self):
        if self.remaining_seconds() <= 0:
            raise TimeoutError("case_timeout")

    def statement_timeout_ms(self):
        self.check()
        return max(1, min(45000, math.ceil(self.remaining_seconds() * 1000)))

    def reserve(self, kind):
        if type(kind) is not str or not kind.strip():
            raise ValueError("budget call kind invalid")
        if self.remaining_seconds() <= 0:
            raise ValueError("budget timeout exceeded")
        if self.logical_provider_calls >= self.max_logical_provider_calls:
            raise ValueError("budget logical provider call limit exceeded")
        self.logical_provider_calls += 1
        return self.logical_provider_calls


class BudgetedExperimentProvider:
    """Bound actual awaits and keep only this case's safe provider audit."""

    def __init__(self, raw, budget):
        self.raw, self.budget = raw, budget
        self._calls = []

    @property
    def embedding_profile(self):
        return deepcopy(self.raw.embedding_profile)

    @property
    def config(self):
        return getattr(self.raw, "config", None)

    def structured_format(self, schema):
        formatter = getattr(self.raw, "structured_format", None)
        return formatter(schema) if callable(formatter) else None

    @property
    def calls(self):
        return deepcopy(self._calls)

    def _start(self, kind):
        self.budget.reserve(kind)
        return len(getattr(self.raw, "calls", [])), time.monotonic()

    def _finish(self, kind, start, status):
        offset, started = start
        attempts = []
        for call in getattr(self.raw, "calls", [])[offset:]:
            if type(call) is not dict or call.get("kind") != kind:
                continue
            attempt = {"kind": kind, "usage": normalized_usage(call.get("usage"))}
            reported = call.get("usage")
            attempt["reported_usage"] = {
                key: count for key, count in reported.items()
                if key in {"input_tokens", "prompt_tokens", "output_tokens", "completion_tokens", "total_tokens"}
                and type(count) is int and count >= 0
            } if type(reported) is dict else None
            if type(call.get("model")) is str:
                attempt["model"] = call["model"][:200]
            if call.get("response_valid") is False or call.get("error") or call.get("status") == "failed":
                attempt["status"] = "failed"
            else:
                attempt["status"] = "completed" if status == "completed" else status
            attempts.append(attempt)
        usage = sum_usage([item["usage"] for item in attempts]) if attempts else None
        self._calls.append({"kind": kind, "status": status, "usage": usage,
                            "attempts": attempts, "seconds": time.monotonic() - started})

    async def _invoke(self, kind, function, *args):
        start = self._start(kind)
        status = "failed"
        try:
            async with asyncio.timeout(self.budget.remaining_seconds()):
                result = await function(*args)
            status = "completed"
            return result
        except TimeoutError:
            status = "timed_out"
            raise
        except asyncio.CancelledError:
            status = "cancelled"
            raise
        finally:
            self._finish(kind, start, status)

    async def embed(self, texts):
        return await self._invoke("embedding", self.raw.embed, texts)

    async def rerank(self, query, documents):
        return await self._invoke("rerank", self.raw.rerank, query, documents)

    async def stream_text(self, system, prompt):
        start = self._start("chat_stream")
        status, stream = "failed", None
        try:
            async with asyncio.timeout(self.budget.remaining_seconds()):
                stream = self.raw.stream_text(system, prompt)
                try:
                    async for part in stream:
                        yield part
                finally:
                    if stream is not None:
                        await stream.aclose()
            status = "completed"
        except TimeoutError:
            status = "timed_out"
            raise
        except (asyncio.CancelledError, GeneratorExit):
            status = "cancelled"
            raise
        finally:
            self._finish("chat_stream", start, status)

    def summary(self):
        usage = sum_usage([call["usage"] for call in self._calls]) if self._calls else None
        return {"calls": self.calls, "usage": usage, "usage_known": usage is not None,
                "logical_provider_calls": self.budget.logical_provider_calls}


def normalized_usage(value):
    """Normalize aliases; missing, inconsistent or invalid billing stays unknown."""
    if type(value) is not dict:
        return None
    aliases = ("input_tokens", "prompt_tokens", "output_tokens", "completion_tokens", "total_tokens")
    if any(type(value[key]) is not int or value[key] < 0 for key in aliases if key in value):
        return None
    if any(left in value and right in value and value[left] != value[right]
           for left, right in (("input_tokens", "prompt_tokens"), ("output_tokens", "completion_tokens"))):
        return None
    incoming = value.get("input_tokens", value.get("prompt_tokens"))
    outgoing = value.get("output_tokens", value.get("completion_tokens"))
    total = value.get("total_tokens")
    if incoming is not None and outgoing is None and total is not None:
        outgoing = total - incoming
    if incoming is None and outgoing is not None and total is not None:
        incoming = total - outgoing
    if total is None and incoming is not None and outgoing is not None:
        total = incoming + outgoing
    if any(item is None or item < 0 for item in (incoming, outgoing, total)):
        return None
    if incoming + outgoing != total:
        return None
    return {"input_tokens": incoming, "output_tokens": outgoing, "total_tokens": total}


def sum_usage(usages):
    if not usages or any(item is None for item in usages):
        return None
    return {key: sum(item[key] for item in usages) for key in ("input_tokens", "output_tokens", "total_tokens")}
