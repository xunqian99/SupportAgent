"""Validate human supplied review and gold declarations.

This module never invents reviewer metadata or evidence. Every accepted field
must already be present in the edited packet and match the saved snapshot.
"""

from __future__ import annotations

import hashlib
import json
import os
import stat
import tempfile
from copy import deepcopy
from datetime import datetime
from pathlib import Path

from .current_review import validate_current_review_packet
from .experiment_config import _json_value
from .review import _fingerprint, _json_bytes, _unsigned_identity

SCHEMA = "support-reviewed-packet-v1"
GOLD_FIELDS = {
    "source_id", "source_version_id", "artifact_id", "chunk_id", "start", "end",
    "quote", "page", "provenance", "position_verified",
}
REVIEW_FIELDS = {"review_decision", "review_notes", "point_reviews"}


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _text(value):
    return type(value) is str and bool(value.strip()) and value == value.strip()


def _base_packet(packet):
    base = deepcopy(packet)
    base.pop("source_packet_fingerprint", None)
    base["schema_version"] = "support-current-review-packet-v1"
    base["status"] = "unreviewed"
    base["human_reviewed"] = False
    _require(type(base["cases"]) is list and all(type(case) is dict for case in base["cases"]),
             "审核题目必须是对象列表")
    for case in base["cases"]:
        for field in REVIEW_FIELDS:
            case.pop(field, None)
        case["human_reviewed"] = False
        case["reviewer"] = None
        case["reviewed_at"] = None
        case["gold_bindings"] = []
        case["expected_chunk_ids"] = []
    base["fingerprint"] = _fingerprint(_unsigned_identity(base))
    return base


def _snapshot_indexes(packet):
    versions = {row["source_version_id"]: row for row in packet["snapshot"]["versions"]}
    chunks = {}
    for version in versions.values():
        for chunk in version["chunks"]:
            chunks[(version["source_version_id"], chunk["id"])] = (version, chunk)
    return versions, chunks


def _validate_gold_shape(binding):
    _require(type(binding) is dict and set(binding) == GOLD_FIELDS, "gold字段不完整或包含未知字段")
    _require(all(_text(binding[field]) for field in
                 ("source_id", "source_version_id", "artifact_id", "chunk_id")), "gold资料标识无效")
    _require(binding["position_verified"] is True and type(binding["start"]) is int
             and type(binding["end"]) is int and 0 <= binding["start"] < binding["end"]
             and type(binding["quote"]) is str and bool(binding["quote"].strip())
             and type(binding["provenance"]) is list
             and (binding["page"] is None
                  or type(binding["page"]) is int and binding["page"] >= 1),
             "gold定位或验证状态无效")


def _validate_reviewer(case):
    _require(case.get("human_reviewed") is True and _text(case.get("reviewer")),
             "每题必须提供人工审核人")
    try:
        reviewed_at = datetime.fromisoformat(case.get("reviewed_at", ""))
    except (TypeError, ValueError):
        raise ValueError("审核时间必须是ISO日期时间") from None
    _require(reviewed_at.tzinfo is not None, "审核时间必须包含时区")


def _validate_gold(case, chunks):
    gold = case.get("gold_bindings")
    expected = case.get("expected_chunk_ids")
    _require(type(gold) is list and type(expected) is list, "gold定位格式无效")
    _require(all(_text(item) for item in expected), "gold参考片段标识无效")
    allowed = {(target["source_id"], target["source_version_id"], target["parsed_artifact_id"])
               for group in case["source_bindings"] for target in group["targets"]}
    seen = set()
    for binding in gold:
        _validate_gold_shape(binding)
        _require((binding["source_id"], binding["source_version_id"], binding["artifact_id"])
                 in allowed, "gold不属于本题绑定来源")
        key = (binding["source_version_id"], binding["chunk_id"])
        _require(key not in seen and key in chunks, "gold不属于当前资料快照")
        seen.add(key)
        version, chunk = chunks[key]
        _require(binding["source_id"] == version["source_id"]
                 and binding["artifact_id"] == version["artifacts"]["parsed"]["id"]
                 and binding["page"] == chunk["page"]
                 and _json_bytes(binding["provenance"]) == _json_bytes(chunk["provenance"]),
                 "gold资料身份或来源不匹配")
        _require(0 <= binding["start"] < binding["end"] <= len(version["body"])
                 and version["body"][binding["start"]:binding["end"]] == binding["quote"]
                 and chunk["start"] <= binding["start"] < binding["end"] <= chunk["end"],
                 "gold引用不是当前正文的有效Unicode区间")
    ids = [item["chunk_id"] for item in gold]
    _require(len(set(ids)) == len(ids) and ids == expected, "gold与expected_chunk_ids不一致或重复")


def validate_case_review(case, *, require_complete=False):
    """Check explicit review declarations; position checks require the packet."""
    _require(type(case) is dict and _text(case.get("review_notes")), "必须显式填写人工审核理由")
    _json_value(case)
    _validate_reviewer(case)
    decision = case.get("review_decision")
    choices = {"doc_qa": {"supported", "insufficient_evidence"},
               "conflict": {"conflict", "insufficient_evidence"},
               "unanswerable": {"unanswerable", "insufficient_evidence"}}
    _require(type(case.get("category")) is str and type(decision) is str
             and decision in choices.get(case["category"], set()),
             "人工审核决定与题型不一致")
    gold, expected = case.get("gold_bindings"), case.get("expected_chunk_ids")
    _require(type(gold) is list and type(expected) is list
             and all(type(item) is dict and _text(item.get("chunk_id")) for item in gold)
             and all(_text(item) for item in expected)
             and [item["chunk_id"] for item in gold] == expected
             and len(set(expected)) == len(expected), "人工gold声明无效")
    for binding in gold:
        _validate_gold_shape(binding)
    points, reviews = case.get("required_points"), case.get("point_reviews")
    _require(type(points) is list and points and all(_text(point) for point in points)
             and type(reviews) is list and len(reviews) == len(points), "必须逐项审核全部必答点")
    gaps = []
    for point, review in zip(points, reviews, strict=True):
        _require(type(review) is dict and set(review) == {"point", "chunk_ids", "gap"}
                 and review["point"] == point, "必答点审核字段或顺序不一致")
        ids, gap = review["chunk_ids"], review["gap"]
        _require(type(ids) is list and all(_text(item) for item in ids)
                 and len(set(ids)) == len(ids) and set(ids) <= set(expected)
                 and type(gap) is str and (gap == "" or _text(gap))
                 and (bool(ids) or bool(gap)), "必答点必须绑定本题gold或说明缺口")
        gaps.append(bool(gap))
    if decision in {"supported", "conflict"}:
        _require(gold and not any(gaps), "完整审核不能包含缺少证据的必答点")
    if case["category"] == "unanswerable":
        _require(not gold and not expected, "无法回答题必须保留空gold")
    if decision == "unanswerable":
        _require(all(gaps), "无法回答题必须逐点说明缺口")
    if decision == "conflict":
        _require(all(_text(item.get("source_version_id")) for item in gold)
                 and len({item["source_version_id"] for item in gold}) >= 2,
                 "确认冲突必须引用至少两个不同资料版本")
    if decision == "insufficient_evidence":
        _require(any(gaps), "证据不足必须保留明确的必答点缺口")
        _require(not require_complete, "证据不足的审核题不能进入正式冻结或评测")


def validate_reviewed_packet(packet, *, source_packet=None):
    """Validate a human-edited packet without adding or signing anything."""
    _require(type(packet) is dict, "审核包必须是对象")
    try:
        _json_value(packet)
        _json_value(source_packet)
        saved = json.loads(json.dumps(packet, ensure_ascii=False, allow_nan=False))
        _fingerprint(saved)
    except (TypeError, ValueError, UnicodeError):
        raise ValueError("审核包不是有效JSON数据") from None
    _require(set(saved) == {
        "schema_version", "owner_id", "status", "human_reviewed", "import_records", "alias_map",
        "snapshot", "index_snapshot", "index_witness", "selection", "cases", "fingerprint",
        "source_packet_fingerprint",
    }, "审核包字段不完整")
    _require(saved["schema_version"] == SCHEMA
             and saved["status"] == "reviewed"
             and saved["human_reviewed"] is True
             and saved["fingerprint"] == _fingerprint(_unsigned_identity(saved)), "审核包状态或指纹无效")
    source = validate_current_review_packet(source_packet)
    _require(saved["source_packet_fingerprint"] == source["fingerprint"]
             and _json_bytes(_base_packet(saved)) == _json_bytes(source),
             "审核结果与独立原始评审包不一致，不能修改题目、来源或索引")
    _, chunks = _snapshot_indexes(saved)
    for case in saved["cases"]:
        _validate_gold(case, chunks)
        validate_case_review(case)
    return saved


def _review_markdown(packet):
    lines = ["# SupportAgent 人工审核结果", "",
             "审核内容由人工声明；程序核对来源和位置，不认证审核人或替代语义复核。", "",
             f"原始评审包：`{packet['source_packet_fingerprint']}`", ""]
    for case in packet["cases"]:
        lines.extend([f"## {case['id']} · {case['review_decision']}", "", case["question"], "",
                      f"审核人：{case['reviewer']}；时间：{case['reviewed_at']}", "",
                      case["review_notes"], ""])
        for review in case["point_reviews"]:
            lines.extend([f"必答点：{review['point']}", "",
                          "证据：" + (", ".join(review["chunk_ids"]) or "无"), ""])
            if review["gap"]:
                lines.extend(["缺口：" + review["gap"], ""])
        for binding in case["gold_bindings"]:
            lines.extend([f"引用 `{binding['chunk_id']}` · 版本 `{binding['source_version_id']}` · "
                          f"Unicode [{binding['start']}, {binding['end']})", "",
                          *["    " + line for line in binding["quote"].splitlines()], ""])
    return ("\n".join(lines) + "\n").encode("utf-8")


def _stage_file(path, raw, owned):
    with path.open("xb") as stream:
        identity = os.fstat(stream.fileno())
        owned[path.name] = (identity.st_dev, identity.st_ino, raw)
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())


def _still_owned(path, identity, *, partial=False):
    try:
        before = path.lstat()
        if not stat.S_ISREG(before.st_mode) or (before.st_dev, before.st_ino) != identity[:2]:
            return False
        raw = path.read_bytes()
        after = path.lstat()
        return ((after.st_dev, after.st_ino) == identity[:2]
                and (identity[2].startswith(raw) if partial else raw == identity[2]))
    except OSError:
        return False


def _cleanup_owned(directory, files, *, partial=False):
    for name, identity in files.items():
        try:
            path = directory / name
            if _still_owned(path, identity, partial=partial):
                path.unlink()
        except OSError:
            pass
    try:
        directory.rmdir()
    except OSError:
        pass


def write_reviewed_packet(packet, output_dir, *, source_packet=None):
    requested = Path(output_dir)
    if requested.exists() or requested.is_symlink():
        raise FileExistsError("人工审核输出已存在，拒绝覆盖")
    saved = validate_reviewed_packet(packet, source_packet=source_packet)
    parent = requested.parent.resolve()
    parent.mkdir(parents=True, exist_ok=True)
    output = parent / requested.name
    if output.exists() or output.is_symlink():
        raise FileExistsError("人工审核输出已存在，拒绝覆盖")
    files = {
        "packet.json": _json_bytes(saved),
        "review.md": _review_markdown(saved),
    }
    manifest = {
        "schema_version": "support-reviewed-manifest-v1", "status": "reviewed",
        "human_reviewed": True, "packet_fingerprint": saved["fingerprint"],
        "source_packet_fingerprint": saved["source_packet_fingerprint"],
        "files": {name: {"sha256": hashlib.sha256(raw).hexdigest(), "byte_size": len(raw)}
                  for name, raw in files.items()},
    }
    staging = Path(tempfile.mkdtemp(prefix=f".{output.name}.", dir=parent))
    staged, published, owns_output = {}, {}, False
    try:
        for name, raw in files.items():
            _stage_file(staging / name, raw, staged)
        _stage_file(staging / "manifest.json", _json_bytes(manifest), staged)
        output.mkdir(exist_ok=False)
        owns_output = True
        for name in [*files, "manifest.json"]:
            if name == "manifest.json" and not all(
                _still_owned(output / prior, identity) for prior, identity in published.items()
            ):
                raise OSError("审核输出在清单提交前发生变化")
            # Same-filesystem hard links fail atomically if a destination
            # appeared concurrently. replace/rename can overwrite it on POSIX.
            os.link(staging / name, output / name)
            published[name] = staged[name]
            (staging / name).unlink()
            del staged[name]
        staging.rmdir()
    except BaseException:
        if owns_output:
            _cleanup_owned(output, published)
        _cleanup_owned(staging, staged, partial=True)
        raise
    return output
