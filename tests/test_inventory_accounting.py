"""Consumption accounting: duplicates, retries, restarts, cancellations, spool changes,
concurrency and interrupted transactions.

Runs on SQLite by default; set PRINTPORT_TEST_PG=postgresql+asyncpg://user:pw@host:port
(a disposable server, never production) to also run on PostgreSQL with real concurrency.
"""
import asyncio
import os
import tempfile
import unittest
import uuid
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from services.printport_inventory import accounting as acct
from services.printport_inventory import engine as eng
from services.printport_inventory.core.math import weight_from_length

PG = os.environ.get('PRINTPORT_TEST_PG')


class Base:
    url: str

    async def _setup(self, url):
        self.engine = create_async_engine(url)
        async with self.engine.begin() as c:
            await c.run_sync(eng.upgrade_sync)
            await c.execute(text("INSERT INTO vendor (id, registered, name) VALUES (1, CURRENT_TIMESTAMP, 'V')"))
            await c.execute(text("INSERT INTO filament (id, registered, name, vendor_id, material, density, diameter) "
                                 "VALUES (1, CURRENT_TIMESTAMP, 'PLA', 1, 'PLA', 1.24, 1.75)"))
            for sid in (1, 2):
                await c.execute(text('INSERT INTO spool (id, registered, filament_id, initial_weight, used_weight, archived) '
                                     'VALUES (:i, CURRENT_TIMESTAMP, 1, 1000, 0, false)'), {'i': sid})
            await c.run_sync(lambda conn: eng.set_authority_sync(conn, 'printport', 'test'))

    async def used(self, sid=1):
        async with self.engine.connect() as c:
            return (await c.execute(text('SELECT used_weight FROM spool WHERE id = :i'), {'i': sid})).scalar_one()

    async def tx(self, fn, *a, **k):
        async with self.engine.begin() as c:
            return await c.run_sync(lambda conn: fn(conn, *a, **k))

    def uid(self):
        return 'evt-' + uuid.uuid4().hex

    # -- tests ----------------------------------------------------------------------
    async def t_duplicate_record_is_idempotent(self):
        u = self.uid()
        a = await self.tx(acct.record, event_uid=u, spool_id=1, kind='manual', source='person', weight_g=10)
        b = await self.tx(acct.record, event_uid=u, spool_id=1, kind='manual', source='person', weight_g=10)
        assert a['id'] == b['id']
        try:
            await self.tx(acct.record, event_uid=u, spool_id=1, kind='manual', source='person', weight_g=11)
            raise AssertionError('conflict expected')
        except acct.AccountingError as e:
            assert e.status == 409

    async def t_apply_twice_deducts_once(self):
        u = self.uid()
        await self.tx(acct.record, event_uid=u, spool_id=1, kind='manual', source='person', weight_g=25)
        await self.tx(acct.apply, u, actor='alice')
        await self.tx(acct.apply, u, actor='alice')  # retry after lost response
        assert abs(await self.used() - 25) < 1e-9

    async def t_restart_then_retry(self):
        u = self.uid()
        await self.tx(acct.record, event_uid=u, spool_id=1, kind='manual', source='person', weight_g=5)
        await self.tx(acct.apply, u, actor='alice')
        await self.engine.dispose()
        self.engine = create_async_engine(self.url)
        await self.tx(acct.record, event_uid=u, spool_id=1, kind='manual', source='person', weight_g=5)
        await self.tx(acct.apply, u, actor='alice')
        assert abs(await self.used() - 5) < 1e-9

    async def t_interrupted_transaction_leaves_nothing(self):
        u = self.uid()
        await self.tx(acct.record, event_uid=u, spool_id=1, kind='manual', source='person', weight_g=40)
        try:
            async with self.engine.begin() as c:
                await c.run_sync(lambda conn: acct.apply(conn, u, actor='alice'))
                raise RuntimeError('power cut')
        except RuntimeError:
            pass
        assert await self.used() == 0
        async with self.engine.connect() as c:
            state = (await c.execute(text('SELECT state FROM pp_usage_event WHERE event_uid=:u'), {'u': u})).scalar_one()
        assert state == 'proposed'

    async def t_automatic_requires_person(self):
        u = self.uid()
        await self.tx(acct.record, event_uid=u, spool_id=1, kind='print', source='printer', length_mm=1000)
        try:
            await self.tx(acct.apply, u, actor='system')
            raise AssertionError('automatic deduction must be refused')
        except acct.AccountingError as e:
            assert e.status == 403
        assert await self.used() == 0
        await self.tx(acct.apply, u, actor='alice')
        expected = weight_from_length(length=1000, diameter=1.75, density=1.24)
        assert abs(await self.used() - expected) < 1e-9

    async def t_cancelled_or_failed_print_is_rejected_without_deduction(self):
        u = self.uid()
        await self.tx(acct.record, event_uid=u, spool_id=1, kind='print', source='printer', length_mm=500,
                       data={'status': 'cancelled'})
        await self.tx(acct.reject, u, actor='alice')
        await self.tx(acct.reject, u, actor='alice')
        try:
            await self.tx(acct.apply, u, actor='alice')
            raise AssertionError('rejected events cannot be applied')
        except acct.AccountingError as e:
            assert e.status == 409
        assert await self.used() == 0

    async def t_spool_change_mid_print(self):
        job = self.uid()
        a, b = f'{job}:1', f'{job}:2'
        await self.tx(acct.record, event_uid=a, spool_id=1, kind='print', source='printer', weight_g=12)
        await self.tx(acct.record, event_uid=b, spool_id=2, kind='print', source='printer', weight_g=30)
        await self.tx(acct.apply, a, actor='alice')
        await self.tx(acct.apply, b, actor='alice')
        assert abs(await self.used(1) - 12) < 1e-9 and abs(await self.used(2) - 30) < 1e-9

    async def t_reverse_once_and_floor_at_zero(self):
        u = self.uid()
        await self.tx(acct.record, event_uid=u, spool_id=1, kind='manual', source='person', weight_g=50)
        await self.tx(acct.apply, u, actor='alice')
        await self.tx(acct.reverse, u, actor='alice')
        await self.tx(acct.reverse, u, actor='alice')
        assert abs(await self.used()) < 1e-9
        c = self.uid()
        await self.tx(acct.record, event_uid=c, spool_id=1, kind='correction', source='person', weight_g=-999)
        await self.tx(acct.apply, c, actor='alice')
        assert await self.used() == 0

    async def _applied(self, uid, grams=10):
        await self.tx(acct.record, event_uid=uid, spool_id=1, kind='manual', source='person', weight_g=grams)
        await self.tx(acct.apply, uid, actor='alice')
        return (await self.tx(lambda c: acct._event(c, uid)))['id']

    async def _legacy_reversal(self, name, reverses_id, grams):
        """A reversal written by the earlier naming scheme ('reverse:' + the event uid)."""
        async with self.engine.begin() as c:
            await c.execute(text(
                "INSERT INTO pp_usage_event (event_uid, spool_id, kind, weight_g, state, reverses_id, applied_at, "
                "source, data, created_at) VALUES (:u, 1, 'correction', :w, 'applied', :r, 0, 'reversal', '{}', 0)"),
                {'u': name, 'w': -grams, 'r': reverses_id})
            await c.execute(text("UPDATE pp_usage_event SET state = 'reversed' WHERE id = :r"), {'r': reverses_id})
            await c.execute(text('UPDATE spool SET used_weight = used_weight - :g WHERE id = 1'), {'g': grams})

    async def t_reversal_names_never_collide_with_older_reversals(self):
        # an older reversal named after an event uid made of digits equals "reverse:" + another event's row id
        target = await self._applied(self.uid(), 20)
        legacy_uid = f'{target:08d}'                     # a valid client uid that looks like a row id
        legacy = await self._applied(legacy_uid, 5)
        await self._legacy_reversal(f'reverse:{target}', legacy, 5)
        used = await self.used()
        target_uid = (await self.tx(lambda c: c.execute(text('SELECT event_uid FROM pp_usage_event WHERE id = :i'),
                                                        {'i': target}).scalar_one()))
        rev = await self.tx(acct.reverse, target_uid, actor='alice')       # no 409
        assert rev['reverses_id'] == target and rev['event_uid'] != f'reverse:{target}'
        assert abs(await self.used() - (used - 20)) < 1e-9

    async def t_long_uids_with_a_shared_prefix_get_separate_reversals(self):
        prefix = 'evt-' + 'x' * 120
        a, b = prefix + '-aaa', prefix + '-bbb'
        await self._applied(a[:128], 7)
        await self._applied(b[:128], 9)
        ra = await self.tx(acct.reverse, a[:128], actor='alice')
        rb = await self.tx(acct.reverse, b[:128], actor='alice')
        assert ra['event_uid'] != rb['event_uid'] and ra['reverses_id'] != rb['reverses_id']
        assert abs(await self.used()) < 1e-9

    async def t_retry_returns_an_older_reversal(self):
        uid = self.uid()
        eid = await self._applied(uid, 12)
        await self._legacy_reversal(f'reverse:{uid}', eid, 12)
        used = await self.used()
        again = await self.tx(acct.reverse, uid, actor='alice')
        assert again['event_uid'] == f'reverse:{uid}'                     # the existing one, nothing new
        assert abs(await self.used() - used) < 1e-9
        n = await self.tx(lambda c: c.execute(text('SELECT count(*) FROM pp_usage_event WHERE reverses_id = :r'),
                                              {'r': eid}).scalar_one())
        assert n == 1

    async def t_shadow_refuses(self):
        await self.tx(lambda conn: eng.set_authority_sync(conn, 'shadow', 'test'))
        u = self.uid()
        await self.tx(acct.record, event_uid=u, spool_id=1, kind='manual', source='person', weight_g=1)
        try:
            await self.tx(acct.apply, u, actor='alice')
            raise AssertionError('shadow must refuse')
        except acct.AccountingError as e:
            assert e.status == 423

    async def t_invalid_input(self):
        for kw in [dict(event_uid='short', spool_id=1, kind='manual', source='p', weight_g=1),
                   dict(event_uid=self.uid(), spool_id=1, kind='manual', source='p', weight_g=float('nan')),
                   dict(event_uid=self.uid(), spool_id=1, kind='manual', source='p', weight_g=-3),
                   dict(event_uid=self.uid(), spool_id=1, kind='manual', source='p', weight_g=1, length_mm=2),
                   dict(event_uid=self.uid(), spool_id=999, kind='manual', source='p', weight_g=1)]:
            try:
                await self.tx(acct.record, **kw)
                raise AssertionError(f'accepted {kw}')
            except acct.AccountingError:
                pass

    async def t_concurrent_apply_and_record(self):
        u = self.uid()
        results = await asyncio.gather(*[self.tx(acct.record, event_uid=u, spool_id=1, kind='manual', source='person',
                                                  weight_g=7) for _ in range(8)], return_exceptions=True)
        assert all(not isinstance(r, Exception) for r in results), results
        results = await asyncio.gather(*[self.tx(acct.apply, u, actor='alice') for _ in range(8)], return_exceptions=True)
        assert all(not isinstance(r, Exception) for r in results), results
        assert abs(await self.used() - 7) < 1e-9
        async with self.engine.connect() as c:
            n = (await c.execute(text('SELECT COUNT(*) FROM pp_usage_event WHERE event_uid=:u'), {'u': u})).scalar_one()
        assert n == 1


TESTS = [n for n in dir(Base) if n.startswith('t_')]


class SqliteAccounting(unittest.TestCase, Base):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.url = f'sqlite+aiosqlite:///{Path(self.dir.name) / "a.db"}'

    def tearDown(self):
        self.dir.cleanup()


@unittest.skipUnless(PG, 'set PRINTPORT_TEST_PG to a disposable PostgreSQL server')
class PostgresAccounting(unittest.TestCase, Base):
    def setUp(self):
        self.db = 'acct_' + uuid.uuid4().hex[:10]
        admin = create_async_engine(PG + '/postgres', isolation_level='AUTOCOMMIT')

        async def create():
            async with admin.connect() as c:
                await c.execute(text(f'CREATE DATABASE {self.db}'))
            await admin.dispose()
        asyncio.run(create())
        self.url = f'{PG}/{self.db}'

    def tearDown(self):
        admin = create_async_engine(PG + '/postgres', isolation_level='AUTOCOMMIT')

        async def drop():
            async with admin.connect() as c:
                await c.execute(text(f'DROP DATABASE IF EXISTS {self.db} WITH (FORCE)'))
            await admin.dispose()
        asyncio.run(drop())


def _make(name):
    def test(self):
        async def go():
            await self._setup(self.url)
            try:
                if name == 't_concurrent_apply_and_record' and self.url.startswith('sqlite'):
                    return  # SQLite serialises writers; concurrency is exercised on PostgreSQL
                await getattr(self, name)()
            finally:
                await self.engine.dispose()
        asyncio.run(go())
    return test


for _name in TESTS:
    setattr(SqliteAccounting, 'test_' + _name[2:], _make(_name))
    setattr(PostgresAccounting, 'test_' + _name[2:], _make(_name))

if __name__ == '__main__':
    unittest.main()
