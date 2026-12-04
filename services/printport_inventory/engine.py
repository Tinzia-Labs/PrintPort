"""Native inventory engine bootstrap, schema upgrade and single-writer authority.

Authority modes (pp_authority.mode, one row):
  * ``shadow``     a migrated copy for validation. Read-only: every mutating
                   /api/v1 request is refused, so it can never compete with Spoolman.
  * ``printport``  Printport is the inventory of record (set only by cutover).
  * ``retired``    frozen after a rollback to Spoolman; read-only.
A database without an authority row is treated as ``shadow``.
"""
from __future__ import annotations

import time
from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from services.printport_inventory import schema

PACKAGE = Path(__file__).parent
UPSTREAM_HEAD = 'fe4970567bb3'           # Spoolman v0.27.1 (ff8efd5) migration head
MODES = ('shadow', 'printport', 'retired')
WRITE_METHODS = {'POST', 'PUT', 'PATCH', 'DELETE'}


def alembic_config(connection: Connection | None = None, url=None) -> Config:
    cfg = Config()
    cfg.set_main_option('script_location', str(PACKAGE / 'migrations'))
    if connection is not None:
        cfg.attributes['connection'] = connection
    if url is not None:
        cfg.attributes['url'] = url
    return cfg


def upgrade_sync(conn: Connection) -> dict:
    """Upstream (Alembic) then Printport extension migrations on one connection."""
    command.upgrade(alembic_config(connection=conn), 'head')
    pp = schema.migrate(conn)
    head = conn.execute(text('SELECT version_num FROM alembic_version')).scalar_one()
    return {'upstream': head, 'printport': pp}


async def upgrade(engine: AsyncEngine) -> dict:
    async with engine.begin() as conn:
        return await conn.run_sync(upgrade_sync)


def get_authority_sync(conn: Connection) -> dict:
    row = conn.execute(text('SELECT mode, source, source_fingerprint, migrated_at, changed_at, note '
                            'FROM pp_authority WHERE id = 1')).mappings().first()
    return dict(row) if row else {'mode': 'shadow', 'source': None, 'source_fingerprint': None,
                                  'migrated_at': None, 'changed_at': None, 'note': 'no authority recorded'}


def set_authority_sync(conn: Connection, mode: str, note: str, **extra) -> None:
    if mode not in MODES:
        raise ValueError('Invalid authority mode')
    now = time.time()
    exists = conn.execute(text('SELECT 1 FROM pp_authority WHERE id = 1')).first()
    values = {'mode': mode, 'note': note, 'changed_at': now, **extra}
    if exists:
        sets = ', '.join(f'{k} = :{k}' for k in values)
        conn.execute(text(f'UPDATE pp_authority SET {sets} WHERE id = 1'), values)
    else:
        cols = ', '.join(['id', *values])
        conn.execute(text(f'INSERT INTO pp_authority ({cols}) VALUES (1, {", ".join(":" + k for k in values)})'), values)
    conn.execute(text('INSERT INTO pp_audit (at, actor, action, target, detail) VALUES (:at, :actor, :action, :t, :d)'),
                 {'at': now, 'actor': 'operator', 'action': 'authority.' + mode, 't': 'inventory',
                  'd': '{"note": %s}' % _json_str(note)})


def _json_str(value: str) -> str:
    import json
    return json.dumps(value)


class Authority:
    """Cached authority check used by the request guard (refreshes every few seconds)."""

    def __init__(self, engine: AsyncEngine, ttl: float = 5.0):
        self.engine, self.ttl = engine, ttl
        self._mode, self._at = 'shadow', 0.0

    async def mode(self) -> str:
        if time.monotonic() - self._at > self.ttl:
            async with self.engine.connect() as conn:
                self._mode = (await conn.run_sync(get_authority_sync))['mode']
            self._at = time.monotonic()
        return self._mode

    async def writable(self) -> bool:
        """Read fresh for every write (never the cached mode): once an operator sets `retired`, no write is accepted,
        not even within the cache period."""
        async with self.engine.connect() as conn:
            mode = (await conn.run_sync(get_authority_sync))['mode']
        # the answer is this request's own read; the shared attribute is only the cache for mode()
        self._mode, self._at = mode, time.monotonic()
        return mode == 'printport'


def make_engine(url) -> AsyncEngine:
    return create_async_engine(url, pool_pre_ping=True, pool_size=5, max_overflow=2)
