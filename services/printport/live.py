"""Build the Live dashboard contract (the dashboard shape shared with the earlier CFS monitor service)
from Printport's native printer service, using the same validated CFS helpers."""
from __future__ import annotations

import time
from datetime import datetime, timezone

from services.printport_cfs.presentation import match_spools, normalize_creality_box, spool_fields
from services.printport_cfs.telemetry import cfs_environment, temperatures
from services.printport import slotstate

UNIT_FIELDS = ('kind', 'name', 'unit_index', 'connected', 'reported', 'humidity_pct', 'temperature_c', 'firmware')
# A spool holder mounted outside an enclosure (the Creality CFS "SP") is unit HOLDER_BASE + its enclosure's index:
# fixed, whichever other units are reported, so its picture stays with it (printers.js uses the same numbering).
HOLDER_BASE = 240


def slot_order(label: str) -> tuple:
    """Physical slot order: labels compared in runs of digits (by value) and text (case-insensitive), so 1A < 1B,
    A2 < A10 and G9 < G10. printers.js orders slots with the same rule."""
    key, run, digits = [], '', None
    for ch in label:
        is_digit = '0' <= ch <= '9'
        if run and is_digit != digits:
            key.append((0, int(run), '') if digits else (1, 0, run.lower()))
            run = ''
        run, digits = run + ch, is_digit
    if run:
        key.append((0, int(run), '') if digits else (1, 0, run.lower()))
    return tuple(key)


def holder_index(source, used: set) -> int:
    index = HOLDER_BASE + source if isinstance(source, int) and 0 <= source <= 13 else HOLDER_BASE
    while index in used and index < 253:
        index += 1
    return index


def feeder_units(feeders: list[dict] | None, fresh: bool) -> tuple[list[dict], list[dict]]:
    """Units and their slots from the adapter's typed feeder metadata (not from label formats), each unit's slots in
    physical order. Slots mounted outside an enclosure (the CFS spool holder) become their own external holder unit."""
    units, slots, external = [], [], []
    for f in feeders or []:
        if not isinstance(f, dict) or not isinstance(f.get('slots'), list):
            continue
        unit = {k: f.get(k) for k in UNIT_FIELDS}
        unit['connected'] = bool(f.get('connected', True)) and (fresh or f.get('reported') is False)
        unit['slots'] = []
        for raw in f['slots']:
            if not isinstance(raw, dict) or not isinstance(raw.get('label'), str):
                continue
            slot = {**raw, 'remaining_length': raw.get('remaining_mm'),
                    'rfid': 'data reported' if raw.get('tag_reported') else None}
            if not unit['connected']:
                slot['state'] = 'disconnected'     # stale or offline telemetry is never shown as current
            if raw.get('mount') == 'external':
                external.append((slot, unit['connected'], f.get('unit_index')))
                continue
            if not isinstance(unit.get('unit_index'), int):
                unit['unit_index'] = len(units)
            # a slot carries its own unit's index (reported indices can have gaps), never its position in the list
            slot['unit_index'], slot['unit_connected'] = unit['unit_index'], unit['connected']
            unit['slots'].append(slot['label'])
            slots.append(slot)
        if unit['slots']:
            unit['slots'].sort(key=slot_order)
            units.append(unit)
    for slot, connected, source in external:
        index = holder_index(source, {u.get('unit_index') for u in units})
        slot['unit_index'], slot['unit_connected'] = index, connected
        units.append({'kind': 'external-holder', 'name': 'Spool holder', 'unit_index': index,
                      'connected': connected, 'reported': True, 'slots': [slot['label']]})
        slots.append(slot)
    return units, slots


def native_dashboard(printer: dict, observation: dict | None, error: str | None, history: list[dict],
                     interval: int, raw_spools: list[dict] | None, assignments: dict[str, int],
                     review: set[str] | None = None) -> dict:
    payload = (observation or {}).get('raw') or {}
    observed_at = (observation or {}).get('observed_at')
    age = int(max(0, time.time() - observed_at)) if observed_at else None
    fresh = observation is not None and error is None and age is not None and age <= interval * 3
    info, objects = payload.get('info', {}), payload.get('objects', {})
    print_stats = objects.get('print_stats', {}) if isinstance(objects, dict) else {}
    display = objects.get('display_status', {}) if isinstance(objects, dict) else {}
    box = payload.get('box', {}) or {}
    creality = payload.get('creality', {}) or {}
    creality_age = None
    if payload.get('creality_observed_at'):
        try:
            creality_age = int(max(0, (datetime.now(timezone.utc)
                                       - datetime.fromisoformat(payload['creality_observed_at'])).total_seconds()))
        except (TypeError, ValueError):
            pass
    creality_fresh = bool(creality) and not payload.get('creality_error') and creality_age is not None \
        and creality_age <= interval * 3
    box_state = box.get('state')
    if box_state == 'connect' or (box_state is None and creality.get('cfs_connected') is True):
        cfs_status = 'connected'
    elif box_state in ('disconnect', 'disconnected') or (box_state is None and creality.get('cfs_connected') is False):
        cfs_status = 'disconnected'
    else:
        cfs_status = 'unknown'
    hostname = printer.get('hostname') or creality.get('model') or info.get('model')
    if isinstance((observation or {}).get('feeders'), list):
        units, slots = feeder_units(observation['feeders'], fresh)
    else:   # observations recorded before typed feeders
        slots = normalize_creality_box(box, hostname or '', fresh and cfs_status != 'disconnected') if 'T1' in box else []
        units = [{'kind': 'creality-cfs', 'name': 'CFS-1', 'unit_index': 0, 'connected': fresh and cfs_status == 'connected',
                  'reported': True, 'slots': [s['label'] for s in slots]}] if slots else []
        for s in slots:
            s['unit_index'], s['unit_connected'] = 0, units[0]['connected']
    spools = raw_spools or []
    by_id = {s.get('id'): s for s in spools}
    for slot in slots:
        slot['spool_id'] = assignments.get(slot['label'])
        raw = by_id.get(slot['spool_id']) if slot['spool_id'] is not None else None
        slot['spool'] = spool_fields(raw) if raw else None
        slot['candidates'] = match_spools(slot, spools)
        slot['reassignment_needed'] = slot['label'] in (review or set())
        slot['view'] = slotstate.classify(slot, raw, unit_connected=slot.get('unit_connected', True), fresh=fresh,
                                          assigned_id=slot['spool_id'])
    active = None
    labels = {slot['label'] for slot in slots}
    for n in range(1, 5):
        unit = box.get(f'T{n}')
        if not (fresh and cfs_status == 'connected' and isinstance(unit, dict) and unit.get('state') == 'connect'
                and isinstance(unit.get('filament'), str)):
            continue
        token = unit['filament'].strip().upper()
        lane = token if len(token) == 1 else token[-1] if token in (f'{n}A', f'{n}B', f'{n}C', f'{n}D',
                                                                    f'T{n}A', f'T{n}B', f'T{n}C', f'T{n}D') else None
        if lane in ('A', 'B', 'C', 'D') and f'{n}{lane}' in labels:
            active = f'{n}{lane}'
            break
    for slot in slots:
        slot['view']['feeding'] = slot['label'] == active
    progress = display.get('progress')
    if not isinstance(progress, (int, float)) and print_stats.get('state') in ('printing', 'paused'):
        progress = creality.get('print_progress')
    return {
        'printer': {
            'id': hostname, 'printer_id': printer.get('id'), 'online': fresh,
            'connection': 'online' if fresh else 'offline' if error else 'stale' if observation else 'unknown',
            'error': error, 'stale_seconds': age,
            'model': hostname, 'model_code': creality.get('model_code'),
            'firmware': creality.get('firmware_version') or info.get('firmware_version'),
            'creality_connection': 'online' if creality_fresh else 'stale' if creality else
                                   'offline' if payload.get('creality_error') else 'unknown',
            'creality_error': payload.get('creality_error'), 'creality_stale_seconds': creality_age,
            'state': info.get('state') or ((observation or {}).get('printer') or {}).get('state'),
            # Moonraker reports print_stats; other adapters (Bambu) only the normalised printer status
            'print_status': print_stats.get('state') or ((observation or {}).get('printer') or {}).get('print_status'),
            'filename': print_stats.get('filename'),
            'progress': round(float(progress) * 100, 1) if isinstance(progress, (int, float)) and 0 <= progress <= 1
            else float(progress) if isinstance(progress, (int, float)) and 0 <= progress <= 100 else None,
            'print_duration': print_stats.get('print_duration'), 'filament_used': print_stats.get('filament_used'),
            'cfs_connection': cfs_status,
        },
        'active_filament_slot': active,
        'temperatures': payload.get('temperatures') or temperatures({}),
        'temperature_history': [{'observed_at': datetime.fromtimestamp(h['at'], timezone.utc).isoformat(),
                                 'temperatures': h['temperatures']} for h in history],
        'cfs_environment': cfs_environment(box),
        'estimated_completion': None,
        'camera': {'available': False, 'reason': 'No verified camera source configured'},
        'units': units,
        'slots': slots,
        'all_spools': [spool_fields(s) for s in spools],
        'spoolman': {'status': 'connected' if raw_spools is not None else 'unavailable', 'count': len(spools)},
        'synchronization_mode': 'monitoring-only',
        'deductions_enabled': False,
        'printer_writes_enabled': False,
        'source': 'printport',
    }
