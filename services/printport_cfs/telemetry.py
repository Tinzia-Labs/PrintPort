"""Sanitize optional read-only Moonraker telemetry for the preview dashboard."""
from __future__ import annotations

import math

OBJECTS = {'nozzle': 'extruder', 'bed': 'heater_bed', 'chamber': 'temperature_sensor chamber_temp'}


def number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    return round(float(value), 1)


def temperatures(status):
    result = {}
    for name, object_name in OBJECTS.items():
        sensor = status.get(object_name, {}) if isinstance(status, dict) else {}
        sensor = sensor if isinstance(sensor, dict) else {}
        result[name] = {'actual': number(sensor.get('temperature')), 'target': number(sensor.get('target'))}
    return result


def _reading(value, low, high):
    """CFS sensor values arrive as strings ('24', '45'); 'None' or -1 when the unit or sensor is absent."""
    if isinstance(value, bool):
        return None
    try:
        value = float(value)
    except (TypeError, ValueError):
        return None
    return round(value, 1) if math.isfinite(value) and low <= value <= high else None


def cfs_unit_environment(unit):
    """Enclosure temperature (°C) and relative humidity (%) of one CFS unit (Moonraker ``box.T<n>``).
    Verified against a K2 Combo with CFS firmware 1.5.3: ``temperature`` '24' and ``dry_and_humidity`` '45'
    while the printer's own chamber sensor read 25.0 °C. This is the filament unit, not the printer chamber."""
    unit = unit if isinstance(unit, dict) else {}
    return {'temperature_c': _reading(unit.get('temperature'), -20, 90),
            'humidity_percent': _reading(unit.get('dry_and_humidity'), 0, 100)}


def cfs_environment(box):
    """Readings of the first connected CFS unit (the per-unit list is in the feeder data)."""
    box = box if isinstance(box, dict) else {}
    for name in ('T1', 'T2', 'T3', 'T4'):
        unit = box.get(name)
        if isinstance(unit, dict) and unit.get('state') == 'connect':
            env = cfs_unit_environment(unit)
            if env['temperature_c'] is not None or env['humidity_percent'] is not None:
                return {**env, 'unit': name}
    return {'temperature_c': None, 'humidity_percent': None}
