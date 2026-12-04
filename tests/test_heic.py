"""HEIC/HEIF intake: detected from the bytes, decoded upright, metadata stripped, limits kept, clear errors."""
import io
import unittest
import unittest.mock
from pathlib import Path

from PIL import Image

from services.printport import imaging
from tests.test_products import ProductEnv, W

FIX = Path(__file__).with_name('fixtures') / 'synthetic'   # drawn label, see make_fixtures.py
HEIC = (FIX / 'spool-label.heic').read_bytes()
JPEG = (FIX / 'spool-label.jpg').read_bytes()


def label_is_upright(jpeg: bytes) -> bool:
    """The white label sits in the middle-left and the blue filament window below it when upright."""
    im = Image.open(io.BytesIO(jpeg)).convert('RGB')
    w, h = im.size
    label = im.getpixel((int(w * 0.55), int(h * 0.47)))
    window = im.getpixel((int(w * 0.60), int(h * 0.66)))
    return h > w and min(label) > 170 and window[2] > window[0] + 60


class ImagingTests(unittest.TestCase):
    def test_sniff_reads_bytes_not_names(self):
        self.assertEqual(imaging.sniff(HEIC), 'HEIF')
        self.assertEqual(imaging.sniff(JPEG), 'JPEG')
        self.assertIsNone(imaging.sniff(b'<html>not an image</html>'))

    def test_iphone_style_heic_is_upright_and_metadata_free(self):
        out, w, h = imaging.sanitize(HEIC)
        self.assertEqual((w, h), (1536, 2048))                       # long edge 2048, small label text stays legible
        self.assertTrue(label_is_upright(out))
        im = Image.open(io.BytesIO(out))
        self.assertEqual(im.format, 'JPEG')
        self.assertEqual(len(im.getexif()), 0)                       # no EXIF, no GPS, no orientation
        self.assertNotIn('icc_profile', im.info)
        self.assertNotIn(b'Apple', out)
        self.assertNotIn(b'iPhone', out)

    def test_jpeg_still_works_and_matches(self):
        out, w, h = imaging.sanitize(JPEG)
        self.assertEqual((w, h), (1440, 1920))
        self.assertTrue(label_is_upright(out))

    def test_renamed_or_mislabelled_files(self):
        # a JPEG named .heic is still a JPEG: content decides
        self.assertEqual(imaging.sanitize(JPEG)[1:], (1440, 1920))
        with self.assertRaises(imaging.ImageRejected) as e:
            imaging.sanitize(b'\x00\x00\x00\x18ftypheic' + b'\x00' * 400)      # HEIC header, no image
        self.assertEqual(e.exception.status, 422)
        self.assertIn('HEIC/HEIF', str(e.exception))
        with self.assertRaises(imaging.ImageRejected) as e:
            imaging.sanitize(b'GIF89a' + b'\x00' * 100)
        self.assertEqual(e.exception.status, 415)
        self.assertIn('HEIC', str(e.exception))

    def test_limits_are_kept(self):
        with self.assertRaises(imaging.ImageRejected) as e:
            imaging.sanitize(b'\xff\xd8\xff' + b'\x00' * (imaging.MAX_UPLOAD + 1))
        self.assertEqual(e.exception.status, 413)
        buf = io.BytesIO()
        Image.new('RGB', (8000, 6000)).save(buf, 'PNG')                   # 48 MP, over the 40 MP limit
        with self.assertRaises(imaging.ImageRejected) as e:
            imaging.sanitize(buf.getvalue())
        self.assertEqual(e.exception.status, 413)
        self.assertIn('48 MP', str(e.exception))


class UploadTests(ProductEnv):
    def post(self, data, ctype):
        return self.c.post('/api/uploads', content=data, headers={**W, 'Content-Type': ctype} if ctype else W)

    def test_heic_uploads_with_any_declared_type(self):
        ids = set()
        for ctype in ('image/heic', 'image/heif', 'application/octet-stream', 'image/jpeg', None):
            r = self.post(HEIC, ctype)
            self.assertEqual(r.status_code, 201, (ctype, r.text))
            self.assertEqual(r.json()['original_format'], 'HEIC/HEIF')
            ids.add(r.json()['id'])
        self.assertEqual(len(ids), 1)                                  # same content, same stored JPEG
        got = self.c.get(f'/api/uploads/{ids.pop()}')
        self.assertEqual(got.headers['content-type'], 'image/jpeg')
        self.assertTrue(label_is_upright(got.content))
        from services.printport.app import app
        audit = app.state.store.query("SELECT detail FROM audit WHERE action='upload.convert'")
        self.assertEqual(audit[-1]['detail']['format'], 'HEIF')

    def test_meaningful_errors(self):
        r = self.post(b'not an image at all', 'image/heic')
        self.assertEqual(r.status_code, 415)
        self.assertIn('HEIC', r.json()['detail'])
        r = self.post(b'\x00\x00\x00\x18ftypheic' + b'\x00' * 400, 'image/heic')
        self.assertEqual(r.status_code, 422)
        self.assertEqual(self.post(JPEG, 'text/html').status_code, 415)
        self.assertEqual(self.post(JPEG, 'image/jpeg').json()['original_format'], 'JPEG')


if __name__ == '__main__':
    unittest.main()


class MemoryTests(unittest.TestCase):
    def test_phone_size_jpeg_is_decoded_at_reduced_scale(self):
        """A 24 MP phone JPEG must not be decoded at full size (it OOM-killed a 256 MiB container)."""
        big = Image.open(io.BytesIO(JPEG)).resize((4284, 5712))
        buf = io.BytesIO()
        big.save(buf, 'JPEG', quality=85)
        seen = {}
        from PIL import JpegImagePlugin
        real_draft = JpegImagePlugin.JpegImageFile.draft

        def spy(self, mode, size):
            r = real_draft(self, mode, size)
            seen['size'] = self.size
            return r
        with unittest.mock.patch.object(JpegImagePlugin.JpegImageFile, 'draft', spy):
            out, w, h = imaging.sanitize(buf.getvalue())
        self.assertEqual((w, h), (1536, 2048))
        self.assertLess(seen['size'][0] * seen['size'][1], 4284 * 5712 / 3)   # libjpeg scaled while decoding
        self.assertTrue(label_is_upright(out))
