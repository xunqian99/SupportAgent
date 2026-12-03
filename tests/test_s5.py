from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from techresearch.runtime import Coordinator, LeaseLost, StateConflict
from techresearch.storage import Outbox, Research, now


def test_duplicate_delivery_cancel_and_stale_worker_cannot_write(session_factory, users):
    co = Coordinator(session_factory)
    task = co.create(users[0], "如何选型", "两人")
    token = co.claim(task["id"])
    assert token and co.claim(task["id"]) is None
    co.reserve(task["id"], token, "local")
    co.cancel(users[0], task["id"])
    with pytest.raises(LeaseLost):
        co.finish(task["id"], token, "completed")
    assert co.get(users[0], task["id"])["status"] == "cancelled"


def test_expired_lease_requeues_and_resumes_without_resetting_budget(session_factory, users):
    co = Coordinator(session_factory)
    task = co.create(users[0], "PG", "限制")
    old = co.claim(task["id"])
    co.reserve(task["id"], old, "web")
    with session_factory.begin() as session:
        row = session.get(Research, task["id"])
        row.lease_until = now() - timedelta(seconds=1)
    assert co.recover_expired() == 1
    new = co.claim(task["id"])
    assert new and old != new
    with pytest.raises(LeaseLost):
        co.reserve(task["id"], old, "fetch")
    assert co.get(users[0], task["id"])["tool_calls"] == 1


def test_plan_version_lock_and_outbox_are_atomic(session_factory, users):
    from techresearch.schemas import Plan, SubQuestion

    co = Coordinator(session_factory)
    task = co.create(users[0], "PG", "两人")
    token = co.claim(task["id"])
    plan = Plan(
        goal="比较", required_points=["维护"], questions=[SubQuestion(id="a", question="运维")]
    ).model_dump()
    co.planned(task["id"], token, {"plan": plan, "clarifications": []})
    edited = co.edit_plan(users[0], task["id"], plan, 1)
    assert edited["plan_version"] == 2
    with pytest.raises(StateConflict):
        co.confirm(users[0], task["id"], 1)
    co.confirm(users[0], task["id"], 2)
    with session_factory() as session:
        assert session.scalars(select(Outbox).where(Outbox.research_id == task["id"])).all()


def test_api_user_isolation_replay_and_configuration_errors(session_factory, tmp_path):
    from techresearch.api import create_app
    from techresearch.config import Settings

    app = create_app(
        Settings(data_dir=str(tmp_path), dashscope_api_key="", tavily_api_key=""), session_factory
    )
    with TestClient(app) as client:

        def register(name):
            result = client.post(
                "/api/v1/auth/register", json={"username": name, "password": "a-long-password-123"}
            )
            assert result.status_code == 200
            return {"Authorization": "Bearer " + result.json()["token"]}

        from uuid import uuid4

        a, b = register("a" + uuid4().hex), register("b" + uuid4().hex)
        result = client.post(
            "/api/v1/researches", headers=a, json={"question": "如何选型", "constraints": "两人"}
        )
        assert result.status_code == 503  # Cannot silently run without credentials.
        # Seed a real persisted task to exercise all object endpoints without a fake product mode.
        import hashlib

        from techresearch.storage import SessionToken

        with session_factory() as session:
            owner = session.get(
                SessionToken, hashlib.sha256(a["Authorization"][7:].encode()).hexdigest()
            ).user_id
        task = app.state.coordinator.create(owner, "隔离", "")
        key = task["id"]
        assert client.get(f"/api/v1/researches/{key}", headers=b).status_code == 404
        assert (
            client.get(f"/api/v1/researches/{key}/events?once=true", headers=b).status_code == 404
        )
        first = client.get(f"/api/v1/researches/{key}/events?once=true", headers=a)
        assert "event: created" in first.text
        last = max(int(line[4:]) for line in first.text.splitlines() if line.startswith("id: "))
        assert (
            "event: created"
            not in client.get(
                f"/api/v1/researches/{key}/events?once=true",
                headers={**a, "Last-Event-ID": str(last)},
            ).text
        )
        assert client.post(f"/api/v1/researches/{key}/cancel", headers=b).status_code == 404


def test_deadline_and_tool_limit_enforced_in_database(session_factory, users):
    co = Coordinator(session_factory, max_calls=1, max_seconds=300)
    task = co.create(users[0], "限制", "")
    token = co.claim(task["id"])
    co.reserve(task["id"], token, "web")
    from techresearch.graph import BudgetExceeded

    with pytest.raises(BudgetExceeded):
        co.reserve(task["id"], token, "fetch")
    with session_factory.begin() as session:
        session.get(Research, task["id"]).deadline = now() - timedelta(seconds=1)
    with pytest.raises(BudgetExceeded, match="时间"):
        co.check(task["id"], token)


def test_expired_lease_cannot_publish_before_recovery(session_factory, users):
    from techresearch.evidence import save_report

    co = Coordinator(session_factory)
    task = co.create(users[0], "过期保护", "")
    token = co.claim(task["id"])
    with session_factory.begin() as session:
        session.get(Research, task["id"]).lease_until = now() - timedelta(seconds=1)
    with pytest.raises(RuntimeError, match="执行权"):
        save_report(session_factory, task["id"], {}, "md", "html", lease_token=token)


def test_api_creation_commits_task_event_outbox_and_enforces_quota(session_factory, tmp_path):
    from uuid import uuid4

    from techresearch.api import create_app
    from techresearch.config import Settings
    from techresearch.storage import Event

    app = create_app(
        Settings(data_dir=str(tmp_path), dashscope_api_key="test-only", tavily_api_key="test-only"),
        session_factory,
    )
    # Only enqueue into the real test database; no remote call or worker is run.
    with TestClient(app) as client:
        registration = client.post(
            "/api/v1/auth/register",
            json={"username": uuid4().hex, "password": "test-password-long-enough"},
        )
        headers = {"Authorization": "Bearer " + registration.json()["token"]}
        ids = []
        for _ in range(3):
            result = client.post(
                "/api/v1/researches", headers=headers, json={"question": "比较检索方案"}
            )
            assert result.status_code == 200, result.text
            ids.append(result.json()["id"])
        assert (
            client.post(
                "/api/v1/researches", headers=headers, json={"question": "第四个任务"}
            ).status_code
            == 429
        )
        assert {
            row["id"] for row in client.get("/api/v1/researches", headers=headers).json()
        } == set(ids)
        with session_factory() as session:
            for key in ids:
                assert session.get(Research, key).status == "queued"
                assert session.scalar(select(Event).where(Event.research_id == key))
                assert session.scalar(select(Outbox).where(Outbox.research_id == key))


def test_real_postgres_checkpoint_survives_new_runner_and_publishes_report(
    session_factory, users, tmp_path
):
    import asyncio
    import json
    import sys

    from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

    from techresearch.config import Settings
    from techresearch.retrieval import Library
    from techresearch.runtime import execute_research
    from techresearch.schemas import (
        Evidence,
        Finding,
        Plan,
        PlanDecision,
        ReportDraft,
        SubQuestion,
        ToolSelection,
    )

    class FixtureModel:
        calls = []

        async def embed(self, texts):
            return [[1.0] + [0.0] * 1023 for _ in texts]

        async def rerank(self, query, documents):
            return [(i, 1.0) for i in range(len(documents))]

        async def generate(self, system, prompt, schema):
            if schema is PlanDecision:
                return PlanDecision(
                    plan=Plan(
                        goal="查询",
                        required_points=["过滤"],
                        questions=[SubQuestion(id="q", question="过滤")],
                    )
                )
            if schema is ToolSelection:
                return ToolSelection(tools=["local"], query="过滤")
            if schema is Finding:
                hit = json.loads(prompt.split("\n资料：")[1])[0]
                return Finding(
                    summary="支持过滤",
                    covered_points=["过滤"],
                    evidence=[
                        Evidence(
                            chunk_id=hit["chunk_id"],
                            version_id=hit["version_id"],
                            quote=hit["text"],
                            start=hit["start"],
                            end=hit["end"],
                        )
                    ],
                )
            if schema is ReportDraft:
                checked = json.loads(prompt.split("\n核验结果：")[1])
                return ReportDraft(
                    conclusion="来源说明支持过滤[1]",
                    evidence=[Evidence.model_validate(checked["checks"][0]["evidence"])],
                    information_date="2026-11-21",
                )
            raise AssertionError(schema)

    url = str(session_factory.kw["bind"].url.render_as_string(hide_password=False))
    config = Settings(database_url=url, data_dir=str(tmp_path))
    co = Coordinator(session_factory)
    model = FixtureModel()

    async def run():
        await Library(session_factory, tmp_path).ingest(
            users[0], "local:checkpoint", "测试资料", "来源支持过滤。".encode(), "text/plain", model
        )
        task = co.create(users[0], "过滤怎么工作", "")
        async with AsyncPostgresSaver.from_conn_string(
            url.replace("postgresql+psycopg", "postgresql")
        ) as saver:
            await saver.setup()
        await execute_research(config, session_factory, task["id"], provider=model)
        planned = co.get(users[0], task["id"])
        assert planned["status"] == "awaiting_confirmation", planned
        co.confirm(users[0], task["id"], planned["plan_version"])
        # New saver and graph instance must read the interrupt persisted by the first.
        await execute_research(config, session_factory, task["id"], provider=model)
        result = co.get(users[0], task["id"])
        assert result["status"] == "completed", result

    with asyncio.Runner(
        loop_factory=asyncio.SelectorEventLoop
        if sys.platform == "win32"
        else asyncio.new_event_loop
    ) as runner:
        runner.run(run())
