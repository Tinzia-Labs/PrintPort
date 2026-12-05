"""Regression tests for the review findings that were reopened after verification against the current code: each
test fails on the revision before its fix."""
import asyncio
import tempfile
import os
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import httpx

from services.printport import live, research, webimport
from services.printport.developer import Activity
from tests.test_products import ProductEnv, W


class ResearchQuoteTests(unittest.TestCase):
    def test_a_weight_number_is_read_with_its_own_unit(self):
        self.assertFalse(research._quote_states('spool_weight', 1, 'Empty spool weight: 1 kg'))
        self.assertTrue(research._quote_states('spool_weight', 1000, 'Empty spool weight: 1 kg'))
        self.assertTrue(research._quote_states('weight', 250, 'Spool weight 250g'))
        self.assertFalse(research._quote_states('weight', 1000, 'Net weight 2.2 lbs'))
        self.assertFalse(research._quote_states('weight', 2.2, 'Net weight 2.2 lbs'))
        # "kg" somewhere else in the quote does not convert an unrelated gram number
        self.assertFalse(research._quote_states('weight', 250000, 'Spool 250 g, ships from the 5 kg warehouse box'))

    def test_a_negated_enclosure_quote_never_verifies_required(self):
        cases = [('An enclosure is not needed.', 'required', False), ('An enclosure is not needed.', 'not_needed', True),
                 ('An enclosure is required for ABS.', 'required', True), ('No enclosure required', 'required', False),
                 ('Enclosure recommended, not required', 'recommended', False),
                 ('Enclosure recommended, not required', 'not_needed', False),
                 ('Prints well on open printers', 'not_needed', False)]          # the quote must name the enclosure
        for quote, value, expected in cases:
            self.assertEqual(research._enum_supported('enclosure', value, quote), expected, (quote, value))


class WebImportParserTests(unittest.TestCase):
    def test_text_after_a_template_with_unclosed_elements_is_kept(self):
        p = webimport._Extract()
        p.feed('<template><p>hidden<li>also hidden</template><main><p>Nozzle 210 C</p><img src=x>Bed 60 C</main>')
        text = ' '.join(p.text) if isinstance(p.text, list) else str(p.text)
        self.assertIn('Nozzle 210 C', text)
        self.assertIn('Bed 60 C', text)
        self.assertNotIn('hidden', text)

    def test_no_cookie_is_sent_to_the_next_hop(self):
        seen = []

        def handler(req):
            seen.append(req.headers.get('cookie'))
            if req.url.path == '/a':
                return httpx.Response(302, headers={'Location': 'https://shop.example/b', 'Set-Cookie': 'sid=abc; Path=/'})
            return httpx.Response(200, headers={'Content-Type': 'text/html'}, text='<p>ok</p>')

        # Synthetic names only: the address checks (which resolve names) are replaced, so both hops reach the mock
        # transport and nothing is looked up or sent. The checks themselves are tested in test_ai_import.
        with patch.object(webimport, 'check_url', lambda url: url), \
                patch.object(webimport, 'PublicTransport', lambda inner: inner):
            asyncio.run(webimport._fetch('https://shop.example/a', httpx.MockTransport(handler)))
        self.assertEqual(seen, [None, None])


class LabelMatchIdentityTests(unittest.TestCase):
    def test_two_sizes_of_one_variant_are_two_candidates(self):
        from services.printport import labelmatch
        rows = [{'manufacturer': 'Example', 'name': 'PLA Blue', 'filament_id': 1, 'variant_id': 2, 'weight': w, 'gtin': g}
                for w, g in ((500, '4006381333931'), (1000, '4006381333948'))]
        refs = [c['ref'] for c in labelmatch._ofd_rows(rows)]
        self.assertNotEqual(refs[0], refs[1])


class LiveUnitIndexTests(unittest.TestCase):
    def test_reported_indices_with_gaps_are_kept(self):
        feeders = [{'kind': 'cfs', 'unit_index': 0, 'slots': [{'label': '1A'}]},
                   {'kind': 'cfs', 'unit_index': 2, 'slots': [{'label': '3A'}]},
                   {'kind': 'cfs', 'unit_index': 1, 'slots': [{'label': 'EXT', 'mount': 'external'}]}]
        units, slots = live.feeder_units(feeders, True)
        by_label = {s['label']: s['unit_index'] for s in slots}
        self.assertEqual(by_label['3A'], 2)
        holder = [u for u in units if u['kind'] == 'external-holder'][0]
        self.assertNotIn(holder['unit_index'], {0, 2})
        self.assertEqual(by_label['EXT'], holder['unit_index'])


class ActivityTemplateTests(unittest.TestCase):
    def test_only_route_words_are_kept(self):
        from fastapi import FastAPI
        app = FastAPI()
        app.get('/api/inventory/spool/{sid}')(lambda sid: None)
        a = Activity.__new__(Activity)
        a.learn_routes(app)
        self.assertEqual(a.template('/api/inventory/spool/12'), '/api/inventory/spool/{id}')
        # a lowercase word typed by a person (a name or search text) is not a route word
        self.assertEqual(a.template('/api/inventory/search/alice'), '/api/inventory/{value}/{value}')


class SmallFixTests(unittest.TestCase):
    def test_an_out_of_range_datetime_bound_is_a_value_error(self):
        from services.printport_inventory.core.database.utils import parse_datetime_filter_bound
        with self.assertRaises(ValueError):
            parse_datetime_filter_bound('0001-01-01T00:00:00+01:00', 'registered')

    def test_a_scan_sequence_broadcasts_each_new_answer(self):
        from services.printport_inventory.core.scanrelay import ScanRelay
        relay, t = ScanRelay(), datetime(2026, 1, 1, tzinfo=timezone.utc)
        answers = [relay.should_broadcast('04AA', 'r1', m, t + timedelta(seconds=i))
                   for i, m in enumerate([('spool', 7), ('filament', 7), ('spool', 7), ('spool', 7)])]
        self.assertEqual(answers, [True, True, True, False])

    def test_a_credential_file_without_issuer_is_refused(self):
        import json
        from services.printport_chatgpt import auth
        data = {'format': auth.APP.file_format, **{k: 'x' for k in ('ext_agent_host_id', 'id_token', 'access_token',
                                                                     'refresh_token')}, 'client_id': 'oaiapp_x'}
        with self.assertRaises(auth.ChatGPTAuthError) as cm:
            auth.parse_credential_file(json.dumps(data).encode(), 'printport.invalid')
        self.assertIn('not issued', str(cm.exception))

    def test_a_failed_cache_write_keeps_the_previous_file(self):
        from services.printport_inventory.core import filecache
        with tempfile.TemporaryDirectory() as d, patch.object(filecache, 'get_cache_dir', return_value=Path(d)):
            filecache.update_file('catalog.json', b'complete old catalog')
            with patch('os.fsync', side_effect=OSError('disk full')), self.assertRaises(OSError):
                filecache.update_file('catalog.json', b'new')
            self.assertEqual((Path(d) / 'catalog.json').read_bytes(), b'complete old catalog')
            self.assertEqual(sorted(p.name for p in Path(d).iterdir()), ['catalog.json'])


class RouterPlanTests(unittest.TestCase):
    def test_an_earlier_provider_without_vision_does_not_hide_a_later_vision_provider(self):
        from services.printport import ai_router
        text_only = {'id': 'a', 'name': 'Text only', 'kind': 'ollama', 'enabled': True, 'purposes': ['photo'],
                     'model': 'text-model', 'vision_model': None}
        vision = {'id': 'b', 'name': 'Vision', 'kind': 'ollama', 'enabled': True, 'purposes': ['photo'],
                  'model': 'text-model', 'vision_model': 'vision-model'}
        client = type('C', (), {'providers': lambda self: [text_only, vision]})()
        with patch.object(ai_router.ai, 'AIClient', return_value=client), \
                patch.object(ai_router, 'routing', return_value={'tasks': {}, 'default_provider': None, 'fallbacks': []}), \
                patch.object(ai_router, 'paused', return_value=None):
            plan = ai_router.plan(object(), 'photo')
        self.assertEqual([c['provider']['id'] for c in plan['candidates']], ['b'])
        self.assertFalse(plan['candidates'][0]['automatic'])


class CameraProbeTests(unittest.TestCase):
    def test_a_body_that_never_ends_does_not_hold_the_probe(self):
        from services.printport import camera_health

        class Endless(httpx.AsyncByteStream):
            async def __aiter__(self):
                while True:
                    await asyncio.sleep(0.01)
                    yield b'x'

        async def go():
            transport = httpx.MockTransport(lambda req: httpx.Response(200, stream=Endless()))
            async with httpx.AsyncClient(transport=transport) as c:
                m = camera_health.CameraRelayMonitor(lambda: 'http://camera.invalid:1984', c)
                with patch.object(camera_health, 'PROBE_DEADLINE', 0.5):
                    return await asyncio.wait_for(m.probe(), 3)
        self.assertEqual(asyncio.run(go()), 'ok')


class ColourNameTests(unittest.TestCase):
    def test_any_whitespace_is_ignored(self):
        from services.printport_inventory.core.colors import resolve_color
        for q in ('light blue', 'light\tblue', ' Light\nBlue ', 'lightblue'):
            self.assertEqual(resolve_color(q), 'add8e6', repr(q))
        self.assertEqual(resolve_color('#ff\t0000'), 'ff0000')


class ExtraFieldSettingLockTests(unittest.TestCase):
    def test_a_settings_write_waits_for_a_field_addition_in_progress(self):
        from unittest.mock import AsyncMock
        from services.printport_inventory.core.api.v1 import setting as api
        from services.printport_inventory.core.extra_field_registry import registry_lock

        async def go():
            written = AsyncMock()
            with patch.object(api.setting, 'update', written), patch.object(api.setting, 'get', AsyncMock(
                    side_effect=api.ItemNotFoundError('x'))), patch.object(api, 'validate_extra_field_setting'):
                async with registry_lock():                 # a field addition holds the registry
                    task = asyncio.create_task(api.update(db=AsyncMock(), key='extra_fields_spool', body='[]'))
                    await asyncio.sleep(0.05)
                    self.assertFalse(written.await_count, 'the settings write must wait for the registry lock')
                await asyncio.wait_for(task, 2)
                self.assertEqual(written.await_count, 1)
        asyncio.run(go())


class FirstSetupTests(unittest.TestCase):
    def test_two_authenticators_on_one_sqlite_database_create_one_first_account(self):
        from sqlalchemy.ext.asyncio import create_async_engine
        from services.printport import auth
        from services.printport_inventory import schema

        async def go(d):
            url = f'sqlite+aiosqlite:///{Path(d) / "a.db"}'
            e1, e2 = create_async_engine(url), create_async_engine(url)
            try:
                async with e1.begin() as c:
                    await c.run_sync(schema.metadata.create_all)
                a1, a2 = auth.LocalAuthenticator(e1), auth.LocalAuthenticator(e2)
                with patch.object(auth, '_kdf', new=lambda f, p: asyncio.sleep(0.05, 'h')):
                    return await asyncio.gather(*(a.create_user(f'admin{i}', 'correct horse battery', first=True)
                                                  for i, a in enumerate((a1, a2, a1, a2))), return_exceptions=True)
            finally:
                await e1.dispose()
                await e2.dispose()
        with tempfile.TemporaryDirectory() as d:
            results = asyncio.run(go(d))
        self.assertEqual(sum(isinstance(r, dict) for r in results), 1, results)
        self.assertTrue(all(isinstance(r, (dict, PermissionError)) for r in results), results)


class PrototypeRegistrationTests(unittest.TestCase):
    def test_malformed_registrations_are_json_400s(self):
        import json
        import threading
        from http.server import HTTPServer
        from services.filament_lab import server
        with tempfile.TemporaryDirectory() as d:
            server.Handler.database = str(Path(d) / 'f.sqlite3')
            httpd = HTTPServer(('127.0.0.1', 0), server.Handler)
            threading.Thread(target=httpd.serve_forever, daemon=True).start()
            try:
                url = f'http://127.0.0.1:{httpd.server_address[1]}/api/register'
                headers = {'Origin': 'http://127.0.0.1:18765', 'X-Fixture-Request': '1'}
                for body in ({'product': None, 'quantity': 1},
                             {'product': {'manufacturer': 'Example', 'name': 5, 'material': 'PLA'}, 'quantity': 1},
                             {'product': {'manufacturer': 'Example', 'name': 'PLA', 'material': 'PLA'}, 'quantity': 1,
                              'barcode': 123}):
                    r = httpx.post(url, content=json.dumps(body), headers=headers, timeout=5)
                    self.assertEqual(r.status_code, 400, (body, r.text))
                    self.assertIn('error', r.json())
            finally:
                httpd.shutdown()
                httpd.server_close()


class EditorComparisonTests(unittest.TestCase):
    @unittest.skipUnless(__import__('shutil').which('node'), 'Node.js runs the browser function')
    def test_only_colour_codes_ignore_case(self):
        import re
        import subprocess
        src = Path('services/printport/static/spooledit.js').read_text()
        fn = re.search(r'export function same\(.*?\n}\n', src, re.S).group(0).replace('export ', '')
        script = fn + """
const checks = [[same('pla', 'PLA', 'material'), false], [same('Shelf A', 'Shelf A', 'location'), true],
  [same('#ff0000', 'FF0000', 'color_hex'), true], [same('', null, 'comment'), true], [same(1, 1.0000001, 'weight'), true]];
const bad = checks.findIndex(([got, want]) => got !== want);
if (bad >= 0) { console.error('check ' + bad); process.exit(1); }
"""
        r = subprocess.run(['node', '--input-type=module'], input=script, capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)


class PersonalSignInChallengeTests(unittest.TestCase):
    @unittest.skipUnless(__import__('shutil').which('node'), 'Node.js runs the browser script')
    def test_a_failed_session_lookup_is_retried_at_the_next_challenge(self):
        import subprocess
        src = Path('services/printport/static/adminlock.js').read_text()
        harness = r"""
const dialogs = [];
function dialogStub() {
  const d = {returnValue: '', listeners: {}, setAttribute() {}, set innerHTML(v) {}, querySelector: () => ({focus() {},
    select() {}, addEventListener() {}, textContent: '', value: ''}), addEventListener(t, f) { this.listeners[t] = f; },
    showModal() { dialogs.push(this); }, remove() {}, close(v) { this.returnValue = v; this.listeners.close(); }};
  return d;
}
globalThis.CustomEvent = class { constructor(t) { this.type = t; } };
globalThis.document = {createElement: dialogStub, body: {append() {}}};
const sessionAnswers = ['network', 'http', 'json', 'ok'];
let sessionCalls = 0;
const challenge = () => new Response(JSON.stringify({detail: 'Sign in as yourself'}),
  {status: 403, headers: {'X-Printport-Personal-Sign-In': 'required'}});
globalThis.window = {addEventListener() {}, dispatchEvent() {}, fetch: async url => {
  if (url === '/api/auth/session') {
    const a = sessionAnswers[Math.min(sessionCalls++, sessionAnswers.length - 1)];
    if (a === 'network') throw new TypeError('offline');
    if (a === 'http') return new Response('{}', {status: 502});
    if (a === 'json') return new Response('not json', {status: 200});
    return new Response(JSON.stringify({mode: 'none', personal_sign_in: true}), {status: 200});
  }
  return challenge();
}};
""" + src + r"""
(async () => {
  for (const failure of ['network', 'http', 'json']) {
    const r = await window.fetch('/api/ai/identify/photo');
    if (r.status !== 403 || dialogs.length) throw new Error('after a ' + failure + ' failure the challenge must pass through');
  }
  const pending = window.fetch('/api/ai/identify/photo');
  await new Promise(r => setTimeout(r, 20));
  if (dialogs.length !== 1) throw new Error('the next challenge after a successful lookup must ask to sign in');
  dialogs[0].close('cancel');
  const r = await pending;
  if (r.status !== 403) throw new Error('a cancelled sign-in returns the original answer');
  if (sessionCalls !== 4) throw new Error('lookups: ' + sessionCalls);
})().catch(e => { console.error(e.message); process.exit(1); });
"""
        r = subprocess.run(['node', '--input-type=commonjs'], input=harness, capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)


class InventoryApiTests(ProductEnv):
    def test_sort_fields_apply_in_the_requested_order(self):
        r = self.c.post('/api/v1/field/vendor/rank', json={'name': 'Rank', 'field_type': 'integer'}, headers=W)
        self.assertEqual(r.status_code, 200, r.text)
        for name, rank in (('B vendor', 1), ('A vendor', 2), ('C vendor', 3)):
            r = self.c.post('/api/v1/vendor', json={'name': name, 'extra': {'rank': str(rank)}}, headers=W)
            self.assertEqual(r.status_code, 200, r.text)
        names = [v['name'] for v in self.c.get('/api/v1/vendor', params={'sort': 'name:asc,extra.rank:desc'}).json()
                 if v['name'].endswith(' vendor')]
        self.assertEqual(names, ['A vendor', 'B vendor', 'C vendor'])
        names = [v['name'] for v in self.c.get('/api/v1/vendor', params={'sort': 'extra.rank:desc,name:asc'}).json()
                 if v['name'].endswith(' vendor')]
        self.assertEqual(names, ['C vendor', 'A vendor', 'B vendor'])

    def test_spool_sort_fields_apply_in_the_requested_order(self):
        r = self.c.post('/api/v1/field/spool/rank', json={'name': 'Rank', 'field_type': 'integer'}, headers=W)
        self.assertEqual(r.status_code, 200, r.text)
        ids = {}
        for location, rank in (('Shelf B', 1), ('Shelf A', 2), ('Shelf C', 3)):
            sid = self.register()['spool_ids'][0]
            r = self.c.patch(f'/api/v1/spool/{sid}', json={'location': location, 'extra': {'rank': str(rank)}}, headers=W)
            self.assertEqual(r.status_code, 200, r.text)
            ids[sid] = location

        def order(sort):
            return [ids[s['id']] for s in self.c.get('/api/v1/spool', params={'sort': sort}).json() if s['id'] in ids]
        self.assertEqual(order('location:asc,extra.rank:desc'), ['Shelf A', 'Shelf B', 'Shelf C'])
        self.assertEqual(order('extra.rank:desc,location:asc'), ['Shelf C', 'Shelf A', 'Shelf B'])
        self.assertEqual(order('extra.rank:asc,location:desc'), ['Shelf B', 'Shelf A', 'Shelf C'])

    def test_diagnosis_inputs_of_the_wrong_type_are_400(self):
        fid = self.register()['filament_id']
        prof = self.c.post('/api/profiles', json={'name': 'Mine', 'filament_id': fid, 'nozzle': '0.4',
                                                  'settings': {'flow_ratio': 0.98}}, headers=W).json()
        base = f'/api/profiles/{prof["id"]}/ai'
        problem = {'problem': 'Thin strings between parts'}          # valid, so each case reaches its own check
        for url, body in ((f'{base}/diagnose', {**problem, 'images': [], 'issues': [{}]}),
                          (f'{base}/diagnose', {**problem, 'images': [], 'issues': 0}),
                          (f'{base}/diagnose', {**problem, 'images': [], 'issues': ['stringing'], 'related': {'a': 1}}),
                          (f'{base}/diagnose', {**problem, 'images': [], 'issues': ['stringing'], 'related': 0}),
                          (f'{base}/diagnose/none/apply', {'accept': [{}]}),
                          (f'{base}/outcome', {'outcome': ['improved']})):
            r = self.c.post(url, json=body, headers=W)
            self.assertEqual(r.status_code, 400, (url, body, r.text))
            if 'related' in body:
                self.assertIn('related', r.text)       # refused by the related check, not an earlier one
            elif 'issues' in body:
                self.assertIn('problem category', r.text)


    def test_an_oversized_numeric_search_is_text_and_a_small_id_still_matches(self):
        res = self.register()
        r = self.c.get('/api/v1/search', params={'q': '9' * 40})
        self.assertIn(r.status_code, (200, 404), r.text)
        self.assertNotEqual(r.status_code, 500)
        sid = res['spool_ids'][0]
        r = self.c.get('/api/v1/search', params={'q': str(sid)})
        self.assertEqual(r.status_code, 200, r.text)

    def test_conflicting_filament_patches_and_bad_colours_are_400(self):
        fid = self.register()['filament_id']
        for body in ({'color_hex': 'FF0000', 'multi_color_hexes': 'FF0000,00FF00'},
                     {'multi_color_hexes': 'FF0000,00FF00'},                          # no direction for several colours
                     {'multi_color_direction': 'coaxial'}):                           # a direction without colours
            r = self.c.patch(f'/api/v1/filament/{fid}', json=body, headers=W)
            self.assertIn(r.status_code, (400, 422), (body, r.text))
        r = self.c.get('/api/v1/filament', params={'color_hex': 'zz'})
        self.assertIn(r.status_code, (400, 422), r.text)

    def _filament_row(self, fid, **values):
        import asyncio as aio
        from sqlalchemy import update
        from services.printport.app import app
        from services.printport_inventory.core.database import models

        async def go():
            async with app.state.native.engine.begin() as c:
                await c.execute(update(models.Filament).where(models.Filament.id == fid).values(**values))
        aio.run(go())
        return self.c.get(f'/api/v1/filament/{fid}').json()

    def test_a_patch_conflicting_with_stored_colours_is_refused_and_changes_nothing(self):
        fid = self.register()['filament_id']
        # stored: several colours with a valid direction; the patch adds a single colour
        before = self._filament_row(fid, color_hex=None, multi_color_hexes='FF0000,00FF00',
                                    multi_color_direction='coaxial')
        r = self.c.patch(f'/api/v1/filament/{fid}', json={'color_hex': '0000FF'}, headers=W)
        self.assertEqual(r.status_code, 400, r.text)
        self.assertEqual(self.c.get(f'/api/v1/filament/{fid}').json(), before)
        # stored: a single colour; the patch adds several colours with a valid direction
        before = self._filament_row(fid, color_hex='34276E', multi_color_hexes=None, multi_color_direction=None)
        r = self.c.patch(f'/api/v1/filament/{fid}', json={'multi_color_hexes': 'FF0000,00FF00',
                                                           'multi_color_direction': 'longitudinal'}, headers=W)
        self.assertEqual(r.status_code, 400, r.text)
        self.assertEqual(self.c.get(f'/api/v1/filament/{fid}').json(), before)
        # a direction-only patch on stored multi-colours is accepted (the combined state is valid)
        self._filament_row(fid, color_hex=None, multi_color_hexes='FF0000,00FF00', multi_color_direction='coaxial')
        r = self.c.patch(f'/api/v1/filament/{fid}', json={'multi_color_direction': 'longitudinal'}, headers=W)
        self.assertEqual(r.status_code, 200, r.text)

    def test_concurrent_colour_patches_never_leave_both_colour_fields_set(self):
        import asyncio as aio
        from unittest.mock import patch as mpatch
        from sqlalchemy.ext.asyncio import async_sessionmaker
        from services.printport.app import app
        from services.printport_inventory.core.api.v1.models import MultiColorDirection
        from services.printport_inventory.core.database import filament as fdb
        fid = self.register()['filament_id']
        self._filament_row(fid, color_hex='34276E', multi_color_hexes=None, multi_color_direction=None)
        read = fdb.get_by_id

        async def slow_read(db, filament_id):
            row = await read(db, filament_id)
            await aio.sleep(0.3)                     # both requests have read before either commits, unless serialized
            return row

        async def go():
            maker = async_sessionmaker(app.state.native.engine, expire_on_commit=False)

            async def patch_with(data):
                async with maker() as db:
                    try:
                        await fdb.update(db=db, filament_id=fid, data=data)
                        return 'ok'
                    except ValueError:
                        return 'refused'
            with mpatch.object(fdb, 'get_by_id', slow_read):
                return await aio.gather(
                    patch_with({'color_hex': None, 'multi_color_hexes': 'FF0000,00FF00',
                                'multi_color_direction': MultiColorDirection.COAXIAL}),
                    patch_with({'color_hex': '0000FF'}))
        results = aio.run(go())
        row = self.c.get(f'/api/v1/filament/{fid}').json()
        self.assertFalse(row.get('color_hex') and row.get('multi_color_hexes'), (results, row))
        self.assertIn('ok', results)

    def test_a_malformed_stored_colour_does_not_break_colour_ranking(self):
        fid = self.register()['filament_id']
        self._filament_row(fid, color_hex=None, multi_color_hexes='0000ff,ZZZZZZ', multi_color_direction='coaxial')
        r = self.c.get('/api/v1/search', params={'q': '#0000ff'})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertIn(fid, [m['filament']['id'] for m in r.json().get('filaments', [])])

    def test_a_malformed_suffix_is_never_read_as_a_colour(self):
        from services.printport_inventory.core.math import stored_hex_to_rgb
        self.assertIsNone(stored_hex_to_rgb('0000ffZZ'))
        self.assertIsNone(stored_hex_to_rgb('0000ff0'))
        self.assertEqual(stored_hex_to_rgb('#0000FF80'), [0, 0, 255])
        fid = self.register()['filament_id']
        self._filament_row(fid, color_hex=None, multi_color_hexes='0000ffZZ,ff0000', multi_color_direction='coaxial')
        ids = [f['id'] for f in self.c.get('/api/v1/filament', params={'color_hex': '0000ff'}).json()]
        self.assertNotIn(fid, ids)
        r = self.c.get('/api/v1/search', params={'q': '#0000ff'})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertNotIn(fid, [m['filament']['id'] for m in r.json().get('filaments', [])])

    def test_colour_ranking_skips_a_malformed_suffix_and_uses_the_valid_colour(self):
        from types import SimpleNamespace
        from services.printport_inventory.core.database import search
        from services.printport_inventory.core.math import delta_e, hex_to_rgb, rgb_to_lab
        query = rgb_to_lab(hex_to_rgb('0000ff'))
        row = SimpleNamespace(color_hex=None, multi_color_hexes='0000ffZZ,ff0000')
        self.assertAlmostEqual(search._filament_color_distance(row, query), delta_e(query, rgb_to_lab(hex_to_rgb('ff0000'))))

    def test_colour_lookup_matches_a_multi_colour_value_on_a_legacy_row(self):
        fid = self.register()['filament_id']
        self._filament_row(fid, color_hex='34276E', multi_color_hexes='FFFF00,00FFFF', multi_color_direction='coaxial')
        ids = [f['id'] for f in self.c.get('/api/v1/filament', params={'color_hex': 'FFFF00'}).json()]
        self.assertIn(fid, ids)

    def test_a_combined_editor_save_of_initial_and_remaining_weight_is_applied_whole(self):
        sid = self.register()['spool_ids'][0]
        # what the spool editor's Save sends when both are changed: one PATCH
        r = self.c.patch(f'/api/v1/spool/{sid}', json={'initial_weight': 1200, 'remaining_weight': 900,
                                                       'location': 'Shelf Y'}, headers=W)
        self.assertEqual(r.status_code, 200, r.text)
        after = self.c.get(f'/api/v1/spool/{sid}').json()
        self.assertEqual((after['initial_weight'], after['used_weight'], after['location']), (1200, 300, 'Shelf Y'))

    def test_an_impossible_combined_edit_is_refused_before_anything_is_saved(self):
        res = self.register()
        sid, fid = res['spool_ids'][0], res['filament_id']
        self._filament_row(fid, weight=None)
        self.assertEqual(self.c.patch(f'/api/v1/spool/{sid}', json={'initial_weight': 1000}, headers=W).status_code, 200)
        before = self.c.get(f'/api/v1/spool/{sid}').json()
        r = self.c.patch(f'/api/v1/spool/{sid}', json={'remaining_weight': 900, 'initial_weight': None,
                                                       'location': 'Shelf Z'}, headers=W)
        self.assertEqual(r.status_code, 400, r.text)
        self.assertEqual(self.c.get(f'/api/v1/spool/{sid}').json(), before)

    def test_a_weight_refused_after_the_other_fields_were_saved_puts_them_back(self):
        from unittest.mock import patch as mpatch
        from sqlalchemy import text
        from services.printport_inventory import usage_guard
        res = self.register()
        sid, fid = res['spool_ids'][0], res['filament_id']
        self._filament_row(fid, weight=1000)
        self.c.patch(f'/api/v1/spool/{sid}', json={'initial_weight': None, 'location': 'Shelf A'}, headers=W)
        before = self.c.get(f'/api/v1/spool/{sid}').json()
        real, calls = usage_guard._spool_numbers, []

        def cleared_meanwhile(conn, spool_id, change=None):
            calls.append(change)
            if len(calls) == 2:      # the final correction: a filament edit cleared the weight after the dry run
                conn.execute(text('UPDATE filament SET weight = NULL WHERE id = :f'), {'f': fid})
            return real(conn, spool_id, change)
        with mpatch.object(usage_guard, '_spool_numbers', cleared_meanwhile):
            r = self.c.patch(f'/api/v1/spool/{sid}', json={'remaining_weight': 900, 'location': 'Shelf Z'}, headers=W)
        self.assertEqual(r.status_code, 400, r.text)
        after = self.c.get(f'/api/v1/spool/{sid}').json()
        self.assertEqual((after['location'], after['used_weight']), (before['location'], before['used_weight']))

    def test_numeric_string_weights_are_read_like_the_spool_model_reads_them(self):
        sid = self.register()['spool_ids'][0]
        r = self.c.patch(f'/api/v1/spool/{sid}', json={'initial_weight': '1200', 'remaining_weight': 900}, headers=W)
        self.assertEqual(r.status_code, 200, r.text)
        after = self.c.get(f'/api/v1/spool/{sid}').json()
        self.assertEqual((after['initial_weight'], after['used_weight']), (1200, 300))
        r = self.c.patch(f'/api/v1/spool/{sid}', json={'initial_weight': 'heavy', 'remaining_weight': 900}, headers=W)
        self.assertIn(r.status_code, (400, 422), r.text)
        self.assertEqual(self.c.get(f'/api/v1/spool/{sid}').json()['initial_weight'], 1200)

    def test_invalid_weights_are_refused_before_any_inventory_or_ledger_change(self):
        from sqlalchemy import text
        from services.printport.app import app
        sid = self.register()['spool_ids'][0]
        self.assertEqual(self.c.patch(f'/api/v1/spool/{sid}', json={'initial_weight': 1000, 'remaining_weight': 800},
                                      headers=W).status_code, 200)
        before = self.c.get(f'/api/v1/spool/{sid}').json()

        async def events():
            async with app.state.native.engine.connect() as c:
                return (await c.execute(text('SELECT COUNT(*) FROM pp_usage_event WHERE spool_id = :s'), {'s': sid})).scalar()
        count = asyncio.run(events())
        for body in ({'used_weight': -50}, {'remaining_weight': -50}, '{"used_weight": 1e309}',
                     {'remaining_weight': 'lots'}, {'used_weight': None}, {'used_weight': True},
                     {'used_weight': 100, 'remaining_weight': 100},
                     {'used_weight': -50, 'location': 'Shelf Q'}, {'remaining_weight': -1, 'comment': 'x'},
                     {'remaining_weight': 100, 'initial_weight': -5, 'location': 'Shelf Q'},
                     {'remaining_weight': 100, 'spool_weight': -5}):
            if isinstance(body, str):          # infinity, as raw JSON (the client will not encode it)
                r = self.c.patch(f'/api/v1/spool/{sid}', content=body, headers={**W, 'Content-Type': 'application/json'})
            else:
                r = self.c.patch(f'/api/v1/spool/{sid}', json=body, headers=W)
            self.assertEqual(r.status_code, 400, (body, r.text))
            self.assertEqual(self.c.get(f'/api/v1/spool/{sid}').json(), before, body)
            self.assertEqual(asyncio.run(events()), count, body)

    def test_a_numeric_string_filament_id_is_read_like_the_spool_model_reads_it(self):
        res = self.register()
        sid, fid = res['spool_ids'][0], res['filament_id']
        r = self.c.patch(f'/api/v1/spool/{sid}', json={'filament_id': str(fid), 'remaining_weight': 900}, headers=W)
        self.assertEqual(r.status_code, 200, r.text)

    def test_a_concurrent_edit_cannot_interleave_with_a_combined_weight_edit(self):
        """Drives the guard directly with an inventory app that yields after saving: without the per-spool lock, a
        concurrent clear of initial_weight lands between the saved fields and the weight correction."""
        import asyncio as aio
        import json as _json
        from sqlalchemy import text
        from services.printport.app import app
        from services.printport_inventory import usage_guard
        res = self.register()
        sid, fid = res['spool_ids'][0], res['filament_id']
        self._filament_row(fid, weight=None)
        self.assertEqual(self.c.patch(f'/api/v1/spool/{sid}', json={'initial_weight': 1000}, headers=W).status_code, 200)
        engine = app.state.native.engine

        from sqlalchemy.ext.asyncio import AsyncSession

        async def inventory(scope, receive, send):  # stands in for the v1 app: save, yield, then the hook and commit
            if scope['method'] == 'PATCH':
                body = _json.loads((await receive())['body'] or b'{}')
                async with AsyncSession(engine) as session:
                    for key, value in body.items():
                        await session.execute(text(f'UPDATE spool SET {key} = :v WHERE id = :s'), {'v': value, 's': sid})
                    await aio.sleep(0.2)
                    hook = (scope.get('state') or {}).get('printport_spool_before_commit')
                    if hook:
                        await hook(session)
                    await session.commit()
            await send({'type': 'http.response.start', 'status': 200, 'headers': []})
            await send({'type': 'http.response.body', 'body': b'{}'})

        async def call(body, delay=0.0):
            await aio.sleep(delay)
            raw = _json.dumps(body).encode()
            sent = []

            async def receive():
                return {'type': 'http.request', 'body': raw, 'more_body': False}

            async def send(message):
                sent.append(message)
            scope = {'type': 'http', 'method': 'PATCH', 'path': f'/spool/{sid}', 'root_path': '', 'headers': [],
                     'query_string': b'', 'state': {'user': {'sub': 'local:owner'}}}
            await usage_guard.intercept(scope, receive, send, engine, inventory)
            return next(m['status'] for m in sent if m['type'] == 'http.response.start')

        async def both():
            return await aio.gather(call({'remaining_weight': 900, 'location': 'Shelf Z'}),
                                    call({'initial_weight': None}, delay=0.05))
        mixed, clear = aio.run(both())
        self.assertEqual((mixed, clear), (200, 200))
        after = self.c.get(f'/api/v1/spool/{sid}').json()
        self.assertEqual((after['used_weight'], after['location'], after.get('initial_weight')), (100, 'Shelf Z', None))

    def test_boolean_extra_field_values_are_filter_spellings(self):
        r = self.c.post('/api/v1/field/spool/dried', json={'name': 'Dried', 'field_type': 'boolean'}, headers=W)
        self.assertEqual(r.status_code, 200, r.text)
        sid = self.register()['spool_ids'][0]
        self.assertEqual(self.c.patch(f'/api/v1/spool/{sid}', json={'extra': {'dried': 'true'}}, headers=W).status_code, 200)
        values = self.c.get('/api/v1/field/spool/dried/values').json()
        self.assertEqual(values, ['true'])
        for v in values:                                   # every answered value works as a filter
            self.assertIn(sid, [s['id'] for s in self.c.get('/api/v1/spool', params={'extra.dried': v}).json()])

    def test_integer_extra_fields_match_by_value(self):
        r = self.c.post('/api/v1/field/spool/shelf_no', json={'name': 'Shelf', 'field_type': 'integer'}, headers=W)
        self.assertEqual(r.status_code, 200, r.text)
        sid = self.register()['spool_ids'][0]
        r = self.c.patch(f'/api/v1/spool/{sid}', json={'extra': {'shelf_no': ' 42 '}}, headers=W)
        self.assertEqual(r.status_code, 200, r.text)
        for q in ('42', ' 42 ', '+42'):
            ids = [s['id'] for s in self.c.get('/api/v1/spool', params={'extra.shelf_no': q}).json()]
            self.assertIn(sid, ids, q)
        values = self.c.get('/api/v1/field/spool/shelf_no/values').json()
        self.assertTrue(all(isinstance(v, str) for v in values), values)


class ArchiveImportScopeTests(unittest.TestCase):
    """Source guard until the browser harness exists (ROADMAP): the archive read for the preview stays in scope for
    the import action, which sends it again. A block-scoped binding made every import fail with a ReferenceError."""

    def test_the_archive_data_is_declared_at_function_scope(self):
        import re
        from pathlib import Path
        src = (Path(__file__).resolve().parent.parent / 'services/printport/static/profiles.js').read_text()
        body = src[src.index('async function archiveDialog('):]
        body = body[:body.index('\n  }\n')]
        self.assertRegex(body, r'\blet rows, data;')
        self.assertIsNone(re.search(r'\b(const|let|var)\s+data\s*=', body))
        self.assertIn("'/api/profiles/import/archive', {data,", body)


@unittest.skipUnless(os.environ.get('PRINTPORT_TEST_PG'), 'set PRINTPORT_TEST_PG to a disposable PostgreSQL server')
class PostgresIntegerExtraFieldTests(unittest.TestCase):
    """Integer extra fields compare by value on PostgreSQL across the whole range the validator accepts."""

    def test_large_padded_and_negative_zero_integers_match(self):
        import asyncio as aio
        import uuid
        from sqlalchemy import select, text
        from sqlalchemy.ext.asyncio import create_async_engine
        from services.printport_inventory import engine as eng
        from services.printport_inventory.core.database import extra_field_query as q, models
        from services.printport_inventory.core.extra_field_registry import ExtraFieldType
        pg, db = os.environ['PRINTPORT_TEST_PG'], 'xf_' + uuid.uuid4().hex[:10]

        async def admin(sql):
            e = create_async_engine(pg + '/postgres', isolation_level='AUTOCOMMIT')
            async with e.connect() as c:
                await c.execute(text(sql))
            await e.dispose()

        async def go():
            e = create_async_engine(f'{pg}/{db}')
            try:
                async with e.begin() as c:
                    await c.run_sync(eng.upgrade_sync)
                    await c.execute(text("INSERT INTO vendor (id, registered, name) VALUES (1, CURRENT_TIMESTAMP, 'V')"))
                    await c.execute(text("INSERT INTO filament (id, registered, name, vendor_id, material, density, diameter) "
                                         "VALUES (1, CURRENT_TIMESTAMP, 'PLA', 1, 'PLA', 1.24, 1.75)"))
                    for sid, value, span in ((1, '2147483648', '[2147483648, 2147483649]'), (2, ' 42 ', '[5, 10]'),
                                             (3, '-0', '[-3, 0]'), (4, '7', None)):
                        await c.execute(text('INSERT INTO spool (id, registered, filament_id, used_weight, archived) '
                                             'VALUES (:i, CURRENT_TIMESTAMP, 1, 0, false)'), {'i': sid})
                        await c.execute(text("INSERT INTO spool_field (spool_id, key, value) VALUES (:i, 'n', :v)"),
                                        {'i': sid, 'v': value})
                        if span:
                            await c.execute(text("INSERT INTO spool_field (spool_id, key, value) VALUES (:i, 'r', :v)"),
                                            {'i': sid, 'v': span})
                found = {}
                async with e.connect() as c:
                    for wanted in ('2147483648', '42', '0', '2147483648:', ':0'):
                        stmt = q.add_where_clause_extra_field(
                            select(models.Spool.id), link_column=models.Spool.id,
                            id_select=select(models.SpoolField.spool_id), field_table=models.SpoolField,
                            field_key='n', field_type=ExtraFieldType.integer, value=wanted)
                        found[wanted] = sorted((await c.execute(stmt)).scalars().all())
                    for wanted in ('2147483648:', ':10'):
                        stmt = q.add_where_clause_extra_field(
                            select(models.Spool.id), link_column=models.Spool.id,
                            id_select=select(models.SpoolField.spool_id), field_table=models.SpoolField,
                            field_key='r', field_type=ExtraFieldType.integer_range, value=wanted)
                        found['range ' + wanted] = sorted((await c.execute(stmt)).scalars().all())
                    order = q.extra_field_sort_expr(models.SpoolField.value, ExtraFieldType.integer_range)
                    rows = await c.execute(select(models.SpoolField.spool_id).where(models.SpoolField.key == 'r')
                                           .order_by(order))
                    found['sorted'] = list(rows.scalars().all())
                return found
            finally:
                await e.dispose()
        aio.run(admin(f'CREATE DATABASE {db}'))
        try:
            found = aio.run(go())
        finally:
            aio.run(admin(f'DROP DATABASE IF EXISTS {db} WITH (FORCE)'))
        self.assertEqual(found, {'2147483648': [1], '42': [2], '0': [3], '2147483648:': [1], ':0': [3],
                                 'range 2147483648:': [1], 'range :10': [2, 3], 'sorted': [3, 2, 1]})


if __name__ == '__main__':
    unittest.main()
