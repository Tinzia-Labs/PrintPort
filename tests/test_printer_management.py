"""Printer management API (add/edit/remove, declared feeders, slot assignment safeguards),
the AI provider bench, and protection of manually verified specification values."""
import asyncio
import time
import unittest
from unittest.mock import AsyncMock, patch

from services.printport import ai
from tests.test_products import ProductEnv, W

P = '/api/printport/v1'


class PrinterManagementTests(ProductEnv):
    EXTRA_ENV = {'PRINTPORT_PRINTER_MONITORING': 'enabled'}

    def wait_slots(self, pid, n):
        for _ in range(50):
            d = self.c.get(f'{P}/printers/{pid}').json()
            if len(d['slots']) >= n:
                return d
            time.sleep(0.1)
        self.fail(f'slots never appeared: {d}')

    def test_manual_printer_with_declared_feeders(self):
        r = self.c.post(f'{P}/printers', headers=W, json={
            'name': 'Shelf printer', 'adapter': 'manual', 'manufacturer': 'Prusa', 'model': 'MK4S',
            'declared_feeders': [{'kind': 'prusa-mmu3'}, {'kind': 'external', 'slots': 2}]})
        self.assertEqual(r.status_code, 201, r.text)
        p = r.json()
        self.assertEqual(p['config']['declared_feeders'][0], {'kind': 'prusa-mmu3', 'name': 'MMU3', 'slots': 5})
        self.assertFalse(p['has_secret'])
        self.assertTrue(all(v == 'unsupported' for k, v in p['support'].items() if k in ('printer_writes', 'rfid_write', 'auto_deductions')))
        d = self.wait_slots(p['id'], 7)
        labels = [s['label'] for s in d['slots']]
        self.assertEqual(len(labels), len(set(labels)))
        # the slot limit for a declared system is enforced
        too_many = self.c.post(f'{P}/printers', headers=W, json={'name': 'X', 'adapter': 'manual',
                                                                  'declared_feeders': [{'kind': 'external', 'slots': 9}]})
        self.assertEqual(too_many.json()['config']['declared_feeders'][0]['slots'], 4)
        self.assertEqual(self.c.post(f'{P}/printers', headers=W, json={'name': 'X', 'adapter': 'manual',
                                                                       'declared_feeders': [{'kind': 'nonsense'}]}).status_code, 400)

        # assign a spool, then refuse to remove the printer without confirmation
        spool = self.register()['spool_ids'][0]
        a = self.c.put(f'{P}/printers/{p["id"]}/slots/{labels[0]}/assignment', headers=W, json={'spool_id': spool})
        self.assertEqual(a.status_code, 200, a.text)
        self.assertEqual(len(self.c.get(f'{P}/assignments').json()), 1)
        # moving the same spool to another slot releases the first one (one spool, one place)
        b = self.c.put(f'{P}/printers/{p["id"]}/slots/{labels[1]}/assignment', headers=W, json={'spool_id': spool})
        self.assertEqual(b.status_code, 200, b.text)
        open_ = self.c.get(f'{P}/assignments').json()
        self.assertEqual([x['label'] for x in open_], [labels[1]])

        # edit
        e = self.c.patch(f'{P}/printers/{p["id"]}', headers=W, json={'name': 'Renamed', 'nozzle': '0.6'})
        self.assertEqual(e.status_code, 200, e.text)
        self.assertEqual((e.json()['name'], e.json()['config']['nozzle']), ('Renamed', '0.6'))
        self.assertEqual(self.c.patch(f'{P}/printers/{p["id"]}', headers=W, json={}).status_code, 400)

        # remove: 409 while a spool is assigned, then explicit confirmation
        self.assertEqual(self.c.delete(f'{P}/printers/{p["id"]}', headers=W).status_code, 409)
        self.assertTrue(self.c.get(f'{P}/printers/{p["id"]}').json()['live']['polling'],
                        'a refused removal leaves the printer monitored')
        self.assertEqual(self.c.delete(f'{P}/printers/{p["id"]}?confirm=unassign', headers=W).status_code, 204)
        self.assertEqual(self.c.get(f'{P}/printers/{p["id"]}').status_code, 404)
        self.assertEqual(self.c.get(f'{P}/assignments').json(), [])
        # CSRF: writes need the request header and origin
        self.assertEqual(self.c.post(f'{P}/printers', json={'name': 'X', 'adapter': 'manual'}).status_code, 403)

    def test_secret_edit_without_secret_storage_changes_nothing(self):
        from services.printport.app import app
        r = self.c.post(f'{P}/printers', headers=W, json={'name': 'MK4', 'adapter': 'prusalink', 'address': '192.0.2.40',
                                                          'username': 'maker'})
        pid = r.json()['id']
        with patch.object(type(app.state.store), 'secrets_available', new=property(lambda s: False)):
            e = self.c.patch(f'{P}/printers/{pid}', headers=W, json={'address': '192.0.2.41', 'secret': 'synthetic-new'})
        self.assertEqual(e.status_code, 503, e.text)
        self.assertIn('192.0.2.40', self.c.get(f'{P}/printers/{pid}').json()['address'])

    def test_failed_secret_write_keeps_the_address(self):
        from services.printport.app import app
        r = self.c.post(f'{P}/printers', headers=W, json={'name': 'MK4', 'adapter': 'prusalink', 'address': '192.0.2.40',
                                                          'username': 'maker'})
        pid = r.json()['id']

        def broken(*a, **k):
            raise OSError('disk full')
        with patch.object(type(app.state.store), 'set_secret', broken), self.assertRaises(OSError):
            self.c.patch(f'{P}/printers/{pid}', headers=W, json={'address': '192.0.2.41', 'secret': 'synthetic-new'})
        self.assertIn('192.0.2.40', self.c.get(f'{P}/printers/{pid}').json()['address'], 'the address change rolled back')
        self.assertFalse(self.c.get(f'{P}/printers/{pid}').json()['has_secret'])

    def test_credentials_and_camera_rules(self):
        # a secret is stored encrypted, reported only as present, never returned
        r = self.c.post(f'{P}/printers', headers=W, json={'name': 'MK4', 'adapter': 'prusalink', 'address': '192.0.2.40',
                                                          'username': 'maker', 'secret': 'hunter2-not-returned'})
        self.assertEqual(r.status_code, 201, r.text)
        self.assertTrue(r.json()['has_secret'])
        self.assertNotIn('hunter2', self.c.get(f'{P}/printers/{r.json()["id"]}').text)
        self.assertNotIn('hunter2', self.c.get(f'{P}/printers').text)
        # camera URLs must be on the printer's own host (no proxying arbitrary URLs)
        bad = self.c.patch(f'{P}/printers/{r.json()["id"]}', headers=W,
                           json={'camera': {'mode': 'snapshot', 'url': 'http://198.51.100.9/snap.jpg'}})
        self.assertEqual(bad.status_code, 400)
        ok = self.c.patch(f'{P}/printers/{r.json()["id"]}', headers=W,
                          json={'camera': {'mode': 'snapshot', 'url': 'http://192.0.2.40/webcam/?action=snapshot'}})
        self.assertEqual(ok.status_code, 200, ok.text)
        # relay mode needs a configured relay (disabled in tests)
        self.assertEqual(self.c.patch(f'{P}/printers/{r.json()["id"]}', headers=W, json={'camera': {'mode': 'relay'}}).status_code, 400)
        # discovery only scans one private /24
        for subnet in ('8.8.8.0/24', '192.168.10.0/16', '172.17.0.0/24'):
            self.assertEqual(self.c.post(f'{P}/printers/discover', headers=W, json={'subnet': subnet}).status_code, 400, subnet)
        caps = self.c.get(f'{P}/capabilities').json()
        self.assertIn('creality-k2', str(caps))


class ProviderBenchTests(ProductEnv):
    def provider(self):
        r = self.c.post('/api/ai/providers', headers=W, json={'name': 'Local Ollama', 'kind': 'ollama', 'base_url': 'http://192.0.2.43:11434',
                                                              'model': 'qwen3.5:9b', 'vision_model': 'qwen3.5:9b'})
        self.assertEqual(r.status_code, 201, r.text)
        return r.json()['id']

    def test_bench_reports_result_timing_and_writes_nothing(self):
        pid = self.provider()
        img = self.upload()
        raw = {'is_filament': True, 'manufacturer': 'ELEGOO', 'material': 'PLA', 'name': 'Galaxy PLA', 'color_name': 'Purple',
               'color_hex': '#34276E', 'diameter_mm': 1.75, 'net_weight_g': 1000, 'nozzle_temp_min': 190, 'nozzle_temp_max': 230,
               'confidence': {'material': 'high'}, 'evidence': ['label text ELEGOO PLA']}
        before = self.c.get('/api/inventory').json()['spools']
        with patch.object(ai.AIClient, 'complete_json', new_callable=AsyncMock,
                          return_value=(raw, {'model': 'qwen3.5:9b', 'provider': 'ollama'})):
            r = self.c.post('/api/ai/test', headers=W, json={'provider_id': pid, 'images': [img]})
        self.assertEqual(r.status_code, 200, r.text)
        body = r.json()
        self.assertEqual(body['meta']['model'], 'qwen3.5:9b')
        self.assertIsInstance(body['elapsed_ms'], int)
        self.assertEqual(body['proposal']['manufacturer'], 'ELEGOO')
        self.assertIn('material', body['filled'])
        self.assertEqual(self.c.get('/api/inventory').json()['spools'], before)
        # the bench never caches: a second run calls the model again
        with patch.object(ai.AIClient, 'complete_json', new_callable=AsyncMock, return_value=(raw, {'model': 'm'})) as m:
            self.c.post('/api/ai/test', headers=W, json={'provider_id': pid, 'images': [img]})
            self.assertEqual(m.await_count, 1)
        self.assertEqual(self.c.post('/api/ai/test', headers=W, json={'provider_id': pid}).status_code, 400)
        self.assertEqual(self.c.post('/api/ai/test', json={'provider_id': pid, 'images': [img]}).status_code, 403)


class RestartPersistenceTests(ProductEnv):
    def test_settings_templates_history_and_printers_survive_restart(self):
        from fastapi.testclient import TestClient
        from tests.test_products import ORIGIN, app
        t = self.c.post('/api/labels/templates', headers=W, json={'name': 'Thermal 58x40', 'settings': {'size': 'standard'}})
        self.assertEqual(t.status_code, 201, t.text)
        spool = self.register()['spool_ids'][0]
        self.c.post('/api/labels/history', headers=W, json={'spool_ids': [spool], 'size': '58×40 mm', 'mode': 'thermal'})
        prov = self.c.post('/api/ai/providers', headers=W, json={'name': 'Ollama', 'kind': 'ollama', 'base_url': 'http://192.0.2.43:11434',
                                                                 'model': 'm', 'vision_model': 'm'})
        self.assertEqual(prov.status_code, 201, prov.text)
        self.client.__exit__(None, None, None)                 # stop the app (container restart)
        self.client = TestClient(app, base_url=ORIGIN)
        self.c = self.client.__enter__()
        self.c.post('/api/auth/login', json={'username': 'owner', 'password': 'correct horse battery'}, headers=W)
        self.assertEqual([x['name'] for x in self.c.get('/api/labels/templates').json()['templates']], ['Thermal 58x40'])
        self.assertEqual([h['spool_ids'] for h in self.c.get('/api/labels/history').json()['history']], [[spool]])
        self.assertEqual([p['name'] for p in self.c.get('/api/ai/providers').json()['providers']], ['Ollama'])
        self.assertIn(spool, [s['id'] for s in self.c.get('/api/inventory').json()['spools']])


class ManualValueProtectionTests(ProductEnv):
    def test_import_keeps_manual_values_unless_overwrite_is_explicit(self):
        fid = self.register(spec={'values': {'nozzle_temp_min': 190}, 'source': {'source': 'label-photo'}})['filament_id']
        url = f'/api/inventory/product/{fid}/spec'
        self.c.put(url, json={'values': {'nozzle_temp_min': 205, 'bed_temp_max': 60}}, headers=W)   # manual, not locked
        src = {'source': 'label-photo', 'model': 'qwen3.5:9b'}
        r = self.c.put(url, json={'mode': 'replace', 'values': {'nozzle_temp_min': 180, 'bed_temp_max': 70, 'fan_max': 100},
                                  'source': src}, headers=W).json()
        self.assertEqual(r['spec']['specs']['nozzle_temp_min'], 205)
        self.assertEqual(r['spec']['specs']['bed_temp_max'], 60)
        self.assertEqual(r['spec']['specs']['fan_max'], 100)
        self.assertIn('nozzle_temp_min', r['skipped'])
        # an explicit per-field choice is required to replace a manual value
        r = self.c.put(url, json={'mode': 'replace', 'values': {'nozzle_temp_min': 180, 'bed_temp_max': 70}, 'source': src,
                                  'overwrite_manual': ['bed_temp_max']}, headers=W).json()
        self.assertEqual(r['spec']['specs']['nozzle_temp_min'], 205)
        self.assertEqual(r['spec']['specs']['bed_temp_max'], 70)
        self.assertEqual(r['spec']['provenance']['bed_temp_max']['source'], 'label-photo')


if __name__ == '__main__':
    unittest.main()
