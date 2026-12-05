"""Every browser module parses. `node --check file.js` does not reliably parse a .js file that uses ES module
syntax, so each file is passed on stdin with an explicit input type."""
import re
import shutil
import subprocess
import unittest
from pathlib import Path

STATIC = Path(__file__).resolve().parents[1] / 'services' / 'printport' / 'static'
MODULE = re.compile(r'^\s*(import|export)\s', re.M)


@unittest.skipUnless(shutil.which('node'), 'Node.js is needed to parse the browser modules')
class StaticSyntaxTests(unittest.TestCase):
    def test_every_browser_script_parses(self):
        files = sorted(p for p in STATIC.rglob('*.js') if 'vendor' not in p.parts and not p.name.endswith('.min.js'))
        self.assertGreater(len(files), 10)
        for path in files:
            source = path.read_text()
            kind = 'module' if MODULE.search(source) else 'commonjs'
            r = subprocess.run(['node', f'--input-type={kind}', '--check'], input=source, capture_output=True,
                               text=True, timeout=60)
            self.assertEqual(r.returncode, 0, f'{path.relative_to(STATIC)}: {r.stderr.strip()[:400]}')

    def test_a_broken_module_is_detected(self):
        r = subprocess.run(['node', '--input-type=module', '--check'], input='export const a = 1; = b;\n',
                           capture_output=True, text=True, timeout=60)
        self.assertNotEqual(r.returncode, 0, 'the check must really parse the source')


if __name__ == '__main__':
    unittest.main()
