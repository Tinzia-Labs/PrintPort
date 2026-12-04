from __future__ import annotations

import re
from typing import Any


SLOT_LABELS = ("1A", "1B", "1C", "1D", "SP")


def _at(values: Any, index: int) -> Any:
    if isinstance(values, (list, tuple)):
        return values[index] if index < len(values) else None
    return values if index == 0 else None


def _first(record: dict, *names: str) -> Any:
    for name in names:
        if name in record:
            return record[name]
    return None


def normalize_slots(rack: dict | None, printer_id: str, connected: bool) -> list[dict]:
    """Return the five physical positions without inventing missing observations."""
    rack = rack or {}
    slots = []
    for index, label in enumerate(SLOT_LABELS):
        observation = {
            key: _at(value, index)
            for key, value in rack.items()
            if not (key in {"is_connected", "cfs_connected", "connected", "status"}
                    and not isinstance(value, (list, tuple)))
            and (isinstance(value, (list, tuple)) or index == 0)
        }
        slot_connected = _first(observation, "slot_connected", "is_connected", "connected")
        if not connected:
            state = "disconnected"
        elif slot_connected is False or str(slot_connected).lower() in {"false", "0", "no"}:
            state = "disconnected"
        else:
            empty = _first(observation, "is_empty", "empty")
            has_data = any(value not in (None, "", [], {}) for value in observation.values())
            if empty is True or str(empty).lower() in {"true", "1", "yes"}:
                state = "empty"
            elif empty is False or has_data:
                state = "loaded"
            else:
                state = "unknown"
        slots.append({
            "printer_id": printer_id,
            "slot_id": index,
            "label": label,
            "state": state,
            "material": _first(observation, "material_type", "material"),
            "color": _first(observation, "color_value", "remain_material_color", "color"),
            "manufacturer": _first(observation, "vender", "vendor", "manufacturer"),
            "rfid": _first(observation, "rfid", "tag_uid", "tag_id"),
            "remaining_length": None,
            "observation": observation,
        })
    return slots


def normalize_creality_box(box: dict | None, printer_id: str, connected: bool) -> list[dict]:
    """Normalize Moonraker's observed Creality `box.T1` status into four CFS slots."""
    unit = box.get("T1", {}) if isinstance(box, dict) else {}
    if not isinstance(unit, dict):
        unit = {}
    same_material = box.get("same_material", []) if isinstance(box, dict) else []
    material_by_slot = {}
    if isinstance(same_material, list):
        for record in same_material:
            if not isinstance(record, list) or len(record) < 4 or not isinstance(record[2], list):
                continue
            for label in record[2]:
                if isinstance(label, str):
                    material_by_slot[label] = {"code": record[0], "color": record[1], "material": record[3]}

    normalized = []
    arrays = {key: unit.get(key) if isinstance(unit.get(key), list) else []
              for key in ("vender", "tag_data_reported", "remain_len", "color_value", "material_type")}
    unit_state = unit.get("state")
    cfs_state = box.get("state") if isinstance(box, dict) else None
    for index, label in enumerate(SLOT_LABELS[:4]):
        raw_color = _at(arrays["color_value"], index)
        if isinstance(raw_color, str) and re.fullmatch(r"0[0-9a-fA-F]{6}", raw_color):
            color = "#" + raw_color[1:]
        elif isinstance(raw_color, str) and re.fullmatch(r"#?[0-9a-fA-F]{6}", raw_color):
            color = raw_color if raw_color.startswith("#") else "#" + raw_color
        else:
            color = None
        raw_length = _at(arrays["remain_len"], index)
        try:
            remaining_length = float(raw_length) if raw_length not in (None, "", "-1", -1) else None
        except (TypeError, ValueError):
            remaining_length = None
        tag_payload = _at(arrays["tag_data_reported"], index)
        if tag_payload is None:
            tag_payload = _at(arrays["vender"], index)
        tag_reported = tag_payload if isinstance(tag_payload, bool) else tag_payload not in (None, "", "unknown", "-1", -1)
        material_record = material_by_slot.get(f"T1{label[-1]}")
        if not connected or unit_state in ("disconnect", "disconnected") or cfs_state in ("disconnect", "disconnected"):
            state = "disconnected"
        elif unit_state is None:
            state = "unknown"
        elif remaining_length is None:
            state = "unknown"
        elif remaining_length <= 0:
            state = "empty"
        else:
            state = "loaded"
        observation = {
            "unit_state": unit_state,
            "slot_type_code": _at(arrays["material_type"], index),
            "color_code": raw_color,
            "remaining_length": raw_length,
            "tag_data_reported": tag_reported,
        }
        normalized.append({
            "printer_id": printer_id,
            "slot_id": index,
            "label": label,
            "state": state,
            "material": material_record.get("material") if material_record else None,
            "material_code": _at(arrays["material_type"], index),
            "color": color,
            "manufacturer": None,
            "rfid": "data reported" if tag_reported else None,
            "remaining_length": remaining_length,
            "observation": observation,
        })
    normalized.append({
        "printer_id": printer_id,
        "slot_id": 4,
        "label": "SP",
        "state": "unknown" if connected else "disconnected",
        "material": None,
        "material_code": None,
        "color": None,
        "manufacturer": None,
        "rfid": None,
        "remaining_length": None,
        "observation": {},
    })
    return normalized


def spool_fields(spool: dict) -> dict:
    filament = spool.get("filament") if isinstance(spool.get("filament"), dict) else {}
    vendor = filament.get("vendor")
    manufacturer = vendor.get("name") if isinstance(vendor, dict) else vendor
    extra = spool.get("extra") if isinstance(spool.get("extra"), dict) else {}
    return {
        "id": spool.get("id"),
        "name": spool.get("name") or filament.get("name"),
        "remaining_weight": spool.get("remaining_weight"),
        "material": filament.get("material"),
        "color": filament.get("color_hex") or filament.get("color_hexes") or filament.get("color"),
        "manufacturer": manufacturer,
        "rfid": spool.get("rfid") or extra.get("rfid") or extra.get("tag_uid"),
    }


def match_spools(slot: dict, spools: list[dict]) -> list[dict]:
    """Rank only on observed matching attributes; omit candidates with no evidence."""
    candidates = []
    for source in spools:
        spool = spool_fields(source)
        reasons = []
        for key, reason in (("material", "material"), ("color", "color"),
                            ("manufacturer", "manufacturer"), ("rfid", "RFID")):
            observed, candidate = slot.get(key), spool.get(key)
            if observed is None or candidate is None:
                continue
            if isinstance(observed, (list, tuple)):
                observed = observed[0] if observed else None
            if isinstance(candidate, (list, tuple)):
                candidate = candidate[0] if candidate else None
            left, right = str(observed).strip().casefold(), str(candidate).strip().casefold()
            if reason == "color":
                if re.fullmatch(r"#?[0-9a-f]{6}", left) and re.fullmatch(r"#?[0-9a-f]{6}", right):
                    left, right = re.sub(r"^#", "", left), re.sub(r"^#", "", right)
            if left and left == right:
                reasons.append(reason)
        if reasons:
            candidates.append({**spool, "match_reasons": reasons, "match_score": len(reasons)})
    return sorted(candidates, key=lambda item: (-item["match_score"], item["id"] or 0))
