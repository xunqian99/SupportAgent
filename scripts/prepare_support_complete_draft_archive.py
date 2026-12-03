"""Import the actual terminal-cut run, draft and transport into the owned scope."""

from __future__ import annotations

import argparse
import asyncio
import inspect
import json
import re
from pathlib import Path

from prepare_support_conflict_index import ROOT, S6, digest, read, write


def cut_payloads(source):
    manifest = read(source / "manifest.json")
    if (not {"acceptance.json", "conflict-input.json", "transport.json"} <= manifest.keys()
            or any(digest(source / name) != value for name, value in manifest.items())):
        raise ValueError("actual_cut_material_modified")
    receipt, value, transport = (read(source / name) for name in ("acceptance.json", "conflict-input.json", "transport.json"))
    if (receipt["status"] != "passed_actual_complete_content_transport_cut" or value["run"]["status"] not in {"partial", "failed"}
            or value["draft"]["status"] != "partial" or value["draft"]["content"] != transport["forwarded_content"]
            or not transport["stop_observed"] or transport["stop_forwarded"] or not transport["tcp_aborted"]
            or transport["terminal_frame_has_content"] or "error_type" in transport):
        raise ValueError("actual_complete_content_cut_required")
    return [{"alias": "archive-complete-content-cut-" + kind, "payload": payload}
            for kind, payload in (("run", value["run"]), ("draft", value["draft"]), ("transport", transport))]


async def execute(args):
    from sqlalchemy import URL, create_engine
    from sqlalchemy.orm import sessionmaker

    from techresearch import cli
    from techresearch.config import settings
    from techresearch.providers import Bailian
    from techresearch.support import experiment_answer, tokenization
    from techresearch.support.current_review import (
        SupportCurrentReviewService,
        validate_current_review_packet,
        write_current_review_packet,
    )
    from techresearch.support.index_snapshot import SupportIndexSnapshotService
    from techresearch.support.indexing import SupportCorpusIndexService, write_index_build_record
    from techresearch.support.local_corpus import (
        SupportLocalCorpusImporter,
        write_local_import_record,
    )
    from techresearch.support.review import _fingerprint

    source, cut, output = args.scope.resolve(strict=True), args.cut.resolve(strict=True), args.output.resolve()
    if source.parent != S6.resolve() or cut.parent != S6.resolve() or output.parent != S6.resolve() or output.exists():
        raise ValueError("owned_scope_and_fresh_direct_s6_output_required")
    rows = cut_payloads(cut)
    owned, packet = read(source / "evaluation-ownership.json"), validate_current_review_packet(read(source / "current-review-36/packet.json"))
    if (owned["database"] != "research_test" or owned["port"] != 15434
            or not re.fullmatch(r"b07l6a_[a-f0-9]{32}", owned["schema"]) or owned["owner_id"] != packet["owner_id"]):
        raise ValueError("owned_evaluation_scope_required")
    output.mkdir(exist_ok=False)
    manual = output / "archived-inputs"
    manual.mkdir()
    declarations = []
    for row in rows:
        path = manual / (row["alias"] + ".md")
        path.write_text("# 真实完整正文后的终止帧前中断：" + row["alias"] + "\n\n"
            "这是保存的评测归档输入，不是当前运行状态、官方手册或新的模型输出。\n"
            "来源清单sha256：" + digest(cut / "manifest.json") + "\n\n"
            + json.dumps(row["payload"], ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        declarations.append({"source_id": row["alias"], "source_type": "project_manual", "component": "evaluation-evidence-archive",
            "version": "actual-terminal-cut-v1", "uri": "support-manual://supportlab/" + row["alias"],
            "title": "真实完整正文传输中断归档 · " + row["alias"].rsplit("-", 1)[-1], "path": path.name,
            "media_type": "text/markdown", "license_or_attribution": "个人实际验收记录；原运行/时间/传输hash见正文",
            "raw_sha256": digest(path), "byte_size": path.stat().st_size,
            "code_references": [{"path": "src/techresearch/support/ingestion.py", "sha256": digest(ROOT / "src/techresearch/support/ingestion.py")}]})
    declaration = {"schema_version": "support-local-corpus-manifest-v1", "source_count": len(rows), "sources": declarations}
    write(output / "archive-manifest.json", declaration)
    url = URL.create("postgresql+psycopg", username="research", password="research", host="127.0.0.1", port=15434,
        database="research_test", query={"options": f"-csearch_path={owned['schema']},public -cstatement_timeout=45000"})
    engine = create_engine(url, pool_pre_ping=True)
    sessions = sessionmaker(engine, expire_on_commit=False)
    receipt = {"status": "running", "human_reviewed": False, "gold_selected": False, "formal_quality_evaluation": False,
        "actual_cut_manifest_sha256": digest(cut / "manifest.json")}
    try:
        root, old_ids, owner = Path(owned["data_root"]), owned["version_ids"], owned["owner_id"]
        profile = packet["index_snapshot"]["embedding_profile"]
        snapshots = SupportIndexSnapshotService(sessions, root, profile=profile)
        before = snapshots.capture_bundle(owner, old_ids)
        if before["index_snapshot"] != packet["index_snapshot"]:
            raise ValueError("prior_evaluation_index_changed")
        imported = SupportLocalCorpusImporter(sessions, root, manual, ROOT).import_manifest(owner, declaration)
        write_local_import_record(imported, output / "archive-import.json")
        if imported["status"] != "completed":
            raise ValueError("actual_cut_archive_import_incomplete")
        current = settings().model_copy(update={"database_url": url.render_as_string(hide_password=False)})
        provider = Bailian(current)
        ids = sorted([*old_ids, *(s["source_version_id"] for s in imported["sources"])])
        indexed = await SupportCorpusIndexService(sessions, root, profile=profile).index_versions(owner, ids, provider)
        write_index_build_record(indexed, output / "archive-index.json")
        aliases = packet["alias_map"]
        policy = next(r for r in aliases["mappings"] if r["reference_alias"] == "supportlab-observation-policy")
        policy["targets"].extend({"import_fingerprint": imported["fingerprint"], "source_alias": r["alias"]} for r in rows)
        aliases["fingerprint"] = _fingerprint({k: v for k, v in aliases.items() if k != "fingerprint"})
        candidates = [json.loads(line) for line in (ROOT / "data/support-agent/evaluation/candidates-v2.jsonl").read_text(encoding="utf-8").splitlines()]
        updated = SupportCurrentReviewService(sessions, root).build_packet(owner,
            [*packet["import_records"], imported], indexed["index_snapshot"], aliases, candidates,
            case_ids=[c["id"] for c in candidates if c["category"] != "diagnosis"])
        write_current_review_packet(updated, output / "current-review-36")
        counter = tokenization.QwenSizingCounter.from_directory(tokenization.DEFAULT_RESOURCE_DIR)
        code = inspect.getsource(experiment_answer)
        base = cli.collect_retrieval_experiment_config(current, {"snapshot": updated["snapshot"], "index_snapshot": updated["index_snapshot"]},
            ROOT, compose_system=cli.COMPOSE_SYSTEM, citation_validation=code)
        runtime = cli.collect_runtime_experiment_config(current, source_root=ROOT, citation_validation=code,
            tokenizer_metadata={"tokenizer_id": counter.tokenizer_id, "counting_method": counter.counting_method}, owner_id=owner)
        write(output / "current-config.json", cli.assemble_runtime_experiment_config(base, runtime))
        write(output / "evaluation-ownership.json", {**owned, "version_ids": ids,
            "index_snapshot_fingerprint": indexed["index_snapshot"]["fingerprint"], "corpus_snapshot_fingerprint": updated["snapshot"]["fingerprint"]})
        bindings = read(args.previous_archive / "archive-acceptance.json")["archive_case_bindings"]
        bindings["holdout-gap-06"] = [s["source_version_id"] for s in imported["sources"]]
        if snapshots.capture_bundle(owner, old_ids) != before:
            raise ValueError("prior_33_versions_changed")
        receipt.update(status="passed_actual_archived_input_index", archive_source_count=len(rows), total_version_count=len(ids),
            archive_case_bindings=bindings, prior_33_versions_unchanged=True, provider_calls=provider.calls,
            resources_retained_for_human_review=True)
    except Exception as exc:
        receipt.update(status="failed", error_type=type(exc).__name__)
        raise
    finally:
        engine.dispose()
        receipt["engine_disposed"] = True
        write(output / "archive-acceptance.json", receipt)
    print(json.dumps({k: receipt[k] for k in ("status", "archive_source_count", "total_version_count", "human_reviewed")}))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--scope", type=Path)
    parser.add_argument("--cut", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--previous-archive", type=Path, default=S6 / "B07-conflict-index-second")
    args = parser.parse_args(argv)
    if not args.execute:
        print(json.dumps({"status": "dry_run", "database_access": False, "actual_model_calls": False}))
        return 0
    if args.scope is None or args.cut is None or args.output is None:
        parser.error("--execute requires --scope --cut and fresh --output")
    try:
        asyncio.run(execute(args))
    except Exception as exc:
        print(json.dumps({"status": "failed", "error_type": type(exc).__name__}))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
