"""Live slot state: physical presence, sensor, printer state, assignment, inventory weight and fill are kept
apart. Regression for the Live dashboard showing an assigned 1,000 g spool as empty (0 %) because the CFS
reported remain_len 0 for an untagged spool."""
import unittest

from services.printport_printers import feeders
from services.printport import slotstate
from services.printport.live import feeder_units

SPOOL = {'id': 4, 'remaining_weight': 1000.0, 'initial_weight': 1000.0,
         'filament': {'name': 'PETG Digital Blue', 'material': 'PETG', 'weight': 1000.0}}

# The owner's K2 CFS as polled on 2026-12-02 (identifiers removed): slot A holds an untagged PETG spool, so the
# printer reports remain_len 0 while the slot is full; B and D carry Creality RFID tags with length estimates.
K2_BOX = {'state': 'connect', 'same_material': [['006001', '000a3ff', ['T1A'], 'PETG'], ['101001', '0C12E1F', ['T1B'], 'PLA'],
                                                ['000003', '0000000', ['T1C'], 'PETG'], ['101001', '0FFFFFF', ['T1D'], 'PLA']],
          'T1': {'state': 'connect', 'filament': 'None', 'filament_detected': 'None', 'remain_len': ['0', '57', '0', '20'],
                 'color_value': ['000a3ff', '0C12E1F', '0000000', '0FFFFFF'], 'material_type': ['006001', '101001', '000003', '101001'],
                 'vender': ['unknown', 'tag-a', 'unknown', 'tag-b'], 'dry_and_humidity': '43', 'temperature': '24'}}


def slot(state='loaded', **kw):
    return {'label': '1A', 'state': state, 'material': kw.pop('material', 'PETG'), **kw}


class ClassifyTests(unittest.TestCase):
    def test_loaded(self):
        v = slotstate.classify(slot('loaded'), SPOOL, assigned_id=4)
        self.assertEqual((v['status'], v['fill'], v['fill_source'], v['inventory_remaining_g']), ('loaded', 1.0, 'inventory', 1000.0))
        self.assertEqual(v['warnings'], [])

    def test_unloaded(self):
        v = slotstate.classify(slot('empty', material=None), None)
        self.assertEqual((v['status'], v['fill'], v['spool_id']), ('unloaded', None, None))

    def test_printer_loaded_without_assignment(self):
        self.assertEqual(slotstate.classify(slot('loaded'), None)['status'], 'unassigned')

    def test_assigned_but_empty_keeps_inventory_fill_and_warns(self):
        v = slotstate.classify(slot('empty'), SPOOL, assigned_id=4)
        self.assertEqual(v['status'], 'assigned_but_empty')
        self.assertEqual(v['fill'], 1.0)                                     # inventory weight is never zeroed
        self.assertEqual(v['inventory_remaining_g'], 1000.0)
        self.assertEqual([w['code'] for w in v['warnings']], ['assigned_but_empty'])
        self.assertIn('1,000 g', v['warnings'][0]['message'])
        self.assertIn('Nothing was changed', v['warnings'][0]['message'])

    def test_sensor_absent_is_presence_evidence(self):
        v = slotstate.classify(slot('unknown', presence='absent', sensor='not_detected'), SPOOL, assigned_id=4)
        self.assertEqual((v['status'], v['presence'], v['sensor']), ('assigned_but_empty', 'absent', 'not_detected'))
        self.assertIn('sensor', v['warnings'][0]['message'])

    def test_depleted(self):
        used = {**SPOOL, 'remaining_weight': 0.0}
        v = slotstate.classify(slot('empty'), used, assigned_id=4)
        self.assertEqual((v['status'], v['fill'], v['warnings']), ('depleted', 0.0, []))
        v = slotstate.classify(slot('loaded'), used, assigned_id=4)
        self.assertEqual(v['status'], 'depleted')
        self.assertEqual([w['code'] for w in v['warnings']], ['inventory_depleted_printer_loaded'])

    def test_disconnected_keeps_inventory_facts(self):
        v = slotstate.classify(slot('loaded'), SPOOL, unit_connected=False, assigned_id=4)
        self.assertEqual((v['status'], v['printer_state'], v['fill']), ('disconnected', 'disconnected', 1.0))
        self.assertEqual(slotstate.classify(slot('disconnected'), None)['status'], 'disconnected')

    def test_unknown(self):
        self.assertEqual(slotstate.classify(slot('unknown'), None)['status'], 'unknown')
        v = slotstate.classify(slot('loaded'), SPOOL, fresh=False, assigned_id=4)          # stale telemetry
        self.assertEqual((v['status'], v['printer_state'], v['fill']), ('unknown', 'unknown', 1.0))
        self.assertEqual(slotstate.classify({'label': 'X', 'state': 'weird'}, None)['status'], 'unknown')

    def test_missing_spool_and_mismatches(self):
        v = slotstate.classify(slot('loaded'), None, assigned_id=99)
        self.assertEqual((v['status'], v['spool_id'], v['warnings'][0]['code']), ('unassigned', 99, 'spool_missing'))
        v = slotstate.classify(slot('loaded', material='PLA'), SPOOL, assigned_id=4)
        self.assertEqual([w['code'] for w in v['warnings']], ['material_mismatch'])
        v = slotstate.classify(slot('loaded', remaining_mm=0.0, length_source='rfid'), SPOOL, assigned_id=4)
        self.assertEqual([w['code'] for w in v['warnings']], ['tag_used_up'])
        self.assertEqual(v['fill'], 1.0)                                     # a printer length never becomes the fill

    def test_fill_uses_net_weights(self):
        # remaining and initial are net filament grams (spool weight excluded); a spool's own starting weight wins
        # over the product's nominal weight (owner's spools #3 and #7 started at 1,000 g of 1,200/1,140 g products)
        s = {'id': 12, 'initial_weight': 1000.0, 'remaining_weight': 170.1, 'spool_weight': 230.0,
             'filament': {'weight': 1200.0, 'material': 'PETG'}}
        v = slotstate.classify(slot('loaded'), s, assigned_id=12)
        self.assertEqual((v['fill'], v['nominal_g'], v['nominal_source'], v['inventory_remaining_g']),
                         (0.1701, 1000.0, 'spool initial weight', 170.1))
        over = {**s, 'remaining_weight': 1100.0}
        self.assertEqual(slotstate.classify(slot('loaded'), over, assigned_id=12)['fill'], 1.0)

    def test_nominal_falls_back_to_product_weight(self):
        s = {**SPOOL, 'initial_weight': None, 'remaining_weight': 250.0}
        v = slotstate.classify(slot('loaded'), s, assigned_id=4)
        self.assertEqual((v['fill'], v['nominal_source']), (0.25, 'product nominal weight'))


class CrealityTelemetryTests(unittest.TestCase):
    def test_untagged_spool_with_zero_length_is_loaded(self):
        unit = feeders.creality_units(K2_BOX, 'k2')[0]
        a, b, c, d, sp = unit['slots']
        self.assertEqual([x['state'] for x in (a, b, c, d)], ['loaded'] * 4)
        self.assertEqual((a['remaining_mm'], a['length_source'], a['presence']), (None, None, 'unknown'))
        self.assertEqual((b['remaining_mm'], b['length_source']), (57.0, 'rfid'))
        self.assertEqual((sp['label'], sp['mount']), ('SP', 'external'))
        self.assertEqual((unit['humidity_pct'], unit['temperature_c']), (43.0, 24.0))
        # the owner's dashboard case: assigned PETG Digital Blue with 1,000 g shows full, not empty
        v = slotstate.classify(a, SPOOL, assigned_id=4)
        self.assertEqual((v['status'], v['fill'], v['warnings']), ('loaded', 1.0, []))

    def test_cleared_material_code_means_empty_and_disconnect(self):
        box = {**K2_BOX, 'T1': {**K2_BOX['T1'], 'material_type': ['-1', '101001', '', '101001']}}
        states = [s['state'] for s in feeders.creality_units(box, 'k2')[0]['slots'][:4]]
        self.assertEqual(states, ['empty', 'loaded', 'empty', 'loaded'])
        off = {**K2_BOX, 'T1': {**K2_BOX['T1'], 'state': 'disconnect'}}
        unit = feeders.creality_units(off, 'k2')[0]
        self.assertFalse(unit['connected'])
        self.assertEqual({s['state'] for s in unit['slots'] if s['mount'] == 'internal'}, {'disconnected'})

    def test_units_come_from_feeder_metadata(self):
        box = {**K2_BOX, 'T2': {**K2_BOX['T1']}}
        mmu = feeders.happy_hare_units({'gate_status': [1, 0, -1], 'gate_material': ['PLA', '', ''], 'gate_color': ['ff0000', '', '']})
        units, slots = feeder_units(feeders.creality_units(box, 'k2') + mmu, fresh=True)
        self.assertEqual([(u['kind'], len(u['slots'])) for u in units],
                         [('creality-cfs', 4), ('creality-cfs', 4), ('happy-hare', 3), ('external-holder', 1)])
        self.assertEqual(units[1]['slots'], ['2A', '2B', '2C', '2D'])
        self.assertEqual([s['presence'] for s in slots if s['label'].startswith('G')], ['present', 'absent', 'unknown'])
        units, slots = feeder_units(feeders.creality_units(K2_BOX, 'k2'), fresh=False)
        self.assertEqual({s['state'] for s in slots}, {'disconnected'})


class ReviewFlagCompatTests(unittest.IsolatedAsyncioTestCase):
    """The new occupancy rule must not flag every untagged slot for review once."""

    async def test_rule_change_does_not_flag_review(self):
        import sqlalchemy as sa
        from sqlalchemy.ext.asyncio import create_async_engine
        from services.printport_printers.service import PrinterService
        engine = create_async_engine('sqlite+aiosqlite://')
        from services.printport_inventory.schema import pp_event, pp_slot_state
        async with engine.begin() as c:
            await c.run_sync(lambda sc: pp_slot_state.create(sc) or pp_event.create(sc))
            await c.execute(pp_slot_state.insert().values(slot_id='s1', identity='006001|#00a3ff|empty', observation='{}',
                                                          observed_at=1))
        a = feeders.creality_units(K2_BOX, 'k2')[0]['slots'][0]
        svc = PrinterService.__new__(PrinterService)
        async with engine.begin() as c:
            await svc._slot_state(c, 'k2', 's1', '1A', a, True)
        async with engine.begin() as c:
            row = (await c.execute(sa.text('SELECT identity, changed_at FROM pp_slot_state'))).first()
        self.assertEqual(row, ('006001|#00a3ff|loaded', None))
        # a real change (another material) still flags
        b = {**a, 'material_code': '101001', 'color': '#c12e1f'}
        async with engine.begin() as c:
            await svc._slot_state(c, 'k2', 's1', '1A', b, True)
        async with engine.begin() as c:
            self.assertIsNotNone((await c.execute(sa.text('SELECT changed_at FROM pp_slot_state'))).scalar())
        await engine.dispose()


if __name__ == '__main__':
    unittest.main()
