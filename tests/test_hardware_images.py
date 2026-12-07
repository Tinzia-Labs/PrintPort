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

    def test_manufacturer_images_keep_their_original_and_provenance(self):
        import hashlib
        tools = Path('tools/hardware-images')
        sources = {e['bundled']: e for e in json.loads((tools / 'sources.json').read_text())['images']}
        raw = json.loads((STATIC / 'catalog.json').read_text())['images']
        for e in raw:
            if not e['file'].startswith('manufacturer/') and e['id'] != 'community/prusa-mini-plus':
                continue
            s = sources[e['file']]
            self.assertEqual(s['licence'], e['credit']['license'], e['id'])
            self.assertIn(s['commit'] or 'commons.wikimedia.org', e['credit']['source'], 'credit links the pinned source')
            if s['original']:      # stored byte-for-byte, so the conversion can be repeated and checked
                self.assertEqual(hashlib.sha256((tools / s['original']).read_bytes()).hexdigest(), s['sha256'], e['id'])

    def test_unlicensed_entries_are_never_served(self):
        api_hardware.catalog.cache_clear()
        good = json.loads((STATIC / 'catalog.json').read_text())
        bad = {'images': good['images'] + [{**good['images'][0], 'id': 'x/unlicensed', 'credit': {'license': 'all-rights-reserved'}}]}
        with unittest.mock.patch.object(Path, 'read_text', return_value=json.dumps(bad)):
            api_hardware.catalog.cache_clear()
            self.assertNotIn('x/unlicensed', [e['id'] for e in api_hardware.catalog()])
        api_hardware.catalog.cache_clear()

    def test_agpl_is_accepted_only_for_a_manufacturers_own_pinned_publication(self):
        good = json.loads((STATIC / 'catalog.json').read_text())
        k2 = next(e for e in good['images'] if e['id'] == 'manufacturer/creality-k2')
        agpl = lambda **kw: {**k2, **kw, 'credit': {**k2['credit'], **kw.pop('credit', {})}}
        bad = {'images': good['images'] + [
            agpl(id='x/community-agpl', file='community/creality-k2.webp'),                       # not the manufacturer's
            agpl(id='x/unpinned', credit={'source': 'https://github.com/CrealityOfficial/CrealityPrint/blob/main/x.png'}),
            agpl(id='x/elsewhere', credit={'source': 'https://example.com/k2.png'}),
            agpl(id='x/third-party', credit={'source': 'https://github.com/someone/CrealityPrint/blob/' + 'a' * 40 + '/x.png'})]}
        with unittest.mock.patch.object(Path, 'read_text', return_value=json.dumps(bad)):
            api_hardware.catalog.cache_clear()
            ids = [e['id'] for e in api_hardware.catalog()]
        api_hardware.catalog.cache_clear()
        self.assertIn('manufacturer/creality-k2', ids)
        self.assertFalse({'x/community-agpl', 'x/unpinned', 'x/elsewhere', 'x/third-party'} & set(ids))
        # and every AGPL entry shipped has its original and provenance record, whatever its path
        tools = Path('tools/hardware-images')
        recorded = {e['bundled'] for e in json.loads((tools / 'sources.json').read_text())['images']}
        for e in good['images']:
            if e['credit']['license'] in api_hardware.MANUFACTURER_ONLY_LICENSES:
                self.assertIn(e['file'], recorded, e['id'])

    def test_model_matching(self):
        m = lambda kind, text: (api_hardware.match(kind, text) or {}).get('id')
        self.assertEqual(m('printer', 'Bambu Lab X1 Carbon'), 'community/bambu-x1c-ams')
        self.assertEqual(m('printer', 'X1C'), 'community/bambu-x1c-ams')
        self.assertEqual(m('printer', 'Creality K1C'), 'community/creality-k1c')
        # Creality's own product images (AGPL-3.0, Creality Print): each model gets its own photo, never a sibling's.
        self.assertEqual(m('printer', 'Creality K1 Max'), 'manufacturer/creality-k1-max')
        self.assertEqual(m('printer', 'Creality K1'), 'manufacturer/creality-k1')
        self.assertIsNone(m('printer', 'Creality K1 SE'))
        self.assertEqual(m('printer', 'Creality K2 Combo K2 Combo'), 'manufacturer/creality-k2')   # name + model
        self.assertEqual(m('printer', 'Creality K2'), 'manufacturer/creality-k2')
        self.assertEqual(m('printer', 'Creality K2 Plus Combo'), 'manufacturer/creality-k2-plus')
        self.assertEqual(m('printer', 'Workshop K2 Plus Combo'), 'manufacturer/creality-k2-plus')
        self.assertEqual(m('printer', 'Creality K2 Pro Combo'), 'manufacturer/creality-k2-pro')
        self.assertEqual(m('printer', 'Creality K2 Combo K2 Plus'), 'manufacturer/creality-k2-plus')  # detected model wins
        self.assertIsNone(m('printer', 'Creality K2 SE'))                    # no photo of the SE: illustration
        self.assertEqual(m('printer', 'Ender-3 V3 (Klipper)'), 'manufacturer/creality-ender-3-v3')
        self.assertIsNone(m('printer', 'Creality Ender-3 V3 KE'))           # a different printer
        self.assertEqual(m('printer', 'Bambu Lab P1S'), 'manufacturer/bambu-p1s')
        self.assertEqual(m('printer', 'Bambu Lab A1 mini'), 'manufacturer/bambu-a1-mini')
        self.assertEqual(m('printer', 'Bambu Lab A1'), 'manufacturer/bambu-a1')
        self.assertEqual(m('printer', 'Bambu Lab X1E'), 'manufacturer/bambu-x1e')
        self.assertEqual(m('printer', 'Bambu Lab H2D'), 'manufacturer/bambu-h2d')
        self.assertIsNone(m('printer', 'Bambu Lab H2D Pro'))                # not the photographed model
        self.assertEqual(m('unit', 'bambu-ams-ht'), 'manufacturer/bambu-ams-ht')
        self.assertEqual(m('printer', 'Prusa MINI+'), 'community/prusa-mini-plus')
        self.assertIsNone(m('printer', 'Prusa CORE One'))                   # no suitable licensed photo yet
        self.assertEqual(m('printer', 'Original Prusa MK4'), 'community/prusa-mk4')
        self.assertIsNone(m('unit', 'creality-cfs'))                       # no redistributable CFS photo yet
        self.assertEqual(m('printer', 'Voron 2.4'), 'community/voron-2-4')
        self.assertEqual(m('printer', 'Voron 2.4 Stealthburner'), 'community/voron-2-4')
        self.assertIsNone(m('printer', 'Voron Trident'))                    # not the photographed model
        self.assertIsNone(m('printer', 'Voron 0.2'))
        self.assertEqual(m('unit', 'bambu-ams'), 'community/bambu-ams')
        self.assertNotEqual(m('unit', 'bambu-ams-ht'), 'community/bambu-ams')  # the HT is a different unit
        self.assertIsNone(m('printer', ''))



class LivePhotoTests(unittest.TestCase):
    def test_the_live_printer_photo_carries_no_telemetry_badge(self):
        # Temperatures and progress are shown beside the picture (Nozzle/Bed/Chamber and the job bar), not over it.
        static = STATIC.parent
        for name in ('app.js', 'app.css'):
            self.assertNotIn('pb-tele', (static / name).read_text(), name)


class ConvertTests(unittest.TestCase):
    """tools/hardware-images/convert.py: trims to the product, keeps pixels only, never upscales."""

    @staticmethod
    def convert(src, out, *args):
        import importlib.util
        spec = importlib.util.spec_from_file_location('hw_convert', Path('tools/hardware-images/convert.py'))
        mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)
        return mod.convert(src, out, *args)

    def source(self, tmp):
        from PIL import ImageCms
        im = Image.new('RGBA', (100, 80), (0, 0, 0, 0))
        im.paste((200, 30, 30, 255), (20, 10, 50, 40))          # the product: 30 x 30 at (20, 10)
        im.putpixel((90, 70), (255, 255, 255, 5))                 # faint haze below the alpha threshold
        exif = Image.Exif(); exif[0x010F] = 'Camera maker'; exif[0x0131] = 'Editor'
        src = Path(tmp, 'src.png')
        im.save(src, icc_profile=ImageCms.ImageCmsProfile(ImageCms.createProfile('sRGB')).tobytes(), exif=exif)
        return src

    def test_trims_to_the_product_plus_padding_and_keeps_pixels_only(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            src, out = self.source(tmp), Path(tmp, 'out.webp')
            self.assertIn('icc_profile', Image.open(src).info)       # the source really carries metadata
            self.assertEqual(self.convert(str(src), str(out), 6, 92), (42, 42))   # haze ignored, 6 px each side
            res = Image.open(out)
            self.assertEqual((res.format, res.size, res.mode), ('WEBP', (42, 42), 'RGBA'))
            for key in ('exif', 'icc_profile', 'xmp'):
                self.assertNotIn(key, res.info)
            self.assertEqual(res.getpixel((0, 0))[3], 0)             # padding stays transparent
            self.assertGreater(res.getpixel((21, 21))[3], 250)       # the product stays opaque

    def test_padding_is_clamped_to_the_source_and_never_upscales(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            src, out = self.source(tmp), Path(tmp, 'out.webp')
            self.assertEqual(self.convert(str(src), str(out), 40), (90, 80))    # (0, 0)-(90, 80): clamped at three edges
            w, h = Image.open(out).size
            self.assertLessEqual((w, h), (100, 80))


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

    def test_every_persisted_feeder_index_is_a_device(self):
        # enclosures 0-3, declared feeders from 100, AMS HT from 128, the CFS spool holder 240, the Bambu external spool 254
        for index in (0, 3, 100, 107, 128, 240, 254, 255):
            target = f'unit:test-printer:{index}'
            self.assertEqual(self.put(target, {'source': 'illustration'}).status_code, 200, target)
            self.assertEqual(self.selections()[target]['source'], 'illustration')
            self.assertEqual(self.put(target, {'source': 'auto'}).status_code, 200, target)
        # spellings accepted before 0.9.0-beta.3 stay valid (a selection stored under them can be changed and removed)
        for target in ('unit:test-printer:01', 'unit:test-printer:99', 'printer:test-printer'):
            self.assertEqual(self.put(target, {'source': 'illustration'}).status_code, 200, target)
            self.assertEqual(self.put(target, {'source': 'auto'}).status_code, 200, target)
            self.assertNotIn(target, self.selections())
        for target in ('unit:test-printer:256', 'unit:test-printer:007', 'unit:test-printer:1000', 'unit:test-printer:-1'):
            self.assertEqual(self.put(target, {'source': 'illustration'}).status_code, 400, target)
        # the Bambu external spool's own photo, with one slot position
        self.assertEqual(self.photo(JPEG, target='unit:test-printer:254').status_code, 201)
        self.assertEqual(self.put('unit:test-printer:254', {'source': 'upload', 'anchors': [{'x': 0.5, 'y': 0.5}]}).status_code, 200)
        self.assertEqual(len(self.selections()['unit:test-printer:254']['anchors']), 1)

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


    def test_owner_photo_is_kept_through_every_other_choice(self):
        self.assertEqual(self.photo(JPEG).status_code, 201)
        url = self.selections()[self.T]['photo']['url']
        steps = [{'source': 'bundled', 'image_id': 'community/prusa-mk4'}, {'source': 'illustration'}, {'source': 'auto'},
                 {'source': 'bundled', 'image_id': 'community/prusa-mk4', 'anchors': [{'x': 0.5, 'y': 0.5}]}]
        for body in steps:
            self.assertEqual(self.put(self.T, body).status_code, 200, body)
            self.assertEqual(self.selections()[self.T]['photo']['url'], url, body)
        r = self.put(self.T, {'source': 'upload'})                       # chosen again: same photo, same URL
        self.assertEqual((r.status_code, r.json()['selection']['url']), (200, url))

    def test_anchors_are_kept_per_picture(self):
        self.photo(JPEG)
        self.put(self.T, {'source': 'upload', 'anchors': [{'x': 0.1, 'y': 0.2}]})
        self.put(self.T, {'source': 'bundled', 'image_id': 'community/prusa-mk4', 'anchors': [{'x': 0.9, 'y': 0.9}]})
        stored = self.selections()[self.T]
        self.assertEqual((stored['photo']['anchors'][0]['x'], stored['anchors'][0]['x']), (0.1, 0.9))
        self.put(self.T, {'source': 'upload'})
        self.assertEqual(self.selections()[self.T]['anchors'][0]['x'], 0.1)

    def test_record_written_before_the_photo_was_kept_separately(self):
        from services.printport.app import app
        legacy = {'source': 'upload', 'digest': 'a' * 64, 'width': 800, 'height': 600,
                  'anchors': [{'x': 0.3, 'y': 0.4, 'r': 0.07}]}
        app.state.store.put_settings({**app.state.store.get_settings(), 'hardware_images': {self.T: legacy}}, 'test')
        self.assertEqual(self.selections()[self.T]['photo']['url'], '/api/uploads/' + 'a' * 64)
        r = self.put(self.T, {'source': 'bundled', 'image_id': 'community/prusa-mk4'})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(self.selections()[self.T]['photo']['url'], '/api/uploads/' + 'a' * 64)
        self.assertEqual(self.put(self.T, {'source': 'upload'}).status_code, 200)

    def test_owner_photos_with_slot_anchors_for_k2_plus_and_cfs(self):
        # the K2 Plus has Creality's bundled photo and the CFS none; an owner's own photo still takes precedence
        self.assertEqual(api_hardware.match('printer', 'Creality K2 Plus')['id'], 'manufacturer/creality-k2-plus')
        self.assertIsNone(api_hardware.match('unit', 'creality-cfs'))
        self.assertEqual(self.photo(JPEG, target='printer:k2-plus').status_code, 201)
        self.assertEqual(self.photo(JPEG, target='unit:k2-plus:0').status_code, 201)
        slots = [{'x': x, 'y': 0.5, 'r': 0.05} for x in (0.2, 0.4, 0.6, 0.8)]
        r = self.put('unit:k2-plus:0', {'source': 'upload', 'anchors': slots})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual([a['x'] for a in r.json()['selection']['anchors']], [0.2, 0.4, 0.6, 0.8])
        self.assertEqual(self.put('printer:k2-plus', {'source': 'upload', 'anchors': []}).status_code, 200)
        self.assertEqual(len(self.selections()['unit:k2-plus:0']['anchors']), 4)
        self.assertEqual(self.selections()['printer:k2-plus']['anchors'], [])
        # a bundled picture never applies to the unit it does not photograph, and an unplaced slot is rejected
        self.assertEqual(self.put('unit:k2-plus:0', {'source': 'bundled', 'image_id': 'community/prusa-mk4'}).status_code, 400)
        self.assertEqual(self.put('unit:k2-plus:0', {'source': 'upload', 'anchors': [{'x': 1.2, 'y': 0.5}]}).status_code, 400)

    def stored(self):
        from services.printport.app import app
        return app.state.store.get_settings()['hardware_images'][self.T]

    def test_record_keeps_the_fields_the_previous_release_reads(self):
        # the previous release reads a top-level digest, width, height and anchors: an image-only rollback must
        # still find the owner's photo, whichever picture was chosen last
        self.photo(JPEG)
        digest = self.stored()['photo']['digest']
        self.put(self.T, {'source': 'upload', 'anchors': [{'x': 0.1, 'y': 0.2}]})
        s = self.stored()
        self.assertEqual((s['source'], s['digest'], s['anchors'][0]['x']), ('upload', digest, 0.1))
        self.assertTrue(s['width'] and s['height'])
        for body in ({'source': 'bundled', 'image_id': 'community/prusa-mk4'}, {'source': 'illustration'}, {'source': 'auto'}):
            self.assertEqual(self.put(self.T, body).status_code, 200, body)
            self.assertEqual(self.stored()['digest'], digest, body)

    def test_owner_photo_can_be_removed_and_its_slot_reused(self):
        self.photo(JPEG)
        digest = self.stored()['digest']
        self.put(self.T, {'source': 'bundled', 'image_id': 'community/prusa-mk4'})
        r = self.c.delete(f'/api/hardware/images/{self.T}/photo', headers=W)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()['selection']['source'], 'bundled')         # the bundled choice stays
        self.assertNotIn('url', r.json()['selection'])
        self.assertNotIn('photo', self.selections()[self.T])
        self.assertEqual(self.c.delete(f'/api/hardware/images/{self.T}/photo', headers=W).status_code, 404)
        # the file stays on this installation: it may be used by another device or the identification history
        self.assertEqual(self.c.get(f'/api/uploads/{digest}').status_code, 200)
        # a device whose picture was the photo returns to Automatic
        self.photo(JPEG)
        self.put(self.T, {'source': 'upload'})
        self.assertEqual(self.c.delete(f'/api/hardware/images/{self.T}/photo', headers=W).status_code, 200)
        self.assertNotIn(self.T, self.selections())
        self.assertEqual(self.c.delete(f'/api/hardware/images/{self.T}/photo',
                                       headers={**W, 'Origin': 'https://evil.example'}).status_code, 403)

    def test_full_library_is_freed_by_removing_a_photo(self):
        with unittest.mock.patch.object(api_hardware, 'MAX_TARGETS', 2):
            self.assertEqual(self.photo(JPEG, target='printer:a').status_code, 201)
            self.assertEqual(self.photo(JPEG, target='printer:b').status_code, 201)
            self.assertEqual(self.photo(JPEG, target='printer:c').status_code, 409)
            self.assertEqual(self.c.delete('/api/hardware/images/printer:a/photo', headers=W).status_code, 200)
            self.assertEqual(self.photo(JPEG, target='printer:c').status_code, 201)

    def test_bundled_choice_keeps_its_place_until_automatic(self):
        # removing the photo from a bundled device removes only the photo: the device keeps its choice and its place
        with unittest.mock.patch.object(api_hardware, 'MAX_TARGETS', 2):
            self.assertEqual(self.photo(JPEG, target='printer:a').status_code, 201)
            self.assertEqual(self.put('printer:a', {'source': 'bundled', 'image_id': 'community/prusa-mk4'}).status_code, 200)
            self.assertEqual(self.selections()['printer:a']['photo']['url'].startswith('/api/uploads/'), True)  # kept
            self.assertEqual(self.photo(JPEG, target='printer:b').status_code, 201)
            self.assertEqual(self.c.delete('/api/hardware/images/printer:a/photo', headers=W).status_code, 200)
            self.assertEqual(self.selections()['printer:a']['source'], 'bundled')
            self.assertEqual(self.photo(JPEG, target='printer:c').status_code, 409)     # still full
            self.assertEqual(self.put('printer:a', {'source': 'auto'}).status_code, 200)  # Automatic frees the place
            self.assertEqual(self.photo(JPEG, target='printer:c').status_code, 201)

    def test_slots_placed_on_a_replaced_photo_are_not_applied_to_the_new_one(self):
        self.photo(JPEG)
        shown = self.selections()[self.T]['photo']['url'].rsplit('/', 1)[1]
        buf = io.BytesIO()
        Image.new('RGB', (320, 240), (200, 60, 40)).save(buf, 'JPEG')
        self.assertEqual(self.photo(buf.getvalue()).status_code, 201)            # replaced by another session
        anchors = [{'x': 0.5, 'y': 0.5}]
        r = self.put(self.T, {'source': 'upload', 'anchors': anchors, 'digest': shown})
        self.assertEqual(r.status_code, 409, r.text)
        self.assertEqual(self.selections()[self.T]['anchors'], [])                # nothing applied to the new photo
        new = self.selections()[self.T]['photo']['url'].rsplit('/', 1)[1]
        r = self.put(self.T, {'source': 'upload', 'anchors': anchors, 'digest': new})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(self.selections()[self.T]['anchors'][0]['x'], 0.5)

    def test_hardware_photos_are_never_sent_to_ai(self):
        self.photo(JPEG)
        digest = self.selections()[self.T]['photo']['url'].rsplit('/', 1)[1]
        r = self.c.post('/api/ai/identify/photo', headers=W, json={'images': [digest]})
        self.assertEqual(r.status_code, 400, r.text)
        self.assertIn('not sent to AI', r.text)
        # still refused once the device is bundled: the photo is retained in the library
        self.assertEqual(self.put(self.T, {'source': 'bundled', 'image_id': 'community/prusa-mk4'}).status_code, 200)
        r = self.c.post('/api/ai/identify/photo', headers=W, json={'images': [digest]})
        self.assertEqual(r.status_code, 400, r.text)

    def test_delayed_removal_does_not_hit_a_photo_attached_again(self):
        def jpeg(colour):
            buf = io.BytesIO()
            Image.new('RGB', (320, 240), colour).save(buf, 'JPEG')
            return buf.getvalue()
        first, other = jpeg((90, 120, 160)), jpeg((200, 60, 40))
        with unittest.mock.patch('services.printport.api_hardware.time.time', return_value=1000):
            self.assertEqual(self.photo(first).status_code, 201)
        stamp1 = self.selections()[self.T]['photo']['attached']
        with unittest.mock.patch('services.printport.api_hardware.time.time', return_value=2000):
            self.assertEqual(self.photo(other).status_code, 201)
            self.assertEqual(self.photo(first).status_code, 201)           # the same bytes, attached again
        digest = self.selections()[self.T]['photo']['url'].rsplit('/', 1)[1]
        stale = self.c.delete(f'/api/hardware/images/{self.T}/photo?digest={digest}&attached={stamp1}', headers=W)
        self.assertEqual(stale.status_code, 409, stale.text)
        self.assertIsNotNone(self.selections()[self.T].get('photo'))         # the new attachment is still there
        current = self.selections()[self.T]['photo']['attached']
        ok = self.c.delete(f'/api/hardware/images/{self.T}/photo?digest={digest}&attached={current}', headers=W)
        self.assertEqual(ok.status_code, 200, ok.text)

    def test_removal_applies_only_to_the_photo_that_was_shown(self):
        self.photo(JPEG)
        shown = self.selections()[self.T]['photo']['url'].rsplit('/', 1)[1]
        buf = io.BytesIO()
        Image.new('RGB', (320, 240), (200, 60, 40)).save(buf, 'JPEG')
        self.assertEqual(self.photo(buf.getvalue()).status_code, 201)           # another session replaces the photo
        replaced = self.selections()[self.T]['photo']['url'].rsplit('/', 1)[1]
        self.assertNotEqual(shown, replaced)
        r = self.c.delete(f'/api/hardware/images/{self.T}/photo?digest={shown}', headers=W)
        self.assertEqual(r.status_code, 409, r.text)
        self.assertEqual(self.selections()[self.T]['photo']['url'].rsplit('/', 1)[1], replaced)   # untouched
        self.assertEqual(self.c.delete(f'/api/hardware/images/{self.T}/photo?digest={replaced}', headers=W).status_code, 200)
        self.assertNotIn(self.T, self.selections())


if __name__ == '__main__':
    unittest.main()
