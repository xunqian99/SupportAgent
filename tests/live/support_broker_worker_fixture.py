"""F2b-only scripted provider around real Celery tasks/graph/PG retrieval.

No product fallback is added. This fixture has no real model or MCP credentials.
Worker, beat and producer roles all share identical provider configuration and
profile; only explicit hold arguments change process-fault timing.
"""

import argparse
import asyncio
import json
import os
import re
import time
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy.engine import make_url

FIXTURE_PROFILE = {
    "model": "f2b-unit-vector-v1",
    "dimensions": 1024,
    "profile_version": "f2b-unit-vector-v1",
}
TASK_CONTEXT = {}
RECORDER = None
HOLD = "none"


class Recorder:
    def __init__(self, path, name):
        self.stream = path.open("x", encoding="utf-8")
        self.name = name

    def emit(self, kind, **payload):
        row = {
            "kind": kind,
            "name": self.name,
            "pid": os.getpid(),
            "at": datetime.now(UTC).isoformat(),
            **TASK_CONTEXT,
            **payload,
        }
        self.stream.write(json.dumps(row, ensure_ascii=False) + "\n")
        self.stream.flush()
        os.fsync(self.stream.fileno())

    def close(self):
        self.stream.close()


def record(kind, **payload):
    if RECORDER is not None:
        RECORDER.emit(kind, **payload)


class ScriptedProvider:
    """Explicit test adapter; each model request still uses the real graph input."""

    def __init__(self, config):
        self.config = config

    async def embed(self, texts):
        record("provider.embed", count=len(texts), dimensions=1024, profile=FIXTURE_PROFILE)
        return [[1.0, *([0.0] * 1023)] for _ in texts]

    async def generate(self, system, prompt, schema):
        data = json.loads(prompt)
        observations = data["observations"]
        observed_ids = [row["observation_id"] for row in observations if row.get("observation_id")]
        step = data["step"]
        record(
            "provider.generate",
            step=step,
            question=data["question"],
            observation_ids=observed_ids,
            observation_kinds=[row.get("kind") for row in observations],
            adapter="ScriptedProvider",
        )
        if step == 1:
            return schema.model_validate(
                {"kind": "retrieve", "query": "进程故障演练 已经提交 观察 接续"}
            )
        assert observed_ids and any(row.get("kind") == "retrieval" for row in observations), (
            "Fixture received no committed retrieval observation"
        )
        if HOLD == "decide" and step == 2:
            record("provider.hold", phase="decide", step=step, observation_ids=observed_ids)
            await asyncio.Event().wait()  # Yield to the genuine lease heartbeat.
        return schema.model_validate(
            {
                "kind": "finish",
                "answer": "Fixture action only; actual answer comes from stream_text.",
            }
        )

    async def stream_text(self, system, prompt):
        data = json.loads(prompt)
        entries = data["evidence_catalog"]
        assert any(row["id"] == "D1" and row["kind"] == "document" for row in entries)
        record(
            "provider.stream",
            question=data["question"],
            observation_ids=[
                row["observation_id"] for row in data["observations"] if row.get("observation_id")
            ],
            evidence_ids=[row["id"] for row in entries],
        )
        yield "测试供应商回答：已提交的资料观察应在任务接续时复用[D1]。"
        # The consumer commits the yielded first delta before requesting the next
        # item, so this marker can be checked against the actual PG draft.
        if HOLD == "stream":
            record("provider.hold", phase="stream")
            await asyncio.Event().wait()
        record("provider.stream_finished")


def guarded_config():
    from techresearch.config import Settings

    url = make_url(os.environ["DATABASE_URL"])
    if (
        url.database != "research_test"
        or re.fullmatch(r"-csearch_path=f2b_[0-9a-f]{32},public", url.query.get("options", ""))
        is None
    ):
        raise ValueError("Fixture requires private f2b schema inside research_test")
    redis_url = make_url(os.environ["REDIS_URL"])
    if (
        redis_url.host != "127.0.0.1"
        or redis_url.port != 15435
        or redis_url.username
        or redis_url.password
        or redis_url.database != "0"
    ):
        raise ValueError("Fixture only permits isolated loopback Redis at 15435/0")
    return Settings(
        _env_file=None,
        database_url=url.render_as_string(hide_password=False),
        redis_url=os.environ["REDIS_URL"],
        dashscope_api_key="",
        tavily_api_key="",
        github_personal_access_token="",
        langfuse_public_key="",
        langfuse_secret_key="",
        support_environments=[],
        support_mcp_connections=[],
        chat_model="f2b-scripted-chat-v1",
        embedding_model=FIXTURE_PROFILE["model"],
        embedding_dimensions=1024,
        rerank_model="f2b-no-rerank",
        data_dir=str(Path(__file__).parents[2] / "data/raw"),
    )


def configure(args, config):
    from celery.signals import task_postrun, task_prerun, worker_ready
    from kombu import Exchange, Queue

    from techresearch import worker
    from techresearch.support.retrieval import SupportRetrievalService

    class LoggedRetrieval(SupportRetrievalService):
        def __init__(self, sessions):
            super().__init__(sessions, profile=FIXTURE_PROFILE)

        async def search(self, owner_id, query, provider, **options):
            record(
                "retrieval.search",
                owner_id=owner_id,
                query=query,
                scheme=options.get("scheme"),
                profile=FIXTURE_PROFILE,
            )
            hits = await super().search(owner_id, query, provider, **options)
            record(
                "retrieval.completed", count=len(hits), chunk_ids=[hit["chunk_id"] for hit in hits]
            )
            return hits

    worker.config = config
    worker.settings = lambda: config
    worker.Bailian = ScriptedProvider
    worker.SupportRetrievalService = LoggedRetrieval
    app = worker.celery
    app.conf.update(
        broker_url=config.redis_url,
        task_default_queue=args.execution_queue,
        task_default_exchange=args.execution_queue,
        task_default_routing_key=args.execution_queue,
        task_queues=[
            Queue(name, Exchange(name, type="direct"), routing_key=name)
            for name in (args.execution_queue, args.control_queue)
        ],
        task_routes={
            "techresearch.support_run": {"queue": args.execution_queue},
            "techresearch.support_run_dispatch": {"queue": args.control_queue},
            "techresearch.support_run_recover": {"queue": args.control_queue},
        },
        beat_schedule={
            "f2b-support-run-dispatch": {
                "task": "techresearch.support_run_dispatch",
                "schedule": 2.0,
            },
            "f2b-support-run-recovery": {
                "task": "techresearch.support_run_recover",
                "schedule": 15.0,
            },
        },
        beat_max_loop_interval=1,
        broker_connection_retry_on_startup=True,
    )

    @worker_ready.connect(weak=False)
    def ready(sender=None, **kwargs):
        record("worker.ready", queue=args.worker_queue)

    @task_prerun.connect(weak=False)
    def prerun(sender=None, task_id=None, args=None, **kwargs):
        TASK_CONTEXT.clear()
        TASK_CONTEXT.update(
            task_id=task_id,
            task_name=sender.name,
            run_id=args[0] if sender.name == "techresearch.support_run" and args else None,
        )
        record("task.prerun")

    @task_postrun.connect(weak=False)
    def postrun(sender=None, task_id=None, retval=None, state=None, **kwargs):
        record(
            "task.postrun",
            task_id=task_id,
            task_name=sender.name,
            state=state,
            result_status=retval.get("status") if isinstance(retval, dict) else None,
            result_attempt=retval.get("attempt") if isinstance(retval, dict) else None,
            error_type=type(retval).__name__ if state == "FAILURE" else None,
        )
        TASK_CONTEXT.clear()

    return worker, app


def main():
    global RECORDER, HOLD
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("worker", "beat", "producer"), required=True)
    parser.add_argument("--execution-queue", required=True)
    parser.add_argument("--control-queue", required=True)
    parser.add_argument("--worker-queue", choices=("execution", "control"), default="execution")
    parser.add_argument("--hold", choices=("decide", "stream", "none"), default="none")
    parser.add_argument("--name", required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()
    if not re.fullmatch(r"[A-Za-z0-9_-]+", args.name):
        parser.error("name must be a simple unique fixture name")
    if (
        not all(
            re.fullmatch(r"f2b_(exec|control)_[0-9a-f]{32}", name)
            for name in (args.execution_queue, args.control_queue)
        )
        or args.execution_queue == args.control_queue
    ):
        parser.error("Only unique F2b execution/control queues are allowed")
    output = args.output_dir.resolve()
    if not output.is_dir():
        parser.error("driver must create the output directory first")
    HOLD = args.hold
    config = guarded_config()
    RECORDER = Recorder(output / (args.name + ".events.jsonl"), args.name)
    try:
        record(
            "fixture.started",
            mode=args.mode,
            hold=HOLD,
            profile=FIXTURE_PROFILE,
            adapter="ScriptedProvider",
            real_model_calls=False,
        )
        worker, app = configure(args, config)
        if args.mode == "worker":
            selected = (
                args.execution_queue if args.worker_queue == "execution" else args.control_queue
            )
            app.worker_main(
                [
                    "worker",
                    "--pool=solo",
                    "--concurrency=1",
                    "--loglevel=INFO",
                    "--without-gossip",
                    "--without-mingle",
                    "--without-heartbeat",
                    "--queues=" + selected,
                    "--hostname=" + args.name + "@%h",
                ]
            )
        elif args.mode == "beat":
            record("beat.starting")
            app.Beat(
                loglevel="INFO", schedule_filename=str(output / (args.name + "-schedule"))
            ).run()
        else:
            original = worker._publish_support_run

            def publish(run_id, task_id):
                original(run_id, task_id)  # The real bounded producer confirms this send.
                record("producer.sent", run_id=run_id, task_id=task_id)
                if HOLD != "none":
                    while True:
                        time.sleep(1)  # Parent really kills this process before PG commit.

            worker._publish_support_run = publish
            count = worker.support_run_dispatch.run()
            record("producer.completed", count=count)
    finally:
        RECORDER.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
