"""S1-A: structural text parsing, exact saved-text positions and invalid inputs."""

import hashlib

import pytest

from techresearch.support.parsers import ParseError, parse_text


def assert_positions(document):
    previous_end = 0
    for block in document.blocks:
        assert previous_end <= block.start < block.end <= len(document.body)
        assert document.body[block.start : block.end] == block.text
        assert block.page is None and block.bbox is None
        previous_end = block.end
    assert len({block.block_id for block in document.blocks}) == len(document.blocks)
    assert document.content_hash == hashlib.sha256(document.body.encode()).hexdigest()


def test_markdown_keeps_headings_table_and_code_without_reinterpreting_code():
    """TC-S1-02: Markdown is parsed structurally, including a fenced # line."""
    raw = '''# 服务手册
任务服务😀。

## 队列
| 参数 | 作用 |
| --- | --- |
| task_default_queue | 默认队列 |
| broker_url | Redis 地址 |

```python
# 这不是文档标题
def ping():
    return "PONG"
```

- 检查队列
- 检查 worker
'''.encode()
    doc = parse_text(raw, "text/markdown; charset=utf-8")
    assert [b.text for b in doc.blocks if b.kind == "heading"] == ["服务手册", "队列"]
    table = next(b for b in doc.blocks if b.kind == "table")
    assert list(table.table.headers) == ["参数", "作用"]
    assert list(table.table.rows[1]) == ["broker_url", "Redis 地址"]
    assert list(table.heading_path) == ["服务手册", "队列"]
    code = next(b for b in doc.blocks if b.kind == "code")
    assert code.language == "python"
    assert code.text == '# 这不是文档标题\ndef ping():\n    return "PONG"'
    assert [b.text for b in doc.blocks if b.kind == "list_item"] == ["检查队列", "检查 worker"]
    assert_positions(doc)
    assert doc.model_dump() == parse_text(raw, "text/markdown; charset=utf-8").model_dump()


def test_html_ignores_chrome_and_does_not_duplicate_nested_code_or_table_cells():
    """TC-S1-02: content blocks keep DOM reading order and source structure."""
    raw = '''<html><nav>无关导航</nav><script>do_not_run()</script><main>
    <h1>排障</h1><p>连接<strong>失败</strong>😀。</p><h2>配置</h2>
    <table><tr><th>参数</th><th>值</th></tr>
    <tr><td><code>socket_timeout</code></td><td>3</td></tr></table>
    <pre><code class="language-python">def ping():
    return "PONG"</code></pre>
    <ul><li>检查连接<ul><li>检查认证</li></ul></li></ul>
    </main><footer>页脚</footer></html>'''.encode()
    doc = parse_text(raw, "text/html")
    assert [b.kind for b in doc.blocks] == [
        "heading", "paragraph", "heading", "table", "code", "list_item", "list_item"
    ]
    assert all(text not in doc.body for text in ["无关导航", "do_not_run", "页脚"])
    assert doc.body.count("socket_timeout") == 1
    table = next(b for b in doc.blocks if b.kind == "table")
    assert list(table.table.headers) == ["参数", "值"]
    assert list(table.table.rows[0]) == ["socket_timeout", "3"]
    code = next(b for b in doc.blocks if b.kind == "code")
    assert code.text == 'def ping():\n    return "PONG"'
    assert code.language == "python"
    assert [b.text for b in doc.blocks if b.kind == "list_item"] == ["检查连接", "检查认证"]
    assert_positions(doc)


def test_repeated_text_offsets_and_heading_levels_remain_distinct():
    """TC-S1-02: repeated strings and emoji cannot corrupt saved offsets."""
    doc = parse_text("# A\r\n重复😀\r\n## B\r\n重复😀\r\n# C\r\n结束".encode(), "text/markdown")
    repeats = [b for b in doc.blocks if b.text == "重复😀"]
    assert len(repeats) == 2 and repeats[0].start != repeats[1].start
    assert list(repeats[1].heading_path) == ["A", "B"]
    assert list(doc.blocks[-1].heading_path) == ["C"]
    assert_positions(doc)


def test_markdown_nested_inline_content_preserves_readable_words():
    doc = parse_text("# 指南\n设置 **broker_url**，调用 `ping()`；[说明](https://example.org)。".encode(), "text/markdown")
    paragraph = next(b for b in doc.blocks if b.kind == "paragraph")
    assert paragraph.text == "设置 broker_url，调用 ping()；说明。"
    assert_positions(doc)


def test_html_hidden_nodes_and_non_main_sections_are_not_evidence():
    doc = parse_text(b'<aside>outside</aside><main><p>visible</p><p hidden>secret</p><p aria-hidden="true">secret2</p><style>css</style></main>', "text/html")
    assert doc.body == "visible"


def test_plain_text_preserves_code_indentation_and_utf8_bom():
    doc = parse_text(b"\xef\xbb\xbfline\r\n    indented\r\n", "text/plain")
    assert doc.body == "line\n    indented"
    assert_positions(doc)


@pytest.mark.parametrize("raw,kind,code", [
    (b"", "text/markdown", "empty_document"),
    (b"  \r\n\t", "text/plain", "empty_document"),
    (b"<html><script>hidden</script><style>css</style></html>", "text/html", "empty_document"),
    (b"\xff\xfe", "text/markdown", "invalid_encoding"),
    (b"text\x00payload", "text/plain", "invalid_text"),
    (b"%PDF-1.7", "application/pdf", "unsupported_media_type"),
    (b"blob", "application/octet-stream", "unsupported_media_type"),
])
def test_invalid_inputs_fail_with_actionable_codes(raw, kind, code):
    """TC-S1-05: invalid input never produces a success-looking artifact."""
    with pytest.raises(ParseError) as error:
        parse_text(raw, kind)
    assert error.value.code == code


def test_size_guard_runs_before_decoding_and_exact_limit_is_allowed():
    """TC-S1-05: explicit small limit tests the boundary without huge fixtures."""
    assert parse_text(b"abc", "text/plain", max_bytes=3).body == "abc"
    with pytest.raises(ParseError) as error:
        parse_text(b"\xff" * 4, "text/plain", max_bytes=3)
    assert error.value.code == "file_too_large"


def test_html_merged_headers_and_row_spans_preserve_field_relationships():
    """TC-S1-02: merged configuration headers must retain their row/column meaning."""
    doc = parse_text(b'''<table><thead>
    <tr><th rowspan="2">parameter</th><th colspan="2">default</th></tr>
    <tr><th>dev</th><th>prod</th></tr></thead><tbody>
    <tr><td rowspan="2">retry</td><td>1</td><td>2</td></tr>
    <tr><td>3</td><td>4</td></tr></tbody></table>''', "text/html")
    table = doc.blocks[0].table
    assert list(table.headers) == ["parameter", "default / dev", "default / prod"]
    assert [list(row) for row in table.rows] == [["retry", "1", "2"], ["retry", "3", "4"]]
    assert_positions(doc)


def test_html_comments_metadata_and_code_inside_lists_are_handled_as_structure():
    doc = parse_text(b'''<html><head><title>metadata</title></head><body>
    <!-- private comment --><ul><li>run this<pre><code>    ping()
    pong()</code></pre><ul><li>next</li></ul></li></ul></body></html>''', "text/html")
    assert "metadata" not in doc.body and "private comment" not in doc.body
    assert [b.kind for b in doc.blocks] == ["list_item", "code", "list_item"]
    assert doc.blocks[1].text == "    ping()\n    pong()"
    assert_positions(doc)


def test_invalid_html_spans_do_not_trigger_unbounded_expansion():
    with pytest.raises(ParseError) as error:
        parse_text(b'<table><tr><th colspan="100000000">x</th></tr></table>', "text/html")
    assert error.value.code == "invalid_table_structure"
