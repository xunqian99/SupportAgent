"""Actual model + product persistence when complete content precedes a TCP cut."""

from __future__ import annotations

import argparse
import asyncio
import json
import re
from pathlib import Path
from uuid import uuid4

from support_bailian_recording import make_recording_bailian
from support_bailian_three_round_check import (
    S6,
    _saved_round,
    check,
    guard_output_directory,
    write_json,
)
from support_provider_terminal_cut import TerminalCutClient, TerminalCutProxy


async def execute(scope, requested):
    import support_runtime_config_v2_check as facts
    from sqlalchemy import URL, create_engine
    from sqlalchemy.orm import sessionmaker

    from techresearch import worker
    from techresearch.config import Settings, settings
    from techresearch.support.current_review import validate_current_review_packet
    from techresearch.support.events import SupportEventStore
    from techresearch.support.index_snapshot import SupportIndexSnapshotService

    scope = scope.resolve(strict=True)
    check(scope.parent == S6.resolve(), "owned_evaluation_scope_required")
    owned = facts.read_json(scope / "evaluation-ownership.json")
    packet = validate_current_review_packet(facts.read_json(scope / "current-review-36/packet.json"))
    check(owned["database"] == "research_test" and owned["port"] == 15434
        and re.fullmatch(r"b07l6a_[a-f0-9]{32}", owned["schema"])
        and owned["owner_id"] == packet["owner_id"], "evaluation_scope_identity_mismatch")
    current = settings()
    check(current.chat_model == "qwen-plus" and bool(current.dashscope_api_key), "existing_qwen_plus_configuration_required")
    output = guard_output_directory(requested)
    url = URL.create("postgresql+psycopg", username="research", password="research", host="127.0.0.1", port=15434,
        database="research_test", query={"options": f"-csearch_path={owned['schema']},public -cstatement_timeout=45000"})
    engine = create_engine(url, pool_pre_ping=True)
    sessions = sessionmaker(engine, expire_on_commit=False)
    snapshots = SupportIndexSnapshotService(sessions, Path(owned["data_root"]), profile=packet["index_snapshot"]["embedding_profile"])
    before = snapshots.capture_bundle(owned["owner_id"], owned["version_ids"])
    check(before["index_snapshot"] == packet["index_snapshot"], "actual_index_changed")
    files_before, source_before = facts.tree_inventory(Path(owned["data_root"])), facts.source_hashes()
    config = Settings(_env_file=None, database_url=url.render_as_string(hide_password=False), redis_url="redis://127.0.0.1:1/0",
        dashscope_api_key=current.dashscope_api_key, model_base_url=current.model_base_url, chat_model=current.chat_model,
        embedding_model=current.embedding_model, embedding_dimensions=current.embedding_dimensions,
        rerank_model=current.rerank_model, rerank_url=current.rerank_url, data_dir=str(output / "unused-raw"),
        support_environments=[], support_mcp_connections=[], langfuse_public_key="", langfuse_secret_key="")
    originals = {k: getattr(worker, k) for k in ("settings", "make_sessions", "Bailian")}
    receipt = {"status": "running", "formal_quality_evaluation": False, "human_reviewed": False,
        "actual_broker_dispatch": False, "actual_mcp_calls": 0, "model": current.chat_model,
        "transport": "actual supplier SSE relayed through loopback HTTP; abort before forwarding stop"}
    try:
        store = SupportEventStore(sessions)
        accepted = store.append_user_message(owned["owner_id"], "完整外观草稿的传输边界",
            "请依据知识库，用两条完整短句说明Celery中队列深度与worker控制响应各能证明什么、不能证明什么。总长200字左右，附原文引用。",
            str(uuid4()))
        provider = make_recording_bailian(config, run_id=accepted["run_id"], round_number=1)
        actual_stream = provider.stream_text
        async with TerminalCutProxy(current.model_base_url, model=current.chat_model, api_key=current.dashscope_api_key) as proxy:
            async def stream(system, prompt):
                async with TerminalCutClient(proxy_base=proxy.base_url, upstream_base=current.model_base_url, timeout=45) as client:
                    provider.client = client
                    iterator = actual_stream(system, prompt)
                    characters = 0
                    try:
                        async for part in iterator:
                            yield part
                            # The product answer sink has committed this delta
                            # before it resumes the supplier iterator.
                            characters += len(part)
                            proxy.acknowledge(characters)
                    finally:
                        await iterator.aclose()
                        provider.client = None

            provider.stream_text = stream
            worker.settings = lambda: config
            worker.make_sessions = lambda _: sessions
            worker.Bailian = lambda _: provider
            result = await asyncio.to_thread(worker.support_run.run, accepted["run_id"])
            saved = _saved_round(store, sessions, owned["owner_id"], accepted, provider, result, 1)
            write_json(output / "run.json", saved, secrets=[current.dashscope_api_key])
            write_json(output / "transport.json", proxy.record, secrets=[current.dashscope_api_key])
        run = next(r for r in saved["snapshot"]["runs"] if r["id"] == accepted["run_id"])
        draft = next(m for m in saved["snapshot"]["messages"] if m["run_id"] == accepted["run_id"] and m["role"] == "assistant")
        check(proxy.record["upstream_requests"] == 1 and proxy.record["stop_observed"] and proxy.record["tcp_aborted"]
            and proxy.record["stop_forwarded"] is False and proxy.record.get("terminal_frame_has_content") is False
            and "error_type" not in proxy.record, "complete_content_before_cut_not_proven")
        check(bool(draft["content"]) and draft["content"] == proxy.record["forwarded_content"], "persisted_content_differs_from_supplier")
        check(run["status"] in {"partial", "failed"} and draft["status"] == "partial"
            and not any(e["type"] == "run.completed" for e in saved["events"]), "cut_incorrectly_marked_completed")
        write_json(output / "conflict-input.json", {"run": run, "draft": draft,
            "events": [e for e in saved["events"] if e["type"].startswith("run.")],
            "origin": "actual_complete_content_before_provider_terminal_tcp_cut"}, secrets=[current.dashscope_api_key])
        receipt.update(status="passed_actual_complete_content_transport_cut", run_id=run["id"], run_status=run["status"],
            draft_status=draft["status"], draft_characters=len(draft["content"]), actual_model_calls=len(provider.calls),
            language_completion_requires_review=True)
    except Exception as exc:
        receipt.update(status="failed", error_type=type(exc).__name__)
        if isinstance(exc, ValueError) and str(exc).isascii():
            receipt["failure_code"] = str(exc)
    finally:
        for k, original in originals.items():
            setattr(worker, k, original)
        receipt.update(worker_dependencies_restored=all(getattr(worker, k) is v for k, v in originals.items()),
            corpus_index_unchanged=before == snapshots.capture_bundle(owned["owner_id"], owned["version_ids"]),
            corpus_files_unchanged=files_before == facts.tree_inventory(Path(owned["data_root"])),
            source_files_unchanged=source_before == facts.source_hashes(), connections_returned=engine.pool.checkedout() == 0)
        engine.dispose()
        receipt["engine_disposed"] = True
        write_json(output / "acceptance.json", receipt, secrets=[current.dashscope_api_key])
        write_json(output / "manifest.json", {str(p.relative_to(output)): facts.file_identity(p)["sha256"]
            for p in output.rglob("*") if p.is_file()})
    print(json.dumps(receipt, ensure_ascii=False), flush=True)
    return 0 if receipt["status"].startswith("passed_actual_") and all(receipt[k] for k in
        ("worker_dependencies_restored", "corpus_index_unchanged", "corpus_files_unchanged", "source_files_unchanged", "connections_returned")) else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--scope", type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if not args.execute:
        print(json.dumps({"status": "dry_run", "actual_model_calls": False, "database_access": False}))
        return 0
    if args.scope is None or args.output is None:
        parser.error("--execute requires --scope and fresh --output")
    return asyncio.run(execute(args.scope, args.output))


if __name__ == "__main__":
    raise SystemExit(main())
