"""OrcaSlicer and Creality Print filament preset exchange (offline files only).

Both slicers store a filament preset as a flat JSON object. OrcaSlicer writes nearly
every value as a one-element array of strings (one entry per extruder); Creality Print
(an Orca derivative) writes most values as plain strings and only a few as arrays.
``"nil"`` means "not overridden; use the parent". A preset names its parent in
``inherits``; a user preset (``"from": "User"``) only needs the values that differ.

Printport keeps its own canonical profile settings and maps them here. Nothing is sent
to a slicer or a printer: export produces a file the person imports in the slicer.
Checked against the upstream presets (2026-12): OrcaSlicer ``resources/profiles/Creality/
filament/CR-PLA @K2-all.json`` and Creality Print ``resources/profiles/Creality/filament/
CR-PLA @Creality K2 0.4 nozzle.json``.
"""
from __future__ import annotations

import json
import re
from typing import Any

# canonical key -> (slicer keys (first is preferred on import), low, high, kind)
SETTINGS: dict[str, tuple[tuple[str, ...], float, float]] = {
    'nozzle_temp': (('nozzle_temperature',), 120, 500),
    'nozzle_temp_initial': (('nozzle_temperature_initial_layer',), 120, 500),
    'nozzle_temp_low': (('nozzle_temperature_range_low',), 120, 500),
    'nozzle_temp_high': (('nozzle_temperature_range_high',), 120, 500),
    'bed_temp': (('hot_plate_temp', 'textured_plate_temp'), 0, 200),
    'bed_temp_initial': (('hot_plate_temp_initial_layer', 'textured_plate_temp_initial_layer'), 0, 200),
    'chamber_temp': (('chamber_temperature',), 0, 120),
    'flow_ratio': (('filament_flow_ratio',), 0.5, 1.5),
    'pressure_advance': (('pressure_advance',), 0, 2),
    'max_volumetric_speed': (('filament_max_volumetric_speed',), 0.5, 200),
    'fan_min': (('fan_min_speed',), 0, 100),
    'fan_max': (('fan_max_speed',), 0, 100),
    'retraction_length': (('filament_retraction_length',), 0, 20),
    'retraction_speed': (('filament_retraction_speed',), 1, 300),
    'density': (('filament_density',), 0.5, 5),
    'diameter': (('filament_diameter',), 1, 3.5),
    'cost': (('filament_cost',), 0, 100000),
}
LABELS = {'nozzle_temp': 'Nozzle °C', 'nozzle_temp_initial': 'Nozzle first layer °C', 'nozzle_temp_low': 'Nozzle range low °C',
          'nozzle_temp_high': 'Nozzle range high °C', 'bed_temp': 'Bed °C', 'bed_temp_initial': 'Bed first layer °C',
          'chamber_temp': 'Chamber °C', 'flow_ratio': 'Flow ratio', 'pressure_advance': 'Pressure advance',
          'max_volumetric_speed': 'Max volumetric speed mm³/s', 'fan_min': 'Fan min %', 'fan_max': 'Fan max %',
          'retraction_length': 'Retraction length mm', 'retraction_speed': 'Retraction speed mm/s',
          'density': 'Density g/cm³', 'diameter': 'Diameter mm', 'cost': 'Cost per kg'}
FORMATS = ('orcaslicer', 'crealityprint')
# Creality Print keeps these as arrays even though its other values are scalars.
CP_ARRAY_KEYS = {'compatible_printers', 'filament_type', 'filament_vendor', 'filament_start_gcode', 'filament_end_gcode'}
# Verified parent presets (upstream resource listings, 2026-12).
ORCA_GENERIC = {'ABS', 'ASA', 'BVOH', 'CoPE', 'EVA', 'HIPS', 'PA', 'PA-CF', 'PC', 'PCTG', 'PE', 'PE-CF', 'PETG', 'PETG HF',
                'PETG-CF', 'PHA', 'PLA', 'PLA High Speed', 'PLA Matte', 'PLA Silk', 'PLA-CF', 'PP', 'PP-CF', 'PP-GF',
                'PPA-CF', 'PPA-GF', 'PVA', 'SBS', 'TPU'}
CP_K2_GENERIC = {'ABS', 'ABS-CF', 'ABS-FR', 'ABS-GF', 'ASA', 'BVOH', 'PA', 'PAHT-CF', 'PC-CF', 'PET', 'PET-CF', 'PET-GF15',
                 'PETG', 'PETG-CF', 'PETG-GF', 'PLA', 'PLA-CF', 'PLA-HT-GF', 'PLA-Silk', 'PP', 'PVA', 'TPU'}
MAX_FILE = 256 * 1024


class PresetError(ValueError):
    pass


def _first(value):
    if isinstance(value, list):
        value = value[0] if value else None
    return value


def _number(raw, low, high):
    raw = _first(raw)
    if raw is None or (isinstance(raw, str) and raw.strip().lower() in ('', 'nil')):
        return None
    if isinstance(raw, bool):
        return None
    try:
        v = float(str(raw).strip().rstrip('%')) if not isinstance(raw, (int, float)) else float(raw)
    except ValueError:
        return None
    return round(v, 4) if low <= v <= high else None


def _text(raw, limit=120):
    raw = _first(raw)
    if not isinstance(raw, str):
        return None
    raw = re.sub(r'[\x00-\x1f<>]', '', raw).strip().strip('"')
    return raw[:limit] or None


def detect_format(data: dict) -> str:
    """Orca writes per-extruder arrays; Creality Print mostly scalars."""
    keys = [k for keys, *_ in SETTINGS.values() for k in keys if k in data]
    arrays = sum(1 for k in keys if isinstance(data[k], list))
    if keys and arrays * 2 >= len(keys):
        return 'orcaslicer'
    return 'crealityprint'


def parse(content: str | bytes) -> dict:
    """Read a filament preset into canonical settings (a preview; nothing is stored)."""
    if isinstance(content, bytes):
        if len(content) > MAX_FILE:
            raise PresetError('The file is too large for a filament preset')
        content = content.decode('utf-8-sig', errors='strict')
    if len(content) > MAX_FILE:
        raise PresetError('The file is too large for a filament preset')
    try:
        data = json.loads(content)
    except ValueError as exc:
        raise PresetError('Not a JSON preset file') from exc
    if not isinstance(data, dict):
        raise PresetError('Not a filament preset')
    if data.get('type') not in (None, 'filament'):
        raise PresetError(f'This is a {str(data.get("type"))[:20]} preset, not a filament preset')
    settings, ignored = {}, []
    for key, (slicer_keys, low, high) in SETTINGS.items():
        for sk in slicer_keys:
            if sk in data:
                v = _number(data[sk], low, high)
                if v is not None:
                    settings[key] = v
                    break
                if _first(data[sk]) not in (None, 'nil', ''):
                    ignored.append(sk)
    if _first(data.get('enable_pressure_advance')) in ('0', 0) and 'pressure_advance' in settings:
        settings.pop('pressure_advance')
        ignored.append('pressure_advance (disabled in the preset)')
    printers = data.get('compatible_printers') if isinstance(data.get('compatible_printers'), list) else []
    name = _text(data.get('name')) or _text(data.get('filament_settings_id'))
    if not name:
        raise PresetError('The preset has no name')
    known = {k for keys, *_ in SETTINGS.values() for k in keys}
    return {'format': detect_format(data), 'name': name, 'inherits': _text(data.get('inherits')),
            'from': _text(data.get('from'), 20), 'vendor': _text(data.get('filament_vendor'), 80),
            'material': _text(data.get('filament_type'), 40),
            'compatible_printers': [p for p in (_text(x) for x in printers[:20]) if p],
            'settings': settings, 'ignored': ignored[:20],
            'other_keys': len([k for k in data if k not in known]),
            'note': None if settings else 'The preset only inherits values; nothing to import except its name.'}


def default_base(fmt: str, material: str | None, printer_model: str | None, nozzle: str | None = None) -> str | None:
    """A verified parent preset for the export, or None for a standalone preset."""
    mat = (material or '').strip()
    candidates = [mat, mat.upper(), mat.replace(' ', '-'), mat.replace('-', ' ')]
    model = (printer_model or '').lower()
    if fmt == 'crealityprint' and 'k2' in model and (nozzle in (None, '', '0.4')):
        variant = 'K2 Plus' if 'plus' in model else 'K2 Pro' if 'pro' in model else 'K2'
        for c in candidates:
            if c in CP_K2_GENERIC:
                return f'Generic {c} @Creality {variant} 0.4 nozzle' if variant == 'K2' else None
        return None
    if fmt == 'orcaslicer':
        for c in candidates:
            if c in ORCA_GENERIC:
                return f'Generic {c} @System'
    return None


def export(profile: dict, product: dict | None, fmt: str, base: str | None, version: str = '') -> dict:
    """A user filament preset. Only values Printport knows are written; the parent
    preset (``inherits``) supplies everything else inside the slicer."""
    if fmt not in FORMATS:
        raise PresetError('Unknown format')
    settings = profile.get('settings') or {}
    as_array = fmt == 'orcaslicer'
    wrap = (lambda v: [v]) if as_array else (lambda v: v)
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f]', '-', profile.get('name') or 'Printport filament')[:100]
    out: dict[str, Any] = {'type': 'filament', 'name': name, 'from': 'User', 'inherits': base or '',
                           'filament_settings_id': [name], 'instantiation': 'true', 'is_custom_defined': '0',
                           'version': version or '1.9.0.0'}
    for key, (slicer_keys, low, high) in SETTINGS.items():
        v = settings.get(key)
        if not isinstance(v, (int, float)) or isinstance(v, bool) or not low <= v <= high:
            continue
        text = f'{v:g}'
        for sk in slicer_keys:
            out[sk] = wrap(text)
    if 'pressure_advance' in out:
        out['enable_pressure_advance'] = wrap('1')
    product = product or {}
    if product.get('vendor'):
        out['filament_vendor'] = [str(product['vendor'])[:80]]
    if product.get('material'):
        out['filament_type'] = [str(product['material'])[:40]]
    if product.get('color_hex'):
        out['default_filament_colour'] = wrap('#' + str(product['color_hex']).lstrip('#').upper()[:6])
    if profile.get('printer_model') and fmt == 'crealityprint':
        pass  # compatibility follows the parent preset; a wrong printer name would hide the preset
    out['filament_notes'] = wrap(f'Exported from Printport profile {profile.get("id", "")} v{profile.get("version", 1)}'
                                 f' ({profile.get("state", "draft")}). Values not listed come from "{base or "defaults"}".')
    if not as_array:
        for k in CP_ARRAY_KEYS & out.keys():
            if not isinstance(out[k], list):
                out[k] = [out[k]]
    return out


def filename(profile: dict, fmt: str) -> str:
    stem = re.sub(r'[^A-Za-z0-9 ._@+-]', '-', profile.get('name') or 'printport-filament').strip()[:80] or 'filament'
    return f'{stem} ({"OrcaSlicer" if fmt == "orcaslicer" else "Creality Print"}).json'


__all__ = ['SETTINGS', 'LABELS', 'FORMATS', 'PresetError', 'parse', 'export', 'default_base', 'detect_format', 'filename']
