"""Opt-in browser transport fixture; never a product model or a fault in the demo.

Run after the ordinary suites (which recreate research_test):
  uv run python tests/live/support_sse_browser_fixture.py --port 18109
Then use scripts/verify_support_sse_browser.cjs with playwright-cli run-code.
Only this loopback server injects a transport error. All messages and SSE frames
come from the real SupportEventStore in the guarded research_test database.
"""

import argparse
import asyncio
import json
import os
from pathlib import Path
from urllib.parse import parse_qs
from uuid import uuid4

import uvicorn
from fastapi import HTTPException
from fastapi.staticfiles import StaticFiles
from sqlalchemy import create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker

from techresearch.api import create_app, hash_password
from techresearch.config import Settings
from techresearch.storage import Base, User
from techresearch.support.events import SupportEventStore
from techresearch.support.runtime import SupportRunRuntime

ROOT = Path(__file__).resolve().parents[2]
OUTPUT = ROOT / "output/playwright/support-sse-tail"
ANSWER = "[网络验收夹具] 已持久化的最终正文；这不是模型回答。"
PASSWORD = "sse-browser-fixture-password"


class CutAfterFinalized:
    """Close one real HTTP stream after its finalized frame, before the run tail."""

    def __init__(self, app, state):
        self.app = app
        self.state = state

    async def __call__(self, scope, receive, send):
        target = f"/api/v2/runs/{self.state['run_id']}/events"
        if scope["type"] != "http" or scope["path"] != target:
            return await self.app(scope, receive, send)
        query = parse_qs(scope["query_string"].decode())
        headers = dict(scope["headers"])
        record = {
            "after_seq": int(query.get("after_seq", ["0"])[0]),
            "last_event_id": headers.get(b"last-event-id", b"0").decode(),
            "bearer_present": headers.get(b"authorization", b"").startswith(b"Bearer "),
            "delivered": [],
        }
        self.state["subscriptions"].append(record)

        async def transport_send(message):
            await send(message)
            body = message.get("body", b"")
            for line in body.splitlines():
                if line.startswith(b"data: "):
                    event = json.loads(line[6:])
                    record["delivered"].append({"seq": event["seq"], "type": event["type"]})
                    if event["type"] == "message.finalized" and not self.state["cut_count"]:
                        self.state["cut_count"] += 1
                        # Ensure the finalized frame reaches the browser, then end
                        # the HTTP chunked response without its closing chunk.
                        await asyncio.sleep(0.1)
                        raise ConnectionResetError("intentional SSE browser fixture disconnect")

        await self.app(scope, receive, transport_send)


def build_fixture(port: int):
    OUTPUT.mkdir(parents=True, exist_ok=True)
    database_url = os.getenv(
        "RESEARCH_TEST_DATABASE_URL",
        "postgresql+psycopg://research:research@127.0.0.1:55433/research_test",
    )
    if make_url(database_url).database != "research_test":
        raise RuntimeError("浏览器夹具仅允许 research_test 数据库")
    if not (ROOT / "web/dist/index.html").is_file():
        raise RuntimeError("先在 web 目录运行 npm run build")
    engine = create_engine(database_url, pool_pre_ping=True)
    with engine.begin() as conn:
        conn.exec_driver_sql("CREATE EXTENSION IF NOT EXISTS vector")
    Base.metadata.create_all(engine)
    sessions = sessionmaker(engine, expire_on_commit=False)
    username = f"sse-browser-{uuid4().hex[:12]}"
    with sessions.begin() as session:
        user = User(username=username, password_hash=hash_password(PASSWORD))
        session.add(user)
        session.flush()
        owner = user.id
    events = SupportEventStore(sessions)
    created = events.append_user_message(
        owner, "SSE 网络恢复验收夹具", "验证已提交内容在连接中断后可续传", uuid4().hex,
    )
    claim = SupportRunRuntime(sessions).claim(owner, created["run_id"])
    message = events.ensure_assistant_message(owner, claim.run_id, expected_attempt=claim.attempt, lease_token=claim.lease_token)
    state = {
        "run_id": claim.run_id, "conversation_id": created["conversation_id"],
        "username": username, "answer": ANSWER, "cut_count": 0,
        "subscriptions": [], "published": False, "finished": False,
        "scope": "real PostgreSQL + HTTP + browser, synthetic content, no provider calls",
    }
    app = create_app(Settings(_env_file=None, database_url=database_url), sessions)
    app.add_middleware(CutAfterFinalized, state=state)

    @app.get("/__sse_test__/state")
    def fixture_state():
        return {**state, "snapshot": events.snapshot(owner, created["conversation_id"])}

    @app.post("/__sse_test__/publish")
    def publish():
        if not state["published"]:
            events.append_message_delta(owner, claim.run_id, message["id"], "[网络验收夹具] ", expected_attempt=claim.attempt, lease_token=claim.lease_token)
            events.finalize_message(owner, claim.run_id, message["id"], ANSWER, status="completed", expected_attempt=claim.attempt, lease_token=claim.lease_token)
            state["published"] = True
        return fixture_state()

    @app.post("/__sse_test__/finish")
    def finish():
        if not state["cut_count"]:
            raise HTTPException(409, "先观察真实连接中断")
        if not state["finished"]:
            events.append_event(owner, claim.run_id, "tool.completed", {"tool": "网络验收观察", "summary": "仅验证事件续传"}, expected_attempt=claim.attempt, lease_token=claim.lease_token)
            events.append_event(owner, claim.run_id, "run.completed", {"answer": ANSWER}, expected_attempt=claim.attempt, lease_token=claim.lease_token)
            state["finished"] = True
        return fixture_state()

    @app.post("/__sse_test__/record")
    def record(body: dict):
        (OUTPUT / "evidence.json").write_text(json.dumps(body, ensure_ascii=False, indent=2), encoding="utf-8")
        return {"recorded": True}

    app.mount("/", StaticFiles(directory=ROOT / "web/dist", html=True), name="test-workbench")
    print(json.dumps({"url": f"http://127.0.0.1:{port}", "username": username, "scope": state["scope"]}), flush=True)
    return app


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=18109)
    args = parser.parse_args()
    uvicorn.run(build_fixture(args.port), host="127.0.0.1", port=args.port, log_level="warning")
