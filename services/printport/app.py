"""Protected preview facade: read production sources; write temporary fixtures only."""
from __future__ import annotations

import os
import re
import sqlite3
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit

import time

import httpx
from sqlalchemy import text as sql_text
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, FileResponse, JSONResponse, StreamingResponse
import asyncio
from concurrent.futures import ThreadPoolExecutor

from services.filament_lab.catalog import SpoolmanDB, OpenFilamentDatabase
from services.filament_lab.inventory import Inventory
from services.printport.spoolman import InventoryUnavailable, SpoolmanReader
from services.printport.store import Store
from services.printport.spoolman_writer import SpoolmanWriter
from services.printport import api_store
from services.printport.native import Native, current_user, database_url_from_env, needed_scope
from services.printport import api_native
from services.printport import api_ai
from services.printport import api_hardware
from services.printport import api_products
from services.printport import api_profiles
from services.printport import api_profilegen
import json as _json
import logging

log = logging.getLogger('printport')
native = Native()
from services.printport import ai_identity, config
from services.printport import auth as pp_auth
from services.printport.auth import AuthentikSessionAuthorizer, AuthorizationUnavailable, Unauthorized


def close_catalog(ofd):
    if ofd.db is not None:
        ofd.db.close()


@asynccontextmanager
async def lifespan(app: FastAPI):
    # A new database is created per process and cannot point to production data.
    with tempfile.TemporaryDirectory(prefix='printport-preview-') as directory:
        # Development/demonstration only: a throwaway fixture inventory (PRINTPORT_DEMO_FIXTURES=enabled).
        app.state.database = None
        if config.demo_fixtures():
            app.state.database = str(Path(directory) / 'fixtures.sqlite3')
            with sqlite3.connect(app.state.database) as db:
                Inventory(db).register({'name': 'Sample PLA', 'manufacturer': 'Example',
                    'material': 'PLA', 'color': 'Ocean blue', 'provenance': 'synthetic fixture'},
                    '123456789012', 1, '', '')
        # Printport's own persistent store (never the Spoolman inventory): PRINT_DB_PATH,
        # else <PRINTPORT_DATA_DIR>/db/printport.sqlite3 when a data directory is configured,
        # so a standalone SQLite install keeps providers, templates and history across
        # restarts. Only with neither set does it live in the per-process temporary directory.
        secret_key = config.secret_key_file()
        store_path = os.environ.get('PRINT_DB_PATH') or (
            str(config.data_dir() / 'db' / 'printport.sqlite3') if os.environ.get('PRINTPORT_DATA_DIR') else str(Path(directory) / 'printport.sqlite3'))
        app.state.store = Store(store_path, secret_key)
        app.state.auth_mode = config.auth_mode()
        if app.state.auth_mode == 'none':
            if not config.public_origin():
                raise RuntimeError('PRINTPORT_AUTH=none needs PRINTPORT_PUBLIC_URL (the exact address browsers use)')
            log.warning('No-login mode: the web application is open without sign-in to %s',
                        ', '.join(str(n) for n in config.allowed_networks()))
        app.state.authorizer = pp_auth.make_authorizer(None)
        app.state.client = httpx.AsyncClient(timeout=httpx.Timeout(6, connect=3), trust_env=False)
        # Standalone Spoolman and the earlier CFS monitor service are optional: only a deployment that has not
        # cut over (or keeps a fallback) configures them.
        spoolman_url = config.env('PRINTPORT_SPOOLMAN_URL', 'PRINT_SPOOLMAN_URL')
        app.state.spoolman = SpoolmanReader(spoolman_url or 'http://spoolman.invalid', app.state.client)
        app.state.spoolman_writer = SpoolmanWriter(app.state.spoolman.base_url, app.state.client, app.state.store)
        app.state.cfs_url = None
        cfs_url = config.env('PRINT_CFS_URL')
        if cfs_url:
            cfs = urlsplit(cfs_url)
            if cfs.scheme not in ('http', 'https') or not cfs.hostname or cfs.username or cfs.password or cfs.query or cfs.fragment:
                raise ValueError('Invalid CFS URL')
            app.state.cfs_url = cfs_url.rstrip('/')
        app.state.startup_error = None
        app.state.catalog = SpoolmanDB()
        app.state.ofd = OpenFilamentDatabase()
        # SQLite's cache connection remains on one worker for its entire lifetime.
        app.state.catalog_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix='catalog')
        app.state.native = native
        inventory_url = database_url_from_env()
        app.state.printers = None
        app.state.inventory_backend = 'spoolman'
        native_client = None
        api_native.api.state.native = native
        api_native.api.state.printers = None
        if inventory_url is not None:
            try:
                await native.start(inventory_url)
                await native.bootstrap_new_installation(has_external_source=bool(spoolman_url))
                if app.state.auth_mode == 'none':
                    app.state.authorizer = pp_auth.NoLoginAuthorizer(native.engine)
                if app.state.auth_mode == 'local':
                    app.state.authorizer = pp_auth.LocalAuthenticator(native.engine)
                    if await app.state.authorizer.ensure_setup_code():
                        log.warning('No administrator account yet: open %s/setup and enter the one-time setup code '
                                    'from %s (or run printport-admin create-admin).', config.public_origin() or '',
                                    app.state.authorizer.setup_code_path())
                if str(getattr(inventory_url, 'drivername', inventory_url)).startswith('postgresql'):
                    # Application state lives in the Printport PostgreSQL database; the
                    # interim SQLite store is imported once and then only kept as an archive.
                    from services.printport.pgstore import PgStore, import_sqlite
                    pg = PgStore(inventory_url, secret_key)
                    # The SQLite store this process actually opened (PRINT_DB_PATH or the data directory) is imported
                    # once (idempotent marker); a per-process temporary store holds nothing worth importing.
                    persistent = bool(os.environ.get('PRINT_DB_PATH') or os.environ.get('PRINTPORT_DATA_DIR'))
                    if persistent and Path(store_path).exists():
                        result = await asyncio.to_thread(import_sqlite, app.state.store, pg)
                        log.info('sqlite import: %s', result)
                    app.state.store.close()
                    app.state.store = pg
                    app.state.spoolman_writer = SpoolmanWriter(app.state.spoolman.base_url, app.state.client, pg)
                if await native.mode() == 'printport':
                    # Cutover done: Printport's own engine is the inventory of record. Every
                    # inventory read and write in the UI goes to it in-process.
                    native_client = native.client()
                    app.state.spoolman = SpoolmanReader('http://printport-native', native_client)
                    app.state.spoolman_writer = SpoolmanWriter('http://printport-native', native_client, app.state.store)
                    app.state.inventory_backend = 'native'
                if config.env('PRINTPORT_PRINTER_MONITORING', 'PRINT_NATIVE_POLLING', default='enabled') == 'enabled':
                    from services.printport_printers.service import PrinterService
                    from services.printport_printers.netguard import GuardedTransport
                    app.state.printer_client = httpx.AsyncClient(timeout=httpx.Timeout(6, connect=3), trust_env=False,
                                                                 transport=GuardedTransport())
                    service = PrinterService(native.engine, app.state.printer_client,
                                             int(config.env('PRINTPORT_POLL_INTERVAL', 'PRINT_NATIVE_POLL_INTERVAL', default='30')),
                                             secrets=lambda name: app.state.store.reveal_secret(name))
                    for seed in _json.loads(os.environ.get('PRINT_NATIVE_SEED_PRINTERS', '[]')):
                        await service.ensure_printer(**{k: seed.get(k) for k in (
                            'name', 'adapter', 'address', 'hostname', 'manufacturer', 'model')})
                    service.start(await service.printers())
                    app.state.printers = api_native.api.state.printers = service
            except Exception as exc:  # the rest of Printport keeps working; readiness reports the failure
                log.exception('Native inventory failed to start')
                app.state.startup_error = str(exc)[:300]
        else:
            app.state.startup_error = 'No database configured (set PRINTPORT_DATABASE_URL or PRINTPORT_DB_HOST)'
        legacy_server = legacy_task = None
        if config.env('PRINTPORT_SPOOLMAN_COMPAT_PORT', 'PRINT_LEGACY_SPOOLMAN_PORT'):
            import uvicorn
            from services.printport import legacy
            legacy_server = uvicorn.Server(uvicorn.Config(
                legacy.build(app), host='0.0.0.0', port=int(config.env('PRINTPORT_SPOOLMAN_COMPAT_PORT', 'PRINT_LEGACY_SPOOLMAN_PORT')),
                lifespan='off', log_level='warning', access_log=False))
            legacy_server.install_signal_handlers = lambda: None
            import socket
            legacy_sock = None
            try:
                # Bind here so a port already in use is reported instead of uvicorn calling sys.exit() in a task.
                legacy_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                legacy_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                legacy_sock.bind((legacy_server.config.host, legacy_server.config.port))
            except OSError as exc:
                if legacy_sock is not None:              # socket() itself can fail
                    legacy_sock.close()
                legacy_server = None
                log.error('Spoolman-compatible port %s is not available (%s); Printport continues without it',
                          config.env('PRINTPORT_SPOOLMAN_COMPAT_PORT', 'PRINT_LEGACY_SPOOLMAN_PORT'), exc.strerror or exc)
                app.state.legacy_port_error = 'Spoolman-compatible port unavailable'
            else:
                legacy_task = asyncio.create_task(legacy_server.serve(sockets=[legacy_sock]))
        from services.printport.camera_health import CameraRelayMonitor
        app.state.camera_relay = CameraRelayMonitor(config.camera_relay_url, app.state.client)
        app.state.camera_relay.start()
        try:
            yield
        finally:
            await app.state.camera_relay.stop()
            if legacy_server is not None:
                legacy_server.should_exit = True
                await asyncio.gather(legacy_task, return_exceptions=True)
            if app.state.printers is not None:
                await app.state.printers.stop()
            if native_client is not None:
                await native_client.aclose()
            await native.stop()
            await app.state.client.aclose()
            if getattr(app.state, 'printer_client', None) is not None:
                await app.state.printer_client.aclose()
                app.state.printer_client = None
            app.state.store.close()
            await asyncio.get_running_loop().run_in_executor(app.state.catalog_executor, close_catalog, app.state.ofd)
            app.state.catalog_executor.shutdown(wait=True)


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
from services.printport import api_system  # noqa: E402
app.include_router(api_system.router)
app.include_router(api_store.router)
app.include_router(api_ai.router)
app.include_router(api_products.router)
app.include_router(api_hardware.router)
app.include_router(api_profilegen.router)        # before api_profiles: /api/profiles/ai/* routes
app.include_router(api_profiles.router)
from services.printport import developer  # noqa: E402
app.include_router(developer.router)          # before the mounts: local Swagger UI for both APIs
app.mount('/api/v1', native.mount)
from services.printport import api_printers  # noqa: E402,F401  (registers printer management routes)
api_native.api.state.main_app = app
app.mount('/api/printport/v1', api_native.api)


MUTATING = {'POST', 'PUT', 'PATCH', 'DELETE'}


def _is_inventory_api(path: str) -> bool:
    return any(path == p or path.startswith(p + '/') for p in ('/api/v1', '/api/printport/v1'))


async def _nologin_gate(request: Request):
    """No-login mode: approved client networks and the configured host only; sensitive operations need the
    administrator unlock when the optional lock is set up. Returns a refusal response or None."""
    key = 'message' if _is_inventory_api(request.url.path) else 'detail'
    client = config.client_address(request.client.host if request.client else None, request.headers.get('x-forwarded-for'))
    if not config.client_allowed(client):
        log.warning('no-login mode: refused a client outside the allowed networks')   # no addresses or paths
        return JSONResponse({key: 'Printport is open without sign-in only on approved networks'}, status_code=403)
    if not config.host_ok(request.headers):
        return JSONResponse({key: 'Unknown host name'}, status_code=421)
    if pp_auth.is_sensitive(request.method, request.url.path) and await app.state.authorizer.lock_enabled() \
            and not await app.state.authorizer.unlocked_by(request.headers.get('cookie')):
        return JSONResponse({key: 'Administrator unlock required', 'admin_unlock_required': True}, status_code=403)
    return None


async def _install_ai_identity(request: Request) -> None:
    """Personal AI identity for this request (see ai_identity): never the shared no-login principal."""
    if app.state.auth_mode != 'none':
        ai_identity.set_identity(ai_identity.identity_for(getattr(request.state, 'user', None)))
        await ai_identity.current()
        return
    cookie = request.headers.get('cookie') or ''
    local = getattr(app.state.authorizer, 'local', None)
    if local is None or (pp_auth.PERSONAL_COOKIE + '=') not in cookie and (pp_auth.ADMIN_COOKIE + '=') not in cookie:
        ai_identity.set_identity(None)
        return

    async def resolve():
        for name in (pp_auth.PERSONAL_COOKIE, pp_auth.ADMIN_COOKIE):
            try:
                return ai_identity.identity_for(await local.authorize(cookie, cookie_name=name))
            except (Unauthorized, AuthorizationUnavailable):
                continue
        return None
    ai_identity.set_resolver(resolve)
    await ai_identity.current()          # resolved here, so the endpoint's copied context already holds it


async def websocket_refusal(conn) -> str | None:
    """The HTTP middleware never sees websocket handshakes, so every websocket (the inventory API's change
    feeds under /api/v1) is authorized here with the same rules: a scoped API token, or a browser session
    (no-login mode: an approved network) from the exact public origin and host. Returns a reason or None."""
    headers = conn.headers
    if not config.host_ok(headers):
        return 'unknown host'
    bearer = headers.get('authorization')
    if bearer:
        if not _is_inventory_api(conn.url.path):
            return 'token not accepted here'
        return None if await native.check_token(bearer, 'GET', conn.url.path) else 'invalid token or missing scope'
    origin = config.public_origin()
    if not origin or headers.get('origin') != origin:
        return 'invalid origin'
    if app.state.auth_mode == 'none':
        client = config.client_address(conn.client.host if conn.client else None, headers.get('x-forwarded-for'))
        return None if config.client_allowed(client) else 'network not approved'
    try:
        user = await app.state.authorizer.authorize(headers.get('cookie'), app.state.client)
    except Unauthorized:
        return 'sign-in required'
    except (AuthorizationUnavailable, AttributeError):
        return 'authorization unavailable'
    return 'two-factor enrolment required' if (user or {}).get('mfa_enroll_required') else None


class WebsocketGate:
    """Pure ASGI wrapper: refuses unauthorized websocket handshakes before any route accepts them."""

    def __init__(self, inner):
        self.inner = inner

    async def __call__(self, scope, receive, send):
        if scope['type'] == 'websocket':
            from starlette.requests import HTTPConnection
            try:
                reason = await websocket_refusal(HTTPConnection(scope))
            except Exception:   # noqa: BLE001 - fail closed
                log.exception('websocket authorization failed')
                reason = 'authorization unavailable'
            if reason is not None:
                log.info('websocket refused for %s: %s', scope.get('path', '')[:120], reason)
                await send({'type': 'websocket.close', 'code': 1008})
                return
        await self.inner(scope, receive, send)


app.add_middleware(WebsocketGate)


@app.middleware('http')
async def require_administrator(request: Request, call_next):
    ai_identity.set_identity(None)
    if request.method in ('GET', 'HEAD') and request.url.path in api_system.PUBLIC_GET:
        return await call_next(request)
    if request.url.path in api_system.PUBLIC_POST and request.method == 'POST' and app.state.auth_mode == 'local':
        return await call_next(request)
    bearer = request.headers.get('authorization')
    if bearer and _is_inventory_api(request.url.path):
        # Scoped API token for an authorized external application (no cookies, so no CSRF).
        # After a failed startup no token can be judged: say so instead of answering like a healthy app would to an
        # unknown token. Compared with None because an exception without a message leaves an empty string.
        if getattr(app.state, 'startup_error', None) is not None:
            return JSONResponse({'message': 'Native inventory is unavailable'}, status_code=503)
        principal = await native.check_token(bearer, request.method, request.url.path)
        if principal is None:
            return JSONResponse({'message': 'Invalid token or missing scope'}, status_code=401)
        request.state.user = principal
        current_user.set(principal)
        return await call_next(request)
    if app.state.auth_mode == 'none':
        refused = await _nologin_gate(request)
        if refused is not None:
            return refused
    try:
        request.state.user = await app.state.authorizer.authorize(request.headers.get('cookie'), app.state.client)
    except Unauthorized:
        if app.state.auth_mode == 'local' and request.method == 'GET' and request.url.path == '/':
            from fastapi.responses import RedirectResponse
            try:
                first = not await app.state.authorizer.has_users()
            except Exception:   # noqa: BLE001 - the sign-in page explains database problems
                first = False
            return RedirectResponse('/setup' if first else '/login', status_code=303)
        return JSONResponse({'detail': 'Authenticated administrator required'}, status_code=401)
    except (AuthorizationUnavailable, AttributeError):
        return JSONResponse({'detail': 'Authorization unavailable'}, status_code=503)
    current_user.set(request.state.user)
    await _install_ai_identity(request)
    if (request.state.user or {}).get('mfa_enroll_required') and request.url.path not in api_system.ENROL_ONLY:
        # Administrator policy: this account must set up two-factor authentication before anything else.
        if request.method == 'GET' and request.url.path == '/':
            from fastapi.responses import RedirectResponse
            return RedirectResponse('/login?enrol=1', status_code=303)
        return JSONResponse({'detail': 'Set up two-factor authentication first', 'mfa_enroll_required': True}, status_code=403)
    # Every change made with a browser session needs the exact public origin and X-Printport-Request,
    # whatever the route (handlers also check; this rule makes a forgotten check harmless).
    if request.method in MUTATING and not config.origin_ok(request.headers):
        key = 'message' if _is_inventory_api(request.url.path) else 'detail'
        return JSONResponse({key: 'Invalid origin'}, status_code=403)
    return await call_next(request)


@app.middleware('http')
async def api_activity(request: Request, call_next):
    """Recent API calls for the Developer center: method, route template, status, timing, client kind."""
    path = request.url.path
    if not _is_inventory_api(path) or path.endswith(('/docs', '/openapi.json')):
        return await call_next(request)
    started = time.perf_counter()
    status = 500
    try:
        response = await call_next(request)
        status = response.status_code
        return response
    finally:
        developer.activity.record(request.method, path, status, (time.perf_counter() - started) * 1000,
                                  getattr(request.state, 'user', None), app)   # not request.app: a mount replaces it


@app.get('/api/app/openapi.json', include_in_schema=False)
async def app_openapi():
    """OpenAPI document for the application API (signed-in session only)."""
    from services.printport import appdoc
    return appdoc.build(app, config.build_info()['version'])


@app.get('/api/developer/info')
async def developer_info():
    """API versions, endpoints (generated from the served OpenAPI documents), scopes and recent activity."""
    apis = {}
    native_spec = api_native.api.openapi()
    apis['native'] = {**developer.summarize(native_spec, lambda m, p: needed_scope(
        m, '/api/printport/v1' + re.sub(r'\{[^}]+\}', 'x', p))), **developer.APIS['native']}
    from services.printport import appdoc
    apis['app'] = {**developer.summarize(appdoc.build(app, config.build_info()['version']), lambda m, p: None),
                   **developer.APIS['app']}
    try:
        async with app.state.native.client() as c:
            r = await c.get('/api/v1/openapi.json')
            r.raise_for_status()
            sm_spec = r.json()
        apis['spoolman'] = {**developer.summarize(sm_spec, lambda m, p: needed_scope(
            m, '/api/v1' + re.sub(r'\{[^}]+\}', 'x', p))), **developer.APIS['spoolman']}
    except Exception as exc:
        apis['spoolman'] = {**developer.APIS['spoolman'], 'error': f'Unavailable ({type(exc).__name__})', 'operations': [],
                            'count': 0, 'tags': {}}
    return {'printport_version': config.build_info()['version'],
            'apis': apis, 'scopes': developer.SCOPE_HELP, 'gated': developer.GATED,
            'activity': developer.activity.summary(),
            'authentication': {'browser': 'Signed-in session (cookie) plus the X-Printport-Request header on changes',
                               'tokens': 'Authorization: Bearer ppt_… with the scope each operation needs',
                               'csrf': 'Requests that change data from a browser must send X-Printport-Request: 1'}}


@app.get('/api/inventory/native/status')
async def native_status():
    return await native.status()


def _session_actor(request: Request) -> str:
    user = getattr(request.state, 'user', None) or {}
    sub = user.get('sub') or ''
    if not sub or sub.startswith('token:'):
        raise HTTPException(403, 'Token management requires an administrator session')
    return sub


@app.get('/api/tokens')
async def list_tokens(request: Request):
    _session_actor(request)
    if native.engine is None:
        raise HTTPException(503, 'Native inventory unavailable')
    return {'tokens': await native.list_tokens()}


@app.post('/api/tokens', status_code=201)
async def create_token(request: Request):
    actor = _session_actor(request)
    body = await api_store.write_body(request)
    if native.engine is None:
        raise HTTPException(503, 'Native inventory unavailable')
    if not isinstance(body, dict):
        raise HTTPException(400, 'Invalid token request')
    ttl = body.get('ttl_days')
    if ttl is not None and (isinstance(ttl, bool) or not isinstance(ttl, int) or not 1 <= ttl <= 3650):
        raise HTTPException(400, 'Invalid expiry')
    try:
        created = await native.create_token(str(body.get('name', '')).strip(), body.get('scopes') or [], actor, ttl)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    # Shown once to the administrator who created it (only a digest is stored); never cached or shown again.
    return JSONResponse(created, status_code=201, headers={'Cache-Control': 'no-store', 'Pragma': 'no-cache'})


@app.delete('/api/tokens/{token_id}', status_code=204)
async def revoke_token(token_id: str, request: Request):
    actor = _session_actor(request)
    await api_store.write_body(request)
    if native.engine is None or not await native.revoke_token(token_id, actor):
        raise HTTPException(404, 'Token not found')


@app.get('/', response_class=HTMLResponse)
async def index():
    return Path(__file__).with_name('index.html').read_text(encoding='utf8')


STATIC_DIR = Path(__file__).with_name('static')
STATIC_TYPES = {'.css': 'text/css', '.js': 'application/javascript', '.svg': 'image/svg+xml',
                '.png': 'image/png', '.webmanifest': 'application/manifest+json'}


# Flat allow-list built from the packaged directory at start-up: a request selects one of these files by name and
# never contributes to a path.
STATIC_FILES = {p.name: (p, STATIC_TYPES[p.suffix]) for p in STATIC_DIR.iterdir()
                if p.is_file() and p.suffix in STATIC_TYPES and re.fullmatch(r'[a-z0-9][a-z0-9.-]{0,63}', p.name)}


@app.get('/static/{name}')
async def static_asset(name: str):
    found = STATIC_FILES.get(name)
    if found is None:
        raise HTTPException(404)
    path, media_type = found
    return FileResponse(path, media_type=media_type, headers={'Cache-Control': 'no-cache'})


@app.get('/favicon.svg')
async def favicon():
    return FileResponse(STATIC_DIR / 'printport-icon.svg', media_type='image/svg+xml')


@app.get('/vendor/zxing-browser-0.1.5.min.js')
async def scanner_bundle():
    return FileResponse(Path(__file__).parents[1] / 'filament_lab/vendor/zxing-browser-0.1.5.min.js', media_type='application/javascript')


@app.get('/api/catalog/status')
async def catalog_status():
    """Which catalogs are loaded (no network request is made here)."""
    import time as _t
    ofd, sdb = app.state.ofd, app.state.catalog
    count = None
    if ofd.db is not None:
        try:
            count = await asyncio.get_running_loop().run_in_executor(
                app.state.catalog_executor, lambda: ofd.db.execute('SELECT COUNT(*) FROM filament').fetchone()[0])
        except Exception:
            count = None
    return {'catalogs': [
        {'id': 'open-filament-database', 'name': 'Open Filament Database', 'license': 'MIT', 'url': ofd.URL,
         'loaded': ofd.db is not None, 'records': count, 'fresh_for_s': max(0, int(ofd.expires - _t.monotonic())) if ofd.db else 0,
         'used_for': 'Specifications lookup, barcode (GTIN) lookup'},
        {'id': 'spoolmandb', 'name': 'SpoolmanDB', 'license': 'MIT', 'url': 'https://donkie.github.io/SpoolmanDB/filaments.json',
         'loaded': sdb.records is not None, 'records': len(sdb.records) if sdb.records else None,
         'fresh_for_s': max(0, int(sdb.expires - _t.monotonic())) if sdb.records else 0, 'used_for': 'Product search in Add Spool'},
        {'id': 'local', 'name': 'Your inventory', 'license': None, 'url': None, 'loaded': True, 'records': None,
         'used_for': 'Barcodes and products you already registered are matched first'}]}


@app.get('/api/catalog')
async def catalog(q: str = ''):
    try:
        return {'products': await asyncio.get_running_loop().run_in_executor(app.state.catalog_executor, app.state.catalog.search, q)}
    except (OSError, ValueError) as exc:
        raise HTTPException(503, 'Catalog unavailable') from exc


@app.get('/api/inventory')
async def inventory():
    try:
        spools = await app.state.spoolman.list_spools()
    except InventoryUnavailable as exc:
        raise HTTPException(503, 'Inventory unavailable') from exc
    if app.state.inventory_backend == 'native' and native.engine is not None:
        from services.printport import products
        try:
            by_product, by_spool = await products.cover_photos(native.engine)
        except Exception:
            by_product, by_spool = {}, {}
        for s in spools:
            digest = by_spool.get(s.get('id')) or by_product.get((s.get('filament') or {}).get('id'))
            s['photo'] = f'/api/uploads/{digest}' if digest else None
            s['photo_kind'] = None if not digest else 'spool' if by_spool.get(s.get('id')) else 'product'
    return {'spools': spools, 'read_only': True}


async def _native_dashboard(printer_id: str | None = None) -> dict | None:
    """Live data from Printport's own adapter for one printer (the first enabled one unless chosen).
    None only when native polling is not running."""
    svc = getattr(app.state, 'printers', None)
    if svc is None or os.environ.get('PRINT_LIVE_SOURCE', 'native') != 'native':
        return None
    every = await svc.printers()
    if printer_id is not None:
        # An explicit choice is answered for that printer only, never with another printer's data.
        printer = next((p for p in every if p['id'] == printer_id), None)
        if printer is None:
            raise HTTPException(404, 'No such printer')
        if printer['adapter'] == 'manual':
            return {'configured': False, 'state': 'none', 'printer': None,
                    'message': 'This printer has no live connection (added manually).'}
        if not printer.get('enabled'):
            return {'configured': False, 'state': 'paused', 'printer': None,
                    'message': 'Monitoring is paused for this printer. Resume it on the Printers page.'}
    else:
        printers = [p for p in every if p.get('enabled') and p['adapter'] != 'manual']
        printers.sort(key=lambda p: p['adapter'] != 'creality-k2')       # the K2 stays the default
        if not printers:
            return None
        printer = printers[0]
    obs = svc.latest.get(printer['id'])
    if obs is None and printer_id is None and app.state.cfs_url and os.environ.get('PRINT_CFS_FALLBACK') == 'enabled':
        return None                     # the bridge only stands in for the default view, never for a chosen printer
    from services.printport.live import native_dashboard
    from services.printport_printers import slots as slot_api
    try:
        raw_spools = await app.state.spoolman_writer._get('/spool')
    except Exception:
        raw_spools = None
    rows = await slot_api.list_slots(native.engine, printer['id'])
    data = native_dashboard(printer, obs, svc.errors.get(printer['id']), list(svc.history.get(printer['id'], [])),
                            svc.interval, raw_spools, {r['label']: r['spool_id'] for r in rows if r['spool_id']},
                            {r['label'] for r in rows if r['reassignment_needed']})
    data['printer']['light'] = svc.light_info(printer)
    data['printer']['display_name'] = printer.get('name')
    # The model the printer reports about itself (a K2, K2 Pro or K2 Plus from its build volume) picks the stock photo
    # also for printers registered before detection could tell them apart.
    data['printer']['detected_model'] = ((obs or {}).get('printer') or {}).get('detected_model')
    data['printer']['adapter'] = printer.get('adapter')
    # Filament-unit environment per unit (status, last update, alerts); the chamber stays in `temperatures`.
    await svc.environment.load()
    readings = svc.environment_readings(printer['id'])
    by_unit = {r['unit']: r for r in readings}
    for unit in data.get('units') or []:
        unit['environment'] = by_unit.get(f"{unit.get('kind')}:{int(unit.get('unit_index') or 0)}")
    data['environment'] = readings
    data['environment_alerts'] = [a for a in svc.environment.active_alerts() if a['printer_id'] == printer['id']]
    return data


@app.get('/api/printer/dashboard')
async def printer(printer_id: str | None = None):
    failed = False
    try:
        data = await _native_dashboard(printer_id)
    except HTTPException:
        raise
    except Exception:
        log.exception('native dashboard failed; falling back to the external CFS service')
        data, failed = None, True
        if printer_id is not None:      # never another printer's telemetry for an explicit choice
            raise HTTPException(503, 'Printer dashboard unavailable') from None
    if data is None:
        if printer_id is not None:
            # the bridge answers for its own printer only: never use it for an explicitly chosen one
            raise HTTPException(503, 'Live data for this printer needs Printport monitoring')
        if not app.state.cfs_url:
            if failed:
                raise HTTPException(503, 'Printer dashboard unavailable')
            svc = getattr(app.state, 'printers', None)
            known = [p for p in await svc.printers() if p['adapter'] != 'manual'] if svc else []
            # Not an error: a new installation has no printer, or monitoring is paused on purpose.
            if known:
                return {'configured': False, 'state': 'paused', 'printer': None,
                        'message': 'Monitoring is paused for every printer. Resume it on the Printers page.'}
            return {'configured': False, 'state': 'none', 'printer': None,
                    'message': 'No printer is set up yet. Printport works without one: inventory, labels and profiles are ready.'}
        try:
            response = await app.state.client.get(app.state.cfs_url + '/api/dashboard', follow_redirects=False)
            response.raise_for_status()
            data = response.json()
            if not isinstance(data, dict):
                raise ValueError('Invalid dashboard')
            data['source'] = 'cfs-bridge'
        except (httpx.HTTPError, ValueError) as exc:
            raise HTTPException(503, 'Printer dashboard unavailable') from exc
    if isinstance(data.get('printer'), dict):
        data['printer'].update(api_store.printer_identity(app.state.store, data['printer']))
    return data


@app.get('/api/printer/history')
async def printer_history():
    """Print history recorded natively from the printer (pp_print_job)."""
    if native.engine is None:
        raise HTTPException(503, 'Printer history unavailable')
    async with native.engine.connect() as c:
        rows = (await c.execute(sql_text(
            'SELECT j.*, p.hostname FROM pp_print_job j LEFT JOIN pp_printer p ON p.id = j.printer_id '
            'ORDER BY COALESCE(j.finished_at, j.started_at, 0) DESC LIMIT 50'))).mappings().all()
    return {'events': [{'printer_id': r['hostname'] or r['printer_id'], 'job': r['filename'], 'status': r['status'],
                        'started_at': r['started_at'], 'finished_at': r['finished_at'],
                        'duration_seconds': r['duration_s'], 'filament_used_mm': r['filament_used_mm'],
                        'origin': 'historical'} for r in rows]}


MAX_CAMERA_STREAMS = 2
_camera_streams = 0


@app.get('/api/camera/stream')
async def camera_stream():
    # Only a fixed local video endpoint is proxied; management/API paths and
    # caller-controlled destinations are never exposed. Middleware verifies
    # the Authentik session before this handler runs. Concurrent viewers are
    # bounded to protect the 2 GiB guest and the printer's encoder.
    global _camera_streams
    if _camera_streams >= MAX_CAMERA_STREAMS:
        raise HTTPException(429, 'Camera stream limit reached')
    _camera_streams += 1
    released = False
    def release():
        nonlocal released
        global _camera_streams
        if not released:
            released = True
            _camera_streams -= 1
    client = None
    try:
        client = httpx.AsyncClient(timeout=httpx.Timeout(10, read=30), trust_env=False)
        relay = config.camera_relay_url()
        if relay is None:
            raise ValueError('No camera relay configured')
        request = client.build_request('GET', relay + '/api/stream.mjpeg', params={'src': config.camera_stream()})
        response = await client.send(request, stream=True, follow_redirects=False)
        response.raise_for_status()
        content_type = response.headers.get('content-type', '')
        if not content_type.lower().startswith('multipart/x-mixed-replace;'):
            raise ValueError('Invalid camera stream')
    except (httpx.HTTPError, ValueError) as exc:
        if client is not None:
            await client.aclose()
        release()
        raise HTTPException(503, 'Camera unavailable') from exc
    except BaseException:
        if client is not None:
            await client.aclose()
        release()
        raise
    async def cleanup():
        release()
        await response.aclose()
        await client.aclose()
    async def relay():
        try:
            async for chunk in response.aiter_bytes():
                yield chunk
        finally:
            await cleanup()
    return _ReleasingStream(relay(), cleanup, headers={'Cache-Control': 'no-store', 'Content-Type': content_type})


class _ReleasingStream(StreamingResponse):
    """Release the viewer slot even if the client disconnects before streaming starts."""

    def __init__(self, content, cleanup, **kwargs):
        super().__init__(content, **kwargs)
        self._cleanup = cleanup

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            # Idempotent: release() is guarded and httpx aclose() may repeat.
            await self._cleanup()


def _inventory_barcode(code: str) -> dict | None:
    """A barcode already linked to a product in Printport's own inventory."""
    store = app.state.store
    if not code or len(code) > 128 or not getattr(store, 'filament_barcodes', False):
        return None
    row = store.barcode_lookup(code)
    if not row:
        return None
    return {'id': None, 'filament_id': row.get('filament_id'), 'manufacturer': row.get('manufacturer') or '',
            'name': row.get('name') or '', 'material': row.get('material') or '',
            'color': ('#' + row['color_hex']) if row.get('color_hex') else '', 'provenance': 'Your inventory'}


@app.get('/api/lookup')
async def lookup(barcode: str = ''):
    product = _inventory_barcode(barcode)
    if product is None and app.state.database:
        with sqlite3.connect(app.state.database) as db:
            product = Inventory(db).lookup(barcode)
    if product:
        return {'product': product, 'candidates': [], 'catalog_status': 'local'}
    try:
        candidates = await asyncio.get_running_loop().run_in_executor(app.state.catalog_executor, app.state.ofd.barcode, barcode)
        return {'product': None, 'candidates': candidates, 'catalog_status': 'available'}
    except (OSError, ValueError, sqlite3.DatabaseError):
        return {'product': None, 'candidates': [], 'catalog_status': 'unavailable'}


@app.post('/api/register', status_code=201)
async def register_fixture(request: Request):
    # Demonstration fixture store only. Absent (404) unless PRINTPORT_DEMO_FIXTURES=enabled, so a
    # production installation can never write to temporary storage instead of its inventory.
    if not app.state.database:
        raise HTTPException(404)
    if (request.headers.get('origin') != config.public_origin() or not config.public_origin()
            or request.headers.get('x-fixture-request') != '1'):
        raise HTTPException(403, 'Invalid origin')
    raw = bytearray()
    async for chunk in request.stream():
        raw.extend(chunk)
        if len(raw) > 16384:
            raise HTTPException(400, 'Invalid request size')
    if not raw:
        raise HTTPException(400, 'Invalid request size')
    try:
        import json
        body = json.loads(raw)
        with sqlite3.connect(app.state.database) as db:
            ids = Inventory(db).register(body['product'], body.get('barcode', ''),
                body['quantity'], body.get('price', ''), body.get('location', ''))
        return {'spool_ids': ids, 'fixture': True}
    except (ValueError, KeyError, TypeError) as exc:
        raise HTTPException(400, 'Invalid fixture request') from exc
