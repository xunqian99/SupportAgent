"""Attempt-local counters; never include prompts, raw provider responses or model endpoints."""

from contextvars import ContextVar
from time import monotonic


def _tokens(call):
    usage = call.get("usage")
    if not isinstance(usage, dict):
        return None

    def counter(key):
        value = usage.get(key)
        return value if type(value) is int and value >= 0 else None

    if (total := counter("total_tokens")) is not None:
        return total
    for left, right in (("input_tokens", "output_tokens"), ("prompt_tokens", "completion_tokens")):
        a, b = counter(left), counter(right)
        if a is not None and b is not None:
            return a + b
        if a is not None and call["kind"] in ("embedding", "rerank") and right not in usage:
            return a
    return None


class AttemptMetrics:
    def __init__(self, engine, attempt):
        self.started = monotonic()
        self.attempt = attempt
        records = getattr(getattr(engine, "provider", None), "calls", None)
        self.records = records if isinstance(records, list) else []
        self.start_index = len(self.records)
        self.cache = dict(cache_hits=0, cache_misses=0, cache_errors=0, cache_disabled=0)
        self.strategies = dict(direct=0, rewrite=0, split=0)

    def summary(self):
        tokens = [
            _tokens(call) for call in self.records[self.start_index:]
            if isinstance(call, dict) and call.get("kind") in ("chat", "chat_stream", "rerank", "embedding")
        ]
        return {
            "attempt": self.attempt,
            "elapsed_ms": int((monotonic() - self.started) * 1000),
            "model_calls": len(tokens),
            "reported_tokens": sum(value for value in tokens if value is not None),
            "unknown_usage_calls": tokens.count(None),
            **self.cache,
            "strategies": self.strategies.copy(),
        }


active_metrics: ContextVar[AttemptMetrics | None] = ContextVar("support_attempt_metrics", default=None)


def record_cache(field: str):
    if (metrics := active_metrics.get()) is not None:
        metrics.cache[field] += 1
