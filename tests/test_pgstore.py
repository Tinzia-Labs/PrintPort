"""Application state in the Printport PostgreSQL database (needs PRINTPORT_TEST_PG)."""
import asyncio
import os
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import AsyncMock, patch

from cryptography.fernet import Fernet
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from services.printport_inventory import engine as eng
from services.printport.pgstore import PgStore, import_sqlite, translate
from services.printport.store import Store, StoreError

PG = os.environ.get('PRINTPORT_TEST_PG')


def make_database() -> str:
    name = 'pp_store_' + uuid.uuid4().hex[:10]

    async def go():
        admin = create_async_engine(PG + '/postgres', isolation_level='AUTOCOMMIT')
        async with admin.connect() as c:
            await c.execute(text(f'CREATE DATABASE {name}'))
        await admin.dispose()
        e = create_async_engine(f'{PG}/{name}')
        await eng.upgrade(e)
        async with e.begin() as c:
            await c.execute(text("INSERT INTO vendor (id, registered, name) VALUES (1, now(), 'V')"))
            await c.execute(text("INSERT INTO filament (id, registered, name, vendor_id, density, diameter, material) "
                                 "VALUES (5, now(), 'PLA Red', 1, 1.24, 1.75, 'PLA')"))
        await e.dispose()
    asyncio.run(go())
    return f'{PG}/{name}'


def drop_database(url: str) -> None:
    async def go():
        admin = create_async_engine(PG + '/postgres', isolation_level='AUTOCOMMIT')
        async with admin.connect() as c:
            await c.execute(text(f'DROP DATABASE IF EXISTS {url.rsplit("/", 1)[1]} WITH (FORCE)'))
        await admin.dispose()
    asyncio.run(go())


class TranslateTests(unittest.TestCase):
    def test_tables_not_columns(self):
        self.assertEqual(translate('INSERT INTO label_templates (name, settings) VALUES (?,?)'),
                         'INSERT INTO pp_label_template (name, settings) VALUES (%s,%s)')
        self.assertEqual(translate('SELECT key FROM settings WHERE x LIKE ?'), 'SELECT key FROM pp_setting WHERE x LIKE %s')
        self.assertEqual(translate('INSERT OR IGNORE INTO barcodes (code) VALUES (?)'),
                         'INSERT INTO pp_barcode (code) VALUES (%s) ON CONFLICT DO NOTHING')


@unittest.skipUnless(PG, 'PRINTPORT_TEST_PG not set')
class PgStoreTests(unittest.TestCase):
    def setUp(self):
        self.url = make_database()
        self.dir = tempfile.TemporaryDirectory()
        self.key = Path(self.dir.name) / 'secret.key'
        self.key.write_bytes(Fernet.generate_key())
        self.store = PgStore(self.url.replace('postgresql+asyncpg', 'postgresql+psycopg'), self.key)

    def tearDown(self):
        self.store.close()
        self.dir.cleanup()
        drop_database(self.url)

    def test_crud_settings_secrets_barcodes(self):
        s = self.store
        self.assertEqual(s.put_settings({'units': 'metric', 'n': 3}, 'alice'), {'units': 'metric', 'n': 3})
        self.assertEqual(s.put_preferences('alice', {'theme': 'dark'}), {'theme': 'dark'})
        p = s.insert('printers', {'name': 'K2', 'adapter': 'creality-k2', 'address': 'http://x', 'hostname': 'K2-1',
                                  'config': {'a': 1}, 'feeders': [{'kind': 'creality-cfs'}], 'capabilities': {},
                                  'enabled': 1}, 'alice')
        self.assertEqual((p['config'], p['enabled'], p['feeders']), ({'a': 1}, True, [{'kind': 'creality-cfs'}]))
        self.assertEqual(s.update('printers', p['id'], {'name': 'K2 Combo'}, 'alice')['name'], 'K2 Combo')
        self.assertEqual([r['name'] for r in s.list('printers', order='name')], ['K2 Combo'])
        t = s.insert('label_templates', {'name': 'Small', 'settings': {'w': 50}, 'is_default': False}, 'alice')
        self.assertEqual(s.get('label_templates', t['id'])['settings'], {'w': 50})
        self.assertTrue(s.delete('label_templates', t['id'], 'alice'))
        s.set_secret('ai.openai', 'sk-test-value', 'alice')
        self.assertTrue(s.has_secret('ai.openai'))
        self.assertEqual(s.reveal_secret('ai.openai'), 'sk-test-value')
        raw = s.one('SELECT ciphertext FROM secrets WHERE name=?', ('ai.openai',))['ciphertext']
        self.assertNotIn(b'sk-test-value', bytes(raw))
        self.assertEqual(s.associate_filament_barcode('4006381333931', 5, 'test', 'EAN13', 'alice')['filament_id'], 5)
        with self.assertRaises(StoreError):
            s.associate_filament_barcode('4006381333931', 6, 'test', None, 'alice')
        with self.assertRaises(StoreError):
            s.insert('secrets', {'name': 'x'})
        self.assertGreater(s.stats()['counts']['audit'], 4)

    def test_an_empty_store_is_a_placeholder_and_never_blocks_a_later_import(self):
        old = Store(Path(self.dir.name) / 'placeholder.sqlite3', self.key)     # created empty, as on a fresh install
        self.assertEqual(import_sqlite(old, self.store), {'skipped': 'empty'})
        self.assertIsNone(self.store.one("SELECT 1 AS x FROM settings WHERE key='_imported_sqlite'"))
        old.put_settings({'units': 'metric'}, 'a')                              # a store with data, on a later start
        self.assertNotIn('skipped', import_sqlite(old, self.store))
        self.assertEqual(self.store.get_settings(), {'units': 'metric'})
        self.assertEqual(import_sqlite(old, self.store), {'skipped': True})

    def test_import_from_sqlite_is_idempotent_and_merges_printers(self):
        old = Store(Path(self.dir.name) / 'old.sqlite3', self.key)
        old.insert('printers', {'name': 'Creality K2 Combo', 'manufacturer': 'Creality', 'model': 'K2 Combo',
                                'hostname': 'K2-A1B2', 'address': 'K2-A1B2', 'adapter': 'tinzia-cfs',
                                'feeders': [{'kind': 'creality-cfs', 'units': 1}]}, 'system')
        old.insert('printers', {'name': 'Other', 'hostname': 'other', 'address': 'other', 'adapter': 'manual'}, 'a')
        old.insert('label_templates', {'name': 'T', 'settings': {'w': 1}}, 'a')
        old.put_settings({'units': 'metric'}, 'a')
        old.set_secret('ai.key', 'value-123', 'a')
        self.store.insert('printers', {'name': 'native', 'adapter': 'creality-k2', 'address': 'http://192.0.2.1:7125',
                                       'hostname': 'K2-A1B2', 'config': {}, 'capabilities': {}}, 'system')
        first = import_sqlite(old, self.store)
        self.assertEqual((first['printers_merged'], first['printers'], first['label_templates']), (1, 1, 1))
        self.assertEqual(import_sqlite(old, self.store), {'skipped': True})
        names = sorted(r['name'] for r in self.store.list('printers', order='name'))
        self.assertEqual(names, ['Creality K2 Combo', 'Other'], 'native printer kept, renamed, never duplicated')
        merged = self.store.one('SELECT * FROM printers WHERE hostname=?', ('K2-A1B2',))
        self.assertEqual((merged['adapter'], merged['feeders']), ('creality-k2', [{'kind': 'creality-cfs', 'units': 1}]))
        self.assertEqual(self.store.get_settings(), {'units': 'metric'})
        self.assertEqual(self.store.reveal_secret('ai.key'), 'value-123')
        old.close()

    def test_interrupted_import_can_be_retried(self):
        from unittest.mock import patch as _patch
        old = Store(Path(self.dir.name) / 'old2.sqlite3', self.key)
        old.insert('printers', {'name': 'No host', 'adapter': 'manual'}, 'a')
        old.insert('label_templates', {'name': 'T', 'settings': {'w': 1}}, 'a')
        from services.printport import pgstore
        real, calls = pgstore._bools, []

        def after_the_printer(values):        # the printer row commits, then the import stops at the next table
            calls.append(1)
            if len(calls) > 1:
                raise RuntimeError('interrupted')
            return real(values)
        with _patch('services.printport.pgstore._bools', side_effect=after_the_printer), self.assertRaises(RuntimeError):
            import_sqlite(old, self.store)
        self.assertEqual([r['name'] for r in self.store.list('printers', order='name')], ['No host'],
                         'the printer was committed before the interruption')
        self.assertEqual(self.store.list('label_templates', order='name'), [])
        import_sqlite(old, self.store)        # the retry skips the committed printer (known_ids) and finishes the rest
        self.assertEqual([r['name'] for r in self.store.list('printers', order='name')], ['No host'])
        self.assertEqual(len(self.store.list('label_templates', order='name')), 1)
        old.close()

    def test_app_uses_postgres_store(self):
        from fastapi.testclient import TestClient
        from services.printport.app import app
        from tests.test_native_integration import ENV, WRITE
        env = {**ENV, 'PRINT_INVENTORY_DB_URL': self.url, 'PRINT_SECRET_KEY_FILE': str(self.key),
               'PRINT_DB_PATH': str(Path(self.dir.name) / 'none.sqlite3')}
        with patch.dict(os.environ, env), patch('services.printport.app.AuthentikSessionAuthorizer.authorize',
                                                new_callable=AsyncMock, return_value={'sub': 'alice'}), TestClient(app) as c:
            self.assertEqual(c.get('/api/storage/status').json()['backend'], 'postgresql')
            self.assertEqual(c.put('/api/settings', json={'units': 'imperial'}, headers=WRITE).status_code, 200)
        with patch.dict(os.environ, env), patch('services.printport.app.AuthentikSessionAuthorizer.authorize',
                                                new_callable=AsyncMock, return_value={'sub': 'alice'}), TestClient(app) as c:
            self.assertEqual(c.get('/api/settings').json()['settings'], {'units': 'imperial'}, 'persisted across restart')

    def test_startup_with_a_data_directory_imports_a_store_populated_after_an_empty_first_start(self):
        """The real startup path: PRINTPORT_DATA_DIR set, PRINT_DB_PATH unset. The first start finds an empty
        store and must not mark it imported; a store populated afterwards is imported on the next start."""
        from fastapi.testclient import TestClient
        from services.printport.app import app
        from tests.test_native_integration import ENV
        data = Path(self.dir.name) / 'data'
        env = {k: v for k, v in {**ENV, 'PRINT_INVENTORY_DB_URL': self.url, 'PRINT_SECRET_KEY_FILE': str(self.key),
                                 'PRINTPORT_DATA_DIR': str(data)}.items() if k != 'PRINT_DB_PATH'}

        def start():
            with patch.dict(os.environ, env), patch('services.printport.app.AuthentikSessionAuthorizer.authorize',
                                                    new_callable=AsyncMock, return_value={'sub': 'alice'}):
                os.environ.pop('PRINT_DB_PATH', None)
                with TestClient(app) as c:
                    return c.get('/api/settings').json()['settings']
        self.assertEqual(start(), {})
        sqlite = data / 'db' / 'printport.sqlite3'
        self.assertTrue(sqlite.exists(), 'the data-directory store was not the one opened')
        old = Store(sqlite, self.key)
        old.put_settings({'units': 'imperial'}, 'a')
        old.close()
        self.assertEqual(start(), {'units': 'imperial'}, 'the populated store was not imported on restart')


if __name__ == '__main__':
    unittest.main()
