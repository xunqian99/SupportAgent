import asyncio
import logging
import sys
from pathlib import Path

from celery import Celery
from sqlalchemy import select

from .config import settings, support_chat_settings
from .providers import Bailian
from .runtime import Coordinator, execute_research
from .storage import Outbox, SupportIngestionOutbox, make_sessions, now
from .support.agent import SupportReActEngine
from .support.checkpoints import SupportGraphPersistence
from .support.context import EnvironmentCatalog
from .support.ingestion import IngestionService
from .support.mcp_client import ScopedDiagnosticTools
from .support.publication import SupportRunPublisher
from .support.retrieval import SupportRetrievalService
from .support.runtime import RuntimeConflict, SupportRunRuntime
from .support.scanning import SupportRecoveryScanner

config = settings()
celery = Celery("techresearch", broker=config.redis_url)
celery.conf.update(
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    worker_prefetch_multiplier=1,
    broker_connection_retry_on_startup=True,
    beat_schedule={"dispatch-and-recover": {"task": "techresearch.dispatch", "schedule": 5.0}},
    task_soft_time_limit=330,
    task_time_limit=360,
)
celery.conf.beat_schedule["support-dispatch"] = {
    "task": "techresearch.support_dispatch", "schedule": 5.0,
}
celery.conf.beat_schedule["support-run-dispatch"] = {
    "task": "techresearch.support_run_dispatch", "schedule": 2.0,
}
celery.conf.beat_schedule["support-run-recovery"] = {
    "task": "techresearch.support_run_recover", "schedule": 15.0,
}


@celery.task(name="techresearch.execute")
def execute(key: str):
    # psycopg async on Windows needs SelectorEventLoop; Docker workers run Linux.
    factory = asyncio.SelectorEventLoop if sys.platform == "win32" else asyncio.new_event_loop
    with asyncio.Runner(loop_factory=factory) as runner:
        runner.run(execute_research(config, make_sessions(config), key))


@celery.task(name="techresearch.dispatch")
def dispatch():
    sessions = make_sessions(config)
    Coordinator(sessions).recover_expired()
    with sessions.begin() as session:
        rows = session.scalars(
            select(Outbox)
            .where(Outbox.sent_at.is_(None))
            .order_by(Outbox.created_at)
            .limit(50)
            .with_for_update(skip_locked=True)
        ).all()
        for row in rows:
            execute.apply_async(args=[row.research_id], task_id=row.id)
            row.sent_at = now()
    return len(rows)


logger = logging.getLogger(__name__)


@celery.task(name="techresearch.support_ingest")
def support_ingest(job_id: str):
    current = settings()
    sessions = make_sessions(current)
    service = IngestionService(sessions, Path(current.data_dir).parent / "support-agent")
    job = service.run(job_id)
    if getattr(current, "dashscope_api_key", "") and job.status in {"ready", "deduplicated"}:
        try:
            factory = asyncio.SelectorEventLoop if sys.platform == "win32" else asyncio.new_event_loop
            with asyncio.Runner(loop_factory=factory) as runner:
                runner.run(
                    SupportRetrievalService.from_config(sessions, current).index_version(
                        job.owner_id, job.version_id, Bailian(current)
                    )
                )
        except Exception:
            # Keep parsed keyword_ready state if optional vector indexing fails.
            logger.warning("support_ingest vector indexing failed for version %s", job.version_id, exc_info=True)
    return {"job_id": job.id, "status": job.status}


@celery.task(name="techresearch.support_dispatch")
def support_dispatch():
    sessions = make_sessions(settings())
    with sessions.begin() as session:
        rows = session.scalars(
            select(SupportIngestionOutbox)
            .where(SupportIngestionOutbox.published_at.is_(None))
            .order_by(SupportIngestionOutbox.created_at)
            .limit(50)
            .with_for_update(skip_locked=True)
        ).all()
        for row in rows:
            support_ingest.apply_async(args=[row.job_id], task_id=row.id)
            row.published_at = now()
    return len(rows)


@celery.task(name="techresearch.support_run")
def support_run(run_id: str):
    """Claim and execute one persisted SupportAgent run.

    The task deliberately keeps provider and MCP construction here, at the
    worker boundary.  Missing credentials or tools become a persisted failed
    run through ``SupportRunRuntime`` instead of a hidden local fallback.
    """
    current = support_chat_settings(settings())
    sessions = make_sessions(current)
    runtime = SupportRunRuntime(sessions, catalog=EnvironmentCatalog(current.support_environments),
        catalog_loader=lambda: EnvironmentCatalog(settings().support_environments))
    try:
        owner_id = runtime.owner_for_run(run_id)
        claim = runtime.claim(owner_id, run_id)
        if claim is None:
            return {"run_id": run_id, "status": "not_claimed"}
        question, messages = runtime.load_question(owner_id, run_id, include_history=True)
        context, _ = runtime.load_confirmed_context(owner_id, run_id)
        tools = ScopedDiagnosticTools(sessions, claim, context, settings_loader=lambda: settings())
        engine = SupportReActEngine(
            Bailian(current),
            SupportRetrievalService.from_config(sessions, current),
            tools,
            owner_id=owner_id,
            retrieval_scheme=current.support_retrieval_scheme,
            query_planning=current.support_query_planning,
            partial_guidance=current.support_partial_guidance,
            status_shortcut=current.support_status_shortcut,
            repeat_guard=current.support_repeat_guard,
            grounded_answers=current.support_grounded_answers,
            answer_review=current.support_answer_review,
            allowed_tools=tools.allowed_tools,
            persistence=SupportGraphPersistence(sessions, claim),
        )
        factory = asyncio.SelectorEventLoop if sys.platform == "win32" else asyncio.new_event_loop
        with asyncio.Runner(loop_factory=factory) as runner:
            result = runner.run(runtime.execute(claim, engine, question, messages=messages))
        return {"run_id": run_id, "status": result.status, "attempt": claim.attempt}
    except RuntimeConflict as exc:
        return {"run_id": run_id, "status": "not_claimed", "error": str(exc)}


@celery.task(name="techresearch.support_run_dispatch")
def support_run_dispatch():
    return SupportRunPublisher(make_sessions(settings()), _publish_support_run).publish()


def _publish_support_run(run_id, task_id):
    with celery.connection_for_write(connect_timeout=2, transport_options={
        "socket_connect_timeout": 2, "socket_timeout": 2, "retry_on_timeout": False,
        "max_retries": 0,
    }) as connection:
        support_run.apply_async(args=[run_id], task_id=task_id, connection=connection, retry=False)


@celery.task(name="techresearch.support_run_recover")
def support_run_recover():
    """Repair delivery intent or close exhausted runs without taking a lease."""
    return SupportRecoveryScanner(SupportRunRuntime(make_sessions(settings()))).scan()
