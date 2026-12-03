import hashlib
import logging
import re
from pathlib import Path

import jieba
from sqlalchemy import func, select, text

from .parsing import TOKEN_PATTERN, chunk_document, parse_document
from .storage import ChunkRow, Source, SourceVersion, now

jieba.setLogLevel(logging.ERROR)


def tokenize(value: str) -> str:
    return " ".join(w for w in jieba.cut_for_search(value.lower()) if re.search(r"\w", w))


def rrf(rankings: list[list[str]], k: int = 60) -> list[tuple[str, float]]:
    scores: dict[str, float] = {}
    for ranking in rankings:
        for rank, key in enumerate(dict.fromkeys(ranking), 1):
            scores[key] = scores.get(key, 0) + 1 / (k + rank)
    return sorted(scores.items(), key=lambda item: (-item[1], item[0]))


class Library:
    def __init__(self, sessions, raw_dir: Path | str):
        self.sessions = sessions
        self.raw_dir = Path(raw_dir)

    async def ingest(
        self, user_id: str, uri: str, title: str, raw: bytes, media_type: str, provider=None
    ) -> dict:
        if len(raw) > 10 * 1024 * 1024:
            raise ValueError("资料超过10MB")
        doc = parse_document(raw, media_type)
        chunks = chunk_document(doc)
        with self.sessions() as session:
            source = session.scalar(
                select(Source).where(Source.user_id == user_id, Source.uri == uri)
            )
            if source:
                existing = session.scalar(
                    select(SourceVersion).where(
                        SourceVersion.source_id == source.id,
                        SourceVersion.content_hash == doc.digest,
                    )
                )
                if existing:
                    known = {
                        "source_id": source.id,
                        "version_id": existing.id,
                        "status": existing.status,
                        "deduplicated": True,
                    }
                else:
                    known = None
            else:
                known = None
        if known:
            if provider and known["status"] != "ready":
                await self.index_version(user_id, known["version_id"], provider)
                known["status"] = "ready"
            return known
        embeddings = await provider.embed([c.text for c in chunks]) if provider else None
        raw_hash = hashlib.sha256(raw).hexdigest()
        directory = self.raw_dir / user_id
        directory.mkdir(parents=True, exist_ok=True)
        raw_path = directory / raw_hash
        if not raw_path.exists():
            raw_path.write_bytes(raw)
        with self.sessions.begin() as session:
            # Concurrent imports for the same user are serialized with a transaction-scoped lock.
            session.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
                {"key": user_id + uri},
            )
            source = session.scalar(
                select(Source).where(Source.user_id == user_id, Source.uri == uri)
            )
            if not source:
                source = Source(user_id=user_id, uri=uri, title=title)
                session.add(source)
                session.flush()
            existing = session.scalar(
                select(SourceVersion).where(
                    SourceVersion.source_id == source.id, SourceVersion.content_hash == doc.digest
                )
            )
            if existing:
                return {
                    "source_id": source.id,
                    "version_id": existing.id,
                    "status": existing.status,
                    "deduplicated": True,
                }
            version = SourceVersion(
                source_id=source.id,
                content_hash=doc.digest,
                raw_hash=raw_hash,
                raw_path=str(raw_path.resolve()),
                body=doc.text,
                media_type=media_type,
                status="ready" if embeddings else "text_ready",
            )
            session.add(version)
            session.flush()
            source.current_version_id, source.deleted_at = version.id, None
            for i, chunk in enumerate(chunks):
                session.add(
                    ChunkRow(
                        version_id=version.id,
                        text=chunk.text,
                        section=chunk.section,
                        page=chunk.page,
                        start=chunk.start,
                        end=chunk.end,
                        parent_start=chunk.parent_start,
                        parent_end=chunk.parent_end,
                        embedding=embeddings[i] if embeddings else None,
                        terms=func.to_tsvector("simple", tokenize(chunk.text)),
                    )
                )
            return {
                "source_id": source.id,
                "version_id": version.id,
                "status": version.status,
                "deduplicated": False,
            }

    async def index_version(self, user_id, version_id, provider):
        with self.sessions() as session:
            version = session.scalar(
                select(SourceVersion)
                .join(Source)
                .where(
                    SourceVersion.id == version_id,
                    Source.user_id == user_id,
                    Source.deleted_at.is_(None),
                )
            )
            if not version:
                raise LookupError("资料不存在")
            rows = session.scalars(
                select(ChunkRow).where(ChunkRow.version_id == version_id).order_by(ChunkRow.start)
            ).all()
            texts = [row.text for row in rows]
            ids = [row.id for row in rows]
        vectors = await provider.embed(texts)
        with self.sessions.begin() as session:
            for key, vector in zip(ids, vectors, strict=True):
                session.get(ChunkRow, key).embedding = vector
            session.get(SourceVersion, version_id).status = "ready"

    def _select(self, user_id: str, versions: list[str] | None = None):
        query = (
            select(ChunkRow, SourceVersion, Source)
            .join(SourceVersion, ChunkRow.version_id == SourceVersion.id)
            .join(Source, SourceVersion.source_id == Source.id)
            .where(Source.user_id == user_id, Source.deleted_at.is_(None))
        )
        if versions is not None:
            query = query.where(SourceVersion.id.in_(versions))
        else:
            query = query.where(Source.current_version_id == SourceVersion.id)
        return query

    @staticmethod
    def _hit(row) -> dict:
        chunk, version, source = row
        section_start = chunk.parent_start if chunk.parent_start is not None else chunk.start
        section_end = chunk.parent_end if chunk.parent_end is not None else chunk.end
        tokens = list(TOKEN_PATTERN.finditer(version.body[section_start:section_end]))
        hit_index = next(
            (i for i, token in enumerate(tokens) if section_start + token.end() > chunk.start),
            0,
        )
        begin = max(0, min(hit_index - 650, len(tokens) - 2000))
        window = tokens[begin : begin + 2000]
        parent_start = section_start + window[0].start() if window else chunk.start
        parent_end = section_start + window[-1].end() if window else chunk.end
        return {
            "chunk_id": chunk.id,
            "version_id": version.id,
            "source_id": source.id,
            "title": source.title,
            "uri": source.uri,
            "text": chunk.text,
            "section": chunk.section,
            "page": chunk.page,
            "start": chunk.start,
            "end": chunk.end,
            "parent_context": {
                "text": version.body[parent_start:parent_end],
                "start": parent_start,
                "end": parent_end,
            },
            "fetched_at": version.fetched_at.isoformat(),
            "content_hash": version.content_hash,
        }

    async def search(
        self,
        user_id: str,
        query: str,
        provider,
        mode: str = "hybrid",
        versions: list[str] | None = None,
        limit: int = 8,
    ) -> list[dict]:
        if mode not in {"vector", "keyword", "hybrid"}:
            raise ValueError("未知检索方案")
        if mode != "keyword" and provider is None:
            raise ValueError("向量与混合检索需要真实模型配置")
        vector = (await provider.embed([query]))[0] if mode != "keyword" else None
        with self.sessions() as session:
            base = self._select(user_id, versions)
            all_rows, ranks = {}, []
            if mode != "vector":
                tsquery = func.websearch_to_tsquery("simple", tokenize(query))
                rows = session.execute(
                    base.where(ChunkRow.terms.op("@@")(tsquery))
                    .order_by(func.ts_rank_cd(ChunkRow.terms, tsquery).desc(), ChunkRow.id)
                    .limit(20)
                ).all()
                all_rows.update((r[0].id, self._hit(r)) for r in rows)
                ranks.append([r[0].id for r in rows])
            if vector is not None:
                session.execute(text("SET LOCAL hnsw.iterative_scan = 'strict_order'"))
                rows = session.execute(
                    base.where(ChunkRow.embedding.is_not(None))
                    .order_by(ChunkRow.embedding.cosine_distance(vector), ChunkRow.id)
                    .limit(20 if mode == "hybrid" else 10)
                ).all()
                all_rows.update((r[0].id, self._hit(r)) for r in rows)
                ranks.append([r[0].id for r in rows])
        ranked = rrf(ranks)[:30]
        hits = [dict(all_rows[key], retrieval_score=score) for key, score in ranked]
        if mode == "hybrid" and hits:
            reranked = await provider.rerank(query, [hit["text"] for hit in hits])
            hits = [dict(hits[index], rerank_score=score) for index, score in reranked]
        return hits[:limit]

    def evidence(self, user_id: str, chunk_id: str) -> dict:
        with self.sessions() as session:
            row = session.execute(
                select(ChunkRow, SourceVersion, Source)
                .join(SourceVersion, ChunkRow.version_id == SourceVersion.id)
                .join(Source, SourceVersion.source_id == Source.id)
                .where(ChunkRow.id == chunk_id, Source.user_id == user_id)
            ).first()
            if not row:
                raise LookupError("资料不存在")
            return dict(self._hit(row), body=row[1].body, raw_path=row[1].raw_path)

    def delete(self, user_id: str, source_id: str):
        with self.sessions.begin() as session:
            source = session.scalar(
                select(Source).where(Source.id == source_id, Source.user_id == user_id)
            )
            if not source:
                raise LookupError("资料不存在")
            source.deleted_at = now()
