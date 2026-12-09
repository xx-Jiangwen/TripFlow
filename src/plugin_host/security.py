"""SSRF-safe remote MCP transport.

Every request resolves the configured hostname again, rejects the request if
*any* resolved address is non-public, connects to the validated address, and
keeps the original hostname in the HTTP ``Host`` header and TLS SNI extension.
Redirect locations are validated before the MCP SDK can follow them.
"""

from __future__ import annotations

import asyncio
import ipaddress
import os
import socket
from dataclasses import dataclass
from urllib.parse import urljoin, urlsplit

import httpx2


class RemoteURLRejected(ValueError):
    """A remote MCP URL failed deterministic network-safety validation."""

    code = "ssrf_blocked"


@dataclass(frozen=True)
class ValidatedEndpoint:
    hostname: str
    address: str
    port: int
    scheme: str


def _env() -> str:
    return (os.getenv("TRIPFLOW_ENV") or "").strip().lower()


def _dev_loopback_allowed() -> bool:
    """Explicit test-only opt-in; loopback remains blocked by default in dev."""
    return _env() == "dev" and os.getenv("TRIPFLOW_SSRF_ALLOW_LOOPBACK") == "1"


def _blocked_reason(address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> str | None:
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
        address = address.ipv4_mapped
    if address.is_loopback:
        return "loopback"
    if address.is_private:
        return "private"
    if address.is_link_local:
        return "link-local"
    if address.is_multicast:
        return "multicast"
    if address.is_unspecified:
        return "unspecified"
    if address.is_reserved:
        return "reserved"
    # Python's is_global also covers CGNAT, benchmarking and documentation
    # ranges that are not consistently represented by the predicates above.
    if not address.is_global:
        return "non-public"
    return None


def validate_resolved_addresses(addresses: list[str]) -> str:
    """Return the first IP only when every resolved address is public."""
    if not addresses:
        raise RemoteURLRejected("MCP 域名没有解析到任何地址")
    parsed: list[ipaddress.IPv4Address | ipaddress.IPv6Address] = []
    for raw in addresses:
        try:
            parsed.append(ipaddress.ip_address(raw.split("%", 1)[0]))
        except ValueError as exc:
            raise RemoteURLRejected("MCP 域名解析结果非法") from exc
    allow_loopback = _dev_loopback_allowed()
    if allow_loopback and all(address.is_loopback for address in parsed):
        return str(parsed[0])
    for address in parsed:
        reason = _blocked_reason(address)
        if reason:
            raise RemoteURLRejected(f"MCP 地址被拒绝：{reason} 地址")
    return str(parsed[0])


async def _resolve_addresses(hostname: str, port: int) -> list[str]:
    loop = asyncio.get_running_loop()
    try:
        rows = await loop.getaddrinfo(
            hostname, port, type=socket.SOCK_STREAM, proto=socket.IPPROTO_TCP,
        )
    except OSError as exc:
        raise RemoteURLRejected("MCP 域名无法解析") from exc
    return list(dict.fromkeys(row[4][0] for row in rows))


async def validate_remote_url(url: str) -> ValidatedEndpoint:
    """Validate scheme, syntax and DNS results, returning the pinned endpoint."""
    if not isinstance(url, str) or not url:
        raise RemoteURLRejected("MCP URL 不能为空")
    if any(ch in url for ch in (" ", "\\", "\r", "\n", "#")):
        raise RemoteURLRejected("MCP URL 不得包含空格、反斜杠、换行或片段")
    parsed = urlsplit(url)
    if parsed.scheme not in ("http", "https"):
        raise RemoteURLRejected("MCP URL 只允许 http 或 https")
    if parsed.scheme == "http" and _env() != "dev":
        raise RemoteURLRejected("非开发环境 MCP URL 必须使用 https")
    if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
        raise RemoteURLRejected("MCP URL 不得包含账号或密码")
    if not parsed.hostname:
        raise RemoteURLRejected("MCP URL 缺少主机名")
    try:
        hostname = parsed.hostname.encode("idna").decode("ascii").lower()
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
    except (UnicodeError, ValueError) as exc:
        raise RemoteURLRejected("MCP URL 主机或端口非法") from exc
    if hostname == "localhost" or hostname.endswith(".localhost"):
        if not _dev_loopback_allowed():
            raise RemoteURLRejected("MCP 地址被拒绝：loopback 地址")
    try:
        ipaddress.ip_address(hostname)
    except ValueError:
        addresses = await _resolve_addresses(hostname, port)
    else:
        addresses = [hostname]
    return ValidatedEndpoint(
        hostname=hostname,
        address=validate_resolved_addresses(addresses),
        port=port,
        scheme=parsed.scheme,
    )


def _host_header(endpoint: ValidatedEndpoint, parsed: httpx2.URL) -> str:
    host = f"[{endpoint.hostname}]" if ":" in endpoint.hostname else endpoint.hostname
    default_port = 443 if endpoint.scheme == "https" else 80
    return host if endpoint.port == default_port and parsed.port is None else f"{host}:{endpoint.port}"


class PinnedHTTPTransport(httpx2.AsyncBaseTransport):
    """HTTP transport that cannot be redirected onto a blocked address."""

    def __init__(self, *, inner: httpx2.AsyncBaseTransport | None = None):
        self._inner = inner or httpx2.AsyncHTTPTransport(trust_env=False)

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        effective_url = request.url
        configured_host = request.extensions.get("tripflow_configured_host")
        configured_scheme = request.extensions.get("tripflow_configured_scheme")
        if configured_host:
            effective_url = request.url.copy_with(
                scheme=configured_scheme or request.url.scheme,
                host=str(configured_host),
            )
        endpoint = await validate_remote_url(str(effective_url))

        pinned_url = request.url.copy_with(
            scheme=endpoint.scheme,
            host=endpoint.address,
            port=endpoint.port,
        )
        headers = httpx2.Headers(request.headers)
        headers["host"] = _host_header(endpoint, effective_url)
        extensions = {
            **request.extensions,
            "sni_hostname": endpoint.hostname,
            "tripflow_configured_host": endpoint.hostname,
            "tripflow_configured_scheme": endpoint.scheme,
        }
        pinned = httpx2.Request(
            request.method,
            pinned_url,
            headers=headers,
            stream=request.stream,
            extensions=extensions,
        )
        response = await self._inner.handle_async_request(pinned)
        response.request = request
        location = response.headers.get("location")
        if response.is_redirect and location:
            redirect_url = urljoin(str(effective_url), location)
            # Resolve and validate now. The MCP SDK independently allows only
            # same-origin redirects and applies its configured redirect cap.
            await validate_remote_url(redirect_url)
        return response

    async def aclose(self) -> None:
        await self._inner.aclose()


def secure_http_client(*, headers: dict[str, str] | None = None,
                       max_redirects: int = 5) -> httpx2.AsyncClient:
    return httpx2.AsyncClient(
        headers=headers or None,
        timeout=httpx2.Timeout(30.0, read=300.0),
        transport=PinnedHTTPTransport(),
        trust_env=False,
        follow_redirects=False,
        max_redirects=max_redirects,
    )
