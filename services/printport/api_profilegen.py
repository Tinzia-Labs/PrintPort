"""AI profile builder and calibration assistant endpoints (application API, signed-in session).

Generation returns a reviewable proposal; nothing is saved until the owner accepts it, and saved profiles are
"suggested" (uncalibrated) until a validation print is recorded. A calibrated profile is never overwritten
without explicit confirmation. Nothing here sends settings to a printer or starts a print.
"""
from __future__ import annotations

import hashlib
import json
import re
import secrets
import time

from fastapi import APIRouter, HTTPException, Request
from sqlalchemy import insert, select
from sqlalchemy import text as sql_text

from services.printport_inventory.schema import pp_calibration, pp_printer, pp_profile
from services.printport import ai, ai_router, products, profilegen, slicer
from services.printport.api_ai import _cache_hit, _cached, _save, _store, _uploads
from services.printport.api_profiles import _audit, _clean_settings, _engine, _get, _profile, _update, _writable
from services.printport.api_store import actor, write_body
from services.printport.imaging import ImageRejected
from services.printport.spoolman_writer import SpoolmanWriteError

router = APIRouter()
SLICERS = {'crealityprint': 'Creality Print', 'orcaslicer': 'OrcaSlicer'}
PLATES = {'textured': 'Textured PEI', 'smooth': 'Smooth PEI', 'epoxy': 'Epoxy / high-temperature', 'other': 'Other'}
MAX_DIAG_IMAGES = 4
MODELS = ('Creality K2', 'Creality K2 Plus', 'Creality K2 Pro')


def _str(body: dict, key: str, limit: int, default=None):
    v = body.get(key)
    if v is None or v == '':
        return default
    if not isinstance(v, str) or len(v) > limit:
        raise HTTPException(400, f'Invalid {key.replace("_", " ")}')
    return v.strip()


async def _printers(request: Request) -> list[dict]:
    """Registered printers from the inventory database (works while monitoring is paused or disabled)."""
    async with _engine(request).connect() as c:
        rows = (await c.execute(select(pp_printer.c.id, pp_printer.c.name, pp_printer.c.adapter, pp_printer.c.model,
                                       pp_printer.c.manufacturer).order_by(pp_printer.c.name))).mappings().all()
    return [dict(r) for r in rows if r['adapter'] != 'manual']


def _nozzles(model: str | None) -> list[str]:
    out = set()
    for fmt in SLICERS:
        for name in profilegen.official_names('machine', fmt):
            if model and name.startswith(model + ' ') and name.endswith(' nozzle'):
                rest = name[len(model) + 1:-len(' nozzle')]
                if rest.replace('.', '', 1).isdigit():
                    out.add(rest)
    return sorted(out, key=float)


def _chamber_control(model: str | None, nozzle: str) -> bool | None:
    vals = []
    for fmt in SLICERS:
        m = profilegen.machine_preset(fmt, model, nozzle)
        if m:
            vals.append(str(m[1]['values'].get('support_chamber_temp_control')))
    return None if not vals else '1' in vals


async def _product(request: Request, filament_id: int | None) -> tuple[dict | None, dict, dict]:
    """(product, verified spec values, spec provenance). AI-recalled specifications are not treated as verified."""
    if filament_id is None:
        return None, {}, {}
    try:
        f = await request.app.state.spoolman_writer._get(f'/filament/{filament_id}')
    except SpoolmanWriteError as exc:
        raise HTTPException(404 if exc.status == 404 else 503, 'Product not found' if exc.status == 404 else str(exc)) from exc
    spec = await products.get_spec(_engine(request), filament_id)
    flat, prov = products.flat(spec), spec.get('provenance') or {}
    verified = {k: flat.get(k) for k in ('nozzle_temp_min', 'nozzle_temp_max', 'bed_temp_min', 'bed_temp_max',
                                         'max_volumetric_speed', 'chamber_temp', 'fan_min', 'fan_max')
                if isinstance(flat.get(k), (int, float)) and (prov.get(k) or {}).get('source') not in ('ai-recall', 'photo-estimate')}
    for k in ('density', 'diameter'):
        if isinstance(f.get(k), (int, float)):
            verified[k] = f[k]
    product = {'id': f.get('id'), 'name': f.get('name'), 'vendor': (f.get('vendor') or {}).get('name'),
               'material': f.get('material'), 'color_hex': f.get('color_hex'), 'density': f.get('density'),
               'diameter': f.get('diameter'), 'product_url': spec.get('product_url'),
               'data_sheet_url': flat.get('data_sheet_url'), 'flat': flat, 'prov': prov}
    return product, verified, prov


async def _profiles(request: Request, kind: str) -> list[dict]:
    async with _engine(request).connect() as c:
        return [_profile(r) for r in (await c.execute(select(pp_profile).where(pp_profile.c.kind == kind))).all()]


def _printer_label(label) -> str:
    """A printer Printport has no family for, by its own name: without a nozzle suffix or a note in brackets
    ('Voron 2.4 350 0.4 nozzle (mine)' and 'Voron 2.4 350' are the same printer)."""
    t = re.sub(r'\([^)]*\)', ' ', str(label).lower())
    t = re.sub(r'\b\d+(?:\.\d+)?\s*(?:mm)?\s*nozzle\b', ' ', t)
    return ' '.join(t.split())


async def _filament_of_spool(request: Request, spool_id: int) -> int:
    try:
        s = await request.app.state.spoolman_writer._get(f'/spool/{spool_id}')
    except SpoolmanWriteError as exc:
        raise HTTPException(404 if exc.status == 404 else 503, 'Spool not found' if exc.status == 404 else str(exc)) from exc
    fid = (s.get('filament') or {}).get('id')
    if not isinstance(fid, int):
        raise HTTPException(400, 'This spool has no product')
    return fid


async def _machine_context(request: Request, fmt: str, model: str | None, nozzle: str, printer_id: str | None,
                           machine_profile: dict | None = None) -> tuple[dict, str | None, str | None]:
    """Machine limits from the official preset, lowered (never raised) by the owner's own machine profile. Without an
    official preset, the owner's (imported) machine profile is the only source; limits it lacks stay unknown."""
    other = 'orcaslicer' if fmt == 'crealityprint' else 'crealityprint'
    if machine_profile is not None and (model is None or (profilegen.machine_preset(fmt, model, nozzle) is None
                                                          and profilegen.machine_preset(other, model, nozzle) is None)):
        return profilegen.limits_for(machine_profile.get('settings') or {}), None, None
    m = profilegen.machine_preset(fmt, model, nozzle)
    if m is None:
        other = 'orcaslicer' if fmt == 'crealityprint' else 'crealityprint'
        m = profilegen.machine_preset(other, model, nozzle)
        src_fmt = other
    else:
        src_fmt = fmt
    if m is None:
        return {}, None, None
    vals, url = profilegen.official_values('machine', src_fmt, m[0])
    limits = profilegen.limits_for(vals)
    for p in await _profiles(request, 'machine'):
        if (machine_profile is not None and p['id'] == machine_profile['id']) or \
                (printer_id and p.get('printer_id') == printer_id and str(p.get('nozzle') or '') == nozzle):
            for k, v in (p.get('settings') or {}).items():
                if k in limits and isinstance(v, (int, float)) and isinstance(limits[k], (int, float)) and k != 'min_layer_height' and v < limits[k]:
                    limits[k] = v
    return limits, m[0], url


def _evidence(proposal_fields: list[dict]) -> list[dict]:
    seen, out = set(), []
    for f in proposal_fields:
        for src, url, ref in ((f.get('base_source'), f.get('url'), None), (f.get('source'), f.get('url'), None)):
            if src and (src, url) not in seen:
                seen.add((src, url))
                out.append({'source': src, 'label': profilegen.SOURCE_LABEL.get(src, src), 'url': url,
                            'fields': sum(1 for x in proposal_fields if x.get('source') == src or x.get('base_source') == src)})
    order = {s: i for i, s in enumerate(profilegen.SOURCES)}
    return sorted(out, key=lambda e: order.get(e['source'], 9))


# -- options ---------------------------------------------------------------------------------------------
@router.get('/api/profiles/ai/options')
async def options(request: Request):
    """Everything the builder form needs: printers, nozzles, plates, slicers, objectives, bases, AI availability."""
    printers = []
    for p in await _printers(request):
        model = profilegen.printer_model(p)
        printers.append({'id': p['id'], 'name': p.get('name'), 'adapter': p.get('adapter'), 'model': model,
                         'nozzles': _nozzles(model), 'supported': bool(model)})
    store = _store(request)
    plan_gen, plan_diag = ai_router.plan(store, 'profile'), ai_router.plan(store, 'diagnose')
    official = {fmt: {'machine': profilegen.official_names('machine', fmt), 'process': profilegen.official_names('process', fmt)}
                for fmt in SLICERS}
    bases = {kind: [{'id': p['id'], 'name': p['name'], 'state': p['state'], 'version': p['version'],
                     'printer_id': p.get('printer_id'), 'nozzle': p.get('nozzle'), 'filament_id': p.get('filament_id'),
                     'printer_model': p.get('printer_model'),
                     'import_format': ((p.get('provenance') or {}).get('_import') or {}).get('format')}
                    for p in await _profiles(request, kind)] for kind in profilegen.TYPES}
    src = profilegen.official()['sources']
    return {'types': list(profilegen.TYPES), 'printers': printers, 'models': list(MODELS),
            'slicers': [{'id': k, 'label': v} for k, v in SLICERS.items()],
            'nozzle_types': list(profilegen.NOZZLE_TYPES), 'plates': [{'id': k, 'label': v} for k, v in PLATES.items()],
            'objectives': [{'id': k, 'label': v} for k, v in profilegen.OBJECTIVES.items()],
            'issues': [{'id': k, 'label': v} for k, v in profilegen.ISSUES.items()],
            'official': official, 'bases': bases,
            'official_sources': {fmt: {'repo': s['repo'], 'commit': s['commit']} for fmt, s in src.items()},
            'ai': {'available': bool(plan_gen['candidates']),
                   'providers': [c['provider']['name'] for c in plan_gen['candidates']],
                   'skipped': plan_gen['skipped'],
                   'vision_available': bool(plan_diag['candidates']),
                   'vision_providers': [c['provider']['name'] for c in plan_diag['candidates']]}}


# -- generation ------------------------------------------------------------------------------------------
@router.post('/api/profiles/ai/generate')
async def generate(request: Request):
    """Build a reviewable profile proposal. Nothing is saved; the proposal is kept for 30 days for review."""
    _engine(request)
    body = await write_body(request)
    if not isinstance(body, dict):
        raise HTTPException(400, 'Describe the profile to create')
    kind = body.get('kind')
    if not isinstance(kind, str) or kind not in profilegen.TYPES:
        raise HTTPException(400, 'Choose machine, filament or process')
    fmt = body.get('slicer', 'crealityprint')
    if not isinstance(fmt, str) or fmt not in SLICERS:
        raise HTTPException(400, 'Choose Creality Print or OrcaSlicer')
    objective = body.get('objective', 'balanced')
    if not isinstance(objective, str) or objective not in profilegen.OBJECTIVES:
        raise HTTPException(400, 'Unknown objective')
    requirements = _str(body, 'requirements', 1000)
    if objective == 'custom' and not requirements:
        raise HTTPException(400, 'Describe your custom requirements')
    nozzle = _str(body, 'nozzle', 6, '0.4')
    try:
        nozzle_mm = float(nozzle)
    except ValueError as exc:
        raise HTTPException(400, 'Invalid nozzle diameter') from exc
    if not 0.1 <= nozzle_mm <= 1.2:
        raise HTTPException(400, 'Invalid nozzle diameter')
    nozzle = f'{nozzle_mm:g}'
    nozzle_type = body.get('nozzle_type') or None
    if nozzle_type is not None and nozzle_type not in profilegen.NOZZLE_TYPES:
        raise HTTPException(400, 'Invalid nozzle type')
    plate = body.get('plate') or None
    if plate is not None and plate not in PLATES:
        raise HTTPException(400, 'Invalid build plate')
    printer_id = _str(body, 'printer_id', 32)
    printer = None
    if printer_id:
        printer = next((p for p in await _printers(request) if p['id'] == printer_id), None)
        if printer is None:
            raise HTTPException(404, 'Printer not found')
    model = profilegen.printer_model(printer) or (body.get('printer_model') if body.get('printer_model') in MODELS else None)
    base_ref = body.get('base') if isinstance(body.get('base'), dict) else {}
    printport = None
    if base_ref.get('profile_id'):
        printport = await _get(_engine(request), str(base_ref['profile_id'])[:32])
        if (printport.get('kind') or 'filament') != kind:
            raise HTTPException(400, 'The base profile is a different type')
    machine_profile = None
    if body.get('machine_profile_id'):
        machine_profile = await _get(_engine(request), str(body['machine_profile_id'])[:32])
        if (machine_profile.get('kind') or 'filament') != 'machine':
            raise HTTPException(400, 'Choose a machine profile for the printer limits')
    if kind == 'machine' and printport is not None and machine_profile is None:
        machine_profile = printport
    for label, prof, nz in (('machine profile', machine_profile, (machine_profile or {}).get('settings', {}).get('nozzle_diameter') or (machine_profile or {}).get('nozzle')),
                            ('base profile', printport, (printport or {}).get('nozzle'))):
        try:
            nzf = float(nz) if nz is not None else None
        except (TypeError, ValueError):
            nzf = None
        if prof is not None and nzf is not None and abs(nzf - nozzle_mm) > 1e-6:
            raise HTTPException(400, f'The {label} "{prof["name"]}" is for a {nzf:g} mm nozzle, not {nozzle} mm')
    # The printer, the base profile and the machine profile must describe the same printer family; never mix
    # one printer's official presets into another printer's imported profile.
    # a printer Printport has no family for is identified by its own label (two unknown printers are not one family)
    families = {profilegen.printer_model({'name': prof['printer_model']}) or _printer_label(prof['printer_model'])
                for prof in (printport, machine_profile) if prof is not None and prof.get('printer_model') and kind != 'filament'}
    if len(families) > 1:               # also with a registered printer that Printport has no family for
        raise HTTPException(400, 'The base profile and the machine profile are for different printers. '
                                 'Choose profiles for the same printer.')
    for label, prof in (('base profile', printport), ('machine profile', machine_profile)):
        if prof is None or not prof.get('printer_model') or kind == 'filament':
            continue
        theirs = profilegen.printer_model({'name': prof['printer_model']})
        if theirs != model:
            if printer is not None:
                raise HTTPException(400, f'The {label} "{prof["name"]}" is for {prof["printer_model"]}, not {printer.get("name")}. '
                                         'Choose the matching printer, or "Not a registered printer".')
            model = theirs if theirs else None
    if kind in ('machine', 'process') and not model and printport is None:
        raise HTTPException(400, 'This printer has no official presets in Printport. Import its machine and process presets '
                                 'from your slicer first; they become the baseline and the source of its limits.')
    spool_id = body.get('spool_id') if isinstance(body.get('spool_id'), int) and not isinstance(body.get('spool_id'), bool) else None
    filament_id = body.get('filament_id') if isinstance(body.get('filament_id'), int) and not isinstance(body.get('filament_id'), bool) else None
    if spool_id is not None:            # a spool is always resolved: its product wins, a different one is refused
        of_spool = await _filament_of_spool(request, spool_id)
        if filament_id is not None and filament_id != of_spool:
            raise HTTPException(400, 'That spool belongs to a different product')
        filament_id = of_spool
    if kind == 'filament' and filament_id is None:
        raise HTTPException(400, 'Choose a filament product or spool')
    if kind == 'filament' and printport is not None and printport.get('filament_id') not in (None, filament_id):
        raise HTTPException(400, 'The base profile belongs to a different filament product')
    product, verified, spec_prov = await _product(request, filament_id)
    limits, machine_name, machine_url = await _machine_context(request, fmt, model, nozzle, printer_id, machine_profile)
    if kind in ('machine', 'process') and not limits and printport is None:
        raise HTTPException(400, f'No official {model} preset exists for a {nozzle} mm nozzle')
    unverified = [profilegen.MACHINE[k]['label'] for k in ('max_speed_x', 'max_speed_y', 'max_accel_extruding', 'min_layer_height', 'max_layer_height')
                  if k not in limits] if kind in ('machine', 'process') else []
    compat = []
    imp = ((printport or {}).get('provenance') or {}).get('_import') or {}
    if kind == 'process' and imp.get('compatible_printers') and machine_profile is not None:
        mimp = (machine_profile.get('provenance') or {}).get('_import') or {}
        names = {x for x in (machine_profile.get('name'), mimp.get('name'), mimp.get('export_inherits')) if x}
        if not names & set(imp['compatible_printers']):
            compat.append(f'The process preset lists compatible printers {", ".join(imp["compatible_printers"][:4])}; '
                          f'"{machine_profile["name"]}" is not one of them. The slicer may hide it for this printer.')

    # Base: a Printport profile the owner chose (or the best matching one), over the official preset.
    if printport is None and kind == 'filament':
        # Never build on unreviewed AI output automatically: only calibrated or owner-written profiles qualify.
        # (The owner can still pick any profile explicitly as the base.)
        same = [p for p in await _profiles(request, 'filament') if p.get('filament_id') == filament_id
                and (p['state'] == 'calibrated' or not ((p.get('provenance') or {}).get('_generation')))]
        same.sort(key=lambda p: (p['state'] != 'calibrated', str(p.get('nozzle') or '0.4') != nozzle,
                                 bool(printer_id) and p.get('printer_id') != printer_id, -p.get('updated_at', 0)))
        printport = same[0] if same else None
    official_name = official_url = None
    official_vals: dict = {}
    if kind == 'machine' and machine_name is None:
        pass                                            # no official preset: the imported machine profile is the base
    elif kind == 'machine':
        official_name, official_url = machine_name, machine_url
        official_vals, _ = profilegen.official_values('machine', fmt, machine_name) if machine_name in profilegen.official_names('machine', fmt) \
            else profilegen.official_values('machine', 'orcaslicer' if fmt == 'crealityprint' else 'crealityprint', machine_name)
        if nozzle_type:
            official_vals['nozzle_type'] = nozzle_type
    elif kind == 'process':
        want = base_ref.get('official') if isinstance(base_ref.get('official'), str) else None
        names = profilegen.official_names('process', fmt)
        if want and want not in names:
            raise HTTPException(400, 'Unknown official process preset for this slicer')
        if not want and imp.get('export_inherits') in names:
            want = imp['export_inherits']                # an imported K2 process keeps its own official parent
        official_name = want or (profilegen.default_process(fmt, model, nozzle, objective) if model else None)
        official_vals, official_url = profilegen.official_values('process', fmt, official_name) if official_name else ({}, None)
    spec_values = profilegen.spec_to_filament(product['flat'], spec_prov, product) if (kind == 'filament' and product) else {}
    base = profilegen.build_base(kind, official_vals=official_vals, official_url=official_url, official_name=official_name,
                                 printport=printport, spec_values=spec_values)
    if kind == 'filament' and product and product.get('data_sheet_url'):
        for f in base.values():
            if f['source'] == 'verified' and not f.get('url'):
                f['url'] = product['data_sheet_url']
    mvs = None
    filament_profiles = [p for p in await _profiles(request, 'filament') if filament_id and p.get('filament_id') == filament_id]
    for p in sorted(filament_profiles, key=lambda p: p['state'] != 'calibrated'):
        if isinstance((p.get('settings') or {}).get('max_volumetric_speed'), (int, float)):
            mvs = p['settings']['max_volumetric_speed']
            break
    mvs = mvs or verified.get('max_volumetric_speed')
    if kind == 'filament' and isinstance((base.get('max_volumetric_speed') or {}).get('value'), (int, float)):
        mvs = base['max_volumetric_speed']['value']
    ctx = {'limits': limits, 'nozzle': nozzle, 'nozzle_mm': nozzle_mm, 'nozzle_type': nozzle_type, 'plate': PLATES.get(plate),
           'spec': verified, 'material': (product or {}).get('material'), 'max_volumetric_speed': mvs,
           'chamber_control': _chamber_control(model, nozzle) if model else False, 'unverified': unverified,
           'printer_label': ' · '.join(x for x in ((printer or {}).get('name'), model or (machine_profile or printport or {}).get('printer_model')) if x) or None,
           'material_label': ' '.join(x for x in ((product or {}).get('vendor'), (product or {}).get('name'),
                                                  f'({product["material"]})' if (product or {}).get('material') else None) if x) or None,
           'slicer_label': SLICERS[fmt], 'fmt': fmt}
    use_ai = body.get('use_ai', True) is not False
    provider_id = body.get('provider_id') if isinstance(body.get('provider_id'), str) else None
    prompt = profilegen.ai_prompt(kind, ctx, base, objective, requirements)
    # The stored proposal carries the request it answers (spool, printer, bases), so they are part of the key:
    # another spool of the same product never receives this proposal.
    scope = json.dumps([provider_id, spool_id, filament_id, printer_id, model, nozzle, nozzle_type, plate,
                        (printport or {}).get('id'), (printport or {}).get('version'),
                        (machine_profile or {}).get('id'), (machine_profile or {}).get('version')], default=str)
    input_hash = hashlib.sha256(('profile-gen|' + prompt + '|' + scope).encode()).hexdigest()
    ai_info: dict = {'used': use_ai, 'ok': False}
    raw, meta = None, None
    if use_ai:
        cached = None if body.get('refresh') else _cached(request, 'profile-gen', input_hash, provider_id, 'profile')
        if cached and (cached['result'].get('proposal') or {}).get('ai', {}).get('ok'):
            proposal = cached['result']['proposal']
            _cache_hit(request, 'profile', cached['result'].get('meta'))
            return {'id': cached['id'], **proposal, 'ai': {**proposal['ai'], 'cached': True}}
        client = ai.AIClient(_store(request))
        try:
            raw, meta = await ai_router.run(_store(request), 'profile', lambda p: client.complete_json(
                p, profilegen.AI_SYSTEM, prompt, profilegen.AI_SCHEMA), actor(request), provider_id)
            ai_info = {'used': True, 'ok': True, 'provider': meta.get('provider'), 'model': meta.get('model'),
                       'fallback': meta.get('fallback'), 'attempts': meta.get('attempts'), 'skipped': meta.get('skipped')}
        except ai.AIError as exc:
            ai_info = {'used': True, 'ok': False, 'error': str(exc)[:300], 'action': exc.action,
                       'attempts': getattr(exc, 'attempts', None), 'skipped': getattr(exc, 'skipped', None)}
    result = profilegen.propose(kind, base, raw, ctx, (meta or {}).get('model'))
    export_base = None
    if kind == 'machine':
        export_base = official_name if official_name in profilegen.official_names('machine', fmt) else (imp.get('export_inherits') if imp.get('format') == fmt else None)
    elif kind == 'process':
        export_base = official_name or (imp.get('export_inherits') if imp.get('format') == fmt else None)
    elif product:
        export_base = slicer.default_base(fmt, product.get('material'), model, nozzle)
    proposal = {
        'kind': kind, 'slicer': fmt, 'objective': objective, 'requirements': requirements,
        'request': {'printer_id': printer_id, 'printer_model': model, 'filament_id': filament_id, 'spool_id': spool_id,
                    'nozzle': nozzle, 'nozzle_type': nozzle_type, 'plate': plate},
        'context': {k: ctx[k] for k in ('limits', 'nozzle_mm', 'spec', 'material', 'max_volumetric_speed', 'chamber_control',
                                        'printer_label', 'material_label', 'unverified')},
        'compatibility': compat,
        'preserved': {'format': imp.get('format'), 'name': imp.get('name'), 'count': len(imp.get('passthrough') or {}),
                      'gcode': imp.get('gcode') or [], 'scripts': imp.get('scripts') or []} if imp else None, 'machine_profile': {k: machine_profile.get(k) for k in ('id', 'name', 'printer_model')} if machine_profile else None,
        'base': {'official': official_name, 'official_url': official_url,
                 'printport': {k: printport.get(k) for k in ('id', 'name', 'state', 'version')} if printport else None},
        'export_base': export_base, 'product': {k: (product or {}).get(k) for k in ('id', 'name', 'vendor', 'material', 'color_hex')} if product else None,
        **result, 'ai': ai_info, 'created_at': time.time(),
    }
    proposal['evidence'] = _evidence(proposal['fields'])
    row = _save(request, 'profile-gen', input_hash if ai_info['ok'] else hashlib.sha256(f'{input_hash}|{time.time()}'.encode()).hexdigest(),
                proposal, meta or {}, [{'kind': 'official-preset', 'url': official_url}] if official_url else [])
    return {'id': row['id'], **proposal}


def _proposal(request: Request, proposal_id: str) -> tuple[dict, dict]:
    row = _store(request).one('SELECT * FROM ai_results WHERE id=? AND kind=?', (str(proposal_id)[:64], 'profile-gen'))
    if row is None:
        raise HTTPException(404, 'Proposal not found; generate it again')
    return row, row['result']['proposal']


@router.post('/api/profiles/ai/{proposal_id}/save', status_code=201)
async def save(proposal_id: str, request: Request):
    """Save the reviewed proposal as a new profile, or as a new version of an existing uncalibrated profile.
    Saved profiles are "suggested" (uncalibrated) until a validation print is recorded."""
    engine = _writable(request)
    body = await write_body(request)
    if not isinstance(body, dict):
        raise HTTPException(400, 'Invalid request')
    row, proposal = _proposal(request, proposal_id)
    kind = proposal['kind']
    decisions = body.get('decisions') if isinstance(body.get('decisions'), dict) else {}
    try:
        settings, prov, changed = profilegen.finalize(kind, proposal, decisions)
    except ValueError as exc:
        errs = exc.args[0] if exc.args and isinstance(exc.args[0], list) else [str(exc)]
        raise HTTPException(400, 'Fix these values: ' + '; '.join(errs)[:600]) from exc
    _clean_settings(settings, kind)
    if not settings:
        raise HTTPException(400, 'Nothing to save')
    req = proposal.get('request') or {}
    gen = {'proposal': proposal_id, 'objective': proposal.get('objective'), 'requirements': (proposal.get('requirements') or '')[:300] or None,
           'slicer': proposal.get('slicer'), 'printer_model': req.get('printer_model'), 'nozzle': req.get('nozzle'),
           'nozzle_type': req.get('nozzle_type'), 'plate': req.get('plate'), 'base_official': proposal['base'].get('official'),
           # the filament a process profile was tuned for (a filament profile has its own column)
           'filament_id': req.get('filament_id') if proposal.get('kind') == 'process' else None,
           'base_profile': (proposal['base'].get('printport') or {}).get('id'), 'provider': proposal['ai'].get('provider'),
           'model': proposal['ai'].get('model'), 'at': time.time()}
    gen = {k: v for k, v in gen.items() if v is not None}
    target = body.get('profile_id')
    reviewed = proposal['base'].get('printport') or {}
    if reviewed.get('id'):
        # the proposal was reviewed against this version of its base (settings, custom G-code, locks)
        try:
            bp = await _get(engine, reviewed['id'])
        except HTTPException:
            bp = None
        if bp is None or bp.get('version') != reviewed.get('version'):
            raise HTTPException(409, 'The base profile changed or was removed after this proposal was made. Generate it again.')
    if target:
        current = await _get(engine, str(target)[:32])
        if (current.get('kind') or 'filament') != kind:
            raise HTTPException(400, 'That profile is a different type')
        if kind == 'filament' and req.get('filament_id') is not None and current.get('filament_id') != req.get('filament_id'):
            # a proposal tuned for one product never replaces another product's profile (save it as new instead)
            raise HTTPException(400, 'That profile is for a different filament product')
        expected = body.get('expected_version')
        if not isinstance(expected, int) or isinstance(expected, bool):
            raise HTTPException(400, 'expected_version (the version you reviewed) is required to replace a profile')
        if current['id'] == reviewed.get('id') and expected != reviewed.get('version'):
            raise HTTPException(409, 'This proposal was reviewed against another version of the profile. Generate it again.')
        meta = {}
        if current['state'] == 'calibrated':
            if body.get('confirm_calibrated') is not True:
                raise HTTPException(409, 'This profile is calibrated. Save the result as a new profile, or confirm a new version '
                                         '(it becomes uncalibrated until you validate it).')
            meta['state'] = 'suggested'
        elif current['state'] == 'draft':
            meta['state'] = 'suggested'
        settings_all = {**{k: None for k in current['settings'] if k not in settings}, **settings}
        out = await _update(request, engine, current['id'], body.get('expected_version'), meta, settings_all,
                            {'source': 'ai-builder', 'ref': proposal_id}, 'profile.ai_version', per_key=prov,
                            extra_prov={'_generation': gen})
    else:
        name = _str(body, 'name', 120)
        if not name:
            raise HTTPException(400, 'A profile name is required')
        pid = secrets.token_hex(8)
        now = time.time()
        stamp = {'ref': proposal_id, 'at': now, **({'by': actor(request)} if actor(request) else {})}
        base_prov, base_locks = {}, []
        if reviewed.get('id'):                    # bp: the reviewed version, checked above
            base_prov = {'_import': bp['provenance']['_import']} if (bp.get('provenance') or {}).get('_import') else {}
            base_locks = list(bp.get('locks') or [])
        values = {'id': pid, 'name': name, 'kind': kind, 'filament_id': req.get('filament_id') if kind == 'filament' else None,
                  'printer_id': req.get('printer_id'), 'printer_model': req.get('printer_model'), 'nozzle': req.get('nozzle'),
                  'plate': (req.get('plate') or None), 'firmware': None, 'state': 'suggested', 'favorite': False, 'version': 1,
                  'settings': settings, 'provenance': {**{k: {**v, **stamp} for k, v in prov.items()}, '_generation': gen, **base_prov},
                  'locks': [k for k in base_locks if k in settings], 'created_at': now, 'updated_at': now}
        async with engine.begin() as c:
            await c.execute(insert(pp_profile).values(**values))
        out = await _get(engine, pid)
    _store(request).update('ai_results', row['id'], {'status': 'accepted'}, actor(request), 'ai.profile-gen.accept')
    _audit(request, 'profile.ai_save', out['id'], {'kind': kind, 'proposal': proposal_id, 'changed': changed[:40]})
    return out


# -- calibration assistant ---------------------------------------------------------------------------------
async def _history(request: Request, printer_id: str | None) -> list[dict]:
    if not printer_id:
        return []
    try:
        async with _engine(request).connect() as c:
            rows = (await c.execute(sql_text(
                'SELECT filename, status, duration_s, filament_used_mm, finished_at FROM pp_print_job WHERE printer_id = :p '
                'ORDER BY COALESCE(finished_at, started_at, 0) DESC LIMIT 8'), {'p': printer_id})).mappings().all()
    except Exception:  # noqa: BLE001 — history is optional context
        return []
    return [{'job': (r['filename'] or '')[:60], 'status': r['status'],
             'minutes': round(r['duration_s'] / 60) if r['duration_s'] else None,
             'filament_m': round(r['filament_used_mm'] / 1000, 1) if r['filament_used_mm'] else None,
             'finished': time.strftime('%Y-%m-%d', time.gmtime(r['finished_at'])) if r['finished_at'] else None} for r in rows]


async def _linked_printer(request: Request, p: dict) -> dict | None:
    """The profile's linked printer, unless its known model differs from the one the profile names."""
    if not p.get('printer_id'):
        return None
    printer = next((x for x in await _printers(request) if x['id'] == p['printer_id']), None)
    return printer if profilegen.link_agrees(printer, p.get('printer_model')) else None


async def _profile_context(request: Request, p: dict) -> dict:
    printer = await _linked_printer(request, p)
    gen = (p.get('provenance') or {}).get('_generation') or {}
    own = (('Creality ' + p['printer_model']) if p.get('printer_model') and ('Creality ' + p['printer_model']) in MODELS else
           p.get('printer_model') if p.get('printer_model') in MODELS else None)
    # The generation record only fills in for a profile that names no model, or still names the family it was
    # generated for: once printer_model is edited to anything else, the stale record no longer supplies machine
    # limits (printer links are unaffected; see profilegen.link_agrees).
    named = profilegen.printer_model({'name': p.get('printer_model')}) if p.get('printer_model') else None
    generated = gen.get('printer_model') if not p.get('printer_model') or (
        named and named == profilegen.printer_model({'name': gen.get('printer_model')})) else None
    model = profilegen.printer_model(printer) or own or named or generated
    nozzle = str(p.get('nozzle') or gen.get('nozzle') or '0.4')
    try:
        nozzle_mm = float(nozzle)
    except ValueError:
        nozzle_mm, nozzle = 0.4, '0.4'
    limits, _, _ = await _machine_context(request, gen.get('slicer') or 'crealityprint', model, nozzle,
                                          (printer or {}).get('id'))
    fid = p.get('filament_id') or gen.get('filament_id')
    product, verified, _ = await _product(request, fid) if fid else (None, {}, {})
    return {'fmt': gen.get('slicer') or ((p.get('provenance') or {}).get('_import') or {}).get('format'),
            'limits': limits, 'nozzle': nozzle, 'nozzle_mm': nozzle_mm, 'spec': verified,
            'material': (product or {}).get('material'), 'chamber_control': _chamber_control(model, nozzle),
            'max_volumetric_speed': (p.get('settings') or {}).get('max_volumetric_speed') or verified.get('max_volumetric_speed'),
            'printer_label': ' · '.join(x for x in ((printer or {}).get('name'), model) if x) or None,
            'material_label': ' '.join(x for x in ((product or {}).get('vendor'), (product or {}).get('name')) if x) or None}


async def _calibrations(request: Request, profile_id: str) -> list[dict]:
    async with _engine(request).connect() as c:
        return [dict(r._mapping) for r in (await c.execute(
            select(pp_calibration).where(pp_calibration.c.profile_id == profile_id)
            .order_by(pp_calibration.c.created_at.desc()).limit(20))).all()]


@router.post('/api/profiles/{profile_id}/ai/diagnose', status_code=201)
async def diagnose(profile_id: str, request: Request):
    """Analyse photos of a print or calibration object with the profile, printer, filament, calibration and print
    history. The diagnosis is recorded in the profile history; it is a suggestion, never a definitive finding."""
    engine = _writable(request)
    body = await write_body(request)
    if not isinstance(body, dict):
        raise HTTPException(400, 'Describe the problem')
    p = await _get(engine, profile_id)
    problem = _str(body, 'problem', 1500)
    # a missing or null list is empty; any other non-list (0, "", {}) is refused, not read as empty
    issues = body.get('issues') if body.get('issues') is not None else []
    if not isinstance(issues, list) or not all(isinstance(i, str) and i in profilegen.ISSUES for i in issues):
        raise HTTPException(400, 'Unknown problem category')
    ids = body.get('images') if body.get('images') is not None else []
    if not isinstance(ids, list) or len(ids) > MAX_DIAG_IMAGES:
        raise HTTPException(400, f'Send at most {MAX_DIAG_IMAGES} photos')
    if not ids and not problem:
        raise HTTPException(400, 'Add photos or describe the problem')
    images = []
    for digest in ids:
        try:
            data = _uploads(request).read(str(digest))
        except ImageRejected as exc:
            raise HTTPException(400, 'Invalid image id') from exc
        if data is None:
            raise HTTPException(404, 'Photo not found; upload it again')
        images.append(data)
    related = []
    related_ids = body.get('related') if body.get('related') is not None else []
    if not isinstance(related_ids, list):
        raise HTTPException(400, 'related: a list of profile IDs')
    for rid in related_ids[:2]:
        if isinstance(rid, str) and rid != profile_id:
            r = await _get(engine, rid[:32])
            related.append({'kind': r.get('kind') or 'filament', 'name': r['name'], 'settings': r['settings']})
    ctx = {**await _profile_context(request, p), 'related': related}
    cals = await _calibrations(request, profile_id)
    history = await _history(request, (await _linked_printer(request, p) or {}).get('id'))
    prompt = profilegen.diag_prompt(p, ctx, problem or '', issues, cals, history)
    task = 'diagnose' if images else 'profile'
    provider_id = body.get('provider_id') if isinstance(body.get('provider_id'), str) else None
    input_hash = hashlib.sha256(('diagnose|' + prompt + '|' + '|'.join(map(str, ids)) + '|' + (provider_id or '')).encode()).hexdigest()
    cached = None if body.get('refresh') else _cached(request, 'profile-diagnose', input_hash, provider_id, task)
    if cached:
        raw, meta = cached['result']['proposal'], cached['result']['meta']
        _cache_hit(request, task, meta)
    else:
        client = ai.AIClient(_store(request))
        try:
            raw, meta = await ai_router.run(_store(request), task, lambda prov: client.complete_json(
                prov, profilegen.DIAG_SYSTEM, prompt, profilegen.DIAG_SCHEMA, images or None), actor(request), provider_id)
        except ai.AIError as exc:
            raise HTTPException(exc.status if 400 <= exc.status < 600 else 502, str(exc)[:300]) from exc
        _save(request, 'profile-diagnose', input_hash, raw, meta, [])
    result = profilegen.diagnosis(p, raw, ctx, meta.get('model'))
    result['provider'] = meta.get('provider')
    result['photos'] = list(ids)                         # kept for before/after comparisons
    for a in result.get('adjustments') or []:
        if a.get('key') in (p.get('locks') or []) and a.get('status') != 'rejected':
            a['status'] = 'rejected'
            a['issues'] = (a.get('issues') or []) + ['Locked by you; unlock it in the profile editor to change it']
    cid = secrets.token_hex(8)
    inputs = {'problem': (problem or '')[:120], 'issues': ','.join(issues)[:120], 'photos': len(images),
              'version': p['version'], 'provider': str(meta.get('provider') or '')[:120], 'model': str(meta.get('model') or '')[:120]}
    async with engine.begin() as c:
        await c.execute(insert(pp_calibration).values(
            id=cid, profile_id=profile_id, spool_id=body.get('spool_id') if isinstance(body.get('spool_id'), int) and not isinstance(body.get('spool_id'), bool) else None,
            kind='ai_diagnosis', inputs=inputs, result=result, notes=problem, actor=actor(request), created_at=time.time()))
    _audit(request, 'calibration.ai_diagnosis', profile_id, {'calibration': cid, 'photos': len(images)})
    return {'id': cid, 'diagnosis': result, 'ai': {'provider': meta.get('provider'), 'model': meta.get('model'),
                                                   'cached': bool(cached), 'fallback': meta.get('fallback')}}


@router.post('/api/profiles/{profile_id}/ai/diagnose/{diagnosis_id}/apply')
async def apply_diagnosis(profile_id: str, diagnosis_id: str, request: Request):
    """Apply accepted adjustments from a diagnosis as a new profile version (or a new profile) and record them in
    the profile history. Nothing is sent to the printer."""
    engine = _writable(request)
    body = await write_body(request)
    if not isinstance(body, dict) or not isinstance(body.get('accept'), list) or not body['accept'] \
            or not all(isinstance(k, str) for k in body['accept']):
        raise HTTPException(400, 'Choose the adjustments to apply')
    p = await _get(engine, profile_id)
    expected = body.get('expected_version')
    if expected is not None and (not isinstance(expected, int) or isinstance(expected, bool) or expected != p.get('version')):
        raise HTTPException(409, 'The profile changed since you reviewed this diagnosis. Reload it and try again.')
    kind = p.get('kind') or 'filament'
    async with engine.connect() as c:
        row = (await c.execute(select(pp_calibration).where(
            (pp_calibration.c.id == diagnosis_id) & (pp_calibration.c.profile_id == profile_id)
            & (pp_calibration.c.kind == 'ai_diagnosis')))).first()
    if row is None:
        raise HTTPException(404, 'Diagnosis not found')
    adj = {a['key']: a for a in (row._mapping['result'] or {}).get('adjustments') or []}
    values = body.get('values') if isinstance(body.get('values'), dict) else {}
    chosen, per_key = {}, {}
    for k in body['accept']:
        a = adj.get(k)
        if a is None or a.get('status') == 'rejected':
            raise HTTPException(400, f'{k}: not an applicable adjustment')
        if k in (p.get('locks') or []):
            raise HTTPException(400, f'{profilegen.SCHEMAS[kind][k]["label"] if k in profilegen.SCHEMAS[kind] else k}: locked; unlock it in the profile editor first')
        v = values.get(k, a.get('value'))
        chosen[k] = v
        per_key[k] = {'reason': a.get('reason'), 'confidence': a.get('confidence'),
                      **({'note': 'Edited before applying'} if k in values and values[k] != a.get('value') else {})}
    chosen = _clean_settings(chosen, kind)
    ctx = await _profile_context(request, p)
    ctx['base'] = p['settings']
    merged = {**p['settings'], **chosen}
    for k, v in chosen.items():
        st, msgs, _ = profilegen.check(kind, k, v, ctx, merged)
        if st == 'rejected':
            raise HTTPException(400, f'{profilegen.SCHEMAS[kind][k]["label"]}: {"; ".join(msgs)}')
    touches_calibrated = p['state'] == 'calibrated' or any(
        (p.get('provenance') or {}).get(k, {}).get('source') == 'calibration' for k in chosen)
    as_new = body.get('as_new') is True
    if touches_calibrated and not as_new and body.get('confirm_calibrated') is not True:
        raise HTTPException(409, 'This changes a calibrated profile. Save as a new profile, or confirm a new version '
                                 '(it becomes uncalibrated until you validate it).')
    cid = secrets.token_hex(8)

    async def adjustment(c, target):           # committed with the profile change, never without it
        await c.execute(insert(pp_calibration).values(
            id=cid, profile_id=target, spool_id=None, kind='adjustment',
            inputs={'diagnosis': diagnosis_id, 'from_profile': profile_id, 'keys': ','.join(chosen)[:120],
                    'before': {k: p['settings'].get(k) for k in chosen}},
            result=chosen, notes='Applied from an AI diagnosis; record a validation print to confirm the result.',
            actor=actor(request), created_at=time.time()))
    if as_new:
        pid, now = secrets.token_hex(8), time.time()
        name = _str(body, 'name', 120) or f'{p["name"]} (adjusted)'
        prov = {**{k: v for k, v in (p.get('provenance') or {}).items()},
                **{k: {'source': 'ai-diagnosis', 'ref': diagnosis_id, 'at': now, **{x: y for x, y in per_key[k].items() if y}} for k in chosen}}
        async with engine.begin() as c:
            await c.execute(insert(pp_profile).values(
                id=pid, kind=kind, filament_id=p['filament_id'], name=name[:120], printer_id=p['printer_id'],
                printer_model=p['printer_model'], nozzle=p['nozzle'], plate=p['plate'], firmware=p['firmware'], state='suggested',
                favorite=False, version=1, settings=merged, provenance=prov, locks=list(p.get('locks') or []), created_at=now, updated_at=now))
            await adjustment(c, pid)
        target = pid
        out = await _get(engine, pid)
    else:
        meta = {'state': 'suggested'} if p['state'] in ('calibrated', 'draft') else {}
        # bound to the version whose locks and values were checked above (a concurrent edit gets a 409)
        out = await _update(request, engine, profile_id, p['version'], meta, chosen,
                            {'source': 'ai-diagnosis', 'ref': diagnosis_id}, 'profile.ai_adjust', per_key=per_key,
                            also=lambda c: adjustment(c, profile_id))
        target = profile_id
    _audit(request, 'profile.ai_adjust', target, {'diagnosis': diagnosis_id, 'keys': sorted(chosen), 'new_profile': as_new})
    return out


OUTCOMES = {'improved': 'Improved', 'partly': 'Partly improved', 'no_change': 'No change', 'worse': 'Worse'}


@router.post('/api/profiles/{profile_id}/ai/outcome', status_code=201)
async def record_outcome(profile_id: str, request: Request):
    """Record whether an applied adjustment helped: the owner's own judgement, with optional after photos shown next
    to the diagnosis photos. Advisory history only: it does not calibrate the profile or change any setting."""
    engine = _writable(request)
    body = await write_body(request)
    if not isinstance(body, dict):
        raise HTTPException(400, 'Invalid request')
    if not isinstance(body.get('outcome'), str) or body['outcome'] not in OUTCOMES:
        raise HTTPException(400, 'Choose improved, partly improved, no change or worse')
    await _get(engine, profile_id)
    async with engine.connect() as c:
        adj = (await c.execute(select(pp_calibration).where(
            (pp_calibration.c.id == str(body.get('adjustment_id') or '')[:32]) & (pp_calibration.c.profile_id == profile_id)
            & (pp_calibration.c.kind == 'adjustment')))).first()
        if adj is None:
            raise HTTPException(404, 'Adjustment not found for this profile')
        adj = adj._mapping
        diag = (await c.execute(select(pp_calibration).where(
            (pp_calibration.c.id == str((adj['inputs'] or {}).get('diagnosis') or '')) & (pp_calibration.c.kind == 'ai_diagnosis')))).first()
    photos = body.get('photos') if isinstance(body.get('photos'), list) else []
    if len(photos) > 4 or any(not isinstance(x, str) for x in photos):
        raise HTTPException(400, 'Up to four photos')
    store = _uploads(request) if photos else None     # a text-only outcome needs no upload store
    for x in photos:
        try:
            if store.read(x) is None:
                raise HTTPException(400, 'A photo was not found; upload it again')
        except ImageRejected as exc:
            raise HTTPException(400, str(exc)) from exc
    before = ((diag._mapping['result'] or {}).get('photos') or []) if diag is not None else []
    result = {'outcome': body['outcome'], 'adjustment': adj['id'], 'diagnosis': (adj['inputs'] or {}).get('diagnosis'),
              'changes': adj['result'] or {}, 'before_values': (adj['inputs'] or {}).get('before') or {},
              'before_photos': before[:4], 'after_photos': photos}
    cid = secrets.token_hex(8)
    note = _str(body, 'note', 500)
    async with engine.begin() as c:
        await c.execute(insert(pp_calibration).values(
            id=cid, profile_id=profile_id, spool_id=None, kind='outcome',
            inputs={'adjustment': adj['id'], 'photos': len(photos)}, result=result, notes=note,
            actor=actor(request), created_at=time.time()))
    _audit(request, 'calibration.outcome', profile_id, {'calibration': cid, 'adjustment': adj['id'], 'outcome': body['outcome']})
    return {'id': cid, 'kind': 'outcome', 'result': result, 'notes': note}
