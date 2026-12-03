"""Bounded real-provider probe on saved development-smoke compose requests.

Only the outgoing enable_thinking flag/thinking budget change. No Agent, MCP,
gold, review signature, deployment configuration or source corpus is changed.
Reasoning content is discarded by the existing text adapter and never saved.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
from pathlib import Path

from prepare_support_conflict_index import S6, digest, read, write


def thinking_client(expected_messages, *, enable_thinking=True):
    import httpx

    class ThinkingClient(httpx.AsyncClient):
        def __init__(self, **kwargs):
            super().__init__(**kwargs)
            self.actual_sends = 0

        async def send(self, request, **kwargs):
            data = json.loads(request.content)
            if not request.url.path.endswith("/chat/completions") or data.get("messages") != expected_messages:
                raise ValueError("exact_saved_compose_request_required")
            if self.actual_sends:
                raise ValueError("one_actual_attempt_per_case")
            data["enable_thinking"] = enable_thinking
            if enable_thinking:
                data["thinking_budget"] = 1024
            else:
                data.pop("thinking_budget", None)
            headers = {k: v for k, v in request.headers.items() if k.lower() != "content-length"}
            request = httpx.Request(request.method, request.url, headers=headers, json=data, extensions=request.extensions)
            self.actual_sends += 1
            return await super().send(request, **kwargs)

    return ThinkingClient


async def execute(args):
    from techresearch.config import settings
    from techresearch.providers import Bailian

    output = args.output.resolve()
    if output.exists() or output.parent != S6.resolve():
        raise ValueError("fresh_direct_s6_output_required")
    if len(args.case_id) != len(set(args.case_id)) or not 1 <= len(args.case_id) <= 2:
        raise ValueError("one_or_two_development_smoke_cases_required")
    saved = []
    for case_id in args.case_id:
        path = args.source / (case_id + "-agent.json")
        value = read(path)
        requests = [r for r in value["model_requests"] if r["method"] == "stream_text"]
        if len(requests) != 1:
            raise ValueError("one_saved_compose_request_required")
        messages = requests[0]["messages"]
        if [m["role"] for m in messages] != ["system", "user"]:
            raise ValueError("saved_compose_roles_invalid")
        saved.append((case_id, path, messages))
    output.mkdir(exist_ok=False)
    config, rows = settings(), []
    if args.chat_model:
        config = config.model_copy(update={"chat_model": args.chat_model})
    enabled = args.mode == "thinking"
    for case_id, path, messages in saved:
        Client = thinking_client(messages, enable_thinking=enabled)
        async with Client(timeout=45) as client:
            provider, pieces, error = Bailian(config, client=client), [], None
            try:
                async with asyncio.timeout(120):
                    async for piece in provider.stream_text(messages[0]["content"], messages[1]["content"]):
                        pieces.append(piece)
            except Exception as exc:
                error = type(exc).__name__
            row = {"case_id": case_id, "source_sha256": digest(path), "messages_sha256": hashlib.sha256(
                json.dumps(messages, ensure_ascii=False, sort_keys=True).encode()).hexdigest(),
                "chat_model": config.chat_model, "enable_thinking": enabled, "thinking_budget": 1024 if enabled else None,
                "actual_sends": client.actual_sends,
                "status": "failed" if error else "completed", "error_type": error,
                "answer": "".join(pieces), "provider_calls": provider.calls,
                "formal_quality_evaluation": False, "human_reviewed": False}
            rows.append(row)
            write(output / (case_id + ".json"), row)
            print(json.dumps({"case_id": case_id, "status": row["status"], "answer_characters": len(row["answer"]),
                              "actual_attempts": client.actual_sends}), flush=True)
    write(output / "manifest.json", {p.name: digest(p) for p in output.iterdir() if p.is_file()})
    return 0 if all(row["status"] == "completed" for row in rows) else 1


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--source", type=Path)
    parser.add_argument("--case-id", choices=["F00", "F01", "F02", "F03", "F04"], action="append")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--chat-model", choices=["qwen-plus", "qwen3-max", "qwen4-max"])
    parser.add_argument("--mode", choices=["thinking", "model"], default="thinking")
    args = parser.parse_args(argv)
    if not args.execute:
        print(json.dumps({"status": "dry_run", "actual_model_calls": False}))
        return 0
    if not args.source or not args.case_id or not args.output:
        parser.error("--execute requires --source --case-id and fresh --output")
    try:
        return asyncio.run(execute(args))
    except Exception as exc:
        print(json.dumps({"status": "failed", "error_type": type(exc).__name__}))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
