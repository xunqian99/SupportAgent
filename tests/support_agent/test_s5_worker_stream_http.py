"""B04-C / TC-S5-01/02/03/06/07: actual TCP, SDK, PG and worker.

The provider endpoint and read-only MCP probes are explicit fixtures. No real
Bailian, production infrastructure, browser or Celery broker is used here.
"""

import asyncio
import hashlib
import json
import socket
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import timedelta
from uuid import uuid4

import httpx
import pytest
import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse

from techresearch import worker
from techresearch.api import create_app
from techresearch.storage import SessionToken, SupportRunAttempt, now
from techresearch.support.errors import ExecutionAuthorizationRevoked, LeaseHeartbeatUnavailable
from techresearch.support.events import EventConflict, SupportEventStore
from techresearch.support.runtime import SupportRunRuntime
from techresearch.support.streaming import StreamStateUnavailable

from .recovery_fixture import expire_run
from .test_s4_worker_integration import configuration
from .test_s4_worker_integration import real_mcp_process as real_mcp_process

PREFIX = "本次运行观察已经保存[O1]。"
TAIL = "worker在采样时可达，根因仍需其他证据。"


@contextmanager
def tcp_server(app):
    """Use a bound ephemeral loopback socket; always stop the actual server."""
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    server = uvicorn.Server(uvicorn.Config(app, log_level="critical", access_log=False, ws="none"))
    errors = []

    def run():
        try:
            server.run(sockets=[sock])
        except BaseException as exc:
            errors.append(type(exc).__name__)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 8
        while not server.started and thread.is_alive() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert server.started and not errors, "TCP test server did not start (not a business red)"
        yield f"http://127.0.0.1:{sock.getsockname()[1]}"
    finally:
        server.should_exit = True
        thread.join(timeout=5)
        sock.close()
        assert not thread.is_alive(), "TCP test server was not cleaned up"


def supplier_app(state):
    app = FastAPI()

    @app.post("/v1/chat/completions")
    async def chat(request: Request):
        body = await request.json()
        assert request.headers.get("Authorization") == "Bearer test-b04-http-only"
        prompt = json.loads(body["messages"][-1]["content"])
        state["requests"].append(body)
        if not body.get("stream"):
            action = {"kind":"finish", "answer":"旧决策答案不可发布"} if prompt["observations"] else {
                "kind":"call_tool", "tool_name":"get_worker_status", "arguments":{"environment_id":"demo"},
            }
            if state["grounded"] and not prompt["observations"]:
                action = {"kind": "call_tool", "tool_name": "get_service_health",
                          "arguments": {"environment_id": "demo", "service_id": "api"}}
            return JSONResponse({
                "id":"chatcmpl-b04-fixture", "object":"chat.completion", "created":1795350000,
                "model":body["model"], "choices":[{"index":0,"message":{"role":"assistant","content":json.dumps(action,ensure_ascii=False)},"finish_reason":"stop"}],
                "usage":{"prompt_tokens":20,"completion_tokens":10,"total_tokens":30},
            })

        def event(text="", *, finish=None, usage=False):
            payload = {"id":"chatcmpl-b04-stream", "object":"chat.completion.chunk", "created":1795350000,
                       "model":body["model"], "choices":[] if usage else [{"index":0,"delta":{"content":text},"finish_reason":finish}]}
            if usage:
                payload["usage"] = {"prompt_tokens":30,"completion_tokens":12,"total_tokens":42}
            return ("data: " + json.dumps(payload,ensure_ascii=False) + "\n\n").encode()

        async def stream():
            try:
                if state["grounded"]:
                    yield event('["O1", "捏造数据", "错误归因"]\n["CHECK", "核')
                else:
                    yield event(PREFIX)
                state["first_sent"].set()
                while not state["release"].is_set():
                    await asyncio.sleep(0.02)
                if state["disconnect"]:
                    yield b"data: "
                    raise RuntimeError("intentional fixture TCP interruption")
                yield event('对同一时期的日志"]\nEND' if state["grounded"] else TAIL)
                yield event(finish="stop")
                yield event(usage=True)
                yield b"data: [DONE]\n\n"
            finally:
                state["closed"].set()

        return StreamingResponse(stream(), media_type="text/event-stream")

    return app


@pytest.fixture
def http_case(session_factory, users, real_mcp_process, monkeypatch, support_worker_sizing_counter, tmp_path, request):
    owner, _ = users
    options = getattr(request, "param", {})
    if options.get("runtime"):
        runtime_factory = worker.SupportRunRuntime
        monkeypatch.setattr(worker, "SupportRunRuntime", lambda sessions, **kwargs:
            runtime_factory(sessions, **kwargs, **options["runtime"]))
    if "mcp_delay" in options:
        real_mcp_process["state"].write_text(json.dumps({"reachable":True,"delay":options["mcp_delay"]}),encoding="utf-8")
    token = uuid4().hex
    with session_factory.begin() as session:
        session.add(SessionToken(token_hash=hashlib.sha256(token.encode()).hexdigest(), user_id=owner, expires_at=now()+timedelta(hours=1)))
    state = {"requests":[],"release":threading.Event(),"first_sent":threading.Event(),"closed":threading.Event(),"disconnect":False}
    state["grounded"] = options.get("grounded", False)
    with tcp_server(supplier_app(state)) as provider_url:
        # Original interruption/lease fixtures send unstructured text. Exercise
        # the production default separately with actual protocol chunks.
        overrides = {} if state["grounded"] else {"support_grounded_answers": False}
        config = configuration(owner, support_status_shortcut=False, **overrides, dashscope_api_key="test-b04-http-only", model_base_url=provider_url+"/v1", data_dir=str(tmp_path),
            langfuse_public_key="", langfuse_secret_key="", support_mcp_connections=[{"environment_id":"demo","url":real_mcp_process["url"],"token":real_mcp_process["token"]}])
        monkeypatch.setattr(worker,"settings",lambda:config)
        monkeypatch.setattr(worker,"make_sessions",lambda _:session_factory)
        with tcp_server(create_app(config,session_factory)) as api_url:
            with httpx.Client(base_url=api_url, headers={"Authorization":"Bearer "+token},timeout=8,trust_env=False) as client:
                response = client.post("/api/v2/conversations",json={"title":"真实HTTP增量"})
                assert response.status_code == 201, response.text
                conversation = response.json()["id"]
                target = "api" if state["grounded"] else "worker"
                accepted=client.post(f"/api/v2/conversations/{conversation}/messages",json={"content":f"检查{target}当前状态","client_message_id":uuid4().hex,"context_patch":{"environment_id":"demo","service_id":target},"expected_context_revision":0})
                assert accepted.status_code == 202, accepted.text
                run_id=accepted.json()["run_id"]
                with ThreadPoolExecutor(max_workers=1) as pool:
                    future=pool.submit(worker.support_run.run,run_id)
                    case={"client":client,"future":future,"state":state,"run_id":run_id,"conversation_id":conversation,"owner":owner,"sessions":session_factory,"mcp":real_mcp_process,"config":config}
                    try:
                        yield case
                    finally:
                        state["release"].set()
                        # Any intentional failing assertion still unblocks the
                        # supplier, then waits for the worker before dropping DB.
                        try:
                            future.result(timeout=8)
                        except (EventConflict, StreamStateUnavailable, ExecutionAuthorizationRevoked, LeaseHeartbeatUnavailable):
                            pass


def events(response):
    assert response.status_code == 200, response.read().decode()
    for line in response.iter_lines():
        if line.startswith("data: "):
            yield json.loads(line[6:])


def read_prefix(case):
    first = []
    with case["client"].stream("GET",f"/api/v2/runs/{case['run_id']}/events") as response:
        for item in events(response):
            first.append(item)
            if item["type"] == "message.delta":
                break
    assert first[-1]["payload"]["text"] == PREFIX
    assert case["state"]["first_sent"].is_set() and not case["future"].done()
    snapshot=case["client"].get(f"/api/v2/conversations/{case['conversation_id']}/snapshot").json()
    assert snapshot["messages"][-1]["content"] == PREFIX
    assert snapshot["messages"][-1]["status"] == "streaming"
    return first


def test_b04_formal_sdk_worker_http_sse_resume_and_export(http_case):
    case=http_case
    first=read_prefix(case)
    case["state"]["release"].set()
    with case["client"].stream("GET",f"/api/v2/runs/{case['run_id']}/events",headers={"Last-Event-ID":str(first[-1]["seq"])}) as response:
        tail=list(events(response))
    assert case["future"].result(timeout=5)["status"] == "completed"
    assert tail[-1]["type"] == "run.completed"
    rows=first+tail
    assert [item["seq"] for item in rows] == list(range(1,tail[-1]["seq"]+1))
    assert "".join(row["payload"]["text"] for row in rows if row["type"]=="message.delta") == PREFIX+TAIL
    final=next(row for row in tail if row["type"]=="message.finalized")
    assert final["payload"]["text"] == PREFIX+TAIL
    assert final["payload"]["citations"][0]["id"] == "O1"
    snapshot=case["client"].get(f"/api/v2/conversations/{case['conversation_id']}/snapshot").json()
    assert snapshot["messages"][-1]["citations"] == final["payload"]["citations"]
    report=case["client"].post(f"/api/v2/runs/{case['run_id']}/reports",json={"operation_key":"http-export"})
    assert report.status_code == 201 and report.json()["data"]["citations"] == final["payload"]["citations"]
    assert "[O1]" in report.json()["markdown"] and "采样时间" in report.json()["html"]
    requests=case["state"]["requests"]
    assert len(requests)==3 and sum(bool(row.get("stream")) for row in requests)==1
    assert requests[-1]["enable_thinking"] is False and "response_format" not in requests[-1]
    assert requests[-1]["stream_options"]["include_usage"] is True
    mcp_methods=[json.loads(line)["method"] for line in case["mcp"]["requests"].read_text(encoding="utf-8").splitlines()]
    assert mcp_methods.count("initialize")==mcp_methods.count("tools/call")==1
    assert case["mcp"]["token"] not in json.dumps(rows) and "旧决策答案" not in json.dumps(rows,ensure_ascii=False)
    print(json.dumps({"scope":"actual TCP supplier + actual SDK + formal worker + PG + HTTP MCP + product HTTP/SSE, scripted supplier/probe/counter", "events":len(rows),"model_http_requests":3,"stream_requests":1,"mcp_calls":1,"status":"completed","real_bailian":False},ensure_ascii=False))


@pytest.mark.parametrize("http_case", [{"grounded": True}], indirect=True)
def test_grounded_default_sdk_to_snapshot_and_export(http_case):
    case = http_case
    assert case["state"]["first_sent"].wait(5)
    url = f"/api/v2/runs/{case['run_id']}"
    with case["client"].stream("GET", url + "/events") as response:
        first = next(item for item in events(response) if item["type"] == "message.delta")
    assert "可达 [O1]" in first["payload"]["text"] and not case["future"].done()
    case["state"]["release"].set()
    assert case["future"].result(timeout=5)["status"] == "completed"
    rows = list(events(case["client"].get(url + "/events", params={"once": "true"})))
    text = "".join(row["payload"]["text"] for row in rows if row["type"] == "message.delta")
    assert text == first["payload"]["text"] + "\n\n建议核对同一时期的日志。"
    snapshot = case["client"].get(f"/api/v2/conversations/{case['conversation_id']}/snapshot").json()
    report = case["client"].post(url + "/reports", json={"operation_key": "grounded-default"}).json()
    assert snapshot["messages"][-1]["content"] == report["data"]["answer"] == text
    assert report["data"]["citations"][0]["id"] == "O1"
    for term in ("错误归因", "捏造数据", '["CHECK"', "旧决策答案"):
        assert term not in str([rows, snapshot, report])


def test_b04_actual_supplier_tcp_interruption_retains_partial_without_retry(http_case):
    case=http_case
    first=read_prefix(case)
    case["state"]["disconnect"]=True
    case["state"]["release"].set()
    assert case["future"].result(timeout=5)["status"] == "partial"
    response=case["client"].get(f"/api/v2/runs/{case['run_id']}/events",params={"once":"true","after_seq":first[-1]["seq"]})
    tail=list(events(response))
    assert [row["type"] for row in tail][-2:]==["message.partial","run.partial"]
    assert tail[-2]["payload"]["text"] == PREFIX
    assert tail[-2]["payload"]["citations"][0]["id"] == "O1"
    assert len(case["state"]["requests"])==3 and case["state"]["closed"].wait(1)


@pytest.mark.parametrize("change",["cancel","new_attempt"])
def test_b04_idle_supplier_is_closed_when_execution_is_no_longer_current(http_case,change):
    case=http_case
    first=read_prefix(case)
    started=time.monotonic()
    if change=="cancel":
        response=case["client"].post(f"/api/v2/runs/{case['run_id']}/cancel")
        assert response.status_code==200 and response.json()["status"]=="cancelled"
    else:
        expire_run(case["sessions"],case["run_id"])
        replacement=SupportRunRuntime(case["sessions"]).claim(case["owner"],case["run_id"])
        assert replacement.attempt==2
    deadline=time.monotonic()+3
    while not case["future"].done() and time.monotonic()<deadline:
        time.sleep(0.02)
    assert case["future"].done(), "idle supplier must close without releasing its next chunk"
    with pytest.raises(EventConflict):
        case["future"].result()
    assert not case["state"]["release"].is_set() and case["state"]["closed"].wait(1)
    rows=SupportEventStore(case["sessions"]).events_after(case["owner"],case["run_id"],first[-1]["seq"])
    if change == "cancel":
        assert [row["type"] for row in rows] == ["message.partial", "run.cancelled"]
        assert rows[0]["payload"]["text"] == PREFIX
        assert rows[0]["payload"]["citations"] == []
        snapshot = case["client"].get(f"/api/v2/conversations/{case['conversation_id']}/snapshot").json()
        assert snapshot["messages"][-1]["content"] == PREFIX
        assert snapshot["messages"][-1]["status"] == "partial"
    else:
        assert [row["type"] for row in rows] == ["run.started"]
    assert len(case["state"]["requests"])==3
    print(json.dumps({"scope":"actual idle TCP supplier cancellation/attempt fencing", "change":change,"seconds":round(time.monotonic()-started,3),"stream_requests":1,"real_bailian":False}))


def test_b04_formal_state_probe_failure_closes_supplier_and_publishes_safe_failure(http_case, monkeypatch):
    case = http_case
    first = read_prefix(case)

    def fail(*args, **kwargs):
        raise OSError("private-endpoint-and-test-password-must-not-leak")

    monkeypatch.setattr(SupportEventStore, "verify_active_attempt", fail)
    deadline = time.monotonic() + 3
    while not case["future"].done() and time.monotonic() < deadline:
        time.sleep(0.02)
    assert case["future"].done(), "state verification failure must stop the formal worker's idle stream"
    with pytest.raises(StreamStateUnavailable):
        case["future"].result()
    assert case["state"]["closed"].wait(1)
    response = case["client"].get(f"/api/v2/runs/{case['run_id']}/events", params={"after_seq":first[-1]["seq"],"once":"true"})
    rows = list(events(response))
    assert [row["type"] for row in rows] == ["message.partial", "run.failed"]
    assert rows[0]["payload"]["text"] == PREFIX and rows[0]["payload"]["citations"] == []
    assert rows[-1]["type"] == "run.failed"
    assert rows[-1]["payload"]["code"] == "stream_state_unavailable"
    assert "private-endpoint" not in json.dumps(rows)
    snapshot = case["client"].get(f"/api/v2/conversations/{case['conversation_id']}/snapshot").json()
    assert snapshot["runs"][0]["status"] == "failed"
    assert snapshot["messages"][-1]["content"] == PREFIX
    assert snapshot["messages"][-1]["status"] == "partial"
    assert not case["state"]["release"].is_set() and len(case["state"]["requests"]) == 3


@pytest.mark.parametrize("http_case",[{"runtime":{"lease_seconds":1,"heartbeat_seconds":0.05,"poll_seconds":0.02}}],indirect=True)
def test_c3_formal_worker_renews_while_actual_supplier_has_no_new_output(http_case):
    case=http_case
    first=read_prefix(case)
    time.sleep(1.15)
    assert not case["future"].done() and not case["state"]["release"].is_set()
    with case["sessions"]() as session:
        audit=session.get(SupportRunAttempt,(case["run_id"],1))
        assert (audit.heartbeat_at-audit.started_at).total_seconds()>1
    assert SupportRunRuntime(case["sessions"]).claim(case["owner"],case["run_id"]) is None
    assert SupportEventStore(case["sessions"]).events_after(case["owner"],case["run_id"],first[-1]["seq"])==[]
    assert len(case["state"]["requests"])==3
    case["state"]["release"].set()
    assert case["future"].result(timeout=5)["status"]=="completed"
    snapshot=case["client"].get(f"/api/v2/conversations/{case['conversation_id']}/snapshot").json()
    assert snapshot["messages"][-1]["content"]==PREFIX+TAIL
    assert snapshot["runs"][0]["status"]=="completed"


@pytest.mark.parametrize("http_case",[{"runtime":{"lease_seconds":1,"heartbeat_seconds":0.05,"poll_seconds":0.02},"mcp_delay":1.15}],indirect=True)
def test_c3_formal_worker_renews_during_actual_mcp_wait(http_case):
    case=http_case
    read_prefix(case)
    with case["sessions"]() as session:
        audit=session.get(SupportRunAttempt,(case["run_id"],1))
        assert (audit.heartbeat_at-audit.started_at).total_seconds()>1
    requests=[json.loads(line)["method"] for line in case["mcp"]["requests"].read_text(encoding="utf-8").splitlines()]
    assert requests.count("tools/call")==requests.count("initialize")==1
    case["state"]["release"].set()
    assert case["future"].result(timeout=5)["status"]=="completed"
    observations=[row for row in SupportEventStore(case["sessions"]).events_after(case["owner"],case["run_id"]) if row["type"]=="observation.recorded"]
    assert len(observations)==1


@pytest.mark.parametrize("http_case",[{"runtime":{"lease_seconds":1,"heartbeat_seconds":0.05,"poll_seconds":0.02}}],indirect=True)
def test_c3_formal_worker_rechecks_loaded_permission_while_supplier_waits(http_case,monkeypatch):
    case=http_case
    first=read_prefix(case)
    revoked=case["config"].model_copy(update={"support_environments":[],"support_mcp_connections":[]})
    monkeypatch.setattr(worker,"settings",lambda:revoked)
    deadline=time.monotonic()+3
    while not case["future"].done() and time.monotonic()<deadline:
        time.sleep(0.02)
    assert case["future"].done(), "formal worker must stop after loaded environment authorization is revoked"
    with pytest.raises(ExecutionAuthorizationRevoked):
        case["future"].result()
    assert case["state"]["closed"].wait(1) and not case["state"]["release"].is_set()
    rows=SupportEventStore(case["sessions"]).events_after(case["owner"],case["run_id"],first[-1]["seq"])
    assert [row["type"] for row in rows]==["message.partial","run.failed"]
    assert rows[0]["payload"]["text"]==PREFIX and rows[-1]["payload"]["code"]=="authorization_revoked"
    assert len(case["state"]["requests"])==3
