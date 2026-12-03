"""Opt-in B01 browser fixture with real storage/HTTP/worker and a scripted provider.

Run after ordinary suites, which recreate research_test. This fixture never
connects to the demo database or a real model and never mounts its controls in
the product API. The original production web/dist is served unchanged.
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

from techresearch import worker
from techresearch.api import create_app, hash_password
from techresearch.config import Settings
from techresearch.storage import Base, User
from techresearch.support.events import SupportEventStore
from techresearch.support.tokenization import DEFAULT_RESOURCE_DIR, QwenSizingCounter

ROOT = Path(__file__).resolve().parents[2]
OUTPUT = ROOT / "output/playwright/support-b01-budget-history"
PASSWORD = "b01-browser-fixture-password"
REPLIES = [
    "[链路验收夹具] 请提供运行环境（非模型回答）。",
    "[链路验收夹具] 已收到 demo-a 和 worker（非模型回答）。",
    "[链路验收夹具] 已收到 demo-b；需要重新查询当前状态（非模型回答）。",
]


class RecordSubscriptions:
    def __init__(self, app, state):
        self.app = app
        self.state = state

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or not scope["path"].startswith("/api/v2/runs/") or not scope["path"].endswith("/events"):
            return await self.app(scope, receive, send)
        headers = dict(scope["headers"])
        record = {
            "run_id": scope["path"].split("/")[-2],
            "bearer_present": headers.get(b"authorization", b"").startswith(b"Bearer "),
            "events": [],
            "closed": False,
        }
        self.state["subscriptions"].append(record)

        async def record_send(message):
            await send(message)
            for line in message.get("body", b"").splitlines():
                if line.startswith(b"data: "):
                    event = json.loads(line[6:])
                    record["events"].append({"type": event["type"], "seq": event["seq"]})
            if message["type"] == "http.response.body" and not message.get("more_body", False):
                record["closed"] = True

        await self.app(scope, receive, record_send)


def build_fixture(port: int):
    counter = QwenSizingCounter.from_directory(DEFAULT_RESOURCE_DIR)
    OUTPUT.mkdir(parents=True, exist_ok=True)
    database_url = os.getenv("RESEARCH_TEST_DATABASE_URL", "postgresql+psycopg://research:research@127.0.0.1:55433/research_test")
    if make_url(database_url).database != "research_test":
        raise RuntimeError("浏览器夹具仅允许 research_test 数据库")
    if not (ROOT / "web/dist/index.html").is_file():
        raise RuntimeError("先构建 web/dist")
    engine = create_engine(database_url, pool_pre_ping=True)
    Base.metadata.create_all(engine)
    sessions = sessionmaker(engine, expire_on_commit=False)
    username = f"b01-browser-{uuid4().hex[:12]}"
    with sessions.begin() as session:
        user = User(username=username, password_hash=hash_password(PASSWORD))
        session.add(user)
        session.flush()
        owner = user.id
    events = SupportEventStore(sessions)
    conversation = events.create_conversation(owner, "持久化多轮链路验收")
    state = {
        "scope": "real PostgreSQL + product HTTP/worker/browser; scripted provider, no real model or MCP",
        "tokenizer_id": counter.tokenizer_id,
        "counting_method": counter.counting_method,
        "username": username,
        "conversation_id": conversation["id"],
        "replies": REPLIES,
        "prompts": [],
        "subscriptions": [],
        "executed": [],
    }
    lock = Lock()

    class ScriptedProvider:
        async def generate(self, system, prompt, schema):
            index = len(state["prompts"])
            state["prompts"].append(json.loads(prompt))
            action = {"kind": "clarify", "question": REPLIES[0]} if index == 0 else {"kind": "finish", "answer": REPLIES[index]}
            self.scripted_answer = action.get("answer")
            return schema.model_validate(action)

        async def stream_text(self, system, prompt):
            yield self.scripted_answer

    # This replacement exists only inside this opt-in test process. The actual
    # Celery task function still constructs its real ReAct engine and runtime.
    worker.make_sessions = lambda config: sessions
    worker.Bailian = lambda config: ScriptedProvider()
    app = create_app(Settings(_env_file=None, database_url=database_url), sessions)
    app.add_middleware(RecordSubscriptions, state=state)

    @app.get("/__b01_test__/state")
    def fixture_state():
        return {**state, "snapshot": events.snapshot(owner, conversation["id"])}

    @app.post("/__b01_test__/execute")
    def execute(body: dict):
        with lock:
            run_id = body.get("run_id")
            known = {run["id"] for run in events.snapshot(owner, conversation["id"])["runs"]}
            if run_id not in known or run_id in state["executed"] or len(state["executed"]) >= 3:
                raise HTTPException(409, "夹具运行编号或顺序不合法")
            result = worker.support_run.run(run_id)
            state["executed"].append(run_id)
            return {"result": result, **fixture_state()}

    @app.post("/__b01_test__/record")
    def record(body: dict):
        (OUTPUT / "evidence.json").write_text(json.dumps(body, ensure_ascii=False, indent=2), encoding="utf-8")
        return {"recorded": True}

    app.mount("/", StaticFiles(directory=ROOT / "web/dist", html=True), name="test-workbench")
    print(json.dumps({"url": f"http://127.0.0.1:{port}", "scope": state["scope"]}), flush=True)
    return app


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=18110)
    arguments = parser.parse_args()
    uvicorn.run(build_fixture(arguments.port), host="127.0.0.1", port=arguments.port, log_level="warning")
