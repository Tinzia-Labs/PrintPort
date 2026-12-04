"""Differential compatibility: Printport's /api/v1 vs genuine Spoolman 0.27.1 on the same data.

Requires (never production):
  PRINTPORT_COMPAT_REFERENCE  command prefix or URL of a genuine Spoolman serving the source copy
  PRINTPORT_COMPAT_TARGET_DB  async SQLAlchemy URL of the migrated Printport database
Reference fetches use `docker exec <container> wget -qO-` when the value starts with "docker:".
"""
import json
import os
import subprocess
import unittest
import urllib.error
import urllib.request

REF = os.environ.get('PRINTPORT_COMPAT_REFERENCE')
TARGET = os.environ.get('PRINTPORT_COMPAT_TARGET_DB')

PATHS = [
    '/vendor', '/filament', '/spool', '/spool?allow_archived=true', '/setting/', '/field/spool', '/field/filament',
    '/field/vendor', '/material', '/location', '/lot-number', '/article-number', '/tag',
    '/spool?filament.id=1', '/spool?filament.vendor.name=Creality', '/spool?filament.material=PETG',
    '/spool?sort=remaining_weight:desc', '/spool?sort=id:desc&limit=5&offset=2', '/filament?sort=id:asc&limit=4&offset=4', '/spool?sort=id:asc&limit=3',
    '/filament?vendor.name=SUNLU', '/filament?sort=name:asc', '/filament?color_hex=000000',
    '/vendor?name=creality', '/spool/999999', '/filament/999999', '/spool?sort=bogus:asc',
    '/export/spools?fmt=json', '/export/filaments?fmt=json', '/export/vendors?fmt=json',
]


def reference(path):
    if REF.startswith('docker:'):
        container, base = REF[7:].split(' ', 1)
        proc = subprocess.run(['docker', 'exec', container, 'wget', '-S', '-qO-', base + path],
                              capture_output=True, text=True)
        status = 200
        total = None
        for line in proc.stderr.splitlines():
            line = line.strip()
            if line.startswith('HTTP/'):
                status = int(line.split()[1])
            if line.lower().startswith('x-total-count:'):
                total = line.split(':', 1)[1].strip()
        body = proc.stdout
        if status >= 400 and not body:  # busybox wget hides error bodies
            body = None
        return status, body, total
    try:
        with urllib.request.urlopen(REF + path) as r:
            return r.status, r.read().decode(), r.headers.get('x-total-count')
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode(), None


def _key_values(path, rows):
    """Sequence of sort-key values: the only ordering a client may rely on (ties are unordered)."""
    import re
    m = re.search(r'sort=([a-z_.]+):(asc|desc)', path)
    if not m:
        return None
    def get(row):
        for part in m.group(1).split('.'):
            row = row.get(part) if isinstance(row, dict) else None
        return row
    return [get(r) for r in rows]


def normalize(path, body):
    """Order-insensitive content (rows keyed by id) plus sort-key sequence for sorted queries."""
    data = json.loads(body)
    if isinstance(data, list) and data and isinstance(data[0], dict) and 'id' in data[0]:
        return {'rows': sorted(data, key=lambda r: r['id']), 'order': _key_values(path, data)}
    if isinstance(data, list):
        return sorted(data, key=lambda v: json.dumps(v, sort_keys=True))
    return data


@unittest.skipUnless(REF and TARGET, 'differential compatibility environment not configured')
class CompatTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from services.printport_inventory.app import build
        v1, _authority, _engine = build(TARGET)
        host = FastAPI()
        host.mount('/api/v1', v1)
        cls._ctx = TestClient(host)
        cls.client = cls._ctx.__enter__()

    @classmethod
    def tearDownClass(cls):
        cls._ctx.__exit__(None, None, None)

    def test_read_endpoints_match(self):
        mismatches = []
        for path in PATHS:
            status, body, total = reference(path)
            ours = self.client.get('/api/v1' + path)
            if ours.status_code != status:
                mismatches.append(f'{path}: status {ours.status_code} != {status}')
                continue
            if body is not None and status < 400 or (body and status >= 400):
                if normalize(path, ours.text) != normalize(path, body):
                    mismatches.append(f'{path}: body differs')
            if total is not None and ours.headers.get('x-total-count') != total:
                mismatches.append(f'{path}: x-total-count {ours.headers.get("x-total-count")} != {total}')
        self.assertEqual(mismatches, [])

    def test_shadow_refuses_writes(self):
        before = self.client.get('/api/v1/spool/1').json()
        for method, path, body in [('POST', '/vendor', {'name': 'x'}), ('PATCH', '/spool/1', {'location': 'x'}),
                                   ('DELETE', '/spool/1', None), ('PUT', '/spool/1/use', {'use_weight': 1})]:
            r = self.client.request(method, '/api/v1' + path, json=body)
            self.assertEqual(r.status_code, 423, path)
        # unchanged, whatever the reference data holds (a refused write leaves the spool as it was)
        self.assertEqual(self.client.get('/api/v1/spool/1').json(), before)


if __name__ == '__main__':
    unittest.main()
