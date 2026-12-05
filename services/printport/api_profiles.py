"""Filament profile library, printer-specific profiles, calibration records, slicer exchange.

* A *product* is an inventory filament; its manufacturer specifications live in
  ``pp_filament_spec`` (see products.py).
* A *profile* (``pp_profile``) is printer-specific settings for one product: printer
  model, nozzle, plate. Every change is versioned (``pp_profile_version``) with the
  source of each value. States: draft | suggested | calibrated.
* A *calibration* (``pp_calibration``) records a test the person ran and measured.
  Applying a result to a profile is an explicit, versioned change. Printport never
  starts calibration prints, sends G-code or applies a profile to a printer.
"""
from __future__ import annotations

import json
import secrets
import time
from decimal import Decimal, InvalidOperation

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import JSONResponse, Response
from sqlalchemy import case, delete, func, insert, select, update

from services.printport_inventory.schema import pp_calibration, pp_printer, pp_profile, pp_profile_version
from services.printport import products, profilebundle, profilegen, slicer, slicercompat
from services.printport.api_store import actor, inventory_writes_enabled, write_body
from services.printport.spoolman_writer import SpoolmanWriteError

router = APIRouter()
STATES = ('draft', 'suggested', 'calibrated')
CALIBRATIONS = {
    # kind: (result key -> profile setting it may update)
    'temperature': {'nozzle_temp': 'nozzle_temp'},
    'flow': {'flow_ratio': 'flow_ratio'},
    'pressure_advance': {'pressure_advance': 'pressure_advance'},
    'max_volumetric': {'max_volumetric_speed': 'max_volumetric_speed'},
    'retraction': {'retraction_length': 'retraction_length'},
    'validation': {},
}
TEXT_FIELDS = {'name': 120, 'printer_model': 80, 'nozzle': 20, 'plate': 40, 'firmware': 40}


def _engine(request: Request):
    native = getattr(request.app.state, 'native', None)
    if native is None or native.engine is None:
        raise HTTPException(503, 'Inventory unavailable')
    return native.engine


def _writable(request: Request):
    if not inventory_writes_enabled(request):
        raise HTTPException(403, 'Profiles can be changed once Printport is the inventory of record')
    return _engine(request)


def _clean_settings(values, kind: str = 'filament') -> dict:
    if not isinstance(values, dict):
        raise HTTPException(400, 'Invalid settings')
    if kind != 'filament':
        schema = profilegen.SCHEMAS.get(kind)
        if schema is None:
            raise HTTPException(400, 'Invalid profile type')
        unknown = set(values) - set(schema)
        if unknown:
            raise HTTPException(400, f'Unsupported settings: {", ".join(sorted(unknown))[:200]}')
        out = {}
        for k, v in values.items():
            if v is None:
                out[k] = None
                continue
            c = profilegen.coerce(schema[k], v)
            if c is None or (schema[k]['kind'] in ('num', 'int') and isinstance(v, bool)):
                s = schema[k]
                raise HTTPException(400, f'{s["label"]}: ' + (f'choose one of {", ".join(s["choices"])}' if s['kind'] == 'enum'
                                                              else 'on or off' if s['kind'] == 'bool'
                                                              else f'must be between {s["min"]:g} and {s["max"]:g}'))
            out[k] = c
        return out
    unknown = set(values) - set(slicer.SETTINGS)
    if unknown:
        raise HTTPException(400, f'Unsupported settings: {", ".join(sorted(unknown))[:200]}')
    out = {}
    for k, v in values.items():
        if v is None:
            out[k] = None
            continue
        _, low, high = slicer.SETTINGS[k]
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not low <= v <= high:
            raise HTTPException(400, f'{slicer.LABELS[k]} must be between {low:g} and {high:g}')
        out[k] = round(float(v), 4)
    return out


def _clean_meta(body: dict, partial: bool) -> dict:
    out = {}
    for k, limit in TEXT_FIELDS.items():
        if k in body:
            v = body[k]
            if v is not None and (not isinstance(v, str) or len(v.strip()) > limit):
                raise HTTPException(400, f'Invalid {k.replace("_", " ")}')
            out[k] = v.strip() if isinstance(v, str) and v.strip() else None
    if not partial and not out.get('name'):
        raise HTTPException(400, 'A profile name is required')
    if 'name' in out and not out['name']:
        raise HTTPException(400, 'A profile name is required')
    if 'state' in body:
        if body['state'] not in STATES:
            raise HTTPException(400, 'Invalid state')
        out['state'] = body['state']
    if 'favorite' in body:
        out['favorite'] = bool(body['favorite'])
    if 'printer_id' in body:
        if body['printer_id'] is not None and not isinstance(body['printer_id'], str):
            raise HTTPException(400, 'Invalid printer')
        out['printer_id'] = body['printer_id'] or None
    return out


def _profile(row) -> dict:
    d = dict(row._mapping)
    for k, default in (('settings', {}), ('provenance', {}), ('locks', [])):
        if not isinstance(d.get(k), type(default)):
            d[k] = default
    return d


async def _get(engine, profile_id: str) -> dict:
    async with engine.connect() as c:
        row = (await c.execute(select(pp_profile).where(pp_profile.c.id == profile_id))).first()
    if row is None:
        raise HTTPException(404, 'Profile not found')
    return _profile(row)


async def _product(request: Request, filament_id: int) -> dict:
    try:
        return await request.app.state.spoolman_writer._get(f'/filament/{filament_id}')
    except SpoolmanWriteError as exc:
        raise HTTPException(404 if exc.status == 404 else 503, 'Product not found' if exc.status == 404 else str(exc)) from exc


def _audit(request: Request, action: str, target, detail):
    try:
        request.app.state.store.audit(actor(request), action, target, detail)
    except Exception:
        pass


# -- library -----------------------------------------------------------------------------
@router.get('/api/profiles/library')
async def library(request: Request):
    """Every product with its profile and calibration summary and a cover photo."""
    engine = _engine(request)
    try:
        filaments = await request.app.state.spoolman_writer._get('/filament')
        spools = await request.app.state.spoolman_writer._get('/spool?allow_archived=true')
    except SpoolmanWriteError as exc:
        raise HTTPException(503, str(exc)) from exc
    async with engine.connect() as c:
        prof = {r[0]: (r[1], r[2]) for r in (await c.execute(
            select(pp_profile.c.filament_id, func.count(), func.sum(case((pp_profile.c.state == 'calibrated', 1), else_=0)))
            .group_by(pp_profile.c.filament_id))).all()}
        cal = {r[0]: r[1] for r in (await c.execute(
            select(pp_profile.c.filament_id, func.max(pp_calibration.c.created_at))
            .join(pp_calibration, pp_calibration.c.profile_id == pp_profile.c.id)
            .group_by(pp_profile.c.filament_id))).all()}
    covers, _ = await products.cover_photos(engine)
    counts: dict[int, list[int]] = {}
    for s in spools:
        fid = (s.get('filament') or {}).get('id')
        if fid is not None:
            counts.setdefault(fid, [0, 0])
            counts[fid][0] += 1
            counts[fid][1] += 0 if s.get('archived') else 1
    try:
        favs = set((request.app.state.store.get_preferences(actor(request) or 'anonymous') or {}).get('favorite_products') or [])
    except Exception:
        favs = set()
    out = []
    for f in filaments:
        fid = f['id']
        n, calibrated = prof.get(fid, (0, 0))
        out.append({'id': fid, 'name': f.get('name'), 'vendor': (f.get('vendor') or {}).get('name'),
                    'material': f.get('material'), 'color_hex': f.get('color_hex'),
                    'multi_color_hexes': f.get('multi_color_hexes'), 'diameter': f.get('diameter'),
                    'weight': f.get('weight'), 'spools': counts.get(fid, [0, 0])[0], 'active_spools': counts.get(fid, [0, 0])[1],
                    'profiles': n, 'calibrated_profiles': int(calibrated or 0), 'last_calibrated': cal.get(fid),
                    'photo': f'/api/uploads/{covers[fid]}' if fid in covers else None, 'favorite': fid in favs})
    return {'products': out}


@router.put('/api/profiles/library/{filament_id}/favorite')
async def favorite(filament_id: int, request: Request):
    body = await write_body(request)
    on = bool(isinstance(body, dict) and body.get('favorite'))
    store = request.app.state.store
    user = actor(request) or 'anonymous'
    prefs = store.get_preferences(user) or {}
    favs = [x for x in (prefs.get('favorite_products') or []) if isinstance(x, int) and x != filament_id]
    if on:
        favs.append(filament_id)
    store.put_preferences(user, {'favorite_products': favs[-500:]})
    return {'favorite': on}


# -- profiles -----------------------------------------------------------------------------
@router.get('/api/profiles')
async def list_profiles(request: Request, filament_id: int | None = None, kind: str | None = None):
    engine = _engine(request)
    q = select(pp_profile).order_by(pp_profile.c.name)
    if kind is not None:
        if kind not in profilegen.TYPES:
            raise HTTPException(400, 'Invalid profile type')
        q = q.where(pp_profile.c.kind == kind)
    if filament_id is not None:
        q = q.where(pp_profile.c.filament_id == filament_id)
    async with engine.connect() as c:
        rows = [_profile(r) for r in (await c.execute(q)).all()]
    return {'profiles': rows, 'settings': [{'key': k, 'label': slicer.LABELS[k], 'min': v[1], 'max': v[2]}
                                           for k, v in slicer.SETTINGS.items()],
            'schemas': schemas()}


def schemas() -> dict:
    return {kind: [{'key': k, 'label': f['label'], 'unit': f['unit'], 'kind': f['kind'], 'min': f['min'], 'max': f['max'],
                    'choices': list(f['choices']), 'fixed': not f['tune']} for k, f in schema.items()]
            for kind, schema in profilegen.SCHEMAS.items()}


@router.get('/api/profiles/{profile_id}')
async def get_profile(profile_id: str, request: Request):
    engine = _engine(request)
    p = await _get(engine, profile_id)
    async with engine.connect() as c:
        versions = [dict(r._mapping) for r in (await c.execute(
            select(pp_profile_version.c.version, pp_profile_version.c.actor, pp_profile_version.c.created_at,
                   pp_profile_version.c.snapshot)
            .where(pp_profile_version.c.profile_id == profile_id).order_by(pp_profile_version.c.version.desc()))).all()]
        cals = [dict(r._mapping) for r in (await c.execute(
            select(pp_calibration).where(pp_calibration.c.profile_id == profile_id)
            .order_by(pp_calibration.c.created_at.desc()))).all()]
    return {'profile': p, 'versions': versions, 'calibrations': cals}


@router.post('/api/profiles', status_code=201)
async def create_profile(request: Request):
    engine = _writable(request)
    body = await write_body(request)
    if not isinstance(body, dict):
        raise HTTPException(400, 'Invalid profile')
    meta = _clean_meta(body, partial=False)
    fid = body.get('filament_id')
    if fid is not None:
        if isinstance(fid, bool) or not isinstance(fid, int):
            raise HTTPException(400, 'Invalid product')
        await _product(request, fid)
    kind = body.get('kind', 'filament')
    if kind not in profilegen.TYPES:
        raise HTTPException(400, 'Invalid profile type')
    settings = {k: v for k, v in _clean_settings(body.get('settings') or {}, kind).items() if v is not None}
    source = body.get('source') if body.get('source') in ('manual', 'product-spec', 'import', 'duplicate') else 'manual'
    src = {'source': source, 'at': time.time()}
    if source == 'import' and isinstance(body.get('import_name'), str):
        src['ref'] = body['import_name'][:120]
    now = time.time()
    pid = secrets.token_hex(8)
    row = {'id': pid, 'filament_id': fid, 'name': meta['name'], 'printer_id': meta.get('printer_id'),
           'printer_model': meta.get('printer_model'), 'nozzle': meta.get('nozzle'), 'plate': meta.get('plate'),
           'firmware': meta.get('firmware'), 'state': meta.get('state', 'draft') if meta.get('state') != 'calibrated' else 'draft',
           'favorite': bool(meta.get('favorite')), 'version': 1, 'settings': settings,
           'provenance': {k: src for k in settings}, 'locks': [], 'kind': kind, 'created_at': now, 'updated_at': now}
    async with engine.begin() as c:
        await c.execute(insert(pp_profile).values(**row))
    _audit(request, 'profile.create', pid, {'filament_id': fid, 'source': source})
    return await _get(engine, pid)


async def _update(request: Request, engine, profile_id: str, expected_version, meta: dict, settings: dict,
                  source: dict, action: str, per_key: dict | None = None, extra_prov: dict | None = None,
                  also=None) -> dict:
    """New version of a profile. `also(c)` runs in the same transaction (a record that belongs to the change)."""
    who = actor(request)
    async with engine.begin() as c:
        row = (await c.execute(select(pp_profile).where(pp_profile.c.id == profile_id).with_for_update())).first()
        if row is None:
            raise HTTPException(404, 'Profile not found')
        p = _profile(row)
        if expected_version is not None and expected_version != p['version']:
            raise HTTPException(409, f'This profile changed meanwhile (now version {p["version"]}). Reload and reapply your change.')
        snapshot = {k: p.get(k) for k in ('name', 'printer_id', 'printer_model', 'nozzle', 'plate', 'firmware', 'state',
                                          'settings', 'provenance', 'locks', 'filament_id', 'kind')}
        await c.execute(insert(pp_profile_version).values(profile_id=profile_id, version=p['version'], snapshot=snapshot,
                                                          actor=who, created_at=time.time()))
        new_settings, prov = dict(p['settings']), dict(p['provenance'])
        for k, v in settings.items():
            if v is None:
                new_settings.pop(k, None)
                prov.pop(k, None)
            else:
                new_settings[k] = v
                prov[k] = {**source, **((per_key or {}).get(k) or {}), 'at': time.time(), **({'by': who} if who else {})}
        prov.update(extra_prov or {})
        values = {**meta, 'settings': new_settings,
                  'provenance': prov, 'version': p['version'] + 1, 'updated_at': time.time()}
        await c.execute(update(pp_profile).where(pp_profile.c.id == profile_id).values(**values))
        if also is not None:
            await also(c)
    _audit(request, action, profile_id, {'version': p['version'] + 1, 'settings': sorted(settings), 'meta': sorted(meta)})
    return await _get(engine, profile_id)


@router.patch('/api/profiles/{profile_id}')
async def patch_profile(profile_id: str, request: Request):
    engine = _writable(request)
    body = await write_body(request)
    if not isinstance(body, dict):
        raise HTTPException(400, 'Invalid change')
    meta = _clean_meta(body, partial=True)
    current = await _get(engine, profile_id)
    if 'printer_model' in meta and 'printer_id' not in meta and current.get('printer_id') \
            and (meta['printer_model'] or '') != (current.get('printer_model') or ''):
        # A profile edited to name a model its linked printer is known not to be is no longer linked to that printer
        # (an unknown printer family keeps its link: its name need not match a preset label).
        async with engine.connect() as c:
            printer = (await c.execute(select(pp_printer.c.id, pp_printer.c.name, pp_printer.c.adapter,
                                              pp_printer.c.model, pp_printer.c.manufacturer)
                                       .where(pp_printer.c.id == current['printer_id']))).mappings().first()
        if printer is not None and not profilegen.link_agrees(dict(printer), meta['printer_model']):
            meta['printer_id'] = None
    settings = _clean_settings(body.get('settings') or {}, current.get('kind') or 'filament')
    if 'locks' in body:
        schema = profilegen.SCHEMAS[current.get('kind') or 'filament']
        if not isinstance(body['locks'], list) or any(not isinstance(k, str) or k not in schema for k in body['locks']):
            raise HTTPException(400, 'Invalid locked fields')
        meta['locks'] = sorted(set(body['locks']))
    if meta.get('state') == 'calibrated':
        if any(current['settings'].get(k) != v for k, v in settings.items()):
            # evidence is for settings that were printed; new values are not calibrated by the same request
            raise HTTPException(400, 'Save the changed settings first, then record a calibration or validation print for them')
        if not await _has_calibration_evidence(engine, profile_id, current['settings']):
            raise HTTPException(400, 'Record a measured calibration or a passed validation print for the current settings '
                                     'before marking the profile calibrated')
    if not meta and not settings:
        raise HTTPException(400, 'Nothing to change')
    return await _update(request, engine, profile_id, body.get('expected_version'), meta, settings,
                         {'source': 'manual'}, 'profile.edit')


@router.post('/api/profiles/{profile_id}/revert/{version}')
async def revert_profile(profile_id: str, version: int, request: Request):
    engine = _writable(request)
    body = await write_body(request) or {}
    async with engine.connect() as c:
        row = (await c.execute(select(pp_profile_version.c.snapshot).where(
            (pp_profile_version.c.profile_id == profile_id) & (pp_profile_version.c.version == version)))).first()
    if row is None:
        raise HTTPException(404, 'Version not found')
    snap = row[0]
    current = await _get(engine, profile_id)
    settings = {k: snap['settings'].get(k) for k in set(snap['settings']) | set(current['settings'])}
    meta = {k: snap.get(k) for k in ('name', 'printer_model', 'nozzle', 'plate', 'firmware')}
    if snap.get('state'):
        meta['state'] = snap['state']        # the restored settings keep the calibration state they had
        if snap['state'] == 'calibrated' and snap.get('printer_id') != current.get('printer_id'):
            meta['state'] = 'suggested'      # calibrated on another printer: not calibrated for this one
    return await _update(request, engine, profile_id, body.get('expected_version') if isinstance(body, dict) else None,
                         meta, settings, {'source': 'revert', 'ref': f'v{version}'}, 'profile.revert')


@router.post('/api/profiles/{profile_id}/duplicate', status_code=201)
async def duplicate_profile(profile_id: str, request: Request):
    engine = _writable(request)
    body = await write_body(request) or {}
    p = await _get(engine, profile_id)
    pid = secrets.token_hex(8)
    now = time.time()
    name = body.get('name') if isinstance(body, dict) and isinstance(body.get('name'), str) and body['name'].strip() \
        else f'{p["name"]} (copy)'
    async with engine.begin() as c:
        await c.execute(insert(pp_profile).values(
            id=pid, filament_id=p['filament_id'], name=name[:120], printer_id=p['printer_id'], printer_model=p['printer_model'],
            nozzle=p['nozzle'], plate=p['plate'], firmware=p['firmware'], state='draft', favorite=False, version=1,
            settings=p['settings'], provenance={**{k: {'source': 'duplicate', 'ref': profile_id, 'at': now} for k in p['settings']},
                                                **({'_import': p['provenance']['_import']} if (p.get('provenance') or {}).get('_import') else {})},
            locks=list(p.get('locks') or []), kind=p.get('kind') or 'filament', created_at=now, updated_at=now))
    _audit(request, 'profile.duplicate', pid, {'from': profile_id})
    return await _get(engine, pid)


@router.delete('/api/profiles/{profile_id}', status_code=204)
async def delete_profile(profile_id: str, request: Request):
    engine = _writable(request)
    await write_body(request)
    await _get(engine, profile_id)
    async with engine.begin() as c:
        await c.execute(delete(pp_calibration).where(pp_calibration.c.profile_id == profile_id))
        await c.execute(delete(pp_profile_version).where(pp_profile_version.c.profile_id == profile_id))
        await c.execute(delete(pp_profile).where(pp_profile.c.id == profile_id))
    _audit(request, 'profile.delete', profile_id, {})


# -- calibration -----------------------------------------------------------------------------
@router.post('/api/profiles/{profile_id}/calibrations', status_code=201)
async def record_calibration(profile_id: str, request: Request):
    engine = _writable(request)
    body = await write_body(request)
    if not isinstance(body, dict) or not isinstance(body.get('kind'), str) or body['kind'] not in CALIBRATIONS:
        raise HTTPException(400, f'Calibration kind must be one of {", ".join(CALIBRATIONS)}')
    kind = body['kind']
    target = await _get(engine, profile_id)
    if (target.get('kind') or 'filament') != 'filament' and kind != 'validation':
        raise HTTPException(400, 'Machine and process profiles record validation prints; measured calibrations belong to filament profiles')
    result = body.get('result') or {}
    inputs = body.get('inputs') or {}
    if not isinstance(result, dict) or not isinstance(inputs, dict) or len(str(inputs)) > 2000:
        raise HTTPException(400, 'Invalid calibration data')
    clean_result = {}
    for k, setting in CALIBRATIONS[kind].items():
        if result.get(k) is not None:
            clean_result[k] = _clean_settings({setting: result[k]}, 'filament')[setting]
    if kind == 'validation':
        if not isinstance(result.get('passed'), bool):
            raise HTTPException(400, 'Say whether the validation print passed')
        clean_result['passed'] = result['passed']
    elif not clean_result:
        raise HTTPException(400, 'Enter the measured result')
    clean_inputs = {str(k)[:40]: v for k, v in inputs.items()
                    if isinstance(v, (int, float, str)) and not isinstance(v, bool) and len(str(v)) <= 120}
    notes = body.get('notes') if isinstance(body.get('notes'), str) else None
    spool_id = body.get('spool_id') if isinstance(body.get('spool_id'), int) and not isinstance(body.get('spool_id'), bool) else None
    cid = secrets.token_hex(8)

    async def record(c):
        await c.execute(insert(pp_calibration).values(id=cid, profile_id=profile_id, spool_id=spool_id, kind=kind,
                                                      inputs=clean_inputs, result=clean_result,
                                                      notes=(notes or '')[:2000] or None, actor=actor(request),
                                                      created_at=time.time()))
    profile = None
    if body.get('apply') and kind != 'validation':
        # measurement and applied settings commit together: a stale version records nothing
        settings = {CALIBRATIONS[kind][k]: v for k, v in clean_result.items()}
        profile = await _update(request, engine, profile_id, body.get('expected_version'), {'state': 'calibrated'},
                                settings, {'source': 'calibration', 'ref': cid, 'kind': kind}, 'profile.calibrate',
                                also=record)
    else:
        async with engine.begin() as c:
            await record(c)
    _audit(request, 'calibration.record', profile_id, {'kind': kind, 'calibration': cid})
    return {'id': cid, 'kind': kind, 'result': clean_result, 'profile': profile}


async def _has_calibration_evidence(engine, profile_id: str, settings: dict) -> bool:
    """A measured calibration or a passed validation print recorded for ``settings`` (the current ones): evidence
    older than the last change of the settings belongs to other values. AI diagnoses, adjustments and failed tests
    are history only."""
    measured = [k for k in CALIBRATIONS if k != 'validation']
    async with engine.connect() as c:
        # each version row is the state before an update, stamped when that update ran: the newest row whose
        # settings differ from the current ones marks when the current settings came into effect
        since = 0.0
        for snap, at in (await c.execute(select(pp_profile_version.c.snapshot, pp_profile_version.c.created_at).where(
                pp_profile_version.c.profile_id == profile_id).order_by(pp_profile_version.c.version.desc()))).all():
            if (snap or {}).get('settings') != settings:
                since = float(at or 0)
                break
        rows = (await c.execute(select(pp_calibration.c.kind, pp_calibration.c.result).where(
            (pp_calibration.c.profile_id == profile_id) & (pp_calibration.c.created_at >= since)
            & pp_calibration.c.kind.in_(measured + ['validation'])))).all()
    return any(k in measured or (isinstance(r, dict) and r.get('passed') is True) for k, r in rows)


# -- slicer exchange --------------------------------------------------------------------------
def _parse_upload(body) -> dict:
    if not isinstance(body, dict) or not isinstance(body.get('content'), str):
        raise HTTPException(400, 'Choose a slicer preset file (.json)')
    try:
        return profilegen.parse_preset(body['content'], body.get('format') if body.get('format') in slicer.FORMATS else None)
    except (slicer.PresetError, UnicodeDecodeError) as exc:
        raise HTTPException(400, str(exc)) from exc


def _preview(parsed: dict) -> dict:
    schema = profilegen.SCHEMAS[parsed['kind']]
    out = {k: v for k, v in parsed.items() if k not in ('passthrough', 'raw')}
    out['labels'] = {k: schema[k]['label'] for k in parsed['settings'] if k in schema}
    out['preserved'] = len(parsed['passthrough'])
    out['other_keys'] = out['preserved']
    out['note'] = None if parsed['settings'] else 'The preset only inherits values; Printport reads its name and keeps the rest.'
    return out


@router.post('/api/profiles/import/preview')
async def import_preview(request: Request):
    """Read a machine, process or filament preset without storing anything."""
    return _preview(_parse_upload(await write_body(request, limit=slicer.MAX_FILE + 4096)))


async def _insert_import(request: Request, engine, parsed: dict, body: dict) -> dict:
    """Store one parsed preset as a draft profile (shared by single-file and archive imports)."""
    kind = parsed['kind']
    fid = body.get('filament_id')
    if kind == 'filament':
        if isinstance(fid, bool) or not isinstance(fid, int):
            raise HTTPException(400, 'Choose the product this filament preset belongs to')
        await _product(request, fid)
    else:
        fid = None
    name = (body.get('name') if isinstance(body.get('name'), str) and body['name'].strip() else parsed['name']).strip()[:120]
    printer_id = body.get('printer_id') if isinstance(body.get('printer_id'), str) else None
    meta = _clean_meta({'name': name, 'printer_id': printer_id,
                        'printer_model': (body.get('printer_model') if isinstance(body.get('printer_model'), str) else None) or parsed['printer_model'],
                        'nozzle': (body.get('nozzle') if isinstance(body.get('nozzle'), str) else None) or parsed['nozzle']}, partial=False)
    settings = {k: v for k, v in _clean_settings(dict(parsed['settings']), kind).items() if v is not None}
    who = actor(request)
    now = time.time()
    src = {'source': 'import', 'ref': parsed['name'][:120], 'at': now, **({'by': who} if who else {})}
    prov = {k: dict(src) for k in settings}
    edits = _clean_settings(body.get('settings') or {}, kind) if isinstance(body.get('settings'), dict) else {}
    for k, v in edits.items():
        if v is None:
            settings.pop(k, None); prov.pop(k, None)
        elif settings.get(k) != v:
            settings[k] = v
            prov[k] = {'source': 'manual', 'note': 'Edited before import', 'at': now, **({'by': who} if who else {})}
    record = profilegen.import_record(parsed, body.get('file_name') if isinstance(body.get('file_name'), str) else None)
    if len(json.dumps(record)) > slicer.MAX_FILE * 2:
        raise HTTPException(413, 'The preset is too large to keep')
    prov['_import'] = record
    pid = secrets.token_hex(8)
    row = {'id': pid, 'filament_id': fid, 'name': meta['name'], 'printer_id': meta.get('printer_id'),
           'printer_model': meta.get('printer_model'), 'nozzle': meta.get('nozzle'), 'plate': None, 'firmware': None,
           'state': 'draft', 'favorite': False, 'version': 1, 'settings': settings, 'provenance': prov, 'locks': [],
           'kind': kind, 'created_at': now, 'updated_at': now}
    async with engine.begin() as c:
        await c.execute(insert(pp_profile).values(**row))
    _audit(request, 'profile.import', pid, {'kind': kind, 'format': parsed['format'], 'preserved': len(parsed['passthrough']),
                                            'gcode': parsed['gcode'][:20], 'scripts': parsed['scripts']})
    return await _get(engine, pid)


@router.post('/api/profiles/import', status_code=201)
async def import_profile(request: Request):
    """Create a draft profile from a slicer preset. Managed values become editable settings; everything else
    (custom G-code included) is stored verbatim and exported unchanged to the same slicer. Nothing reaches a printer."""
    engine = _writable(request)
    body = await write_body(request, limit=slicer.MAX_FILE + 8192)
    parsed = _parse_upload(body)
    if body.get('kind') not in (None, parsed['kind']):
        raise HTTPException(400, f'This file is a {parsed["kind"]} preset')
    return await _insert_import(request, engine, parsed, body)


# Preset archives as the slicers export them: OrcaSlicer "Export Preset Bundle" and Creality Print "Export Presets"
# write .zip / .orca_printer / .orca_filament / .creality_printer / .creality_filament (ZIPs of JSON presets).
ARCHIVE_MAX = 8 * 1024 * 1024
ARCHIVE_ENTRIES = 100
ARCHIVE_TOTAL = 24 * 1024 * 1024


def _archive(body) -> list[dict]:
    import base64
    import binascii
    import io
    import zipfile
    if not isinstance(body, dict) or not isinstance(body.get('data'), str):
        raise HTTPException(400, 'Choose a preset archive from your slicer')
    try:
        raw = base64.b64decode(body['data'], validate=True)
    except (binascii.Error, ValueError) as exc:
        raise HTTPException(400, 'The archive could not be read') from exc
    if len(raw) > ARCHIVE_MAX:
        raise HTTPException(413, 'The archive is larger than 8 MB')
    try:
        z = zipfile.ZipFile(io.BytesIO(raw))
        infos = [i for i in z.infolist() if not i.is_dir()]
    except zipfile.BadZipFile as exc:
        raise HTTPException(400, 'This is not a ZIP archive or slicer preset bundle') from exc
    if len(infos) > ARCHIVE_ENTRIES:
        raise HTTPException(413, f'The archive has more than {ARCHIVE_ENTRIES} files')
    out, total = [], 0
    for n, info in enumerate(infos):
        base = info.filename.replace('\\', '/').rsplit('/', 1)[-1]
        entry = {'index': n, 'file': base[:120], 'folder': info.filename.rsplit('/', 1)[0][:120] if '/' in info.filename else ''}
        if base == 'bundle_structure.json' or not base.lower().endswith('.json'):
            continue
        if info.file_size > slicer.MAX_FILE:
            out.append({**entry, 'error': 'File is too large'}); continue
        total += info.file_size
        if total > ARCHIVE_TOTAL:
            raise HTTPException(413, 'The archive expands to more than 24 MB')
        try:
            with z.open(info) as fh:
                content = fh.read(slicer.MAX_FILE + 1).decode('utf-8')
            parsed = profilegen.parse_preset(content, None)
        except (slicer.PresetError, UnicodeDecodeError, RuntimeError, zipfile.BadZipFile, NotImplementedError) as exc:
            out.append({**entry, 'error': str(exc)[:200] or 'Not a slicer preset'}); continue
        out.append({**entry, 'parsed': parsed})
    if not out:
        raise HTTPException(400, 'The archive contains no slicer presets')
    return out


def _archive_row(e: dict) -> dict:
    if 'parsed' not in e:
        return {k: e[k] for k in ('index', 'file', 'folder', 'error')}
    p = e['parsed']
    return {'index': e['index'], 'file': e['file'], 'folder': e['folder'], 'kind': p['kind'], 'format': p['format'],
            'format_certain': p['format_certain'], 'name': p['name'], 'inherits': p['inherits'], 'printer_model': p['printer_model'],
            'nozzle': p['nozzle'], 'settings': len(p['settings']), 'preserved': len(p['passthrough']), 'gcode': p['gcode'],
            'scripts': p['scripts'], 'error': None}


@router.post('/api/profiles/import/archive/preview')
async def import_archive_preview(request: Request):
    """List the presets in a slicer export archive (base64 ``data``) without storing anything."""
    entries = _archive(await write_body(request, limit=ARCHIVE_MAX * 4 // 3 + 8192))
    order = {'machine': 0, 'process': 1, 'filament': 2}
    rows = sorted((_archive_row(e) for e in entries), key=lambda r: (r['error'] is not None, order.get(r.get('kind'), 3), r['file']))
    return {'entries': rows}


@router.post('/api/profiles/import/archive', status_code=201)
async def import_archive(request: Request):
    """Import selected presets from a slicer export archive as draft profiles. A filament preset needs the product
    it belongs to (``filament_ids``: {index: product id}); it is skipped otherwise. Nothing reaches a printer."""
    engine = _writable(request)
    body = await write_body(request, limit=ARCHIVE_MAX * 4 // 3 + 8192)
    entries = {e['index']: e for e in _archive(body)}
    select_ = body.get('select')
    if not isinstance(select_, list) or not select_ or not all(isinstance(i, int) and not isinstance(i, bool) for i in select_):
        raise HTTPException(400, 'Choose the presets to import')
    fids = body.get('filament_ids') if isinstance(body.get('filament_ids'), dict) else {}
    imported, skipped = [], []
    for i in dict.fromkeys(select_):
        e = entries.get(i)
        if e is None or 'parsed' not in e:
            skipped.append({'index': i, 'file': (e or {}).get('file'), 'reason': (e or {}).get('error') or 'Not in the archive'}); continue
        extra = {'file_name': e['file'], 'filament_id': fids.get(str(i))}
        try:
            prof = await _insert_import(request, engine, e['parsed'], extra)
        except HTTPException as exc:
            skipped.append({'index': i, 'file': e['file'], 'reason': exc.detail}); continue
        imported.append({'index': i, 'id': prof['id'], 'kind': prof['kind'], 'name': prof['name']})
    return {'imported': imported, 'skipped': skipped}


def _labels(kind: str) -> dict[str, str]:
    if kind == 'filament':
        return {keys[0]: slicer.LABELS.get(k, k) for k, (keys, _, _) in slicer.SETTINGS.items()}
    return {s['slicer_key']: s['label'] for s in profilegen.SCHEMAS[kind].values() if s.get('slicer_key')}


def _check_base(base: str | None) -> None:
    if base and (len(base) > 120 or any(ch in base for ch in '\x00\r\n"')):
        raise HTTPException(400, 'Invalid parent preset name')


async def _export_data(request: Request, p: dict, fmt: str, base: str | None) -> tuple[dict, str | None]:
    """The preset file for one profile, exactly as the export endpoint writes it (before any approved correction)."""
    if fmt not in slicer.FORMATS:
        raise HTTPException(400, 'Unknown format')
    kind = p.get('kind') or 'filament'
    _check_base(base)
    if kind != 'filament':
        if base is None:
            base = profilegen.export_base(kind, fmt, p)
        try:
            return profilegen.apply_import(profilegen.export_preset(kind, p, fmt, base or None), p, fmt, kind), base
        except slicer.PresetError as exc:
            raise HTTPException(400, str(exc)) from exc
    product = None
    if p['filament_id']:
        f = await _product(request, p['filament_id'])
        product = {'vendor': (f.get('vendor') or {}).get('name'), 'material': f.get('material'), 'color_hex': f.get('color_hex')}
    imp = (p.get('provenance') or {}).get('_import') or {}
    if base is None and imp.get('format') == fmt and imp.get('export_inherits'):
        base = imp['export_inherits']
    if base is None:
        base = slicer.default_base(fmt, (product or {}).get('material'), p.get('printer_model'), p.get('nozzle'))
    return profilegen.apply_import(slicer.export(p, product, fmt, base or None), p, fmt, 'filament'), base


def _preflight(p: dict, fmt: str, data: dict, base: str | None) -> dict:
    kind = p.get('kind') or 'filament'
    imp = (p.get('provenance') or {}).get('_import') or {}
    imported = set(imp.get('passthrough') or {}) | set(imp.get('raw') or {}) if imp.get('format') == fmt else set()
    return slicercompat.preflight(fmt, data, parent=base, imported=imported, labels=_labels(kind))


def _fix_keys(fix: list[str] | None) -> list[str]:
    keys = [k for k in (fix or []) if isinstance(k, str) and k]
    if len(keys) > 20 or any(len(k) > 80 for k in keys):
        raise HTTPException(400, 'Too many corrections')
    return keys


@router.get('/api/profiles/{profile_id}/export/preflight')
async def export_preflight(profile_id: str, request: Request, format: str = 'orcaslicer', base: str | None = None):
    """Known slicer incompatibilities in the file an export would write: the setting, its own or inherited value,
    the range the slicer accepts, where the value comes from, and whether a safe correction can be approved."""
    p = await _get(_engine(request), profile_id)
    data, base = await _export_data(request, p, format, base)
    return {**_preflight(p, format, data, base), 'file_name': slicer.filename(p, format)}


@router.get('/api/profiles/{profile_id}/export')
async def export_profile(profile_id: str, request: Request, format: str = 'orcaslicer', base: str | None = None,
                         fix: list[str] | None = Query(None), version: int | None = None):
    """The preset file. ``fix`` lists corrections the owner approved in the preflight; they change only this file.
    With corrections, ``version`` is the profile version the preflight was shown for: if the profile changed since,
    the corrections are not recalculated silently (409)."""
    p = await _get(_engine(request), profile_id)
    if fix and version is None:
        raise HTTPException(400, 'Corrections need the profile version they were reviewed for')
    if fix and p.get('version') != version:
        raise HTTPException(409, 'The profile changed after the check: open the export again to review the corrections')
    kind = p.get('kind') or 'filament'
    data, base = await _export_data(request, p, format, base)
    keys = _fix_keys(fix)
    applied = []
    if keys:
        try:
            data, applied = slicercompat.apply_fixes(format, data, _preflight(p, format, data, base), keys, profilegen.NOTES_KEY[kind])
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
    _audit(request, 'profile.export', profile_id, {'format': format, 'base': base, 'kind': kind,
                                                   **({'corrections': applied} if applied else {})})
    return JSONResponse(data, headers={'Content-Disposition': f'attachment; filename="{slicer.filename(p, format)}"',
                                       'Cache-Control': 'no-store'})


_NOT_CAL = ('ai_diagnosis', 'adjustment', 'outcome')


async def _calibration(engine, p: dict) -> dict:
    async with engine.connect() as c:
        rows = [dict(r._mapping) for r in (await c.execute(
            select(pp_calibration.c.kind, pp_calibration.c.result, pp_calibration.c.created_at)
            .where(pp_calibration.c.profile_id == p['id']).order_by(pp_calibration.c.created_at.desc()).limit(50))).all()]
    tests = [r for r in rows if r['kind'] not in _NOT_CAL]
    outcome = next((r for r in rows if r['kind'] == 'outcome'), None)
    calibrated = p.get('state') == 'calibrated'
    parts = ['calibrated' if calibrated else 'not calibrated']
    if tests:
        parts.append(f'{len(tests)} calibration record{"s" if len(tests) != 1 else ""}, latest {tests[0]["kind"]} '
                     f'{time.strftime("%Y-%m-%d", time.gmtime(tests[0]["created_at"]))}')
    if outcome:
        parts.append(f'last recorded result: {(outcome["result"] or {}).get("outcome", "?").replace("_", " ")}')
    return {'calibrated': calibrated, 'records': len(tests), 'latest': tests[0]['kind'] if tests else None,
            'latest_at': tests[0]['created_at'] if tests else None,
            'last_outcome': (outcome['result'] or {}).get('outcome') if outcome else None, 'summary': '; '.join(parts)}


def _compatibility(fmt: str, parts: dict[str, dict]) -> list[dict]:
    out: list[dict] = []
    nozzles = {k: str(v['profile'].get('nozzle')) for k, v in parts.items() if v['profile'].get('nozzle')}

    def mm(n):                                     # '0.40' and '0.4' are the same nozzle; 0.4001 is not
        try:
            d = Decimal(str(n).strip())
            return d.normalize() if d.is_finite() else n
        except InvalidOperation:
            return n
    if len({mm(n) for n in nozzles.values()}) > 1:
        out.append({'level': 'error', 'message': 'The profiles are for different nozzles: ' +
                    ', '.join(f'{k} {n} mm' for k, n in nozzles.items()) + '.'})
    models = {}
    for k, v in parts.items():
        raw = v['profile'].get('printer_model')
        fam = profilegen.printer_model({'name': raw}) if raw else None
        if fam:
            models[k] = fam
    if len(set(models.values())) > 1:
        out.append({'level': 'error', 'message': 'The profiles are for different printers: ' +
                    ', '.join(f'{k} {m}' for k, m in models.items()) + '.'})
    m = parts.get('machine')
    if m:
        names = {m['data'].get('name'), m['base']} - {None, ''}
        for k in ('process', 'filament'):
            v = parts.get(k)
            cp = (v or {}).get('data', {}).get('compatible_printers') if v else None
            if isinstance(cp, list) and cp and not names & set(cp):
                out.append({'level': 'warning', 'message': f'The {k} "{v["profile"]["name"]}" lists compatible printers '
                            f'{", ".join(cp[:4])}; {SLICERS_LABEL[fmt]} may hide it for "{m["data"].get("name")}".'})
    else:
        out.append({'level': 'info', 'message': 'No machine profile is included: select the printer in the slicer; the process '
                    'and filament inherit its official presets.'})
    for k, v in parts.items():
        imp = (v['profile'].get('provenance') or {}).get('_import') or {}
        if imp.get('format') and imp['format'] != fmt:
            out.append({'level': 'warning', 'message': f'The {k} "{v["profile"]["name"]}" was imported from '
                        f'{SLICERS_LABEL[imp["format"]]}; only the settings Printport manages carry over to {SLICERS_LABEL[fmt]}.'})
        if v['profile'].get('state') in ('draft', 'suggested'):
            out.append({'level': 'info', 'message': f'The {k} "{v["profile"]["name"]}" is {v["profile"]["state"]}; validate it '
                        'with a test print before relying on it.'})
    return out


SLICERS_LABEL = {'orcaslicer': 'OrcaSlicer', 'crealityprint': 'Creality Print'}


async def _bundle(request: Request, body) -> tuple[str, dict[str, dict], list[dict], list[dict]]:
    if not isinstance(body, dict) or body.get('format') not in slicer.FORMATS:
        raise HTTPException(400, 'Choose OrcaSlicer or Creality Print')
    fmt, engine = body['format'], _engine(request)
    fixes = body.get('fixes') if isinstance(body.get('fixes'), dict) else {}
    versions = body.get('versions') if isinstance(body.get('versions'), dict) else {}
    parts: dict[str, dict] = {}
    for kind in ('machine', 'process', 'filament'):
        pid = body.get(kind)
        if not pid:
            continue
        if not isinstance(pid, str) or len(pid) > 32:
            raise HTTPException(400, f'Invalid {kind} profile')
        p = await _get(engine, pid)
        if (p.get('kind') or 'filament') != kind:
            raise HTTPException(400, f'"{p["name"]}" is not a {kind} profile')
        data, base = await _export_data(request, p, fmt, None)
        report = _preflight(p, fmt, data, base)
        keys = _fix_keys(fixes.get(pid) if isinstance(fixes.get(pid), list) else [])
        applied = []
        if keys:
            # corrections apply to the version that was checked, as for a single export
            reviewed = versions.get(pid)
            if not isinstance(reviewed, int) or isinstance(reviewed, bool):
                raise HTTPException(400, f'Corrections for "{p["name"]}" need the profile version they were reviewed for')
            if reviewed != p.get('version'):
                raise HTTPException(409, f'"{p["name"]}" changed after the check: check the set again to review the corrections')
            try:
                data, applied = slicercompat.apply_fixes(fmt, data, report, keys, profilegen.NOTES_KEY[kind])
            except ValueError as exc:
                raise HTTPException(400, str(exc)) from exc
        parts[kind] = {'profile': p, 'data': data, 'base': base, 'preflight': report, 'applied': applied,
                       'file_name': slicer.filename(p, fmt), 'calibration': await _calibration(engine, p)}
    if not parts:
        raise HTTPException(400, 'Choose at least one profile')
    corrections = [{'profile': v['profile']['name'], **a} for v in parts.values() for a in v['applied']]
    return fmt, parts, _compatibility(fmt, parts), corrections


def _bundle_manifest(fmt: str, parts: dict[str, dict], compat: list[dict], corrections: list[dict]) -> dict:
    return {'generator': 'Printport', 'slicer': SLICERS_LABEL[fmt], 'exported_at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
            'profiles': [{'kind': k, 'id': v['profile']['id'], 'name': v['profile']['name'], 'version': v['profile'].get('version'),
                          'state': v['profile'].get('state'), 'nozzle': v['profile'].get('nozzle'),
                          'printer_model': v['profile'].get('printer_model'), 'parent': v['base'], 'file': v['file_name'],
                          'calibration': v['calibration'], 'preflight': v['preflight'],
                          'corrected': [a['key'] for a in v['applied']]} for k, v in parts.items()],
            'compatibility': compat, 'corrections': corrections}


@router.post('/api/profiles/bundle/check')
async def bundle_check(request: Request):
    """What a profile set export would contain: versions, calibration status, compatibility between the profiles,
    slicer preflight issues per file and whether the slicer's native bundle format applies. Writes nothing."""
    fmt, parts, compat, corrections = await _bundle(request, await write_body(request))
    manifest = _bundle_manifest(fmt, parts, compat, corrections)
    native = profilebundle.native_support(fmt, set(parts))
    return {**manifest, 'native': native, 'instructions': {'native': profilebundle.instructions(fmt, True),
                                                           'zip': profilebundle.instructions(fmt, False)}}


@router.post('/api/profiles/bundle')
async def bundle_export(request: Request):
    """Download the set: the slicer's native printer bundle, or a ZIP of the individual presets with instructions."""
    body = await write_body(request)
    packaging = (body or {}).get('packaging') if isinstance(body, dict) else None
    if packaging not in ('native', 'zip'):
        raise HTTPException(400, 'Choose the native bundle or a ZIP')
    fmt, parts, compat, corrections = await _bundle(request, body)
    if any(c['level'] == 'error' for c in compat):
        raise HTTPException(409, 'These profiles do not belong together: ' + ' '.join(c['message'] for c in compat if c['level'] == 'error'))
    manifest = _bundle_manifest(fmt, parts, compat, corrections)
    entries = [{'kind': k, 'name': v['profile']['name'], 'file_name': v['file_name'], 'data': v['data']} for k, v in parts.items()]
    try:
        data, name = profilebundle.build(fmt, packaging, entries, manifest)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    _audit(request, 'profile.bundle_export', ','.join(v['profile']['id'] for v in parts.values()),
           {'format': fmt, 'packaging': packaging, 'corrections': corrections})
    return Response(data, media_type='application/zip',
                    headers={'Content-Disposition': f'attachment; filename="{name}"', 'Cache-Control': 'no-store'})
