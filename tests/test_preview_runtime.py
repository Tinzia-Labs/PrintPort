import os
import unittest
from unittest.mock import patch, AsyncMock

import httpx
from fastapi.testclient import TestClient
from services.printport.app import app


class PreviewTests(unittest.TestCase):
    def test_only_fixture_writes_and_read_only_inventory(self):
        env = {'PRINT_SPOOLMAN_URL': 'http://spool.fixture',
               'PRINT_CFS_URL': 'http://cfs.fixture',
               'PRINT_PUBLIC_ORIGIN': 'https://print.example', 'PRINT_AUTHENTIK_SESSION_URL':'https://auth.example/outpost.goauthentik.io/auth/traefik', 'PRINT_ADMIN_GROUP':'admins'}
        requests = []
        def handler(request):
            requests.append((request.method, request.url.host, request.url.path))
            if request.url.host == 'spool.fixture':
                return httpx.Response(200, json=[{'id': 8, 'remaining_weight': 100}])
            return httpx.Response(200, json={'printer': {'connection': 'online'}})
        with patch.dict(os.environ, env), patch('services.printport.app.AuthentikSessionAuthorizer.authorize', new_callable=AsyncMock, return_value={'sub':'fixture'}), TestClient(app) as client:
            original = app.state.client
            app.state.client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
            app.state.spoolman.client = app.state.client
            self.assertEqual(client.get('/api/inventory').json()['spools'][0]['id'], 8)
            self.assertEqual(client.get('/api/printer/dashboard').json()['printer']['connection'], 'online')
            body = {'product': {'name':'Fixture','manufacturer':'Example','material':'PLA'},
                    'barcode':'123', 'quantity':2}
            headers = {'Origin':'https://print.example', 'X-Fixture-Request':'1', 'X-Printport-Request': '1'}
            # Production (no demo flag): there is no temporary fixture store to fall back to.
            self.assertEqual(client.post('/api/register', json=body, headers=headers).status_code, 404)
            self.assertFalse(client.get('/api/inventory/status').json()['demo_fixtures'])
            self.assertTrue(all(method == 'GET' for method, _, _ in requests))
            page = client.get('/').text
            self.assertNotIn('Fixture mode', page)
            self.assertNotIn('read-only until cutover', page)
            self.assertNotIn('isolated fixture store', page)
            self.assertIn('data-page="live"', page)
            self.assertEqual(client.get('/vendor/zxing-browser-0.1.5.min.js').status_code, 200)
            app.state.client = original

    def test_demo_fixture_store_only_when_enabled(self):
        env = {'PRINT_SPOOLMAN_URL': 'http://spool.fixture', 'PRINT_CFS_URL': 'http://cfs.fixture', 'PRINTPORT_DEMO_FIXTURES': 'enabled',
               'PRINT_PUBLIC_ORIGIN': 'https://print.example', 'PRINT_AUTHENTIK_SESSION_URL':'https://auth.example/outpost.goauthentik.io/auth/traefik', 'PRINT_ADMIN_GROUP':'admins'}
        with patch.dict(os.environ, env), patch('services.printport.app.AuthentikSessionAuthorizer.authorize', new_callable=AsyncMock, return_value={'sub':'fixture'}), TestClient(app) as client:
            body = {'product': {'name':'Fixture','manufacturer':'Example','material':'PLA'}, 'barcode':'123', 'quantity':2}
            self.assertEqual(client.post('/api/register', json=body).status_code, 403)
            headers = {'Origin':'https://print.example', 'X-Fixture-Request':'1', 'X-Printport-Request': '1'}
            response = client.post('/api/register', json=body, headers=headers)
            self.assertEqual(response.status_code, 201)
            self.assertEqual(len(set(response.json()['spool_ids'])), 2)
            self.assertTrue(response.json()['fixture'])
            self.assertTrue(client.get('/api/inventory/status').json()['demo_fixtures'])
            self.assertEqual(client.post('/api/register', content=b'x' * 16385, headers=headers).status_code, 400)

    def test_printer_failure_is_not_fabricated(self):
        env = {'PRINT_SPOOLMAN_URL':'http://spool.fixture', 'PRINT_CFS_URL':'http://cfs.fixture',
               'PRINT_PUBLIC_ORIGIN':'https://print.example', 'PRINT_AUTHENTIK_SESSION_URL':'https://auth.example/outpost.goauthentik.io/auth/traefik', 'PRINT_ADMIN_GROUP':'admins'}
        with patch.dict(os.environ, env), patch('services.printport.app.AuthentikSessionAuthorizer.authorize', new_callable=AsyncMock, return_value={'sub':'fixture'}), TestClient(app) as client:
            original = app.state.client
            app.state.client = httpx.AsyncClient(transport=httpx.MockTransport(lambda req: httpx.Response(503)))
            self.assertEqual(client.get('/api/printer/dashboard').status_code, 503)
            app.state.client = original

    def test_catalog_requests_use_single_dedicated_thread_and_remain_local_first(self):
        import threading
        env = {'PRINT_SPOOLMAN_URL':'http://spool.fixture', 'PRINT_CFS_URL':'http://cfs.fixture', 'PRINTPORT_DEMO_FIXTURES': 'enabled',
               'PRINT_PUBLIC_ORIGIN':'https://print.example', 'PRINT_AUTHENTIK_SESSION_URL':'https://auth.example/outpost.goauthentik.io/auth/traefik', 'PRINT_ADMIN_GROUP':'admins'}
        threads = []
        class Catalog:
            db = None
            def barcode(self, barcode):
                threads.append(threading.get_ident())
                return [{'name': 'fixture'}]
        with patch.dict(os.environ, env), patch('services.printport.app.AuthentikSessionAuthorizer.authorize', new_callable=AsyncMock, return_value={'sub':'fixture'}), TestClient(app) as client:
            app.state.ofd = Catalog()
            self.assertEqual(client.get('/api/lookup?barcode=123456789012').json()['catalog_status'], 'local')
            self.assertEqual(client.get('/api/lookup?barcode=99999999').json()['catalog_status'], 'available')
            self.assertEqual(client.get('/api/lookup?barcode=99999998').json()['catalog_status'], 'available')
            self.assertEqual(len(threads), 2)
            self.assertEqual(threads[0], threads[1])

    def test_direct_peer_is_denied_without_valid_session(self):
        env = {'PRINT_SPOOLMAN_URL':'http://spool.fixture', 'PRINT_CFS_URL':'http://cfs.fixture',
               'PRINT_PUBLIC_ORIGIN':'https://print.example',
               'PRINT_AUTHENTIK_SESSION_URL':'https://auth.example/outpost.goauthentik.io/auth/traefik',
               'PRINT_ADMIN_GROUP':'admins'}
        with patch.dict(os.environ, env), TestClient(app) as client:
            self.assertEqual(client.get('/healthz').status_code, 200)
            self.assertEqual(client.get('/readyz').status_code, 503)   # no database configured: not ready
            self.assertEqual(client.get('/api/inventory', headers={'X-authentik-groups':'admins'}).status_code, 401)
            self.assertEqual(client.get('/api/printer/dashboard').status_code, 401)
            self.assertEqual(client.get('/').status_code, 401)
