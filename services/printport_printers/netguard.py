"""Printer address guard enforced at connection time.

Printers are LAN devices. Printport never connects to loopback, link-local (cloud metadata), multicast,
unspecified or container-network (172.16.0.0/12) addresses on a printer's behalf. Checking a host name once
when it is saved is not enough: the name can resolve differently later (DNS rebinding). Every connection
therefore resolves the name, rejects it if any address is blocked, and connects to the address that was
checked, keeping the host name for the HTTP Host header and TLS server name.
"""
from __future__ import annotations

import asyncio
import ipaddress
import socket

import httpx

CONTAINER_NETWORK = ipaddress.ip_network('172.16.0.0/12')


class BlockedAddress(httpx.ConnectError):
    """The printer address resolves to an address Printport never connects to."""


def blocked(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(ip, ipaddress.IPv6Address):
        inner = ip.ipv4_mapped or ip.sixtofour
        if inner is not None:
            return blocked(inner)
    return bool(ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_unspecified or ip.is_reserved
                or (ip.version == 4 and ip in CONTAINER_NETWORK))


async def resolve(host: str, port: int) -> str:
    """One checked address for `host` (every address it resolves to must be allowed)."""
    host = host.strip('[]')
    try:
        return _checked([ipaddress.ip_address(host)])
    except ValueError:
        pass
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(host, port, proto=socket.IPPROTO_TCP)
    except OSError as exc:
        raise BlockedAddress('The printer address does not resolve') from exc
    return _checked([ipaddress.ip_address(i[4][0].split('%')[0]) for i in infos])


def _checked(ips) -> str:
    if not ips or any(blocked(ip) for ip in ips):
        raise BlockedAddress('That address is not allowed for a printer')
    return str(ips[0])


async def open_connection(host: str, port: int, **kw):
    """asyncio.open_connection to the checked address of `host`."""
    ip = await resolve(host, port)
    if kw.get('ssl') is not None and 'server_hostname' not in kw:
        kw['server_hostname'] = host.strip('[]')
    return await asyncio.open_connection(ip, port, **kw)


class GuardedTransport(httpx.AsyncBaseTransport):
    """httpx transport for printer requests: connects only to checked addresses.

    Requests are sent to the checked IP, so the connection pool would see only ``scheme://ip:port``. For HTTPS that
    would let a request for hostname B reuse a TLS connection whose certificate was checked for hostname A when both
    resolve to the same address. HTTPS therefore gets one pool per logical origin (host name and port); plain HTTP
    sends the host name in every request and shares one pool."""

    def __init__(self, inner: httpx.AsyncBaseTransport | None = None, factory=None):
        self._factory = factory or (lambda: inner or httpx.AsyncHTTPTransport())
        self.inner = inner or self._factory()
        self._tls: dict[tuple[str, int], httpx.AsyncBaseTransport] = {}

    def _transport(self, scheme: str, host: str, port: int) -> httpx.AsyncBaseTransport:
        if scheme != 'https':
            return self.inner
        key = (host.lower(), port)
        if key not in self._tls:         # one per configured printer host name: bounded by the printer list
            self._tls[key] = self._factory()
        return self._tls[key]

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        host = request.url.host
        port = request.url.port or (443 if request.url.scheme == 'https' else 80)
        transport = self._transport(request.url.scheme, host, port)
        ip = await resolve(host, port)
        if ip != host:
            request.url = request.url.copy_with(host=ip)
            request.headers.setdefault('Host', _netloc(host, request.url.port))
            if request.url.scheme == 'https':
                request.extensions = {**request.extensions, 'sni_hostname': host}
        return await transport.handle_async_request(request)

    async def aclose(self) -> None:
        for t in {id(t): t for t in [self.inner, *self._tls.values()]}.values():
            await t.aclose()


def _netloc(host: str, port: int | None) -> str:
    h = f'[{host}]' if ':' in host else host
    return f'{h}:{port}' if port else h
