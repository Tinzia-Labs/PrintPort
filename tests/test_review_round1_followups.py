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


class FallbackAuditLogPrivacyTests(unittest.TestCase):
    """The log written when an audit record cannot be stored never carries credentials, user names, e-mail or IP
    addresses, URLs or the exception message."""

    def _logged(self, actor, detail, error='db at 10.0.0.5 refused user alice@example.com'):
        from types import SimpleNamespace
        from services.printport import api_products

        def broken(*a):
            raise RuntimeError(error)
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(store=SimpleNamespace(audit=broken))))
        with self.assertLogs('printport', 'ERROR') as logs:
            api_products._record_audit(request, (actor, 'product.spec.replace', 7, detail))
        return '\n'.join(logs.output)

    def test_sensitive_values_are_not_logged(self):
        text = self._logged('authentik:alice@example.com', {
            'fields': ['density'], 'before': {'density': 1.24}, 'api_key': 'sk-live-123', 'token': 'abc',
            'nested': {'password': 'hunter2', 'session_cookie': 'pp=1'},
            'source': 'https://user:pw@example.com/sheet.pdf?sig=xyz', 'note': 'from 10.20.30.40 and fd00::12',
            'contact': 'bob@example.org'})
        for leak in ('alice', 'example.com', 'sk-live-123', 'hunter2', 'pp=1', 'user:pw', 'sig=xyz', '10.20.30.40',
                     'fd00::12', 'bob@example.org', '10.0.0.5', '"abc"'):
            self.assertNotIn(leak, text)
        self.assertIn('"actor": "authentik-', text)            # kind and a reference, not the name
        self.assertIn('"before": {"density": 1.24}', text)    # what is needed to restore the change stays
        self.assertIn('"fields": ["density"]', text)
        self.assertIn('(RuntimeError)', text)

    def test_redaction_is_linear_on_long_values(self):
        import time
        from services.printport import api_products
        for value in ('!' * 200000, 'a' * 200000, 'x@' * 100000, 'ab:' * 100000):
            started = time.perf_counter()
            api_products._log_safe(value)
            self.assertLess(time.perf_counter() - started, 0.5, value[:6])
        self.assertEqual(api_products._log_safe('host (10.20.30.40), [fd00::12] and a@b.example.'),
                         'host ([address]), [[address]] and [email]')

    def test_the_actor_reference_is_stable_and_distinct(self):
        from services.printport import api_products
        self.assertEqual(api_products._actor_ref('local:alice'), api_products._actor_ref('local:alice'))
        self.assertNotEqual(api_products._actor_ref('local:alice'), api_products._actor_ref('local:bob'))
        self.assertTrue(api_products._actor_ref('local:alice').startswith('local-'))
        self.assertIsNone(api_products._actor_ref(None))


class WebImportResolverTests(unittest.TestCase):
    def test_a_slow_name_lookup_does_not_block_the_event_loop_or_the_deadline(self):
        import time as _time
        from services.printport import webimport

        def slow_resolve(*a, **kw):
            _time.sleep(1.5)                      # a resolver that hangs longer than the deadline below
            raise OSError('no answer')

        async def go():
            ticks = 0

            async def heartbeat():
                nonlocal ticks
                while True:
                    await asyncio.sleep(0.05)
                    ticks += 1
            beat = asyncio.create_task(heartbeat())
            started = _time.monotonic()
            with patch.object(webimport.socket, 'getaddrinfo', slow_resolve), patch.object(webimport, 'DEADLINE', 0.5):
                with self.assertRaises(webimport.ImportRejected) as ctx:
                    await webimport.fetch('https://shop.example/product')
            elapsed = _time.monotonic() - started
            beat.cancel()
            return ctx.exception.status, elapsed, ticks
        status, elapsed, ticks = asyncio.run(go())
        self.assertEqual(status, 504)             # the deadline applies to the name lookup too
        self.assertLess(elapsed, 1.2)
        self.assertGreaterEqual(ticks, 5)         # other work kept running during the lookup


if __name__ == '__main__':
    unittest.main()
