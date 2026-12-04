"""Sign in with ChatGPT: Printport's own client and host identity, credential import,
token refresh/rotation, revocation and the Responses API inference path (OpenAI mocked)."""
import base64
import json
import time
import unittest
from unittest.mock import patch

import httpx
import jwt
from cryptography.hazmat.primitives.asymmetric import rsa

from services.printport import chatgpt_auth
from tests.test_products import ProductEnv, W

KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
JWK = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(KEY.public_key()))
JWK.update(kid='k1', alg='RS256', use='sig')
CLIENT = 'oaiapp_printporttest123'
DOC = {'issuer': 'https://auth.openai.com', 'authorization_endpoint': 'https://auth.openai.com/api/accounts/authorize',
       'token_endpoint': 'https://auth.openai.com/api/accounts/oauth/token',
       'revocation_endpoint': 'https://auth.openai.com/api/accounts/oauth/revoke',
       'jwks_uri': 'https://auth.openai.com/.well-known/jwks.json', 'grant_types_supported': ['authorization_code', 'refresh_token']}


def id_token(aud=CLIENT, sub='user-1', key=KEY, nonce=None):
    claims = {'iss': 'https://auth.openai.com', 'aud': aud, 'sub': sub, 'email': 'owner@example.test',
              'exp': int(time.time()) + 3600, 'iat': int(time.time())}
    if nonce:
        claims['nonce'] = nonce
    return jwt.encode(claims, key, algorithm='RS256', headers={'kid': 'k1'})


class FakeOpenAI:
    def __init__(self):
        self.calls, self.refresh_error, self.usage_limit, self.reject_format = [], None, False, False
        self.refreshes, self.forms, self.nonce = 0, [], None

    def __call__(self, req: httpx.Request) -> httpx.Response:
        self.calls.append(req)
        url = str(req.url)
        if url.endswith('/.well-known/openid-configuration'):
            return httpx.Response(200, json=DOC)
        if url.endswith('/jwks.json'):
            return httpx.Response(200, json={'keys': [JWK]})
        if url.endswith('/oauth/token'):
            form = dict(httpx.QueryParams(req.content.decode()))
            self.forms.append(form)
            if form['grant_type'] == 'authorization_code':
                if form['code'] != 'good-code' or not form.get('code_verifier') or form['redirect_uri'] != chatgpt_auth.RELAY_REDIRECT:
                    return httpx.Response(400, json={'error': 'invalid_grant'})
                return httpx.Response(200, json={'access_token': 'at-browser', 'refresh_token': 'rt-browser', 'expires_in': 3600,
                                                 'id_token': id_token(nonce=self.nonce), 'token_type': 'Bearer',
                                                 'scope': 'openid profile email offline_access resource.invoke chatgpt.tokens.use.direct'})
            if self.refresh_error:
                return httpx.Response(400, json={'error': self.refresh_error})
            self.refreshes += 1
            assert form['grant_type'] == 'refresh_token' and form['client_id'] == CLIENT and form['resource'] == chatgpt_auth.RESOURCE
            return httpx.Response(200, json={'access_token': f'at-{self.refreshes}', 'refresh_token': f'rt-{self.refreshes}',
                                             'expires_in': 3600, 'token_type': 'Bearer',
                                             'scope': 'openid profile email offline_access resource.invoke chatgpt.tokens.use.direct'})
        if url.endswith('/oauth/revoke'):
            return httpx.Response(200)
        if url.endswith('/v1/models'):
            # The real Sign in with ChatGPT shape: a "models" array (not "data"), in priority order.
            # Values mirror the live response for a Pro account; unrelated fields are kept so parsing ignores them.
            extra = {'base_instructions': 'You are Codex…', 'context_window': 272000, 'supported_in_api': True,
                     'supported_reasoning_levels': [{'effort': 'low'}], 'use_responses_lite': True}
            return httpx.Response(200, json={'models': [
                {'slug': 'cyber-first', 'display_name': 'Daybreak Blue', 'visibility': 'list', 'priority': 1,
                 'input_modalities': ['text', 'image'], 'model_specialty': 'cyber', **extra},
                {'slug': 'gpt-text-only', 'display_name': 'Text Only', 'visibility': 'list', 'priority': 2,
                 'input_modalities': ['text'], 'model_specialty': None, **extra},
                {'slug': 'gpt-6.2-sol', 'display_name': 'GPT-6.2-Sol', 'visibility': 'list', 'priority': 3,
                 'input_modalities': ['text', 'image'], 'model_specialty': None, **extra},
                {'slug': 'gpt-reserve', 'display_name': 'GPT-Reserve', 'visibility': 'hide', 'priority': 4,
                 'input_modalities': ['text', 'image'], 'model_specialty': None, **extra},
            ]})
        if url.endswith('/v1/responses'):
            body = json.loads(req.content)
            if self.reject_format and 'text' in body:
                return httpx.Response(400, json={'error': {'message': 'Unsupported parameter: text.format'}})
            if self.usage_limit:
                ev = {'type': 'response.failed', 'response': {'error': {'code': 'subscription_sharing_usage_limit_exceeded'}}}
                return httpx.Response(200, text=f'data: {json.dumps(ev)}\n\n', headers={'Content-Type': 'text/event-stream'})
            user = body['input'][0]['content'][0]['text']
            answer = {'color': 'red'} if 'colour of this image' in user else {
                'is_filament': True, 'manufacturer': 'ELEGOO', 'name': 'PLA+', 'material': 'PLA', 'color_name': 'Galaxy Purple',
                'color_hex': None, 'diameter_mm': 1.75, 'net_weight_g': 1000, 'spool_weight_g': None, 'nozzle_temp_min': 205,
                'nozzle_temp_max': 230, 'bed_temp_min': 55, 'bed_temp_max': 65, 'barcode': None, 'confidence': {}, 'evidence': []}
            text = json.dumps(answer)
            evs = [{'type': 'response.created'}, {'type': 'response.output_text.delta', 'delta': text[:20]},
                   {'type': 'response.output_text.delta', 'delta': text[20:]}, {'type': 'response.completed', 'response': {'output': []}}]
            return httpx.Response(200, text=''.join(f'data: {json.dumps(e)}\n\n' for e in evs),
                                  headers={'Content-Type': 'text/event-stream', 'x-oai-request-id': 'req-oai-1'})
        return httpx.Response(404)


class ChatGPTSignInTests(ProductEnv):
    def setUp(self):
        super().setUp()
        self.fake = FakeOpenAI()
        real = httpx.AsyncClient

        def client(*a, **kw):
            kw.pop('transport', None)
            return real(*a, transport=httpx.MockTransport(self.fake), **kw)
        # One patch of httpx.AsyncClient (chatgpt_auth and ai share the module); the app's own
        # long-lived client was created before this and stays real.
        self.patches = [patch.object(httpx, 'AsyncClient', client),
                        patch('services.printport.ai.check_resolved', lambda *a, **k: None)]
        for p in self.patches:
            p.start()
        chatgpt_auth._discovery.clear()
        r = self.c.post('/api/ai/providers', headers=W, json={'name': 'ChatGPT plan', 'kind': 'chatgpt', 'model': 'gpt-6.2-sol',
                                                              'vision_model': 'gpt-6.2-sol'})
        self.assertEqual(r.status_code, 201, r.text)
        self.pid = r.json()['id']
        self.assertEqual(r.json()['base_url'], 'https://api.openai.com/v1')
        self.assertFalse(r.json()['sign_in']['connected'])

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        super().tearDown()

    def credential(self, **over):
        host = self.c.get('/api/ai/chatgpt/methods').json()['host_id']
        rec = {'format': 'printport-chatgpt-credential', 'version': 1, 'issuer': 'https://auth.openai.com', 'client_id': CLIENT,
               'ext_agent_host_id': host, 'id_token': id_token(), 'access_token': 'at-0', 'refresh_token': 'rt-0',
               'token_type': 'Bearer', 'expires_in': 3600, 'saved_at_epoch': time.time(),
               'scopes': ['chatgpt.tokens.use.direct', 'email', 'offline_access', 'openid', 'profile', 'resource.invoke']}
        rec.update(over)
        return json.dumps(rec).encode()

    def upload(self, body):
        return self.c.post(f'/api/ai/providers/{self.pid}/chatgpt/credential', content=body,
                           headers={**W, 'Content-Type': 'application/json'})

    def test_methods_report_device_flow_unavailable_and_detect_it_when_advertised(self):
        m = {x['method']: x for x in self.c.get('/api/ai/chatgpt/methods').json()['methods']}
        self.assertTrue(m['browser']['available'] and m['transfer']['available'])
        self.assertFalse(m['device']['available'])
        self.assertIn('no device authorization grant', m['device']['detail'])
        self.assertTrue(chatgpt_auth.device_authorization_available(
            {**DOC, 'device_authorization_endpoint': 'https://auth.openai.com/device',
             'grant_types_supported': DOC['grant_types_supported'] + [chatgpt_auth.DEVICE_GRANT]}))

    def test_host_id_is_persistent_and_helper_carries_printport_identity(self):
        host = self.c.get('/api/ai/chatgpt/methods').json()['host_id']
        self.assertTrue(host.startswith('urn:uuid:'))
        self.assertEqual(self.c.get('/api/ai/chatgpt/methods').json()['host_id'], host)
        script = self.c.get(f'/api/ai/providers/{self.pid}/chatgpt/helper').text
        self.assertIn(f"HOST_ID = '{host}'", script)
        self.assertIn("CLIENT_ID = 'dynamic_agent_client'", script)            # first sign-in registers Printport
        self.assertNotIn('__HOST_ID__', script)
        compile(script, 'helper', 'exec')
        self.assertIn("127.0.0.1", script)
        self.assertNotIn('backend-api', script)                                  # only the documented public API

    def test_import_validates_identity_scopes_and_signature(self):
        self.assertEqual(self.upload(self.credential(ext_agent_host_id='urn:uuid:other')).status_code, 400)
        self.assertEqual(self.upload(self.credential(scopes=['openid', 'email'])).status_code, 400)
        self.assertEqual(self.upload(self.credential(client_id='dynamic_agent_client')).status_code, 400)
        other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.assertEqual(self.upload(self.credential(id_token=id_token(key=other))).status_code, 400)
        self.assertEqual(self.upload(self.credential(id_token=id_token(aud='oaiapp_someoneelse'))).status_code, 400)
        self.assertEqual(self.upload(b'not json').status_code, 400)
        self.assertEqual(self.c.post(f'/api/ai/providers/{self.pid}/chatgpt/credential', content=self.credential()).status_code, 403)
        # nothing is stored when the immediate rotation fails
        self.fake.refresh_error = 'invalid_grant'
        self.assertEqual(self.upload(self.credential()).status_code, 401)
        self.assertIsNone(chatgpt_auth.load(self.app_store(), self.pid))
        self.fake.refresh_error = None
        r = self.upload(self.credential())
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual((r.json()['email'], r.json()['client_id']), ('owner@example.test', CLIENT))
        # the uploaded file's refresh token was rotated away at once, so a leftover copy is useless
        rec = chatgpt_auth.load(self.app_store(), self.pid)
        self.assertEqual((rec['access_token'], rec['refresh_token'], rec['method']), ('at-1', 'rt-1', 'file'))
        listing = self.c.get('/api/ai/providers').text
        for secret in ('at-0', 'rt-0', 'eyJ'):
            self.assertNotIn(secret, listing)
            self.assertNotIn(secret, r.text)
        # a different account cannot silently replace the connected one
        self.assertEqual(self.upload(self.credential(id_token=id_token(sub='user-2'))).status_code, 409)
        # helper now reuses Printport's issued client ID for returning sign-in
        self.assertIn(f"CLIENT_ID = '{CLIENT}'", self.c.get(f'/api/ai/providers/{self.pid}/chatgpt/helper').text)

    def test_concurrent_import_by_someone_else_is_not_overwritten(self):
        from unittest.mock import patch as _patch
        store = self.app_store()
        orig = chatgpt_auth.TokenManager.refresh

        async def refresh_while_another_person_connects(manager, provider_id, rec, **kw):
            out = await orig(manager, provider_id, rec, **kw)
            chatgpt_auth.save(store, provider_id, {**out, 'authorized_by': {'id': 'user:someone-else', 'name': 'other'}}, 'other')
            return out
        with _patch.object(chatgpt_auth.TokenManager, 'refresh', refresh_while_another_person_connects):
            r = self.upload(self.credential())
        self.assertEqual(r.status_code, 409, r.text)
        self.assertEqual(chatgpt_auth.authorized_by(chatgpt_auth.load(store, self.pid))['id'], 'user:someone-else')

    def test_inference_via_responses_api_with_refresh_and_rotation(self):
        self.assertEqual(self.upload(self.credential()).status_code, 200)    # import rotates: refreshes == 1
        rec = chatgpt_auth.load(self.app_store(), self.pid)
        rec['expires_at'] = time.time() + 30                                  # about to expire: refresh first
        chatgpt_auth.save(self.app_store(), self.pid, rec, 'test')
        img = super().upload()
        r = self.c.post('/api/ai/test', headers=W, json={'provider_id': self.pid, 'images': [img]})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()['proposal']['color_name'], 'Galaxy Purple', r.json())
        self.assertEqual(self.fake.refreshes, 2)
        call = next(c for c in self.fake.calls if str(c.url).endswith('/v1/responses'))
        body = json.loads(call.content)
        self.assertEqual((body['store'], body['stream']), (False, True))
        self.assertTrue(body['instructions'])
        self.assertEqual(body['input'][0]['content'][1]['type'], 'input_image')
        self.assertEqual(r.json()['meta']['request_id'], 'req-oai-1')         # OpenAI's request ID is kept
        self.assertNotIn('temperature', body)
        self.assertEqual(call.headers['authorization'], 'Bearer at-2')
        rec = chatgpt_auth.load(self.app_store(), self.pid)
        self.assertEqual((rec['access_token'], rec['refresh_token']), ('at-2', 'rt-2'))     # rotated together
        # no refresh while the token is fresh
        self.c.post('/api/ai/test', headers=W, json={'provider_id': self.pid, 'images': [img]})
        self.assertEqual(self.fake.refreshes, 2)
        # models: only those listed for the account; diagnostics include a real vision probe
        self.assertEqual(self.c.get(f'/api/ai/providers/{self.pid}/models').json()['models'], [
            {'id': 'cyber-first', 'name': 'Daybreak Blue', 'vision': True, 'specialty': 'cyber'},
            {'id': 'gpt-text-only', 'name': 'Text Only', 'vision': False, 'specialty': None},
            {'id': 'gpt-6.2-sol', 'name': 'GPT-6.2-Sol', 'vision': True, 'specialty': None}])
        d = self.c.post(f'/api/ai/providers/{self.pid}/test', headers=W).json()
        self.assertTrue(d['ok'], d)

    def test_json_schema_fallback_and_usage_limit(self):
        self.upload(self.credential())
        img = super().upload()
        self.fake.reject_format = True
        r = self.c.post('/api/ai/test', headers=W, json={'provider_id': self.pid, 'images': [img]})
        self.assertEqual(r.json()['proposal']['manufacturer'], 'ELEGOO')
        self.fake.reject_format, self.fake.usage_limit = False, True
        r = self.c.post('/api/ai/test', headers=W, json={'provider_id': self.pid, 'images': [img]}).json()
        self.assertFalse(r['ok'])
        self.assertIn('usage limit', r['error'])

    def test_revoked_refresh_requires_sign_in_and_disconnect_revokes(self):
        self.upload(self.credential())
        rec = chatgpt_auth.load(self.app_store(), self.pid)
        rec['expires_at'] = 0
        chatgpt_auth.save(self.app_store(), self.pid, rec, 'test')
        self.fake.refresh_error = 'invalid_grant'
        img = super().upload()
        r = self.c.post('/api/ai/test', headers=W, json={'provider_id': self.pid, 'images': [img]}).json()
        self.assertFalse(r['ok'])
        self.assertIn('sign in again', r['error'])
        self.assertTrue(self.c.get('/api/ai/providers').json()['providers'][0]['sign_in']['needs_sign_in'])
        d = self.c.post(f'/api/ai/providers/{self.pid}/chatgpt/disconnect', headers=W)
        self.assertEqual(d.status_code, 200, d.text)
        self.assertTrue(d.json()['revoked'])
        revoke = next(c for c in self.fake.calls if str(c.url).endswith('/oauth/revoke'))
        form = dict(httpx.QueryParams(revoke.content.decode()))
        self.assertEqual((form['token'], form['token_type_hint'], form['client_id']), ('rt-1', 'refresh_token', CLIENT))
        self.assertFalse(d.json()['provider']['sign_in']['connected'])
        self.assertIn(f"CLIENT_ID = '{CLIENT}'", self.c.get(f'/api/ai/providers/{self.pid}/chatgpt/helper').text)

    def test_disconnect_during_a_refresh_is_not_undone(self):
        from unittest.mock import patch as _patch
        self.upload(self.credential())
        store = self.app_store()
        rec = chatgpt_auth.load(store, self.pid)
        rec['expires_at'] = 0
        chatgpt_auth.save(store, self.pid, rec, 'test')
        orig = chatgpt_auth.discovery

        async def disconnect_while_openai_answers(*a, **kw):
            store.delete_secret(chatgpt_auth.secret_name(self.pid), 'owner')      # Disconnect wins the race
            return await orig(*a, **kw)
        img = super().upload()
        with _patch.object(chatgpt_auth, 'discovery', disconnect_while_openai_answers):
            r = self.c.post('/api/ai/test', headers=W, json={'provider_id': self.pid, 'images': [img]}).json()
        self.assertFalse(r['ok'])
        self.assertIsNone(chatgpt_auth.load(store, self.pid), 'the disconnected plan stays disconnected')

    def app_store(self):
        from services.printport.app import app
        return app.state.store



class BrowserSignInTests(ChatGPTSignInTests):
    """Continue with ChatGPT: verifier held by Printport, browser returns through 127.0.0.1."""
    test_methods_report_device_flow_unavailable_and_detect_it_when_advertised = None
    test_host_id_is_persistent_and_helper_carries_printport_identity = None
    test_import_validates_identity_scopes_and_signature = None
    test_inference_via_responses_api_with_refresh_and_rotation = None
    test_json_schema_fallback_and_usage_limit = None
    test_revoked_refresh_requires_sign_in_and_disconnect_revokes = None

    def start(self):
        r = self.c.post(f'/api/ai/providers/{self.pid}/chatgpt/start', headers=W)
        self.assertEqual(r.status_code, 200, r.text)
        url = httpx.URL(r.json()['authorize_url'])
        q = dict(url.params)
        self.fake.nonce = q['nonce']
        return q

    def callback(self, q, code='good-code', client=CLIENT, form='loopback'):
        params = f"code={code}&state={q['state']}&client_id={client}"
        if form == 'loopback':
            return f'{chatgpt_auth.RELAY_REDIRECT}?{params}'
        if form == 'hash':
            return f'#/settings/ai/chatgpt-return?{params}'
        if form == 'return':
            return f'https://print.example.test/#/settings/ai/chatgpt-return?{params}'
        return params

    def complete(self, cb):
        return self.c.post('/api/ai/chatgpt/complete', headers=W, json={'callback': cb})

    def test_start_builds_pkce_request_with_printport_identity(self):
        q = self.start()
        host = self.c.get('/api/ai/chatgpt/methods').json()['host_id']
        self.assertEqual((q['client_id'], q['ext_agent_host_id'], q['agent_name_hint']), ('dynamic_agent_client', host, 'Printport'))
        self.assertEqual((q['redirect_uri'], q['code_challenge_method'], q['response_type']), (chatgpt_auth.RELAY_REDIRECT, 'S256', 'code'))
        self.assertEqual(q['resource'], chatgpt_auth.RESOURCE)
        self.assertTrue({'offline_access', 'resource.invoke', 'chatgpt.tokens.use.direct'} <= set(q['scope'].split()))
        self.assertNotIn('code_verifier', q)
        # the state carries Printport's own origin (for the relay), never the verifier
        origin = base64.urlsafe_b64decode(q['state'].rsplit('.', 1)[1] + '==').decode()
        self.assertEqual(origin, 'http://printport.test:8080')
        self.assertNotEqual(q['client_id'], 'app_EMoamEEZ73f0CkXaXp7hrann')               # never the Codex client
        self.assertEqual(self.c.post(f'/api/ai/providers/{self.pid}/chatgpt/start').status_code, 403)   # CSRF

    def test_complete_exchanges_on_server_and_is_single_use(self):
        q = self.start()
        r = self.complete(self.callback(q, form='return'))
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual((r.json()['email'], r.json()['client_id'], r.json()['provider_id']), ('owner@example.test', CLIENT, self.pid))
        ex = self.fake.forms[-1]
        self.assertEqual((ex['grant_type'], ex['client_id'], ex['redirect_uri']), ('authorization_code', CLIENT, chatgpt_auth.RELAY_REDIRECT))
        self.assertEqual(base64.urlsafe_b64encode(__import__('hashlib').sha256(ex['code_verifier'].encode()).digest()).rstrip(b'=').decode(),
                         q['code_challenge'])
        rec = chatgpt_auth.load(self.app_store(), self.pid)
        self.assertEqual((rec['access_token'], rec['refresh_token'], rec['method']), ('at-browser', 'rt-browser', 'browser'))
        # replay of the same result is refused
        self.assertEqual(self.complete(self.callback(q)).status_code, 400)
        # returning sign-in reuses the issued client ID (no new registration)
        q2 = self.start()
        self.assertEqual(q2['client_id'], CLIENT)
        self.assertNotIn('agent_name_hint', q2)
        self.assertEqual(self.complete(self.callback(q2, form='query')).status_code, 200)
        q3 = self.start()                                                   # exactly what the page sends
        self.assertEqual(self.complete(self.callback(q3, form='hash')).status_code, 200)

    def _bare_provider(self):
        r = self.c.post('/api/ai/providers', headers=W, json={'name': 'ChatGPT plan 2', 'kind': 'chatgpt'})
        self.assertEqual(r.status_code, 201, r.text)
        return r.json()['id']

    def test_sign_in_and_test_fill_default_models_without_overriding_choices(self):
        # Signing in picks the first general model for text and the first image-capable one for photos.
        self.pid = self._bare_provider()
        q = self.start()
        r = self.complete(self.callback(q))
        self.assertEqual(r.status_code, 200, r.text)
        prov = r.json()['provider']
        self.assertEqual((prov['model'], prov['vision_model']), ('gpt-text-only', 'gpt-6.2-sol'))   # never the specialty one
        # A vision check uses the listed modalities, and Test passes end to end.
        d = self.c.post(f'/api/ai/providers/{self.pid}/test', headers=W).json()
        self.assertTrue(d['ok'], d)
        self.assertIn('Vision (test image)', [c['name'] for c in d['checks']])
        # The owner's choice stays, also after Test.
        self.c.patch(f'/api/ai/providers/{self.pid}', headers=W, json={'model': 'gpt-6.2-sol', 'vision_model': 'gpt-6.2-sol'})
        self.c.post(f'/api/ai/providers/{self.pid}/test', headers=W)
        prov = self.c.get('/api/ai/providers').json()['providers']
        prov = next(x for x in prov if x['id'] == self.pid)
        self.assertEqual((prov['model'], prov['vision_model']), ('gpt-6.2-sol', 'gpt-6.2-sol'))
        # A text-only model chosen for photos is reported, not silently accepted.
        self.c.patch(f'/api/ai/providers/{self.pid}', headers=W, json={'vision_model': 'gpt-text-only'})
        d = self.c.post(f'/api/ai/providers/{self.pid}/test', headers=W).json()
        vision = next(c for c in d['checks'] if c['name'] == 'Vision model')
        self.assertFalse(vision['ok'], d)

    def test_existing_signed_in_provider_gets_defaults_on_test(self):
        # A provider that signed in before discovery was fixed has no models: Test fills them in place,
        # keeping the session (no new sign-in, no new token exchange).
        self.pid = self._bare_provider()
        self.complete(self.callback(self.start()))
        self.c.patch(f'/api/ai/providers/{self.pid}', headers=W, json={'model': None, 'vision_model': None})
        exchanges = sum(1 for f in self.fake.forms if f.get('grant_type') == 'authorization_code')
        d = self.c.post(f'/api/ai/providers/{self.pid}/test', headers=W).json()
        self.assertTrue(d['ok'], d)
        prov = next(x for x in self.c.get('/api/ai/providers').json()['providers'] if x['id'] == self.pid)
        self.assertEqual((prov['model'], prov['vision_model']), ('gpt-text-only', 'gpt-6.2-sol'))
        self.assertEqual(sum(1 for f in self.fake.forms if f.get('grant_type') == 'authorization_code'), exchanges)

    def test_rejects_wrong_state_nonce_client_and_denied(self):
        q = self.start()
        self.assertEqual(self.complete(self.callback({**q, 'state': 'x' * 40})).status_code, 400)
        self.assertEqual(self.complete('http://127.0.0.1:1457/elsewhere?code=a&state=b').status_code, 400)
        self.assertEqual(self.complete('hello').status_code, 400)
        q = self.start()
        self.fake.nonce = 'someone-elses-nonce'
        self.assertEqual(self.complete(self.callback(q)).status_code, 400)
        self.assertIsNone(chatgpt_auth.load(self.app_store(), self.pid))
        q = self.start()
        self.assertEqual(self.complete(self.callback(q, client='app_codex_or_other')).status_code, 400)
        q = self.start()
        r = self.complete(f"{chatgpt_auth.RELAY_REDIRECT}?error=access_denied&state={q['state']}")
        self.assertEqual(r.status_code, 400)
        self.assertIn('cancelled', r.json()['detail'])
        q = self.start()
        self.assertEqual(self.complete(self.callback(q, code='bad-code')).status_code, 400)
        self.assertIsNone(chatgpt_auth.load(self.app_store(), self.pid))

    def test_tokens_never_appear_in_responses_audit_or_logs(self):
        import logging
        with self.assertLogs(level='DEBUG') as logs:
            logging.getLogger('printport.test').debug('capture start')
            q = self.start()
            done = self.complete(self.callback(q))
            img = ProductEnv.upload(self)
            bench = self.c.post('/api/ai/test', headers=W, json={'provider_id': self.pid, 'images': [img]})
            diag = self.c.post(f'/api/ai/providers/{self.pid}/test', headers=W)
        surfaces = [done.text, bench.text, diag.text, self.c.get('/api/ai/providers').text, self.c.get('/readyz').text,
                    self.c.get('/api/system/version').text, self.c.get('/api/ai/chatgpt/methods').text, '\n'.join(logs.output)]
        store = self.app_store()
        surfaces.append(json.dumps([dict(r) for r in store.query('SELECT * FROM audit')], default=str)
                        if hasattr(store, 'query') else '')
        for text in surfaces:
            for secret in ('at-browser', 'rt-browser', 'good-code', q['code_challenge'], 'eyJ'):
                self.assertNotIn(secret, text)

    def test_signin_app_downloads_are_session_only_and_whitelisted(self):
        apps = self.c.get('/api/ai/chatgpt/signin-apps').json()['apps']
        self.assertIsInstance(apps, list)
        self.assertEqual(self.c.get('/api/ai/chatgpt/signin-apps/../../secret.key').status_code, 404)
        self.assertEqual(self.c.get('/api/ai/chatgpt/signin-apps/plan9').status_code, 404)


class HelperFlowTests(ChatGPTSignInTests):
    # only the helper test here; the inherited tests already run in ChatGPTSignInTests
    test_methods_report_device_flow_unavailable_and_detect_it_when_advertised = None
    test_host_id_is_persistent_and_helper_carries_printport_identity = None
    test_import_validates_identity_scopes_and_signature = None
    test_inference_via_responses_api_with_refresh_and_rotation = None
    test_json_schema_fallback_and_usage_limit = None
    test_revoked_refresh_requires_sign_in_and_disconnect_revokes = None

    def test_helper_pkce_loopback_flow_writes_importable_credential(self):
        import io
        import os
        import stat
        import tempfile
        import types
        import urllib.parse
        import urllib.request
        real_urlopen = urllib.request.urlopen
        script = self.c.get(f'/api/ai/providers/{self.pid}/chatgpt/helper').text
        mod = types.ModuleType('helper')
        exec(compile(script, 'helper', 'exec'), mod.__dict__)
        seen = {}

        class Resp(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def urlopen(req, timeout=None):
            url = req if isinstance(req, str) else req.full_url
            if url.endswith('openid-configuration'):
                return Resp(json.dumps(DOC).encode())
            form = dict(urllib.parse.parse_qsl(req.data.decode()))
            seen['token'] = form
            challenge = base64.urlsafe_b64encode(__import__('hashlib').sha256(form['code_verifier'].encode()).digest()).rstrip(b'=').decode()
            assert challenge == seen['auth']['code_challenge']                     # PKCE S256 binds the exchange
            tok = jwt.encode({'iss': 'https://auth.openai.com', 'aud': CLIENT, 'sub': 'user-1', 'email': 'owner@example.test',
                              'nonce': seen['auth']['nonce'], 'exp': int(time.time()) + 3600}, KEY, algorithm='RS256', headers={'kid': 'k1'})
            return Resp(json.dumps({'access_token': 'at-h', 'refresh_token': 'rt-h', 'id_token': tok, 'expires_in': 3600,
                                    'token_type': 'Bearer', 'scope': ' '.join(chatgpt_auth.SCOPES)}).encode())

        def browser(url):
            q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))
            seen['auth'] = q
            cb = q['redirect_uri'] + '?' + urllib.parse.urlencode({'code': 'c0de', 'state': q['state'], 'client_id': CLIENT})
            import threading
            threading.Timer(0.2, lambda: urllib.request.urlopen(cb, timeout=5).read()).start()   # the real loopback server
            return True

        import webbrowser
        real_browser = webbrowser.open
        webbrowser.open = browser
        cwd = os.getcwd()
        with tempfile.TemporaryDirectory() as d:
            os.chdir(d)
            try:
                import urllib.request as ur
                orig = real_urlopen
                ur.urlopen = lambda req, timeout=None: (orig(req, timeout=timeout) if isinstance(req, str) and req.startswith('http://127.0.0.1')
                                                        else urlopen(req, timeout))
                mod.main()
            finally:
                ur.urlopen = orig
                webbrowser.open = real_browser
                os.chdir(cwd)
            path = os.path.join(d, 'printport-chatgpt-credential.json')
            self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
            with open(path, 'rb') as fh:
                raw = fh.read()
        a = seen['auth']
        self.assertEqual((a['client_id'], a['agent_name_hint'], a['code_challenge_method'], a['response_type']),
                         ('dynamic_agent_client', 'Printport', 'S256', 'code'))
        self.assertTrue(a['redirect_uri'].startswith('http://127.0.0.1:145'))
        self.assertEqual(a['ext_agent_host_id'], self.c.get('/api/ai/chatgpt/methods').json()['host_id'])
        self.assertEqual(set(a['scope'].split()), set(chatgpt_auth.SCOPES))
        self.assertEqual(a['resource'], 'https://api.openai.com/v1')
        t = seen['token']
        self.assertEqual((t['grant_type'], t['client_id'], t['redirect_uri'], t['resource']),
                         ('authorization_code', CLIENT, a['redirect_uri'], 'https://api.openai.com/v1'))
        r = self.upload(raw)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()['email'], 'owner@example.test')


if __name__ == '__main__':
    unittest.main()
