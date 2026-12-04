"""Product details, specifications, photographs and specification lookup.

* ``GET  /api/inventory/product/{id}``            product (filament) + spec + photos + spools
* ``PUT  /api/inventory/product/{id}/spec``       manual edit (with locks) or confirmed import
* ``POST /api/inventory/product/{id}/images``     attach an uploaded photo to the product
* ``POST /api/inventory/spool/{id}/images``       attach an uploaded photo to one spool
* ``DELETE /api/inventory/images/{digest}``       detach a photo (the file stays until cleanup)
* ``POST /api/catalog/specs``                     published specifications for a described product

Specification lookup reads the Open Filament Database (MIT) and SpoolmanDB. It never
asks an AI model to recall specifications from memory: every proposed value carries
the source it came from and is applied only after review.
"""
from __future__ import annotations

import asyncio
import contextlib
import hmac
import ipaddress
import json
import logging
import re
import secrets
import sqlite3

from fastapi import APIRouter, HTTPException, Request

from services.printport import products
from services.printport.api_store import actor, inventory_writes_enabled, write_body
from services.printport.spoolman_writer import SpoolmanWriteError

log = logging.getLogger('printport')

router = APIRouter()


def _engine(request: Request):
    native = getattr(request.app.state, 'native', None)
    if native is None or native.engine is None:
        raise HTTPException(503, 'Inventory unavailable')
    return native.engine


def _writable(request: Request):
    if not inventory_writes_enabled(request):
        raise HTTPException(403, 'Inventory changes are available once Printport is the inventory of record')
    return _engine(request)


def _raise(exc: products.ProductError):
    raise HTTPException(exc.status, str(exc)) from exc


def _audit(request: Request):
    return getattr(request.app.state.store, 'audit', None)


_SECRET_KEY = re.compile(r'pass|secret|token|key|auth|cookie|credential|session|otp|recovery|api', re.I)
_EDGE_PUNCTUATION = '.,;:!?()[]{}<>"\''
_ACTOR_REF_KEY = secrets.token_bytes(32)


def _actor_ref(value) -> str | None:
    """The kind of account and a reference that is stable for this process, never the user name or address."""
    if value is None:
        return None
    text = str(value)
    kind = text.split(':', 1)[0] if ':' in text and text.split(':', 1)[0] in ('local', 'token', 'authentik') else \
        ('nologin' if text == 'nologin' else 'user')
    return f'{kind}-' + hmac.new(_ACTOR_REF_KEY, text.encode(), 'sha256').hexdigest()[:12]


def _log_safe(value, depth: int = 0):
    """A copy of an audit detail for the application log: values under credential-like keys are dropped, and
    e-mail addresses, IP addresses and URLs in text are replaced. Numbers, booleans and field names stay."""
    if depth > 4:
        return '[nested]'
    if isinstance(value, dict):
        return {str(k)[:60]: '[redacted]' if _SECRET_KEY.search(str(k)) else _log_safe(v, depth + 1)
                for k, v in list(value.items())[:50]}
    if isinstance(value, (list, tuple)):
        return [_log_safe(v, depth + 1) for v in list(value)[:50]]
    if value is None or isinstance(value, (bool, int, float)):
        return value
    # one pass over whitespace-separated words (no backtracking regular expression over the whole value)
    return ' '.join(_redact_word(w) for w in str(value)[:2000].split())[:120]


def _redact_word(word: str) -> str:
    if '://' in word:
        return '[url]'
    if '@' in word:
        return '[email]'
    core = word.strip(_EDGE_PUNCTUATION)
    host = core.rsplit('%', 1)[0]                       # an IPv6 zone index
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return word
    return word.replace(core, '[address]')


def _record_audit(request: Request, *records: tuple) -> None:
    """Write audit records (actor, action, target, detail) for a change that has already committed. A failure never
    turns the saved change into an error response. Each record that could not be written is logged so the
    operator can restore the change's content: action, target and detail, with the actor as a reference and the
    detail passed through _log_safe, so the log never receives credentials, user names, e-mail or IP addresses."""
    audit = _audit(request)
    for record in records:
        try:
            if audit is None:
                raise RuntimeError('no audit store')
            audit(*record)
        except Exception as exc:
            entry = json.dumps({'actor': _actor_ref(record[0]), 'action': _log_safe(record[1]),
                                'target': _log_safe(record[2]), 'detail': _log_safe(record[3])},
                               default=str, sort_keys=True)
            # JSON escapes control characters; the replace calls keep the record on one log line regardless.
            # Only the exception type is logged: its message or traceback could carry the values redacted above.
            log.error('Audit record not written for a committed change (%s): %s', type(exc).__name__,
                      entry.replace('\r', '').replace('\n', ''))


async def _filament(request: Request, filament_id: int) -> dict:
    try:
        return await request.app.state.spoolman_writer._get(f'/filament/{filament_id}')
    except SpoolmanWriteError as exc:
        raise HTTPException(exc.status if exc.status in (404, 503) else 502, str(exc)) from exc


def spec_fields() -> list[dict]:
    return [{'key': k, 'kind': v[0], 'min': v[1] if v[0] == 'num' else None, 'max': v[2] if v[0] == 'num' else None,
             'options': list(v[1]) if v[0] == 'enum' else None} for k, v in products.SPEC_FIELDS.items()]


def _overwrite_list(body) -> list[str]:
    """Validated before anything is written: a list of at most 40 field names (omitted or empty: none)."""
    value = body.get('overwrite_manual') if isinstance(body, dict) else None
    if value is None:
        return []
    if not isinstance(value, list) or len(value) > 40 or not all(isinstance(k, str) and 0 < len(k) <= 64 for k in value):
        raise HTTPException(400, 'overwrite_manual must be a list of field names')
    return value


@router.get('/api/inventory/product/{filament_id}')
async def product(filament_id: int, request: Request):
    engine = _engine(request)
    filament = await _filament(request, filament_id)
    spool_ids = await products.spool_ids_for(engine, filament_id)
    barcodes = []
    try:
        barcodes = [r['code'] for r in request.app.state.store.query(
            'SELECT code FROM barcodes WHERE filament_id=? ORDER BY created_at', (filament_id,))]
    except Exception:
        pass
    from sqlalchemy import select
    from services.printport_inventory.schema import pp_profile
    async with engine.connect() as c:
        profiles = [dict(r._mapping) for r in (await c.execute(
            select(pp_profile.c.id, pp_profile.c.name, pp_profile.c.printer_model, pp_profile.c.nozzle,
                   pp_profile.c.state, pp_profile.c.favorite, pp_profile.c.version)
            .where(pp_profile.c.filament_id == filament_id).order_by(pp_profile.c.name))).all()]
    return {'filament': filament, 'spec': await products.get_spec(engine, filament_id), 'profiles': profiles,
            'images': await products.images_for(engine, filament_id=filament_id),
            'spool_ids': spool_ids, 'barcodes': barcodes, 'fields': spec_fields(),
            'writable': inventory_writes_enabled(request)}


@router.put('/api/inventory/product/{filament_id}/spec')
async def put_spec(filament_id: int, request: Request):
    engine = _writable(request)
    body = await write_body(request)
    if not isinstance(body, dict) or not isinstance(body.get('values', {}), dict):
        raise HTTPException(400, 'Invalid specification change')
    await _filament(request, filament_id)
    mode = body.get('mode', 'manual')
    if mode not in ('manual', 'replace'):
        raise HTTPException(400, 'Invalid mode')
    try:
        source = {'source': 'manual'} if mode == 'manual' else products.clean_source(body.get('source'))
        if mode == 'replace' and source['source'] == 'manual':
            raise products.ProductError(400, 'An import needs its source')
        return await products.merge_spec(engine, filament_id, body.get('values') or {}, source, mode=mode,
                                         actor=actor(request), locks=body.get('locks') if mode == 'manual' else None,
                                         audit=lambda *record: _record_audit(request, record),
                                         overwrite_manual=_overwrite_list(body))
    except products.ProductError as exc:
        _raise(exc)


def _digest(body) -> str:
    if not isinstance(body, dict) or not isinstance(body.get('image'), str):
        raise HTTPException(400, 'Choose an uploaded image')
    return body['image']


@router.post('/api/inventory/product/{filament_id}/images', status_code=201)
async def add_product_image(filament_id: int, request: Request):
    engine = _writable(request)
    body = await write_body(request)
    digest = _digest(body)
    kind = body.get('kind', 'product')
    if kind not in ('product', 'label_photo'):
        raise HTTPException(400, 'Invalid image kind')
    await _filament(request, filament_id)
    _require_file(request, digest)
    try:
        image = await products.attach_image(engine, digest, kind=kind, filament_id=filament_id, actor=actor(request))
    except products.ProductError as exc:
        _raise(exc)
    _record_audit(request, (actor(request), 'product.image.attach', filament_id, {'image': digest[:16], 'kind': kind}))
    return image


@router.post('/api/inventory/spool/{spool_id}/images', status_code=201)
async def add_spool_image(spool_id: int, request: Request):
    engine = _writable(request)
    body = await write_body(request)
    digest = _digest(body)
    try:
        await request.app.state.spoolman_writer._get(f'/spool/{spool_id}')
    except SpoolmanWriteError as exc:
        raise HTTPException(404 if exc.status == 404 else 503, str(exc)) from exc
    _require_file(request, digest)
    try:
        image = await products.attach_image(engine, digest, kind='spool_photo', spool_id=spool_id, actor=actor(request))
    except products.ProductError as exc:
        _raise(exc)
    _record_audit(request, (actor(request), 'spool.image.attach', spool_id, {'image': digest[:16]}))
    return image


@router.delete('/api/inventory/images/{digest}', status_code=204)
async def remove_image(digest: str, request: Request):
    engine = _writable(request)
    await write_body(request)
    try:
        if not await products.detach_image(engine, digest):
            raise HTTPException(404, 'Image not found')
    except products.ProductError as exc:
        _raise(exc)
    _record_audit(request, (actor(request), 'image.detach', digest[:16], {}))


def _require_file(request: Request, digest: str):
    from services.printport.api_ai import _uploads
    from services.printport.imaging import ImageRejected
    try:
        if not _uploads(request).path(digest).exists():
            raise HTTPException(404, 'Image not found; upload it again')
    except ImageRejected as exc:
        raise HTTPException(400, 'Invalid image id') from exc


# -- registration extras ------------------------------------------------------------------
def registration_extras(body) -> dict | None:
    """Validate the optional ``spec`` and ``images`` parts of a registration before anything is written."""
    if not isinstance(body, dict) or (body.get('spec') is None and not body.get('images')):
        return None
    spec = body.get('spec') or {}
    if not isinstance(spec, dict):
        raise HTTPException(400, 'Invalid specifications')
    try:
        values = products.clean_values(spec.get('values') or {})
        sources = spec.get('sources') or {}
        if not isinstance(sources, dict) or set(sources) - set(values):
            raise products.ProductError(400, 'Invalid specification sources')
        default = products.clean_source(spec.get('source') or {'source': 'registration'})
        per_field = {k: products.clean_source(v) for k, v in sources.items()}
    except products.ProductError as exc:
        raise HTTPException(exc.status, str(exc)) from exc
    images = body.get('images') or []
    if not isinstance(images, list) or len(images) > 6 or not all(
            isinstance(i, dict) and isinstance(i.get('id'), str) and products.DIGEST.fullmatch(i['id'])
            and i.get('kind', 'label_photo') in ('product', 'label_photo', 'spool_photo') for i in images):
        raise HTTPException(400, 'Invalid images')
    columns = spec.get('column_sources') or {}
    if not isinstance(columns, dict) or set(columns) - set(products.COLUMN_PROVENANCE):
        raise HTTPException(400, 'Invalid column sources')
    try:
        columns = {k: products.clean_source(v) for k, v in columns.items()}
    except products.ProductError as exc:
        raise HTTPException(exc.status, str(exc)) from exc
    return {'values': values, 'default': default, 'per_field': per_field, 'images': images, 'columns': columns}


async def apply_registration_extras(request: Request, extras: dict, result: dict):
    """Fill the product's empty specification fields and link the photos (idempotent).

    Returns a short summary; failures here never undo the registration itself."""
    engine = _engine(request)
    filament_id = result.get('filament_id')
    spool_ids = result.get('spool_ids') or []
    summary = {'spec_fields': [], 'images': 0, 'warnings': []}
    if not filament_id:
        return summary
    who = actor(request)
    try:
        groups: dict[tuple, dict] = {}
        for key, value in extras['values'].items():
            src = extras['per_field'].get(key, extras['default'])
            groups.setdefault(tuple(sorted(src.items())), {})[key] = value
        for src, values in groups.items():
            merged = await products.merge_spec(engine, filament_id, values, dict(src), mode='fill', actor=who,
                                               audit=lambda *record: _record_audit(request, record))
            summary['spec_fields'] += merged['applied']
            summary['warnings'] += [f'{k}: {why}' for k, why in merged['skipped'].items()]
        if extras.get('columns'):
            await products.note_column_provenance(engine, filament_id, extras['columns'], only_missing=True)
        for image in extras['images']:
            kind = image.get('kind', 'label_photo')
            try:
                _require_file(request, image['id'])
            except HTTPException:
                summary['warnings'].append('a photo was no longer available')
                continue
            # a spool photo belongs to the spool; with several new spools it is not known which one it shows,
            # so it is kept with the product instead (never saved without an owner)
            one_spool = kind == 'spool_photo' and len(spool_ids) == 1
            await products.attach_image(engine, image['id'], kind=kind if one_spool or kind != 'spool_photo' else 'product',
                                        filament_id=None if one_spool else filament_id,
                                        spool_id=spool_ids[0] if one_spool else None,
                                        actor=who)
            summary['images'] += 1
    except Exception as exc:  # noqa: BLE001 — registration succeeded; report what was not attached
        summary['warnings'].append(f'details not fully saved: {str(exc)[:120]}')
    return summary


# -- specification lookup -------------------------------------------------------------------
def _num(v):
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None


@router.post('/api/catalog/specs')
async def catalog_specs(request: Request):
    body = await write_body(request, limit=4096)
    if not isinstance(body, dict):
        raise HTTPException(400, 'Describe the product')
    text = {k: body.get(k) if isinstance(body.get(k), str) else None
            for k in ('manufacturer', 'name', 'material', 'color_hex', 'color_name')}
    if not text['manufacturer']:
        raise HTTPException(400, 'Enter the manufacturer first')
    return await spec_candidates(request.app, text, _num(body.get('net_weight')), _num(body.get('diameter')))


async def spec_candidates(app, text: dict, net_weight=None, diameter=None) -> dict:
    loop = asyncio.get_running_loop()
    status = {'open_filament_database': 'available', 'spoolmandb': 'available'}
    try:
        ofd = await loop.run_in_executor(app.state.catalog_executor, lambda: app.state.ofd.search(
            text.get('manufacturer'), text.get('name'), text.get('material'), text.get('color_hex'), text.get('color_name'),
            net_weight, diameter))
    except (OSError, ValueError, sqlite3.DatabaseError):
        ofd, status['open_filament_database'] = [], 'unavailable'
    spoolmandb = []
    try:
        q = ' '.join(x for x in (text.get('manufacturer'), text.get('material')) if x)
        rows = await loop.run_in_executor(app.state.catalog_executor, app.state.catalog.search, q)
        want = (text.get('color_hex') or '').lstrip('#').lower()
        rows.sort(key=lambda r: (0 if want and (r.get('color') or '').lower() == want else 1, r.get('name') or ''))
        spoolmandb = rows[:5]
    except (OSError, ValueError):
        status['spoolmandb'] = 'unavailable'
    scores = [c.get('score') for c in ofd]
    top = scores[0] if scores and isinstance(scores[0], (int, float)) else 0
    close = [c for c, sc in zip(ofd, scores) if top and isinstance(sc, (int, float)) and sc >= top - 1.0]
    return {'candidates': ofd, 'spoolmandb': spoolmandb, 'status': status,
            'ambiguous': len({(c.get('manufacturer'), c.get('name'), c.get('color')) for c in close}) > 1,
            'note': 'Published specifications for a matching product. Check that the match is your product before '
                    'applying values; nothing is saved until you confirm.'}


# -- Ask AI: apply confirmed research results -----------------------------------------------------
@router.post('/api/inventory/product/{filament_id}/research/apply')
async def apply_research(filament_id: int, request: Request):
    """Save the research values the owner confirmed, each with its own source. An edited value is saved as the
    owner's (manual) value. Locked fields and manually entered values are kept unless listed in overwrite_manual.
    Inventory columns (density, weights, diameter) are checked against the values the owner started from. Everything
    is saved in one transaction: nothing is written when any part is refused."""
    from services.printport import research
    engine = _writable(request)
    body = await write_body(request)
    items = body.get('items') if isinstance(body, dict) else None
    if not isinstance(items, list) or not 1 <= len(items) <= len(research.FIELDS):
        raise HTTPException(400, 'Choose the values to save')
    overwrite = _overwrite_list(body)           # validated before anything is written
    await _filament(request, filament_id)
    spec_groups: dict[tuple, dict] = {}
    columns, column_sources, expected = {}, {}, body.get('expected') if isinstance(body.get('expected'), dict) else {}
    try:
        for it in items:
            if not isinstance(it, dict) or it.get('key') not in research.FIELDS:
                raise products.ProductError(400, 'Unknown specification')
            key = it['key']
            value = research.clean(key, it.get('value'))
            if value is None:
                raise products.ProductError(400, f'Check {research.FIELDS[key][0].lower()}')
            if it.get('edited'):
                src = {'source': 'manual', 'note': 'entered while reviewing research'}
            else:
                src = products.clean_source(it.get('source'))
                if src['source'] == 'manual':
                    raise products.ProductError(400, 'A researched value needs its source')
            if research.FIELDS[key][5] == 'filament':
                if key not in expected:
                    raise products.ProductError(400, 'Every changed inventory value needs the value you started from')
                columns[key], column_sources[key] = value, src
            else:
                spec_groups.setdefault(tuple(sorted(src.items())), {})[key] = value
    except products.ProductError as exc:
        _raise(exc)
    writer = None
    if columns:
        from services.printport.api_store import _writer
        writer = _writer(request)
    who = actor(request)
    try:
        # one transaction for the inventory columns, their provenance and every source group; the writer's lock
        # keeps this in step with other inventory edits made through Printport
        async with writer.lock if writer is not None else contextlib.nullcontext():
            r = await products.apply_research(engine, filament_id, columns=columns, expected=expected,
                                              column_sources=column_sources, overwrite_manual=overwrite, actor=who,
                                              groups=[(values, dict(src)) for src, values in spec_groups.items()])
    except products.ProductError as exc:
        _raise(exc)
    changed = [k for k in r['applied'] if k in columns]
    spec_applied = [k for k in r['applied'] if k not in columns]
    # The change is committed (values and their provenance together). The administrative audit lives in the
    # application store and is written afterwards; _record_audit logs any record it could not write in full.
    records = []
    if changed:
        records.append((who, 'spoolman.filament.edit', filament_id,
                        {'fields': changed, 'before': {k: r['before'][k] for k in changed}}))
    if spec_applied or r['skipped']:
        records.append((who, 'product.spec.replace', filament_id, {'fields': spec_applied, 'source': 'research',
                                                                   'skipped': r['skipped']}))
    _record_audit(request, *records)
    if changed:
        await _filament_event(filament_id)
    return {'applied': r['applied'], 'skipped': r['skipped']}


async def _filament_event(filament_id: int) -> None:
    """Tell inventory subscribers the filament changed (as the inventory API does after its own edits)."""
    try:
        from services.printport_inventory.core.api.v1.models import EventType
        from services.printport_inventory.core.database import database as inventory_db, filament as filament_db
        async for db in inventory_db.get_db_session():
            await filament_db.filament_changed(await filament_db.get_by_id(db, filament_id), EventType.UPDATED)
    except Exception:
        log.exception('Could not notify inventory subscribers about filament %s',
                      str(filament_id).replace('\r', '').replace('\n', ''))


# -- spool history ---------------------------------------------------------------------------
USAGE_TEXT = {'print': 'Print usage', 'manual': 'Manual usage', 'correction': 'Correction', 'reversal': 'Reversal'}
AUDIT_TEXT = {'spoolman.spool.edit': 'Edited', 'spool.image.attach': 'Photo added', 'spoolman.register': 'Registered'}


@router.get('/api/inventory/spool/{spool_id}/history')
async def spool_history(spool_id: int, request: Request):
    from sqlalchemy import text as sql
    engine = _engine(request)
    items = []
    async with engine.connect() as c:
        for r in (await c.execute(sql('SELECT kind, weight_g, state, created_at, applied_at, actor, source FROM pp_usage_event '
                                      'WHERE spool_id = :s ORDER BY id DESC LIMIT 200'), {'s': spool_id})).mappings():
            items.append({'at': r['applied_at'] or r['created_at'], 'kind': 'usage',
                          'text': f"{USAGE_TEXT.get(r['kind'], r['kind'])} ({r['state']})", 'weight_g': r['weight_g'],
                          'actor': r['actor'] or r['source']})
        for r in (await c.execute(sql('SELECT kind, slot_label, at, actor FROM pp_event WHERE spool_id = :s '
                                      'ORDER BY id DESC LIMIT 100'), {'s': spool_id})).mappings():
            text_ = {'slot.assigned': f"Assigned to slot {r['slot_label']}", 'slot.unassigned': f"Removed from slot {r['slot_label']}"}
            items.append({'at': r['at'], 'kind': 'event', 'text': text_.get(r['kind'], r['kind']), 'weight_g': None,
                          'actor': r['actor']})
    try:
        for r in request.app.state.store.query("SELECT at, actor, action, detail FROM audit WHERE target=? AND action IN "
                                               "('spoolman.spool.edit','spool.image.attach') ORDER BY at DESC LIMIT 100",
                                               (str(spool_id),)):
            detail = r.get('detail') if isinstance(r.get('detail'), dict) else {}
            fields = ', '.join(f.replace('_', ' ') for f in detail.get('fields', [])) if detail.get('fields') else ''
            items.append({'at': r['at'], 'kind': 'audit', 'text': AUDIT_TEXT.get(r['action'], r['action'])
                          + (f': {fields}' if fields else ''), 'weight_g': None, 'actor': r['actor']})
    except Exception:
        pass
    items.sort(key=lambda i: -(i['at'] or 0))
    return {'items': items[:300]}
