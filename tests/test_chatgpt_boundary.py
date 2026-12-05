"""A ChatGPT plan serves only the person who authorized it (OpenAI Sign in with ChatGPT Terms, section 3.1).

Application access and AI authorization are separate: no-login mode keeps the app open, but a plan is used only
for requests made by its owner in a securely authenticated context. Covers routing, fallback, explicit choice,
the token hand-out (where renewal happens), caching, connecting/reconnecting, password resets, the summary shown
to other people, API tokens and no-login mode (anonymous, personal sign-in, administrator unlock)."""
import asyncio
import os
import time
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from services.printport import ai, ai_identity, auth as pp_auth, chatgpt_auth
from services.printport.app import app
from tests import test_local_auth as tla
from tests import test_ai_providers as tap

ORIGIN, W = tla.ORIGIN, tla.W
OTHER_PW = 'another long password'


class BoundaryTests(tap.RouterEnv):
    """Owner 'owner' authorized the plan; 'other' is a second administrator of the same installation. One client;
    signing in again switches the person (a second TestClient would run the app's shutdown when it closes)."""

    def setUp(self):
        super().setUp()
        asyncio.run(pp_auth.LocalAuthenticator(app.state.native.engine).create_user('other', OTHER_PW))
        self.route(default_provider=self.gpt['id'], fallbacks=[self.local['id']])
        self.refreshes = []

        async def refresh(manager, provider_id, rec, persist_failure=True):
            self.refreshes.append(provider_id)
            raise AssertionError('a refresh must not happen in these tests')
        self.patches.append(patch.object(chatgpt_auth.TokenManager, 'refresh', refresh))
        self.patches[-1].start()

    def sign_in(self, username, password):
        r = self.c.post('/api/auth/login', json={'username': username, 'password': password}, headers=W)
        self.assertEqual(r.status_code, 200, r.text)
        return self.c

    def other_client(self):
        return self.sign_in('other', OTHER_PW)

    def owner_again(self, password='correct horse battery'):
        return self.sign_in('owner', password)

    def token_for(self, person):
        async def run():
            ai_identity.set_identity(person)
            return await ai.AIClient(self.store())._chatgpt_token(self.provider(self.gpt['id']))
        return asyncio.run(run())

    def test_another_account_never_uses_the_plan(self):
        other = self.other_client()
        r = other.post('/api/ai/research/specs', headers=W, json={'manufacturer': 'ELEGOO', 'name': 'PLA+'})
        self.assertEqual(r.status_code, 200, r.text)
        meta = r.json()['meta']
        self.assertEqual(meta['provider'], 'Local Ollama')
        self.assertNotIn('ChatGPT plan', self.calls)
        self.assertIn('belongs to owner', str(meta['skipped']))
        # explicitly choosing the plan is refused, with no fallback and no call
        r = other.post('/api/ai/research/specs', headers=W, json={'manufacturer': 'ELEGOO', 'name': 'PETG',
                                                                  'provider_id': self.gpt['id']})
        self.assertEqual(r.status_code, 409)
        self.assertIn('belongs to owner', r.text)
        self.assertNotIn('ChatGPT plan', self.calls)
        # a refusal is about the person, not the provider: it is not paused for its owner
        self.assertIsNone(self.provider(self.gpt['id'])['paused'])
        self.owner_again()
        self.assertEqual(self.specs('PLA Basic').json()['meta']['provider'], 'ChatGPT plan')

    def test_token_released_only_to_its_owner(self):
        self.assertEqual(self.token_for(self.person('owner')), 'synthetic-access')
        for who in (self.person('other'), None, {'id': 'user:someone', 'name': 'x'},
                    {**self.person('owner'), 'cred': 'stale'}):
            with self.assertRaises(ai.AIError) as e:
                self.token_for(who)
            self.assertIn(e.exception.action, ('personal_sign_in', 'reconnect'))
        self.assertEqual(self.refreshes, [])

    def test_connections_without_owner_are_not_used(self):
        rec = chatgpt_auth.load(self.store(), self.gpt['id'])
        rec.pop('authorized_by')
        chatgpt_auth.save(self.store(), self.gpt['id'], rec, 'test')
        with self.assertRaises(ai.AIError) as e:
            self.token_for(self.person('owner'))
        self.assertEqual(e.exception.action, 'reconnect')
        self.assertTrue(self.provider(self.gpt['id'])['sign_in']['owner_missing'])
        self.assertEqual(self.specs('ASA').json()['meta']['provider'], 'Local Ollama')

    def test_cached_plan_results_are_personal(self):
        self.assertEqual(self.specs('Silk PLA').json()['meta']['provider'], 'ChatGPT plan')
        self.assertTrue(self.specs('Silk PLA').json()['cached'])                       # the owner gets their cache
        self.calls.clear()
        r = self.other_client().post('/api/ai/research/specs', headers=W,
                                     json={'manufacturer': 'ELEGOO', 'name': 'Silk PLA'})
        self.assertFalse(r.json()['cached'])
        self.assertEqual(r.json()['meta']['provider'], 'Local Ollama')
        self.assertEqual(self.calls, ['Local Ollama'])
        # results from shared providers are still reused by everyone
        r = self.other_client().post('/api/ai/research/specs', headers=W,
                                     json={'manufacturer': 'ELEGOO', 'name': 'Silk PLA'})
        self.assertTrue(r.json()['cached'])

    def test_summary_shows_the_owner_and_hides_their_account_from_others(self):
        mine = self.provider(self.gpt['id'])['sign_in']
        self.assertEqual((mine['yours'], mine['email'], mine['authorized_by']), (True, 'owner@example.com', {'name': 'owner'}))
        theirs = next(p for p in self.other_client().get('/api/ai/providers').json()['providers']
                      if p['id'] == self.gpt['id'])['sign_in']
        self.assertEqual((theirs['yours'], theirs['email'], theirs['authorized_by']), (False, None, {'name': 'owner'}))

    def test_connecting_needs_the_person_and_never_takes_over_someone_elses_plan(self):
        store = self.store()
        for person in (None, {}):
            with self.assertRaises(chatgpt_auth.ChatGPTAuthError) as e:
                asyncio.run(chatgpt_auth.start_sign_in(store, self.gpt['id'], ORIGIN, 'x', person=person))
            self.assertEqual(e.exception.code, 'person_required')
        with self.assertRaises(chatgpt_auth.ChatGPTAuthError) as e:
            asyncio.run(chatgpt_auth.start_sign_in(store, self.gpt['id'], ORIGIN, 'x', person=self.person('other')))
        self.assertEqual((e.exception.status, e.exception.code), (409, 'not_owner'))
        with self.assertRaises(chatgpt_auth.ChatGPTAuthError) as e:
            asyncio.run(chatgpt_auth.import_credential(store, self.gpt['id'], b'{}', 'x', person=self.person('other')))
        self.assertEqual(e.exception.code, 'not_owner')
        # a sign-in started by one person cannot be finished by another
        chatgpt_auth._pending['state-x'] = {'provider_id': self.gpt['id'], 'verifier': 'v', 'nonce': 'n', 'client_id': 'c',
                                            'expires': time.time() + 60, 'actor': 'x', 'owner': self.person('owner')}
        with self.assertRaises(chatgpt_auth.ChatGPTAuthError) as e:
            asyncio.run(chatgpt_auth.complete_sign_in(store, '?state=state-x&code=abc', 'x', person=self.person('other')))
        self.assertEqual(e.exception.code, 'not_owner')
        self.assertNotIn('state-x', chatgpt_auth._pending)                            # single use

    def test_password_reset_by_someone_else_unbinds_but_own_change_keeps_it(self):
        uid = self.person('owner')['id'].split(':', 1)[1]
        # the owner changes their own password: still theirs
        r = self.c.post('/api/auth/password', headers=W, json={'current': 'correct horse battery',
                                                               'password': 'correct horse battery 2'})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(self.specs('PLA Matte').json()['meta']['provider'], 'ChatGPT plan')
        # another administrator resets it, then signs in as the owner: the plan is not usable
        other = self.other_client()
        r = other.post(f'/api/auth/users/{uid}/password', headers=W, json={'password': 'chosen by someone else'})
        self.assertEqual(r.status_code, 200, r.text)
        c = self.owner_again('chosen by someone else')
        self.calls.clear()
        r = c.post('/api/ai/research/specs', headers=W, json={'manufacturer': 'ELEGOO', 'name': 'PLA Wood'})
        self.assertEqual(r.json()['meta']['provider'], 'Local Ollama')
        self.assertIn('changed or reset', str(r.json()['meta']['skipped']))
        self.assertNotIn('ChatGPT plan', self.calls)

    def test_api_tokens_cannot_reach_ai(self):
        r = self.c.post('/api/tokens', headers=W, json={'name': 'ext', 'scopes': ['inventory:read', 'inventory:write']})
        self.assertEqual(r.status_code, 201, r.text)
        tok = r.json()['token']
        self.c.post('/api/auth/logout', headers=W)
        for path in ('/api/ai/research/specs', '/api/ai/identify/photo'):
            r = self.c.post(path, json={}, headers={'Authorization': 'Bearer ' + tok, **W})
            self.assertEqual(r.status_code, 401, path)


class NoLoginBoundaryTests(unittest.TestCase):
    """No-login mode stays open for ordinary work; the plan needs its owner's personal sign-in (or unlock)."""
    setUp, tearDown = tla.LocalAuthTests.setUp, tla.LocalAuthTests.tearDown

    def test_open_app_and_personal_sign_in(self):
        from services.printport import api_ai
        with patch.dict(os.environ, {'PRINTPORT_AUTH': 'none'}), \
                TestClient(app, base_url=ORIGIN, client=('192.168.10.50', 5000)) as c:
            local = app.state.authorizer.local
            asyncio.run(local.create_user('owner', tla.PW))
            self.assertEqual(c.get('/api/inventory').status_code, 200)               # open without signing in
            s = c.get('/api/auth/session').json()
            self.assertEqual((s['person'], s['personal_sign_in']), (None, True))
            seen = []
            orig = api_ai._cached

            def spy(request, kind, h, *rest):                                         # the identity an AI request has
                seen.append(ai_identity.peek())
                return orig(request, kind, h, *rest)
            with patch.object(api_ai, '_cached', spy):
                c.post('/api/ai/research/specs', headers=W, json={'manufacturer': 'X', 'name': 'anonymous'})
                self.assertEqual(c.post('/api/auth/personal', headers=W,
                                        json={'username': 'owner', 'password': 'wrong password!!'}).status_code, 401)
                r = c.post('/api/auth/personal', headers=W, json={'username': 'owner', 'password': tla.PW})
                self.assertEqual(r.status_code, 200, r.text)
                self.assertIn(pp_auth.PERSONAL_COOKIE + '=', r.headers['set-cookie'])
                self.assertEqual(c.get('/api/auth/session').json()['person'], {'name': 'owner'})
                c.post('/api/ai/research/specs', headers=W, json={'manufacturer': 'X', 'name': 'personal'})
                # a personal sign-in grants no administration (the lock still applies)
                self.assertEqual(c.post('/api/tokens', headers=W,
                                        json={'name': 'x', 'scopes': ['inventory:read']}).status_code, 403)
                # nor does presenting the personal session in the administrator-unlock cookie
                import re as _re
                token = _re.search(pp_auth.PERSONAL_COOKIE + r'=([^;]+)', r.headers['set-cookie']).group(1)
                forged = TestClient(app, base_url=ORIGIN, client=('192.168.10.50', 5001))
                forged.cookies.set(pp_auth.ADMIN_COOKIE, token)
                self.assertEqual(forged.post('/api/tokens', headers=W,
                                             json={'name': 'x', 'scopes': ['inventory:read']}).status_code, 403)
                c.post('/api/auth/personal/end', headers=W)
                c.post('/api/ai/research/specs', headers=W, json={'manufacturer': 'X', 'name': 'signed out'})
            self.assertIsNone(seen[0])
            self.assertEqual(seen[1]['name'], 'owner')
            self.assertTrue(seen[1]['id'].startswith('user:') and seen[1]['cred'])
            self.assertIsNone(seen[2])


if __name__ == '__main__':
    unittest.main()
