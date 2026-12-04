"""Profiles: versioning, calibration records, slicer import/export against synthetic presets in the slicers' formats."""
import json
import uuid
import unittest
from pathlib import Path

from services.printport import slicer
from tests.test_products import ProductEnv as _Base, W

FIX = Path(__file__).parent / 'fixtures' / 'presets'


class SlicerFormatTests(unittest.TestCase):
    def test_parse_orcaslicer_system_preset(self):
        p = slicer.parse((FIX / 'orcaslicer-example-pla-k2.json').read_text())
        self.assertEqual((p['format'], p['name'], p['inherits']), ('orcaslicer', 'Sample Matte PLA @Test K2', 'fdm_filament_pla'))
        s = p['settings']
        self.assertEqual((s['bed_temp'], s['flow_ratio'], s['max_volumetric_speed'], s['retraction_length']), (58, 0.97, 14, 0.6))
        self.assertEqual(s['nozzle_temp_high'], 228)
        self.assertNotIn('pressure_advance', s, 'enable_pressure_advance is 0 in the preset')
        self.assertNotIn('retraction_speed', s, '"nil" means inherited')
        self.assertEqual(p['compatible_printers'], ['Test K2 0.4 nozzle'])

    def test_parse_crealityprint_scalar_preset(self):
        p = slicer.parse((FIX / 'crealityprint-example-pla-k2-0.4.json').read_text())
        self.assertEqual(p['format'], 'crealityprint')
        self.assertEqual((p['settings']['nozzle_temp'], p['settings']['nozzle_temp_low'], p['vendor'], p['material']),
                         (212, 198, 'Sample Filament Works', 'PLA'))
        self.assertEqual(p['settings']['pressure_advance'], 0.028)        # enabled in this preset

    def test_rejects_non_filament(self):
        for bad in ('[1]', '{"type": "machine", "name": "x"}', 'not json', '{"type": "filament"}'):
            with self.assertRaises(slicer.PresetError):
                slicer.parse(bad)
        with self.assertRaises(slicer.PresetError):
            slicer.parse('{"name": "' + 'x' * (slicer.MAX_FILE + 1) + '"}')

    def test_export_round_trip_both_formats(self):
        profile = {'id': 'p1', 'name': 'ELEGOO PLA @K2 / test', 'version': 3, 'state': 'calibrated',
                   'settings': {'nozzle_temp': 215, 'bed_temp': 55, 'flow_ratio': 0.97, 'pressure_advance': 0.035}}
        product = {'vendor': 'ELEGOO', 'material': 'PLA', 'color_hex': '34276e'}
        orca = slicer.export(profile, product, 'orcaslicer', slicer.default_base('orcaslicer', 'PLA', 'K2'))
        self.assertEqual(orca['inherits'], 'Generic PLA @System')
        self.assertEqual((orca['from'], orca['nozzle_temperature'], orca['enable_pressure_advance']), ('User', ['215'], ['1']))
        self.assertEqual(orca['hot_plate_temp'], orca['textured_plate_temp'])
        self.assertNotIn('/', orca['name'])
        cp = slicer.export(profile, product, 'crealityprint', slicer.default_base('crealityprint', 'PLA', 'Creality K2 Combo'))
        self.assertEqual(cp['inherits'], 'Generic PLA @Creality K2 0.4 nozzle')
        self.assertEqual((cp['nozzle_temperature'], cp['filament_type'], cp['filament_vendor']), ('215', ['PLA'], ['ELEGOO']))
        for fmt, data in (('orcaslicer', orca), ('crealityprint', cp)):
            back = slicer.parse(json.dumps(data))
            self.assertEqual(back['format'], fmt)
            self.assertEqual(back['settings'], {'nozzle_temp': 215, 'bed_temp': 55, 'flow_ratio': 0.97, 'pressure_advance': 0.035})
        self.assertIsNone(slicer.default_base('crealityprint', 'PLA', 'Creality K2', '0.6'))
        self.assertIsNone(slicer.default_base('orcaslicer', 'Unobtainium', None))


class ProfileApiTests(_Base):
    def test_profile_lifecycle(self):
        fid = self.register()['filament_id']
        r = self.c.post('/api/profiles', json={'name': 'Galaxy PLA · K2 0.4', 'filament_id': fid, 'printer_model': 'Creality K2 Combo',
                                               'nozzle': '0.4', 'settings': {'nozzle_temp': 215, 'bed_temp': 55}}, headers=W)
        self.assertEqual(r.status_code, 201, r.text)
        p = r.json()
        self.assertEqual((p['version'], p['state'], p['provenance']['nozzle_temp']['source']), (1, 'draft', 'manual'))
        self.assertEqual(self.c.post('/api/profiles', json={'name': 'x', 'settings': {'nozzle_temp': 999}}, headers=W).status_code, 400)
        self.assertEqual(self.c.post('/api/profiles', json={'name': 'x', 'settings': {'bogus': 1}}, headers=W).status_code, 400)
        url = f'/api/profiles/{p["id"]}'
        self.assertEqual(self.c.patch(url, json={'state': 'calibrated'}, headers=W).status_code, 400)  # no calibration yet
        r = self.c.patch(url, json={'expected_version': 1, 'settings': {'nozzle_temp': 210, 'bed_temp': None}}, headers=W)
        self.assertEqual(r.json()['version'], 2)
        self.assertNotIn('bed_temp', r.json()['settings'])
        self.assertEqual(self.c.patch(url, json={'expected_version': 1, 'settings': {'fan_max': 80}}, headers=W).status_code, 409)
        # a failed validation print is history, not proof of calibration
        self.assertEqual(self.c.post(url + '/calibrations', json={'kind': 'validation', 'result': {'passed': False}}, headers=W).status_code, 201)
        self.assertEqual(self.c.patch(url, json={'state': 'calibrated'}, headers=W).status_code, 400)
        # a stale apply records nothing (no orphan measurement to resubmit)
        n_before = len(self.c.get(url).json()['calibrations'])
        stale = self.c.post(url + '/calibrations', json={'kind': 'flow', 'result': {'flow_ratio': 0.95}, 'apply': True,
                                                         'expected_version': 1}, headers=W)
        self.assertEqual(stale.status_code, 409)
        self.assertEqual(len(self.c.get(url).json()['calibrations']), n_before)
        # calibration recorded and applied (explicit), state becomes calibrated, version bumps
        r = self.c.post(url + '/calibrations', json={'kind': 'flow', 'inputs': {'previous': 0.98, 'modifier': -1},
                                                     'result': {'flow_ratio': 0.97}, 'apply': True, 'expected_version': 2}, headers=W)
        self.assertEqual(r.status_code, 201, r.text)
        prof = r.json()['profile']
        self.assertEqual((prof['settings']['flow_ratio'], prof['state'], prof['version']), (0.97, 'calibrated', 3))
        self.assertEqual(prof['provenance']['flow_ratio']['source'], 'calibration')
        self.assertEqual(self.c.post(url + '/calibrations', json={'kind': 'flow', 'result': {}}, headers=W).status_code, 400)
        self.assertEqual(self.c.post(url + '/calibrations', json={'kind': 'gcode', 'result': {}}, headers=W).status_code, 400)
        self.assertEqual(self.c.post(url + '/calibrations', json={'kind': 'validation', 'result': {'passed': True}}, headers=W).status_code, 201)
        detail = self.c.get(url).json()
        self.assertEqual([v['version'] for v in detail['versions']], [2, 1])
        self.assertEqual(len(detail['calibrations']), 3)
        # revert to v1 restores bed_temp and nozzle 215 as a new version, with v1's (uncalibrated) state
        r = self.c.post(url + '/revert/1', json={}, headers=W)
        self.assertEqual((r.json()['version'], r.json()['settings'].get('nozzle_temp'), r.json()['settings'].get('bed_temp')), (4, 215, 55))
        self.assertEqual(r.json()['state'], 'draft')
        # library summary
        lib = {x['id']: x for x in self.c.get('/api/profiles/library').json()['products']}
        self.assertEqual((lib[fid]['profiles'], lib[fid]['spools']), (1, 2))
        self.c.put(f'/api/profiles/library/{fid}/favorite', json={'favorite': True}, headers=W)
        self.assertTrue({x['id']: x for x in self.c.get('/api/profiles/library').json()['products']}[fid]['favorite'])
        # export
        r = self.c.get(url + '/export?format=crealityprint')
        self.assertEqual(r.status_code, 200)
        self.assertIn('attachment', r.headers['content-disposition'])
        self.assertEqual(r.json()['inherits'], 'Generic PLA @Creality K2 0.4 nozzle')
        self.assertEqual(self.c.get(url + '/export?format=prusa').status_code, 400)
        # duplicate and delete
        dup = self.c.post(url + '/duplicate', json={}, headers=W).json()
        self.assertEqual((dup['state'], dup['version']), ('draft', 1))
        self.assertEqual(self.c.delete(f'/api/profiles/{dup["id"]}', headers=W).status_code, 204)
        self.assertEqual(self.c.get(f'/api/profiles/{dup["id"]}').status_code, 404)
        # product page lists the profile
        self.assertEqual([x['id'] for x in self.c.get(f'/api/inventory/product/{fid}').json()['profiles']], [p['id']])

    def test_import_preview(self):
        content = (FIX / 'orcaslicer-example-pla-k2.json').read_text()
        r = self.c.post('/api/profiles/import/preview', json={'content': content}, headers=W)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()['settings']['flow_ratio'], 0.97)
        self.assertEqual(self.c.post('/api/profiles/import/preview', json={'content': '{}'}, headers=W).status_code, 400)
        self.assertEqual(self.c.post('/api/profiles/import/preview', json={'content': content}).status_code, 403)


if __name__ == '__main__':
    unittest.main()
