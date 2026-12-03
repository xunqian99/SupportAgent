"""Bind explicit corpus aliases to immutable Support source versions."""

import re
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

from sqlalchemy import select

from ..storage import SupportIngestionJob
from .evaluation import validate_support_cases
from .review import SupportReviewService, _fingerprint, _json_copy, _unsigned_identity

IMPORT_SCHEMA = "support-corpus-import-v1"
_HASH = re.compile(r"[0-9a-f]{64}\Z")
_SOURCE_TEXT = ("alias", "url", "component", "declared_version", "attribution", "fetched_at")
_READY_TEXT = ("source_id", "source_version_id", "job_id", "parsed_artifact_id", "index_status")


def _text(value):
    return isinstance(value, str) and bool(value.strip()) and value == value.strip()


def _timestamp(value):
    if not _text(value):
        return False
    try:
        return datetime.fromisoformat(value).utcoffset() is not None
    except ValueError:
        return False


def _hash(value):
    return isinstance(value, str) and _HASH.fullmatch(value) is not None


def validate_import_record(import_record):
    """Validate the complete JSON record before database access.

    The fingerprint detects edits; actual authorization and saved identities are
    checked independently by ``build_packet`` against current Support storage.
    """
    if not isinstance(import_record, dict):
        raise ValueError("资料导入记录必须为对象")
    saved = _json_copy(import_record)
    if (
        saved.get("schema_version") != IMPORT_SCHEMA
        or not _text(saved.get("owner_id"))
        or not _hash(saved.get("manifest_fingerprint"))
        or not _timestamp(saved.get("fetched_at"))
        or saved.get("fingerprint") != _fingerprint(_unsigned_identity(saved))
    ):
        raise ValueError("资料导入记录格式或完整性指纹无效")
    sources = saved.get("sources")
    if not isinstance(sources, list) or not sources:
        raise ValueError("资料导入记录必须包含非空来源列表")
    aliases = set()
    ready = 0
    for source in sources:
        if not isinstance(source, dict) or any(not _text(source.get(key)) for key in _SOURCE_TEXT):
            raise ValueError("资料导入来源缺少必要字段")
        if source["alias"] in aliases:
            raise ValueError("资料导入来源别名重复")
        aliases.add(source["alias"])
        try:
            url = urlsplit(source["url"])
            valid_url = url.scheme in {"http", "https"} and url.hostname and not url.username and not url.password
        except ValueError:
            valid_url = False
        if not valid_url or not _timestamp(source["fetched_at"]):
            raise ValueError("资料导入来源URL或获取时间无效")
        if source.get("status") == "ready":
            if (
                any(not _text(source.get(key)) for key in _READY_TEXT)
                or any(not _hash(source.get(key)) for key in ("raw_hash", "content_hash"))
                or source["index_status"] not in {"keyword_ready", "ready"}
            ):
                raise ValueError("成功资料来源缺少实际版本、文件或hash信息")
            ready += 1
        elif source.get("status") == "failed":
            if not _text(source.get("error_code")) or not _text(source.get("message")):
                raise ValueError("失败资料来源缺少安全错误信息")
        else:
            raise ValueError("资料导入来源状态无效")
    status = "completed" if ready == len(sources) else "partial" if ready else "failed"
    if saved.get("status") != status:
        raise ValueError("资料导入总状态与逐项结果不一致")
    return saved


class SupportCandidateBindingService:
    def __init__(self, sessions, data_root):
        self.sessions = sessions
        self.data_root = Path(data_root).resolve()

    def build_packet(self, owner_id, import_record, cases, *, category=None):
        """Prepare unsigned review material from explicit imported identities."""
        imported = validate_import_record(import_record)
        if not _text(owner_id) or imported["owner_id"] != owner_id:
            raise ValueError("资料导入记录不存在或不可访问")
        if category is not None and (not isinstance(category, str) or category not in {"doc_qa", "diagnosis", "boundary"}):
            raise ValueError("候选选择类别无效")
        if not isinstance(cases, list) or not cases:
            raise ValueError("候选绑定必须包含待审核问题")
        drafts = _json_copy(cases)
        validate_support_cases(drafts, require_review=False)
        for case in drafts:
            SupportReviewService._require_unsigned_case(case)
        selected = [case for case in drafts if category is None or (
            case["category"] in {"unanswerable", "conflict"} if category == "boundary"
            else case["category"] == category
        )]
        if not selected:
            raise ValueError("所选类别没有候选问题")
        by_alias = {source["alias"]: source for source in imported["sources"]}
        required = list(dict.fromkeys(alias for case in selected for alias in case["reference_sources"]))
        if any(alias not in by_alias or by_alias[alias]["status"] != "ready" for alias in required):
            raise ValueError("所选候选缺少明确且成功的资料来源别名")
        sources = [by_alias[alias] for alias in required]
        source_versions = {}
        for source in sources:
            previous = source_versions.setdefault(source["source_id"], source["source_version_id"])
            if previous != source["source_version_id"]:
                raise ValueError("同一实际来源不能在所选候选中绑定两个不同版本")
        review = SupportReviewService(self.sessions, self.data_root)
        captured = review.capture_snapshot(owner_id, sorted({source["source_version_id"] for source in sources}))
        versions = {version["source_version_id"]: version for version in captured["versions"]}
        for source in sources:
            actual = versions[source["source_version_id"]]
            if (
                source["source_id"] != actual["source_id"] or source["url"] != actual["uri"]
                or source["raw_hash"] != actual["raw_hash"] or source["content_hash"] != actual["content_hash"]
                or source["parsed_artifact_id"] != actual["artifacts"]["parsed"]["id"]
                or source["index_status"] != actual["index_status"]
            ):
                raise ValueError("导入别名与实际资料来源、版本、URL或文件hash不匹配")
        self._validate_jobs(owner_id, sources)
        for case in selected:
            aliases = list(case["reference_sources"])
            case["reference_aliases"] = aliases
            case["source_bindings"] = [
                {key: by_alias[alias][key] for key in ("alias", "source_id", "source_version_id", "parsed_artifact_id")}
                for alias in aliases
            ]
            case["reference_sources"] = list(dict.fromkeys(by_alias[alias]["source_id"] for alias in aliases))
        packet = review.build_review_packet(owner_id, captured, selected, {})
        chosen_ids = {case["id"] for case in selected}
        packet["selection"] = {
            "category": category, "input_case_ids": [case["id"] for case in drafts],
            "selected_case_ids": [case["id"] for case in selected],
            "excluded_case_ids": [case["id"] for case in drafts if case["id"] not in chosen_ids],
        }
        packet["import_fingerprint"] = imported["fingerprint"]
        packet["fingerprint"] = _fingerprint(_unsigned_identity(packet))
        return packet

    def _validate_jobs(self, owner_id, sources):
        with self.sessions() as session:
            jobs = {job.id: job for job in session.scalars(select(SupportIngestionJob).where(
                SupportIngestionJob.id.in_({source["job_id"] for source in sources})
            ))}
            for source in sources:
                job = jobs.get(source["job_id"])
                if (
                    job is None or job.owner_id != owner_id
                    or job.source_id != source["source_id"] or job.version_id != source["source_version_id"]
                    or job.status not in {"ready", "deduplicated"} or job.stage != "completed"
                ):
                    raise ValueError("导入任务与实际资料归属或版本不匹配")
