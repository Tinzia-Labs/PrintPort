"""Standalone distribution: local accounts, first-run setup, health, updates, schema compatibility."""
import asyncio
import hashlib
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient
from sqlalchemy import inspect, text
from sqlalchemy.ext.asyncio import create_async_engine

from services.printport_inventory import engine as eng, schema
from services.printport import api_system, auth
from services.printport.app import app

ORIGIN = 'http://printport.test:8080'
W = {'Origin': ORIGIN, 'X-Printport-Request': '1'}


class LocalInstallTests(unittest.TestCase):
    def _session_ids(self) -> list[str]:
        async def read():
            e = create_async_engine(self.db)
            try:
                async with e.connect() as conn:
                    return [r[0] for r in (await conn.execute(text('SELECT id FROM pp_session'))).all()]
            finally:
                await e.dispose()
        return asyncio.run(read())

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        d = Path(self.dir.name)
        self.db = f'sqlite+aiosqlite:///{d / "pp.db"}'
        self.code_file = d / 'secrets' / 'setup-code'
        self.env = patch.dict(os.environ, {'PRINTPORT_PUBLIC_URL': ORIGIN, 'PRINTPORT_DATABASE_URL': self.db,
                                           'PRINTPORT_DATA_DIR': str(d), 'PRINTPORT_PRINTER_MONITORING': 'disabled',
                                           'PRINTPORT_CAMERA_RELAY_URL': 'off'}, clear=False)
        self.env.start()
        self.removed = {k: os.environ.pop(k) for k in ('PRINT_AUTHENTIK_SESSION_URL', 'PRINT_PUBLIC_ORIGIN', 'PRINT_SPOOLMAN_URL',
                                                       'PRINT_CFS_URL', 'PRINT_INVENTORY_DB_URL', 'PRINT_LEGACY_SPOOLMAN_PORT',
                                                       'PRINTPORT_AUTH') if k in os.environ}

    def tearDown(self):
        os.environ.update(self.removed)
        self.env.stop()
        self.dir.cleanup()

    def test_fresh_install_setup_login_logout(self):
        with TestClient(app, base_url='http://printport.test:8080') as c:
            self.assertEqual(c.get('/healthz').status_code, 200)
            ready = c.get('/readyz').json()
            self.assertEqual((ready['ready'], ready['inventory_mode']), (True, 'printport'))  # new install = own inventory
            self.assertEqual(c.get('/api/inventory').status_code, 401)
            self.assertEqual(c.get('/', follow_redirects=False).headers['location'], '/setup')   # straight to setup, one hop
            self.assertTrue(c.get('/api/auth/session').json()['setup_required'])
            self.assertTrue(self.code_file.exists())
            key = Path(self.dir.name) / 'secrets' / 'secret.key'
            self.assertEqual(oct(key.stat().st_mode & 0o777), '0o600', 'credential key created on first start')
            self.assertEqual(oct(self.code_file.stat().st_mode & 0o777), '0o600')
            code = self.code_file.read_text().strip()
            body = {'username': 'owner', 'password': 'correct horse battery', 'code': 'wrong'}
            self.assertEqual(c.post('/api/auth/setup', json=body).status_code, 403)          # no origin header
            self.assertEqual(c.post('/api/auth/setup', json=body, headers=W).status_code, 403)
            self.assertEqual(c.post('/api/auth/setup', json={**body, 'code': code, 'password': 'short'}, headers=W).status_code, 400)
            r = c.post('/api/auth/setup', json={**body, 'code': code}, headers=W)
            self.assertEqual(r.status_code, 201, r.text)
            cookie = r.headers['set-cookie']
            session_cookie = c.cookies.get('printport_session')
            self.assertIn('HttpOnly', cookie)
            self.assertIn('SameSite=Strict', cookie)
            self.assertNotIn('Secure', cookie)                                                 # plain-http LAN install
            self.assertFalse(self.code_file.exists(), 'setup code is single-use')
            self.assertEqual(c.post('/api/auth/setup', json={**body, 'code': code}, headers=W).status_code, 403)
            self.assertEqual(c.get('/api/inventory').status_code, 200)
            self.assertEqual(c.get('/api/inventory/status').json()['writes_enabled'], True)
            v = c.get('/api/system/version').json()
            self.assertEqual((v['auth'], v['schema']['printport']), ('local', 7))
            stored_before_logout = self._session_ids()
            self.assertTrue(session_cookie)
            # the database keeps only a digest of the cookie, never the cookie itself
            self.assertIn(hashlib.sha256(session_cookie.encode()).hexdigest(), stored_before_logout)
            self.assertNotIn(session_cookie, stored_before_logout)
            c.post('/api/auth/logout', headers=W)
            self.assertEqual(c.get('/api/inventory').status_code, 401)
            for _ in range(5):
                self.assertEqual(c.post('/api/auth/login', json={'username': 'owner', 'password': 'nope nope nope'},
                                        headers=W).status_code, 401)
            locked = c.post('/api/auth/login', json={'username': 'owner', 'password': 'correct horse battery'}, headers=W)
            self.assertIn('Too many attempts', locked.json()['detail'])

        async def peek():
            e = create_async_engine(self.db)
            async with e.connect() as conn:
                h = (await conn.execute(text('SELECT password_hash FROM pp_user'))).scalar_one()
                ids = [r[0] for r in (await conn.execute(text('SELECT id FROM pp_session'))).all()]
            await e.dispose()
            return h, ids
        h, ids = asyncio.run(peek())
        self.assertTrue(h.startswith('scrypt$'))
        self.assertTrue(all(len(i) == 64 for i in ids))

    def test_updates_feed_and_channel(self):
        feed = {'channels': {'stable': {'version': '0.9.0', 'notes': 'Stable notes'},
                             'beta': {'version': '1.1.0-beta.2', 'digest': 'sha256:' + 'a' * 64,
                                      'image': 'ghcr.io/tinzia-labs/printport:1.1.0-beta.2', 'notes': 'Beta notes'}}}
        transport = httpx.MockTransport(lambda r: httpx.Response(200, json=feed))
        with patch.dict(os.environ, {'PRINTPORT_RELEASE_FEED_URL': 'https://releases.example/printport.json',
                                     'PRINTPORT_VERSION': '1.0.0'}), TestClient(app, base_url=ORIGIN) as c:
            api_system._feed_cache.clear()
            from services.printport import config
            config.build_info.cache_clear()
            app.state.client = httpx.AsyncClient(transport=transport)
            asyncio.run(auth.LocalAuthenticator(app.state.native.engine).create_user('owner', 'correct horse battery'))
            c.post('/api/auth/login', json={'username': 'owner', 'password': 'correct horse battery'}, headers=W)
            u = c.get('/api/system/updates').json()
            self.assertEqual((u['channel'], u['status'], u['installed']), ('stable', 'up_to_date', '1.0.0'))
            self.assertEqual(c.put('/api/system/updates/channel', json={'channel': 'nightly'}, headers=W).status_code, 400)
            c.put('/api/system/updates/channel', json={'channel': 'beta'}, headers=W)
            u = c.get('/api/system/updates').json()
            self.assertEqual((u['channel'], u['status'], u['available']['version']), ('beta', 'update_available', '1.1.0-beta.2'))
        config.build_info.cache_clear()

    def test_semver_order(self):
        self.assertTrue(api_system.newer('1.2.0', '1.2.0-beta.3'))
        self.assertTrue(api_system.newer('1.2.0-beta.10', '1.2.0-beta.9'))
        self.assertFalse(api_system.newer('1.1.9', '1.2.0-beta.1'))
        self.assertFalse(api_system.newer('garbage', '1.0.0'))


class SchemaCompatibilityTests(unittest.TestCase):
    def run_sync(self, fn):
        async def go():
            with tempfile.TemporaryDirectory() as d:
                e = create_async_engine(f'sqlite+aiosqlite:///{Path(d) / "s.db"}')
                try:
                    async with e.begin() as c:
                        return await c.run_sync(fn)
                finally:
                    await e.dispose()
        return asyncio.run(go())

    def test_upgrade_v2_to_v3_and_rollback_window(self):
        def scenario(conn):
            original = list(schema.MIGRATIONS)
            try:
                schema.MIGRATIONS[:] = original[:2]                        # an older (v2) application
                eng.upgrade_sync(conn)
                self.assertEqual(schema.compatibility(conn)['version'], 2)
                schema.MIGRATIONS[:] = original                            # upgrade to the current schema (v7)
                eng.upgrade_sync(conn)
                info = schema.compatibility(conn)
                self.assertEqual((info['version'], info['compatible_from']), (7, 2))
                self.assertTrue(inspect(conn).has_table('pp_ai_request'))
                self.assertTrue(inspect(conn).has_table('pp_environment_sample'))
                self.assertIn('kind', {c['name'] for c in inspect(conn).get_columns('pp_profile')})
                self.assertTrue(inspect(conn).has_table('pp_user_mfa') and inspect(conn).has_table('pp_recovery_code'))
                schema.MIGRATIONS[:] = original[:6]                        # roll back to a v6 image (dev.26)
                self.assertEqual(schema.migrate(conn), 7, 'v6 code accepts a v7 database (additive)')
                schema.MIGRATIONS[:] = original[:5]                        # roll back to a v5 image (dev.21)
                self.assertEqual(schema.migrate(conn), 7, 'v5 code accepts a v7 database (additive)')
                # v5 code inserts profiles without the new column; the database default keeps them filament profiles
                conn.execute(text("INSERT INTO pp_profile (id, name, state, favorite, version, settings, provenance, locks, created_at, updated_at) "
                                  "VALUES ('old1', 'Old', 'draft', 0, 1, '{}', '{}', '[]', 0, 0)"))
                self.assertEqual(conn.execute(text("SELECT kind FROM pp_profile WHERE id = 'old1'")).scalar_one(), 'filament')
                schema.MIGRATIONS[:] = original[:4]                        # roll back to a v4 image (dev.17)
                self.assertEqual(schema.migrate(conn), 7, 'v4 code accepts a v7 database (additive)')
                schema.MIGRATIONS[:] = original[:3]                        # roll back to a v3 image (dev.8)
                self.assertEqual(schema.migrate(conn), 7, 'v3 code accepts a v7 database (additive)')
                schema.MIGRATIONS[:] = original[:2]                        # roll the application back to v2
                self.assertEqual(schema.migrate(conn), 7, 'v2 code accepts a v7 database (additive)')
                schema.MIGRATIONS[:] = original
                conn.execute(text("INSERT INTO pp_schema_version (version, name, applied_at) VALUES (8, 'future', 0)"))
                conn.execute(text("UPDATE pp_schema_meta SET value = '8' WHERE key = 'compatible_from'"))
                with self.assertRaisesRegex(RuntimeError, 'restore the pre-upgrade backup'):
                    schema.migrate(conn)                                   # v7 code refuses a breaking v8
            finally:
                schema.MIGRATIONS[:] = original
        self.run_sync(scenario)


if __name__ == '__main__':
    unittest.main()
