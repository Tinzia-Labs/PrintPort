"""Printport-owned persistent storage (SQLite) with versioned migrations.

Spoolman remains the inventory of record for physical spools: nothing here is
a competing inventory. This store holds Printport's own data: settings,
printers, product metadata, barcode associations, profiles, calibration,
label templates/history, AI results, uploads metadata, registrations journal
(for idempotent Spoolman writes), audit log and encrypted secrets.

Secrets are encrypted with a Fernet key read from a file mounted read-only
(PRINT_SECRET_KEY_FILE). Secret values are never returned by public helpers;
callers can only learn whether a secret is configured.
"""
from __future__ import annotations

import hashlib
import json
import os
import secrets
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterable

SCHEMA_VERSION_TABLE = 'schema_migrations'

MIGRATIONS: list[tuple[int, str, str]] = [
    (1, 'initial schema', '''
CREATE TABLE settings (
  key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at REAL NOT NULL, updated_by TEXT);
CREATE TABLE preferences (
  user_sub TEXT NOT NULL, key TEXT NOT NULL, value TEXT NOT NULL, updated_at REAL NOT NULL,
  PRIMARY KEY (user_sub, key));
CREATE TABLE printers (
  id TEXT PRIMARY KEY, name TEXT NOT NULL, manufacturer TEXT, model TEXT, hostname TEXT,
  address TEXT, adapter TEXT NOT NULL, config TEXT NOT NULL DEFAULT '{}', feeders TEXT NOT NULL DEFAULT '[]',
  capabilities TEXT NOT NULL DEFAULT '{}', enabled INTEGER NOT NULL DEFAULT 1,
  created_at REAL NOT NULL, updated_at REAL NOT NULL, UNIQUE (adapter, address));
CREATE TABLE products (
  id TEXT PRIMARY KEY, manufacturer TEXT, name TEXT, material TEXT, color_name TEXT, color_hex TEXT,
  diameter REAL, density REAL, nominal_weight REAL, spool_weight REAL, spoolman_filament_id INTEGER,
  data TEXT NOT NULL DEFAULT '{}', provenance TEXT NOT NULL DEFAULT '{}', locks TEXT NOT NULL DEFAULT '[]',
  created_at REAL NOT NULL, updated_at REAL NOT NULL);
CREATE INDEX products_spoolman ON products (spoolman_filament_id);
CREATE TABLE barcodes (
  code TEXT PRIMARY KEY, product_id TEXT NOT NULL REFERENCES products(id) ON DELETE CASCADE,
  symbology TEXT, source TEXT NOT NULL, created_at REAL NOT NULL);
CREATE TABLE profiles (
  id TEXT PRIMARY KEY, name TEXT NOT NULL, product_id TEXT REFERENCES products(id) ON DELETE SET NULL,
  spoolman_filament_id INTEGER, printer_id TEXT REFERENCES printers(id) ON DELETE SET NULL,
  printer_model TEXT, nozzle TEXT, plate TEXT, firmware TEXT, state TEXT NOT NULL DEFAULT 'draft',
  favorite INTEGER NOT NULL DEFAULT 0, version INTEGER NOT NULL DEFAULT 1,
  settings TEXT NOT NULL DEFAULT '{}', provenance TEXT NOT NULL DEFAULT '{}', locks TEXT NOT NULL DEFAULT '[]',
  created_at REAL NOT NULL, updated_at REAL NOT NULL);
CREATE TABLE profile_versions (
  profile_id TEXT NOT NULL REFERENCES profiles(id) ON DELETE CASCADE, version INTEGER NOT NULL,
  snapshot TEXT NOT NULL, actor TEXT, created_at REAL NOT NULL, PRIMARY KEY (profile_id, version));
CREATE TABLE calibrations (
  id TEXT PRIMARY KEY, profile_id TEXT REFERENCES profiles(id) ON DELETE CASCADE, kind TEXT NOT NULL,
  inputs TEXT NOT NULL DEFAULT '{}', result TEXT NOT NULL DEFAULT '{}', notes TEXT, actor TEXT,
  created_at REAL NOT NULL);
CREATE TABLE label_templates (
  id TEXT PRIMARY KEY, name TEXT NOT NULL, settings TEXT NOT NULL, is_default INTEGER NOT NULL DEFAULT 0,
  created_at REAL NOT NULL, updated_at REAL NOT NULL);
CREATE TABLE label_history (
  id TEXT PRIMARY KEY, at REAL NOT NULL, spool_ids TEXT NOT NULL, template TEXT, size TEXT, mode TEXT,
  status TEXT NOT NULL DEFAULT 'requested', actor TEXT);
CREATE TABLE ai_results (
  id TEXT PRIMARY KEY, kind TEXT NOT NULL, input_hash TEXT NOT NULL, provider TEXT, model TEXT,
  result TEXT NOT NULL, sources TEXT NOT NULL DEFAULT '[]', status TEXT NOT NULL DEFAULT 'proposed',
  actor TEXT, created_at REAL NOT NULL);
CREATE INDEX ai_results_input ON ai_results (kind, input_hash);
CREATE TABLE integrations (
  id TEXT PRIMARY KEY, kind TEXT NOT NULL, name TEXT NOT NULL, config TEXT NOT NULL DEFAULT '{}',
  enabled INTEGER NOT NULL DEFAULT 1, created_at REAL NOT NULL, updated_at REAL NOT NULL);
CREATE TABLE secrets (
  name TEXT PRIMARY KEY, ciphertext BLOB NOT NULL, updated_at REAL NOT NULL, updated_by TEXT);
CREATE TABLE uploads (
  id TEXT PRIMARY KEY, sha256 TEXT NOT NULL, mime TEXT NOT NULL, size INTEGER NOT NULL,
  width INTEGER, height INTEGER, kind TEXT NOT NULL DEFAULT 'photo', spoolman_spool_id INTEGER,
  product_id TEXT REFERENCES products(id) ON DELETE SET NULL, license TEXT, source TEXT,
  actor TEXT, created_at REAL NOT NULL);
CREATE INDEX uploads_spool ON uploads (spoolman_spool_id);
CREATE TABLE registrations (
  request_id TEXT PRIMARY KEY, status TEXT NOT NULL, quantity INTEGER NOT NULL, payload TEXT NOT NULL,
  spoolman_filament_id INTEGER, spoolman_spool_ids TEXT NOT NULL DEFAULT '[]', error TEXT,
  actor TEXT, created_at REAL NOT NULL, updated_at REAL NOT NULL);
CREATE TABLE audit (
  id INTEGER PRIMARY KEY AUTOINCREMENT, at REAL NOT NULL, actor TEXT, action TEXT NOT NULL,
  target TEXT, detail TEXT NOT NULL DEFAULT '{}');
'''),
    (2, 'AI request history', '''
CREATE TABLE ai_requests (
  id TEXT PRIMARY KEY, at REAL NOT NULL, run_id TEXT NOT NULL, task TEXT NOT NULL, provider_id TEXT, provider TEXT,
  kind TEXT, billing TEXT, model TEXT, attempt INTEGER NOT NULL DEFAULT 0, ok INTEGER NOT NULL,
  cached INTEGER NOT NULL DEFAULT 0, status INTEGER, code TEXT, error TEXT, elapsed_ms INTEGER,
  input_tokens INTEGER, output_tokens INTEGER, request_id TEXT, actor TEXT);
CREATE INDEX ai_requests_at ON ai_requests (at);
CREATE INDEX ai_requests_provider ON ai_requests (provider_id, at);
'''),
]

JSON_COLUMNS = {'config', 'feeders', 'capabilities', 'data', 'provenance', 'locks', 'settings', 'inputs',
                'result', 'sources', 'spool_ids', 'payload', 'spoolman_spool_ids', 'detail', 'snapshot'}


class StoreError(RuntimeError):
    pass


class SecretsUnavailable(StoreError):
    """No usable encryption key is configured; secrets cannot be stored or read."""


def now() -> float:
    return time.time()


def new_id() -> str:
    return uuid.uuid4().hex


def _row(row: sqlite3.Row | None) -> dict | None:
    if row is None:
        return None
    out = {}
    for key in row.keys():
        value = row[key]
        if key in JSON_COLUMNS and isinstance(value, str):
            try:
                value = json.loads(value)
            except ValueError:
                pass
        out[key] = value
    return out


def _dump(value: Any) -> str:
    return json.dumps(value, separators=(',', ':'), sort_keys=True)


class Store:
    """Thread-safe wrapper around one SQLite file (WAL, foreign keys on)."""

    def __init__(self, path: str | os.PathLike, secret_key_file: str | os.PathLike | None = None):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None, timeout=10)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute('PRAGMA journal_mode=WAL')
        self._conn.execute('PRAGMA foreign_keys=ON')
        self._conn.execute('PRAGMA busy_timeout=5000')
        self._fernet = None
        if secret_key_file:
            self._fernet = _load_fernet(Path(secret_key_file))
        self.migrate()

    # -- lifecycle -----------------------------------------------------------------
    def close(self) -> None:
        with self._lock:
            self._conn.close()

    @contextmanager
    def tx(self):
        with self._lock:
            self._conn.execute('BEGIN IMMEDIATE')
            try:
                yield self._conn
                self._conn.execute('COMMIT')
            except BaseException:
                # Also when COMMIT itself fails (e.g. a deferred constraint): never leave the transaction open.
                if self._conn.in_transaction:
                    self._conn.execute('ROLLBACK')
                raise

    def query(self, sql: str, params: Iterable = ()) -> list[dict]:
        with self._lock:
            return [_row(r) for r in self._conn.execute(sql, tuple(params)).fetchall()]

    def one(self, sql: str, params: Iterable = ()) -> dict | None:
        with self._lock:
            return _row(self._conn.execute(sql, tuple(params)).fetchone())

    # -- migrations ----------------------------------------------------------------
    def schema_version(self) -> int:
        with self._lock:
            self._conn.execute(f'CREATE TABLE IF NOT EXISTS {SCHEMA_VERSION_TABLE} '
                               '(version INTEGER PRIMARY KEY, name TEXT NOT NULL, applied_at REAL NOT NULL)')
            row = self._conn.execute(f'SELECT MAX(version) FROM {SCHEMA_VERSION_TABLE}').fetchone()
            return row[0] or 0

    def migrate(self, migrations: list[tuple[int, str, str]] | None = None) -> int:
        migrations = MIGRATIONS if migrations is None else migrations
        current = self.schema_version()
        known = max((v for v, _, _ in migrations), default=0)
        if current > known:
            raise StoreError(f'Database schema {current} is newer than this application ({known})')
        for version, name, sql in sorted(migrations):
            if version <= current:
                continue
            with self._lock:
                # executescript leaves an open transaction on error; roll it back so a
                # failed migration applies nothing.
                try:
                    self._conn.executescript('BEGIN IMMEDIATE;\n' + sql + f'''
INSERT INTO {SCHEMA_VERSION_TABLE} (version, name, applied_at) VALUES ({int(version)}, {_sql_quote(name)}, {now()});
COMMIT;''')
                except BaseException:
                    if self._conn.in_transaction:
                        self._conn.execute('ROLLBACK')
                    raise
            current = version
        return current

    # -- backup / restore ----------------------------------------------------------
    def backup(self, dest: str | os.PathLike) -> dict:
        dest = Path(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_suffix(dest.suffix + '.partial')
        if tmp.exists():
            tmp.unlink()
        with self._lock:
            target = sqlite3.connect(tmp)
            try:
                self._conn.backup(target)
                ok = target.execute('PRAGMA integrity_check').fetchone()[0]
            finally:
                target.close()
        if ok != 'ok':
            tmp.unlink(missing_ok=True)
            raise StoreError('Backup integrity check failed')
        os.replace(tmp, dest)
        digest = hashlib.sha256(dest.read_bytes()).hexdigest()
        return {'path': str(dest), 'sha256': digest, 'size': dest.stat().st_size, 'schema': self.schema_version()}

    def restore(self, source: str | os.PathLike) -> dict:
        """Replace the live database contents with a verified backup."""
        source = Path(source)
        check = sqlite3.connect(source.resolve().as_uri() + '?mode=ro', uri=True)   # '#', '?' and '%' stay literal
        try:
            if check.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
                raise StoreError('Backup failed integrity check')
            version = check.execute(f'SELECT MAX(version) FROM {SCHEMA_VERSION_TABLE}').fetchone()[0] or 0
            known = max(v for v, _, _ in MIGRATIONS)
            if version > known:
                raise StoreError('Backup schema is newer than this application')
            # Copy and migrate a staged database first; the live database is replaced only once that succeeded,
            # so a failing migration leaves the current data untouched.
            staged = self.path.with_name(f'.restore-{os.getpid()}-{secrets.token_hex(4)}.sqlite3')
            target = sqlite3.connect(staged)
            try:
                check.backup(target)
            finally:
                target.close()
        finally:
            check.close()
        try:
            try:
                Store(staged).close()                       # runs the migrations on the staged copy
            except Exception as exc:
                raise StoreError(f'The backup could not be upgraded to this version: {type(exc).__name__}') from exc
            ready = sqlite3.connect(staged)
            try:
                if ready.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
                    raise StoreError('The upgraded backup failed its integrity check')
                with self._lock:
                    ready.backup(self._conn)
            finally:
                ready.close()
        finally:
            for suffix in ('', '-wal', '-shm', '-journal'):
                Path(str(staged) + suffix).unlink(missing_ok=True)
        self.migrate()
        return {'restored_from': str(source), 'schema': self.schema_version()}

    # -- settings / preferences ----------------------------------------------------
    def get_settings(self) -> dict:
        return {r['key']: json.loads(r['value']) for r in self.query('SELECT key, value FROM settings')}

    def put_settings(self, values: dict, actor: str | None) -> dict:
        with self.tx() as db:
            for key, value in values.items():
                db.execute('INSERT INTO settings (key, value, updated_at, updated_by) VALUES (?,?,?,?) '
                           'ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at, '
                           'updated_by=excluded.updated_by', (key, _dump(value), now(), actor))
            self._audit(db, actor, 'settings.update', None, {'keys': sorted(values)})
        return self.get_settings()

    def get_preferences(self, user: str) -> dict:
        return {r['key']: json.loads(r['value']) for r in self.query('SELECT key, value FROM preferences WHERE user_sub=?', (user,))}

    def put_preferences(self, user: str, values: dict) -> dict:
        with self.tx() as db:
            for key, value in values.items():
                db.execute('INSERT INTO preferences (user_sub, key, value, updated_at) VALUES (?,?,?,?) '
                           'ON CONFLICT(user_sub, key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at',
                           (user, key, _dump(value), now()))
        return self.get_preferences(user)

    # -- generic JSON-row CRUD helpers ---------------------------------------------
    def insert(self, table: str, values: dict, actor: str | None = None, action: str | None = None) -> dict:
        _check_table(table)
        values = dict(values)
        values.setdefault('id', new_id())
        cols = self._columns(table)
        if 'created_at' in cols:
            values.setdefault('created_at', now())
        if 'updated_at' in cols:
            values.setdefault('updated_at', now())
        unknown = set(values) - cols
        if unknown:
            raise StoreError(f'Unknown fields: {sorted(unknown)}')
        keys = list(values)
        params = [_dump(values[k]) if k in JSON_COLUMNS and not isinstance(values[k], str) else values[k] for k in keys]
        with self.tx() as db:
            db.execute(f'INSERT INTO {table} ({",".join(keys)}) VALUES ({",".join("?" * len(keys))})', params)
            self._audit(db, actor, action or f'{table}.create', values.get('id'), {})
        return self.get(table, values['id'])

    def update(self, table: str, row_id: str, values: dict, actor: str | None = None, action: str | None = None) -> dict | None:
        _check_table(table)
        cols = self._columns(table)
        values = {k: v for k, v in values.items() if k not in ('id', 'created_at')}
        if 'updated_at' in cols:
            values['updated_at'] = now()
        unknown = set(values) - cols
        if unknown:
            raise StoreError(f'Unknown fields: {sorted(unknown)}')
        if not values:
            return self.get(table, row_id)
        sets = ','.join(f'{k}=?' for k in values)
        params = [_dump(v) if k in JSON_COLUMNS and not isinstance(v, str) else v for k, v in values.items()]
        with self.tx() as db:
            cur = db.execute(f'UPDATE {table} SET {sets} WHERE id=?', [*params, row_id])
            if cur.rowcount == 0:
                return None
            self._audit(db, actor, action or f'{table}.update', row_id, {'fields': sorted(values)})
        return self.get(table, row_id)

    def delete(self, table: str, row_id: str, actor: str | None = None) -> bool:
        _check_table(table)
        with self.tx() as db:
            cur = db.execute(f'DELETE FROM {table} WHERE id=?', (row_id,))
            if cur.rowcount:
                self._audit(db, actor, f'{table}.delete', row_id, {})
            return bool(cur.rowcount)

    def get(self, table: str, row_id: str) -> dict | None:
        _check_table(table)
        return self.one(f'SELECT * FROM {table} WHERE id=?', (row_id,))

    def list(self, table: str, order: str = 'created_at DESC', limit: int = 500) -> list[dict]:
        _check_table(table)
        if order not in ('created_at DESC', 'updated_at DESC', 'name', 'at DESC'):
            raise StoreError('Invalid order')
        return self.query(f'SELECT * FROM {table} ORDER BY {order} LIMIT ?', (int(limit),))

    def _columns(self, table: str) -> set[str]:
        with self._lock:
            return {r[1] for r in self._conn.execute(f'PRAGMA table_info({table})')}

    # -- barcodes ------------------------------------------------------------------
    def barcode_lookup(self, code: str) -> dict | None:
        row = self.one('SELECT p.*, b.code AS barcode, b.source AS barcode_source FROM barcodes b '
                       'JOIN products p ON p.id=b.product_id WHERE b.code=?', (code,))
        return row

    def associate_barcode(self, code: str, product_id: str, source: str, symbology: str | None, actor: str | None) -> dict:
        with self.tx() as db:
            existing = db.execute('SELECT product_id FROM barcodes WHERE code=?', (code,)).fetchone()
            if existing and existing[0] != product_id:
                raise StoreError('Barcode already associated with a different product')
            db.execute('INSERT OR IGNORE INTO barcodes (code, product_id, symbology, source, created_at) VALUES (?,?,?,?,?)',
                       (code, product_id, symbology, source, now()))
            self._audit(db, actor, 'barcode.associate', code, {'product_id': product_id, 'source': source})
        return self.barcode_lookup(code)

    # -- secrets -------------------------------------------------------------------
    @property
    def secrets_available(self) -> bool:
        return self._fernet is not None

    def set_secret(self, name: str, value: str, actor: str | None) -> None:
        if not self._fernet:
            raise SecretsUnavailable('Secret storage key is not configured')
        token = self._fernet.encrypt(value.encode())
        with self.tx() as db:
            db.execute('INSERT INTO secrets (name, ciphertext, updated_at, updated_by) VALUES (?,?,?,?) '
                       'ON CONFLICT(name) DO UPDATE SET ciphertext=excluded.ciphertext, updated_at=excluded.updated_at, '
                       'updated_by=excluded.updated_by', (name, token, now(), actor))
            self._audit(db, actor, 'secret.set', name, {})

    def delete_secret(self, name: str, actor: str | None) -> None:
        with self.tx() as db:
            db.execute('DELETE FROM secrets WHERE name=?', (name,))
            self._audit(db, actor, 'secret.delete', name, {})

    def has_secret(self, name: str) -> bool:
        return self.one('SELECT 1 AS x FROM secrets WHERE name=?', (name,)) is not None

    def reveal_secret(self, name: str) -> str | None:
        """Server-side use only (e.g. calling an AI provider). Never return to clients."""
        if not self._fernet:
            raise SecretsUnavailable('Secret storage key is not configured')
        row = self.one('SELECT ciphertext FROM secrets WHERE name=?', (name,))
        if not row:
            return None
        return self._fernet.decrypt(row['ciphertext']).decode()

    # -- audit ---------------------------------------------------------------------
    def _audit(self, db, actor, action, target, detail) -> None:
        db.execute('INSERT INTO audit (at, actor, action, target, detail) VALUES (?,?,?,?,?)',
                   (now(), actor, action, None if target is None else str(target), _dump(detail)))

    def audit(self, actor, action, target=None, detail=None) -> None:
        with self.tx() as db:
            self._audit(db, actor, action, target, detail or {})

    def stats(self) -> dict:
        tables = ['printers', 'products', 'barcodes', 'profiles', 'calibrations', 'label_templates',
                  'label_history', 'ai_results', 'integrations', 'uploads', 'registrations', 'audit']
        counts = {t: self.one(f'SELECT COUNT(*) AS n FROM {t}')['n'] for t in tables}
        size = self.path.stat().st_size if self.path.exists() else 0
        return {'schema': self.schema_version(), 'counts': counts, 'size_bytes': size,
                'secrets_available': self.secrets_available}


ALLOWED_TABLES = {'printers', 'products', 'profiles', 'calibrations', 'label_templates', 'label_history',
                  'ai_results', 'integrations', 'uploads', 'registrations'}


def _check_table(table: str) -> None:
    if table not in ALLOWED_TABLES:
        raise StoreError('Invalid table')


def _sql_quote(text: str) -> str:
    return "'" + text.replace("'", "''") + "'"


def _load_fernet(path: Path):
    from cryptography.fernet import Fernet
    try:
        key = path.read_bytes().strip()
    except OSError:
        return None
    if not key:
        return None
    try:
        return Fernet(key)
    except (ValueError, TypeError):
        return None


def generate_key() -> bytes:
    from cryptography.fernet import Fernet
    return Fernet.generate_key()


def main(argv: list[str] | None = None) -> int:
    """Operator CLI: migrate | backup DEST | restore SRC | stats | genkey."""
    import sys
    args = list(sys.argv[1:] if argv is None else argv)
    if not args:
        print(main.__doc__)
        return 2
    if args[0] == 'genkey':
        sys.stdout.write(generate_key().decode() + '\n')
        return 0
    store = Store(os.environ.get('PRINT_DB_PATH', '/var/lib/printport/printport.sqlite3'),
                  os.environ.get('PRINT_SECRET_KEY_FILE'))
    try:
        if args[0] == 'migrate':
            print(json.dumps({'schema': store.migrate()}))
        elif args[0] == 'backup' and len(args) == 2:
            print(json.dumps(store.backup(args[1])))
        elif args[0] == 'restore' and len(args) == 2:
            print(json.dumps(store.restore(args[1])))
        elif args[0] == 'stats':
            print(json.dumps(store.stats()))
        else:
            print(main.__doc__)
            return 2
    finally:
        store.close()
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
