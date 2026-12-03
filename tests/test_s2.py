from pathlib import Path

import pytest

from techresearch.retrieval import Library, rrf


class VectorFixture:
    async def embed(self, texts):
        return [[1.0, 0.0] + [0.0] * 1022 for _ in texts]

    async def rerank(self, query, documents):
        return [(i, 1.0 / (i + 1)) for i in range(len(documents))]


def test_rrf_combines_ranks_without_mixing_raw_scores():
    result = rrf([["a", "b"], ["b", "c"]])
    assert result[0][0] == "b"
    assert result[0][1] == pytest.approx(1 / 62 + 1 / 61)


@pytest.mark.asyncio
async def test_versions_dedup_chinese_filters_and_saved_snapshot(session_factory, users, tmp_path):
    library = Library(session_factory, Path(tmp_path))
    a, b = users
    original = "# 过滤\nPostgreSQL 支持中文检索，分词与混合召回需要验证。"
    first = await library.ingest(
        a, "local:pg", "PG", original.encode(), "text/markdown", VectorFixture()
    )
    same = await library.ingest(
        a, "local:pg", "PG", original.encode(), "text/markdown", VectorFixture()
    )
    assert same["version_id"] == first["version_id"]
    second = await library.ingest(
        a,
        "local:pg",
        "PG",
        "# 更新\n新版本保留向量索引。".encode(),
        "text/markdown",
        VectorFixture(),
    )
    assert second["version_id"] != first["version_id"]
    assert await library.search(a, "中文检索", None, mode="keyword") == []
    historical = await library.search(
        a, "中文检索", None, mode="keyword", versions=[first["version_id"]]
    )
    assert historical and historical[0]["version_id"] == first["version_id"]
    assert (
        await library.search(b, "中文检索", None, mode="keyword", versions=[first["version_id"]])
        == []
    )
    saved = library.evidence(a, historical[0]["chunk_id"])
    assert saved["body"][saved["start"] : saved["end"]] == saved["text"]
    with pytest.raises(LookupError):
        library.evidence(b, historical[0]["chunk_id"])
    assert Path(saved["raw_path"]).read_bytes() == original.encode()
    hybrid = await library.search(a, "向量", VectorFixture(), mode="hybrid")
    assert hybrid[0]["version_id"] == second["version_id"]
    library.delete(a, first["source_id"])
    assert (
        await library.search(a, "中文检索", None, mode="keyword", versions=[first["version_id"]])
        == []
    )
    assert library.evidence(a, historical[0]["chunk_id"])["version_id"] == first["version_id"]


@pytest.mark.asyncio
async def test_text_import_explicitly_marks_missing_embeddings(session_factory, users, tmp_path):
    library = Library(session_factory, tmp_path)
    version = await library.ingest(
        users[0], "local:text", "资料", "真实文本没有向量。".encode(), "text/plain"
    )
    assert version["status"] == "text_ready"
    assert await library.search(users[0], "向量", None, mode="keyword")
    with pytest.raises(ValueError, match="模型"):
        await library.search(users[0], "向量", None, mode="vector")
    indexed = await library.ingest(
        users[0], "local:text", "资料", "真实文本没有向量。".encode(), "text/plain", VectorFixture()
    )
    assert indexed["version_id"] == version["version_id"]
    assert indexed["status"] == "ready"
    assert await library.search(users[0], "向量", VectorFixture(), mode="vector")


@pytest.mark.asyncio
async def test_parent_context_is_bounded_to_same_section_and_saved_version(
    session_factory, users, tmp_path
):
    library = Library(session_factory, tmp_path)
    body = (
        "# 长章节\n"
        + "数据检索验证。" * 450
        + "\n独特过滤目标。\n"
        + "更多背景。" * 80
        + "\n# 另一章节\n不能带入其他章节。"
    )
    await library.ingest(users[0], "local:parent", "父块", body.encode(), "text/markdown")
    hits = await library.search(users[0], "独特过滤目标", None, mode="keyword")
    assert hits
    hit = hits[0]
    parent = hit["parent_context"]
    saved = library.evidence(users[0], hit["chunk_id"])
    assert parent["text"] == saved["body"][parent["start"] : parent["end"]]
    assert parent["start"] <= hit["start"] < hit["end"] <= parent["end"]
    assert "不能带入其他章节" not in parent["text"]
    assert len(parent["text"]) > len(hit["text"])
    from techresearch.parsing import TOKEN_PATTERN

    assert len(list(TOKEN_PATTERN.finditer(parent["text"]))) <= 2000
