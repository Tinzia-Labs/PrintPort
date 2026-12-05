"""Filament-unit environment: enclosure temperature and humidity per feeder unit (read-only).

This is the *filament system's* own sensor (Creality CFS, Bambu AMS / AMS 2 Pro / AMS HT, Anycubic ACE Pro dryer),
never the printer's chamber sensor; the two are reported separately everywhere.

Adapters put ``environment = {temperature_c, humidity_pct, humidity_index}`` on each feeder unit
(see ``feeders.environment``). This module adds what the readings mean:

* ``CAPABILITIES``: what each kind of unit can report, and whether that was verified on real hardware;
* ``status``: ok | stale | unavailable | disconnected | unsupported | not_reported, with the time of the last
  real reading;
* ``EnvironmentTracker``: last real reading per unit, history samples (pp_environment_sample) and
  high-humidity alerts (pp_event ``environment.humidity_high`` / ``environment.humidity_normal``).

Nothing here sends anything to a printer.
"""
from __future__ import annotations

import json
import logging
import time

from sqlalchemy import text

log = logging.getLogger('printport.environment')

# kind -> capability. humidity: 'percent' (% RH) | 'index' (vendor scale) | None.
CAPABILITIES = {
    'creality-cfs': {'temperature': True, 'humidity': 'percent', 'verified': True,
                     'source': 'Moonraker box.T<n>: temperature (°C), dry_and_humidity (% RH)',
                     'note': 'Verified on a Creality K2 Combo with CFS firmware 1.5.3.'},
    'bambu-ams': {'temperature': True, 'humidity': 'percent', 'verified': False,
                  'source': 'MQTT print.ams.ams[]: temp (°C), humidity_raw (% RH, newer firmware), humidity (index 1-5)',
                  'note': 'From published protocol notes; not yet verified on hardware.'},
    'bambu-ams-2-pro': {'temperature': True, 'humidity': 'percent', 'verified': False,
                        'source': 'MQTT print.ams.ams[]: temp, humidity_raw, humidity', 'note': 'Not yet verified on hardware.'},
    'bambu-ams-ht': {'temperature': True, 'humidity': 'percent', 'verified': False,
                     'source': 'MQTT print.ams.ams[] (id ≥ 128): temp, humidity_raw, humidity', 'note': 'Not yet verified on hardware.'},
    'bambu-ams-lite': {'temperature': False, 'humidity': None, 'verified': False, 'source': None,
                       'note': 'The AMS Lite has no enclosure sensor.'},
    'anycubic-ace': {'temperature': True, 'humidity': None, 'verified': False,
                     'source': 'Klipper ace object (ValgACE/BunnyACE): dryer temperature', 'note': 'Dryer temperature only; not yet verified on hardware.'},
}
NONE = {'temperature': False, 'humidity': None, 'verified': False, 'source': None,
        'note': 'This filament system does not report an enclosure environment.'}

HISTORY_EVERY_S = 300          # one sample per unit every 5 minutes …
HISTORY_CHANGE = (1.0, 2.0)    # … or sooner (at most once a minute) after a 1 °C / 2 % RH change
RETENTION_DAYS = 90
DEFAULT_ALERTS = {'enabled': True, 'humidity_pct': 50.0, 'minutes': 30, 'clear_margin': 3.0, 'threshold_mode': 'fixed',
                  'desiccant_days': 30, 'reminder_lead_days': 3, 'reminders': True, 'units': {}}
ALERT_SETTING = 'environment_alerts'
GUIDANCE_SETTING = 'environment_guidance'
DESICCANT_EVENT = 'maintenance.desiccant'
DESICCANT_ACTIONS = ('replaced', 'regenerated', 'checked')

# General storage guidance: the highest relative humidity (%) commonly recommended for keeping each material in a
# filament enclosure. It is guidance only, editable by the owner, and says nothing about how much moisture a spool
# has actually absorbed: that depends on time, temperature and the spool's history, not on RH alone.
DEFAULT_GUIDANCE = {
    'PLA': 50, 'PETG': 40, 'ABS': 40, 'ASA': 40, 'HIPS': 40, 'TPU': 30, 'TPE': 30,
    'PA': 20, 'PC': 20, 'PVA': 20, 'BVOH': 20, 'PEEK': 20, 'PEI': 20, 'PPS': 20,
}
GUIDANCE_NOTE = ('General storage guidance, not a measurement. Relative humidity in the enclosure does not tell how '
                 'much moisture a spool has absorbed; drying needs depend on exposure time, temperature and the '
                 'manufacturer\'s instructions.')


def capability(kind: str | None) -> dict:
    return CAPABILITIES.get(kind or '', NONE)


def unit_key(feeder: dict) -> str:
    return f"{feeder.get('kind')}:{int(feeder.get('unit_index') or 0)}"


def has_values(env: dict | None) -> bool:
    env = env or {}
    return any(env.get(k) is not None for k in ('temperature_c', 'humidity_pct', 'humidity_index'))


def clean_alerts(value) -> dict:
    """Validated alert settings (unknown keys dropped, numbers bounded)."""
    v = value if isinstance(value, dict) else {}
    out = dict(DEFAULT_ALERTS)
    out['enabled'] = bool(v.get('enabled', out['enabled']))

    def num(x, lo, hi, default):
        try:
            x = float(x)
        except (TypeError, ValueError):
            return default
        return min(hi, max(lo, x))
    out['humidity_pct'] = num(v.get('humidity_pct'), 5, 95, out['humidity_pct'])
    out['minutes'] = int(num(v.get('minutes'), 0, 1440, out['minutes']))
    out['clear_margin'] = num(v.get('clear_margin'), 0, 20, out['clear_margin'])
    out['threshold_mode'] = 'material' if v.get('threshold_mode') == 'material' else 'fixed'
    out['desiccant_days'] = int(num(v.get('desiccant_days'), 1, 365, out['desiccant_days']))
    out['reminder_lead_days'] = int(num(v.get('reminder_lead_days'), 0, 60, out['reminder_lead_days']))
    out['reminders'] = bool(v.get('reminders', out['reminders']))
    units = {}
    for k, u in (v.get('units') or {}).items() if isinstance(v.get('units'), dict) else ():
        if isinstance(k, str) and len(k) <= 60 and isinstance(u, dict):
            units[k] = {'enabled': bool(u.get('enabled', True))}
            if u.get('humidity_pct') is not None:
                units[k]['humidity_pct'] = num(u.get('humidity_pct'), 5, 95, out['humidity_pct'])
            if u.get('desiccant_days') is not None:
                units[k]['desiccant_days'] = int(num(u.get('desiccant_days'), 1, 365, out['desiccant_days']))
            if u.get('reminders') is not None:
                units[k]['reminders'] = bool(u.get('reminders'))
    out['units'] = units
    return out


def clean_guidance(value) -> dict:
    """Material -> highest recommended RH (%). Unknown or invalid entries dropped; defaults when empty."""
    out = {}
    for k, v in (value or {}).items() if isinstance(value, dict) else ():
        key = str(k).strip().upper()[:20]
        try:
            v = float(v)
        except (TypeError, ValueError):
            continue
        if key and key.replace('-', '').replace('+', '').isalnum() and 5 <= v <= 95:
            out[key] = round(v, 1)
    return out or dict(DEFAULT_GUIDANCE)


def material_family(material: str | None, guidance: dict) -> str | None:
    """The guidance entry for a printer-reported material: exact, then the longest known prefix
    (PLA+ / PLA-CF -> PLA, PETG-CF -> PETG, PA12-CF -> PA)."""
    m = str(material or '').strip().upper()
    if not m:
        return None
    if m in guidance:
        return m
    hits = [k for k in guidance if m.startswith(k)]
    return max(hits, key=len) if hits else None


def unit_materials(feeder: dict) -> list[str]:
    """Materials the printer reports as loaded in this unit (not inventory, not guesses)."""
    out = []
    for slot in feeder.get('slots') or []:
        if isinstance(slot, dict) and slot.get('state') == 'loaded' and slot.get('material'):
            m = str(slot['material']).strip().upper()
            if m and m not in out:
                out.append(m)
    return out


def recommendation(materials: list[str], guidance: dict) -> dict:
    """Strictest guidance among the loaded materials."""
    rows = []
    for m in materials:
        fam = material_family(m, guidance)
        rows.append({'material': m, 'guidance_for': fam, 'max_humidity_pct': guidance.get(fam) if fam else None})
    known = [r['max_humidity_pct'] for r in rows if r['max_humidity_pct'] is not None]
    limit = min(known) if known else None
    return {'max_humidity_pct': limit, 'limiting': [r['material'] for r in rows if limit is not None and r['max_humidity_pct'] == limit],
            'materials': rows, 'basis': 'guidance', 'note': GUIDANCE_NOTE}


def threshold_for(settings: dict, key: str, material_limit: float | None = None) -> float | None:
    """The humidity threshold for one unit, or None when alerts are off for it. A per-unit value wins; in
    'material' mode the strictest guidance for the loaded materials is used when known, else the global value."""
    if not settings.get('enabled'):
        return None
    unit = (settings.get('units') or {}).get(key) or {}
    if unit.get('enabled') is False:
        return None
    if unit.get('humidity_pct') is not None:
        return float(unit['humidity_pct'])
    if settings.get('threshold_mode') == 'material' and material_limit is not None:
        return float(material_limit)
    return float(settings['humidity_pct'])


def threshold_source(settings: dict, key: str, material_limit: float | None) -> str | None:
    unit = (settings.get('units') or {}).get(key) or {}
    if not settings.get('enabled') or unit.get('enabled') is False:
        return None
    if unit.get('humidity_pct') is not None:
        return 'unit'
    if settings.get('threshold_mode') == 'material' and material_limit is not None:
        return 'material'
    return 'global'


def desiccant_status(settings: dict, key: str, last: dict | None, now: float) -> dict:
    """Replacement due date from the last logged replacement or regeneration ('checked' does not reset it)."""
    unit = (settings.get('units') or {}).get(key) or {}
    days = int(unit.get('desiccant_days') or settings.get('desiccant_days') or DEFAULT_ALERTS['desiccant_days'])
    reminders = bool(unit.get('reminders', settings.get('reminders', True)))
    lead = int(settings.get('reminder_lead_days') or 0)
    if not last:
        return {'state': 'no_record', 'interval_days': days, 'reminders': reminders, 'last_at': None, 'last_action': None,
                'due_at': None, 'days_left': None}
    due = last['at'] + days * 86400
    left = (due - now) / 86400
    state = 'overdue' if left < 0 else 'due_soon' if left <= lead else 'ok'
    return {'state': state, 'interval_days': days,
            'reminders': reminders, 'last_at': last['at'], 'last_action': last.get('action'), 'due_at': due,
            'days_left': round(left, 1), 'reminder': reminders and state in ('overdue', 'due_soon')}


class EnvironmentTracker:
    """Per-unit last reading, history and alert state for the printer service."""

    def __init__(self, engine, stale_after: float):
        self.engine = engine
        self.stale_after = stale_after
        self.last: dict[tuple[str, str], dict] = {}           # (printer, unit) -> last real reading
        self.written: dict[tuple[str, str], dict] = {}        # last history sample written
        self.alerts: dict[tuple[str, str], dict] = {}         # active / pending alert state
        self.settings = dict(DEFAULT_ALERTS)
        self.guidance = dict(DEFAULT_GUIDANCE)
        self.desiccant: dict[tuple[str, str], dict] = {}      # last replacement / regeneration per unit
        self.materials: dict[tuple[str, str], list[str]] = {}
        self.settings_at = 0.0
        self.loaded = False
        self.purged_at = 0.0

    # -- state restored after a restart ---------------------------------------------------
    async def load(self) -> None:
        if self.loaded:
            return
        self.loaded = True
        try:
            async with self.engine.connect() as c:
                rows = (await c.execute(text(
                    'SELECT s.printer_id, s.unit_key, s.unit_name, s.at, s.temperature_c, s.humidity_pct, s.humidity_index '
                    'FROM pp_environment_sample s JOIN (SELECT printer_id, unit_key, MAX(at) AS at FROM pp_environment_sample '
                    'GROUP BY printer_id, unit_key) m ON m.printer_id = s.printer_id AND m.unit_key = s.unit_key AND m.at = s.at'))).mappings().all()
                for r in rows:
                    reading = {'at': r['at'], 'temperature_c': r['temperature_c'], 'humidity_pct': r['humidity_pct'],
                               'humidity_index': r['humidity_index'], 'name': r['unit_name']}
                    self.last[(r['printer_id'], r['unit_key'])] = reading
                    self.written[(r['printer_id'], r['unit_key'])] = reading
                events = (await c.execute(text(
                    "SELECT printer_id, kind, data, at FROM pp_event WHERE kind IN "
                    "('environment.humidity_high', 'environment.humidity_normal') ORDER BY at"))).mappings().all()
            for e in events:
                data = e['data'] if isinstance(e['data'], dict) else json.loads(e['data'] or '{}')
                key = (e['printer_id'], data.get('unit'))
                if e['kind'] == 'environment.humidity_high':
                    self.alerts[key] = {'active': True, 'since': data.get('since', e['at']), 'raised_at': e['at'],
                                        'humidity_pct': data.get('humidity_pct'), 'threshold': data.get('threshold'),
                                        'name': data.get('name')}
                else:
                    self.alerts.pop(key, None)
            await self.refresh_settings(force=True)
            await self.refresh_maintenance()
        except Exception as exc:  # noqa: BLE001 - history is optional; live readings still work
            log.warning('environment state not restored: %s', type(exc).__name__)

    async def refresh_settings(self, force: bool = False) -> dict:
        if force or time.time() - self.settings_at > 60:
            try:
                async with self.engine.connect() as c:
                    row = (await c.execute(text('SELECT value FROM pp_setting WHERE key = :k'), {'k': ALERT_SETTING})).first()
                    grow = (await c.execute(text('SELECT value FROM pp_setting WHERE key = :k'), {'k': GUIDANCE_SETTING})).first()
                value = row[0] if row else None
                self.settings = clean_alerts(json.loads(value) if isinstance(value, str) else value)
                gval = grow[0] if grow else None
                self.guidance = clean_guidance(json.loads(gval) if isinstance(gval, str) else gval)
            except Exception:  # noqa: BLE001
                pass
            self.settings_at = time.time()
        return self.settings

    async def refresh_maintenance(self) -> None:
        """Last desiccant replacement or regeneration per unit (logged checks do not reset the interval)."""
        last: dict[tuple[str, str], dict] = {}
        async with self.engine.connect() as c:
            rows = (await c.execute(text('SELECT printer_id, data, at FROM pp_event WHERE kind = :k ORDER BY at'),
                                    {'k': DESICCANT_EVENT})).mappings().all()
        for r in rows:
            data = r['data'] if isinstance(r['data'], dict) else json.loads(r['data'] or '{}')
            if data.get('action') in ('replaced', 'regenerated'):
                last[(r['printer_id'], data.get('unit'))] = {'at': r['at'], 'action': data.get('action')}
        self.desiccant = last

    def material_limit(self, printer_id: str, key: str) -> float | None:
        return recommendation(self.materials.get((printer_id, key), []), self.guidance)['max_humidity_pct']

    # -- per poll --------------------------------------------------------------------------
    async def observe(self, c, printer_id: str, feeders: list[dict], now: float) -> None:
        settings = await self.refresh_settings()
        for f in feeders or []:
            if not isinstance(f, dict) or not f.get('connected', True) or f.get('reported') is False:
                continue
            env = f.get('environment') or {}
            if not has_values(env):
                continue
            key = unit_key(f)
            self.materials[(printer_id, key)] = unit_materials(f)
            reading = {'at': now, 'temperature_c': env.get('temperature_c'), 'humidity_pct': env.get('humidity_pct'),
                       'humidity_index': env.get('humidity_index'), 'name': f.get('name')}
            self.last[(printer_id, key)] = reading
            await self._history(c, printer_id, key, reading)
            await self._alert(c, printer_id, key, reading, settings)
        if now - self.purged_at > 3600:
            self.purged_at = now
            await c.execute(text('DELETE FROM pp_environment_sample WHERE at < :t'), {'t': now - RETENTION_DAYS * 86400})

    async def _history(self, c, printer_id: str, key: str, r: dict) -> None:
        prev = self.written.get((printer_id, key))
        if prev:
            age = r['at'] - prev['at']

            def moved(k, step):
                return r.get(k) is not None and (prev.get(k) is None or abs(r[k] - prev[k]) >= step)
            changed = moved('temperature_c', HISTORY_CHANGE[0]) or moved('humidity_pct', HISTORY_CHANGE[1])
            if age < HISTORY_EVERY_S and not (changed and age >= 60):
                return
        await c.execute(text('INSERT INTO pp_environment_sample (printer_id, unit_key, unit_name, at, temperature_c, '
                             'humidity_pct, humidity_index) VALUES (:p, :u, :n, :t, :tc, :rh, :hi)'),
                        {'p': printer_id, 'u': key, 'n': (r.get('name') or key)[:60], 't': r['at'],
                         'tc': r.get('temperature_c'), 'rh': r.get('humidity_pct'), 'hi': r.get('humidity_index')})
        self.written[(printer_id, key)] = r

    async def _alert(self, c, printer_id: str, key: str, r: dict, settings: dict) -> None:
        rh = r.get('humidity_pct')
        state = self.alerts.get((printer_id, key))
        limit = threshold_for(settings, key, self.material_limit(printer_id, key))
        if rh is None:
            return                                  # missing data never raises or clears an alert
        if state and state.get('active'):
            if limit is None or rh <= limit - settings['clear_margin']:
                self.alerts.pop((printer_id, key), None)
                await self._event(c, printer_id, 'environment.humidity_normal', key, r, limit, state.get('since'))
            else:
                state['humidity_pct'] = rh
            return
        if limit is None or rh < limit:
            self.alerts.pop((printer_id, key), None)
            return
        if not state:
            state = self.alerts[(printer_id, key)] = {'active': False, 'since': r['at'], 'name': r.get('name')}
        state['humidity_pct'], state['threshold'] = rh, limit
        if r['at'] - state['since'] >= settings['minutes'] * 60:
            state.update(active=True, raised_at=r['at'])
            await self._event(c, printer_id, 'environment.humidity_high', key, r, limit, state['since'])

    async def _event(self, c, printer_id, kind, key, r, limit, since) -> None:
        await c.execute(text('INSERT INTO pp_event (printer_id, kind, data, at) VALUES (:p, :k, :d, :t)'),
                        {'p': printer_id, 'k': kind, 't': r['at'],
                         'd': json.dumps({'unit': key, 'name': r.get('name'), 'humidity_pct': r.get('humidity_pct'),
                                          'temperature_c': r.get('temperature_c'), 'threshold': limit, 'since': since})})

    # -- views -----------------------------------------------------------------------------
    def readings(self, printer_id: str, feeders: list[dict] | None, observed_at: float | None, fresh: bool,
                 now: float | None = None) -> list[dict]:
        """One entry per filament unit with status and last update. Units without a sensor are listed as
        unsupported so clients can tell 'cannot report' from 'not reporting'."""
        now = now or time.time()
        out = []
        for f in feeders or []:
            if not isinstance(f, dict) or f.get('kind') in ('external', 'external-holder'):
                continue                            # open spool holders have no enclosure
            key = unit_key(f)
            if f.get('slots') is not None:
                self.materials[(printer_id, key)] = unit_materials(f)
            cap = capability(f.get('kind'))
            env = f.get('environment') or {}
            last = self.last.get((printer_id, key))
            if not cap['temperature'] and not cap['humidity']:
                status = 'unsupported'
            elif f.get('reported') is False:
                status = 'not_reported'             # declared on the printer page; the printer does not report it
            elif not fresh:
                status = 'stale'
            elif not f.get('connected', True):
                status = 'disconnected'
            elif has_values(env):
                status = 'ok'
            else:
                status = 'unavailable'
            current = env if status == 'ok' else (last or {})
            out.append(self._entry(printer_id, f, current, status, (last or {}).get('at') if current else None, now))
        return out

    def _entry(self, printer_id, f, values, status, at, now) -> dict:
        key = unit_key(f)
        cap = capability(f.get('kind'))
        alert = self.alerts.get((printer_id, key)) or {}
        values = values or {}
        return {'printer_id': printer_id, 'unit': key, 'name': f.get('name'), 'kind': f.get('kind'),
                'unit_index': f.get('unit_index'), 'status': status,
                'temperature_c': values.get('temperature_c') if cap['temperature'] else None,
                'humidity_pct': values.get('humidity_pct') if cap['humidity'] else None,
                'humidity_index': values.get('humidity_index') if cap['humidity'] else None,
                'last_updated': at, 'age_seconds': int(now - at) if at else None,
                'capability': cap,
                'alert': {'active': True, 'since': alert.get('since'), 'raised_at': alert.get('raised_at'),
                          'threshold': alert.get('threshold')} if alert.get('active') else None,
                'threshold': threshold_for(self.settings, key, self.material_limit(printer_id, key)),
                'threshold_source': threshold_source(self.settings, key, self.material_limit(printer_id, key)),
                'recommended': recommendation(self.materials.get((printer_id, key), []), self.guidance),
                'desiccant': desiccant_status(self.settings, key, self.desiccant.get((printer_id, key)), now)}

    def reminders(self, now: float | None = None) -> list[dict]:
        """Desiccant replacements that are due soon or overdue, for units with a logged replacement."""
        now = now or time.time()
        out = []
        for (p, u), last in self.desiccant.items():
            st = desiccant_status(self.settings, u, last, now)
            if st.get('reminder'):
                name = next((r.get('name') for (pp, uu), r in self.last.items() if pp == p and uu == u), None)
                out.append({'printer_id': p, 'unit': u, 'name': name, **st})
        return out

    def active_alerts(self) -> list[dict]:
        return [{'printer_id': p, 'unit': u, 'name': a.get('name'), 'humidity_pct': a.get('humidity_pct'),
                 'threshold': a.get('threshold'), 'since': a.get('since'), 'raised_at': a.get('raised_at')}
                for (p, u), a in self.alerts.items() if a.get('active')]


async def history(engine, printer_id: str | None, unit: str | None, hours: float, points: int = 288) -> list[dict]:
    """Samples per unit for the last ``hours``, averaged into at most ``points`` buckets per unit."""
    since = time.time() - hours * 3600
    bucket = max(60.0, hours * 3600 / max(10, points))
    where, params = ['at >= :since'], {'since': since, 'b': bucket}
    if printer_id:
        where.append('printer_id = :p')
        params['p'] = printer_id
    if unit:
        where.append('unit_key = :u')
        params['u'] = unit
    sql = ('SELECT printer_id, unit_key, MAX(unit_name) AS name, FLOOR(at / :b) AS slot, AVG(at) AS at, '
           'AVG(temperature_c) AS t, AVG(humidity_pct) AS rh, MIN(humidity_pct) AS rh_min, MAX(humidity_pct) AS rh_max, '
           'COUNT(*) AS n FROM pp_environment_sample WHERE ' + ' AND '.join(where) +
           ' GROUP BY printer_id, unit_key, FLOOR(at / :b) ORDER BY printer_id, unit_key, slot')
    async with engine.connect() as c:
        rows = (await c.execute(text(sql), params)).mappings().all()
    series: dict[tuple, dict] = {}
    for r in rows:
        s = series.setdefault((r['printer_id'], r['unit_key']), {'printer_id': r['printer_id'], 'unit': r['unit_key'],
                                                                  'name': r['name'], 'points': []})
        s['points'].append({'at': round(float(r['at']), 1),
                            'temperature_c': None if r['t'] is None else round(float(r['t']), 1),
                            'humidity_pct': None if r['rh'] is None else round(float(r['rh']), 1),
                            'humidity_min': None if r['rh_min'] is None else round(float(r['rh_min']), 1),
                            'humidity_max': None if r['rh_max'] is None else round(float(r['rh_max']), 1),
                            'samples': int(r['n'])})
    return [{**s, 'bucket_seconds': int(bucket), 'hours': hours} for s in series.values()]


async def add_maintenance(engine, printer_id: str, unit: str, name: str | None, action: str, note: str | None,
                          actor: str, at: float, audit: dict | None = None) -> int:
    """Add a desiccant entry; `audit` (actor, action, target, detail) is written in the same transaction."""
    async with engine.begin() as c:
        res = await c.execute(text('INSERT INTO pp_event (printer_id, kind, data, actor, at) VALUES (:p, :k, :d, :a, :t)'),
                              {'p': printer_id, 'k': DESICCANT_EVENT, 'a': actor[:120], 't': at,
                               'd': json.dumps({'unit': unit, 'name': name, 'action': action, 'note': note})})
        row = (await c.execute(text('SELECT MAX(id) FROM pp_event WHERE kind = :k AND printer_id = :p AND at = :t'),
                               {'k': DESICCANT_EVENT, 'p': printer_id, 't': at})).first()
        eid = int(row[0]) if row and row[0] is not None else int(res.lastrowid or 0)
        await _audit(c, audit, id=eid)
    return eid


async def delete_maintenance(engine, event_id: int, audit: dict | None = None) -> dict | None:
    async with engine.begin() as c:
        row = (await c.execute(text('SELECT id, printer_id, data, at FROM pp_event WHERE id = :i AND kind = :k'),
                               {'i': event_id, 'k': DESICCANT_EVENT})).mappings().first()
        if not row:
            return None
        await c.execute(text('DELETE FROM pp_event WHERE id = :i AND kind = :k'), {'i': event_id, 'k': DESICCANT_EVENT})
        await _audit(c, audit, printer_id=row['printer_id'], at=row['at'])
    return dict(row)

async def _audit(c, audit: dict | None, **detail) -> None:
    if audit:
        await c.execute(text('INSERT INTO pp_audit (at, actor, action, target, detail) VALUES (:t, :a, :x, :g, :d)'),
                        {'t': time.time(), 'a': audit['actor'], 'x': audit['action'], 'g': audit['target'],
                         'd': json.dumps({**audit.get('detail', {}), **detail})})



async def _avg_humidity(c, printer_id, unit, start, end) -> dict:
    r = (await c.execute(text('SELECT AVG(humidity_pct) AS rh, COUNT(humidity_pct) AS n FROM pp_environment_sample '
                              'WHERE printer_id = :p AND unit_key = :u AND at >= :a AND at < :b'),
                         {'p': printer_id, 'u': unit, 'a': start, 'b': end})).mappings().first()
    n = int(r['n'] or 0) if r else 0
    return {'humidity_pct': round(float(r['rh']), 1) if n else None, 'samples': n}


async def maintenance_log(engine, printer_id: str | None, unit: str | None, limit: int = 100,
                          window_hours: float = 24, now: float | None = None, entry_id: int | None = None) -> list[dict]:
    """Desiccant log, newest first, with average humidity in the window before and after each entry. 'After'
    is reported as incomplete until the window has passed."""
    now = now or time.time()
    where, params = ['kind = :k'], {'k': DESICCANT_EVENT, 'l': limit}
    if printer_id:
        where.append('printer_id = :p')
        params['p'] = printer_id
    if entry_id is not None:                      # one entry, independent of how many newer entries exist
        where.append('id = :i')
        params['i'] = entry_id
    async with engine.connect() as c:
        rows = (await c.execute(text('SELECT id, printer_id, data, actor, at FROM pp_event WHERE ' + ' AND '.join(where) +
                                     ' ORDER BY at DESC LIMIT :l'), params)).mappings().all()
        out = []
        w = window_hours * 3600
        for r in rows:
            data = r['data'] if isinstance(r['data'], dict) else json.loads(r['data'] or '{}')
            if unit and data.get('unit') != unit:
                continue
            before = await _avg_humidity(c, r['printer_id'], data.get('unit'), r['at'] - w, r['at'])
            after = await _avg_humidity(c, r['printer_id'], data.get('unit'), r['at'], r['at'] + w)
            after['complete'] = now >= r['at'] + w
            change = (round(after['humidity_pct'] - before['humidity_pct'], 1)
                      if before['humidity_pct'] is not None and after['humidity_pct'] is not None else None)
            out.append({'id': int(r['id']), 'printer_id': r['printer_id'], 'unit': data.get('unit'), 'name': data.get('name'),
                        'action': data.get('action'), 'note': data.get('note'), 'actor': r['actor'], 'at': r['at'],
                        'window_hours': window_hours, 'before': before, 'after': after, 'change_pct': change})
    return out
