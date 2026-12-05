"""printport-admin: operator commands run inside the application container.

    docker compose exec printport printport-admin status
    docker compose exec -it printport printport-admin create-admin <username>
    docker compose exec -it printport printport-admin reset-password <username>
    docker compose exec printport printport-admin reset-mfa <username>     # lost authenticator and recovery codes
    docker compose exec printport printport-admin import-spoolman --source postgresql://user@host/spoolman \\
        [--source-password-file FILE | --source-password-stdin] [--yes] [--resync]

Passwords are read interactively (never from arguments) or from a file given with
``--password-file``. Uses the same database configuration as the application.
"""
from __future__ import annotations

import argparse
import asyncio
import getpass
import json
import sys
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine

from services.printport import auth, config
from services.printport.native import database_url_from_env


def _target():
    url = database_url_from_env()
    if url is None:
        raise SystemExit('No database configured (PRINTPORT_DATABASE_URL or PRINTPORT_DB_HOST).')
    return url


def _password(args, username: str) -> str:
    if args.password_file:
        return Path(args.password_file).read_text(encoding='utf8').rstrip('\n')
    if not sys.stdin.isatty():
        raise SystemExit('Run with -it for an interactive prompt, or pass --password-file.')
    first = getpass.getpass(f'New password for {username}: ')
    if first != getpass.getpass('Repeat: '):
        raise SystemExit('The passwords do not match.')
    return first


async def _upgrade(url):
    from services.printport_inventory import engine as eng
    engine = create_async_engine(url)
    await eng.upgrade(engine)
    return engine


async def create_admin(args) -> int:
    engine = await _upgrade(_target())
    try:
        local = auth.LocalAuthenticator(engine)
        user = await local.create_user(args.username, _password(args, args.username), 'admin', actor='printport-admin')
        try:
            local.setup_code_path().unlink()
        except OSError:
            pass
        print(f'Administrator {user["username"]} created.')
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    finally:
        await engine.dispose()
    return 0


async def reset_password(args) -> int:
    engine = await _upgrade(_target())
    try:
        await auth.LocalAuthenticator(engine).set_password(args.username, _password(args, args.username), 'printport-admin')
        print(f'Password changed for {args.username}; existing sessions were signed out.')
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    finally:
        await engine.dispose()
    return 0


async def reset_mfa(args) -> int:
    """Remove an account's two-factor setup and end its sessions (the account owner sets it up again at the
    next sign-in when the policy requires it). Recorded in the audit history as printport-admin."""
    engine = await _upgrade(_target())
    try:
        local = auth.LocalAuthenticator(engine)
        async with engine.connect() as c:
            uid = (await c.execute(text('SELECT id FROM pp_user WHERE lower(username) = lower(:u)'), {'u': args.username})).scalar()
        if not uid:
            print('No such user', file=sys.stderr)
            return 1
        await local.reset_mfa(uid, 'printport-admin')
        print(f'Two-factor authentication removed for {args.username}; their sessions were signed out.')
    finally:
        await engine.dispose()
    return 0


async def status(args) -> int:
    from services.printport_inventory import engine as eng, schema
    url = _target()
    engine = create_async_engine(url)
    try:
        async with engine.connect() as c:
            compat = await c.run_sync(schema.compatibility) if (await c.run_sync(
                lambda conn: conn.dialect.has_table(conn, 'pp_schema_version'))) else None
            authority = await c.run_sync(eng.get_authority_sync) if compat else None
            counts = {t: (await c.execute(text(f'SELECT COUNT(*) FROM {t}'))).scalar_one()
                      for t in ('vendor', 'filament', 'spool')} if compat else {}
            users = (await c.execute(text('SELECT COUNT(*) FROM pp_user'))).scalar_one() if compat and compat['version'] >= 3 else 0
    finally:
        await engine.dispose()
    u = make_url(url) if isinstance(url, str) else url
    # the backend name only: no host names in the output
    print(json.dumps({'version': config.build_info(), 'database': u.get_backend_name(), 'schema': compat,
                      'inventory_authority': (authority or {}).get('mode'), 'counts': counts,
                      'administrators': users, 'auth': config.auth_mode()}, indent=1, default=str))
    return 0


async def import_spoolman(args) -> int:
    """Copy an existing Spoolman database into an empty Printport installation."""
    from services.printport_inventory import engine as eng, migrate
    source = make_url(args.source)
    # also a password in the query (?password=…), which the driver would use and which overrides the file/stdin one
    query_secret = any(k.lower() in ('password', 'passfile', 'sslpassword') for k in source.query)
    if source.password or query_secret:
        print('Do not put the password in --source (other programs and the shell history can read command lines). '
              'Use --source-password-file or --source-password-stdin.', file=sys.stderr)
        return 2
    if source.drivername in ('postgresql', 'postgres'):
        source = source.set(drivername='postgresql+asyncpg')
    elif source.drivername == 'sqlite':
        source = source.set(drivername='sqlite+aiosqlite')
    if args.source_password_file:
        source = source.set(password=Path(args.source_password_file).read_text().rstrip('\r\n'))
    elif args.source_password_stdin:
        if not args.yes:
            # stdin carries the password, so there is no prompt: the operator confirms with --yes instead.
            print('--source-password-stdin requires --yes: stop Spoolman (or every program writing to it) first, '
                  'so the copy is final.', file=sys.stderr)
            return 2
        source = source.set(password=sys.stdin.readline().rstrip('\r\n'))
    target = _target()
    if args.yes:
        print('Importing: Spoolman (and every program writing to it) must be stopped so the copy is final. '
              'The Spoolman database is only read.', file=sys.stderr)
    else:
        print('Stop Spoolman (or every program writing to it) before importing, so the copy is final.\n'
              'The Spoolman database is only read. Continue? [y/N] ', end='', flush=True)
        if sys.stdin.readline().strip().lower() not in ('y', 'yes'):
            return 1
    try:
        copied = await migrate.copy(source, target, resync=args.resync, note='imported from Spoolman')
        check = await migrate.reconcile(source, target)
    except migrate.MigrationError as exc:
        print('IMPORT REFUSED: ' + str(exc), file=sys.stderr)
        return 2
    if not check['ok']:
        print('Reconciliation failed; the import stays read-only (shadow):\n  ' + '\n  '.join(check['problems'][:20]),
              file=sys.stderr)
        return 1
    engine = create_async_engine(target)
    try:
        async with engine.begin() as c:
            await c.run_sync(lambda conn: eng.set_authority_sync(conn, 'printport', 'imported from Spoolman; '
                                                                 'Printport is the inventory of record'))
    finally:
        await engine.dispose()
    print(json.dumps({'imported': copied['counts'], 'fingerprint': copied['fingerprint'],
                      'authority': 'printport'}, indent=1))
    print('Done. Restart Printport (docker compose restart printport) so it picks up the imported inventory. '
          'Existing Spoolman QR labels keep working (same spool IDs).')
    return 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog='printport-admin', description='Printport operator commands')
    sub = p.add_subparsers(dest='cmd', required=True)
    sub.add_parser('status', help='Version, schema, inventory and account summary')
    for name in ('create-admin', 'reset-password'):
        s = sub.add_parser(name)
        s.add_argument('username')
        s.add_argument('--password-file')
    s = sub.add_parser('reset-mfa', help='Remove an account\'s two-factor setup (lost device and recovery codes)')
    s.add_argument('username')
    s = sub.add_parser('import-spoolman', help='Import an existing Spoolman database (read-only on the source)')
    s.add_argument('--source', required=True, help='postgresql://user@host:5432/spoolman or sqlite:////path/spoolman.db')
    pw = s.add_mutually_exclusive_group()
    pw.add_argument('--source-password-file')
    pw.add_argument('--source-password-stdin', action='store_true',
                    help='read the source database password from standard input')
    s.add_argument('--yes', action='store_true')
    s.add_argument('--resync', action='store_true',
                   help='finish an interrupted import: refresh the read-only (shadow) copy left by an earlier run')
    args = p.parse_args(argv)
    fn = {'status': status, 'create-admin': create_admin, 'reset-password': reset_password,
          'reset-mfa': reset_mfa, 'import-spoolman': import_spoolman}[args.cmd]
    return asyncio.run(fn(args))


if __name__ == '__main__':
    raise SystemExit(main())
