"""Filament-unit environment: CFS temperature/humidity parsing against a real K2 payload (firmware 1.5.3),
per-unit status, history sampling, high-humidity alerts, and the native REST API."""
import asyncio
import copy
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from services.printport_inventory import schema
from services.printport_printers import environment as envmod, feeders
from services.printport_printers.service import PrinterService
from services.printport_cfs.moonraker import MoonrakerClient
from services.printport_cfs.telemetry import cfs_environment, cfs_unit_environment

BOX = json.loads((Path(__file__).parent / 'fixtures' / 'printers' / 'k2_cfs_box_fw153.json').read_text())['box']


class ParsingTests(unittest.TestCase):
    def test_k2_cfs_readings(self):
        """temperature '24' (°C) and dry_and_humidity '45' (% RH) as strings; absent units report 'None'."""
        units = feeders.creality_units(BOX, 'k2')
        self.assertEqual([u['name'] for u in units], ['CFS-1'])                   # T2-T4 do not exist
        self.assertEqual((units[0]['temperature_c'], units[0]['humidity_pct']), (26.0, 39.0))
        self.assertEqual(units[0]['environment'], {'temperature_c': 26.0, 'humidity_pct': 39.0, 'humidity_index': None})
        self.assertEqual(units[0]['firmware'], '1.5.3')
        self.assertEqual(cfs_environment(BOX), {'temperature_c': 26.0, 'humidity_percent': 39.0, 'unit': 'T1'})
        self.assertEqual(cfs_unit_environment(BOX['T2']), {'temperature_c': None, 'humidity_percent': None})

    def test_second_unit_is_independent_and_bad_values_are_dropped(self):
        box = copy.deepcopy(BOX)
        box['T2'] = {**box['T1'], 'temperature': '31', 'dry_and_humidity': '18'}
        box['T1'] = {**box['T1'], 'dry_and_humidity': '140', 'temperature': 'None'}
        units = feeders.creality_units(box, 'k2')
        self.assertEqual([(u['name'], u['temperature_c'], u['humidity_pct']) for u in units],
                         [('CFS-1', None, None), ('CFS-2', 31.0, 18.0)])

    def test_bambu_percent_index_and_ams_lite(self):
        env = feeders.environment(temperature_c='26.5', humidity_pct='21', humidity_index='4')
        self.assertEqual(env, {'temperature_c': 26.5, 'humidity_pct': 21.0, 'humidity_index': 4})
        self.assertFalse(envmod.capability('bambu-ams-lite')['temperature'])
        self.assertTrue(envmod.capability('creality-cfs')['verified'])
        self.assertFalse(envmod.capability('bambu-ams')['verified'])

    def test_sanitiser_keeps_every_unit_and_humidity_but_no_identifiers(self):
        def handler(request):
            if request.url.path == '/printer/info':
                return httpx.Response(200, json={'result': {'state': 'ready'}})
            if request.url.path == '/printer/objects/list':
                return httpx.Response(200, json={'result': {'objects': []}})
            box = copy.deepcopy(BOX)
            box['T1']['uuid'] = [1, 2, 3]
            box['T1']['sn'] = 'SERIAL'
            return httpx.Response(200, json={'result': {'status': {'box': box, 'print_stats': {}}}})

        async def run():
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
                return await MoonrakerClient('http://192.168.20.214:7125', client).observation()
        obs = asyncio.run(run())
        t1 = obs['box']['T1']
        self.assertEqual((t1['temperature'], t1['dry_and_humidity'], t1['version']), ('26', '39', '1.5.3'))
        self.assertNotIn('sn', t1)
        self.assertNotIn('uuid', t1)
        self.assertNotIn('vender', t1)
        self.assertIn('T4', obs['box'])


def feeder(name='CFS-1', idx=0, t=24.0, rh=45.0, connected=True, kind='creality-cfs'):
    return {'kind': kind, 'name': name, 'unit_index': idx, 'connected': connected,
            'environment': {'temperature_c': t, 'humidity_pct': rh, 'humidity_index': None}, 'slots': []}


def slot(label, material, state='loaded'):
    return {'label': label, 'material': material, 'state': state}


class GuidanceTests(unittest.TestCase):
    def test_material_families_and_strictest_limit(self):
        g = envmod.DEFAULT_GUIDANCE
        self.assertEqual([envmod.material_family(m, g) for m in ('PLA', 'pla+', 'PLA-CF', 'PETG-CF', 'PA12-CF', 'WOOD', None)],
                         ['PLA', 'PLA', 'PLA', 'PETG', 'PA', None, None])
        f = {'slots': [slot('1A', 'PETG'), slot('1B', 'PLA'), slot('1C', 'PLA'), slot('1D', 'TPU', 'empty')]}
        self.assertEqual(envmod.unit_materials(f), ['PETG', 'PLA'])                 # only loaded slots
        r = envmod.recommendation(envmod.unit_materials(f), g)
        self.assertEqual((r['max_humidity_pct'], r['limiting'], r['basis']), (40, ['PETG'], 'guidance'))
        self.assertIn('does not tell', r['note'])                                    # never a moisture claim
        self.assertIsNone(envmod.recommendation(['WOOD'], g)['max_humidity_pct'])

    def test_guidance_validation(self):
        self.assertEqual(envmod.clean_guidance({'pla': '45', 'bad key!': 10, 'PETG': 200, 'ASA': 35}), {'PLA': 45.0, 'ASA': 35.0})
        self.assertEqual(envmod.clean_guidance({}), envmod.DEFAULT_GUIDANCE)

    def test_thresholds_by_mode(self):
        fixed = envmod.clean_alerts({'humidity_pct': 50})
        mat = envmod.clean_alerts({'humidity_pct': 50, 'threshold_mode': 'material', 'units': {'u:1': {'humidity_pct': 33}}})
        self.assertEqual(envmod.threshold_for(fixed, 'u:0', 40), 50)
        self.assertEqual(envmod.threshold_for(mat, 'u:0', 40), 40)
        self.assertEqual(envmod.threshold_for(mat, 'u:0', None), 50)                # unknown materials -> fixed value
        self.assertEqual(envmod.threshold_for(mat, 'u:1', 40), 33)                  # a unit override wins
        self.assertEqual(envmod.threshold_source(mat, 'u:0', 40), 'material')

    def test_desiccant_due_dates(self):
        s = envmod.clean_alerts({'desiccant_days': 30, 'reminder_lead_days': 3, 'units': {'u:1': {'desiccant_days': 10}}})
        day = 86400
        self.assertEqual(envmod.desiccant_status(s, 'u:0', None, 0)['state'], 'no_record')
        self.assertEqual(envmod.desiccant_status(s, 'u:0', {'at': 0, 'action': 'replaced'}, 20 * day)['state'], 'ok')
        st = envmod.desiccant_status(s, 'u:0', {'at': 0, 'action': 'replaced'}, 28 * day)
        self.assertEqual((st['state'], st['reminder'], st['days_left']), ('due_soon', True, 2.0))
        self.assertEqual(envmod.desiccant_status(s, 'u:1', {'at': 0, 'action': 'replaced'}, 11 * day)['state'], 'overdue')
        off = envmod.clean_alerts({'reminders': False})
        st = envmod.desiccant_status(off, 'u:0', {'at': 0, 'action': 'replaced'}, 40 * day)
        self.assertEqual((st['state'], st['reminder']), ('overdue', False))         # still true, just no reminder


class TrackerTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.engine = create_async_engine(f'sqlite+aiosqlite:///{Path(self.dir.name) / "e.db"}')

        async def prep():
            async with self.engine.begin() as c:
                await c.run_sync(lambda conn: schema.metadata.create_all(
                    conn, tables=[schema.pp_environment_sample, schema.pp_event, schema.pp_setting]))
        asyncio.run(prep())

    def tearDown(self):
        asyncio.run(self.engine.dispose())
        self.dir.cleanup()

    def run_(self, coro):
        return asyncio.run(coro)

    async def poll(self, tr, at, *fs):
        async with self.engine.begin() as c:
            await tr.observe(c, 'k2', list(fs), at)

    async def count(self, sql):
        async with self.engine.connect() as c:
            return (await c.execute(text(sql))).scalar()

    def test_status_history_and_alerts(self):
        async def go():
            tr = envmod.EnvironmentTracker(self.engine, stale_after=90)
            await tr.load()
            await tr.refresh_settings(force=True)
            t0 = 1_000_000.0
            await self.poll(tr, t0, feeder(rh=45))
            await self.poll(tr, t0 + 30, feeder(rh=45.5))                          # within 5 min, small change
            self.assertEqual(await self.count('SELECT COUNT(*) FROM pp_environment_sample'), 1)
            await self.poll(tr, t0 + 90, feeder(rh=52))                            # ≥2 % change after a minute
            self.assertEqual(await self.count('SELECT COUNT(*) FROM pp_environment_sample'), 2)
            # 52 % ≥ 50 % default threshold, but it must last 30 minutes
            self.assertEqual(tr.active_alerts(), [])
            await self.poll(tr, t0 + 600, feeder(rh=None, t=24))                   # missing humidity: no change
            await self.poll(tr, t0 + 90 + 1800, feeder(rh=53))
            alerts = tr.active_alerts()
            self.assertEqual([(a['unit'], a['humidity_pct'], a['threshold']) for a in alerts], [('creality-cfs:0', 53, 50.0)])
            self.assertEqual(await self.count("SELECT COUNT(*) FROM pp_event WHERE kind = 'environment.humidity_high'"), 1)
            await self.poll(tr, t0 + 2000, feeder(rh=48))                          # above 50 - 3: stays active
            self.assertEqual(len(tr.active_alerts()), 1)
            # a restart restores the alert and the last reading
            tr2 = envmod.EnvironmentTracker(self.engine, stale_after=90)
            await tr2.load()
            self.assertEqual(len(tr2.active_alerts()), 1)
            await self.poll(tr2, t0 + 2400, feeder(rh=46))                         # ≤ 47: clears
            self.assertEqual(tr2.active_alerts(), [])
            self.assertEqual(await self.count("SELECT COUNT(*) FROM pp_event WHERE kind = 'environment.humidity_normal'"), 1)

            fs = [feeder(rh=46), feeder('CFS-2', 1, None, None), feeder('CFS-3', 2, connected=False),
                  feeder('AMS Lite', 0, kind='bambu-ams-lite'), {'kind': 'external', 'name': 'Holder', 'unit_index': 9, 'slots': []}]
            now = t0 + 2410
            r = {x['name']: x for x in tr2.readings('k2', fs, now, True, now=now)}
            self.assertEqual(r['CFS-1']['status'], 'ok')
            self.assertEqual(r['CFS-2']['status'], 'unavailable')
            self.assertEqual(r['CFS-3']['status'], 'disconnected')
            self.assertEqual(r['AMS Lite']['status'], 'unsupported')
            self.assertNotIn('Holder', r)
            stale = tr2.readings('k2', fs, now, False, now=now + 600)[0]
            self.assertEqual((stale['status'], stale['humidity_pct'], stale['age_seconds']), ('stale', 46, 610))   # last real reading was at t0 + 2400

            hist = await envmod.history(self.engine, 'k2', None, 2e9 / 3600, points=10)   # samples are from 1970
            self.assertEqual(hist[0]['unit'], 'creality-cfs:0')
            self.assertGreaterEqual(sum(p['samples'] for p in hist[0]['points']), 3)
        self.run_(go())

    def test_disabled_unit_and_custom_threshold(self):
        s = envmod.clean_alerts({'enabled': True, 'humidity_pct': 200, 'minutes': -5,
                                 'units': {'creality-cfs:0': {'enabled': False}, 'creality-cfs:1': {'humidity_pct': 20}}})
        self.assertEqual((s['humidity_pct'], s['minutes']), (95, 0))
        self.assertIsNone(envmod.threshold_for(s, 'creality-cfs:0'))
        self.assertEqual(envmod.threshold_for(s, 'creality-cfs:1'), 20)
        self.assertIsNone(envmod.threshold_for({**s, 'enabled': False}, 'creality-cfs:1'))


ORIGIN = 'https://print.example'
WRITE = {'Origin': ORIGIN, 'X-Printport-Request': '1'}


class MaintenanceTests(TrackerTests):
    def test_entry_and_audit_are_written_together(self):
        audit = {'actor': 'alice', 'action': 'environment.maintenance.add', 'target': 'k2/creality-cfs:0'}

        async def go():                       # this database has no pp_audit table: the audit insert fails
            from sqlalchemy.exc import DBAPIError
            with self.assertRaises(DBAPIError) as ctx:          # the audit insert, not an earlier error
                await envmod.add_maintenance(self.engine, 'k2', 'creality-cfs:0', 'CFS-1', 'replaced', None, 'alice',
                                             1_000_000.0, audit=audit)
            self.assertIn('pp_audit', str(ctx.exception))
            async with self.engine.begin() as c:
                return (await c.execute(text('SELECT COUNT(*) FROM pp_event'))).scalar_one()
        self.assertEqual(self.run_(go()), 0)

    def test_material_mode_alerts_and_desiccant_log(self):
        async def go():
            async with self.engine.begin() as c:
                await c.execute(text('INSERT INTO pp_setting (key, value, updated_at) VALUES (:k, :v, 0)'),
                                {'k': envmod.ALERT_SETTING, 'v': json.dumps({'threshold_mode': 'material', 'minutes': 0, 'humidity_pct': 60})})
            tr = envmod.EnvironmentTracker(self.engine, stale_after=60)
            await tr.load()
            f = feeder(rh=45.0)
            f['slots'] = [slot('1A', 'PETG'), slot('1B', 'PLA')]
            t0 = 1_000_000.0
            for i in range(12):                                     # one hour at 45 % RH before the replacement
                await self.poll(tr, t0 + i * 300, f)
            self.assertEqual(len(tr.active_alerts()), 1)            # PETG guidance is 40 %, so 45 % alerts
            r = tr.readings('k2', [f], t0 + 3300, True, now=t0 + 3300)[0]
            self.assertEqual((r['threshold'], r['threshold_source'], r['recommended']['max_humidity_pct']), (40.0, 'material', 40))
            self.assertEqual(r['desiccant']['state'], 'no_record')
            eid = await envmod.add_maintenance(self.engine, 'k2', 'creality-cfs:0', 'CFS-1', 'replaced', 'new bags', 'alice', t0 + 3600)
            await tr.refresh_maintenance()
            f2 = feeder(rh=20.0)
            f2['slots'] = f['slots']
            for i in range(12):
                await self.poll(tr, t0 + 3600 + 300 + i * 300, f2)
            log_ = await envmod.maintenance_log(self.engine, 'k2', None, now=t0 + 3600 + 4000, window_hours=1)
            self.assertEqual(len(log_), 1)
            e = log_[0]
            self.assertEqual((e['id'], e['action'], e['note'], e['actor']), (eid, 'replaced', 'new bags', 'alice'))
            self.assertEqual((e['before']['humidity_pct'], e['after']['humidity_pct'], e['change_pct']), (45.0, 20.0, -25.0))
            self.assertTrue(e['after']['complete'])
            r = tr.readings('k2', [f2], t0 + 8000, True, now=t0 + 8000)[0]
            self.assertEqual((r['desiccant']['state'], r['desiccant']['last_action']), ('ok', 'replaced'))
            self.assertEqual(tr.active_alerts(), [])                # 20 % cleared the alert
            await envmod.add_maintenance(self.engine, 'k2', 'creality-cfs:0', 'CFS-1', 'checked', None, 'alice', t0 + 9000)
            await tr.refresh_maintenance()
            self.assertEqual(tr.desiccant[('k2', 'creality-cfs:0')]['at'], t0 + 3600)   # a check does not reset the interval
            self.assertIsNotNone(await envmod.delete_maintenance(self.engine, eid))
            self.assertIsNone(await envmod.delete_maintenance(self.engine, eid))
            await tr.refresh_maintenance()
            self.assertNotIn(('k2', 'creality-cfs:0'), tr.desiccant)
            self.assertEqual(await self.count("SELECT COUNT(*) FROM pp_event WHERE kind = 'maintenance.desiccant'"), 1)
        self.run_(go())


class ApiTests(unittest.TestCase):
    """The native REST API over a migrated (schema v5) database."""

    @classmethod
    def setUpClass(cls):
        from tests.test_inventory_migrate import SEED, upstream_only
        from services.printport_inventory import migrate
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

    def test_environment_endpoints(self):
        from services.printport import api_native
        from services.printport.app import app
        env = {'PRINT_SPOOLMAN_URL': 'http://spool.fixture', 'PRINT_CFS_URL': 'http://cfs.fixture', 'PRINT_PUBLIC_ORIGIN': ORIGIN,
               'PRINT_AUTHENTIK_SESSION_URL': 'https://auth.example/outpost.goauthentik.io/auth/traefik',
               'PRINT_ADMIN_GROUP': 'admins', 'PRINT_INVENTORY_DB_URL': self.dst}
        session = patch('services.printport.app.AuthentikSessionAuthorizer.authorize', new_callable=AsyncMock,
                        return_value={'sub': 'alice', 'groups': ['admins']})
        with patch.dict(os.environ, env), session, TestClient(app) as c:
            native = app.state.native
            svc = PrinterService(native.engine, httpx.AsyncClient())
            old = app.state.printers, api_native.api.state.printers
            app.state.printers = api_native.api.state.printers = svc
            try:
                async def seed():
                    async with native.engine.begin() as conn:
                        await conn.execute(text("INSERT INTO pp_printer (id, name, adapter, address, enabled, capabilities, config, "
                                                "feeders, created_at, updated_at) VALUES ('k2', 'K2', 'creality-k2', "
                                                "'http://192.168.20.214:7125', 1, '{}', '{}', '[]', 0, 0)"))
                    await svc.environment.load()
                    async with native.engine.begin() as conn:
                        await svc.environment.observe(conn, 'k2', [feeder()], time.time() - 30)
                asyncio.run(seed())
                svc.latest['k2'] = {'observed_at': time.time(), 'feeders': [feeder()],
                                    'temperatures': {'chamber': {'actual': 25.0, 'target': None}}}
                svc.errors['k2'] = None
                now = c.get('/api/printport/v1/environment').json()
                u = now['units'][0]
                self.assertEqual((u['name'], u['status'], u['temperature_c'], u['humidity_pct'], u['threshold']),
                                 ('CFS-1', 'ok', 24.0, 45.0, 50.0))
                self.assertEqual(now['chamber'][0]['temperature_c'], 25.0)                # listed separately
                hist = c.get('/api/printport/v1/environment/history?printer_id=k2&hours=24').json()
                self.assertEqual(hist[0]['points'][0]['humidity_pct'], 45.0)
                self.assertEqual(c.get('/api/printport/v1/environment/history?hours=99999').status_code, 400)
                r = c.put('/api/printport/v1/environment/settings', headers=WRITE,
                          json={'enabled': True, 'humidity_pct': 40, 'minutes': 10, 'units': {'creality-cfs:0': {'humidity_pct': 35}}})
                self.assertEqual(r.status_code, 200, r.text)
                self.assertEqual(c.get('/api/printport/v1/environment').json()['units'][0]['threshold'], 35.0)
                self.assertEqual(c.put('/api/printport/v1/environment/settings', headers=WRITE,
                                       json={'humidity_pct': 120}).status_code, 422)
                self.assertEqual(c.put('/api/printport/v1/environment/settings', json={'humidity_pct': 40}).status_code // 100, 4)  # CSRF
                rec = c.get('/api/printport/v1/environment/recommendations?printer_id=k2').json()
                self.assertIn('measured', rec['units'][0])
                self.assertIn('recommended', rec['units'][0])
                self.assertEqual(c.put('/api/printport/v1/environment/guidance', headers=WRITE, json={'guidance': {'pla': 45}}).json()['guidance'],
                                 {'PLA': 45.0})
                r = c.post('/api/printport/v1/environment/maintenance', headers=WRITE,
                           json={'printer_id': 'k2', 'unit': 'creality-cfs:0', 'action': 'replaced', 'note': 'fresh'})
                self.assertEqual(r.status_code, 201, r.text)
                eid = r.json()['id']
                self.assertEqual(r.json()['actor'], 'alice')
                self.assertEqual(c.post('/api/printport/v1/environment/maintenance', headers=WRITE,
                                        json={'printer_id': 'k2', 'unit': 'nope:9'}).status_code, 404)
                self.assertEqual(c.post('/api/printport/v1/environment/maintenance', headers=WRITE,
                                        json={'printer_id': 'k2', 'unit': 'creality-cfs:0', 'at': time.time() + 86400}).status_code, 400)
                self.assertEqual(c.get('/api/printport/v1/environment').json()['units'][0]['desiccant']['state'], 'ok')
                self.assertEqual([e['id'] for e in c.get('/api/printport/v1/environment/maintenance?printer_id=k2').json()], [eid])
                self.assertEqual(c.delete(f'/api/printport/v1/environment/maintenance/{eid}', headers=WRITE).status_code, 204)
                self.assertEqual(c.delete(f'/api/printport/v1/environment/maintenance/{eid}', headers=WRITE).status_code, 404)
                self.assertEqual(c.get('/api/printport/v1/environment').json()['units'][0]['desiccant']['state'], 'no_record')
                self.assertIn('/environment/maintenance', c.get('/api/printport/v1/openapi.json').json()['paths'])
                self.assertIn('/environment/history', c.get('/api/printport/v1/openapi.json').json()['paths'])
                self.assertIn('Environment', [t['name'] for t in c.get('/api/printport/v1/openapi.json').json()['tags']])
            finally:
                app.state.printers, api_native.api.state.printers = old


class ScopeTests(unittest.TestCase):
    def test_tokens_read_but_never_change_settings(self):
        from services.printport.native import needed_scope
        self.assertEqual(needed_scope('GET', '/api/printport/v1/environment'), 'printers:read')
        self.assertEqual(needed_scope('GET', '/api/printport/v1/environment/history'), 'printers:read')
        self.assertIsNone(needed_scope('PUT', '/api/printport/v1/environment/settings'))
        self.assertIsNone(needed_scope('PUT', '/api/printport/v1/environment/guidance'))
        self.assertIsNone(needed_scope('POST', '/api/printport/v1/environment/maintenance'))
        self.assertIsNone(needed_scope('DELETE', '/api/printport/v1/environment/maintenance/1'))
        self.assertEqual(needed_scope('GET', '/api/printport/v1/environment/maintenance'), 'printers:read')


if __name__ == '__main__':
    unittest.main()
