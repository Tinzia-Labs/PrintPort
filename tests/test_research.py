"""Ask AI product research: catalogs and the manufacturer page before AI recall, quote-checked page readings,
AI recall marked unverified and never a source of links, and nothing saved without confirmation."""
import json
import unittest
from unittest.mock import patch

from services.printport import ai_anthropic, products, research
from tests.test_products import ProductEnv, W

PAGE = ('PolyTerra PLA Charcoal Black. Specifications: Printing temperature 190 - 220 °C. Bed temperature 25-60°C. '
        'Density 1.31 g/cm3. Diameter 1.75 mm. Net weight 1 kg. Print speed 30 - 70 mm/s. Cooling fan: 100%. '
        'Drying: 55°C for 6 hours before printing.')
HTML = (f'<html><head><title>PolyTerra PLA</title></head><body><p>{PAGE}</p>'
        '<a href="https://cdn.example.com/tds.pdf">Technical Data Sheet</a> <a href="https://cdn.example.com/sds.pdf">Safety Data Sheet (SDS)</a>'
        '</body></html>')


class ExtractionTests(unittest.TestCase):
    def test_page_text_values_keep_their_quotes(self):
        got = dict(research.from_page_text(PAGE, 'https://example.com/p'))
        self.assertEqual((got['nozzle_temp_min']['value'], got['nozzle_temp_max']['value']), (190.0, 220.0))
        self.assertEqual((got['bed_temp_min']['value'], got['bed_temp_max']['value']), (25.0, 60.0))
        self.assertEqual(got['density']['value'], 1.31)
        self.assertEqual(got['weight']['value'], 1000.0)
        self.assertEqual((got['drying_temp']['value'], got['drying_hours']['value']), (55.0, 6.0))
        self.assertEqual((got['print_speed_min']['value'], got['print_speed_max']['value']), (30.0, 70.0))
        self.assertIn('190 - 220', got['nozzle_temp_min']['evidence'])
        self.assertTrue(all(f['verified'] and f['kind'] == 'manufacturer' for f in got.values()))

    def test_sheet_links(self):
        links = dict(research.page_links(HTML, 'https://example.com/p'))
        self.assertEqual(links['data_sheet_url']['value'], 'https://cdn.example.com/tds.pdf')
        self.assertEqual(links['safety_sheet_url']['value'], 'https://cdn.example.com/sds.pdf')

    def test_ai_page_reading_needs_a_real_quote(self):
        raw = {'values': [
            {'key': 'max_volumetric_speed', 'value': 15, 'quote': 'Max volumetric speed 15 mm³/s'},     # not on the page
            {'key': 'fan_min', 'value': 100, 'quote': 'Cooling fan: 100%'},                            # on the page
            {'key': 'chamber_temp', 'value': 40, 'quote': 'Cooling fan: 100%'},                        # value not in quote
            {'key': 'bed_temp_max', 'value': 100, 'quote': 'Cooling fan: 100%'},                       # number, wrong field
        ]}
        ok, rejected = research.verify_page_answer(raw, PAGE, 'https://example.com/p',
                                                   ['max_volumetric_speed', 'fan_min', 'chamber_temp', 'bed_temp_max'], 'qwen')
        self.assertEqual([k for k, _ in ok], ['fan_min'])
        self.assertEqual(sorted(rejected), ['bed_temp_max', 'chamber_temp', 'max_volumetric_speed'])
        self.assertEqual(ok[0][1]['method'], 'Read by AI from the page; quote checked')

    def test_recall_is_unverified_and_never_gives_links(self):
        raw = {'product_known': True, 'nozzle_temp_min': 200, 'density': 1.24, 'data_sheet_url': 'https://x.example/tds',
               'confidence': {'nozzle_temp_min': 'high'}, 'notes': 'Check the label'}
        got, info = research.from_recall(raw, ['nozzle_temp_min', 'density', 'data_sheet_url'], 'gpt')
        got = dict(got)
        self.assertNotIn('data_sheet_url', got)
        self.assertEqual(got['nozzle_temp_min']['label'], 'AI recall (unverified)')
        self.assertFalse(got['nozzle_temp_min']['verified'])
        self.assertEqual(got['density']['confidence'], 'low')            # no confidence given: low
        self.assertEqual(research.from_recall({'product_known': False, 'density': 1.2}, ['density'], 'gpt')[0], [])

    def test_merge_prefers_published_sources_and_flags_disagreement(self):
        f = [('density', research.finding('density', 1.24, 'ai-recall', confidence='high')),
             ('density', research.finding('density', 1.31, 'product-page', confidence='high')),
             ('density', research.finding('density', 1.31, 'open-filament-database', confidence='high'))]
        m = research.merge(f, ['density'])['density']
        self.assertEqual((m['source'], m['value'], m['disagree'], len(m['alternatives'])), ('open-filament-database', 1.31, True, 2))

    def test_ranges_and_schemas(self):
        self.assertIsNone(research.clean('nozzle_temp_min', 1000))
        self.assertIsNone(research.clean('diameter', 2.2))
        self.assertIsNone(research.clean('data_sheet_url', 'http://insecure.example'))
        self.assertIn('ai-recall', products.SOURCES)
        for schema in (research.RECALL_SCHEMA, research.PAGE_SCHEMA):
            ai_anthropic.strict_schema(schema)                         # accepted by structured outputs


def fake_run(answers, calls):
    async def run(store, task, fn, actor, provider_id=None):
        calls.append(task)
        return answers[task], {'provider': 'Fake', 'model': f'fake-{task}', 'provider_id': 'p1'}
    return run


class ResearchApiTests(ProductEnv):
    def setUp(self):
        super().setUp()
        self.calls = []
        async def cands(app, text, net_weight=None, diameter=None):
            return {'candidates': [{'manufacturer': 'Polymaker', 'name': 'PolyTerra PLA', 'color_name': 'Charcoal Black',
                                    'material': 'PLA', 'score': 9, 'source_url': 'https://openfilamentdatabase.org',
                                    'specs': {'nozzle_temp_min': 190, 'nozzle_temp_max': 230}, 'density': 1.31, 'weight': 1000,
                                    'spool_weight': None, 'diameter': 1.75}],
                    'spoolmandb': [], 'status': {'open_filament_database': 'available'}, 'ambiguous': False}
        async def fetch(url, transport=None):
            return url, HTML
        answers = {'url': {'values': [{'key': 'fan_min', 'value': 100, 'quote': 'Cooling fan: 100%'},
                                      {'key': 'chamber_temp', 'value': 45, 'quote': 'Chamber 45 °C'}]},
                   'specs': {'product_known': True, **{k: None for k in research.AI_FIELDS}, 'max_volumetric_speed': 15,
                             'enclosure': 'not_needed', 'confidence': {'max_volumetric_speed': 'medium'}, 'notes': None}}
        plan = lambda store, task, provider_id=None: {'candidates': [{'id': 'p1'}]}
        self.patches = [patch('services.printport.api_products.spec_candidates', cands),
                        patch('services.printport.webimport.fetch', fetch),
                        patch('services.printport.api_ai.ai_router.run', fake_run(answers, self.calls)),
                        patch('services.printport.api_ai.ai_router.plan', plan)]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        super().tearDown()

    def test_whole_product_order_and_provenance(self):
        r = self.c.post('/api/ai/research/product', headers=W, json={
            'manufacturer': 'Polymaker', 'name': 'PolyTerra PLA', 'material': 'PLA', 'product_url': 'https://example.com/p'})
        self.assertEqual(r.status_code, 200, r.text)
        d = r.json()
        p = d['proposals']
        self.assertEqual(p['nozzle_temp_max']['source'], 'open-filament-database')    # catalog wins
        self.assertTrue(p['nozzle_temp_max']['disagree'])                             # page says 220
        self.assertEqual(p['bed_temp_max']['source'], 'product-page')
        self.assertEqual(p['data_sheet_url']['value'], 'https://cdn.example.com/tds.pdf')
        self.assertEqual(p['fan_min']['method'], 'Read by AI from the page; quote checked')
        self.assertNotIn('chamber_temp', {k for k, v in p.items() if v['source'] == 'product-page'})   # quote not on page
        self.assertEqual(p['max_volumetric_speed']['source'], 'ai-recall')
        self.assertFalse(p['max_volumetric_speed']['verified'])
        self.assertEqual([s['step'] for s in d['steps']], ['catalogs', 'manufacturer', 'ai'])
        self.assertEqual(self.calls, ['url', 'specs'])
        self.assertIn('unverified', d['note'])

    def test_only_missing_fields_and_no_ai_when_covered(self):
        r = self.c.post('/api/ai/research/product', headers=W, json={
            'manufacturer': 'Polymaker', 'name': 'PolyTerra PLA', 'fields': ['density', 'nozzle_temp_min']})
        d = r.json()
        self.assertEqual(set(d['proposals']), {'density', 'nozzle_temp_min'})
        self.assertEqual(d['steps'][-1]['status'], 'skipped')
        self.assertEqual(self.calls, [])
        self.assertEqual(self.c.post('/api/ai/research/product', headers=W, json={'manufacturer': 'X', 'fields': ['bogus']}).status_code, 400)

    def test_apply_records_sources_and_needs_expected_values(self):
        reg = self.register()
        fid = reg['filament_id']
        fil = self.c.get(f'/api/inventory/spool/{reg["spool_ids"][0]}').json()['spool']['filament']
        items = [{'key': 'nozzle_temp_min', 'value': 190, 'source': {'source': 'open-filament-database', 'url': 'https://openfilamentdatabase.org'}},
                 {'key': 'max_volumetric_speed', 'value': 15, 'source': {'source': 'ai-recall', 'model': 'fake-specs', 'confidence': 'medium'}},
                 {'key': 'drying_hours', 'value': 7, 'edited': True, 'source': {'source': 'ai-recall'}},
                 {'key': 'density', 'value': 1.31, 'source': {'source': 'product-page', 'url': 'https://example.com/p', 'evidence': 'Density 1.31 g/cm3'}}]
        bad = self.c.post(f'/api/inventory/product/{fid}/research/apply', headers=W, json={'items': items})
        self.assertEqual(bad.status_code, 400)                                        # density without expected value
        r = self.c.post(f'/api/inventory/product/{fid}/research/apply', headers=W,
                        json={'items': items, 'expected': {'density': fil.get('density')}})
        self.assertEqual(r.status_code, 200, r.text)
        prov = self.c.get(f'/api/inventory/product/{fid}').json()['spec']['provenance']
        self.assertEqual(prov['max_volumetric_speed']['source'], 'ai-recall')
        self.assertEqual(prov['drying_hours']['source'], 'manual')
        self.assertEqual(prov['density']['evidence'], 'Density 1.31 g/cm3')
        self.assertEqual(self.c.get(f'/api/inventory/spool/{reg["spool_ids"][0]}').json()['spool']['filament']['density'], 1.31)
        self.assertEqual(self.c.post(f'/api/inventory/product/{fid}/research/apply', headers=W, json={'items': [
            {'key': 'fan_min', 'value': 50, 'source': {'source': 'manual'}}]}).status_code, 400)


    def test_a_refused_range_writes_nothing(self):
        reg = self.register()
        fid = reg['filament_id']
        before = self.c.get(f'/api/inventory/spool/{reg["spool_ids"][0]}').json()['spool']['filament']
        src = {'source': 'product-page', 'url': 'https://example.com/p', 'evidence': 'synthetic'}
        r = self.c.post(f'/api/inventory/product/{fid}/research/apply', headers=W, json={
            'items': [{'key': 'density', 'value': 1.31, 'source': src},
                      {'key': 'nozzle_temp_min', 'value': 250, 'source': src},
                      {'key': 'nozzle_temp_max', 'value': 230, 'source': src}],
            'expected': {'density': before.get('density')}})
        self.assertEqual(r.status_code, 400, r.text)
        after = self.c.get(f'/api/inventory/spool/{reg["spool_ids"][0]}').json()['spool']['filament']
        self.assertEqual(after.get('density'), before.get('density'), 'the inventory column was not changed')
        # each source group is checked in turn, as it is saved: a combined range that is valid (250–270) still
        # fails when the first group alone (min 250) is checked against the stored maximum
        a_src = {**src, 'url': 'https://example.com/a'}
        b_src = {**src, 'url': 'https://example.com/b'}
        self.assertEqual(self.c.post(f'/api/inventory/product/{fid}/research/apply', headers=W, json={
            'items': [{'key': 'nozzle_temp_min', 'value': 190, 'source': a_src},
                      {'key': 'nozzle_temp_max', 'value': 230, 'source': a_src}]}).status_code, 200)
        r = self.c.post(f'/api/inventory/product/{fid}/research/apply', headers=W, json={
            'items': [{'key': 'density', 'value': 1.31, 'source': src},
                      {'key': 'nozzle_temp_min', 'value': 250, 'source': a_src},
                      {'key': 'nozzle_temp_max', 'value': 270, 'source': b_src}],
            'expected': {'density': before.get('density')}})
        self.assertEqual(r.status_code, 400, r.text)
        after = self.c.get(f'/api/inventory/spool/{reg["spool_ids"][0]}').json()['spool']['filament']
        self.assertEqual(after.get('density'), before.get('density'), 'nothing was written')
        spec = self.c.get(f'/api/inventory/product/{fid}').json()['spec']
        self.assertEqual((spec['specs'].get('nozzle_temp_min'), spec['specs'].get('nozzle_temp_max')), (190, 230))
        # an inverted pair in one group is refused up front even when both fields are locked (merge_spec's input check)
        self.assertEqual(self.c.put(f'/api/inventory/product/{fid}/spec', headers=W,
                                    json={'values': {}, 'locks': ['nozzle_temp_min', 'nozzle_temp_max']}).status_code, 200)
        r = self.c.post(f'/api/inventory/product/{fid}/research/apply', headers=W, json={
            'items': [{'key': 'drying_hours', 'value': 5, 'source': a_src},
                      {'key': 'nozzle_temp_min', 'value': 250, 'source': b_src},
                      {'key': 'nozzle_temp_max', 'value': 240, 'source': b_src}]})
        self.assertEqual(r.status_code, 400, r.text)
        spec = self.c.get(f'/api/inventory/product/{fid}').json()['spec']
        self.assertNotEqual(spec['specs'].get('drying_hours'), 5, 'the earlier group was not saved')

if __name__ == '__main__':
    unittest.main()
