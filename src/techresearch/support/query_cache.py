"""Short-lived, per-owner query vectors. No corpus data or answers are cached."""

import asyncio
import hashlib
import json
import logging
import math
import struct
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

from redis.asyncio import Redis
from redis.asyncio.retry import Retry
from redis.backoff import NoBackoff
from redis.exceptions import RedisError

from .run_metrics import record_cache

logger = logging.getLogger(__name__)
# The index has a fixed Vector(1024) schema and uses float32 for distance comparisons.
_VECTOR = struct.Struct("<1024f")


@dataclass(frozen=True)
class QueryVectorCache:
    redis_url: str = field(repr=False)
    endpoint: str = field(repr=False)
    ttl_seconds: int

    def key(self, owner_id: str, query: str, profile: dict) -> str:
        identity = json.dumps(
            [owner_id, self.endpoint, profile, query], sort_keys=True, separators=(",", ":")
        ).encode()
        return "support:query-vector:v1:" + hashlib.sha256(identity).hexdigest()

    def _client(self):
        # API and Celery use different event loops. Never share a pool between them.
        return Redis.from_url(
            self.redis_url, socket_timeout=0.15, socket_connect_timeout=0.15,
            retry=Retry(NoBackoff(), 0), decode_responses=False,
        )

    @staticmethod
    def _decode(key: str, value: bytes | None) -> list[float] | None:
        if not isinstance(value, bytes) or len(value) != _VECTOR.size + 32:
            return None
        payload, checksum = value[:-32], value[-32:]
        if hashlib.sha256(key.encode() + payload).digest() != checksum:
            return None
        vector = _VECTOR.unpack(payload)
        return list(vector) if all(map(math.isfinite, vector)) else None

    async def get_or_create(
        self, key: str, embed: Callable[[], Awaitable[list[float]]],
    ) -> list[float]:
        try:
            async with asyncio.timeout(0.25), self._client() as client:
                value = await client.get(key)
        except (RedisError, OSError, ValueError):
            # A broken cache should cost at most one timeout for this lookup.
            logger.debug("Query cache read failed")
            record_cache("cache_errors")
            return await embed()
        cached = self._decode(key, value)
        if cached is not None:
            record_cache("cache_hits")
            return cached

        # Provider failures must propagate, independently of cache availability.
        record_cache("cache_misses")
        vector = await embed()
        payload = _VECTOR.pack(*vector)
        checksum = hashlib.sha256(key.encode() + payload).digest()
        try:
            async with asyncio.timeout(0.25), self._client() as client:
                await client.set(key, payload + checksum, ex=self.ttl_seconds)
        except (RedisError, OSError, ValueError):
            logger.debug("Query cache write failed")
            record_cache("cache_errors")
        return vector
