"""A relay-mode camera frame comes from this installation's own relay, which is often on loopback or a container
address that the printer network guard refuses: the frame is fetched with the application client, not the guarded
printer client."""
import asyncio
import io
import os
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

import httpx
from PIL import Image

from services.printport import api_printers
from services.printport_printers import netguard


def _jpeg() -> bytes:
    out = io.BytesIO()
    Image.new('RGB', (64, 48), (40, 120, 200)).save(out, 'JPEG')
    return out.getvalue()


class _Relay(BaseHTTPRequestHandler):
    frame = _jpeg()

    def do_GET(self):  # noqa: N802
        if not self.path.startswith('/api/frame.jpeg'):
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header('Content-Type', 'image/jpeg')
        self.send_header('Content-Length', str(len(self.frame)))
        self.end_headers()
        self.wfile.write(self.frame)

    def log_message(self, *args):
        pass


class LoopbackRelayFrameTests(unittest.TestCase):
    def setUp(self):
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), _Relay)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        env = patch.dict(os.environ, {'PRINTPORT_CAMERA_RELAY_URL': f'http://127.0.0.1:{self.server.server_port}'})
        env.start()
        self.addCleanup(env.stop)
        self.printer = {'id': 'p1', 'address': '192.0.2.10', 'config': {'camera': {'mode': 'relay'}}}

    def _frame(self, use_app_client: bool):
        async def run():
            async with httpx.AsyncClient(transport=netguard.GuardedTransport()) as guarded, \
                    httpx.AsyncClient(trust_env=False) as application:
                return await api_printers._snapshot(self.printer, guarded, application if use_app_client else None)
        return asyncio.run(run())

    def test_a_loopback_relay_returns_a_frame(self):
        data, width, height = self._frame(use_app_client=True)
        self.assertEqual((width, height), (64, 48))
        self.assertTrue(data.startswith(b'\xff\xd8'))

    def test_the_guarded_client_alone_would_refuse_it(self):
        # the reason the relay must not use the printer client: loopback is a blocked address there
        from fastapi import HTTPException
        with self.assertRaises(HTTPException) as ctx:
            self._frame(use_app_client=False)
        self.assertEqual(ctx.exception.status_code, 502)


if __name__ == '__main__':
    unittest.main()
