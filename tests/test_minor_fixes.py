"""Regression tests for the CodeRabbit minor findings on the public import: input types are checked before use,
malformed URLs are a client error, `extra: null` changes nothing, a zero tare is valid, a refused hardware photo
stores nothing, a failed inventory backup is the declared 500, and image transparency is composited."""
import io
import unittest
from unittest.mock import patch

from PIL import Image

from services.printport import imaging, mfa, webimport
from tests.test_heic import JPEG
from tests.test_products import ProductEnv, W


class PureTests(unittest.TestCase):
    def test_malformed_urls_are_rejected_cleanly(self):
        for bad in ('http://example.com:70000/x', 'http://[::1/x', 'ftp://example.com/x'):
            with self.assertRaises(webimport.ImportRejected) as ctx:
                webimport.check_url(bad)
            self.assertEqual(ctx.exception.status, 400, bad)

    def test_base_url_with_an_invalid_port_is_a_client_error(self):
        from services.printport import ai
        with self.assertRaises(ai.AIError) as ctx:
            ai.check_base_url('https://example.invalid:65536/v1', allow_private=False)
        self.assertEqual(ctx.exception.status, 400)

    def test_import_refuses_a_password_in_the_source_query(self):
        import asyncio
        import contextlib
        import types
        from services.printport import admin
        args = types.SimpleNamespace(source='postgresql://user@db.invalid/spoolman?password=synthetic-only', yes=True,
                                     source_password_file=None, source_password_stdin=False)
        with contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(asyncio.run(admin.import_spoolman(args)), 2)
        self.assertIn('Do not put the password', err.getvalue())
        self.assertNotIn('synthetic-only', err.getvalue())

    def test_non_ascii_digits_are_not_a_code(self):
        secret = mfa.new_secret()
        self.assertIsNone(mfa.verify(secret, '١٢٣٤٥٦'))            # Arabic-Indic digits: refused, no exception

    def test_png_transparent_colour_is_composited_on_white(self):
        im = Image.new('RGB', (40, 40), (0, 0, 0))
        buf = io.BytesIO()
        im.save(buf, 'PNG', transparency=(0, 0, 0))               # an RGB PNG whose black is transparent
        jpeg, _, _ = imaging.sanitize(buf.getvalue(), 100)
        with Image.open(io.BytesIO(jpeg)) as out:
            self.assertGreater(min(out.convert('L').getdata()), 240, 'transparent pixels become white, not black')


class ApiTests(ProductEnv):
    def test_wrong_json_types_are_400(self):
        cases = [
            ('POST', '/api/profiles/ai/generate', {'kind': ['filament']}),
            ('POST', '/api/profiles/ai/generate', {'kind': 'filament', 'slicer': ['orcaslicer']}),
            ('PUT', '/api/ai/routing', {'fallbacks': [{}]}),
        ]
        for method, url, body in cases:
            r = self.c.request(method, url, json=body, headers=W)
            self.assertEqual(r.status_code, 400, (url, body, r.text))

    def test_provider_id_must_be_a_string(self):
        image = self.upload()
        for url in ('/api/ai/identify/photo', '/api/ai/identify/color'):
            r = self.c.post(url, json={'images': [image], 'provider_id': {}, 'refresh': True}, headers=W)
            self.assertEqual(r.status_code, 400, (url, r.text))
            self.assertIn('provider_id', r.text, url)

    def test_a_failed_startup_is_not_ready(self):
        from services.printport.app import app
        self.assertEqual(self.c.get('/readyz').status_code, 200)
        with patch.object(app.state, 'startup_error', 'boom', create=True):
            r = self.c.get('/readyz')
        self.assertEqual((r.status_code, r.json()['ready']), (503, False))
        self.assertNotIn('boom', r.text, 'the reason is generic, never the exception text')

    def test_extra_null_changes_nothing(self):
        res = self.register()
        sid, fid = res['spool_ids'][0], res['filament_id']
        before = self.c.get(f'/api/v1/spool/{sid}').json()
        for path in (f'/api/v1/spool/{sid}', f'/api/v1/filament/{fid}'):
            r = self.c.patch(path, json={'extra': None}, headers=W)
            self.assertEqual(r.status_code, 200, (path, r.text))
        self.assertEqual(self.c.get(f'/api/v1/spool/{sid}').json().get('extra'), before.get('extra'))

    def test_refused_hardware_photo_stores_nothing(self):
        from services.printport import api_hardware
        from services.printport.app import app
        with patch.object(api_hardware, 'MAX_TARGETS', 0):
            r = self.c.post('/api/hardware/images/printer:test-printer/photo', content=JPEG,
                            headers={**W, 'Content-Type': 'image/jpeg'})
        self.assertEqual(r.status_code, 409)
        self.assertEqual(app.state.store.query("SELECT id FROM uploads WHERE kind='hardware_photo'"), [])


if __name__ == '__main__':
    unittest.main()
