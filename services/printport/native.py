"""Native inventory integration for the Printport web application.

* ``/api/v1``: Spoolman-compatible API served by the native engine (lazy ASGI mount;
  503 until the engine is ready, 404 when not configured).
* Scoped API tokens (``Authorization: Bearer ppt_…``) for authorized external
  applications. Tokens are stored as SHA-256 hashes and shown once at creation.
  Scopes: ``inventory:read``, ``inventory:write``. Browser sessions keep using
  Authentik; token requests never carry cookies, so CSRF does not apply to them.
"""
from __future__ import annotations

import hashlib
import os
import secrets
import time
from contextvars import ContextVar
from pathlib import Path

import httpx

from sqlalchemy import text
from sqlalchemy.engine import URL

SCOPES = {'inventory:read', 'inventory:write', 'usage:manual', 'printers:read', 'printers:light'}


def needed_scope(method: str, path: str) -> str | None:
    """The scope a token needs for this request, or None when tokens may never do it."""
    read = method in ('GET', 'HEAD')
    if path == '/api/v1' or path.startswith('/api/v1/'):
        return 'inventory:read' if read else 'inventory:write'
    if path.startswith('/api/printport/v1/'):
        sub = path[len('/api/printport/v1'):]
        if read and sub.startswith(('/printers', '/feeders', '/print-jobs', '/status', '/adapters', '/events', '/environment')):
            return 'printers:read'
        if read and sub.startswith(('/usage', '/openapi.json', '/docs')):
            return 'inventory:read'
        if method == 'POST' and sub.rstrip('/') == '/usage':
            return 'usage:manual'
        if method == 'PUT' and sub.startswith('/printers/') and sub.rstrip('/').endswith('/light') \
                and sub.count('/') == 3:
            return 'printers:light'
    return None
TOKEN_PREFIX = 'ppt_'


def database_url_from_env() -> URL | str | None:
    """PRINTPORT_DATABASE_URL(_FILE), or host/port/name/user + password file. Legacy PRINT_INVENTORY_DB_* accepted."""
    from services.printport import config
    url = config.read_secret('PRINTPORT_DATABASE_URL', 'PRINT_INVENTORY_DB_URL')
    if url:
        if url.startswith(('postgres://', 'postgresql://')):
            url = 'postgresql+asyncpg://' + url.split('://', 1)[1]
        return url
    host = config.env('PRINTPORT_DB_HOST', 'PRINT_INVENTORY_DB_HOST')
    if not host:
        return None
    password = config.read_secret('PRINTPORT_DB_PASSWORD', 'PRINT_INVENTORY_DB_PASSWORD')
    return URL.create('postgresql+asyncpg', username=config.env('PRINTPORT_DB_USER', 'PRINT_INVENTORY_DB_USER', default='printport'),
                      password=password, host=host,
                      port=int(config.env('PRINTPORT_DB_PORT', 'PRINT_INVENTORY_DB_PORT', default='5432')),
                      database=config.env('PRINTPORT_DB_NAME', 'PRINT_INVENTORY_DB_NAME', default='printport'))


# The principal of the request being served; in-process inventory calls made while
# handling it carry it, so accounting attributes changes to the right person.
current_user: ContextVar[dict | None] = ContextVar('printport_current_user', default=None)


class LazyMount:
    """ASGI app that forwards to the engine's /api/v1 app once it has started."""

    def __init__(self):
        self.app = None
        self.state = 'disabled'   # disabled | starting | ready | failed

    async def __call__(self, scope, receive, send):
        if self.app is not None:
            return await self.app(scope, receive, send)
        if scope['type'] != 'http':
            return
        status, message = (404, b'{"message":"Native inventory is not configured"}') if self.state == 'disabled' \
            else (503, b'{"message":"Native inventory is unavailable"}')
        await send({'type': 'http.response.start', 'status': status,
                    'headers': [(b'content-type', b'application/json')]})
        await send({'type': 'http.response.body', 'body': message})


class Native:
    def __init__(self):
        self.mount = LazyMount()
        self.engine = None
        self.authority = None
        self.info: dict = {}

    async def start(self, url) -> None:
        from services.printport_inventory import app as inv_app
        from services.printport_inventory import engine as eng
        self.mount.state = 'starting'
        engine = None
        try:
            v1, authority, engine = inv_app.build(url)
            self.info = await eng.upgrade(engine)
            self.engine, self.authority = engine, authority
            self.mount.app = v1
            self.mount.state = 'ready'
        except Exception:
            self.mount.state = 'failed'
            if engine is not None and self.engine is not engine:
                await engine.dispose()            # a failed start leaves no pooled connection behind
            raise

    async def bootstrap_new_installation(self, has_external_source: bool) -> bool:
        """A brand-new, empty database becomes Printport's own inventory of record.

        Only when no authority was ever recorded, the inventory is empty and no external
        Spoolman is configured; databases being migrated keep the shadow → cutover path.
        """
        from services.printport_inventory import engine as eng
        if self.engine is None or has_external_source:
            return False
        async with self.engine.begin() as c:
            if (await c.execute(text('SELECT COUNT(*) FROM pp_authority'))).scalar_one():
                return False
            used = sum([(await c.execute(text(f'SELECT COUNT(*) FROM {t}'))).scalar_one() for t in ('vendor', 'filament', 'spool')])
            if used:
                return False
            await c.run_sync(eng.set_authority_sync, 'printport', 'new installation')
        self.authority._at = 0.0
        return True

    async def stop(self) -> None:
        if self.engine is not None:
            await self.engine.dispose()
        # Reset fully so a later start (or a start without configuration) never serves stale state.
        self.engine = self.authority = None
        self.mount.app = None
        self.mount.state = 'disabled'
        self.info = {}

    async def mode(self) -> str | None:
        return await self.authority.mode() if self.authority is not None else None

    def client(self) -> httpx.AsyncClient:
        """In-process HTTP client for the native /api/v1 (no network, same authority guard)."""
        mount = self.mount

        async def app(scope, receive, send):
            if scope['type'] == 'http':
                path = scope['path']
                if not (path == '/api/v1' or path.startswith('/api/v1/')):
                    return await httpx_404(scope, receive, send)
                scope = dict(scope, root_path='/api/v1', state={'user': current_user.get()})
            return await mount(scope, receive, send)
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://printport-native',
                                 timeout=httpx.Timeout(15))

    async def status(self) -> dict:
        if self.engine is None:
            return {'state': self.mount.state}
        from services.printport_inventory import engine as eng
        async with self.engine.connect() as conn:
            auth = await conn.run_sync(eng.get_authority_sync)
            counts = {t: (await conn.execute(text(f'SELECT COUNT(*) FROM {t}'))).scalar_one()
                      for t in ('vendor', 'filament', 'spool', 'tag')}
        return {'state': self.mount.state, 'schema': self.info, 'authority': {k: auth.get(k) for k in (
            'mode', 'source', 'source_fingerprint', 'migrated_at', 'changed_at', 'note')}, 'counts': counts}

    # -- scoped API tokens -------------------------------------------------------------
    async def create_token(self, name: str, scopes: list[str], actor: str | None, ttl_days: int | None) -> dict:
        if not name or len(name) > 80 or not scopes or set(scopes) - SCOPES:
            raise ValueError('Invalid token request')
        token = TOKEN_PREFIX + secrets.token_urlsafe(32)
        token_id = secrets.token_hex(8)
        now = time.time()
        async with self.engine.begin() as conn:
            await conn.execute(text(
                'INSERT INTO pp_api_token (id, name, token_hash, scopes, created_by, created_at, expires_at) '
                'VALUES (:i, :n, :h, :s, :a, :t, :e)'),
                {'i': token_id, 'n': name, 'h': hashlib.sha256(token.encode()).hexdigest(), 's': _json(sorted(scopes)),
                 'a': actor, 't': now, 'e': now + ttl_days * 86400 if ttl_days else None})
            await conn.execute(text('INSERT INTO pp_audit (at, actor, action, target, detail) VALUES (:t, :a, :x, :i, :d)'),
                               {'t': now, 'a': actor, 'x': 'token.create', 'i': token_id, 'd': _json({'scopes': scopes})})
        return {'id': token_id, 'name': name, 'scopes': sorted(scopes), 'token': token}

    async def list_tokens(self) -> list[dict]:
        async with self.engine.connect() as conn:
            rows = (await conn.execute(text('SELECT id, name, scopes, created_by, created_at, last_used_at, expires_at, '
                                            'revoked_at FROM pp_api_token ORDER BY created_at DESC'))).mappings().all()
        out = []
        for r in rows:
            d = dict(r)
            if isinstance(d['scopes'], str):
                import json
                d['scopes'] = json.loads(d['scopes'])
            out.append(d)
        return out

    async def revoke_token(self, token_id: str, actor: str | None) -> bool:
        async with self.engine.begin() as conn:
            n = (await conn.execute(text('UPDATE pp_api_token SET revoked_at = :t WHERE id = :i AND revoked_at IS NULL'),
                                    {'t': time.time(), 'i': token_id})).rowcount
            if n:
                await conn.execute(text('INSERT INTO pp_audit (at, actor, action, target, detail) VALUES (:t, :a, :x, :i, :d)'),
                                   {'t': time.time(), 'a': actor, 'x': 'token.revoke', 'i': token_id, 'd': '{}'})
        return bool(n)

    async def check_token(self, header: str | None, method: str, path: str = '/api/v1/') -> dict | None:
        """Return the principal for a valid bearer token with the needed scope, else None."""
        if self.engine is None or not header or not header.startswith('Bearer ' + TOKEN_PREFIX):
            return None
        token = header[7:].strip()
        if len(token) > 100:
            return None
        digest = hashlib.sha256(token.encode()).hexdigest()
        async with self.engine.begin() as conn:
            row = (await conn.execute(text('SELECT id, name, scopes, expires_at, revoked_at FROM pp_api_token '
                                           'WHERE token_hash = :h'), {'h': digest})).mappings().first()
            if not row or row['revoked_at'] or (row['expires_at'] and row['expires_at'] < time.time()):
                return None
            scopes = row['scopes']
            if isinstance(scopes, str):
                import json
                scopes = json.loads(scopes)
            needed = needed_scope(method, path)
            if needed is None or needed not in scopes:
                return None
            await conn.execute(text('UPDATE pp_api_token SET last_used_at = :t WHERE id = :i'),
                               {'t': time.time(), 'i': row['id']})
        return {'sub': f'token:{row["id"]}', 'token_name': row['name'], 'scopes': scopes}


def _json(value) -> str:
    import json
    return json.dumps(value)


async def httpx_404(scope, receive, send):
    await send({'type': 'http.response.start', 'status': 404, 'headers': [(b'content-type', b'application/json')]})
    await send({'type': 'http.response.body', 'body': b'{"message":"Not found"}'})
