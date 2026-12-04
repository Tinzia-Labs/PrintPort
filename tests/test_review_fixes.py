"""Regression tests for review findings on the initial public import: public origin normal form, camera relay
URL validation, dashboard printer selection, an unavailable Spoolman-compatible port, API document security per
authentication mode, and the one-time, uncached display of a new API token."""
import os
import socket
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from services.printport import appdoc, config
from services.printport.app import app
from tests import test_local_auth as tla

ORIGIN, W = tla.ORIGIN, tla.W
LAN = ('192.168.10.50', 50000)


class ConfigTests(unittest.TestCase):
    def test_public_origin_is_normalised_like_a_browser_origin(self):
        cases = {'https://Printport.Example:443': 'https://printport.example', 'http://x.local:80/': 'http://x.local',
                 'http://x.local:8080': 'http://x.local:8080', 'https://[FD00::1]:443': 'https://[fd00::1]',
                 'HTTPS://print.example': 'https://print.example', 'http://h:99999': '', 'ftp://h': ''}
        for raw, want in cases.items():
            with patch.dict(os.environ, {'PRINTPORT_PUBLIC_URL': raw}):
                self.assertEqual(config.public_origin(), want, raw)
        with patch.dict(os.environ, {'PRINTPORT_PUBLIC_URL': 'https://print.example:443'}):
            self.assertTrue(config.origin_ok({'origin': 'https://print.example', 'x-printport-request': '1'}))
            self.assertTrue(config.host_ok({'host': 'print.example'}))

    def test_camera_relay_url_rejects_fragments(self):
        for bad in ('http://camera:1984/#x', 'http://camera:1984#', 'http://u:p@camera:1984', 'http://camera:1984?a=1'):
            with patch.dict(os.environ, {'PRINTPORT_CAMERA_RELAY_URL': bad}), self.assertRaises(ValueError):
                config.camera_relay_url()
        with patch.dict(os.environ, {'PRINTPORT_CAMERA_RELAY_URL': 'http://camera:1984/'}):
            self.assertEqual(config.camera_relay_url(), 'http://camera:1984')


class FakePrinters:
    """Two monitored printers: one paused, one enabled whose live data cannot be read."""
    def __init__(self):
        self.list = [{'id': 'paused', 'name': 'Paused printer', 'adapter': 'moonraker', 'enabled': False},
                     {'id': 'live', 'name': 'Live printer', 'adapter': 'moonraker', 'enabled': True},
                     {'id': 'manual', 'name': 'Manual printer', 'adapter': 'manual', 'enabled': True}]

    async def printers(self):
        return [dict(p) for p in self.list]

    @property
    def latest(self):
        raise RuntimeError('telemetry store unavailable')

    async def stop(self):
        pass


class DashboardSelectionTests(unittest.TestCase):
    setUp, tearDown = tla.LocalAuthTests.setUp, tla.LocalAuthTests.tearDown

    def test_explicit_choice_and_load_failure(self):
        with patch.dict(os.environ, {'PRINTPORT_AUTH': 'none'}), TestClient(app, base_url=ORIGIN, client=LAN) as c:
            saved, app.state.printers = app.state.printers, FakePrinters()
            try:
                r = c.get('/api/printer/dashboard', params={'printer_id': 'paused'})
                self.assertEqual(r.status_code, 200, r.text)
                self.assertEqual((r.json()['state'], r.json()['printer']), ('paused', None))
                self.assertIn('this printer', r.json()['message'])        # never another printer's data
                self.assertEqual(c.get('/api/printer/dashboard', params={'printer_id': 'nope'}).status_code, 404)
                self.assertEqual(c.get('/api/printer/dashboard', params={'printer_id': 'manual'}).json()['state'], 'none')
                # the enabled printer cannot be read: unavailable, not "monitoring is paused"
                self.assertEqual(c.get('/api/printer/dashboard').status_code, 503)
            finally:
                app.state.printers = saved

    def test_explicit_choice_never_uses_the_bridge(self):
        from unittest.mock import AsyncMock
        with patch.dict(os.environ, {'PRINTPORT_AUTH': 'none', 'PRINT_LIVE_SOURCE': 'bridge'}), \
                TestClient(app, base_url=ORIGIN, client=LAN) as c:
            saved_url, saved_client = app.state.cfs_url, app.state.client
            bridge = AsyncMock()
            app.state.cfs_url, app.state.client = 'http://bridge.invalid', bridge
            try:
                r = c.get('/api/printer/dashboard', params={'printer_id': 'any'})
                self.assertEqual(r.status_code, 503, r.text)
                bridge.get.assert_not_called()
            finally:
                app.state.cfs_url, app.state.client = saved_url, saved_client


class CompatPortTests(unittest.TestCase):
    setUp, tearDown = tla.LocalAuthTests.setUp, tla.LocalAuthTests.tearDown

    def test_port_in_use_does_not_stop_printport(self):
        busy = socket.socket()
        busy.bind(('127.0.0.1', 0))       # the compat listener binds the wildcard address, so this still conflicts
        busy.listen(1)
        try:
            with patch.dict(os.environ, {'PRINTPORT_SPOOLMAN_COMPAT_PORT': str(busy.getsockname()[1])}), \
                    TestClient(app, base_url=ORIGIN) as c:
                self.assertEqual(c.get('/readyz').status_code, 200)
                self.assertEqual(app.state.legacy_port_error, 'Spoolman-compatible port unavailable')
        finally:
            busy.close()


class ApiDocumentTests(unittest.TestCase):
    setUp, tearDown = tla.LocalAuthTests.setUp, tla.LocalAuthTests.tearDown

    def _spec(self, mode):
        with patch.dict(os.environ, {'PRINTPORT_AUTH': mode}):
            return appdoc.build(app, 'test-' + mode)

    def test_security_matches_the_authentication_mode(self):
        local = self._spec('local')
        self.assertEqual(local['paths']['/api/inventory']['get']['security'], [{'session': []}])
        none = self._spec('none')
        self.assertEqual(none['paths']['/api/inventory']['get']['security'], [])
        self.assertEqual(none['paths']['/api/tokens']['post']['security'], [{'adminUnlock': []}])
        self.assertNotIn('printport_session', str(none['components']['securitySchemes']))
        authentik = self._spec('authentik')
        self.assertEqual(authentik['paths']['/api/inventory']['get']['security'], [{'proxySession': []}])
        # step 2 of sign-in needs only the ticket from step 1, as the runtime allows
        self.assertNotIn('security', local['paths']['/api/auth/login/mfa']['post'])
        self.assertEqual(authentik['paths']['/api/auth/login/mfa']['post']['security'], [{'proxySession': []}])
        for spec in (local, authentik, none):           # the CSRF header is required on every change
            names = [p['name'] for p in spec['paths']['/api/auth/login/mfa']['post'].get('parameters', [])]
            self.assertIn('X-Printport-Request', names)
        routing = local['paths']['/api/ai/routing']['put']['summary']
        self.assertNotIn('opt-in', routing)
        self.assertIn('never', routing)

    def test_upload_accepts_heic(self):
        content = self._spec('local')['paths']['/api/uploads']['post']['requestBody']['content']
        self.assertTrue({'image/heic', 'image/heif', 'image/jpeg'} <= set(content))


class TokenResponseTests(unittest.TestCase):
    setUp, tearDown, _setup = tla.LocalAuthTests.setUp, tla.LocalAuthTests.tearDown, tla.LocalAuthTests._setup
    _sql = tla.LocalAuthTests._sql

    def test_new_token_is_shown_once_and_never_cached(self):
        with TestClient(app, base_url=ORIGIN) as c:
            self._setup(c)
            r = c.post('/api/tokens', json={'name': 'ci', 'scopes': ['inventory:read']}, headers=W)
            self.assertEqual(r.status_code, 201, r.text)
            self.assertEqual(r.headers.get('cache-control'), 'no-store')
            self.assertTrue(r.json()['token'].startswith('ppt_'))
            listed = c.get('/api/tokens').json()
            self.assertNotIn(r.json()['token'], str(listed))                  # never shown again



class WebsocketAuthorizationTests(unittest.TestCase):
    """Websocket handshakes never reach the inventory API's change feeds without the HTTP rules."""
    setUp, tearDown, _setup = tla.LocalAuthTests.setUp, tla.LocalAuthTests.tearDown, tla.LocalAuthTests._setup

    def _refused(self, c, path='/api/v1/', headers=None):
        from starlette.websockets import WebSocketDisconnect
        try:
            with c.websocket_connect('ws://printport.test:8080' + path, headers=headers or {}) as ws:
                ws.send_text('ping')
                ws.receive_json()
                return False                  # any message means the handshake was accepted: not a refusal
        except WebSocketDisconnect as exc:
            return exc.code == 1008           # only the policy close counts as a refusal

    def test_local_mode(self):
        with TestClient(app, base_url=ORIGIN) as c:
            if app.state.native.mount.app is None:
                self.skipTest('native inventory not started')
            self.assertTrue(self._refused(c, headers={'origin': ORIGIN}))                   # no session
            self._setup(c)
            self.assertTrue(self._refused(c, headers={'origin': 'https://evil.example'}))   # cross-site
            self.assertTrue(self._refused(c, '/api/v1/scan', headers={'origin': ORIGIN, 'host': 'evil.example'}))
            self.assertFalse(self._refused(c, headers={'origin': ORIGIN}))
            tok = c.post('/api/tokens', json={'name': 'ws', 'scopes': ['inventory:read']}, headers=W).json()['token']
            bare = TestClient(app, base_url=ORIGIN)
            self.assertFalse(self._refused(bare, '/api/v1/spool', headers={'authorization': 'Bearer ' + tok}))
            self.assertTrue(self._refused(bare, '/api/v1/spool', headers={'authorization': 'Bearer ppt_forged'}))

    def test_nologin_mode_needs_an_approved_network(self):
        with patch.dict(os.environ, {'PRINTPORT_AUTH': 'none'}):
            with TestClient(app, base_url=ORIGIN, client=('203.0.113.9', 5000)) as c:
                if app.state.native.mount.app is None:
                    self.skipTest('native inventory not started')
                self.assertTrue(self._refused(c, headers={'origin': ORIGIN}))
            with TestClient(app, base_url=ORIGIN, client=LAN) as c:
                self.assertFalse(self._refused(c, headers={'origin': ORIGIN}))



class UploadMetadataTests(unittest.TestCase):
    def test_jpeg_comment_and_icc_profile_are_removed(self):
        import io
        from PIL import Image
        from services.printport import imaging
        buf = io.BytesIO()
        Image.new('RGB', (64, 48), (10, 20, 30)).save(buf, 'JPEG', comment=b'synthetic private note',
                                                       icc_profile=b'synthetic-icc')
        out, _, _ = imaging.sanitize(buf.getvalue())
        self.assertNotIn(b'synthetic private note', out)
        with Image.open(io.BytesIO(out)) as im:
            self.assertFalse(im.info.get('comment'))
            self.assertFalse(im.info.get('icc_profile'))


class PublicFormLimitTests(unittest.TestCase):
    setUp, tearDown = tla.LocalAuthTests.setUp, tla.LocalAuthTests.tearDown

    def test_sign_in_body_is_capped_while_streaming(self):
        with TestClient(app, base_url=ORIGIN) as c:
            def body():
                for _ in range(64):
                    yield b'x' * 1024
            r = c.post('/api/auth/login', content=body(), headers={**W, 'Content-Type': 'application/json'})
            self.assertEqual(r.status_code, 413)


class SigninHelperTests(unittest.TestCase):
    def test_credential_file_is_created_fresh_and_owner_only(self):
        src = (Path(__file__).resolve().parents[1] / 'services/printport/helpers/printport-chatgpt-signin.py').read_text()
        self.assertIn('tempfile.mkstemp(', src)
        self.assertNotIn("OUT + '.tmp'", src)



class AccessLogTests(unittest.TestCase):
    def test_access_log_has_no_client_address_or_query(self):
        import io
        import logging
        import logging.config
        from services.printport import serve
        for fmt in ('text', 'json'):
            cfg = serve.log_config('info', fmt)
            stream = io.StringIO()
            logging.config.dictConfig(cfg)
            handler = logging.getLogger('uvicorn.access').handlers[0]
            handler.setStream(stream)
            logging.getLogger('uvicorn.access').info('%s - "%s %s HTTP/%s" %d', '192.168.10.50:51234', 'GET',
                                                     '/api/inventory?q=private+note&token=synthetic', '1.1', 200)
            out = stream.getvalue()
            self.assertIn('/api/inventory', out, fmt)
            self.assertNotIn('192.168.10.50', out, fmt)
            self.assertNotIn('private', out, fmt)
            self.assertNotIn('synthetic', out, fmt)
        logging.config.dictConfig({'version': 1, 'disable_existing_loggers': False})



class BundleNozzleTests(unittest.TestCase):
    def test_same_nozzle_written_differently_is_compatible(self):
        from services.printport import api_profiles
        part = lambda n: {'profile': {'nozzle': n, 'name': 'x'}, 'data': {}, 'base': None}
        parts = {'filament': part('0.40'), 'machine': part('0.4')}
        self.assertFalse([m for m in api_profiles._compatibility('crealityprint', parts) if 'nozzle' in m['message']])
        parts['process'] = part('0.6')
        self.assertTrue([m for m in api_profiles._compatibility('crealityprint', parts) if 'nozzle' in m['message']])
        close = {'filament': part('0.4001'), 'machine': part('0.4004')}      # distinct values, not rounded together
        self.assertTrue([m for m in api_profiles._compatibility('crealityprint', close) if 'nozzle' in m['message']])



class ReadinessTests(unittest.TestCase):
    setUp, tearDown = tla.LocalAuthTests.setUp, tla.LocalAuthTests.tearDown

    def test_not_ready_when_the_inventory_check_fails(self):
        from unittest.mock import AsyncMock
        with TestClient(app, base_url=ORIGIN) as c:
            self.assertEqual(c.get('/readyz').status_code, 200)
            with patch.object(type(app.state.native), 'mode', AsyncMock(side_effect=RuntimeError('schema check'))):
                r = c.get('/readyz')
            self.assertEqual((r.status_code, r.json()['ready']), (503, False))



class LabelMatchTests(unittest.TestCase):
    def test_article_numbers_belong_to_their_manufacturer(self):
        from services.printport import labelmatch
        label = {'manufacturer': 'Maker A', 'printed_code': 'AB-123', 'material': 'PLA'}
        other = {'manufacturer': 'Maker B', 'article_number': 'AB123', 'material': 'PLA', 'gtin': 'AB123'}
        self.assertFalse(labelmatch.assess(label, other)['identifier'])
        same = {**other, 'manufacturer': 'Maker A'}
        self.assertTrue(labelmatch.assess(label, same)['identifier'])
        self.assertTrue(labelmatch.assess({**label, 'gtin': '4006381333931'},
                                          {'manufacturer': 'Maker B', 'gtin': '4006381333931'})['identifier'])



class LiveStatusTests(unittest.TestCase):
    def test_normalised_status_is_shown_without_raw_moonraker_data(self):
        import time as _t
        from services.printport import live
        obs = {'observed_at': _t.time(), 'printer': {'state': 'ready', 'print_status': 'printing'}, 'feeders': []}
        d = live.native_dashboard({'id': 'p1', 'name': 'Bambu', 'adapter': 'bambu-lan'}, obs, None, [], 30, [], {})
        self.assertEqual(d['printer']['print_status'], 'printing')



class ProfileRuleTests(unittest.TestCase):
    def _proposal(self, fields, ctx=None):
        from services.printport import profilegen as pg
        rows = []
        for k, v in fields.items():
            s = pg.SCHEMAS['machine'][k]
            rows.append({'key': k, 'label': s['label'], 'base': v.get('base'), 'base_source': 'official', 'value': v['value'],
                         'source': v.get('source', 'ai'), 'status': 'changed', 'accept': True, 'url': None, 'lock': None,
                         'calculated': v.get('calculated')})
        return {'fields': rows, 'context': ctx or {'limits': {}}}

    def test_minimum_layer_height_above_maximum_is_refused(self):
        from services.printport import profilegen as pg
        p = self._proposal({'min_layer_height': {'value': 0.35, 'base': 0.08}, 'max_layer_height': {'value': 0.30, 'base': 0.32}})
        with self.assertRaises(ValueError):
            pg.finalize('machine', p, {})

    def test_bed_midpoint_needs_two_verified_bounds(self):
        from services.printport import profilegen as pg
        import inspect
        src = inspect.getsource(pg)
        self.assertIn("src('bed_temp_max') is not None", src)

    def test_pressure_advance_flag_follows_an_owner_value(self):
        from services.printport import profilegen as pg
        prof = {'kind': 'filament', 'name': 'x', 'settings': {'pressure_advance': 0.04},
                'provenance': {'_import': {'format': 'orcaslicer', 'name': 'imp', 'values': {},
                                           'passthrough': {'enable_pressure_advance': ['0']}, 'raw': {}}}}
        exported = {'pressure_advance': ['0.04'], 'enable_pressure_advance': ['1']}
        out = pg.apply_import(exported, prof, 'orcaslicer', 'filament')
        self.assertEqual(out.get('enable_pressure_advance'), ['1'])
        untouched = {**prof, 'settings': {}}
        self.assertEqual(pg.apply_import({'enable_pressure_advance': ['1']}, untouched, 'orcaslicer', 'filament')
                         .get('enable_pressure_advance'), ['0'])



class ResearchUnitTests(unittest.TestCase):
    def test_a_range_endpoint_is_never_assigned_to_the_other_field(self):
        from services.printport import research
        page = 'Minimum nozzle temperature: 200 °C; maximum: 240 °C. Bed 55 °C.'
        quote = 'Minimum nozzle temperature: 200 °C; maximum: 240 °C'
        wanted = ['nozzle_temp_min', 'nozzle_temp_max']
        bad = {'values': [{'key': 'nozzle_temp_min', 'value': 240, 'quote': quote},
                          {'key': 'nozzle_temp_max', 'value': 200, 'quote': quote}]}
        ok, rejected = research.verify_page_answer(bad, page, 'https://example.com/p', wanted, 'fake')
        self.assertEqual((ok, sorted(rejected)), ([], sorted(wanted)))
        good = {'values': [{'key': 'nozzle_temp_min', 'value': 200, 'quote': quote},
                           {'key': 'nozzle_temp_max', 'value': 240, 'quote': quote}]}
        ok, rejected = research.verify_page_answer(good, page, 'https://example.com/p', wanted, 'fake')
        self.assertEqual((sorted(k for k, _ in ok), rejected), (sorted(wanted), []))

    def test_fahrenheit_ranges_and_partial_numbers_are_not_accepted(self):
        from services.printport import research as r
        self.assertIsNone(r.PATTERNS[0][1].search('Nozzle temperature: 392–428 °F'))
        self.assertIsNone(r.PATTERNS[0][1].search('Nozzle temperature: 392–428 ℉'))     # the single-character sign
        self.assertIsNone(r.PATTERNS[1][1].search('Bed temperature: 140-176℉'))
        self.assertIsNotNone(r.PATTERNS[0][1].search('Nozzle temperature: 200–230 ℃'))
        self.assertEqual(r.PATTERNS[0][1].search('Nozzle temperature: 200–230 °C').groups(), ('200', '230'))
        self.assertFalse(r._quote_states('drying_temp', 65, 'dry at 65.5 °c.'))
        self.assertTrue(r._quote_states('drying_temp', 65.5, 'dry at 65.5 °c.'))
        self.assertTrue(r._quote_states('weight', 1000, 'net weight: 1 kg'))
        self.assertFalse(r._quote_states('weight', 1000, 'pack of 1'))



class PresetFormatTests(unittest.TestCase):
    def test_inherit_only_filament_preset_follows_the_hint(self):
        import json as _j
        from services.printport import profilegen as pg
        raw = _j.dumps({'type': 'filament', 'name': 'My PLA', 'inherits': 'Generic PLA', 'from': 'User',
                        'filament_start_gcode': ['; synthetic']})
        out = pg.parse_preset(raw, 'orcaslicer')          # a parser regression fails this test, never skips it
        self.assertEqual(out['format'], 'orcaslicer')



class ChatGPTReconnectTests(unittest.TestCase):
    def test_owner_can_reconnect_after_a_password_change(self):
        from services.printport_chatgpt import auth as cg
        rec = {'authorized_by': {'id': 'user:1', 'name': 'Owner', 'cred': 'v1'}, 'email': 'a@example.invalid'}
        after_reset = cg.summary(rec, {'id': 'user:1', 'cred': 'v2'})
        self.assertEqual((after_reset['yours'], after_reset['can_reconnect'], after_reset['email']), (False, True, None))
        other = cg.summary(rec, {'id': 'user:2', 'cred': 'v1'})
        self.assertFalse(other['can_reconnect'])



class ExternalCatalogTests(unittest.TestCase):
    def test_missing_catalog_is_an_empty_list(self):
        import asyncio
        from pathlib import Path
        from unittest.mock import patch
        from services.printport_inventory.core.api.v1 import externaldb as ext
        missing = Path('/nonexistent/printport-test/filaments.json')
        with patch.object(ext, 'get_filaments_file', return_value=missing), \
                patch.object(ext, 'get_materials_file', return_value=missing):
            for route in (ext.filaments, ext.materials):
                r = asyncio.run(route())
                self.assertEqual((r.status_code, r.body), (200, b'[]'))



class InventoryBackupTests(unittest.TestCase):
    def setUp(self):
        import sqlite3
        import tempfile
        from pathlib import Path
        from sqlalchemy.engine import URL
        from services.printport_inventory.core.database import database as dbm
        self.dbm, self.dir = dbm, tempfile.TemporaryDirectory()
        self.root = Path(self.dir.name)
        self.live = self.root / 'live.db'
        c = sqlite3.connect(self.live); c.execute('CREATE TABLE t (v TEXT)'); c.commit(); c.close()
        self.db = dbm.Database(URL.create('sqlite+aiosqlite', database=str(self.live)))

    def tearDown(self):
        self.dir.cleanup()

    def write(self, value):
        import sqlite3
        c = sqlite3.connect(self.live); c.execute('INSERT INTO t VALUES (?)', (value,)); c.commit(); c.close()

    def test_failed_publication_keeps_every_restore_point(self):
        import shutil
        from unittest.mock import patch
        folder = self.root / 'backups'
        for i in range(4):
            self.write(f'v{i}'); self.db._last_rotation = None
            self.db.backup_and_rotate(folder, num_backups=3)
        before = {p.name: p.read_bytes() for p in folder.iterdir()}
        self.assertEqual(len(before), 4)                              # newest + .1 .. .3
        real = shutil.move

        def fail_publication(src, dst, *a, **kw):
            if str(src).endswith('.pending'):
                raise OSError('disk full')
            return real(src, dst, *a, **kw)
        self.write('v9'); self.db._last_rotation = None
        with patch.object(self.dbm.shutil, 'move', fail_publication), self.assertRaises(OSError):
            self.db.backup_and_rotate(folder, num_backups=3)
        self.assertEqual({p.name: p.read_bytes() for p in folder.iterdir()}, before)

    def test_a_failed_undo_never_overwrites_a_restore_point(self):
        import shutil
        from unittest.mock import patch
        folder = self.root / 'backups'
        for i in range(4):
            self.write(f'v{i}'); self.db._last_rotation = None
            self.db.backup_and_rotate(folder, num_backups=3)
        before = sorted(p.read_bytes() for p in folder.iterdir())
        oldest = (folder / (self.dbm.BACKUP_NAME + '.3')).read_bytes()
        real, undo = shutil.move, []

        def faults(src, dst, *a, **kw):
            if str(src).endswith('.pending'):
                raise OSError('disk full')                  # publication fails
            if str(dst).endswith('.db') or (str(src).endswith('.1') and str(dst).endswith('.db')):
                undo.append(dst)
                raise OSError('still failing')              # and so does the first undo move
            return real(src, dst, *a, **kw)
        self.write('v9'); self.db._last_rotation = None
        with patch.object(self.dbm.shutil, 'move', faults), self.assertRaises(OSError):
            self.db.backup_and_rotate(folder, num_backups=3)
        self.assertTrue(undo, 'the undo was attempted')
        after = sorted(p.read_bytes() for p in folder.iterdir())
        self.assertEqual(after, before, 'every restore point still exists (some shifted, none replaced)')
        # the next backup first repairs the shifted history, then rotates as usual: only the oldest is dropped
        self.write('v10'); self.db._last_rotation = None
        self.db.backup_and_rotate(folder, num_backups=3)
        names = sorted(p.name for p in folder.iterdir())
        self.assertNotIn(self.dbm.BACKUP_NAME + '.dropping', names)
        self.assertEqual(len(names), 4, names)                                   # newest + 3 restore points
        newest = (folder / self.dbm.BACKUP_NAME).read_bytes()
        self.assertNotIn(newest, before)
        self.assertEqual({p.read_bytes() for p in folder.iterdir()}, (set(before) - {oldest}) | {newest},
                         'exactly the oldest snapshot was dropped')

    def test_a_rotation_stopped_after_publication_finishes_its_prune(self):
        from pathlib import Path
        from unittest.mock import patch
        folder = self.root / 'backups'
        for i in range(4):
            self.write(f'v{i}'); self.db._last_rotation = None
            self.db.backup_and_rotate(folder, num_backups=3)
        real = Path.unlink

        def stop(path, *a, **kw):
            if path.name.endswith('.dropping'):
                raise OSError('process stopped')           # published, but the set-aside oldest was not pruned
            return real(path, *a, **kw)
        self.write('v8'); self.db._last_rotation = None
        with patch.object(Path, 'unlink', stop), self.assertRaises(OSError):
            self.db.backup_and_rotate(folder, num_backups=3)
        published = {p.read_bytes() for p in folder.iterdir() if not p.name.endswith('.dropping')}
        self.assertEqual(len(published), 4)
        self.write('v9'); self.db._last_rotation = None
        self.db.backup_and_rotate(folder, num_backups=3)          # later rotations are not blocked
        names = sorted(p.name for p in folder.iterdir())
        self.assertEqual(len(names), 4, names)
        self.assertNotIn(self.dbm.BACKUP_NAME + '.dropping', names)
        oldest_published = (folder / (self.dbm.BACKUP_NAME + '.3')).read_bytes()
        self.assertTrue(oldest_published in published)
        # the rotation really published the updated database, not just a cleanup of .dropping
        import sqlite3
        c = sqlite3.connect(folder / self.dbm.BACKUP_NAME)
        try:
            self.assertIn(('v9',), c.execute('SELECT v FROM t').fetchall())
        finally:
            c.close()
        self.assertNotIn((folder / self.dbm.BACKUP_NAME).read_bytes(), published)

    def test_backup_has_an_overall_deadline(self):
        import sqlite3
        from unittest.mock import patch
        with patch.object(self.dbm, 'BACKUP_TOTAL_TIMEOUT_SECONDS', -1), self.assertRaises(sqlite3.OperationalError):
            self.db.backup(self.root / 'x.db')



class ExtraFieldEncodingTests(unittest.TestCase):
    def test_multi_choice_matches_both_json_spellings(self):
        import sqlalchemy as sa
        from services.printport_inventory.core.database import models
        from services.printport_inventory.core.database.extra_field_query import add_where_clause_extra_field
        from services.printport_inventory.core.extra_fields import ExtraFieldType
        eng = sa.create_engine('sqlite://')
        models.SpoolField.__table__.create(eng)
        with eng.begin() as c:
            c.execute(sa.insert(models.SpoolField), [
                {'spool_id': 1, 'key': 'tags', 'value': '["caf\\u00e9"]'},
                {'spool_id': 2, 'key': 'tags', 'value': '["café"]'},
                {'spool_id': 3, 'key': 'tags', 'value': '["tea"]'}])
        F = models.SpoolField
        stmt = add_where_clause_extra_field(sa.select(F.spool_id).distinct(), link_column=F.spool_id,
                                            id_select=sa.select(F.spool_id), field_table=F, field_key='tags',
                                            field_type=ExtraFieldType.choice, value='café', multi_choice=True)
        with eng.connect() as c:
            self.assertEqual(sorted(r[0] for r in c.execute(stmt)), [1, 2])



class GroupRenameTests(unittest.TestCase):
    def test_rename_to_a_value_outside_the_choices_is_refused(self):
        import asyncio
        from unittest.mock import AsyncMock, patch
        from services.printport_inventory.core.database import spool as sp
        from services.printport_inventory.core.extra_field_registry import EntityType, ExtraField, ExtraFieldType
        shelf = ExtraField(key='shelf', entity_type=EntityType.spool, name='Shelf', field_type=ExtraFieldType.choice,
                           choices=['A', 'B'], multi_choice=False)
        db = AsyncMock()
        with patch.object(sp, 'get_extra_fields', AsyncMock(return_value=[shelf])):
            with self.assertRaises(ValueError):
                asyncio.run(sp.rename_field_value(db=db, field='extra.shelf', value='A', new_value='C'))
            db.execute.assert_not_called()
            db.execute.return_value.rowcount = 2
            asyncio.run(sp.rename_field_value(db=db, field='extra.shelf', value='A', new_value='B'))
            db.execute.assert_called_once()



class ExtraFieldRegistryTests(unittest.TestCase):
    def test_concurrent_additions_keep_both_fields(self):
        import asyncio
        import types
        from unittest.mock import patch
        from services.printport_inventory.core import extra_field_registry as reg
        stored = {'value': '[]'}

        async def get(db, definition):
            await asyncio.sleep(0)
            return types.SimpleNamespace(value=stored['value'])

        async def update(db, definition, value):
            await asyncio.sleep(0.01)                     # both requests have read the list by now
            stored['value'] = value

        def field(key):
            return reg.ExtraField(key=key, entity_type=reg.EntityType.spool, name=key, field_type=reg.ExtraFieldType.text)

        async def both():
            await asyncio.gather(reg.add_or_update_extra_field(None, reg.EntityType.spool, field('one')),
                                 reg.add_or_update_extra_field(None, reg.EntityType.spool, field('two')))
        reg.extra_field_cache.pop(reg.EntityType.spool, None)
        try:
            with patch.object(reg.db_setting, 'get', get), patch.object(reg.db_setting, 'update', update):
                asyncio.run(both())
        finally:
            reg.extra_field_cache.pop(reg.EntityType.spool, None)
        import json as _json
        self.assertEqual(sorted(f['key'] for f in _json.loads(stored['value'])), ['one', 'two'])



class WebsocketFanoutTests(unittest.TestCase):
    def test_a_stalled_subscriber_does_not_delay_the_others(self):
        import asyncio
        import time as _t
        from unittest.mock import AsyncMock, MagicMock, patch
        from starlette.websockets import WebSocketState
        from services.printport_inventory.core import ws

        def sock(stall):
            w = MagicMock()
            w.client_state = w.application_state = WebSocketState.CONNECTED
            w.got = []

            async def send_text(payload):
                if stall:
                    await asyncio.sleep(3600)
                w.got.append((payload, _t.monotonic()))
            w.send_text = send_text
            w.close = AsyncMock()
            return w
        slow, fast = sock(True), sock(False)
        tree = ws.SubscriptionTree()
        tree.add((), slow)
        tree.add((), fast)
        evt = MagicMock()
        evt.json.return_value = '{"type": "updated"}'
        start = _t.monotonic()
        with patch.object(ws, 'SEND_TIMEOUT_SECONDS', 0.2):
            asyncio.run(tree.send((), evt))
        self.assertEqual(len(fast.got), 1)
        self.assertLess(fast.got[0][1] - start, 0.15, 'delivered without waiting for the stalled client')
        self.assertNotIn(slow, tree.subscribers)
        self.assertIn(fast, tree.subscribers)
        slow.close.assert_awaited_once_with(code=1011)     # closed, so the client reconnects and reloads
        fast.close.assert_not_awaited()



class AuthorityTests(unittest.TestCase):
    def test_retired_is_honoured_immediately_for_writes(self):
        import asyncio
        import tempfile
        from pathlib import Path
        from sqlalchemy.ext.asyncio import create_async_engine
        from services.printport_inventory import engine as eng
        with tempfile.TemporaryDirectory() as d:
            async def run():
                e = create_async_engine(f'sqlite+aiosqlite:///{Path(d) / "a.db"}')
                try:
                    async with e.begin() as c:
                        await c.run_sync(eng.upgrade_sync)
                        await c.run_sync(lambda conn: eng.set_authority_sync(conn, 'printport', 'test'))
                    auth = eng.Authority(e, ttl=3600)
                    self.assertTrue(await auth.writable())
                    async with e.begin() as c:
                        await c.run_sync(lambda conn: eng.set_authority_sync(conn, 'retired', 'test'))
                    self.assertFalse(await auth.writable(), 'no write accepted after retirement, cache or not')
                finally:
                    await e.dispose()
            asyncio.run(run())



@unittest.skipUnless(__import__('os').environ.get('PRINTPORT_TEST_PG'), 'PRINTPORT_TEST_PG not set')
class ShadowResyncSequenceTests(unittest.TestCase):
    def test_failed_resync_leaves_the_sequence_where_it_was(self):
        import asyncio
        import tempfile
        from pathlib import Path
        from unittest.mock import patch
        from sqlalchemy import text
        from sqlalchemy.ext.asyncio import create_async_engine
        from services.printport_inventory import engine as eng, migrate
        from tests.test_inventory_migrate import SEED, upstream_only
        from tests.test_pgstore import drop_database, make_database
        url = make_database()
        try:
            with tempfile.TemporaryDirectory() as d:
                src = f'sqlite+aiosqlite:///{Path(d) / "src.db"}'

                async def run():
                    e = create_async_engine(src)
                    async with e.begin() as c:
                        await c.run_sync(upstream_only)
                        for stmt in SEED:
                            await c.execute(text(stmt))
                    await e.dispose()
                    t = create_async_engine(url)
                    async with t.begin() as c:
                        await c.execute(text("INSERT INTO vendor (id, registered, name) "
                                             "SELECT g, now(), 'V' || g FROM generate_series(2, 100) g"))
                        await c.execute(text("SELECT setval(pg_get_serial_sequence('vendor', 'id'), 100)"))
                        await c.run_sync(lambda conn: eng.set_authority_sync(conn, 'shadow', 'test'))
                    with patch.object(migrate, 'reconcile_data', return_value=['forced failure']):
                        with self.assertRaises(migrate.MigrationError):
                            await migrate.copy(src, url, resync=True)
                    async with t.begin() as c:
                        self.assertEqual((await c.execute(text('SELECT COUNT(*) FROM vendor'))).scalar_one(), 100)
                        nxt = (await c.execute(text("SELECT nextval(pg_get_serial_sequence('vendor', 'id'))"))).scalar_one()
                    await t.dispose()
                    self.assertGreater(nxt, 100, 'the next id never collides with a restored row')
                asyncio.run(run())
        finally:
            drop_database(url)



class FeederBoundsTests(unittest.TestCase):
    def test_huge_unit_counts_are_bounded(self):
        import time as _t
        from services.printport_printers import feeders
        mmu = {'gate_status': [1, 0, 1, 0]}
        start = _t.monotonic()
        units = feeders.happy_hare_units(mmu, {'num_units': 1_000_000_000})
        self.assertLess(_t.monotonic() - start, 0.5)
        self.assertEqual([len(u['slots']) for u in units], [4])
        two = feeders.happy_hare_units(mmu, {'num_units': 2, 'unit_0': {'num_gates': 2}, 'unit_1': {'num_gates': 2}})
        self.assertEqual([len(u['slots']) for u in two], [2, 2])
        bad = feeders.happy_hare_units(mmu, {'num_units': 1, 'unit_0': {'num_gates': 10**12}})
        self.assertEqual([len(u['slots']) for u in bad], [4])


if __name__ == '__main__':
    unittest.main()
