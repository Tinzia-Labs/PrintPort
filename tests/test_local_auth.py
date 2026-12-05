"""Printport-managed local sign-in, validated end to end on an isolated SQLite installation:
setup, login/logout, accounts, password changes, recovery, session expiry and revocation,
throttling, CSRF on every changing route, token scopes, camera and unauthenticated access."""
import asyncio
import os
import re
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from services.printport import api_system, auth, config, mfa
from services.printport.app import app

ORIGIN = 'http://printport.test:8080'
W = {'Origin': ORIGIN, 'X-Printport-Request': '1'}
PW = 'correct horse battery'


class LocalAuthTests(unittest.TestCase):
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
                                                       'PRINTPORT_AUTH', 'PRINTPORT_AUTHENTIK_OUTPOST_URL', 'PRINTPORT_DEMO_FIXTURES',
                                                       'PRINTPORT_TRUSTED_PROXIES') if k in os.environ}

    def tearDown(self):
        os.environ.update(self.removed)
        self.env.stop()
        self.dir.cleanup()

    def _sql(self, sql, params=None):
        async def run():
            e = create_async_engine(self.db)
            async with e.begin() as c:
                r = await c.execute(text(sql), params or {})
                rows = r.all() if r.returns_rows else None
            await e.dispose()
            return rows
        return asyncio.run(run())

    def _setup(self, c):
        self.assertEqual(api_system.PUBLIC_POST, {'/api/auth/login', '/api/auth/login/mfa', '/api/auth/setup', '/api/auth/logout'})
        code = self.code_file.read_text().strip()
        r = c.post('/api/auth/setup', json={'username': 'owner', 'password': PW, 'code': code}, headers=W)
        self.assertEqual(r.status_code, 201, r.text)

    def _login(self, user, pw):
        c = TestClient(app, base_url=ORIGIN)
        r = c.post('/api/auth/login', json={'username': user, 'password': pw}, headers=W)
        return c, r

    def test_default_mode_is_local(self):
        self.assertEqual(config.auth_mode(), 'local')
        with patch.dict(os.environ, {'PRINTPORT_AUTHENTIK_OUTPOST_URL': 'https://auth.example/outpost.goauthentik.io/auth/traefik'}):
            self.assertEqual(config.auth_mode(), 'authentik')       # only when configured
        with patch.dict(os.environ, {'PRINTPORT_AUTH': 'local', 'PRINTPORT_AUTHENTIK_OUTPOST_URL': 'https://auth.example/x'}):
            self.assertEqual(config.auth_mode(), 'local')           # explicit choice wins

    def test_first_run_goes_straight_to_setup_and_then_to_onboarding(self):
        with TestClient(app, base_url=ORIGIN) as c:
            # a new installation: one redirect to the canonical setup page, not / -> /login -> /setup
            self.assertEqual(c.get('/', follow_redirects=False).headers['location'], '/setup')
            self.assertEqual(c.get('/login', follow_redirects=False).headers['location'], '/setup')
            self.assertEqual(c.get('/setup', follow_redirects=False).status_code, 200)
            self._setup(c)
            # no printer yet is a state, not an error: no 404 and no "Unavailable"
            d = c.get('/api/printer/dashboard')
            self.assertEqual((d.status_code, d.json()['configured'], d.json()['state']), (200, False, 'none'))
            c.cookies.clear()
            self.assertEqual(c.get('/', follow_redirects=False).headers['location'], '/login')
            self.assertEqual(c.get('/setup?x=1', follow_redirects=False).headers['location'], '/login?x=1')
        js = (Path(__file__).resolve().parents[1] / 'services/printport/static/auth.js').read_text()
        self.assertIn("location.replace(setup ? '/#/welcome' : '/')", js)

    def test_accounts_passwords_sessions_and_recovery(self):
        with TestClient(app, base_url=ORIGIN) as c:
            self._setup(c)
            # add a second administrator; both appear; passwords stay hashed and are never returned
            self.assertEqual(c.post('/api/auth/users', json={'username': 'helper', 'password': 'short'}, headers=W).status_code, 400)
            r = c.post('/api/auth/users', json={'username': 'helper', 'password': 'another long passphrase'}, headers=W)
            self.assertEqual(r.status_code, 201, r.text)
            helper_id = r.json()['id']
            self.assertEqual(c.post('/api/auth/users', json={'username': 'HELPER', 'password': 'another long passphrase'}, headers=W).status_code, 400)
            users = c.get('/api/auth/users').json()['users']
            self.assertEqual(sorted(u['username'] for u in users), ['helper', 'owner'])
            self.assertFalse(any('password' in k for u in users for k in u))
            owner_id = next(u['id'] for u in users if u['me'])
            # the helper signs in on another device
            h, r = self._login('helper', 'another long passphrase')
            self.assertEqual(r.status_code, 200)
            self.assertEqual(h.get('/api/inventory').status_code, 200)
            # an administrator cannot disable themselves; disabling the helper ends their session at once
            self.assertEqual(c.post(f'/api/auth/users/{owner_id}/disable', headers=W).status_code, 400)
            self.assertEqual(c.post(f'/api/auth/users/{helper_id}/disable', headers=W).status_code, 200)
            self.assertEqual(h.get('/api/inventory').status_code, 401)
            self.assertEqual(self._login('helper', 'another long passphrase')[1].status_code, 401)
            # the last active administrator cannot be disabled (by the re-enabled helper either)
            self.assertEqual(c.post(f'/api/auth/users/{helper_id}/enable', headers=W).status_code, 200)
            h, r = self._login('helper', 'another long passphrase')
            self.assertEqual(h.post(f'/api/auth/users/{owner_id}/disable', headers=W).status_code, 200)
            self.assertEqual(c.get('/api/inventory').status_code, 401)            # owner signed out by the disable
            self.assertEqual(h.post(f'/api/auth/users/{helper_id}/disable', headers=W).status_code, 400)
            self.assertEqual(h.post(f'/api/auth/users/{owner_id}/enable', headers=W).status_code, 200)
            c, r = self._login('owner', PW)
            self.assertEqual(r.status_code, 200)
            # administrator password reset ends that user's sessions
            self.assertEqual(c.post(f'/api/auth/users/{helper_id}/password', json={'password': 'reset by the owner 1'}, headers=W).status_code, 200)
            self.assertEqual(h.get('/api/inventory').status_code, 401)
            # own password change: current password required; other sessions end, this one continues
            c2, _ = self._login('owner', PW)
            self.assertEqual(c.post('/api/auth/password', json={'current': 'wrong wrong wrong', 'password': 'new owner passphrase'}, headers=W).status_code, 403)
            self.assertEqual(c.post('/api/auth/password', json={'current': PW, 'password': PW}, headers=W).status_code, 400)
            r = c.post('/api/auth/password', json={'current': PW, 'password': 'new owner passphrase'}, headers=W)
            self.assertEqual(r.status_code, 200, r.text)
            self.assertEqual(c.get('/api/inventory').status_code, 200)
            self.assertEqual(c2.get('/api/inventory').status_code, 401)
            self.assertEqual(self._login('owner', PW)[1].status_code, 401)
            # sessions: listed without tokens or stored digests; another session can be ended
            c3, _ = self._login('owner', 'new owner passphrase')
            sessions = c.get('/api/auth/sessions').json()['sessions']
            self.assertEqual(len(sessions), 2)
            self.assertEqual(sum(s['current'] for s in sessions), 1)
            stored = {r[0] for r in self._sql('SELECT id FROM pp_session')}
            self.assertFalse({s['id'] for s in sessions} & stored)
            self.assertFalse(any(s['id'] in d for s in sessions for d in stored))
            other = next(s['id'] for s in sessions if not s['current'])
            self.assertEqual(c.post(f'/api/auth/sessions/{other}/revoke', headers=W).status_code, 200)
            self.assertEqual(c3.get('/api/inventory').status_code, 401)
            self.assertEqual(c.post('/api/auth/sessions/nope/revoke', headers=W).status_code, 404)
            # logout ends the session server-side (a copied cookie no longer works)
            cookie = c.cookies.get(auth.COOKIE)
            c.post('/api/auth/logout', headers=W)
            replay = TestClient(app, base_url=ORIGIN)
            replay.cookies.set(auth.COOKIE, cookie)
            self.assertEqual(replay.get('/api/inventory').status_code, 401)
            actions = {r[0] for r in self._sql('SELECT action FROM pp_audit')}
            self.assertTrue({'auth.login', 'user.create', 'user.disable', 'user.enable', 'user.password', 'user.sessions.revoke'} <= actions, actions)

        # administrator recovery from the server (printport-admin), no browser needed
        from services.printport import admin
        pwfile = Path(self.dir.name) / 'pw'
        pwfile.write_text('recovered passphrase 1\n')
        args = type('A', (), {'username': 'owner', 'password_file': str(pwfile)})()
        self.assertEqual(asyncio.run(admin.reset_password(args)), 0)
        with TestClient(app, base_url=ORIGIN):
            self.assertEqual(self._login('owner', 'recovered passphrase 1')[1].status_code, 200)

    def test_session_expiry_idle_and_absolute(self):
        with TestClient(app, base_url=ORIGIN) as c:
            self._setup(c)
            self.assertEqual(c.get('/api/inventory').status_code, 200)
            self._sql('UPDATE pp_session SET last_seen_at = :t', {'t': time.time() - auth.IDLE_TTL - 5})
            self.assertEqual(c.get('/api/inventory').status_code, 401)
            c, _ = self._login('owner', PW)
            self.assertEqual(c.get('/api/inventory').status_code, 200)
            self._sql('UPDATE pp_session SET expires_at = :t', {'t': time.time() - 1})
            self.assertEqual(c.get('/api/inventory').status_code, 401)
            cookie = c.post('/api/auth/login', json={'username': 'owner', 'password': PW}, headers=W).headers['set-cookie']
            self.assertIn(f'Max-Age={auth.SESSION_TTL}', cookie)

    def test_throttling_per_client_and_account(self):
        with TestClient(app, base_url=ORIGIN) as c:
            self._setup(c)
            local = app.state.authorizer

            async def attempt(user, pw, client):
                try:
                    await local.login(user, pw, client)
                    return 'ok'
                except PermissionError as exc:
                    return 'throttled' if 'Too many' in str(exc) else 'wrong'
            run = lambda *a: asyncio.run(attempt(*a))   # noqa: E731
            self.assertEqual([run('owner', 'bad password!!', '203.0.113.5') for _ in range(5)], ['wrong'] * 5)
            self.assertEqual(run('owner', PW, '203.0.113.5'), 'throttled')        # that client, that account
            self.assertEqual(run('owner', PW, '198.51.100.7'), 'ok')              # the owner elsewhere still gets in
            for i in range(10):
                run(f'nobody{i}', 'bad password!!', '203.0.113.9')
            self.assertEqual(run('owner', PW, '203.0.113.9'), 'throttled')        # one address guessing many names
            for i in range(25):
                run('owner', 'bad password!!', f'192.0.2.{i}')
            self.assertEqual(run('owner', PW, '198.51.100.8'), 'throttled')       # distributed guessing slowed
            fails = self._sql("SELECT COUNT(*) FROM pp_audit WHERE action = 'auth.login.failed'")[0][0]
            self.assertGreaterEqual(fails, 40)
            details = ' '.join(r[0] for r in self._sql("SELECT detail FROM pp_audit WHERE action LIKE 'auth.%'"))
            self.assertNotIn('bad password', details)
            self.assertNotIn('nobody', details)                                    # attempted names are not stored

    def test_client_address_behind_trusted_proxy(self):
        self.assertEqual(config.client_address('10.0.0.2', '203.0.113.5'), '10.0.0.2')   # not trusted: peer
        with patch.dict(os.environ, {'PRINTPORT_TRUSTED_PROXIES': '10.0.0.0/24, 172.18.0.1'}):
            self.assertEqual(config.client_address('10.0.0.2', '203.0.113.5'), '203.0.113.5')
            self.assertEqual(config.client_address('10.0.0.2', '198.51.100.1, 203.0.113.5, 172.18.0.1'), '203.0.113.5')
            self.assertEqual(config.client_address('10.0.0.2', 'garbage'), '10.0.0.2')
            self.assertEqual(config.client_address('192.0.2.1', '203.0.113.5'), '192.0.2.1')  # spoofed header ignored

    def test_csrf_on_every_changing_route_and_no_anonymous_access(self):
        with TestClient(app, base_url=ORIGIN) as c:
            anon = TestClient(app, base_url=ORIGIN)
            self._setup(c)
            fill = lambda p: re.sub(r'\{[^}]+\}', 'x', p)   # noqa: E731
            routes = [(m, fill(r.path)) for r in app.routes if isinstance(r, APIRoute) for m in r.methods if m != 'HEAD']
            from services.printport import api_native
            routes += [(m, '/api/printport/v1' + fill(r.path)) for r in api_native.api.routes if isinstance(r, APIRoute)
                       for m in r.methods if m in ('POST', 'PUT', 'PATCH', 'DELETE')]
            routes += [('POST', '/api/v1/spool'), ('PATCH', '/api/v1/spool/1'), ('DELETE', '/api/v1/spool/1'),
                       ('POST', '/api/printport/v1/usage')]
            checked = 0
            for method, path in routes:
                if method in ('POST', 'PUT', 'PATCH', 'DELETE'):
                    for headers in ({}, {'X-Printport-Request': '1'}, {'Origin': 'https://evil.example', 'X-Printport-Request': '1'}, {'Origin': ORIGIN}):
                        r = c.request(method, path, headers=headers, json={})
                        self.assertEqual(r.status_code, 403, f'{method} {path} {headers}: {r.status_code}')
                    checked += 1
                if path in api_system.PUBLIC_GET or (method, path) in (('GET', '/'),) or path.startswith('/static/') \
                        or path in api_system.PUBLIC_POST or path in ('/favicon.svg',):
                    continue
                r = anon.request(method, path, headers=W, json={})
                self.assertEqual(r.status_code, 401, f'anonymous {method} {path}: {r.status_code}')
            self.assertGreater(checked, 70)
            # camera stream and printer data need a session too (there are no WebSocket endpoints)
            for p in ('/api/camera/stream', '/api/camera/snapshot', '/api/printer/dashboard', '/api/uploads/' + 'a' * 64):
                self.assertEqual(anon.get(p).status_code, 401, p)
            self.assertFalse([r for r in app.routes if type(r).__name__ == 'APIWebSocketRoute'])
            self.assertEqual(anon.get('/', follow_redirects=False).status_code, 303)

    def test_api_tokens_are_scoped_and_never_open_the_app(self):
        with TestClient(app, base_url=ORIGIN) as c:
            self._setup(c)
            r = c.post('/api/tokens', json={'name': 'reader', 'scopes': ['inventory:read']}, headers=W)
            self.assertEqual(r.status_code, 201, r.text)
            tok = {'Authorization': 'Bearer ' + r.json()['token']}
            t = TestClient(app, base_url=ORIGIN)
            self.assertEqual(t.get('/api/v1/spool', headers=tok).status_code, 200)
            self.assertEqual(t.post('/api/v1/vendor', json={'name': 'X'}, headers=tok).status_code, 401)   # no write scope
            self.assertEqual(t.get('/api/printport/v1/printers', headers=tok).status_code, 401)              # no printers scope
            for p in ('/api/inventory', '/api/ai/providers', '/api/tokens', '/api/auth/users', '/api/profiles'):
                self.assertEqual(t.get(p, headers=tok).status_code, 401, p)                                  # app needs a session
            self.assertEqual(t.get('/api/v1/spool', headers={'Authorization': 'Bearer ppt_bogus'}).status_code, 401)
            self.assertEqual(c.delete(f"/api/tokens/{r.json()['id']}", headers=W).status_code, 204)
            self.assertEqual(t.get('/api/v1/spool', headers=tok).status_code, 401)                           # revoked at once



class SetupRaceAndAdminCliTests(unittest.TestCase):
    setUp, tearDown, _sql = LocalAuthTests.setUp, LocalAuthTests.tearDown, LocalAuthTests._sql

    def test_one_setup_code_creates_exactly_one_administrator(self):
        with TestClient(app, base_url=ORIGIN):
            local = app.state.authorizer
            code = self.code_file.read_text().strip()

            async def both():
                return await asyncio.gather(local.setup(code, 'first', PW), local.setup(code, 'second', PW),
                                            return_exceptions=True)
            results = asyncio.run(both())
        self.assertEqual(sum(isinstance(r, dict) for r in results), 1, results)
        self.assertTrue(any(isinstance(r, PermissionError) for r in results), results)
        self.assertEqual(self._sql('SELECT COUNT(*) FROM pp_user')[0][0], 1)

    def test_import_refuses_password_in_url_and_unconfirmed_stdin(self):
        import io
        from services.printport import admin
        self.assertEqual(admin.main(['import-spoolman', '--source', 'postgresql://spoolman:synthetic-pw@db.example/spoolman']), 2)
        with patch('sys.stdin', io.StringIO('synthetic-pw\n')):
            self.assertEqual(admin.main(['import-spoolman', '--source', 'postgresql://spoolman@db.example/spoolman',
                                         '--source-password-stdin']), 2)

class TotpTests(unittest.TestCase):
    def test_rfc6238_vectors_drift_and_replay(self):
        secret = 'GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ'          # RFC 6238 SHA1 seed "12345678901234567890"  # gitleaks:allow (synthetic/example value, not a credential)
        for t, want in ((59, '94287082'), (1111111109, '07081804'), (1234567890, '89005924'), (2000000000, '69279037')):
            self.assertEqual(mfa.code_at(secret, t // 30, 8), want)
        now = 1_700_000_000
        code = mfa.code_at(secret, now // 30)
        self.assertEqual(mfa.verify(secret, code, now=now), now // 30)
        self.assertEqual(mfa.verify(secret, code, now=now + 30), now // 30)            # one step late is accepted
        self.assertIsNone(mfa.verify(secret, code, now=now + 61))                     # two steps late is not
        self.assertIsNone(mfa.verify(secret, code, last_counter=now // 30, now=now))  # never twice
        self.assertIsNone(mfa.verify(secret, '12345', now=now))
        uri = mfa.otpauth_uri('ABCDEF', 'owner@print.example')
        self.assertTrue(uri.startswith('otpauth://totp/Printport%3Aowner%40print.example?secret=ABCDEF&issuer=Printport'))
        codes = mfa.new_recovery_codes()
        self.assertEqual((len(codes), len(set(codes))), (10, 10))
        self.assertTrue(all(re.fullmatch(r'[2-9A-HJ-NP-Z]{4}(-[2-9A-HJ-NP-Z]{4}){3}', c) for c in codes))
        self.assertEqual(mfa.recovery_digest('u1', codes[0].lower().replace('-', ' ')), mfa.recovery_digest('u1', codes[0]))
        self.assertNotEqual(mfa.recovery_digest('u1', codes[0]), mfa.recovery_digest('u2', codes[0]))


class LocalMfaTests(unittest.TestCase):
    """Two-factor authentication end to end (isolated SQLite installation). The TOTP clock is frozen inside a
    30-second step, so a test never crosses a step boundary between generating and submitting a code."""
    _sql, _setup, _login = LocalAuthTests._sql, LocalAuthTests._setup, LocalAuthTests._login
    CLOCK0 = 1_700_000_005.0

    def setUp(self):
        LocalAuthTests.setUp(self)
        self._start_clock()

    def tearDown(self):
        self.clock_patch.stop()
        LocalAuthTests.tearDown(self)

    def _start_clock(self):
        import types
        self.clock = [self.CLOCK0]
        self.clock_patch = patch.object(mfa, 'time', types.SimpleNamespace(time=lambda: self.clock[0]))
        self.clock_patch.start()

    def _now_code(self, secret, offset=0):
        return mfa.code_at(secret, int((self.clock[0] + offset) // 30))

    def _enrol(self, c, password=PW):
        r = c.post('/api/auth/mfa/begin', json={'password': password}, headers=W)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.headers.get('cache-control'), 'no-store')
        secret = r.json()['secret'].replace(' ', '')
        self.assertIn('secret=' + secret, r.json()['uri'])
        return secret

    def test_enrolment_finished_elsewhere_is_not_replaced(self):
        """Two overlapping first-time enrolments: the one confirmed second must not replace the first authenticator,
        even when its own early check still saw MFA off (the check is repeated inside the write transaction)."""
        from services.printport import auth as pp_auth
        with TestClient(app, base_url=ORIGIN) as c:
            self._setup(c)
            secret = self._enrol(c)
            uid = self._sql("SELECT id FROM pp_user WHERE username = 'owner'")[0][0]
            # the other enrolment committed in the meantime
            self._sql('INSERT INTO pp_user_mfa (user_id, secret, enabled, last_counter, created_at, enabled_at, updated_at) '
                      "VALUES (:u, 'other-device', true, 0, 1, 1, 1)", {'u': uid})
            with patch.object(pp_auth.LocalAuthenticator, '_mfa_enabled', AsyncMock(return_value=False)):
                r = c.post('/api/auth/mfa/confirm', json={'code': self._now_code(secret)}, headers=W)
            self.assertEqual(r.status_code, 403, r.text)
            self.assertEqual(self._sql('SELECT secret FROM pp_user_mfa')[0][0], 'other-device', 'first authenticator kept')

    def test_enrolment_login_recovery_policy_and_reset(self):
        with TestClient(app, base_url=ORIGIN) as c:
            self._setup(c)
            # enrolment needs the password; nothing is stored until a code is confirmed
            self.assertEqual(c.post('/api/auth/mfa/begin', json={'password': 'wrong password!'}, headers=W).status_code, 403)
            secret = self._enrol(c)
            self.assertEqual(self._sql('SELECT COUNT(*) FROM pp_user_mfa')[0][0], 0)
            self.assertEqual(c.post('/api/auth/mfa/confirm', json={'code': '000000' if self._now_code(secret) != '000000' else '111111'}, headers=W).status_code, 403)
            other, _ = self._login('owner', PW)                     # a second session, ended by the change
            r = c.post('/api/auth/mfa/confirm', json={'code': self._now_code(secret)}, headers=W)
            self.assertEqual(r.status_code, 200, r.text)
            codes = r.json()['recovery_codes']
            self.assertEqual(len(codes), 10)
            self.assertEqual(other.get('/api/auth/mfa').status_code, 401)
            self.assertTrue(c.get('/api/auth/mfa').json()['enabled'])
            # at rest: the secret is encrypted, recovery codes are only digests
            stored = self._sql('SELECT secret FROM pp_user_mfa')[0][0]
            self.assertNotIn(secret, stored)
            self.assertTrue(stored.startswith('gAAAA'))
            digests = {r_[0] for r_ in self._sql('SELECT id FROM pp_recovery_code')}
            self.assertEqual(len(digests), 10)
            self.assertFalse(any(code_.replace('-', '') in d for code_ in codes for d in digests))

            # sign-in now needs the second step: the password alone gives no session
            fresh = TestClient(app, base_url=ORIGIN)
            r = fresh.post('/api/auth/login', json={'username': 'owner', 'password': PW}, headers=W)
            self.assertEqual((r.status_code, r.json()['mfa_required']), (200, True))
            self.assertNotIn('set-cookie', r.headers)
            ticket = r.json()['ticket']
            self.assertEqual(fresh.get('/api/inventory').status_code, 401)
            self.assertEqual(fresh.post('/api/auth/login/mfa', json={'ticket': ticket, 'code': '12345'}, headers=W).status_code, 401)
            self.assertEqual(fresh.post('/api/auth/login/mfa', json={'ticket': 'forged', 'code': self._now_code(secret)}, headers=W).status_code, 401)
            # the enrolment code (same step) cannot be replayed; the next step's code works
            self.assertEqual(fresh.post('/api/auth/login/mfa', json={'ticket': ticket, 'code': self._now_code(secret)}, headers=W).status_code, 401)
            r = fresh.post('/api/auth/login/mfa', json={'ticket': ticket, 'code': self._now_code(secret, 30)}, headers=W)
            self.assertEqual(r.status_code, 200, r.text)
            self.assertEqual(fresh.get('/api/auth/mfa').status_code, 200)
            self.assertEqual(fresh.post('/api/auth/login/mfa', json={'ticket': ticket, 'code': self._now_code(secret, 30)}, headers=W).status_code, 401)

            # a recovery code works exactly once
            r2 = TestClient(app, base_url=ORIGIN)
            t2 = r2.post('/api/auth/login', json={'username': 'owner', 'password': PW}, headers=W).json()['ticket']
            self.assertEqual(r2.post('/api/auth/login/mfa', json={'ticket': t2, 'code': codes[0].lower()}, headers=W).status_code, 200)
            r3 = TestClient(app, base_url=ORIGIN)
            t3 = r3.post('/api/auth/login', json={'username': 'owner', 'password': PW}, headers=W).json()['ticket']
            self.assertEqual(r3.post('/api/auth/login/mfa', json={'ticket': t3, 'code': codes[0]}, headers=W).status_code, 401)
            self.assertEqual(c.get('/api/auth/mfa').json()['recovery_codes_left'], 9)

            # throttling covers the second step: a ticket dies after 5 wrong codes
            r4 = TestClient(app, base_url=ORIGIN)
            t4 = r4.post('/api/auth/login', json={'username': 'owner', 'password': PW}, headers=W).json()['ticket']
            for _ in range(5):
                self.assertEqual(r4.post('/api/auth/login/mfa', json={'ticket': t4, 'code': '000001'}, headers=W).status_code, 401)
            self.assertIn('password again', r4.post('/api/auth/login/mfa', json={'ticket': t4, 'code': self._now_code(secret, 30)}, headers=W).json()['detail'])
            app.state.authorizer._failures.clear()

            # policy: requiring two-factor needs a step-up; an account without it is confined to setup
            self.assertEqual(c.put('/api/auth/policy', json={'require_mfa': True, 'password': PW, 'code': '000000'}, headers=W).status_code, 403)
            r = c.put('/api/auth/policy', json={'require_mfa': True, 'password': PW, 'code': codes[1]}, headers=W)
            self.assertEqual((r.status_code, r.json()), (200, {'require_mfa': True}), r.text)
            self.assertEqual(c.post('/api/auth/users', json={'username': 'helper', 'password': 'another long passphrase'}, headers=W).status_code, 201)
            h, r = self._login('helper', 'another long passphrase')
            self.assertTrue(r.json()['mfa_enroll_required'])
            self.assertEqual(h.get('/api/inventory').status_code, 403)
            self.assertEqual(h.get('/api/auth/users').status_code, 403)
            self.assertEqual(h.get('/', follow_redirects=False).headers['location'], '/login?enrol=1')
            self.assertTrue(h.get('/api/auth/session').json()['mfa_enroll_required'])
            self.assertEqual(h.post('/api/auth/mfa/disable', json={}, headers=W).status_code, 403)
            hs = self._enrol(h, 'another long passphrase')
            self.assertEqual(h.post('/api/auth/mfa/confirm', json={'code': self._now_code(hs)}, headers=W).status_code, 200)
            self.assertEqual(h.get('/api/auth/users').status_code, 200)
            # turning it off is refused while required
            self.assertEqual(h.post('/api/auth/mfa/disable', json={'password': 'another long passphrase', 'code': self._now_code(hs, 30)}, headers=W).status_code, 400)

            # administrator reset (lost phone and codes): helper's two-factor and sessions are removed
            hid = next(u['id'] for u in c.get('/api/auth/users').json()['users'] if u['username'] == 'helper')
            me = next(u['id'] for u in c.get('/api/auth/users').json()['users'] if u['username'] == 'owner')
            self.assertEqual(c.post(f'/api/auth/users/{me}/mfa-reset', headers=W).status_code, 400)   # not your own
            self.assertEqual(c.post(f'/api/auth/users/{hid}/mfa-reset', headers=W).status_code, 200)
            self.assertEqual(h.get('/api/auth/mfa').status_code, 401)
            self.assertFalse(next(u for u in c.get('/api/auth/users').json()['users'] if u['username'] == 'helper')['mfa'])

            # password change with two-factor needs a code too, and ends the other sessions
            self.assertEqual(c.post('/api/auth/password', json={'current': PW, 'password': 'a brand new passphrase'}, headers=W).status_code, 403)
            r = c.post('/api/auth/password', json={'current': PW, 'password': 'a brand new passphrase', 'code': codes[2]}, headers=W)
            self.assertEqual(r.status_code, 200, r.text)
            self.assertEqual(fresh.get('/api/auth/mfa').status_code, 401)

            # history shows the security events without secrets
            ev = c.get('/api/auth/history').json()['events']
            actions = {e['action'] for e in ev}
            for want in ('mfa.enable', 'auth.mfa.failed', 'mfa.recovery_used', 'auth.policy', 'mfa.reset', 'user.password', 'user.sessions.revoke'):
                self.assertIn(want, actions)
            blob = repr(ev)
            self.assertNotIn(secret, blob)
            self.assertFalse(any(code_ in blob for code_ in codes))
            # MFA routes are CSRF-protected like every other change
            for path in ('/api/auth/mfa/begin', '/api/auth/mfa/confirm', '/api/auth/mfa/disable', '/api/auth/mfa/recovery-codes'):
                self.assertEqual(c.post(path, json={}).status_code, 403, path)

    def test_cli_reset_mfa(self):
        from services.printport import admin
        with TestClient(app, base_url=ORIGIN) as c:
            self._setup(c)
            secret = self._enrol(c)
            self.assertEqual(c.post('/api/auth/mfa/confirm', json={'code': self._now_code(secret)}, headers=W).status_code, 200)
        with patch.dict(os.environ, {'PRINTPORT_DATABASE_URL': self.db}):
            self.assertEqual(admin.main(['reset-mfa', 'owner']), 0)
        self.assertEqual(self._sql('SELECT COUNT(*) FROM pp_user_mfa')[0][0], 0)
        self.assertEqual(self._sql('SELECT COUNT(*) FROM pp_recovery_code')[0][0], 0)
        self.assertEqual(self._sql('SELECT COUNT(*) FROM pp_session')[0][0], 0)
        self.assertEqual(self._sql("SELECT actor FROM pp_audit WHERE action = 'mfa.reset'")[0][0], 'printport-admin')


    def test_replacing_an_authenticator_needs_its_current_code(self):
        with TestClient(app, base_url=ORIGIN) as c:
            self._setup(c)
            secret = self._enrol(c)
            self.assertEqual(c.post('/api/auth/mfa/confirm', json={'code': self._now_code(secret)}, headers=W).status_code, 200)
            # the password alone (or with a wrong code) no longer starts a replacement
            self.assertEqual(c.post('/api/auth/mfa/begin', json={'password': PW}, headers=W).status_code, 403)
            self.assertEqual(c.post('/api/auth/mfa/begin', json={'password': PW, 'code': '000000' if self._now_code(secret, 30) != '000000' else '111111'},
                                    headers=W).status_code, 403)
            r = c.post('/api/auth/mfa/begin', json={'password': PW, 'code': self._now_code(secret, 30)}, headers=W)
            self.assertEqual(r.status_code, 200, r.text)
            self.assertEqual(r.headers.get('cache-control'), 'no-store')
            new = r.json()['secret'].replace(' ', '')
            self.assertEqual(c.post('/api/auth/mfa/confirm', json={'code': self._now_code(new)}, headers=W).status_code, 200)
            self.assertEqual(self._sql("SELECT COUNT(*) FROM pp_audit WHERE action = 'mfa.replace'")[0][0], 1)

    def test_password_reset_ends_a_pending_second_step(self):
        from services.printport import admin
        with TestClient(app, base_url=ORIGIN) as c:
            self._setup(c)
            secret = self._enrol(c)
            self.assertEqual(c.post('/api/auth/mfa/confirm', json={'code': self._now_code(secret)}, headers=W).status_code, 200)
            fresh = TestClient(app, base_url=ORIGIN)
            ticket = fresh.post('/api/auth/login', json={'username': 'owner', 'password': PW}, headers=W).json()['ticket']
            # the password is reset elsewhere (another process: the in-memory ticket is not cleared there)
            pw_file = Path(self.dir.name) / 'new-pw'
            pw_file.write_text('a completely new passphrase\n')
            with patch.dict(os.environ, {'PRINTPORT_DATABASE_URL': self.db}):
                self.assertEqual(admin.main(['reset-password', 'owner', '--password-file', str(pw_file)]), 0)
            r = fresh.post('/api/auth/login/mfa', json={'ticket': ticket, 'code': self._now_code(secret, 30)}, headers=W)
            self.assertEqual(r.status_code, 401, r.text)
            self.assertIn('password again', r.json()['detail'])
            self.assertNotIn('set-cookie', r.headers)

    def test_concurrent_disables_keep_an_active_administrator(self):
        if not self.db.startswith('postgresql'):
            self.skipTest('cross-connection race: PostgreSQL')
        from sqlalchemy.pool import NullPool
        with TestClient(app, base_url=ORIGIN) as c:
            self._setup(c)
        owner = self._sql("SELECT id FROM pp_user WHERE username = 'owner'")[0][0]

        async def race():
            e1, e2 = create_async_engine(self.db, poolclass=NullPool), create_async_engine(self.db, poolclass=NullPool)
            a1, a2 = auth.LocalAuthenticator(e1), auth.LocalAuthenticator(e2)     # two processes
            # Force the interleaving: both transactions read their account, then meet before the
            # last-administrator check (the timeout lets a serialised implementation continue).
            gate, arrived = asyncio.Event(), [0]
            for a in (a1, a2):
                def hold(orig):
                    async def _user(c, uid):
                        row = await orig(c, uid)
                        arrived[0] += 1
                        if arrived[0] >= 2:
                            gate.set()
                        try:
                            await asyncio.wait_for(gate.wait(), 2)
                        except asyncio.TimeoutError:
                            pass
                        return row
                    return _user
                a._user = hold(a._user)
            second = await a1.create_user('second', PW)
            out = await asyncio.gather(a1.set_disabled(second['id'], True, 'local:owner'),
                                       a2.set_disabled(owner, True, 'local:second'), return_exceptions=True)
            await e1.dispose(); await e2.dispose()
            return out
        for _ in range(3):
            results = asyncio.run(race())
            self.assertEqual(sum(isinstance(r, ValueError) for r in results), 1, results)
            self.assertGreaterEqual(self._sql("SELECT COUNT(*) FROM pp_user WHERE role = 'admin' AND disabled = false")[0][0], 1)
            self._sql("DELETE FROM pp_user WHERE username = 'second'")
            self._sql("UPDATE pp_user SET disabled = false")

@unittest.skipUnless(os.environ.get('PRINTPORT_TEST_PG'), 'PRINTPORT_TEST_PG not set')
class PostgresLocalMfaTests(LocalMfaTests):
    """The same two-factor tests on an isolated PostgreSQL database (production uses PostgreSQL).
    Several TestClients run separate event loops, so the engine is created without pooling here."""
    DB = 'pp_mfa_test'

    def setUp(self):
        from sqlalchemy.pool import NullPool
        from services.printport_inventory import engine as eng
        base = os.environ['PRINTPORT_TEST_PG'].rstrip('/')

        async def recreate():
            e = create_async_engine(base + '/postgres', isolation_level='AUTOCOMMIT')
            async with e.connect() as c:
                await c.execute(text(f'DROP DATABASE IF EXISTS {self.DB} WITH (FORCE)'))
                await c.execute(text(f'CREATE DATABASE {self.DB}'))
            await e.dispose()
        asyncio.run(recreate())
        LocalAuthTests.setUp(self)
        self.db = f'{base}/{self.DB}'
        self.pg = patch.dict(os.environ, {'PRINTPORT_DATABASE_URL': self.db})
        self.pool = patch.object(eng, 'create_async_engine', lambda url, **kw: create_async_engine(url, poolclass=NullPool))
        self.pg.start(); self.pool.start()
        self._start_clock()

    def tearDown(self):
        self.clock_patch.stop()
        self.pool.stop(); self.pg.stop()
        LocalAuthTests.tearDown(self)


if __name__ == '__main__':
    unittest.main()
