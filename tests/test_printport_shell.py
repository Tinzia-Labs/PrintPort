"""Printport shell: static asset allow-list, camera viewer bound, page contract."""
import asyncio
import os
import re
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
from fastapi import HTTPException
from fastapi.testclient import TestClient

from services.printport import app as preview
from services.printport.app import app

ENV = {'PRINT_SPOOLMAN_URL': 'http://spool.fixture', 'PRINT_CFS_URL': 'http://cfs.fixture',
       'PRINT_PUBLIC_ORIGIN': 'https://print.example',
       'PRINT_AUTHENTIK_SESSION_URL': 'https://auth.example/outpost.goauthentik.io/auth/traefik',
       'PRINT_ADMIN_GROUP': 'admins'}
STATIC = Path('services/printport/static')


class StaticAssetTests(unittest.TestCase):
    def client(self):
        return patch.dict(os.environ, ENV), patch('services.printport.app.AuthentikSessionAuthorizer.authorize',
                                                  new_callable=AsyncMock, return_value={'sub': 'fixture'})

    def test_serves_only_flat_allow_listed_files(self):
        env, auth = self.client()
        with env, auth, TestClient(app) as client:
            for name in ('app.css', 'app.js', 'spool.js', 'addspool.js', 'printport-mark.svg', 'manifest.webmanifest', 'printport-icon-192.png'):
                self.assertEqual(client.get('/static/' + name).status_code, 200, name)
            self.assertEqual(client.get('/static/app.js').headers['content-type'].split(';')[0], 'application/javascript')
            for bad in ('..%2fpreview.py', '%2e%2e%2fpreview.py', 'Preview.py', 'missing.js', '.hidden', 'a..b.js'):
                self.assertEqual(client.get('/static/' + bad).status_code, 404, bad)
            self.assertEqual(client.get('/favicon.svg').status_code, 200)

    def test_static_assets_still_require_session(self):
        with patch.dict(os.environ, ENV), TestClient(app) as client:
            self.assertIn(client.get('/static/app.js').status_code, (401, 503))
            self.assertIn(client.get('/').status_code, (401, 503))

    def test_page_contract(self):
        env, auth = self.client()
        with env, auth, TestClient(app) as client:
            page = client.get('/').text
        for route in ('live', 'inventory', 'labels', 'profiles', 'settings'):
            self.assertIn(f'data-page="{route}"', page)
            self.assertEqual(page.count(f'data-route="{route}"'), 2, route)  # sidebar + bottom nav
        self.assertNotIn('Fixture mode', page)   # production owns its inventory; no fixture fallback
        self.assertIn('Monitoring only', page)
        # No printer control buttons are offered.
        self.assertNotRegex(page.lower(), r'aria-label="(pause|stop|cancel) print')
        # Every referenced static asset exists.
        for ref in re.findall(r'/static/([a-z0-9.-]+)', page):
            self.assertTrue((STATIC / ref).is_file(), ref)


class CameraBoundTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        preview._camera_streams = 0

    async def test_viewer_limit_and_release(self):
        def handler(request):
            return httpx.Response(200, headers={'content-type': 'multipart/x-mixed-replace; boundary=f'}, content=b'--f\r\n')
        original = httpx.AsyncClient
        with patch.dict('os.environ', {'PRINTPORT_CAMERA_RELAY_URL': 'http://127.0.0.1:1984'}), \
                patch('services.printport.app.httpx.AsyncClient',
                      side_effect=lambda **kwargs: original(transport=httpx.MockTransport(handler))):
            first = await preview.camera_stream()
            second = await preview.camera_stream()
            with self.assertRaises(HTTPException) as exc:
                await preview.camera_stream()
            self.assertEqual(exc.exception.status_code, 429)
            # A viewer that disconnects before streaming still frees its slot.
            await first._cleanup()
            await first._cleanup()  # idempotent
            self.assertEqual(preview._camera_streams, 1)
            third = await preview.camera_stream()
            await second._cleanup(); await third._cleanup()
        self.assertEqual(preview._camera_streams, 0)

    async def test_failed_upstream_releases_slot(self):
        original = httpx.AsyncClient
        with patch('services.printport.app.httpx.AsyncClient',
                   side_effect=lambda **kwargs: original(transport=httpx.MockTransport(lambda r: httpx.Response(503)))):
            for _ in range(3):
                with self.assertRaises(HTTPException):
                    await preview.camera_stream()
        self.assertEqual(preview._camera_streams, 0)


class SpoolmanFieldTests(unittest.TestCase):
    def test_weight_semantics_and_sanitizing(self):
        from services.printport.spoolman import normalize_spool
        spool = normalize_spool({'id': 3, 'remaining_weight': 400, 'initial_weight': 1000, 'used_weight': 600,
                                 'spool_weight': True, 'price': float('nan'),
                                 'filament': {'weight': 1000, 'spool_weight': 210, 'diameter': 1.75,
                                              'multi_color_hexes': 'ff0000,#00ff00,zzzzzz,123',
                                              'color_hex': 'abcdef'}})
        self.assertEqual(spool['filament']['weight'], 1000)
        self.assertEqual(spool['filament']['spool_weight'], 210)
        self.assertIsNone(spool['spool_weight'])  # booleans are not weights
        self.assertIsNone(spool['price'])  # non-finite rejected
        self.assertEqual(spool['filament']['multi_color_hexes'], ['ff0000', '00ff00'])
        self.assertEqual(normalize_spool({})['filament']['multi_color_hexes'], [])


if __name__ == '__main__':
    unittest.main()
