"""Printport persistent store: migrations, secrets, backup/restore/restart, API guards."""
import json
import os
import sqlite3
import stat
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

from services.printport import store as store_mod
from services.printport.store import SecretsUnavailable, Store, StoreError
from services.printport.api_store import printer_identity
from services.printport.app import app

ORIGIN = 'https://print.example'
ENV = {'PRINT_SPOOLMAN_URL': 'http://spool.fixture', 'PRINT_CFS_URL': 'http://cfs.fixture',
       'PRINT_PUBLIC_ORIGIN': ORIGIN,
       'PRINT_AUTHENTIK_SESSION_URL': 'https://auth.example/outpost.goauthentik.io/auth/traefik',
       'PRINT_ADMIN_GROUP': 'admins'}
WRITE = {'Origin': ORIGIN, 'X-Printport-Request': '1'}


LATEST = max(v for v, _, _ in store_mod.MIGRATIONS)

class StoreTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = Path(self.dir.name) / 'db' / 'printport.sqlite3'
        self.key = Path(self.dir.name) / 'key'
        self.key.write_bytes(store_mod.generate_key())
        self.store = Store(self.path, self.key)

    def tearDown(self):
        self.store.close()
        self.dir.cleanup()

    def test_migrations_are_versioned_and_idempotent(self):
        self.assertEqual(self.store.schema_version(), LATEST)
        self.assertEqual(self.store.migrate(), LATEST)
        self.store.close()
        self.store = Store(self.path, self.key)
        self.assertEqual(self.store.schema_version(), LATEST)

    def test_failed_migration_rolls_back(self):
        bad = store_mod.MIGRATIONS + [(LATEST + 1, 'broken', 'CREATE TABLE extra (id TEXT); INSERT INTO nope VALUES (1);')]
        with self.assertRaises(sqlite3.OperationalError):
            self.store.migrate(bad)
        self.assertEqual(self.store.schema_version(), LATEST)
        self.assertEqual(self.store.query("SELECT name FROM sqlite_master WHERE name='extra'"), [])

    def test_refuses_newer_schema(self):
        self.store._conn.execute("INSERT INTO schema_migrations VALUES (99, 'future', 0)")
        with self.assertRaises(StoreError):
            self.store.migrate()

    def test_settings_preferences_and_audit(self):
        self.store.put_settings({'low_stock_grams': 150, 'units': 'metric'}, 'alice')
        self.assertEqual(self.store.get_settings(), {'low_stock_grams': 150, 'units': 'metric'})
        self.store.put_preferences('alice', {'theme': 'light'})
        self.assertEqual(self.store.get_preferences('alice'), {'theme': 'light'})
        self.assertEqual(self.store.get_preferences('bob'), {})
        audit = self.store.query('SELECT actor, action FROM audit')
        self.assertIn({'actor': 'alice', 'action': 'settings.update'}, audit)

    def test_crud_rejects_unknown_fields_and_tables(self):
        row = self.store.insert('printers', {'name': 'P', 'adapter': 'manual', 'config': {'a': 1}})
        self.assertEqual(row['config'], {'a': 1})
        with self.assertRaises(StoreError):
            self.store.insert('printers', {'name': 'P', 'adapter': 'manual', 'evil': 1})
        with self.assertRaises(StoreError):
            self.store.list('secrets')
        self.assertEqual(self.store.update('printers', row['id'], {'name': 'Q'})['name'], 'Q')
        self.assertIsNone(self.store.update('printers', 'missing', {'name': 'Q'}))

    def test_barcode_association_conflicts(self):
        a = self.store.insert('products', {'name': 'A'})
        b = self.store.insert('products', {'name': 'B'})
        self.store.associate_barcode('0123', a['id'], 'manual', 'ean13', 'x')
        self.assertEqual(self.store.barcode_lookup('0123')['name'], 'A')
        with self.assertRaises(StoreError):
            self.store.associate_barcode('0123', b['id'], 'manual', 'ean13', 'x')

    def test_secrets_encrypted_at_rest_and_never_listed(self):
        self.store.set_secret('ai.openai', 'sk-test-value-123', 'alice')
        self.assertTrue(self.store.has_secret('ai.openai'))
        self.assertEqual(self.store.reveal_secret('ai.openai'), 'sk-test-value-123')
        self.store._conn.execute('PRAGMA wal_checkpoint(TRUNCATE)')
        self.assertNotIn(b'sk-test-value-123', self.path.read_bytes())
        self.assertNotIn('sk-test', json.dumps(self.store.stats()))
        self.assertNotIn('sk-test', json.dumps(self.store.query('SELECT * FROM audit'), default=str))

    def test_secrets_unavailable_without_key(self):
        other = Store(Path(self.dir.name) / 'nokey.sqlite3', Path(self.dir.name) / 'missing-key')
        try:
            self.assertFalse(other.secrets_available)
            with self.assertRaises(SecretsUnavailable):
                other.set_secret('x', 'y', None)
        finally:
            other.close()

    def test_backup_restore_and_restart(self):
        self.store.put_settings({'k': 1}, 'a')
        p = self.store.insert('printers', {'name': 'Before', 'adapter': 'manual'})
        info = self.store.backup(Path(self.dir.name) / 'backups' / 'b1.sqlite3')
        self.assertEqual(info['schema'], LATEST)
        self.assertEqual(len(info['sha256']), 64)
        self.store.put_settings({'k': 2}, 'a')
        self.store.delete('printers', p['id'])
        self.store.restore(info['path'])
        self.assertEqual(self.store.get_settings()['k'], 1)
        self.assertEqual(self.store.get('printers', p['id'])['name'], 'Before')
        self.store.close()
        self.store = Store(self.path, self.key)  # restart
        self.assertEqual(self.store.get_settings()['k'], 1)

    def test_restore_uses_the_literal_file_name(self):
        self.store.put_settings({'k': 'weekly'}, 'a')
        weekly = self.store.backup(Path(self.dir.name) / 'backups' / 'inventory#weekly.sqlite3')
        self.store.put_settings({'k': 'other'}, 'a')
        decoy = self.store.backup(Path(self.dir.name) / 'backups' / 'inventory')   # what '#' would truncate to
        self.assertNotEqual(weekly['path'], decoy['path'])
        self.store.put_settings({'k': 'live'}, 'a')
        self.store.restore(weekly['path'])
        self.assertEqual(self.store.get_settings()['k'], 'weekly')

    def test_failed_commit_never_leaves_the_transaction_open(self):
        self.store._conn.execute('CREATE TABLE fk_parent (id INTEGER PRIMARY KEY)')
        self.store._conn.execute('CREATE TABLE fk_child (p INTEGER REFERENCES fk_parent(id) DEFERRABLE INITIALLY DEFERRED)')
        self.store._conn.execute('PRAGMA foreign_keys = ON')
        with self.assertRaises(sqlite3.IntegrityError):
            with self.store.tx() as c:
                c.execute('INSERT INTO fk_child (p) VALUES (42)')        # fails only at COMMIT
        self.assertFalse(self.store._conn.in_transaction)
        self.assertEqual(self.store.query('SELECT COUNT(*) AS n FROM fk_child')[0]['n'], 0)
        with self.store.tx() as c:                                        # the next write works
            c.execute('INSERT INTO fk_parent (id) VALUES (1)')

    def test_failed_upgrade_of_an_old_backup_leaves_the_live_data(self):
        from services.printport.store import SCHEMA_VERSION_TABLE
        self.store.put_settings({'k': 'old'}, 'a')
        old = self.store.backup(Path(self.dir.name) / 'backups' / 'old.sqlite3')['path']
        c = sqlite3.connect(old)                  # an older backup whose upgrade fails (latest step re-runs and breaks)
        c.execute(f'DELETE FROM {SCHEMA_VERSION_TABLE} WHERE version = ?', (LATEST,))
        c.commit(); c.close()
        self.store.put_settings({'k': 'live'}, 'a')
        with self.assertRaises(StoreError):
            self.store.restore(old)
        self.assertEqual(self.store.get_settings()['k'], 'live')
        self.assertEqual(self.store.schema_version(), LATEST)
        # staged copies live beside the store file
        self.assertFalse([p for p in Path(self.store.path).parent.iterdir() if p.name.startswith('.restore-')])

    def test_restore_rejects_corrupt_backup(self):
        bad = Path(self.dir.name) / 'corrupt.sqlite3'
        bad.write_bytes(b'not a database' * 100)
        with self.assertRaises((StoreError, sqlite3.DatabaseError)):
            self.store.restore(bad)
        self.assertEqual(self.store.schema_version(), LATEST)

    def test_printer_identity_uses_owner_confirmed_model(self):
        ident = printer_identity(self.store, {'id': 'K2-A1B2', 'model': 'K2-A1B2', 'model_code': 'F021'})
        self.assertEqual(ident['display_name'], 'Creality K2 Combo')
        self.assertEqual(ident['hostname'], 'K2-A1B2')
        self.store.update('printers', ident['record_id'], {'name': 'Workshop K2'})
        again = printer_identity(self.store, {'id': 'K2-A1B2', 'model': 'K2-A1B2', 'model_code': 'F021'})
        self.assertEqual(again['display_name'], 'Workshop K2')
        self.assertEqual(len(self.store.list('printers')), 1)
        unknown = printer_identity(self.store, {'id': 'H1', 'model': 'H1', 'model_code': 'ZZZ'})
        self.assertNotEqual(unknown['display_name'], 'Creality H1')


class StoreApiTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        key = Path(self.dir.name) / 'key'
        key.write_bytes(store_mod.generate_key())
        self.env = patch.dict(os.environ, {**ENV, 'PRINT_DB_PATH': str(Path(self.dir.name) / 'p.sqlite3'),
                                           'PRINT_SECRET_KEY_FILE': str(key)})
        self.auth = patch('services.printport.app.AuthentikSessionAuthorizer.authorize',
                          new_callable=AsyncMock, return_value={'sub': 'alice', 'groups': ['admins']})

    def tearDown(self):
        self.dir.cleanup()

    def test_requires_session(self):
        with self.env, TestClient(app) as client:
            self.assertIn(client.get('/api/settings').status_code, (401, 503))
            self.assertIn(client.put('/api/settings', json={'a': 1}, headers=WRITE).status_code, (401, 503))

    def test_writes_require_origin_and_header(self):
        with self.env, self.auth, TestClient(app) as client:
            self.assertEqual(client.put('/api/settings', json={'a': 1}).status_code, 403)
            self.assertEqual(client.put('/api/settings', json={'a': 1}, headers={'Origin': ORIGIN}).status_code, 403)
            self.assertEqual(client.put('/api/settings', json={'a': 1},
                                        headers={'Origin': 'https://evil.example', 'X-Printport-Request': '1'}).status_code, 403)
            self.assertEqual(client.put('/api/settings', content='a=1', headers={**WRITE, 'Content-Type': 'text/plain'}).status_code, 415)
            ok = client.put('/api/settings', json={'low_stock_grams': 120}, headers=WRITE)
            self.assertEqual(ok.status_code, 200)
            self.assertEqual(client.get('/api/settings').json()['settings']['low_stock_grams'], 120)

    def test_rejects_bad_keys_and_oversize(self):
        with self.env, self.auth, TestClient(app) as client:
            self.assertEqual(client.put('/api/settings', json={'Bad Key': 1}, headers=WRITE).status_code, 400)
            self.assertEqual(client.put('/api/settings', json={'a': 'x' * 9000}, headers=WRITE).status_code, 400)
            self.assertEqual(client.put('/api/settings', json={'a': 'x' * 70000}, headers=WRITE).status_code, 413)

    def test_preferences_scoped_to_user(self):
        with self.env, self.auth, TestClient(app) as client:
            client.put('/api/preferences', json={'theme': 'light'}, headers=WRITE)
            self.assertEqual(client.get('/api/preferences').json()['preferences'], {'theme': 'light'})

    def test_printer_crud_refuses_inline_credentials(self):
        with self.env, self.auth, TestClient(app) as client:
            bad = client.post('/api/printers', json={'name': 'X', 'adapter': 'moonraker', 'config': {'api_key': 'secret'}}, headers=WRITE)
            self.assertEqual(bad.status_code, 400)
            self.assertEqual(client.post('/api/printers', json={'name': 'X', 'adapter': 'nope'}, headers=WRITE).status_code, 400)
            made = client.post('/api/printers', json={'name': 'Voron', 'adapter': 'moonraker', 'address': '10.0.0.5'}, headers=WRITE)
            self.assertEqual(made.status_code, 201)
            pid = made.json()['id']
            self.assertEqual(client.post('/api/printers', json={'name': 'Dup', 'adapter': 'moonraker', 'address': '10.0.0.5'}, headers=WRITE).status_code, 409)
            self.assertEqual(client.patch(f'/api/printers/{pid}', json={'name': 'Voron 2.4'}, headers=WRITE).json()['name'], 'Voron 2.4')
            self.assertEqual(client.delete(f'/api/printers/{pid}').status_code, 403)
            self.assertEqual(client.delete(f'/api/printers/{pid}', headers=WRITE).status_code, 204)
            self.assertEqual(client.get('/api/printers').json()['printers'], [])

    def test_storage_persists_across_restart_and_reports_no_secrets(self):
        with self.env, self.auth:
            with TestClient(app) as client:
                client.put('/api/settings', json={'units': 'metric'}, headers=WRITE)
                app.state.store.set_secret('ai.openai', 'sk-live-should-not-leak', 'alice')
            with TestClient(app) as client:
                self.assertEqual(client.get('/api/settings').json()['settings'], {'units': 'metric'})
                status = client.get('/api/storage/status')
                self.assertTrue(status.json()['secrets_available'])
                self.assertNotIn('sk-live', status.text)

    def test_label_history(self):
        with self.env, self.auth, TestClient(app) as client:
            self.assertEqual(client.post('/api/labels/history', json={'spool_ids': []}, headers=WRITE).status_code, 400)
            r = client.post('/api/labels/history', json={'spool_ids': [3, 4], 'size': 'standard', 'mode': 'thermal'}, headers=WRITE)
            self.assertEqual(r.status_code, 201)
            hist = client.get('/api/labels/history').json()['history']
            self.assertEqual(hist[0]['spool_ids'], [3, 4])
            self.assertEqual(hist[0]['actor'], 'alice')


if __name__ == '__main__':
    unittest.main()
