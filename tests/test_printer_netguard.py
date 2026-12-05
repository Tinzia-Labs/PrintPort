"""Printer connections go only to checked addresses, at connection time (DNS rebinding, IPv4-mapped IPv6)."""
import asyncio
import ipaddress
import socket
import unittest
from unittest.mock import AsyncMock, patch

import httpx

from services.printport_printers import adapters, netguard


def answers(*ips):
    async def getaddrinfo(host, port, **kw):
        return [(socket.AF_INET6 if ':' in ip else socket.AF_INET, socket.SOCK_STREAM, 6, '', (ip, port)) for ip in ips]
    return getaddrinfo


class Capture(httpx.AsyncBaseTransport):
    def __init__(self):
        self.seen = []

    async def handle_async_request(self, request):
        self.seen.append(request)
        return httpx.Response(200, json={'result': {}})


class NetGuardTests(unittest.TestCase):
    def test_blocked_addresses(self):
        for ip in ('127.0.0.1', '169.254.169.254', '172.17.0.1', '0.0.0.0', '::1', 'fe80::1', '::ffff:172.16.0.1',
                   '::ffff:127.0.0.1', '::ffff:169.254.169.254', '2002:7f00:1::1', '224.0.0.1', '240.0.0.1'):
            self.assertTrue(netguard.blocked(ipaddress.ip_address(ip)), ip)
        for ip in ('192.168.10.50', '10.0.0.7', 'fd00::7', '::ffff:192.168.10.50'):
            self.assertFalse(netguard.blocked(ipaddress.ip_address(ip)), ip)

    def test_saving_rejects_ipv4_mapped_container_address(self):
        with self.assertRaises(ValueError):
            adapters.check_address('http://[::ffff:172.16.0.1]:7125')

    def test_rebinding_is_refused_at_connection_time(self):
        inner = Capture()

        async def run():
            loop = asyncio.get_running_loop()
            async with httpx.AsyncClient(transport=netguard.GuardedTransport(inner)) as c:
                with patch.object(loop, 'getaddrinfo', answers('192.168.10.50')):
                    r = await c.get('http://printer.example:7125/printer/info')
                    self.assertEqual(r.status_code, 200)
                with patch.object(loop, 'getaddrinfo', answers('127.0.0.1')):
                    with self.assertRaises(netguard.BlockedAddress):
                        await c.get('http://printer.example:7125/printer/info')
                with patch.object(loop, 'getaddrinfo', answers('192.168.10.50', '169.254.169.254')):
                    with self.assertRaises(httpx.ConnectError):
                        await c.get('https://printer.example/api/v1/status')
                with patch.object(loop, 'getaddrinfo', answers('192.168.10.51')):
                    await c.get('https://printer.example/api/v1/status')
        asyncio.run(run())
        self.assertEqual(len(inner.seen), 2)
        first, tls = inner.seen
        self.assertEqual((first.url.host, first.url.port, first.headers['host']), ('192.168.10.50', 7125, 'printer.example:7125'))
        self.assertEqual((tls.url.host, tls.headers['host'], tls.extensions.get('sni_hostname')),
                         ('192.168.10.51', 'printer.example', 'printer.example'))

    def test_https_hosts_sharing_an_address_never_share_a_tls_pool(self):
        made = []

        def factory():
            made.append(Capture())
            return made[-1]

        async def run():
            loop = asyncio.get_running_loop()
            guard = netguard.GuardedTransport(factory=factory)
            async with httpx.AsyncClient(transport=guard) as c:
                with patch.object(loop, 'getaddrinfo', answers('192.168.10.50')):
                    await c.get('https://printer-a.example/api')
                    await c.get('https://printer-b.example/api')     # same address, other certificate name
                    await c.get('https://printer-a.example/again')
                    await c.get('http://printer-b.example:7125/x')   # plain HTTP: the shared pool
        asyncio.run(run())
        shared, *tls = made
        self.assertEqual(len(tls), 2, 'one TLS pool per host name')
        self.assertEqual([[r.extensions.get('sni_hostname') for r in t.seen] for t in tls],
                         [['printer-a.example', 'printer-a.example'], ['printer-b.example']])
        self.assertEqual([r.headers['host'] for r in shared.seen], ['printer-b.example:7125'])

    def test_literal_addresses_are_checked_without_dns(self):
        inner = Capture()

        async def run():
            async with httpx.AsyncClient(transport=netguard.GuardedTransport(inner)) as c:
                with self.assertRaises(netguard.BlockedAddress):
                    await c.get('http://[::ffff:127.0.0.1]:7125/')
                await c.get('http://192.168.10.50:7125/')
        asyncio.run(run())
        self.assertEqual(len(inner.seen), 1)

    def test_creality_and_bambu_sockets_use_the_checked_address(self):
        from services.printport_cfs.creality import CrealityStatusClient
        from services.printport_printers import bambu

        async def run():
            loop = asyncio.get_running_loop()
            with patch.object(loop, 'getaddrinfo', answers('127.0.0.1')):
                with self.assertRaises(netguard.BlockedAddress):
                    await CrealityStatusClient('http://printer.example:7125').observation()
                with self.assertRaises(netguard.BlockedAddress):
                    await bambu.fetch_report('printer.example', 'SYNTHETIC0001', 'code', timeout=2)
        asyncio.run(run())

    def test_creality_websocket_never_follows_a_redirect(self):
        from services.printport_cfs.creality import CrealityStatusClient
        hits = {'target': 0}

        async def run():
            async def target(reader, writer):                 # where the redirect points: must never be reached
                hits['target'] += 1
                writer.close()

            async def printer(reader, writer):                # the "printer": answers the handshake with a redirect
                await reader.readuntil(b'\r\n\r\n')
                port = tsrv.sockets[0].getsockname()[1]
                writer.write(f'HTTP/1.1 302 Found\r\nLocation: ws://127.0.0.1:{port}/\r\nContent-Length: 0\r\n\r\n'.encode())
                await writer.drain()
                writer.close()
            tsrv = await asyncio.start_server(target, '127.0.0.1', 0)
            psrv = await asyncio.start_server(printer, '127.0.0.1', 0)
            port = psrv.sockets[0].getsockname()[1]
            # the guard is bypassed only for the first hop (loopback test servers); the redirect must not be taken
            with patch.object(netguard, 'resolve', AsyncMock(return_value='127.0.0.1')):
                with self.assertRaises(Exception) as ctx:
                    await CrealityStatusClient('http://printer.example', port=port).observation()
            self.assertNotIsInstance(ctx.exception, AssertionError)
            for srv in (tsrv, psrv):
                srv.close()
                await srv.wait_closed()
        asyncio.run(run())
        self.assertEqual(hits['target'], 0, 'the redirected address was contacted')


if __name__ == '__main__':
    unittest.main()
