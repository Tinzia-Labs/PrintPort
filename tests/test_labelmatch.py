"""Regression (synthetic label): Creality CR-PETG Technology Blue. The label is the primary record, the exact catalog product
is found and separated from generic colours, the printed code is not treated as a barcode, and a confirmed
product is matched from Printport's own catalog on the next import."""
import json
import uuid
from pathlib import Path
from unittest.mock import patch

from services.printport import labelmatch
from services.printport.app import app
from tests.test_products import ProductEnv, W

FIX = Path(__file__).with_name('fixtures') / 'synthetic'   # drawn label, see make_fixtures.py
PROPOSAL = json.loads((FIX / 'spool-label-identification.json').read_text())
SPECS = {'nozzle_temp_min': 230, 'nozzle_temp_max': 250, 'bed_temp_min': 70, 'bed_temp_max': 80}


def ofd(name, color, hexv, line='CR-PETG'):
    return {'manufacturer': 'Creality', 'name': line, 'material': 'PETG', 'color_name': color, 'color': hexv,
            'weight': 1000, 'diameter': 1.75, 'spool_weight': None, 'density': 1.27, 'gtin': None,
            'article_number': None, 'specs': dict(SPECS), 'source_url': 'https://openfilamentdatabase.org',
            'filament_id': name, 'variant_id': color}


# What the Open Filament Database and SpoolmanDB return for this label (checked 2026-12-03)
OFD_ROWS = [ofd('a', 'Blue', '0000FF'), ofd('b', 'Technology Blue', '09A4E5'), ofd('c', 'Transparent Blue', '06038D'),
            ofd('d', 'Digital Blue', '0099E6', line='PETG'), ofd('e', 'Black', '000000')]
SPOOLMANDB_ROWS = [{'manufacturer': 'Creality', 'name': f'CR {c}', 'material': 'PETG', 'color': h, 'diameter': 1.75,
                    'density': 1.27, 'extruder_temp': 240, 'bed_temp': 70, 'source_id': c}
                   for c, h in (('Black', '000000'), ('Blue', '0000FF'), ('Grey', 'AAA9A8'), ('Red', 'DE3530'),
                                ('Transparent', '00FFFFFF'), ('White', 'FFFFFF'))]


class LabelTests(ProductEnv):
    def setUp(self):
        super().setUp()
        self.calls = []

        async def run(store, task, fn, actor, provider_id=None):
            self.calls.append(task)
            if task == 'photo' and not any(c == 'photo' for c in self.calls[:-1]) or self.color is None:
                return dict(PROPOSAL), {'provider': 'ChatGPT plan', 'model': 'gpt-6-luna', 'provider_id': 'p1'}
            return self.color, {'provider': 'ChatGPT plan', 'model': 'gpt-6-luna', 'provider_id': 'p1'}
        self.color = None
        self.patches = [patch('services.printport.api_ai.ai_router.run', run),
                        patch.object(app.state.ofd, 'search', lambda *a, **k: [dict(r) for r in OFD_ROWS]),
                        patch.object(app.state.ofd, 'barcode', lambda code: []),
                        patch.object(app.state.catalog, 'search', lambda q: [dict(r) for r in SPOOLMANDB_ROWS])]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        super().tearDown()

    def upload(self, name):
        r = self.c.post('/api/uploads', content=(FIX / name).read_bytes(), headers={**W, 'Content-Type': 'image/heic'
                        if name.endswith('.heic') else 'image/jpeg'})
        self.assertEqual(r.status_code, 201, r.text)
        return r.json()['id']

    def identify(self, image, refresh=False):
        r = self.c.post('/api/ai/identify/photo', json={'images': [image], 'refresh': refresh}, headers=W)
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def test_label_is_kept_and_exact_product_separated(self):
        for name in ('spool-label.heic', 'spool-label.jpg'):
            d = self.identify(self.upload(name), refresh=True)
            p, m = d['proposal'], d['matches']
            self.assertEqual((p['color_name'], p['nozzle_temp_min'], p['nozzle_temp_max']), ('Technology Blue', 230, 250))
            label = m['label']
            self.assertEqual(label['printed_code'], '9Z000000001')
            self.assertIsNone(label['gtin'])                                      # not a valid GTIN: not a barcode
            self.assertIn('not verified', label['printed_code_note'])
            self.assertEqual([(c['product_line'], c['color_name']) for c in m['exact']], [('CR-PETG', 'Technology Blue')])
            self.assertTrue(all(m['exact'][0]['match'][k] for k in ('manufacturer', 'product_line', 'material', 'color_name', 'size')))
            similar = [(c['source'], c['product_line'], c['color_name']) for c in m['similar']]
            self.assertIn(('open-filament-database', 'CR-PETG', 'Blue'), similar)
            self.assertEqual(sum(1 for c in m['similar'] if c['product_line'] == 'CR-PETG'), 1)        # one row per line
            self.assertIn('Transparent Blue', next(c for c in m['similar'] if c['product_line'] == 'CR-PETG')['other_colors'])
            self.assertEqual(sum(1 for c in m['similar'] if c['source'] == 'spoolmandb'), 1)
            self.assertTrue(all(c['source'] != 'spoolmandb' or not c['match']['exact'] for c in m['similar']))
            blue = next(c for c in m['similar'] if c['color_name'] == 'Blue')
            self.assertIn('colour Blue (label: Technology Blue)', blue['match']['differences'])
            self.assertEqual(m['similar'][0]['product_line'], 'CR-PETG')          # same line ranks above other lines

    def test_confirmed_product_is_found_in_printport_next_time(self):
        image = self.upload('spool-label.jpg')
        body = {'request_id': str(uuid.uuid4()), 'quantity': 1,
                'filament': {'vendor': 'Creality', 'name': 'CR-PETG - Technology Blue', 'material': 'PETG',
                             'color_hex': '09A4E5', 'weight': 1000, 'diameter': 1.75},
                'spool': {'initial_weight': 1000, 'lot_nr': '9Z000000001'},
                'spec': {'values': {'nozzle_temp_min': 230, 'nozzle_temp_max': 250, 'color_name': 'Technology Blue'},
                         'sources': {k: {'source': 'label-photo', 'model': 'gpt-6-luna'} for k in
                                     ('nozzle_temp_min', 'nozzle_temp_max', 'color_name')},
                         'column_sources': {'color_hex': {'source': 'open-filament-database', 'url': 'https://openfilamentdatabase.org'},
                                            'weight': {'source': 'label-photo'}, 'diameter': {'source': 'label-photo'}}},
                'images': [{'id': image, 'kind': 'label_photo'}]}
        r = self.c.post('/api/inventory/register', json=body, headers=W)
        self.assertEqual(r.status_code, 201, r.text)
        fid = r.json()['filament_id']
        prov = self.c.get(f'/api/inventory/product/{fid}').json()['spec']['provenance']
        self.assertEqual((prov['color_hex']['source'], prov['nozzle_temp_min']['source'], prov['weight']['source']),
                         ('open-filament-database', 'label-photo', 'label-photo'))
        m = self.identify(image, refresh=True)['matches']
        self.assertEqual((m['exact'][0]['source'], m['exact'][0]['ref']['filament_id']), ('printport', fid))
        self.assertEqual(m['exact'][1]['source'], 'open-filament-database')

    def test_color_estimate_is_marked_and_cached(self):
        image = self.upload('spool-label.jpg')
        self.calls.append('photo')
        self.color = {'filament_visible': True, 'color_hex': '#5B9BD5', 'confidence': 'medium'}
        r = self.c.post('/api/ai/identify/color', json={'images': [image]}, headers=W).json()
        self.assertEqual((r['color_hex'], r['source'], r['label']), ('#5b9bd5', 'photo-estimate', 'Estimated from photo'))
        n = len(self.calls)
        self.assertTrue(self.c.post('/api/ai/identify/color', json={'images': [image]}, headers=W).json()['cached'])
        self.assertEqual(len(self.calls), n)


class GtinTests(ProductEnv):
    def test_gtin_check_digit(self):
        self.assertTrue(labelmatch.valid_gtin('4006381333931'))
        self.assertFalse(labelmatch.valid_gtin('4006381333932'))
        self.assertFalse(labelmatch.valid_gtin('9Z000000001'))
        self.assertFalse(labelmatch.valid_gtin('12345'))
