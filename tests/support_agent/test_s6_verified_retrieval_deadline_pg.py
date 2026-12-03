"""The server, not an asyncio wrapper alone, must enforce retrieval SQL timeouts.

Only root runs these tests against isolated research_test. Indexing/query
providers are explicit deterministic fixtures; no model or external service is
called. The mutable clock isolates SQL deadline cases from fixture setup time.
"""

from __future__ import annotations

import pytest
from sqlalchemy import event, text
from sqlalchemy.exc import DBAPIError

from techresearch.support.experiment_budget import ExperimentCaseBudget
from techresearch.support.index_snapshot import SupportIndexSnapshotService

from .test_s2_index_build import corpus as corpus
from .test_s2_index_build import index_state
from .test_s6_verified_retrieval_pg import QueryProvider, prepare, search, verified_service


def statement_timeout_ms(session):
    # pg_settings exposes this setting in integer milliseconds regardless of
    # the human-readable unit returned by SHOW/current_setting.
    return int(session.scalar(text(
        "SELECT setting FROM pg_settings WHERE name='statement_timeout'"
    )))


async def test_verified_retrieval_without_a_case_budget_still_sets_the_production_sql_cap(
    corpus, monkeypatch,
):
    job, expected = await prepare(corpus)
    service = verified_service(corpus, expected)
    engine = corpus["sessions"].kw["bind"]
    with corpus["sessions"]() as session:
        original_timeout = statement_timeout_ms(session)
    before = index_state(corpus, [job.version_id])
    candidates = service.retrieval._candidates_in_session
    observed = []

    def inspect_sql_session(session, *args, **kwargs):
        observed.append({
            "timeout_ms": statement_timeout_ms(session),
            "read_only": session.scalar(text("SHOW transaction_read_only")),
            "isolation": session.scalar(text("SHOW transaction_isolation")),
        })
        return candidates(session, *args, **kwargs)

    monkeypatch.setattr(service.retrieval, "_candidates_in_session", inspect_sql_session)
    result = await search(
        corpus, service, QueryProvider(profile=corpus["profile"]), job.version_id, "hybrid",
    )

    assert result["hits"]
    assert observed == [{"timeout_ms": 45000, "read_only": "on", "isolation": "repeatable read"}]
    assert engine.pool.checkedout() == 0
    assert index_state(corpus, [job.version_id]) == before
    with corpus["sessions"]() as session:
        assert statement_timeout_ms(session) == original_timeout


async def test_candidate_sql_uses_the_remaining_deadline_after_embedding_wait(
    corpus, monkeypatch,
):
    job, expected = await prepare(corpus)
    service = verified_service(corpus, expected)
    current = [0.0]
    budget = ExperimentCaseBudget(timeout_seconds=300, clock=lambda: current[0])
    provider = QueryProvider(profile=corpus["profile"])
    # The index check has already completed when the query provider returns.
    # The remaining quarter second must replace the previous 45-second cap.
    provider.on_embed = lambda texts: current.__setitem__(0, 299.75)
    candidates = service.retrieval._candidates_in_session
    observed = []

    def inspect_remaining_timeout(session, *args, **kwargs):
        observed.append(statement_timeout_ms(session))
        return candidates(session, *args, **kwargs)

    monkeypatch.setattr(service.retrieval, "_candidates_in_session", inspect_remaining_timeout)
    result = await search(corpus, service, provider, job.version_id, "vector", budget=budget)

    assert result["hits"] and provider.calls
    assert observed and all(1 <= timeout <= 250 for timeout in observed)
    assert corpus["sessions"].kw["bind"].pool.checkedout() == 0


async def test_real_postgresql_timeout_interrupts_sleep_and_returns_the_connection(
    corpus, monkeypatch,
):
    job, expected = await prepare(corpus)
    service = verified_service(corpus, expected)
    engine = corpus["sessions"].kw["bind"]
    before = index_state(corpus, [job.version_id])
    checked_out = engine.pool.checkedout()
    current = [0.0]
    budget = ExperimentCaseBudget(timeout_seconds=300, clock=lambda: current[0])
    captured_sessions, server_sqlstates, settings = [], [], []

    def slow_candidates(session, *args, **kwargs):
        captured_sessions.append(session)
        # Start a deterministic 50ms remaining SQL budget only at the injected
        # blocking statement. A pre-SQL rejection cannot satisfy this test.
        current[0] = 299.95
        settings.append(statement_timeout_ms(session))
        session.execute(text("SELECT pg_sleep(0.3)"))
        pytest.fail("PostgreSQL did not cancel the statement at the remaining deadline")

    def observe_server_error(context):
        server_sqlstates.append(getattr(context.original_exception, "sqlstate", None))

    monkeypatch.setattr(service.retrieval, "_candidates_in_session", slow_candidates)
    event.listen(engine, "handle_error", observe_server_error)
    try:
        with pytest.raises((DBAPIError, ValueError, TimeoutError)):
            await search(
                corpus, service, QueryProvider(profile=corpus["profile"]),
                job.version_id, "vector", budget=budget,
            )
    finally:
        event.remove(engine, "handle_error", observe_server_error)

    assert settings and all(1 <= timeout <= 51 for timeout in settings)
    assert "57014" in server_sqlstates  # Actual PostgreSQL query_canceled.
    assert captured_sessions and all(not session.in_transaction() for session in captured_sessions)
    assert engine.pool.checkedout() == checked_out
    assert index_state(corpus, [job.version_id]) == before
    with corpus["sessions"]() as session:
        assert session.scalar(text("SELECT 1")) == 1


async def test_expired_budget_prevents_all_database_queries_and_provider_calls(corpus):
    job, expected = await prepare(corpus)
    service = verified_service(corpus, expected)
    engine = corpus["sessions"].kw["bind"]
    current = [0.0]
    budget = ExperimentCaseBudget(timeout_seconds=0.05, clock=lambda: current[0])
    current[0] = 0.06
    provider = QueryProvider(profile=corpus["profile"])
    statements = []

    def observe_sql(connection, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", observe_sql)
    try:
        with pytest.raises((ValueError, TimeoutError), match="timeout"):
            await search(corpus, service, provider, job.version_id, budget=budget)
    finally:
        event.remove(engine, "before_cursor_execute", observe_sql)

    assert statements == [] and provider.calls == [] and provider.rerank_calls == []
    assert engine.pool.checkedout() == 0


async def test_deadline_exhausted_during_snapshot_prevents_embedding_and_cleans_up(
    corpus, monkeypatch,
):
    job, expected = await prepare(corpus)
    service = verified_service(corpus, expected)
    engine = corpus["sessions"].kw["bind"]
    current = [0.0]
    budget = ExperimentCaseBudget(timeout_seconds=300, clock=lambda: current[0])
    provider = QueryProvider(profile=corpus["profile"])
    capture = SupportIndexSnapshotService.capture_in_session
    sessions = []

    def finish_capture_after_deadline(instance, session, *args, **kwargs):
        result = capture(instance, session, *args, **kwargs)
        sessions.append(session)
        current[0] = 300.01
        return result

    monkeypatch.setattr(SupportIndexSnapshotService, "capture_in_session", finish_capture_after_deadline)
    with pytest.raises((ValueError, TimeoutError), match="timeout"):
        await search(corpus, service, provider, job.version_id, budget=budget)

    assert sessions and all(not session.in_transaction() for session in sessions)
    assert provider.calls == [] and provider.rerank_calls == []
    assert engine.pool.checkedout() == 0
