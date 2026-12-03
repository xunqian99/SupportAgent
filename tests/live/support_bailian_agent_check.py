"""Opt-in real models + PG + formal worker + authenticated HTTP MCP acceptance.

Probe values and the manual are explicit demonstration fixtures. The model,
embedding/rerank adapters, tokenizer, graph, retrieval and MCP protocol are real.
Does not establish production diagnosis quality, broker delivery or human review.
Run serially after pytest; never runs migration or drops existing data.
"""

import argparse
import asyncio
import hashlib
import json
import os
import re
import subprocess
import sys
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from pydantic import ValidationError
from sqlalchemy import create_engine, inspect, select
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker

from techresearch.config import Settings, settings
from techresearch.providers import Bailian
from techresearch.storage import SupportCallReservation, SupportRun, User
from techresearch.support.context import EnvironmentCatalog
from techresearch.support.events import SupportEventStore
from techresearch.support.ingestion import IngestionService
from techresearch.support.reports import SupportReportService
from techresearch.support.retrieval import SupportRetrievalService
from techresearch.support.tokenization import DEFAULT_RESOURCE_DIR, QwenSizingCounter

MANUAL = """# Celery异步任务运行手册

本文是自建演示说明，只描述通用检查方法，不包含实际环境的故障答案。

## worker与队列

Celery worker从消息队列接收任务并执行。任务长时间未完成时，应分别检查队列积压、worker是否在线及依赖连接情况。队列积压本身不足以确定唯一根因。

## 证据边界

worker可达只说明采样时能联系到该组件，不保证每个任务均已成功。解释运行状态须标注观察时间；没有日志或任务记录时，不能断言具体故障原因或声称已完成修复。
"""
QUESTION = "请先检索知识库手册，并实际查询演示环境当前worker状态。结合两类证据解释worker当前是否可达、异步任务长时间未完成时应先检查什么。请区分文档知识与当前采样，不推断未观测的故障原因，不需要查询历史日志。"


async def main(args):
    current = settings()
    if not current.dashscope_api_key:
        raise SystemExit("Configure DASHSCOPE_API_KEY before explicit live acceptance")
    output = args.output_dir.resolve()
    output.mkdir(parents=True, exist_ok=False)
    database_url = os.getenv("RESEARCH_TEST_DATABASE_URL", "postgresql+psycopg://research:research@127.0.0.1:55433/research_test")
    if make_url(database_url).database != "research_test":
        raise SystemExit("Only research_test is allowed")
    database = create_engine(database_url, connect_args={"connect_timeout": 5})
    sessions = sessionmaker(database, expire_on_commit=False)
    if "call_budget_state" not in {column["name"] for column in inspect(database).get_columns("support_runs")}:
        raise SystemExit("Run current isolated database tests before this acceptance")
    record = {"checked_at": datetime.now(UTC).isoformat(), "scope": __doc__.strip(), "status": "running", "stages": []}
    process, provider = None, None
    stage = "preparation"
    log = (output / "mcp-server.log").open("x", encoding="utf-8")
    try:
        counter = QwenSizingCounter.from_directory(DEFAULT_RESOURCE_DIR)
        owner = uuid4().hex
        with sessions.begin() as session:
            session.add(User(id=owner, username="live-d3-" + owner, password_hash="isolated-acceptance-not-a-login"))
        token = uuid4().hex
        state_path, requests_path, ready_path = [output / name for name in ("mcp-state.json", "mcp-requests.jsonl", "mcp-ready.json")]
        state_path.write_text(json.dumps({"reachable": True}), encoding="utf-8")
        process = subprocess.Popen(
            [sys.executable, "-X", "utf8", "tests/live/support_diagnostic_mcp_fixture.py", "--state", str(state_path), "--requests", str(requests_path), "--ready", str(ready_path)],
            env={**os.environ, "SUPPORT_TEST_MCP_TOKEN": token}, stdout=log, stderr=log,
            creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
        )
        for _ in range(150):
            if ready_path.exists():
                break
            if process.poll() is not None:
                raise RuntimeError("mcp_fixture_start_failed")
            await asyncio.sleep(.1)
        if not ready_path.exists():
            raise RuntimeError("mcp_fixture_start_timeout")
        config = Settings(_env_file=None, database_url=database_url,
            dashscope_api_key=current.dashscope_api_key, model_base_url=current.model_base_url,
            chat_model=current.chat_model, embedding_model=current.embedding_model,
            embedding_dimensions=current.embedding_dimensions, rerank_model=current.rerank_model, rerank_url=current.rerank_url,
            data_dir=str(output / "raw"), langfuse_public_key="", langfuse_secret_key="",
            support_environments=[{"id": "demo", "title": "明确的脚本探针演示环境", "owner_ids": [owner], "service_ids": ["worker", "api"]}],
            support_mcp_connections=[{"environment_id": "demo", "url": json.loads(ready_path.read_text(encoding="utf-8"))["url"], "token": token}],
        )
        record["configuration"] = {key: getattr(config, key) for key in (
            "chat_model", "embedding_model", "embedding_dimensions", "rerank_model",
        )}
        record["tokenizer"] = {"id": counter.tokenizer_id, "method": counter.counting_method}
        provider = Bailian(config)
        ingestion = IngestionService(sessions, output / "sources", counter=counter)
        stage = "parse_and_index"
        job = ingestion.create_job(owner, "self://live/d3/" + owner, "自建Celery运行演示手册", MANUAL.encode(), "text/markdown", idempotency_key=owner)
        parsed = ingestion.run(job.id)
        assert parsed.status == "ready" and parsed.stage == "completed"
        retrieval = SupportRetrievalService(sessions)
        index = await retrieval.index_version(owner, job.version_id, provider)
        record["stages"].append({"stage": stage, "status": "passed", "version_id": job.version_id,
                                 "raw_sha256": hashlib.sha256(MANUAL.encode()).hexdigest(), "index": index})
        print(json.dumps({"stage": stage, "status": "passed"}), flush=True)
        stage = "retrieval"
        for scheme in ("vector", "hybrid", "hybrid_rerank"):
            hits = await retrieval.search(owner, "Celery worker异步任务检查", provider, scheme=scheme, limit=3)
            assert hits and all(hit["source_version_id"] == job.version_id for hit in hits)
            record["stages"].append({"stage": stage, "scheme": scheme, "status": "passed", "hits": len(hits)})
        print(json.dumps({"stage": stage, "status": "passed", "schemes": 3}), flush=True)
        stage = "formal_worker"
        store = SupportEventStore(sessions, catalog=EnvironmentCatalog(config.support_environments))
        accepted = store.append_user_message(owner, "真实百炼D3组合验收", QUESTION, uuid4().hex,
            context_patch={"environment_id": "demo", "service_id": "worker"}, expected_context_revision=0)
        with sessions.begin() as session:
            run = session.get(SupportRun, accepted["run_id"])
            run.max_decisions, run.max_tool_calls = 8, 6
            run.max_active_ms, run.max_wall_ms = 120000, 180000
        record["run_id"] = accepted["run_id"]
        from techresearch import worker

        worker.settings = lambda: config
        worker.make_sessions = lambda _: sessions
        worker.Bailian = lambda _: provider  # The actual adapter, retained only for usage audit.
        result = await asyncio.to_thread(worker.support_run.run, accepted["run_id"])
        record["worker_result"] = result
        snapshot = store.snapshot(owner, accepted["conversation_id"])
        events = store.events_after(owner, accepted["run_id"])
        (output / "snapshot.json").write_text(json.dumps(snapshot, ensure_ascii=False, indent=2), encoding="utf-8")
        (output / "events.json").write_text(json.dumps(events, ensure_ascii=False, indent=2), encoding="utf-8")
        with sessions() as session:
            saved = session.get(SupportRun, accepted["run_id"])
            rows = list(session.scalars(select(SupportCallReservation).where(SupportCallReservation.run_id == saved.id)))
            ledger = [{key: getattr(row, key) for key in ("id", "attempt", "category", "operation_key", "status", "request_fingerprint")} for row in rows]
            record["quota"] = {key: getattr(saved, key) for key in ("decision_calls", "tool_calls", "active_ms", "max_decisions", "max_tool_calls", "max_active_ms", "max_wall_ms")}
        record["ledger"] = ledger
        methods = [json.loads(line)["method"] for line in requests_path.read_text(encoding="utf-8").splitlines()]
        record["mcp_methods"] = dict(Counter(methods))
        assert result["status"] == "completed", "happy-path run must not be marked partial by duplicate evidence"
        assert any(row["type"] == "message.delta" for row in events)
        kinds = {row["payload"].get("kind") for row in events if row["type"] == "observation.recorded"}
        assert {"retrieval", "tool"} <= kinds
        categories = Counter(row["category"] for row in ledger)
        assert categories["decide"] == record["quota"]["decision_calls"]
        assert categories["mcp"] == methods.count("tools/call") >= 1
        assert categories["mcp"] + categories["retrieve"] == record["quota"]["tool_calls"]
        assert all(row["status"] == "succeeded" for row in ledger)
        stage = "report"
        report = SupportReportService(sessions).create(owner, accepted["run_id"])
        assert report["data"]["answer"] and report["data"].get("citations")
        documents = [citation for citation in report["data"]["citations"] if citation.get("source_version_id")]
        assert documents and all(citation.get("position_verified") and citation["source_version_id"] == job.version_id for citation in documents)
        (output / "report.md").write_text(report["markdown"], encoding="utf-8")
        (output / "report.html").write_text(report["html"], encoding="utf-8")
        record["stages"].append({"stage": "formal_worker", "status": "passed"})
        record["stages"].append({"stage": stage, "status": "passed", "citations": len(report["data"]["citations"])})
        record["status"] = "passed"
        print(json.dumps({"stage": stage, "status": "passed", "quota": record["quota"]}), flush=True)
    except Exception as exc:
        record["status"] = "failed"
        record["stages"].append({"stage": stage, "status": "failed", "error_type": type(exc).__name__})
        chain, current_error = [], exc
        while current_error is not None:
            detail = {"type": type(current_error).__name__}
            if isinstance(current_error, ValidationError):
                detail["validation_errors"] = current_error.errors(include_input=False, include_context=False, include_url=False)
            if type(current_error).__module__.startswith(("httpx", "httpcore")):
                message = str(current_error).replace(current.dashscope_api_key, "[redacted]")
                detail["network_message"] = re.sub(r"sk-[A-Za-z0-9_-]+", "[redacted]", message)[:400]
            chain.append(detail)
            current_error = current_error.__cause__
        record["error_chain"] = chain
        if record.get("run_id"):
            try:
                snapshot = store.snapshot(owner, accepted["conversation_id"])
                events = store.events_after(owner, accepted["run_id"])
                (output / "snapshot.json").write_text(json.dumps(snapshot, ensure_ascii=False, indent=2), encoding="utf-8")
                (output / "events.json").write_text(json.dumps(events, ensure_ascii=False, indent=2), encoding="utf-8")
            except Exception as snapshot_error:
                record["failure_snapshot_error_type"] = type(snapshot_error).__name__
        print(json.dumps(record["stages"][-1]), flush=True)
    finally:
        record["adapter_calls"] = provider.calls if provider is not None else []
        if process is not None:
            if process.poll() is None:
                process.terminate()
            try:
                await asyncio.to_thread(process.wait, timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                await asyncio.to_thread(process.wait, timeout=5)
        log.close()
        database.dispose()
        with (output / "acceptance.json").open("x", encoding="utf-8") as stream:
            json.dump(record, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
    return 0 if record["status"] == "passed" else 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()
    if not args.execute:
        parser.error("Actual provider requests require --execute")
    raise SystemExit(asyncio.run(main(args)))
