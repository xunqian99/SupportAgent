"""Test-only formal worker exit after a real MCP observation commits.

Only research_test is permitted. Model and sizing counter remain scripted.
All MCP credentials arrive through the child environment and are never printed.
"""

import argparse
import json
import os

from sqlalchemy.engine import make_url

from techresearch import worker
from techresearch.config import Settings
from techresearch.support.checkpoints import SupportGraphJournal
from techresearch.support.tokenization import QwenSizingCounter


class Counter:
    tokenizer_id = "test-character-sizing-v1"
    counting_method = "test-only-characters"

    def count(self, text):
        return len(text)


class Provider:
    async def generate(self, system, prompt, schema):
        return schema.model_validate({"kind": "call_tool", "tool_name": "get_worker_status", "arguments": {"environment_id": "demo"}})


def main(run_id):
    database = os.environ["RESEARCH_TEST_DATABASE_URL"]
    if make_url(database).database != "research_test":
        raise RuntimeError("MCP crash fixture only permits research_test")
    config = Settings(_env_file=None, database_url=database,
        support_environments=json.loads(os.environ["SUPPORT_TEST_ENVIRONMENTS"]),
        support_mcp_connections=json.loads(os.environ["SUPPORT_TEST_CONNECTIONS"]),
    )
    worker.settings = lambda: config
    worker.Bailian = lambda _: Provider()
    QwenSizingCounter.from_directory = classmethod(lambda cls, path: Counter())
    original = SupportGraphJournal.commit

    def exit_after_observation(self, key, request, result, events):
        saved = original(self, key, request, result, events)
        if key == "observation:1":
            os._exit(78)
        return saved

    SupportGraphJournal.commit = exit_after_observation
    worker.support_run.run(run_id)
    raise AssertionError("did not reach committed real MCP observation")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--run-id", required=True)
    main(parser.parse_args().run_id)
