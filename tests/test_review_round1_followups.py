"""Regression tests for the first-round review findings that were still open at the eighth round."""
import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
from fastapi import HTTPException
from sqlalchemy.ext.asyncio import create_async_engine

from services.printport import api_hardware, profilebundle, profilegen as pg, slotstate
from services.printport_inventory import schema
from services.printport_printers import environment as envmod


class MaintenanceEntryLookupTests(unittest.TestCase):
    def test_a_backdated_entry_is_found_behind_newer_entries(self):
        async def go():
            with tempfile.TemporaryDirectory() as d:
                engine = create_async_engine(f'sqlite+aiosqlite:///{Path(d) / "e.db"}')
                try:
                    async with engine.begin() as c:
                        await c.run_sync(schema.metadata.create_all)
                    old = await envmod.add_maintenance(engine, 'k2', 'u0', 'CFS-1', 'replaced', 'old', 'a', 1000.0)
                    for i in range(3):          # newer entries, some for another unit of the same printer
                        await envmod.add_maintenance(engine, 'k2', f'u{i % 2}', 'CFS', 'replaced', None, 'a', 2000.0 + i)
                    newest = await envmod.maintenance_log(engine, 'k2', 'u0', 1)
                    self.assertNotEqual(newest[0]['id'], old)           # what a capped newest-first read returns
                    one = await envmod.maintenance_log(engine, 'k2', 'u0', 1, entry_id=old)
                    self.assertEqual([e['id'] for e in one], [old])
                finally:
                    await engine.dispose()
        asyncio.run(go())


class NativeStartTests(unittest.TestCase):
    def test_a_failed_upgrade_disposes_the_engine(self):
        from services.printport import native
        engine = AsyncMock()
        n = native.Native.__new__(native.Native)
        n.mount = type('M', (), {'state': None, 'app': None})()
        n.engine = None
        with patch('services.printport_inventory.app.build', return_value=(object(), object(), engine)), \
                patch('services.printport_inventory.engine.upgrade', AsyncMock(side_effect=RuntimeError('boom'))):
            with self.assertRaises(RuntimeError):
                asyncio.run(n.start('sqlite+aiosqlite://'))
        self.assertEqual(n.mount.state, 'failed')
        engine.dispose.assert_awaited_once()


class InventoryReadTests(unittest.TestCase):
    def test_an_unreadable_inventory_answer_is_a_typed_error(self):
        from services.printport.spoolman_writer import SpoolmanWriter, SpoolmanWriteError
        transport = httpx.MockTransport(lambda req: httpx.Response(200, text='<html>proxy page</html>'))

        async def go():
            async with httpx.AsyncClient(transport=transport) as client:
                w = SpoolmanWriter.__new__(SpoolmanWriter)
                w.client, w.base = client, 'http://inventory.invalid/api/v1'
                with self.assertRaises(SpoolmanWriteError) as ctx:
                    await w._get('/filament/1')
                self.assertEqual(ctx.exception.status, 502)
        asyncio.run(go())


class PrinterIdentityTests(unittest.TestCase):
    def test_no_identity_when_the_insert_fails_and_nothing_exists(self):
        from services.printport import api_store

        class Db:
            def one(self, *a):
                return None

            def insert(self, *a, **kw):
                raise RuntimeError('disk full')
        out = api_store.printer_identity(Db(), {'id': 'k2.invalid', 'model': 'K2'})
        self.assertEqual(out, {})


class ValidationTests(unittest.TestCase):
    def test_an_overflowing_anchor_is_a_400(self):
        with self.assertRaises(HTTPException) as ctx:
            api_hardware._anchors([{'x': 10 ** 400, 'y': 0.5}])
        self.assertEqual(ctx.exception.status_code, 400)

    def test_a_verified_zero_bed_maximum_is_respected(self):
        ctx = {'material': 'PLA', 'spec': {'bed_temp_min': 0, 'bed_temp_max': 0}}
        status, msgs, _ = pg.check('filament', 'bed_temp', 60, ctx, {})
        self.assertEqual(status, 'rejected', msgs)

    def test_an_object_enum_value_is_ignored_not_an_error(self):
        out = pg.parse_preset(b'{"type": "process", "name": "P", "from": "User", "seam_position": {"x": 1}}', 'orcaslicer')
        self.assertNotIn('seam_position', out.get('settings', {}))

    def test_the_readme_does_not_promise_exact_write_back_across_slicers(self):
        text = profilebundle.readme('orcaslicer', {'exported_at': 'now', 'profiles': [], 'compatibility': [], 'corrections': []})
        self.assertNotIn('written back exactly', text)
        self.assertIn('except where a correction listed above was approved', text)


class SlotStateTests(unittest.TestCase):
    def test_an_offline_slot_does_not_report_its_last_reading_as_current(self):
        slot = {'label': '1A', 'state': 'loaded', 'presence': 'present', 'sensor': 'detected'}
        for kw in ({'unit_connected': False}, {'fresh': False}):
            r = slotstate.classify(slot, None, **kw)
            self.assertEqual((r.get('presence'), r.get('sensor')), ('unknown', 'unknown'), kw)
        r = slotstate.classify(slot, None)
        self.assertEqual((r.get('presence'), r.get('sensor')), ('present', 'detected'))


if __name__ == '__main__':
    unittest.main()
