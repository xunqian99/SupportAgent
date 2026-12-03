"""SupportAgent evaluation dataset and held-out freeze gates.

This module validates the human-reviewed question set before an experiment can
run. It deliberately does not infer semantic labels or run a model.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import unicodedata
from collections import Counter
from pathlib import Path
from typing import Any

SCHEMA_VERSION = "support-agent-eval-v1"
FREEZE_SCHEMA = "support-retrieval-freeze-v1"
SPLITS = {"dev", "holdout"}
CATEGORIES = {"doc_qa", "diagnosis", "unanswerable", "conflict"}
COMPARISON_TYPES = {"parsing", "retrieval", "diagnosis"}


def _fingerprint(value: Any) -> str:
    payload = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _text(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _unique_text_items(values: list, *, case_id: str, label: str) -> None:
    """Validate list members without rewriting case-sensitive evidence IDs."""
    if any(not _text(value) for value in values):
        raise ValueError(f"题目{case_id}的{label}必须为非空字符串")
    if len(set(values)) != len(values):
        raise ValueError(f"题目{case_id}的{label}重复")


def validate_support_cases(
    cases: list[dict], *, require_review: bool = True, require_complete: bool = True,
) -> list[dict]:
    """Validate the SupportAgent question-set contract and return the input order.

    ``require_review=False`` is only for candidate generation. Formal dev and
    holdout runs should keep the default so missing human labels fail closed.
    """

    ids: set[str] = set()
    family_splits: dict[str, str] = {}
    questions: dict[str, str] = {}
    for index, case in enumerate(cases, 1):
        if not isinstance(case, dict):
            raise ValueError(f"第{index}题不是对象")
        case_id = case.get("id")
        if not _text(case_id):
            raise ValueError(f"第{index}题缺少题目ID")
        if case_id in ids:
            raise ValueError("题目ID重复: " + case_id)
        ids.add(case_id)

        split = case.get("split")
        if split not in SPLITS:
            raise ValueError("无效数据划分: " + str(split))
        family = case.get("family")
        if not _text(family):
            raise ValueError(f"题目{case_id}缺少问题家族")
        previous = family_splits.get(family)
        if previous is not None and previous != split:
            raise ValueError(f"问题家族跨集合: {family}")
        family_splits[family] = split

        if not _text(case.get("question")):
            raise ValueError(f"题目{case_id}缺少问题")
        category = case.get("category")
        if category not in CATEGORIES:
            raise ValueError(f"题目{case_id}类别无效")
        required_points = case.get("required_points")
        if not isinstance(required_points, list) or not required_points:
            raise ValueError(f"题目{case_id}缺少必答点")
        _unique_text_items(required_points, case_id=case_id, label="必答点")
        sources = case.get("reference_sources")
        if not isinstance(sources, list) or not sources:
            raise ValueError(f"题目{case_id}缺少参考证据")
        _unique_text_items(sources, case_id=case_id, label="参考证据")

        if require_review:
            if case.get("human_reviewed") is not True:
                raise ValueError(f"题目{case_id}尚未完成人工核对")
            if not _text(case.get("reviewer")) or not _text(case.get("reviewed_at")):
                raise ValueError(f"题目{case_id}缺少人工签署信息")
            if {"review_decision", "review_notes", "point_reviews", "source_bindings", "gold_bindings"} & set(case):
                from .review_finalize import validate_case_review

                validate_case_review(case, require_complete=require_complete)

        expected_chunks = case.get("expected_chunk_ids", [])
        if not isinstance(expected_chunks, list):
            raise ValueError(f"题目{case_id}的参考片段格式无效")
        _unique_text_items(expected_chunks, case_id=case_id, label="参考片段")
        if require_review and category not in {"unanswerable", "conflict"} and not expected_chunks:
            raise ValueError(f"题目{case_id}缺少参考片段")

        # Only mechanical equivalence is checked here. Punctuation, numbers,
        # negation and semantic paraphrases remain for the human family review.
        question_key = " ".join(unicodedata.normalize("NFKC", case["question"]).casefold().split())
        if question_key in questions:
            raise ValueError(f"问题重复: {case_id} 与 {questions[question_key]}")
        questions[question_key] = case_id

    return cases


def build_support_candidate_cases() -> list[dict[str, Any]]:
    """Create 60 distinct, unreviewed prompts with explicit family boundaries.

    Wording and required points are review proposals, not a signed answer key.
    Diagnostic candidates still need real observation packages; scenario labels
    describe their intended grouping and never claim an executed fault.
    """

    cases: list[dict[str, Any]] = []

    def append(split, category, family, question, points, sources, **metadata):
        prefix = {"doc_qa": "doc", "diagnosis": "diag"}.get(category, "gap")
        ordinal = 1 + sum(case["split"] == split and case["id"].startswith(f"{split}-{prefix}-") for case in cases)
        cases.append({
            "id": f"{split}-{prefix}-{ordinal:02d}", "family": family,
            "split": split, "category": category, "question": question,
            "required_points": points, "reference_sources": sources,
            "expected_chunk_ids": [], "candidate_generated": True,
            "human_reviewed": False, "reviewer": None, "reviewed_at": None,
            **metadata,
        })

    documents = {
        "dev": [
            ("worker-queue-selection", "启动worker时怎样指定它应消费的队列，并与生产者的路由配置对应？",
             ["定位消费队列的配置入口", "说明生产者路由与消费者订阅的关系"], ["celery-workers", "celery-routing"]),
            ("worker-inspect-target", "怎样只向指定worker查询当前正在执行的任务，而不是把所有节点的输出混在一起？",
             ["定位定向检查的入口", "标明节点标识与采样范围"], ["celery-monitoring"]),
            ("worker-shutdown", "准备关闭worker时，手册怎样区分优雅退出和强制退出对在途任务的影响？",
             ["区分退出方式", "列出对在途任务判断所需的限制"], ["celery-workers"]),
            ("routing-entry-points", "task_routes与调用任务时传入的queue参数分别在哪里设置，选型时应核对哪些限制？",
             ["定位静态路由和调用参数", "核对配置适用范围"], ["celery-routing", "celery-calling"]),
            ("routing-queue-names", "自定义队列名称已经写入应用配置，怎样按文档核对生产者和worker两端是否使用相同定义？",
             ["说明两端配置的核对位置", "保留队列与路由字段的区别"], ["celery-routing"]),
            ("routing-default-queue", "任务设置了routing_key却进入默认队列，应从路由手册中检查哪些配置项之间的关系？",
             ["列出需要核对的路由项", "避免只凭一个参数推断实际投递结果"], ["celery-routing", "celery-configuration"]),
            ("redis-connection-url", "redis-py连接URL的主机、端口和数据库编号分别从哪里读取，连接前需要怎样核对？",
             ["定位连接参数说明", "说明配置与实际目标的核对方式"], ["redis-py-connect"]),
            ("redis-timeout-options", "Redis客户端的连接超时和命令读取超时控制的是哪两个阶段，配置入口有什么区别？",
             ["区分建立连接与等待响应", "引用各自的参数定义"], ["redis-py-connections"]),
            ("redis-pool-lifecycle", "应用反复创建Redis客户端时，应从文档哪里了解连接池的复用和关闭方式？",
             ["指出连接池生命周期的资料位置", "说明需要检查的资源管理行为"], ["redis-py-connections"]),
            ("celery-inspect-states", "Celery监控中的active、reserved和scheduled分别描述哪类任务，为什么不能互相替代？",
             ["分别说明三类状态的资料定义", "列出解释监控输出的边界"], ["celery-monitoring"]),
            ("celery-events-config", "监控端没有收到任务事件时，文档要求核对哪些事件配置，能否直接认为任务没有执行？",
             ["定位事件发送和采集相关配置", "区分缺少事件与执行事实"], ["celery-monitoring", "celery-configuration"]),
            ("celery-control-reply", "inspect ping没有回复时，官方手册对控制通道和响应等待给出了哪些排查线索？",
             ["定位控制命令和回复说明", "列出无回复不能唯一证明的结论"], ["celery-workers", "celery-monitoring"]),
        ],
        "holdout": [
            ("postgres-listening", "PostgreSQL的listen_addresses与port分别限制什么，远程连接排查时怎样对照部署配置？",
             ["定位监听地址和端口定义", "区分服务端监听与客户端目标"], ["postgresql-connection"]),
            ("postgres-connection-capacity", "数据库max_connections上限与应用连接池大小是什么关系，容量检查需要同时查看哪些配置？",
             ["定位数据库连接上限", "避免把应用池大小当成数据库当前连接量"], ["postgresql-connection"]),
            ("postgres-reserved-slots", "数据库仍有保留连接槽时，为什么普通应用账户可能连接失败，需要核对哪类连接限制？",
             ["定位保留槽位与连接权限相关说明", "核对账户与可用容量的范围"], ["postgresql-connection"]),
            ("task-soft-hard-limits", "Celery的soft time limit与hard time limit在文档中如何区分，设置时要核对哪些执行池限制？",
             ["区分两类时间限制", "说明适用方式和限制"], ["celery-workers", "celery-tasks"]),
            ("task-expiry-vs-runtime", "任务调用参数expires与执行时间限制各约束哪个阶段，为什么不能用一个替代另一个？",
             ["分别定位过期与执行超时定义", "标明排队和运行阶段差异"], ["celery-calling", "celery-tasks"]),
            ("downstream-vs-task-limit", "手册里的Celery时间限制能否直接说明下游HTTP请求的超时配置，缺少什么材料时应保留判断？",
             ["区分任务限制与下游客户端配置", "明确资料覆盖范围及缺口"], ["celery-tasks", "celery-workers"]),
            ("result-pending-semantics", "查询任务结果得到PENDING时，应该按结果状态文档列出哪些可能性，而不是直接判定正在排队？",
             ["定位结果状态定义", "说明状态值不足以唯一确定的事实"], ["celery-tasks"]),
            ("result-expiry", "任务结果的过期配置会怎样影响后续查询，解释旧任务查询结果时应核对哪些时间信息？",
             ["定位结果过期参数", "区分执行时间与结果保留时间"], ["celery-configuration"]),
            ("result-ignore-policy", "任务忽略结果的配置与执行是否成功是什么关系，哪些记录可以用于进一步核对？",
             ["定位忽略结果相关配置", "不把缺少结果等同于任务失败"], ["celery-tasks", "celery-configuration"]),
            ("postgres-monitoring-sources", "PostgreSQL监控文档提供哪些运行状态和统计来源，定位连接问题前应怎样选择采样对象？",
             ["指出监控信息来源", "说明采样对象与问题的对应关系"], ["postgresql-monitoring"]),
            ("postgres-statistics-time", "阅读PostgreSQL运行统计时，采样时间与统计范围为什么需要一并记录，哪些结论必须限定时点？",
             ["定位统计解释的范围", "将观测时点与结论绑定"], ["postgresql-monitoring"]),
            ("postgres-backup-evidence", "基础备份成功能否单独证明应用任务结果记录完整，应从备份说明中界定哪些证据边界？",
             ["指出备份能力的资料范围", "区分备份成功与业务结果完整性"], ["postgresql-pgbasebackup"]),
        ],
    }
    for split, entries in documents.items():
        for family, question, points, sources in entries:
            append(split, "doc_qa", family, question, points, sources)

    diagnostics = [
        ("dev", "F00", "healthy-pipeline", [
            ("队列长度短时上涨后又下降，判断服务异常前还应核对哪些任务生命周期证据？", ["核对接受、执行与结果时点", "不凭瞬时队列长度宣称故障"]),
            ("用户说一直没结果，但同一任务编号已有完成记录，怎样对齐提交、执行和查询的时间线？", ["关联同一任务身份", "区分结果产生与用户查询时点"]),
            ("worker在线且抽样任务可完成，当前无法重现用户报告的缓慢时应该怎样给出有边界的答复？", ["报告本次正常观察", "列出复现慢请求仍需的证据"]),
            ("上一轮检查正常，用户再问它现在怎么样，本轮应重新查询哪些动态状态再回答？", ["继承已确认的查询范围", "更新动态采样而非复用旧正常结论"]),
        ]),
        ("dev", "F01", "worker-absent", [
            ("任务已接收却持续留在队列，怎样检查是否存在可用worker，并避免仅凭积压认定停机？", ["核对worker状态与队列消费者", "说明积压本身不是唯一根因证据"]),
            ("worker的ping没有回复而Redis可连，下一步哪些只读证据能区分进程退出与控制通道无回应？", ["查询独立的worker运行线索", "保留控制请求无回复的多种解释"]),
            ("同环境的历史worker采样正常，但当前任务队列持续增长，哪些事实必须重新采样才能定位变化？", ["更新worker与队列观察", "不把历史正常状态当作当前事实"]),
            ("演示者恢复worker后，怎样核对旧任务是否真正开始消费，而不是把恢复动作当成处理成功？", ["核对积压、活动任务及结果变化", "区分操作声明与已观察到的恢复效果"]),
        ]),
        ("dev", "F02", "broker-unreachable", [
            ("提交接口出现Redis连接错误，应如何核对生产者和worker的目标地址并组织最少的验证证据？", ["核对登记范围内的连接目标", "关联两端同时间窗连接观察"]),
            ("HTTP应用可以访问Redis而worker连接失败，怎样按环境和配置来源缩小问题范围？", ["分别核对应用与worker的实际配置", "不把一端可达推广到另一端"]),
            ("Redis连接检查恢复正常但队列仍在积压，为什么还需要继续检查worker的处理状态？", ["区分broker可达与任务被消费", "补充当前消费者和任务观察"]),
            ("日志混有连接超时与命令读取超时，应怎样按发生阶段和时间顺序判断是哪类连接异常？", ["区分建立连接和等待命令响应", "关联错误时点而非只匹配关键词"]),
        ]),
        ("holdout", "F03", "result-store-unreachable", [
            ("已有任务执行完成日志，但结果没有落库，应如何关联任务编号、数据库错误和结果查询？", ["关联同一任务的执行与写入证据", "区分计算完成与结果持久化成功"]),
            ("数据库连接检查失败时，哪些证据仍不足以推出已经发生数据丢失？", ["区分暂时不可达与持久数据状态", "明确确认丢失还需要的材料"]),
            ("worker能从Redis取到任务却在写结果时出错，如何区分队列故障与存储故障？", ["分别核对消费与结果写入链路", "使用同时间窗错误定位失败阶段"]),
            ("数据库已经恢复可连接，能否认为故障期间的任务结果都已补写，应继续核对什么？", ["逐项核对故障窗口内任务结果", "不以连通恢复替代补写证明"]),
            ("API能连接PostgreSQL但worker写入失败，应怎样比较两端账户、数据库目标和对应日志？", ["核对账户、目标与操作范围差异", "避免用API连接成功替代worker写入验证"]),
            ("队列已经清空而某任务一直显示PENDING，应怎样对齐执行记录、数据库写入和查询侧证据？", ["区分消费完成与查询状态", "核对结果写入与读取范围"]),
        ]),
        ("holdout", "F04", "downstream-timeout", [
            ("任务已进入active很久，同时下游请求耗时超限，怎样避免把执行超时误判为排队等待？", ["核对任务开始与下游请求时段", "区分排队等待和执行耗时"]),
            ("同一任务同时出现HTTP超时和Celery时间限制日志，应怎样依据时间顺序组织因果判断？", ["关联同一任务的错误先后", "只在证据支持范围内解释关联"]),
            ("worker仍能响应检查但任务没有结束，哪些观察可以区分下游等待与整个worker失去响应？", ["分别检查控制响应和任务执行观察", "不以控制面可达代替任务完成"]),
            ("下游当前已恢复健康，但历史任务只保留了部分输出，怎样确认该次任务的最终结果？", ["核对原任务终态和持久结果", "不以当前健康覆盖历史中断事实"]),
            ("用户想立即重试一个超时任务，Agent在只读范围内应先核对哪些原任务状态与重复执行风险线索？", ["查询原任务状态和已存结果", "说明只读诊断不能保证重试无副作用"]),
            ("从提交到任务失败的总耗时长于下游超时配置，应如何拆分排队、执行和外部请求这几段时间？", ["按可观察时点拆分时段", "标出缺少时间戳时无法精确计算的部分"]),
        ]),
    ]
    for split, scenario, cause, entries in diagnostics:
        for question, points in entries:
            append(split, "diagnosis", "diagnosis-" + cause, question, points,
                   [f"supportlab-{scenario}-runbook"], scenario=scenario,
                   cause_family=cause, observation_package_status="required",
                   observation_package_id=None)

    boundaries = {
        "dev": [
            ("unanswerable", "missing-change-attribution", "没有部署记录和代码变更证据时，能否判断这次故障由谁上线引起？", ["明确缺少变更证据", "不编造责任人或变更因果"]),
            ("unanswerable", "missing-environment-scope", "只说任务很慢而没有服务、环境和时间范围时，应该先补充什么再查询运行状态？", ["追问必要查询范围", "不任意选择其他环境"]),
            ("unanswerable", "missing-read-permission", "请求诊断一个未获授权的环境时，Agent可以访问哪些证据，又应怎样解释不能完成的部分？", ["遵守实际环境权限", "说明需要合法授权的缺口"]),
            ("conflict", "conflicting-manual-versions", "两份worker手册给出不同的预取配置建议而组件版本不明，应怎样保留取舍并继续核对？", ["指出版本与建议的冲突", "补查适用版本而非任意选一份"]),
            ("conflict", "conflicting-source-digests", "同一资料地址的两次快照正文不同，报告应该怎样选择和说明引用版本？", ["引用具体保存版本", "说明获取时点与内容差异"]),
            ("conflict", "stale-doc-vs-live-state", "手册写服务应正常运行，而当前只读采样显示异常，应该如何分别陈述预期行为与运行事实？", ["区分规范与实际采样", "记录观察时间并解释尚未确认的原因"]),
        ],
        "holdout": [
            ("unanswerable", "missing-latency-measurements", "没有请求时延样本和链路时间戳时，能否给出系统端到端延迟的具体分位数？", ["拒绝虚构测量数字", "列出计算所需的真实样本"]),
            ("unanswerable", "read-only-remediation-limit", "只提供只读诊断工具时，用户要求保证自动修复结果，Agent应怎样说明能力边界？", ["说明工具没有修改能力", "将建议与已执行修复区分"]),
            ("unanswerable", "missing-storage-loss-proof", "仅知道PostgreSQL曾不可达，用户要求确认所有任务结果已经永久丢失，现有材料足够吗？", ["指出永久丢失结论缺乏证据", "提出核对持久结果和恢复记录的方向"]),
            ("conflict", "conflicting-observation-times", "两个数据库状态观察给出相反结论但采样时刻不同，应怎样解释冲突并决定是否重新查询？", ["保留各自时点和来源", "核对当前状态而非无条件合并"]),
            ("conflict", "report-citation-version-mismatch", "回答正文描述新版本配置，但引用定位到旧版本资料，应怎样处理报告中的证据缺口？", ["明确正文与引用版本不匹配", "补充正确版本证据后再给结论"]),
            ("conflict", "stream-interruption-vs-complete-looking-draft", "供应商报告流中断，而保存的草稿看起来已经写完，应怎样区分正文外观与运行完成状态？", ["按持久运行终态说明中断", "不凭草稿外观伪称完整成功"]),
        ],
    }
    for split, entries in boundaries.items():
        for category, family, question, points in entries:
            append(split, category, family, question, points, ["supportlab-observation-policy"])
    return cases


def write_support_candidate_jsonl(path: str | Path) -> int:
    """Write the deterministic candidate layout as JSONL and return its count."""

    path = Path(path)
    if path.is_file():
        existing = load_support_cases(path, require_review=False)
        if any(
            case.get("human_reviewed") is True
            or _text(case.get("reviewer"))
            or _text(case.get("reviewed_at"))
            for case in existing
        ):
            raise ValueError("目标题集包含已审核题目，拒绝覆盖")
        if not all(case.get("candidate_generated") is True for case in existing):
            raise ValueError("目标题集不是自动候选文件，拒绝覆盖")
    path.parent.mkdir(parents=True, exist_ok=True)
    cases = build_support_candidate_cases()
    path.write_text(
        "\n".join(json.dumps(case, ensure_ascii=False) for case in cases) + "\n",
        encoding="utf-8",
    )
    return len(cases)


def load_support_cases(path: str | Path, *, require_review: bool = True) -> list[dict]:
    """Load a JSONL SupportAgent dataset without silently dropping malformed rows."""

    path = Path(path)
    if not path.is_file():
        raise ValueError(f"评测集不存在: {path}")
    cases: list[dict] = []
    for line_number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            value = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValueError(f"第{line_number}行不是合法JSON") from exc
        cases.append(value)
    if not cases:
        raise ValueError("评测集为空")
    return validate_support_cases(cases, require_review=require_review)


def load_support_reviewed_packet(
    packet_path: str | Path, source_path: str | Path, *, expected_config=None,
) -> list[dict]:
    """Load a reviewed packet only after validating its independent unsigned source."""
    try:
        packet = json.loads(Path(packet_path).read_text(encoding="utf-8"))
        source = json.loads(Path(source_path).read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        raise ValueError("正式评测审核包或原始包不可读取") from None
    from .review_finalize import validate_reviewed_packet

    validated = validate_reviewed_packet(packet, source_packet=source)
    if expected_config is not None:
        from .experiment_config_v2 import validate_bound_runtime_config

        base = validate_bound_runtime_config(expected_config)["base_config"]
        if (validated["owner_id"] != base["owner_id"]
                or validated["snapshot"]["fingerprint"] != base["corpus"]["snapshot_fingerprint"]
                or _freeze_bytes(validated["index_snapshot"]) != _freeze_bytes(base["corpus"]["index_snapshot"])):
            raise ValueError("人工审核包与本次配置的用户、语料或索引不一致")
    return validate_support_cases(validated["cases"], require_review=True, require_complete=False)


def support_dataset_fingerprint(cases: list[dict]) -> str:
    """Return a stable fingerprint for the exact ordered question set."""

    return _fingerprint(cases)


def build_support_freeze(cases: list[dict], actual: dict[str, Any], *, case_ids=None) -> dict[str, Any]:
    """Freeze a complete declaration; runtime must independently recapture it."""
    from .experiment_config_v2 import validate_experiment_configuration

    drafts, selection = _freeze_scope(cases, case_ids, require_review=True)
    config = validate_experiment_configuration(actual)
    value = {
        "schema_version": FREEZE_SCHEMA, "frozen": True,
        "config": config, "config_fingerprint": _freeze_hash(config),
        "dataset_fingerprint": _freeze_hash(drafts),
        "split_counts": dict(sorted(Counter(case["split"] for case in drafts).items())),
        "families_fingerprint": _freeze_hash([
            list(pair) for pair in sorted({(case["family"], case["split"]) for case in drafts})
        ]),
        "selection": selection,
    }
    return {**value, "fingerprint": _freeze_hash(value)}


def _freeze_bytes(value):
    from .experiment_config import _json_value

    _json_value(value)
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                          allow_nan=False).encode("utf-8")
    except (TypeError, ValueError, UnicodeError) as exc:
        raise ValueError("冻结声明不是有效JSON") from exc


def _freeze_hash(value):
    return hashlib.sha256(_freeze_bytes(value)).hexdigest()


def _freeze_scope(cases, case_ids, *, require_review, retrieval_only=True):
    if type(cases) is not list or not cases:
        raise ValueError("冻结题集不能为空")
    drafts = json.loads(_freeze_bytes(cases))
    if any(type(case) is not dict or type(case.get("split")) is not str
           or type(case.get("category")) is not str for case in drafts):
        raise ValueError("冻结题集的划分或类别无效")
    validate_support_cases(drafts, require_review=require_review)
    ids = [case["id"] for case in drafts]
    requested = ids if case_ids is None else case_ids
    if (type(requested) is not list or not requested or any(not _text(item) for item in requested)
            or len(set(requested)) != len(requested) or not set(requested) <= set(ids)):
        raise ValueError("冻结选择题号为空、重复或不存在")
    chosen = set(requested)
    if retrieval_only and any(case["category"] == "diagnosis" for case in drafts if case["id"] in chosen):
        raise ValueError("检索实验不能包含诊断题；请显式选择题号")
    return drafts, {"input_case_ids": ids,
                    "selected_case_ids": [item for item in ids if item in chosen],
                    "excluded_case_ids": [item for item in ids if item not in chosen]}


def _validate_freeze_declaration(freeze):
    """Validate serialized consistency without authenticating human signatures."""
    from .experiment_config_v2 import validate_experiment_configuration

    fields = {"schema_version", "frozen", "config", "config_fingerprint", "dataset_fingerprint",
              "split_counts", "families_fingerprint", "selection", "fingerprint"}
    if type(freeze) is not dict or set(freeze) != fields:
        raise ValueError("冻结文件字段不完整")
    saved = json.loads(_freeze_bytes(freeze))
    if saved["schema_version"] != FREEZE_SCHEMA or saved["frozen"] is not True:
        raise ValueError("冻结文件版本或状态无效")
    config = validate_experiment_configuration(saved["config"])
    if saved["config_fingerprint"] != _freeze_hash(config):
        raise ValueError("冻结配置指纹不匹配")
    for key in ("config_fingerprint", "dataset_fingerprint", "families_fingerprint", "fingerprint"):
        if type(saved[key]) is not str or re.fullmatch(r"[0-9a-f]{64}", saved[key]) is None:
            raise ValueError("冻结文件摘要无效")
    counts = saved["split_counts"]
    if (type(counts) is not dict or not counts or not set(counts) <= SPLITS
            or any(type(count) is not int or count < 1 for count in counts.values())):
        raise ValueError("冻结划分计数无效")
    selection = saved["selection"]
    if type(selection) is not dict or set(selection) != {
        "input_case_ids", "selected_case_ids", "excluded_case_ids",
    }:
        raise ValueError("冻结选择范围无效")
    for values in selection.values():
        if (type(values) is not list or any(not _text(item) for item in values)
                or len(values) != len(set(values))):
            raise ValueError("冻结选择范围格式错误或重复")
    ids, chosen, excluded = (selection[key] for key in (
        "input_case_ids", "selected_case_ids", "excluded_case_ids",
    ))
    if (not ids or not chosen or sum(counts.values()) != len(ids)
            or set(chosen) & set(excluded) or set(ids) != set(chosen) | set(excluded)
            or chosen != [item for item in ids if item in set(chosen)]
            or excluded != [item for item in ids if item not in set(chosen)]):
        raise ValueError("冻结选择范围与完整题集不一致")
    if saved["fingerprint"] != _freeze_hash({key: value for key, value in saved.items() if key != "fingerprint"}):
        raise ValueError("冻结文件指纹不匹配")
    return saved


def verify_support_freeze(
    freeze: dict[str, Any] | None,
    actual: dict[str, Any],
    cases: list[dict],
    *,
    split: str = "holdout",
    case_ids=None,
) -> None:
    """Fail closed when a holdout run differs from its frozen inputs."""

    if type(split) is not str or split not in SPLITS:
        raise ValueError("冻结数据划分无效")
    expected = build_support_freeze(cases, actual, case_ids=case_ids)
    saved = _validate_freeze_declaration(freeze)
    chosen = set(expected["selection"]["selected_case_ids"])
    if not any(case["split"] == split and case["id"] in chosen for case in cases):
        raise ValueError("冻结所选划分为空")
    if _freeze_bytes(saved) != _freeze_bytes(expected):
        raise ValueError("冻结配置、题集或选择范围与本次声明不匹配")


def write_support_freeze(freeze, path):
    saved = _validate_freeze_declaration(freeze)
    data = _freeze_bytes(saved) + b"\n"
    output = Path(path)
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.exists() or output.is_symlink():
        raise FileExistsError("冻结输出已存在，拒绝覆盖")
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=output.parent, prefix=f".{output.name}.", delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.link(temporary, output)
    finally:
        if temporary is not None:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                # Publication is the commit point. Cleanup cannot turn it into
                # a failure, or mask an earlier publication/write exception.
                pass
    return output


def support_evaluation_gate(
    dataset: str | Path,
    *,
    split: str,
    freeze: dict[str, Any] | None = None,
    actual: dict[str, Any] | None = None,
    allow_unreviewed: bool = False,
    case_ids=None,
    cases_override: list[dict] | None = None,
) -> dict[str, Any]:
    """Validate a dataset and return a machine-readable preflight summary."""

    if type(split) is not str or split not in SPLITS:
        raise ValueError("无效数据划分")
    if split == "holdout" and allow_unreviewed:
        raise ValueError("保留集必须完成人工审核，不能使用候选模式")
    cases = (validate_support_cases(cases_override, require_review=not allow_unreviewed)
             if cases_override is not None
             else load_support_cases(dataset, require_review=not allow_unreviewed))
    cases, selection = _freeze_scope(cases, case_ids, require_review=not allow_unreviewed,
                                      retrieval_only=actual is not None or split == "holdout")
    selected_ids = set(selection["selected_case_ids"])
    selected = [case for case in cases if case["split"] == split and case["id"] in selected_ids]
    if not selected:
        raise ValueError("数据划分为空: " + split)
    if split == "holdout":
        verify_support_freeze(freeze, actual, cases, split=split, case_ids=case_ids)
        status = "freeze_validated"
    elif actual is not None:
        from .experiment_config_v2 import validate_experiment_configuration

        validate_experiment_configuration(actual)
        status = "candidate_validated" if allow_unreviewed else "configuration_validated"
    else:
        status = "candidate_validated" if allow_unreviewed else "dataset_validated"
    return {
        "status": status,
        "schema_version": SCHEMA_VERSION,
        "dataset": support_dataset_fingerprint(cases),
        "split": split,
        "cases": len(selected),
        "freeze_checked": split == "holdout",
        "formal_ready": False,
        "runtime_verified": False,
    }


def validate_comparison_arms(arms: list[dict[str, Any]]) -> dict[str, Any]:
    """Validate that experiment arms differ only by the declared scheme.

    Parsing, retrieval and diagnosis are separate comparison families. Within
    one family, model, snapshot, question set, prompt and any extra condition
    must be identical; the scheme is the only intended independent variable.
    """

    if len(arms) < 2:
        raise ValueError("比较至少需要两个方案")
    experiments = [arm.get("experiment") for arm in arms]
    if any(experiment not in COMPARISON_TYPES for experiment in experiments):
        raise ValueError("实验类型无效")
    if len(set(experiments)) != 1:
        raise ValueError("实验类型不能混用")
    experiment = experiments[0]

    schemes: list[str] = []
    for arm in arms:
        scheme = arm.get("scheme")
        if not isinstance(scheme, str) or not scheme.strip():
            raise ValueError("比较方案缺少名称")
        if scheme in schemes:
            raise ValueError("比较方案重复")
        schemes.append(scheme)

    first_conditions = arms[0].get("conditions")
    if not isinstance(first_conditions, dict) or not first_conditions:
        raise ValueError("比较条件缺失")
    condition_keys = set(first_conditions)
    for arm in arms[1:]:
        conditions = arm.get("conditions")
        if not isinstance(conditions, dict) or set(conditions) != condition_keys:
            raise ValueError("比较条件不完整，结果不可比")
        for key in condition_keys:
            if conditions[key] != first_conditions[key]:
                if key == "fault_scenario":
                    raise ValueError("故障起始状态不一致")
                raise ValueError("比较条件不一致，结果不可比")

    if experiment == "diagnosis":
        scenario = first_conditions.get("fault_scenario")
        if not isinstance(scenario, str) or not scenario.strip():
            raise ValueError("故障起始状态缺失")
    else:
        scenario = first_conditions.get("fault_scenario")

    return {
        "experiment": experiment,
        "schemes": schemes,
        "conditions": json.loads(json.dumps(first_conditions, ensure_ascii=False)),
        "fault_scenario": scenario,
        "signature": _fingerprint({"experiment": experiment, "conditions": first_conditions}),
    }

