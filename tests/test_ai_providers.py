"""Anthropic Claude provider (official SDK against a mocked API) and the shared provider layer:
task routing, fallbacks with the billing guard, usage-limit pauses, history, statistics,
comparisons and cached specification research."""
import asyncio
import json
import time
import unittest
from unittest.mock import patch

import anthropic
import httpx2

from services.printport import ai, ai_anthropic, ai_router, identify
from services.printport.app import app
from tests.test_products import ProductEnv, W

KEY = 'sk-ant-api03-printporttestkey0123456789'
CAPS = {'image_input': {'supported': True}, 'structured_outputs': {'supported': True}, 'effort': {'supported': True}}
MODELS = [
    {'id': 'claude-opus-5-5', 'display_name': 'Claude Opus 5.5', 'capabilities': CAPS},
    {'id': 'claude-haiku-5-5', 'display_name': 'Claude Haiku 5.5', 'capabilities': CAPS},
    {'id': 'claude-text-old', 'display_name': 'Old text model',
     'capabilities': {'image_input': {'supported': False}, 'structured_outputs': {'supported': False},
                      'effort': {'supported': False}}},
]
IDENT = {'is_filament': True, 'manufacturer': 'SUNLU', 'name': 'PETG', 'material': 'PETG', 'color_name': 'Orange',
         'color_hex': None, 'diameter_mm': 1.75, 'net_weight_g': 1000, 'spool_weight_g': None, 'nozzle_temp_min': 230,
         'nozzle_temp_max': 250, 'bed_temp_min': 70, 'bed_temp_max': 85, 'barcode': None,
         'confidence': {'manufacturer': 'high', 'material': 'high'}, 'evidence': ['SUNLU PETG']}
SPECS = {'product_known': True, 'nozzle_temp_min': 205, 'nozzle_temp_max': 230, 'bed_temp_min': 55, 'bed_temp_max': 65,
         'density_g_cm3': 1.24, 'diameter_mm': 1.75, 'net_weight_g': 1000, 'spool_weight_g': None, 'drying_temp_c': 50,
         'drying_hours': 6, 'max_volumetric_speed_mm3_s': None, 'confidence': {'density_g_cm3': 'high'}, 'notes': None}


class FakeAnthropic:
    """The Claude API as the SDK sees it: paginated Models API and the Messages API."""

    def __init__(self):
        self.mode, self.messages, self.headers, self.model_pages = 'ok', [], [], 0

    def __call__(self, req: httpx2.Request) -> httpx2.Response:
        self.headers.append(dict(req.headers))
        rid = {'request-id': 'req_test_123'}
        if req.url.path == '/v1/models':
            self.model_pages += 1
            after = req.url.params.get('after_id')
            page = MODELS[:2] if not after else MODELS[2:]
            data = [{'type': 'model', 'created_at': '2026-01-01T00:00:00Z', 'max_input_tokens': 1000000,
                     'max_tokens': 128000, **m} for m in page]
            return httpx2.Response(200, json={'data': data, 'has_more': not after, 'first_id': data[0]['id'],
                                              'last_id': data[-1]['id']}, headers=rid)
        if req.url.path == '/v1/messages':
            body = json.loads(req.content)
            self.messages.append(body)
            if self.mode == 'rate':
                return httpx2.Response(429, headers={**rid, 'retry-after': '7'}, json={
                    'type': 'error', 'error': {'type': 'rate_limit_error', 'message': 'Number of requests exceeded'}})
            if self.mode == 'auth':
                return httpx2.Response(401, headers=rid, json={'type': 'error', 'error': {
                    'type': 'authentication_error', 'message': f'invalid x-api-key {KEY}'}})
            if self.mode == 'billing':
                return httpx2.Response(402, headers=rid, json={'type': 'error', 'error': {
                    'type': 'billing_error', 'message': 'Your credit balance is too low'}})
            if self.mode == 'overloaded':
                return httpx2.Response(529, headers=rid, json={'type': 'error', 'error': {
                    'type': 'overloaded_error', 'message': 'Overloaded'}})
            text = body['messages'][0]['content'][-1]['text']
            answer = {'color': 'red'} if 'colour of this image' in text else SPECS if text.startswith('Product:') else IDENT
            msg = {'id': 'msg_1', 'type': 'message', 'role': 'assistant', 'model': body['model'],
                   'content': [{'type': 'text', 'text': json.dumps(answer)}],
                   'stop_reason': 'refusal' if self.mode == 'refusal' else 'end_turn', 'stop_sequence': None,
                   'usage': {'input_tokens': 1234, 'output_tokens': 56}}
            return httpx2.Response(200, json=msg, headers=rid)
        return httpx2.Response(404, json={'type': 'error', 'error': {'type': 'not_found_error', 'message': 'nope'}})


class Env(ProductEnv):
    def setUp(self):
        super().setUp()
        self.fake = FakeAnthropic()

        def client(key, timeout):
            return anthropic.AsyncAnthropic(api_key=key, base_url=ai_anthropic.API_BASE, max_retries=0, timeout=timeout,
                                            http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(self.fake)))
        self.patches = [patch.object(ai_anthropic, '_client', client),
                        patch('services.printport.ai.check_resolved', lambda *a, **k: None)]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        super().tearDown()

    def store(self):
        return app.state.store

    def add(self, **body):
        r = self.c.post('/api/ai/providers', headers=W, json=body)
        self.assertEqual(r.status_code, 201, r.text)
        return r.json()

    def provider(self, pid):
        return next(p for p in self.c.get('/api/ai/providers').json()['providers'] if p['id'] == pid)

    def person(self, username='owner'):
        """The personal AI identity of a local account, exactly as a signed-in request resolves it."""
        from sqlalchemy import text
        from services.printport import auth as pp_auth

        async def q():
            async with app.state.native.engine.connect() as c:
                return (await c.execute(text('SELECT id, password_hash FROM pp_user WHERE username = :u'),
                                        {'u': username})).mappings().first()
        row = asyncio.run(q())
        return {'id': 'user:' + row['id'], 'name': username, 'cred': pp_auth.credential_generation(row['password_hash'])}

    def connect_chatgpt(self, pid, username='owner', **extra):
        """A stored ChatGPT connection authorized by ``username`` (fake, unexpired tokens; never sent anywhere)."""
        from services.printport import chatgpt_auth
        owner = self.person(username)
        rec = {'client_id': 'oaiapp_printporttest123', 'subject': 'sub-' + username, 'email': username + '@example.com',
               'access_token': 'synthetic-access', 'refresh_token': 'synthetic-refresh', 'expires_at': time.time() + 3600,
               'scopes': ['openid'], 'authorized_by': {'id': owner['id'], 'name': username, 'cred': owner['cred']}, **extra}
        chatgpt_auth.save(self.store(), pid, rec, 'test')
        return rec


class ProviderKeyAddressTests(Env):
    def test_a_failed_key_write_never_leaves_the_old_key_with_the_new_address(self):
        p = self.add(name='Gateway', kind='openai_compatible', base_url='https://ai.example.com/v1', api_key='old-key-1')
        from services.printport import ai
        name = ai.secret_name(p['id'])
        self.assertEqual(self.store().reveal_secret(name), 'old-key-1')

        def failing(*a, **k):
            raise RuntimeError('disk full')
        with patch.object(type(self.store()), 'set_secret', failing):
            with self.assertRaises(RuntimeError):
                self.c.patch(f'/api/ai/providers/{p["id"]}', headers=W,
                             json={'base_url': 'https://other.example.net/v1', 'api_key': 'new-key-2'})
        from urllib.parse import urlsplit
        host = urlsplit(self.store().get('integrations', p['id'])['config'].get('base_url') or '').hostname
        stored = self.store().reveal_secret(name)
        # whatever was saved, the old key is never stored alongside the new address
        self.assertFalse(host == 'other.example.net' and stored == 'old-key-1', (host, stored is not None))

    def test_clearing_the_key_with_an_address_change_never_leaves_the_old_key_with_the_new_address(self):
        p = self.add(name='Gateway', kind='openai_compatible', base_url='https://ai.example.com/v1', api_key='old-key-1')
        from urllib.parse import urlsplit
        from services.printport import ai
        name = ai.secret_name(p['id'])
        real, calls = type(self.store()).delete_secret, []

        def fail_after_the_row(store, *a, **k):        # the deletion fails if it runs after the address was saved
            calls.append(urlsplit(store.get('integrations', p['id'])['config'].get('base_url') or '').hostname)
            if calls[-1] == 'other.example.net':
                raise RuntimeError('disk full')
            return real(store, *a, **k)
        with patch.object(type(self.store()), 'delete_secret', fail_after_the_row):
            r = self.c.patch(f'/api/ai/providers/{p["id"]}', headers=W,
                             json={'base_url': 'https://other.example.net/v1', 'clear_key': True})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(calls[0], 'ai.example.com', 'the key was deleted only after the new address was saved')
        host = urlsplit(self.store().get('integrations', p['id'])['config'].get('base_url') or '').hostname
        self.assertEqual((host, self.store().reveal_secret(name)), ('other.example.net', None))


    def test_a_failed_key_write_on_a_name_change_leaves_the_provider_as_it_was(self):
        p = self.add(name='Gateway', kind='openai_compatible', base_url='https://ai.example.com/v1', api_key='old-key-1')
        name = ai.secret_name(p['id'])

        def failing(*a, **k):
            raise RuntimeError('disk full')
        with patch.object(type(self.store()), 'set_secret', failing):
            with self.assertRaises(RuntimeError):
                self.c.patch(f'/api/ai/providers/{p["id"]}', headers=W, json={'name': 'Renamed', 'api_key': 'new-key-2'})
        self.assertEqual((self.store().get('integrations', p['id'])['name'], self.store().reveal_secret(name)),
                         ('Gateway', 'old-key-1'))

    def test_a_failed_row_write_puts_the_previous_key_back(self):
        p = self.add(name='Gateway', kind='openai_compatible', base_url='https://ai.example.com/v1', api_key='old-key-1')
        name = ai.secret_name(p['id'])

        def failing(*a, **k):
            raise RuntimeError('disk full')
        with patch.object(type(self.store()), 'update', failing):
            with self.assertRaises(RuntimeError):
                self.c.patch(f'/api/ai/providers/{p["id"]}', headers=W, json={'name': 'Renamed', 'api_key': 'new-key-2'})
        self.assertEqual((self.store().get('integrations', p['id'])['name'], self.store().reveal_secret(name)),
                         ('Gateway', 'old-key-1'))

    def test_a_failed_new_key_on_an_address_change_restores_the_previous_address_and_key(self):
        p = self.add(name='Gateway', kind='openai_compatible', base_url='https://ai.example.com/v1', api_key='old-key-1')
        name = ai.secret_name(p['id'])
        real = type(self.store()).set_secret

        def refuse_new(store, secret, value, *a, **k):
            if value == 'new-key-2':
                raise RuntimeError('disk full')
            return real(store, secret, value, *a, **k)
        with patch.object(type(self.store()), 'set_secret', refuse_new):
            with self.assertRaises(RuntimeError):
                self.c.patch(f'/api/ai/providers/{p["id"]}', headers=W,
                             json={'name': 'Moved', 'base_url': 'https://other.example.net/v1', 'api_key': 'new-key-2'})
        row = self.store().get('integrations', p['id'])
        self.assertEqual((row['name'], row['config']['base_url'], self.store().reveal_secret(name)),
                         ('Gateway', 'https://ai.example.com/v1', 'old-key-1'))

    def test_a_request_holding_the_previous_provider_never_sends_the_new_key(self):
        p = self.add(name='Claude', kind='anthropic', api_key=KEY)          # no models: the test loads the catalogue
        name, store = ai.secret_name(p['id']), self.store()
        real, edits = self.fake.__call__, []

        def edit_during_catalogue(req):
            if req.url.path == '/v1/models' and not edits:
                # the owner's edit lands while the test waits for the catalogue (same order as update_provider)
                edits.append(1)
                store.delete_secret(name, 'test')
                row = store.get('integrations', p['id'])
                store.update('integrations', p['id'], {'config': {**row['config'], 'kind': 'openai_compatible',
                                                                  'base_url': 'https://other.example.net/v1'}},
                             'test', 'ai.provider.update')
                store.set_secret(name, 'new-key-2', 'test')
            return real(req)
        with patch.object(FakeAnthropic, '__call__', lambda fake, req: edit_during_catalogue(req)):
            r = self.c.post(f'/api/ai/providers/{p["id"]}/test', headers=W)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertFalse(r.json()['ok'])
        self.assertTrue(edits)
        sent = [h.get('authorization') for h in self.fake.headers]
        self.assertTrue(sent)
        self.assertEqual(set(sent), {f'Bearer {KEY}'})                     # never the replacement key

    def test_the_previous_destination_is_refused_after_an_address_change(self):
        p = self.add(name='Gateway', kind='openai_compatible', base_url='https://ai.example.com/v1', api_key='old-key-1')
        snapshot = ai.public(self.store(), self.store().get('integrations', p['id']))
        r = self.c.patch(f'/api/ai/providers/{p["id"]}', headers=W,
                         json={'base_url': 'https://other.example.net/v1', 'api_key': 'new-key-2'})
        self.assertEqual(r.status_code, 200, r.text)
        reached = []

        class NoNetwork:
            def __init__(self, *a, **k):
                reached.append(1)
                raise AssertionError('no request may be sent')
        with patch.object(ai.httpx, 'AsyncClient', NoNetwork):
            with self.assertRaises(ai.AIError) as caught:
                asyncio.run(ai.AIClient(self.store()).models(snapshot))
        self.assertEqual((caught.exception.status, reached), (409, []))


class AnthropicProviderTests(Env):
    def setUp(self):
        super().setUp()
        self.p = self.add(name='Claude', kind='anthropic', api_key=KEY)

    def test_api_key_is_encrypted_never_returned_and_billing_is_clear(self):
        self.assertEqual((self.p['kind'], self.p['billing'], self.p['base_url'], self.p['has_key']),
                         ('anthropic', 'api', 'https://api.anthropic.com', True))
        listing = self.c.get('/api/ai/providers').text
        self.assertNotIn(KEY, listing)
        self.assertNotIn(KEY.encode(), self.store().one('SELECT ciphertext FROM secrets')['ciphertext'])
        kinds = {k['kind']: k for k in self.c.get('/api/ai/providers').json()['kinds']}
        self.assertEqual(kinds['anthropic']['billing'], 'api')

    def test_model_discovery_pages_and_capabilities_with_defaults(self):
        r = self.c.get(f'/api/ai/providers/{self.p["id"]}/models').json()
        self.assertEqual([m['id'] for m in r['models']], ['claude-opus-5-5', 'claude-haiku-5-5', 'claude-text-old'])
        self.assertEqual(self.fake.model_pages, 2)                                  # followed has_more / after_id
        self.assertEqual([m['vision'] for m in r['models']], [True, True, False])
        self.assertEqual(r['models'][0]['name'], 'Claude Opus 5.5')
        self.assertEqual(r['defaults'], {'model': 'claude-opus-5-5', 'vision_model': 'claude-opus-5-5'})
        h = self.fake.headers[0]
        self.assertEqual(h['authorization'], f'Bearer {KEY}')                      # the stored key, explicitly
        self.assertIn('anthropic-version', h)

    def test_connection_and_vision_test_fills_defaults(self):
        d = self.c.post(f'/api/ai/providers/{self.p["id"]}/test', headers=W).json()
        self.assertTrue(d['ok'], d)
        self.assertIn('Vision (test image)', [c['name'] for c in d['checks']])
        p = self.provider(self.p['id'])
        self.assertEqual((p['model'], p['vision_model']), ('claude-opus-5-5', 'claude-opus-5-5'))
        # a text-only model chosen for photos is reported from its listed capabilities
        self.c.patch(f'/api/ai/providers/{self.p["id"]}', headers=W, json={'vision_model': 'claude-text-old'})
        d = self.c.post(f'/api/ai/providers/{self.p["id"]}/test', headers=W).json()
        self.assertFalse(next(c for c in d['checks'] if c['name'] == 'Vision model')['ok'], d)

    def test_multiple_images_structured_output_timing_and_tokens(self):
        self.c.patch(f'/api/ai/providers/{self.p["id"]}', headers=W, json={'model': 'claude-opus-5-5',
                                                                            'vision_model': 'claude-opus-5-5'})
        imgs = [self.upload(), self.upload((20, 200, 20))]
        r = self.c.post('/api/ai/test', headers=W, json={'provider_id': self.p['id'], 'images': imgs}).json()
        self.assertTrue(r['ok'], r)
        self.assertEqual((r['proposal']['manufacturer'], r['proposal']['material']), ('SUNLU', 'PETG'))
        self.assertEqual((r['meta']['input_tokens'], r['meta']['output_tokens'], r['meta']['billing']), (1234, 56, 'api'))
        body = self.fake.messages[-1]
        content = body['messages'][0]['content']
        self.assertEqual([c['type'] for c in content], ['image', 'image', 'text'])       # images before the question
        self.assertEqual(content[0]['source']['media_type'], 'image/jpeg')
        self.assertEqual(body['system'], identify.SYSTEM)
        self.assertEqual(body['output_config']['effort'], 'low')
        schema = body['output_config']['format']['schema']
        self.assertFalse(schema['additionalProperties'])
        self.assertIn('manufacturer', schema['properties']['confidence']['properties'])
        self.assertNotIn('temperature', body)
        row = ai_router.history(self.store(), 1)[0]
        self.assertEqual((row['task'], row['ok'], row['input_tokens'], row['output_tokens'], row['request_id']),
                         ('bench', True, 1234, 56, 'req_test_123'))

    def test_model_without_structured_outputs_gets_the_schema_in_the_prompt(self):
        r = self.c.post('/api/ai/research/specs', headers=W, json={
            'manufacturer': 'ELEGOO', 'name': 'PLA+', 'provider_id': self.p['id']})
        self.assertEqual(r.status_code, 200, r.text)
        self.c.patch(f'/api/ai/providers/{self.p["id"]}', headers=W, json={'model': 'claude-text-old'})
        r = self.c.post('/api/ai/research/specs', headers=W, json={
            'manufacturer': 'ELEGOO', 'name': 'PLA Basic', 'provider_id': self.p['id']})
        self.assertEqual(r.status_code, 200, r.text)
        body = self.fake.messages[-1]
        self.assertNotIn('output_config', body)
        self.assertIn('JSON schema', body['messages'][0]['content'][-1]['text'])
        self.assertEqual(r.json()['proposal']['density_g_cm3'], 1.24)

    def test_errors_are_mapped_paused_and_never_leak_the_key(self):
        self.c.patch(f'/api/ai/providers/{self.p["id"]}', headers=W, json={'model': 'claude-opus-5-5'})
        self.fake.mode = 'rate'
        r = self.c.post('/api/ai/research/specs', headers=W, json={'manufacturer': 'A', 'provider_id': self.p['id']})
        self.assertEqual(r.status_code, 429)
        st = ai_router.states(self.store())[self.p['id']]
        self.assertAlmostEqual(st['until'] - time.time(), 7, delta=3)                # the server's retry-after
        self.assertEqual(ai_router.history(self.store(), 1)[0]['code'], 'rate_limit')
        self.c.post(f'/api/ai/providers/{self.p["id"]}/resume', headers=W)
        self.fake.mode = 'auth'
        r = self.c.post('/api/ai/research/specs', headers=W, json={'manufacturer': 'B', 'provider_id': self.p['id']})
        self.assertEqual(r.status_code, 401)
        self.assertIn('rejected the API key', r.text)
        self.assertNotIn(KEY, r.text)
        self.assertNotIn(KEY, json.dumps(ai_router.history(self.store(), 10)))
        self.c.post(f'/api/ai/providers/{self.p["id"]}/resume', headers=W)
        self.fake.mode = 'billing'
        r = self.c.post('/api/ai/research/specs', headers=W, json={'manufacturer': 'C', 'provider_id': self.p['id']})
        self.assertEqual(r.status_code, 429)
        self.assertEqual(ai_router.states(self.store())[self.p['id']]['action'], 'limit')
        self.c.post(f'/api/ai/providers/{self.p["id"]}/resume', headers=W)
        self.fake.mode = 'refusal'
        r = self.c.post('/api/ai/research/specs', headers=W, json={'manufacturer': 'D', 'provider_id': self.p['id']})
        self.assertEqual(r.status_code, 422)
        self.fake.mode = 'overloaded'
        r = self.c.post('/api/ai/research/specs', headers=W, json={'manufacturer': 'E', 'provider_id': self.p['id']})
        self.assertEqual(r.status_code, 529)


class StrictSchemaTests(unittest.TestCase):
    def test_identification_schema_fits_structured_outputs(self):
        out = ai_anthropic.strict_schema(identify.SCHEMA)

        def walk(node):
            if isinstance(node, dict):
                self.assertFalse(isinstance(node.get('type'), list), node)
                if node.get('type') == 'object':
                    self.assertIs(node['additionalProperties'], False)
                for v in node.values():
                    walk(v)
            elif isinstance(node, list):
                for v in node:
                    walk(v)
        walk(out)
        conf = out['properties']['confidence']
        self.assertEqual(set(conf['properties']), {k for k in identify.FIELDS})
        self.assertEqual(out['properties']['diameter_mm'], {'anyOf': [{'type': 'number'}, {'type': 'null'}]})
        self.assertEqual(set(out['required']), set(identify.SCHEMA['required']))


class RouterEnv(Env):
    """Providers are scripted: each name answers or fails as the test says."""

    def setUp(self):
        super().setUp()
        self.gpt = self.add(name='ChatGPT plan', kind='chatgpt')
        self.connect_chatgpt(self.gpt['id'])
        self.claude = self.add(name='Claude', kind='anthropic', api_key=KEY, model='claude-opus-5-5')
        self.local = self.add(name='Local Ollama', kind='ollama', base_url='http://192.168.10.43:11434', model='qwen3-vl:8b', vision_model='qwen3-vl:8b')
        self.script, self.calls = {}, []

        async def complete(client, provider, system, user, schema, images=None):
            self.calls.append(provider['name'])
            outcome = self.script.get(provider['name'], 'ok')
            if isinstance(outcome, ai.AIError):
                raise outcome
            return dict(SPECS), {'provider_id': provider['id'], 'provider': provider['name'], 'kind': provider['kind'],
                                 'model': provider.get('model') or 'm', 'billing': ai.billing(provider['kind']),
                                 'elapsed_ms': 40, 'input_tokens': 10, 'output_tokens': 5}
        self.patches.append(patch.object(ai.AIClient, 'complete_json', complete))
        self.patches[-1].start()

    def route(self, **body):
        r = self.c.put('/api/ai/routing', headers=W, json=body)
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()['routing']

    def specs(self, name, **extra):
        return self.c.post('/api/ai/research/specs', headers=W, json={'manufacturer': 'ELEGOO', 'name': name, **extra})


class RouterTests(RouterEnv):
    def test_usage_limit_falls_back_to_ollama_never_to_billed_api(self):
        self.route(default_provider=self.gpt['id'], fallbacks=[self.claude['id'], self.local['id']])
        self.script['ChatGPT plan'] = ai.AIError(429, 'Your ChatGPT plan usage limit for apps is reached', action='limit',
                                                 code='subscription_sharing_usage_limit_exceeded')
        r = self.specs('PLA+')
        self.assertEqual(r.status_code, 200, r.text)
        meta = r.json()['meta']
        self.assertEqual((meta['provider'], meta['fallback']), ('Local Ollama', True))
        self.assertEqual(self.calls, ['ChatGPT plan', 'Local Ollama'])               # Claude (billed) never called
        self.assertIn('separately billed', json.dumps(meta['skipped']))
        paused = self.provider(self.gpt['id'])['paused']
        self.assertGreater(paused['until'], time.time() + ai_router.LIMIT_PAUSE - 60)
        # while paused, ChatGPT is skipped without a request
        self.calls.clear()
        self.assertEqual(self.specs('PLA Basic').json()['meta']['provider'], 'Local Ollama')
        self.assertEqual(self.calls, ['Local Ollama'])
        # resuming sends the next request to ChatGPT again; success keeps it unpaused
        self.script.pop('ChatGPT plan')
        self.c.post(f'/api/ai/providers/{self.gpt["id"]}/resume', headers=W)
        self.assertEqual(self.specs('Silk PLA').json()['meta']['provider'], 'ChatGPT plan')
        self.assertIsNone(self.provider(self.gpt['id'])['paused'])

    def test_never_falls_back_to_a_billed_provider(self):
        self.route(default_provider=self.gpt['id'], fallbacks=[self.claude['id']])
        self.script['ChatGPT plan'] = ai.AIError(503, 'unavailable', action='retry')
        r = self.specs('PETG')
        self.assertEqual(r.status_code, 503)
        self.assertNotIn('Claude', self.calls)
        # there is no setting that allows it
        self.assertEqual(self.c.put('/api/ai/routing', headers=W,
                                    json={'billed_fallback': {self.claude['id']: True}}).status_code, 400)
        # a billed provider first in the fallback list (no default) is still a fallback, never automatic
        self.route(default_provider=None, fallbacks=[self.claude['id'], self.local['id']])
        self.c.post(f'/api/ai/providers/{self.gpt["id"]}/resume', headers=W)
        self.calls.clear()
        self.specs('PETG CF')
        self.assertNotIn('Claude', self.calls)
        # an explicitly chosen billed default is used as chosen (no automatic switch involved)
        self.route(default_provider=self.claude['id'], fallbacks=[])
        self.assertEqual(self.specs('ABS').json()['meta']['provider'], 'Claude')

    def test_task_specific_provider_and_model(self):
        self.route(default_provider=self.gpt['id'],
                   tasks={'specs': {'provider': self.local['id'], 'model': 'qwen3:14b'}})
        meta = self.specs('ASA').json()['meta']
        self.assertEqual((meta['provider'], meta['model']), ('Local Ollama', 'qwen3:14b'))
        bad = self.c.put('/api/ai/routing', headers=W, json={'tasks': {'nonsense': {}}})
        self.assertEqual(bad.status_code, 400)
        bad = self.c.put('/api/ai/routing', headers=W, json={'default_provider': 'nope'})
        self.assertEqual(bad.status_code, 400)

    def test_explicit_provider_has_no_fallback(self):
        self.route(fallbacks=[self.local['id']])
        self.script['ChatGPT plan'] = ai.AIError(502, 'down', action='retry')
        r = self.specs('TPU', provider_id=self.gpt['id'])
        self.assertEqual(r.status_code, 502)
        self.assertEqual(self.calls, ['ChatGPT plan'])

    def test_named_provider_is_not_served_another_providers_cache(self):
        self.route(default_provider=self.local['id'])
        self.assertEqual(self.specs('PLA Matte').json()['meta']['provider'], 'Local Ollama')
        named = self.specs('PLA Matte', provider_id=self.gpt['id']).json()
        self.assertEqual((named['cached'], named['meta']['provider']), (False, 'ChatGPT plan'))
        self.assertTrue(self.specs('PLA Matte', provider_id=self.gpt['id']).json()['cached'])   # its own result
        self.assertTrue(self.specs('PLA Matte').json()['cached'])                               # unnamed: any usable

    def test_cache_history_and_statistics(self):
        self.route(default_provider=self.local['id'])
        first = self.specs('PLA+').json()
        again = self.specs('pla+ ').json()                                            # same product, normalised
        self.assertEqual((first['cached'], again['cached']), (False, True))
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.specs('PLA+', refresh=True).json()['cached'], False)
        hist = self.c.get('/api/ai/history?limit=10').json()['requests']
        self.assertEqual([h['cached'] for h in hist], [False, True, False])
        stats = self.c.get('/api/ai/stats').json()
        self.assertEqual((stats['totals']['requests'], stats['totals']['cache_hits']), (2, 1))
        g = stats['providers'][0]
        self.assertEqual((g['provider'], g['requests'], g['success_rate'], g['input_tokens']), ('Local Ollama', 2, 1.0, 20))

    def test_side_by_side_comparison_uses_identical_input(self):
        self.script['Claude'] = ai.AIError(429, 'Anthropic rate limit reached', action='retry', code='rate_limit')
        seen = []
        original = ai.AIClient.complete_json

        async def spy(client, provider, system, user, schema, images=None):
            seen.append((system, user))
            return await original(client, provider, system, user, schema, images)
        with patch.object(ai.AIClient, 'complete_json', spy):
            r = self.c.post('/api/ai/compare', headers=W, json={
                'providers': [{'provider_id': self.local['id']}, {'provider_id': self.gpt['id'], 'model': 'gpt-6-luna'},
                              {'provider_id': self.claude['id']}],
                'product': {'manufacturer': 'ELEGOO', 'name': 'PLA+'}})
        self.assertEqual(r.status_code, 200, r.text)
        d = r.json()
        self.assertEqual(len(set(seen)), 1)                                           # identical input
        self.assertEqual([x['ok'] for x in d['results']], [True, True, False])
        self.assertEqual(d['results'][1]['model'], 'gpt-6-luna')
        self.assertEqual(d['agreement']['density_g_cm3'], 'agree')                    # the answers agree; one failed
        self.assertNotIn(self.claude['id'], ai_router.states(self.store()))           # comparisons never pause
        hist = self.c.get('/api/ai/history?task=compare').json()['requests']
        self.assertEqual(len(hist), 3)
        self.assertEqual(self.c.post('/api/ai/compare', headers=W, json={
            'providers': [{'provider_id': self.local['id']}], 'product': {'name': 'x'}}).status_code, 400)


if __name__ == '__main__':
    unittest.main()
