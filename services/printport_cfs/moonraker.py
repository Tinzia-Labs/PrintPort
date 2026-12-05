"""Moonraker (Klipper) HTTP client used by Printport's printer adapters: printer info, objects,
temperatures and job history. Read-only; it never sends printer commands."""
from __future__ import annotations

from urllib.parse import urlsplit

import httpx

from .telemetry import OBJECTS, temperatures


def validate_endpoint(url: str) -> str:
    parsed = urlsplit(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError("endpoint must be an HTTP(S) URL without embedded credentials")
    return url.rstrip("/")


class MoonrakerClient:
    def __init__(self, url: str, client: httpx.AsyncClient):
        self.base_url = validate_endpoint(url)
        self.client = client

    async def history(self, limit: int) -> list[dict]:
        response = await self.client.get(
            f"{self.base_url}/server/history/list", params={"limit": limit}
        )
        response.raise_for_status()
        body = response.json()
        result = body.get("result", {})
        jobs = result.get("jobs", []) if isinstance(result, dict) else []
        if not isinstance(jobs, list):
            raise ValueError("printer history response has invalid jobs list")
        return [job for job in jobs if isinstance(job, dict)]

    async def filament_rack(self) -> dict:
        response = await self.client.get(
            f"{self.base_url}/printer/objects/query", params={"filament_rack": ""}
        )
        response.raise_for_status()
        body = response.json()
        result = body.get("result", {})
        status = result.get("status", {}) if isinstance(result, dict) else {}
        if not isinstance(status, dict) or "filament_rack" not in status:
            raise ValueError("printer response omitted filament rack object")
        rack = status["filament_rack"]
        if not isinstance(rack, dict):
            raise ValueError("printer filament rack response has invalid object")
        return rack

    async def observation(self) -> dict:
        info_response = await self.client.get(f"{self.base_url}/printer/info")
        info_response.raise_for_status()
        info = info_response.json().get("result", {})
        if not isinstance(info, dict):
            raise ValueError("printer info response has invalid result")
        response = await self.client.get(
            f"{self.base_url}/printer/objects/query",
            params={"print_stats": "", "display_status": "", "filament_rack": "", "box": ""},
        )
        response.raise_for_status()
        result = response.json().get("result", {})
        objects = result.get("status", {}) if isinstance(result, dict) else {}
        if not isinstance(objects, dict):
            raise ValueError("printer status response has invalid objects")
        rack = objects.get("filament_rack")
        box = objects.get("box")
        safe_box = {}
        if isinstance(box, dict):
            safe_box = {"state": box.get("state")}
            same_material = box.get("same_material")
            if isinstance(same_material, list):
                safe_box["same_material"] = [
                    [record[0], record[1], [slot for slot in record[2] if isinstance(slot, str)], record[3]]
                    for record in same_material
                    if isinstance(record, list) and len(record) >= 4 and isinstance(record[2], list)
                ]
            # Up to four CFS units (T1..T4). Serial numbers, UUIDs and tag payloads are never kept.
            # temperature (°C) and dry_and_humidity (% RH) are the unit's own enclosure sensor, reported as
            # strings ('24', '45') and 'None' when the unit is absent; verified on a K2 Combo, CFS firmware 1.5.3.
            for name in ("T1", "T2", "T3", "T4"):
                unit = box.get(name)
                if not isinstance(unit, dict):
                    continue
                safe_box[name] = {
                    key: unit.get(key)
                    for key in ("state", "type", "remain_len", "color_value", "material_type", "temperature",
                                "dry_and_humidity", "filament", "version")
                    if key in unit
                }
                vendor_data = unit.get("vender")
                if isinstance(vendor_data, list):
                    safe_box[name]["tag_data_reported"] = [
                        value not in (None, "", "unknown", "-1", -1) for value in vendor_data
                    ]
        # Optional sensors are discovered before querying. Their absence or a
        # transient telemetry failure must not break the existing CFS monitor.
        sensor_status = {}
        try:
            response = await self.client.get(f"{self.base_url}/printer/objects/list")
            response.raise_for_status()
            available = response.json().get("result", {}).get("objects", [])
            selected = [name for name in OBJECTS.values() if name in available]
            if selected:
                response = await self.client.get(
                    f"{self.base_url}/printer/objects/query", params={name: "" for name in selected}
                )
                response.raise_for_status()
                sensor_status = response.json().get("result", {}).get("status", {})
        except (httpx.HTTPError, ValueError, TypeError, AttributeError):
            sensor_status = {}
        safe_temperatures = temperatures(sensor_status)
        safe_info = {
            key: info[key]
            for key in ("state", "state_message", "model", "printer_model", "firmware_version", "printer_firmware")
            if key in info
        }
        return {
            "info": safe_info,
            "objects": {key: objects[key] for key in ("print_stats", "display_status") if key in objects},
            "rack": rack if isinstance(rack, dict) else {},
            "box": safe_box,
            "temperatures": safe_temperatures,
        }
