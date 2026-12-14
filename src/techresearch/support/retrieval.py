"""SupportAgent embedding, indexing and evidence-preserving retrieval."""

import json
import math
import re
import struct
from collections.abc import Sequence
from numbers import Real

import jieba
from sqlalchemy import String, Text, column, func, select, tuple_, update, values
from sqlalchemy.orm import load_only

from ..storage import SupportChunk, SupportSource, SupportSourceVersion
from .query_cache import QueryVectorCache
from .run_metrics import record_cache

jieba.setLogLevel("ERROR")


class EmbeddingError(ValueError):
    """An embedding response cannot be published to the index."""


class RetrievalError(ValueError):
    """A retrieval request or result is invalid."""


def tokenize(value: str) -> str:
    """Keep Chinese words while preserving identifiers and error codes."""
    return " ".join(word for word in jieba.cut_for_search(value.lower()) if re.search(r"\w", word))


def validate_embedding_profile(profile: dict) -> dict:
    """Detach a declared profile without coercing its model or dimensions."""
    if (
        type(profile) is not dict
        or type(profile.get("model")) is not str
        or not profile["model"].strip()
        or profile["model"] != profile["model"].strip()
        or type(profile.get("profile_version")) is not str
        or not profile["profile_version"].strip()
        or profile["profile_version"] != profile["profile_version"].strip()
        or type(profile.get("dimensions")) is not int
        or profile["dimensions"] != 1024
    ):
        raise RetrievalError("embedding profile 的模型、维度或版本无效")
    try:
        encoded = json.dumps(profile, ensure_ascii=False, allow_nan=False).encode("utf-8")
        return json.loads(encoded)
    except (TypeError, ValueError, UnicodeError) as exc:
        raise RetrievalError("embedding profile 不是有效JSON") from exc


def input_signature(version, chunks) -> dict:
    """The immutable input subset shared with each v1 corpus snapshot version."""
    signature = {
        "source_version_id": version.id,
        "source_id": version.source_id,
        "raw_hash": version.raw_hash,
        "content_hash": version.content_hash,
        "parser_profile": version.parser_profile,
        "page_count": version.page_count,
        "media_type": version.media_type,
        "chunks": [
            {
                "id": chunk.id,
                "ordinal": chunk.ordinal,
                "kind": chunk.kind,
                "text": chunk.text,
                "embedding_text": chunk.embedding_text,
                "start": chunk.start,
                "end": chunk.end,
                "page": chunk.page,
                "metadata": chunk.metadata_,
                "provenance": chunk.provenance,
            }
            for chunk in chunks
        ],
    }
    try:
        encoded = json.dumps(signature, ensure_ascii=False, allow_nan=False).encode("utf-8")
        return json.loads(encoded)
    except (TypeError, ValueError, UnicodeError) as exc:
        raise RetrievalError("索引输入不是有效JSON") from exc


def _expected_signature(value: dict) -> dict:
    try:
        selected = {key: value[key] for key in (
            "source_version_id", "source_id", "raw_hash", "content_hash", "parser_profile",
            "page_count", "media_type", "chunks",
        )}
        encoded = json.dumps(selected, ensure_ascii=False, allow_nan=False).encode("utf-8")
        return json.loads(encoded)
    except (KeyError, TypeError, ValueError, UnicodeError) as exc:
        raise RetrievalError("预检索引输入签名无效") from exc


def reciprocal_rank_fusion(rankings: Sequence[Sequence[str]], k: int = 60) -> list[tuple[str, float]]:
    if k <= 0:
        raise RetrievalError("RRF k 必须为正数")
    scores: dict[str, float] = {}
    for ranking in rankings:
        for rank, key in enumerate(dict.fromkeys(ranking), 1):
            scores[key] = scores.get(key, 0.0) + 1.0 / (k + rank)
    return sorted(scores.items(), key=lambda item: (-item[1], item[0]))


class SupportRetrievalService:
    """Build one embedding profile and search only indexed, owned versions."""

    profile = {
        "model": "text-embedding-v4",
        "dimensions": 1024,
        "profile_version": "bailian-v1",
    }

    def __init__(
        self, sessions, *, profile: dict | None = None, query_cache: QueryVectorCache | None = None,
    ):
        self.sessions = sessions
        self.profile = validate_embedding_profile(self.profile if profile is None else profile)
        self.query_cache = query_cache

    @classmethod
    def from_config(cls, sessions, config):
        cache = None
        if ttl := getattr(config, "support_query_cache_ttl_seconds", 0):
            cache = QueryVectorCache(config.redis_url, config.model_base_url, ttl)
        return cls(sessions, profile={
            "model": config.embedding_model, "dimensions": config.embedding_dimensions,
            "profile_version": "bailian-v1",
        }, query_cache=cache)

    @staticmethod
    def _validate_provider_profile(provider, profile):
        missing = object()
        declared = getattr(provider, "embedding_profile", missing)
        # Old deterministic fixtures remain injectable. Corpus orchestration
        # additionally requires a declaration before reaching this method.
        if declared is not missing and validate_embedding_profile(declared) != profile:
            raise RetrievalError("provider embedding profile 与索引配置不一致")

    @staticmethod
    def _validate_vectors(vectors, expected: int, dimensions: int) -> list[list[float]]:
        try:
            received = list(vectors)
        except (TypeError, ValueError) as exc:
            raise EmbeddingError("Embedding 响应格式不符") from exc
        if len(received) != expected:
            raise EmbeddingError("Embedding 响应数量不符")
        checked = []
        for vector in received:
            try:
                values = list(vector)
            except (TypeError, ValueError) as exc:
                raise EmbeddingError("Embedding 响应格式不符") from exc
            if len(values) != dimensions:
                raise EmbeddingError("Embedding 响应维度或数值不符")
            try:
                if any(isinstance(value, bool) or not isinstance(value, Real) for value in values):
                    raise ValueError("non-numeric vector element")
                numbers = [float(value) for value in values]
                # PostgreSQL pgvector stores float32. Reject overflow before
                # publication instead of relying on a partly executed UPDATE.
                for value in numbers:
                    if not math.isfinite(value) or not math.isfinite(struct.unpack("<f", struct.pack("<f", value))[0]):
                        raise ValueError("non-finite vector element")
            except (TypeError, ValueError, OverflowError, struct.error) as exc:
                raise EmbeddingError("Embedding 响应格式不符") from exc
            checked.append(numbers)
        return checked

    def _owned_version(self, session, owner_id: str, version_id: str):
        return session.scalar(
            select(SupportSourceVersion)
            .join(SupportSource, SupportSourceVersion.source_id == SupportSource.id)
            .where(
                SupportSourceVersion.id == version_id,
                SupportSource.owner_id == owner_id,
                SupportSource.deleted_at.is_(None),
            )
        )

    @staticmethod
    def _validate_inputs(version, chunks):
        if version.status != "ready":
            raise RetrievalError("资料版本尚未完成解析")
        if not chunks:
            raise EmbeddingError("没有可向量化的资料块")
        if [chunk.ordinal for chunk in chunks] != list(range(len(chunks))):
            raise RetrievalError("资料片段顺序不完整")
        if any(
            type(chunk.text) is not str or not chunk.text
            or type(chunk.embedding_text) is not str or not chunk.embedding_text.strip()
            or not chunk.embedding_text.endswith(chunk.text)
            for chunk in chunks
        ):
            raise RetrievalError("资料片段缺少有效向量化文本")

    def _complete_index(self, session, version, chunks, profile):
        if (
            version.index_status != "ready"
            or version.embedding_profile != profile
            or version.indexed_chunk_count != len(chunks)
        ):
            return False
        try:
            self._validate_vectors([chunk.embedding for chunk in chunks], len(chunks), profile["dimensions"])
        except EmbeddingError:
            return False
        # Compare persisted tsvectors with PostgreSQL's actual normalization,
        # including empty vectors, in one query per version rather than one
        # round trip per chunk. A non-NULL stale lexical index is not complete.
        expected = values(
            column("chunk_id", String), column("tokenized", Text), name="expected_lexical",
        ).data([(chunk.id, tokenize(chunk.text)) for chunk in chunks])
        incorrect = session.scalar(
            select(func.count())
            .select_from(SupportChunk.__table__.join(expected, SupportChunk.id == expected.c.chunk_id))
            .where(
                SupportChunk.version_id == version.id,
                SupportChunk.terms.is_distinct_from(func.to_tsvector("simple", expected.c.tokenized)),
            )
        )
        return incorrect == 0

    @staticmethod
    def _index_result(version_id, chunks, profile, *, reused=False):
        return {
            "version_id": version_id,
            "status": "reused" if reused else "ready",
            "indexed_chunk_count": len(chunks),
            "embedding_profile": profile,
        }

    async def index_version(
        self, owner_id: str, version_id: str, provider, *, expected_input_signature: dict | None = None,
    ) -> dict:
        profile = validate_embedding_profile(self.profile)
        self._validate_provider_profile(provider, profile)
        expected_input = None if expected_input_signature is None else _expected_signature(expected_input_signature)
        with self.sessions() as session:
            session.connection(execution_options={"isolation_level": "REPEATABLE READ"})
            version = self._owned_version(session, owner_id, version_id)
            if version is None:
                raise RetrievalError("资料版本不存在")
            chunks = list(
                session.scalars(
                    select(SupportChunk)
                    .where(SupportChunk.version_id == version_id)
                    .order_by(SupportChunk.ordinal)
                )
            )
            self._validate_inputs(version, chunks)
            signature = input_signature(version, chunks)
            if expected_input is not None and signature != expected_input:
                raise RetrievalError("索引输入发生变化")
            if self._complete_index(session, version, chunks, profile):
                return self._index_result(version_id, chunks, profile, reused=True)
            texts = [chunk.embedding_text for chunk in chunks]
            source_id = version.source_id
        vectors = self._validate_vectors(
            await provider.embed(texts), len(chunks), profile["dimensions"]
        )
        self._validate_provider_profile(provider, profile)
        with self.sessions.begin() as session:
            source = session.scalar(
                select(SupportSource).where(
                    SupportSource.id == source_id,
                    SupportSource.owner_id == owner_id,
                    SupportSource.deleted_at.is_(None),
                ).with_for_update()
            )
            if source is None:
                raise RetrievalError("资料版本不存在")
            version = session.scalar(
                select(SupportSourceVersion).where(
                    SupportSourceVersion.id == version_id,
                    SupportSourceVersion.source_id == source.id,
                ).with_for_update()
            )
            if version is None:
                raise RetrievalError("资料版本不存在")
            current_chunks = list(session.scalars(
                select(SupportChunk).where(SupportChunk.version_id == version_id)
                .order_by(SupportChunk.ordinal).with_for_update()
            ))
            self._validate_inputs(version, current_chunks)
            if input_signature(version, current_chunks) != signature:
                raise RetrievalError("索引输入发生变化")
            if self._complete_index(session, version, current_chunks, profile):
                return self._index_result(version_id, current_chunks, profile, reused=True)
            for chunk, vector in zip(current_chunks, vectors, strict=True):
                result = session.execute(
                    update(SupportChunk)
                    .where(SupportChunk.id == chunk.id, SupportChunk.version_id == version_id)
                    .values(
                        embedding=vector,
                        terms=func.to_tsvector("simple", tokenize(chunk.text)),
                    )
                )
                if result.rowcount != 1:
                    raise RetrievalError("索引片段发布失败")
            version.index_status = "ready"
            version.embedding_profile = profile
            version.indexed_chunk_count = len(chunks)
        return self._index_result(version_id, chunks, profile)

    @staticmethod
    def _base_query(
        owner_id: str, version_ids: list[str] | None, *, keyword_only: bool = False,
        profile: dict | None = None,
    ):
        index_status = (
            SupportSourceVersion.index_status.in_(["ready", "keyword_ready"])
            if keyword_only
            else SupportSourceVersion.index_status == "ready"
        )
        query = (
            select(SupportChunk, SupportSourceVersion, SupportSource)
            .options(
                load_only(
                    SupportChunk.id, SupportChunk.text, SupportChunk.start, SupportChunk.end,
                    SupportChunk.page, SupportChunk.provenance, raiseload=True,
                ),
                load_only(SupportSourceVersion.id, raiseload=True),
                load_only(SupportSource.id, SupportSource.title, SupportSource.uri, raiseload=True),
            )
            .join(SupportSourceVersion, SupportChunk.version_id == SupportSourceVersion.id)
            .join(SupportSource, SupportSourceVersion.source_id == SupportSource.id)
            .where(
                SupportSource.owner_id == owner_id,
                SupportSource.deleted_at.is_(None),
                SupportSourceVersion.status == "ready",
                index_status,
            )
        )
        if version_ids is None:
            query = query.where(SupportSource.current_version_id == SupportSourceVersion.id)
        else:
            query = query.where(SupportSourceVersion.id.in_(version_ids))
        if profile is not None:
            query = query.where(SupportSourceVersion.embedding_profile == profile)
        return query

    @staticmethod
    def _hit(row, *, score: float | None = None) -> dict:
        chunk, version, source = row
        return {
            "chunk_id": chunk.id,
            "source_version_id": version.id,
            "source_id": source.id,
            "title": source.title,
            "uri": source.uri,
            "text": chunk.text,
            "page": chunk.page,
            "start": chunk.start,
            "end": chunk.end,
            "provenance": chunk.provenance,
            "retrieval_score": score,
            "citation": {
                "source_version_id": version.id,
                "artifact_id": None,
                "chunk_id": chunk.id,
                "quote": chunk.text,
                "start": chunk.start,
                "end": chunk.end,
                "page": chunk.page,
                "provenance": chunk.provenance,
            },
        }

    async def titles(self, owner_id):
        """Use the same owner, version and index filters as vector search."""
        from .source_queries import public_titles

        statement = (
            self._base_query(owner_id, None, profile=validate_embedding_profile(self.profile))
            .where(SupportChunk.embedding.is_not(None))
            .with_only_columns(SupportSource.title)
            .distinct().order_by(SupportSource.title).limit(96)
        )
        with self.sessions() as session:
            return public_titles(session.scalars(statement))

    async def neighbors(self, owner_id, seeds, *, limit):
        """Read adjacent chunks of verified current documents without embedding again."""
        if type(limit) is not int or not 1 <= limit <= 8 or len(seeds) > 16:
            raise RetrievalError("相邻片段读取超出目录限制")
        if not seeds:
            return []
        profile = validate_embedding_profile(self.profile)
        base = self._base_query(owner_id, None, profile=profile).where(
            SupportChunk.embedding.is_not(None)
        )
        with self.sessions() as session:
            session.connection(execution_options={"isolation_level": "REPEATABLE READ"})
            indices = session.execute(
                base.where(tuple_(SupportChunk.version_id, SupportChunk.id).in_(seeds))
                .with_only_columns(SupportChunk.version_id, SupportChunk.id, SupportChunk.ordinal)
            ).all()
            positions = {(v, k): n for v, k, n in indices}
            targets = neighbor_positions(seeds, positions)
            if not targets:
                return []
            rows = session.execute(
                base.add_columns(SupportChunk.ordinal)
                .where(tuple_(SupportChunk.version_id, SupportChunk.ordinal).in_(targets))
            ).all()
            by_position = {(version.id, n): (chunk, version, source)
                           for chunk, version, source, n in rows}
            return [self._hit(by_position[p]) for p in targets if p in by_position][:limit]

    async def _query_vector(self, owner_id, query, provider, profile):
        self._validate_provider_profile(provider, profile)

        async def embed():
            vectors = await provider.embed([query])
            self._validate_provider_profile(provider, profile)
            return self._validate_vectors(vectors, 1, profile["dimensions"])[0]

        cache = self.query_cache
        if cache is None:
            record_cache("cache_disabled")
            return await embed()
        vector = await cache.get_or_create(cache.key(owner_id, query, profile), embed)
        self._validate_provider_profile(provider, profile)
        return vector

    async def search(
        self,
        owner_id: str,
        query: str,
        provider,
        *,
        scheme: str = "hybrid",
        version_ids: list[str] | None = None,
        limit: int = 8,
        include_titles: bool = False,
    ) -> list[dict]:
        if not query.strip():
            raise RetrievalError("检索问题不能为空")
        if scheme not in {"vector", "keyword", "hybrid", "hybrid_rerank"}:
            raise RetrievalError("未知检索方案")
        if limit < 1 or limit > 100:
            raise RetrievalError("检索数量超出范围")
        query_vector = None
        profile = validate_embedding_profile(self.profile)
        if scheme != "keyword":
            if provider is None:
                raise RetrievalError("向量检索需要真实 embedding 配置")
            query_vector = await self._query_vector(owner_id, query, provider, profile)

        with self.sessions() as session:
            # Both rankings (including lexical fallback) must see one corpus version.
            session.connection(execution_options={"isolation_level": "REPEATABLE READ"})
            hits = self._candidates_in_session(
                session, owner_id, query, scheme=scheme, version_ids=version_ids,
                profile=profile, query_vector=query_vector,
            )
        if scheme == "hybrid_rerank" and hits:
            hits = await self._rerank_hits(hits, query, provider, include_titles=include_titles)
        return hits[:limit]

    def _candidates_in_session(
        self, session, owner_id, query, *, scheme, version_ids, profile, query_vector,
    ):
        all_hits: dict[str, dict] = {}
        rankings: list[list[str]] = []
        base = self._base_query(
            owner_id, version_ids, keyword_only=scheme == "keyword",
            profile=None if scheme == "keyword" else profile,
        )
        if scheme in {"keyword", "hybrid", "hybrid_rerank"}:
            def keyword_rows(expression):
                tsquery = func.websearch_to_tsquery("simple", expression)
                return session.execute(
                    base.where(SupportChunk.terms.op("@@")(tsquery))
                    .order_by(func.ts_rank_cd(SupportChunk.terms, tsquery).desc(), SupportChunk.id)
                    .limit(20)
                ).all()

            tokenized = tokenize(query)
            rows = keyword_rows(tokenized)
            # strict_then_any_token_v1: preserve every nonempty strict result.
            # The fallback reuses exactly the same scope and parameterized SQL.
            terms = list(dict.fromkeys(tokenized.split()))
            if not rows and len(terms) > 1:
                quoted = ['"' + term.replace("\\", "\\\\").replace('"', '\\"') + '"' for term in terms]
                rows = keyword_rows(" OR ".join(quoted))
            all_hits.update((row[0].id, self._hit(row)) for row in rows)
            rankings.append([row[0].id for row in rows])
        if scheme in {"vector", "hybrid", "hybrid_rerank"}:
            rows = session.execute(
                base.where(SupportChunk.embedding.is_not(None))
                .order_by(SupportChunk.embedding.cosine_distance(query_vector), SupportChunk.id)
                .limit(20 if scheme != "vector" else 10)
            ).all()
            all_hits.update((row[0].id, self._hit(row)) for row in rows)
            rankings.append([row[0].id for row in rows])
        ranked = reciprocal_rank_fusion(rankings)[:30]
        return [dict(all_hits[key], retrieval_score=score) for key, score in ranked]

    @staticmethod
    async def _rerank_hits(hits, query, provider, *, include_titles=False):
        if provider is None:
            raise RetrievalError("重排序需要真实 reranker 配置")
        documents = [hit["text"] for hit in hits]
        if include_titles:
            from .source_queries import public_title

            for i, hit in enumerate(hits):
                if title := public_title(hit.get("title")):
                    documents[i] = f"[{title}]\n{documents[i]}"
        reranked = provider.rerank(query, documents)
        if hasattr(reranked, "__await__"):
            reranked = await reranked
        if any(index < 0 or index >= len(hits) for index, _ in reranked):
            raise RetrievalError("重排序返回了无效位置")
        return [dict(hits[index], rerank_score=float(score)) for index, score in reranked]


def neighbor_positions(seeds, positions):
    """Prefer continuations, then prior definitions. Never bridge two versions."""
    seen = {(v, n) for (v, _), n in positions.items()}
    targets = []
    for key in seeds:
        if key not in positions:
            continue
        for offset in (1, -1):
            pos = (key[0], positions[key] + offset)
            if pos[1] >= 0 and pos not in seen:
                seen.add(pos)
                targets.append(pos)
    return targets
