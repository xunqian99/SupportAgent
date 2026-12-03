"""Opt-in F2b real Redis/Celery/PG process-loss acceptance.

The provider and vectors are explicit test fixtures; this is not model quality,
MCP, migration, browser or production deployment acceptance. Run after pytest,
never concurrently. Every business assertion is written here before the worker
fixture. The driver owns only its child processes, Redis and f2b_<uuid> schema.
"""

import argparse
import asyncio
import base64
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import psycopg
from langgraph.checkpoint.postgres import PostgresSaver
from redis import Redis
from sqlalchemy import create_engine, func, inspect, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker

from techresearch.storage import (
    Base,
    SupportCallReservation,
    SupportGraphOperation,
    SupportMessage,
    SupportRun,
    SupportRunAttempt,
    SupportRunEvent,
    SupportRunOutbox,
    User,
)
from techresearch.support.events import SupportEventStore
from techresearch.support.ingestion import IngestionService
from techresearch.support.reports import SupportReportService
from techresearch.support.retrieval import SupportRetrievalService
from techresearch.support.tokenization import DEFAULT_RESOURCE_DIR, QwenSizingCounter

PROJECT_ROOT = Path(__file__).resolve().parents[2]
FIXTURE_SCRIPT = Path(__file__).with_name("support_broker_worker_fixture.py")
MANUAL = "# 进程故障演练资料\n\n这是自建测试资料。已提交的资料观察应在任务接续时复用；队列重复投递本身不证明任务被重复执行。\n"
TABLES = {
    "attempts": SupportRunAttempt,
    "calls": SupportCallReservation,
    "operations": SupportGraphOperation,
    "outbox": SupportRunOutbox,
    "events": SupportRunEvent,
    "messages": SupportMessage,
}


def json_value(value):
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, (bytes, memoryview)):
        raw = bytes(value)
        return {"bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}
    raise TypeError(type(value).__name__)


def safe_record(value):
    if isinstance(value, dict):
        return {
            ("lease_token_sha256" if key == "lease_token" else key): hashlib.sha256(
                item.encode()
            ).hexdigest()
            if key == "lease_token" and item
            else safe_record(item)
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [safe_record(item) for item in value]
    return value


def write_json(path, value):
    with path.open("x", encoding="utf-8") as output:
        json.dump(safe_record(value), output, ensure_ascii=False, indent=2, default=json_value)
        output.write("\n")


@dataclass
class Child:
    name: str
    process: subprocess.Popen
    log: object
    expected_alive: bool = True


class FaultAcceptance:
    def __init__(self, output):
        self.output = output
        self.owner_tag = uuid4().hex
        self.schema = "f2b_" + self.owner_tag
        base = make_url(
            os.getenv(
                "RESEARCH_TEST_DATABASE_URL",
                "postgresql+psycopg://research:research@127.0.0.1:15434/research_test",
            )
        )
        if base.database != "research_test":
            raise ValueError("Only research_test is permitted")
        # Do not inherit a caller's search_path and accidentally operate on public.
        self.base_url = base.difference_update_query(["options"])
        self.url = self.base_url.update_query_dict(
            {"options": "-csearch_path=" + self.schema + ",public"}
        )
        self.database = create_engine(self.url, connect_args={"connect_timeout": 5})
        self.sessions = sessionmaker(self.database, expire_on_commit=False)
        self.execution_queue = "f2b_exec_" + self.owner_tag
        self.control_queue = "f2b_control_" + self.owner_tag
        self.redis_url = "redis://127.0.0.1:15435/0"
        self.redis = Redis.from_url(self.redis_url, socket_connect_timeout=1, socket_timeout=1)
        self.container_id = None
        self.container_stopped = False
        self.schema_created = False
        self.children = {}
        self.cases = {}
        self.processes_log = (self.output / "processes.jsonl").open("x", encoding="utf-8")
        self.record = {
            "checked_at": datetime.now(UTC),
            "status": "running",
            "scope": __doc__.strip(),
            "model_adapter": "ScriptedProvider in tests/live only",
            "model_calls_real": False,
            "vector_profile": "f2b-unit-vector-v1 (1024 dimensions)",
            "schema": self.schema,
            "database": "research_test",
            "database_port": base.port,
            "queues": {"execution": self.execution_queue, "control": self.control_queue},
            "stages": [],
            "process_exits": [],
            "cleanup": {},
        }
        self.stage = "preparation"

    def progress(self, message, **detail):
        print(
            json.dumps(
                {"stage": self.stage, "message": message, **detail},
                ensure_ascii=False,
                default=json_value,
            ),
            flush=True,
        )

    def env(self):
        return {
            **os.environ,
            "DATABASE_URL": self.url.render_as_string(hide_password=False),
            "RESEARCH_TEST_DATABASE_URL": self.url.render_as_string(hide_password=False),
            "REDIS_URL": self.redis_url,
            "DASHSCOPE_API_KEY": "",
            "TAVILY_API_KEY": "",
            "GITHUB_PERSONAL_ACCESS_TOKEN": "",
            "LANGFUSE_PUBLIC_KEY": "",
            "LANGFUSE_SECRET_KEY": "",
            "SUPPORT_ENVIRONMENTS": "[]",
            "SUPPORT_MCP_CONNECTIONS": "[]",
            "PYTHONUTF8": "1",
            "PYTHONUNBUFFERED": "1",
        }

    def docker(self, *arguments, check=True):
        result = subprocess.run(["docker", *arguments], capture_output=True, text=True, timeout=30)
        if check and result.returncode:
            raise RuntimeError("docker_command_failed:" + arguments[0])
        return result

    def prepare(self):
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
        with self.database.begin() as connection:
            assert connection.exec_driver_sql("SELECT current_schema()").scalar_one() == self.schema
            # The prior isolated suites prepare vector in public. No extension or
            # migration changes belong to this process-fault acceptance.
            assert (
                connection.exec_driver_sql(
                    "SELECT count(*) FROM pg_extension WHERE extname='vector'"
                ).scalar_one()
                == 1
            )
        # public has same-named suite tables: unqualified has_table can see
        # them and skip DDL. Explicit schema translation prevents that shortcut.
        Base.metadata.create_all(
            self.database.execution_options(schema_translate_map={None: self.schema})
        )
        assert set(Base.metadata.tables) <= set(
            inspect(self.database).get_table_names(schema=self.schema)
        )
        # IF NOT EXISTS in the official saver would also see public. Its setup
        # connection deliberately sees only the new private schema; runtime
        # connections then use private,public for pgvector and all native SQL.
        saver_url = (
            self.url.update_query_dict({"options": "-csearch_path=" + self.schema})
            .set(drivername="postgresql")
            .render_as_string(hide_password=False)
        )
        with PostgresSaver.from_conn_string(saver_url) as saver:
            saver.setup()
        assert {
            "checkpoint_migrations",
            "checkpoints",
            "checkpoint_writes",
            "checkpoint_blobs",
        } <= set(inspect(self.database).get_table_names(schema=self.schema))
        name = "support-f2b-redis-" + self.owner_tag[:12]
        result = self.docker(
            "run",
            "--detach",
            "--rm",
            "--pull=never",
            "--name",
            name,
            "--label",
            "techresearch.acceptance_owner=" + self.owner_tag,
            "--publish",
            "127.0.0.1:15435:6379",
            "redis:7-alpine",
            "redis-server",
            "--save",
            "",
            "--appendonly",
            "no",
        )
        self.container_id = result.stdout.strip()
        self.record["redis"] = {
            "id": self.container_id,
            "name": name,
            "owner_label": self.owner_tag,
            "port": 15435,
        }
        write_json(
            self.output / "resources.json",
            {
                "created_at": datetime.now(UTC),
                "driver_pid": os.getpid(),
                "owner_label": self.owner_tag,
                "schema": self.schema,
                "database": "research_test",
                "database_host": self.base_url.host,
                "database_port": self.base_url.port,
                "redis_container_id": self.container_id,
                "redis_owner_label": self.owner_tag,
                "redis_port": 15435,
                "execution_queue": self.execution_queue,
                "control_queue": self.control_queue,
            },
        )
        self.wait(
            "isolated Redis ready", lambda: self.redis.ping(), seconds=15, retry_connections=True
        )
        self.owner = uuid4().hex
        with self.sessions.begin() as session:
            session.add(
                User(
                    id=self.owner,
                    username="f2b-" + self.owner,
                    password_hash="explicit-live-fixture-not-a-login",
                )
            )
        self.store = SupportEventStore(self.sessions)
        self.prepare_source()
        self.record["stages"].append(
            {"stage": "preparation", "status": "passed", "schema_ddl_is_migration_proof": False}
        )

    def prepare_source(self):
        from support_broker_worker_fixture import FIXTURE_PROFILE, ScriptedProvider

        counter = QwenSizingCounter.from_directory(DEFAULT_RESOURCE_DIR)
        service = IngestionService(self.sessions, self.output / "sources", counter=counter)
        job = service.create_job(
            self.owner,
            "self://f2b/" + self.owner_tag,
            "自建进程故障演练资料",
            MANUAL.encode(),
            "text/markdown",
            idempotency_key=self.owner_tag,
        )
        parsed = service.run(job.id)
        assert parsed.status == "ready" and parsed.stage == "completed"
        index = asyncio.run(
            SupportRetrievalService(self.sessions, profile=FIXTURE_PROFILE).index_version(
                self.owner, job.version_id, ScriptedProvider(None)
            )
        )
        assert index["indexed_chunk_count"] >= 1
        write_json(
            self.output / "source-index.json",
            {
                "job_id": job.id,
                "version_id": job.version_id,
                "raw_sha256": hashlib.sha256(MANUAL.encode()).hexdigest(),
                "index": index,
                "tokenizer_id": counter.tokenizer_id,
            },
        )

    def start(self, name, *, mode="worker", worker_queue="execution", hold="none"):
        assert name not in self.children and re.fullmatch(r"[A-Za-z0-9_-]+", name)
        log = (self.output / (name + ".stdout.log")).open("x", encoding="utf-8")
        child_env = self.env()
        child_python = sys.executable
        if sys.platform == "win32":
            # CPython's venv redirector can create another PID. Launch the base
            # binary directly while retaining the verified venv import path.
            child_python = sys._base_executable
            child_env["__PYVENV_LAUNCHER__"] = sys.executable
        args = [
            child_python,
            "-X",
            "utf8",
            str(FIXTURE_SCRIPT),
            "--mode",
            mode,
            "--execution-queue",
            self.execution_queue,
            "--control-queue",
            self.control_queue,
            "--worker-queue",
            worker_queue,
            "--hold",
            hold,
            "--name",
            name,
            "--output-dir",
            str(self.output),
        ]
        try:
            process = subprocess.Popen(
                args,
                cwd=PROJECT_ROOT,
                env=child_env,
                stdout=log,
                stderr=log,
                creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
            )
        except Exception:
            log.close()
            raise
        child = Child(name, process, log, mode != "producer" or hold != "none")
        self.children[name] = child
        self.record_process(name, process, mode)
        if mode == "worker":
            handshake = self.wait(
                "worker ready: " + name, lambda: self.events(name, "worker.ready"), seconds=30
            )[-1]
        elif mode == "beat":
            handshake = self.wait(
                "beat ready", lambda: self.events(name, "beat.starting"), seconds=20
            )[-1]
        else:
            # The existing fixture.started event is the producer-started
            # handshake; require its role and actual interpreter PID.
            handshake = self.wait(
                "producer started: " + name,
                lambda: [
                    row
                    for row in self.events(name, "fixture.started")
                    if row.get("mode") == "producer"
                ],
                seconds=20,
            )[-1]
        self.record.setdefault("pid_handshakes", []).append(
            {
                "name": name,
                "mode": mode,
                "source_event": handshake["kind"],
                "popen_pid": process.pid,
                "reported_pid": handshake["pid"],
                "matched": handshake["pid"] == process.pid,
                "base_binary_with_venv_launcher": sys.platform == "win32",
            }
        )
        assert handshake["pid"] == process.pid, "Child interpreter PID differs from owned Popen PID"
        return child

    def record_process(self, name, process, mode):
        self.processes_log.write(
            json.dumps(
                {
                    "started_at": datetime.now(UTC).isoformat(),
                    "pid": process.pid,
                    "name": name,
                    "mode": mode,
                    "driver_pid": os.getpid(),
                }
            )
            + "\n"
        )
        self.processes_log.flush()
        os.fsync(self.processes_log.fileno())

    def events(self, name=None, kind=None, run_id=None):
        paths = (
            [self.output / (name + ".events.jsonl")]
            if name
            else sorted(self.output.glob("*.events.jsonl"))
        )
        rows = []
        for path in paths:
            if not path.exists():
                continue
            for line in path.read_text(encoding="utf-8").splitlines():
                try:
                    row = json.loads(line)
                except json.JSONDecodeError:
                    continue  # The next poll reads an in-progress final line.
                if (kind is None or row["kind"] == kind) and (
                    run_id is None or row.get("run_id") == run_id
                ):
                    rows.append(row)
        return rows

    def wait(self, description, condition, *, seconds=30, retry_connections=False, guard=None):
        deadline = time.monotonic() + seconds
        due = time.monotonic() + 10
        while True:
            for child in self.children.values():
                if child.expected_alive and child.process.poll() is not None:
                    raise RuntimeError("unexpected_process_exit:" + child.name)
            if guard is not None:
                guard()
            try:
                result = condition()
            except Exception as exc:
                if not retry_connections or type(exc).__module__.split(".")[0] != "redis":
                    raise
                result = False
            if result:
                return result
            if time.monotonic() >= deadline:
                raise TimeoutError(description)
            if time.monotonic() >= due:
                self.progress("waiting: " + description)
                due = time.monotonic() + 10
            time.sleep(0.2)

    def kill(self, name, *, reason):
        child = self.children[name]
        assert child.process.poll() is None, "Process already exited before intended fault: " + name
        child.expected_alive = False
        child.process.kill()
        code = child.process.wait(timeout=10)
        assert child.process.poll() is not None
        fact = {
            "name": name,
            "pid": child.process.pid,
            "exit_code": code,
            "reason": reason,
            "observed_at": self.db_time(),
        }
        self.record["process_exits"].append(fact)
        return fact

    def db_time(self):
        with self.database.connect() as connection:
            return connection.scalar(select(func.clock_timestamp()))

    def facts(self, run_id):
        # Freeze a coherent MVCC snapshot; the clock is an actual DB reading.
        with (
            self.database.connect().execution_options(
                isolation_level="REPEATABLE READ"
            ) as connection,
            connection.begin(),
        ):
            run = dict(
                connection.execute(select(SupportRun.__table__).where(SupportRun.id == run_id))
                .mappings()
                .one()
            )
            data = {"db_time": connection.scalar(select(func.clock_timestamp())), "run": run}
            for name, model in TABLES.items():
                table = model.__table__
                ordering = [table.c.seq] if name == "events" else list(table.primary_key.columns)
                rows = connection.execute(
                    select(table).where(table.c.run_id == run_id).order_by(*ordering)
                ).mappings()
                data[name] = [dict(row) for row in rows]
            data["checkpoints"] = [
                dict(row)
                for row in connection.execute(
                    text(
                        "SELECT * FROM checkpoints WHERE thread_id LIKE :prefix ORDER BY thread_id, checkpoint_id"
                    ),
                    {"prefix": f"support:{self.owner}:{run_id}:%"},
                ).mappings()
            ]
            data["checkpoint_writes"] = [
                dict(row)
                for row in connection.execute(
                    text(
                        "SELECT * FROM checkpoint_writes WHERE thread_id LIKE :prefix ORDER BY thread_id, checkpoint_id, task_id, idx"
                    ),
                    {"prefix": f"support:{self.owner}:{run_id}:%"},
                ).mappings()
            ]
            data["checkpoint_blobs"] = [
                dict(row)
                for row in connection.execute(
                    text(
                        "SELECT * FROM checkpoint_blobs WHERE thread_id LIKE :prefix ORDER BY thread_id, checkpoint_ns, channel, version"
                    ),
                    {"prefix": f"support:{self.owner}:{run_id}:%"},
                ).mappings()
            ]
            return data

    def create_case(self, label, **limits):
        made = self.store.append_user_message(
            self.owner,
            "F2b " + label,
            "F2b case "
            + label
            + "：请检索进程故障演练资料，说明任务接续时怎样对待已经提交的观察。",
            uuid4().hex,
        )
        with self.sessions.begin() as session:
            run = session.get(SupportRun, made["run_id"])
            assert run.status == "queued" and run.first_started_at is None
            for key, value in limits.items():
                assert key in {"max_decisions", "max_attempts", "max_wall_ms", "max_active_ms"}
                setattr(run, key, value)
        self.cases[label] = made
        write_json(self.output / (label + "-accepted.json"), self.facts(made["run_id"]))
        return made["run_id"]

    def publish(self, name):
        child = self.start(name, mode="producer")
        self.wait("producer exit: " + name, lambda: child.process.poll() is not None, seconds=20)
        assert child.process.returncode == 0
        assert self.events(name, "producer.completed")

    def queue_metadata(self):
        messages = []
        for raw in self.redis.lrange(self.execution_queue, 0, -1):
            item = json.loads(raw)
            args = json.loads(base64.b64decode(item["body"]))[0]
            messages.append(
                {"id": item["headers"]["id"], "task": item["headers"]["task"], "args": args}
            )
        return messages

    def held(self, run_id, phase):
        events = self.events(kind="provider.hold", run_id=run_id)
        return [row for row in events if row["phase"] == phase]

    def retrieval_observation(self, fact):
        return [
            row["payload"]
            for row in fact["events"]
            if row["type"] == "observation.recorded" and row["payload"].get("kind") == "retrieval"
        ]

    def freeze(self, label, suffix):
        made = self.cases[label]
        fact = self.facts(made["run_id"])
        write_json(self.output / (label + "-" + suffix + ".json"), fact)
        if fact["run"]["status"] in {
            "completed",
            "partial",
            "failed",
            "cancelled",
            "timed_out",
            "awaiting_input",
        }:
            report = SupportReportService(self.sessions).create(
                self.owner, made["run_id"], "f2b:" + suffix
            )
            write_json(self.output / (label + "-" + suffix + "-report.json"), report)
            for extension, key in (("md", "markdown"), ("html", "html")):
                with (self.output / (label + "-" + suffix + "." + extension)).open(
                    "x", encoding="utf-8"
                ) as stream:
                    stream.write(report[key])
        return fact

    def recovery_cases(self):
        self.stage = "producer_uncertainty_and_duplicate_consumption"
        a = self.create_case("A-normal")
        producer = self.start("producer-crash", mode="producer", hold="decide")
        self.wait(
            "real publication held before PG commit",
            lambda: self.events("producer-crash", "producer.sent"),
        )
        before = self.facts(a)
        first = self.queue_metadata()
        assert len(first) == 1 and first[0]["args"] == [a]
        box_id = before["outbox"][0]["id"]
        assert first[0]["id"] == box_id and before["outbox"][0]["published_at"] is None
        assert producer.process.pid != os.getpid()
        write_json(
            self.output / "producer-before-kill.json",
            {"facts": before, "queue": first, "pid": producer.process.pid},
        )
        self.kill(
            "producer-crash", reason="real send acknowledged, PG transaction not yet committed"
        )
        assert self.facts(a)["outbox"][0]["published_at"] is None
        self.publish("producer-retry")
        both = self.queue_metadata()
        assert len(both) == 2 and all(row == first[0] for row in both)
        assert self.facts(a)["outbox"][0]["published_at"] is not None
        write_json(self.output / "duplicate-queue.json", both)
        self.start("holder-a", hold="decide")
        self.wait("A persisted observation and second decision", lambda: self.held(a, "decide"))
        first_a = self.freeze("A-normal", "held")
        assert len(self.retrieval_observation(first_a)) == 1 and first_a["run"]["attempt"] == 1
        self.start("holder-b", hold="decide")
        duplicate = self.wait(
            "duplicate actually consumed by peer",
            lambda: [
                row
                for row in self.events("holder-b", "task.postrun", a)
                if row.get("result_status") == "not_claimed"
            ],
        )
        assert duplicate[-1]["pid"] != self.held(a, "decide")[-1]["pid"]
        assert self.facts(a)["run"]["attempt"] == 1
        assert len(self.events(kind="provider.generate", run_id=a)) == 2
        assert len(self.events(kind="retrieval.search", run_id=a)) == 1
        b = self.create_case("B-call-budget", max_decisions=2)
        self.publish("producer-budget")
        self.wait("B second decision held", lambda: self.held(b, "decide"))
        self.start("replacement")
        self.start("control", worker_queue="control")
        self.start("beat", mode="beat")
        self.start_monitor()
        self.wait(
            "real default heartbeat renewals",
            lambda: all(
                self.facts(run_id)["attempts"][0]["heartbeat_at"]
                > self.facts(run_id)["attempts"][0]["started_at"]
                for run_id in (a, b)
            ),
            seconds=35,
        )
        prior = {}
        for label, run_id, name in (("A-normal", a, "holder-a"), ("B-call-budget", b, "holder-b")):
            self.kill(name, reason="real worker termination after durable observation/checkpoint")
            prior[run_id] = self.freeze(label, "killed")
            audit = prior[run_id]["attempts"][0]
            assert audit["lease_until"] - audit["heartbeat_at"] == timedelta(seconds=60)
            assert audit["lease_until"] > prior[run_id]["db_time"]
            assert prior[run_id]["run"]["graph_checkpoint_id"] and self.retrieval_observation(
                prior[run_id]
            )
        self.stage = "real_lease_expiry_and_automatic_recovery"

        def no_early_takeover():
            for run_id in (a, b):
                current = self.facts(run_id)
                if current["db_time"] < prior[run_id]["run"]["lease_until"]:
                    assert current["run"]["attempt"] == 1 and current["run"]["status"] == "running"

        self.wait(
            "A completion and B call-budget terminal",
            lambda: (
                self.facts(a)["run"]["status"] == "completed"
                and self.facts(b)["run"]["status"] == "timed_out"
            ),
            seconds=110,
            guard=no_early_takeover,
        )
        for label, run_id, expected_decisions in (("A-normal", a, 3), ("B-call-budget", b, 2)):
            after = self.freeze(label, "recovered")
            old = prior[run_id]
            assert after["run"]["attempt"] == 2 and len(after["attempts"]) == 2
            assert after["run"]["first_started_at"] == old["run"]["first_started_at"]
            assert after["run"]["active_ms"] >= old["run"]["active_ms"]
            assert (
                after["run"]["decision_calls"] == expected_decisions
                and after["run"]["tool_calls"] == 1
            )
            assert self.retrieval_observation(after) == self.retrieval_observation(old)
            assert len(self.events(kind="retrieval.search", run_id=run_id)) == 1
            assert len(self.events(kind="provider.generate", run_id=run_id)) == expected_decisions
            old_audit = old["attempts"][0]
            microseconds = (old_audit["lease_until"] - old_audit["heartbeat_at"]) // timedelta(
                microseconds=1
            )
            expected_audit = {
                **old_audit,
                "status": "expired",
                "ended_at": old_audit["lease_until"],
                "active_ms": old_audit["active_ms"] + (microseconds + 999) // 1000,
            }
            assert after["attempts"][0] == expected_audit, (
                "Only expiry accounting may change the lost attempt"
            )
            assert after["attempts"][1]["started_at"] >= old_audit["lease_until"]
            assert after["attempts"][1]["lease_token"] != old_audit["lease_token"]
            for collection in (
                "calls",
                "events",
                "operations",
                "messages",
                "checkpoints",
                "checkpoint_writes",
                "checkpoint_blobs",
            ):
                for row in old[collection]:
                    assert row in after[collection], (
                        "Old " + collection + " row changed or disappeared"
                    )
            assert any(
                row["category"] == "decide" and row["status"] == "reserved" and row["attempt"] == 1
                for row in after["calls"]
            )
            assert any(
                row["metadata"].get("resumed_from_thread") == old["run"]["graph_thread_id"]
                for row in after["checkpoints"]
                if row["thread_id"].endswith(":2")
            )
            assert (
                len(
                    [
                        row
                        for row in after["events"]
                        if row["type"] == "run.started" and row["attempt"] == 2
                    ]
                )
                == 1
            )
        b_after = self.facts(b)
        assert (
            b_after["events"][-1]["type"] == "run.timed_out"
            and b_after["events"][-1]["payload"]["code"] == "decision_budget_exceeded"
        )
        a_report = SupportReportService(self.sessions).get(self.owner, a, 1)
        assert a_report["data"]["citations"] and "[D1]" in a_report["data"]["answer"]
        self.record["stages"].append(
            {
                "stage": self.stage,
                "status": "passed",
                "real_default_lease_seconds": 60,
                "decisions": {"A": 3, "B": 2},
                "retrievals_each": 1,
            }
        )

    def start_monitor(self):
        name = "monitor"
        log = (self.output / "monitor.stdout.log").open("x", encoding="utf-8")
        child_env = self.env()
        child_python = sys.executable
        if sys.platform == "win32":
            child_python = sys._base_executable
            child_env["__PYVENV_LAUNCHER__"] = sys.executable
        try:
            process = subprocess.Popen(
                [child_python, "-X", "utf8", "-m", "techresearch.support.monitor"],
                cwd=PROJECT_ROOT,
                env=child_env,
                stdout=log,
                stderr=log,
                creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
            )
        except Exception:
            log.close()
            raise
        self.children[name] = Child(name, process, log)
        self.record_process(name, process, "monitor")
        self.record["monitor_launch"] = {
            "popen_pid": process.pid,
            "module": "techresearch.support.monitor",
            "base_binary_with_venv_launcher": sys.platform == "win32",
        }
        self.wait("independent PG monitor started", lambda: self.monitor_results(), seconds=20)

    def monitor_results(self):
        path = self.output / "monitor.stdout.log"
        if not path.exists():
            return []
        rows = []
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                item = json.loads(line)
            except json.JSONDecodeError:
                continue
            if item.get("status") == "completed":
                rows.append(item)
        return rows

    def owned_redis_absent(self):
        result = self.docker("container", "inspect", self.container_id, check=False)
        if result.returncode == 0:
            assert (
                json.loads(result.stdout)[0]["Config"]["Labels"].get(
                    "techresearch.acceptance_owner"
                )
                == self.owner_tag
            )
            return False
        # A stopped daemon, denied request or transient inspection failure does
        # not prove removal. Use the container-specific command and exact ID.
        detail = (result.stderr + result.stdout).lower()
        if "no such container" in detail and self.container_id.lower() in detail:
            return True
        raise RuntimeError("owned_redis_inspection_unavailable")

    def stop_redis(self):
        current = self.docker("container", "inspect", self.container_id)
        labels = json.loads(current.stdout)[0]["Config"]["Labels"]
        assert labels.get("techresearch.acceptance_owner") == self.owner_tag
        self.docker("stop", "--time", "2", self.container_id)
        self.wait("owned Redis auto-removal confirmed", self.owned_redis_absent, seconds=10)
        self.container_stopped = True
        try:
            self.redis.ping()
        except Exception as exc:
            assert type(exc).__module__.split(".")[0] == "redis"
            self.record["redis_stopped"] = {
                "db_time": self.db_time(),
                "error_type": type(exc).__name__,
            }
        else:
            raise AssertionError("Redis still reachable after owned container stopped")

    def offline_cases(self):
        self.stage = "broker_offline_budget_closure"
        self.kill("replacement", reason="finished recovery phase; isolate offline draft holders")
        for name in ("offline-c", "offline-d", "offline-e"):
            self.start(name, hold="stream")
        ids = {
            "C-wall": self.create_case("C-wall", max_wall_ms=60000),
            "D-active": self.create_case("D-active", max_active_ms=60000),
            "E-attempt": self.create_case("E-attempt", max_attempts=1),
        }
        self.wait(
            "all three real worker draft streams held",
            lambda: all(self.held(run_id, "stream") for run_id in ids.values()),
            seconds=35,
        )
        before = {}
        for label, run_id in ids.items():
            fact = self.facts(run_id)
            assistant = [row for row in fact["messages"] if row["role"] == "assistant"]
            assert (
                len(assistant) == 1
                and assistant[0]["status"] == "streaming"
                and assistant[0]["content"]
            )
            holder_pid = self.held(run_id, "stream")[-1]["pid"]
            name = next(
                name for name, child in self.children.items() if child.process.pid == holder_pid
            )
            self.kill(name, reason="real worker termination after committed first answer delta")
            before[label] = self.freeze(label, "killed")
            audit = before[label]["attempts"][0]
            assert audit["lease_until"] - audit["heartbeat_at"] == timedelta(seconds=60)
            assert (
                before[label]["run"]["status"] == "running"
                and audit["lease_until"] > before[label]["db_time"]
            )
        # Remove both broker-dependent PG writers before stopping Redis. Their
        # already running task cannot race the independent monitor's closure.
        self.kill("control", reason="offline phase isolates PG monitor as the only run writer")
        self.kill("beat", reason="offline phase stops broker-dependent scheduling")
        self.stop_redis()
        for run_id in ids.values():
            assert self.facts(run_id)["run"]["status"] == "running", (
                "Budget closed before Redis was stopped"
            )
        monitor_before = len(self.monitor_results())
        self.record["redis_stopped"].update(
            monitor_result_index=monitor_before,
            run_statuses={run_id: "running" for run_id in ids.values()},
            only_remaining_run_writer="independent_monitor",
        )

        def guard():
            for label, run_id in ids.items():
                current = self.facts(run_id)
                assert current["run"]["attempt"] == 1
                if current["db_time"] < before[label]["run"]["lease_until"]:
                    assert current["run"]["status"] == "running"

        self.wait(
            "PG monitor closes offline budgets after real lease expiry",
            lambda: all(
                self.facts(run_id)["run"]["status"]
                == ("failed" if label == "E-attempt" else "timed_out")
                for label, run_id in ids.items()
            ),
            seconds=110,
            guard=guard,
        )
        assert len(self.monitor_results()) > monitor_before
        # The scanner commits before stdout is flushed; wait for that diagnostic
        # line rather than racing the expected observation window.
        self.wait(
            "monitor closure outcome flushed",
            lambda: sum(row["closed"] for row in self.monitor_results()[monitor_before:]) >= 3,
            seconds=5,
        )
        assert sum(row["closed"] for row in self.monitor_results()[monitor_before:]) >= 3, (
            "Independent monitor did not close all three offline runs"
        )
        reasons = {
            "C-wall": "wall_budget_exceeded",
            "D-active": "active_budget_exceeded",
            "E-attempt": "attempt_budget_exceeded",
        }
        final_counts = {}
        for label, run_id in ids.items():
            after = self.freeze(label, "offline-terminal")
            old = before[label]
            assert after["events"][-1]["payload"]["code"] == reasons[label]
            assert after["run"]["attempt"] == 1 and len(after["attempts"]) == 1
            assert after["run"]["lease_token"] is None and after["run"]["lease_until"] is None
            assert after["run"]["first_started_at"] == old["run"]["first_started_at"]
            assert after["run"]["decision_calls"] == old["run"]["decision_calls"] == 2
            assert after["run"]["tool_calls"] == old["run"]["tool_calls"] == 1
            assert after["calls"] == old["calls"], "Uncertain compose reservation must be preserved"
            assert (
                after["attempts"][0]["status"] == "expired"
                and after["attempts"][0]["ended_at"] == old["attempts"][0]["lease_until"]
            )
            drafts = [row for row in after["messages"] if row["role"] == "assistant"]
            old_draft = next(row for row in old["messages"] if row["role"] == "assistant")
            assert (
                len(drafts) == 1
                and drafts[0]["status"] == "partial"
                and drafts[0]["content"] == old_draft["content"]
            )
            assert (
                len(
                    [
                        row
                        for row in after["events"]
                        if row["type"] in {"run.failed", "run.timed_out"}
                    ]
                )
                == 1
            )
            final_counts[run_id] = after["run"]["next_seq"]
        cycles = len(self.monitor_results())
        self.wait(
            "subsequent offline monitor scan",
            lambda: len(self.monitor_results()) > cycles,
            seconds=25,
        )
        for run_id, next_seq in final_counts.items():
            assert self.facts(run_id)["run"]["next_seq"] == next_seq, (
                "Monitor duplicated a terminal event"
            )
        self.record["stages"].append(
            {
                "stage": self.stage,
                "status": "passed",
                "reasons": reasons,
                "monitor_successes_while_offline": len(self.monitor_results()) - monitor_before,
            }
        )

    def cleanup(self):
        problems = []
        # Diagnostics precede teardown, even when an assertion failed.
        for label in self.cases:
            try:
                if not (self.output / (label + "-final-diagnostic.json")).exists():
                    self.freeze(label, "final-diagnostic")
            except Exception as exc:
                problems.append({"step": "freeze:" + label, "error_type": type(exc).__name__})
        for name, child in self.children.items():
            try:
                child.expected_alive = False
                if child.process.poll() is None:
                    child.process.terminate()
                try:
                    code = child.process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    child.process.kill()
                    code = child.process.wait(timeout=5)
                self.record["process_exits"].append(
                    {"name": name, "pid": child.process.pid, "exit_code": code, "reason": "cleanup"}
                )
            except Exception as exc:
                problems.append({"step": "process:" + name, "error_type": type(exc).__name__})
            finally:
                child.log.close()
        redis_absence_verified = None
        if self.container_id:
            try:
                if not self.owned_redis_absent():
                    self.docker("stop", "--time", "2", self.container_id)
                    self.wait(
                        "cleanup confirms owned Redis auto-removal",
                        self.owned_redis_absent,
                        seconds=10,
                    )
                self.container_stopped = True
                redis_absence_verified = True
            except Exception as exc:
                redis_absence_verified = False
                problems.append({"step": "owned_redis", "error_type": type(exc).__name__})
        self.redis.close()
        self.database.dispose()
        all_exited = all(child.process.poll() is not None for child in self.children.values())
        schema_removed = False
        if self.schema_created and all_exited:
            try:
                assert (
                    re.fullmatch(r"f2b_[0-9a-f]{32}", self.schema)
                    and self.schema == "f2b_" + self.owner_tag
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
                problems.append({"step": "owned_schema", "error_type": type(exc).__name__})
        elif self.schema_created:
            problems.append({"step": "owned_schema", "error_type": "OwnedProcessStillLive"})
        self.record["cleanup"] = {
            "errors": problems,
            "redis_stopped": self.container_stopped,
            "redis_absence_verified": redis_absence_verified,
            "schema_created": self.schema_created,
            "schema_removed": schema_removed,
            "all_owned_processes_exited": all_exited,
        }
        self.processes_log.close()
        if problems:
            self.record["status"] = "failed_cleanup"

    def run(self):
        try:
            self.prepare()
            self.recovery_cases()
            self.offline_cases()
            self.record["status"] = (
                "passed_actual_transport_and_process_faults_with_scripted_models"
            )
        except Exception as exc:
            self.record["status"] = "failed"
            self.record["stages"].append(
                {
                    "stage": self.stage,
                    "status": "failed",
                    "error_type": type(exc).__name__,
                    "assertion": str(exc)[:300]
                    if isinstance(exc, (AssertionError, TimeoutError))
                    else None,
                }
            )
            self.progress("failed", error_type=type(exc).__name__)
        finally:
            self.cleanup()
            self.record["finished_at"] = datetime.now(UTC)
            write_json(self.output / "acceptance.json", self.record)
        return 0 if self.record["status"].startswith("passed_") else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--execute",
        action="store_true",
        help="Opt in to real isolated infrastructure and process faults",
    )
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()
    if not args.execute:
        parser.error("Real process/broker acceptance requires --execute")
    output = args.output_dir.resolve()
    output.mkdir(parents=True, exist_ok=False)
    return FaultAcceptance(output).run()


if __name__ == "__main__":
    raise SystemExit(main())
