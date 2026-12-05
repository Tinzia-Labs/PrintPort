import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
from fastapi.testclient import TestClient
from services.printport.app import app as preview

ENV = {'PRINT_SPOOLMAN_URL':'http://spool.fixture', 'PRINT_CFS_URL':'http://cfs.fixture',
       'PRINT_PUBLIC_ORIGIN':'https://print.example',
       'PRINT_AUTHENTIK_SESSION_URL':'https://auth.example/outpost.goauthentik.io/auth/traefik',
       'PRINT_ADMIN_GROUP':'admins'}


def _native_db(directory, jobs):
    import asyncio
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import create_async_engine
    from services.printport_inventory import engine as eng
    url = f'sqlite+aiosqlite:///{Path(directory) / "native.db"}'

    async def go():
        e = create_async_engine(url)
        await eng.upgrade(e)
        async with e.begin() as c:
            await c.execute(text("INSERT INTO pp_printer (id, name, hostname, address, adapter, capabilities, config, "
                                 "feeders, enabled, created_at, updated_at) VALUES ('p1', 'K2', 'printer-a', 'http://x', "
                                 "'creality-k2', '{}', '{}', '[]', 1, 0, 0)"))
            for j in jobs:
                await c.execute(text('INSERT INTO pp_print_job (printer_id, external_id, filename, status, started_at, '
                                     'finished_at, duration_s, filament_used_mm, source, data, created_at) VALUES '
                                     "('p1', :e, :f, :s, :st, :fi, :d, :u, 'adapter', '{}', 0)"), j)
        await e.dispose()
    asyncio.run(go())
    return url


class PreviewHistoryTests(unittest.TestCase):
    """Print history is served from Printport's own pp_print_job (no external CFS service call)."""

    def test_history_is_authenticated_and_native(self):
        with tempfile.TemporaryDirectory() as d:
            url = _native_db(d, [
                {'e': '1', 'f': '<fixture>', 's': 'completed', 'st': 1700000000, 'fi': 1700003600, 'd': 3600, 'u': 432.1},
                {'e': '2', 'f': None, 's': 'cancelled', 'st': None, 'fi': None, 'd': None, 'u': None}])
            calls = []
            with patch.dict(os.environ, {**ENV, 'PRINT_INVENTORY_DB_URL': url}), \
                    patch('services.printport.app.AuthentikSessionAuthorizer.authorize', new_callable=AsyncMock,
                          return_value={'sub': 'fixture'}), TestClient(preview) as client:
                original = preview.state.client
                preview.state.client = httpx.AsyncClient(transport=httpx.MockTransport(
                    lambda r: calls.append(r.url.path) or httpx.Response(500)))
                rows = client.get('/api/printer/history').json()['events']
                preview.state.client = original
            self.assertEqual(calls, [], 'no external CFS service request')
            self.assertEqual([r['printer_id'] for r in rows], ['printer-a', 'printer-a'])
            self.assertEqual((rows[0]['filament_used_mm'], rows[0]['duration_seconds']), (432.1, 3600))
            self.assertIsNone(rows[1]['filament_used_mm'])
            self.assertNotIn('amount_grams', rows[0])
            with patch.dict(os.environ, {**ENV, 'PRINT_INVENTORY_DB_URL': url}), TestClient(preview) as client:
                self.assertEqual(client.get('/api/printer/history').status_code, 401)

    def test_recent_history_uses_printer_timestamps_before_limit(self):
        with tempfile.TemporaryDirectory() as d:
            url = _native_db(d, [{'e': str(i), 'f': f'job-{i}', 's': 'completed', 'st': None, 'fi': 1000 + i, 'd': None,
                                  'u': None} for i in range(70)])
            with patch.dict(os.environ, {**ENV, 'PRINT_INVENTORY_DB_URL': url}), \
                    patch('services.printport.app.AuthentikSessionAuthorizer.authorize', new_callable=AsyncMock,
                          return_value={'sub': 'fixture'}), TestClient(preview) as client:
                events = client.get('/api/printer/history').json()['events']
            self.assertEqual(len(events), 50)
            self.assertEqual((events[0]['job'], events[-1]['job']), ('job-69', 'job-20'))
