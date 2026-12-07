"""Printer and filament-feeder adapter framework (read-only).

An adapter turns a printer's own interfaces into one normalized observation:

    {printer: {state, print_status, job, progress, firmware, model, hostname},
     temperatures: {nozzle, bed, chamber},
     feeders: [{kind, name, unit_index, slots: [{label, state, material, color, remaining_mm, tag_reported}]}],
     jobs: [{external_id, filename, status, started_at, finished_at, duration_s, filament_used_mm}]}

Capabilities are declared per adapter and refined by detection. The adapters observe; the one printer command is
the Moonraker chamber light (``set_light``: ``SET_PIN`` through ``/printer/gcode/script``, only for a light pin the
printer reports). ``rfid_write`` and automatic deductions are False here and are enabled only through their own
acceptance gates.

Implemented: Creality K2 + CFS (up to four units; reusing the earlier CFS monitor's validated
Moonraker client, Creality status listener, CFS slot normalisation and telemetry),
generic Moonraker/Klipper with Happy Hare, AFC (BoxTurtle) and ACE Pro feeders,
Bambu Lab LAN MQTT with AMS units, PrusaLink, and manual printers. Any printer can
also carry declared feeders (external spool holders, MMU3) assigned by hand.
Each capability carries a support level (see LEVELS) so the UI never overstates it.
"""
from __future__ import annotations

import asyncio
import math
from datetime import datetime, timezone
from dataclasses import dataclass, field
from typing import Any

import httpx

from services.printport_printers import feeders

from services.printport_cfs.moonraker import MoonrakerClient
from services.printport_cfs.creality import CrealityStatusClient
from services.printport_cfs.telemetry import temperatures as cfs_temperatures

READ_ONLY = {'printer_writes': False, 'rfid_write': False, 'auto_deductions': False}
# Support levels, strongest first. "validated" means observed on real hardware by the owner;
# "fixture" means exercised by automated tests against recorded or documented payloads;
# "implemented" means code exists without either; "unsupported" means not available.
LEVELS = ('validated', 'fixture', 'implemented', 'unsupported')
CAPABILITIES = {
    'telemetry': 'Status and temperatures', 'history': 'Print history', 'camera': 'Camera',
    'feeder_slots': 'Filament slots (material, colour)', 'remaining': 'Remaining filament reported',
    'rfid_read': 'Spool tag presence', 'sensors': 'Sensors list',
    'unit_environment': 'Filament-unit temperature and humidity',
    'chamber_light': 'Chamber light on/off (owner-authorised; the only printer command)',
    'printer_writes': 'Other printer writes', 'rfid_write': 'RFID programming', 'auto_deductions': 'Automatic deductions',
}
_GATED = {'printer_writes': 'unsupported', 'rfid_write': 'unsupported', 'auto_deductions': 'unsupported'}


@dataclass(frozen=True)
class AdapterInfo:
    kind: str
    label: str
    status: str                              # implemented | planned
    transports: tuple[str, ...]
    feeders: tuple[str, ...]
    support: dict = field(default_factory=dict)
    manufacturers: tuple[str, ...] = ()
    credentials: tuple[str, ...] = ()        # names of per-printer secrets the adapter needs
    note: str = ''

    @property
    def capabilities(self) -> dict:
        return {k: self.support.get(k, 'unsupported') != 'unsupported' for k in CAPABILITIES}


def _support(**levels) -> dict:
    return {**{k: 'unsupported' for k in CAPABILITIES}, **levels, **_GATED}


REGISTRY: dict[str, AdapterInfo] = {a.kind: a for a in [
    AdapterInfo('creality-k2', 'Creality K2 series (CFS)', 'implemented', ('moonraker', 'creality-ws'), ('creality-cfs',),
                _support(telemetry='validated', history='validated', camera='validated', feeder_slots='validated',
                         remaining='validated', rfid_read='validated', sensors='fixture', chamber_light='validated',
                         unit_environment='validated'),
                ('Creality',), note='Up to four CFS units plus the side spool holder. Physically validated on a K2 Combo with one CFS; '
                                    'additional CFS units are fixture-tested.'),
    AdapterInfo('moonraker', 'Klipper / Moonraker', 'implemented', ('moonraker',),
                ('afc', 'happy-hare', 'anycubic-ace', 'external'),
                _support(telemetry='fixture', history='fixture', camera='implemented', feeder_slots='fixture', sensors='fixture',
                         unit_environment='implemented'),
                ('Voron', 'Sovol', 'Elegoo', 'Creality', 'Anycubic', 'RatRig', 'Other'),
                note='Fluidd/Mainsail printers. Feeders: Happy Hare (ERCF, Tradrack…), AFC (BoxTurtle, NightOwl), '
                     'Anycubic ACE Pro via the ValgACE/BunnyACE Klipper drivers. Fixture-tested, not yet physically validated.'),
    AdapterInfo('bambu-lan', 'Bambu Lab (LAN mode)', 'implemented', ('mqtt-tls',), ('bambu-ams', 'bambu-ams-ht', 'external'),
                _support(telemetry='fixture', feeder_slots='fixture', remaining='fixture', rfid_read='fixture', unit_environment='fixture'),
                ('Bambu Lab',), ('access_code',),
                note='Needs the printer serial number and LAN access code. AMS, AMS 2 Pro, AMS Lite, AMS HT and the external spool. '
                     'Camera and print history are not available over LAN MQTT. Fixture-tested, not physically validated.'),
    AdapterInfo('prusalink', 'Prusa (PrusaLink)', 'implemented', ('http',), ('prusa-mmu3', 'external'),
                _support(telemetry='fixture'),
                ('Prusa',), ('password',),
                note='MK4/MK3.9/XL/MINI with PrusaLink. PrusaLink does not report MMU3 slot contents; MMU3 slots are declared '
                     'and assigned by hand. Fixture-tested, not physically validated.'),
    AdapterInfo('octoprint', 'OctoPrint', 'planned', ('http',), ('external',),
                _support(), ('Other',), note='Planned.'),
    AdapterInfo('anycubic-cloud', 'Anycubic (stock firmware, ACE Pro)', 'planned', (), ('anycubic-ace',),
                _support(), ('Anycubic',),
                note='Stock Kobra firmware only talks to Anycubic Cloud; there is no local API to read. Use Klipper with a '
                     'community ACE driver, or declare the ACE manually.'),
    AdapterInfo('manual', 'Manual (no connection)', 'implemented', (), ('external', 'prusa-mmu3', 'anycubic-ace', 'bambu-ams'),
                _support(feeder_slots='implemented'), ('Other',),
                note='No connection. Declare filament systems and spool holders by hand to track which spool is where.'),
]}

# Moonraker object names that identify feeder systems (detection only; read-only queries).
FEEDER_SIGNATURES = [
    ('creality-cfs', lambda objs: 'box' in objs and 'filament_rack' in objs),
    ('afc', lambda objs: 'AFC' in objs or any(o.startswith('AFC_') for o in objs)),
    ('happy-hare', lambda objs: 'mmu' in objs),
    ('anycubic-ace', lambda objs: 'ace' in objs or any(o.lower().startswith('ace ') for o in objs)),
]
SENSOR_PREFIXES = ('temperature_sensor ', 'temperature_fan ', 'filament_switch_sensor ', 'filament_motion_sensor ',
                   'heater_generic ', 'tmc')


def _num(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    return float(value)


def detect_feeders(objects: list[str]) -> list[str]:
    names = set(o for o in objects if isinstance(o, str))
    return [kind for kind, test in FEEDER_SIGNATURES if test(names)]


def check_address(address: str, default_port: int = 7125) -> str:
    """Printer addresses are LAN http(s) endpoints; never loopback, link-local or Printport's own networks."""
    import ipaddress
    import socket
    from urllib.parse import urlsplit
    if not isinstance(address, str) or len(address) > 200:
        raise ValueError('Enter the printer address')
    address = address.strip()
    if '://' not in address:
        address = 'http://' + address
    parts = urlsplit(address)
    if parts.scheme not in ('http', 'https') or not parts.hostname or parts.username or parts.password \
            or parts.query or parts.fragment or parts.path not in ('', '/'):
        raise ValueError('Use a printer address like 192.168.10.50 or http://printer.local:7125')
    port = parts.port or default_port
    try:
        infos = socket.getaddrinfo(parts.hostname, port, proto=socket.IPPROTO_TCP)
    except socket.gaierror as exc:
        raise ValueError('That printer address does not resolve') from exc
    from services.printport_printers.netguard import blocked
    for info in infos:
        if blocked(ipaddress.ip_address(info[4][0].split('%')[0])):
            raise ValueError('That address is not allowed for a printer')
    # Saving the address is checked here; every connection is checked again (netguard), because the
    # name can resolve differently later.
    return f'{parts.scheme}://{parts.hostname}:{port}'


def host_of(address: str) -> str:
    from urllib.parse import urlsplit
    return urlsplit(address if '://' in address else 'http://' + address).hostname or ''


async def moonraker_objects(base: str, client: httpx.AsyncClient) -> list[str]:
    r = await client.get(f'{base}/printer/objects/list')
    r.raise_for_status()
    objs = r.json().get('result', {}).get('objects', [])
    return [o for o in objs if isinstance(o, str)]


# Creality K2 family by build volume: the printer's own X travel (Klipper stepper_x position_max, mm). Creality builds
# the K2 at 260 mm, the K2 Pro at 300 mm and the K2 Plus at 350 mm; thresholds sit between them.
# X travel (stepper_x position_max, mm) of each K2 model: 260, 300 and 350 mm build volumes plus a few mm of
# overtravel. A value outside every band names no model and is left unknown rather than rounded to the nearest one.
K2_MODEL_TIMEOUT = 3.0   # seconds for the optional model lookup
K2_MODELS = ((255.0, 275.0, 'K2'), (295.0, 315.0, 'K2 Pro'), (345.0, 365.0, 'K2 Plus'))


async def creality_k2_model(base: str, client: httpx.AsyncClient) -> str | None:
    """K2, K2 Pro or K2 Plus from the printer configuration (read-only); None when it cannot be read."""
    try:   # optional enrichment: bounded, so a slow settings answer never holds up detection or telemetry
        r = await asyncio.wait_for(client.get(f'{base}/printer/objects/query', params={'configfile': 'settings'}), K2_MODEL_TIMEOUT)
        x = float(r.json()['result']['status']['configfile']['settings']['stepper_x']['position_max'])
    except Exception:
        return None
    if not math.isfinite(x):             # "nan", "inf"
        return None
    return next((model for low, high, model in K2_MODELS if low <= x <= high), None)


async def detect(base_url: str, client: httpx.AsyncClient, variant: bool = True) -> dict:
    """Identify a Moonraker printer at `base_url` using read-only queries. variant=False skips the K2 model lookup
    (network discovery: the family is enough there, and the printer reports its model once it is added)."""
    mr = MoonrakerClient(base_url, client)
    info = (await client.get(f'{mr.base_url}/printer/info')).json().get('result', {})
    objects = await moonraker_objects(mr.base_url, client)
    feeders = detect_feeders(objects)
    kind = 'creality-k2' if 'creality-cfs' in feeders else 'moonraker'
    caps = dict(REGISTRY[kind].capabilities)
    caps['chamber_sensor'] = 'temperature_sensor chamber_temp' in objects
    hostname = info.get('hostname') if isinstance(info.get('hostname'), str) else None
    model = await creality_k2_model(mr.base_url, client) if kind == 'creality-k2' and variant else None
    return {'adapter': kind, 'transport': 'moonraker', 'feeders': feeders, 'capabilities': caps,
            'support': REGISTRY[kind].support, 'hostname': hostname,
            'manufacturer': 'Creality' if kind == 'creality-k2' else None,
            # 'K2' is the family label when the variant cannot be read; model_verified says the build volume named it
            'model': (model or 'K2') if kind == 'creality-k2' else None, 'model_verified': model is not None,
            'sensors': sensors_from_objects(objects),
            'firmware': info.get('software_version') if isinstance(info.get('software_version'), str) else None}


async def detect_prusalink(address: str, client: httpx.AsyncClient, user: str | None = None,
                           password: str | None = None) -> dict:
    """PrusaLink answers /api/version; status needs HTTP digest credentials (or an API key)."""
    auth = httpx.DigestAuth(user or 'maker', password) if password else None
    r = await client.get(f'{address}/api/version', auth=auth)
    if r.status_code == 401:
        if 'digest' not in r.headers.get('www-authenticate', '').lower():
            raise ValueError('Not a PrusaLink printer')
        return {'adapter': 'prusalink', 'transport': 'http', 'needs_credentials': True, 'feeders': [],
                'manufacturer': 'Prusa', 'support': REGISTRY['prusalink'].support}
    r.raise_for_status()
    v = r.json()
    if not isinstance(v, dict) or 'api' not in v:
        raise ValueError('Not a PrusaLink printer')
    info = {}
    try:
        ri = await client.get(f'{address}/api/v1/info', auth=auth)
        info = ri.json() if ri.status_code == 200 else {}
    except Exception:
        pass
    text = v.get('text') if isinstance(v.get('text'), str) else ''
    return {'adapter': 'prusalink', 'transport': 'http', 'needs_credentials': False,
            'hostname': v.get('hostname') if isinstance(v.get('hostname'), str) else None,
            'manufacturer': 'Prusa', 'model': (v.get('printer') or {}).get('type') if isinstance(v.get('printer'), dict) else None,
            'firmware': (v.get('firmware') or text or None) if isinstance(v.get('firmware') or text, str) else None,
            'feeders': ['prusa-mmu3'] if info.get('mmu') else [], 'support': REGISTRY['prusalink'].support}


def sensors_from_objects(objects: list[str]) -> list[dict]:
    out = []
    for o in objects:
        if o.startswith(SENSOR_PREFIXES[:-1]) or o in ('extruder', 'heater_bed'):
            kind, _, name = o.partition(' ')
            out.append({'object': o, 'kind': kind, 'name': name or kind.replace('_', ' ')})
    return out[:40]


def normalize_jobs(jobs: list[dict]) -> list[dict]:
    out = []
    for job in jobs:
        if not isinstance(job, dict) or job.get('job_id') is None:
            continue
        status = str(job.get('status', 'unknown')).lower()
        out.append({'external_id': str(job['job_id']), 'filename': job.get('filename') if isinstance(job.get('filename'), str) else None,
                    'status': status, 'started_at': _num(job.get('start_time')), 'finished_at': _num(job.get('end_time')),
                    'duration_s': _num(job.get('print_duration')) or _num(job.get('total_duration')),
                    'filament_used_mm': _num(job.get('filament_used')), 'terminal': status in {
                        'completed', 'cancelled', 'error', 'interrupted', 'klippy_shutdown', 'klippy_disconnect'}})
    return out


def _declared_labels(kind: str, count: int, prefix: str | None) -> list[str]:
    if prefix:
        return [f'{prefix}{n + 1}' for n in range(count)]
    if kind == 'external':
        return ['Ext'] if count == 1 else [f'Ext{n + 1}' for n in range(count)]
    start = {'happy-hare': 0}.get(kind, 1)
    head = {'bambu-ams': 'A', 'bambu-ams-2-pro': 'A', 'bambu-ams-lite': 'L', 'bambu-ams-ht': 'HT', 'happy-hare': 'G', 'afc': 'L', 'anycubic-ace': 'S'}.get(kind, '')
    if kind == 'creality-cfs':
        return [f'1{"ABCD"[n]}' for n in range(min(count, 4))]
    return [f'{head}{n + start}' for n in range(count)]


def declared_units(config: dict | None, start_index: int = 100, taken: list[dict] | None = None) -> list[dict]:
    """Feeders a person declared for this printer (external holders, MMU3, unreported units).

    Slot labels are unique per printer: a declared label that collides with a reported slot
    or an earlier declared one gets a numeric suffix (for example ``1-2``), because a label
    is how a spool assignment is addressed."""
    seen = {s.get('label') for u in taken or [] for s in u.get('slots') or []}
    out = []
    for i, d in enumerate((config or {}).get('declared_feeders') or []):
        if not isinstance(d, dict) or d.get('kind') not in DECLARABLE:
            continue
        count = max(1, min(int(d.get('slots') or 1), 16))
        labels = []
        for lbl in _declared_labels(d['kind'], count, d.get('prefix')):
            base, n = lbl, 2
            while lbl in seen:
                lbl, n = f'{base}-{n}', n + 1
            seen.add(lbl)
            labels.append(lbl)
        out.append(feeders.manual_unit(d['kind'], str(d.get('name') or DECLARABLE[d['kind']][0])[:60], start_index + i, count, labels))
    return out


# kind -> (default name, default slots, max slots)
DECLARABLE = {'external': ('External spool holder', 1, 4), 'prusa-mmu3': ('MMU3', 5, 5),
              'anycubic-ace': ('ACE Pro', 4, 4), 'bambu-ams': ('AMS', 4, 4), 'happy-hare': ('MMU', 8, 16),
              'afc': ('BoxTurtle', 4, 8), 'creality-cfs': ('CFS', 4, 4), 'bambu-ams-2-pro': ('AMS 2 Pro', 4, 4),
              'bambu-ams-lite': ('AMS Lite', 4, 4), 'bambu-ams-ht': ('AMS HT', 1, 1)}


class CrealityK2Adapter:
    kind = 'creality-k2'

    def __init__(self, base_url: str, client: httpx.AsyncClient, printer_id: str, config: dict | None = None):
        self.moonraker = MoonrakerClient(base_url, client)
        self.status = CrealityStatusClient(base_url)
        self.printer_id = printer_id
        self.config = config or {}
        self.detected_model: str | None = None   # read once from the printer configuration, for printers added earlier too
        self.model_lookup = True   # off for a one-off inspection whose caller already looked the model up

    async def observe(self) -> dict:
        obs = await self.moonraker.observation()
        if self.detected_model is None and self.model_lookup:
            self.detected_model = await creality_k2_model(self.moonraker.base_url, self.moonraker.client)
        jobs = await self.moonraker.history(limit=50)
        creality, creality_error, creality_at = {}, None, None
        try:
            creality = await self.status.observation()
            creality_at = datetime.now(timezone.utc).isoformat()
        except Exception as exc:  # the Creality push socket is optional
            creality_error = type(exc).__name__
        stats = (obs.get('objects') or {}).get('print_stats') or {}
        display = (obs.get('objects') or {}).get('display_status') or {}
        box = obs.get('box') or {}
        hostname = creality.get('model') or (obs.get('info') or {}).get('model')
        lights = await self.lights()
        return {
            'lights': lights,
            'printer': {'state': (obs.get('info') or {}).get('state'), 'print_status': stats.get('state'),
                        'job': stats.get('filename') or None, 'progress': _num(display.get('progress')),
                        'firmware': creality.get('firmware_version'), 'model_code': creality.get('model_code'),
                        'detected_model': self.detected_model,
                        'hostname': hostname, 'creality_error': creality_error},
            'temperatures': obs.get('temperatures') or cfs_temperatures({}),
            'feeders': (cu := feeders.creality_units(box, self.printer_id) if box else []) + declared_units(self.config, taken=cu),
            'jobs': normalize_jobs(jobs),
            # Sanitised source payload (same shape the earlier CFS monitor stored) for the dashboard contract.
            'raw': {**obs, 'creality': creality, 'creality_error': creality_error, 'creality_observed_at': creality_at},
        }


    # -- chamber light: the one printer command Printport sends (owner-authorised 2026-12-02) ----------
    # Validated on a K2 Combo: Klipper `output_pin LED` (PWM). Creality's SET_PIN macro passes LED through to
    # the original SET_PIN unchanged. The scripts are fixed strings; nothing from a request reaches them.
    LIGHT_OBJECT = 'output_pin LED'
    LIGHT_SCRIPTS = {True: 'SET_PIN PIN=LED VALUE=1', False: 'SET_PIN PIN=LED VALUE=0'}

    async def lights(self) -> dict:
        try:
            r = await self.moonraker.client.get(f'{self.moonraker.base_url}/printer/objects/query',
                                                params={self.LIGHT_OBJECT: ''}, timeout=8)
            value = ((r.json().get('result') or {}).get('status') or {}).get(self.LIGHT_OBJECT, {}).get('value')
        except Exception:
            return {}
        level = _num(value)
        return {'chamber': {'on': level > 0, 'level': round(level, 3)}} if level is not None else {}

    async def set_light(self, name: str, on: bool) -> dict:
        if name != 'chamber' or not isinstance(on, bool):
            raise ValueError('Only the chamber light can be switched')
        r = await self.moonraker.client.post(f'{self.moonraker.base_url}/printer/gcode/script',
                                             params={'script': self.LIGHT_SCRIPTS[on]}, timeout=15)
        r.raise_for_status()
        state = await self.lights()
        if not state:
            raise RuntimeError('The printer did not report the light state after the command')
        return state


class MoonrakerAdapter:
    kind = 'moonraker'

    def __init__(self, base_url: str, client: httpx.AsyncClient, printer_id: str, config: dict | None = None):
        self.moonraker = MoonrakerClient(base_url, client)
        self.client = client
        self.printer_id = printer_id
        self.config = config or {}

    async def observe(self) -> dict:
        base = self.moonraker.base_url
        objects = await moonraker_objects(base, self.client)
        feeder_objs = [o for o in objects if o in ('mmu', 'mmu_machine', 'AFC', 'ace') or o.startswith(('AFC_stepper ', 'AFC_lane ', 'ace '))]
        sensor_objs = [o for o in objects if o.startswith(SENSOR_PREFIXES[:-1])][:20]
        wanted = [o for o in ('print_stats', 'display_status', 'extruder', 'heater_bed', 'temperature_sensor chamber_temp')
                  if o in objects] + feeder_objs + [o for o in sensor_objs if o != 'temperature_sensor chamber_temp']
        status = (await self.client.get(f'{base}/printer/objects/query', params={o: '' for o in wanted})).json() \
            .get('result', {}).get('status', {})
        info = (await self.client.get(f'{base}/printer/info')).json().get('result', {})
        jobs = await self.moonraker.history(limit=50)
        stats = status.get('print_stats') or {}
        units = []
        if 'mmu' in status:
            units += feeders.happy_hare_units(status['mmu'], status.get('mmu_machine'))
        afc = {k: v for k, v in status.items() if k.startswith(('AFC_stepper ', 'AFC_lane '))}
        if afc:
            units += feeders.afc_units(afc)
        ace = {k: v for k, v in status.items() if k == 'ace' or k.startswith('ace ')}
        if ace:
            units += feeders.ace_units(ace)
        return {
            'printer': {'state': info.get('state'), 'print_status': stats.get('state'), 'job': stats.get('filename') or None,
                        'progress': _num((status.get('display_status') or {}).get('progress')),
                        'firmware': info.get('software_version'), 'hostname': info.get('hostname')},
            'temperatures': cfs_temperatures(status),
            'feeders': units + declared_units(self.config, taken=units),
            'jobs': normalize_jobs(jobs),
            'sensors': sensor_values(sensor_objs, status),
        }


def sensor_values(names: list[str], status: dict) -> list[dict]:
    out = []
    for o in names:
        st = status.get(o) or {}
        kind, _, name = o.partition(' ')
        entry = {'object': o, 'kind': kind, 'name': name}
        if 'temperature' in st:
            entry['temperature'] = _num(st.get('temperature'))
        if 'filament_detected' in st:
            entry['filament_detected'] = bool(st.get('filament_detected'))
        if 'enabled' in st:
            entry['enabled'] = bool(st.get('enabled'))
        out.append(entry)
    return out


class PrusaLinkAdapter:
    kind = 'prusalink'
    STATE = {'IDLE': 'standby', 'READY': 'standby', 'BUSY': 'standby', 'PRINTING': 'printing', 'PAUSED': 'paused',
             'FINISHED': 'complete', 'STOPPED': 'cancelled', 'ERROR': 'error', 'ATTENTION': 'paused'}

    def __init__(self, base_url: str, client: httpx.AsyncClient, printer_id: str, config: dict | None = None,
                 password: str | None = None):
        self.base, self.client, self.printer_id = base_url, client, printer_id
        self.config = config or {}
        self.auth = httpx.DigestAuth(self.config.get('username') or 'maker', password) if password else None

    async def observe(self) -> dict:
        r = await self.client.get(f'{self.base}/api/v1/status', auth=self.auth)
        if r.status_code == 401:
            raise PermissionError('PrusaLink rejected the credentials')
        r.raise_for_status()
        return prusalink_normalize(r.json(), self.config)


def prusalink_normalize(data: dict, config: dict | None = None) -> dict:
    pr = (data or {}).get('printer') or {}
    job = (data or {}).get('job') or {}
    state = str(pr.get('state') or '').upper()
    return {
        'printer': {'state': 'ready' if pr else 'unknown', 'print_status': PrusaLinkAdapter.STATE.get(state, state.lower() or None),
                    'job': None, 'progress': (_num(job.get('progress')) or 0) / 100 if job.get('progress') is not None else None,
                    'firmware': None, 'hostname': None},
        'temperatures': {'nozzle': {'actual': _num(pr.get('temp_nozzle')), 'target': _num(pr.get('target_nozzle'))},
                         'bed': {'actual': _num(pr.get('temp_bed')), 'target': _num(pr.get('target_bed'))},
                         'chamber': {'actual': None, 'target': None}},
        'feeders': declared_units(config, 0),
        'jobs': [],
    }


class ManualAdapter:
    kind = 'manual'

    def __init__(self, config: dict | None = None):
        self.config = config or {}

    async def observe(self) -> dict:
        return {'printer': {'state': 'manual'}, 'temperatures': {}, 'feeders': declared_units(self.config, 0), 'jobs': []}


def make_adapter(kind: str, base_url: str, client: httpx.AsyncClient, printer_id: str, config: dict | None = None,
                 secret: str | None = None):
    info = REGISTRY.get(kind)
    if info is None or info.status != 'implemented':
        raise ValueError(f'No live adapter for {kind}')
    if kind == 'manual':
        return ManualAdapter(config)
    if kind == 'bambu-lan':
        from services.printport_printers.bambu import BambuAdapter
        serial = (config or {}).get('serial')
        if not serial or not secret:
            raise ValueError('Bambu printers need the serial number and access code')
        return BambuAdapter(host_of(base_url), serial, secret)
    if kind == 'prusalink':
        return PrusaLinkAdapter(base_url, client, printer_id, config, secret)
    return {'creality-k2': CrealityK2Adapter, 'moonraker': MoonrakerAdapter}[kind](base_url, client, printer_id, config)


def catalog() -> list[dict[str, Any]]:
    return [{'kind': a.kind, 'label': a.label, 'status': a.status, 'transports': list(a.transports),
             'feeders': list(a.feeders), 'capabilities': a.capabilities, 'support': a.support,
             'manufacturers': list(a.manufacturers), 'credentials': list(a.credentials), 'note': a.note}
            for a in REGISTRY.values()]


def capability_matrix() -> dict:
    return {'levels': list(LEVELS), 'capabilities': CAPABILITIES,
            'adapters': [{'kind': a.kind, 'label': a.label, 'status': a.status, 'support': a.support} for a in REGISTRY.values()]}
