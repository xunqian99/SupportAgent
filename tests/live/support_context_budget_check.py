"""Opt-in, network-free context sizing acceptance using pinned real resources.

This checks the local tokenizer and actual adapter input template, never calls
a model, and is intentionally outside the default deterministic pytest suite.
"""

import argparse
import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path

from techresearch.providers import structured_chat_messages
from techresearch.support.agent import AgentAction
from techresearch.support.context_budget import ContextBudgetError, ContextBuilder, canonical_json
from techresearch.support.tokenization import DEFAULT_RESOURCE_DIR, QwenSizingCounter

ROOT = Path(__file__).resolve().parents[2]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    counter = QwenSizingCounter.from_directory(DEFAULT_RESOURCE_DIR)
    question = "worker 的 socket_timeout 为什么超时？中文与 emoji 🙂、JSON 配置怎么查？"
    history = [{
        "message_id": f"live-history-{i}", "role": "assistant",
        "content": f"历史{i}：worker 当时超时，不代表当前状态。🙂\n" * 180,
        "environment_id": "old-env", "created_at": "2026-11-21T00:00:00Z",
    } for i in range(20)]
    observations = [{
        "observation_id": f"live-observation-{i}", "kind": "tool", "environment_id": "new-env",
        "tool_name": "get_recent_logs", "observed_at": "2026-11-22T00:00:00Z",
        "result": {"logs": "worker INFO waiting 🙂\n" * 1800 + "worker ERROR socket_timeout\n"},
    } for i in range(6)]
    results = []
    for name, messages, records in [
        ("empty", [], []),
        ("twelve_including_current", history[:11], []),
        ("thirteen_including_current", history[:12], []),
        ("long_history_and_six_observations", history, observations),
    ]:
        system = "仅用有出处的证据回答；历史不是当前采样。"
        built = ContextBuilder(counter).build(
            system=system, schema=AgentAction, question=question,
            messages=[*messages, {"message_id": "current", "role": "user", "content": question}],
            confirmed_context={"environment_id": "new-env"}, context_revision=3,
            observations=records, allowed_tools=["get_recent_logs"], step=1,
            limits={"max_steps": 12, "max_tool_calls": 20},
        )
        wire = canonical_json(structured_chat_messages(system, built.prompt, AgentAction))
        size = counter.count(wire)
        assert size == built.metadata["total_sizing_tokens"] <= 12000
        assert hashlib.sha256(wire.encode("utf-8")).hexdigest() == built.metadata["request_sha256"]
        data = json.loads(built.prompt)
        assert data["question"] == question and len(data["messages"]) <= 11
        assert data["confirmed_context"] == {"environment_id": "new-env"}
        by_id = {item["message_id"]: item for item in history}
        for entry in data["history_summary"]:
            assert entry["excerpt"] == by_id[entry["message_id"]]["content"][entry["start"]:entry["end"]]
        if records:
            assert "socket_timeout" in built.prompt
        results.append({"scenario": name, "total_sizing_tokens": size,
                        "full_messages": len(data["messages"]), "summary_entries": len(data["history_summary"]),
                        "observation_entries": len(data["observations"]), "status": "passed"})
    try:
        ContextBuilder(counter).build(
            system="保护完整当前问题", schema=AgentAction, question="超长中文问题🙂" * 8000,
            messages=[], confirmed_context={}, context_revision=0, observations=[],
            allowed_tools=[], step=1, limits={},
        )
    except ContextBudgetError:
        results.append({"scenario": "oversized_essential_input", "status": "passed", "error_code": "context_budget_exceeded"})
    else:
        raise AssertionError("oversized essential input unexpectedly accepted")
    result = {
        "recorded_at": datetime.now(UTC).isoformat(), "status": "passed",
        "scope": "real pinned local tokenizer + adapter request template; no network/model/MCP",
        "tokenizer_id": counter.tokenizer_id, "counting_method": counter.counting_method,
        "real_model": "not_run", "cases": results,
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
