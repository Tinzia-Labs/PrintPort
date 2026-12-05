"""Native /api/v1 inside Printport: auth, CSRF, scoped tokens, shadow single-writer guard."""
import asyncio
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from services.printport.app import app
from tests.test_inventory_migrate import SEED, upstream_only
from services.printport_inventory import migrate

ORIGIN = 'https://print.example'
ENV = {'PRINT_SPOOLMAN_URL': 'http://spool.fixture', 'PRINT_CFS_URL': 'http://cfs.fixture', 'PRINT_PUBLIC_ORIGIN': ORIGIN,
       'PRINT_AUTHENTIK_SESSION_URL': 'https://auth.example/outpost.goauthentik.io/auth/traefik',
       'PRINT_ADMIN_GROUP': 'admins'}
WRITE = {'Origin': ORIGIN, 'X-Printport-Request': '1'}


class NativeIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.TemporaryDirectory()
        src = f'sqlite+aiosqlite:///{Path(cls.dir.name) / "src.db"}'
        cls.dst = f'sqlite+aiosqlite:///{Path(cls.dir.name) / "dst.db"}'

        async def prep():
            e = create_async_engine(src)
            async with e.begin() as c:
                await c.run_sync(upstream_only)
                for s in SEED:
                    await c.execute(text(s))
            await e.dispose()
            await migrate.copy(src, cls.dst)
        asyncio.run(prep())

    @classmethod
    def tearDownClass(cls):
        cls.dir.cleanup()

    def env(self):
        return patch.dict(os.environ, {**ENV, 'PRINT_INVENTORY_DB_URL': self.dst})

    def session(self):
        return patch('services.printport.app.AuthentikSessionAuthorizer.authorize',
                     new_callable=AsyncMock, return_value={'sub': 'alice', 'groups': ['admins']})

    def test_requires_auth(self):
        with self.env(), TestClient(app) as c:
            self.assertIn(c.get('/api/v1/spool').status_code, (401, 503))
            self.assertEqual(c.get('/api/v1/spool', headers={'Authorization': 'Bearer ppt_nope'}).status_code, 401)

    def test_session_reads_and_shadow_refuses_writes_with_csrf(self):
        with self.env(), self.session(), TestClient(app) as c:
            spools = c.get('/api/v1/spool?allow_archived=true').json()
            self.assertEqual(sorted(s['id'] for s in spools), [1001, 1002])
            self.assertEqual(c.patch('/api/v1/spool/1001', json={'location': 'x'}).status_code, 403)  # CSRF
            self.assertEqual(c.patch('/api/v1/spool/1001', json={'location': 'x'}, headers=WRITE).status_code, 423)
            self.assertEqual(c.get('/api/v1/spool/1001').json()['location'], 'Dry box')
            status = c.get('/api/inventory/native/status').json()
            self.assertEqual(status['authority']['mode'], 'shadow')
            self.assertEqual(status['counts']['spool'], 2)
            self.assertEqual(c.get('/api/v1/docs').status_code, 200)
            self.assertIn('/spool', c.get('/api/v1/openapi.json').json()['paths'])

    def test_scoped_tokens(self):
        with self.env(), self.session(), TestClient(app) as c:
            self.assertEqual(c.post('/api/tokens', json={'name': 'moonraker', 'scopes': ['inventory:read']}).status_code, 403)
            bad = c.post('/api/tokens', json={'name': 'x', 'scopes': ['admin']}, headers=WRITE)
            self.assertEqual(bad.status_code, 400)
            read = c.post('/api/tokens', json={'name': 'moonraker', 'scopes': ['inventory:read']}, headers=WRITE).json()
            write = c.post('/api/tokens', json={'name': 'slicer', 'scopes': ['inventory:read', 'inventory:write']},
                           headers=WRITE).json()
            listed = c.get('/api/tokens').json()['tokens']
            self.assertTrue(all('token' not in t and 'token_hash' not in t for t in listed))
        with self.env(), TestClient(app) as c:  # no session at all
            hr = {'Authorization': 'Bearer ' + read['token']}
            hw = {'Authorization': 'Bearer ' + write['token']}
            self.assertEqual(c.get('/api/v1/spool', headers=hr).status_code, 200)
            self.assertEqual(c.patch('/api/v1/spool/1001', json={'location': 'x'}, headers=hr).status_code, 401)
            self.assertEqual(c.patch('/api/v1/spool/1001', json={'location': 'x'}, headers=hw).status_code, 423)
            self.assertIn(c.get('/api/inventory', headers=hr).status_code, (401, 503))  # tokens only for /api/v1
            self.assertIn(c.get('/api/tokens', headers=hr).status_code, (401, 503))
        with self.env(), self.session(), TestClient(app) as c:
            self.assertEqual(c.delete(f'/api/tokens/{read["id"]}', headers=WRITE).status_code, 204)
        with self.env(), TestClient(app) as c:
            self.assertEqual(c.get('/api/v1/spool', headers={'Authorization': 'Bearer ' + read['token']}).status_code, 401)

    def test_native_namespace(self):
        with self.env(), self.session(), TestClient(app) as c:
            self.assertEqual(c.get('/api/printport/v1/docs').status_code, 200)
            self.assertIn('/usage', c.get('/api/printport/v1/openapi.json').json()['paths'])
            st = c.get('/api/printport/v1/status').json()
            self.assertEqual(st['inventory']['authority']['mode'], 'shadow')
            self.assertFalse(st['polling'])
            kinds = {a['kind']: a for a in c.get('/api/printport/v1/adapters').json()}
            self.assertEqual(kinds['creality-k2']['status'], 'implemented')
            self.assertFalse(kinds['bambu-lan']['capabilities']['printer_writes'])
            self.assertEqual(c.post('/api/printport/v1/printers/detect', json={'address': '127.0.0.1'}, headers=WRITE).status_code, 400)
            self.assertEqual(c.post('/api/printport/v1/printers', headers=WRITE, json={
                'name': 'X1', 'adapter': 'octoprint', 'address': '192.0.2.5'}).status_code, 409)  # planned only
            self.assertEqual(c.post('/api/printport/v1/printers', headers=WRITE, json={
                'name': 'X1', 'adapter': 'bambu-lan', 'address': '192.0.2.5'}).status_code, 400)  # needs serial + access code
            body = {'event_uid': 'manual-test-0001', 'spool_id': 1001, 'weight_g': 12.5}
            self.assertEqual(c.post('/api/printport/v1/usage', json=body).status_code, 403)  # CSRF
            made = c.post('/api/printport/v1/usage', json=body, headers=WRITE)
            self.assertEqual(made.status_code, 201, made.text)
            self.assertEqual(made.json()['state'], 'proposed')
            applied = c.post('/api/printport/v1/usage/manual-test-0001/apply', headers=WRITE)
            self.assertEqual(applied.status_code, 423)  # shadow never deducts
            self.assertEqual(c.get('/api/v1/spool/1001').json()['used_weight'], 412.25)
            token = c.post('/api/tokens', json={'name': 't', 'scopes': ['inventory:read', 'inventory:write', 'printers:read']},
                           headers=WRITE).json()['token']
        with self.env(), TestClient(app) as c:
            r = c.post('/api/printport/v1/usage/manual-test-0001/apply', headers={'Authorization': 'Bearer ' + token})
            self.assertIn(r.status_code, (401, 403))  # tokens can never apply usage
            self.assertEqual(c.get('/api/printport/v1/print-jobs', headers={'Authorization': 'Bearer ' + token}).status_code, 200)

    def test_not_configured(self):
        # every database setting (URL, URL file, host) and its legacy alias is cleared before the app starts,
        # so a setting inherited from the environment running the tests cannot configure one
        names = [f'{prefix}_{key}{suffix}' for prefix in ('PRINTPORT', 'PRINT_INVENTORY')
                 for key in (('DATABASE_URL',) if prefix == 'PRINTPORT' else ('DB_URL',)) + ('DB_HOST',)
                 for suffix in ('', '_FILE')]
        with patch.dict(os.environ, ENV):
            for name in names:
                os.environ.pop(name, None)
            with self.session(), TestClient(app) as c:
                self.assertIn(c.get('/api/v1/spool').status_code, (404, 503))


if __name__ == '__main__':
    unittest.main()
