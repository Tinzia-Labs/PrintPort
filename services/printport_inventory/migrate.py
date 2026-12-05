"""Repeatable Spoolman → Printport inventory migration with field-level reconciliation.

    python -m services.printport_inventory.migrate copy --source URL --target URL [--resync]
    python -m services.printport_inventory.migrate reconcile --source URL --target URL
    python -m services.printport_inventory.migrate authority --target URL --mode shadow|printport|retired --note TEXT
    python -m services.printport_inventory.migrate status --target URL

URLs are SQLAlchemy async URLs (postgresql+asyncpg://… or sqlite+aiosqlite:///…).
Passwords can be supplied through PRINTPORT_MIGRATE_SOURCE_PASSWORD_FILE /
PRINTPORT_MIGRATE_TARGET_PASSWORD_FILE instead of the URL.

Guarantees
  * The source is only read, inside one REPEATABLE READ READ ONLY transaction
    (PostgreSQL), so the copy is a consistent snapshot.
  * The source must be at the supported upstream schema head.
  * The target is upgraded, filled and reconciled in ONE transaction: any count
    or field mismatch rolls everything back.
  * IDs are preserved verbatim (QR labels web+spoolman:s-<id> keep working) and
    sequences are advanced past the copied maximum so new IDs never collide.
  * A target whose authority is ``printport`` is never overwritten.
"""
from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import decimal
import hashlib
import json
import os
import sys
from pathlib import Path

from sqlalchemy import MetaData, Table, select, text
from sqlalchemy.engine import Connection, make_url
from sqlalchemy.ext.asyncio import create_async_engine

from services.printport_inventory import engine as eng

# FK-safe order. Every upstream inventory table is migrated; nothing is skipped.
TABLES = ['vendor', 'filament', 'spool', 'setting', 'vendor_field', 'filament_field', 'spool_field', 'tag']
KEYS = {'vendor': ['id'], 'filament': ['id'], 'spool': ['id'], 'setting': ['key'], 'tag': ['id'],
        'vendor_field': ['vendor_id', 'key'], 'filament_field': ['filament_id', 'key'], 'spool_field': ['spool_id', 'key']}


class MigrationError(RuntimeError):
    pass


def canonical(value):
    if isinstance(value, dt.datetime):
        if value.tzinfo is not None:
            value = value.astimezone(dt.timezone.utc).replace(tzinfo=None)
        return value.isoformat()
    if isinstance(value, (dt.date, dt.time)):
        return value.isoformat()
    if isinstance(value, decimal.Decimal):
        return repr(float(value))
    if isinstance(value, float):
        return repr(value)
    if isinstance(value, (bytes, bytearray, memoryview)):
        return bytes(value).hex()
    return value


def read_tables(conn: Connection) -> dict[str, tuple[list[str], list[dict]]]:
    meta = MetaData()
    out = {}
    for name in TABLES:
        table = Table(name, meta, autoload_with=conn)
        order = [table.c[k] for k in KEYS[name]]
        rows = [dict(r) for r in conn.execute(select(table).order_by(*order)).mappings()]
        out[name] = ([c.name for c in table.columns], rows)
    return out


def fingerprint(data) -> str:
    h = hashlib.sha256()
    for name in TABLES:
        cols, rows = data[name]
        h.update(name.encode())
        for row in rows:
            h.update(json.dumps([canonical(row[c]) for c in sorted(cols)], default=str).encode())
    return h.hexdigest()


def reconcile_data(source, target) -> list[str]:
    problems = []
    for name in TABLES:
        s_cols, s_rows = source[name]
        t_cols, t_rows = target[name]
        if set(s_cols) != set(t_cols):
            problems.append(f'{name}: column sets differ {sorted(set(s_cols) ^ set(t_cols))}')
            continue
        if len(s_rows) != len(t_rows):
            problems.append(f'{name}: {len(s_rows)} source rows vs {len(t_rows)} target rows')
        t_index = {tuple(r[k] for k in KEYS[name]): r for r in t_rows}
        for s in s_rows:
            key = tuple(s[k] for k in KEYS[name])
            t = t_index.get(key)
            if t is None:
                problems.append(f'{name}{list(key)}: missing in target')
                continue
            for col in s_cols:
                if canonical(s[col]) != canonical(t[col]):
                    problems.append(f'{name}{list(key)}.{col}: differs')   # never the values (may be private text)
    return problems


def _source_snapshot(conn: Connection):
    if conn.dialect.name == 'postgresql':
        conn.execute(text('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY'))
    head = conn.execute(text('SELECT version_num FROM alembic_version')).scalar_one_or_none()
    if head != eng.UPSTREAM_HEAD:
        raise MigrationError(f'Source schema {head!r} is not the supported head {eng.UPSTREAM_HEAD}')
    return read_tables(conn)


def _copy_into(conn: Connection, data, resync: bool) -> None:
    eng.upgrade_sync(conn)
    authority = eng.get_authority_sync(conn)
    counts = {n: conn.execute(text(f'SELECT COUNT(*) FROM {n}')).scalar_one() for n in TABLES}
    if authority['mode'] == 'printport':
        # A fresh installation starts as its own (empty) inventory of record; importing an
        # existing Spoolman into it is allowed while it is still empty.
        if authority.get('note') != 'new installation' or any(counts.values()):
            raise MigrationError('Target is the inventory of record (authority=printport); refusing to overwrite')
    if any(counts.values()):
        if not resync:
            raise MigrationError(f'Target already holds inventory {counts}; use --resync for a shadow copy')
        if authority['mode'] != 'shadow':
            raise MigrationError('Only a shadow copy can be resynchronised')
        # Shadow copies never accept writes, so replacing them loses nothing.
        conn.execute(text('DELETE FROM pp_usage_event'))
        conn.execute(text('DELETE FROM pp_slot_assignment'))
        for name in reversed(TABLES):
            conn.execute(text(f'DELETE FROM {name}'))
    meta = MetaData()
    for name in TABLES:
        cols, rows = data[name]
        table = Table(name, meta, autoload_with=conn)
        if set(c.name for c in table.columns) != set(cols):
            raise MigrationError(f'{name}: target columns differ from source')
        if rows:
            conn.execute(table.insert(), rows)
    if conn.dialect.name == 'postgresql':
        # ALTER SEQUENCE ... RESTART is transactional (setval is not): if reconciliation then fails and the
        # transaction rolls back, the sequence returns to its previous position with the restored rows.
        for name in ('vendor', 'filament', 'spool', 'tag'):
            seq = conn.execute(text(f"SELECT pg_get_serial_sequence('{name}', 'id')")).scalar_one()
            nxt = conn.execute(text(f'SELECT COALESCE(MAX(id), 0) + 1 FROM {name}')).scalar_one()
            if seq:
                conn.execute(text(f'ALTER SEQUENCE {seq} RESTART WITH {int(nxt)}'))


async def copy(source_url, target_url, resync=False, note='') -> dict:
    src = create_async_engine(source_url)
    dst = create_async_engine(target_url)
    try:
        async with src.connect() as sconn:
            data = await sconn.run_sync(_source_snapshot)
            await sconn.rollback()
        digest = fingerprint(data)
        async with dst.begin() as tconn:
            await tconn.run_sync(_copy_into, data, resync)
            copied = await tconn.run_sync(read_tables)
            problems = reconcile_data(data, copied)
            if problems:
                raise MigrationError('Reconciliation failed; nothing was committed:\n  ' + '\n  '.join(problems[:50]))
            import time
            await tconn.run_sync(lambda c: eng.set_authority_sync(
                c, 'shadow', note or 'migrated copy (validation)', source=_describe(source_url),
                source_fingerprint=digest, migrated_at=time.time()))
        return {'fingerprint': digest, 'counts': {n: len(data[n][1]) for n in TABLES}, 'authority': 'shadow'}
    finally:
        await src.dispose()
        await dst.dispose()


async def reconcile(source_url, target_url) -> dict:
    src, dst = create_async_engine(source_url), create_async_engine(target_url)
    try:
        async with src.connect() as s:
            a = await s.run_sync(_source_snapshot)
        async with dst.connect() as t:
            b = await t.run_sync(read_tables)
        problems = reconcile_data(a, b)
        return {'ok': not problems, 'problems': problems, 'source_fingerprint': fingerprint(a),
                'target_fingerprint': fingerprint(b), 'counts': {n: [len(a[n][1]), len(b[n][1])] for n in TABLES}}
    finally:
        await src.dispose()
        await dst.dispose()


def _describe(url) -> str:
    u = make_url(url)
    return f'{u.drivername}://{u.host or ""}:{u.port or ""}/{u.database}'


def _with_password(url: str, env_name: str):
    u = make_url(url)
    path = os.environ.get(env_name)
    if path:
        u = u.set(password=Path(path).read_text().strip())
    return u


async def _main(args) -> int:
    if args.cmd in ('copy', 'reconcile'):
        source = _with_password(args.source, 'PRINTPORT_MIGRATE_SOURCE_PASSWORD_FILE')
    target = _with_password(args.target, 'PRINTPORT_MIGRATE_TARGET_PASSWORD_FILE')
    if args.cmd == 'copy':
        print(json.dumps(await copy(source, target, args.resync, args.note), indent=1))
    elif args.cmd == 'reconcile':
        result = await reconcile(source, target)
        print(json.dumps(result, indent=1))
        return 0 if result['ok'] else 1
    elif args.cmd == 'authority':
        e = create_async_engine(target)
        async with e.begin() as c:
            await c.run_sync(lambda conn: eng.set_authority_sync(conn, args.mode, args.note))
        await e.dispose()
        print(json.dumps({'authority': args.mode}))
    elif args.cmd == 'status':
        e = create_async_engine(target)
        async with e.connect() as c:
            auth = await c.run_sync(eng.get_authority_sync)
            counts = {n: (await c.execute(text(f'SELECT COUNT(*) FROM {n}'))).scalar_one() for n in TABLES}
        await e.dispose()
        print(json.dumps({'authority': auth, 'counts': counts}, indent=1, default=str))
    return 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog='printport-migrate')
    sub = p.add_subparsers(dest='cmd', required=True)
    for name in ('copy', 'reconcile'):
        s = sub.add_parser(name)
        s.add_argument('--source', required=True)
        s.add_argument('--target', required=True)
        if name == 'copy':
            s.add_argument('--resync', action='store_true')
            s.add_argument('--note', default='')
    s = sub.add_parser('authority')
    s.add_argument('--target', required=True)
    s.add_argument('--mode', required=True, choices=eng.MODES)
    s.add_argument('--note', required=True)
    s = sub.add_parser('status')
    s.add_argument('--target', required=True)
    args = p.parse_args(argv)
    try:
        return asyncio.run(_main(args))
    except MigrationError as exc:
        print('MIGRATION REFUSED: ' + str(exc), file=sys.stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
