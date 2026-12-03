"""Atomic node journal and fenced official PostgreSQL checkpoints.

The delegate shares our connection/transaction: checkpoint data and its accepted
pointer commit under the same run-row lock. Async graph calls use worker threads
for synchronous psycopg, including on Windows Selector/Proactor event loops.
"""

import asyncio
import hashlib
import json
from collections import defaultdict
from copy import deepcopy
from threading import RLock
from types import SimpleNamespace

import psycopg
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.postgres import PostgresSaver
from psycopg.rows import dict_row

from ..storage import SupportGraphOperation, SupportRunEvent, now
from .events import EventConflict, SupportEventStore
from .leases import LeaseConflict, verify_live_lease

GRAPH_VERSION = "support-graph-v15"


class CheckpointCompatibilityError(ValueError):
    code = "checkpoint_incompatible"


def request_hash(request):
    raw = json.dumps(request, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


class SupportGraphJournal:
    def __init__(self, sessions, claim):
        self.sessions, self.claim = sessions, claim
        self.events = SupportEventStore(sessions)

    def _run(self, session):
        run = self.events._owned_run(session, self.claim.owner_id, self.claim.run_id, self.claim.attempt, self.claim.lease_token)
        if run.status != "running":
            raise EventConflict("运行未处于活动执行状态")
        return run

    def _saved(self, session, key, fingerprint):
        if not isinstance(key, str) or not key or len(key) > 100:
            raise EventConflict("逻辑操作 key 无效")
        saved = session.get(SupportGraphOperation, (self.claim.run_id, key))
        if saved is not None and saved.request_fingerprint != fingerprint:
            raise EventConflict("逻辑操作请求指纹不一致")
        return saved

    def load(self, key, request):
        with self.sessions.begin() as session:
            self._run(session)
            saved = self._saved(session, key, request_hash(request))
            return deepcopy(saved.result) if saved is not None else None

    def commit(self, key, request, result, events):
        with self.sessions.begin() as session:
            run = self._run(session)
            fingerprint = request_hash(request)
            saved = self._saved(session, key, fingerprint)
            if saved is not None:
                return deepcopy(saved.result)
            session.add(SupportGraphOperation(
                run_id=run.id, operation_key=key, request_fingerprint=fingerprint,
                result=deepcopy(result), attempt=self.claim.attempt,
            ))
            for kind, payload in events:
                if kind.startswith("run.") or kind.startswith("message."):
                    raise EventConflict("逻辑节点不能直接发布运行或消息终态")
                run.next_seq += 1
                session.add(SupportRunEvent(
                    run_id=run.id, attempt=self.claim.attempt, seq=run.next_seq,
                    type=kind, payload=deepcopy(payload),
                ))
            run.updated_at = now()
            return deepcopy(result)


class SupportGraphSaver(BaseCheckpointSaver):
    def __init__(self, sessions, claim):
        super().__init__()
        self.sessions, self.claim = sessions, claim
        self.lock = RLock()
        self.thread_id = f"support:{claim.owner_id}:{claim.run_id}:{claim.attempt}"
        self.config = {"configurable": {"thread_id": self.thread_id, "checkpoint_ns": ""}, "recursion_limit": 150}

    def __enter__(self):
        bind = self.sessions.kw["bind"]
        args, kwargs = bind.dialect.create_connect_args(bind.url)
        self.conn = psycopg.connect(*args, **{**kwargs, "autocommit": True,
                                    "prepare_threshold": 0, "row_factory": dict_row,
                                    "connect_timeout": 5})
        self.delegate = PostgresSaver(self.conn, serde=self.serde)
        return self

    def __exit__(self, *args):
        self.conn.close()

    def _scope(self, config):
        selected = config.get("configurable", {})
        if selected.get("thread_id") != self.thread_id or selected.get("checkpoint_ns", ""):
            raise EventConflict("checkpoint thread 作用域错误")

    def _run(self):
        run = self.conn.execute(
            """SELECT r.*
               FROM support_runs r JOIN support_conversations c ON r.conversation_id=c.id
               WHERE r.id=%s AND c.owner_id=%s FOR UPDATE OF r""",
            (self.claim.run_id, self.claim.owner_id),
        ).fetchone()
        if run is None:
            raise EventConflict("运行不存在")
        if run["attempt"] != self.claim.attempt:
            raise EventConflict("checkpoint attempt 已过期")
        if run["status"] != "running":
            raise EventConflict("运行已结束或尚未领取")
        audit = self.conn.execute(
            "SELECT * FROM support_run_attempts WHERE run_id=%s AND attempt=%s FOR UPDATE",
            (self.claim.run_id, self.claim.attempt),
        ).fetchone()
        current = self.conn.execute("SELECT clock_timestamp() AS instant").fetchone()["instant"]
        try:
            verify_live_lease(SimpleNamespace(**run), SimpleNamespace(**audit) if audit else None,
                current, self.claim.attempt, self.claim.lease_token)
        except LeaseConflict as exc:
            raise EventConflict(str(exc), code=exc.code) from exc
        if run["graph_version"] not in {None, GRAPH_VERSION}:
            raise CheckpointCompatibilityError("保存的图版本不兼容，不能静默重跑")
        return run

    def _point(self, checkpoint_id):
        self.conn.execute(
            """UPDATE support_runs SET graph_thread_id=%s, graph_checkpoint_id=%s,
               graph_version=%s, updated_at=clock_timestamp() WHERE id=%s""",
            (self.thread_id, checkpoint_id, GRAPH_VERSION, self.claim.run_id),
        )

    def _prepare(self):
        with self.lock, self.conn.transaction():
            run = self._run()
            if not run["graph_checkpoint_id"] or run["graph_thread_id"] == self.thread_id:
                return deepcopy(self.config)
            previous = run["graph_thread_id"]
            prefix = f"support:{self.claim.owner_id}:{self.claim.run_id}:"
            if not previous or not previous.startswith(prefix) or not previous[len(prefix):].isdigit() or int(previous[len(prefix):]) >= self.claim.attempt:
                raise CheckpointCompatibilityError("checkpoint 恢复指针与运行作用域不一致")
            saved = self.delegate.get_tuple({"configurable": {
                "thread_id": previous, "checkpoint_ns": "", "checkpoint_id": run["graph_checkpoint_id"],
            }})
            if saved is None:
                raise CheckpointCompatibilityError("已接受的 checkpoint 不存在")
            metadata = {
                **saved.metadata, "attempt": self.claim.attempt, "graph_version": GRAPH_VERSION,
                "resumed_from_thread": previous, "resumed_from_checkpoint": run["graph_checkpoint_id"],
            }
            copied = deepcopy(saved.checkpoint)
            target = self.delegate.put(self.config, copied, metadata, copied["channel_versions"])
            pending = defaultdict(list)
            for task, channel, value in saved.pending_writes or []:
                pending[task].append((channel, value))
            for task, writes in pending.items():
                self.delegate.put_writes(target, writes, task)
            self._point(copied["id"])
            return deepcopy(self.config)

    async def prepare(self):
        return await asyncio.to_thread(self._prepare)

    def get_next_version(self, current, channel):
        return self.delegate.get_next_version(current, channel)

    def get_tuple(self, config):
        self._scope(config)
        with self.lock, self.conn.transaction():
            run = self._run()
            if not run["graph_checkpoint_id"] or run["graph_thread_id"] != self.thread_id:
                return None
            bounded = deepcopy(config)
            bounded["configurable"].setdefault("checkpoint_id", run["graph_checkpoint_id"])
            saved = self.delegate.get_tuple(bounded)
            if saved is None:
                raise CheckpointCompatibilityError("已接受的 checkpoint 不存在")
            return saved

    def put(self, config, checkpoint, metadata, new_versions):
        self._scope(config)
        with self.lock, self.conn.transaction():
            self._run()
            stamped = {**metadata, "attempt": self.claim.attempt, "graph_version": GRAPH_VERSION}
            saved = self.delegate.put(config, checkpoint, stamped, new_versions)
            self._point(checkpoint["id"])
            return saved

    def put_writes(self, config, writes, task_id, task_path=""):
        self._scope(config)
        with self.lock, self.conn.transaction():
            self._run()
            self.delegate.put_writes(config, writes, task_id, task_path)

    async def aget_tuple(self, config):
        return await asyncio.to_thread(self.get_tuple, config)

    async def aput(self, config, checkpoint, metadata, new_versions):
        return await asyncio.to_thread(self.put, config, checkpoint, metadata, new_versions)

    async def aput_writes(self, config, writes, task_id, task_path=""):
        return await asyncio.to_thread(self.put_writes, config, writes, task_id, task_path)


class SupportGraphPersistence:
    """The product worker always supplies this durable graph binding."""

    def __init__(self, sessions, claim):
        self.sessions, self.claim = sessions, claim

    async def invoke(self, engine, initial, *, event_hook=None, cancel_event=None):
        from .graph import build_support_graph

        with SupportGraphSaver(self.sessions, self.claim) as saver:
            config = await saver.prepare()
            graph = build_support_graph(
                engine, checkpointer=saver, journal=SupportGraphJournal(self.sessions, self.claim),
                event_hook=event_hook, cancel_event=cancel_event,
            )
            saved = await graph.aget_state(config)
            if saved.values:
                restored_input = {key: saved.values.get(key) for key in initial}
                if request_hash(restored_input) != request_hash(initial):
                    raise CheckpointCompatibilityError("恢复输入与已保存的问题、历史、确认条件或预算不一致")
            return await graph.ainvoke(None if saved.values else initial, config, durability="sync")
