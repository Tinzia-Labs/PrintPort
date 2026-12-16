"""Health, version, update information and local sign-in.

* ``/healthz``  liveness: the process answers (no dependencies).
* ``/readyz``   readiness: the database is reachable and the schema is current.
* ``/api/system/version``  installed version, build commit, schema versions (session).
* ``/api/system/updates``  release channel (beta | stable) and the newest release on it,
  read from an operator-configured release feed. Printport never updates itself
  and never talks to Docker: updates are applied by the deployment (Compose, Release
  Manager or another authorized mechanism).
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse
from sqlalchemy import text

from services.printport import ai_identity, auth, config
from services.printport.api_store import actor, write_body

router = APIRouter()
PUBLIC_GET = {'/healthz', '/readyz', '/login', '/setup', '/api/auth/session', '/static/app.css', '/static/auth.js', '/static/mfa.js',
              '/favicon.svg', '/static/printport-icon.svg', '/static/manifest.webmanifest', '/static/printport-icon-192.png'}
PUBLIC_POST = {'/api/auth/login', '/api/auth/login/mfa', '/api/auth/setup', '/api/auth/logout'}
# A session that must set up two-factor first (administrator policy) may only reach these.
ENROL_ONLY = {'/api/auth/session', '/api/auth/mfa', '/api/auth/mfa/begin', '/api/auth/mfa/confirm', '/api/auth/logout',
              '/login', '/setup', '/vendor/zxing-browser-0.1.5.min.js', '/static/mfa.js'}
CHANNELS = ('stable', 'beta')
SEMVER = re.compile(r'^(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z.-]+))?$')
FEED_MAX = 256 * 1024
_feed_cache: dict = {}


# -- health ---------------------------------------------------------------------------
@router.get('/healthz')
async def healthz():
    return {'status': 'ok'}


@router.get('/readyz')
async def readyz(request: Request):
    native = request.app.state.native
    checks = {'database': False, 'inventory_mode': None}
    if native.engine is not None:
        try:
            async with native.engine.connect() as c:
                await c.execute(text('SELECT 1'))
            mode = await native.mode()
            checks['database'] = True               # only once every required check has finished
            checks['inventory_mode'] = mode
        except Exception:
            checks['database'] = False
    # a startup that failed part-way is not ready, even if the database answers (the engine can exist already)
    failed = getattr(request.app.state, 'startup_error', None) is not None
    ready = checks['database'] and not failed
    monitor = getattr(request.app.state, 'camera_relay', None)
    # Informational only: the camera is optional, so it never changes readiness.
    checks['camera_relay'] = monitor.status if monitor is not None else 'off'
    body = {'ready': ready, **checks, 'version': config.build_info()['version']}
    if failed:
        body['reason'] = 'startup failed; see the server log'
    elif not ready:
        body['reason'] = 'database unavailable'
    return JSONResponse(body, status_code=200 if ready else 503)


# -- version and updates --------------------------------------------------------------
async def _schema(request: Request) -> dict:
    native = request.app.state.native
    out = {'inventory': None, 'printport': None, 'compatible_from': None}
    if native.engine is None:
        return out
    from services.printport_inventory import schema
    async with native.engine.connect() as c:
        info = await c.run_sync(schema.compatibility)
        out['inventory'] = (await c.execute(text('SELECT version_num FROM alembic_version'))).scalar()
    out['printport'], out['compatible_from'] = info['version'], info['compatible_from']
    out['supported'] = info['supported']
    return out


@router.get('/api/system/camera-relay')
async def camera_relay(request: Request, recheck: bool = False):
    monitor = getattr(request.app.state, 'camera_relay', None)
    if monitor is None:
        return {'status': 'off'}
    if recheck:
        await monitor.probe()
    return monitor.snapshot()


@router.get('/api/system/version')
async def version(request: Request):
    mode = request.app.state.auth_mode
    detail = {'mode': mode}
    if mode == 'none':
        a = request.app.state.authorizer
        detail |= {'allowed_networks': [str(n) for n in config.allowed_networks()],
                   'admin_lock': await a.lock_enabled() if isinstance(a, auth.NoLoginAuthorizer) else False}
    return {**config.build_info(), 'schema': await _schema(request), 'auth': mode, 'auth_detail': detail}


def _parse(v: str):
    m = SEMVER.match(v or '')
    if not m:
        return None
    pre = m.group(4)
    # Release ordering: 1.2.0-beta.2 < 1.2.0; numeric parts compare numerically.
    pre_key = tuple((0, int(p)) if p.isdigit() else (1, p) for p in pre.split('.')) if pre else None
    return (int(m.group(1)), int(m.group(2)), int(m.group(3)), 0 if pre else 1, pre_key or ())


def newer(candidate: str, installed: str) -> bool:
    a, b = _parse(candidate), _parse(installed)
    return bool(a and b and a > b)


def _channel(request: Request) -> str:
    try:
        value = request.app.state.store.get_settings().get('update_channel')
    except Exception:
        value = None
    return value if value in CHANNELS else (config.build_info()['channel_default'] if
                                            config.build_info()['channel_default'] in CHANNELS else 'stable')


def feed_url() -> str | None:
    raw = config.env('PRINTPORT_RELEASE_FEED_URL')
    if not raw:
        return None
    parts = urlsplit(raw)
    if parts.scheme != 'https' or not parts.hostname or parts.username or parts.password:
        return None
    return raw


async def _feed(client: httpx.AsyncClient, url: str, force: bool) -> dict:
    cached = _feed_cache.get(url)
    if cached and not force and time.time() - cached['at'] < 6 * 3600:
        return cached
    try:
        async with client.stream('GET', url, follow_redirects=False, timeout=10) as r:
            if r.status_code != 200:
                raise ValueError(f'release feed answered {r.status_code}')
            raw = bytearray()
            async for chunk in r.aiter_bytes():
                raw.extend(chunk)
                if len(raw) > FEED_MAX:
                    raise ValueError('release feed too large')
        data = json.loads(raw)
        if not isinstance(data, dict) or not isinstance(data.get('channels'), dict):
            raise ValueError('invalid release feed')
        entry = {'at': time.time(), 'data': data, 'error': None}
    except (httpx.HTTPError, ValueError) as exc:
        entry = {'at': time.time(), 'data': cached['data'] if cached else None, 'error': str(exc)[:200]}
    _feed_cache[url] = entry
    return entry


def _release(entry) -> dict | None:
    if not isinstance(entry, dict) or not _parse(str(entry.get('version', ''))):
        return None
    digest = entry.get('digest')
    if digest is not None and not re.fullmatch(r'sha256:[0-9a-f]{64}', str(digest)):
        digest = None
    notes = entry.get('notes')
    notes_url = entry.get('notes_url') if isinstance(entry.get('notes_url'), str) and entry['notes_url'].startswith('https://') else None
    return {'version': entry['version'], 'published_at': entry.get('published_at'),
            'image': entry.get('image') if isinstance(entry.get('image'), str) else None, 'digest': digest,
            'notes': notes[:8000] if isinstance(notes, str) else None, 'notes_url': notes_url}


@router.get('/api/system/updates')
async def updates(request: Request, refresh: bool = False):
    info = config.build_info()
    channel = _channel(request)
    out = {'installed': info['version'], 'commit': info['commit'], 'built_at': info['built_at'], 'channel': channel,
           'channels': list(CHANNELS), 'schema': await _schema(request), 'available': None,
           'feed_configured': False, 'checked_at': None, 'error': None,
           'apply': 'Updates are applied by your deployment (set the new version in .env, then '
                    'docker compose pull && docker compose up -d). Printport never updates itself.'}
    url = feed_url()
    if url is None:
        out['status'] = 'not_configured'
        return out
    out['feed_configured'] = True
    feed = await _feed(request.app.state.client, url, refresh)
    out['checked_at'], out['error'] = feed['at'], feed['error']
    release = _release((feed['data'] or {}).get('channels', {}).get(channel)) if feed['data'] else None
    out['available'] = release
    if release is None:
        out['status'] = 'unknown' if feed['error'] else 'no_release'
    else:
        out['status'] = 'update_available' if newer(release['version'], info['version']) else 'up_to_date'
    return out


@router.put('/api/system/updates/channel')
async def set_channel(request: Request):
    body = await write_body(request)
    if not isinstance(body, dict) or body.get('channel') not in CHANNELS:
        raise HTTPException(400, 'Choose beta or stable')
    store = request.app.state.store
    store.put_settings({**store.get_settings(), 'update_channel': body['channel']}, actor(request))
    return {'channel': body['channel']}


# -- local sign-in ----------------------------------------------------------------------
PAGE = Path(__file__).with_name('static') / 'auth.html'


def _local(request: Request) -> auth.LocalAuthenticator:
    authorizer = request.app.state.authorizer
    if request.app.state.auth_mode != 'local' or not isinstance(authorizer, auth.LocalAuthenticator) \
            or authorizer.engine is None:
        raise HTTPException(404)
    return authorizer


@router.get('/login', response_class=HTMLResponse)
@router.get('/setup', response_class=HTMLResponse)
async def auth_page(request: Request):
    if request.app.state.auth_mode == 'none':
        from fastapi.responses import RedirectResponse
        return RedirectResponse('/', status_code=303)          # nothing to sign in to
    if request.app.state.auth_mode != 'local':
        raise HTTPException(404)
    # One canonical page per state: /setup only while no account exists, /login afterwards.
    local = _local(request)
    try:
        setup_required = not await local.has_users()
    except Exception:   # noqa: BLE001 - database not ready: show the page; it reports the problem itself
        setup_required = None
    want = {True: '/setup', False: '/login'}.get(setup_required)
    if want and request.url.path != want:
        from fastapi.responses import RedirectResponse
        return RedirectResponse(want + (('?' + request.url.query) if request.url.query else ''), status_code=303)
    return HTMLResponse(PAGE.read_text(encoding='utf8'), headers={'Cache-Control': 'no-store'})


@router.get('/api/auth/session')
async def session(request: Request, response: Response):
    response.headers['Cache-Control'] = 'no-store'      # who is signed in: never cached, varies by cookie
    mode = request.app.state.auth_mode
    if mode == 'none':
        a = request.app.state.authorizer
        lock = await a.lock_enabled() if isinstance(a, auth.NoLoginAuthorizer) else False
        unlocked = await a.unlocked_by(request.headers.get('cookie')) if lock else None
        person = None
        if isinstance(a, auth.NoLoginAuthorizer):
            p = await a.personal(request.headers.get('cookie'))
            person = ai_identity.identity_for(p or (await a.unlocked_by(request.headers.get('cookie')) if lock else None))
        return {'mode': 'none', 'signed_in': True, 'user': {'name': 'Printport'}, 'admin_lock': lock,
                'unlocked': bool(unlocked), 'unlocked_as': unlocked['name'] if unlocked else None,
                'personal_sign_in': bool(a.local) and await a.local.has_users() if isinstance(a, auth.NoLoginAuthorizer) else False,
                'person': {'name': person['name']} if person else None}
    if mode != 'local':
        return {'mode': mode}
    local = _local(request)
    try:
        user = await local.authorize(request.headers.get('cookie'))
    except (auth.Unauthorized, auth.AuthorizationUnavailable):
        user = None
    return {'mode': mode, 'setup_required': not await local.has_users(), 'signed_in': user is not None,
            'user': {'name': user['name'], 'mfa': user.get('mfa', False)} if user else None,
            'mfa_enroll_required': bool(user and user.get('mfa_enroll_required'))}


async def _form(request: Request, limit: int = 4096) -> dict:
    if not config.origin_ok(request.headers):
        raise HTTPException(403, 'Invalid origin')
    raw = bytearray()
    async for chunk in request.stream():            # unauthenticated routes: never buffer past the limit
        raw.extend(chunk)
        if len(raw) > limit:
            raise HTTPException(413)
    try:
        body = json.loads(raw or b'{}')
    except ValueError as exc:
        raise HTTPException(400, 'Invalid request') from exc
    if not isinstance(body, dict):
        raise HTTPException(400, 'Invalid request')
    return body


def _client_key(request: Request) -> str:
    return config.client_address(request.client.host if request.client else None, request.headers.get('x-forwarded-for'))


@router.post('/api/auth/login')
async def login(request: Request):
    local = _local(request)
    body = await _form(request)
    try:
        out = await local.begin_login(str(body.get('username', '')), str(body.get('password', '')), _client_key(request),
                                      request.headers.get('user-agent', ''))
    except PermissionError as exc:
        raise HTTPException(401, str(exc)) from exc
    if 'ticket' in out:     # password correct; the second factor follows (no session yet)
        return {'signed_in': False, 'mfa_required': True, 'ticket': out['ticket']}
    return JSONResponse({'signed_in': True, 'mfa_enroll_required': out['mfa_enroll_required']},
                        headers={'Set-Cookie': auth.session_cookie(out['token'])})


@router.post('/api/auth/login/mfa')
async def login_mfa(request: Request):
    local = _local(request)
    body = await _form(request)
    try:
        token = await local.finish_login(str(body.get('ticket', '')), str(body.get('code', '')), _client_key(request),
                                         request.headers.get('user-agent', ''))
    except PermissionError as exc:
        raise HTTPException(401, str(exc)) from exc
    return JSONResponse({'signed_in': True}, headers={'Set-Cookie': auth.session_cookie(token)})


@router.post('/api/auth/logout')
async def logout(request: Request):
    local = _local(request)
    await _form(request)
    await local.logout(auth._cookie_value(request.headers.get('cookie'), auth.COOKIE))
    return JSONResponse({'signed_in': False}, headers={'Set-Cookie': auth.session_cookie('', 0)})


@router.post('/api/auth/setup', status_code=201)
async def setup(request: Request):
    local = _local(request)
    body = await _form(request)
    try:
        await local.setup(str(body.get('code', '')), body.get('username'), body.get('password'))
        token = await local.login(str(body.get('username', '')).strip(), str(body.get('password', '')),
                                  _client_key(request), request.headers.get('user-agent', ''))
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return JSONResponse({'signed_in': True}, status_code=201, headers={'Set-Cookie': auth.session_cookie(token)})


# -- account management (local sign-in; every account is an administrator) ---------------------
def _me(request: Request) -> dict:
    user = getattr(request.state, 'user', None) or {}
    if user.get('auth') != 'local' or not user.get('uid'):
        raise HTTPException(403, 'Account management needs a signed-in Printport account')
    return user


def _user_error(exc: Exception):
    if isinstance(exc, LookupError):
        raise HTTPException(404, str(exc)) from exc
    if isinstance(exc, PermissionError):
        raise HTTPException(403, str(exc)) from exc
    raise HTTPException(400, str(exc)) from exc


@router.get('/api/auth/users')
async def list_users(request: Request):
    local, me = _local(request), _me(request)
    return {'users': [u | {'me': u['id'] == me['uid']} for u in await local.users()]}


@router.post('/api/auth/users', status_code=201)
async def create_user(request: Request):
    local, me = _local(request), _me(request)
    body = await _form(request)
    try:
        user = await local.create_user(body.get('username'), body.get('password'), 'admin', actor=me['sub'])
    except ValueError as exc:
        _user_error(exc)
    return user


@router.post('/api/auth/users/{user_id}/{action}')
async def user_action(user_id: str, action: str, request: Request):
    local, me = _local(request), _me(request)
    body = await _form(request)
    try:
        if action in ('disable', 'enable'):
            await local.set_disabled(user_id, action == 'disable', me['sub'])
            return {'ok': True}
        if action == 'password':
            await local.reset_password(user_id, body.get('password'), me['sub'])
            return {'ok': True, 'signed_out': True}
        if action == 'sign-out':
            return {'revoked': await local.revoke_sessions(user_id, me['sub'])}
        if action == 'mfa-reset':
            await local.reset_mfa(user_id, me['sub'], me['uid'])
            return {'ok': True, 'signed_out': True}
    except (ValueError, LookupError) as exc:
        _user_error(exc)
    raise HTTPException(404)


@router.get('/api/auth/sessions')
async def my_sessions(request: Request):
    local, me = _local(request), _me(request)
    return {'sessions': await local.sessions(me['uid'], me.get('session'))}


@router.post('/api/auth/sessions/{handle}/revoke')
async def revoke_session(handle: str, request: Request):
    local, me = _local(request), _me(request)
    await _form(request)
    if handle == 'others':
        sessions = await local.sessions(me['uid'], me.get('session'))
        n = 0
        for s in sessions:
            if not s['current']:
                n += await local.revoke_sessions(me['uid'], me['sub'], s['id'])
        return {'revoked': n}
    n = await local.revoke_sessions(me['uid'], me['sub'], handle)
    if not n:
        raise HTTPException(404, 'No such session')
    return {'revoked': n, 'signed_out': handle == me.get('session')}


@router.post('/api/auth/password')
async def change_password(request: Request):
    local, me = _local(request), _me(request)
    body = await _form(request)
    try:
        if me.get('mfa'):
            # password first, so a wrong password never consumes a one-time code
            await local._step_up(me['uid'], password=str(body.get('current', '')), code=str(body.get('code', '')))
        name = await local.change_own_password(me['uid'], str(body.get('current', '')), body.get('password'))
        token = await local._issue(me['uid'], name, _client_key(request), request.headers.get('user-agent', ''), 'password-change')
    except (ValueError, PermissionError) as exc:
        _user_error(exc)
    from sqlalchemy import text
    from services.printport import ai
    async with local.engine.connect() as c:
        new_hash = (await c.execute(text('SELECT password_hash FROM pp_user WHERE id = :i'), {'i': me['uid']})).scalar()
    ai.rebind_person(request.app.state.store, 'user:' + str(me['uid']), me.get('cred'),
                     auth.credential_generation(new_hash), me['sub'])
    return JSONResponse({'changed': True, 'other_sessions_signed_out': True}, headers={'Set-Cookie': auth.session_cookie(token)})


# -- two-factor authentication (TOTP) ------------------------------------------------------------
@router.get('/api/auth/mfa')
async def mfa_status(request: Request):
    local, me = _local(request), _me(request)
    return await local.mfa_status(me['uid'])


@router.post('/api/auth/mfa/begin')
async def mfa_begin(request: Request):
    """Start setting up an authenticator app (password required; replacing an active one also needs its current
    code or a recovery code). Returns the new secret and the otpauth URI for the QR code once, to the account
    owner only, uncached; nothing is stored until a code from it is confirmed."""
    local, me = _local(request), _me(request)
    body = await _form(request)
    try:
        code = body.get('code')
        return JSONResponse(await local.mfa_begin(me['uid'], me['name'], str(body.get('password', '')),
                                                  str(code) if code is not None else None),
                            headers={'Cache-Control': 'no-store'})
    except (ValueError, PermissionError) as exc:
        _user_error(exc)


@router.post('/api/auth/mfa/confirm')
async def mfa_confirm(request: Request):
    local, me = _local(request), _me(request)
    body = await _form(request)
    try:
        codes = await local.mfa_confirm(me['uid'], str(body.get('code', '')), me.get('session'), me['sub'])
    except (ValueError, PermissionError) as exc:
        _user_error(exc)
    return JSONResponse({'enabled': True, 'recovery_codes': codes, 'other_sessions_signed_out': True},
                        headers={'Cache-Control': 'no-store'})


@router.post('/api/auth/mfa/disable')
async def mfa_disable(request: Request):
    local, me = _local(request), _me(request)
    body = await _form(request)
    try:
        await local.mfa_disable(me['uid'], str(body.get('password', '')), str(body.get('code', '')), me.get('session'), me['sub'])
    except (ValueError, PermissionError) as exc:
        _user_error(exc)
    return {'enabled': False, 'other_sessions_signed_out': True}


@router.post('/api/auth/mfa/recovery-codes')
async def mfa_recovery_codes(request: Request):
    local, me = _local(request), _me(request)
    body = await _form(request)
    try:
        codes = await local.new_recovery_codes(me['uid'], str(body.get('password', '')), str(body.get('code', '')), me['sub'])
    except (ValueError, PermissionError) as exc:
        _user_error(exc)
    return JSONResponse({'recovery_codes': codes}, headers={'Cache-Control': 'no-store'})


@router.get('/api/auth/policy')
async def auth_policy(request: Request):
    local, _ = _local(request), _me(request)
    return await local.policy()


@router.put('/api/auth/policy')
async def set_auth_policy(request: Request):
    local, me = _local(request), _me(request)
    body = await _form(request)
    if not isinstance(body.get('require_mfa'), bool):
        raise HTTPException(400, 'require_mfa must be true or false')
    try:
        return await local.set_policy(body['require_mfa'], me['uid'], me['sub'], str(body.get('password', '')), str(body.get('code', '')))
    except (ValueError, PermissionError) as exc:
        _user_error(exc)


@router.get('/api/auth/history')
async def auth_history(request: Request, limit: int = 50):
    local, _ = _local(request), _me(request)
    return {'events': await local.auth_history(limit)}


# -- no-login mode: optional administrator lock -----------------------------------------------------
def _nologin(request: Request) -> auth.NoLoginAuthorizer:
    a = request.app.state.authorizer
    if request.app.state.auth_mode != 'none' or not isinstance(a, auth.NoLoginAuthorizer) or a.local is None:
        raise HTTPException(404)
    return a


@router.post('/api/auth/unlock')
async def admin_unlock(request: Request):
    """No-login mode with the administrator lock: unlock sensitive operations for 15 minutes in this browser
    (password of a local administrator account, plus a two-factor code when that account has one)."""
    a = _nologin(request)
    body = await _form(request)
    if not await a.lock_enabled():
        return {'unlocked': True, 'lock': False}
    try:
        token = await a.unlock(str(body.get('username', '')), str(body.get('password', '')), str(body.get('code', '')),
                               _client_key(request), request.headers.get('user-agent', ''))
    except PermissionError as exc:
        raise HTTPException(401, str(exc)) from exc
    return JSONResponse({'unlocked': True, 'minutes': auth.UNLOCK_TTL // 60},
                        headers={'Set-Cookie': auth.session_cookie(token, auth.UNLOCK_TTL, auth.ADMIN_COOKIE)})


@router.post('/api/auth/personal')
async def personal_sign_in(request: Request):
    """No-login mode: sign in as yourself for your own AI authorizations (a ChatGPT plan). The web app stays
    open without this; it grants no administration (sensitive operations still need the unlock)."""
    a = _nologin(request)
    body = await _form(request)
    try:
        token = await a.unlock(str(body.get('username', '')), str(body.get('password', '')), str(body.get('code', '')),
                               _client_key(request), request.headers.get('user-agent', ''), purpose='personal')
    except PermissionError as exc:
        raise HTTPException(401, str(exc)) from exc
    return JSONResponse({'signed_in_as': str(body.get('username', '')), 'hours': auth.PERSONAL_TTL // 3600},
                        headers={'Set-Cookie': auth.session_cookie(token, auth.PERSONAL_TTL, auth.PERSONAL_COOKIE)})


@router.post('/api/auth/personal/end')
async def personal_sign_out(request: Request):
    a = _nologin(request)
    await _form(request)
    await a.end_personal(request.headers.get('cookie'))
    return JSONResponse({'signed_in_as': None}, headers={'Set-Cookie': auth.session_cookie('', 0, auth.PERSONAL_COOKIE)})


@router.post('/api/auth/lock')
async def admin_lock(request: Request):
    a = _nologin(request)
    await _form(request)
    token = auth._cookie_value(request.headers.get('cookie'), auth.ADMIN_COOKIE)
    if token:
        await a.local.logout(token, auth.COOKIE_PURPOSE[auth.ADMIN_COOKIE])
    return JSONResponse({'unlocked': False}, headers={'Set-Cookie': auth.session_cookie('', 0, auth.ADMIN_COOKIE)})
