"""Printport storage API: settings, preferences, printers, label templates/history.

Every mutating route requires the exact configured HTTPS origin plus the
non-simple header ``X-Printport-Request: 1`` (CSRF protection on top of the
Authentik administrator check enforced by the application middleware).
Secret values are write-only: responses only report whether one is configured.
"""
from __future__ import annotations

import time

import json
import os

from services.printport import config
import re

from fastapi import APIRouter, HTTPException, Request

from services.printport.store import Store, StoreError

router = APIRouter()

KEY_RE = re.compile(r'^[a-z][a-z0-9_.-]{0,63}$')
MAX_BODY = 64 * 1024
MAX_VALUE = 8 * 1024

# Printer model codes observed from the printer's own reports, mapped to the
# owner-confirmed commercial model. Unknown codes fall back to the reported model.
MODEL_CODES = {'F021': ('Creality', 'K2 Combo')}

PRINTER_FIELDS = {'name', 'manufacturer', 'model', 'hostname', 'address', 'adapter', 'config', 'feeders',
                  'capabilities', 'enabled'}
# 'tinzia-cfs': stored adapter id of printers recorded by early versions (CFS bridge); kept so they still load
ADAPTERS = {'tinzia-cfs', 'creality-k2', 'moonraker', 'octoprint', 'bambu-lan', 'prusalink', 'manual'}


def store(request: Request) -> Store:
    return request.app.state.store


def actor(request: Request) -> str | None:
    user = getattr(request.state, 'user', None) or {}
    return user.get('sub')


async def write_body(request: Request, limit: int = MAX_BODY):
    if not config.origin_ok(request.headers):
        raise HTTPException(403, 'Invalid origin')
    if request.method in ('DELETE',):
        return None
    if not (request.headers.get('content-type') or '').split(';')[0].strip() == 'application/json':
        raise HTTPException(415, 'JSON required')
    raw = bytearray()
    async for chunk in request.stream():
        raw.extend(chunk)
        if len(raw) > limit:
            raise HTTPException(413, 'Request too large')
    try:
        return json.loads(raw or b'null')
    except ValueError as exc:
        raise HTTPException(400, 'Invalid JSON') from exc


def _kv(body) -> dict:
    if not isinstance(body, dict) or not body or len(body) > 64:
        raise HTTPException(400, 'Expected an object of settings')
    for key, value in body.items():
        if not KEY_RE.match(key) or len(json.dumps(value)) > MAX_VALUE:
            raise HTTPException(400, f'Invalid setting {key[:64]!r}')
    return body


@router.get('/api/storage/status')
async def storage_status(request: Request):
    return store(request).stats()


@router.get('/api/settings')
async def get_settings(request: Request):
    return {'settings': store(request).get_settings()}


@router.put('/api/settings')
async def put_settings(request: Request):
    body = _kv(await write_body(request))
    return {'settings': store(request).put_settings(body, actor(request))}


@router.get('/api/preferences')
async def get_preferences(request: Request):
    return {'preferences': store(request).get_preferences(actor(request) or 'anonymous')}


@router.put('/api/preferences')
async def put_preferences(request: Request):
    body = _kv(await write_body(request))
    return {'preferences': store(request).put_preferences(actor(request) or 'anonymous', body)}


# -- printers ---------------------------------------------------------------------
def _printer_values(body, partial: bool) -> dict:
    if not isinstance(body, dict):
        raise HTTPException(400, 'Expected an object')
    values = {k: v for k, v in body.items() if k in PRINTER_FIELDS}
    if set(body) - PRINTER_FIELDS - {'id', 'created_at', 'updated_at'}:
        raise HTTPException(400, 'Unknown printer fields')
    for key in ('name', 'manufacturer', 'model', 'hostname', 'address'):
        if key in values and values[key] is not None and (not isinstance(values[key], str) or len(values[key]) > 120):
            raise HTTPException(400, f'Invalid {key}')
    if 'name' in values and not (values['name'] or '').strip():
        raise HTTPException(400, 'Name is required')
    if 'adapter' in values and (not isinstance(values['adapter'], str) or values['adapter'] not in ADAPTERS):
        raise HTTPException(400, 'Unknown adapter')
    for key in ('config', 'capabilities'):
        if key in values and not isinstance(values[key], dict):
            raise HTTPException(400, f'Invalid {key}')
    if 'feeders' in values and not isinstance(values['feeders'], list):
        raise HTTPException(400, 'Invalid feeders')
    if 'enabled' in values:
        values['enabled'] = 1 if values['enabled'] else 0
    if 'config' in values and any(re.search(r'pass|secret|token|key', k, re.I) for k in values['config']):
        raise HTTPException(400, 'Credentials belong in protected secret storage')
    if not partial and not {'name', 'adapter'} <= set(values):
        raise HTTPException(400, 'Name and adapter are required')
    return values


@router.get('/api/printers')
async def list_printers(request: Request):
    return {'printers': store(request).list('printers', order='name')}


@router.post('/api/printers', status_code=201)
async def create_printer(request: Request):
    values = _printer_values(await write_body(request), partial=False)
    try:
        return store(request).insert('printers', values, actor(request))
    except Exception as exc:  # sqlite IntegrityError on duplicate adapter/address
        if 'UNIQUE' in str(exc):
            raise HTTPException(409, 'A printer with this adapter and address already exists') from exc
        raise


@router.patch('/api/printers/{printer_id}')
async def update_printer(printer_id: str, request: Request):
    values = _printer_values(await write_body(request), partial=True)
    row = store(request).update('printers', printer_id, values, actor(request))
    if row is None:
        raise HTTPException(404, 'Printer not found')
    return row


@router.delete('/api/printers/{printer_id}', status_code=204)
async def delete_printer(printer_id: str, request: Request):
    await write_body(request)
    if not store(request).delete('printers', printer_id, actor(request)):
        raise HTTPException(404, 'Printer not found')


def printer_identity(db: Store, reported: dict) -> dict:
    """Resolve the stored printer record for a live printer, creating it once."""
    hostname = reported.get('id') if isinstance(reported.get('id'), str) else None
    if not hostname:
        return {}
    row = db.one('SELECT * FROM printers WHERE hostname=?', (hostname,))
    if row is None:
        manufacturer, model = MODEL_CODES.get(reported.get('model_code'), ('Creality', None))
        if model is None:
            reported_model = reported.get('model') if isinstance(reported.get('model'), str) else ''
            model = reported_model if reported_model and reported_model != hostname else 'Printer'
        try:
            row = db.insert('printers', {
                'name': f'{manufacturer} {model}', 'manufacturer': manufacturer, 'model': model,
                'hostname': hostname, 'address': hostname, 'adapter': 'tinzia-cfs',
                'feeders': [{'kind': 'creality-cfs', 'units': 1}],
                'capabilities': {'telemetry': True, 'camera': True, 'printer_writes': False}},
                actor='system', action='printers.discover')
        except Exception:
            row = db.one('SELECT * FROM printers WHERE hostname=?', (hostname,))
            if row is None:                       # the insert failed for another reason: no identity, not an error
                return {}
    return {'record_id': row['id'], 'display_name': row['name'], 'hostname': hostname,
            'manufacturer': row['manufacturer'], 'model_name': row['model']}


# -- labels -----------------------------------------------------------------------
@router.get('/api/labels/templates')
async def list_templates(request: Request):
    return {'templates': store(request).list('label_templates', order='name')}


@router.post('/api/labels/templates', status_code=201)
async def create_template(request: Request):
    body = await write_body(request)
    if not isinstance(body, dict) or not isinstance(body.get('name'), str) or not body['name'].strip() \
            or len(body['name']) > 80 or not isinstance(body.get('settings'), dict) \
            or len(json.dumps(body['settings'])) > MAX_VALUE:
        raise HTTPException(400, 'Invalid template')
    return store(request).insert('label_templates', {'name': body['name'].strip(), 'settings': body['settings'],
                                                      'is_default': 1 if body.get('is_default') else 0}, actor(request))


@router.delete('/api/labels/templates/{template_id}', status_code=204)
async def delete_template(template_id: str, request: Request):
    await write_body(request)
    if not store(request).delete('label_templates', template_id, actor(request)):
        raise HTTPException(404, 'Template not found')


@router.get('/api/labels/history')
async def label_history(request: Request):
    return {'history': store(request).list('label_history', order='at DESC', limit=200)}


@router.post('/api/labels/history', status_code=201)
async def add_label_history(request: Request):
    body = await write_body(request)
    ids = body.get('spool_ids') if isinstance(body, dict) else None
    if not isinstance(ids, list) or not 0 < len(ids) <= 200 or not all(isinstance(i, (int, str)) and len(str(i)) <= 64 for i in ids):
        raise HTTPException(400, 'Invalid label history entry')
    text = {k: body.get(k) for k in ('template', 'size', 'mode')}
    if any(v is not None and (not isinstance(v, str) or len(v) > 80) for v in text.values()):
        raise HTTPException(400, 'Invalid label history entry')
    import time
    return store(request).insert('label_history', {**text, 'spool_ids': ids, 'at': time.time(),
                                                    'status': 'requested', 'actor': actor(request)}, actor(request))


__all__ = ['router', 'printer_identity', 'write_body', 'actor', 'StoreError']


# -- production Spoolman writes ----------------------------------------------------
from services.printport.spoolman_writer import SpoolmanWriteError  # noqa: E402


def inventory_writes_enabled(request: Request) -> bool:
    """Inventory changes are made only against Printport's native engine after cutover.
    The legacy write path to a standalone Spoolman no longer exists."""
    return getattr(request.app.state, 'inventory_backend', None) == 'native'


def _writer(request: Request):
    if not inventory_writes_enabled(request):
        raise HTTPException(403, 'Inventory changes are available once Printport is the inventory of record')
    return request.app.state.spoolman_writer


def _raise(exc: SpoolmanWriteError):
    detail = {'message': str(exc)}
    if exc.detail is not None:
        detail['detail'] = exc.detail
    raise HTTPException(exc.status, detail) from exc


@router.get('/api/inventory/status')
@router.get('/api/spoolman/status', include_in_schema=False)
async def spoolman_status(request: Request):
    backend = getattr(request.app.state, 'inventory_backend', 'spoolman')
    return {'writes_enabled': inventory_writes_enabled(request), 'backend': backend,
            'record': 'printport' if backend == 'native' else 'spoolman', 'deductions_enabled': False,
            'demo_fixtures': config.demo_fixtures()}


@router.get('/api/inventory/filaments')
@router.get('/api/spoolman/filaments', include_in_schema=False)
async def spoolman_filaments(request: Request):
    writer = request.app.state.spoolman_writer
    try:
        rows = await writer._get('/filament')
        vendors = await writer._get('/vendor')
    except SpoolmanWriteError as exc:
        _raise(exc)
    keep = ('id', 'name', 'material', 'color_hex', 'multi_color_hexes', 'diameter', 'density', 'weight',
            'spool_weight', 'settings_extruder_temp', 'settings_bed_temp', 'article_number', 'comment', 'price')
    return {'filaments': [{**{k: r.get(k) for k in keep}, 'vendor': (r.get('vendor') or {}).get('name'),
                           'vendor_id': (r.get('vendor') or {}).get('id')} for r in rows],
            'vendors': [{'id': v.get('id'), 'name': v.get('name')} for v in vendors]}


@router.get('/api/inventory/spool/{spool_id}')
@router.get('/api/spoolman/spool/{spool_id}', include_in_schema=False)
async def spoolman_spool(spool_id: int, request: Request):
    from services.printport.spoolman import normalize_spool
    try:
        row = await request.app.state.spoolman_writer._get(f'/spool/{spool_id}')
    except SpoolmanWriteError as exc:
        _raise(exc)
    return {'spool': normalize_spool(row), 'raw': {k: row.get(k) for k in (
        'location', 'lot_nr', 'comment', 'price', 'initial_weight', 'spool_weight', 'remaining_weight', 'archived')},
        'filament_raw': {k: (row.get('filament') or {}).get(k) for k in (
        'name', 'material', 'color_hex', 'diameter', 'density', 'weight', 'spool_weight',
        'settings_extruder_temp', 'settings_bed_temp', 'article_number', 'comment', 'price')}}


@router.post('/api/inventory/register', status_code=201)
@router.post('/api/spoolman/register', status_code=201, include_in_schema=False)
async def spoolman_register(request: Request):
    writer = _writer(request)
    body = await write_body(request)
    ai_result_id = body.pop('ai_result_id', None) if isinstance(body, dict) else None
    if ai_result_id is not None and (not isinstance(ai_result_id, str) or not re.fullmatch(r'[0-9a-f]{8,64}', ai_result_id)):
        raise HTTPException(400, 'Invalid ai_result_id')
    from services.printport import api_products
    extras = api_products.registration_extras(body)   # validated before anything is written
    try:
        result = await writer.register(body, actor(request))
    except SpoolmanWriteError as exc:
        _raise(exc)
    if extras:
        result['details'] = await api_products.apply_registration_extras(request, extras, result)
    if ai_result_id:
        _link_ai_result(request, ai_result_id, body, result)
    return result


def _link_ai_result(request: Request, result_id: str, body: dict, result: dict) -> None:
    """Record on the AI identification which registration it led to (only after the spools exist)."""
    store = request.app.state.store
    row = store.get('ai_results', result_id)
    if not row or row.get('kind') not in ('photo', 'url') or not result.get('spool_ids'):
        return
    res = dict(row.get('result') or {})
    res['registration'] = {'request_id': body.get('request_id'), 'filament_id': result.get('filament_id'),
                           'spool_ids': list(result['spool_ids']), 'at': time.time(), 'replayed': bool(result.get('replayed'))}
    store.update('ai_results', result_id, {'result': res, 'status': 'accepted'}, actor(request), 'ai.result.registered')


@router.patch('/api/inventory/{kind}/{item_id}')
@router.patch('/api/spoolman/{kind}/{item_id}', include_in_schema=False)
async def spoolman_edit(kind: str, item_id: int, request: Request):
    writer = _writer(request)
    body = await write_body(request)
    try:
        return await writer.edit(kind, item_id, body, actor(request))
    except SpoolmanWriteError as exc:
        _raise(exc)
