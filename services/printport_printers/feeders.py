"""Filament feeder normalisation for multi-material systems (read-only).

Every parser returns a list of feeder units in the adapter observation shape:

    {kind, name, unit_index, connected, slots: [{label, state, material, material_code, color,
                                                  remaining_mm, remaining_pct, tag_reported}]}

``state`` is one of loaded | empty | unknown | disconnected. Colours are ``#rrggbb``.
Inputs are untrusted device payloads; anything unexpected becomes ``None``/``unknown``.
Slot labels must stay stable over time: assignments are keyed by them.
"""
from __future__ import annotations

import math
import re

HEX6 = re.compile(r'^#?([0-9a-fA-F]{6})(?:[0-9a-fA-F]{2})?$')


def color(value) -> str | None:
    if isinstance(value, (list, tuple)) and len(value) >= 3 and all(isinstance(v, (int, float)) for v in value[:3]):
        r, g, b = (max(0, min(255, int(v))) for v in value[:3])
        return f'#{r:02x}{g:02x}{b:02x}'
    if isinstance(value, str):
        m = HEX6.match(value.strip())
        if m:
            return '#' + m.group(1).lower()
    return None


def _text(value, limit=40) -> str | None:
    if isinstance(value, str):
        value = re.sub(r'[\x00-\x1f<>]', '', value).strip()
        return value[:limit] or None
    return None


def _num(value) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, str):
        try:
            value = float(value)
        except ValueError:
            return None
    if isinstance(value, (int, float)) and math.isfinite(value):
        return float(value)
    return None


def environment(*, temperature_c=None, humidity_pct=None, humidity_index=None) -> dict:
    """A filament unit's own enclosure sensor (not the printer chamber). Out-of-range values become None."""
    t, rh, idx = _num(temperature_c), _num(humidity_pct), _num(humidity_index)
    return {'temperature_c': round(t, 1) if t is not None and -20 <= t <= 90 else None,
            'humidity_pct': round(rh, 1) if rh is not None and 0 <= rh <= 100 else None,
            'humidity_index': int(idx) if idx is not None and 1 <= idx <= 5 else None}


def _slot(label, state, material=None, colour=None, *, code=None, remaining_mm=None, remaining_pct=None, tag=False):
    return {'label': label, 'state': state, 'material': _text(material), 'material_code': _text(code),
            'color': color(colour), 'remaining_mm': remaining_mm, 'remaining_pct': remaining_pct, 'tag_reported': bool(tag)}


# -- Creality CFS (multiple boxes) ------------------------------------------------------------
def creality_units(box: dict, printer_id: str) -> list[dict]:
    """Moonraker `box` object: units T1..T4, slots A–D; the spool holder (SP) stays with unit 1."""
    from services.printport_cfs.presentation import normalize_creality_box
    if not isinstance(box, dict):
        return []
    connected = box.get('state') == 'connect'
    units = []
    for n in range(1, 5):
        key = f'T{n}'
        if not isinstance(box.get(key), dict):
            continue
        if str(box[key].get('state')) in ('None', '') and str(box[key].get('type')) in ('None', '', '-1'):
            continue    # no unit at this position: the K2 reports every field as 'None'/-1
        same = []
        for rec in box.get('same_material') or []:
            if isinstance(rec, list) and len(rec) >= 4 and isinstance(rec[2], list):
                same.append([rec[0], rec[1], [f'T1{s[-1]}' for s in rec[2] if isinstance(s, str) and s.startswith(key)], rec[3]])
        unit = box[key]
        unit_connected = connected and unit.get('state') not in ('disconnect', 'disconnected')
        slots = normalize_creality_box({**box, 'T1': unit, 'same_material': same}, printer_id, connected)
        out = []
        for i, s in enumerate(slots):
            if s['label'] == 'SP' and n != 1:
                continue
            external = s['label'] == 'SP'
            label = s['label'] if external else f'{n}{s["label"][-1]}'
            tag = s.get('rfid') is not None
            length = s.get('remaining_length')
            legacy = s.get('state')
            out.append({'label': label, 'state': legacy if external else cfs_slot_state(unit, i, unit_connected),
                        'material': s.get('material'), 'material_code': s.get('material_code'), 'color': s.get('color'),
                        # The CFS reports a length only from a Creality RFID tag; untagged spools report 0.
                        'remaining_mm': length if tag else None, 'length_source': 'rfid' if tag and length is not None else None,
                        'remaining_pct': None, 'tag_reported': tag,
                        # No per-slot presence or runout sensor is exposed by the CFS telemetry.
                        'presence': 'unknown', 'sensor': 'unknown', 'mount': 'external' if external else 'internal',
                        'legacy_state': legacy})
        env = environment(temperature_c=unit.get('temperature'), humidity_pct=unit.get('dry_and_humidity'))
        units.append({'kind': 'creality-cfs', 'name': f'CFS-{n}', 'unit_index': n - 1, 'connected': unit_connected,
                      'serial_reported': bool(unit.get('sn')), 'firmware': _text(unit.get('version'), 20),
                      'humidity_pct': env['humidity_pct'], 'temperature_c': env['temperature_c'], 'environment': env,
                      'slots': out})
    return units


NO_MATERIAL = (None, '', '-1', -1, 'None', 'none')


def cfs_slot_state(unit: dict, index: int, connected: bool) -> str:
    """Printer-reported occupancy of one CFS slot.

    The CFS reports a material code per slot once a spool is loaded (read from the RFID tag, or chosen on the
    printer for untagged spools) and clears it when the slot is unloaded. ``remain_len`` is only an RFID
    estimate: untagged spools report 0 while full, so it never decides occupancy."""
    if not connected:
        return 'disconnected'
    codes = unit.get('material_type')
    if not isinstance(codes, list) or index >= len(codes):
        return 'unknown'
    return 'empty' if codes[index] in NO_MATERIAL else 'loaded'


# -- Happy Hare (Klipper `mmu` object) --------------------------------------------------------
def happy_hare_units(mmu: dict, machine: dict | None = None) -> list[dict]:
    if not isinstance(mmu, dict):
        return []
    status = mmu.get('gate_status') if isinstance(mmu.get('gate_status'), list) else []
    n = len(status) or int(_num(mmu.get('num_gates')) or 0)
    mats, cols = mmu.get('gate_material') or [], mmu.get('gate_color') or []
    gates = []
    for i in range(min(n, 64)):
        st = status[i] if i < len(status) else -1
        state = 'empty' if st == 0 else 'loaded' if st in (1, 2) else 'unknown'
        gates.append(_slot(f'G{i}', state, mats[i] if i < len(mats) else None, cols[i] if i < len(cols) else None)
                     | {'presence': 'present' if st in (1, 2) else 'absent' if st == 0 else 'unknown',
                        'sensor': 'detected' if st in (1, 2) else 'not_detected' if st == 0 else 'unknown'})
    # Happy Hare v3 can describe several units (e.g. two ERCFs); otherwise one unit holds every gate.
    bounds = []
    if isinstance(machine, dict) and _num(machine.get('num_units')):
        start = 0
        # device-reported counts are bounded: at most 16 units, gates within the 64 read above
        for u in range(max(0, min(int(_num(machine['num_units'])), 16))):
            unit = machine.get(f'unit_{u}') or {}
            count = int(_num(unit.get('num_gates')) or 0)
            if count < 0 or start + count > len(gates):
                bounds = []                        # does not describe these gates: one unit holds them all
                break
            bounds.append((_text(unit.get('name')) or f'MMU {u + 1}', start, start + count))
            start += count
    if not bounds or bounds[-1][2] != len(gates):
        bounds = [('MMU', 0, len(gates))]
    return [{'kind': 'happy-hare', 'name': name, 'unit_index': u, 'connected': True, 'slots': gates[a:b]}
            for u, (name, a, b) in enumerate(bounds)]


# -- Armored Turtle AFC (BoxTurtle, NightOwl, …) ----------------------------------------------
def afc_units(objects: dict) -> list[dict]:
    """`objects`: Moonraker status for `AFC` plus every `AFC_stepper <lane>` / `AFC_lane <lane>`."""
    lanes = []
    for name, st in objects.items():
        if not isinstance(st, dict) or not (name.startswith('AFC_stepper ') or name.startswith('AFC_lane ')):
            continue
        lane = name.split(' ', 1)[1]
        unit = (_text(st.get('unit'), 60) or 'AFC').split(':')[0]
        loaded = st.get('prep') or st.get('load') or st.get('loaded_to_hub') or st.get('tool_loaded')
        state = 'loaded' if loaded else 'empty' if st.get('prep') is False else 'unknown'
        weight = _num(st.get('weight'))
        sensed = st.get('prep') if isinstance(st.get('prep'), bool) else None
        lanes.append((unit, lane, _slot(_text(lane, 20), state, st.get('material'), st.get('color')) |
                      {'presence': 'present' if sensed else 'absent' if sensed is False else 'unknown',
                       'sensor': 'detected' if sensed else 'not_detected' if sensed is False else 'unknown'} |
                      ({'remaining_g': weight} if weight is not None else {})))
    order = list(dict.fromkeys(u for u, _, _ in lanes))
    return [{'kind': 'afc', 'name': unit, 'unit_index': i, 'connected': True,
             'slots': [s for u, lane, s in sorted(lanes, key=lambda x: _natural(x[1])) if u == unit]}
            for i, unit in enumerate(order)]


def _natural(text: str):
    return [int(t) if t.isdigit() else t for t in re.split(r'(\d+)', text)]


# -- Anycubic ACE Pro via Klipper (ValgACE / BunnyACE `ace` object) ---------------------------
def ace_units(objects: dict) -> list[dict]:
    units = []
    for i, (name, st) in enumerate(sorted((k, v) for k, v in objects.items() if k == 'ace' or k.lower().startswith('ace '))):
        if not isinstance(st, dict):
            continue
        slots = []
        raw = st.get('slots') if isinstance(st.get('slots'), list) else []
        for j, s in enumerate(raw[:8]):
            if not isinstance(s, dict):
                continue
            stt = str(s.get('status') or '').lower()
            state = 'loaded' if stt in ('ready', 'loaded', 'feeding') else 'empty' if stt == 'empty' else 'unknown'
            slots.append(_slot(f'{i + 1}.{j + 1}' if i else str(j + 1), state, s.get('type') or s.get('material'),
                               s.get('color'), tag=s.get('rfid') in (1, 2, True) or bool(s.get('sku'))))
        dryer = st.get('dryer') if isinstance(st.get('dryer'), dict) else {}
        units.append({'kind': 'anycubic-ace', 'name': f'ACE {i + 1}', 'unit_index': i,
                      'environment': environment(temperature_c=st.get('temp', dryer.get('temperature'))),
                      'connected': str(st.get('status') or 'ready').lower() not in ('disconnected', 'offline'), 'slots': slots})
    return units


# -- Bambu Lab AMS (MQTT `print.ams`) -------------------------------------------------------
def bambu_units(report: dict) -> list[dict]:
    """AMS / AMS 2 Pro (4 trays), AMS Lite (4), AMS HT (1 tray, id ≥ 128) and the external spool (vt_tray)."""
    pr = report if isinstance(report, dict) else {}
    ams = (pr.get('ams') or {}).get('ams') if isinstance(pr.get('ams'), dict) else None
    units = []
    for unit in ams if isinstance(ams, list) else []:
        if not isinstance(unit, dict):
            continue
        uid = int(_num(unit.get('id')) or 0)
        ht = uid >= 128
        prefix = f'HT{uid - 127}' if ht else chr(ord('A') + uid)
        slots = []
        for t in unit.get('tray') or []:
            if not isinstance(t, dict):
                continue
            tid = int(_num(t.get('id')) or 0)
            ttype = _text(t.get('tray_type'))
            remain = _num(t.get('remain'))
            state = 'loaded' if ttype else 'empty' if 'tray_type' in t or set(t) == {'id'} else 'unknown'
            tag = str(t.get('tag_uid') or '').strip('0') != ''
            slots.append(_slot(prefix if ht else f'{prefix}{tid + 1}', state, ttype, t.get('tray_color'),
                               code=t.get('tray_info_idx'), remaining_pct=remain if remain is not None and remain >= 0 else None,
                               tag=tag))
        units.append({'kind': 'bambu-ams-ht' if ht else 'bambu-ams', 'name': f'AMS HT {uid - 127}' if ht else f'AMS {prefix}',
                      'unit_index': uid, 'connected': True, 'slots': slots,
                      # `humidity` is Bambu's 1-5 index; `humidity_raw` (newer firmware) is % RH. Not hardware-verified.
                      'environment': environment(temperature_c=unit.get('temp'), humidity_pct=unit.get('humidity_raw'),
                                                 humidity_index=unit.get('humidity'))})
    vt = pr.get('vt_tray')
    if isinstance(vt, dict):
        ttype = _text(vt.get('tray_type'))
        units.append({'kind': 'external', 'name': 'External spool', 'unit_index': 254, 'connected': True,
                      'slots': [_slot('Ext', 'loaded' if ttype else 'unknown', ttype, vt.get('tray_color'),
                                      code=vt.get('tray_info_idx'))]})
    return units


def manual_unit(kind: str, name: str, unit_index: int, count: int, labels: list[str] | None = None) -> dict:
    """A declared feeder the printer cannot report (MMU3 on PrusaLink, external holders)."""
    labels = labels or [str(i + 1) for i in range(count)]
    return {'kind': kind, 'name': name, 'unit_index': unit_index, 'connected': True, 'reported': False,
            'slots': [_slot(lbl, 'unknown') for lbl in labels[:count]]}
