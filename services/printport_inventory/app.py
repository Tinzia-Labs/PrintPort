"""Mount the Spoolman-compatible /api/v1 engine inside Printport.

Authentication and CSRF are enforced by the hosting application's middleware;
this module adds the single-writer guard: mutating requests are refused unless
the database authority is ``printport``.
"""
from __future__ import annotations

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from sqlalchemy.engine import make_url

from services.printport_inventory import engine as eng
from services.printport_inventory import usage_guard
from services.printport_inventory.core.database import database as core_db


def build(url: str) -> tuple[FastAPI, eng.Authority, object]:
    """Return (v1 ASGI app, authority checker, async engine) for the given database URL."""
    sa_url = make_url(url)
    core_db.setup_db(sa_url)
    from services.printport_inventory.core.api.v1.router import app as v1_app

    engine = eng.make_engine(sa_url)
    authority = eng.Authority(engine)

    async def guarded(scope, receive, send):
        # Wrapper (not middleware): the upstream v1 app is a module singleton that may
        # already have started, and restarts must not stack guards.
        if scope['type'] == 'http' and scope['method'] in eng.WRITE_METHODS and not await authority.writable():
            mode = await authority.mode()
            response = JSONResponse(status_code=423, content={
                'message': f'Printport inventory is {mode}: Spoolman is still the inventory of record, '
                           'so this copy does not accept changes.'})
            return await response(scope, receive, send)
        if scope['type'] == 'http' and scope['method'] == 'DELETE':
            refusal = await _delete_refusal(scope, engine)
            if refusal:
                return await JSONResponse(status_code=403, content={'message': refusal})(scope, receive, send)
        if await usage_guard.intercept(scope, receive, send, engine, v1_app):
            return None
        return await v1_app(scope, receive, send)

    return guarded, authority, engine


async def _delete_refusal(scope, engine) -> str | None:
    """Deletion restrictions: integrations never delete; people delete only archived spools.

    Vendors and filaments still referenced by spools are refused by the upstream engine.
    Spools with usage history are kept (archive them instead) so the ledger stays whole.
    """
    import re
    from sqlalchemy import text
    principal = (scope.get('state') or {}).get('user') or {}
    if (principal.get('sub') or '').startswith('token:'):
        return 'API tokens cannot delete inventory records'
    path = usage_guard._path(scope)
    m = re.match(r'^/spool/(\d{1,9})/?$', path)
    if not m:
        return None
    async with engine.connect() as conn:
        row = (await conn.execute(text('SELECT archived FROM spool WHERE id = :s'), {'s': int(m.group(1))})).first()
        if row is None:
            return None
        if not row[0]:
            return 'Archive the spool before deleting it'
        used = (await conn.execute(text('SELECT 1 FROM pp_usage_event WHERE spool_id = :s LIMIT 1'),
                                   {'s': int(m.group(1))})).first()
    return 'This spool has usage history; keep it archived' if used else None
