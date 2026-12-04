from __future__ import annotations

import asyncio
import json
import re
import socket
from urllib.parse import urlsplit

import websockets


def parse_creality_frame(frame: dict) -> dict:
    """Extract only observed, read-only display fields from a K2 status push."""
    model_version = frame.get("modelVersion")
    firmware = None
    if isinstance(model_version, str):
        match = re.search(r"(?:DWIN sw ver|printer sw ver):\s*([^;]+)", model_version, re.IGNORECASE)
        if match and match.group(1).strip():
            firmware = match.group(1).strip()
    progress = frame.get("printProgress")
    if isinstance(progress, str):
        try:
            progress = float(progress)
        except ValueError:
            progress = None
    if not isinstance(progress, (int, float)) or not 0 <= progress <= 100:
        progress = None
    raw_connection = frame.get("cfsConnect")
    cfs_connected = True if raw_connection in (True, 1, "1") else False if raw_connection in (False, 0, "0") else None
    return {
        "model": frame.get("hostname") or frame.get("model"),
        "model_code": frame.get("model"),
        "firmware_version": firmware,
        "cfs_connected": cfs_connected,
        "device_state": frame.get("deviceState"),
        "print_progress": float(progress) if progress is not None else None,
    }


class CrealityStatusClient:
    """Listen for the printer's unsolicited local status frame; never send commands."""

    def __init__(self, printer_url: str, port: int = 9999):
        parsed = urlsplit(printer_url)
        if not parsed.hostname or not 1 <= int(port) <= 65535:
            raise ValueError("invalid printer websocket address")
        self.hostname, self.port = parsed.hostname, int(port)
        host = f"[{parsed.hostname}]" if ":" in parsed.hostname else parsed.hostname
        self.url = f"ws://{host}:{int(port)}"

    async def observation(self) -> dict:
        from services.printport_printers import netguard
        ip = await netguard.resolve(self.hostname, self.port)      # connect only to the checked address
        target = f"ws://[{ip}]:{self.port}" if ":" in ip else f"ws://{ip}:{self.port}"
        # The TCP connection is opened here, to the checked address, and handed over: with a preexisting socket
        # the websocket client never follows a redirect, so a printer cannot send it to another address.
        sock = socket.socket(socket.AF_INET6 if ":" in ip else socket.AF_INET, socket.SOCK_STREAM)
        sock.setblocking(False)
        try:
            await asyncio.wait_for(asyncio.get_running_loop().sock_connect(sock, (ip, self.port)), timeout=3)
        except BaseException:
            sock.close()
            raise
        async with websockets.connect(
            target, sock=sock, open_timeout=3, close_timeout=1, max_size=1_048_576,
            ping_interval=None,
        ) as ws:
            raw = await asyncio.wait_for(ws.recv(), timeout=4)
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8")
        frame = json.loads(raw)
        if not isinstance(frame, dict):
            raise ValueError("Creality status frame must be a JSON object")
        return parse_creality_frame(frame)
