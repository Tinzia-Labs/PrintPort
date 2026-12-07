"""Printer management on the native API (/api/printport/v1): discovery, detection,
add/edit/remove, connection diagnostics, camera configuration, declared feeders.

Everything here talks to printers with read-only requests. Credentials (Bambu access
code, PrusaLink password) are stored as encrypted secrets and never returned.
Camera snapshots are fetched only from the printer's own host or the operator's fixed
relay, decoded and re-encoded as JPEG; no caller-controlled URL is ever proxied.
"""
from __future__ import annotations

import asyncio
import json
import socket
import time
from urllib.parse import urlsplit

import httpx
from fastapi import HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy import text

from services.printport_printers import adapters, discovery
from services.printport import config as app_config
from services.printport.api_native import _native, _person, _rows, api
from services.printport.imaging import ImageRejected, sanitize

CAMERA_MODES = ('none', 'relay', 'snapshot', 'mjpeg')
_EDIT_LOCKS: dict[str, asyncio.Lock] = {}      # one edit per printer at a time (credential rotation)


def _secret_name(printer_id: str) -> str:
    return f'printer.{printer_id}.secret'


def _store(request: Request):
    main = getattr(api.state, 'main_app', None)
    return getattr(request.app.state, 'store', None) or (main.state.store if main else None)


async def _require_unlock_for_secret(request: Request, secret: str | None) -> None:
    """No-login mode with the administrator lock: storing a printer access code or password is sensitive."""
    main = getattr(api.state, 'main_app', None)
    if not secret or main is None or getattr(main.state, 'auth_mode', None) != 'none':
        return
    a = main.state.authorizer
    if await a.lock_enabled() and not await a.unlocked_by(request.headers.get('cookie')):
        raise HTTPException(403, {'message': 'Administrator unlock required', 'admin_unlock_required': True})


def _svc(request: Request):
    svc = request.app.state.printers
    if svc is None:
        raise HTTPException(503, 'Printer service unavailable')
    return svc


async def _printer(request: Request, printer_id: str) -> dict:
    async with _native(request).engine.connect() as c:
        rows = _rows((await c.execute(text('SELECT * FROM pp_printer WHERE id = :i'), {'i': printer_id})).mappings().all())
    if not rows:
        raise HTTPException(404, 'Printer not found')
    p = rows[0]
    p['config'] = p.get('config') if isinstance(p.get('config'), dict) else {}
    return p


def _public(p: dict, store) -> dict:
    info = adapters.REGISTRY.get(p['adapter'])
    cfg = dict(p.get('config') or {})
    return {**p, 'config': cfg, 'support': info.support if info else {}, 'adapter_label': info.label if info else p['adapter'],
            'adapter_note': info.note if info else '', 'credentials': list(info.credentials) if info else [],
            'has_secret': bool(store and store.has_secret(_secret_name(p['id'])))}


# -- discovery and detection -------------------------------------------------------------------
class DiscoverIn(BaseModel):
    subnet: str = Field(max_length=40)


@api.post('/printers/discover', summary='Scan one private /24 for printers (read-only probes)')
async def discover(body: DiscoverIn, request: Request) -> dict:
    _person(request)
    try:
        result = await discovery.scan(body.subnet, _svc(request).client)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    known = {(p['adapter'], adapters.host_of(p.get('address') or '')) for p in await _svc(request).printers()}
    for f in result['printers']:
        f['already_added'] = (f.get('adapter'), adapters.host_of(f['address'])) in known or \
            ('creality-k2' if f.get('adapter') == 'moonraker' else 'moonraker', adapters.host_of(f['address'])) in known
    return result


@api.get('/printers/discover/suggest', summary='Networks to offer for discovery')
async def suggest_subnets(request: Request) -> dict:
    nets = []
    for p in await _svc(request).printers():
        host = adapters.host_of(p.get('address') or '')
        try:
            ip = socket.gethostbyname(host) if host else None
        except OSError:
            ip = None
        if ip and ip.count('.') == 3:
            nets.append('.'.join(ip.split('.')[:3]) + '.0/24')
    return {'subnets': list(dict.fromkeys(nets)) or ['192.168.10.0/24'], 'camera_relay': app_config.camera_relay_url() is not None}


class DetectIn(BaseModel):
    address: str = Field(max_length=200)
    adapter: str | None = Field(default=None, max_length=40)
    serial: str | None = Field(default=None, max_length=40, pattern=r'^[A-Za-z0-9]{6,40}$')
    username: str | None = Field(default=None, max_length=60)
    secret: str | None = Field(default=None, max_length=200)


@api.post('/printers/detect', summary='Detect a printer and its filament systems (read-only queries)')
async def detect_printer(body: DetectIn, request: Request) -> dict:
    _person(request)
    client = _svc(request).client
    kind = body.adapter or 'moonraker'
    try:
        if kind == 'bambu-lan':
            address = adapters.check_address(body.address, 8883)
            if not body.serial or not body.secret:
                return {'address': address, 'adapter': 'bambu-lan', 'needs_credentials': True, 'manufacturer': 'Bambu Lab',
                        'support': adapters.REGISTRY['bambu-lan'].support, 'feeders': []}
            from services.printport_printers import bambu
            report = await bambu.fetch_report(adapters.host_of(address), body.serial, body.secret)
            obs = bambu.normalize(report, body.serial)
            return {'address': address, 'adapter': 'bambu-lan', 'manufacturer': 'Bambu Lab', 'hostname': body.serial,
                    'feeders': sorted({u['kind'] for u in obs['feeders']}), 'units': _unit_summary(obs['feeders']),
                    'support': adapters.REGISTRY['bambu-lan'].support, 'needs_credentials': False}
        if kind == 'prusalink':
            address = adapters.check_address(body.address, 80)
            found = await adapters.detect_prusalink(address, client, body.username, body.secret)
            return {'address': address, **found}
        if kind == 'manual':
            return {'address': None, 'adapter': 'manual', 'feeders': [], 'support': adapters.REGISTRY['manual'].support}
        address = adapters.check_address(body.address)
        found = await adapters.detect(address, client)
        try:
            adapter = adapters.make_adapter(found['adapter'], address, client, found.get('hostname') or 'detect')
            if hasattr(adapter, 'model_lookup'):   # the model was just looked up: the unit inspection does not repeat it
                adapter.model_lookup = False
            obs = await asyncio.wait_for(adapter.observe(), 20)
            found['units'] = _unit_summary(obs.get('feeders') or [])
        except Exception:
            found['units'] = []
        return {'address': address, **found}
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except HTTPException:
        raise
    except Exception as exc:
        hint = {'bambu-lan': 'Check that LAN mode is on, and the serial number and access code.',
                'prusalink': 'Check the address and that PrusaLink is enabled.'}.get(
            kind, 'Check the address and port (usually 7125), and that the printer is on.')
        raise HTTPException(502, f'The printer did not answer ({type(exc).__name__}). {hint}') from exc


def _unit_summary(units: list[dict]) -> list[dict]:
    return [{'kind': u['kind'], 'name': u.get('name'), 'slots': len(u.get('slots') or []),
             'loaded': sum(1 for s in u.get('slots') or [] if s.get('state') == 'loaded'),
             'slot_view': [{'label': s.get('label'), 'state': s.get('state'), 'color': s.get('color'), 'material': s.get('material')}
                           for s in (u.get('slots') or [])[:16]]} for u in units]


# -- add / edit / remove ---------------------------------------------------------------------
class DeclaredFeeder(BaseModel):
    kind: str = Field(max_length=40)
    name: str | None = Field(default=None, max_length=60)
    slots: int | None = Field(default=None, ge=1, le=16)
    prefix: str | None = Field(default=None, max_length=4, pattern=r'^[A-Za-z]{1,4}$')


class CameraIn(BaseModel):
    mode: str = 'none'
    url: str | None = Field(default=None, max_length=300)


class PrinterIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    adapter: str
    address: str | None = Field(default=None, max_length=200)
    hostname: str | None = Field(default=None, max_length=120)
    manufacturer: str | None = Field(default=None, max_length=80)
    model: str | None = Field(default=None, max_length=80)
    serial: str | None = Field(default=None, max_length=40, pattern=r'^[A-Za-z0-9]{6,40}$')
    username: str | None = Field(default=None, max_length=60)
    secret: str | None = Field(default=None, max_length=200)
    declared_feeders: list[DeclaredFeeder] = Field(default_factory=list, max_length=8)
    camera: CameraIn | None = None
    nozzle: str | None = Field(default=None, max_length=10)


def _declared(items: list[DeclaredFeeder]) -> list[dict]:
    out = []
    for d in items:
        if d.kind not in adapters.DECLARABLE:
            raise HTTPException(400, f'Unknown filament system {d.kind}')
        name, default, maximum = adapters.DECLARABLE[d.kind]
        out.append({'kind': d.kind, 'name': (d.name or name).strip()[:60], 'slots': min(d.slots or default, maximum),
                    **({'prefix': d.prefix.upper()} if d.prefix else {})})
    return out


def _camera(cam: CameraIn | None, address: str | None) -> dict:
    if cam is None or cam.mode == 'none':
        return {'mode': 'none'}
    if cam.mode not in CAMERA_MODES:
        raise HTTPException(400, 'Unknown camera mode')
    if cam.mode == 'relay':
        if app_config.camera_relay_url() is None:
            raise HTTPException(400, 'No camera relay is configured on this server')
        return {'mode': 'relay'}
    url = (cam.url or '').strip()
    try:
        parts = urlsplit(url)
        _ = parts.port
    except ValueError:
        raise HTTPException(400, 'Enter a valid camera URL') from None
    if parts.scheme not in ('http', 'https') or not parts.hostname or parts.username or parts.password or parts.fragment:
        raise HTTPException(400, 'Enter the camera URL, e.g. http://192.168.10.50/webcam/?action=snapshot')
    if not address or parts.hostname != adapters.host_of(address):
        raise HTTPException(400, 'The camera must be on the printer itself (same address)')
    return {'mode': cam.mode, 'url': url}


@api.post('/printers', status_code=201, summary='Add a printer (administrator session); starts read-only monitoring')
async def add_printer(body: PrinterIn, request: Request) -> dict:
    await _require_unlock_for_secret(request, body.secret)
    who = _person(request)
    info = adapters.REGISTRY.get(body.adapter)
    if info is None:
        raise HTTPException(400, 'Unknown adapter')
    if info.status != 'implemented':
        raise HTTPException(409, f'{info.label} is not available: {info.note}')
    svc = _svc(request)
    address = None
    if body.adapter != 'manual':
        try:
            address = adapters.check_address(body.address or '', {'bambu-lan': 8883, 'prusalink': 80}.get(body.adapter, 7125))
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
    if body.adapter == 'bambu-lan' and (not body.serial or not body.secret):
        raise HTTPException(400, 'Bambu printers need the serial number and the LAN access code')
    store = _store(request)
    if body.secret and not (store and store.secrets_available):
        raise HTTPException(503, 'Secret storage is not configured; printer credentials cannot be saved')
    cfg = {'declared_feeders': _declared(body.declared_feeders), 'camera': _camera(body.camera, address)}
    if body.serial:
        cfg['serial'] = body.serial
    if body.username:
        cfg['username'] = body.username
    if body.nozzle:
        cfg['nozzle'] = body.nozzle
    pid = await svc.ensure_printer(name=body.name.strip(), adapter=body.adapter, address=address, hostname=body.hostname,
                                   manufacturer=body.manufacturer, model=body.model, config=cfg)
    if body.secret:
        store.set_secret(_secret_name(pid), body.secret, who)
    await svc.restart(pid)
    _audit(request, who, 'printer.add', pid, {'adapter': body.adapter})
    return _public(await _printer(request, pid), store)


class PrinterPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    enabled: bool | None = None
    address: str | None = Field(default=None, max_length=200)
    manufacturer: str | None = Field(default=None, max_length=80)
    model: str | None = Field(default=None, max_length=80)
    serial: str | None = Field(default=None, max_length=40, pattern=r'^[A-Za-z0-9]{6,40}$')
    username: str | None = Field(default=None, max_length=60)
    secret: str | None = Field(default=None, max_length=200)
    declared_feeders: list[DeclaredFeeder] | None = Field(default=None, max_length=8)
    camera: CameraIn | None = None
    nozzle: str | None = Field(default=None, max_length=10)
    light_control: bool | None = Field(default=None, description='Allow switching the chamber light (supported printers only)')


@api.patch('/printers/{printer_id}', summary='Edit a printer or pause/resume monitoring (administrator session)')
async def patch_printer(printer_id: str, body: PrinterPatch, request: Request) -> dict:
    await _require_unlock_for_secret(request, body.secret)
    # One edit per printer at a time (this process serves the API), from reading the row to the restart decision:
    # a concurrent edit can then neither merge into a stale configuration nor have its new credential replaced by
    # another request's compensation.
    async with _EDIT_LOCKS.setdefault(printer_id, asyncio.Lock()):
        return await _edit_printer(printer_id, body, request)


async def _edit_printer(printer_id: str, body: PrinterPatch, request: Request) -> dict:
    who = _person(request)
    p = await _printer(request, printer_id)
    svc = _svc(request)
    sets: dict = {}
    for k in ('name', 'enabled', 'manufacturer', 'model'):
        v = getattr(body, k)
        if v is not None:
            sets[k] = v.strip() if isinstance(v, str) else v
    if body.address is not None and p['adapter'] != 'manual':
        try:
            sets['address'] = adapters.check_address(body.address, {'bambu-lan': 8883, 'prusalink': 80}.get(p['adapter'], 7125))
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
    cfg = dict(p['config'])
    if body.declared_feeders is not None:
        cfg['declared_feeders'] = _declared(body.declared_feeders)
    if body.camera is not None:
        cfg['camera'] = _camera(body.camera, sets.get('address') or p.get('address'))
    for k in ('serial', 'username', 'nozzle'):
        if getattr(body, k) is not None:
            cfg[k] = getattr(body, k) or None
    if body.light_control is not None:
        if body.light_control and not _svc(request).light_info({**p, 'config': {}})['supported']:
            raise HTTPException(400, 'This printer has no supported chamber light control')
        cfg['light_control'] = body.light_control
    if cfg != p['config']:
        sets['config'] = json.dumps(cfg)
    if not sets and not body.secret:
        raise HTTPException(400, 'Nothing to change')
    store = _store(request)
    if body.secret and not (store and store.secrets_available):
        raise HTTPException(503, 'Secret storage is not configured')     # before anything is written
    # The printer row and its credential change together: the secret is written inside the row's transaction, so a
    # failed secret write leaves the address and configuration unchanged (and the poller consistent with them); if
    # the commit fails after the secret was written, the previous secret is put back.
    previous = store.reveal_secret(_secret_name(printer_id)) if body.secret else None
    try:
        async with _native(request).engine.begin() as c:
            if sets:
                await c.execute(text('UPDATE pp_printer SET ' + ', '.join(f'{k} = :{k}' for k in sets) + ', updated_at = :t '
                                     'WHERE id = :i'), {**sets, 't': time.time(), 'i': printer_id})
            if body.secret:
                store.set_secret(_secret_name(printer_id), body.secret, who)
    except Exception:
        if body.secret and store.reveal_secret(_secret_name(printer_id)) != previous:
            if previous is None:
                store.delete_secret(_secret_name(printer_id), who)
            else:
                store.set_secret(_secret_name(printer_id), previous, who)
        raise
    if sets.get('enabled') is False:
        await svc.stop_printer(printer_id)
    elif set(sets) - {'name', 'manufacturer', 'model'} or body.secret:
        if not body.secret and set(sets) == {'config'} \
                and set(k for k in cfg if cfg.get(k) != p['config'].get(k)) == {'light_control'}:
            pass                    # only the light permission changed: monitoring keeps running
        else:
            await svc.restart(printer_id)
    _audit(request, who, 'printer.edit', printer_id, {'fields': sorted(set(sets) | ({'secret'} if body.secret else set()))})
    return _public(await _printer(request, printer_id), store)


async def _delete_printer_rows(request: Request, printer_id: str, confirmed: bool, count_open, refuse) -> None:
    async with _native(request).engine.begin() as c:
        n = (await c.execute(count_open, {'p': printer_id})).scalar_one()
        if n and not confirmed:                # assigned meanwhile
            raise refuse(n)
        await c.execute(text('DELETE FROM pp_slot_state WHERE slot_id IN (SELECT s.id FROM pp_slot s JOIN pp_feeder f '
                             'ON f.id = s.feeder_id WHERE f.printer_id = :p)'), {'p': printer_id})
        await c.execute(text('DELETE FROM pp_slot_assignment WHERE slot_id IN (SELECT s.id FROM pp_slot s JOIN pp_feeder f '
                             'ON f.id = s.feeder_id WHERE f.printer_id = :p)'), {'p': printer_id})
        await c.execute(text('DELETE FROM pp_slot WHERE feeder_id IN (SELECT id FROM pp_feeder WHERE printer_id = :p)'), {'p': printer_id})
        await c.execute(text('DELETE FROM pp_feeder WHERE printer_id = :p'), {'p': printer_id})
        await c.execute(text('UPDATE pp_print_job SET printer_id = NULL WHERE printer_id = :p'), {'p': printer_id})
        await c.execute(text('UPDATE pp_event SET printer_id = NULL WHERE printer_id = :p'), {'p': printer_id})
        await c.execute(text('UPDATE pp_profile SET printer_id = NULL WHERE printer_id = :p'), {'p': printer_id})
        await c.execute(text('DELETE FROM pp_printer WHERE id = :p'), {'p': printer_id})


@api.delete('/printers/{printer_id}', status_code=204, summary='Remove a printer; print history is kept')
async def delete_printer(printer_id: str, request: Request):
    who = _person(request)
    await _printer(request, printer_id)
    confirmed = request.query_params.get('confirm') == 'unassign'
    count_open = text('SELECT COUNT(*) FROM pp_slot_assignment a JOIN pp_slot s ON s.id = a.slot_id JOIN pp_feeder f '
                      'ON f.id = s.feeder_id WHERE f.printer_id = :p AND a.unassigned_at IS NULL')

    def refuse(n):
        return HTTPException(409, f'{n} spool(s) are assigned to this printer. Confirm to unassign them and remove it.')
    if not confirmed:                          # asked first: a cancelled confirmation leaves monitoring running
        async with _native(request).engine.connect() as c:
            n = (await c.execute(count_open, {'p': printer_id})).scalar_one()
        if n:
            raise refuse(n)
    svc = _svc(request)
    await svc.stop_printer(printer_id)
    try:
        await _delete_printer_rows(request, printer_id, confirmed, count_open, refuse)
    except BaseException:
        await svc.restart(printer_id)           # not removed: monitor it again
        raise
    store = _store(request)
    if store and store.has_secret(_secret_name(printer_id)):
        store.delete_secret(_secret_name(printer_id), who)
    _audit(request, who, 'printer.remove', printer_id, {})


@api.get('/printers/{printer_id}', summary='Printer configuration, support levels, latest observation and slots')
async def get_printer(printer_id: str, request: Request) -> dict:
    from services.printport_printers import slots
    p = await _printer(request, printer_id)
    svc = request.app.state.printers
    obs = svc.latest.get(printer_id) if svc else None
    out = _public(p, _store(request))
    out['live'] = {'observation': {k: v for k, v in (obs or {}).items() if k != 'raw'} if obs else None,
                   'error': svc.errors.get(printer_id) if svc else None, 'polling': bool(svc and printer_id in svc.by_printer)}
    out['slots'] = await slots.list_slots(_native(request).engine, printer_id)
    return out


@api.get('/capabilities', summary='Capability support matrix for every adapter')
async def capability_matrix() -> dict:
    return adapters.capability_matrix()


# -- diagnostics --------------------------------------------------------------------------------
@api.post('/printers/{printer_id}/test', summary='Connection test and diagnostics (read-only)')
async def test_printer(printer_id: str, request: Request) -> dict:
    _person(request)
    p = await _printer(request, printer_id)
    svc = _svc(request)
    steps = []

    def step(name, ok, detail='', started=None):
        steps.append({'name': name, 'ok': ok, 'detail': detail,
                      'ms': int((time.monotonic() - started) * 1000) if started else None})
    if p['adapter'] == 'manual':
        step('Connection', True, 'Manual printer: nothing to connect to')
        return {'ok': True, 'steps': steps}
    host = adapters.host_of(p.get('address') or '')
    port = urlsplit(p['address']).port or 80
    t = time.monotonic()
    from services.printport_printers import netguard
    try:
        ip = await netguard.resolve(host, port)
        step('Resolve address', True, ip, t)
    except netguard.BlockedAddress as exc:
        step('Resolve address', False, str(exc), t)
        return {'ok': False, 'steps': steps}
    t = time.monotonic()
    tcp_port = 8883 if p['adapter'] == 'bambu-lan' else port
    try:
        _, w = await asyncio.wait_for(asyncio.open_connection(ip, tcp_port), 4)
        w.close()
        step('Reach printer', True, f'port {tcp_port} open', t)
    except (OSError, asyncio.TimeoutError):
        step('Reach printer', False, f'port {tcp_port} closed or filtered', t)
        return {'ok': False, 'steps': steps}
    t = time.monotonic()
    try:
        adapter = svc.adapter_for(p)
        obs = await asyncio.wait_for(adapter.observe(), 25)
        state = (obs.get('printer') or {}).get('print_status') or (obs.get('printer') or {}).get('state')
        step('Read status', True, f'state {state}', t)
        temps = obs.get('temperatures') or {}
        nz = (temps.get('nozzle') or {}).get('actual') if isinstance(temps.get('nozzle'), dict) else None
        step('Temperatures', nz is not None, f'nozzle {nz:.0f} °C' if nz is not None else 'not reported')
        units = obs.get('feeders') or []
        step('Filament systems', True, ', '.join(f'{u.get("name")} ({len(u.get("slots") or [])} slots)' for u in units) or 'none')
        if obs.get('jobs') is not None and adapters.REGISTRY[p['adapter']].support.get('history') != 'unsupported':
            step('Print history', True, f'{len(obs.get("jobs") or [])} recent jobs')
    except PermissionError as exc:
        step('Read status', False, str(exc), t)
    except Exception as exc:
        step('Read status', False, f'{type(exc).__name__}: {str(exc)[:120]}', t)
    cam = (p['config'] or {}).get('camera') or {}
    if cam.get('mode') not in (None, 'none'):
        t = time.monotonic()
        try:
            _, w, h = await _snapshot(p, svc.client, request.app.state.client)
            step('Camera', True, f'{w}×{h} frame', t)
        except HTTPException as exc:
            step('Camera', False, exc.detail, t)
    ok = all(s['ok'] for s in steps if s['name'] not in ('Temperatures',))
    _audit(request, _person(request), 'printer.test', printer_id, {'ok': ok})
    return {'ok': ok, 'steps': steps}


# -- camera --------------------------------------------------------------------------------------
async def _snapshot(p: dict, client: httpx.AsyncClient, relay_client: httpx.AsyncClient | None = None
                    ) -> tuple[bytes, int, int]:
    """One camera frame. ``client`` is the guarded printer client (camera URLs are on the printer); the relay is
    this installation's own configured service (often loopback or a container address the printer guard refuses),
    so relay frames go through ``relay_client``, the application client."""
    cam = (p.get('config') or {}).get('camera') or {}
    mode = cam.get('mode')
    if mode == 'relay':
        relay = app_config.camera_relay_url()
        if relay is None:
            raise HTTPException(503, 'No camera relay configured')
        url, params = relay + '/api/frame.jpeg', {'src': app_config.camera_stream()}
        client = relay_client or client
    elif mode in ('snapshot', 'mjpeg'):
        url, params = cam.get('url'), None
        if not url or urlsplit(url).hostname != adapters.host_of(p.get('address') or ''):
            raise HTTPException(400, 'Camera URL is not on the printer')
    else:
        raise HTTPException(404, 'No camera configured')
    raw = bytearray()
    try:
        async with client.stream('GET', url, params=params, timeout=httpx.Timeout(8, connect=4),
                                 follow_redirects=False) as resp:
            if resp.status_code != 200:
                raise HTTPException(502, f'Camera answered {resp.status_code}')
            ctype = resp.headers.get('content-type', '').lower()
            async for chunk in resp.aiter_bytes():
                raw.extend(chunk)
                if ctype.startswith('multipart/'):
                    start = raw.find(b'\xff\xd8')
                    end = raw.find(b'\xff\xd9', start + 2) if start >= 0 else -1
                    if end > 0:
                        raw = raw[start:end + 2]
                        break
                if len(raw) > 6 * 1024 * 1024:
                    raise HTTPException(502, 'Camera frame too large')
    except httpx.HTTPError as exc:
        raise HTTPException(502, f'Camera unreachable ({type(exc).__name__})') from exc
    try:
        return await asyncio.to_thread(sanitize, bytes(raw), 1280)
    except ImageRejected as exc:
        raise HTTPException(502, 'Camera did not return an image') from exc


@api.get('/printers/{printer_id}/camera/snapshot', summary='One camera frame (JPEG, metadata removed)')
async def camera_snapshot(printer_id: str, request: Request):
    p = await _printer(request, printer_id)
    data, _, _ = await _snapshot(p, _svc(request).client, request.app.state.client)
    return Response(data, media_type='image/jpeg', headers={'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff'})


class LightIn(BaseModel):
    on: bool = Field(description='true switches the chamber light on, false switches it off')


class LightOut(BaseModel):
    supported: bool = Field(description='The printer adapter has a validated chamber light command')
    allowed: bool = Field(description='Light control is turned on for this printer in Settings → Printers')
    support: str | None = Field(description='Support level: validated, fixture, implemented or unsupported')
    on: bool | None = Field(description='Light state reported by the printer; null when not reported yet')
    level: float | None = Field(description='PWM level 0–1 reported by the printer')
    observed_at: float | None = Field(description='When the state was last read (Unix time)')


@api.get('/printers/{printer_id}/light', response_model=LightOut,
         summary='Chamber light state as reported by the printer',
         description='Read on every poll, so changes made on the printer screen or in the manufacturer app appear here. '
                     'Token scope: printers:read.')
async def get_light(printer_id: str, request: Request) -> dict:
    return _svc(request).light_info(await _printer(request, printer_id))


@api.put('/printers/{printer_id}/light', response_model=LightOut,
         summary='Switch the chamber light on or off',
         description='The only printer command Printport sends. Allowed while printing. Requires an administrator '
                     'session or a token with the printers:light scope, light control turned on for the printer, and a '
                     'printer whose adapter has a validated light command. Every switch is recorded as a printer event. '
                     'Example: `PUT /api/printport/v1/printers/{id}/light` with `{"on": true}`.',
         responses={403: {'description': 'Unsupported printer or light control turned off'},
                    429: {'description': 'Switched less than a second ago'}, 502: {'description': 'Printer did not confirm'}})
async def put_light(printer_id: str, body: LightIn, request: Request) -> dict:
    user = getattr(request.state, 'user', None) or {}
    who = user.get('sub') or 'unknown'
    try:
        out = await _svc(request).set_light(printer_id, body.on, who)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    except OverflowError as exc:
        raise HTTPException(429, str(exc)) from exc
    except (httpx.HTTPError, RuntimeError, ValueError) as exc:
        raise HTTPException(502, f'The printer did not confirm the light change ({type(exc).__name__})') from exc
    _audit(request, who, 'printer.light', printer_id, {'on': out['on']})
    return out


def _audit(request: Request, who, action, target, detail):
    try:
        _store(request).audit(who, action, target, detail)
    except Exception:
        pass


@api.get('/assignments', summary='Open slot assignments across all printers')
async def assignments(request: Request) -> list[dict]:
    async with _native(request).engine.connect() as c:
        return _rows((await c.execute(text(
            'SELECT a.spool_id, a.assigned_at, a.actor, s.label, f.name AS feeder_name, f.kind AS feeder_kind, '
            'p.id AS printer_id, p.name AS printer_name FROM pp_slot_assignment a JOIN pp_slot s ON s.id = a.slot_id '
            'JOIN pp_feeder f ON f.id = s.feeder_id JOIN pp_printer p ON p.id = f.printer_id '
            'WHERE a.unassigned_at IS NULL ORDER BY p.name, f.unit_index, s.position'))).mappings().all())
