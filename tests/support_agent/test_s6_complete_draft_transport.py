"""Actual local HTTP cuts and SDK parsing, with explicit supplier fixtures."""

import asyncio
import importlib
import json
from pathlib import Path

import pytest

from techresearch.config import Settings
from techresearch.providers import Bailian, ProviderError


def frame(content="", finish=None):
    return ("data: " + json.dumps({"id": "fixture", "object": "chat.completion.chunk", "created": 1,
        "model": "qwen-plus", "choices": [{"index": 0, "delta": {"content": content}, "finish_reason": finish}]},
        ensure_ascii=False) + "\n\n").encode()


@pytest.mark.parametrize("terminal", ["stop", "length", "has_content", "done_only"])
async def test_socket_cut_preserves_text_and_rejects_false_complete_content_claim(monkeypatch, terminal):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "live"))
    module = importlib.import_module("support_provider_terminal_cut")
    requests = []
    answer = "完整句子。引用与状态仍须分别核对。"

    async def supplier(reader, writer):
        header = await reader.readuntil(b"\r\n\r\n")
        count = next(int(line.split(b":", 1)[1]) for line in header.split(b"\r\n") if line.lower().startswith(b"content-length:"))
        requests.append(json.loads(await reader.readexactly(count)))
        data = frame(answer)
        if terminal != "done_only":
            data += frame("未转发的正文" if terminal == "has_content" else "", "length" if terminal == "length" else "stop")
        data += b"data: [DONE]\n\n"
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nContent-Length: " + str(len(data)).encode() + b"\r\nConnection: close\r\n\r\n" + data)
        await writer.drain()
        writer.close()
        await writer.wait_closed()

    server = await asyncio.start_server(supplier, "127.0.0.1", 0)
    base = "http://127.0.0.1:" + str(server.sockets[0].getsockname()[1]) + "/v1"
    try:
        async with module.TerminalCutProxy(base, model="qwen-plus", api_key="explicit-fixture-key") as proxy:
            config = Settings(_env_file=None, dashscope_api_key="explicit-fixture-key", chat_model="qwen-plus", model_base_url=base)
            async with module.TerminalCutClient(proxy_base=proxy.base_url, upstream_base=base) as client:
                provider, pieces = Bailian(config, client=client), []
                with pytest.raises(ProviderError):
                    async with asyncio.timeout(5):
                        async for piece in provider.stream_text("fixture public instruction", "fixture question"):
                            pieces.append(piece)
                            proxy.acknowledge(sum(map(len, pieces)))
                await asyncio.wait_for(proxy.done.wait(), timeout=2)
            assert "".join(pieces) == answer == proxy.record["forwarded_content"]
            assert provider.calls[-1]["status"] == "failed" and len(requests) == 1
            assert proxy.record["stop_forwarded"] is False
            if terminal == "stop":
                assert proxy.record["tcp_aborted"] is True and proxy.record["stop_observed"] is True
                assert proxy.record["terminal_frame_has_content"] is False and "error_type" not in proxy.record
            else:
                assert proxy.record["tcp_aborted"] is False and proxy.record["error_type"] == "ValueError"
    finally:
        server.close()
        await server.wait_closed()
