import asyncio
import base64
import json
import os

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from .acquisition import AcquisitionError
from .config import Settings


def file_document(result: dict) -> bytes:
    pieces = []
    for block in result.get("content", []):
        if block.get("type") == "resource" and "text" in block.get("resource", {}):
            pieces.append(block["resource"]["text"])
        elif block.get("type") == "text":
            value = block.get("text", "")
            try:
                payload = json.loads(value)
            except ValueError:
                pieces.append(value)
                continue
            if isinstance(payload, dict) and payload.get("encoding") == "base64":
                pieces.append(base64.b64decode(payload["content"]).decode("utf-8"))
            elif isinstance(payload, dict) and isinstance(payload.get("content"), str):
                pieces.append(payload["content"])
            else:
                pieces.append(json.dumps(payload, ensure_ascii=False, indent=2))
    if not pieces:
        raise AcquisitionError("GitHub MCP 未返回可读取文件")
    return "\n\n".join(pieces).encode()


class GitHubMCP:
    TOOLS = {"get_file_contents", "search_repositories", "list_releases"}

    def __init__(self, config: Settings):
        self.config = config

    async def call(self, tool: str, arguments: dict) -> dict:
        if tool not in self.TOOLS:
            raise ValueError("只允许官方 GitHub MCP 只读工具")
        if not self.config.github_personal_access_token:
            raise AcquisitionError("缺少 GITHUB_PERSONAL_ACCESS_TOKEN")
        env = {
            key: value
            for key, value in os.environ.items()
            if key in {"PATH", "SystemRoot", "TEMP", "TMP"}
        }
        env.update(
            {
                "GITHUB_PERSONAL_ACCESS_TOKEN": self.config.github_personal_access_token,
                "GITHUB_READ_ONLY": "1",
            }
        )
        params = StdioServerParameters(
            command=self.config.github_mcp_command,
            args=["stdio", "--read-only", "--tools", ",".join(sorted(self.TOOLS))],
            env=env,
        )
        for attempt in range(2):
            try:
                async with asyncio.timeout(30):
                    async with stdio_client(params) as (read, write):
                        async with ClientSession(read, write) as session:
                            await session.initialize()
                            result = await session.call_tool(tool, arguments)
                            if result.isError:
                                raise AcquisitionError("GitHub MCP 工具返回错误")
                            return result.model_dump(mode="json")
            except Exception as exc:
                if attempt:
                    raise AcquisitionError(
                        f"GitHub MCP 断连或不可用: {type(exc).__name__}"
                    ) from exc
        raise AssertionError("unreachable")
