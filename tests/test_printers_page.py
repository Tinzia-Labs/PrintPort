"""Printers page helpers: the list badge separates the CFS internal slots from the external SP holder."""
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

STATIC = Path(__file__).resolve().parents[1] / 'services' / 'printport' / 'static'


class PrintersBadgeTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which('node'), 'node not installed')
    def test_badge_counts_internal_and_external_slots_separately(self):
        with tempfile.TemporaryDirectory() as tmp:
            for path in STATIC.glob('*.js'):   # the page's modules, with absolute imports made relative
                Path(tmp, path.name).write_text(path.read_text().replace("'/static/", "'./"))
            script = """
import('%s/printers.js').then(m => {
  const cfs = {name: 'CFS-1', kind: 'creality-cfs', slots: ['1A', '1B', '1C', '1D', 'SP'].map(label => ({label, mount: null}))};
  const liveCfs = {name: 'CFS-1', kind: 'creality-cfs', slots: [
    ...['1A', '1B', '1C', '1D'].map(label => ({label, mount: 'internal'})), {label: 'SP', mount: 'external'}]};
  const ams = {name: 'AMS', kind: 'bambu-ams', slots: ['A1', 'A2', 'A3', 'A4'].map(label => ({label}))};
  const holder = {name: 'Holder', kind: 'external', slots: [{label: 'E1', mount: 'external'}]};
  console.log(JSON.stringify({
    stored: m.feederBadge(cfs), live: m.feederBadge(liveCfs), ams: m.feederBadge(ams), holder: m.feederBadge(holder),
    counts: m.slotCounts(liveCfs), empty: m.slotCounts({kind: 'x', slots: null}),
  }));
});""" % Path(tmp).as_uri()
            Path(tmp, 'run.mjs').write_text(script)
            result = subprocess.run(['node', str(Path(tmp, 'run.mjs'))], capture_output=True, text=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)
        out = json.loads(result.stdout)
        self.assertEqual(out['stored'], 'CFS-1 · 4 internal + 1 external')
        self.assertEqual(out['live'], 'CFS-1 · 4 internal + 1 external')
        self.assertEqual(out['ams'], 'AMS · 4 internal')
        self.assertEqual(out['holder'], 'Holder · 0 internal + 1 external')
        self.assertEqual(out['counts'], {'internal': 4, 'external': 1})
        self.assertEqual(out['empty'], {'internal': 0, 'external': 0})


if __name__ == '__main__':
    unittest.main()
