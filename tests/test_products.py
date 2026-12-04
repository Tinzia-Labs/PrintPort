"""Product specifications, provenance, locks and photos; registration carries AI/catalog details."""
import asyncio
import io
import os
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from PIL import Image

from services.printport import auth
from services.printport.app import app

ORIGIN = 'http://printport.test:8080'
W = {'Origin': ORIGIN, 'X-Printport-Request': '1'}


def jpeg(color=(200, 30, 30)):
    buf = io.BytesIO()
    Image.new('RGB', (64, 48), color).save(buf, 'JPEG')
    return buf.getvalue()


class ProductEnv(unittest.TestCase):
    def setUp(self):
        # each cleanup is registered as soon as its resource exists (they run in reverse order, also when a
        # later step of setUp fails, which skips tearDown)
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        d = Path(self.dir.name)
        self.env = patch.dict(os.environ, {'PRINTPORT_PUBLIC_URL': ORIGIN, 'PRINTPORT_DATABASE_URL': f'sqlite+aiosqlite:///{d / "pp.db"}',
                                           'PRINTPORT_DATA_DIR': str(d), 'PRINTPORT_PRINTER_MONITORING': 'disabled',
                                           'PRINTPORT_CAMERA_RELAY_URL': 'off', 'PRINTPORT_AUTH': 'local',
                                           **getattr(self, 'EXTRA_ENV', {})})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.removed = {k: os.environ.pop(k) for k in ('PRINT_AUTHENTIK_SESSION_URL', 'PRINT_PUBLIC_ORIGIN', 'PRINT_SPOOLMAN_URL',
                                                       'PRINT_CFS_URL', 'PRINT_INVENTORY_DB_URL', 'PRINT_LEGACY_SPOOLMAN_PORT')
                        if k in os.environ}
        self.addCleanup(os.environ.update, self.removed)
        self.client = TestClient(app, base_url=ORIGIN)
        self.c = self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)
        asyncio.run(auth.LocalAuthenticator(app.state.native.engine).create_user('owner', 'correct horse battery'))
        self.c.post('/api/auth/login', json={'username': 'owner', 'password': 'correct horse battery'}, headers=W)

    def tearDown(self):
        pass                    # everything is released by the cleanups registered in setUp

    def upload(self, color=(200, 30, 30)):
        r = self.c.post('/api/uploads', content=jpeg(color), headers={**W, 'Content-Type': 'image/jpeg'})
        self.assertEqual(r.status_code, 201, r.text)
        return r.json()['id']

    def register(self, **extra):
        body = {'request_id': str(uuid.uuid4()), 'quantity': 2,
                'filament': {'vendor': 'ELEGOO', 'name': 'Galaxy PLA - Purple', 'material': 'PLA', 'color_hex': '34276E',
                             'weight': 1000},
                'spool': {'location': 'Shelf A'}, **extra}
        r = self.c.post('/api/inventory/register', json=body, headers=W)
        self.assertEqual(r.status_code, 201, r.text)
        return r.json()

class ProductTests(ProductEnv):
    def test_registration_with_spec_and_photo(self):
        photo = self.upload()
        res = self.register(spec={'values': {'nozzle_temp_min': 190, 'nozzle_temp_max': 230, 'color_name': 'Galaxy Purple',
                                             'drying_temp': 55},
                                  'source': {'source': 'label-photo', 'model': 'qwen2.5vl', 'confidence': 'medium'},
                                  'sources': {'drying_temp': {'source': 'open-filament-database',
                                                              'url': 'https://openfilamentdatabase.org'}}},
                            images=[{'id': photo, 'kind': 'label_photo'}])
        self.assertEqual(len(res['spool_ids']), 2)
        self.assertEqual(sorted(res['details']['spec_fields']), ['color_name', 'drying_temp', 'nozzle_temp_max', 'nozzle_temp_min'])
        self.assertEqual(res['details']['images'], 1)
        p = self.c.get(f'/api/inventory/product/{res["filament_id"]}').json()
        self.assertEqual(p['spec']['specs']['nozzle_temp_min'], 190)
        self.assertEqual(p['spec']['color_name'], 'Galaxy Purple')
        self.assertEqual(p['spec']['provenance']['nozzle_temp_min']['source'], 'label-photo')
        self.assertEqual(p['spec']['provenance']['drying_temp']['source'], 'open-filament-database')
        self.assertEqual([i['id'] for i in p['images']], [photo])
        self.assertEqual(sorted(p['spool_ids']), sorted(res['spool_ids']))
        inv = {s['id']: s for s in self.c.get('/api/inventory').json()['spools']}
        self.assertEqual(inv[res['spool_ids'][0]]['photo'], f'/api/uploads/{photo}')
        self.assertEqual(inv[res['spool_ids'][0]]['photo_kind'], 'product')

    def test_invalid_spec_rejected_before_anything_is_written(self):
        def state():                       # every record a registration could create: spools, products, vendors
            return (sorted(s['id'] for s in self.c.get('/api/v1/spool').json()),
                    sorted(f['id'] for f in self.c.get('/api/v1/filament').json()),
                    sorted(v['id'] for v in self.c.get('/api/v1/vendor').json()))
        before = state()
        r = self.c.post('/api/inventory/register', headers=W, json={
            'request_id': str(uuid.uuid4()), 'quantity': 1,
            'filament': {'vendor': 'X', 'name': 'Y', 'material': 'PLA'},
            'spec': {'values': {'nozzle_temp_min': 900}, 'source': {'source': 'label-photo'}}})
        self.assertEqual(r.status_code, 400)
        self.assertEqual(state(), before)
        r = self.c.post('/api/inventory/register', headers=W, json={
            'request_id': str(uuid.uuid4()), 'quantity': 1, 'filament': {'vendor': 'X', 'name': 'Y', 'material': 'PLA'},
            'spec': {'values': {'product_url': 'javascript:alert(1)'}, 'source': {'source': 'label-photo'}}})
        self.assertEqual(r.status_code, 400)
        self.assertEqual(state(), before)

    def test_invalid_overwrite_list_is_refused_before_any_write(self):
        res = self.register(spec={'values': {'nozzle_temp_min': 190}, 'source': {'source': 'label-photo'}})
        fid = res['filament_id']
        before = self.c.get(f'/api/inventory/product/{fid}').json()
        for bad in (1, 'density', [1], ['x' * 65]):
            r = self.c.post(f'/api/inventory/product/{fid}/research/apply', headers=W, json={
                'items': [{'key': 'density', 'value': 1.31, 'source': {'source': 'manufacturer', 'url': 'https://example.com/p'}}],
                'expected': {'density': before.get('density')}, 'overwrite_manual': bad})
            self.assertEqual(r.status_code, 400, (bad, r.text))
            r = self.c.put(f'/api/inventory/product/{fid}/spec', headers=W,
                           json={'values': {'bed_temp_max': 61}, 'overwrite_manual': bad})
            self.assertEqual(r.status_code, 400, (bad, r.text))
        self.assertEqual(self.c.get(f'/api/inventory/product/{fid}').json(), before)

    def test_partial_range_edit_is_checked_against_the_stored_value(self):
        res = self.register(spec={'values': {'nozzle_temp_min': 200, 'nozzle_temp_max': 230}, 'source': {'source': 'label-photo'}})
        url = f"/api/inventory/product/{res['filament_id']}/spec"
        self.assertEqual(self.c.put(url, json={'values': {'nozzle_temp_min': 240}}, headers=W).status_code, 400)
        self.assertEqual(self.c.put(url, json={'values': {'nozzle_temp_min': 210}}, headers=W).status_code, 200)

    def test_same_photo_for_product_and_spool_keeps_both_links(self):
        import asyncio as _a
        from services.printport import products
        from services.printport.app import app
        res = self.register()
        digest = self.upload()
        eng = app.state.native.engine
        _a.run(products.attach_image(eng, digest, kind='product', filament_id=res['filament_id'], actor='t'))
        img = _a.run(products.attach_image(eng, digest, kind='spool_photo', spool_id=res['spool_ids'][0], actor='t'))
        self.assertEqual((img['kind'], img['filament_id'], img['spool_id']), ('product', res['filament_id'], res['spool_ids'][0]))

    def test_fill_manual_lock_and_replace(self):
        res = self.register(spec={'values': {'nozzle_temp_min': 190}, 'source': {'source': 'label-photo'}})
        fid = res['filament_id']
        url = f'/api/inventory/product/{fid}/spec'
        # manual edit, locked
        r = self.c.put(url, json={'values': {'nozzle_temp_min': 200, 'bed_temp_max': 60}, 'locks': ['nozzle_temp_min']}, headers=W)
        self.assertEqual(r.status_code, 200, r.text)
        prov = r.json()['spec']['provenance']
        self.assertEqual(prov['nozzle_temp_min']['source'], 'manual')
        self.assertTrue(prov['nozzle_temp_min']['by'])
        self.assertEqual(r.json()['spec']['locks'], ['nozzle_temp_min'])
        # confirmed import cannot replace a locked value but replaces others
        r = self.c.put(url, json={'mode': 'replace', 'values': {'nozzle_temp_min': 185, 'bed_temp_max': 65},
                                  'source': {'source': 'open-filament-database', 'url': 'https://openfilamentdatabase.org'}}, headers=W)
        body = r.json()
        # locked values are never replaced; unlocked manual values are kept unless the person ticks them
        self.assertEqual(body['skipped'], {'nozzle_temp_min': 'locked', 'bed_temp_max': 'kept manually verified value'})
        self.assertEqual(body['spec']['specs'], {'nozzle_temp_min': 200, 'bed_temp_max': 60})
        r = self.c.put(url, json={'mode': 'replace', 'values': {'nozzle_temp_min': 185, 'bed_temp_max': 65},
                                  'overwrite_manual': ['bed_temp_max', 'nozzle_temp_min'],
                                  'source': {'source': 'open-filament-database', 'url': 'https://openfilamentdatabase.org'}}, headers=W)
        body = r.json()
        self.assertEqual(body['skipped'], {'nozzle_temp_min': 'locked'})
        self.assertEqual(body['spec']['specs'], {'nozzle_temp_min': 200, 'bed_temp_max': 65})
        # an import cannot claim to be manual
        self.assertEqual(self.c.put(url, json={'mode': 'replace', 'values': {'fan_max': 100}, 'source': {'source': 'manual'}},
                                    headers=W).status_code, 400)
        # second registration of the same product only fills empty fields
        again = self.register(spec={'values': {'nozzle_temp_min': 170, 'drying_hours': 6}, 'source': {'source': 'label-photo'}})
        self.assertEqual(again['filament_id'], fid)
        self.assertEqual(again['details']['spec_fields'], ['drying_hours'])
        self.assertIn('nozzle_temp_min: locked', again['details']['warnings'])
        # CSRF
        self.assertEqual(self.c.put(url, json={'values': {'fan_max': 100}}).status_code, 403)

    def test_photos_attach_detach(self):
        res = self.register()
        sid, fid = res['spool_ids'][0], res['filament_id']
        a, b = self.upload((10, 200, 10)), self.upload((10, 10, 200))
        self.assertEqual(self.c.post(f'/api/inventory/product/{fid}/images', json={'image': a}, headers=W).status_code, 201)
        self.assertEqual(self.c.post(f'/api/inventory/spool/{sid}/images', json={'image': b}, headers=W).status_code, 201)
        self.assertEqual(self.c.post(f'/api/inventory/spool/{sid}/images', json={'image': '0' * 64}, headers=W).status_code, 404)
        self.assertEqual(self.c.post(f'/api/inventory/spool/{sid}/images', json={'image': '../x'}, headers=W).status_code, 400)
        inv = {s['id']: s for s in self.c.get('/api/inventory').json()['spools']}
        self.assertEqual((inv[sid]['photo'], inv[sid]['photo_kind']), (f'/api/uploads/{b}', 'spool'))
        other = res['spool_ids'][1]
        self.assertEqual((inv[other]['photo'], inv[other]['photo_kind']), (f'/api/uploads/{a}', 'product'))
        self.assertEqual(self.c.delete(f'/api/inventory/images/{b}', headers=W).status_code, 204)
        inv = {s['id']: s for s in self.c.get('/api/inventory').json()['spools']}
        self.assertEqual(inv[sid]['photo_kind'], 'product')

    def test_image_changes_stay_saved_when_the_audit_write_fails(self):
        res = self.register()
        sid, fid = res['spool_ids'][0], res['filament_id']
        a, b = self.upload((10, 200, 10)), self.upload((10, 10, 200))

        def broken(*args, **kw):
            raise RuntimeError('audit store unavailable')
        with patch.object(app.state.store, 'audit', broken), self.assertLogs('printport', 'ERROR') as logs:
            self.assertEqual(self.c.post(f'/api/inventory/product/{fid}/images', json={'image': a}, headers=W).status_code, 201)
            self.assertEqual(self.c.post(f'/api/inventory/spool/{sid}/images', json={'image': b}, headers=W).status_code, 201)
            inv = {s['id']: s for s in self.c.get('/api/inventory').json()['spools']}
            self.assertEqual(inv[sid]['photo'], f'/api/uploads/{b}')              # both attachments were saved
            self.assertEqual(inv[res['spool_ids'][1]]['photo'], f'/api/uploads/{a}')
            self.assertEqual(self.c.delete(f'/api/inventory/images/{b}', headers=W).status_code, 204)
            inv = {s['id']: s for s in self.c.get('/api/inventory').json()['spools']}
            self.assertEqual(inv[sid]['photo_kind'], 'product')                    # and the detach too
        text = '\n'.join(logs.output)
        self.assertIn(f'"action": "product.image.attach", "actor": ', text)
        self.assertIn(f'"detail": {{"image": "{a[:16]}", "kind": "product"}}', text)
        self.assertIn(f'"target": {fid}', text)
        self.assertIn(f'"detail": {{"image": "{b[:16]}"}}', text)
        self.assertIn('"action": "spool.image.attach"', text)
        self.assertIn(f'"action": "image.detach", "actor": ', text)
        self.assertIn(f'"target": "{b[:16]}"', text)

    def test_catalog_specs(self):
        hit = [{'provenance': 'Open Filament Database', 'manufacturer': 'ELEGOO', 'name': 'Galaxy PLA',
                'specs': {'nozzle_temp_min': 190}}]
        with patch.object(app.state.ofd, 'search', return_value=hit) as search, \
                patch.object(app.state.catalog, 'search', return_value=[]):
            r = self.c.post('/api/catalog/specs', json={'manufacturer': 'Elegoo', 'name': 'Galaxy', 'material': 'PLA'}, headers=W)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()['candidates'], hit)
        search.assert_called_once()
        self.assertEqual(self.c.post('/api/catalog/specs', json={'name': 'x'}, headers=W).status_code, 400)


class OfdSearchTests(unittest.TestCase):
    def test_search_ranks_brand_material_name_colour(self):
        import sqlite3
        from services.filament_lab.catalog import OpenFilamentDatabase
        db = sqlite3.connect(':memory:')
        db.executescript('''
          CREATE TABLE brand (id TEXT, name TEXT);
          CREATE TABLE filament (id TEXT, brand_id TEXT, name TEXT, material TEXT, density REAL, slicer_settings TEXT,
            discontinued INT, min_print_temperature INT, max_print_temperature INT, min_bed_temperature INT,
            max_bed_temperature INT, chamber_temperature INT, min_print_speed REAL, max_print_speed REAL,
            max_volumetric_speed REAL, min_fan_speed INT, max_fan_speed INT, dry_temperature INT, dry_time REAL,
            enclosure TEXT, min_nozzle_diameter REAL, data_sheet_url TEXT, safety_sheet_url TEXT);
          CREATE TABLE variant (id TEXT, filament_id TEXT, name TEXT, color_hex TEXT, discontinued INT);
          CREATE TABLE size (variant_id TEXT, filament_weight INT, diameter REAL, empty_spool_weight INT, gtin TEXT,
            article_number TEXT, discontinued INT);
          INSERT INTO brand VALUES ('b1','ELEGOO'),('b2','Other');
          INSERT INTO filament (id,brand_id,name,material,density,min_print_temperature,max_print_temperature,discontinued)
            VALUES ('f1','b1','Galaxy PLA','PLA',1.24,190,230,0),('f2','b1','PETG','PETG',1.27,230,250,0),
                   ('f3','b2','Galaxy PLA','PLA',1.24,200,220,0);
          INSERT INTO variant VALUES ('v1','f1','Purple','#34276E',0),('v2','f1','Black','#000000',0),('v3','f2','Purple','#34276E',0);
          INSERT INTO size VALUES ('v1',1000,1.75,174,NULL,'50.203.0230',0),('v1',1000,2.85,174,NULL,NULL,0);
        ''')
        ofd = OpenFilamentDatabase(clock=lambda: 0)
        ofd.db, ofd.expires = db, 10
        out = ofd.search('Elegoo', 'PLA Galaxy', 'PLA', '#34276e', 'Purple')
        self.assertEqual((out[0]['name'], out[0]['color_name'], out[0]['diameter'], out[0]['spool_weight']),
                         ('Galaxy PLA', 'Purple', 1.75, 174))
        self.assertEqual(out[0]['specs'], {'nozzle_temp_min': 190, 'nozzle_temp_max': 230})
        self.assertNotIn('Other', {o['manufacturer'] for o in out})
        self.assertEqual(ofd.search(None, 'x', 'PLA'), [])


if __name__ == '__main__':
    unittest.main()
