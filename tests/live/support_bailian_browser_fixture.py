"""Opt-in real-model browser recovery with explicit test transport faults.

The product API, worker, graph, PG saver and unchanged production Web participate.
The first real provider stream is deliberately cut, and one actual SSE socket is
truncated after a committed delta. No model actions, text, vectors or HTTP fetch
are fabricated. This is a loopback acceptance harness, not a product endpoint.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


class ControlledProviderCut(BaseException):
    pass


def output_directory(path):
    path = Path(path).absolute()
    allowed = (ROOT / "output/playwright").resolve(strict=True)
    if path.exists() or path.parent.resolve() != allowed:
        raise ValueError("fresh_direct_playwright_output_required")
    if any(p.is_symlink() or getattr(p, "is_junction", lambda: False)() for p in (path.parent, *path.parents)):
        raise ValueError("browser_output_link")
    path.mkdir(exist_ok=False)
    return path


class CutSSE:
    def __init__(self, app, state):
        self.app, self.state = app, state

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or not scope["path"].endswith("/events"):
            return await self.app(scope, receive, send)
        from urllib.parse import parse_qs

        headers = dict(scope["headers"])
        query = parse_qs(scope.get("query_string", b"").decode())
        record = {"run_id": scope["path"].split("/")[-2],
                  "after_seq": int(query.get("after_seq", [0])[0]),
                  "last_event_id": headers.get(b"last-event-id", b"").decode(),
                  "bearer_present": headers.get(b"authorization", b"").startswith(b"Bearer "),
                  "events": [], "cut": False}
        self.state["subscriptions"].append(record)

        async def transmit(message):
            await send(message)
            for line in message.get("body", b"").splitlines():
                if not line.startswith(b"data: "):
                    continue
                event = json.loads(line[6:])
                record["events"].append({"type": event["type"], "seq": event["seq"]})
                if (event["type"] == "message.delta" and self.state.get("cut_sse")
                        and self.state["cut_count"] == 0):
                    self.state["cut_count"] += 1
                    record["cut"] = True
                    raise RuntimeError("controlled_browser_SSE_transport_cut")

        await self.app(scope, receive, transmit)


def execute(prepared, requested, port):
    import secrets
    from concurrent.futures import ThreadPoolExecutor
    from datetime import UTC, datetime, timedelta
    from threading import Lock

    import support_bailian_three_round_check as base
    import support_diagnosis_lab_check as lab_check
    import support_diagnosis_prepare_check as preparation
    import support_runtime_config_v2_check as facts
    import uvicorn
    from fastapi import HTTPException
    from fastapi.staticfiles import StaticFiles
    from sqlalchemy import URL, create_engine
    from sqlalchemy.orm import sessionmaker
    from support_bailian_recording import make_recording_bailian

    from techresearch import worker
    from techresearch.api import create_app
    from techresearch.config import Settings, settings
    from techresearch.storage import SessionToken, SupportRun
    from techresearch.support.events import SupportEventStore
    from techresearch.support.index_snapshot import SupportIndexSnapshotService

    current = settings()
    if not current.dashscope_api_key:
        print(json.dumps({"status": "blocked_configuration", "model_calls": False}))
        return 2
    if not 1024 <= port <= 65535 or not (ROOT / "web/dist/index.html").is_file():
        raise ValueError("browser_precondition_invalid")
    owned, data_root, *_ = base._prepared_scope(prepared, facts, preparation, lab_check.check_prepared_scope)
    output = output_directory(requested)
    url = URL.create("postgresql+psycopg", username="research", password="research",
                     host="127.0.0.1", port=15434, database="research_test",
                     query={"options": f"-csearch_path={owned['schema']},public -cstatement_timeout=45000",
                            "connect_timeout": "5"})
    engine = create_engine(url, pool_pre_ping=True)
    sessions = sessionmaker(engine, expire_on_commit=False)
    config = Settings(_env_file=None, database_url=url.render_as_string(hide_password=False),
                      redis_url="redis://127.0.0.1:1/0", dashscope_api_key=current.dashscope_api_key,
                      model_base_url=current.model_base_url, chat_model=current.chat_model,
                      embedding_model=current.embedding_model, embedding_dimensions=current.embedding_dimensions,
                      rerank_model=current.rerank_model, rerank_url=current.rerank_url,
                      data_dir=str(output / "unused-raw"), support_environments=[], support_mcp_connections=[])
    snapshots = SupportIndexSnapshotService(sessions, data_root, profile={
        "model": current.embedding_model, "dimensions": current.embedding_dimensions, "profile_version": "bailian-v1"})
    before = snapshots.capture_bundle(owned["owner_id"], owned["version_ids"])
    files_before, source_before = facts.tree_inventory(data_root), facts.source_hashes()
    store = SupportEventStore(sessions)
    conversation = store.create_conversation(owned["owner_id"], "真实模型流式恢复验收")
    token = secrets.token_urlsafe(48)
    token_hash = hashlib.sha256(token.encode()).hexdigest()
    with sessions.begin() as session:
        session.add(SessionToken(token_hash=token_hash, user_id=owned["owner_id"],
                                 expires_at=datetime.now(UTC) + timedelta(hours=1)))
    private_values = [token, current.dashscope_api_key]
    state = {"subscriptions": [], "executions": [], "cut_sse": False, "cut_count": 0,
             "scope": "real Bailian text + product API/worker/PG/Web; deliberate stream/socket cuts; no broker",
             "conversation_id": conversation["id"], "output": str(output), "port": port}
    originals = {name: getattr(worker, name) for name in ("settings", "make_sessions", "Bailian")}
    executor = ThreadPoolExecutor(max_workers=1)
    lock, futures = Lock(), []
    worker.settings = lambda: config
    worker.make_sessions = lambda _: sessions
    active_provider = None
    worker.Bailian = lambda _: active_provider

    def run(run_id, seed):
        nonlocal active_provider
        number = len(state["executions"]) + 1
        record = {"execution": number, "run_id": run_id, "status": "running", "seed_cut": seed}
        state["executions"].append(record)
        provider = make_recording_bailian(config, run_id=run_id, round_number=number)
        actual_stream = provider.stream_text

        async def stream(system, prompt):
            iterator = actual_stream(system, prompt)
            characters = 0
            try:
                async for piece in iterator:
                    yield piece
                    characters += len(piece)
                    if seed and characters >= 160:
                        raise ControlledProviderCut()
            finally:
                await iterator.aclose()

        provider.stream_text = stream
        active_provider = provider
        result = None
        try:
            result = worker.support_run.run(run_id)
            record.update(status="finished", result=result)
        except ControlledProviderCut:
            with sessions() as session:
                row = session.get(SupportRun, run_id)
                attempt, lease_token = row.attempt, row.lease_token
            store.append_event(owned["owner_id"], run_id, "run.failed", {
                "error": "ControlledProviderCut", "message": "验收驱动主动中断了真实模型流；已提交正文保留。",
            }, expected_attempt=attempt, lease_token=lease_token)
            record["status"] = "controlled_provider_cut"
        except BaseException as exc:
            record.update(status="failed", error_type=type(exc).__name__)
        finally:
            saved = base._saved_round(store, sessions, owned["owner_id"], {
                "run_id": run_id, "conversation_id": conversation["id"],
            }, provider, result, number)
            base.write_json(output / f"execution-{number}.json", saved, secrets=private_values)
            record["run_status"] = next(r["status"] for r in saved["snapshot"]["runs"] if r["id"] == run_id)

    app = create_app(config, sessions)
    app.add_middleware(CutSSE, state=state)

    @app.get("/__live_browser__/state")
    def status():
        return {**state, "token": token, "snapshot": store.snapshot(owned["owner_id"], conversation["id"])}

    @app.post("/__live_browser__/execute", status_code=202)
    def schedule(body: dict):
        with lock:
            snapshot = store.snapshot(owned["owner_id"], conversation["id"])
            selected = next((r for r in snapshot["runs"] if r["id"] == body.get("run_id")), None)
            if selected is None or selected["status"] != "queued" or any(not f.done() for f in futures) or len(futures) >= 4:
                raise HTTPException(409, "Invalid or overlapping browser execution")
            seed = len(futures) == 0
            if len(futures) == 1:
                state["cut_sse"] = True
            futures.append(executor.submit(run, selected["id"], seed))
        return {"scheduled": True, "actual_model": True, "broker": False}

    @app.post("/__live_browser__/record")
    def record(body: dict):
        base.write_json(output / "browser-evidence.json", body, secrets=private_values)
        return {"saved": True}

    @app.post("/__live_browser__/shutdown")
    def shutdown():
        if any(not f.done() for f in futures):
            raise HTTPException(409, "Actual worker still running")
        server.should_exit = True
        return {"stopping": True}

    app.mount("/", StaticFiles(directory=ROOT / "web/dist", html=True))
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    print(json.dumps({"status": "ready", "url": f"http://127.0.0.1:{port}", "output": str(output)}), flush=True)
    try:
        server.run()
    finally:
        executor.shutdown(wait=True)
        for name, original in originals.items():
            setattr(worker, name, original)
        with sessions.begin() as session:
            row = session.get(SessionToken, token_hash)
            if row is not None:
                session.delete(row)
        after = snapshots.capture_bundle(owned["owner_id"], owned["version_ids"])
        final = {**state, "snapshot": store.snapshot(owned["owner_id"], conversation["id"]),
                 "corpus_and_index_unchanged": before == after,
                 "corpus_files_unchanged": files_before == facts.tree_inventory(data_root),
                 "implementation_unchanged": source_before == facts.source_hashes(),
                 "worker_dependencies_restored": all(getattr(worker, k) is v for k, v in originals.items()),
                 "formal_quality_evaluation": False, "human_review_performed": False,
                 "connections_returned": engine.pool.checkedout() == 0, "temporary_token_removed": True}
        base.write_json(output / "server-evidence.json", final, secrets=private_values)
        base.write_json(output / "checksums.json", {
            p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in output.iterdir() if p.is_file()
        })
        engine.dispose()
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--prepared", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--port", type=int, default=18116)
    args = parser.parse_args(argv)
    if not args.execute:
        print(json.dumps({"status": "dry_run_no_resources_created", "actual_model_calls": False}))
        return 0
    if args.prepared is None or args.output is None:
        parser.error("--execute requires --prepared and fresh --output")
    return execute(args.prepared, args.output, args.port)


if __name__ == "__main__":
    raise SystemExit(main())
