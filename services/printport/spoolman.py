"""Read-only Spoolman inventory adapter (used while an existing Spoolman instance remains the inventory)."""
from __future__ import annotations

import math
import re
from typing import Any
from urllib.parse import urlsplit

import httpx


class InventoryUnavailable(RuntimeError):
    """Inventory cannot be safely read from the configured service."""


def _safe_text(value: Any) -> str | None:
    return value if isinstance(value, str) else None


def _safe_number(value: Any) -> float | int | None:
    # Booleans are ints in Python; never treat them as weights or prices.
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return value if math.isfinite(value) and value >= 0 else None


def _safe_hex(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip().lstrip('#')
    return value.lower() if re.fullmatch(r'[0-9a-fA-F]{6}([0-9a-fA-F]{2})?', value) else None


def _hex_list(value: Any) -> list[str]:
    if not isinstance(value, str):
        return []
    return [color for color in (_safe_hex(part) for part in value.split(',')) if color][:8]


def normalize_spool(item: dict) -> dict:
    """Expose only display fields. Weights keep Spoolman semantics: net filament grams.

    `initial_weight` is the spool's recorded initial net weight; `filament.weight` is the
    product's nominal net weight; `spool_weight` is the empty-spool tare. None means unknown.
    """
    filament = item.get('filament') if isinstance(item.get('filament'), dict) else {}
    vendor = filament.get('vendor') if isinstance(filament.get('vendor'), dict) else {}
    return {
        'id': item.get('id'),
        'remaining_weight': _safe_number(item.get('remaining_weight')),
        'initial_weight': _safe_number(item.get('initial_weight')),
        'used_weight': _safe_number(item.get('used_weight')),
        'spool_weight': _safe_number(item.get('spool_weight')),
        'price': _safe_number(item.get('price')),
        'lot_nr': _safe_text(item.get('lot_nr')),
        'first_used': _safe_text(item.get('first_used')),
        'last_used': _safe_text(item.get('last_used')),
        'registered': _safe_text(item.get('registered')),
        'location': _safe_text(item.get('location')),
        'comment': _safe_text(item.get('comment')),
        'archived': item.get('archived') if isinstance(item.get('archived'), bool) else None,
        'filament': {
            'id': filament.get('id'),
            'name': _safe_text(filament.get('name')),
            'material': _safe_text(filament.get('material')),
            'color': _safe_text(filament.get('color_hex')),
            'multi_color_hexes': _hex_list(filament.get('multi_color_hexes')),
            'weight': _safe_number(filament.get('weight')),
            'spool_weight': _safe_number(filament.get('spool_weight')),
            'diameter': _safe_number(filament.get('diameter')),
            'density': _safe_number(filament.get('density')),
            'settings_extruder_temp': _safe_number(filament.get('settings_extruder_temp')),
            'settings_bed_temp': _safe_number(filament.get('settings_bed_temp')),
            'manufacturer': _safe_text(vendor.get('name')),
        },
    }


class SpoolmanReader:
    """Fixed backend configured at startup; no write operations or redirects."""

    def __init__(self, base_url: str, client: httpx.AsyncClient):
        parsed = urlsplit(base_url)
        if (parsed.scheme not in ('http', 'https') or not parsed.hostname or parsed.username
                or parsed.password or parsed.query or parsed.fragment):
            raise ValueError('Invalid Spoolman URL')
        self.base_url = base_url.rstrip('/')
        self.client = client

    async def list_spools(self) -> list[dict]:
        try:
            response = await self.client.get(self.base_url + '/api/v1/spool', follow_redirects=False)
            response.raise_for_status()
            data = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise InventoryUnavailable('Spoolman inventory is unavailable') from exc
        if not isinstance(data, list) or not all(isinstance(row, dict) for row in data):
            raise InventoryUnavailable('Spoolman returned an invalid inventory')
        return [normalize_spool(row) for row in data]
