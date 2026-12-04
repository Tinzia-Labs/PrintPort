"""No-login mode (PRINTPORT_AUTH=none): the web application opens without accounts on approved networks,
while API tokens, CSRF/origin checks, host checks, secret handling and the optional administrator lock stay."""
import os
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from services.printport import admin, config
from services.printport.app import app
from tests import test_local_auth as tla

ORIGIN, PW, W = tla.ORIGIN, tla.PW, tla.W

LAN = ('192.168.10.50', 50000)


class NoLoginTests(unittest.TestCase):
    setUp, tearDown, _sql = tla.LocalAuthTests.setUp, tla.LocalAuthTests.tearDown, tla.LocalAuthTests._sql

    def _env(self, **extra):
        return patch.dict(os.environ, {'PRINTPORT_AUTH': 'none', **extra})

    def _client(self, peer=LAN, **kw):
        return TestClient(app, base_url=ORIGIN, client=peer, **kw)

    def test_opens_without_sign_in_on_approved_networks(self):
        with self._env(), self._client() as c:
            self.assertEqual(config.auth_mode(), 'none')
            r = c.get('/', follow_redirects=False)
            self.assertEqual(r.status_code, 200)                                     # straight to the app
            self.assertEqual(c.get('/login', follow_redirects=False).headers['location'], '/')
            s = c.get('/api/auth/session').json()
            self.assertEqual((s['mode'], s['signed_in'], s['admin_lock']), ('none', True, False))
            for path in ('/api/inventory', '/api/profiles', '/api/ai/providers', '/api/settings', '/api/system/version',
                         '/api/printport/v1/printers', '/api/ai/activity?category=identification'):
                self.assertEqual(c.get(path).status_code, 200, path)
            v = c.get('/api/system/version').json()
            self.assertEqual(v['auth_detail']['mode'], 'none')
            self.assertIn('100.64.0.0/10', v['auth_detail']['allowed_networks'])
            # no accounts, passwords or two-factor are involved
            self.assertEqual(self._sql('SELECT COUNT(*) FROM pp_user')[0][0], 0)
            self.assertFalse(self.code_file.exists())
            for path in ('/api/auth/users', '/api/auth/mfa', '/api/auth/sessions'):
                self.assertEqual(c.get(path).status_code, 404, path)
            # normal changes work from the page (origin + header), not cross-site
            r = c.put('/api/preferences', json={'theme': 'dark'}, headers=W)
            self.assertIn(r.status_code, (200, 204), r.text)
            self.assertEqual(c.put('/api/preferences', json={'theme': 'dark'}).status_code, 403)
            self.assertEqual(c.put('/api/preferences', json={'theme': 'dark'},
                                   headers={'Origin': 'https://evil.example', 'X-Printport-Request': '1'}).status_code, 403)
            self.assertEqual(c.post('/api/tokens', json={'name': 'x', 'scopes': ['inventory:read']}).status_code, 403)

    def test_network_and_host_boundary(self):
        with self._env():
            with self._client(('203.0.113.7', 4000)) as pub:                              # public internet address
                for path in ('/', '/api/inventory', '/api/printport/v1/printers', '/api/ai/providers'):
                    self.assertEqual(pub.get(path).status_code, 403, path)
            for peer in (('100.101.102.103', 1), ('10.1.2.3', 1), ('127.0.0.1', 1)):    # Tailscale, LAN, loopback
                with self._client(peer) as c:
                    self.assertEqual(c.get('/api/inventory').status_code, 200, peer)
            # behind the trusted proxy the forwarded client decides; spoofing from elsewhere does not help
            with patch.dict(os.environ, {'PRINTPORT_TRUSTED_PROXIES': '192.168.10.20'}):
                with self._client(('192.168.10.20', 443)) as proxy:
                    self.assertEqual(proxy.get('/api/inventory', headers={'X-Forwarded-For': '198.51.100.9'}).status_code, 403)
                    self.assertEqual(proxy.get('/api/inventory', headers={'X-Forwarded-For': '192.168.10.77'}).status_code, 200)
                with self._client(('203.0.113.7', 4000)) as pub:
                    self.assertEqual(pub.get('/api/inventory', headers={'X-Forwarded-For': '192.168.10.77'}).status_code, 403)
            # DNS rebinding: another host name is refused, even from the LAN
            with TestClient(app, base_url='http://attacker.example', client=LAN) as c:
                self.assertEqual(c.get('/api/inventory').status_code, 421)
            with patch.dict(os.environ, {'PRINTPORT_ALLOWED_NETWORKS': '192.168.10.0/24'}), self._client(('10.0.0.5', 1)) as c:
                self.assertEqual(c.get('/api/inventory').status_code, 403)                # narrowed allowlist applies

    def test_api_tokens_stay_scoped(self):
        with self._env(), self._client() as c:
            r = c.post('/api/tokens', json={'name': 'reader', 'scopes': ['inventory:read']}, headers=W)
            self.assertEqual(r.status_code, 201, r.text)
            tok = {'Authorization': 'Bearer ' + r.json()['token']}
            self.assertNotIn(r.json()['token'], c.get('/api/tokens').text)               # shown once only
            ext = self._client(('203.0.113.7', 4000))                                     # integrations authenticate by token
            if True:
                self.assertEqual(ext.get('/api/v1/spool', headers=tok).status_code, 200)
                self.assertEqual(ext.post('/api/v1/vendor', json={'name': 'X'}, headers=tok).status_code, 401)
                self.assertEqual(ext.get('/api/printport/v1/printers', headers=tok).status_code, 401)
                self.assertEqual(ext.get('/api/v1/spool', headers={'Authorization': 'Bearer ppt_bogus'}).status_code, 401)
            # no token appears in the page
            self.assertNotIn('ppt_', c.get('/').text)

    def test_optional_administrator_lock(self):
        with self._env(), self._client() as c:
            self.assertEqual(c.post('/api/ai/providers', json={'name': 'Local', 'kind': 'ollama', 'base_url': 'http://192.168.10.43:11434'},
                                    headers=W).status_code // 100, 2)                     # lock off: open
        pwf = os.path.join(self.dir.name, 'pw')
        with open(pwf, 'w') as fh:
            fh.write(PW)
        with patch.dict(os.environ, {'PRINTPORT_DATABASE_URL': self.db}):
            self.assertEqual(admin.main(['create-admin', 'owner', '--password-file', pwf]), 0)
        with self._env(), self._client() as c:
            self.assertTrue(c.get('/api/auth/session').json()['admin_lock'])
            self.assertEqual(c.get('/api/inventory').status_code, 200)                    # normal use stays open
            self.assertEqual(c.put('/api/preferences', json={'theme': 'light'}, headers=W).status_code // 100, 2)
            for method, path, body in (('post', '/api/tokens', {'name': 'x', 'scopes': ['inventory:read']}),
                                       ('post', '/api/ai/providers', {'name': 'X', 'kind': 'ollama', 'base_url': 'http://192.168.10.43:11434'}),
                                       ('put', '/api/ai/routing', {}), ('put', '/api/system/updates/channel', {'channel': 'beta'})):
                r = getattr(c, method)(path, json=body, headers=W)
                self.assertEqual((r.status_code, r.json().get('admin_unlock_required')), (403, True), path)
            r = c.post('/api/printport/v1/printers', json={'name': 'B', 'adapter': 'bambu-lan', 'address': '192.168.10.90',
                                                           'serial': 'X1C00001', 'secret': 'access-code'}, headers=W)
            self.assertEqual((r.status_code, r.json()['detail'].get('admin_unlock_required')), (403, True))
            self.assertEqual(c.post('/api/auth/unlock', json={'username': 'owner', 'password': 'wrong password!'}, headers=W).status_code, 401)
            self.assertEqual(c.post('/api/auth/unlock', json={'username': 'owner', 'password': PW}).status_code, 403)   # CSRF
            r = c.post('/api/auth/unlock', json={'username': 'owner', 'password': PW}, headers=W)
            self.assertEqual(r.status_code, 200, r.text)
            self.assertIn('printport_admin=', r.headers['set-cookie'])
            self.assertIn('Max-Age=900', r.headers['set-cookie'])
            self.assertTrue(c.get('/api/auth/session').json()['unlocked'])
            self.assertEqual(c.post('/api/tokens', json={'name': 'x', 'scopes': ['inventory:read']}, headers=W).status_code, 201)
            other = self._client()                                                        # another browser is still locked
            self.assertEqual(other.post('/api/tokens', json={'name': 'y', 'scopes': ['inventory:read']}, headers=W).status_code, 403)
            unlocked_cookie = c.cookies.get('printport_admin')
            self.assertTrue(unlocked_cookie)
            self.assertEqual(c.post('/api/auth/lock', json={}, headers=W).status_code, 200)
            # this browser is locked again (the cookie it still holds, if any, no longer unlocks) ...
            self.assertFalse(c.get('/api/auth/session').json()['unlocked'])
            self.assertEqual(c.post('/api/tokens', json={'name': 'z', 'scopes': ['inventory:read']}, headers=W).status_code, 403)
            # ... and the pre-lock session is rejected even when a copy of its cookie is replayed
            replay = self._client()
            replay.cookies.set('printport_admin', unlocked_cookie)
            self.assertFalse(replay.get('/api/auth/session').json()['unlocked'])
            r = replay.post('/api/tokens', json={'name': 'w', 'scopes': ['inventory:read']}, headers=W)
            self.assertEqual((r.status_code, r.json().get('admin_unlock_required')), (403, True))
            actions = {r_[0] for r_ in self._sql("SELECT action FROM pp_audit WHERE action LIKE 'auth.%'")}
            self.assertTrue({'auth.unlock', 'auth.login.failed'} <= actions)

    def test_requires_public_url(self):
        with self._env(PRINTPORT_PUBLIC_URL=''):
            with self.assertRaises(RuntimeError):
                with self._client():
                    pass


if __name__ == '__main__':
    unittest.main()
