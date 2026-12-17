"""Read-only saved Support sources and explicitly unsigned review material.

Source bytes, normalized text and document offsets have separate identities.
No provider, crawler or automatic semantic reviewer belongs in this boundary.
"""

import hashlib
import json
import math
import os
import tempfile
from pathlib import Path

from sqlalchemy import select

from ..storage import SupportArtifact, SupportChunk, SupportSource, SupportSourceVersion
from .chunking import (
    CONTEXT_POLICIES,
    PARENT_LIMITS,
    PARENT_POLICY,
    is_native_unpaged_text,
    structural_regions,
)
from .evaluation import validate_support_cases
from .parsers import ParsedDocument

SNAPSHOT_SCHEMA = "support-corpus-snapshot-v1"
PACKET_SCHEMA = "support-review-packet-v1"


def _json_copy(value):
    try:
        return json.loads(json.dumps(value, ensure_ascii=False, allow_nan=False))
    except (TypeError, ValueError) as exc:
        raise ValueError("评审资料不是有效的JSON数据") from exc


def _fingerprint(value):
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _unsigned_identity(value):
    return {key: item for key, item in value.items() if key != "fingerprint"}


def _version_ids(value):
    if not isinstance(value, list) or not value:
        raise ValueError("资料快照必须明确选择非空版本集")
    if any(not isinstance(item, str) or not item.strip() or item != item.strip() for item in value):
        raise ValueError("资料版本标识无效")
    if len(set(value)) != len(value):
        raise ValueError("资料版本不能重复")
    return sorted(value)


def _section_profile_matches(document, policy):
    profile = document.parser_profile.get("chunking")
    return (
        isinstance(profile, dict) and policy in ("section_window_v1", PARENT_POLICY)
        and profile.get("context_policy") == policy
        and (policy != PARENT_POLICY or all(profile.get(k) == v for k, v in PARENT_LIMITS.items()))
        and profile.get("quote_character_limit") == 2000
        and profile.get("quote_character_limit_scope") == "provable_native_pageless_text"
    )


def _single_block_metadata_matches(document, chunk, block):
    metadata = chunk.metadata_
    if not isinstance(metadata, dict):
        return False
    # Older saved chunks predate the source membership declaration.
    if "context_policy" not in metadata and "source_block_ids" not in metadata:
        return "chunking" not in document.parser_profile
    policy = metadata.get("context_policy")
    profile = document.parser_profile.get("chunking")
    if (
        not isinstance(policy, str) or policy not in CONTEXT_POLICIES or not isinstance(profile, dict)
        or profile.get("context_policy") != policy
        or metadata.get("source_block_ids") != [block.block_id]
        or metadata.get("heading_path") != list(block.heading_path)
        or metadata.get("method") != block.method or metadata.get("language") != block.language
        or sum(item.block_id == block.block_id for item in document.blocks) != 1
    ):
        return False
    return policy == "block_v1" or (
        _section_profile_matches(document, policy)
        and (not is_native_unpaged_text(document, block) or len(chunk.text) <= 2000)
    )


def _section_passage_matches(document, chunk):
    metadata = chunk.metadata_
    if not isinstance(metadata, dict) or not _section_profile_matches(document, metadata.get("context_policy")):
        return False
    ids = metadata.get("source_block_ids")
    if (
        not isinstance(ids, list) or len(ids) < 2
        or any(not isinstance(item, str) or not item for item in ids)
        or len(set(ids)) != len(ids)
    ):
        return False
    all_ids = [block.block_id for block in document.blocks]
    if len(set(all_ids)) != len(all_ids) or ids[0] not in all_ids:
        return False
    first_index = all_ids.index(ids[0])
    rows = document.blocks[first_index:first_index + len(ids)]
    if [block.block_id for block in rows] != ids:
        return False
    first, last = rows[0], rows[-1]
    heading = next((block for block in reversed(document.blocks[:first_index + 1])
                    if block.kind == "heading"), None)
    unheaded_definition = (
        metadata["context_policy"] == PARENT_POLICY and not first.heading_path and first.parser_label
        and first.parser_label.startswith("definition:")
    )
    if not unheaded_definition and (
        heading is None or not is_native_unpaged_text(document, heading)
        or not 0 <= heading.start < heading.end <= len(document.body)
        or document.body[heading.start:heading.end] != heading.text
        or (heading.block_id != first.block_id and heading.end > first.start)
        or not first.heading_path or heading.heading_path != first.heading_path
    ):
        return False
    if (
        chunk.start != first.start or chunk.end != last.end
        or chunk.page is not None or len(chunk.text) > 2000
        or metadata.get("heading_path") != list(first.heading_path)
        or metadata.get("method") != "native" or metadata.get("language") is not None
        or chunk.provenance != []
    ):
        return False
    for index, block in enumerate(rows):
        if (
            not is_native_unpaged_text(document, block) or block.heading_path != first.heading_path
            or (index and block.kind == "heading")
            or not 0 <= block.start < block.end <= len(document.body)
            or document.body[block.start:block.end] != block.text
        ):
            return False
        if index:
            previous = rows[index - 1]
            if previous.end > block.start or document.body[previous.end:block.start].strip():
                return False
    return True


def _parent_matches(document, chunk, regions):
    meta = chunk.metadata_
    if meta.get("context_policy") != PARENT_POLICY:
        return "parent_span" not in meta
    if regions is None:
        regions = structural_regions(document)
    ids = meta["source_block_ids"]
    region = regions.get(ids[0])
    if region is None:
        return "parent_span" not in meta and len(ids) == 1
    span = meta.get("parent_span")
    return (
        isinstance(span, list) and len(span) == 2 and all(type(i) is int for i in span)
        and region[0] <= span[0] <= chunk.start < chunk.end <= span[1] <= region[1]
        and all(regions.get(key) == region for key in ids)
        and type(meta.get("token_count")) is int and 0 < meta["token_count"] <= PARENT_LIMITS["child_size"]
    )


def _check_parent_ranges(chunks):
    # A declared parent must cover exactly its consecutive saved children.
    groups = {}
    for chunk in chunks:
        if span := chunk.metadata_.get("parent_span"):
            groups.setdefault(tuple(span), []).append(chunk)
    for span, rows in groups.items():
        if (span != (rows[0].start, rows[-1].end) or len(rows) > PARENT_LIMITS["max_children"]
                or rows[-1].ordinal - rows[0].ordinal != len(rows) - 1):
            raise ValueError("资料父段来源定位不匹配")


class SupportReviewService:
    def __init__(self, sessions, data_root):
        self.sessions = sessions
        self.data_root = Path(data_root).resolve()

    def capture_snapshot(self, owner_id, version_ids):
        ids = _version_ids(version_ids)
        if not isinstance(owner_id, str) or not owner_id.strip():
            raise ValueError("资料归属无效")
        with self.sessions() as session:
            # Set isolation before the first SELECT. Artifact/chunk metadata must
            # describe the same committed state as the selected version rows.
            session.connection(execution_options={"isolation_level": "REPEATABLE READ"})
            return self.capture_in_session(session, owner_id, ids)

    def capture_in_session(self, session, owner_id, version_ids):
        """Capture in the caller's established consistent transaction view."""
        ids = _version_ids(version_ids)
        if not isinstance(owner_id, str) or not owner_id.strip():
            raise ValueError("资料归属无效")
        rows = session.execute(
            select(SupportSourceVersion, SupportSource)
            .join(SupportSource, SupportSourceVersion.source_id == SupportSource.id)
            .where(
                SupportSourceVersion.id.in_(ids), SupportSource.owner_id == owner_id,
                SupportSource.deleted_at.is_(None),
            ).order_by(SupportSourceVersion.id)
        ).all()
        if sorted(row[0].id for row in rows) != ids:
            raise ValueError("所选资料版本不存在或不可访问")
        artifacts = list(session.scalars(select(SupportArtifact).where(
            SupportArtifact.version_id.in_(ids)
        ).order_by(SupportArtifact.version_id, SupportArtifact.kind)))
        chunks = list(session.scalars(select(SupportChunk).where(
            SupportChunk.version_id.in_(ids)
        ).order_by(SupportChunk.version_id, SupportChunk.ordinal)))
        versions = [self._version(owner_id, source, version, artifacts, chunks) for version, source in rows]
        result = {"schema_version": SNAPSHOT_SCHEMA, "owner_id": owner_id, "version_ids": ids, "versions": versions}
        return {**result, "fingerprint": _fingerprint(result)}

    def validate_snapshot(self, owner_id, snapshot):
        if not isinstance(snapshot, dict) or snapshot.get("schema_version") != SNAPSHOT_SCHEMA:
            raise ValueError("资料快照格式无效")
        if snapshot.get("owner_id") != owner_id:
            raise ValueError("所选资料版本不存在或不可访问")
        saved = _json_copy(snapshot)
        if saved.get("fingerprint") != _fingerprint(_unsigned_identity(saved)):
            raise ValueError("资料快照内容或指纹不匹配")
        current = self.capture_snapshot(owner_id, saved.get("version_ids"))
        if saved != current:
            raise ValueError("保存的资料快照与实际版本、文件或片段不匹配")
        return current

    def _read_artifact(self, owner_id, source_id, version_id, artifact):
        expected_directory = self.data_root / owner_id / source_id / version_id
        try:
            stored = Path(artifact.path)
            resolved = (stored if stored.is_absolute() else self.data_root / stored).resolve(strict=True)
            # Do not resolve the expected owner directory: a symlink under that
            # name must not legitimize reading a different tenant's artifacts.
            if not expected_directory.is_relative_to(self.data_root) or not resolved.is_relative_to(expected_directory):
                raise ValueError("资料文件路径与其归属版本不匹配")
            raw = resolved.read_bytes()
        except OSError as exc:
            raise ValueError("资料文件不存在或不可读取") from exc
        if len(raw) != artifact.byte_size or hashlib.sha256(raw).hexdigest() != artifact.sha256:
            raise ValueError("资料文件hash或字节数不匹配")
        return raw, {
            "id": artifact.id, "path": resolved.relative_to(self.data_root).as_posix(),
            "sha256": artifact.sha256, "byte_size": artifact.byte_size,
            "media_type": artifact.media_type, "metadata": _json_copy(artifact.metadata_),
        }

    def _version(self, owner_id, source, version, artifacts, all_chunks):
        if version.status != "ready":
            raise ValueError("所选资料版本尚未完成解析")
        selected = {item.kind: item for item in artifacts if item.version_id == version.id}
        if not {"original", "parsed"} <= selected.keys():
            raise ValueError("资料缺少原始文件或解析文件")
        original, original_metadata = self._read_artifact(owner_id, source.id, version.id, selected["original"])
        parsed, parsed_metadata = self._read_artifact(owner_id, source.id, version.id, selected["parsed"])
        try:
            document = ParsedDocument.model_validate_json(parsed)
        except ValueError as exc:
            raise ValueError("解析资料格式无效") from exc
        body_hash = hashlib.sha256(document.body.encode("utf-8")).hexdigest()
        if (
            hashlib.sha256(original).hexdigest() != version.raw_hash
            or document.raw_hash != version.raw_hash
            or document.content_hash != version.content_hash
            or body_hash != version.content_hash
            or document.parser_profile != version.parser_profile
        ):
            raise ValueError("资料原始hash、解析hash或正文hash不匹配")
        chunks = [item for item in all_chunks if item.version_id == version.id]
        if not chunks or [item.ordinal for item in chunks] != list(range(len(chunks))):
            raise ValueError("资料片段缺失或顺序不完整")
        regions = structural_regions(document)
        saved_chunks = [self._chunk(document, chunk, regions) for chunk in chunks]
        _check_parent_ranges(chunks)
        profile = _json_copy(version.embedding_profile)
        retrieval_ready = (
            version.index_status == "ready" and isinstance(profile, dict)
            and profile.get("dimensions") == 1024 and version.indexed_chunk_count == len(chunks)
            and all(chunk.embedding is not None and len(chunk.embedding) == 1024
                    and all(math.isfinite(float(value)) for value in chunk.embedding) for chunk in chunks)
        )
        return {
            "source_id": source.id, "source_version_id": version.id,
            "uri": source.uri, "title": source.title, "media_type": version.media_type,
            "raw_hash": version.raw_hash, "content_hash": version.content_hash,
            "parser_profile": _json_copy(version.parser_profile), "page_count": version.page_count,
            "index_status": version.index_status, "embedding_profile": profile,
            "indexed_chunk_count": version.indexed_chunk_count, "retrieval_ready": retrieval_ready,
            "artifacts": {"original": original_metadata, "parsed": parsed_metadata},
            "body": document.body, "chunks": saved_chunks,
        }

    @staticmethod
    def _chunk(document, chunk, regions=None):
        start, end = chunk.start, chunk.end
        if (
            type(start) is not int or type(end) is not int or not 0 <= start < end <= len(document.body)
            or document.body[start:end] != chunk.text
            or not isinstance(chunk.embedding_text, str) or not chunk.embedding_text.endswith(chunk.text)
        ):
            raise ValueError("资料片段与正文Unicode位置不匹配")
        if chunk.kind == "passage":
            valid = _section_passage_matches(document, chunk)
        else:
            blocks = [block for block in document.blocks if block.start <= start < end <= block.end]
            valid = any(
                block.kind == chunk.kind and block.page == chunk.page
                and _json_copy([item.model_dump(mode="json") for item in block.provenance]) == chunk.provenance
                and _single_block_metadata_matches(document, chunk, block)
                for block in blocks
            )
        if not valid or not _parent_matches(document, chunk, regions):
            raise ValueError("资料片段页码或来源定位不匹配")
        return {
            "id": chunk.id, "ordinal": chunk.ordinal, "kind": chunk.kind,
            "text": chunk.text, "embedding_text": chunk.embedding_text,
            "start": start, "end": end, "page": chunk.page,
            "metadata": _json_copy(chunk.metadata_), "provenance": _json_copy(chunk.provenance),
        }

    def build_review_packet(self, owner_id, snapshot, cases, gold_bindings):
        captured = self.validate_snapshot(owner_id, snapshot)
        if not isinstance(cases, list) or not cases:
            raise ValueError("评审包必须包含待审核问题")
        drafts = _json_copy(cases)
        validate_support_cases(drafts, require_review=False)
        if not isinstance(gold_bindings, dict) or set(gold_bindings) - {case["id"] for case in drafts}:
            raise ValueError("gold绑定包含不存在的问题")
        sources = {version["source_id"] for version in captured["versions"]}
        chunks = {chunk["id"]: (version, chunk) for version in captured["versions"] for chunk in version["chunks"]}
        for case in drafts:
            self._require_unsigned_case(case)
            references = case["reference_sources"]
            if any(not isinstance(item, str) or item not in sources for item in references):
                raise ValueError("参考来源必须是所选快照内的实际source_id，不能使用未解析别名")
            expected = case.get("expected_chunk_ids", [])
            if any(not isinstance(item, str) or not item for item in expected) or len(set(expected)) != len(expected):
                raise ValueError("问题的参考片段标识无效或重复")
            embedded = case.get("gold_bindings", [])
            if not isinstance(embedded, list):
                raise ValueError("问题的gold绑定必须为列表")
            verified_embedded = [self._gold(binding, chunks, references) for binding in embedded]
            if case["id"] in gold_bindings:
                external = gold_bindings[case["id"]]
                if not isinstance(external, list):
                    raise ValueError("问题的gold绑定必须为列表")
                verified = [self._gold(binding, chunks, references) for binding in external]
                if "gold_bindings" in case and sorted(map(_fingerprint, verified_embedded)) != sorted(map(_fingerprint, verified)):
                    raise ValueError("问题内嵌gold与外部gold绑定不一致")
            else:
                verified = verified_embedded
            if set(expected) != {item["chunk_id"] for item in verified}:
                raise ValueError("参考片段集合与gold绑定不一致")
            case.update(human_reviewed=False, reviewer=None, reviewed_at=None, gold_bindings=verified)
        result = {
            "schema_version": PACKET_SCHEMA, "status": "unreviewed", "human_reviewed": False,
            "snapshot": captured, "cases": drafts,
        }
        return {**result, "fingerprint": _fingerprint(result)}

    @staticmethod
    def _require_unsigned_case(case):
        if (
            case.get("human_reviewed", False) is not False
            or case.get("reviewer") not in (None, "")
            or case.get("reviewed_at") not in (None, "")
        ):
            raise ValueError("输入已包含人工签署，拒绝自动重生成或清除审核信息")

    @staticmethod
    def _gold(binding, chunks, references):
        if not isinstance(binding, dict) or not isinstance(binding.get("chunk_id"), str):
            raise ValueError("gold片段标识无效")
        saved = chunks.get(binding["chunk_id"])
        if saved is None:
            raise ValueError("gold片段不属于所选资料快照")
        version, chunk = saved
        if (
            binding.get("source_id") != version["source_id"]
            or binding.get("source_id") not in references
            or binding.get("source_version_id") != version["source_version_id"]
            or binding.get("artifact_id") != version["artifacts"]["parsed"]["id"]
        ):
            raise ValueError("gold来源、版本或解析文件不匹配")
        start, end, quote, page = (binding.get(key) for key in ("start", "end", "quote", "page"))
        if (
            type(start) is not int or type(end) is not int or not isinstance(quote, str)
            or not chunk["start"] <= start < end <= chunk["end"]
            or version["body"][start:end] != quote
            or chunk["text"][start-chunk["start"]:end-chunk["start"]] != quote
            or (page is not None and (type(page) is not int or page < 1))
            or page != chunk["page"]
            or _json_copy(binding.get("provenance")) != chunk["provenance"]
        ):
            raise ValueError("gold原文、Unicode位置、页码或来源定位不匹配")
        return {
            "source_id": version["source_id"], "source_version_id": version["source_version_id"],
            "artifact_id": version["artifacts"]["parsed"]["id"], "chunk_id": chunk["id"],
            "start": start, "end": end, "quote": quote, "page": page,
            "provenance": _json_copy(chunk["provenance"]), "position_verified": True,
        }


def _export_packet(packet):
    if not isinstance(packet, dict):
        raise ValueError("评审包格式无效")
    saved = _json_copy(packet)
    if (
        saved.get("schema_version") != PACKET_SCHEMA or saved.get("status") != "unreviewed"
        or saved.get("human_reviewed") is not False
        or saved.get("fingerprint") != _fingerprint(_unsigned_identity(saved))
    ):
        raise ValueError("评审包状态或完整性指纹无效")
    SupportReviewService._require_unsigned_case(saved)
    snapshot = saved.get("snapshot")
    if (
        not isinstance(snapshot, dict) or snapshot.get("schema_version") != SNAPSHOT_SCHEMA
        or snapshot.get("fingerprint") != _fingerprint(_unsigned_identity(snapshot))
    ):
        raise ValueError("评审包资料快照无效")
    cases = saved.get("cases")
    if not isinstance(cases, list) or not cases:
        raise ValueError("评审包缺少问题")
    validate_support_cases(cases, require_review=False)
    try:
        sources = {version["source_id"] for version in snapshot["versions"]}
        chunks = {chunk["id"]: (version, chunk) for version in snapshot["versions"] for chunk in version["chunks"]}
        for case in cases:
            SupportReviewService._require_unsigned_case(case)
            if any(reference not in sources for reference in case["reference_sources"]):
                raise ValueError("评审包参考来源不属于所选快照")
            bindings = case["gold_bindings"]
            if not isinstance(bindings, list):
                raise ValueError("评审包gold绑定无效")
            verified = [SupportReviewService._gold(item, chunks, case["reference_sources"]) for item in bindings]
            if verified != bindings or {item["chunk_id"] for item in verified} != set(case["expected_chunk_ids"]):
                raise ValueError("评审包gold定位或参考片段不一致")
    except (KeyError, TypeError) as exc:
        raise ValueError("评审包缺少必要的资料或定位字段") from exc
    _selection_metadata(saved)
    return saved


def _selection_metadata(packet):
    cases = packet["cases"]
    has_bindings = any("source_bindings" in case or "reference_aliases" in case for case in cases)
    if "selection" not in packet and "import_fingerprint" not in packet and not has_bindings:
        return {}
    selected = packet.get("selection")
    imported = packet.get("import_fingerprint")
    if not isinstance(selected, dict) or "category" not in selected or not isinstance(imported, str) or len(imported) != 64 or any(
        char not in "0123456789abcdef" for char in imported
    ):
        raise ValueError("绑定评审包缺少有效选择范围或导入指纹")
    ids = {}
    for key in ("input_case_ids", "selected_case_ids", "excluded_case_ids"):
        value = selected.get(key)
        if not isinstance(value, list) or any(not isinstance(item, str) or not item.strip() for item in value):
            raise ValueError("绑定评审包选择范围无效")
        if len(set(value)) != len(value):
            raise ValueError("绑定评审包选择题号重复")
        ids[key] = value
    input_ids, chosen, excluded = (ids[key] for key in ("input_case_ids", "selected_case_ids", "excluded_case_ids"))
    if (
        not input_ids or chosen != [case["id"] for case in cases]
        or set(chosen) & set(excluded) or set(input_ids) != set(chosen) | set(excluded)
        or chosen != [item for item in input_ids if item in set(chosen)]
        or excluded != [item for item in input_ids if item not in set(chosen)]
    ):
        raise ValueError("绑定评审包选择范围丢失或与题集不一致")
    category = selected.get("category")
    categories = {"doc_qa": {"doc_qa"}, "diagnosis": {"diagnosis"}, "boundary": {"unanswerable", "conflict"}}
    if category is None:
        if excluded:
            raise ValueError("全部选择不能排除题目")
    elif not isinstance(category, str) or category not in categories or any(
        case["category"] not in categories[category] for case in cases
    ):
        raise ValueError("绑定评审包类别与实际题目不一致")
    versions = {version["source_version_id"]: version for version in packet["snapshot"]["versions"]}
    bindings = {}
    source_versions = {}
    for case in cases:
        aliases, mapped = case.get("reference_aliases"), case.get("source_bindings")
        if (
            not isinstance(aliases, list) or not aliases
            or any(not isinstance(alias, str) or not alias.strip() for alias in aliases)
            or len(set(aliases)) != len(aliases) or not isinstance(mapped, list) or len(mapped) != len(aliases)
        ):
            raise ValueError("绑定评审包缺少明确的来源别名映射")
        actual_sources = []
        for alias, binding in zip(aliases, mapped, strict=True):
            if not isinstance(binding, dict) or any(
                not isinstance(binding.get(key), str) or not binding[key].strip()
                for key in ("alias", "source_id", "source_version_id", "parsed_artifact_id")
            ):
                raise ValueError("绑定评审包来源映射无效")
            version = versions.get(binding.get("source_version_id"))
            if (
                version is None or binding.get("alias") != alias
                or binding.get("source_id") != version["source_id"]
                or binding.get("parsed_artifact_id") != version["artifacts"]["parsed"]["id"]
            ):
                raise ValueError("绑定评审包来源、版本或解析文件映射不一致")
            source_id, version_id = version["source_id"], version["source_version_id"]
            if source_versions.setdefault(source_id, version_id) != version_id:
                raise ValueError("绑定评审包同一来源对应不同版本")
            actual_sources.append(source_id)
        if list(dict.fromkeys(actual_sources)) != case["reference_sources"]:
            raise ValueError("绑定评审包别名与实际参考来源不一致")
        bindings[case["id"]] = {"reference_aliases": aliases, "source_bindings": mapped}
    return {"selection": selected, "import_fingerprint": imported, "case_source_bindings": bindings}


def _review_markdown(packet):
    lines = [
        "# SupportAgent 评审材料（未审核）", "",
        "本文及所有问题均未审核。位置校验仅说明原文存在，不能证明语义支持或替代人工签署。",
        "请人工核对必答点、引用语义和 family 划分；相同来源的语义改写不能借不同 family 名称跨集合。", "",
        "## 资料版本", "",
    ]
    if "selection" in packet:
        selection = packet["selection"]
        lines.extend([
            "选择类别：" + (selection["category"] or "全部"),
            "导入记录指纹：" + packet["import_fingerprint"],
            "输入题号：" + ", ".join(selection["input_case_ids"]),
            "选中题号：" + ", ".join(selection["selected_case_ids"]),
            "排除题号：" + ", ".join(selection["excluded_case_ids"]), "",
        ])
    for version in packet["snapshot"]["versions"]:
        lines.extend([
            f"- {version['title']}：source_id={version['source_id']}，version_id={version['source_version_id']}",
            f"  原始 sha256={version['raw_hash']}；正文 sha256={version['content_hash']}；URI={version['uri']}",
        ])
    for case in packet["cases"]:
        lines.extend([
            "", f"## 问题 {case['id']}", "", f"split: {case['split']}；family: {case['family']}", "",
            case["question"], "", "必答点：", "",
            *[f"- {point}" for point in case["required_points"]], "",
            "实际参考 source_id：" + ", ".join(case["reference_sources"]), "", "待人工核对的原文：", "",
        ])
        for binding in case.get("source_bindings", []):
            lines.extend([
                f"来源别名 {binding['alias']} → source_id={binding['source_id']}；"
                f"version_id={binding['source_version_id']}；parsed_artifact_id={binding['parsed_artifact_id']}", "",
            ])
        if not case["gold_bindings"]:
            lines.extend(["尚未选择 gold。请从 snapshot.json 的 body 与 chunks 中核对原文并补充定位。", ""])
        for binding in case["gold_bindings"]:
            lines.extend([
                f"chunk_id={binding['chunk_id']}；Unicode 区间 [{binding['start']}, {binding['end']})；page={binding['page']}",
                "", *["    " + line for line in binding["quote"].splitlines()], "",
            ])
        lines.extend(["待人工填写：语义是否支持、必答点是否准确、family 是否独立、审核人及审核时间。", ""])
    return ("\n".join(lines) + "\n").encode("utf-8")


def _json_bytes(value):
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n").encode("utf-8")


def _write_exclusive(path, data):
    with path.open("xb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())


def _remove_owned_files(directory, names):
    # Only fixed filenames created by this export are eligible for cleanup.
    # Unknown entries are preserved; never recursively delete a destination.
    for name in names:
        try:
            (directory / name).unlink(missing_ok=True)
        except OSError:
            pass
    try:
        directory.rmdir()
    except OSError:
        pass


def write_review_packet(packet, output_dir) -> Path:
    """Publish an unsigned local packet; manifest.json is its final commit marker.

    The exclusive destination mkdir is the no-overwrite boundary, including for
    concurrent exporters. Readers must ignore any directory without a manifest.
    This validates packet integrity; database/file provenance was checked by the
    service immediately before building it, and is not authenticated by a hash.
    """
    saved = _export_packet(packet)
    output = Path(output_dir)
    parent = output.parent.resolve()
    parent.mkdir(parents=True, exist_ok=True)
    output = parent / output.name
    if output.exists() or output.is_symlink():
        raise FileExistsError("评审输出目录已存在，拒绝覆盖")
    files = {
        "snapshot.json": _json_bytes(saved["snapshot"]),
        "cases.jsonl": ("\n".join(
            json.dumps(case, ensure_ascii=False, sort_keys=True, allow_nan=False) for case in saved["cases"]
        ) + "\n").encode("utf-8"),
        "review.md": _review_markdown(saved),
    }
    manifest = {
        "schema_version": "support-review-manifest-v1", "status": "unreviewed", "human_reviewed": False,
        "snapshot_fingerprint": saved["snapshot"]["fingerprint"], "packet_fingerprint": saved["fingerprint"],
        "files": {name: {"sha256": hashlib.sha256(data).hexdigest(), "byte_size": len(data)} for name, data in files.items()},
        **_selection_metadata(saved),
    }
    staging = Path(tempfile.mkdtemp(prefix=f".{output.name}.", dir=parent))
    owns_output = False
    published = []
    try:
        for name, data in files.items():
            _write_exclusive(staging / name, data)
        _write_exclusive(staging / "manifest.json", _json_bytes(manifest))
        output.mkdir(exist_ok=False)
        owns_output = True
        for name in files:
            os.replace(staging / name, output / name)
            published.append(name)
        # All data files are complete before the manifest becomes visible.
        os.replace(staging / "manifest.json", output / "manifest.json")
        published.append("manifest.json")
    except BaseException:
        if owns_output:
            _remove_owned_files(output, published)
        raise
    finally:
        _remove_owned_files(staging, [*files, "manifest.json"])
    return output
