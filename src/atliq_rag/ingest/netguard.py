"""Outbound request policy for crawl sources.

A crawl source makes the service fetch URLs on behalf of an editor, so it must not become a way to read the
service's own network. Unless the operator lists a host in ``CRAWL_ALLOW_HOSTS``, a crawl refuses loopback,
private, link-local, multicast and reserved addresses (cloud metadata endpoints included), every name that
resolves to one, and credentials embedded in the URL. The policy is applied to every request the crawler makes,
redirects included, and a redirect to another origin is refused while ``same_origin`` is on.
"""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import socket
from collections.abc import Iterable
from urllib.parse import urlsplit

import httpx
from atliq.errors import ConnectorError

__all__ = ["HostPolicy", "guarded_client", "parse_allow_list", "require_public"]

log = logging.getLogger("atliq_rag.netguard")

_BLOCKED_NAMES = ("localhost", "metadata", "metadata.google.internal")
_BLOCKED_SUFFIXES = (".localhost", ".internal", ".local", ".localdomain")
IPNetwork = ipaddress.IPv4Network | ipaddress.IPv6Network


def parse_allow_list(raw: str | Iterable[str]) -> tuple[str, ...]:
    """``CRAWL_ALLOW_HOSTS``: comma-separated host names, IP addresses or CIDR ranges."""
    parts = raw.split(",") if isinstance(raw, str) else raw
    return tuple(p.strip().lower() for p in parts if p and p.strip())


def _literal(host: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    try:
        return ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        return None


class HostPolicy:
    """Decides which hosts a crawl may contact."""

    def __init__(self, allow: Iterable[str] = ()) -> None:
        self._names: set[str] = set()
        self._networks: list[IPNetwork] = []
        for entry in parse_allow_list(allow):
            try:
                self._networks.append(ipaddress.ip_network(entry, strict=False))
            except ValueError:
                self._names.add(entry)

    def _allowed(self, host: str, address: ipaddress.IPv4Address | ipaddress.IPv6Address | None) -> bool:
        if host in self._names:
            return True
        return address is not None and any(address in net for net in self._networks)

    def _address_ok(self, address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
        if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
            address = address.ipv4_mapped
        return address.is_global or any(address in net for net in self._networks)

    def check_syntax(self, url: str) -> str | None:
        """The reason ``url`` cannot be a crawl target, judged without the network; ``None`` when it may be."""
        parts = urlsplit(url)
        if parts.username is not None or parts.password is not None:
            return "the URL must not contain credentials (user:password@host)"
        host = (parts.hostname or "").lower()
        if not host:
            return "the URL has no host"
        address = _literal(host)
        if self._allowed(host, address):
            return None
        if address is not None:
            return None if self._address_ok(address) else f"{host} is not a public address"
        if host in _BLOCKED_NAMES or host.endswith(_BLOCKED_SUFFIXES):
            return f"{host} is an internal host name"
        return None

    async def check_url(self, url: str) -> str | None:
        """Like :meth:`check_syntax`, and every address the host name resolves to must be public as well."""
        problem = self.check_syntax(url)
        if problem is not None:
            return problem
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
        if self._allowed(host, _literal(host)) or _literal(host) is not None:
            return None
        loop = asyncio.get_running_loop()
        try:
            infos = await loop.getaddrinfo(host, parts.port or 443, type=socket.SOCK_STREAM)
        except OSError:
            return None  # the request itself will fail
        for info in infos:
            address = ipaddress.ip_address(str(info[4][0]).split("%")[0])
            if not self._address_ok(address):
                return f"{host} resolves to a non-public address"
        return None


class _GuardedTransport(httpx.AsyncBaseTransport):
    """Answers 403 instead of contacting a host the policy refuses, so the crawler skips that page."""

    def __init__(
        self, inner: httpx.AsyncBaseTransport, policy: HostPolicy, root: str, same_origin: bool
    ) -> None:
        self._inner = inner
        self._policy = policy
        self._origin = urlsplit(root).netloc.lower()
        self._same_origin = same_origin

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        problem = None
        if self._same_origin and request.url.netloc.decode().lower() != self._origin:
            problem = "a redirect or link leaves the origin of the source"
        else:
            problem = await self._policy.check_url(url)
        if problem is not None:
            log.warning("crawl request refused", extra={"host": request.url.host, "reason": problem})
            return httpx.Response(403, request=request, content=b"blocked by the crawl policy")
        return await self._inner.handle_async_request(request)

    async def aclose(self) -> None:
        await self._inner.aclose()


def guarded_client(
    policy: HostPolicy, root: str, *, same_origin: bool, timeout_s: float = 15.0
) -> httpx.AsyncClient:
    """An HTTP client for a crawl whose every request, redirects included, goes through ``policy``."""
    transport = _GuardedTransport(httpx.AsyncHTTPTransport(), policy, root, same_origin)
    return httpx.AsyncClient(transport=transport, follow_redirects=True, timeout=timeout_s)


async def require_public(policy: HostPolicy, url: str) -> None:
    """Raise :class:`ConnectorError` when ``url`` is not an allowed crawl target (checked again at every sync)."""
    problem = await policy.check_url(url)
    if problem is not None:
        raise ConnectorError(f"crawl source refused: {problem}")
