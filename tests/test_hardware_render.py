"""Live hardware renderers: one per feeder kind the adapters report or a person can declare, drawn from
the unit's kind (never its slot labels), with variable slot counts."""
import json
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from services.printport_printers import adapters

STATIC = Path(__file__).resolve().parents[1] / 'services' / 'printport' / 'static'
REPORTED = {'creality-cfs', 'bambu-ams', 'bambu-ams-ht', 'anycubic-ace', 'happy-hare', 'afc', 'external'}


class HardwareRendererTests(unittest.TestCase):
    def test_every_kind_has_a_renderer(self):
        src = (STATIC / 'hardware.js').read_text()
        kinds = set(re.findall(r"^  '?([a-z0-9-]+)'?\(L(?:, opt = \{\})?\) \{", src, re.M)) | {'external-holder'}
        for k in REPORTED | set(adapters.DECLARABLE) | {'bambu-ams-2-pro', 'bambu-ams-lite', 'external-holder'}:
            self.assertIn(k, kinds, k)

    def test_original_artwork_only(self):
        src = (STATIC / 'hardware.js').read_text()
        self.assertNotRegex(src.replace('xmlns="http://www.w3.org/2000/svg"', ''), r'https?://|<image|href=', msg='external or embedded bitmap')

    @unittest.skipUnless(shutil.which('node'), 'node not installed')
    def test_geometry_for_variable_slot_counts(self):
        with tempfile.TemporaryDirectory() as tmp:
            for name in ('hardware.js', 'spool.js'):
                Path(tmp, name).write_text((STATIC / name).read_text().replace("'/static/spool.js'", "'./spool.js'"))
            script = """
import('%s').then(m => {
  const out = {};
  const fakeH = (tag, attrs) => ({attrs, append() {}});
  const states = ['loaded', 'depleted', 'unloaded', 'unassigned', 'assigned_but_empty', 'unknown', 'disconnected', 'loaded'];
  for (const kind of [...m.RENDERED_KINDS, 'unknown-kind']) for (const n of [1, 4, 5, 8]) {
    const bays = Array.from({length: n}, () => ({classList: {add() {}}, style: {}}));
    const lanes = Array.from({length: n}, (_, i) => ({status: states[i %% states.length], colors: i === 5 ? [] : ['#ff0000', '#00ff00'].slice(0, 1 + i %% 2),
      fill: i === 5 ? null : (i + 1) / n, active: i === n - 1}));
    const r = m.renderUnit({kind}, {lanes, bays, h: fakeH});
    // only bays that the unit positions over a spool count (a CFS has four spools; extra slots are not drawn here)
    out[kind + ':' + n] = {width: r.width, svg: r.el.attrs.html, rects: bays.filter(b => b.style.left !== undefined).map(b => ['left', 'top', 'width', 'height'].map(k => parseFloat(b.style[k])))};
  }
  console.log(JSON.stringify(out));
});""" % Path(tmp, 'hardware.js').as_uri()
            res = json.loads(subprocess.run(['node', '--input-type=module', '-e', script], capture_output=True, text=True, check=True).stdout)
        for key, g in res.items():
            rects = g['rects']
            for a, (x, y, w, h) in enumerate(rects):
                self.assertTrue(x >= -1e-6 and y >= -1e-6 and x + w <= 100 + 1e-6 and y + h <= 100 + 1e-6, key)   # inside the unit
                for (x2, y2, w2, h2) in rects[a + 1:]:                                                            # never overlap
                    self.assertTrue(x + w <= x2 + 1e-6 or x2 + w2 <= x + 1e-6 or y + h <= y2 + 1e-6 or y2 + h2 <= y + 1e-6, key)
            self.assertNotIn('{id}', g['svg'], key)
            self.assertNotIn('NaN', g['svg'], key)
            if not key.startswith(('generic', 'unknown', 'creality-cfs:5', 'creality-cfs:8')):
                self.assertIn('hw-flow', g['svg'], key)                         # active feed drawn
        # The CFS always has four internal spools: more slots never widen the enclosure.
        self.assertEqual(res['creality-cfs:8']['width'], res['creality-cfs:4']['width'])
        self.assertEqual(len(res['creality-cfs:8']['rects']), 4)
        self.assertIn('USED UP', res['creality-cfs:4']['svg'])                  # depleted spool differs from an empty position
        self.assertIn('stroke-dasharray="5 5"', res['creality-cfs:4']['svg'])


if __name__ == '__main__':
    unittest.main()
