"""Explicit local manual snapshots imported through current Support ingestion."""

import hashlib
import json
import re
import stat
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from .corpus_import import SupportCorpusImporter, _required_text, _write_complete_import_record
from .review import _fingerprint, _json_copy

MANIFEST_SCHEMA = "support-local-corpus-manifest-v1"
IMPORT_SCHEMA = "support-local-corpus-import-v1"
_ALIAS = re.compile(r"[a-z][a-z0-9-]{0,79}\Z")
_HASH = re.compile(r"[0-9a-f]{64}\Z")
_LEAF = re.compile(r"[a-z][a-z0-9-]{0,99}\.md\Z")
_FIELDS = {
    "source_id", "source_type", "component", "version", "uri", "title", "path",
    "media_type", "license_or_attribution", "raw_sha256", "byte_size", "code_references",
}


def _require(condition: bool, message: str = "本地资料清单格式无效") -> None:
    if not condition:
        raise ValueError(message)


def _matches(pattern: re.Pattern, value) -> bool:
    return type(value) is str and pattern.fullmatch(value) is not None


def validate_local_manifest(manifest: dict) -> dict:
    """Validate the whole declaration without consulting files or storage."""
    _require(type(manifest) is dict and set(manifest) == {"schema_version", "source_count", "sources"})
    _require(manifest["schema_version"] == MANIFEST_SCHEMA)
    _require(type(manifest["sources"]) is list and 1 <= len(manifest["sources"]) <= 32)
    _require(type(manifest["source_count"]) is int and manifest["source_count"] == len(manifest["sources"]))
    _require(all(type(item) is dict and type(item.get("code_references")) is list for item in manifest["sources"]))
    saved = _json_copy(manifest)
    try:
        json.dumps(saved, ensure_ascii=False, allow_nan=False).encode("utf-8")
    except UnicodeError:
        raise ValueError("本地资料清单不是有效UTF8 JSON") from None
    identities = {field: set() for field in ("source_id", "path", "uri")}
    for item in saved["sources"]:
        _require(type(item) is dict and set(item) == _FIELDS)
        _require(_matches(_ALIAS, item["source_id"]) and _matches(_LEAF, item["path"]))
        _require(item["source_type"] == "project_manual" and item["media_type"] == "text/markdown")
        _require(item["uri"] == "support-manual://supportlab/" + item["source_id"])
        for field in identities:
            _require(item[field] not in identities[field], "本地资料来源或文件身份重复")
            identities[field].add(item[field])
        for field in ("title", "component", "version", "license_or_attribution"):
            _required_text(item[field], field, limit=200 if field == "title" else 2000)
            _require(len(item[field].splitlines()) == 1, "本地资料元数据必须为单行文本")
        _require(_matches(_HASH, item["raw_sha256"]))
        _require(type(item["byte_size"]) is int and 1 <= item["byte_size"] <= 256 * 1024)
        references = item["code_references"]
        _require(type(references) is list and 1 <= len(references) <= 12)
        seen = set()
        for reference in references:
            _require(type(reference) is dict and set(reference) == {"path", "sha256"})
            path = reference["path"]
            _require(type(path) is str and len(path) <= 500 and path.startswith("src/")
                     and path.endswith(".py") and "\\" not in path
                     and re.fullmatch(r"src/[A-Za-z0-9_./-]+\.py", path) is not None
                     and all(part not in {"", ".", ".."} for part in path.split("/")))
            _require(path not in seen and _matches(_HASH, reference["sha256"]))
            seen.add(path)
    return saved


def _linked(info) -> bool:
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    )


def _regular_path(root: Path, relative: str) -> Path:
    """Check visible path components in an operator-owned local directory."""
    try:
        info = root.lstat()
        _require(not _linked(info) and stat.S_ISDIR(info.st_mode), "本地资料目录不可读取或路径不安全")
        base = root.resolve(strict=True)
        current = root
        for part in relative.split("/"):
            current = current / part
            _require(not _linked(current.lstat()), "本地资料路径不能包含符号链接或重解析点")
        _require(current.resolve(strict=True).is_relative_to(base), "本地资料路径越界")
        _require(stat.S_ISREG(current.lstat().st_mode), "本地资料文件必须为普通文件")
        return current
    except OSError:
        raise ValueError("本地资料或源码文件不存在或不可读取") from None


def _verify_raw(raw: bytes, item: dict) -> None:
    _require(type(raw) is bytes and len(raw) == item["byte_size"], "本地资料文件字节数不匹配")
    _require(hashlib.sha256(raw).hexdigest() == item["raw_sha256"], "本地资料文件hash不匹配")
    try:
        _require(bool(raw.decode("utf-8-sig").strip()), "本地资料正文不能为空")
    except UnicodeError:
        raise ValueError("本地资料文件不是有效UTF8文本") from None


@dataclass(frozen=True)
class PreparedLocalCorpus:
    """In-process immutable bytes; not an authenticated provenance credential."""

    manifest_json: bytes
    originals: tuple[bytes, ...]


def prepare_local_manifest(manifest: dict, manual_root: Path, code_root: Path) -> PreparedLocalCorpus:
    """Read and check every source before any account lookup or DB operation."""
    requested = validate_local_manifest(manifest)
    manual_root, code_root = Path(manual_root), Path(code_root)
    originals = []
    try:
        for item in requested["sources"]:
            path = _regular_path(manual_root, item["path"])
            with path.open("rb") as stream:
                raw = stream.read(item["byte_size"] + 1)
            _verify_raw(raw, item)
            for reference in item["code_references"]:
                code = _regular_path(code_root, reference["path"])
                digest = hashlib.sha256()
                with code.open("rb") as stream:
                    for block in iter(lambda: stream.read(256 * 1024), b""):
                        digest.update(block)
                _require(digest.hexdigest() == reference["sha256"], "本地资料源码依据hash不匹配")
            originals.append(raw)
    except OSError:
        raise ValueError("本地资料或源码文件无法读取") from None
    manifest_json = json.dumps(requested, ensure_ascii=False, sort_keys=True,
                               separators=(",", ":"), allow_nan=False).encode("utf-8")
    return PreparedLocalCorpus(manifest_json, tuple(originals))


class SupportLocalCorpusImporter:
    def __init__(self, sessions, data_root, manual_root, code_root, *, counter=None):
        self.sessions = sessions
        self.data_root = Path(data_root).resolve()
        self.manual_root = Path(manual_root)
        self.code_root = Path(code_root)
        self.counter = counter
        self.core = SupportCorpusImporter(sessions, self.data_root, None, counter=counter)

    def import_manifest(self, owner_id, manifest):
        prepared = prepare_local_manifest(manifest, self.manual_root, self.code_root)
        return self.import_prepared(owner_id, prepared)

    def import_prepared(self, owner_id, prepared):
        _required_text(owner_id, "归属", limit=36)
        _require(isinstance(prepared, PreparedLocalCorpus), "本地资料预检快照无效")
        try:
            requested = validate_local_manifest(json.loads(prepared.manifest_json))
        except (ValueError, TypeError, UnicodeError):
            raise ValueError("本地资料预检快照无效") from None
        _require(type(prepared.originals) is tuple and len(prepared.originals) == len(requested["sources"]),
                 "本地资料预检快照无效")
        # Recheck in-memory consistency without reopening caller-controlled paths.
        for item, raw in zip(requested["sources"], prepared.originals, strict=True):
            _verify_raw(raw, item)
        started, sources = datetime.now(UTC).isoformat(), []
        for item, raw in zip(requested["sources"], prepared.originals, strict=True):
            result = {
                "alias": item["source_id"], "uri": item["uri"], "component": item["component"],
                "declared_version": item["version"], "title": item["title"],
                "attribution": item["license_or_attribution"], "code_references": item["code_references"],
            }
            adapted = {**item, "url": item["uri"]}
            try:
                result.update(self.core._ingest(owner_id, adapted, raw, item["media_type"], title=item["title"]))
            except Exception:
                result.update(status="failed", error_code="ingestion_failed", message="本地资料导入失败，请核对任务后重试")
            result["imported_at"] = datetime.now(UTC).isoformat()
            sources.append(result)
        ready = sum(source["status"] == "ready" for source in sources)
        record = {
            "schema_version": IMPORT_SCHEMA, "owner_id": owner_id,
            "manifest_fingerprint": _fingerprint(requested), "imported_at": started,
            "status": "completed" if ready == len(sources) else "partial" if ready else "failed", "sources": sources,
        }
        return {**record, "fingerprint": _fingerprint(record)}


def write_local_import_record(record, path):
    return _write_complete_import_record(record, path, schema=IMPORT_SCHEMA)
