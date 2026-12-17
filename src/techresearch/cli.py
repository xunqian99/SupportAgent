import argparse
import asyncio
import hashlib
import inspect
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from .acquisition import WebTools
from .config import settings
from .evaluation import aggregate, fingerprint, validate_dataset, verify_freeze
from .evidence import validate_evidence
from .github_mcp import GitHubMCP
from .providers import Bailian, ProviderError
from .retrieval import Library
from .storage import Source, SourceVersion, User, make_sessions
from .support.answer import COMPOSE_SYSTEM
from .support.evaluation import load_support_reviewed_packet
from .support.experiment_config_v2 import (
    assemble_runtime_experiment_config,
    collect_runtime_experiment_config,
    validate_bound_runtime_config,
    write_bound_runtime_config,
)
from .support.graph import SYSTEM
from .support.index_snapshot import SupportIndexSnapshotService
from .support.runtime_config import (
    collect_retrieval_experiment_config,
    write_retrieval_experiment_config,
)


def write_json(path: str | Path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")


async def support_lab_host(args):
    from .supportlab_control_files import ManifestStore
    from .supportlab_host import check_lab, register_lab

    store = ManifestStore(args.control_root)
    if args.host_action == "prepare-delay":
        from .supportlab_delay_host import prepare_delay_directory

        public = prepare_delay_directory(
            args.instance_id, args.delay_directory, control_root=args.control_root,
        )
    elif args.host_action == "register":
        result = await register_lab(
            instance_id=args.instance_id, project=args.project, environment_id=args.environment_id,
            owner_id=args.owner_id, queue=args.queue, worker_name=args.worker_name,
            container_ids={role: getattr(args, role + "_id") for role in
                           ("api", "mcp", "worker", "redis", "postgres", "downstream")},
            network_id=args.network_id, store=store,
        )
        public = result.model_dump(mode="json")
    elif args.host_action == "check":
        public = await check_lab(instance_id=args.instance_id, store=store)
    elif args.host_action in {"bind-delay", "check-delay"}:
        from .supportlab_delay_host import DelayBindingManager
        from .supportlab_fault_journal import FaultJournal

        manager = DelayBindingManager(store, FaultJournal(args.control_root))
        if args.host_action == "bind-delay":
            public = await manager.bind(args.instance_id, args.delay_directory)
        else:
            public = await manager.verify(args.instance_id)
    else:
        from .supportlab_fault_control import FaultController
        from .supportlab_fault_journal import FaultJournal

        controller = FaultController(store, FaultJournal(args.control_root))
        if args.host_action == "setup":
            public = await controller.setup(args.instance_id, args.scenario, args.request_id)
        elif args.host_action == "reset":
            public = await controller.reset(args.instance_id, args.request_id)
        else:
            public = await controller.verify(args.instance_id, scenario=args.scenario)
    print(json.dumps(public, ensure_ascii=False, indent=2))


def support_evaluate_gate(args):
    """Run the SupportAgent dataset/freeze preflight without calling a model."""

    from .support.evaluation import support_evaluation_gate

    freeze = None
    if args.freeze:
        freeze = _read_corpus_object(Path(args.freeze), "冻结文件")
    actual = None
    if args.actual:
        actual = _read_corpus_object(Path(args.actual), "实验配置")
    try:
        result = support_evaluation_gate(
            args.dataset, split=args.split, freeze=freeze, actual=actual,
            allow_unreviewed=args.allow_unreviewed, case_ids=getattr(args, "case_id", None),
        )
    except (OSError, UnicodeError):
        raise ValueError("评测题集不可读取，请检查文件与权限。") from None
    print(json.dumps(result, ensure_ascii=False, indent=2))


async def support_runtime_config_v2(args):
    """Capture complete index/code facts and the actual text-answer metadata."""
    from .support import experiment_answer, tokenization

    try:
        _require_new_corpus_output(args.output)
    except OSError:
        raise ValueError("配置输出目标不可访问，请检查目录和权限。") from None
    version_ids = args.version_id
    if (type(version_ids) is not list or not version_ids
            or any(type(item) is not str or not item.strip() or item != item.strip()
                   for item in version_ids)
            or len(set(version_ids)) != len(version_ids)):
        raise ValueError("资料版本必须非空、非重复且为文本")
    sessions = None
    try:
        config = settings()
        sessions = make_sessions(config)
        user_id = owner(sessions, args.username)
        profile = {"model": config.embedding_model, "dimensions": config.embedding_dimensions,
                   "profile_version": "bailian-v1"}
        bundle = SupportIndexSnapshotService(
            sessions, args.data_root, profile=profile,
        ).capture_bundle(user_id, list(version_ids))
        counter = tokenization.QwenSizingCounter.from_directory(tokenization.DEFAULT_RESOURCE_DIR)
        citation_validation = inspect.getsource(experiment_answer)
        base = collect_retrieval_experiment_config(
            config, bundle, Path.cwd(), compose_system=COMPOSE_SYSTEM,
            citation_validation=citation_validation,
        )
        runtime = collect_runtime_experiment_config(
            config, source_root=Path.cwd(), citation_validation=citation_validation,
            tokenizer_metadata={"tokenizer_id": counter.tokenizer_id,
                                "counting_method": counter.counting_method}, owner_id=user_id,
        )
        declaration = assemble_runtime_experiment_config(base, runtime)
        destination = write_bound_runtime_config(declaration, args.output)
    except (OSError, RuntimeError, SQLAlchemyError):
        raise ValueError("完整Support配置采集失败，请检查数据库、资料、tokenizer和目录权限。") from None
    finally:
        engine = getattr(sessions, "kw", {}).get("bind") if sessions is not None else None
        if engine is not None:
            engine.dispose()
    print(json.dumps({"status": "configuration_validated", "output": str(destination),
                      "versions": len(version_ids)}, ensure_ascii=False))


async def support_runtime_config(args):
    """Collect the current Support index and export a complete declaration."""
    _require_new_corpus_output(args.output)
    version_ids = args.version_id
    if (type(version_ids) is not list or not version_ids
            or any(type(value) is not str or not value.strip() for value in version_ids)
            or len(set(version_ids)) != len(version_ids)):
        raise ValueError("资料版本必须非空、非重复且为文本")
    config = settings()
    sessions = None
    try:
        sessions = make_sessions(config)
        user_id = owner(sessions, args.username)
        profile = {
            "model": config.embedding_model,
            "dimensions": config.embedding_dimensions,
            "profile_version": "bailian-v1",
        }
        bundle = SupportIndexSnapshotService(sessions, args.data_root, profile=profile).capture_bundle(
            user_id, version_ids,
        )
        declaration = collect_retrieval_experiment_config(
            config, bundle, Path.cwd(), compose_system=SYSTEM + COMPOSE_SYSTEM,
            citation_validation=inspect.getsource(validate_evidence),
        )
        destination = write_retrieval_experiment_config(declaration, args.output)
    except (OSError, RuntimeError):
        raise ValueError("当前Support配置采集失败，请检查隔离数据库、资料和权限。") from None
    finally:
        engine = getattr(sessions, "kw", {}).get("bind") if sessions is not None else None
        if engine is not None:
            engine.dispose()
    print(json.dumps({"status": "configuration_validated", "output": str(destination),
                      "versions": len(version_ids)}, ensure_ascii=False))


async def support_evaluate(args):
    """Preflight by default; run the real experiment only with ``--execute``."""

    if not args.execute:
        support_evaluate_gate(args)
        return

    if getattr(args, "scheme", "all") != "all" or getattr(args, "ablation", "none") != "none":
        raise ValueError("Support检索实验固定三方案，当前仅支持scheme=all、ablation=none；不会忽略所选实验。")
    if args.allow_unreviewed:
        raise ValueError("正式实验禁止未人审候选题；请先完成人工核对")
    if not args.username:
        raise ValueError("正式实验需要用户名")
    if not args.actual:
        raise ValueError("当前Support实验执行器尚未接通；需要完整actual配置")
    # Reject a destination before reading the dataset or constructing any
    # billable provider/session. The final writer will still re-check it.
    _require_new_corpus_output(Path(args.output))
    if not getattr(args, "reviewed_packet", None) or not getattr(args, "source_packet", None):
        raise ValueError("正式实验必须提供人工审核的reviewed packet及其原始未审包")
    actual = _read_corpus_object(Path(args.actual), "实验配置")
    actual = validate_bound_runtime_config(actual)
    base = actual["base_config"]
    try:
        cases = load_support_reviewed_packet(
            args.reviewed_packet, args.source_packet, expected_config=actual,
        )
    except (OSError, UnicodeError):
        raise ValueError("评测题集不可读取，请检查文件与权限。") from None
    from .support.evaluation import support_evaluation_gate
    support_evaluation_gate(
        args.dataset, split=args.split, actual=actual, freeze=(
            _read_corpus_object(Path(args.freeze), "冻结文件") if args.freeze else None
        ), case_ids=getattr(args, "case_id", None), cases_override=cases,
    )
    if not args.data_root:
        raise ValueError("当前Support实验执行器尚未接通；正式运行需要data-root")
    config = settings()
    if not config.dashscope_api_key:
        raise ProviderError("缺少 DASHSCOPE_API_KEY；不能运行真实 SupportAgent 实验")
    sessions = make_sessions(config)
    engine = getattr(sessions, "kw", {}).get("bind")
    try:
        user_id = owner(sessions, args.username)
        if user_id != base["owner_id"]:
            raise ValueError("实验配置归属与当前用户不一致")
        index = base["corpus"]["index_snapshot"]
        bundle = SupportIndexSnapshotService(
            sessions, args.data_root, profile=index["embedding_profile"],
        ).capture_bundle(user_id, index["version_ids"])
        from .support import experiment_answer, tokenization

        counter = tokenization.QwenSizingCounter.from_directory(tokenization.DEFAULT_RESOURCE_DIR)
        citation_code = inspect.getsource(experiment_answer)
        current_base = collect_retrieval_experiment_config(
            config, bundle, Path.cwd(), compose_system=COMPOSE_SYSTEM,
            citation_validation=citation_code,
        )
        current_runtime = collect_runtime_experiment_config(
            config, source_root=Path.cwd(), citation_validation=citation_code,
            tokenizer_metadata={"tokenizer_id": counter.tokenizer_id,
                                "counting_method": counter.counting_method}, owner_id=user_id,
        )
        current = assemble_runtime_experiment_config(current_base, current_runtime)
        if json.dumps(current, sort_keys=True, ensure_ascii=False) != json.dumps(actual, sort_keys=True, ensure_ascii=False):
            raise ValueError("actual配置与当前Support资料、索引或运行参数不一致")
        from .support.experiment_answer import SupportVerifiedAnswerService
        from .support.experiment_results import SCHEMA_VERSION, write_experiment_result
        from .support.experiment_retrieval import SupportVerifiedRetrievalService
        from .support.experiment_runner import SupportRetrievalExperimentRunner

        bailian = Bailian(config)
        provider = bailian
        runner = SupportRetrievalExperimentRunner(
            retrieval=SupportVerifiedRetrievalService(
                sessions, args.data_root, expected_index=index,
            ),
            provider=provider, owner_id=user_id, version_ids=index["version_ids"],
            corpus_snapshot_fingerprint=index["corpus_snapshot_fingerprint"],
            index_snapshot_fingerprint=index["fingerprint"],
            answer_service=SupportVerifiedAnswerService(counter=counter),
        )
        selected_ids = set(getattr(args, "case_id", None) or [case["id"] for case in cases])
        selected = [case for case in cases if case["id"] in selected_ids and case["split"] == args.split]
        started_at = datetime.now(UTC).isoformat()
        rows = await runner.run(selected, schemes=base["schemes"])
        result = {
            "schema_version": SCHEMA_VERSION,
            "config_fingerprint": fingerprint(actual),
            "dataset_fingerprint": fingerprint(selected),
            "index_snapshot_fingerprint": index["fingerprint"],
            "corpus_snapshot_fingerprint": index["corpus_snapshot_fingerprint"],
            "owner_id": user_id, "split": args.split, "schemes": list(base["schemes"]),
            "rows": rows, "started_at": started_at, "finished_at": datetime.now(UTC).isoformat(),
            # The loader validates question review declarations. Generated
            # answers still need a separate human quality review.
            "human_reviewed": True, "formal_quality_evaluation": False,
        }
        try:
            destination = write_experiment_result(
                result, args.output, expected_config=actual, expected_cases=selected,
            )
        except OSError:
            raise ValueError("实验结果发布失败，请检查新输出目录、空间和权限；已有内容不会覆盖。") from None
    finally:
        if engine is not None:
            engine.dispose()
    print(json.dumps({"status": "runtime_verified", "output": str(destination),
                      "rows": len(rows), "formal_quality_evaluation": False}, ensure_ascii=False))


def support_freeze(args):
    """Create a SupportAgent freeze record from reviewed cases and a config file."""

    from .support.evaluation import build_support_freeze, load_support_cases, write_support_freeze

    output = Path(args.output)
    _require_new_corpus_output(output)
    actual = _read_corpus_object(Path(args.actual), "实验配置")
    try:
        cases = load_support_cases(args.dataset, require_review=True)
    except (OSError, UnicodeError):
        raise ValueError("冻结题集不可读取，请检查文件与权限。") from None
    frozen = build_support_freeze(cases, actual, case_ids=getattr(args, "case_id", None))
    try:
        destination = write_support_freeze(frozen, output)
    except OSError:
        raise ValueError("冻结文件写出失败，请检查目标、空间和权限。") from None
    print(destination)


def support_deployment_check(args):
    """Validate the clean-checkout deployment contract without starting services."""

    from .support.deployment import validate_clean_deployment

    result = validate_clean_deployment(args.root)
    print(json.dumps(result, ensure_ascii=False, indent=2))


def support_generate_candidates(args):
    """Generate the explicitly unreviewed SupportAgent candidate JSONL."""

    from .support.evaluation import write_support_candidate_jsonl

    count = write_support_candidate_jsonl(args.output)
    print(json.dumps({"status": "candidate_only", "path": str(args.output), "cases": count}))


def support_review_finalize(args):
    """Validate human declarations against their independent unsigned source."""
    from .support.review_finalize import validate_reviewed_packet, write_reviewed_packet

    try:
        _require_new_corpus_output(args.output)
    except OSError:
        raise ValueError("审核输出目标不可访问，请检查目录与权限。") from None

    def unique_object(pairs):
        value = {}
        for key, item in pairs:
            if key in value:
                raise ValueError("审核JSON包含重复字段")
            value[key] = item
        return value

    def read_packet(path):
        try:
            return json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique_object)
        except (OSError, UnicodeError, ValueError, RecursionError):
            raise ValueError("审核文件不可读取或不是合法JSON，请检查文件与权限。") from None

    original, edited = read_packet(args.source), read_packet(args.input)
    packet = validate_reviewed_packet(edited, source_packet=original)
    try:
        destination = write_reviewed_packet(packet, args.output, source_packet=original)
    except OSError:
        raise ValueError("审核结果写出失败，请检查目标、空间和权限。") from None
    insufficient = [case["id"] for case in packet["cases"]
                    if case["review_decision"] == "insufficient_evidence"]
    print(json.dumps({"status": "reviewed", "output": str(destination),
                      "cases": len(packet["cases"]), "coverage_complete": not insufficient,
                      "insufficient_case_ids": insufficient}, ensure_ascii=False))


def support_current_review(args):
    """Export explicitly selected unsigned material for the current index."""
    from .support.current_review import (
        SupportCurrentReviewService,
        _resolve,
        _selection,
        validate_current_alias_map,
        validate_historical_import_records,
        write_current_review_packet,
    )
    from .support.index_snapshot import validate_index_snapshot

    def read_json(path):
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError):
            raise ValueError("评审输入文件不可读取或不是合法JSON") from None

    _require_new_corpus_output(args.output)
    records = validate_historical_import_records([read_json(path) for path in args.import_record])
    indexed = read_json(args.index_snapshot)
    validate_index_snapshot(indexed, indexed)
    aliases = validate_current_alias_map(read_json(args.alias_map))
    try:
        cases = [json.loads(line) for line in args.dataset.read_text(encoding="utf-8").splitlines()
                 if line.strip()]
    except (OSError, UnicodeError, json.JSONDecodeError):
        raise ValueError("候选题集不可读取或不是合法JSONL") from None
    selected, _ = _selection(cases, args.case_id)
    _resolve(records, aliases, selected)
    if any(record["owner_id"] != indexed["owner_id"] for record in records):
        raise ValueError("历史收据与当前索引归属不一致")
    sessions = make_sessions(settings())
    try:
        user_id = owner(sessions, args.username)
        service = SupportCurrentReviewService(sessions, args.data_root)
        packet = service.build_packet(user_id, records, indexed, aliases, cases, case_ids=args.case_id)
        destination = write_current_review_packet(packet, args.output)
    except OSError:
        raise ValueError("评审包读取或写出失败，请检查文件、空间和权限。") from None
    finally:
        engine = getattr(sessions, "kw", {}).get("bind")
        if engine is not None:
            engine.dispose()
    print(json.dumps({"status": "unreviewed", "output": str(destination),
                      "selected_cases": len(packet["selection"]["selected_case_ids"]),
                      "excluded_cases": len(packet["selection"]["excluded_case_ids"])}, ensure_ascii=False))


def support_review(args):
    """Export explicitly selected current-product data without signing a review."""
    from .support.evaluation import load_support_cases

    cases = load_support_cases(args.dataset, require_review=False)
    bindings = {}
    if args.bindings is not None:
        try:
            bindings = json.loads(args.bindings.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError):
            raise ValueError("绑定文件不可读取或不是合法JSON") from None
        if not isinstance(bindings, dict):
            raise ValueError("绑定文件必须为题目ID到定位列表的JSON对象")
    from .support.review import SupportReviewService, write_review_packet

    sessions = make_sessions(settings())
    user_id = owner(sessions, args.username)
    service = SupportReviewService(sessions, args.data_root)
    snapshot = service.capture_snapshot(user_id, args.version_id)
    packet = service.build_review_packet(user_id, snapshot, cases, bindings)
    try:
        destination = write_review_packet(packet, args.output)
    except OSError:
        raise ValueError("评审包写出失败，请检查目标目录、空间和权限。") from None
    print(json.dumps({"status": "unreviewed", "output": str(destination),
                      "cases": len(packet["cases"]), "snapshot": snapshot["fingerprint"]}, ensure_ascii=False))


def support_refresh_terms(args):
    from .support.retrieval import SupportRetrievalService

    sessions = make_sessions(settings())
    try:
        user_id = owner(sessions, args.username)
        changed = SupportRetrievalService(sessions).refresh_terms(user_id, args.version_id)
        print(json.dumps({"updated_chunks": changed, "versions": len(args.version_id)}))
    finally:
        sessions.kw["bind"].dispose()


async def support_index_corpus(args):
    from .support.indexing import (
        IndexBuildError,
        SupportCorpusIndexService,
        write_index_build_record,
    )
    from .support.review import _version_ids

    version_ids = _version_ids(args.version_id)
    _require_new_corpus_output(args.output)
    config = settings()
    if not config.dashscope_api_key:
        raise ValueError("请先在项目 .env 配置 DASHSCOPE_API_KEY")
    sessions = make_sessions(config)
    try:
        user_id = owner(sessions, args.username)
        provider = Bailian(config)
        service = SupportCorpusIndexService(sessions, args.data_root, profile=provider.embedding_profile)
        try:
            record = await service.index_versions(user_id, version_ids, provider)
        except IndexBuildError as exc:
            if exc.record is None:
                raise ValueError("索引失败，未获得完整验收记录") from None
            record = exc.record
        record = {**record, "adapter_calls": provider.calls}
        try:
            destination = write_index_build_record(record, args.output)
        except OSError:
            raise ValueError("索引记录写出失败，请检查目标目录、空间和权限。") from None
        print(json.dumps({"status": record["status"], "output": str(destination),
                          "versions": len(record["versions"])}, ensure_ascii=False))
        if record["status"] != "completed":
            raise SystemExit(2)
    finally:
        engine = getattr(sessions, "kw", {}).get("bind")
        if engine is not None:
            engine.dispose()


def support_import_manuals(args):
    from .support.local_corpus import (
        SupportLocalCorpusImporter,
        prepare_local_manifest,
        write_local_import_record,
    )

    manifest = _read_corpus_object(args.manifest, "本地资料清单")
    _require_new_corpus_output(args.output)
    prepared = prepare_local_manifest(manifest, args.manual_root, args.code_root)
    sessions = make_sessions(settings())
    user_id = owner(sessions, args.username)
    importer = SupportLocalCorpusImporter(sessions, args.data_root, args.manual_root, args.code_root)
    record = importer.import_prepared(user_id, prepared)
    try:
        destination = write_local_import_record(record, args.output)
    except OSError:
        raise ValueError("本地资料导入记录写出失败，请检查目标目录、空间和权限。") from None
    print(json.dumps({"status": record["status"], "output": str(destination),
                      "sources": len(record["sources"]), "fingerprint": record["fingerprint"]}, ensure_ascii=False))
    if record["status"] != "completed":
        raise SystemExit(2)


async def support_import_corpus(args):
    from .support.corpus_import import (
        SupportCorpusImporter,
        validate_corpus_manifest,
        write_import_record,
    )

    manifest = _read_corpus_object(args.manifest, "来源清单")
    validate_corpus_manifest(manifest)
    _require_new_corpus_output(args.output)
    config = settings()
    sessions = make_sessions(config)
    user_id = owner(sessions, args.username)
    importer = SupportCorpusImporter(sessions, args.data_root, WebTools(config))
    record = await importer.import_manifest(user_id, manifest)
    try:
        destination = write_import_record(record, args.output)
    except OSError:
        raise ValueError("导入记录写出失败，请检查目标目录、空间和权限。") from None
    print(json.dumps({"status": record["status"], "output": str(destination),
                      "sources": len(record["sources"]), "fingerprint": record["fingerprint"]}, ensure_ascii=False))
    if record["status"] != "completed":
        raise SystemExit(2)


def support_bind_candidates(args):
    from .support.candidate_binding import SupportCandidateBindingService, validate_import_record
    from .support.evaluation import load_support_cases
    from .support.review import write_review_packet

    record = validate_import_record(_read_corpus_object(args.import_record, "导入记录"))
    try:
        cases = load_support_cases(args.dataset, require_review=False)
    except (OSError, UnicodeError):
        raise ValueError("候选题集无法读取或不是UTF-8文本") from None
    _require_new_corpus_output(args.output)
    sessions = make_sessions(settings())
    user_id = owner(sessions, args.username)
    packet = SupportCandidateBindingService(sessions, args.data_root).build_packet(
        user_id, record, cases, category=args.category,
    )
    try:
        destination = write_review_packet(packet, args.output)
    except OSError:
        raise ValueError("评审包写出失败，请检查目标目录、空间和权限。") from None
    print(json.dumps({"status": "unreviewed", "output": str(destination), "cases": len(packet["cases"]),
                      "snapshot": packet["snapshot"]["fingerprint"], "selection": packet["selection"]}, ensure_ascii=False))


def _read_corpus_object(path, label):
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        raise ValueError(f"{label}无法读取或不是合法JSON") from None
    if not isinstance(value, dict):
        raise ValueError(f"{label}必须为JSON对象")
    return value


def _require_new_corpus_output(path):
    if path.exists() or path.is_symlink():
        raise ValueError("输出目标已存在，拒绝覆盖；请使用新的路径。")




async def init_checkpoints():
    from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

    async with AsyncPostgresSaver.from_conn_string(
        settings().database_url.replace("postgresql+psycopg", "postgresql")
    ) as saver:
        await saver.setup()


async def snapshot_sources(args):
    tools = WebTools(settings())
    catalog = json.loads(Path(args.manifest).read_text(encoding="utf-8"))
    results = []
    for item in catalog:
        try:
            raw, _ = await tools.fetch(item["url"])
            from .parsing import parse_document

            document = parse_document(raw, item["media_type"])
            digest = hashlib.sha256(raw).hexdigest()
            path = Path("data/catalog") / digest
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(raw)
            result = {
                **item,
                "raw_path": str(path),
                "raw_hash": digest,
                "content_hash": document.digest,
                "characters": len(document.text),
                "fetched_at": datetime.now(UTC).isoformat(),
                "status": "downloaded",
            }
        except Exception as exc:
            result = {**item, "status": "failed", "error": f"{type(exc).__name__}: {exc}"}
        results.append(result)
        print(item["id"], result["status"])
    write_json("data/catalog/manifest.json", results)
    if not any(item["status"] == "downloaded" for item in results):
        raise ValueError("没有成功获取真实来源")


def owner(sessions, username):
    with sessions() as session:
        user = session.scalar(select(User).where(User.username == username))
        if not user:
            raise ValueError("请先在工作台注册账户")
        return user.id


async def ingest_manifest(args):
    config = settings()
    sessions = make_sessions(config)
    user_id = owner(sessions, args.username)
    library = Library(sessions, config.data_dir)
    provider = Bailian(config) if config.dashscope_api_key else None
    for item in json.loads(Path(args.manifest).read_text(encoding="utf-8")):
        if item["status"] == "downloaded":
            result = await library.ingest(
                user_id,
                item["url"],
                item["title"],
                Path(item["raw_path"]).read_bytes(),
                item["media_type"],
                provider,
            )
            print(item["id"], result["status"], result["version_id"])


async def live_smoke(args):
    config = settings()
    missing = [
        key
        for key, value in [
            ("DASHSCOPE_API_KEY", config.dashscope_api_key),
            ("TAVILY_API_KEY", config.tavily_api_key),
        ]
        if not value
    ]
    if missing:
        write_json(
            "artifacts/acceptance/live-smoke.json",
            {"status": "blocked", "missing": missing, "date": datetime.now(UTC).isoformat()},
        )
        raise ProviderError("真实验收待配置：" + ", ".join(missing))
    from .schemas import ReportDraft

    provider = Bailian(config)
    results = await WebTools(config).search(args.question)
    if not results:
        raise ProviderError("真实检索未找到资料")
    from .parsing import chunk_document, parse_document

    raw, kind = await WebTools(config).fetch(results[0]["url"])
    doc = parse_document(raw, kind)
    chunks = chunk_document(doc)[:8]
    # Smoke is a separate contract check; production uses Library and durable version IDs.
    await provider.embed([chunks[0].text])
    await provider.rerank(args.question, [c.text for c in chunks])
    report = await provider.generate(
        "只依据资料回答，引用必须是连续原文。",
        args.question + "\n资料：" + json.dumps([c.__dict__ for c in chunks], ensure_ascii=False),
        ReportDraft,
    )
    located = all(doc.text[e.start : e.end] == e.quote for e in report.evidence)
    if not report.evidence or not located:
        raise ProviderError("模型回答原文定位未通过")
    write_json(
        "artifacts/acceptance/live-smoke.json",
        {
            "status": "passed",
            "source": results[0],
            "hash": doc.digest,
            "report": report.model_dump(),
            "config": config.public_config(),
            "calls": provider.calls,
        },
    )
    print("真实模型、搜索、向量、重排和原文定位通过；不等于正式评测")


def experiment_config(sessions, user_id, cases):
    config = settings()
    with sessions() as session:
        rows = session.execute(
            select(SourceVersion.id, SourceVersion.content_hash)
            .join(Source)
            .where(
                Source.user_id == user_id,
                Source.deleted_at.is_(None),
                SourceVersion.status == "ready",
                Source.current_version_id == SourceVersion.id,
            )
            .order_by(SourceVersion.id)
        ).all()
    if not rows:
        raise ValueError("尚无已建立真实向量索引的资料快照")
    code = {
        str(p): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(Path("src").rglob("*.py"))
    }
    return {
        "snapshot": fingerprint([list(row) for row in rows]),
        "versions": [row[0] for row in rows],
        "dataset": fingerprint(cases),
        "models": fingerprint(config.public_config()),
        "code": fingerprint(code),
        "retrieval": {"vector_k": 20, "keyword_k": 20, "rrf_k": 60, "rerank_n": 30, "output_k": 8},
        "budget": {
            "tools": config.max_tool_calls,
            "seconds": config.max_seconds,
            "followups": config.max_followups,
        },
    }


async def evaluate(args):
    from .experiment import run_experiment

    config = settings()
    if not config.dashscope_api_key:
        raise ProviderError("缺少 DASHSCOPE_API_KEY；不能运行真实对照实验")
    sessions = make_sessions(config)
    user_id = owner(sessions, args.username)
    cases = [
        json.loads(line)
        for line in Path(args.dataset).read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    validate_dataset(cases)
    actual = experiment_config(sessions, user_id, cases)
    if args.freeze:
        verify_freeze(json.loads(Path(args.freeze).read_text(encoding="utf-8")), actual)
    elif args.split == "test":
        verify_freeze(None, actual)
    await run_experiment(
        config, sessions, user_id, [c for c in cases if c["split"] == args.split], actual, args
    )


def main():
    parser = argparse.ArgumentParser(description="TechResearch 本地验收和实验工具")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("init-checkpoints")
    resources = commands.add_parser("support-prepare-resources")
    resources.add_argument("--kind", choices=["tokenizer", "pdf"], required=True)
    resources.add_argument("--path", type=Path)
    snapshot = commands.add_parser("snapshot-sources")
    snapshot.add_argument("--manifest", default="data/sources.json")
    ingest = commands.add_parser("ingest-manifest")
    ingest.add_argument("--manifest", default="data/catalog/manifest.json")
    ingest.add_argument("--username", required=True)
    live = commands.add_parser("live-smoke")
    live.add_argument("--question", default="pgvector HNSW 元数据过滤有什么限制？")
    commands.add_parser("mcp-smoke")
    evaluation = commands.add_parser("evaluate")
    evaluation.add_argument("--username", required=True)
    evaluation.add_argument("--dataset", default="data/evaluation/candidates.jsonl")
    evaluation.add_argument("--split", choices=["dev", "test"], default="dev")
    evaluation.add_argument("--scheme", choices=["vector", "hybrid", "agent", "all"], default="all")
    evaluation.add_argument(
        "--ablation",
        choices=["none", "no-decomposition", "no-followup", "no-compression"],
        default="none",
    )
    evaluation.add_argument("--freeze")
    evaluation.add_argument("--output", default="artifacts/experiments/run.json")
    freeze = commands.add_parser("freeze")
    freeze.add_argument("--username", required=True)
    freeze.add_argument("--dataset", default="data/evaluation/candidates.jsonl")
    freeze.add_argument("--output", default="artifacts/experiments/freeze.json")
    support_evaluation = commands.add_parser(
        "support-evaluate", help="检查 SupportAgent 评测集和保留集冻结门禁"
    )
    support_evaluation.add_argument(
        "--dataset", default="data/support-agent/evaluation/candidates.jsonl"
    )
    support_evaluation.add_argument("--split", choices=["dev", "holdout"], default="dev")
    support_evaluation.add_argument("--freeze")
    support_evaluation.add_argument("--actual", help="本次实验实际配置 JSON")
    support_evaluation.add_argument("--reviewed-packet", type=Path,
                                    help="正式执行的人工审核packet.json")
    support_evaluation.add_argument("--source-packet", type=Path,
                                    help="reviewed packet绑定的原始未审核packet.json")
    support_evaluation.add_argument("--case-id", action="append", help="显式选择题号；省略时选全部，不自动过滤")
    support_evaluation.add_argument(
        "--allow-unreviewed", action="store_true", help="仅用于候选集检查"
    )
    support_evaluation.add_argument(
        "--execute", action="store_true", help="显式执行真实模型实验并写入结果"
    )
    support_evaluation.add_argument("--username")
    support_evaluation.add_argument("--data-root", type=Path)
    support_evaluation.add_argument("--scheme", choices=["vector", "hybrid", "agent", "all"], default="all")
    support_evaluation.add_argument(
        "--ablation",
        choices=["none", "no-decomposition", "no-followup", "no-compression"],
        default="none",
    )
    support_evaluation.add_argument("--output", default="artifacts/experiments/support",
                                    help="正式执行的新结果目录，含result.json与manifest.json；拒绝覆盖")
    runtime_config = commands.add_parser("support-runtime-config", help="采集当前Support资料与实际运行配置")
    runtime_config.add_argument("--username", required=True)
    runtime_config.add_argument("--data-root", type=Path, required=True)
    runtime_config.add_argument("--version-id", action="append", required=True)
    runtime_config.add_argument("--output", type=Path, required=True)
    runtime_v2 = commands.add_parser("support-runtime-config-v2", help="采集完整Support运行配置v2")
    for field in ("username", "data-root", "output"):
        runtime_v2.add_argument("--" + field, type=Path if field != "username" else str, required=True)
    runtime_v2.add_argument("--version-id", action="append", required=True)
    support_freeze_command = commands.add_parser(
        "support-freeze", help="为已完成人审的 SupportAgent 题集生成冻结记录"
    )
    support_freeze_command.add_argument(
        "--dataset", default="data/support-agent/evaluation/candidates.jsonl"
    )
    support_freeze_command.add_argument("--actual", required=True)
    support_freeze_command.add_argument("--case-id", action="append", help="显式选择题号；省略时选全部")
    support_freeze_command.add_argument("--output", default="data/support-agent/freeze.json")
    deployment_check = commands.add_parser(
        "support-deployment-check", help="检查干净目录部署和隔离演示环境契约"
    )
    deployment_check.add_argument("--root", type=Path, default=Path("."))
    host_control = commands.add_parser("support-lab-host", help="登记、检查及有限控制本机隔离Lab资源")
    host_commands = host_control.add_subparsers(dest="host_action", required=True)
    for action in (
        "register", "check", "setup", "verify", "reset",
        "prepare-delay", "bind-delay", "check-delay",
    ):
        host_command = host_commands.add_parser(action)
        host_command.add_argument("--instance-id", required=True)
        host_command.add_argument("--control-root", type=Path, default=Path("data/supportlab/control"))
        if action in {"prepare-delay", "bind-delay"}:
            host_command.add_argument("--delay-directory", type=Path, required=True)
        if action in {"setup", "reset"}:
            host_command.add_argument("--request-id", required=True)
        if action in {"setup", "verify"}:
            host_command.add_argument("--scenario", choices=["F00", "F01", "F02", "F03", "F04"], required=action == "setup")
        if action == "register":
            for field in ("project", "environment-id", "owner-id", "queue", "worker-name", "network-id"):
                host_command.add_argument("--" + field, required=True)
            for role in ("api", "mcp", "worker", "redis", "postgres", "downstream"):
                host_command.add_argument("--" + role + "-id", required=True)
    candidate_command = commands.add_parser(
        "support-generate-candidates", help="生成待人工审核的 SupportAgent 候选题集"
    )
    candidate_command.add_argument(
        "--output", type=Path, default=Path("data/support-agent/evaluation/candidates.jsonl")
    )
    review_command = commands.add_parser("support-review", help="导出当前Support资料及未审核评审包")
    review_command.add_argument("--username", required=True)
    review_command.add_argument("--version-id", action="append", required=True)
    review_command.add_argument("--data-root", type=Path, required=True)
    review_command.add_argument("--dataset", type=Path, required=True, help="reference_sources使用实际source_id")
    review_command.add_argument("--bindings", type=Path, help="题目ID到gold定位列表的JSON对象；不签署人审")
    review_command.add_argument("--output", type=Path, required=True)
    current_review = commands.add_parser("support-current-review", help="关联历史收据与当前索引并导出未审核评审包")
    current_review.add_argument("--username", required=True)
    current_review.add_argument("--import-record", type=Path, action="append", required=True)
    for field in ("index-snapshot", "alias-map", "dataset", "data-root", "output"):
        current_review.add_argument("--" + field, type=Path, required=True)
    current_review.add_argument("--case-id", action="append", required=True)
    reviewed = commands.add_parser("support-review-finalize", help="核对人工审核结果并导出独立评审包")
    for field in ("source", "input", "output"):
        reviewed.add_argument("--" + field, type=Path, required=True)
    corpus_import = commands.add_parser("support-import-corpus", help="获取官方清单并导入当前Support资料")
    corpus_import.add_argument("--username", required=True)
    corpus_import.add_argument("--manifest", type=Path, required=True)
    corpus_import.add_argument("--data-root", type=Path, required=True)
    corpus_import.add_argument("--output", type=Path, required=True)
    manual_import = commands.add_parser("support-import-manuals", help="从已校验本地清单导入项目手册")
    manual_import.add_argument("--username", required=True)
    for field in ("manifest", "manual-root", "code-root", "data-root", "output"):
        manual_import.add_argument("--" + field, type=Path, required=True)
    terms = commands.add_parser("support-refresh-terms", help="只更新指定 Support 版本的全文词项，保留向量")
    terms.add_argument("--username", required=True)
    terms.add_argument("--version-id", action="append", required=True)
    index_corpus = commands.add_parser("support-index-corpus", help="索引明确的Support版本并导出当前索引快照")
    index_corpus.add_argument("--username", required=True)
    index_corpus.add_argument("--data-root", type=Path, required=True)
    index_corpus.add_argument("--version-id", action="append", required=True)
    index_corpus.add_argument("--output", type=Path, required=True)
    bind_candidates = commands.add_parser("support-bind-candidates", help="将候选来源别名绑定实际Support版本")
    bind_candidates.add_argument("--username", required=True)
    bind_candidates.add_argument("--import-record", type=Path, required=True)
    bind_candidates.add_argument("--dataset", type=Path, required=True)
    bind_candidates.add_argument("--data-root", type=Path, required=True)
    bind_candidates.add_argument("--output", type=Path, required=True)
    bind_candidates.add_argument("--category", choices=["doc_qa", "diagnosis", "boundary"])
    summary = commands.add_parser("summarize")
    summary.add_argument("path")
    args = parser.parse_args()

    async def execute():
        match args.command:
            case "support-prepare-resources":
                if args.kind == "pdf":
                    from .support import pdf_resources

                    manifest = pdf_resources.prepare_pdf_resources(
                        args.path if args.path is not None else pdf_resources.DEFAULT_RESOURCE_DIR
                    )
                else:
                    from .support import tokenization

                    manifest = tokenization.prepare_tokenizer(
                        args.path if args.path is not None else tokenization.DEFAULT_RESOURCE_DIR
                    )
                print(json.dumps(manifest, ensure_ascii=False, indent=2))
            case "init-checkpoints":
                await init_checkpoints()
            case "snapshot-sources":
                await snapshot_sources(args)
            case "ingest-manifest":
                await ingest_manifest(args)
            case "live-smoke":
                await live_smoke(args)
            case "mcp-smoke":
                result = await GitHubMCP(settings()).call(
                    "get_file_contents",
                    {"owner": "pgvector", "repo": "pgvector", "path": "README.md"},
                )
                write_json(
                    "artifacts/acceptance/mcp-live.json", {"status": "passed", "result": result}
                )
            case "evaluate":
                await evaluate(args)
            case "freeze":
                cases = [
                    json.loads(line)
                    for line in Path(args.dataset).read_text(encoding="utf-8").splitlines()
                ]
                validate_dataset(cases)
                sessions = make_sessions(settings())
                frozen = experiment_config(sessions, owner(sessions, args.username), cases)
                write_json(
                    args.output, {**frozen, "frozen": True, "date": datetime.now(UTC).isoformat()}
                )
            case "support-evaluate":
                await support_evaluate(args)
            case "support-runtime-config":
                await support_runtime_config(args)
            case "support-runtime-config-v2":
                await support_runtime_config_v2(args)
            case "support-freeze":
                support_freeze(args)
            case "support-deployment-check":
                support_deployment_check(args)
            case "support-lab-host":
                await support_lab_host(args)
            case "support-generate-candidates":
                support_generate_candidates(args)
            case "support-review":
                support_review(args)
            case "support-current-review":
                support_current_review(args)
            case "support-review-finalize":
                support_review_finalize(args)
            case "support-import-corpus":
                await support_import_corpus(args)
            case "support-import-manuals":
                support_import_manuals(args)
            case "support-refresh-terms":
                support_refresh_terms(args)
            case "support-index-corpus":
                await support_index_corpus(args)
            case "support-bind-candidates":
                support_bind_candidates(args)
            case "summarize":
                rows = json.loads(Path(args.path).read_text(encoding="utf-8"))["runs"]
                print(json.dumps(aggregate(rows), ensure_ascii=False, indent=2))

    factory = asyncio.SelectorEventLoop if sys.platform == "win32" else asyncio.new_event_loop
    try:
        if args.command == "support-lab-host":
            # This host-only command uses subprocesses and never connects to
            # PG. Windows requires its default Proactor loop for child pipes.
            asyncio.run(execute())
        else:
            with asyncio.Runner(loop_factory=factory) as runner:
                runner.run(execute())
    except (ValueError, ProviderError, RuntimeError) as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(2) from exc


if __name__ == "__main__":
    main()
