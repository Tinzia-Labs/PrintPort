"""AI profile builder: official baselines, validation, provenance, review/save, calibration assistant."""
import asyncio
import json
import unittest
from unittest.mock import patch

from services.printport import ai, profilegen as pg, slicer
from tests.test_products import ProductEnv as _Base, W


class OfficialPresetTests(unittest.TestCase):
    def test_k2_machine_limits_from_pinned_presets(self):
        for fmt in ('crealityprint', 'orcaslicer'):
            name, entry = pg.machine_preset(fmt, 'Creality K2', '0.4')
            self.assertEqual(name, 'Creality K2 0.4 nozzle')
            self.assertIn(pg.official()['sources'][fmt]['commit'], entry['url'])
            vals, _ = pg.official_values('machine', fmt, name)
            lim = pg.limits_for(vals)
            self.assertEqual((lim['max_speed_x'], lim['max_accel_extruding'], lim['nozzle_diameter']), (800, 20000, 0.4))
            self.assertEqual((lim['min_layer_height'], lim['max_layer_height']), (0.08, 0.32))
        self.assertIsNone(pg.machine_preset('orcaslicer', 'Creality K2', '1.0'))
        self.assertIsNone(pg.machine_preset('orcaslicer', None, '0.4'))

    def test_default_process_follows_objective(self):
        bal = pg.default_process('crealityprint', 'Creality K2', '0.4', 'balanced')
        self.assertEqual(bal, '0.20mm Standard @Creality K2 0.4 nozzle')
        detail = pg.default_process('orcaslicer', 'Creality K2', '0.4', 'detail')
        self.assertIn('Detail', detail)
        vals, url = pg.official_values('process', 'orcaslicer', bal)
        self.assertEqual((vals['layer_height'], vals['wall_loops'], vals['enable_support']), (0.2, 2, False))
        self.assertTrue(url.startswith('https://github.com/SoftFever/OrcaSlicer/blob/'))

    def test_printer_model_detection(self):
        self.assertEqual(pg.printer_model({'name': 'Creality K2 Combo', 'adapter': 'creality-k2'}), 'Creality K2')
        self.assertEqual(pg.printer_model({'name': 'Workshop K2 Plus', 'adapter': 'creality-k2'}), 'Creality K2 Plus')
        self.assertIsNone(pg.printer_model({'name': 'Voron', 'adapter': 'moonraker'}))


class ValidationTests(unittest.TestCase):
    LIM = {'max_speed_x': 800, 'max_speed_y': 800, 'max_accel_extruding': 20000, 'min_layer_height': 0.08,
           'max_layer_height': 0.32, 'nozzle_diameter': 0.4, 'nozzle_type': 'hardened_steel', 'printable_height': 260,
           'max_accel_travel': 20000}

    def ctx(self, **kw):
        return {'limits': self.LIM, 'nozzle_mm': 0.4, 'spec': {}, **kw}

    def test_process_limits(self):
        c = self.ctx()
        self.assertEqual(pg.check('process', 'outer_wall_speed', 900, c, {})[0], 'rejected')
        self.assertEqual(pg.check('process', 'default_acceleration', 25000, c, {})[0], 'rejected')
        self.assertEqual(pg.check('process', 'layer_height', 0.36, c, {})[0], 'rejected')
        self.assertEqual(pg.check('process', 'layer_height', 0.28, c, {})[0], 'ok')
        self.assertEqual(pg.check('process', 'line_width', 0.3, c, {})[0], 'warning')
        self.assertEqual(pg.check('process', 'line_width', 0.15, c, {})[0], 'rejected')
        self.assertEqual(pg.check('process', 'sparse_infill_pattern', 'crosshatch-x', c, {})[0], 'rejected')
        self.assertEqual(pg.check('process', 'wall_loops', 2.5, c, {})[0], 'rejected')

    def test_volumetric_cap_is_calculated(self):
        status, msgs, calc = pg.check('process', 'outer_wall_speed', 200, self.ctx(max_volumetric_speed=12),
                                      {'layer_height': 0.2, 'line_width': 0.42})
        self.assertEqual((status, calc), ('warning', 142))
        self.assertIn('12 mm³/s', msgs[0])

    def test_machine_capabilities_never_raised(self):
        c = self.ctx()
        self.assertEqual(pg.check('machine', 'max_speed_x', 1000, c, {})[0], 'rejected')
        self.assertEqual(pg.check('machine', 'max_speed_x', 600, c, {})[0], 'warning')
        self.assertEqual(pg.check('machine', 'nozzle_diameter', 0.6, c, {})[0], 'rejected')
        self.assertEqual(pg.check('machine', 'retraction_length', 1.2, c, {})[0], 'ok')

    def test_filament_manufacturer_range(self):
        c = self.ctx(spec={'nozzle_temp_min': 190, 'nozzle_temp_max': 230}, material='PLA')
        self.assertEqual(pg.check('filament', 'nozzle_temp', 240, c, {})[0], 'rejected')
        self.assertEqual(pg.check('filament', 'nozzle_temp', 215, c, {})[0], 'ok')
        no_spec = self.ctx(material='PLA')
        self.assertEqual(pg.check('filament', 'nozzle_temp', 260, no_spec, {})[0], 'warning')
        self.assertEqual(pg.check('filament', 'chamber_temp', 45, self.ctx(chamber_control=False), {})[0], 'warning')


class ProposalTests(unittest.TestCase):
    def base(self):
        return pg.build_base('filament', official_vals={}, official_url=None, official_name=None,
                             printport={'id': 'p1', 'name': 'Mine', 'state': 'calibrated',
                                        'settings': {'flow_ratio': 0.97, 'nozzle_temp': 215, 'fan_max': 100},
                                        'provenance': {'flow_ratio': {'source': 'calibration', 'kind': 'flow'}}},
                             spec_values={'nozzle_temp_low': (190, 'verified', 'x', 'https://maker.example/tds', 'product-page')})

    def test_propose_conflict_reject_change(self):
        ai_raw = {'summary': 's', 'notes': [], 'changes': [
            {'key': 'flow_ratio', 'value': 0.92, 'reason': 'r', 'confidence': 'medium'},
            {'key': 'nozzle_temp', 'value': 260, 'reason': 'hotter', 'confidence': 'low'},
            {'key': 'fan_max', 'value': 80, 'reason': 'less cooling', 'confidence': 'high'},
            {'key': 'gcode', 'value': 'M104', 'reason': 'x', 'confidence': 'high'}]}
        ctx = {'spec': {'nozzle_temp_min': 190, 'nozzle_temp_max': 230}, 'material': 'PLA', 'limits': {}}
        out = pg.propose('filament', self.base(), ai_raw, ctx, 'fake')
        rows = {r['key']: r for r in out['fields']}
        self.assertEqual((rows['flow_ratio']['status'], rows['flow_ratio']['value'], rows['flow_ratio']['accept']),
                         ('conflict', 0.97, False))
        self.assertEqual((rows['nozzle_temp']['status'], rows['nozzle_temp']['value'], rows['nozzle_temp']['suggested']),
                         ('rejected', 215, 260))
        self.assertEqual((rows['fan_max']['status'], rows['fan_max']['source'], rows['fan_max']['accept']), ('changed', 'ai', True))
        self.assertEqual(rows['nozzle_temp_low']['source'], 'verified')
        self.assertTrue(any('gcode' in i for i in out['ignored']))
        # finalize: default keeps calibrated, accepts the AI change; an edit is "manual"; invalid edit refused
        proposal = {'fields': out['fields'], 'context': ctx}
        settings, prov, changed = pg.finalize('filament', proposal, {'nozzle_temp': {'value': 220}})
        self.assertEqual((settings['flow_ratio'], settings['fan_max'], settings['nozzle_temp']), (0.97, 80, 220))
        self.assertEqual((prov['flow_ratio']['source'], prov['fan_max']['source'], prov['nozzle_temp']['source']),
                         ('calibration', 'ai', 'manual'))
        self.assertEqual(sorted(changed), ['fan_max', 'nozzle_temp'])
        with self.assertRaises(ValueError):
            pg.finalize('filament', proposal, {'nozzle_temp': {'value': 245}})
        s2, _, _ = pg.finalize('filament', proposal, {'flow_ratio': {'accept': True}, 'fan_max': {'accept': False}})
        self.assertEqual((s2['flow_ratio'], s2['fan_max']), (0.97, 100), 'a calibrated value needs override_calibrated')
        s3, p3, _ = pg.finalize('filament', proposal, {'flow_ratio': {'accept': True, 'override_calibrated': True}})
        self.assertEqual((s3['flow_ratio'], p3['flow_ratio']['source']), (0.92, 'ai'))
        # "Use calculated" wins over the default-accepted AI value, exactly as the review screen shows it
        calc = {'fields': [{**r, 'calculated': {'value': 90, 'reason': 'calc'}} if r['key'] == 'fan_max' else r
                           for r in out['fields']], 'context': ctx}
        s4, p4, _ = pg.finalize('filament', calc, {'fan_max': {'use_calculated': True}})
        self.assertEqual((s4['fan_max'], p4['fan_max']['source']), (90, 'calculated'))


class ExportTests(unittest.TestCase):
    def test_machine_and_process_shapes(self):
        m = {'id': 'm', 'name': 'K2 tuned', 'version': 2, 'state': 'suggested',
             'settings': {'max_speed_x': 600, 'retraction_length': 0.9, 'nozzle_diameter': 0.4, 'nozzle_type': 'hardened_steel'}}
        orca = pg.export_preset('machine', m, 'orcaslicer', 'Creality K2 0.4 nozzle')
        self.assertEqual((orca['type'], orca['from'], orca['inherits']), ('machine', 'User', 'Creality K2 0.4 nozzle'))
        self.assertEqual((orca['machine_max_speed_x'], orca['retraction_length'], orca['nozzle_diameter']), (['600', '600'], ['0.9'], ['0.4']))
        cp = pg.export_preset('machine', m, 'crealityprint', 'Creality K2 0.4 nozzle')
        self.assertEqual((cp['machine_max_speed_x'], cp['retraction_length'], cp['nozzle_diameter']), ('600', '0.9', ['0.4']))
        p = {'id': 'p', 'name': 'Strong', 'settings': {'sparse_infill_density': 40, 'wall_loops': 4, 'enable_support': True,
                                                        'sparse_infill_pattern': 'gyroid', 'layer_height': 0.2}}
        out = pg.export_preset('process', p, 'orcaslicer', '0.20mm Standard @Creality K2 0.4 nozzle')
        self.assertEqual((out['sparse_infill_density'], out['wall_loops'], out['enable_support'], out['sparse_infill_pattern']),
                         ('40%', '4', '1', 'gyroid'))
        self.assertEqual(out['print_settings_id'], 'Strong')
        with self.assertRaises(slicer.PresetError):
            pg.export_preset('filament', p, 'orcaslicer', None)
        prof = {'name': 'x', 'settings': {'layer_height': 0.12}, 'provenance': {'_generation': {'printer_model': 'Creality K2', 'nozzle': '0.4'}}}
        self.assertIn('0.12mm', pg.export_base('process', 'crealityprint', prof))


class DiagnosisTests(unittest.TestCase):
    def test_never_definitive(self):
        profile = {'kind': 'filament', 'name': 'x', 'settings': {'retraction_length': 0.8, 'flow_ratio': 0.97},
                   'provenance': {'flow_ratio': {'source': 'calibration'}}}
        raw = {'summary': 's', 'observations': ['strings'], 'tests': [], 'caveats': [],
               'causes': [{'issue': 'stringing', 'cause': 'retraction too short', 'likelihood': 'high', 'evidence': 'photo'}],
               'adjustments': [{'key': 'retraction_length', 'value': 1.0, 'reason': 'r', 'confidence': 'high'},
                               {'key': 'flow_ratio', 'value': 0.95, 'reason': 'r', 'confidence': 'low'},
                               {'key': 'nozzle_temp', 'value': 900, 'reason': 'r', 'confidence': 'low'}]}
        d = pg.diagnosis(profile, raw, {'limits': {}, 'spec': {}}, 'fake')
        self.assertEqual(d['causes'][0]['likelihood'], 'medium')
        adj = {a['key']: a for a in d['adjustments']}
        self.assertEqual((adj['retraction_length']['status'], adj['retraction_length']['confidence']), ('ok', 'medium'))
        self.assertTrue(adj['flow_ratio'].get('calibrated'))
        self.assertEqual(adj['nozzle_temp']['status'], 'rejected')
        self.assertTrue(any('never definitive' in c for c in d['caveats']))


def fake_run(answers, calls):
    async def run(store, task, fn, actor, provider_id=None):
        calls.append(task)
        if isinstance(answers.get(task), Exception):
            raise answers[task]
        return answers[task], {'provider': 'Fake', 'model': f'fake-{task}', 'provider_id': 'p1'}
    return run


class ProfileBuilderApiTests(_Base):
    def setUp(self):
        super().setUp()
        self.calls, self.answers = [], {}
        self.p = patch('services.printport.api_profilegen.ai_router.run', fake_run(self.answers, self.calls))
        self.p.start()
        from services.printport_inventory.schema import pp_printer
        from services.printport.app import app

        async def add():
            async with app.state.native.engine.begin() as c:
                await c.execute(pp_printer.insert().values(id='k2test0000000001', name='Creality K2 Combo', adapter='creality-k2',
                                                           address='http://10.0.0.9:7125', capabilities={}, config={}, enabled=False))
        asyncio.run(add())
        self.printer = 'k2test0000000001'
        res = self.register(spec={'values': {'nozzle_temp_min': 190, 'nozzle_temp_max': 230},
                                  'source': {'source': 'label-photo', 'confidence': 'high'}})
        self.fid = res['filament_id']

    def tearDown(self):
        self.p.stop()
        super().tearDown()

    def test_base_and_cache_belong_to_the_request(self):
        self.answers['profile'] = {'summary': '', 'notes': [], 'changes': []}
        base = self.c.post('/api/profiles', json={'name': 'Purple base', 'filament_id': self.fid, 'nozzle': '0.4',
                                                  'settings': {'nozzle_temp': 215}}, headers=W).json()
        other = self.register(filament={'vendor': 'Example', 'name': 'Matte PETG - Grey', 'material': 'PETG', 'weight': 1000})
        r = self.c.post('/api/profiles/ai/generate', headers=W, json={
            'kind': 'filament', 'printer_id': self.printer, 'filament_id': other['filament_id'], 'base': {'profile_id': base['id']}})
        self.assertEqual(r.status_code, 400, r.text)
        spools = self.c.get('/api/inventory').json()['spools']
        same = [s['id'] for s in spools if s['filament']['id'] == self.fid][:2]
        props = [self.c.post('/api/profiles/ai/generate', headers=W, json={'kind': 'filament', 'printer_id': self.printer,
                                                                            'spool_id': sid}).json() for sid in same]
        self.assertEqual([p['request']['spool_id'] for p in props], same)
        self.assertNotEqual(props[0]['id'], props[1]['id'])

    def test_options(self):
        o = self.c.get('/api/profiles/ai/options').json()
        pr = next(p for p in o['printers'] if p['id'] == self.printer)
        self.assertEqual(pr['model'], 'Creality K2')
        self.assertIn('0.4', pr['nozzles'])
        self.assertIn('0.20mm Standard @Creality K2 0.4 nozzle', o['official']['crealityprint']['process'])
        self.assertEqual({x['id'] for x in o['objectives']}, set(pg.OBJECTIVES))

    def test_process_generate_review_save_export(self):
        self.answers['profile'] = {'summary': 'Stronger walls', 'notes': ['Print a test part'], 'changes': [
            {'key': 'wall_loops', 'value': 4, 'reason': 'More perimeters carry load', 'confidence': 'high'},
            {'key': 'outer_wall_speed', 'value': 1200, 'reason': 'faster', 'confidence': 'low'},
            {'key': 'start_gcode', 'value': 'G28', 'reason': 'x', 'confidence': 'low'}]}
        r = self.c.post('/api/profiles/ai/generate', json={'kind': 'process', 'slicer': 'crealityprint', 'printer_id': self.printer,
                                                          'nozzle': '0.4', 'objective': 'strength', 'filament_id': self.fid}, headers=W)
        self.assertEqual(r.status_code, 200, r.text)
        prop = r.json()
        rows = {f['key']: f for f in prop['fields']}
        self.assertEqual((rows['wall_loops']['status'], rows['wall_loops']['base'], rows['wall_loops']['value']), ('changed', 2, 4))
        self.assertEqual(rows['outer_wall_speed']['status'], 'rejected')
        self.assertEqual(rows['layer_height']['source'], 'official')
        self.assertTrue(prop['ai']['ok'])
        self.assertTrue(any(e['source'] == 'official' and e['url'] for e in prop['evidence']))
        self.assertEqual(self.calls, ['profile'])
        # the same request is served from the cache
        again = self.c.post('/api/profiles/ai/generate', json={'kind': 'process', 'slicer': 'crealityprint', 'printer_id': self.printer,
                                                              'nozzle': '0.4', 'objective': 'strength', 'filament_id': self.fid}, headers=W).json()
        self.assertEqual((again['id'], again['ai'].get('cached'), len(self.calls)), (prop['id'], True, 1))
        s = self.c.post(f'/api/profiles/ai/{prop["id"]}/save', json={'name': 'K2 strength', 'decisions': {
            'sparse_infill_density': {'value': 35}}}, headers=W)
        self.assertEqual(s.status_code, 201, s.text)
        saved = s.json()
        self.assertEqual((saved['kind'], saved['state'], saved['settings']['wall_loops'], saved['settings']['sparse_infill_density']),
                         ('process', 'suggested', 4, 35))
        self.assertEqual((saved['provenance']['wall_loops']['source'], saved['provenance']['sparse_infill_density']['source'],
                          saved['provenance']['layer_height']['source']), ('ai', 'manual', 'official'))
        self.assertEqual(saved['provenance']['_generation']['base_official'], prop['base']['official'])
        self.assertEqual(saved['provenance']['_generation']['filament_id'], self.fid)  # material context for later diagnoses
        bad = self.c.post(f'/api/profiles/ai/{prop["id"]}/save', json={'name': 'x', 'decisions': {'outer_wall_speed': {'value': 1200}}}, headers=W)
        self.assertEqual(bad.status_code, 400)
        ex = self.c.get(f'/api/profiles/{saved["id"]}/export?format=orcaslicer')
        self.assertEqual(ex.status_code, 200)
        data = ex.json()
        self.assertEqual((data['type'], data['inherits'], data['wall_loops'], data['sparse_infill_density']),
                         ('process', prop['base']['official'], '4', '35%'))
        # PATCH validates against the process schema
        self.assertEqual(self.c.patch(f'/api/profiles/{saved["id"]}', json={'settings': {'wall_loops': 0}}, headers=W).status_code, 400)
        self.assertEqual(self.c.patch(f'/api/profiles/{saved["id"]}', json={'settings': {'nozzle_temp': 200}}, headers=W).status_code, 400)
        self.assertEqual(self.c.get('/api/profiles?kind=process').json()['profiles'][0]['id'], saved['id'])

    def test_spool_and_product_must_agree(self):
        r = self.c.post('/api/profiles/ai/generate', json={'kind': 'filament', 'printer_id': self.printer, 'spool_id': 1,
                                                          'filament_id': self.fid + 999, 'objective': 'quality'}, headers=W)
        self.assertEqual(r.status_code, 400, r.text)
        self.assertIn('different product', r.text)

    def test_calibrated_needs_evidence_for_the_current_settings(self):
        r = self.c.post('/api/profiles', json={'name': 'Ev', 'filament_id': self.fid, 'nozzle': '0.4',
                                               'settings': {'nozzle_temp': 215}}, headers=W).json()
        v = self.c.post(f'/api/profiles/{r["id"]}/calibrations', headers=W,
                        json={'kind': 'validation', 'result': {'passed': True}})
        self.assertEqual(v.status_code, 201, v.text)
        # changing a setting and marking calibrated in one request is refused: the print was for the old value
        both = self.c.patch(f'/api/profiles/{r["id"]}', json={'state': 'calibrated', 'settings': {'nozzle_temp': 225}}, headers=W)
        self.assertEqual(both.status_code, 400, both.text)
        # after a settings change, the earlier validation no longer counts
        self.assertEqual(self.c.patch(f'/api/profiles/{r["id"]}', json={'settings': {'nozzle_temp': 225}}, headers=W).status_code, 200)
        self.assertEqual(self.c.patch(f'/api/profiles/{r["id"]}', json={'state': 'calibrated'}, headers=W).status_code, 400)
        self.c.post(f'/api/profiles/{r["id"]}/calibrations', headers=W, json={'kind': 'validation', 'result': {'passed': True}})
        ok = self.c.patch(f'/api/profiles/{r["id"]}', json={'state': 'calibrated'}, headers=W)
        self.assertEqual((ok.status_code, ok.json()['state']), (200, 'calibrated'))

    def test_filament_respects_manufacturer_range_and_calibration(self):
        r = self.c.post('/api/profiles', json={'name': 'Mine', 'filament_id': self.fid, 'nozzle': '0.4',
                                               'settings': {'nozzle_temp': 215, 'flow_ratio': 0.98}}, headers=W).json()
        self.c.post(f'/api/profiles/{r["id"]}/calibrations', json={'kind': 'flow', 'result': {'flow_ratio': 0.96}, 'apply': True}, headers=W)
        self.answers['profile'] = {'summary': '', 'notes': [], 'changes': [
            {'key': 'nozzle_temp', 'value': 250, 'reason': 'hot', 'confidence': 'low'},
            {'key': 'flow_ratio', 'value': 0.9, 'reason': 'less', 'confidence': 'low'},
            {'key': 'fan_max', 'value': 80, 'reason': 'cooling', 'confidence': 'medium'}]}
        prop = self.c.post('/api/profiles/ai/generate', json={'kind': 'filament', 'printer_id': self.printer, 'spool_id': 1,
                                                             'objective': 'quality'}, headers=W).json()
        rows = {f['key']: f for f in prop['fields']}
        self.assertEqual(rows['nozzle_temp']['status'], 'rejected')
        self.assertEqual((rows['flow_ratio']['status'], rows['flow_ratio']['source'], rows['flow_ratio']['value']),
                         ('conflict', 'calibrated', 0.96))
        self.assertEqual((rows['nozzle_temp_low']['source'], rows['nozzle_temp_low']['value']), ('verified', 190))
        self.assertEqual(prop['base']['printport']['id'], r['id'])
        # a calibrated profile is never overwritten silently
        reviewed = prop['base']['printport']['version']
        self.assertEqual(self.c.post(f'/api/profiles/ai/{prop["id"]}/save', json={'profile_id': r['id']}, headers=W).status_code, 400)
        blocked = self.c.post(f'/api/profiles/ai/{prop["id"]}/save', json={'profile_id': r['id'], 'expected_version': reviewed}, headers=W)
        self.assertEqual(blocked.status_code, 409)
        self.assertEqual(self.c.get(f'/api/profiles/{r["id"]}').json()['profile']['state'], 'calibrated')
        ok = self.c.post(f'/api/profiles/ai/{prop["id"]}/save', json={'name': 'Mine (AI quality)'}, headers=W)
        self.assertEqual(ok.status_code, 201, ok.text)
        self.assertEqual((ok.json()['state'], ok.json()['settings']['flow_ratio'], ok.json()['filament_id']), ('suggested', 0.96, self.fid))
        v = self.c.post(f'/api/profiles/ai/{prop["id"]}/save', json={'profile_id': r['id'], 'confirm_calibrated': True,
                                                                     'expected_version': reviewed}, headers=W)
        self.assertEqual((v.status_code, v.json()['state'], v.json()['version']), (201, 'suggested', 3))
        # the base has moved on (v3): the proposal reviewed against v2 is not saved again, in either way
        for body in ({'profile_id': r['id'], 'confirm_calibrated': True, 'expected_version': 3}, {'name': 'Again'}):
            self.assertEqual(self.c.post(f'/api/profiles/ai/{prop["id"]}/save', json=body, headers=W).status_code, 409, body)

    def test_ai_unavailable_still_returns_evidence(self):
        self.answers['profile'] = ai.AIError(409, 'No AI provider is available for this.', action='blocked')
        r = self.c.post('/api/profiles/ai/generate', json={'kind': 'machine', 'printer_id': self.printer, 'nozzle': '0.4',
                                                          'nozzle_type': 'hardened_steel'}, headers=W)
        self.assertEqual(r.status_code, 200, r.text)
        p = r.json()
        self.assertFalse(p['ai']['ok'])
        self.assertIn('No AI provider', p['ai']['error'])
        rows = {f['key']: f for f in p['fields']}
        self.assertEqual((rows['max_speed_x']['value'], rows['max_speed_x']['source']), (800, 'official'))
        self.assertEqual(self.c.post('/api/profiles/ai/generate', json={'kind': 'machine', 'nozzle': '0.4'}, headers=W).status_code, 400)
        self.assertEqual(self.c.post('/api/profiles/ai/generate', json={'kind': 'process', 'printer_id': self.printer,
                                                                        'objective': 'custom'}, headers=W).status_code, 400)

    def _diagnosis_context(self, pid):
        from services.printport import api_profilegen
        seen, original = [], api_profilegen.profilegen.diag_prompt

        def capture(p, ctx, *rest):
            seen.append(ctx)
            return original(p, ctx, *rest)
        self.answers['diagnose'] = {'summary': 'x', 'observations': [], 'caveats': [], 'causes': [], 'adjustments': [], 'tests': []}
        self.answers['profile'] = self.answers['diagnose']
        with patch.object(api_profilegen.profilegen, 'diag_prompt', capture):
            r = self.c.post(f'/api/profiles/{pid}/ai/diagnose', json={'images': [], 'issues': ['stringing'],
                                                                      'problem': 'Strings between parts'}, headers=W)
        self.assertEqual(r.status_code, 201, r.text)
        return seen[0]

    def test_a_model_edit_ends_the_printer_link_and_its_context(self):
        prof = self.c.post('/api/profiles', json={'name': 'Linked', 'filament_id': self.fid, 'printer_id': self.printer,
                                                  'printer_model': 'K2', 'nozzle': '0.4', 'settings': {}}, headers=W).json()
        self.assertIn('K2', self._diagnosis_context(prof['id'])['printer_label'] or '')
        r = self.c.patch(f'/api/profiles/{prof["id"]}', json={'printer_model': 'K2 Plus'}, headers=W)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertIsNone(self.c.get(f'/api/profiles/{prof["id"]}').json()['profile']['printer_id'])
        self.assertEqual(self._diagnosis_context(prof['id'])['printer_label'], 'Creality K2 Plus')   # its own model, not the K2
        # an edit that names the same model keeps the link
        prof2 = self.c.post('/api/profiles', json={'name': 'Kept', 'filament_id': self.fid, 'printer_id': self.printer,
                                                   'printer_model': 'K2', 'nozzle': '0.4', 'settings': {}}, headers=W).json()
        self.c.patch(f'/api/profiles/{prof2["id"]}', json={'name': 'Kept 2'}, headers=W)
        self.assertEqual(self.c.get(f'/api/profiles/{prof2["id"]}').json()['profile']['printer_id'], self.printer)

    def test_a_model_edit_overrides_the_generation_record_of_a_generated_profile(self):
        from sqlalchemy import update
        from services.printport_inventory.schema import pp_profile
        from services.printport.app import app
        prof = self.c.post('/api/profiles', json={'name': 'Generated', 'filament_id': self.fid, 'printer_model': 'K2',
                                                  'nozzle': '0.4', 'settings': {}}, headers=W).json()

        async def generated():
            async with app.state.native.engine.begin() as c:
                await c.execute(update(pp_profile).where(pp_profile.c.id == prof['id']).values(
                    provenance={'_generation': {'printer_model': 'Creality K2', 'nozzle': '0.4', 'slicer': 'crealityprint'}}))
        asyncio.run(generated())
        k2 = self._diagnosis_context(prof['id'])
        self.assertEqual(k2['printer_label'], 'Creality K2')
        self.assertTrue(k2['limits'])
        self.c.patch(f'/api/profiles/{prof["id"]}', json={'printer_model': 'Ender-3 V3'}, headers=W)
        ender = self._diagnosis_context(prof['id'])
        self.assertIsNone(ender['printer_label'])          # no K2 label and no K2 machine limits
        self.assertNotEqual(ender['limits'], k2['limits'])
        self.c.patch(f'/api/profiles/{prof["id"]}', json={'printer_model': 'K2 Plus'}, headers=W)
        self.assertEqual(self._diagnosis_context(prof['id'])['printer_label'], 'Creality K2 Plus')
        self.c.patch(f'/api/profiles/{prof["id"]}', json={'printer_model': 'K2 Combo'}, headers=W)   # same family
        self.assertEqual(self._diagnosis_context(prof['id'])['printer_label'], 'Creality K2')

    def test_an_unlinked_variant_name_uses_its_recognised_family(self):
        prof = self.c.post('/api/profiles', json={'name': 'Combo', 'filament_id': self.fid, 'printer_model': 'K2 Combo',
                                                  'nozzle': '0.4', 'settings': {}}, headers=W).json()
        self.assertEqual(self._diagnosis_context(prof['id'])['printer_label'], 'Creality K2')

    def test_an_existing_profile_whose_link_names_another_model_gets_no_printer_context(self):
        prof = self.c.post('/api/profiles', json={'name': 'Conflicting', 'filament_id': self.fid, 'printer_id': self.printer,
                                                  'printer_model': 'K2 Pro', 'nozzle': '0.4', 'settings': {}}, headers=W).json()
        self.assertEqual(self.c.get(f'/api/profiles/{prof["id"]}').json()['profile']['printer_id'], self.printer)
        self.assertEqual(self._diagnosis_context(prof['id'])['printer_label'], 'Creality K2 Pro')    # not the linked K2

    def test_an_unknown_printer_family_keeps_its_link_whatever_its_name(self):
        from services.printport import profilegen
        voron = {'id': 'v', 'name': 'Voron', 'adapter': 'moonraker', 'model': None, 'manufacturer': None}
        self.assertTrue(profilegen.link_agrees(voron, 'Voron 2.4 350'))
        self.assertTrue(profilegen.link_agrees(voron, 'Something else'))
        k2 = {'id': 'k', 'name': 'Creality K2 Combo', 'adapter': 'creality-k2', 'model': None, 'manufacturer': None}
        self.assertTrue(profilegen.link_agrees(k2, 'K2'))
        self.assertTrue(profilegen.link_agrees(k2, 'Creality K2'))
        self.assertTrue(profilegen.link_agrees(k2, 'K2 Combo'))           # a variant of the same family
        self.assertTrue(profilegen.link_agrees(k2, 'Workshop printer'))   # a custom name is never a conflict
        self.assertTrue(profilegen.link_agrees(k2, 'Ender-3 V3'))         # nor is a family Printport does not know
        self.assertFalse(profilegen.link_agrees(k2, 'K2 Plus'))           # two known, different models
        self.assertFalse(profilegen.link_agrees(None, 'K2'))
        custom = {'id': 'c', 'name': 'Shop floor 3', 'adapter': 'moonraker', 'model': 'Custom CoreXY', 'manufacturer': None}
        self.assertTrue(profilegen.link_agrees(custom, 'K2'))

    def test_custom_and_unknown_printer_names_keep_their_link_through_edits(self):
        from services.printport_inventory.schema import pp_printer
        from services.printport.app import app

        async def add():
            async with app.state.native.engine.begin() as c:
                await c.execute(pp_printer.insert().values(id='voron00000000001', name='Voron', adapter='moonraker',
                                                           address='http://10.0.0.8:7125', capabilities={}, config={}, enabled=False))
        asyncio.run(add())
        prof = self.c.post('/api/profiles', json={'name': 'V', 'filament_id': self.fid, 'printer_id': 'voron00000000001',
                                                  'printer_model': 'Voron 2.4 350', 'nozzle': '0.4', 'settings': {}}, headers=W).json()
        for model in ('Voron 2.4 300', 'My corexy', 'K2'):
            self.assertEqual(self.c.patch(f'/api/profiles/{prof["id"]}', json={'printer_model': model}, headers=W).status_code, 200)
            self.assertEqual(self.c.get(f'/api/profiles/{prof["id"]}').json()['profile']['printer_id'], 'voron00000000001', model)
        self.assertIn('Voron', self._diagnosis_context(prof['id'])['printer_label'] or '')
        k2 = self.c.post('/api/profiles', json={'name': 'K', 'filament_id': self.fid, 'printer_id': self.printer,
                                                'printer_model': 'K2', 'nozzle': '0.4', 'settings': {}}, headers=W).json()
        self.c.patch(f'/api/profiles/{k2["id"]}', json={'printer_model': 'K2 Combo'}, headers=W)
        self.assertEqual(self.c.get(f'/api/profiles/{k2["id"]}').json()['profile']['printer_id'], self.printer)
        self.assertIn('K2', self._diagnosis_context(k2['id'])['printer_label'] or '')

    def test_diagnosis_recorded_and_applied_with_confirmation(self):
        prof = self.c.post('/api/profiles', json={'name': 'Mine', 'filament_id': self.fid, 'printer_id': self.printer, 'nozzle': '0.4',
                                                  'settings': {'retraction_length': 0.8, 'flow_ratio': 0.98}}, headers=W).json()
        self.c.post(f'/api/profiles/{prof["id"]}/calibrations', json={'kind': 'flow', 'result': {'flow_ratio': 0.97}, 'apply': True}, headers=W)
        self.answers['diagnose'] = {'summary': 'Stringing', 'observations': ['Thin strings'], 'caveats': [],
                                    'causes': [{'issue': 'stringing', 'cause': 'short retraction', 'likelihood': 'high', 'evidence': 'photo'}],
                                    'adjustments': [{'key': 'retraction_length', 'value': 1.0, 'reason': 'longer', 'confidence': 'medium'}],
                                    'tests': [{'name': 'Retraction test', 'why': 'confirm', 'how': 'tower'}]}
        img = self.upload()
        r = self.c.post(f'/api/profiles/{prof["id"]}/ai/diagnose', json={'images': [img], 'issues': ['stringing'],
                                                                         'problem': 'Strings between parts'}, headers=W)
        self.assertEqual(r.status_code, 201, r.text)
        self.assertEqual(self.calls, ['diagnose'])
        d = r.json()
        self.assertEqual(d['diagnosis']['causes'][0]['likelihood'], 'medium')
        cals = self.c.get(f'/api/profiles/{prof["id"]}').json()['calibrations']
        self.assertIn('ai_diagnosis', [c['kind'] for c in cals])
        url = f'/api/profiles/{prof["id"]}/ai/diagnose/{d["id"]}/apply'
        self.assertEqual(self.c.post(url, json={'accept': ['retraction_length']}, headers=W).status_code, 409)
        self.assertEqual(self.c.post(url, json={'accept': ['nozzle_temp']}, headers=W).status_code, 400)
        self.assertEqual(self.c.post(url, json={'accept': ['retraction_length'], 'values': {'retraction_length': 30},
                                                'confirm_calibrated': True}, headers=W).status_code, 400)
        ok = self.c.post(url, json={'accept': ['retraction_length'], 'confirm_calibrated': True}, headers=W)
        self.assertEqual(ok.status_code, 200, ok.text)
        p = ok.json()
        self.assertEqual((p['settings']['retraction_length'], p['state'], p['provenance']['retraction_length']['source']),
                         (1.0, 'suggested', 'ai-diagnosis'))
        cals = self.c.get(f'/api/profiles/{prof["id"]}').json()['calibrations']
        self.assertEqual(cals[0]['kind'], 'adjustment')
        self.assertEqual(cals[0]['inputs']['before'], {'retraction_length': 0.8})
        diag = next(c for c in cals if c['kind'] == 'ai_diagnosis')
        self.assertEqual(diag['result']['photos'], [img])                 # kept for the before/after comparison
        # before / after: the owner records whether the adjustment helped (advisory history only)
        out = f'/api/profiles/{prof["id"]}/ai/outcome'
        self.assertEqual(self.c.post(out, json={'adjustment_id': cals[0]['id'], 'outcome': 'great'}, headers=W).status_code, 400)
        self.assertEqual(self.c.post(out, json={'adjustment_id': diag['id'], 'outcome': 'improved'}, headers=W).status_code, 404)
        self.assertEqual(self.c.post(out, json={'adjustment_id': cals[0]['id'], 'outcome': 'improved', 'photos': ['0' * 64]}, headers=W).status_code, 400)
        after = self.upload((30, 200, 30))
        self.assertNotEqual(after, img)
        o = self.c.post(out, json={'adjustment_id': cals[0]['id'], 'outcome': 'improved', 'photos': [after], 'note': 'Strings gone'}, headers=W)
        self.assertEqual(o.status_code, 201, o.text)
        r = o.json()['result']
        self.assertEqual((r['before_photos'], r['after_photos'], r['changes'], r['before_values']),
                         ([img], [after], {'retraction_length': 1.0}, {'retraction_length': 0.8}))
        # a text-only outcome is recorded even where image uploads are not configured
        from fastapi import HTTPException

        def no_uploads(_request):
            raise HTTPException(503, 'Image uploads are not configured')
        with patch('services.printport.api_profilegen._uploads', no_uploads):
            o2 = self.c.post(out, json={'adjustment_id': cals[0]['id'], 'outcome': 'improved', 'note': 'Text only'}, headers=W)
            self.assertEqual(o2.status_code, 201, o2.text)
            self.assertEqual(self.c.post(out, json={'adjustment_id': cals[0]['id'], 'outcome': 'improved', 'photos': [after]},
                                         headers=W).status_code, 503)
        p2 = self.c.get(f'/api/profiles/{prof["id"]}').json()['profile']
        self.assertEqual((p2['state'], p2['settings']['retraction_length']), ('suggested', 1.0))   # nothing else changed
        # an owner lock blocks applying a diagnosis to that field
        self.c.patch(f'/api/profiles/{prof["id"]}', json={'locks': ['retraction_length']}, headers=W)
        self.assertEqual(self.c.post(url, json={'accept': ['retraction_length'], 'confirm_calibrated': True}, headers=W).status_code, 400)
        # validation result closes the loop
        self.assertEqual(self.c.post(f'/api/profiles/{prof["id"]}/calibrations', json={'kind': 'validation', 'result': {'passed': True},
                                                                                      'notes': 'No strings'}, headers=W).status_code, 201)



ORCA_MACHINE = {
    'type': 'machine', 'name': 'Voron 2.4 350 0.4 nozzle (mine)', 'from': 'User', 'inherits': '', 'instantiation': 'true',
    'printer_model': 'Voron 2.4 350', 'printer_settings_id': 'Voron 2.4 350 0.4 nozzle (mine)',
    'nozzle_diameter': ['0.4'], 'machine_max_speed_x': ['500', '200'], 'machine_max_speed_y': ['500', '200'],
    'machine_max_acceleration_extruding': ['10000', '5000'], 'retraction_length': ['0.5'], 'z_hop': ['0.2'],
    'machine_start_gcode': 'PRINT_START BED=[bed_temperature_initial_layer_single] EXTRUDER=[nozzle_temperature_initial_layer]\n; keep "quotes" and {braces}',
    'machine_end_gcode': 'PRINT_END', 'printable_area': ['0x0', '350x0', '350x350', '0x350'], 'post_process': ['/usr/bin/true'],
    'printer_notes': 'My Voron', 'version': '2.3.0.4',
}
ORCA_PROCESS = {
    'type': 'process', 'name': 'Voron 0.2 fast', 'from': 'User', 'inherits': '', 'layer_height': '0.2', 'wall_loops': '3',
    'outer_wall_speed': '200', 'inner_wall_speed': '300', 'default_acceleration': '8000', 'sparse_infill_density': '20%',
    'compatible_printers': ['Voron 2.4 350 0.4 nozzle (mine)'], 'before_layer_change_gcode': ';BEFORE_LAYER {layer_num}',
    'seam_gap': '10%', 'version': '2.3.0.4',
}


class ImportOptimizeTests(unittest.TestCase):
    def test_parse_keeps_gcode_and_round_trips(self):
        parsed = pg.parse_preset(json.dumps(ORCA_MACHINE))
        self.assertEqual((parsed['kind'], parsed['format'], parsed['format_certain']), ('machine', 'orcaslicer', True))
        self.assertEqual(parsed['settings']['max_speed_x'], 500)
        self.assertEqual(parsed['gcode'], ['machine_end_gcode', 'machine_start_gcode'])
        self.assertEqual(parsed['scripts'], ['post_process'])
        self.assertIn('Min layer height', parsed['unknown_limits'])            # missing limits are reported, not invented
        self.assertNotIn('min_layer_height', parsed['settings'])
        profile = {'id': 'x', 'name': 'Voron tuned', 'settings': dict(parsed['settings']),
                   'provenance': {'_import': pg.import_record(parsed, 'voron.json')}}
        out = pg.apply_import(pg.export_preset('machine', profile, 'orcaslicer', pg.export_base('machine', 'orcaslicer', profile)),
                              profile, 'orcaslicer', 'machine')
        for k in ('machine_start_gcode', 'machine_end_gcode', 'printable_area', 'post_process'):
            self.assertEqual(out[k], ORCA_MACHINE[k])                          # byte-identical, never edited
        self.assertEqual(out['machine_max_speed_x'], ['500', '200'])           # unchanged pair keeps its silent-mode value
        self.assertEqual(out['version'], '2.3.0.4')
        self.assertTrue(out['printer_notes'].startswith('My Voron'))
        profile['settings']['max_speed_x'] = 400                               # an owner change is written
        out = pg.apply_import(pg.export_preset('machine', profile, 'orcaslicer', None), profile, 'orcaslicer', 'machine')
        self.assertEqual(out['machine_max_speed_x'], ['400', '400'])
        self.assertEqual(out['machine_start_gcode'], ORCA_MACHINE['machine_start_gcode'])
        other = pg.apply_import(pg.export_preset('machine', profile, 'crealityprint', None), profile, 'crealityprint', 'machine')
        self.assertNotIn('machine_start_gcode', other)                         # not converted across slicers
        self.assertIn('only included when exporting to OrcaSlicer', other['printer_notes'])

    def test_kind_and_errors(self):
        self.assertEqual(pg.parse_preset(json.dumps(ORCA_PROCESS))['kind'], 'process')
        with self.assertRaises(slicer.PresetError):
            pg.parse_preset(json.dumps({'type': 'project'}))
        with self.assertRaises(slicer.PresetError):
            pg.parse_preset('[1]')

    def test_owner_locks_and_unknown_limits(self):
        printport = {'id': 'p', 'name': 'mine', 'state': 'draft', 'settings': {'wall_loops': 3, 'outer_wall_speed': 200},
                     'provenance': {'wall_loops': {'source': 'import'}, 'outer_wall_speed': {'source': 'import'}}, 'locks': ['wall_loops']}
        base = pg.build_base('process', official_vals={}, official_url=None, official_name=None, printport=printport)
        self.assertEqual((base['wall_loops']['lock'], base['outer_wall_speed']['source']), ('owner', 'imported'))
        ctx = {'limits': {}, 'nozzle_mm': 0.4, 'unverified': ['Max speed X']}
        prompt = pg.ai_prompt('process', ctx, base, 'strength', None)
        self.assertNotIn('- wall_loops', prompt)
        self.assertIn('NOT known', prompt)
        res = pg.propose('process', base, {'summary': '', 'notes': [], 'changes': [
            {'key': 'wall_loops', 'value': 5, 'reason': 'r', 'confidence': 'high'},
            {'key': 'outer_wall_speed', 'value': 300, 'reason': 'r', 'confidence': 'high'},
            {'key': 'inner_wall_speed', 'value': 150, 'reason': 'r', 'confidence': 'high'}]}, ctx, 'm')
        rows = {r['key']: r for r in res['fields']}
        self.assertEqual(rows['wall_loops']['status'], 'rejected')
        self.assertEqual(rows['outer_wall_speed']['status'], 'rejected')     # no verified limit: never raised
        self.assertEqual(rows['inner_wall_speed']['status'], 'changed')       # unset before: no base to exceed
        with self.assertRaises(ValueError):
            pg.finalize('process', res, {'wall_loops': {'value': 5}})


class ImportOptimizeApiTests(_Base):
    def setUp(self):
        super().setUp()
        self.calls, self.answers = [], {}
        self.p = patch('services.printport.api_profilegen.ai_router.run', fake_run(self.answers, self.calls))
        self.p.start()

    def tearDown(self):
        self.p.stop()
        super().tearDown()

    def test_import_optimize_save_export_non_k2(self):
        pv = self.c.post('/api/profiles/import/preview', json={'content': json.dumps(ORCA_MACHINE)}, headers=W).json()
        self.assertEqual((pv['kind'], pv['preserved'] > 0, 'passthrough' in pv), ('machine', True, False))
        m = self.c.post('/api/profiles/import', json={'content': json.dumps(ORCA_MACHINE), 'file_name': 'v.json'}, headers=W)
        self.assertEqual(m.status_code, 201, m.text)
        m = m.json()
        self.assertEqual((m['kind'], m['state'], m['nozzle'], m['printer_model']), ('machine', 'draft', '0.4', 'Voron 2.4 350'))
        pr = self.c.post('/api/profiles/import', json={'content': json.dumps(ORCA_PROCESS)}, headers=W).json()
        self.assertEqual(self.c.patch(f'/api/profiles/{pr["id"]}', json={'locks': ['wall_loops']}, headers=W).json()['locks'], ['wall_loops'])
        self.assertEqual(self.c.patch(f'/api/profiles/{pr["id"]}', json={'locks': ['nope']}, headers=W).status_code, 400)
        self.answers['profile'] = {'summary': 'Quieter', 'notes': [], 'changes': [
            {'key': 'outer_wall_speed', 'value': 120, 'reason': 'Slower outer walls', 'confidence': 'medium'},
            {'key': 'default_acceleration', 'value': 12000, 'reason': 'x', 'confidence': 'low'},
            {'key': 'wall_loops', 'value': 6, 'reason': 'x', 'confidence': 'low'}]}
        g = self.c.post('/api/profiles/ai/generate', json={'kind': 'process', 'slicer': 'orcaslicer', 'nozzle': '0.4', 'objective': 'custom',
                                                          'requirements': 'quieter, nicer outer walls', 'base': {'profile_id': pr['id']},
                                                          'machine_profile_id': m['id']}, headers=W)
        self.assertEqual(g.status_code, 200, g.text)
        prop = g.json()
        rows = {f['key']: f for f in prop['fields']}
        self.assertEqual(rows['outer_wall_speed']['status'], 'changed')
        self.assertEqual(rows['default_acceleration']['status'], 'rejected')  # above the imported 10000 limit
        self.assertEqual(rows['wall_loops']['status'], 'rejected')            # locked
        self.assertIn('Min layer height', prop['context']['unverified'])
        self.assertEqual(prop['compatibility'], [])
        self.assertEqual(prop['base']['official'], None)
        s = self.c.post(f'/api/profiles/ai/{prop["id"]}/save', json={'name': 'Voron quiet'}, headers=W)
        self.assertEqual(s.status_code, 201, s.text)
        saved = s.json()
        self.assertEqual((saved['settings']['outer_wall_speed'], saved['settings']['wall_loops'], saved['locks']), (120, 3, ['wall_loops']))
        ex = self.c.get(f'/api/profiles/{saved["id"]}/export?format=orcaslicer').json()
        self.assertEqual((ex['outer_wall_speed'], ex['before_layer_change_gcode'], ex['seam_gap'], ex['sparse_infill_density']),
                         ('120', ORCA_PROCESS['before_layer_change_gcode'], '10%', '20%'))
        self.assertEqual(ex['compatible_printers'], ORCA_PROCESS['compatible_printers'])
        # a registered K2 printer is never mixed into the Voron profile (official K2 presets would leak in)
        from services.printport_inventory.schema import pp_printer
        from services.printport.app import app

        async def add():
            async with app.state.native.engine.begin() as c:
                await c.execute(pp_printer.insert().values(id='k2test0000000002', name='K2 Combo', adapter='creality-k2',
                                                           address='http://10.0.0.9:7125', capabilities={}, config={}, enabled=False))
        asyncio.run(add())
        r = self.c.post('/api/profiles/ai/generate', json={'kind': 'process', 'slicer': 'orcaslicer', 'nozzle': '0.4', 'printer_id': 'k2test0000000002',
                                                          'base': {'profile_id': pr['id']}, 'machine_profile_id': m['id']}, headers=W)
        self.assertEqual(r.status_code, 400)
        self.assertIn('Not a registered printer', r.json()['detail'])
        # without an imported baseline a non-K2 printer is refused rather than guessed
        r = self.c.post('/api/profiles/ai/generate', json={'kind': 'process', 'slicer': 'orcaslicer', 'nozzle': '0.4'}, headers=W)
        self.assertEqual(r.status_code, 400)
        self.assertIn('Import its machine and process presets', r.json()['detail'])
        # a wrong nozzle for the machine profile is refused
        r = self.c.post('/api/profiles/ai/generate', json={'kind': 'process', 'slicer': 'orcaslicer', 'nozzle': '0.6',
                                                          'base': {'profile_id': pr['id']}, 'machine_profile_id': m['id']}, headers=W)
        self.assertEqual(r.status_code, 400)



class EnumFormatTests(unittest.TestCase):
    """Enum values are checked against the target slicer's own option table (PrintConfig.cpp)."""

    def test_enum_per_slicer(self):
        from services.printport import profilegen as pg
        self.assertTrue(pg.enum_ok('sparse_infill_pattern', 'gyroid', 'orcaslicer'))
        self.assertFalse(pg.enum_ok('sparse_infill_pattern', 'quarter_cubic', 'orcaslicer'))
        self.assertFalse(pg.enum_ok('sparse_infill_pattern', 'spiralinset', 'crealityprint'))
        self.assertFalse(pg.enum_ok('brim_type', 'leading_edge_only', 'crealityprint'))
        st, msgs, _ = pg.check('process', 'seam_position', 'assemble_zgap', {'fmt': 'orcaslicer'}, {})
        self.assertEqual(st, 'rejected')
        self.assertEqual(pg.check('process', 'seam_position', 'assemble_zgap', {'fmt': 'crealityprint'}, {})[0], 'ok')

    def test_zigzag_alias_round_trip(self):
        from services.printport import profilegen as pg
        data = {'type': 'process', 'name': 'P', 'from': 'User', 'inherits': '0.20mm Standard @Creality K2 0.4 nozzle',
                'sparse_infill_pattern': 'rectilinear', 'layer_height': '0.2'}
        parsed = pg.parse_preset(json.dumps(data), 'orcaslicer')
        self.assertEqual(parsed['settings']['sparse_infill_pattern'], 'zig-zag')
        prof = {'kind': 'process', 'name': 'P', 'settings': {'sparse_infill_pattern': 'zig-zag', 'layer_height': 0.2}}
        self.assertEqual(pg.export_preset('process', prof, 'orcaslicer', 'x')['sparse_infill_pattern'], 'rectilinear')
        self.assertEqual(pg.export_preset('process', prof, 'crealityprint', 'x')['sparse_infill_pattern'], 'zig-zag')
        prof['settings']['sparse_infill_pattern'] = 'spiralinset'
        out = pg.export_preset('process', prof, 'crealityprint', 'x')
        self.assertNotIn('sparse_infill_pattern', out)
        self.assertIn('spiralinset', out['notes'])


K2_USER_MACHINE = {'type': 'machine', 'name': 'My K2 Combo', 'from': 'User', 'inherits': 'Creality K2 0.4 nozzle',
                   'instantiation': 'true', 'printer_settings_id': 'My K2 Combo', 'nozzle_diameter': ['0.4'],
                   'machine_start_gcode': 'START_PRINT EXTRUDER_TEMP=[nozzle_temperature_initial_layer]\nG92 E0',
                   'version': '2.3.0.0'}


class PreflightBundleTests(_Base):
    """Export preflight (slicer ranges, inherited official defects, approved corrections) and profile sets."""

    def setUp(self):
        super().setUp()
        self.fid = self.register()['filament_id']

    def _k2_machine(self):
        r = self.c.post('/api/profiles/import', json={'content': json.dumps(K2_USER_MACHINE), 'file_name': 'k2.json'}, headers=W)
        self.assertEqual(r.status_code, 201, r.text)
        return r.json()

    def test_inherited_orca_retraction_cut_issue_and_approved_fix(self):
        from services.printport import slicercompat
        m = self._k2_machine()
        pf = self.c.get(f'/api/profiles/{m["id"]}/export/preflight?format=orcaslicer').json()
        self.assertEqual(pf['parent'], 'Creality K2 0.4 nozzle')
        self.assertTrue(pf['parent_checked'])
        [i] = pf['issues']
        self.assertEqual((i['key'], i['display'], i['inherited'], i['range'], i['fix']['display']),
                         ('retraction_distances_when_cut', '30', True, {'min': 10.0, 'max': 18.0}, '18'))
        self.assertIn('Creality K2 0.4 nozzle', i['origin']['label'])
        self.assertTrue(i['origin']['url'].startswith('https://github.com/SoftFever/OrcaSlicer/blob/v2.5.3/'))
        # Creality Print accepts 30 (its range is 10-30): nothing to report
        self.assertEqual(self.c.get(f'/api/profiles/{m["id"]}/export/preflight?format=crealityprint').json()['issues'], [])
        # without approval the file is unchanged; with approval only the file changes, G-code untouched
        plain = self.c.get(f'/api/profiles/{m["id"]}/export?format=orcaslicer').json()
        self.assertNotIn('retraction_distances_when_cut', plain)
        fixed = self.c.get(f'/api/profiles/{m["id"]}/export?format=orcaslicer&fix=retraction_distances_when_cut&version={m["version"]}').json()
        self.assertEqual(fixed['retraction_distances_when_cut'], ['18'])
        self.assertEqual(fixed['machine_start_gcode'], K2_USER_MACHINE['machine_start_gcode'])
        self.assertIn('Compatibility correction approved', fixed['printer_notes'])
        self.assertEqual(self.c.get(f'/api/profiles/{m["id"]}').json()['profile']['version'], m['version'])
        # the corrections apply to the version that was checked: a profile changed since is refused, not recalculated
        ok = self.c.get(f'/api/profiles/{m["id"]}/export?format=orcaslicer&fix=retraction_distances_when_cut&version={m["version"]}')
        self.assertEqual(ok.status_code, 200, ok.text)
        stale = self.c.get(f'/api/profiles/{m["id"]}/export?format=orcaslicer&fix=retraction_distances_when_cut&version={m["version"] - 1}')
        self.assertEqual(stale.status_code, 409)
        # a correction without the reviewed version is refused (it would be recalculated for whatever is current)
        self.assertEqual(self.c.get(f'/api/profiles/{m["id"]}/export?format=orcaslicer&fix=retraction_distances_when_cut').status_code, 400)
        v = m['version']
        self.assertEqual(self.c.get(f'/api/profiles/{m["id"]}/export?format=orcaslicer&fix=machine_start_gcode&version={v}').status_code, 400)
        self.assertEqual(self.c.get(f'/api/profiles/{m["id"]}/export?format=crealityprint&fix=retraction_distances_when_cut&version={v}').status_code, 400)
        # a value the slicer itself rewrites on load is never reported (Orca ironing_angle -1 -> 0)
        self.assertEqual(slicercompat.preflight('orcaslicer', {'ironing_angle': '-1'}, parent=None)['issues'], [])
        own = slicercompat.preflight('orcaslicer', {'retraction_distances_when_cut': ['25']}, parent='Unknown parent',
                                     imported={'retraction_distances_when_cut'})
        self.assertEqual((own['issues'][0]['origin']['kind'], own['parent_checked']), ('import', False))
        self.assertIn('not checked', own['note'])

    def test_bundle_native_and_zip(self):
        import io
        import zipfile
        m = self._k2_machine()
        pr = self.c.post('/api/profiles/import', json={'content': json.dumps({
            'type': 'process', 'name': 'My K2 0.20', 'from': 'User', 'inherits': '0.20mm Standard @Creality K2 0.4 nozzle',
            'print_settings_id': 'My K2 0.20', 'wall_loops': '3', 'version': '2.3.0.0'})}, headers=W).json()
        fil = self.c.post('/api/profiles', json={'name': 'PETG blue', 'filament_id': self.fid, 'nozzle': '0.4',
                                                'settings': {'nozzle_temp': 240}}, headers=W).json()
        body = {'format': 'orcaslicer', 'machine': m['id'], 'process': pr['id'], 'filament': fil['id']}
        chk = self.c.post('/api/profiles/bundle/check', json=body, headers=W)
        self.assertEqual(chk.status_code, 200, chk.text)
        chk = chk.json()
        self.assertTrue(chk['native']['supported'])
        self.assertEqual({p['kind'] for p in chk['profiles']}, {'machine', 'process', 'filament'})
        self.assertEqual([i['key'] for p in chk['profiles'] for i in p['preflight']['issues']], ['retraction_distances_when_cut'])
        self.assertTrue(all('summary' in p['calibration'] and p['version'] for p in chk['profiles']))
        self.assertFalse([c for c in chk['compatibility'] if c['level'] == 'error'])
        fix = {'packaging': 'native', 'fixes': {m['id']: ['retraction_distances_when_cut']}}
        reviewed = {p['id']: p['version'] for p in chk['profiles']}
        # corrections need the reviewed versions; a stale one is refused instead of recalculated
        self.assertEqual(self.c.post('/api/profiles/bundle', json={**body, **fix}, headers=W).status_code, 400)
        stale = self.c.post('/api/profiles/bundle', json={**body, **fix, 'versions': {**reviewed, m['id']: reviewed[m['id']] - 1}}, headers=W)
        self.assertEqual(stale.status_code, 409, stale.text)
        r = self.c.post('/api/profiles/bundle', json={**body, **fix, 'versions': reviewed}, headers=W)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertIn('My K2 Combo.orca_printer', r.headers['content-disposition'])
        z = zipfile.ZipFile(io.BytesIO(r.content))
        names = z.namelist()
        self.assertEqual(sorted(n.split('/')[0] for n in names), ['bundle_structure.json', 'filament', 'printer', 'process'])
        st = json.loads(z.read('bundle_structure.json'))
        self.assertEqual((st['bundle_type'], st['printer_preset_name'], len(st['printer_config'])), ('printer config bundle', 'My K2 Combo', 1))
        self.assertEqual(st['printport']['corrections'][0]['to'], '18')
        mach = json.loads(z.read(st['printer_config'][0]))
        self.assertEqual((mach['retraction_distances_when_cut'], mach['machine_start_gcode']), (['18'], K2_USER_MACHINE['machine_start_gcode']))
        ids = {'printer': 'printer_settings_id', 'process': 'print_settings_id', 'filament': 'filament_settings_id'}

        def check_ids(archive, files):
            # every preset carries exactly the settings id of its own kind (the one the slicers use to classify
            # it), set to its own preset name, and none of the other kinds' ids
            checked = 0
            for n in files:
                kind = next((k for k in ids if f'{k}/' in n), None)
                if not kind or not n.endswith('.json'):
                    continue
                d = json.loads(archive.read(n))
                got = d.get(ids[kind])        # Orca writes the filament id as a one-element list, like its other
                self.assertEqual(got[0] if kind == 'filament' and isinstance(got, list) and len(got) == 1 else got,
                                 d.get('name'), n)     # per-extruder filament values
                self.assertFalse({v for k, v in ids.items() if k != kind} & set(d), n)
                checked += 1
            return checked
        self.assertEqual(check_ids(z, names), 3)
        zr = self.c.post('/api/profiles/bundle', json={'format': 'crealityprint', 'process': pr['id'], 'filament': fil['id'], 'packaging': 'zip'}, headers=W)
        self.assertEqual(zr.status_code, 200, zr.text)
        zz = zipfile.ZipFile(io.BytesIO(zr.content))
        self.assertGreaterEqual(check_ids(zz, zz.namelist()), 2)
        readme = next(n for n in zz.namelist() if n.endswith('README.txt'))
        text = zz.read(readme).decode()
        self.assertIn('Import Configs', text)
        self.assertIn('Printport version', text)
        nat = self.c.post('/api/profiles/bundle', json={'format': 'crealityprint', 'process': pr['id'], 'packaging': 'native'}, headers=W)
        self.assertEqual(nat.status_code, 400)
        # the native bundle round-trips through the archive import (the slicers' own export format)
        import base64
        enc = base64.b64encode(r.content).decode()
        pv = self.c.post('/api/profiles/import/archive/preview', json={'data': enc, 'file_name': 'x.orca_printer'}, headers=W)
        self.assertEqual(pv.status_code, 200, pv.text)
        rows = pv.json()['entries']
        self.assertEqual([r['kind'] for r in rows], ['machine', 'process', 'filament'])
        self.assertEqual(rows[0]['gcode'], ['machine_start_gcode'])
        imp = self.c.post('/api/profiles/import/archive', json={'data': enc, 'select': [r['index'] for r in rows]}, headers=W).json()
        self.assertEqual(([i['kind'] for i in imp['imported']], [x['reason'] for x in imp['skipped']]),
                         (['machine', 'process'], ['Choose the product this filament preset belongs to']))
        fil_row = rows[2]
        imp2 = self.c.post('/api/profiles/import/archive', json={'data': enc, 'select': [fil_row['index']],
                                                                 'filament_ids': {str(fil_row['index']): self.fid}}, headers=W).json()
        self.assertEqual([i['kind'] for i in imp2['imported']], ['filament'])
        self.assertEqual(self.c.post('/api/profiles/import/archive/preview', json={'data': base64.b64encode(b'not a zip').decode()}, headers=W).status_code, 400)
        # nozzle mismatch is refused
        other = self.c.post('/api/profiles', json={'name': 'PETG 0.6', 'filament_id': self.fid, 'nozzle': '0.6', 'settings': {}}, headers=W).json()
        bad = self.c.post('/api/profiles/bundle', json={**body, 'filament': other['id'], 'packaging': 'zip'}, headers=W)
        self.assertEqual(bad.status_code, 409, bad.text)

if __name__ == '__main__':
    unittest.main()
