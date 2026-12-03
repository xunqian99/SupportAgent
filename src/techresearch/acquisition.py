import ipaddress
import socket
from urllib.parse import urlsplit, urlunsplit

import httpx

from .config import Settings


class AcquisitionError(RuntimeError):
    pass


async def resolve_host(host: str) -> list[str]:
    import asyncio

    records = await asyncio.get_running_loop().getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    return list({row[4][0] for row in records})


async def validate_public_url(url: str, domains: list[str], resolver=resolve_host) -> str:
    parts = urlsplit(url)
    host = (parts.hostname or "").lower().rstrip(".")
    if (
        parts.scheme not in {"http", "https"}
        or parts.username
        or parts.password
        or parts.port not in {None, 80, 443}
    ):
        raise AcquisitionError("只支持无凭据的公开 HTTP(S) 地址")
    if not any(host == d or host.endswith("." + d) for d in domains):
        raise AcquisitionError("来源域名不在官方资料白名单中")
    addresses = await resolver(host)
    if not addresses or any(not ipaddress.ip_address(address).is_global for address in addresses):
        raise AcquisitionError("来源解析到非公开网络地址")
    return addresses[0]


class WebTools:
    def __init__(self, config: Settings):
        self.config = config

    async def resolve(self, host):
        if not self.config.fetch_dns_doh:
            return await resolve_host(host)
        # Administrator-selected resolver, never a URL supplied by a research task.
        async with httpx.AsyncClient(timeout=10) as client:
            result = await client.get(
                self.config.fetch_dns_doh,
                params={"name": host, "type": "A"},
                headers={"Accept": "application/dns-json"},
            )
            result.raise_for_status()
            return [row["data"] for row in result.json().get("Answer", []) if row["type"] == 1]

    async def fetch(self, url: str) -> tuple[bytes, str]:
        ip = await validate_public_url(url, self.config.allowed_domains, self.resolve)
        parts = urlsplit(url)
        host = parts.hostname
        netloc = f"[{ip}]" if ":" in ip else ip
        if parts.port:
            netloc += f":{parts.port}"
        # Pin the validated IP to avoid a second DNS lookup/rebinding.
        pinned = urlunsplit((parts.scheme, netloc, parts.path, parts.query, ""))
        async with httpx.AsyncClient(timeout=25, follow_redirects=False, trust_env=False) as client:
            try:
                async with client.stream(
                    "GET",
                    pinned,
                    headers={"Host": parts.netloc, "User-Agent": "TechResearch/0.1"},
                    extensions={"sni_hostname": host},
                ) as response:
                    if response.status_code != 200:
                        raise AcquisitionError(
                            f"资料获取失败 HTTP {response.status_code}，重定向需使用最终官方地址"
                        )
                    raw = bytearray()
                    async for part in response.aiter_bytes():
                        raw.extend(part)
                        if len(raw) > 10 * 1024 * 1024:
                            raise AcquisitionError("资料超过10MB")
                    return bytes(raw), response.headers.get("content-type", "text/plain")
            except httpx.HTTPError as exc:
                raise AcquisitionError(f"资料连接失败: {type(exc).__name__}") from exc

    async def search(self, query: str) -> list[dict]:
        if not self.config.tavily_api_key:
            raise AcquisitionError("缺少 TAVILY_API_KEY")
        async with httpx.AsyncClient(timeout=30) as client:
            response = await client.post(
                "https://api.tavily.com/search",
                headers={"Authorization": f"Bearer {self.config.tavily_api_key}"},
                json={
                    "query": query,
                    "max_results": 4,
                    "include_domains": self.config.allowed_domains,
                    "search_depth": "advanced",
                    "include_raw_content": False,
                },
            )
            if response.is_error:
                raise AcquisitionError(f"Tavily HTTP {response.status_code}")
            return response.json().get("results", [])
