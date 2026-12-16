"""Small, explicitly approved FAQ set. A similarity score never grants permission."""

import asyncio
import hashlib
import json
import math
from collections import Counter

from redis.asyncio import Redis
from redis.asyncio.retry import Retry
from redis.backoff import NoBackoff
from redis.exceptions import RedisError

from .citation_format import reference_ids
from .run_metrics import record_cache


def bm25(terms, documents):
    """Score token sequences using BM25 with positive IDF, k1=1.2 and b=0.75."""
    query = set(terms)
    counts = [Counter(row) for row in documents]
    n = len(counts)
    average = sum(row.total() for row in counts) / n if n else 0
    if not average:
        return [0.0] * n
    df = Counter(term for row in counts for term in row if term in query)
    idf = {term: math.log1p((n - freq + 0.5) / (freq + 0.5)) for term, freq in df.items()}
    scores = []
    for row in counts:
        norm = 1.2 * (0.25 + 0.75 * row.total() / average)
        scores.append(sum(idf[t] * freq * 2.2 / (freq + norm) for t, freq in row.items() if t in idf))
    return scores


class ApprovedAnswers:
    def __init__(self, config):
        self.entries = config.support_faq_entries
        self.url = config.redis_url
        self.ttl = config.support_faq_cache_ttl_seconds

    @staticmethod
    def key(owner, chunk, question=None):
        payload = json.dumps([owner, chunk, question], ensure_ascii=False).encode()
        return "support:faq:v1:" + hashlib.sha256(payload).hexdigest()

    def _client(self):
        return Redis.from_url(self.url, socket_timeout=0.15, socket_connect_timeout=0.15,
                              retry=Retry(NoBackoff(), 0), decode_responses=False)

    async def _read(self, keys):
        if self.ttl:
            try:
                async with asyncio.timeout(0.25), self._client() as client:
                    return await client.mget(keys)
            except (RedisError, OSError, ValueError):
                record_cache("cache_errors")
        return None, None

    async def _write(self, keys, answer):
        if self.ttl:
            try:
                async with asyncio.timeout(0.25), self._client() as client:
                    async with client.pipeline(transaction=False) as writes:
                        for key in keys:
                            writes.set(key, answer, ex=self.ttl)
                        await writes.execute()
            except (RedisError, OSError, ValueError):
                record_cache("cache_errors")

    def exact(self, owner, question):
        ids = {row.chunk_id for row in self.entries if row.owner_id == owner and question in row.questions}
        return ids.pop() if len(ids) == 1 else None

    def rank(self, owner, question):
        from .retrieval import tokenize

        rows = [(row.chunk_id, alias) for row in self.entries if row.owner_id == owner for alias in row.questions]
        if not rows:
            return []
        scores = bm25(tokenize(question).split(), [tokenize(alias).split() for _, alias in rows])
        ranked = sorted(zip(scores, rows, strict=True), key=lambda item: -item[0])
        return list(dict.fromkeys(chunk for score, (chunk, _) in ranked if score > 0))[:3]

    async def lookup(self, service, owner, question):
        chunk = self.exact(owner, question)
        if not chunk:
            return {"candidates": self.rank(owner, question)}
        keys = [self.key(owner, chunk, question), self.key(owner, chunk)]
        direct, shared = await self._read(keys)
        if not direct and chunk not in self.rank(owner, question):
            return {}
        hit, cached = service.current_answer(owner, chunk, direct or shared)
        if not hit:
            return {}
        answer = hit["text"]
        if not answer.strip() or len(answer) > 2000 or reference_ids(answer):
            return {}
        if self.ttl:
            record_cache("cache_hits" if cached else "cache_misses")
        if not (cached and direct):
            await self._write(keys, answer)
        strategy = ("faq_exact" if direct else "faq_cached") if cached else "faq_bm25"
        return {"strategy": strategy, "hit": hit}
