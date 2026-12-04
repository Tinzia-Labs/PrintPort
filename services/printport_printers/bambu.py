"""Bambu Lab printers in LAN mode: a minimal, read-only MQTT 3.1.1 client.

The printer runs an MQTT broker on TLS port 8883 (user ``bblp``, password = the LAN
access code shown on the printer). Status arrives on ``device/<serial>/report``. The
only message Printport publishes is the documented ``pushall`` *status request* on
``device/<serial>/request``; it asks the printer to resend its full state and changes
nothing. No print, AMS, temperature or settings command is ever sent.

The printer presents a self-signed certificate issued by Bambu's device CA; Printport
connects to the LAN address the person configured and does not verify that chain.
"""
from __future__ import annotations

import asyncio
import json
import ssl
import struct

from services.printport_printers import feeders

PORT = 8883
MAX_PACKET = 2 * 1024 * 1024


class BambuError(RuntimeError):
    pass


def _str(s: str) -> bytes:
    b = s.encode()
    return struct.pack('!H', len(b)) + b


def _remaining(n: int) -> bytes:
    out = bytearray()
    while True:
        byte, n = n % 128, n // 128
        out.append(byte | (0x80 if n else 0))
        if not n:
            return bytes(out)


def connect_packet(client_id: str, username: str, password: str, keepalive: int = 30) -> bytes:
    var = _str('MQTT') + bytes([4, 0b11000010]) + struct.pack('!H', keepalive)
    payload = _str(client_id) + _str(username) + _str(password)
    return bytes([0x10]) + _remaining(len(var) + len(payload)) + var + payload


def subscribe_packet(topic: str, packet_id: int = 1) -> bytes:
    body = struct.pack('!H', packet_id) + _str(topic) + b'\x00'
    return bytes([0x82]) + _remaining(len(body)) + body


def publish_packet(topic: str, payload: bytes) -> bytes:
    body = _str(topic) + payload
    return bytes([0x30]) + _remaining(len(body)) + body


PUSHALL = json.dumps({'pushing': {'sequence_id': '0', 'command': 'pushall'}}).encode()


async def read_packet(reader: asyncio.StreamReader) -> tuple[int, bytes]:
    head = (await reader.readexactly(1))[0]
    mult, length = 1, 0
    for _ in range(4):
        b = (await reader.readexactly(1))[0]
        length += (b & 0x7F) * mult
        if not b & 0x80:
            break
        mult *= 128
    if length > MAX_PACKET:
        raise BambuError('Packet too large')
    return head, await reader.readexactly(length)


def parse_publish(head: int, body: bytes) -> tuple[str, bytes]:
    n = struct.unpack('!H', body[:2])[0]
    topic = body[2:2 + n].decode(errors='replace')
    rest = body[2 + n:]
    if (head >> 1) & 0x03:          # QoS > 0 carries a packet id
        rest = rest[2:]
    return topic, rest


def merge(state: dict, update: dict) -> dict:
    """Bambu sends partial updates after the full push; merge them into the last state."""
    for k, v in update.items():
        if isinstance(v, dict) and isinstance(state.get(k), dict):
            merge(state[k], v)
        else:
            state[k] = v
    return state


async def fetch_report(host: str, serial: str, access_code: str, timeout: float = 8.0, port: int = PORT,
                       tls: bool = True) -> dict:
    """Connect, request one full status push, return the `print` object, disconnect."""
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    from services.printport_printers import netguard
    reader, writer = await asyncio.wait_for(netguard.open_connection(host, port, ssl=ctx if tls else None), timeout)
    try:
        writer.write(connect_packet(f'printport-{serial[-6:]}', 'bblp', access_code))
        await writer.drain()
        head, body = await asyncio.wait_for(read_packet(reader), timeout)
        if head >> 4 != 2 or len(body) < 2:
            raise BambuError('Unexpected reply from printer')
        if body[1] in (4, 5):
            raise BambuError('The printer rejected the access code')
        if body[1] != 0:
            raise BambuError('The printer refused the connection')
        writer.write(subscribe_packet(f'device/{serial}/report'))
        writer.write(publish_packet(f'device/{serial}/request', PUSHALL))
        await writer.drain()
        state: dict = {}
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while loop.time() < deadline:
            head, body = await asyncio.wait_for(read_packet(reader), max(0.1, deadline - loop.time()))
            if head >> 4 != 3:
                continue
            _, payload = parse_publish(head, body)
            try:
                msg = json.loads(payload)
            except ValueError:
                continue
            pr = msg.get('print') if isinstance(msg, dict) else None
            if isinstance(pr, dict):
                merge(state, pr)
                if pr.get('command') == 'push_status' and 'gcode_state' in pr:
                    return state
        if state:
            return state
        raise BambuError('No status received from the printer')
    finally:
        writer.close()
        try:
            await writer.wait_closed()
        except Exception:
            pass


STATE = {'IDLE': 'standby', 'PREPARE': 'printing', 'RUNNING': 'printing', 'PAUSE': 'paused', 'FINISH': 'complete',
         'FAILED': 'error', 'SLICING': 'printing'}


def normalize(report: dict, serial: str) -> dict:
    pr = report if isinstance(report, dict) else {}
    num = feeders._num
    gstate = str(pr.get('gcode_state') or '').upper()
    return {
        'printer': {'state': 'ready' if pr else 'unknown', 'print_status': STATE.get(gstate, gstate.lower() or None),
                    'job': feeders._text(pr.get('subtask_name') or pr.get('gcode_file'), 200),
                    'progress': (num(pr.get('mc_percent')) or 0) / 100 if pr.get('mc_percent') is not None else None,
                    'firmware': None, 'hostname': serial},
        'temperatures': {'nozzle': {'actual': num(pr.get('nozzle_temper')), 'target': num(pr.get('nozzle_target_temper'))},
                         'bed': {'actual': num(pr.get('bed_temper')), 'target': num(pr.get('bed_target_temper'))},
                         'chamber': {'actual': num(pr.get('chamber_temper')), 'target': None}},
        'feeders': feeders.bambu_units(pr),
        'jobs': [],
        'sensors': [{'name': 'AMS humidity', 'kind': 'humidity'}] if (pr.get('ams') or {}).get('ams') else [],
    }


class BambuAdapter:
    kind = 'bambu-lan'

    def __init__(self, host: str, serial: str, access_code: str):
        self.host, self.serial, self.code = host, serial, access_code

    async def observe(self) -> dict:
        return normalize(await fetch_report(self.host, self.serial, self.code), self.serial)
