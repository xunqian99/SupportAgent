"""TC-S1-04: sizing resources are pinned, verified, offline and never truncate."""

import hashlib
import json

import httpx
import pytest
from tokenizers import Tokenizer
from tokenizers.models import WordLevel
from tokenizers.pre_tokenizers import Whitespace

from techresearch.support import tokenization
from techresearch.support.chunking import ChunkingError, split_document
from techresearch.support.parsers import parse_text


def small_tokenizer_bytes():
    tokenizer = Tokenizer(WordLevel({"[UNK]": 0, "ping": 1, "timeout": 2}, unk_token="[UNK]"))
    tokenizer.pre_tokenizer = Whitespace()
    tokenizer.enable_truncation(max_length=1)
    tokenizer.enable_padding(length=8)
    return tokenizer.to_str().encode()


def write_resource(path, raw=None):
    path.mkdir(parents=True, exist_ok=True)
    raw = raw or small_tokenizer_bytes()
    (path / "tokenizer.json").write_bytes(raw)
    metadata = {
        "model_id": tokenization.MODEL_ID,
        "revision": tokenization.MODEL_REVISION,
        "sha256": hashlib.sha256(raw).hexdigest(),
    }
    (path / "manifest.json").write_text(json.dumps(metadata), encoding="utf-8")
    return metadata


def test_loading_sizing_tokenizer_disables_truncation_and_padding(tmp_path):
    write_resource(tmp_path)
    counter = tokenization.QwenSizingCounter.from_directory(tmp_path)
    assert counter.count("ping timeout ping") == 3
    assert counter.count("") == 0
    assert tokenization.MODEL_REVISION in counter.tokenizer_id
    assert counter.counting_method == "qwen3-sizing-estimate"


@pytest.mark.parametrize("broken", ["missing", "checksum", "revision", "invalid_json"])
def test_missing_or_corrupt_resource_fails_without_network(tmp_path, broken):
    if broken != "missing":
        metadata = write_resource(tmp_path)
        if broken == "checksum":
            (tmp_path / "tokenizer.json").write_bytes(b"corrupted")
        elif broken == "revision":
            metadata["revision"] = "mutable-main"
            (tmp_path / "manifest.json").write_text(json.dumps(metadata), encoding="utf-8")
        else:
            write_resource(tmp_path, raw=b'{"not_a_tokenizer":true}')
    with pytest.raises(ChunkingError) as error:
        tokenization.QwenSizingCounter.from_directory(tmp_path)
    assert error.value.code == "tokenizer_not_configured"


def test_default_chunker_uses_verified_local_resource(tmp_path, monkeypatch):
    write_resource(tmp_path)
    monkeypatch.setattr(tokenization, "DEFAULT_RESOURCE_DIR", tmp_path)
    doc = parse_text(b"ping timeout ping", "text/plain")
    chunks = split_document(doc, size=8, overlap=0)
    assert chunks[0].token_count == 3
    assert chunks[0].counting_method == "qwen3-sizing-estimate"


def test_preparation_uses_fixed_revision_and_reuses_valid_resource(tmp_path):
    calls = []
    raw = small_tokenizer_bytes()

    def respond(request):
        calls.append(str(request.url))
        assert tokenization.MODEL_REVISION in str(request.url)
        return httpx.Response(200, content=raw)

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        first = tokenization.prepare_tokenizer(tmp_path, client=client)
        second = tokenization.prepare_tokenizer(tmp_path, client=client)
    assert len(calls) == 1
    assert first["sha256"] == hashlib.sha256(raw).hexdigest() == second["sha256"]
    assert tokenization.QwenSizingCounter.from_directory(tmp_path).count("ping timeout") == 2


def test_preparation_failure_does_not_publish_invalid_or_oversized_resource(tmp_path):
    for body in [b"not json", small_tokenizer_bytes() * 10]:
        with httpx.Client(transport=httpx.MockTransport(lambda _, body=body: httpx.Response(200, content=body))) as client:
            with pytest.raises(ChunkingError):
                tokenization.prepare_tokenizer(tmp_path, client=client, max_bytes=1024)
        assert not (tmp_path / "manifest.json").exists()
