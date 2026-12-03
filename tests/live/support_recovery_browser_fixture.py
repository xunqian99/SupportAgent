"""Opt-in B06 native-browser recovery fixture on real product HTTP and private PG.

Serve unchanged web/dist; only this loopback test process owns the controls and
transport faults. Models/vectors are scripted, worker task entry is called
directly, and no broker/model-quality/deployment acceptance is claimed.
Start only after pytest and the B06 component gates; never concurrently with DB
suites. POST /__b06_test__/shutdown after executions finish performs owned cleanup.
"""

import argparse
import asyncio
import hashlib
import json
import os
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar
from copy import deepcopy
from datetime import UTC, datetime
from pathlib import Path
from threading import Lock
from types import SimpleNamespace
from urllib.parse import parse_qs
from uuid import uuid4

import psycopg
import uvicorn
from fastapi import HTTPException
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from langgraph.checkpoint.postgres import PostgresSaver
from sqlalchemy import create_engine, inspect, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker

from techresearch.api import create_app, hash_password
from techresearch.config import Settings
from techresearch.storage import (
    Base,
    SupportCallReservation,
    SupportGraphOperation,
    SupportMessage,
    SupportResumeRequest,
    SupportRun,
    SupportRunAttempt,
    SupportRunEvent,
    User,
)
from techresearch.support.agent import SupportReActEngine
from techresearch.support.checkpoints import SupportGraphPersistence
from techresearch.support.events import ACTIVE, SupportEventStore
from techresearch.support.graph import build_support_graph
from techresearch.support.ingestion import IngestionService
from techresearch.support.reports import SupportReportService
from techresearch.support.retrieval import SupportRetrievalService
from techresearch.support.runtime import SupportRunRuntime
from techresearch.support.tokenization import DEFAULT_RESOURCE_DIR, QwenSizingCounter

ROOT = Path(__file__).resolve().parents[2]
PROFILE = {
    "model": "b06-unit-vector-v1",
    "dimensions": 1024,
    "profile_version": "b06-unit-vector-v1",
}
MANUAL = "# 浏览器恢复演练资料\n\n这是自建测试资料。已提交的资料观察可在原任务接续时复用；重新尝试创建新任务，不能把旧尝试和新尝试的回答片段直接拼接。\n"
ANSWERS = {
    "resume_old": "[浏览器夹具] 原运行第一次已保存的片段。",
    "resume_new": "[浏览器夹具] 接续时复用已提交的资料观察，回答属于新的尝试[D1]。",
    "retry_old": "[浏览器夹具] 父任务第一次已保存的片段。",
    "retry_new": "[浏览器夹具] 重新尝试创建新任务，回答不拼接父任务片段[D1]。",
    "timeout_old": "[浏览器夹具] 超时运行已经保存的片段，不是模型质量验收。",
}
FAILURE_MESSAGE = "B06 controlled stream loss; this is an explicit browser fixture"
GATE_ERROR = "B06 delayed old snapshot failure"
EXECUTION = ContextVar("b06_execution", default=None)
FIXTURE = None


def normalize(value):
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, (bytes, memoryview)):
        raw = bytes(value)
        return {"bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}
    if isinstance(value, dict):
        return {
            ("lease_token_sha256" if key == "lease_token" else key): hashlib.sha256(
                item.encode()
            ).hexdigest()
            if key == "lease_token" and item
            else normalize(item)
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [normalize(item) for item in value]
    return value


def write_json(path, value):
    with path.open("x", encoding="utf-8") as stream:
        json.dump(normalize(value), stream, ensure_ascii=False, indent=2)
        stream.write("\n")


def run_async(awaitable):
    factory = asyncio.SelectorEventLoop if sys.platform == "win32" else asyncio.new_event_loop
    with asyncio.Runner(loop_factory=factory) as runner:
        return runner.run(awaitable)


class FixtureStreamLoss(BaseException):
    """Deliberate test interruption; not a claimed real worker-process failure."""


class ScriptedProvider:
    def __init__(self, config):
        self.config = config

    async def embed(self, texts):
        FIXTURE.log("provider.embed", count=len(texts), profile=PROFILE)
        return [[1.0, *([0.0] * 1023)] for _ in texts]

    async def generate(self, system, prompt, schema):
        value = json.loads(prompt)
        observations = value["observations"]
        FIXTURE.log(
            "provider.generate",
            step=value["step"],
            question=value["question"],
            observation_ids=[
                item["observation_id"] for item in observations if item.get("observation_id")
            ],
        )
        if value["step"] == 1:
            return schema.model_validate(
                {"kind": "retrieve", "query": "浏览器恢复 接续 已提交 观察 重新尝试"}
            )
        assert any(
            item.get("kind") == "retrieval" and item.get("observation_id") for item in observations
        )
        return schema.model_validate(
            {"kind": "finish", "answer": "Only a fixture action; answer is streamed separately."}
        )

    async def stream_text(self, system, prompt):
        value = json.loads(prompt)
        scenario = "resume" if "resume-parent" in value["question"] else "retry"
        assert any(item["id"] == "D1" for item in value["evidence_catalog"])
        FIXTURE.log(
            "provider.stream",
            scenario=scenario,
            evidence_ids=[item["id"] for item in value["evidence_catalog"]],
        )
        if (EXECUTION.get() or {}).get("phase") == "seed":
            yield ANSWERS[scenario + "_old"]
            raise FixtureStreamLoss()
        yield ANSWERS[scenario + "_new"]


class LoggedRetrieval(SupportRetrievalService):
    def __init__(self, sessions):
        super().__init__(sessions, profile=PROFILE)

    async def search(self, *args, **kwargs):
        FIXTURE.log("retrieval.search", scheme=kwargs.get("scheme"), profile=PROFILE)
        hits = await super().search(*args, **kwargs)
        FIXTURE.log("retrieval.completed", chunk_ids=[hit["chunk_id"] for hit in hits])
        return hits


class RecoveryTransport:
    """Finite real HTTP faults around the actual, unmodified application routes."""

    def __init__(self, app, fixture):
        self.app, self.fixture = app, fixture

    async def capture(self, scope, receive):
        messages = []

        async def save(message):
            messages.append(message)

        await self.app(scope, receive, save)
        status = next(item["status"] for item in messages if item["type"] == "http.response.start")
        raw = b"".join(
            item.get("body", b"") for item in messages if item["type"] == "http.response.body"
        )
        return messages, status, raw

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        path = scope["path"]
        headers = dict(scope["headers"])
        bearer = headers.get(b"authorization", b"").startswith(b"Bearer ")
        snapshot = re.fullmatch(r"/api/v2/conversations/([^/]+)/snapshot", path)
        if scope["method"] == "GET" and snapshot:
            conversation_id = snapshot[1]
            self.fixture.snapshot_reads.append(
                {"conversation_id": conversation_id, "bearer_present": bearer}
            )
            gate = next(
                (
                    item
                    for item in self.fixture.gates.values()
                    if item["conversation_id"] == conversation_id and not item["claimed"]
                ),
                None,
            )
            if gate:
                gate["claimed"] = True  # Reserve before the first await/capture.
                messages, _status, _raw = await self.capture(scope, receive)
                gate["entered"] = True
                try:
                    await asyncio.wait_for(gate["event"].wait(), timeout=15)
                except TimeoutError:
                    gate["expired"] = True
                gate["released"] = True
                if gate["response_status"] == 503:
                    return await JSONResponse({"detail": GATE_ERROR}, status_code=503)(
                        scope, receive, send
                    )
                for message in messages:
                    await send(message)
                return
        action = re.fullmatch(r"/api/v2/runs/([^/]+)/(resume|retry|reports)", path)
        if scope["method"] == "POST" and action:
            raw = b""
            while True:
                item = await receive()
                raw += item.get("body", b"")
                if not item.get("more_body", False):
                    break
                if len(raw) > 16384:
                    raise ValueError("Fixture control body exceeded bounded size")
            request_body = json.loads(raw or b"{}")
            replayed = False

            async def replay_receive():
                nonlocal replayed
                if not replayed:
                    replayed = True
                    return {"type": "http.request", "body": raw, "more_body": False}
                return await receive()

            messages, status, response_body = await self.capture(scope, replay_receive)
            operation = "report" if action[2] == "reports" else action[2]
            accepted = json.loads(response_body) if response_body else None
            row = {
                "run_id": action[1],
                "operation": operation,
                "body": request_body,
                "bearer_present": bearer,
                "status": status,
                "accepted": accepted,
                "response_dropped": False,
                "at": datetime.now(UTC).isoformat(),
            }
            key = (operation, action[1])
            if status == 202 and self.fixture.lost_responses.get(key, 0):
                self.fixture.lost_responses[key] -= 1
                row["response_dropped"] = True
                self.fixture.requests.append(row)
                self.fixture.log("http.accepted_response_lost", **row)
                # The genuine product endpoint already committed. Send its real
                # 202 headers but truncate its JSON body, then close TCP.
                await send(next(item for item in messages if item["type"] == "http.response.start"))
                await send(
                    {
                        "type": "http.response.body",
                        "body": response_body[: max(1, len(response_body) // 2)],
                        "more_body": True,
                    }
                )
                await asyncio.sleep(0.05)
                raise ConnectionResetError("intentional B06 accepted-response transport loss")
            self.fixture.requests.append(row)
            self.fixture.log("http.control", **row)
            for message in messages:
                await send(message)
            return
        sse = re.fullmatch(r"/api/v2/runs/([^/]+)/events", path)
        if scope["method"] == "GET" and sse:
            run_id = sse[1]
            query = parse_qs(scope["query_string"].decode())
            row = {
                "run_id": run_id,
                "after_seq": int(query.get("after_seq", ["0"])[0]),
                "last_event_id": headers.get(b"last-event-id", b"0").decode(),
                "bearer_present": bearer,
                "delivered": [],
                "closed": False,
                "cut_after_finalized": False,
                "injected_status": None,
            }
            self.fixture.subscriptions.append(row)
            statuses = self.fixture.sse_statuses.get(run_id, [])
            if statuses:
                row["injected_status"] = statuses.pop(0)
                return await JSONResponse(
                    {"detail": "explicit B06 native HTTP transport fixture"},
                    status_code=row["injected_status"],
                )(scope, receive, send)
            carry = ""

            async def transport_send(message):
                nonlocal carry
                await send(message)
                carry += message.get("body", b"").decode("utf-8")
                while "\n\n" in carry:
                    block, carry = carry.split("\n\n", 1)
                    for line in block.splitlines():
                        if line.startswith("data: "):
                            value = json.loads(line[6:])
                            row["delivered"].append(
                                {key: value.get(key) for key in ("seq", "type", "attempt")}
                            )
                            if value[
                                "type"
                            ] == "message.finalized" and self.fixture.cut_finalized.get(run_id, 0):
                                self.fixture.cut_finalized[run_id] -= 1
                                row["cut_after_finalized"] = True
                                await asyncio.sleep(0.05)
                                raise ConnectionResetError(
                                    "intentional B06 SSE final-message transport loss"
                                )
                if message["type"] == "http.response.body" and not message.get("more_body", False):
                    row["closed"] = True

            return await self.app(scope, receive, transport_send)
        return await self.app(scope, receive, send)


class RecoveryFixture:
    def __init__(self, output, port):
        self.output, self.port = output, port
        base = make_url(os.environ["RESEARCH_TEST_DATABASE_URL"])
        if base.database != "research_test":
            raise ValueError("Only explicit RESEARCH_TEST_DATABASE_URL/research_test is allowed")
        self.base_url = base.difference_update_query(["options"])
        self.owner_tag = uuid4().hex
        self.schema = "b06_" + self.owner_tag
        self.url = self.base_url.update_query_dict(
            {"options": "-csearch_path=" + self.schema + ",public"}
        )
        self.engine = create_engine(
            self.url, connect_args={"connect_timeout": 5}, pool_pre_ping=True
        )
        self.sessions = sessionmaker(self.engine, expire_on_commit=False)
        self.schema_created = False
        self.owner = uuid4().hex
        self.username = "b06-browser-" + self.owner_tag[:12]
        self.password = "b06-only-" + uuid4().hex
        self.lock = Lock()
        self.log_file = (output / "fixture-events.jsonl").open("x", encoding="utf-8")
        self.requests, self.subscriptions, self.snapshot_reads, self.provider_events = (
            [],
            [],
            [],
            [],
        )
        self.lost_responses, self.sse_statuses, self.cut_finalized, self.gates = {}, {}, {}, {}
        self.cases, self.executions, self.futures = {}, {}, {}
        self.executor = ThreadPoolExecutor(max_workers=2)
        self.server = None
        self.config = Settings(
            _env_file=None,
            database_url=self.url.render_as_string(hide_password=False),
            redis_url="redis://127.0.0.1:1/0",
            dashscope_api_key="",
            tavily_api_key="",
            github_personal_access_token="",
            langfuse_public_key="",
            langfuse_secret_key="",
            support_environments=[],
            support_mcp_connections=[],
            chat_model="b06-scripted-chat-v1",
            embedding_model=PROFILE["model"],
            embedding_dimensions=1024,
            rerank_model="b06-no-rerank",
            model_base_url="https://fixture.invalid/no-network",
            data_dir=str(output / "raw"),
        )

    def log(self, kind, **detail):
        row = normalize(
            {
                "kind": kind,
                "at": datetime.now(UTC),
                "pid": os.getpid(),
                **(EXECUTION.get() or {}),
                **detail,
            }
        )
        with self.lock:
            self.log_file.write(json.dumps(row, ensure_ascii=False) + "\n")
            self.log_file.flush()
            if kind.startswith(("provider.", "retrieval.")):
                self.provider_events.append(row)

    def prepare(self):
        global FIXTURE
        FIXTURE = self
        if not (ROOT / "web/dist/index.html").is_file():
            raise RuntimeError(
                "Build the unchanged production web/dist before starting this fixture"
            )
        with psycopg.connect(
            self.base_url.set(drivername="postgresql").render_as_string(hide_password=False),
            autocommit=True,
            connect_timeout=5,
        ) as conn:
            assert conn.execute("SELECT current_database()").fetchone()[0] == "research_test"
            conn.execute(
                psycopg.sql.SQL("CREATE SCHEMA {} AUTHORIZATION CURRENT_USER").format(
                    psycopg.sql.Identifier(self.schema)
                )
            )
        self.schema_created = True
        write_json(
            self.output / "resources.json",
            {
                "driver_pid": os.getpid(),
                "owner_label": self.owner_tag,
                "schema": self.schema,
                "database": "research_test",
                "database_host": self.base_url.host,
                "database_port": self.base_url.port,
                "port": self.port,
                "output_dir": str(self.output),
            },
        )
        Base.metadata.create_all(
            self.engine.execution_options(schema_translate_map={None: self.schema})
        )
        assert set(Base.metadata.tables) <= set(
            inspect(self.engine).get_table_names(schema=self.schema)
        )
        private_saver = self.url.update_query_dict({"options": "-csearch_path=" + self.schema}).set(
            drivername="postgresql"
        )
        with PostgresSaver.from_conn_string(
            private_saver.render_as_string(hide_password=False)
        ) as saver:
            saver.setup()
        assert {
            "checkpoints",
            "checkpoint_writes",
            "checkpoint_blobs",
            "checkpoint_migrations",
        } <= set(inspect(self.engine).get_table_names(schema=self.schema))
        with self.sessions.begin() as session:
            session.add(
                User(
                    id=self.owner,
                    username=self.username,
                    password_hash=hash_password(self.password),
                )
            )
        self.store = SupportEventStore(self.sessions)
        self.counter = QwenSizingCounter.from_directory(DEFAULT_RESOURCE_DIR)
        ingestion = IngestionService(self.sessions, self.output / "sources", counter=self.counter)
        source = ingestion.create_job(
            self.owner,
            "self://b06/" + self.owner_tag,
            "浏览器恢复自建测试资料",
            MANUAL.encode(),
            "text/markdown",
            idempotency_key=self.owner_tag,
        )
        assert ingestion.run(source.id).status == "ready"
        index = run_async(
            LoggedRetrieval(self.sessions).index_version(
                self.owner, source.version_id, ScriptedProvider(self.config)
            )
        )
        self.source = {
            "version_id": source.version_id,
            "index": index,
            "raw_sha256": hashlib.sha256(MANUAL.encode()).hexdigest(),
        }
        write_json(self.output / "source-index.json", self.source)
        # Create transport-only queues first so the initial UI selects resume.
        for name, title in (
            ("timeout", "B06 超时正文导出"),
            ("conflict", "B06 连续409"),
            ("missing", "B06 不可访问404"),
            ("retry", "B06 重新尝试"),
            ("resume", "B06 恢复原运行"),
        ):
            made = self.store.append_user_message(
                self.owner,
                title,
                name + "-parent：请检索资料并说明任务接续和重新尝试的区别。",
                uuid4().hex,
            )
            self.cases[name] = {
                "title": title,
                "conversation_id": made["conversation_id"],
                "run_id": made["run_id"],
            }
            if name in {"resume", "retry"}:
                self.seed_failure(name)
            elif name == "timeout":
                self.seed_timeout()
        self.configure_worker()
        write_json(self.output / "initial-state.json", self.state())

    def seed_timeout(self):
        """Seed a product terminal event, not an elapsed-time/budget experiment."""
        run_id = self.cases["timeout"]["run_id"]
        claim = SupportRunRuntime(self.sessions).claim(self.owner, run_id)
        draft = self.store.ensure_assistant_message(
            self.owner, run_id, expected_attempt=claim.attempt, lease_token=claim.lease_token
        )
        self.store.append_message_delta(
            self.owner, run_id, draft["id"], ANSWERS["timeout_old"],
            expected_attempt=claim.attempt, lease_token=claim.lease_token,
        )
        self.store.append_event(
            self.owner, run_id, "run.timed_out",
            {"error": "TimeoutError", "message": "显式超时导出夹具", "code": "wall_budget_exceeded"},
            expected_attempt=claim.attempt, lease_token=claim.lease_token,
        )
        write_json(self.output / "timeout-seed.json", self.facts(run_id))

    def seed_failure(self, name):
        run_id = self.cases[name]["run_id"]
        runtime = SupportRunRuntime(self.sessions)
        claim = runtime.claim(self.owner, run_id)
        question, messages = runtime.load_question(self.owner, run_id, include_history=True)
        product = SupportReActEngine(
            ScriptedProvider(self.config),
            LoggedRetrieval(self.sessions),
            object(),
            owner_id=self.owner,
            counter=self.counter,
            persistence=SupportGraphPersistence(self.sessions, claim),
        )
        context = EXECUTION.set({"phase": "seed", "run_id": run_id})
        try:
            try:
                run_async(runtime.execute(claim, product, question, messages=messages))
            except FixtureStreamLoss:
                self.store.append_event(
                    self.owner,
                    run_id,
                    "run.failed",
                    {"error": "FixtureStreamLoss", "message": FAILURE_MESSAGE},
                    expected_attempt=claim.attempt,
                    lease_token=claim.lease_token,
                )
            else:
                raise AssertionError("Seed did not reach the explicit interrupted stream")
        finally:
            EXECUTION.reset(context)
        current = self.facts(run_id)
        assert current["run"]["status"] == "failed" and current["run"]["graph_checkpoint_id"]
        assert any(
            item["role"] == "assistant"
            and item["status"] == "partial"
            and item["content"] == ANSWERS[name + "_old"]
            for item in current["messages"]
        )
        with PostgresSaver.from_conn_string(
            self.url.set(drivername="postgresql").render_as_string(hide_password=False)
        ) as saver:
            config = {
                "configurable": {
                    "thread_id": current["run"]["graph_thread_id"],
                    "checkpoint_ns": "",
                    "checkpoint_id": current["run"]["graph_checkpoint_id"],
                }
            }
            saved = build_support_graph(SimpleNamespace(), checkpointer=saver).get_state(config)
            assert saved.next, "Seeded partial graph ended and would not be resumable"
        write_json(self.output / (name + "-seed.json"), current)

    def configure_worker(self):
        # These environment assignments and adapters exist only in this process.
        for key in (
            "DASHSCOPE_API_KEY",
            "TAVILY_API_KEY",
            "GITHUB_PERSONAL_ACCESS_TOKEN",
            "LANGFUSE_PUBLIC_KEY",
            "LANGFUSE_SECRET_KEY",
        ):
            os.environ[key] = ""
        os.environ.update(
            DATABASE_URL=self.config.database_url,
            REDIS_URL=self.config.redis_url,
            SUPPORT_ENVIRONMENTS="[]",
            SUPPORT_MCP_CONNECTIONS="[]",
        )
        from techresearch import worker

        worker.config = self.config
        worker.settings = lambda: self.config
        worker.make_sessions = lambda config: self.sessions
        worker.Bailian = ScriptedProvider
        worker.SupportRetrievalService = LoggedRetrieval
        self.worker = worker

    def facts(self, run_id):
        with self.sessions() as session:
            run = session.get(SupportRun, run_id)
            assert run is not None

            def row(value):
                return {
                    column.name: getattr(value, column.name) for column in value.__table__.columns
                }

            result = {"run": row(run)}
            for key, model, ordering in (
                ("events", SupportRunEvent, SupportRunEvent.seq),
                ("messages", SupportMessage, SupportMessage.created_at),
                ("attempts", SupportRunAttempt, SupportRunAttempt.attempt),
                ("calls", SupportCallReservation, SupportCallReservation.reserved_at),
                ("operations", SupportGraphOperation, SupportGraphOperation.operation_key),
                ("resume_requests", SupportResumeRequest, SupportResumeRequest.accepted_at),
            ):
                result[key] = [
                    row(item)
                    for item in session.scalars(
                        select(model).where(model.run_id == run_id).order_by(ordering)
                    )
                ]
            result["children"] = [
                row(item)
                for item in session.scalars(
                    select(SupportRun)
                    .where(SupportRun.parent_run_id == run_id)
                    .order_by(SupportRun.created_at)
                )
            ]
            result["checkpoints"] = [
                dict(item)
                for item in session.execute(
                    text(
                        "SELECT thread_id, checkpoint_id, metadata FROM checkpoints WHERE thread_id LIKE :prefix ORDER BY thread_id, checkpoint_id"
                    ),
                    {"prefix": f"support:{self.owner}:{run_id}:%"},
                ).mappings()
            ]
            return normalize(result)

    def state(self):
        cases, reports = {}, {}
        for name, case in self.cases.items():
            fact = self.facts(case["run_id"])
            cases[name] = {
                **case,
                **fact,
                "snapshot": self.store.snapshot(self.owner, case["conversation_id"]),
            }
            for run_id in [case["run_id"], *[item["id"] for item in fact["children"]]]:
                reports[run_id] = SupportReportService(self.sessions).list_reports(
                    self.owner, run_id
                )
        return normalize(
            {
                "scope": __doc__.strip(),
                "output_dir": self.output.as_posix(),
                "schema": self.schema,
                "username": self.username,
                "password": self.password,
                "answers": ANSWERS,
                "failure_message": FAILURE_MESSAGE,
                "gate_error": GATE_ERROR,
                "source": self.source,
                "cases": cases,
                "reports": reports,
                "requests": deepcopy(self.requests),
                "subscriptions": deepcopy(self.subscriptions),
                "snapshot_reads": deepcopy(self.snapshot_reads),
                "provider_events": deepcopy(self.provider_events),
                "gates": [
                    {key: value for key, value in gate.items() if key != "event"}
                    for gate in self.gates.values()
                ],
                "executions": deepcopy(self.executions),
            }
        )

    def known_run(self, run_id):
        with self.sessions() as session:
            run = session.get(SupportRun, run_id)
            known_conversations = {item["conversation_id"] for item in self.cases.values()}
            return run is not None and run.conversation_id in known_conversations

    def execute(self, run_id):
        context = EXECUTION.set({"phase": "execute", "run_id": run_id})
        self.executions[run_id] = {"status": "running", "started_at": datetime.now(UTC).isoformat()}
        try:
            result = self.worker.support_run.run(run_id)
            self.executions[run_id].update(status="finished", result=result)
            write_json(
                self.output / ("execution-" + run_id + "-" + uuid4().hex[:8] + ".json"),
                self.facts(run_id),
            )
        except Exception as exc:
            self.executions[run_id].update(status="failed", error_type=type(exc).__name__)
            self.log("worker.error", error_type=type(exc).__name__)
        finally:
            EXECUTION.reset(context)

    def application(self):
        app = create_app(self.config, self.sessions)

        @app.get("/__b06_test__/state")
        def fixture_state():
            return self.state()

        @app.post("/__b06_test__/execute", status_code=202)
        def fixture_execute(body: dict):
            run_id = body.get("run_id")
            if not isinstance(run_id, str) or not self.known_run(run_id):
                raise HTTPException(404, "Unknown fixture run")
            with self.lock:
                if run_id in self.futures:
                    raise HTTPException(409, "Fixture execution already requested")
                self.futures[run_id] = self.executor.submit(self.execute, run_id)
            return {"scheduled": True, "run_id": run_id, "broker_acceptance": False}

        @app.post("/__b06_test__/arm")
        def fixture_arm(body: dict):
            run_id, kind = body.get("run_id"), body.get("kind")
            if not isinstance(run_id, str) or not self.known_run(run_id):
                raise HTTPException(404, "Unknown fixture run")
            if kind == "lost_control_response" and body.get("operation") in {"resume", "retry"}:
                self.lost_responses[(body["operation"], run_id)] = 1
            elif kind == "cut_finalized":
                self.cut_finalized[run_id] = 1
            elif kind == "sse_statuses" and body.get("statuses") in ([409, 409, 409], [404]):
                self.sse_statuses[run_id] = list(body["statuses"])
            else:
                raise HTTPException(422, "Unsupported bounded transport fault")
            return {"armed": True}

        @app.post("/__b06_test__/gate")
        async def fixture_gate(body: dict):
            if body.get("conversation_id") not in {
                item["conversation_id"] for item in self.cases.values()
            } or body.get("response_status") not in {200, 503}:
                raise HTTPException(422, "Unknown fixture response gate")
            key = uuid4().hex
            self.gates[key] = {
                "id": key,
                "conversation_id": body["conversation_id"],
                "response_status": body["response_status"],
                "event": asyncio.Event(),
                "claimed": False,
                "entered": False,
                "released": False,
                "expired": False,
            }
            return {"id": key}

        @app.post("/__b06_test__/release")
        async def fixture_release(body: dict):
            gate = self.gates.get(body.get("id"))
            if gate is None:
                raise HTTPException(404, "Unknown response gate")
            gate["event"].set()
            return {"released": True}

        @app.post("/__b06_test__/record")
        def fixture_record(body: dict):
            phase = body.get("phase")
            if phase not in {"core", "transport", "epoch"}:
                raise HTTPException(422, "Unknown evidence phase")
            name = "browser-evidence-" + phase + "-" + uuid4().hex + ".json"
            write_json(self.output / name, body)
            return {"recorded": True, "path": name}

        @app.post("/__b06_test__/shutdown")
        async def fixture_shutdown():
            if any(not item.done() for item in self.futures.values()):
                raise HTTPException(409, "Wait for owned worker task entries to finish")
            write_json(self.output / ("before-shutdown-" + uuid4().hex + ".json"), self.state())
            for gate in self.gates.values():
                gate["event"].set()
            for case in self.cases.values():
                snapshot = self.store.snapshot(self.owner, case["conversation_id"])
                for run in snapshot["runs"]:
                    if run["status"] in ACTIVE:
                        self.store.cancel(self.owner, run["id"])
            self.server.should_exit = True
            return {"shutdown_requested": True, "cleanup_after_server_exit": True}

        app.mount(
            "/", StaticFiles(directory=ROOT / "web/dist", html=True), name="unchanged-product-web"
        )
        return RecoveryTransport(app, self)

    def cleanup(self):
        errors = []
        try:
            if self.cases:
                write_json(self.output / ("final-state-" + uuid4().hex + ".json"), self.state())
        except Exception as exc:
            errors.append({"step": "freeze", "error_type": type(exc).__name__})
        workers_done = all(item.done() for item in self.futures.values())
        self.executor.shutdown(wait=workers_done, cancel_futures=True)
        self.engine.dispose()
        schema_removed = False
        if self.schema_created and workers_done:
            try:
                assert (
                    re.fullmatch(r"b06_[0-9a-f]{32}", self.schema)
                    and self.schema == "b06_" + self.owner_tag
                )
                with psycopg.connect(
                    self.base_url.set(drivername="postgresql").render_as_string(
                        hide_password=False
                    ),
                    autocommit=True,
                    connect_timeout=5,
                ) as conn:
                    assert (
                        conn.execute("SELECT current_database()").fetchone()[0] == "research_test"
                    )
                    conn.execute("SET lock_timeout='2s'")
                    conn.execute(
                        psycopg.sql.SQL("DROP SCHEMA {} CASCADE").format(
                            psycopg.sql.Identifier(self.schema)
                        )
                    )
                    assert not conn.execute(
                        "SELECT 1 FROM pg_namespace WHERE nspname=%s", (self.schema,)
                    ).fetchone()
                    schema_removed = True
            except Exception as exc:
                errors.append({"step": "owned_schema", "error_type": type(exc).__name__})
        elif self.schema_created:
            errors.append({"step": "owned_schema", "error_type": "OwnedWorkerStillActive"})
        self.log_file.close()
        write_json(
            self.output / "cleanup.json",
            {
                "schema": self.schema,
                "owner_label": self.owner_tag,
                "schema_removed": schema_removed,
                "owned_workers_done": workers_done,
                "errors": errors,
                "public_touched": False,
            },
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--port", type=int, default=18112)
    parser.add_argument("--output-dir", type=Path)
    args = parser.parse_args()
    if not args.execute:
        parser.error("Isolated PG/HTTP fixture requires --execute")
    if not 1 <= args.port <= 65535:
        parser.error("port must be 1..65535")
    if "RESEARCH_TEST_DATABASE_URL" not in os.environ:
        parser.error(
            "Explicit RESEARCH_TEST_DATABASE_URL is required; no demo/default database fallback"
        )
    output_root = (ROOT / "output/playwright").resolve()
    output = (
        args.output_dir
        or output_root
        / (
            "support-b06-recovery-"
            + datetime.now(UTC).strftime("%Y%m%dT%H%M%S")
            + "-"
            + uuid4().hex[:8]
        )
    ).resolve()
    if not output.is_relative_to(output_root) or output == output_root:
        parser.error("Use a new directory inside output/playwright")
    output.mkdir(parents=True, exist_ok=False)
    fixture = RecoveryFixture(output, args.port)
    try:
        fixture.prepare()
        server = uvicorn.Server(
            uvicorn.Config(
                fixture.application(),
                host="127.0.0.1",
                port=args.port,
                log_level="warning",
                timeout_graceful_shutdown=5,
            )
        )
        fixture.server = server
        print(
            json.dumps(
                {
                    "url": f"http://127.0.0.1:{args.port}",
                    "state": "/__b06_test__/state",
                    "output_dir": output.as_posix(),
                    "scope": __doc__.strip(),
                },
                ensure_ascii=False,
            ),
            flush=True,
        )
        server.run()
    finally:
        fixture.cleanup()


if __name__ == "__main__":
    raise SystemExit(main())
