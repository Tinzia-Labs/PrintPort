import unittest
from unittest.mock import patch
import httpx
from services.printport.app import camera_stream
from fastapi import HTTPException


class CameraTests(unittest.IsolatedAsyncioTestCase):
    async def test_fixed_video_endpoint_and_bad_content_fails_closed(self):
        calls = []
        def handler(request):
            calls.append((request.method, str(request.url)))
            return httpx.Response(200, headers={'content-type': 'text/html'}, text='not video')
        original = httpx.AsyncClient
        with patch.dict('os.environ', {'PRINTPORT_CAMERA_RELAY_URL': 'http://127.0.0.1:1984'}), \
                patch('services.printport.app.httpx.AsyncClient',
                   side_effect=lambda **kwargs: original(transport=httpx.MockTransport(handler))):
            with self.assertRaises(HTTPException) as exc:
                await camera_stream()
        self.assertEqual(exc.exception.status_code, 503)
        self.assertEqual(calls, [('GET', 'http://127.0.0.1:1984/api/stream.mjpeg?src=printer')])
