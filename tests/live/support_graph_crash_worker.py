"""B02 crash fixture: kill this test process after observation/event commit.

Only research_test is allowed. Provider, counter and read-only tool are explicit
test fixtures; this does not establish real model/MCP/broker behavior.
"""

import argparse
import asyncio
import json
import os
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from techresearch.support.agent import SupportReActEngine
from techresearch.support.checkpoints import SupportGraphJournal, SupportGraphPersistence
from techresearch.support.runtime import SupportClaim, SupportRunRuntime


class Counter:
    tokenizer_id = "crash-test-character-sizing"
    counting_method = "test-only-characters"

    def count(self, value):
        return len(value)


class Model:
    async def generate(self, system, prompt, schema):
        return schema.model_validate({"kind": "call_tool", "tool_name": "get_worker_status", "arguments": {}})


class Retrieval:
    async def search(self, *args, **kwargs):
        raise AssertionError("crash fixture must not retrieve")


class Tool:
    def __init__(self, log_path):
        self.log_path = log_path

    async def call(self, name, arguments):
        with self.log_path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps({"tool": name, "arguments": arguments}) + "\n")
        return {"status": "ok", "observed_at": "2026-11-22T00:00:00Z", "fixture": "process-crash-test"}


async def execute(args):
    url = os.environ["RESEARCH_TEST_DATABASE_URL"]
    database = create_engine(url, connect_args={"connect_timeout": 5})
    if database.url.database != "research_test":
        raise RuntimeError("crash fixture only permits research_test")
    sessions = sessionmaker(database, expire_on_commit=False)
    runtime = SupportRunRuntime(sessions)
    owner = runtime.owner_for_run(args.run_id)
    claim = SupportClaim(owner, args.run_id, args.attempt, os.environ["SUPPORT_TEST_LEASE_TOKEN"])
    question, messages = runtime.load_question(owner, args.run_id, include_history=True)
    commit = SupportGraphJournal.commit

    def crash_after_commit(self, key, request, result, events):
        saved = commit(self, key, request, result, events)
        if key == "observation:1":
            # Deliberately bypass Python finally/exception cleanup, like a lost
            # worker process. The database transaction has already committed.
            os._exit(79)
        return saved

    SupportGraphJournal.commit = crash_after_commit
    product = SupportReActEngine(
        Model(), Retrieval(), Tool(Path(args.call_log)), owner_id=owner,
        allowed_tools={"get_worker_status"}, counter=Counter(),
        persistence=SupportGraphPersistence(sessions, claim),
    )
    await runtime.execute(claim, product, question, messages=messages)
    raise AssertionError("fixture did not reach its committed observation crash point")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--attempt", type=int, required=True)
    parser.add_argument("--call-log", required=True)
    asyncio.run(execute(parser.parse_args()))
