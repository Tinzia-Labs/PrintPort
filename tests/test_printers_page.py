"""Printers page helpers: the list badge separates the CFS internal slots from the external SP holder, and the filament
units keep stored slots, assignments and picture identities when live telemetry is incomplete or unavailable."""
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

STATIC = Path(__file__).resolve().parents[1] / 'services' / 'printport' / 'static'


def run_printers_module(body: str):
    """Run `body` with the printers module imported as `m` (Node, ES modules). Returns the JSON it logs."""
    with tempfile.TemporaryDirectory() as tmp:
        for path in STATIC.glob('*.js'):   # the page's modules, with absolute imports made relative
            Path(tmp, path.name).write_text(path.read_text().replace("'/static/", "'./"))
        script = ("import('PRINTERS').then(m => {\n" + body + "\n});").replace('PRINTERS', Path(tmp, 'printers.js').as_uri())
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
  console.log(JSON.stringify({
    stored: m.feederBadge(cfs), live: m.feederBadge(liveCfs), ams: m.feederBadge(ams), holder: m.feederBadge(holder),
    counts: m.slotCounts(liveCfs), empty: m.slotCounts({kind: 'x', slots: null}),
  }));""")
        self.assertEqual(out['stored'], 'CFS-1 · 4 internal + 1 external')
        self.assertEqual(out['live'], 'CFS-1 · 4 internal + 1 external')
        self.assertEqual(out['ams'], 'AMS · 4 internal')
        self.assertEqual(out['holder'], 'Holder · 0 internal + 1 external')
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
                         [('creality-cfs', 0, ['1A', '1B', '1C', '1D']), ('external', 254, ['Ext']), ('external-holder', 255, ['SP'])])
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


if __name__ == '__main__':
    unittest.main()
