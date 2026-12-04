"""Printport application state in PostgreSQL (the Printport database, pp_* tables).

Same interface as the interim SQLite ``Store`` so routes and the inventory writer are
unchanged, but every record lives in the one Printport database next to the inventory:

    settings→pp_setting  preferences→pp_preference  printers→pp_printer
    barcodes→pp_barcode (barcode → filament/product)  profiles→pp_profile
    profile_versions→pp_profile_version  calibrations→pp_calibration
    label_templates→pp_label_template  label_history→pp_label_print
    ai_results→pp_ai_result  integrations→pp_integration  uploads→pp_image
    secrets→pp_secret (Fernet ciphertext)  registrations→pp_registration  audit→pp_audit

Products are the inventory's filaments (``filament`` + ``pp_filament_spec``); there is no
second product table. Schema changes are owned by the native engine's migration runner.
"""
from __future__ import annotations

import json
import re
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Iterable

from sqlalchemy import create_engine, inspect, text

from services.printport.store import (JSON_COLUMNS, SecretsUnavailable, Store, StoreError, _dump, _load_fernet,
                                         _row, new_id, now)

TABLES = {
    'settings': 'pp_setting', 'preferences': 'pp_preference', 'printers': 'pp_printer', 'barcodes': 'pp_barcode',
    'profiles': 'pp_profile', 'profile_versions': 'pp_profile_version', 'calibrations': 'pp_calibration',
    'label_templates': 'pp_label_template', 'label_history': 'pp_label_print', 'ai_results': 'pp_ai_result',
    'integrations': 'pp_integration', 'uploads': 'pp_image', 'secrets': 'pp_secret',
    'registrations': 'pp_registration', 'audit': 'pp_audit', 'ai_requests': 'pp_ai_request',
}
ALLOWED = {'printers', 'profiles', 'calibrations', 'label_templates', 'label_history', 'ai_results', 'integrations',
           'uploads', 'registrations'}
_TABLE_REF = re.compile(r'\b(FROM|INTO|UPDATE|JOIN)\s+([a-z_]+)\b', re.I)
_BOOL_COLUMNS = {'enabled', 'is_default', 'favorite'}


def translate(sql: str) -> str:
    sql = re.sub(r'INSERT\s+OR\s+IGNORE\s+INTO', 'INSERT INTO', sql, flags=re.I) + (
        ' ON CONFLICT DO NOTHING' if re.search(r'INSERT\s+OR\s+IGNORE', sql, re.I) else '')
    sql = _TABLE_REF.sub(lambda m: f'{m.group(1)} {TABLES.get(m.group(2).lower(), m.group(2))}', sql)
    return sql.replace('%', '%%').replace('?', '%s')


def _params(params):
    if isinstance(params, dict):
        return params
    out = []
    for p in params:
        out.append(p)
    return tuple(out)


class _Conn:
    """sqlite3-like facade over one SQLAlchemy connection (inside a transaction)."""

    def __init__(self, conn):
        self.conn = conn

    def execute(self, sql: str, params: Iterable = ()):
        return self.conn.exec_driver_sql(translate(sql), _params(params))


class PgStore(Store):
    """PostgreSQL-backed application store (see module docstring)."""

    backend = 'postgresql'

    def __init__(self, url, secret_key_file=None):   # noqa: D107 — no SQLite file, no own migrations
        if hasattr(url, 'set'):
            url = url.set(drivername='postgresql+psycopg')
        else:
            url = re.sub(r'^postgresql\+asyncpg', 'postgresql+psycopg', str(url))
        self.engine = create_engine(url, pool_size=2, max_overflow=2, pool_pre_ping=True)
        self.path = Path('/dev/null')
        self._lock = threading.RLock()
        self._fernet = _load_fernet(Path(secret_key_file)) if secret_key_file else None
        self._cols: dict[str, set[str]] = {}

    def close(self) -> None:
        self.engine.dispose()

    @contextmanager
    def tx(self):
        with self.engine.begin() as conn:
            yield _Conn(conn)

    def query(self, sql: str, params: Iterable = ()) -> list[dict]:
        with self.engine.connect() as conn:
            res = conn.exec_driver_sql(translate(sql), _params(params))
            return [_row(_Mapping(r)) for r in res.mappings().all()]

    def one(self, sql: str, params: Iterable = ()) -> dict | None:
        rows = self.query(sql, params)
        return rows[0] if rows else None

    def schema_version(self) -> int:
        with self.engine.connect() as conn:
            return conn.execute(text('SELECT COALESCE(MAX(version), 0) FROM pp_schema_version')).scalar_one()

    def migrate(self, migrations=None) -> int:
        return self.schema_version()     # owned by services.printport_inventory.engine

    def backup(self, dest):
        raise StoreError('Use pg_dump for the Printport database')

    def restore(self, source):
        raise StoreError('Use pg_restore for the Printport database')

    # -- settings / preferences (JSON-typed values) ---------------------------------
    def get_settings(self) -> dict:
        return {r['key']: _json(r['value']) for r in self.query('SELECT key, value FROM settings')
                if not r['key'].startswith('_')}

    def get_preferences(self, user: str) -> dict:
        return {r['key']: _json(r['value'])
                for r in self.query('SELECT key, value FROM preferences WHERE user_sub=?', (user,))}

    # -- CRUD ----------------------------------------------------------------------
    def _columns(self, table: str) -> set[str]:
        name = TABLES.get(table, table)
        if name not in self._cols:
            self._cols[name] = {c['name'] for c in inspect(self.engine).get_columns(name)}
        return self._cols[name]

    def insert(self, table, values, actor=None, action=None):
        _check(table)
        return super().insert(table, _defaults(TABLES[table], _bools(values)), actor, action)

    def update(self, table, row_id, values, actor=None, action=None):
        _check(table)
        return super().update(table, row_id, _bools(values), actor, action)

    def delete(self, table, row_id, actor=None):
        _check(table)
        return super().delete(table, row_id, actor)

    def get(self, table, row_id):
        _check(table)
        return self.one(f'SELECT * FROM {table} WHERE id=?', (row_id,))

    def list(self, table, order='created_at DESC', limit=500):
        _check(table)
        if order not in ('created_at DESC', 'updated_at DESC', 'name', 'at DESC'):
            raise StoreError('Invalid order')
        return self.query(f'SELECT * FROM {table} ORDER BY {order} LIMIT ?', (int(limit),))

    # -- barcodes: barcode → filament (the product record) ---------------------------
    filament_barcodes = True

    def barcode_lookup(self, code: str) -> dict | None:
        return self.one('SELECT b.code AS barcode, b.source AS barcode_source, b.filament_id, f.name, f.material, '
                        'f.color_hex, v.name AS manufacturer FROM barcodes b JOIN filament f ON f.id=b.filament_id '
                        'LEFT JOIN vendor v ON v.id=f.vendor_id WHERE b.code=?', (code,))

    def associate_barcode(self, code, product_id, source, symbology, actor):
        raise StoreError('Associate barcodes with a filament (associate_filament_barcode)')

    def associate_filament_barcode(self, code: str, filament_id: int, source: str, symbology: str | None,
                                   actor: str | None) -> dict:
        with self.tx() as db:
            existing = db.execute('SELECT filament_id FROM barcodes WHERE code=? FOR UPDATE', (code,)).fetchone()
            if existing and existing[0] != filament_id:
                raise StoreError('Barcode already associated with a different product')
            db.execute('INSERT OR IGNORE INTO barcodes (code, filament_id, symbology, source, created_at) '
                       'VALUES (?,?,?,?,?)', (code, filament_id, symbology, source, now()))
            # FOR UPDATE locks nothing when the code is new: a concurrent first insert wins the unique key, so the
            # row is read again and a different product is refused instead of reported as associated.
            stored = db.execute('SELECT filament_id FROM barcodes WHERE code=?', (code,)).fetchone()
            if not stored or stored[0] != filament_id:
                raise StoreError('Barcode already associated with a different product')
            self._audit(db, actor, 'barcode.associate', code, {'filament_id': filament_id, 'source': source})
        return self.barcode_lookup(code)

    def stats(self) -> dict:
        counts = {t: self.one(f'SELECT COUNT(*) AS n FROM {t}')['n'] for t in (
            'printers', 'barcodes', 'profiles', 'calibrations', 'label_templates', 'label_history', 'ai_results',
            'integrations', 'uploads', 'registrations', 'audit')}
        with self.engine.connect() as conn:
            size = conn.execute(text('SELECT pg_database_size(current_database())')).scalar_one()
        return {'schema': self.schema_version(), 'backend': 'postgresql', 'counts': counts, 'size_bytes': size,
                'secrets_available': self.secrets_available}


class _Mapping(dict):
    """dict with sqlite3.Row's keys() so the shared _row() helper works."""


def _json(value):
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return value
    return value


def _bools(values: dict) -> dict:
    return {k: bool(v) if k in _BOOL_COLUMNS and isinstance(v, int) else v for k, v in values.items()}


def _defaults(table: str, values: dict) -> dict:
    """Apply the schema's client-side column defaults (raw SQL does not run them)."""
    from services.printport_inventory.schema import metadata
    out = dict(values)
    for col in metadata.tables[table].columns:
        if col.name in out or col.default is None or col.name in ('created_at', 'updated_at'):
            continue
        arg = col.default.arg
        if callable(arg):
            try:
                value = arg(None)
            except TypeError:
                value = arg()
        else:
            value = arg
        out[col.name] = _dump(value) if isinstance(value, (dict, list)) else value
    return out


def _check(table: str) -> None:
    if table not in ALLOWED:
        raise StoreError('Unknown table')


_IMPORTED_TABLES = ('printers', 'label_templates', 'label_history', 'ai_results', 'integrations', 'registrations',
                    'settings', 'preferences', 'secrets', 'audit')


def import_sqlite(sqlite_store: Store, pg: PgStore, actor: str = 'system') -> dict:
    """One-time, idempotent import of the interim SQLite state into PostgreSQL.

    Printers already known natively (same hostname) are not duplicated; everything
    else keeps its id. Secrets are re-encrypted only if both keys are available
    (they are the same key file in this deployment, so ciphertext is copied as is).
    """
    if pg.one("SELECT 1 AS x FROM settings WHERE key='_imported_sqlite'"):
        return {'skipped': True}
    # Opening a store creates an empty file, so an empty store is a placeholder (a fresh PostgreSQL install), not a
    # migration source: it is not imported and leaves no marker, so a store with data copied in later, on this start
    # or any later one, is still imported once.
    if not any(sqlite_store.query(f'SELECT 1 AS x FROM {t} LIMIT 1') for t in _IMPORTED_TABLES):
        return {'skipped': 'empty'}
    done: dict[str, int] = {}
    known_hosts = {r['hostname'] for r in pg.query('SELECT hostname FROM printers') if r['hostname']}
    known_ids = {r['id'] for r in pg.query('SELECT id FROM printers')}
    for row in sqlite_store.query('SELECT * FROM printers'):
        if row['id'] in known_ids and row.get('hostname') not in known_hosts:
            continue                       # imported by an earlier, interrupted run: a retry finishes the rest
        if row.get('hostname') in known_hosts:
            pg.update('printers', pg.one('SELECT id FROM printers WHERE hostname=?', (row['hostname'],))['id'],
                      {'name': row['name'], 'manufacturer': row['manufacturer'], 'model': row['model'],
                       'feeders': row.get('feeders') or []}, actor, 'printers.import-merge')
            done['printers_merged'] = done.get('printers_merged', 0) + 1
            continue
        values = {k: row[k] for k in ('id', 'name', 'manufacturer', 'model', 'hostname', 'address', 'adapter', 'config',
                                      'feeders', 'capabilities', 'enabled', 'created_at', 'updated_at')}
        pg.insert('printers', values, actor, 'printers.import')
        done['printers'] = done.get('printers', 0) + 1
    simple = {'label_templates': ('id', 'name', 'settings', 'is_default', 'created_at', 'updated_at'),
              'label_history': ('id', 'at', 'spool_ids', 'template', 'size', 'mode', 'status', 'actor'),
              'ai_results': ('id', 'kind', 'input_hash', 'provider', 'model', 'result', 'sources', 'status', 'actor',
                             'created_at'),
              'integrations': ('id', 'kind', 'name', 'config', 'enabled', 'created_at', 'updated_at'),
              'registrations': ('request_id', 'status', 'quantity', 'payload', 'spoolman_filament_id',
                                'spoolman_spool_ids', 'error', 'actor', 'created_at', 'updated_at')}
    for table, cols in simple.items():
        for row in sqlite_store.query(f'SELECT * FROM {table}'):
            values = {c: row.get(c) for c in cols}
            with pg.tx() as db:
                keys = list(values)
                db.execute(f'INSERT OR IGNORE INTO {table} ({",".join(keys)}) VALUES ({",".join("?" * len(keys))})',
                           [_dump(_bools(values)[k]) if k in JSON_COLUMNS and not isinstance(values[k], str) else
                            _bools(values)[k] for k in keys])
            done[table] = done.get(table, 0) + 1
    with pg.tx() as db:
        for row in sqlite_store.query('SELECT key, value FROM settings'):
            db.execute('INSERT OR IGNORE INTO settings (key, value, updated_at, updated_by) VALUES (?,?,?,?)',
                       (row['key'], row['value'], now(), actor))
        for row in sqlite_store.query('SELECT user_sub, key, value, updated_at FROM preferences'):
            db.execute('INSERT OR IGNORE INTO preferences (user_sub, key, value, updated_at) VALUES (?,?,?,?)',
                       (row['user_sub'], row['key'], row['value'], row['updated_at']))
        for row in sqlite_store.query('SELECT name, ciphertext, updated_at, updated_by FROM secrets'):
            db.execute('INSERT OR IGNORE INTO secrets (name, ciphertext, updated_at, updated_by) VALUES (?,?,?,?)',
                       (row['name'], row['ciphertext'], row['updated_at'], row['updated_by']))
        for row in sqlite_store.query('SELECT at, actor, action, target, detail FROM audit ORDER BY id'):
            db.execute('INSERT INTO audit (at, actor, action, target, detail) VALUES (?,?,?,?,?)',
                       (row['at'], row['actor'], row['action'], row['target'], _dump(row['detail'])))
            done['audit'] = done.get('audit', 0) + 1
        db.execute('INSERT INTO settings (key, value, updated_at, updated_by) VALUES (?,?,?,?)',
                   ('_imported_sqlite', _dump({'at': now(), 'counts': done}), now(), actor))
    return done


__all__ = ['PgStore', 'import_sqlite', 'translate', 'SecretsUnavailable', 'new_id']
