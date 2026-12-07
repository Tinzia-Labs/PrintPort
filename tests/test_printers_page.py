"""Printers page helpers: the list badge separates the CFS internal slots from the external SP holder, and the filament
units keep stored slots, assignments and picture identities when live telemetry is incomplete or unavailable."""
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

STATIC = Path(__file__).resolve().parents[1] / 'services' / 'printport' / 'static'


def run_printers_module(body: str, module: str = 'printers.js'):
    """Run `body` with a page module (default printers.js) imported as `m` (Node, ES modules). Returns the JSON it logs."""
    with tempfile.TemporaryDirectory() as tmp:
        for path in STATIC.glob('*.js'):   # the page's modules, with absolute imports made relative
            Path(tmp, path.name).write_text(path.read_text().replace("'/static/", "'./"))
        script = ("import('PRINTERS').then(m => {\n" + body + "\n});").replace('PRINTERS', Path(tmp, module).as_uri())
        Path(tmp, 'run.mjs').write_text(script)
        result = subprocess.run(['node', str(Path(tmp, 'run.mjs'))], capture_output=True, text=True, timeout=20)
    if result.returncode != 0:
        raise AssertionError(result.stderr)
    return json.loads(result.stdout)


# Stored rows as the API returns them: one per slot, with its feeder's id, kind, name and persisted unit index.
STORED = """
const cfs = (label, id) => ({slot_id: id, label, feeder_id: 'f-cfs', feeder_kind: 'creality-cfs', feeder_name: 'CFS-1',
  feeder_index: 0, spool_id: null});
const stored = [cfs('1A', 's1'), cfs('1B', 's2'), cfs('1C', 's3'), cfs('1D', 's4'), cfs('SP', 's5'),
  {slot_id: 's6', label: 'Ext', feeder_id: 'f-ext', feeder_kind: 'external', feeder_name: 'External spool', feeder_index: 254, spool_id: 7}];
const printer = (observation) => ({id: 'p-1', slots: stored, live: {observation}});
const summary = units => units.map(u => ({kind: u.unit.kind, index: u.unit.unit_index, connected: u.unit.connected,
  labels: u.slots.map(s => s.label), same: u.slots.every(s => stored.includes(s))}));
"""

CFS_LIVE = """{feeders: [
  {kind: 'creality-cfs', name: 'CFS-1', unit_index: 0, connected: true, slots: [
    {label: '1A', mount: 'internal'}, {label: '1B', mount: 'internal'}, {label: '1C', mount: 'internal'},
    {label: '1D', mount: 'internal'}, {label: 'SP', mount: 'external'}]}]}"""


class PrintersBadgeTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which('node'), 'node not installed')
    def test_badge_counts_internal_and_external_slots_separately(self):
        out = run_printers_module("""
  const cfs = {name: 'CFS-1', kind: 'creality-cfs', slots: ['1A', '1B', '1C', '1D', 'SP'].map(label => ({label, mount: null}))};
  const liveCfs = {name: 'CFS-1', kind: 'creality-cfs', slots: [
    ...['1A', '1B', '1C', '1D'].map(label => ({label, mount: 'internal'})), {label: 'SP', mount: 'external'}]};
  const ams = {name: 'AMS', kind: 'bambu-ams', slots: ['A1', 'A2', 'A3', 'A4'].map(label => ({label}))};
  const holder = {name: 'Holder', kind: 'external', slots: [{label: 'E1', mount: 'external'}]};
  const bambuExt = {name: 'External spool', kind: 'external', unit_index: 254, slots: [{label: 'Ext'}]};
  console.log(JSON.stringify({
    stored: m.feederBadge(cfs), live: m.feederBadge(liveCfs), ams: m.feederBadge(ams), holder: m.feederBadge(holder), ext: m.feederBadge(bambuExt),
    counts: m.slotCounts(liveCfs), empty: m.slotCounts({kind: 'x', slots: null}),
  }));""")
        self.assertEqual(out['stored'], 'CFS-1 · 4 internal + 1 external')
        self.assertEqual(out['live'], 'CFS-1 · 4 internal + 1 external')
        self.assertEqual(out['ams'], 'AMS · 4 internal')
        self.assertEqual(out['holder'], 'Holder · 0 internal + 1 external')
        self.assertEqual(out['ext'], 'External spool · 0 internal + 1 external')   # Bambu external spool: no mount flag
        self.assertEqual(out['counts'], {'internal': 4, 'external': 1})
        self.assertEqual(out['empty'], {'internal': 0, 'external': 0})


@unittest.skipUnless(shutil.which('node'), 'node not installed')
class PrintersFilamentUnitTests(unittest.TestCase):
    def test_stored_slots_show_when_live_has_no_feeders(self):
        out = run_printers_module(STORED + """
  const units = m.filamentUnits(printer({feeders: []}));
  console.log(JSON.stringify(summary(units)));""")
        # every stored slot is kept, as the same stored object, and not shown as connected
        labels = sorted(l for u in out for l in u['labels'])
        self.assertEqual(labels, ['1A', '1B', '1C', '1D', 'Ext', 'SP'])
        self.assertTrue(all(u['same'] for u in out))
        self.assertTrue(all(u['connected'] is False for u in out))

    def test_stored_slots_show_when_live_is_unavailable(self):
        out = run_printers_module(STORED + """
  console.log(JSON.stringify(summary(m.filamentUnits({slots: stored, live: null}))));""")
        self.assertEqual([(u['kind'], u['index'], u['labels']) for u in out],
                         [('creality-cfs', 0, ['1A', '1B', '1C', '1D']), ('external', 254, ['Ext']), ('external-holder', 240, ['SP'])])
        self.assertTrue(all(u['connected'] is True for u in out))

    def test_stored_feeder_missing_from_live_keeps_its_persisted_index(self):
        out = run_printers_module(STORED + f"""
  const units = m.filamentUnits(printer({CFS_LIVE}));
  console.log(JSON.stringify(summary(units)));""")
        by_label = {tuple(u['labels']): u for u in out}
        # the Bambu external spool is missing from this live report: its stored index (254) is kept, not its position
        self.assertEqual(by_label[('Ext',)]['index'], 254)
        self.assertEqual(by_label[('Ext',)]['connected'], False)
        self.assertTrue(by_label[('Ext',)]['same'])
        self.assertEqual(by_label[('1A', '1B', '1C', '1D')]['index'], 0)
        self.assertEqual(by_label[('SP',)]['labels'], ['SP'])

    def test_partly_reported_enclosure_is_one_unit(self):
        out = run_printers_module(STORED + """
  const live = {feeders: [{kind: 'creality-cfs', name: 'CFS-1', unit_index: 0, connected: true,
    slots: [{label: '1A'}, {label: '1B'}, {label: '1C'}, {label: 'SP', mount: 'external'}]}]};
  console.log(JSON.stringify(summary(m.filamentUnits({slots: stored, live: {observation: live}}))));""")
        cfs = [u for u in out if u['kind'] == 'creality-cfs']
        self.assertEqual(len(cfs), 1)
        self.assertEqual(cfs[0]['labels'], ['1A', '1B', '1C', '1D'])
        self.assertTrue(cfs[0]['same'])

    def test_picture_keys_are_stable_for_paused_monitoring(self):
        out = run_printers_module(STORED + """
  const units = m.filamentUnits({slots: stored, live: null});
  console.log(JSON.stringify({
    ext: m.unitPictureKey({id: 'p-1'}, units.find(u => u.slots[0].label === 'Ext').unit),
    printer: m.printerPictureKey({id: 'p-1'}),
    cfs: m.unitPictureKey({id: 'p-1'}, units[0].unit),
  }));""")
        self.assertEqual(out, {'ext': 'unit:p-1:254', 'printer': 'printer:p-1', 'cfs': 'unit:p-1:0'})


# A printer's feeder report (adapter shape) mixing every index range: CFS boxes 0 and 1 (slots out of order, with the
# SP holder on box 0), a declared holder at 100, an AMS HT at 128 and the Bambu external spool at 254.
REPORT = [
    {'kind': 'creality-cfs', 'name': 'CFS-1', 'unit_index': 0, 'connected': True, 'slots': [
        {'label': '1C', 'mount': 'internal'}, {'label': '1A', 'mount': 'internal'}, {'label': 'SP', 'mount': 'external'},
        {'label': '1D', 'mount': 'internal'}, {'label': '1B', 'mount': 'internal'}]},
    {'kind': 'creality-cfs', 'name': 'CFS-2', 'unit_index': 1, 'connected': True,
     'slots': [{'label': f'2{x}', 'mount': 'internal'} for x in 'DCBA']},
    {'kind': 'external', 'name': 'Holder', 'unit_index': 100, 'connected': True, 'reported': False, 'slots': [{'label': 'E1'}]},
    {'kind': 'bambu-ams-ht', 'name': 'AMS HT 1', 'unit_index': 128, 'connected': True, 'slots': [{'label': 'HT1'}]},
    {'kind': 'external', 'name': 'External spool', 'unit_index': 254, 'connected': True, 'slots': [{'label': 'Ext'}]},
]


def stored_rows(report):
    return [{'slot_id': f"{f['unit_index']}-{s['label']}", 'label': s['label'], 'feeder_id': f"f{f['unit_index']}",
             'feeder_kind': f['kind'], 'feeder_name': f['name'], 'feeder_index': f['unit_index'], 'spool_id': None}
            for f in report for s in f['slots']]


def printers_units(observation, stored):
    out = run_printers_module(f"""
  const units = m.filamentUnits({{id: 'p-1', slots: {json.dumps(stored)}, live: {{observation: {json.dumps(observation)}}}}});
  console.log(JSON.stringify(units.map(u => ({{index: u.unit.unit_index, kind: u.unit.kind, complete: u.unit.complete,
    labels: u.slots.map(s => s.label)}}))));""")
    return out


def live_units(report):
    from services.printport.live import feeder_units
    units, _slots = feeder_units(report, fresh=True)
    return [{'index': u['unit_index'], 'kind': u['kind'], 'labels': u['slots']} for u in units]


@unittest.skipUnless(shutil.which('node'), 'node not installed')
class LiveAndPrintersAgreeTests(unittest.TestCase):
    """Live (live.py) and Printers (printers.js) name each unit by the same index and list its slots in the same
    physical order, so one picture and its slot positions fit both pages, with complete or incomplete telemetry."""

    def test_complete_report(self):
        live = live_units(REPORT)
        printers = printers_units({'feeders': REPORT}, stored_rows(REPORT))
        self.assertEqual(sorted((u['index'], u['kind'], u['labels']) for u in live),
                         sorted((u['index'], u['kind'], u['labels']) for u in printers))
        by_index = {u['index']: u for u in printers}
        self.assertEqual(by_index[0]['labels'], ['1A', '1B', '1C', '1D'])          # physical order, not report order
        self.assertEqual(by_index[1]['labels'], ['2A', '2B', '2C', '2D'])
        self.assertEqual(by_index[240]['labels'], ['SP'])                             # holder: 240 + its box index
        self.assertEqual({100, 128, 254} <= set(by_index), True)
        self.assertTrue(all(u['complete'] for u in printers))

    def test_incomplete_report_keeps_identities(self):
        partial = [f for f in REPORT if f['unit_index'] != 1]                       # CFS-2 missing from this report
        partial[0] = {**partial[0], 'slots': [s for s in partial[0]['slots'] if s['label'] != '1B']}   # and slot 1B
        live = {u['index']: u for u in live_units(partial)}
        printers = {u['index']: u for u in printers_units({'feeders': partial}, stored_rows(REPORT))}
        for index, unit in live.items():                                              # every unit Live shows: same name
            self.assertEqual(printers[index]['kind'], unit['kind'], index)
        self.assertEqual(live[240]['labels'], ['SP'])                                 # holder number does not move
        self.assertEqual(printers[240]['labels'], ['SP'])
        self.assertEqual(live[0]['labels'], ['1A', '1C', '1D'])
        self.assertEqual(printers[0]['labels'], ['1A', '1B', '1C', '1D'])             # stored 1B kept in its place
        self.assertFalse(printers[0]['complete'])                                     # so slot placement is off
        self.assertEqual(printers[1]['labels'], ['2A', '2B', '2C', '2D'])             # stored-only box keeps index 1
        self.assertFalse(printers[1]['complete'])
        self.assertTrue(printers[240]['complete'] and printers[254]['complete'])

    def test_paused_monitoring_is_never_complete(self):
        out = run_printers_module(f"""
  const units = m.filamentUnits({{id: 'p-1', slots: {json.dumps(stored_rows(REPORT))}, live: null}});
  console.log(JSON.stringify(units.map(u => [u.unit.unit_index, u.unit.complete])));""")
        self.assertEqual(sorted(i for i, _ in out), [0, 1, 100, 128, 240, 254])
        self.assertFalse(any(c for _, c in out))

    def test_slot_order_matches_live(self):
        from services.printport.live import slot_order
        labels = ['G10', 'g2', 'G1', '1D', '1a', '1B', 'A10', 'A2', 'SP', '2.1', '10', '9', 'Ext', 'lane10', 'lane9', '']
        js = run_printers_module(f"console.log(JSON.stringify({json.dumps(labels)}.slice().sort(m.compareSlots)));")
        self.assertEqual(js, sorted(labels, key=slot_order))
        self.assertEqual(js[:3], ['', '1a', '1B'])


@unittest.skipUnless(shutil.which('node'), 'node not installed')
class PhotoSlotPositionTests(unittest.TestCase):
    """Slot positions on a photo pair with the slots only when that pairing is certain."""

    def placed(self, anchors: int, bays: int, complete: bool) -> int:
        return run_printers_module(f"""
  const node = () => ({{style: {{setProperty() {{}}}}, dataset: {{}}, classList: {{add() {{}}, toggle() {{}}}}, append() {{}}, children: []}});
  const h = () => node();
  const bays = Array.from({{length: {bays}}}, node);
  const pic = {{url: '/x.jpg', width: 4, height: 3, anchors: Array.from({{length: {anchors}}}, (_, i) => ({{x: 0.1 * (i + 1), y: 0.5, r: 0.05}}))}};
  m.renderPhoto(pic, {{bays, lanes: [], h, complete: {json.dumps(complete)}}});
  console.log(JSON.stringify(bays.filter(b => b.style.left !== undefined).length));""", module='hwphoto.js')

    def test_one_position_per_slot_is_used(self):
        self.assertEqual(self.placed(4, 4, complete=True), 4)
        self.assertEqual(self.placed(4, 4, complete=False), 4)      # same count as placed, e.g. while monitoring is paused

    def test_a_missing_slot_never_shifts_the_others(self):
        self.assertEqual(self.placed(4, 3, complete=False), 0)      # Live without 1B: listed under the photo instead
        self.assertEqual(self.placed(4, 5, complete=False), 0)      # an extra stored slot

    def test_partial_placement_only_with_a_complete_report(self):
        self.assertEqual(self.placed(2, 4, complete=True), 2)
        self.assertEqual(self.placed(2, 4, complete=False), 0)


@unittest.skipUnless(shutil.which('node'), 'node not installed')
class AmbiguousSlotMappingTests(unittest.TestCase):
    """A unit whose report has gaps never gets slot positions placed, on either page (shared slotMappingReliable)."""

    def test_rule(self):
        out = run_printers_module("""
  const r = (kind, n, reported) => m.slotMappingReliable({kind, reported}, n);
  console.log(JSON.stringify({
    ams4: r('bambu-ams', 4), ams3: r('bambu-ams', 3), cfs4: r('creality-cfs', 4), cfs3: r('creality-cfs', 3),
    ace3: r('anycubic-ace', 3), ht: r('bambu-ams-ht', 1), ext: r('external', 1), holder: r('external-holder', 1),
    declared3: r('external', 3, false), hh9: r('happy-hare', 9), afc: r('afc', 4), unknown: r('mystery', 4),
    generic: r('generic', 4), none: r('bambu-ams', 0)}));""", module='hardware.js')
        self.assertEqual(out, {'ams4': True, 'ams3': False, 'cfs4': True, 'cfs3': False, 'ace3': False, 'ht': True,
                               'ext': True, 'holder': True, 'declared3': True, 'hh9': True, 'afc': False,
                               'unknown': False, 'generic': False, 'none': False})

    def test_bambu_report_missing_a_tray_is_not_complete_on_printers(self):
        # trays 0, 2 and 3 reported (A2 missing), and no stored row for A2 either: the list itself looks gap-free
        ams = {'kind': 'bambu-ams', 'name': 'AMS A', 'unit_index': 0, 'connected': True,
               'slots': [{'label': 'A1'}, {'label': 'A3'}, {'label': 'A4'}]}
        out = printers_units({'feeders': [ams]}, stored_rows([ams]))
        self.assertEqual(out[0]['labels'], ['A1', 'A3', 'A4'])
        self.assertFalse(out[0]['complete'])

    def test_bundled_printer_picture_keeps_its_credit(self):
        out = run_printers_module("""
  const made = [];
  const h = (tag, attrs = {}, ...kids) => { const n = {tag, attrs, kids, classList: {add() {}}, setAttribute() {},
    append(...k) { kids.push(...k); }, querySelector() { return null; }, style: {}}; made.push(n); return n; };
  globalThis.fetch = async () => ({ok: true, json: async () => ({selections: {}, catalog: [{id: 'community/k2', kind: 'printer',
    match: ['K2'], url: '/static/hardware/k2.jpg', width: 4, height: 3, title: 'K2',
    credit: {author: 'A. Photographer', license: 'CC-BY-4.0', source: 'https://example.org/k2'}}]})});
  import('./hwphoto.js').then(async hw => {
    await hw.loadHardwareImages(true);
    m.printerPhoto({id: 'p-1', name: 'K2 Plus', adapter: 'creality-k2'}, 'pc-photo', h);
    const credit = made.find(n => n.attrs.class === 'pb-credit');
    console.log(JSON.stringify(credit ? {text: credit.kids.join(''), href: credit.attrs.href} : null));
  });""")
        self.assertEqual(out, {'text': 'Photo: A. Photographer, CC BY 4.0', 'href': 'https://example.org/k2'})


    def test_existing_printer_gets_the_photo_of_the_model_it_reports(self):
        catalog = Path('services/printport/static/hardware/catalog.json').read_text()
        out = run_printers_module("""
  const made = [];
  const h = (tag, attrs = {}, ...kids) => { const n = {tag, attrs, kids, classList: {add() {}}, setAttribute() {},
    append(...k) { kids.push(...k); }, querySelector() { return null; }, style: {}}; made.push(n); return n; };
  const cat = JSON.parse(%s).images.map(e => ({...e, url: '/static/hardware/' + e.file}));
  globalThis.fetch = async () => ({ok: true, json: async () => ({selections: {}, catalog: cat})});
  import('./hwphoto.js').then(async hw => {
    await hw.loadHardwareImages(true);
    const src = p => { made.length = 0; m.printerPhoto(p, 'pc-photo', h); return made.find(n => n.tag === 'img')?.attrs.src || null; };
    console.log(JSON.stringify({
      stored: src({id: 'a', name: 'K2-E0B2', model: 'K2 Combo', adapter: 'creality-k2'}),
      reported: src({id: 'b', name: 'K2-0001', model: 'K2 Combo', adapter: 'creality-k2', detected_model: 'K2 Plus'}),
      detail: src({id: 'c', name: 'K2-0002', model: 'K2 Combo', adapter: 'creality-k2',
                   live: {observation: {printer: {detected_model: 'K2 Pro'}}}}),
      // stored as a K2 Plus Combo but the printer reports a K2: what the printer reports decides
      stale: src({id: 'e', name: 'K2-0003', model: 'K2 Plus Combo', adapter: 'creality-k2', detected_model: 'K2'}),
      // a reported model with no photo falls back to the stored name and model
      fallback: src({id: 'f', name: 'Bench', model: 'K1 Max', adapter: 'moonraker', detected_model: 'Unknown 9'}),
      none: src({id: 'd', name: 'Shop printer', model: null, adapter: 'moonraker'}),
      credit_tooltip: (made.length = 0, m.printerPhoto({id: 'g', model: 'K2 Combo'}, 'pc-photo', h),
                       made.find(n => n.tag === 'a')?.attrs.title || '')}));
  });""" % json.dumps(catalog))
        tooltip = out.pop('credit_tooltip')
        self.assertEqual(out, {'stored': '/static/hardware/manufacturer/creality-k2.webp',
                               'reported': '/static/hardware/manufacturer/creality-k2-plus.webp',
                               'detail': '/static/hardware/manufacturer/creality-k2-pro.webp',
                               'stale': '/static/hardware/manufacturer/creality-k2.webp',
                               'fallback': '/static/hardware/manufacturer/creality-k1-max.webp', 'none': None})
        self.assertIn('Photo: Creality, AGPL-3.0', tooltip)    # the full credit, also when the thumbnail truncates it

    def test_the_wizard_follows_the_k2_model_the_printer_reports(self):
        out = run_printers_module("""
  const brand = {models: ['K2 Combo', 'K2 Pro Combo', 'K2 Plus Combo']};
  const after = (d, model = 'K2 Combo') => { const w = {brand, model}; m.followDetected(w, d); return w.model; };
  console.log(JSON.stringify({
    plus: after({adapter: 'creality-k2', model: 'K2 Plus', model_verified: true}),     // direct detection
    pro: after({adapter: 'creality-k2', model: 'K2 Pro', model_verified: true}),       // picked from discovery
    base: after({adapter: 'creality-k2', model: 'K2', model_verified: true}, 'K2 Plus Combo'),
    // build volume unreadable: "K2" is only the family label, so the operator's Plus stays selected
    unverified: after({adapter: 'creality-k2', model: 'K2', model_verified: false}, 'K2 Plus Combo'),
    unlisted: after({adapter: 'creality-k2', model: 'K2 SE', model_verified: true}, 'K2 Pro Combo'),
    other: after({adapter: 'moonraker', model: 'K2 Plus', model_verified: true}, 'K2 Pro Combo'),
    // the operator picked K2 Pro Combo while detection (started on K2 Combo) was running: their newer choice stays
    edited: (() => { const w = {brand, model: 'K2 Pro Combo'}; m.followDetected(w, {adapter: 'creality-k2', model: 'K2 Plus', model_verified: true}, 'K2 Combo'); return w.model; })(),
    unchanged: (() => { const w = {brand, model: 'K2 Combo'}; m.followDetected(w, {adapter: 'creality-k2', model: 'K2 Plus', model_verified: true}, 'K2 Combo'); return w.model; })(),
    none: after(null, 'K2 Pro Combo')}));""")
        self.assertEqual(out, {'plus': 'K2 Plus Combo', 'pro': 'K2 Pro Combo', 'base': 'K2 Combo',
                               'unverified': 'K2 Plus Combo', 'unlisted': 'K2 Pro Combo',
                               'edited': 'K2 Pro Combo', 'unchanged': 'K2 Plus Combo',
                               'other': 'K2 Pro Combo', 'none': 'K2 Pro Combo'})


if __name__ == '__main__':
    unittest.main()
