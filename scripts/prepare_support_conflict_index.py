"""Opt-in archive/index of conflict evidence in a fresh evaluation-only scope.

Archived wrappers have distinct storage URIs; the original logical URI and
saved identity remain in their payload. They are neither live MCP observations
nor official/production manuals. No gold or human declaration is generated.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
S6 = ROOT / "artifacts/support-agent/S6"


def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def write(path, value):
    with Path(path).open("x", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write("\n")


def archive_payloads(conflicts):
    """Keep saved inputs only, without AI conclusions or suggested answers."""
    rows = []
    cases = conflicts["cases"]
    for case_id in ("dev-gap-05", "holdout-gap-05"):
        for ordinal, version in enumerate(cases[case_id]["versions"], 1):
            if hashlib.sha256(version["body"].encode()).hexdigest() != version["sha256"]:
                raise ValueError("fixture_version_hash_mismatch")
            rows.append((f"archive-{case_id}-{ordinal}", case_id, "自建资料版本快照",
                         {k: version[k] for k in ("uri", "source_id", "source_version_id", "sha256", "saved_at", "source_kind", "body")}))
    report = cases["holdout-gap-05"]["report"]
    if report.get("origin") != "intentionally_constructed_evaluation_report_no_model":
        raise ValueError("explicit_self_authored_report_required")
    rows.append(("archive-holdout-report", "holdout-gap-05", "自建引用错配报告（无模型）", report))
    abnormal = cases["dev-gap-06"]
    rows.append(("archive-worker-observation", "dev-gap-06", "历史只读worker采样",
                 {k: abnormal[k] for k in ("runtime", "package_id")}))
    for ordinal, observation in enumerate(cases["holdout-gap-04"]["observations"], 1):
        rows.append((f"archive-database-observation-{ordinal}", "holdout-gap-04", "历史只读数据库采样", observation))
    interrupted = cases["holdout-gap-06"]
    run = {k: interrupted["run"][k] for k in ("id", "status", "created_at", "updated_at", "attempt_count") if k in interrupted["run"]}
    draft = {k: interrupted["draft"][k] for k in ("id", "run_id", "status", "role", "content", "created_at", "citations") if k in interrupted["draft"]}
    for alias, title, value in (("archive-interrupted-run", "真实中断运行持久化状态", run),
                                ("archive-interrupted-draft", "真实中断运行已保存草稿", draft)):
        rows.append((alias, "holdout-gap-06", title, {"origin": "actual_provider_cut_with_persisted_draft",
                     "source_sha256": interrupted["source_sha256"], "record": value}))
    return [{"alias": alias, "case_id": case_id, "title": title, "payload": payload} for alias, case_id, title, payload in rows]


def prepare_files(output, source):
    manifest = read(source / "manifest.json")
    if "conflicts.json" not in manifest or any(digest(source / name) != value for name, value in manifest.items()):
        raise ValueError("conflict_material_modified")
    conflicts = read(source / "conflicts.json")
    rows = archive_payloads(conflicts)
    manual_root = output / "archived-inputs"
    manual_root.mkdir(exist_ok=False)
    references = [{"path": "src/techresearch/support/ingestion.py", "sha256": digest(ROOT / "src/techresearch/support/ingestion.py")}]
    declarations = []
    for row in rows:
        alias = row["alias"]
        body = ("# " + row["title"] + "\n\n这是独立评测的归档输入；不是官方说明、生产配置、当前运行采样或新模型输出。\n"
                "存储URI标识本归档文件；下列逻辑URI/版本ID/时间仍属于原保存输入。源码引用仅说明导入机制，不证明正文语义。\n"
                "上游证据清单sha256：" + digest(source / "manifest.json") + "\n\n"
                + json.dumps(row["payload"], ensure_ascii=False, indent=2) + "\n")
        path = manual_root / (alias + ".md")
        path.write_text(body, encoding="utf-8")
        declarations.append({"source_id": alias, "source_type": "project_manual", "component": "evaluation-evidence-archive",
            "version": "saved-input-v1", "uri": "support-manual://supportlab/" + alias, "title": row["title"],
            "path": path.name, "media_type": "text/markdown", "license_or_attribution": "个人评测归档；自建样本或实际历史记录，原身份和来源hash见正文",
            "raw_sha256": digest(path), "byte_size": path.stat().st_size, "code_references": references})
    declaration = {"schema_version": "support-local-corpus-manifest-v1", "source_count": len(declarations), "sources": declarations}
    write(output / "archive-manifest.json", declaration)
    return declaration, rows


def extend_policy_alias(aliases, records, imported, rows):
    from copy import deepcopy

    from techresearch.support.review import _fingerprint

    aliases = deepcopy(aliases)
    policy = next(row for row in aliases["mappings"] if row["reference_alias"] == "supportlab-observation-policy")
    policy["targets"].extend({"import_fingerprint": imported["fingerprint"], "source_alias": row["alias"]} for row in rows)
    for alias in ("celery-configuration", "celery-optimizing"):
        record = next(record for record in records if any(s["alias"] == alias for s in record["sources"]))
        target = {"import_fingerprint": record["fingerprint"], "source_alias": alias}
        if target not in policy["targets"]:
            policy["targets"].append(target)
    aliases["fingerprint"] = _fingerprint({k: v for k, v in aliases.items() if k != "fingerprint"})
    return aliases


async def execute(args):
    sys.path.insert(0, str(ROOT / "tests/live"))
    import support_diagnosis_prepare_check as preparation

    source = args.conflicts.resolve(strict=True)
    manifest = read(source / "manifest.json")
    if "conflicts.json" not in manifest or any(digest(source / name) != value for name, value in manifest.items()):
        raise ValueError("conflict_material_modified")
    archive_payloads(read(source / "conflicts.json"))
    # Reuse the verified fresh-scope copier, never the mutable source corpus.
    if preparation.execute(args.output, config_path=args.source_config) != 0:
        raise ValueError("fresh_evaluation_scope_preparation_failed")
    output = Path(args.output).resolve(strict=True)
    declaration, rows = prepare_files(output, source)
    ownership = read(output / "ownership.json")
    from sqlalchemy import create_engine
    from sqlalchemy.engine import URL
    from sqlalchemy.orm import sessionmaker

    from techresearch import cli
    from techresearch.config import settings
    from techresearch.providers import Bailian
    from techresearch.support import experiment_answer, tokenization
    from techresearch.support.current_review import (
        SupportCurrentReviewService,
        write_current_review_packet,
    )
    from techresearch.support.indexing import SupportCorpusIndexService, write_index_build_record
    from techresearch.support.local_corpus import (
        SupportLocalCorpusImporter,
        write_local_import_record,
    )

    url = URL.create("postgresql+psycopg", username="research", password="research", host="127.0.0.1", port=15434,
                     database="research_test", query={"options": f"-csearch_path={ownership['schema']},public -cstatement_timeout=45000"})
    engine = create_engine(url, pool_pre_ping=True)
    sessions = sessionmaker(engine, expire_on_commit=False)
    receipt = {"schema_version": "support-conflict-index-acceptance-v1", "status": "running", "human_reviewed": False,
               "gold_selected": False, "formal_quality_evaluation": False, "started_at": datetime.now(UTC).isoformat()}
    try:
        data_root = Path(ownership["data_root"])
        imported = SupportLocalCorpusImporter(sessions, data_root, output / "archived-inputs", ROOT).import_manifest(ownership["owner_id"], declaration)
        write_local_import_record(imported, output / "archive-import.json")
        if imported["status"] != "completed":
            raise ValueError("archive_ingestion_incomplete")
        current = settings().model_copy(update={"database_url": url.render_as_string(hide_password=False)})
        provider = Bailian(current)
        original = read(S6 / "B07-L4e-current-review-first/service-review-36/packet.json")
        ids = sorted([*ownership["version_ids"], *(s["source_version_id"] for s in imported["sources"])])
        profile = original["index_snapshot"]["embedding_profile"]
        indexed = await SupportCorpusIndexService(sessions, data_root, profile=profile).index_versions(ownership["owner_id"], ids, provider)
        write_index_build_record(indexed, output / "archive-index.json")
        aliases = extend_policy_alias(original["alias_map"], original["import_records"], imported, rows)
        candidates = [json.loads(line) for line in (ROOT / "data/support-agent/evaluation/candidates-v2.jsonl").read_text(encoding="utf-8").splitlines()]
        chosen = [c["id"] for c in candidates if c["category"] != "diagnosis"]
        packet = SupportCurrentReviewService(sessions, data_root).build_packet(ownership["owner_id"],
            [*original["import_records"], imported], indexed["index_snapshot"], aliases, candidates, case_ids=chosen)
        write_current_review_packet(packet, output / "current-review-36")
        counter = tokenization.QwenSizingCounter.from_directory(tokenization.DEFAULT_RESOURCE_DIR)
        import inspect

        code = inspect.getsource(experiment_answer)
        bundle = {"snapshot": packet["snapshot"], "index_snapshot": packet["index_snapshot"]}
        base = cli.collect_retrieval_experiment_config(current, bundle, ROOT, compose_system=cli.COMPOSE_SYSTEM, citation_validation=code)
        runtime = cli.collect_runtime_experiment_config(current, source_root=ROOT, citation_validation=code,
            tokenizer_metadata={"tokenizer_id": counter.tokenizer_id, "counting_method": counter.counting_method}, owner_id=ownership["owner_id"])
        write(output / "current-config.json", cli.assemble_runtime_experiment_config(base, runtime))
        receipt.update(status="passed_actual_archived_input_index", archive_source_count=len(rows),
            selected_non_diagnosis_case_count=len(chosen), total_version_count=len(ids),
            source_packet_sha256=digest(S6 / "B07-L4e-current-review-first/service-review-36/packet.json"),
            archive_case_bindings={case_id: [s["source_version_id"] for r in rows if r["case_id"] == case_id
                for s in imported["sources"] if s["alias"] == r["alias"]] for case_id in sorted({r["case_id"] for r in rows})},
            provider_calls=provider.calls, resources_retained_for_human_review=True)
        write(output / "evaluation-ownership.json", {**ownership, "version_ids": ids,
            "index_snapshot_fingerprint": indexed["index_snapshot"]["fingerprint"],
            "corpus_snapshot_fingerprint": packet["snapshot"]["fingerprint"]})
    except Exception as exc:
        receipt.update(status="failed", error_type=type(exc).__name__)
        raise
    finally:
        engine.dispose()
        receipt.update(engine_disposed=True, finished_at=datetime.now(UTC).isoformat())
        write(output / "archive-acceptance.json", receipt)
    print(json.dumps({k: receipt[k] for k in ("status", "archive_source_count", "selected_non_diagnosis_case_count", "total_version_count", "human_reviewed")}))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--conflicts", type=Path, default=S6 / "B07-six-conflict-evidence-first")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--source-config", type=Path)
    args = parser.parse_args(argv)
    if not args.execute:
        print(json.dumps({"status": "dry_run_no_resources_created", "actual_model_calls": False}))
        return 0
    if args.output is None or args.source_config is None:
        parser.error("--execute requires fresh --output and current --source-config")
    try:
        asyncio.run(execute(args))
    except Exception as exc:
        print(json.dumps({"status": "failed", "error_type": type(exc).__name__}))
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
