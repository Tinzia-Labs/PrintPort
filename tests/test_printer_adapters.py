"""Printer adapters: detection, normalisation, idempotent ingestion, strictly read-only traffic."""
import asyncio
import json
import tempfile
import unittest
import unittest.mock
from pathlib import Path

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from services.printport_inventory import engine as eng
from services.printport_printers import adapters
from services.printport_printers.service import PrinterService

BOX = json.loads(Path('tests/fixtures/creality_k2_status.json').read_text())
# Raw printer frames carry the tag payload as `vender`; the adapter derives tag presence from it.
BOX['T1']['vender'] = ['-1', 'tag-payload', '-1', 'tag-payload']
JOBS = [
    {'job_id': '0001', 'filename': 'benchy.gcode', 'status': 'completed', 'start_time': 1.7e9, 'end_time': 1.7e9 + 3600,
     'print_duration': 3500.0, 'filament_used': 4200.5},
    {'job_id': '0002', 'filename': 'cube.gcode', 'status': 'cancelled', 'start_time': 1.7e9 + 4000, 'end_time': 1.7e9 + 4100,
     'print_duration': 90.0, 'filament_used': 33.0},
    {'job_id': '0003', 'filename': 'now.gcode', 'status': 'in_progress'},
]


def fake_moonraker(objects, box=BOX, seen=None):
    def handler(request: httpx.Request):
        if seen is not None:
            seen.append(request.method)
        path = request.url.path
        if path == '/printer/info':
            return httpx.Response(200, json={'result': {'state': 'ready', 'hostname': 'K2-A1B2', 'software_version': 'v0.12',
                                                        'model': 'K2-A1B2'}})
        if path == '/printer/objects/list':
            return httpx.Response(200, json={'result': {'objects': objects}})
        if path == '/printer/objects/query':
            status = {'print_stats': {'state': 'standby', 'filename': ''}, 'display_status': {'progress': 0.0},
                      'extruder': {'temperature': 24.4, 'target': 0}, 'heater_bed': {'temperature': 21.5, 'target': 0},
                      'temperature_sensor chamber_temp': {'temperature': 23.9}}
            if 'creality-cfs' in adapters.detect_feeders(objects):
                status['box'] = box
                status['filament_rack'] = {}
            return httpx.Response(200, json={'result': {'status': {k: v for k, v in status.items()
                                                                   if k in request.url.params or k in ('box', 'filament_rack')}}})
        if path == '/server/history/list':
            return httpx.Response(200, json={'result': {'jobs': JOBS}})
        return httpx.Response(404)
    return httpx.MockTransport(handler)


K2_OBJECTS = ['print_stats', 'display_status', 'extruder', 'heater_bed', 'temperature_sensor chamber_temp', 'box', 'filament_rack']


class AdapterTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.engine = create_async_engine(f'sqlite+aiosqlite:///{Path(self.dir.name) / "p.db"}')
        async with self.engine.begin() as c:
            await c.run_sync(eng.upgrade_sync)

    async def asyncTearDown(self):
        await self.engine.dispose()
        self.dir.cleanup()

    def test_feeder_signatures(self):
        self.assertEqual(adapters.detect_feeders(K2_OBJECTS), ['creality-cfs'])
        self.assertEqual(adapters.detect_feeders(['AFC', 'AFC_stepper lane1']), ['afc'])
        self.assertEqual(adapters.detect_feeders(['mmu', 'extruder']), ['happy-hare'])
        self.assertEqual(adapters.detect_feeders(['ace', 'extruder']), ['anycubic-ace'])
        self.assertEqual(adapters.detect_feeders(['extruder']), [])

    def test_registry_is_read_only(self):
        for info in adapters.REGISTRY.values():
            self.assertFalse(info.capabilities['printer_writes'], info.kind)
            self.assertFalse(info.capabilities['rfid_write'], info.kind)
            self.assertFalse(info.capabilities['auto_deductions'], info.kind)
        with self.assertRaises(ValueError):
            adapters.make_adapter('bambu-lan', 'http://x', None, 'p')

    async def test_detect_creality(self):
        async with httpx.AsyncClient(transport=fake_moonraker(K2_OBJECTS)) as client:
            found = await adapters.detect('http://192.0.2.10:7125', client)
        self.assertEqual(found['adapter'], 'creality-k2')
        self.assertEqual(found['feeders'], ['creality-cfs'])
        self.assertTrue(found['capabilities']['chamber_sensor'])
        async with httpx.AsyncClient(transport=fake_moonraker(['extruder', 'heater_bed', 'mmu'])) as client:
            found = await adapters.detect('http://192.0.2.11:7125', client)
        self.assertEqual((found['adapter'], found['feeders']), ('moonraker', ['happy-hare']))

    async def test_the_k2_model_comes_from_its_build_volume_band(self):
        def settings(x):
            def handler(request):
                if request.url.path == '/printer/objects/query' and 'configfile' in request.url.params:
                    return httpx.Response(200, json={'result': {'status': {'configfile': {'settings': {
                        'stepper_x': {'position_max': x}}}}}})
                return fake_moonraker(K2_OBJECTS).handle_request(request)
            return httpx.MockTransport(handler)
        for x, model in ((262.0, 'K2'), (302.0, 'K2 Pro'), (352.0, 'K2 Plus')):
            async with httpx.AsyncClient(transport=settings(x)) as client:
                self.assertEqual(await adapters.creality_k2_model('http://192.0.2.10:7125', client), model)
        async def slow(request):
            await asyncio.sleep(30)
        with unittest.mock.patch.object(adapters, 'K2_MODEL_TIMEOUT', 0.05):
            async with httpx.AsyncClient(transport=httpx.MockTransport(slow)) as client:     # slow settings: bounded
                self.assertIsNone(await adapters.creality_k2_model('http://192.0.2.10:7125', client))
        seen = []
        def counting(request):
            seen.append(request.url.params.get('configfile'))
            return settings(352.0).handle_request(request)
        async with httpx.AsyncClient(transport=httpx.MockTransport(counting)) as client:   # detection: family only
            found = await adapters.detect('http://192.0.2.10:7125', client)
        self.assertEqual((found['adapter'], found['model'], seen.count('settings')), ('creality-k2', 'K2', 0))

    @unittest.mock.patch.object(adapters.CrealityStatusClient, 'observation', new=unittest.mock.AsyncMock(side_effect=OSError('no status socket in tests')))
    async def test_printers_added_earlier_report_their_exact_model_on_every_observation(self):
        # A K2 Plus registered under the wizard's old default "K2 Combo": its live data still names it a K2 Plus.
        def handler(request):
            if request.url.path == '/printer/objects/query' and 'configfile' in request.url.params:
                return httpx.Response(200, json={'result': {'status': {'configfile': {'settings': {
                    'stepper_x': {'position_max': 352.0}}}}}})
            return fake_moonraker(K2_OBJECTS).handle_request(request)
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            adapter = adapters.make_adapter('creality-k2', 'http://192.0.2.10:7125', client, 'p1')
            self.assertEqual((await adapter.observe())['printer']['detected_model'], 'K2 Plus')
        async with httpx.AsyncClient(transport=fake_moonraker(K2_OBJECTS)) as client:   # unreadable: no guess
            adapter = adapters.make_adapter('creality-k2', 'http://192.0.2.10:7125', client, 'p1')
            self.assertIsNone((await adapter.observe())['printer']['detected_model'])
        seen = []
        def counting(request):
            seen.append(request.url.params.get('configfile'))
            return handler(request)
        async with httpx.AsyncClient(transport=httpx.MockTransport(counting)) as client:   # one-off unit inspection
            adapter = adapters.make_adapter('creality-k2', 'http://192.0.2.10:7125', client, 'detect')
            adapter.model_lookup = False
            await adapter.observe()
        self.assertEqual(seen.count('settings'), 0)                                         # no settings read
        seen.clear()
        def unknown(request):
            seen.append(request.url.params.get('configfile'))
            if request.url.path == '/printer/objects/query' and 'configfile' in request.url.params:
                return httpx.Response(200, json={'result': {'status': {'configfile': {'settings': {'stepper_x': {'position_max': 500}}}}}})
            return fake_moonraker(K2_OBJECTS).handle_request(request)
        async with httpx.AsyncClient(transport=httpx.MockTransport(unknown)) as client:     # unsuccessful lookup
            adapter = adapters.make_adapter('creality-k2', 'http://192.0.2.10:7125', client, 'p1')
            for _ in range(3):                                                              # three polls
                self.assertIsNone((await adapter.observe())['printer']['detected_model'])
            self.assertEqual(seen.count('settings'), 1)                                     # looked up once
            adapter.model_retry_at = 0.0                                                    # the retry interval passed
            await adapter.observe()
            self.assertEqual(seen.count('settings'), 2)

    @unittest.mock.patch.object(adapters.CrealityStatusClient, 'observation', new=unittest.mock.AsyncMock(side_effect=OSError('no status socket in tests')))
    async def test_a_build_volume_that_names_no_model_is_not_guessed_and_keeps_telemetry(self):
        for bad in ('-1', 'nan', 'inf', 0, 'not a number', 100.0, 280.0, 330.0, 500.0):   # incl. between and outside the bands
            def handler(request, bad=bad):
                if request.url.path == '/printer/objects/query' and 'configfile' in request.url.params:
                    return httpx.Response(200, json={'result': {'status': {'configfile': {'settings': {
                        'stepper_x': {'position_max': bad}}}}}})
                return fake_moonraker(K2_OBJECTS).handle_request(request)
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
                self.assertIsNone(await adapters.creality_k2_model('http://192.0.2.10:7125', client), bad)
                adapter = adapters.make_adapter('creality-k2', 'http://192.0.2.10:7125', client, 'p1')
                observed = await adapter.observe()        # telemetry still arrives
                self.assertIsNone(observed['printer']['detected_model'], bad)
                self.assertIn('state', observed['printer'])

    async def test_creality_observation_and_idempotent_ingestion(self):
        seen = []
        async with httpx.AsyncClient(transport=fake_moonraker(K2_OBJECTS, seen=seen)) as client:
            svc = PrinterService(self.engine, client)
            pid = await svc.ensure_printer(name='Creality K2 Combo', adapter='creality-k2', address='http://192.0.2.10:7125',
                                           hostname='K2-A1B2', manufacturer='Creality', model='K2 Combo')
            again = await svc.ensure_printer(name='dup', adapter='creality-k2', address='http://192.0.2.10:7125',
                                             hostname=None, manufacturer=None, model=None)
            self.assertEqual(pid, again)
            adapter = adapters.make_adapter('creality-k2', 'http://192.0.2.10:7125', client, 'K2-A1B2')
            obs = await svc.poll_once({'id': pid}, adapter)
            await svc.poll_once({'id': pid}, adapter)   # second poll must not duplicate anything
        self.assertEqual(set(seen), {'GET'}, 'adapters must never send anything but GET')
        slots = obs['feeders'][0]['slots']
        self.assertEqual([s['label'] for s in slots], ['1A', '1B', '1C', '1D', 'SP'])
        self.assertEqual(slots[1]['color'].upper(), '#C12E1F')
        self.assertTrue(slots[1]['tag_reported'])
        self.assertEqual(obs['temperatures']['nozzle']['actual'], 24.4)
        self.assertEqual(obs['printer']['creality_error'] is not None, True)  # no push socket in tests
        async with self.engine.connect() as c:
            jobs = (await c.execute(text('SELECT external_id, status FROM pp_print_job ORDER BY external_id'))).all()
            nslots = (await c.execute(text('SELECT COUNT(*) FROM pp_slot'))).scalar_one()
            nfeed = (await c.execute(text('SELECT COUNT(*) FROM pp_feeder'))).scalar_one()
            used = (await c.execute(text('SELECT COUNT(*) FROM pp_usage_event'))).scalar_one()
        self.assertEqual([tuple(j) for j in jobs], [('0001', 'completed'), ('0002', 'cancelled')])
        self.assertEqual((nfeed, nslots, used), (1, 5, 0))

class NativeDashboardTests(unittest.IsolatedAsyncioTestCase):
    async def test_contract_matches_ui_expectations(self):
        from services.printport.live import native_dashboard
        box = json.loads(json.dumps(BOX))
        box['T1']['filament'] = 'B'
        async with httpx.AsyncClient(transport=fake_moonraker(K2_OBJECTS, box=box)) as client:
            adapter = adapters.make_adapter('creality-k2', 'http://192.0.2.10:7125', client, 'K2-A1B2')
            obs = await adapter.observe()
        import time as _t
        obs['observed_at'] = _t.time()
        spools = [{'id': 9, 'filament': {'id': 1, 'material': 'PLA', 'color_hex': 'C12E1F', 'name': 'Red',
                                         'vendor': {'name': 'Creality'}}, 'remaining_weight': 800}]
        d = native_dashboard({'hostname': 'K2-A1B2'}, obs, None, [{'at': _t.time(), 'temperatures': obs['temperatures']}],
                             30, spools, {'1B': 9})
        for key in ('printer', 'active_filament_slot', 'temperatures', 'temperature_history', 'cfs_environment', 'slots',
                    'all_spools', 'spoolman', 'deductions_enabled', 'printer_writes_enabled'):
            self.assertIn(key, d)
        self.assertEqual(d['printer']['connection'], 'online')
        self.assertEqual(d['printer']['id'], 'K2-A1B2')
        self.assertEqual(d['printer']['cfs_connection'], 'connected')
        self.assertEqual(d['printer']['print_status'], 'standby')
        self.assertEqual(d['active_filament_slot'], '1B')
        self.assertEqual([s['label'] for s in d['slots']], ['1A', '1B', '1C', '1D', 'SP'])
        self.assertEqual(d['slots'][1]['spool_id'], 9)
        self.assertEqual(d['slots'][1]['spool']['id'], 9)
        self.assertFalse(d['deductions_enabled'] or d['printer_writes_enabled'])
        stale = native_dashboard({'hostname': 'K2-A1B2'}, {**obs, 'observed_at': _t.time() - 1000}, None, [], 30, [], {})
        self.assertEqual(stale['printer']['connection'], 'stale')
        self.assertEqual({s['state'] for s in stale['slots']}, {'disconnected'})


class AddPrinterTests(unittest.IsolatedAsyncioTestCase):
    def test_check_address(self):
        self.assertEqual(adapters.check_address('192.168.20.214'), 'http://192.168.20.214:7125')
        self.assertEqual(adapters.check_address('http://192.168.20.214:7125/'), 'http://192.168.20.214:7125')
        for bad in ('127.0.0.1', 'http://localhost:7125', '169.254.1.1', 'http://172.18.0.2:7125', 'http://u:p@10.0.0.5',
                    'http://10.0.0.5/printer/gcode/script?script=M112', 'ftp://10.0.0.5', '', 'x' * 300):
            with self.assertRaises(ValueError, msg=bad):
                adapters.check_address(bad)

    async def test_start_is_idempotent_and_stop_printer(self):
        with tempfile.TemporaryDirectory() as d:
            engine = create_async_engine(f'sqlite+aiosqlite:///{Path(d) / "a.db"}')
            async with engine.begin() as c:
                await c.run_sync(eng.upgrade_sync)
            seen = []
            async with httpx.AsyncClient(transport=fake_moonraker(K2_OBJECTS, seen=seen)) as client:
                svc = PrinterService(engine, client, interval=15)
                pid = await svc.ensure_printer(name='K2', adapter='creality-k2', address='http://192.0.2.10:7125',
                                               hostname='K2-A1B2', manufacturer=None, model=None)
                printers = await svc.printers()
                svc.start(printers)
                svc.start(printers)
                self.assertEqual(len(svc.by_printer), 1)
                await asyncio.sleep(0.2)
                await svc.stop_printer(pid)
                self.assertEqual(svc.by_printer, {})
                await svc.stop()
            self.assertEqual(set(seen), {'GET'}, 'monitoring is read-only')
            await engine.dispose()


class SlotAssignmentTests(unittest.IsolatedAsyncioTestCase):
    async def test_assign_change_review_confirm(self):
        from services.printport_printers import slots
        with tempfile.TemporaryDirectory() as d:
            engine = create_async_engine(f'sqlite+aiosqlite:///{Path(d) / "s.db"}')
            async with engine.begin() as c:
                await c.run_sync(eng.upgrade_sync)
                await c.execute(text("INSERT INTO vendor (id, registered, name) VALUES (1, '2024-01-01', 'V')"))
                await c.execute(text("INSERT INTO filament (id, registered, name, vendor_id, density, diameter) "
                                     "VALUES (1, '2024-01-01', 'F', 1, 1.24, 1.75)"))
                for sid, archived in ((9, 0), (10, 1)):
                    await c.execute(text("INSERT INTO spool (id, registered, filament_id, used_weight, archived) "
                                         "VALUES (:i, '2024-01-01', 1, 0, :a)"), {'i': sid, 'a': archived})
            box = json.loads(json.dumps(BOX))
            async with httpx.AsyncClient(transport=fake_moonraker(K2_OBJECTS, box=box)) as client:
                svc = PrinterService(engine, client)
                pid = await svc.ensure_printer(name='K2', adapter='creality-k2', address='http://192.0.2.10:7125',
                                               hostname='K2-A1B2', manufacturer=None, model=None)
                adapter = adapters.make_adapter('creality-k2', 'http://192.0.2.10:7125', client, 'K2-A1B2')
                await svc.poll_once({'id': pid}, adapter)
                with self.assertRaises(slots.SlotError):
                    await slots.assign(engine, pid, '1B', 10, 'alice')        # archived
                await slots.assign(engine, pid, '1B', 9, 'alice')
                await slots.assign(engine, pid, '1D', 9, 'alice')             # moves: one slot per spool
                rows = {r['label']: r for r in await slots.list_slots(engine, pid)}
                self.assertEqual((rows['1B']['spool_id'], rows['1D']['spool_id']), (None, 9))
                await svc.poll_once({'id': pid}, adapter)                     # unchanged: no review
                self.assertFalse(any(r['reassignment_needed'] for r in await slots.list_slots(engine, pid)))
                box['T1']['color_value'][3] = '0FF0000'                       # different spool loaded in 1D
                await svc.poll_once({'id': pid}, adapter)
                rows = {r['label']: r for r in await slots.list_slots(engine, pid)}
                self.assertTrue(rows['1D']['reassignment_needed'])
                await slots.acknowledge(engine, pid, '1D', 'alice')
                self.assertFalse({r['label']: r for r in await slots.list_slots(engine, pid)}['1D']['reassignment_needed'])
                await slots.unassign(engine, pid, '1D', 'alice')
            kinds = [e['kind'] for e in reversed(await slots.events(engine, pid))]
            self.assertEqual(kinds, ['slot.assigned', 'slot.assigned', 'slot.changed', 'slot.confirmed', 'slot.unassigned'])
            await engine.dispose()


if __name__ == '__main__':
    unittest.main()
