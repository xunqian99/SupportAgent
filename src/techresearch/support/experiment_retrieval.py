"""Same-view, frozen-index retrieval boundary for Support experiments."""

from __future__ import annotations

from copy import deepcopy

from sqlalchemy import event, text

from .experiment_config import _json_value
from .index_snapshot import SupportIndexSnapshotService, validate_index_snapshot
from .retrieval import RetrievalError, SupportRetrievalService, validate_embedding_profile


class SupportVerifiedRetrievalService:
    def __init__(self, sessions, data_root, *, expected_index):
        _json_value(expected_index)
        validate_index_snapshot(expected_index, expected_index)
        self.sessions = sessions
        self.data_root = data_root
        self._expected_index = deepcopy(expected_index)
        self.profile = validate_embedding_profile(expected_index["embedding_profile"])
        self.snapshots = SupportIndexSnapshotService(sessions, data_root, profile=self.profile)
        self.retrieval = SupportRetrievalService(sessions, profile=self.profile)

    async def search_verified(
        self, owner_id, query, provider, *, scheme, version_ids, limit=10, budget=None,
    ):
        frozen = self._expected_index
        if budget is not None:
            budget.check()
        if (owner_id != frozen["owner_id"] or type(version_ids) is not list
                or any(type(value) is not str for value in version_ids)
                or len(set(version_ids)) != len(version_ids)
                or sorted(version_ids) != frozen["version_ids"]):
            raise RetrievalError("scope_drift")
        if (type(query) is not str or not query.strip()
                or type(scheme) is not str or scheme not in {"vector", "hybrid", "hybrid_rerank"}
                or type(limit) is not int or limit != 10):
            raise RetrievalError("实验检索参数无效")
        if validate_embedding_profile(getattr(provider, "embedding_profile", None)) != self.profile:
            raise RetrievalError("provider embedding profile 与冻结索引不一致")
        # An await must not let the caller widen the already verified scope.
        ids = list(frozen["version_ids"])
        with self.sessions() as session:
            connection = session.connection(execution_options={"isolation_level": "REPEATABLE READ"})
            session.execute(text("SET TRANSACTION READ ONLY"))
            def bound_statement(conn, cursor, statement, parameters, context, executemany):
                timeout = 45000 if budget is None else budget.statement_timeout_ms()
                # Raw cursor avoids re-entering this SQLAlchemy listener. The
                # value is computed locally as a bounded integer, never input SQL.
                cursor.execute(f"SET LOCAL statement_timeout = {timeout}")

            event.listen(connection, "before_cursor_execute", bound_statement)
            try:
                bundle = self.snapshots.capture_in_session(session, owner_id, ids)
                validate_index_snapshot(frozen, bundle["index_snapshot"])
                if budget is not None:
                    budget.check()
                vector = self.retrieval._validate_vectors(
                    await provider.embed([query]), 1, self.profile["dimensions"],
                )[0]
                self.retrieval._validate_provider_profile(provider, self.profile)
                if budget is not None:
                    budget.check()
                hits = self.retrieval._candidates_in_session(
                    session, owner_id, query, scheme=scheme, version_ids=ids,
                    profile=self.profile, query_vector=vector,
                )
                artifact_ids = {
                    row["source_version_id"]: row["artifacts"]["parsed"]["id"]
                    for row in bundle["snapshot"]["versions"]
                }
                for hit in hits:
                    artifact_id = artifact_ids.get(hit["source_version_id"])
                    if artifact_id is None:
                        raise RetrievalError("citation_artifact")
                    hit["artifact_id"] = artifact_id
                    hit["citation"]["artifact_id"] = artifact_id
            finally:
                event.remove(connection, "before_cursor_execute", bound_statement)
        if scheme == "hybrid_rerank" and hits:
            if budget is not None:
                budget.check()
            hits = await self.retrieval._rerank_hits(hits, query, provider)
        if budget is not None:
            budget.check()
        return {"hits": hits[:limit], **bundle}
