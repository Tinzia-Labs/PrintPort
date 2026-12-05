"""A refused spool update changes nothing: neither the spool record nor its extra fields nor the usage ledger.

Runs the same cases on SQLite and, with PRINTPORT_TEST_PG, on PostgreSQL, through the real application."""
import asyncio
import os
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from services.printport.app import app
from services.printport_inventory import accounting, engine as eng, migrate, usage_guard
from tests.test_inventory_migrate import SEED, upstream_only
from tests.test_native_integration import ENV, WRITE

PG = os.environ.get('PRINTPORT_TEST_PG')


async def _seed(directory: str, target: str) -> None:
    src = f'sqlite+aiosqlite:///{Path(directory) / "src.db"}'
    e = create_async_engine(src)
    async with e.begin() as c:
        await c.run_sync(upstream_only)
        for s in SEED:
            await c.execute(text(s))
    await e.dispose()
    await migrate.copy(src, target)
    e = create_async_engine(target)
    async with e.begin() as c:
        await c.run_sync(lambda conn: eng.set_authority_sync(conn, 'printport', 'atomic update test'))
    await e.dispose()


class _Cases:
    target: str

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.target = self.make_target()
        asyncio.run(_seed(self.dir.name, self.target))
        self.env = patch.dict(os.environ, {**ENV, 'PRINT_INVENTORY_DB_URL': self.target,
                                           'PRINT_DB_PATH': str(Path(self.dir.name) / 'app.sqlite3')})
        self.env.start()
        self.auth = patch('services.printport.app.AuthentikSessionAuthorizer.authorize', new_callable=AsyncMock,
                          return_value={'sub': 'alice', 'groups': ['admins']})
        self.auth.start()

    def tearDown(self):
        self.auth.stop()
        self.env.stop()
        self.drop_target()
        self.dir.cleanup()

    def events(self) -> int:
        async def q():
            e = create_async_engine(self.target)
            async with e.connect() as c:
                n = (await c.execute(text('SELECT count(*) FROM pp_usage_event'))).scalar()
            await e.dispose()
            return n
        return asyncio.run(q())

    def prepare(self, c) -> dict:
        self.assertEqual(c.post('/api/v1/field/spool/note', json={'name': 'Note', 'field_type': 'text'},
                                headers=WRITE).status_code, 200)
        r = c.patch('/api/v1/spool/1001', json={'location': 'Shelf A', 'extra': {'note': '"kept"'},
                                                'last_used': '2020-01-02T03:04:05Z'}, headers=WRITE)
        self.assertEqual(r.status_code, 200, r.text)
        return c.get('/api/v1/spool/1001').json()

    def test_a_refused_weight_correction_rolls_back_fields_and_extra_fields(self):
        with TestClient(app, raise_server_exceptions=False) as c:
            before, events = self.prepare(c), self.events()
            real, calls = usage_guard._spool_numbers, []

            def refuse_on_commit(conn, spool_id, change=None):
                calls.append(change)
                if len(calls) == 2:                  # the correction inside the update's own transaction
                    raise accounting.AccountingError(400, 'Spool has no initial weight; cannot set remaining weight')
                return real(conn, spool_id, change)
            with patch.object(usage_guard, '_spool_numbers', refuse_on_commit):
                r = c.patch('/api/v1/spool/1001', headers=WRITE, json={
                    'location': 'Shelf Z', 'comment': 'changed', 'extra': {'note': '"changed"'}, 'remaining_weight': 100})
            self.assertEqual(r.status_code, 400, r.text)
            self.assertEqual(len(calls), 2)
            self.assertEqual(c.get('/api/v1/spool/1001').json(), before)
            self.assertEqual(self.events(), events)
            # the same edit without the refusal commits everything together, with one correction
            r = c.patch('/api/v1/spool/1001', headers=WRITE, json={
                'location': 'Shelf Z', 'extra': {'note': '"changed"'}, 'remaining_weight': 100})
            self.assertEqual(r.status_code, 200, r.text)
            after = c.get('/api/v1/spool/1001').json()
            self.assertEqual((after['location'], after['extra']['note'], after['remaining_weight']),
                             ('Shelf Z', '"changed"', 100))
            self.assertEqual(self.events(), events + 1)

    def test_the_change_notification_carries_the_corrected_usage_dates(self):
        from services.printport_inventory.core.database import spool as spool_db
        seen = []
        real = spool_db.spool_changed

        async def capture(item, event):
            seen.append((item.used_weight, item.first_used, item.last_used))
            return await real(item, event)
        with TestClient(app, raise_server_exceptions=False) as c:
            self.prepare(c)
            with patch.object(spool_db, 'spool_changed', capture):
                r = c.patch('/api/v1/spool/1001', headers=WRITE, json={'location': 'Shelf Z', 'remaining_weight': 100})
            self.assertEqual(r.status_code, 200, r.text)
            stored = c.get('/api/v1/spool/1001').json()
        self.assertTrue(seen)
        used, first, last = seen[-1]
        self.assertAlmostEqual(used, stored['used_weight'])
        for name, value in (('first_used', first), ('last_used', last)):
            self.assertIsNotNone(value, name)
            self.assertEqual(value.isoformat()[:19], stored[name][:19],
                             f'the notification carried {name} from before the correction')

    def test_a_failure_during_the_correction_commits_nothing(self):
        """Stands in for a process stop between the field update and the correction: nothing may be half saved."""
        with TestClient(app, raise_server_exceptions=False) as c:
            before, events = self.prepare(c), self.events()
            real, calls = usage_guard._spool_numbers, []

            def crash_on_commit(conn, spool_id, change=None):
                calls.append(change)
                if len(calls) == 2:
                    raise RuntimeError('stopped')
                return real(conn, spool_id, change)
            with patch.object(usage_guard, '_spool_numbers', crash_on_commit):
                r = c.patch('/api/v1/spool/1001', headers=WRITE, json={
                    'location': 'Shelf Z', 'extra': {'note': '"changed"'}, 'remaining_weight': 100})
            self.assertGreaterEqual(r.status_code, 500)
            self.assertEqual(c.get('/api/v1/spool/1001').json(), before)
            self.assertEqual(self.events(), events)

    def test_the_inventory_handler_rolls_back_a_refused_update(self):
        """The upstream update assigns fields before it refuses remaining_weight without an initial weight; the
        handler must not let the session commit them (the inventory app called directly, as Printport's guard
        would never forward this body)."""
        from services.printport_inventory.core.api.v1.router import app as v1_app
        with TestClient(app, raise_server_exceptions=False) as c:
            self.prepare(c)
            self.assertEqual(c.patch('/api/v1/spool/1001', json={'initial_weight': None}, headers=WRITE).status_code, 200)
            before = c.get('/api/v1/spool/1001').json()

            async def direct():
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=v1_app), base_url='http://v1') as v1:
                    return (await v1.patch('/spool/1001', json={'price': 5, 'extra': {'note': '"changed"'},
                                                                'remaining_weight': 100})).status_code
            self.assertEqual(c.portal.call(direct), 400)
            self.assertEqual(c.get('/api/v1/spool/1001').json(), before)


class SQLiteSpoolUpdateAtomicTests(_Cases, unittest.TestCase):
    def make_target(self):
        return f'sqlite+aiosqlite:///{Path(self.dir.name) / "inventory.db"}'

    def drop_target(self):
        pass


@unittest.skipUnless(PG, 'PRINTPORT_TEST_PG not set')
class PostgresSpoolUpdateAtomicTests(_Cases, unittest.TestCase):
    def make_target(self):
        self.name = 'pp_atomic_' + uuid.uuid4().hex[:10]

        async def go():
            admin = create_async_engine(PG + '/postgres', isolation_level='AUTOCOMMIT')
            async with admin.connect() as c:
                await c.execute(text(f'CREATE DATABASE {self.name}'))
            await admin.dispose()
        asyncio.run(go())
        return f'{PG}/{self.name}'

    def drop_target(self):
        async def go():
            admin = create_async_engine(PG + '/postgres', isolation_level='AUTOCOMMIT')
            async with admin.connect() as c:
                await c.execute(text(f'DROP DATABASE IF EXISTS {self.name} WITH (FORCE)'))
            await admin.dispose()
        asyncio.run(go())


if __name__ == '__main__':
    unittest.main()
