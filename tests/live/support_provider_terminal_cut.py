"""Loopback proxy that truncates an actual SSE response before its stop frame.

Provider bytes are read while the supplier response remains open. The proxy
forwards complete nonterminal SSE frames, then aborts its HTTP connection without
the final chunk. It never raises an error in a completed provider generator.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from datetime import UTC, datetime

import httpx


class TerminalCutProxy:
    def __init__(self, upstream_base, *, model, api_key):
        self.upstream_base, self.model, self.api_key = upstream_base, model, api_key
        self.record = {"upstream_requests": 0, "stop_observed": False, "stop_forwarded": False,
                       "tcp_aborted": False, "forwarded_content": "", "frames": []}
        self.done = asyncio.Event()
        self.content_ack = asyncio.Event()
        self.acknowledged_characters = 0

    async def __aenter__(self):
        self.loop = asyncio.get_running_loop()
        self.server = await asyncio.start_server(self.handle, "127.0.0.1", 0)
        self.base_url = "http://127.0.0.1:" + str(self.server.sockets[0].getsockname()[1]) + "/v1"
        return self

    async def __aexit__(self, *_):
        self.server.close()
        await self.server.wait_closed()

    def acknowledge(self, characters):
        """Coordinate the cut after the consumer has received the final delta."""
        def commit():
            self.acknowledged_characters = max(self.acknowledged_characters, characters)
            self.content_ack.set()
        self.loop.call_soon_threadsafe(commit)

    async def handle(self, reader, writer):
        try:
            async with asyncio.timeout(120):
                header = await reader.readuntil(b"\r\n\r\n")
                lines = header.decode("ascii").split("\r\n")
                if lines[0] != "POST /v1/chat/completions HTTP/1.1":
                    raise ValueError("only_chat_stream_path_allowed")
                headers = dict(line.split(": ", 1) for line in lines[1:] if line)
                headers = {k.lower(): v for k, v in headers.items()}
                length = int(headers["content-length"])
                if not 0 < length <= 200000 or self.record["upstream_requests"]:
                    raise ValueError("one_bounded_actual_stream_required")
                payload = await reader.readexactly(length)
                value = json.loads(payload)
                if value.get("stream") is not True or value.get("model") != self.model or value.get("enable_thinking") is not False:
                    raise ValueError("declared_non_thinking_stream_required")
                self.record["upstream_requests"] += 1
                self.record["request_sha256"] = hashlib.sha256(payload).hexdigest()
                async with httpx.AsyncClient(timeout=45, follow_redirects=False) as client:
                    async with client.stream("POST", self.upstream_base + "/chat/completions", content=payload,
                            headers={"Authorization": "Bearer " + self.api_key, "Content-Type": "application/json"}) as response:
                        self.record["upstream_http_status"] = response.status_code
                        if response.status_code != 200:
                            raise ValueError("upstream_stream_not_successful")
                        writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nTransfer-Encoding: chunked\r\nConnection: close\r\n\r\n")
                        await writer.drain()
                        frame = []
                        async for line in response.aiter_lines():
                            if line:
                                frame.append(line)
                                continue
                            if not frame:
                                continue
                            raw = ("\n".join(frame) + "\n\n").encode("utf-8")
                            data = "\n".join(v[6:] for v in frame if v.startswith("data: "))
                            frame = []
                            if not data or data == "[DONE]":
                                raise ValueError("supplier_stop_frame_required_before_done")
                            event = json.loads(data)
                            choices = event.get("choices", [])
                            text = "".join(c.get("delta", {}).get("content", "") or "" for c in choices)
                            finish = next((c.get("finish_reason") for c in choices if c.get("finish_reason") is not None), None)
                            if finish is not None:
                                self.record.update(stop_observed=finish == "stop", upstream_finish_reason=finish,
                                    terminal_frame_has_content=bool(text), withheld_terminal_sha256=hashlib.sha256(raw).hexdigest())
                                if finish != "stop" or text:
                                    raise ValueError("empty_normal_stop_frame_required_for_full_content_claim")
                                async with asyncio.timeout(5):
                                    while self.acknowledged_characters < len(self.record["forwarded_content"]):
                                        self.content_ack.clear()
                                        await self.content_ack.wait()
                                self.record["consumer_acknowledged_characters"] = self.acknowledged_characters
                                self.record["tcp_aborted"] = True
                                self.record["cut_at"] = datetime.now(UTC).isoformat()
                                writer.transport.abort()
                                return
                            # Private reasoning is neither expected nor archived.
                            if any(c.get("delta", {}).get("reasoning_content") for c in choices):
                                raise ValueError("unexpected_reasoning_content")
                            writer.write(f"{len(raw):x}\r\n".encode() + raw + b"\r\n")
                            await writer.drain()
                            self.record["forwarded_content"] += text
                            self.record["frames"].append({"sha256": hashlib.sha256(raw).hexdigest(),
                                "content_characters": len(text), "forwarded_at": datetime.now(UTC).isoformat()})
                        raise ValueError("supplier_stream_ended_without_observed_stop")
        except Exception as exc:
            self.record["error_type"] = type(exc).__name__
            self.record["failure_code"] = str(exc) if isinstance(exc, ValueError) else None
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except ConnectionError:
                pass
            finally:
                self.done.set()


class TerminalCutClient(httpx.AsyncClient):
    def __init__(self, *args, proxy_base, upstream_base, **kwargs):
        super().__init__(*args, **kwargs)
        self.proxy_base, self.upstream_base = proxy_base, upstream_base

    async def send(self, request, **kwargs):
        if str(request.url) != self.upstream_base + "/chat/completions":
            raise ValueError("only_actual_compose_can_use_cut_client")
        headers = {k: v for k, v in request.headers.items() if k.lower() != "host"}
        routed = httpx.Request(request.method, self.proxy_base + "/chat/completions", headers=headers,
                               content=request.content, extensions=request.extensions)
        return await super().send(routed, **kwargs)
