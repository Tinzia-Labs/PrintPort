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

class ResearchAtomicityTests(ProductEnv):
    """Applying research is one transaction: inventory columns, their provenance and every source group commit
    together or not at all, and concurrent applies to one product never interleave."""
    SRC = {'source': 'product-page', 'url': 'https://example.com/a', 'evidence': 'synthetic'}

    def _state(self, reg):
        fil = self.c.get(f'/api/inventory/spool/{reg["spool_ids"][0]}').json()['spool']['filament']
        spec = self.c.get(f'/api/inventory/product/{reg["filament_id"]}').json()['spec']
        return fil.get('density'), spec['specs'], spec['provenance']

    def test_an_interrupted_apply_leaves_nothing_behind(self):
        from sqlalchemy import event
        from services.printport.app import app
        reg = self.register()
        before = self._state(reg)
        engine = app.state.native.engine.sync_engine
        seen = []

        def lost(conn, cursor, statement, params, context, executemany):
            if 'pp_filament_spec' in statement and statement.lstrip().upper().startswith(('INSERT', 'UPDATE')):
                seen.append(statement)
                raise RuntimeError('connection lost')      # the first specification write, after the column update
        event.listen(engine, 'before_cursor_execute', lost)
        try:
            with self.assertRaises(Exception):
                r = self.c.post(f'/api/inventory/product/{reg["filament_id"]}/research/apply', headers=W, json={
                    'items': [{'key': 'density', 'value': 1.31, 'source': self.SRC},
                              {'key': 'drying_hours', 'value': 6, 'source': self.SRC}],
                    'expected': {'density': before[0]}})
                if r.status_code >= 500:
                    raise RuntimeError(r.text)
        finally:
            event.remove(engine, 'before_cursor_execute', lost)
        self.assertTrue(seen)
        self.assertEqual(self._state(reg), before, 'no column, specification or provenance change was kept')

    def test_a_concurrent_edit_never_leaves_a_partial_apply(self):
        import asyncio
        import concurrent.futures
        import time
        reg = self.register()
        fid = reg['filament_id']
        start = {**self.SRC, 'url': 'https://example.com/start'}           # researched, not manual: replaceable
        self.assertEqual(self.c.post(f'/api/inventory/product/{fid}/research/apply', headers=W, json={'items': [
            {'key': 'nozzle_temp_min', 'value': 190, 'source': start},
            {'key': 'nozzle_temp_max', 'value': 260, 'source': start}]}).status_code, 200)
        density = self._state(reg)[0]
        real, calls = products._lock_product, []

        async def slow(c, filament_id):
            await real(c, filament_id)
            calls.append(1)
            if len(calls) == 1:
                await asyncio.sleep(0.4)               # the research apply holds the product; the edit arrives now
        apply = {'items': [{'key': 'density', 'value': 1.31, 'source': self.SRC},
                           {'key': 'nozzle_temp_min', 'value': 250, 'source': self.SRC}],
                 'expected': {'density': density}}
        with patch.object(products, '_lock_product', slow), concurrent.futures.ThreadPoolExecutor(2) as pool:
            a = pool.submit(self.c.post, f'/api/inventory/product/{fid}/research/apply', headers=W, json=apply)
            time.sleep(0.15)
            b = pool.submit(self.c.put, f'/api/inventory/product/{fid}/spec', headers=W,
                            json={'values': {'nozzle_temp_max': 230}})
            a, b = a.result(), b.result()
        value, specs, prov = self._state(reg)
        # exactly one succeeds; the other is refused as an inverted range (400), whichever order they ran in
        self.assertEqual(sorted((a.status_code, b.status_code)), [200, 400], (a.text[:200], b.text[:200]))
        if a.status_code == 200:              # the research apply won: all of it is saved, the manual edit wrote nothing
            self.assertEqual((value, specs['nozzle_temp_min'], specs['nozzle_temp_max'], prov['density']['url']),
                             (1.31, 250, 260, self.SRC['url']))
        else:                                 # the manual edit won: the apply wrote nothing at all
            self.assertEqual((value, specs['nozzle_temp_min'], specs['nozzle_temp_max']), (density, 190, 230))
            self.assertNotEqual(prov.get('density', {}).get('url'), self.SRC['url'])

    def test_a_manual_inventory_value_is_kept_unless_overwrite_is_authorized(self):
        reg = self.register()
        fid = reg['filament_id']
        density = self._state(reg)[0]
        manual = {'key': 'density', 'value': 1.27, 'edited': True, 'source': self.SRC}
        self.assertEqual(self.c.post(f'/api/inventory/product/{fid}/research/apply', headers=W,
                                     json={'items': [manual], 'expected': {'density': density}}).status_code, 200)
        self.assertEqual(self._state(reg)[2]['density']['source'], 'manual')
        research_value = {'key': 'density', 'value': 1.31, 'source': self.SRC}
        r = self.c.post(f'/api/inventory/product/{fid}/research/apply', headers=W,
                        json={'items': [research_value], 'expected': {'density': 1.27}})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()['skipped'], {'density': 'kept manually verified value'})
        value, _, prov = self._state(reg)
        self.assertEqual((value, prov['density']['source']), (1.27, 'manual'))
        r = self.c.post(f'/api/inventory/product/{fid}/research/apply', headers=W,
                        json={'items': [research_value], 'expected': {'density': 1.27}, 'overwrite_manual': ['density']})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertIn('density', r.json()['applied'])
        value, _, prov = self._state(reg)
        self.assertEqual((value, prov['density']['source'], prov['density']['url']), (1.31, 'product-page', self.SRC['url']))

    def test_research_does_not_write_inventory_once_authority_moved(self):
        import asyncio
        from services.printport.app import app
        from services.printport_inventory import engine as inventory_engine
        reg = self.register()
        density = self._state(reg)[0]

        async def to_shadow():
            async with app.state.native.engine.begin() as c:
                await c.run_sync(lambda conn: inventory_engine.set_authority_sync(conn, 'shadow', 'test'))
        self.c.portal.call(to_shadow)          # on the application's own event loop
        r = self.c.post(f'/api/inventory/product/{reg["filament_id"]}/research/apply', headers=W, json={
            'items': [{'key': 'density', 'value': 1.31, 'source': self.SRC}], 'expected': {'density': density}})
        self.assertEqual(r.status_code, 423, r.text)
        self.assertEqual(self._state(reg)[0], density)

    def test_an_authority_change_waits_for_a_running_apply(self):
        import asyncio
        import threading
        import time
        from sqlalchemy.ext.asyncio import create_async_engine
        from sqlalchemy.pool import NullPool
        from services.printport.app import app
        from services.printport_inventory import engine as inventory_engine
        reg = self.register()
        density = self._state(reg)[0]
        url = app.state.native.engine.url.render_as_string(hide_password=False)
        done = threading.Event()

        def retire():                                   # another process moving authority away, on its own connection
            async def go():
                e = create_async_engine(url, poolclass=NullPool)
                try:
                    async with e.begin() as c:
                        await c.run_sync(lambda conn: inventory_engine.set_authority_sync(conn, 'retired', 'test'))
                finally:
                    await e.dispose()
            asyncio.run(go())
            done.set()
        real, seen = products._merged, {}

        def during(*a, **kw):                           # after the authority check, before the commit
            if not seen:
                worker = threading.Thread(target=retire)
                worker.start()
                time.sleep(0.8)
                seen['finished_during_apply'] = done.is_set()
                seen['worker'] = worker
            return real(*a, **kw)
        with patch.object(products, '_merged', during):
            r = self.c.post(f'/api/inventory/product/{reg["filament_id"]}/research/apply', headers=W, json={
                'items': [{'key': 'density', 'value': 1.31, 'source': self.SRC},
                          {'key': 'drying_hours', 'value': 6, 'source': self.SRC}],
                'expected': {'density': density}})
        seen['worker'].join(30)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertFalse(seen['finished_during_apply'], 'the authority change waited for the apply to commit')
        self.assertTrue(done.is_set())
        r = self.c.post(f'/api/inventory/product/{reg["filament_id"]}/research/apply', headers=W, json={
            'items': [{'key': 'density', 'value': 1.33, 'source': self.SRC}], 'expected': {'density': 1.31}})
        self.assertEqual(r.status_code, 423, r.text)   # and after it, inventory writes are refused

    def test_a_failed_audit_is_logged_in_full_and_the_change_acknowledged(self):
        from services.printport.app import app
        reg = self.register()
        density = self._state(reg)[0]

        def broken(*a, **kw):
            raise RuntimeError('audit store unavailable')
        # a manually verified value, so the research apply keeps it and reports it as skipped
        self.assertEqual(self.c.put(f'/api/inventory/product/{reg["filament_id"]}/spec', headers=W,
                                    json={'values': {'drying_hours': 4}}).status_code, 200)
        with patch.object(app.state.store, 'audit', broken), self.assertLogs('printport', 'ERROR') as logs:
            r = self.c.post(f'/api/inventory/product/{reg["filament_id"]}/research/apply', headers=W, json={
                'items': [{'key': 'density', 'value': 1.31, 'source': self.SRC},
                          {'key': 'drying_hours', 'value': 6, 'source': self.SRC}],
                'expected': {'density': density}})
            spec = self.c.put(f'/api/inventory/product/{reg["filament_id"]}/spec', headers=W,
                              json={'values': {'fan_min': 30}})
        self.assertEqual((r.status_code, spec.status_code), (200, 200), (r.text, spec.text))
        text = '\n'.join(logs.output)
        self.assertIn('"action": "spoolman.filament.edit"', text)
        self.assertIn(f'"before": {{"density": {density}}}', text)
        self.assertIn('"action": "product.spec.replace"', text)
        self.assertIn('"skipped": {"drying_hours": "kept manually verified value"}', text)
        self.assertIn('"action": "product.spec.manual"', text)

    def test_concurrent_applies_do_not_interleave(self):
        import asyncio
        import concurrent.futures
        reg = self.register()
        density = self._state(reg)[0]
        real = products._lock_product

        async def slow(c, filament_id):
            await real(c, filament_id)
            await asyncio.sleep(0.2)                   # the other request arrives while this one holds the product
        bodies = [{'items': [{'key': 'density', 'value': v, 'source': {**self.SRC, 'url': f'https://example.com/{v}'}},
                             {'key': 'drying_hours', 'value': h, 'source': {**self.SRC, 'url': f'https://example.com/{v}'}}],
                   'expected': {'density': density}} for v, h in ((1.30, 5), (1.35, 7))]
        with patch.object(products, '_lock_product', slow), concurrent.futures.ThreadPoolExecutor(2) as pool:
            done = list(pool.map(lambda b: self.c.post(f'/api/inventory/product/{reg["filament_id"]}/research/apply',
                                                       headers=W, json=b), bodies))
        self.assertEqual(sorted(r.status_code for r in done), [200, 409], [r.text[:200] for r in done])
        won = bodies[[r.status_code for r in done].index(200)]
        value, specs, prov = self._state(reg)
        self.assertEqual(value, won['items'][0]['value'])
        self.assertEqual(specs['drying_hours'], won['items'][1]['value'], 'the refused request wrote nothing')
        self.assertEqual(prov['density']['url'], prov['drying_hours']['url'])


@unittest.skipUnless(__import__('os').environ.get('PRINTPORT_TEST_PG'), 'PRINTPORT_TEST_PG not set')
class PostgresResearchAtomicityTests(ResearchAtomicityTests):
    """The same on an isolated PostgreSQL database (production uses PostgreSQL)."""
    DB = 'pp_research_test'

    def setUp(self):
        import asyncio
        import os
        from sqlalchemy import text
        from sqlalchemy.ext.asyncio import create_async_engine
        from sqlalchemy.pool import NullPool
        from services.printport_inventory import engine as eng
        base = os.environ['PRINTPORT_TEST_PG'].rstrip('/')

        async def recreate():
            e = create_async_engine(base + '/postgres', isolation_level='AUTOCOMMIT')
            async with e.connect() as c:
                await c.execute(text(f'DROP DATABASE IF EXISTS {self.DB} WITH (FORCE)'))
                await c.execute(text(f'CREATE DATABASE {self.DB}'))
            await e.dispose()
        asyncio.run(recreate())
        self.EXTRA_ENV = {'PRINTPORT_DATABASE_URL': f'{base}/{self.DB}'}
        pool = patch.object(eng, 'create_async_engine', lambda url, **kw: create_async_engine(url, poolclass=NullPool))
        pool.start()
        self.addCleanup(pool.stop)
        super().setUp()

    def test_runs_on_postgresql(self):
        from services.printport.app import app
        self.assertEqual(app.state.native.engine.url.get_backend_name(), 'postgresql')

if __name__ == '__main__':
    unittest.main()
