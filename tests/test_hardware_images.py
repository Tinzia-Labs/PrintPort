"""Hardware image library: only redistributable, metadata-free bundled images; uploads stay local and lose their
metadata; selections and slot anchors are validated; the illustration remains the fallback."""
import io
import json
import re
import unittest
import unittest.mock
from pathlib import Path

from PIL import Image

from services.printport import api_hardware
from tests.test_heic import HEIC, JPEG
from tests.test_products import ProductEnv, W

STATIC = Path(api_hardware.__file__).parent / 'static' / 'hardware'


class CatalogTests(unittest.TestCase):
    def test_every_bundled_image_is_licensed_credited_and_clean(self):
        raw = json.loads((STATIC / 'catalog.json').read_text())['images']
        self.assertEqual(len(api_hardware.catalog()), len(raw), 'an entry was dropped for its licence')
        sources = (STATIC / 'SOURCES.md').read_text()
        for e in raw:
            c = e['credit']
            self.assertIn(c['license'], api_hardware.ALLOWED_LICENSES, e['id'])
            for k in ('author', 'source', 'license_url', 'changes'):
                self.assertTrue(c.get(k), (e['id'], k))
            self.assertTrue(c['source'].startswith('https://'), e['id'])
            self.assertIn(f"`{e['file']}`", sources, 'every file has a row in SOURCES.md')
            path = STATIC / e['file']
            with Image.open(path) as im:
                self.assertEqual(im.size, (e['width'], e['height']), e['id'])
                for key in ('exif', 'xmp', 'icc_profile', 'XML:com.adobe.xmp'):
                    self.assertFalse(im.info.get(key), (e['id'], key))
            for a in e.get('anchors', []):
                self.assertTrue(0 <= a['x'] <= 1 and 0 <= a['y'] <= 1 and 0.01 <= a['r'] <= 0.3, e['id'])
            for rx in e['match']:
                re.compile(rx)
        on_disk = {str(p.relative_to(STATIC)) for p in STATIC.rglob('*') if p.suffix in ('.webp', '.jpg', '.png')}
        self.assertEqual(on_disk, {e['file'] for e in raw}, 'no image file without a catalogue entry and licence')

    def test_unlicensed_entries_are_never_served(self):
        api_hardware.catalog.cache_clear()
        good = json.loads((STATIC / 'catalog.json').read_text())
        bad = {'images': good['images'] + [{**good['images'][0], 'id': 'x/unlicensed', 'credit': {'license': 'all-rights-reserved'}}]}
        with unittest.mock.patch.object(Path, 'read_text', return_value=json.dumps(bad)):
            api_hardware.catalog.cache_clear()
            self.assertNotIn('x/unlicensed', [e['id'] for e in api_hardware.catalog()])
        api_hardware.catalog.cache_clear()

    def test_model_matching(self):
        m = lambda kind, text: (api_hardware.match(kind, text) or {}).get('id')
        self.assertEqual(m('printer', 'Bambu Lab X1 Carbon'), 'community/bambu-x1c-ams')
        self.assertEqual(m('printer', 'X1C'), 'community/bambu-x1c-ams')
        self.assertIsNone(m('printer', 'Bambu Lab X1E'))
        self.assertEqual(m('printer', 'Creality K1C'), 'community/creality-k1c')
        self.assertIsNone(m('printer', 'Creality K1 Max'))
        self.assertIsNone(m('printer', 'Creality K2 Plus'))                  # no licensed photo: illustration
        self.assertEqual(m('printer', 'Original Prusa MK4'), 'community/prusa-mk4')
        self.assertIsNone(m('unit', 'creality-cfs'))
        self.assertEqual(m('printer', 'Voron 2.4'), 'community/voron-2-4')
        self.assertEqual(m('printer', 'Voron 2.4 Stealthburner'), 'community/voron-2-4')
        self.assertIsNone(m('printer', 'Voron Trident'))                    # not the photographed model
        self.assertIsNone(m('printer', 'Voron 0.2'))
        self.assertEqual(m('unit', 'bambu-ams'), 'community/bambu-ams')
        self.assertIsNone(m('unit', 'bambu-ams-ht'))                        # the HT is a different unit
        self.assertIsNone(m('printer', ''))



class ApiTests(ProductEnv):
    T = 'printer:test-printer'

    def put(self, target, body, headers=W):
        return self.c.put(f'/api/hardware/images/{target}', json=body, headers=headers)

    def photo(self, data, target=None, ctype='image/jpeg', headers=W):
        return self.c.post(f'/api/hardware/images/{target or self.T}/photo', content=data, headers={**headers, 'Content-Type': ctype})

    def selections(self):
        return self.c.get('/api/hardware/images').json()['selections']

    def test_catalog_and_credits_are_served(self):
        d = self.c.get('/api/hardware/images').json()
        ids = {e['id']: e for e in d['catalog']}
        self.assertIn('community/prusa-mk4', ids)
        self.assertTrue(ids['community/prusa-mk4']['url'].startswith('/static/hardware/'))
        self.assertEqual(ids['community/prusa-mk4']['credit']['license'], 'CC-BY-SA-4.0')
        self.assertEqual(self.c.get(ids['community/prusa-mk4']['url']).status_code, 200)
        self.assertEqual(d['selections'], {})
        for bad in ('community/..%2Fcatalog.json', '..%2F..%2Fapp.py/x.webp', 'community/missing.webp',
                    'community/prusa-mk4.WEBP', '%2e%2e/catalog.json'):
            self.assertEqual(self.c.get(f'/static/hardware/{bad}').status_code, 404, bad)

    def test_choose_bundled_illustration_and_auto(self):
        self.assertEqual(self.put(self.T, {'source': 'bundled', 'image_id': 'community/prusa-mk4'}).status_code, 200)
        self.assertEqual(self.selections()[self.T]['image_id'], 'community/prusa-mk4')
        self.assertEqual(self.put('unit:test-printer:0', {'source': 'bundled', 'image_id': 'community/prusa-mk4'}).status_code, 400)
        self.assertEqual(self.put(self.T, {'source': 'bundled', 'image_id': '../../etc/passwd'}).status_code, 400)
        self.assertEqual(self.put(self.T, {'source': 'illustration'}).status_code, 200)
        self.assertEqual(self.selections()[self.T]['source'], 'illustration')
        self.assertEqual(self.put(self.T, {'source': 'auto'}).status_code, 200)
        self.assertNotIn(self.T, self.selections())

    def test_invalid_requests(self):
        for target in ('nope', 'printer:', 'printer:a/b', 'unit:x:999', 'printer:' + 'a' * 81):
            self.assertIn(self.put(target, {'source': 'auto'}).status_code, (400, 404), target)
        self.assertEqual(self.put(self.T, {'source': 'url', 'url': 'http://example.com/x.jpg'}).status_code, 400)
        self.assertEqual(self.put(self.T, {'source': 'upload'}).status_code, 409)     # nothing uploaded yet
        for bad in ([{'x': 2, 'y': 0.5}], [{'x': 0.5}], 'x', [{'x': 0.5, 'y': 0.5, 'r': 0.9}], [{'x': 0.1, 'y': 0.1}] * 33):
            r = self.put(self.T, {'source': 'bundled', 'image_id': 'community/prusa-mk4', 'anchors': bad})
            self.assertEqual(r.status_code, 400, bad)
        self.assertEqual(self.put(self.T, {'source': 'auto'}, headers={'Origin': 'https://evil.example'}).status_code, 403)
        self.assertEqual(self.photo(JPEG, headers={'Origin': 'https://evil.example'}).status_code, 403)
        self.assertEqual(self.photo(b'<svg/>', ctype='image/svg+xml').status_code, 415)
        self.assertEqual(self.photo(b'not an image').status_code, 415)

    def test_uploaded_photo_is_stripped_local_and_anchorable(self):
        im = Image.new('RGB', (1200, 900), (90, 120, 160))
        exif = Image.Exif()
        exif[0x010F] = 'SyntheticCam'               # Make
        exif[0x8825] = {2: (52.0, 31.0, 0.0)}       # GPS latitude
        buf = io.BytesIO()
        im.save(buf, 'JPEG', exif=exif)
        r = self.photo(buf.getvalue(), target='unit:test-printer:0')
        self.assertEqual(r.status_code, 201, r.text)
        sel = r.json()['selection']
        self.assertEqual((sel['source'], sel['width'], sel['height'], sel['anchors']), ('upload', 1200, 900, []))
        self.assertTrue(sel['url'].startswith('/api/uploads/'))
        stored = self.c.get(sel['url'])
        self.assertEqual(stored.headers['content-type'], 'image/jpeg')
        with Image.open(io.BytesIO(stored.content)) as out:
            self.assertFalse(out.info.get('exif'))
            self.assertEqual(len(out.getexif()), 0)
        anchors = [{'x': 0.2, 'y': 0.5, 'r': 0.08}, {'x': 0.4, 'y': 0.5}]
        r = self.put('unit:test-printer:0', {'source': 'upload', 'anchors': anchors})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()['selection']['anchors'], [{'x': 0.2, 'y': 0.5, 'r': 0.08}, {'x': 0.4, 'y': 0.5, 'r': 0.07}])
        self.assertEqual(r.json()['selection']['url'], sel['url'])                   # same photo kept
        # HEIC (iPhone) photos work too, at the reduced size used for hardware pictures
        r = self.photo(HEIC, target=self.T, ctype='image/heic')
        self.assertEqual(r.status_code, 201, r.text)
        self.assertLessEqual(max(r.json()['selection']['width'], r.json()['selection']['height']), 1600)
        from services.printport.app import app
        kinds = {row['kind'] for row in app.state.store.query('SELECT kind FROM uploads')}
        self.assertIn('hardware_photo', kinds)


if __name__ == '__main__':
    unittest.main()
