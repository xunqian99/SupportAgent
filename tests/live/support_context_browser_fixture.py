"""Opt-in B01-B9 HTTP/PG/worker/browser fixture; no model or MCP calls.

Run only after ordinary suites, which recreate research_test. Test controls are
loopback-only and are never mounted in the product API.
"""

import argparse
import json
import os
from pathlib import Path
from threading import Lock
from uuid import uuid4

import uvicorn
from fastapi import HTTPException
from fastapi.staticfiles import StaticFiles
from sqlalchemy import create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker
from support_conversation_browser_fixture import RecordSubscriptions

from techresearch import worker
from techresearch.api import create_app, hash_password
from techresearch.config import Settings
from techresearch.storage import Base, User
from techresearch.support.events import SupportEventStore
from techresearch.support.tokenization import DEFAULT_RESOURCE_DIR, QwenSizingCounter

ROOT = Path(__file__).resolve().parents[2]
OUTPUT = ROOT / "output/playwright/support-b01-context"
PASSWORD = "b9-context-fixture-password"
REPLIES = [
    "[条件验收夹具] 请补充任务发生的时间窗。",
    "[条件验收夹具] 已收到同一环境的时间窗。",
    "[条件验收夹具] 已切换环境，旧观察不能作为当前状态。",
    "[条件验收夹具] 已清除条件，当前仅做文档问答。",
]


def build_fixture(port: int):
    counter = QwenSizingCounter.from_directory(DEFAULT_RESOURCE_DIR)
    database_url = os.getenv("RESEARCH_TEST_DATABASE_URL", "postgresql+psycopg://research:research@127.0.0.1:55433/research_test")
    if make_url(database_url).database != "research_test":
        raise RuntimeError("浏览器夹具仅允许 research_test")
    if not (ROOT / "web/dist/index.html").is_file():
        raise RuntimeError("先构建 web/dist")
    OUTPUT.mkdir(parents=True, exist_ok=True)
    engine = create_engine(database_url, pool_pre_ping=True)
    Base.metadata.create_all(engine)
    sessions = sessionmaker(engine, expire_on_commit=False)
    username = f"b9-context-{uuid4().hex[:12]}"
    with sessions.begin() as session:
        user = User(username=username, password_hash=hash_password(PASSWORD))
        session.add(user)
        session.flush()
        owner = user.id
    config = Settings(_env_file=None, database_url=database_url, support_environments=[
        {"id": "demo-a", "title": "演示环境 A", "owner_ids": [owner], "service_ids": ["worker", "api"]},
        {"id": "demo-b", "title": "演示环境 B", "owner_ids": [owner], "service_ids": ["api"]},
    ])
    from techresearch.support.context import EnvironmentCatalog

    events = SupportEventStore(sessions, catalog=EnvironmentCatalog(config.support_environments))
    conversation = events.create_conversation(owner, "诊断条件浏览器验收")
    state = {
        "scope": "real PostgreSQL/product API/formal worker/local tokenizer/browser; scripted provider, no real model/MCP/broker",
        "username": username, "conversation_id": conversation["id"], "replies": REPLIES,
        "prompts": [], "subscriptions": [], "executed": [], "tokenizer_id": counter.tokenizer_id,
    }
    lock = Lock()

    class ScriptedProvider:
        async def generate(self, system, prompt, schema):
            index = len(state["prompts"])
            if index >= len(REPLIES):
                raise RuntimeError("夹具不允许额外模型请求")
            state["prompts"].append(json.loads(prompt))
            action = {"kind": "clarify", "question": REPLIES[index]} if index == 0 else {"kind": "finish", "answer": REPLIES[index]}
            self.scripted_answer = action.get("answer")
            return schema.model_validate(action)

        async def stream_text(self, system, prompt):
            yield self.scripted_answer

    worker.settings = lambda: config
    worker.make_sessions = lambda _: sessions
    worker.Bailian = lambda _: ScriptedProvider()
    app = create_app(config, sessions)
    app.add_middleware(RecordSubscriptions, state=state)

    @app.get("/__b9_test__/state")
    def fixture_state():
        return {**state, "snapshot": events.snapshot(owner, conversation["id"])}

    @app.post("/__b9_test__/execute")
    def execute(body: dict):
        with lock:
            run_id = body.get("run_id")
            known = {run["id"] for run in events.snapshot(owner, conversation["id"])["runs"]}
            if run_id not in known or run_id in state["executed"] or len(state["executed"]) >= len(REPLIES):
                raise HTTPException(409, "夹具运行编号或顺序不合法")
            result = worker.support_run.run(run_id)
            state["executed"].append(run_id)
            return {"result": result, **fixture_state()}

    @app.post("/__b9_test__/record")
    def record(body: dict):
        (OUTPUT / "evidence.json").write_text(json.dumps(body, ensure_ascii=False, indent=2), encoding="utf-8")
        return {"recorded": True}

    app.mount("/", StaticFiles(directory=ROOT / "web/dist", html=True), name="test-workbench")
    print(json.dumps({"url": f"http://127.0.0.1:{port}", "scope": state["scope"]}), flush=True)
    return app


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=18111)
    arguments = parser.parse_args()
    uvicorn.run(build_fixture(arguments.port), host="127.0.0.1", port=arguments.port, log_level="warning")
