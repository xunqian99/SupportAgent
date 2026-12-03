import asyncio
import contextlib
from datetime import timedelta

from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.types import Command
from sqlalchemy import select

from .acquisition import WebTools
from .config import Settings
from .evidence import render_report, save_report
from .github_mcp import GitHubMCP
from .graph import Budget, BudgetExceeded, ResearchGraph
from .providers import Bailian
from .retrieval import Library
from .schemas import Plan, ReportDraft
from .storage import Event, Outbox, Research, now, uid

ACTIVE = {"planning", "researching", "checking"}
TERMINAL = {"completed", "partial", "failed", "timed_out", "cancelled"}


class StateConflict(RuntimeError):
    pass


class LeaseLost(RuntimeError):
    pass


class Coordinator:
    def __init__(self, sessions, max_calls=20, max_seconds=300):
        self.sessions, self.max_calls, self.max_seconds = sessions, max_calls, max_seconds

    @staticmethod
    def serialize(row):
        keys = [
            "id",
            "question",
            "constraints",
            "status",
            "phase",
            "plan",
            "clarifications",
            "plan_version",
            "confirmed_version",
            "attempt",
            "tool_calls",
            "error",
            "metrics",
        ]
        return {
            **{key: getattr(row, key) for key in keys},
            "created_at": row.created_at.isoformat(),
            "updated_at": row.updated_at.isoformat(),
        }

    @staticmethod
    def _event(session, row, kind, payload=None):
        row.updated_at = now()
        session.add(Event(research_id=row.id, kind=kind, payload=payload or {}))

    @staticmethod
    def _owner(session, user_id, key, lock=False):
        query = select(Research).where(Research.id == key, Research.user_id == user_id)
        row = session.scalar(query.with_for_update() if lock else query)
        if not row:
            raise LookupError("研究不存在")
        return row

    @staticmethod
    def _lease(session, key, token):
        row = session.scalar(select(Research).where(Research.id == key).with_for_update())
        if (
            not row
            or row.lease_token != token
            or row.status not in ACTIVE
            or row.lease_until < now()
        ):
            raise LeaseLost("任务已取消或执行权已失效")
        return row

    def create(self, user_id, question, constraints):
        with self.sessions.begin() as session:
            row = Research(
                user_id=user_id, question=question, constraints=constraints, status="queued"
            )
            session.add(row)
            session.flush()
            self._event(session, row, "created")
            session.add(Outbox(research_id=row.id))
            return self.serialize(row)

    def get(self, user_id, key):
        with self.sessions() as session:
            return self.serialize(self._owner(session, user_id, key))

    def claim(self, key):
        with self.sessions.begin() as session:
            row = session.scalar(select(Research).where(Research.id == key).with_for_update())
            if not row or row.status != "queued":
                return None
            row.lease_token, row.lease_until = uid(), now() + timedelta(seconds=60)
            if row.deadline is None:
                row.deadline = now() + timedelta(seconds=self.max_seconds)
            row.status = "planning" if row.phase == "planning" else "researching"
            self._event(session, row, row.status, {"attempt": row.attempt})
            return row.lease_token

    def check(self, key, token):
        with self.sessions.begin() as session:
            row = self._lease(session, key, token)
            if row.deadline <= now():
                raise BudgetExceeded("达到研究时间上限")

    def reserve(self, key, token, tool):
        with self.sessions.begin() as session:
            row = self._lease(session, key, token)
            if row.deadline <= now():
                raise BudgetExceeded("达到研究时间上限")
            if row.tool_calls >= self.max_calls:
                raise BudgetExceeded("达到工具调用上限")
            row.tool_calls += 1
            self._event(session, row, "tool_reserved", {"tool": tool, "count": row.tool_calls})

    def heartbeat(self, key, token):
        with self.sessions.begin() as session:
            row = self._lease(session, key, token)
            row.lease_until = now() + timedelta(seconds=60)

    def emit(self, key, token, kind, payload):
        with self.sessions.begin() as session:
            row = self._lease(session, key, token)
            self._event(session, row, kind, payload)

    def planned(self, key, token, decision, metrics=None):
        with self.sessions.begin() as session:
            row = self._lease(session, key, token)
            row.plan, row.clarifications = decision.get("plan"), decision.get("clarifications", [])
            row.status = "awaiting_confirmation" if row.plan else "needs_clarification"
            row.plan_version += 1
            row.lease_token, row.lease_until, row.deadline = None, None, None
            row.metrics = metrics or {}
            self._event(session, row, row.status, {"plan_version": row.plan_version})

    def edit_plan(self, user_id, key, plan, version):
        plan = Plan.model_validate(plan).model_dump()
        with self.sessions.begin() as session:
            row = self._owner(session, user_id, key, True)
            if row.status != "awaiting_confirmation" or row.plan_version != version:
                raise StateConflict("计划已更新，请刷新后重试")
            row.plan, row.plan_version = plan, row.plan_version + 1
            self._event(session, row, "plan_edited", {"plan_version": row.plan_version})
            return self.serialize(row)

    def confirm(self, user_id, key, version):
        with self.sessions.begin() as session:
            row = self._owner(session, user_id, key, True)
            if row.status != "awaiting_confirmation" or row.plan_version != version:
                raise StateConflict("计划状态或版本已变化")
            row.confirmed_version, row.phase, row.status = version, "research", "queued"
            self._event(session, row, "plan_confirmed", {"plan_version": version})
            session.add(Outbox(research_id=row.id))
            return self.serialize(row)

    def clarify(self, user_id, key, answer):
        with self.sessions.begin() as session:
            row = self._owner(session, user_id, key, True)
            if row.status != "needs_clarification":
                raise StateConflict("当前任务不等待补充信息")
            row.constraints += "\n补充：" + answer
            row.attempt += 1
            row.status, row.phase = "queued", "planning"
            self._event(session, row, "clarified")
            session.add(Outbox(research_id=row.id))
            return self.serialize(row)

    def cancel(self, user_id, key):
        with self.sessions.begin() as session:
            row = self._owner(session, user_id, key, True)
            if row.status not in TERMINAL:
                row.status, row.lease_token, row.lease_until = "cancelled", None, None
                self._event(session, row, "cancelled")
            return self.serialize(row)

    def resume(self, user_id, key):
        with self.sessions.begin() as session:
            row = self._owner(session, user_id, key, True)
            if row.status not in {"failed", "partial", "timed_out"}:
                raise StateConflict("仅失败、部分完成或超时任务可恢复")
            if row.tool_calls >= self.max_calls:
                raise StateConflict("工具调用额度已用完，请创建新任务")
            row.status, row.deadline, row.lease_token, row.lease_until = "queued", None, None, None
            row.attempt += 1
            self._event(session, row, "resumed", {"attempt": row.attempt})
            session.add(Outbox(research_id=row.id))
            return self.serialize(row)

    def finish(self, key, token, status, state=None, metrics=None, error=None):
        with self.sessions.begin() as session:
            row = self._lease(session, key, token)
            row.status, row.error = status, error
            row.state_data, row.metrics = state or {}, metrics or {}
            row.lease_token, row.lease_until = None, None
            self._event(session, row, status, {"error": error} if error else {})

    def recover_expired(self):
        with self.sessions.begin() as session:
            rows = session.scalars(
                select(Research)
                .where(Research.status.in_(ACTIVE), Research.lease_until < now())
                .with_for_update(skip_locked=True)
            ).all()
            for row in rows:
                row.lease_token, row.lease_until = None, None
                row.status = "timed_out" if row.deadline and row.deadline <= now() else "queued"
                self._event(session, row, "lease_expired", {"status": row.status})
                if row.status == "queued":
                    session.add(Outbox(research_id=row.id))
            return len(rows)


async def execute_research(config: Settings, sessions, key: str, provider=None, saver=None):
    co = Coordinator(sessions, config.max_tool_calls, config.max_seconds)
    token = co.claim(key)
    if not token:
        return
    with sessions() as session:
        row = session.get(Research, key)
        user_id, phase, attempt = row.user_id, row.phase, row.attempt
        initial = {"question": row.question, "constraints": row.constraints, "plan": row.plan}
        used, seconds = row.tool_calls, max(0, (row.deadline - now()).total_seconds())
        previous_calls = row.metrics.get("calls", [])
    provider = provider or Bailian(config)
    library = Library(sessions, config.data_dir)

    async def reserve(tool):
        co.reserve(key, token, tool)

    async def check():
        co.check(key, token)

    async def event(kind, payload):
        co.emit(key, token, kind, payload)

    async def heartbeat():
        while True:
            await asyncio.sleep(15)
            co.heartbeat(key, token)

    pulse = asyncio.create_task(heartbeat())

    async def run(checkpointer):
        budget = Budget(config.max_tool_calls, seconds, used, reserve, check)
        runner = ResearchGraph(
            provider,
            library,
            WebTools(config),
            GitHubMCP(config),
            user_id,
            budget,
            checkpointer,
            event,
            config.max_concurrency,
            config.max_followups,
        )
        graph_config = {"configurable": {"thread_id": f"{key}:{attempt}"}}
        graph = runner.build(start_research=phase == "research" and attempt > 1)
        saved = await graph.aget_state(graph_config)
        if phase == "research" and saved.next and "approve" in saved.next:
            value = Command(resume=initial["plan"])
        elif saved.next:
            value = None
        elif saved.values.get("report"):
            return saved.values
        else:
            value = {**initial, "round": 0}
        return await graph.ainvoke(value, graph_config)

    try:
        async with asyncio.timeout(seconds):
            if saver is not None:
                result = await run(saver)
            else:
                conn = config.database_url.replace("postgresql+psycopg", "postgresql")
                async with AsyncPostgresSaver.from_conn_string(conn) as postgres_saver:
                    result = await run(postgres_saver)
        metrics = {"config": config.public_config(), "calls": previous_calls + provider.calls}
        if phase == "planning":
            co.planned(key, token, result["decision"], metrics)
        else:
            co.check(key, token)
            draft = ReportDraft.model_validate(result["report"])
            sources = [library.evidence(user_id, evidence.chunk_id) for evidence in draft.evidence]
            markdown, html = render_report(draft, sources)
            save_report(
                sessions,
                key,
                draft.model_dump(),
                markdown,
                html,
                token,
                operation_key=f"{key}:{attempt}",
            )
            co.finish(key, token, "partial" if draft.gaps else "completed", result, metrics)
    except LeaseLost:
        return  # Cancelled or superseded worker cannot overwrite persisted state.
    except (TimeoutError, BudgetExceeded) as exc:
        with contextlib.suppress(LeaseLost):
            co.finish(
                key,
                token,
                "timed_out",
                metrics={
                    "config": config.public_config(),
                    "calls": previous_calls + provider.calls,
                },
                error=str(exc) or "达到研究时间上限",
            )
    except Exception as exc:
        with contextlib.suppress(LeaseLost):
            co.finish(
                key,
                token,
                "failed",
                metrics={
                    "config": config.public_config(),
                    "calls": previous_calls + provider.calls,
                },
                error=f"{type(exc).__name__}: {str(exc)[:300]}",
            )
    finally:
        pulse.cancel()
        with contextlib.suppress(asyncio.CancelledError, LeaseLost):
            await pulse
