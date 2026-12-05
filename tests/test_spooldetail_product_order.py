"""Exercise spooldetail.js's product loader from the real source: an older product answer for a spool must never
replace a newer one (a reload started before a save that finishes after the post-save reload)."""
import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path


class SpoolDetailProductOrderTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which('node'), 'Node required for JavaScript regression')
    def test_an_older_product_answer_never_overwrites_a_newer_one(self):
        text = Path('services/printport/static/spooldetail.js').read_text()
        match = re.search(r'\n  (?:const productSeq = new Map\(\);\n  )?async function loadProduct\(.*?\n  \}\n', text, re.S)
        self.assertIsNotNone(match)
        harness = r'''
let state = {id: 1, product: null};
const pending = [];
const json = (method, url) => new Promise((resolve) => pending.push(resolve));
''' + match.group(0) + r'''
function assert(c, m) { if (!c) throw Error(m); }
(async () => {
  const older = loadProduct(10, state);            // opened A: product request 1
  const reopened = {id: 1, product: null};          // left and came back to A: a new state, a newer request
  state = reopened;
  const newer = loadProduct(10, state);
  pending[1]({spec: 'saved', locks: ['k']});         // the newer (post-save) answer arrives first
  assert(await newer === true, 'newer answer not applied');
  pending[0]({spec: 'stale', locks: []});            // then the older one
  const applied = await older;
  assert(state.product.spec === 'saved', 'older answer replaced the newer one: ' + JSON.stringify(state.product));
  assert(applied === false, 'older answer reported as shown');
  // a different spool keeps its own sequence
  const other = {id: 2, product: null};
  const b = loadProduct(20, other); pending[2]({spec: 'B'});
  assert(await b === false && other.product.spec === 'B' && state.product.spec === 'saved', 'spool B mixed with A');
  console.log('ok');
})().catch(e => { console.error(e.message); process.exit(1); });
'''
        r = subprocess.run(['node', '--input-type=commonjs'], input=harness, capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)


if __name__ == '__main__':
    unittest.main()
