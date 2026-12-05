"""Chamber light control: the one printer command Printport sends (owner-authorised 2026-12-02).

Only the validated K2 command, only when turned on per printer, rate-limited and recorded. Every other
printer write, RFID programming and automatic deductions stay gated."""
import asyncio
import json
import time
import unittest

import httpx
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import create_async_engine

from services.printport_inventory.schema import pp_event
from services.printport_printers import adapters
from services.printport_printers.service import PrinterService
from services.printport import native
from tests.test_printer_adapters import BOX, K2_OBJECTS, fake_moonraker
from tests.test_products import ProductEnv, W

P = '/api/printport/v1'


def light_printer(state):
    """Moonraker that reports `output_pin LED` and accepts only the two light scripts."""
    calls = []

    def handler(req: httpx.Request):
        calls.append((req.method, req.url.path, dict(req.url.params)))
        if req.url.path == '/printer/gcode/script':
            script = req.url.params.get('script')
            if script not in ('SET_PIN PIN=LED VALUE=1', 'SET_PIN PIN=LED VALUE=0'):
                return httpx.Response(400, json={'error': 'unexpected script'})
            state['value'] = 1.0 if script.endswith('1') else 0.0
            return httpx.Response(200, json={'result': 'ok'})
        if req.url.path == '/printer/objects/query' and 'output_pin LED' in req.url.params:
            return httpx.Response(200, json={'result': {'status': {'output_pin LED': {'value': state['value']}}}})
        return httpx.Response(404)
    return handler, calls


class AdapterTests(unittest.IsolatedAsyncioTestCase):
    async def test_reads_and_switches_with_fixed_scripts_only(self):
        state = {'value': 0.0}
        handler, calls = light_printer(state)
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            a = adapters.make_adapter('creality-k2', 'http://192.0.2.10:7125', client, 'K2')
            self.assertEqual(await a.lights(), {'chamber': {'on': False, 'level': 0.0}})
            self.assertEqual(await a.set_light('chamber', True), {'chamber': {'on': True, 'level': 1.0}})
            self.assertEqual(await a.set_light('chamber', False), {'chamber': {'on': False, 'level': 0.0}})
            with self.assertRaises(ValueError):
                await a.set_light('nozzle', True)
            with self.assertRaises(ValueError):
                await a.set_light('chamber', 'yes')
        posts = [c for c in calls if c[0] == 'POST']
        self.assertEqual([c[2]['script'] for c in posts], ['SET_PIN PIN=LED VALUE=1', 'SET_PIN PIN=LED VALUE=0'])

    async def test_observation_reports_light_and_stays_get_only(self):
        seen = []
        async with httpx.AsyncClient(transport=fake_moonraker(K2_OBJECTS, box=BOX, seen=seen)) as client:
            obs = await adapters.make_adapter('creality-k2', 'http://192.0.2.10:7125', client, 'K2').observe()
        self.assertIn('lights', obs)
        self.assertEqual(set(seen), {'GET'})

    def test_capability_is_only_on_the_validated_adapter(self):
        self.assertEqual(adapters.REGISTRY['creality-k2'].support['chamber_light'], 'validated')
        for kind, info in adapters.REGISTRY.items():
            if kind != 'creality-k2':
                self.assertEqual(info.support['chamber_light'], 'unsupported', kind)
            for gated in ('printer_writes', 'rfid_write', 'auto_deductions'):
                self.assertEqual(info.support[gated], 'unsupported', kind)


class ServiceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.engine = create_async_engine('sqlite+aiosqlite://')
        async with self.engine.begin() as c:
            await c.run_sync(lambda sc: pp_event.create(sc))
        self.state = {'value': 0.0}
        handler, self.calls = light_printer(self.state)
        self.client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        self.svc = PrinterService(self.engine, self.client)
        self.printer = {'id': 'k2', 'adapter': 'creality-k2', 'address': 'http://192.0.2.10:7125', 'hostname': 'K2',
                        'enabled': True, 'config': {'light_control': True}}

        async def printers():
            return [self.printer]
        self.svc.printers = printers

    async def asyncTearDown(self):
        await self.client.aclose()
        await self.engine.dispose()

    async def test_switch_records_event_and_updates_live_state(self):
        self.svc.latest['k2'] = {'observed_at': time.time(), 'lights': {'chamber': {'on': False, 'level': 0.0}}}
        out = await self.svc.set_light('k2', True, 'local:owner')
        self.assertEqual((out['on'], out['allowed'], out['supported']), (True, True, True))
        self.assertTrue(self.svc.latest['k2']['lights']['chamber']['on'])
        async with self.engine.connect() as c:
            row = (await c.execute(sa.text('SELECT kind, data FROM pp_event'))).first()
        data = row[1] if isinstance(row[1], dict) else json.loads(row[1])
        self.assertEqual((row[0], data['requested'], data['before'], data['after'], data['by']),
                         ('printer.light', True, False, True, 'local:owner'))

    async def test_rate_limited(self):
        await self.svc.set_light('k2', True, 'o')
        with self.assertRaises(OverflowError):
            await self.svc.set_light('k2', False, 'o')
        self.svc.light_at['k2'] -= 2
        self.assertFalse((await self.svc.set_light('k2', False, 'o'))['on'])

    async def test_refused_when_not_allowed_or_unsupported(self):
        self.printer['config'] = {}
        with self.assertRaises(PermissionError):
            await self.svc.set_light('k2', True, 'o')
        self.printer.update(config={'light_control': True}, enabled=False)
        with self.assertRaises(PermissionError):
            await self.svc.set_light('k2', True, 'o')
        self.printer.update(enabled=True, adapter='moonraker')
        with self.assertRaises(PermissionError):
            await self.svc.set_light('k2', True, 'o')
        with self.assertRaises(LookupError):
            await self.svc.set_light('nope', True, 'o')
        self.assertFalse([c for c in self.calls if c[0] == 'POST'])

    async def test_off_by_default_on_a_supported_printer(self):
        self.printer['config'] = {}                      # a newly added K2: nobody has turned light control on
        info = self.svc.light_info(self.printer)
        self.assertEqual((info['supported'], info['allowed']), (True, False))
        with self.assertRaises(PermissionError):
            await self.svc.set_light('k2', True, 'o')
        self.assertFalse([c for c in self.calls if c[0] == 'POST'])

    async def test_only_the_selected_printer_is_commanded(self):
        hosts = []
        handler, _ = light_printer(self.state)

        def recording(req):
            hosts.append((req.method, req.url.host))
            return handler(req)
        other = {'id': 'k2b', 'adapter': 'creality-k2', 'address': 'http://192.0.2.11:7125', 'hostname': 'K2b',
                 'enabled': True, 'config': {'light_control': True}}

        async def printers():
            return [other, self.printer]
        self.svc.printers = printers
        async with httpx.AsyncClient(transport=httpx.MockTransport(recording)) as client:
            self.svc.client = client
            await self.svc.set_light('k2', True, 'o')
        self.assertTrue(hosts)
        self.assertEqual({h for _, h in hosts}, {'192.0.2.10'})          # never the other printer

    async def test_state_follows_the_printer(self):
        # changed on the printer screen or in the Creality app: the next poll reads it
        self.state['value'] = 1.0
        async with httpx.AsyncClient(transport=httpx.MockTransport(light_printer(self.state)[0])) as client:
            lights = await adapters.make_adapter('creality-k2', 'http://192.0.2.10:7125', client, 'K2').lights()
        self.svc.latest['k2'] = {'lights': lights}
        self.assertTrue(self.svc.light_info(self.printer)['on'])


class ScopeAndApiTests(ProductEnv):
    def test_concurrent_edits_of_one_printer_keep_both_changes(self):
        import asyncio
        import concurrent.futures
        from unittest.mock import patch
        from services.printport import api_printers
        p = self.c.post(f'{P}/printers', headers=W, json={'name': 'Bench', 'adapter': 'manual'}).json()
        real = api_printers._printer

        async def slow(request, printer_id):
            row = await real(request, printer_id)
            await asyncio.sleep(0.2)                  # without the lock both requests would merge into this copy
            return row
        with patch.object(api_printers, '_printer', slow), concurrent.futures.ThreadPoolExecutor(2) as pool:
            done = list(pool.map(lambda b: self.c.patch(f'{P}/printers/{p["id"]}', headers=W, json=b),
                                 [{'nozzle': '0.6'}, {'username': 'maker2'}]))
        self.assertEqual([r.status_code for r in done], [200, 200], [r.text[:200] for r in done])
        cfg = [x for x in self.c.get(f'{P}/printers').json() if x['id'] == p['id']][0]['config']
        self.assertEqual((cfg.get('nozzle'), cfg.get('username')), ('0.6', 'maker2'), cfg)

    EXTRA_ENV = {'PRINTPORT_PRINTER_MONITORING': 'enabled'}
    def test_token_scope_mapping(self):
        self.assertEqual(native.needed_scope('PUT', '/api/printport/v1/printers/k2/light'), 'printers:light')
        self.assertEqual(native.needed_scope('GET', '/api/printport/v1/printers/k2/light'), 'printers:read')
        self.assertIsNone(native.needed_scope('PUT', '/api/printport/v1/printers/k2/light/extra'))
        self.assertIsNone(native.needed_scope('POST', '/api/printport/v1/printers/k2/light'))
        self.assertIn('printers:light', native.SCOPES)

    def test_unsupported_printer_cannot_enable_or_switch(self):
        p = self.c.post(f'{P}/printers', headers=W, json={'name': 'Shelf', 'adapter': 'manual'}).json()
        self.assertEqual(self.c.patch(f'{P}/printers/{p["id"]}', headers=W, json={'light_control': True}).status_code, 400)
        r = self.c.put(f'{P}/printers/{p["id"]}/light', headers=W, json={'on': True})
        self.assertEqual(r.status_code, 403)
        g = self.c.get(f'{P}/printers/{p["id"]}/light').json()
        self.assertEqual((g['supported'], g['allowed'], g['on']), (False, False, None))
        self.assertEqual(self.c.put(f'{P}/printers/{p["id"]}/light', headers=W, json={'on': 'maybe'}).status_code, 422)
        self.assertEqual(self.c.put(f'{P}/printers/missing/light', headers=W, json={'on': True}).status_code, 404)

    def test_only_an_administrator_can_turn_light_control_on(self):
        p = self.c.post(f'{P}/printers', headers=W, json={'name': 'Shelf', 'adapter': 'manual'}).json()
        r = self.c.post('/api/tokens', headers=W, json={'name': 'light', 'scopes': ['printers:light', 'printers:read']})
        self.assertEqual(r.status_code, 201, r.text)
        token = {'Authorization': f'Bearer {r.json()["token"]}'}
        r = self.c.patch(f'{P}/printers/{p["id"]}', headers=token, json={'light_control': True})
        self.assertIn(r.status_code, (401, 403), r.text)               # a token can switch, never enable
        self.assertFalse([x for x in self.c.get(f'{P}/printers').json() if x['id'] == p['id']][0]['config']
                         .get('light_control'))

    def test_documented_in_openapi(self):
        spec = self.c.get(f'{P}/openapi.json').json()
        ops = spec['paths']['/printers/{printer_id}/light']
        self.assertEqual(set(ops), {'get', 'put'})
        self.assertIn('printers:light', ops['put']['description'])


if __name__ == '__main__':
    unittest.main()
