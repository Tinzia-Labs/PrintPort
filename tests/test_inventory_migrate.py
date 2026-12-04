"""Migration utility on synthetic data covering fields production does not use yet."""
import asyncio
import tempfile
import unittest
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from services.printport_inventory import engine as eng
from services.printport_inventory import migrate


async def _exec(url, *statements):
    e = create_async_engine(url)
    async with e.begin() as c:
        for s in statements:
            await c.execute(text(s))
    await e.dispose()


async def _scalar(url, sql):
    e = create_async_engine(url)
    async with e.connect() as c:
        v = (await c.execute(text(sql))).scalar_one()
    await e.dispose()
    return v


def upstream_only(conn):
    from alembic import command
    command.upgrade(eng.alembic_config(connection=conn), 'head')


SEED = [
    "INSERT INTO vendor (id, registered, name, empty_spool_weight, external_id, comment) VALUES "
    "(7, '2024-01-02 03:04:05', 'Prusament', 193.0, 'prusament', 'vendor note')",
    "INSERT INTO filament (id, registered, name, vendor_id, material, price, density, diameter, weight, spool_weight, "
    "article_number, settings_extruder_temp, settings_bed_temp, color_hex, multi_color_hexes, multi_color_direction, external_id) "
    "VALUES (42, '2024-02-03 04:05:06', 'PETG Galaxy Black', 7, 'PETG', 29.99, 1.27, 1.75, 1000, 193, 'PG-GB', 250, 85, "
    "'1A1A1A', '1A1A1A,FFFFFF', 'coaxial', 'prusament_petg_galaxy_black')",
    "INSERT INTO spool (id, registered, first_used, last_used, filament_id, price, initial_weight, spool_weight, "
    "used_weight, location, lot_nr, comment, archived) VALUES "
    "(1001, '2024-03-01 10:00:00', '2024-03-05 11:00:00', '2024-04-01 12:30:00', 42, 31.5, 1000, 193, 412.25, "
    "'Dry box', 'LOT-9', 'half used', 0)",
    "INSERT INTO spool (id, registered, filament_id, initial_weight, used_weight, archived) VALUES "
    "(1002, '2024-03-02 10:00:00', 42, 1000, 1000, 1)",
    "INSERT INTO vendor_field (vendor_id, key, value) VALUES (7, 'country', '\"CZ\"')",
    "INSERT INTO filament_field (filament_id, key, value) VALUES (42, 'td', '3.2')",
    "INSERT INTO spool_field (spool_id, key, value) VALUES (1001, 'dried', 'true')",
    "INSERT INTO setting (key, value, last_updated) VALUES ('currency', '\"EUR\"', '2024-01-01 00:00:00')",
]


class MigrateSqliteTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.src = f'sqlite+aiosqlite:///{Path(self.dir.name) / "src.db"}'
        self.dst = f'sqlite+aiosqlite:///{Path(self.dir.name) / "dst.db"}'

        async def prep():
            e = create_async_engine(self.src)
            async with e.begin() as c:
                await c.run_sync(upstream_only)
                for s in SEED:
                    await c.execute(text(s))
                await c.execute(text("INSERT INTO tag (id, uid, target_type, spool_id, format, added) "
                                     "VALUES (5, '04A1B2C3D4E5F6', 'spool', 1001, 'ntag215', '2024-03-01 10:00:00')"))
            await e.dispose()
        asyncio.run(prep())

    def tearDown(self):
        self.dir.cleanup()

    def test_copy_preserves_everything_and_reconciles(self):
        out = asyncio.run(migrate.copy(self.src, self.dst))
        self.assertEqual(out['counts']['spool'], 2)
        self.assertEqual(out['counts']['spool_field'], 1)
        result = asyncio.run(migrate.reconcile(self.src, self.dst))
        self.assertTrue(result['ok'], result['problems'])
        self.assertEqual(result['source_fingerprint'], result['target_fingerprint'])
        self.assertEqual(asyncio.run(_scalar(self.dst, 'SELECT used_weight FROM spool WHERE id=1001')), 412.25)
        self.assertEqual(asyncio.run(_scalar(self.dst, 'SELECT archived FROM spool WHERE id=1002')), 1)
        self.assertEqual(asyncio.run(_scalar(self.dst, "SELECT value FROM spool_field WHERE spool_id=1001")), 'true')
        self.assertEqual(asyncio.run(_scalar(self.dst, 'SELECT spool_id FROM tag WHERE id=5')), 1001)
        self.assertEqual(asyncio.run(_scalar(self.dst, 'SELECT mode FROM pp_authority')), 'shadow')

    def test_reconcile_detects_field_drift(self):
        asyncio.run(migrate.copy(self.src, self.dst))
        asyncio.run(_exec(self.src, "UPDATE spool SET location='Moved' WHERE id=1001"))
        result = asyncio.run(migrate.reconcile(self.src, self.dst))
        self.assertFalse(result['ok'])
        self.assertTrue(any('spool[1001].location' in p for p in result['problems']))

    def test_refuses_to_overwrite_record_of_authority(self):
        asyncio.run(migrate.copy(self.src, self.dst))
        e = create_async_engine(self.dst)

        async def promote():
            async with e.begin() as c:
                await c.run_sync(lambda conn: eng.set_authority_sync(conn, 'printport', 'cutover test'))
            await e.dispose()
        asyncio.run(promote())
        with self.assertRaises(migrate.MigrationError):
            asyncio.run(migrate.copy(self.src, self.dst, resync=True))

    def test_refuses_unsupported_source_schema(self):
        asyncio.run(_exec(self.src, "UPDATE alembic_version SET version_num='deadbeef'"))
        with self.assertRaises(migrate.MigrationError):
            asyncio.run(migrate.copy(self.src, self.dst))

    def test_failed_reconcile_commits_nothing(self):
        original = migrate.reconcile_data
        migrate.reconcile_data = lambda a, b: ['forced mismatch']
        try:
            with self.assertRaises(migrate.MigrationError):
                asyncio.run(migrate.copy(self.src, self.dst))
        finally:
            migrate.reconcile_data = original
        async def count():
            e = create_async_engine(self.dst)
            async with e.connect() as c:
                exists = (await c.execute(text("SELECT COUNT(*) FROM sqlite_master WHERE name='spool'"))).scalar_one()
                n = (await c.execute(text('SELECT COUNT(*) FROM spool'))).scalar_one() if exists else 0
            await e.dispose()
            return n
        self.assertEqual(asyncio.run(count()), 0)


if __name__ == '__main__':
    unittest.main()
