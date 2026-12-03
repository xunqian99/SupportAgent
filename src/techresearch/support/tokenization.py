"""Verified local sizing tokenizer; only explicit preparation may use the network."""

import hashlib
import json
import os
import tempfile
from contextlib import nullcontext
from datetime import UTC, datetime
from pathlib import Path

import httpx
from tokenizers import Tokenizer

from .chunking import ChunkingError

MODEL_ID = "Qwen/Qwen3-Embedding-0.6B"
MODEL_REVISION = "97b0c614be4d77ee51c0cef4e5f07c00f9eb65b3"
DEFAULT_RESOURCE_DIR = Path(__file__).resolve().parents[3] / "data/support-agent/models/qwen3-sizing"
RESOURCE_URL = f"https://huggingface.co/{MODEL_ID}/resolve/{MODEL_REVISION}/tokenizer.json"
MAX_RESOURCE_BYTES = 64 * 1024 * 1024


def _load_tokenizer(raw: bytes) -> Tokenizer:
    try:
        tokenizer = Tokenizer.from_str(raw.decode("utf-8"))
    except Exception as exc:
        # The Rust binding raises a generic Exception for malformed tokenizer JSON.
        raise ChunkingError("tokenizer_not_configured", "tokenizer 资源格式无效") from exc
    tokenizer.no_truncation()
    tokenizer.no_padding()
    return tokenizer


def _read_resource(path: Path) -> tuple[dict, Tokenizer]:
    try:
        if (path / "manifest.json").stat().st_size > 1024 * 1024:
            raise ValueError("oversized manifest")
        metadata = json.loads((path / "manifest.json").read_text(encoding="utf-8"))
        if not isinstance(metadata, dict):
            raise ValueError("invalid manifest")
        if metadata.get("model_id") != MODEL_ID or metadata.get("revision") != MODEL_REVISION:
            raise ValueError("resource identity does not match the pinned model")
        if (path / "tokenizer.json").stat().st_size > MAX_RESOURCE_BYTES:
            raise ValueError("oversized tokenizer")
        raw = (path / "tokenizer.json").read_bytes()
        if hashlib.sha256(raw).hexdigest() != metadata.get("sha256"):
            raise ValueError("resource checksum mismatch")
    except (OSError, ValueError, TypeError) as exc:
        raise ChunkingError(
            "tokenizer_not_configured", "本地 tokenizer 缺失或校验失败，请显式准备固定版本资源"
        ) from exc
    return metadata, _load_tokenizer(raw)


class QwenSizingCounter:
    counting_method = "qwen3-sizing-estimate"

    def __init__(self, tokenizer: Tokenizer, checksum: str):
        self._tokenizer = tokenizer
        self.tokenizer_id = f"{MODEL_ID}@{MODEL_REVISION}:sha256:{checksum}"

    @classmethod
    def from_directory(cls, path: Path | str) -> "QwenSizingCounter":
        metadata, tokenizer = _read_resource(Path(path))
        return cls(tokenizer, metadata["sha256"])

    def count(self, text: str) -> int:
        return len(self._tokenizer.encode(text, add_special_tokens=False).ids)


def _publish(path: Path, raw: bytes, metadata: dict) -> None:
    temporary_paths = []
    try:
        path.mkdir(parents=True, exist_ok=True)
        for name, content in [
            ("tokenizer.json", raw),
            ("manifest.json", json.dumps(metadata, ensure_ascii=False, indent=2).encode("utf-8")),
        ]:
            with tempfile.NamedTemporaryFile(dir=path, prefix=f".{name}.", delete=False) as file:
                temporary = Path(file.name)
                temporary_paths.append(temporary)
                file.write(content)
                file.flush()
                os.fsync(file.fileno())
            os.replace(temporary, path / name)
    finally:
        for temporary in temporary_paths:
            temporary.unlink(missing_ok=True)


def prepare_tokenizer(
    path: Path | str = DEFAULT_RESOURCE_DIR,
    *,
    client: httpx.Client | None = None,
    max_bytes: int = MAX_RESOURCE_BYTES,
) -> dict:
    if type(max_bytes) is not int or not 0 < max_bytes <= MAX_RESOURCE_BYTES:
        raise ChunkingError("invalid_resource_limit", "tokenizer 下载上限必须为正整数字节数，且不超过 64 MiB")
    path = Path(path)
    try:
        metadata, _ = _read_resource(path)
        if (path / "tokenizer.json").stat().st_size <= max_bytes:
            return metadata
    except ChunkingError:
        pass
    context = nullcontext(client) if client is not None else httpx.Client(
        timeout=httpx.Timeout(120, connect=20), follow_redirects=True
    )
    try:
        with context as download_client:
            with download_client.stream("GET", RESOURCE_URL) as response:
                response.raise_for_status()
                downloaded = bytearray()
                for part in response.iter_bytes(chunk_size=64 * 1024):
                    if len(downloaded) + len(part) > max_bytes:
                        raise ChunkingError("tokenizer_not_configured", "tokenizer 下载超过大小限制")
                    downloaded.extend(part)
        raw = bytes(downloaded)
        _load_tokenizer(raw)
        metadata = {
            "model_id": MODEL_ID,
            "revision": MODEL_REVISION,
            "sha256": hashlib.sha256(raw).hexdigest(),
            "source_url": RESOURCE_URL,
            "fetched_at": datetime.now(UTC).isoformat(),
            "resource_kind": "sizing-only",
        }
        _publish(path, raw, metadata)
    except (httpx.HTTPError, OSError) as exc:
        raise ChunkingError("tokenizer_not_configured", "tokenizer 资源准备失败，请检查网络或目录权限") from exc
    return metadata
