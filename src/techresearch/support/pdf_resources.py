"""Explicit preparation contract for offline PDF parsing models."""

import hashlib
import json
import os
import tempfile
from contextlib import nullcontext
from datetime import UTC, datetime
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

import httpx

from .parsers import ParseError

DEFAULT_RESOURCE_DIR = Path(__file__).resolve().parents[3] / "data/support-agent/models/docling"
LAYOUT_REVISION = "8f39ad3c0b4c58e9c2d2c84a38465abf757272d8"
TABLE_REVISION = "fc0f2d45e2218ea24bce5045f58a389aed16dc23"
RESOURCE_FILES = {
    f"docling-project--docling-layout-heron/{name}": f"https://huggingface.co/docling-project/docling-layout-heron/resolve/{LAYOUT_REVISION}/{name}"
    for name in ["config.json", "preprocessor_config.json", "model.safetensors"]
} | {
    f"docling-project--docling-models/model_artifacts/tableformer/fast/{name}": f"https://huggingface.co/docling-project/docling-models/resolve/{TABLE_REVISION}/model_artifacts/tableformer/fast/{name}"
    for name in ["tm_config.json", "tableformer_fast.safetensors"]
} | {
    "RapidOcr/PP-OCRv6_det_small.onnx": "https://www.modelscope.cn/models/RapidAI/RapidOCR/resolve/v3.10.0/onnx/PP-OCRv6/det/PP-OCRv6_det_small.onnx",
    "RapidOcr/PP-OCRv6_rec_small.onnx": "https://www.modelscope.cn/models/RapidAI/RapidOCR/resolve/v3.10.0/onnx/PP-OCRv6/rec/PP-OCRv6_rec_small.onnx",
    "RapidOcr/ch_ppocr_mobile_v2.0_cls_mobile.onnx": "https://www.modelscope.cn/models/RapidAI/RapidOCR/resolve/v3.10.0/onnx/PP-OCRv4/cls/ch_ppocr_mobile_v2.0_cls_mobile.onnx",
}


def _versions() -> dict[str, str]:
    try:
        return {name: version(name) for name in ("docling", "docling-core", "rapidocr")}
    except PackageNotFoundError as exc:
        raise ParseError("parser_not_configured", "请先安装 parsing 可选依赖") from exc


def _digest(path: Path) -> str:
    checksum = hashlib.sha256()
    with path.open("rb") as resource:
        for part in iter(lambda: resource.read(1024 * 1024), b""):
            checksum.update(part)
    return checksum.hexdigest()


def validate_pdf_resources(path: Path | str = DEFAULT_RESOURCE_DIR) -> dict:
    root = Path(path).resolve()
    try:
        manifest_path = root / "manifest.json"
        if manifest_path.stat().st_size > 1024 * 1024:
            raise ValueError("oversized manifest")
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        identity = {
            "profile_version": 1, "layout_revision": LAYOUT_REVISION,
            "table_revision": TABLE_REVISION, "ocr_version": "3.10.0",
            "ocr_language": "iso:zh", "table_mode": "fast", "versions": _versions(),
        }
        if any(manifest.get(key) != value for key, value in identity.items()):
            raise ValueError("resource identity or installed versions changed")
        if set(manifest["files"]) != set(RESOURCE_FILES):
            raise ValueError("resource file set changed")
        for relative, source_url in RESOURCE_FILES.items():
            resource = (root / relative).resolve()
            metadata = manifest["files"][relative]
            if not resource.is_relative_to(root) or not resource.is_file():
                raise ValueError("missing or out-of-directory resource")
            if not 0 < resource.stat().st_size == metadata["bytes"] <= 2 * 1024**3:
                raise ValueError("resource size changed")
            if metadata["source_url"] != source_url or metadata["sha256"] != _digest(resource):
                raise ValueError("resource checksum or origin changed")
    except (OSError, ValueError, TypeError, AttributeError, KeyError) as exc:
        raise ParseError(
            "parser_not_configured", "PDF 模型资源缺失、版本不符或校验失败，请显式准备资源"
        ) from exc
    return manifest


def prepare_pdf_resources(
    path: Path | str = DEFAULT_RESOURCE_DIR,
    *,
    client: httpx.Client | None = None,
    max_bytes: int = 2 * 1024**3,
) -> dict:
    if type(max_bytes) is not int or not 0 < max_bytes <= 2 * 1024**3:
        raise ParseError("invalid_limit", "PDF 模型下载上限必须是正整数字节数，且不超过 2 GiB")
    root = Path(path).resolve()
    try:
        manifest = validate_pdf_resources(root)
        if sum(item["bytes"] for item in manifest["files"].values()) <= max_bytes:
            return manifest
    except ParseError:
        pass
    versions = _versions()
    context = nullcontext(client) if client is not None else httpx.Client(
        timeout=httpx.Timeout(180, connect=20), follow_redirects=True
    )
    try:
        root.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=root, prefix=".preparing-") as staging, context as downloader:
            staging = Path(staging)
            total, files = 0, {}
            for relative, url in RESOURCE_FILES.items():
                target = staging / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                checksum, size = hashlib.sha256(), 0
                with downloader.stream("GET", url) as response, target.open("wb") as output:
                    response.raise_for_status()
                    for part in response.iter_bytes(chunk_size=1024 * 1024):
                        total += len(part)
                        size += len(part)
                        if total > max_bytes:
                            raise ParseError("parser_not_configured", "PDF 模型下载超过总大小限制")
                        checksum.update(part)
                        output.write(part)
                if not size:
                    raise ParseError("parser_not_configured", "PDF 模型下载结果为空")
                files[relative] = {"source_url": url, "sha256": checksum.hexdigest(), "bytes": size}
            manifest = {
                "profile_version": 1, "layout_revision": LAYOUT_REVISION,
                "table_revision": TABLE_REVISION, "ocr_version": "3.10.0", "ocr_language": "iso:zh",
                "table_mode": "fast", "versions": versions,
                "prepared_at": datetime.now(UTC).isoformat(), "files": files,
            }
            manifest_path = staging / "manifest.json"
            manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
            for relative in [*files, "manifest.json"]:
                destination = root / relative
                destination.parent.mkdir(parents=True, exist_ok=True)
                if not destination.resolve().is_relative_to(root):
                    raise ParseError("parser_not_configured", "PDF 资源目录存在越界链接")
                os.replace(staging / relative, destination)
    except (httpx.HTTPError, OSError) as exc:
        raise ParseError("parser_not_configured", "PDF 模型资源准备失败，请检查网络或目录权限") from exc
    return validate_pdf_resources(root)
