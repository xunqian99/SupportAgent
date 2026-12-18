"""SupportAgent embedding, indexing and evidence-preserving retrieval."""

import hashlib
import json
import math
import re
import struct
from collections.abc import Sequence
from numbers import Real

from sqlalchemy import String, Text, column, func, or_, select, tuple_, update, values
from sqlalchemy.orm import load_only, undefer

from ..storage import SupportChunk, SupportSource, SupportSourceVersion
from .chunking import PARENT_LIMITS, PARENT_POLICY
from .faq import ApprovedAnswers
from .lexical import (
    asks_for_notation,
    identifier_terms,
    legacy_terms,
    parent_literals,
    passage_literals,
    tokenize,
)
from .query_cache import QueryVectorCache
from .run_metrics import record_cache


class EmbeddingError(ValueError):
    """An embedding response cannot be published to the index."""


class RetrievalError(ValueError):
    """A retrieval request or result is invalid."""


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


KEYWORD_LIMIT = 20
PARENT_POOL = 40
RERANK_LIMIT = 30


def keyword_rows(session, base, tokenized, names, *, limit=KEYWORD_LIMIT, literals=()):
    """Run strict search, falling back to any token within the same visibility scope."""
    def search(expression, *, fallback=False):
        tsquery = func.websearch_to_tsquery("simple", expression)
        relevance = func.ts_rank_cd(SupportChunk.terms, tsquery).desc()
        order = []
        if literals and fallback:
            # Only score visible rows already matched by the indexed query.
            # The simple parser drops punctuation and folds uppercase names.
            order.append(or_(*(func.strpos(SupportChunk.text, term) > 0 for term in literals)).desc())
        if names and fallback:
            # Reserve up to half the pool. A ubiquitous name must not crowd out
            # every other term when the question asks about multiple concepts.
            exact = func.websearch_to_tsquery("simple", " OR ".join(names))
            leaders = (
                base.with_only_columns(SupportChunk.id)
                .where(SupportChunk.terms.op("@@")(exact))
                .order_by(func.ts_rank_cd(SupportChunk.terms, exact).desc(), relevance, SupportChunk.id)
                .limit(KEYWORD_LIMIT // 2).correlate(None)
            )
            order.append(SupportChunk.id.in_(leaders).desc())
        return session.execute(
            base.where(SupportChunk.terms.op("@@")(tsquery))
            .order_by(*order, relevance, SupportChunk.id)
            .limit(limit)
        ).all()

    rows = search(tokenized)
    terms = list(dict.fromkeys(tokenized.split()))
    if not rows and len(terms) > 1:
        quoted = ['"' + term.replace("\\", "\\\\").replace('"', '\\"') + '"' for term in terms]
        rows = search(" OR ".join(quoted), fallback=True)
    return rows


class SupportRetrievalService:
    """Build one embedding profile and search only indexed, owned versions."""

    profile = {
        "model": "text-embedding-v4",
        "dimensions": 1024,
        "profile_version": "bailian-v1",
    }

    def __init__(
        self, sessions, *, profile: dict | None = None, query_cache: QueryVectorCache | None = None,
        faq: ApprovedAnswers | None = None,
    ):
        self.sessions = sessions
        self.profile = validate_embedding_profile(self.profile if profile is None else profile)
        self.query_cache = query_cache
        self.faq = faq

    @classmethod
    def from_config(cls, sessions, config):
        cache = None
        if ttl := getattr(config, "support_query_cache_ttl_seconds", 0):
            cache = QueryVectorCache(config.redis_url, config.model_base_url, ttl)
        return cls(sessions, profile={
            "model": config.embedding_model, "dimensions": config.embedding_dimensions,
            "profile_version": "bailian-v1",
        }, query_cache=cache, faq=ApprovedAnswers(config) if getattr(config, "support_faq_entries", None) else None)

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

    def refresh_terms(self, owner_id: str, version_ids: list[str]) -> int:
        """Rebuild only lexical terms for explicitly owned, published versions."""
        from .review import _version_ids

        ids = _version_ids(version_ids)
        changed = 0
        with self.sessions.begin() as session:
            visible = session.scalars(
                select(SupportSourceVersion.id)
                .join(SupportSource, SupportSource.id == SupportSourceVersion.source_id)
                .where(
                    SupportSource.owner_id == owner_id, SupportSource.deleted_at.is_(None),
                    SupportSourceVersion.id.in_(ids), SupportSourceVersion.status == "ready",
                    SupportSourceVersion.index_status.in_(["keyword_ready", "ready"]),
                )
                .order_by(SupportSource.id, SupportSourceVersion.id).with_for_update()
            ).all()
            if sorted(visible) != ids:
                raise RetrievalError("所选资料版本不存在或不可访问")
            for version_id in ids:
                rows = session.execute(
                    select(SupportChunk.id, SupportChunk.text)
                    .where(SupportChunk.version_id == version_id)
                    .order_by(SupportChunk.ordinal).with_for_update()
                )
                for batch in rows.partitions(500):
                    expected = values(
                        column("chunk_id", String), column("tokenized", Text), name="expected_lexical",
                    ).data([(key, tokenize(text)) for key, text in batch])
                    vector = func.to_tsvector("simple", expected.c.tokenized)
                    changed += session.execute(
                        update(SupportChunk.__table__).where(
                            SupportChunk.version_id == version_id, SupportChunk.id == expected.c.chunk_id,
                            SupportChunk.terms.is_distinct_from(vector),
                        ).values(terms=vector)
                    ).rowcount
        return changed

    def _complete_index(self, session, version, chunks, profile, *, tokenizer=tokenize):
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
        ).data([(chunk.id, tokenizer(chunk.text)) for chunk in chunks])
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
            # Only a complete, recognized legacy index qualifies. Missing or
            # arbitrary stale terms still go through normal index repair.
            lexical_only = self._complete_index(session, version, chunks, profile, tokenizer=legacy_terms)
            texts = [chunk.embedding_text for chunk in chunks]
            source_id = version.source_id
        vectors = None if lexical_only else self._validate_vectors(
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
            if vectors is None:
                if not self._complete_index(session, version, current_chunks, profile, tokenizer=legacy_terms):
                    raise RetrievalError("旧索引在更新词项前发生变化")
                for chunk in current_chunks:
                    chunk.terms = func.to_tsvector("simple", tokenize(chunk.text))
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
        profile: dict | None = None, include_text: bool = True,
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
                    SupportChunk.id, *([SupportChunk.text] if include_text else []), SupportChunk.start, SupportChunk.end,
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
    def _hit(row, *, score: float | None = None, verified_text=None) -> dict:
        chunk, version, source = row
        text = chunk.text if verified_text is None else verified_text
        return {
            "chunk_id": chunk.id,
            "source_version_id": version.id,
            "source_id": source.id,
            "title": source.title,
            "uri": source.uri,
            "text": text,
            "page": chunk.page,
            "start": chunk.start,
            "end": chunk.end,
            "provenance": chunk.provenance,
            "retrieval_score": score,
            "citation": {
                "source_version_id": version.id,
                "artifact_id": None,
                "chunk_id": chunk.id,
                "quote": text,
                "start": chunk.start,
                "end": chunk.end,
                "page": chunk.page,
                "provenance": chunk.provenance,
            },
        }

    def current_answer(self, owner_id, chunk_id, cached=None):
        """A Redis value cannot establish ownership, text, coordinates or currentness."""
        with self.sessions() as session:
            if isinstance(cached, bytes) and 0 < len(cached) <= 8000:
                # On hits read only live metadata and a digest, not the full answer again.
                digest = func.sha256(func.convert_to(SupportChunk.text, "UTF8"))
                base = self._base_query(owner_id, None, keyword_only=True, include_text=False)
                row = session.execute(base.add_columns(digest).where(SupportChunk.id == chunk_id)).first()
                if row is None:
                    return None, False
                if hashlib.sha256(cached).digest() == row[-1]:
                    return self._hit(row[:3], verified_text=cached.decode()), True
            base = self._base_query(owner_id, None, keyword_only=True).where(SupportChunk.id == chunk_id)
            row = session.execute(base).first()
            return self._hit(row) if row else None, False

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

    async def _plan_vectors(self, owner_id, queries, provider, profile):
        if len(queries) == 1:
            return [await self._query_vector(owner_id, queries[0], provider, profile)]
        self._validate_provider_profile(provider, profile)

        async def embed(indices):
            result = await provider.embed([queries[i] for i in indices])
            self._validate_provider_profile(provider, profile)
            return self._validate_vectors(result, len(indices), profile["dimensions"])

        if self.query_cache is None:
            record_cache("cache_disabled")
            return await embed(range(len(queries)))
        keys = [self.query_cache.key(owner_id, query, profile) for query in queries]
        vectors = await self.query_cache.get_batch(keys, embed)
        self._validate_provider_profile(provider, profile)
        return vectors

    def _section_context(self, session, owner_id, profile, candidates):
        """Read both neighbors in the same owner/version snapshot as the ranked pool."""
        if not candidates:
            return {}
        base = self._base_query(owner_id, None, profile=profile).where(
            SupportChunk.embedding.is_not(None), SupportChunk.page.is_(None),
            SupportChunk.kind.in_(("paragraph", "heading", "passage", "list_item", "code")),
        )
        seeds = session.execute(base.with_only_columns(
            SupportChunk.version_id, SupportChunk.id, SupportChunk.ordinal, SupportChunk.metadata_,
        ).where(SupportChunk.id.in_([h["chunk_id"] for h in candidates]))).all()
        positions = {(v, key): (n, PARENT_LIMITS["max_children"] - 1 if meta.get("context_policy") == PARENT_POLICY else 1)
                     for v, key, n, meta in seeds if section_path(meta)}
        if not positions:
            return {}
        targets = {(v, n + offset) for (v, _), (n, radius) in positions.items()
                   for offset in range(-radius, radius + 1) if n + offset >= 0}
        rows = session.execute(base.options(undefer(SupportChunk.ordinal), undefer(SupportChunk.kind),
                                            undefer(SupportChunk.metadata_))
                               .where(tuple_(SupportChunk.version_id, SupportChunk.ordinal).in_(targets)))
        by_position = {(version.id, chunk.ordinal): (chunk, version, source) for chunk, version, source in rows}
        context = {}
        for (v, key), (n, radius) in positions.items():
            for direction in (1, -1):
                previous = by_position[v, n][0]
                for distance in range(1, radius + 1):
                    adjacent = by_position.get((v, n + direction * distance))
                    if not adjacent or not same_section(previous, adjacent[0]):
                        break
                    context.setdefault(key, []).append(self._hit(adjacent))
                    previous = adjacent[0]
        return context

    def _version_notes(self, session, owner_id, profile, query):
        """Look for release notes without a repeated command name in a matching manual."""
        if not re.search(r"哪个版本|哪一版|从何时|版本起|版本开始|which version|since when", query, re.I):
            return []
        names = set(parent_literals(query)) | set(re.findall(r"\b[A-Za-z]\w*(?:[.-]\w+)+\b", query, re.ASCII))
        if not names:
            return []
        base = self._base_query(owner_id, None, profile=profile)
        # Match complete command names within the active snapshot. A wildcard
        # or a partial name must not let another command reserve a result slot.
        terms = [SupportSource.title.op("~*")(r"(^|[^A-Za-z0-9_.-])" + re.escape(name)
                                               + r"($|[^A-Za-z0-9_.-])")
                 for name in sorted(names)[:8] if re.fullmatch(r"[A-Za-z][\w.-]*", name, re.ASCII)]
        if not terms:
            return []
        # PostgreSQL's dot also spans paragraphs. A standalone "Available
        # since" heading must not absorb an unrelated release in the next row.
        notes = r"(Starting with|Changed in|New in|Added in|Since|从|自)[^\r\n]{0,36}[0-9]+\.[0-9]+"
        rows = session.execute(base.where(
            or_(*terms), SupportChunk.embedding.is_not(None),
            SupportChunk.text.op("~*")(notes),
        ).order_by(SupportChunk.ordinal.desc(), SupportChunk.id).limit(4))
        return [self._hit(row) for row in rows]

    async def search_plan(self, owner_id, query, provider, *, scheme, limit, plan, context_counter=None):
        """Batch once, retrieve in one corpus snapshot and rerank against the user's knowledge request."""
        from .agent import MAX_RETRIEVAL_DOCUMENTS
        from .parent_context import POLICY, select_parent_evidence

        queries = [query, *plan["queries"]]
        ranked = plan.get("ranked_limit")
        adaptive = plan.get("context_policy") == POLICY
        valid = (1 <= limit <= 3 if ranked is None else
                 type(ranked) is int and ranked in (3, 5, 6)
                 and limit == (MAX_RETRIEVAL_DOCUMENTS if adaptive else ranked + 2))
        if adaptive and (ranked is None or context_counter is None):
            raise RetrievalError("动态上下文需要直接命中上限和计数器")
        if (scheme not in {"hybrid", "hybrid_rerank"} or not valid
                or len(queries) > 4 or any(not q.strip() for q in queries)):
            raise RetrievalError("文档检索计划超出范围")
        profile = validate_embedding_profile(self.profile)
        vectors = await self._plan_vectors(owner_id, queries, provider, profile)
        with self.sessions() as session:
            session.connection(execution_options={"isolation_level": "REPEATABLE READ"})
            batches = [
                self._candidates_in_session(
                    session, owner_id, text, scheme=scheme, version_ids=None,
                    profile=profile, query_vector=vector, adaptive=adaptive,
                )
                for text, vector in zip(queries, vectors, strict=True)
            ]
            if ids := plan.get("faq_candidates"):
                base = self._base_query(owner_id, None, profile=profile)
                rows = session.execute(base.where(SupportChunk.id.in_(ids), SupportChunk.embedding.is_not(None)))
                by_id = {row[0].id: self._hit(row) for row in rows}
                batches.append([by_id[key] for key in ids if key in by_id])
            literals = parent_literals(query)[:6] if adaptive else []
            if adaptive:
                # An @ expression may have been removed by the privacy filter.
                # Recover notation from the visible original-query pool only.
                hints = [h["text"] for h in batches[0][:12]] if asks_for_notation(query) else queries[1:]
                literals.extend(term for hint in hints for term in parent_literals(hint)
                                if term.startswith("@{") and term not in literals)
            notes = self._version_notes(session, owner_id, profile, query) if adaptive else []
            if notes:
                batches.append(notes)
            candidates, leaders = merge_candidates(
                batches, preferred_names=identifier_terms(query), literals=literals[:8],
                version_notes={hit["chunk_id"] for hit in notes},
            )
            if ranked is not None:
                context = self._section_context(session, owner_id, profile, candidates)
        if scheme == "hybrid_rerank" and candidates:
            from .parent_site import document_query

            focus = document_query(query) if adaptive and plan.get("site_need") else query
            candidates = await self._rerank_hits(candidates, focus, provider, include_titles=True)
        if adaptive:
            groups = leaders[1:len(queries)] if plan["strategy"] == "subquestions" else []
            if plan.get("site_need") and len(plan["queries"]) == 1 and len(leaders) > 1:
                # Reserve the strongest knowledge-only retrieval result within the usual direct limit.
                groups = [leaders[1][:1]]
            if notes:
                groups.append(leaders[-1])
            groups.extend(_literal_groups(candidates, literals[:8])[:2])
            return select_parent_evidence(candidates, ranked, context, groups, context_counter, slots=limit)
        if ranked is not None:
            return ranked_evidence(candidates, ranked, context)
        groups = leaders[1:len(queries)] if plan["strategy"] == "subquestions" else []
        return select_evidence(candidates, groups, limit)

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
        self, session, owner_id, query, *, scheme, version_ids, profile, query_vector, adaptive=False,
    ):
        all_hits: dict[str, dict] = {}
        rankings: list[list[str]] = []
        base = self._base_query(
            owner_id, version_ids, keyword_only=scheme == "keyword",
            profile=None if scheme == "keyword" else profile,
        )
        pool = PARENT_POOL if adaptive else KEYWORD_LIMIT
        if scheme in {"keyword", "hybrid", "hybrid_rerank"}:
            rows = keyword_rows(session, base, tokenize(query), identifier_terms(query),
                                limit=pool, literals=parent_literals(query)[:6] if adaptive else ())
            all_hits.update((row[0].id, self._hit(row)) for row in rows)
            rankings.append([row[0].id for row in rows])
        if scheme in {"vector", "hybrid", "hybrid_rerank"}:
            rows = session.execute(
                base.where(SupportChunk.embedding.is_not(None))
                .order_by(SupportChunk.embedding.cosine_distance(query_vector), SupportChunk.id)
                .limit(pool if scheme != "vector" else 10)
            ).all()
            all_hits.update((row[0].id, self._hit(row)) for row in rows)
            rankings.append([row[0].id for row in rows])
        ranked = reciprocal_rank_fusion(rankings)
        if not adaptive:
            ranked = ranked[:RERANK_LIMIT]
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


def section_path(metadata):
    if not isinstance(metadata, dict) or metadata.get("method") != "native":
        return None
    path = metadata.get("heading_path")
    if not isinstance(path, list) or not all(isinstance(part, str) and part.strip() for part in path):
        return None
    if metadata.get("context_policy") == PARENT_POLICY:
        span = metadata.get("parent_span")
        if (isinstance(span, list) and len(span) == 2 and all(type(i) is int for i in span)
                and 0 <= span[0] < span[1]):
            return (span, path)
    if metadata.get("context_policy") == "section_window_v1" and path:
        return path
    return None


def same_section(one, other):
    left, right = sorted((one, other), key=lambda chunk: chunk.ordinal)
    path = section_path(left.metadata_)
    if (right.ordinal != left.ordinal + 1 or not path or path != section_path(right.metadata_)
            or left.provenance or right.provenance or left.page is not None or right.page is not None
            or right.kind == "heading"):
        return False
    if left.metadata_["context_policy"] == PARENT_POLICY:
        start, end = left.metadata_["parent_span"]
        return start <= left.start < right.start and right.start < right.end <= end and left.end <= end
    # A new occurrence of a repeated heading has the same path. A heading
    # merged with its first paragraph is stored as a passage.
    return right.text.split("\n", 1)[0].strip() != path[-1]


def ranked_evidence(candidates, limit, context):
    direct = []
    for hit in candidates:
        if not any(item["chunk_id"] == hit["chunk_id"] for item in direct):
            direct.append(hit)
        if len(direct) == limit:
            break
    extra = []
    for seed in direct:
        for neighbor in context.get(seed["chunk_id"], ()):
            if any(same_passage(item, neighbor) for item in direct + extra):
                continue
            extra.append(dict(neighbor, context_for=seed["chunk_id"]))
            if len(extra) == 2:
                return direct + extra
    return direct + extra


def _literal_groups(pool, literals):
    """Prefer an exact occurrence in prose over a bare option in a synopsis."""
    if not literals:
        return []
    matches = {name: [] for name in literals}
    descriptions = {name: [] for name in literals}
    for hit in pool:
        for name, count in passage_literals(hit["text"], literals):
            (descriptions if count == 2 else matches)[name].append(hit["chunk_id"])
    return sorted((descriptions[k] or matches[k] for k in matches if matches[k]), key=len)


def merge_candidates(batches, *, preferred_names=(), literals=(), version_notes=()):
    """Keep the strongest results of every branch even when other lists overlap heavily."""
    by_id = {hit["chunk_id"]: hit for batch in batches for hit in batch}
    rankings = [[hit["chunk_id"] for hit in batch] for batch in batches]
    representatives = {}
    unique = {}
    matches = {key: passage_literals(hit["text"], literals)
               for key, hit in by_id.items()} if literals else {}
    for key, score in reciprocal_rank_fusion(rankings):
        hit = by_id[key]
        # The only release note may be in the last line of a short overlapping
        # chunk. A substitute for that branch must also contain its full text.
        representative = next((k for k, other in unique.items() if same_passage(hit, other)
                               and (not matches or matches[key] <= matches[k])
                               and (key not in version_notes or hit["text"] in other["text"])), key)
        representatives[key] = representative
        if representative == key:
            unique[key] = dict(hit, retrieval_score=score)
    leaders = [list(dict.fromkeys(representatives[key] for key in row[:3])) for row in rankings]
    reserved = {key for group in leaders for key in group}
    for group in _literal_groups(unique.values(), literals):
        if len(reserved) < RERANK_LIMIT and reserved.isdisjoint(group):
            reserved.add(group[0])
    # Reserve the best original-query match for each requested symbol without
    # counting it twice in RRF or overriding the final reranker.
    missing = set(preferred_names)
    for hit in batches[0] if batches else ():
        if not missing or len(reserved) >= RERANK_LIMIT:
            break
        matched = missing.intersection(identifier_terms(hit["text"]))
        if matched:
            reserved.add(representatives[hit["chunk_id"]])
            missing.difference_update(matched)
    for key in unique:
        if len(reserved) >= RERANK_LIMIT:
            break
        reserved.add(key)
    return [hit for key, hit in unique.items() if key in reserved], leaders


def same_passage(a, b):
    if a["source_version_id"] != b["source_version_id"]:
        return False
    if a["text"] == b["text"]:
        return True
    overlap = min(a["end"], b["end"]) - max(a["start"], b["start"])
    return overlap * 2 >= min(a["end"] - a["start"], b["end"] - b["start"])


def select_evidence(ranked, groups, limit):
    """Cover subquestions, prefer distinct parents, then fill with complementary passages."""
    selected = set()
    for group in groups:
        if selected.isdisjoint(group):
            best = next((h["chunk_id"] for h in ranked if h["chunk_id"] in group), None)
            if best is not None:
                selected.add(best)
    parents = {h["source_version_id"] for h in ranked if h["chunk_id"] in selected}
    for hit in ranked:
        if len(selected) >= limit:
            break
        if hit["source_version_id"] not in parents:
            selected.add(hit["chunk_id"])
            parents.add(hit["source_version_id"])
    for hit in ranked:
        if len(selected) >= limit:
            break
        selected.add(hit["chunk_id"])
    return [hit for hit in ranked if hit["chunk_id"] in selected][:limit]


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
