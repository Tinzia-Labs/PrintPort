"""Printport native API, /api/printport/v1 (OpenAPI: /api/printport/v1/openapi.json, docs: /docs).

Authentication, CSRF and scoped tokens are enforced by the hosting app's middleware.
Applying, rejecting or reversing usage requires an administrator session (not a token).
"""
from __future__ import annotations

import json
import time
from typing import Any

from fastapi import FastAPI, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import text

from services.printport_inventory import accounting
from services.printport_printers import adapters, slots
from services.printport_printers import environment as envmod

api = FastAPI(title='Printport API', version='1.0.0', docs_url=None, redoc_url=None, description=(
    'Native Printport API: printers, filament systems, telemetry, print history and usage accounting. '
    'The Spoolman-compatible inventory API is served separately under /api/v1. '
    'Browser sessions sign in with Printport (local accounts or Authentik); external applications use scoped bearer '
    'tokens (Settings → Developer → API tokens). Every printer command except the chamber light, RFID programming and '
    'automatic deductions are unavailable through this API.'))

TAGS = [('System', 'Service status and adapter catalogue'), ('Printers', 'Configured printers, detection and diagnostics'),
        ('Lighting', 'Chamber light state and switching (the only printer command)'),
        ('Environment', 'Filament-unit enclosure temperature and humidity (CFS, AMS, ...), history and high-humidity '
                        'alerts. This is the filament system\'s own sensor, not the printer chamber.'),
        ('Filament systems', 'Feeder units, slots and spool assignments'), ('Camera', 'Camera snapshots'),
        ('Print history', 'Jobs recorded from printers and printer events'),
        ('Usage', 'Filament usage accounting (proposed; applying needs an administrator)')]


def _tag(path: str) -> str:
    if path.endswith('/light'):
        return 'Lighting'
    if '/camera' in path:
        return 'Camera'
    if path.startswith('/environment'):
        return 'Environment'
    if path.startswith(('/feeders', '/assignments')) or '/slots' in path:
        return 'Filament systems'
    if path.startswith(('/print-jobs', '/events')):
        return 'Print history'
    if path.startswith('/usage'):
        return 'Usage'
    if path.startswith(('/status', '/adapters', '/capabilities')):
        return 'System'
    return 'Printers'


def _openapi():
    if api.openapi_schema is None:
        from fastapi.openapi.utils import get_openapi
        spec = get_openapi(title=api.title, version=api.version, description=api.description, routes=api.routes,
                           tags=[{'name': n, 'description': d} for n, d in TAGS])
        for path, item in spec.get('paths', {}).items():
            for op in item.values():
                if isinstance(op, dict) and not op.get('tags'):
                    op['tags'] = [_tag(path)]
        spec['servers'] = [{'url': '/api/printport/v1'}]
        spec.setdefault('components', {})['securitySchemes'] = {
            'token': {'type': 'http', 'scheme': 'bearer', 'description': 'Scoped Printport API token (ppt_…)'}}
        spec['security'] = [{}, {'token': []}]
        api.openapi_schema = spec
    return api.openapi_schema


api.openapi = _openapi


def _native(request: Request):
    native = request.app.state.native if hasattr(request.app.state, 'native') else None
    if native is None or native.engine is None:
        raise HTTPException(503, 'Native inventory unavailable')
    return native


def _person(request: Request) -> str:
    sub = (getattr(request.state, 'user', None) or {}).get('sub') or ''
    if not sub or sub.startswith('token:'):
        raise HTTPException(403, 'This action needs an administrator session')
    return sub


def _rows(rows) -> list[dict]:
    out = []
    for r in rows:
        d = dict(r)
        for k in ('capabilities', 'config', 'data', 'scopes'):
            if isinstance(d.get(k), str):
                try:
                    d[k] = json.loads(d[k])
                except ValueError:
                    pass
        out.append(d)
    return out


@api.get('/status', summary='Native inventory and printer service status')
async def status(request: Request) -> dict:
    native = request.app.state.native
    printers = request.app.state.printers
    return {'inventory': await native.status(),
            'printers': printers.snapshot() if printers else {}, 'polling': bool(printers and printers.tasks)}


@api.get('/adapters', summary='Supported printer and feeder adapters with capabilities')
async def list_adapters() -> list[dict]:
    return adapters.catalog()


@api.get('/printers', summary='Configured printers')
async def list_printers(request: Request) -> list[dict]:
    native = _native(request)
    async with native.engine.connect() as c:
        return _rows((await c.execute(text('SELECT * FROM pp_printer ORDER BY name'))).mappings().all())


@api.get('/printers/{printer_id}/live', summary='Latest observation and temperature history')
async def printer_live(printer_id: str, request: Request) -> dict:
    svc = request.app.state.printers
    if not svc or printer_id not in svc.latest and printer_id not in svc.errors:
        raise HTTPException(404, 'No live data for this printer')
    return {'observation': svc.latest.get(printer_id), 'error': svc.errors.get(printer_id),
            'history': list(svc.history.get(printer_id, []))}


@api.get('/feeders', summary='Filament systems and slots')
async def list_feeders(request: Request) -> list[dict]:
    native = _native(request)
    async with native.engine.connect() as c:
        feeders = _rows((await c.execute(text('SELECT * FROM pp_feeder ORDER BY printer_id, unit_index'))).mappings().all())
        slots = _rows((await c.execute(text('SELECT * FROM pp_slot ORDER BY feeder_id, position'))).mappings().all())
    for f in feeders:
        f['slots'] = [s for s in slots if s['feeder_id'] == f['id']]
    return feeders


@api.get('/print-jobs', summary='Print history recorded from printers')
async def list_jobs(request: Request, limit: int = 100) -> list[dict]:
    native = _native(request)
    async with native.engine.connect() as c:
        return _rows((await c.execute(text('SELECT * FROM pp_print_job ORDER BY COALESCE(finished_at, started_at, created_at) '
                                           'DESC LIMIT :l'), {'l': max(1, min(limit, 500))})).mappings().all())


@api.get('/usage', summary='Usage accounting events')
async def list_usage(request: Request, state: str | None = None, limit: int = 200) -> list[dict]:
    native = _native(request)
    sql = 'SELECT * FROM pp_usage_event'
    params: dict[str, Any] = {'l': max(1, min(limit, 1000))}
    if state:
        sql += ' WHERE state = :s'
        params['s'] = state
    async with native.engine.connect() as c:
        return _rows((await c.execute(text(sql + ' ORDER BY id DESC LIMIT :l'), params)).mappings().all())


class UsageIn(BaseModel):
    event_uid: str = Field(min_length=8, max_length=128)
    spool_id: int
    kind: str = 'manual'
    weight_g: float | None = None
    length_mm: float | None = None
    note: str | None = Field(default=None, max_length=500)


@api.post('/usage', status_code=201, summary='Record a usage event (proposed; not applied)')
async def record_usage(body: UsageIn, request: Request) -> dict:
    native = _native(request)
    actor = (getattr(request.state, 'user', None) or {}).get('sub')
    try:
        async with native.engine.begin() as c:
            return await c.run_sync(lambda conn: accounting.record(
                conn, event_uid=body.event_uid, spool_id=body.spool_id, kind=body.kind, source='person',
                weight_g=body.weight_g, length_mm=body.length_mm, actor=actor, data={'note': body.note} if body.note else {}))
    except accounting.AccountingError as exc:
        raise HTTPException(exc.status, str(exc)) from exc


@api.post('/usage/{event_uid}/{action}', summary='Apply, reject or reverse a usage event (administrator session)')
async def act_usage(event_uid: str, action: str, request: Request) -> dict:
    actor = _person(request)
    native = _native(request)
    fn = {'apply': accounting.apply, 'reject': accounting.reject, 'reverse': accounting.reverse}.get(action)
    if fn is None:
        raise HTTPException(404, 'Unknown action')
    try:
        async with native.engine.begin() as c:
            return await c.run_sync(lambda conn: fn(conn, event_uid, actor=actor))
    except accounting.AccountingError as exc:
        raise HTTPException(exc.status, str(exc)) from exc


@api.get('/printers/{printer_id}/slots', summary='Feeder slots with observed state and assigned spool')
async def printer_slots(printer_id: str, request: Request) -> list[dict]:
    return await slots.list_slots(_native(request).engine, printer_id)


class AssignIn(BaseModel):
    spool_id: int


async def _slot_call(fn, *args):
    try:
        return await fn(*args)
    except slots.SlotError as exc:
        raise HTTPException(exc.status, str(exc)) from exc


@api.put('/printers/{printer_id}/slots/{label}/assignment', summary='Assign a spool to a slot (administrator session)')
async def assign_slot(printer_id: str, label: str, body: AssignIn, request: Request) -> dict:
    return await _slot_call(slots.assign, _native(request).engine, printer_id, label, body.spool_id, _person(request))


@api.delete('/printers/{printer_id}/slots/{label}/assignment', summary='Clear a slot assignment (administrator session)')
async def unassign_slot(printer_id: str, label: str, request: Request) -> dict:
    return await _slot_call(slots.unassign, _native(request).engine, printer_id, label, _person(request))


@api.post('/printers/{printer_id}/slots/{label}/confirm', summary='Confirm an assignment after a slot change')
async def confirm_slot(printer_id: str, label: str, request: Request) -> dict:
    return await _slot_call(slots.acknowledge, _native(request).engine, printer_id, label, _person(request))


@api.get('/events', summary='Printer and slot event history')
async def list_events(request: Request, printer_id: str | None = None, limit: int = 200) -> list[dict]:
    return await slots.events(_native(request).engine, printer_id, max(1, min(limit, 1000)))


# -- Filament-unit environment ------------------------------------------------------------
class EnvironmentCapability(BaseModel):
    temperature: bool = Field(description='The unit reports an enclosure temperature')
    humidity: str | None = Field(description="'percent' (% RH), 'index' (vendor scale) or null")
    verified: bool = Field(description='Field names, units and encoding were checked on real hardware')
    source: str | None = Field(description='Where the value comes from in the printer telemetry')
    note: str | None = None


class EnvironmentAlertState(BaseModel):
    active: bool
    since: float | None = Field(None, description='When humidity first reached the threshold (Unix seconds)')
    raised_at: float | None = Field(None, description='When the alert was raised (Unix seconds)')
    threshold: float | None = None


class EnvironmentReading(BaseModel):
    printer_id: str
    unit: str = Field(description='Stable unit key: feeder kind and index, e.g. creality-cfs:0')
    name: str | None = Field(description='Unit name, e.g. CFS-1')
    kind: str | None
    unit_index: int | None
    status: str = Field(description='ok | stale (printer not polled recently) | unavailable (unit connected, sensor not '
                                    'reporting) | disconnected | unsupported (no sensor) | not_reported (declared unit)')
    temperature_c: float | None = Field(description='Enclosure temperature of the filament unit in °C (not the chamber)')
    humidity_pct: float | None = Field(description='Relative humidity inside the filament unit in %')
    humidity_index: int | None = Field(None, description='Vendor humidity index (Bambu AMS 1-5) when no percentage')
    last_updated: float | None = Field(description='Time of the reading shown (Unix seconds); older than now when stale')
    age_seconds: int | None
    capability: EnvironmentCapability
    alert: EnvironmentAlertState | None
    threshold: float | None = Field(description='High-humidity threshold for this unit, null when alerts are off')
    threshold_source: str | None = Field(None, description="'unit' override, 'material' guidance or 'global' value")
    recommended: 'Recommendation | None' = Field(None, description='Storage guidance for the loaded materials (not a measurement)')
    desiccant: 'DesiccantStatus | None' = None


class MaterialGuidance(BaseModel):
    material: str = Field(description='Material reported by the printer for a loaded slot')
    guidance_for: str | None = Field(description='Guidance entry used (PLA+ -> PLA); null when none applies')
    max_humidity_pct: float | None


class Recommendation(BaseModel):
    max_humidity_pct: float | None = Field(description='Strictest recommended maximum RH among the loaded materials')
    limiting: list[str] = Field(description='Materials that set that limit')
    materials: list[MaterialGuidance]
    basis: str = Field('guidance', description='Always guidance: a recommendation, never a measurement')
    note: str


class DesiccantStatus(BaseModel):
    state: str = Field(description='ok | due_soon | overdue | no_record')
    interval_days: int
    reminders: bool
    last_at: float | None = Field(description='Last replacement or regeneration (Unix seconds)')
    last_action: str | None
    due_at: float | None
    days_left: float | None
    reminder: bool | None = None


class ChamberReading(BaseModel):
    printer_id: str
    name: str | None
    temperature_c: float | None = Field(description="The printer's own chamber sensor, separate from filament units")
    status: str


class EnvironmentNow(BaseModel):
    units: list[EnvironmentReading]
    chamber: list[ChamberReading]
    alerts: list[dict] = Field(description='Active high-humidity alerts')
    reminders: list[dict] = Field(default_factory=list, description='Desiccant replacements due soon or overdue')


EnvironmentReading.model_rebuild()


class EnvironmentPoint(BaseModel):
    at: float
    temperature_c: float | None
    humidity_pct: float | None
    humidity_min: float | None
    humidity_max: float | None
    samples: int


class EnvironmentSeries(BaseModel):
    printer_id: str
    unit: str
    name: str | None
    bucket_seconds: int
    hours: float
    points: list[EnvironmentPoint]


class UnitAlertSetting(BaseModel):
    enabled: bool = True
    humidity_pct: float | None = Field(None, ge=5, le=95, description='Override of the global threshold')
    desiccant_days: int | None = Field(None, ge=1, le=365, description='Override of the desiccant interval')
    reminders: bool | None = Field(None, description='Override: desiccant reminders for this unit')


class EnvironmentAlertSettings(BaseModel):
    enabled: bool = Field(True, description='Raise in-app alerts for high humidity')
    humidity_pct: float = Field(50, ge=5, le=95, description='Alert when relative humidity is at or above this')
    minutes: int = Field(30, ge=0, le=1440, description='… continuously for this many minutes')
    clear_margin: float = Field(3, ge=0, le=20, description='Clears when humidity falls this far below the threshold')
    threshold_mode: str = Field('fixed', pattern='^(fixed|material)$',
                                description="'fixed': the threshold above; 'material': the strictest storage guidance "
                                            'for the materials loaded in each unit (falls back to the fixed value)')
    desiccant_days: int = Field(30, ge=1, le=365, description='Replace or regenerate desiccant every this many days')
    reminder_lead_days: int = Field(3, ge=0, le=60, description='Remind this many days before it is due')
    reminders: bool = Field(True, description='Show desiccant reminders')
    units: dict[str, UnitAlertSetting] = Field(default_factory=dict, description='Per-unit overrides keyed by unit key')


def _svc(request: Request):
    svc = getattr(request.app.state, 'printers', None)
    if svc is None:
        raise HTTPException(503, 'Printer polling is not running')
    return svc


@api.get('/environment', response_model=EnvironmentNow, summary='Current filament-unit temperature and humidity')
async def environment_now(request: Request, printer_id: str | None = None) -> dict:
    """One reading per filament unit (each CFS / AMS separately) with its status and last update time, plus each
    printer's chamber temperature listed separately. Stale or missing data is reported as such, never as current."""
    svc = _svc(request)
    await svc.environment.load()
    await svc.environment.refresh_settings()
    units, chamber = [], []
    for p in await svc.printers():
        if printer_id and p['id'] != printer_id:
            continue
        units += svc.environment_readings(p['id'])
        obs = svc.latest.get(p['id']) or {}
        t = ((obs.get('temperatures') or {}).get('chamber') or {}).get('actual')
        chamber.append({'printer_id': p['id'], 'name': p.get('name'), 'temperature_c': t,
                        'status': 'ok' if svc.fresh(p['id']) and t is not None else 'stale' if obs else 'unavailable'})
    alerts = [a for a in svc.environment.active_alerts() if not printer_id or a['printer_id'] == printer_id]
    reminders = [r for r in svc.environment.reminders() if not printer_id or r['printer_id'] == printer_id]
    return {'units': units, 'chamber': chamber, 'alerts': alerts, 'reminders': reminders}


@api.get('/environment/history', response_model=list[EnvironmentSeries], summary='Filament-unit environment history')
async def environment_history(request: Request, printer_id: str | None = None, unit: str | None = None,
                              hours: float = 24, points: int = 288) -> list[dict]:
    """Averaged samples per unit (a sample is stored every 5 minutes, sooner after a change; kept 90 days).
    ``humidity_min``/``humidity_max`` give the range inside each bucket."""
    native = _native(request)
    if not 0 < hours <= envmod.RETENTION_DAYS * 24:
        raise HTTPException(400, f'hours must be between 0 and {envmod.RETENTION_DAYS * 24}')
    return await envmod.history(native.engine, printer_id, unit, hours, max(10, min(points, 1000)))


@api.get('/environment/alerts', summary='High-humidity alerts: active and recent')
async def environment_alerts(request: Request, limit: int = 50) -> dict:
    native = _native(request)
    svc = _svc(request)
    await svc.environment.load()
    async with native.engine.connect() as c:
        rows = _rows((await c.execute(text(
            "SELECT printer_id, kind, data, at FROM pp_event WHERE kind LIKE 'environment.%' ORDER BY at DESC LIMIT :l"),
            {'l': max(1, min(limit, 500))})).mappings().all())
    return {'active': svc.environment.active_alerts(), 'recent': rows}


@api.get('/environment/settings', response_model=EnvironmentAlertSettings, summary='High-humidity alert settings')
async def environment_settings(request: Request) -> dict:
    return await _svc(request).environment.refresh_settings(force=True)


@api.put('/environment/settings', response_model=EnvironmentAlertSettings,
         summary='Change high-humidity alert settings (administrator session)')
async def put_environment_settings(body: EnvironmentAlertSettings, request: Request) -> dict:
    actor = _person(request)
    native = _native(request)
    svc = _svc(request)
    value = envmod.clean_alerts(body.model_dump())
    async with native.engine.begin() as c:
        await c.execute(text('DELETE FROM pp_setting WHERE key = :k'), {'k': envmod.ALERT_SETTING})
        await c.execute(text('INSERT INTO pp_setting (key, value, updated_at, updated_by) VALUES (:k, :v, :t, :a)'),
                        {'k': envmod.ALERT_SETTING, 'v': json.dumps(value), 't': time.time(), 'a': actor})
        await c.execute(text('INSERT INTO pp_audit (at, actor, action, target, detail) VALUES (:t, :a, :x, :g, :d)'),
                        {'t': time.time(), 'a': actor, 'x': 'environment.settings', 'g': envmod.ALERT_SETTING,
                         'd': json.dumps(value)})
    return await svc.environment.refresh_settings(force=True)


# -- Storage guidance and desiccant maintenance --------------------------------------------------
class GuidanceTable(BaseModel):
    guidance: dict[str, float] = Field(description='Material -> highest recommended relative humidity (%)')
    defaults: dict[str, float] = Field(default_factory=dict)
    note: str = ''


class MaintenanceIn(BaseModel):
    printer_id: str = Field(max_length=32)
    unit: str = Field(max_length=60, description='Unit key, e.g. creality-cfs:0')
    action: str = Field('replaced', pattern='^(replaced|regenerated|checked)$')
    note: str | None = Field(None, max_length=300)
    at: float | None = Field(None, description='When it was done (Unix seconds); defaults to now; not in the future')


class HumidityWindow(BaseModel):
    humidity_pct: float | None
    samples: int
    complete: bool | None = None


class MaintenanceEntry(BaseModel):
    id: int
    printer_id: str | None
    unit: str | None
    name: str | None
    action: str | None
    note: str | None
    actor: str | None
    at: float
    window_hours: float
    before: HumidityWindow = Field(description='Average measured RH in the window before the entry')
    after: HumidityWindow = Field(description='Average measured RH in the window after; complete=false while it runs')
    change_pct: float | None


@api.get('/environment/recommendations', summary='Storage guidance for the loaded materials, per unit')
async def environment_recommendations(request: Request, printer_id: str | None = None) -> dict:
    """Recommended storage conditions (guidance) next to the measured conditions, kept apart. Relative humidity
    does not tell how much moisture a spool has absorbed."""
    svc = _svc(request)
    await svc.environment.load()
    await svc.environment.refresh_settings()
    units = []
    for p in await svc.printers():
        if printer_id and p['id'] != printer_id:
            continue
        for r in svc.environment_readings(p['id']):
            units.append({'printer_id': r['printer_id'], 'unit': r['unit'], 'name': r['name'], 'recommended': r['recommended'],
                          'measured': {'humidity_pct': r['humidity_pct'], 'temperature_c': r['temperature_c'],
                                       'status': r['status'], 'last_updated': r['last_updated']},
                          'threshold': r['threshold'], 'threshold_source': r['threshold_source']})
    return {'units': units, 'guidance': svc.environment.guidance, 'note': envmod.GUIDANCE_NOTE}


@api.get('/environment/guidance', response_model=GuidanceTable, summary='Material storage guidance table')
async def environment_guidance(request: Request) -> dict:
    svc = _svc(request)
    await svc.environment.refresh_settings(force=True)
    return {'guidance': svc.environment.guidance, 'defaults': envmod.DEFAULT_GUIDANCE, 'note': envmod.GUIDANCE_NOTE}


@api.put('/environment/guidance', response_model=GuidanceTable, summary='Edit the storage guidance table (administrator session)')
async def put_environment_guidance(body: GuidanceTable, request: Request) -> dict:
    actor = _person(request)
    native = _native(request)
    svc = _svc(request)
    value = envmod.clean_guidance(body.guidance)
    async with native.engine.begin() as c:
        await c.execute(text('DELETE FROM pp_setting WHERE key = :k'), {'k': envmod.GUIDANCE_SETTING})
        await c.execute(text('INSERT INTO pp_setting (key, value, updated_at, updated_by) VALUES (:k, :v, :t, :a)'),
                        {'k': envmod.GUIDANCE_SETTING, 'v': json.dumps(value), 't': time.time(), 'a': actor})
        await c.execute(text('INSERT INTO pp_audit (at, actor, action, target, detail) VALUES (:t, :a, :x, :g, :d)'),
                        {'t': time.time(), 'a': actor, 'x': 'environment.guidance', 'g': envmod.GUIDANCE_SETTING, 'd': json.dumps(value)})
    await svc.environment.refresh_settings(force=True)
    return {'guidance': svc.environment.guidance, 'defaults': envmod.DEFAULT_GUIDANCE, 'note': envmod.GUIDANCE_NOTE}


@api.get('/environment/maintenance', response_model=list[MaintenanceEntry], summary='Desiccant maintenance history')
async def environment_maintenance(request: Request, printer_id: str | None = None, unit: str | None = None,
                                  limit: int = 100, window_hours: float = 24) -> list[dict]:
    """Logged desiccant replacements, regenerations and checks, newest first, each with the average measured
    humidity in the window before and after it."""
    if not 1 <= window_hours <= 168:
        raise HTTPException(400, 'window_hours must be between 1 and 168')
    return await envmod.maintenance_log(_native(request).engine, printer_id, unit, max(1, min(limit, 500)), window_hours)


@api.post('/environment/maintenance', response_model=MaintenanceEntry, status_code=201,
          summary='Log a desiccant replacement, regeneration or check (administrator session)')
async def post_environment_maintenance(body: MaintenanceIn, request: Request) -> dict:
    """Records what a person did. Nothing is sent to the printer and inventory is not changed."""
    actor = _person(request)
    native = _native(request)
    svc = _svc(request)
    printers = {p['id']: p for p in await svc.printers()}
    if body.printer_id not in printers:
        raise HTTPException(404, 'Unknown printer')
    known = {r['unit']: r for r in svc.environment_readings(body.printer_id)}
    if body.unit not in known:
        raise HTTPException(404, 'Unknown filament unit for this printer')
    now = time.time()
    at = now if body.at is None else float(body.at)
    if at > now + 60 or at < now - 365 * 86400:
        raise HTTPException(400, 'The date must be within the last year and not in the future')
    note = (body.note or '').strip() or None
    eid = await envmod.add_maintenance(native.engine, body.printer_id, body.unit, known[body.unit].get('name'),
                                       body.action, note, actor, at)
    async with native.engine.begin() as c:
        await c.execute(text('INSERT INTO pp_audit (at, actor, action, target, detail) VALUES (:t, :a, :x, :g, :d)'),
                        {'t': now, 'a': actor, 'x': 'environment.maintenance.add', 'g': f'{body.printer_id}/{body.unit}',
                         'd': json.dumps({'id': eid, 'action': body.action})})
    await svc.environment.refresh_maintenance()
    entries = await envmod.maintenance_log(native.engine, body.printer_id, body.unit, 500)
    return next(e for e in entries if e['id'] == eid)


@api.delete('/environment/maintenance/{entry_id}', status_code=204,
            summary='Delete a desiccant log entry (administrator session)')
async def delete_environment_maintenance(entry_id: int, request: Request) -> Response:
    actor = _person(request)
    native = _native(request)
    row = await envmod.delete_maintenance(native.engine, entry_id)
    if row is None:
        raise HTTPException(404, 'No such maintenance entry')
    async with native.engine.begin() as c:
        await c.execute(text('INSERT INTO pp_audit (at, actor, action, target, detail) VALUES (:t, :a, :x, :g, :d)'),
                        {'t': time.time(), 'a': actor, 'x': 'environment.maintenance.delete', 'g': str(entry_id),
                         'd': json.dumps({'printer_id': row['printer_id'], 'at': row['at']})})
    svc = getattr(request.app.state, 'printers', None)
    if svc is not None:
        await svc.environment.refresh_maintenance()
    return Response(status_code=204)
