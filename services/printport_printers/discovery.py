"""Printer discovery on one private /24 (read-only probes).

Printport runs in a container, so multicast discovery (mDNS, Bambu SSDP) does not
reach it. Instead a person picks a private /24 (the printer network) and Printport
opens short TCP connections to the well-known printer ports, then identifies
whatever answers with the same read-only requests used by "Add printer":

    7125  Moonraker (Klipper: Creality K-series, Voron, Sovol, Elegoo, …)
    8883  Bambu Lab LAN MQTT (identified by port only; reading needs the access code)
    80    PrusaLink / OctoPrint (``/api/version``)

Limits: one /24 at a time, private ranges only, never Printport's own networks,
bounded concurrency and timeouts, results are suggestions a person confirms.
"""
from __future__ import annotations

import asyncio
import ipaddress
import time

import httpx

from services.printport_printers import adapters

PORTS = (7125, 8883, 80)
BLOCKED = [ipaddress.ip_network(n) for n in ('172.16.0.0/12',)]


def check_subnet(value: str) -> ipaddress.IPv4Network:
    try:
        net = ipaddress.ip_network(str(value).strip(), strict=False)
    except ValueError as exc:
        raise ValueError('Enter a network like 192.168.20.0/24') from exc
    if not isinstance(net, ipaddress.IPv4Network) or net.prefixlen < 24:
        raise ValueError('Scan one /24 network at a time')
    if not net.is_private or net.is_loopback or net.is_link_local or any(net.overlaps(b) for b in BLOCKED):
        raise ValueError('Only private printer networks can be scanned')
    return net


async def _open(host: str, port: int, timeout: float) -> bool:
    try:
        _, writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout)
    except (OSError, asyncio.TimeoutError):
        return False
    writer.close()
    try:
        await writer.wait_closed()
    except Exception:
        pass
    return True


async def _identify(host: str, ports: set[int], client: httpx.AsyncClient) -> list[dict]:
    found = []
    if 7125 in ports:
        try:
            d = await adapters.detect(f'http://{host}:7125', client, variant=False)   # family only: keeps the scan fast
            found.append({'address': f'http://{host}:7125', **d})
        except Exception:
            found.append({'address': f'http://{host}:7125', 'adapter': 'moonraker', 'transport': 'moonraker',
                          'note': 'Port 7125 is open but Moonraker did not answer'})
    if 8883 in ports:
        found.append({'address': f'http://{host}', 'adapter': 'bambu-lan', 'transport': 'mqtt-tls', 'manufacturer': 'Bambu Lab',
                      'needs_credentials': True, 'note': 'Bambu Lab printer in LAN mode (serial number and access code needed)'})
    if 80 in ports and 7125 not in ports:
        try:
            d = await adapters.detect_prusalink(f'http://{host}:80', client)
            found.append({'address': f'http://{host}:80', **d})
        except Exception:
            pass
    return found


async def scan(subnet: str, client: httpx.AsyncClient, timeout: float = 0.6, concurrency: int = 64) -> dict:
    net = check_subnet(subnet)
    started = time.monotonic()
    sem = asyncio.Semaphore(concurrency)
    hosts = [str(h) for h in net.hosts()][:254]

    async def probe(host, port):
        async with sem:
            return host, port, await _open(host, port, timeout)

    results = await asyncio.gather(*(probe(h, p) for h in hosts for p in PORTS))
    open_ports: dict[str, set[int]] = {}
    for host, port, ok in results:
        if ok:
            open_ports.setdefault(host, set()).add(port)
    printers = []
    for host, ports in sorted(open_ports.items(), key=lambda x: ipaddress.ip_address(x[0])):
        if ports & {7125, 8883} or 80 in ports:
            printers += await _identify(host, ports, client)
    return {'subnet': str(net), 'printers': printers, 'hosts_scanned': len(hosts),
            'elapsed_ms': int((time.monotonic() - started) * 1000)}
