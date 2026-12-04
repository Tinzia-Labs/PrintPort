"""What the Live dashboard shows for one feeder slot.

Six facts are kept apart, because they come from different places and can disagree:

* ``presence``: is a physical spool there? Only from a real per-slot sensor (Happy Hare gates, AFC prep).
  The Creality CFS exposes none, so it stays ``unknown``.
* ``sensor``: what that sensor reported (detected, not_detected, unknown).
* ``printer_state``: the printer's own occupancy claim (loaded, empty, unknown, disconnected).
* ``spool_id``: the inventory spool the owner assigned to the slot.
* ``inventory_remaining_g``: that spool's remaining weight in the inventory, the record of how much is left.
* ``fill``: remaining / nominal weight, from the inventory only. Printer lengths (CFS RFID estimates) are shown
  as printer data in printer units and never become the fill.

``status`` summarises them for display, and ``warnings`` explains every disagreement. Nothing here changes
inventory weights or assignments: a disagreement is shown, and the owner decides.
"""
from __future__ import annotations

import math

STATUSES = ('loaded', 'unassigned', 'unloaded', 'assigned_but_empty', 'depleted', 'disconnected', 'unknown')
DEPLETED_G = 1.0


def _num(v) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) else None


def nominal_weight(spool: dict | None) -> tuple[float | None, str | None]:
    if not spool:
        return None, None
    initial = _num(spool.get('initial_weight'))
    if initial and initial > 0:
        return initial, 'spool initial weight'
    filament = spool.get('filament') if isinstance(spool.get('filament'), dict) else {}
    weight = _num(filament.get('weight'))
    if weight and weight > 0:
        return weight, 'product nominal weight'
    return None, None


def _material(spool: dict | None) -> str | None:
    filament = (spool or {}).get('filament') if isinstance((spool or {}).get('filament'), dict) else {}
    m = filament.get('material')
    return m.strip() if isinstance(m, str) and m.strip() else None


def classify(slot: dict, spool: dict | None, *, unit_connected: bool = True, fresh: bool = True,
             assigned_id: int | None = None) -> dict:
    """``slot``: normalised adapter slot. ``spool``: the raw inventory spool assigned to it (or None).
    ``assigned_id`` is the assignment even when the spool no longer exists in the inventory."""
    printer_state = slot.get('state') if slot.get('state') in ('loaded', 'empty', 'unknown', 'disconnected') \
        else 'unknown'
    if not unit_connected:
        printer_state = 'disconnected'
    elif not fresh and printer_state != 'disconnected':
        printer_state = 'unknown'
    presence = slot.get('presence') if slot.get('presence') in ('present', 'absent') else 'unknown'
    sensor = slot.get('sensor') if slot.get('sensor') in ('detected', 'not_detected') else 'unknown'
    if printer_state in ('disconnected', 'unknown') and (not unit_connected or not fresh):
        presence = sensor = 'unknown'             # an offline or stale reading is not shown as current
    remaining = _num((spool or {}).get('remaining_weight'))
    nominal, nominal_source = nominal_weight(spool)
    fill = max(0.0, min(1.0, remaining / nominal)) if remaining is not None and nominal else None
    warnings: list[dict] = []

    def warn(code, message):
        warnings.append({'code': code, 'message': message})

    name = None
    if spool:
        filament = spool.get('filament') if isinstance(spool.get('filament'), dict) else {}
        name = spool.get('name') or filament.get('name') or f'Spool #{spool.get("id")}'
    grams = f'{remaining:,.0f} g' if remaining is not None else None

    if assigned_id is not None and spool is None:
        warn('spool_missing', f'Spool #{assigned_id} is assigned here but is no longer in the inventory.')

    if printer_state == 'disconnected':
        status = 'disconnected'
    elif spool is not None and remaining is not None and remaining < DEPLETED_G:
        status = 'depleted'
        if printer_state == 'loaded' or presence == 'present':
            warn('inventory_depleted_printer_loaded',
                 f'The inventory shows {name} as used up, but the printer reports filament in this slot. '
                 'Check the slot, then assign the spool that is actually loaded.')
    elif spool is not None and (presence == 'absent' or printer_state == 'empty'):
        status = 'assigned_but_empty'
        evidence = 'The slot sensor detects no filament' if presence == 'absent' else 'The printer reports this slot empty'
        warn('assigned_but_empty', f'{evidence}, but {name} is assigned with {grams or "an unknown amount"} left in '
             'the inventory. Nothing was changed: reload the spool, or unassign it if it was removed.')
    elif spool is not None:
        status = 'loaded' if printer_state == 'loaded' or presence == 'present' else 'unknown'
    elif printer_state == 'loaded' or presence == 'present':
        status = 'unassigned'
    elif printer_state == 'empty' or presence == 'absent':
        status = 'unloaded'
    else:
        status = 'unknown'

    reported = slot.get('material')
    expected = _material(spool)
    if spool is not None and reported and expected and reported.upper() != expected.upper() \
            and printer_state == 'loaded':
        warn('material_mismatch', f'The printer reports {reported}, but the assigned spool is {expected}.')
    length = _num(slot.get('remaining_mm'))
    if slot.get('length_source') == 'rfid' and length is not None and length <= 0 and remaining and remaining >= 50:
        warn('tag_used_up', f'The spool\'s RFID tag reports it used up, but the inventory has {grams} left. '
             'The tag estimate is not used for the inventory.')
    if slot.get('reassignment_needed'):
        warn('reassignment_needed', 'The printer reports a different filament here since the spool was assigned. '
             'Confirm it is still the same spool, or assign another.')

    return {'status': status, 'presence': presence, 'sensor': sensor, 'printer_state': printer_state,
            'spool_id': spool.get('id') if spool else assigned_id, 'inventory_remaining_g': remaining,
            'nominal_g': nominal, 'nominal_source': nominal_source, 'fill': round(fill, 4) if fill is not None else None,
            'fill_source': 'inventory' if fill is not None else None,
            'printer_length': length, 'printer_length_source': slot.get('length_source'), 'warnings': warnings}
