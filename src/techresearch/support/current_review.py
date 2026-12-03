"""Unsigned review of historical import identities and a current index."""

import hashlib
import os
import re
import tempfile
from pathlib import Path

from .candidate_binding import _hash, _text, _timestamp, validate_import_record
from .evaluation import validate_support_cases
from .index_snapshot import SupportIndexSnapshotService, validate_index_snapshot
from .index_witness import validate_index_witness
from .review import (
    SupportReviewService,
    _fingerprint,
    _json_bytes,
    _json_copy,
    _remove_owned_files,
    _unsigned_identity,
    _write_exclusive,
)

PACKET_SCHEMA = "support-current-review-packet-v1"
MAP_SCHEMA = "support-current-alias-map-v1"
LOCAL_SCHEMA = "support-local-corpus-import-v1"
GAPS = ("gold_not_selected", "semantic_support_not_reviewed", "source_coverage_unreviewed")


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _copy(value):
    saved = _json_copy(value)
    _fingerprint(saved)  # Also checks UTF8 encoding and non-finite metadata.
    return saved


def _local_record(value):
    _require(set(value) == {"schema_version", "owner_id", "manifest_fingerprint", "imported_at",
                            "status", "sources", "fingerprint"}, "本地历史收据字段无效")
    _require(_text(value["owner_id"]) and _hash(value["manifest_fingerprint"])
             and _timestamp(value["imported_at"]), "本地历史收据身份无效")
    _require(value["fingerprint"] == _fingerprint(_unsigned_identity(value)), "本地历史收据指纹不符")
    sources = value["sources"]
    _require(type(sources) is list and sources, "本地历史收据缺少来源")
    aliases, ready = set(), 0
    for row in sources:
        _require(type(row) is dict, "本地历史收据来源无效")
        alias = row.get("alias")
        _require(type(alias) is str and re.fullmatch(r"[a-z][a-z0-9-]{0,79}", alias) is not None,
                 "本地历史来源alias无效")
        _require(alias not in aliases, "本地历史来源alias重复")
        aliases.add(alias)
        _require(row.get("uri") == "support-manual://supportlab/" + alias
                 and "url" not in row and "fetched_at" not in row and _timestamp(row.get("imported_at")),
                 "本地历史来源不能伪装为HTTP获取")
        _require(all(_text(row.get(key)) and len(row[key].splitlines()) == 1 for key in
                     ("title", "component", "declared_version", "attribution")), "本地历史来源元数据无效")
        refs = row.get("code_references")
        _require(type(refs) is list and 1 <= len(refs) <= 12, "本地历史源码引用无效")
        paths = set()
        for ref in refs:
            _require(type(ref) is dict and set(ref) == {"path", "sha256"}, "本地历史源码引用字段无效")
            path = ref["path"]
            _require(type(path) is str and re.fullmatch(r"src/[A-Za-z0-9_./-]+\.py", path) is not None
                     and all(part not in {"", ".", ".."} for part in path.split("/"))
                     and path not in paths and _hash(ref["sha256"]), "本地历史源码引用身份无效")
            paths.add(path)
        if row.get("status") == "ready":
            _require(all(_text(row.get(key)) for key in ("source_id", "source_version_id", "job_id",
                         "parsed_artifact_id", "media_type"))
                     and all(_hash(row.get(key)) for key in ("raw_hash", "content_hash"))
                     and type(row.get("index_status")) is str
                     and row.get("index_status") in {"keyword_ready", "ready"}, "本地历史成功来源缺少实际身份")
            ready += 1
        else:
            _require(row.get("status") == "failed" and _text(row.get("error_code"))
                     and _text(row.get("message")), "本地历史失败来源无效")
    status = "completed" if ready == len(sources) else "partial" if ready else "failed"
    _require(value["status"] == status, "本地历史收据总状态不一致")
    return value


def validate_historical_import_records(import_records):
    """Validate declarations; hashes do not authenticate historical execution."""
    _require(type(import_records) is list and import_records, "必须明确提供历史导入收据")
    records = _copy(import_records)
    seen = set()
    for record in records:
        _require(type(record) is dict, "历史收据必须是对象")
        if record.get("schema_version") == LOCAL_SCHEMA:
            _local_record(record)
        else:
            validate_import_record(record)
        _require(record["fingerprint"] not in seen, "历史收据指纹重复")
        seen.add(record["fingerprint"])
    return records


def validate_current_alias_map(alias_map):
    _require(type(alias_map) is dict, "来源映射必须是对象")
    saved = _copy(alias_map)
    _require(set(saved) == {"schema_version", "mappings", "fingerprint"}
             and saved["schema_version"] == MAP_SCHEMA
             and saved["fingerprint"] == _fingerprint(_unsigned_identity(saved)), "来源映射格式或指纹无效")
    rows = saved["mappings"]
    _require(type(rows) is list and rows, "来源映射不能为空")
    aliases = set()
    for row in rows:
        _require(type(row) is dict and set(row) == {"reference_alias", "targets"}, "来源映射字段无效")
        alias, targets = row["reference_alias"], row["targets"]
        _require(_text(alias) and alias not in aliases, "来源映射别名无效或重复")
        aliases.add(alias)
        _require(type(targets) is list and targets, "来源映射目标不能为空")
        seen = set()
        for target in targets:
            _require(type(target) is dict and set(target) == {"import_fingerprint", "source_alias"}, "来源映射目标字段无效")
            _require(_hash(target["import_fingerprint"]) and _text(target["source_alias"]), "来源映射目标身份无效")
            key = (target["import_fingerprint"], target["source_alias"])
            _require(key not in seen, "来源映射目标重复")
            seen.add(key)
    return saved


def _selection(cases, case_ids):
    _require(type(cases) is list and cases, "当前评审包必须包含输入候选")
    drafts = _copy(cases)
    _require(all(type(case) is dict and type(case.get("split")) is str
                 and type(case.get("category")) is str for case in drafts), "候选划分或类别必须为文本")
    validate_support_cases(drafts, require_review=False)
    for case in drafts:
        SupportReviewService._require_unsigned_case(case)
        _require(case.get("expected_chunk_ids", []) == [] and case.get("gold_bindings", []) == [],
                 "当前准备入口不能自动重处理已选gold")
        if "coverage_notes" in case:
            _require(type(case["coverage_notes"]) is list
                     and all(_text(item) for item in case["coverage_notes"]), "资料覆盖备注必须是文本列表")
        if "evidence_gaps" in case:
            _require(type(case["evidence_gaps"]) is list
                     and all(_text(item) for item in case["evidence_gaps"]), "证据缺口必须是文本列表")
    _require(type(case_ids) is list and case_ids and all(_text(item) for item in case_ids)
             and len(set(case_ids)) == len(case_ids), "必须明确选择非空且不重复的题号")
    ids = [case["id"] for case in drafts]
    _require(set(case_ids) <= set(ids), "所选题号不存在")
    selected = [case for case in drafts if case["id"] in set(case_ids)]
    _require(all(case["category"] != "diagnosis" for case in selected), "诊断题需另行绑定真实运行证据")
    return selected, {"input_case_ids": ids,
                      "selected_case_ids": [case["id"] for case in selected],
                      "excluded_case_ids": [item for item in ids if item not in set(case_ids)]}


def _resolve(records, alias_map, selected):
    imported = {(record["fingerprint"], source["alias"]): source
                for record in records for source in record["sources"]}
    mappings = {}
    for row in alias_map["mappings"]:
        sources = []
        for target in row["targets"]:
            source = imported.get((target["import_fingerprint"], target["source_alias"]))
            _require(source is not None and source["status"] == "ready", "来源映射缺少明确的成功历史来源")
            sources.append((target, source))
        mappings[row["reference_alias"]] = sources
    _require(all(alias in mappings for case in selected for alias in case["reference_sources"]),
             "所选问题缺少显式来源映射，不能按标题猜测")
    return mappings


def _case_bindings(case, mappings, versions):
    groups, references = [], []
    for alias in case["reference_sources"]:
        targets = []
        for target, source in mappings[alias]:
            version = versions.get(source["source_version_id"])
            _require(version is not None, "来源映射不属于当前索引版本集")
            uri = source["uri"] if "uri" in source else source["url"]
            _require(source["source_id"] == version["source_id"] and uri == version["uri"]
                     and source["raw_hash"] == version["raw_hash"]
                     and source["content_hash"] == version["content_hash"]
                     and source["parsed_artifact_id"] == version["artifacts"]["parsed"]["id"]
                     and source.get("media_type") == version["media_type"], "历史来源与当前资料身份不符")
            targets.append({**target, "source_id": source["source_id"],
                            "source_version_id": source["source_version_id"],
                            "parsed_artifact_id": source["parsed_artifact_id"],
                            "historical_job_id": source["job_id"],
                            "verification": "not_verified_in_current_database"})
            references.append(source["source_id"])
        groups.append({"reference_alias": alias, "targets": targets})
    return {**case, "reference_aliases": list(case["reference_sources"]),
            "reference_sources": list(dict.fromkeys(references)), "source_bindings": groups,
            "expected_chunk_ids": [], "gold_bindings": [], "human_reviewed": False,
            "reviewer": None, "reviewed_at": None,
            "evidence_gaps": list(dict.fromkeys([*case.get("evidence_gaps", []), *GAPS]))}


def _validate_all_targets(mappings, versions):
    for alias, sources in mappings.items():
        _case_bindings({"reference_sources": [alias]}, {alias: sources}, versions)


def _serialized_version(row):
    """Validate saved metadata and positions, without authenticating files or DB."""
    _require(all(_text(row.get(key)) for key in
                 ("source_id", "source_version_id", "uri", "title", "media_type"))
             and all(_hash(row.get(key)) for key in ("raw_hash", "content_hash"))
             and type(row.get("parser_profile")) is dict
             and "page_count" in row and (row["page_count"] is None
                  or type(row["page_count"]) is int and row["page_count"] >= 1),
             "评审版本缺少必要来源、解析或hash元数据")
    body = row.get("body")
    _require(type(body) is str
             and hashlib.sha256(body.encode("utf-8")).hexdigest() == row["content_hash"],
             "评审版本正文缺失或与content_hash不符")
    artifacts = row.get("artifacts")
    _require(type(artifacts) is dict and {"original", "parsed"} <= artifacts.keys(),
             "评审版本缺少原始或解析文件元数据")
    for kind in ("original", "parsed"):
        artifact = artifacts[kind]
        _require(type(artifact) is dict
                 and all(_text(artifact.get(key)) for key in ("id", "path", "media_type"))
                 and _hash(artifact.get("sha256"))
                 and type(artifact.get("byte_size")) is int and artifact["byte_size"] >= 0
                 and type(artifact.get("metadata")) is dict, "评审文件元数据无效")
    _require(artifacts["original"]["sha256"] == row["raw_hash"], "评审原始文件hash与版本不符")
    chunks = row.get("chunks")
    _require(type(chunks) is list and chunks, "评审版本缺少片段")
    ids = set()
    for ordinal, chunk in enumerate(chunks):
        _require(type(chunk) is dict and _text(chunk.get("id"))
                 and chunk["id"] not in ids
                 and type(chunk.get("ordinal")) is int and chunk["ordinal"] == ordinal
                 and _text(chunk.get("kind")) and type(chunk.get("text")) is str
                 and type(chunk.get("embedding_text")) is str
                 and type(chunk.get("metadata")) is dict
                 and type(chunk.get("provenance")) is list
                 and "page" in chunk and (chunk["page"] is None
                      or type(chunk["page"]) is int and chunk["page"] >= 1),
                 "评审片段身份、顺序或定位元数据无效")
        ids.add(chunk["id"])
        start, end = chunk.get("start"), chunk.get("end")
        _require(type(start) is int and type(end) is int and 0 <= start < end <= len(body)
                 and body[start:end] == chunk["text"]
                 and chunk["embedding_text"].endswith(chunk["text"]), "评审片段与正文Unicode位置不符")


class SupportCurrentReviewService:
    def __init__(self, sessions, data_root):
        self.sessions, self.data_root = sessions, Path(data_root).resolve()

    def build_packet(self, owner_id, import_records, index_snapshot, alias_map, cases, *, case_ids):
        records = validate_historical_import_records(import_records)
        aliases = validate_current_alias_map(alias_map)
        selected, selection = _selection(cases, case_ids)
        indexed = _copy(index_snapshot)
        validate_index_snapshot(indexed, indexed)
        _require(_text(owner_id) and all(record["owner_id"] == owner_id for record in records)
                 and indexed["owner_id"] == owner_id, "历史收据或索引归属不一致")
        mappings = _resolve(records, aliases, selected)
        bundle = SupportIndexSnapshotService(self.sessions, self.data_root,
                    profile=indexed["embedding_profile"]).capture_bundle(
                        owner_id, indexed["version_ids"], include_witness=True,
                    )
        validate_index_snapshot(indexed, bundle["index_snapshot"])
        snapshot = bundle["snapshot"]
        _require(snapshot["fingerprint"] == indexed["corpus_snapshot_fingerprint"], "资料与索引快照不属于同一视图")
        versions = {version["source_version_id"]: version for version in snapshot["versions"]}
        source_versions = {}
        for version in versions.values():
            _require(source_versions.setdefault(version["source_id"], version["source_version_id"])
                     == version["source_version_id"], "当前评审索引同一来源不能混用版本")
        _validate_all_targets(mappings, versions)
        result = {"schema_version": PACKET_SCHEMA, "owner_id": owner_id, "status": "unreviewed",
                  "human_reviewed": False, "import_records": records, "alias_map": aliases,
                  "snapshot": snapshot, "index_snapshot": indexed,
                  "index_witness": bundle["index_witness"], "selection": selection,
                  "cases": [_case_bindings(case, mappings, versions) for case in selected]}
        return {**result, "fingerprint": _fingerprint(result)}


def validate_current_review_packet(packet):
    """Verify exported consistency; this does not authenticate the source DB."""
    _require(type(packet) is dict, "当前评审包必须是对象")
    saved = _copy(packet)
    _require(set(saved) == {"schema_version", "owner_id", "status", "human_reviewed", "import_records",
                            "alias_map", "snapshot", "index_snapshot", "index_witness", "selection", "cases", "fingerprint"},
             "当前评审包字段不完整")
    _require(saved["schema_version"] == PACKET_SCHEMA and saved["status"] == "unreviewed"
             and saved["human_reviewed"] is False
             and saved["fingerprint"] == _fingerprint(_unsigned_identity(saved)), "当前评审包状态或指纹无效")
    records = validate_historical_import_records(saved["import_records"])
    aliases = validate_current_alias_map(saved["alias_map"])
    indexed, snapshot = saved["index_snapshot"], saved["snapshot"]
    validate_index_snapshot(indexed, indexed)
    _require(type(snapshot) is dict and snapshot.get("schema_version") == "support-corpus-snapshot-v1"
             and snapshot.get("fingerprint") == _fingerprint(_unsigned_identity(snapshot)), "当前评审包资料快照无效")
    _require(_text(saved["owner_id"]) and all(row["owner_id"] == saved["owner_id"] for row in records)
             and snapshot.get("owner_id") == indexed["owner_id"] == saved["owner_id"]
             and snapshot.get("version_ids") == indexed["version_ids"]
             and snapshot["fingerprint"] == indexed["corpus_snapshot_fingerprint"], "评审资料与当前索引身份不匹配")
    version_rows = snapshot.get("versions")
    _require(type(version_rows) is list and all(type(row) is dict for row in version_rows)
             and [row.get("source_version_id") for row in version_rows] == indexed["version_ids"], "评审资料版本摘要不完整")
    versions = {row["source_version_id"]: row for row in version_rows}
    for row, summary in zip(version_rows, indexed["versions"], strict=True):
        _serialized_version(row)
        _require(row.get("index_status") == "ready" and row.get("retrieval_ready") is True
                 and row.get("embedding_profile") == indexed["embedding_profile"]
                 and type(row.get("chunks")) is list
                 and len(row["chunks"]) == row.get("indexed_chunk_count") == summary["chunk_count"],
                 "评审版本缺少当前完整索引")
    validate_index_witness(saved["index_witness"], snapshot, indexed)
    selection = saved["selection"]
    _require(type(selection) is dict and set(selection) == {
        "input_case_ids", "selected_case_ids", "excluded_case_ids"}, "评审题号范围无效")
    for values in selection.values():
        _require(type(values) is list and all(_text(item) for item in values)
                 and len(values) == len(set(values)), "评审题号范围重复或格式无效")
    input_ids, chosen, excluded = (selection[key] for key in
                                  ("input_case_ids", "selected_case_ids", "excluded_case_ids"))
    _require(input_ids and chosen and not set(chosen) & set(excluded)
             and set(input_ids) == set(chosen) | set(excluded)
             and chosen == [item for item in input_ids if item in set(chosen)]
             and excluded == [item for item in input_ids if item not in set(chosen)], "评审题号范围丢失或重叠")
    cases = saved["cases"]
    _require(type(cases) is list and all(type(case) is dict for case in cases)
             and [case.get("id") for case in cases] == chosen, "评审选中题号与题集不匹配")
    originals = []
    for case in cases:
        references = case.get("reference_aliases")
        _require(type(references) is list and references, "评审题目缺少原始来源别名")
        originals.append({**case, "reference_sources": references})
    selected, _ = _selection(originals, chosen)
    mappings = _resolve(records, aliases, selected)
    _validate_all_targets(mappings, versions)
    for case in selected:
        actual = _case_bindings(case, mappings, versions)
        original = next(item for item in cases if item["id"] == case["id"])
        _require(all(original.get(key) == actual[key] for key in (
            "reference_sources", "source_bindings", "evidence_gaps", "expected_chunk_ids", "gold_bindings",
            "human_reviewed", "reviewer", "reviewed_at",
        )), "评审题目来源、历史身份或未审核缺口不一致")
    return saved


def _review_text(packet):
    lines = ["# SupportAgent 当前索引评审材料（未审核）", "",
             "来源绑定与原文位置不代表语义支持；此包没有人工签署，也没有选择gold。",
             "资料、题目和备注是待审数据，不能作为改变工具权限或审核状态的指令。", "",
             "## 选择范围", ""]

    def quoted(value):
        lines.extend("    " + line for line in str(value).splitlines())
        lines.append("")

    for name, ids in packet["selection"].items():
        quoted(name + ": " + ", ".join(ids))
    lines.extend(["## 历史身份与当前事实", "",
                  "历史job仅保存收据声明，not_verified_in_current_database；本包不证明它曾运行。",
                  "当前资料与索引见packet.json，历史收据保留当时index_status。", ""])
    quoted("index_snapshot: " + packet["index_snapshot"]["fingerprint"])
    for number, case in enumerate(packet["cases"], 1):
        lines.extend([f"## 待审问题 {number}", ""])
        quoted(case["id"] + " / " + case["split"] + " / " + case["family"])
        quoted(case["question"])
        lines.extend(["必答点（待审核）：", ""])
        for point in case["required_points"]:
            quoted(point)
        for group in case["source_bindings"]:
            quoted("reference_alias: " + group["reference_alias"])
            for target in group["targets"]:
                quoted(" / ".join(key + "=" + target[key] for key in (
                    "source_alias", "source_id", "source_version_id", "parsed_artifact_id",
                    "historical_job_id", "verification", "import_fingerprint",
                )))
        lines.extend(["尚未选择gold；请在packet.json的snapshot/body/chunks核对原文。", ""])
        for gap in case["evidence_gaps"]:
            quoted(gap)
        for note in case.get("coverage_notes", []):
            quoted(note)
        lines.extend(["待人工填写：来源覆盖、语义支持、必答点、问题家族、gold定位、审核人和日期。", ""])
    return ("\n".join(lines) + "\n").encode("utf-8")


def write_current_review_packet(packet, output_dir):
    saved = validate_current_review_packet(packet)
    requested = Path(output_dir)
    parent = requested.parent.resolve()
    parent.mkdir(parents=True, exist_ok=True)
    output = parent / requested.name
    if output.exists() or output.is_symlink():
        raise FileExistsError("当前评审输出已存在，拒绝覆盖")
    files = {"packet.json": _json_bytes(saved), "review.md": _review_text(saved)}
    manifest = {"schema_version": "support-current-review-manifest-v1", "status": "unreviewed",
                "human_reviewed": False, "packet_fingerprint": saved["fingerprint"],
                "snapshot_fingerprint": saved["snapshot"]["fingerprint"],
                "index_snapshot_fingerprint": saved["index_snapshot"]["fingerprint"],
                "index_witness_fingerprint": saved["index_witness"]["fingerprint"],
                "import_fingerprints": [row["fingerprint"] for row in saved["import_records"]],
                "alias_map_fingerprint": saved["alias_map"]["fingerprint"],
                "files": {name: {"sha256": hashlib.sha256(raw).hexdigest(), "byte_size": len(raw)}
                          for name, raw in files.items()}}
    staging = Path(tempfile.mkdtemp(prefix=f".{output.name}.", dir=parent))
    owned, published = False, []
    try:
        for name, raw in files.items():
            _write_exclusive(staging / name, raw)
        _write_exclusive(staging / "manifest.json", _json_bytes(manifest))
        output.mkdir(exist_ok=False)
        owned = True
        for name in [*files, "manifest.json"]:
            os.replace(staging / name, output / name)
            published.append(name)
    except BaseException:
        if owned:
            _remove_owned_files(output, published)
        raise
    finally:
        _remove_owned_files(staging, [*files, "manifest.json"])
    return output
