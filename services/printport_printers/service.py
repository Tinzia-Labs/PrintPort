"""Native printer polling and ingestion (observation only).

For each enabled pp_printer with a live adapter:
  * poll on an interval (bounded 15–300 s), keep the latest observation and a
    240-sample temperature history in memory;
  * upsert pp_feeder / pp_slot from what the adapter reports;
  * record terminal print jobs in pp_print_job exactly once (unique printer+job);
  * when the inventory is the record of authority, propose (never apply) usage for
    jobs whose slot→spool assignment is known; proposals need a person to apply.
This module only observes: it issues no printer commands, RFID writes or deductions. The one printer command
Printport has (switching the chamber light, off until an administrator enables it per printer) is sent by the
adapter on an explicit request, never from polling.
"""
from __future__ import annotations

import asyncio
import json
import logging
import secrets
import time
from collections import deque

import httpx
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine

from services.printport_printers.adapters import REGISTRY, detect, make_adapter
from services.printport_printers.environment import EnvironmentTracker

log = logging.getLogger('printport.printers')


def _id() -> str:
    return secrets.token_hex(8)


class PrinterService:
    def __init__(self, engine: AsyncEngine, client: httpx.AsyncClient, interval: int = 30, secrets=None):
        self.engine, self.client = engine, client
        self.secrets = secrets or (lambda name: None)
        self.interval = max(15, min(300, interval))
        self.latest: dict[str, dict] = {}
        self.history: dict[str, deque] = {}
        self.errors: dict[str, str | None] = {}
        self.tasks: list[asyncio.Task] = []
        self.by_printer: dict[str, asyncio.Task] = {}
        self.light_locks: dict[str, asyncio.Lock] = {}
        self.light_at: dict[str, float] = {}
        self.environment = EnvironmentTracker(engine, stale_after=self.interval * 3)

    # -- configuration ------------------------------------------------------------------
    async def printers(self) -> list[dict]:
        async with self.engine.connect() as c:
            rows = (await c.execute(text('SELECT * FROM pp_printer ORDER BY name'))).mappings().all()
        out = []
        for r in rows:
            d = dict(r)
            for k in ('capabilities', 'config', 'feeders'):
                if isinstance(d.get(k), str):
                    d[k] = json.loads(d[k])
            out.append(d)
        return out

    async def ensure_printer(self, *, name: str, adapter: str, address: str, hostname: str | None,
                             manufacturer: str | None, model: str | None, config: dict | None = None) -> str:
        if adapter not in REGISTRY:
            raise ValueError('Unknown adapter')
        async with self.engine.begin() as c:
            row = (await c.execute(text('SELECT id FROM pp_printer WHERE adapter = :a AND address = :d'),
                                   {'a': adapter, 'd': address})).first()
            if row:
                return row[0]
            pid = _id()
            now = time.time()
            await c.execute(text(
                'INSERT INTO pp_printer (id, name, manufacturer, model, hostname, address, adapter, capabilities, config, '
                'enabled, created_at, updated_at) VALUES (:i, :n, :m, :mo, :h, :d, :a, :cap, :cfg, :e, :t, :t)'),
                {'i': pid, 'n': name, 'm': manufacturer, 'mo': model, 'h': hostname, 'd': address, 'a': adapter,
                 'cap': json.dumps(REGISTRY[adapter].capabilities), 'cfg': json.dumps(config or {}), 'e': True, 't': now})
        return pid

    async def detect(self, address: str) -> dict:
        return await detect(address, self.client)

    def adapter_for(self, printer: dict):
        cfg = printer.get('config') or {}
        if isinstance(cfg, str):
            cfg = json.loads(cfg)
        secret = self.secrets(f'printer.{printer["id"]}.secret') if REGISTRY[printer['adapter']].credentials else None
        return make_adapter(printer['adapter'], printer.get('address') or '', self.client,
                            printer.get('hostname') or printer['id'], cfg, secret)

    # -- chamber light (the only printer command; owner-authorised) ----------------------------
    LIGHT_MIN_INTERVAL = 1.0

    def light_info(self, printer: dict) -> dict:
        """What the UI and API may offer for this printer's chamber light."""
        info = REGISTRY.get(printer.get('adapter'))
        supported = bool(info and info.support.get('chamber_light', 'unsupported') != 'unsupported')
        cfg = printer.get('config') if isinstance(printer.get('config'), dict) else json.loads(printer.get('config') or '{}')
        allowed = supported and bool(cfg.get('light_control')) and bool(printer.get('enabled'))
        state = ((self.latest.get(printer['id']) or {}).get('lights') or {}).get('chamber')
        return {'supported': supported, 'allowed': allowed, 'support': info.support.get('chamber_light') if info else None,
                'on': state.get('on') if state else None, 'level': state.get('level') if state else None,
                'observed_at': (self.latest.get(printer['id']) or {}).get('observed_at')}

    async def set_light(self, printer_id: str, on: bool, actor: str) -> dict:
        printer = next((p for p in await self.printers() if p['id'] == printer_id), None)
        if printer is None:
            raise LookupError('Printer not found')
        info = self.light_info(printer)
        if not info['supported']:
            raise PermissionError('This printer has no supported chamber light control')
        if not info['allowed']:
            raise PermissionError('Chamber light control is turned off for this printer (Settings → Printers)')
        lock = self.light_locks.setdefault(printer_id, asyncio.Lock())
        async with lock:
            if time.time() - self.light_at.get(printer_id, 0) < self.LIGHT_MIN_INTERVAL:
                raise OverflowError('Wait a moment before switching the light again')
            self.light_at[printer_id] = time.time()
            adapter = self.adapter_for(printer)
            before = info['on']
            try:
                lights = await adapter.set_light('chamber', on)
            except Exception as exc:
                # the command may have reached the printer even though its state could not be read back:
                # it is recorded either way
                async with self.engine.begin() as c:
                    await c.execute(text('INSERT INTO pp_event (printer_id, kind, slot_label, data, at) VALUES (:p, :k, :l, :d, :t)'),
                                    {'p': printer_id, 'k': 'printer.light', 'l': None, 't': time.time(),
                                     'd': json.dumps({'light': 'chamber', 'requested': on, 'before': before,
                                                      'after': None, 'outcome': 'unconfirmed',
                                                      'error': type(exc).__name__, 'by': actor})})
                raise
            obs = self.latest.get(printer_id)
            if obs is not None:
                obs['lights'] = lights
            async with self.engine.begin() as c:
                await c.execute(text('INSERT INTO pp_event (printer_id, kind, slot_label, data, at) VALUES (:p, :k, :l, :d, :t)'),
                                {'p': printer_id, 'k': 'printer.light', 'l': None, 't': time.time(),
                                 'd': json.dumps({'light': 'chamber', 'requested': on, 'before': before,
                                                  'after': lights['chamber']['on'], 'by': actor})})
        return self.light_info({**printer}) | {'on': lights['chamber']['on'], 'level': lights['chamber']['level']}

    async def restart(self, printer_id: str) -> None:
        await self.stop_printer(printer_id)
        self.start([p for p in await self.printers() if p['id'] == printer_id])

    # -- polling --------------------------------------------------------------------
    def start(self, printers: list[dict]) -> None:
        for p in printers:
            if not p.get('enabled') or REGISTRY.get(p['adapter']) is None or REGISTRY[p['adapter']].status != 'implemented' \
                    or (p['adapter'] != 'manual' and not p.get('address')):
                continue
            if p['id'] in self.by_printer and not self.by_printer[p['id']].done():
                continue
            self.history.setdefault(p['id'], deque(maxlen=240))
            task = asyncio.create_task(self._loop(p), name=f'printport-poll-{p["id"]}')
            self.tasks.append(task)
            self.by_printer[p['id']] = task

    async def stop_printer(self, printer_id: str) -> None:
        task = self.by_printer.pop(printer_id, None)
        if task:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            self.tasks = [t for t in self.tasks if t is not task]
        self.latest.pop(printer_id, None)
        self.errors.pop(printer_id, None)

    async def stop(self) -> None:
        for t in self.tasks:
            t.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        self.tasks.clear()
        self.by_printer.clear()

    async def _loop(self, printer: dict) -> None:
        try:
            adapter = self.adapter_for(printer)
        except ValueError as exc:
            self.errors[printer['id']] = str(exc)[:120]
            return
        while True:
            try:
                await self.poll_once(printer, adapter)
                self.errors[printer['id']] = None
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.errors[printer['id']] = type(exc).__name__
                log.warning('poll failed printer=%s error=%s', printer['id'], type(exc).__name__)
            await asyncio.sleep(self.interval)

    async def poll_once(self, printer: dict, adapter) -> dict:
        obs = await adapter.observe()
        obs['observed_at'] = time.time()
        self.latest[printer['id']] = obs
        if obs.get('temperatures'):
            self.history.setdefault(printer['id'], deque(maxlen=240)).append(
                {'at': obs['observed_at'], 'temperatures': obs['temperatures']})
        await self.environment.load()
        async with self.engine.begin() as c:
            for feeder in obs.get('feeders', []):
                await self._upsert_feeder(c, printer['id'], feeder)
            for job in obs.get('jobs', []):
                if job.get('terminal'):
                    await self._record_job(c, printer['id'], job)
        try:                                        # separate transaction: environment history never blocks slots/jobs
            async with self.engine.begin() as c:
                await self.environment.observe(c, printer['id'], obs.get('feeders', []), obs['observed_at'])
        except Exception as exc:  # noqa: BLE001
            log.warning('environment not recorded printer=%s error=%s', printer['id'], type(exc).__name__)
        return obs

    async def _upsert_feeder(self, c, printer_id: str, feeder: dict) -> None:
        row = (await c.execute(text('SELECT id FROM pp_feeder WHERE printer_id = :p AND kind = :k AND unit_index = :u'),
                               {'p': printer_id, 'k': feeder['kind'], 'u': feeder.get('unit_index', 0)})).first()
        if row:
            fid = row[0]
        else:
            fid = _id()
            await c.execute(text('INSERT INTO pp_feeder (id, printer_id, kind, name, unit_index, capabilities, created_at) '
                                 'VALUES (:i, :p, :k, :n, :u, :cap, :t)'),
                            {'i': fid, 'p': printer_id, 'k': feeder['kind'], 'n': feeder.get('name') or feeder['kind'],
                             'u': feeder.get('unit_index', 0), 'cap': '{}', 't': time.time()})
        for pos, slot in enumerate(feeder.get('slots', [])):
            label = slot.get('label')
            if not isinstance(label, str):
                continue
            row = (await c.execute(text('SELECT id FROM pp_slot WHERE feeder_id = :f AND label = :l'),
                                   {'f': fid, 'l': label})).first()
            if row:
                sid = row[0]
            else:
                sid = _id()
                await c.execute(text('INSERT INTO pp_slot (id, feeder_id, label, position) VALUES (:i, :f, :l, :p)'),
                                {'i': sid, 'f': fid, 'l': label, 'p': pos})
            await self._slot_state(c, printer_id, sid, label, slot, feeder.get('connected', True))

    async def _slot_state(self, c, printer_id: str, slot_id: str, label: str, slot: dict, connected: bool) -> None:
        """Track slot identity (material code, colour, empty) and record changes.

        Tag payloads are never part of the identity (they can carry device identifiers).
        Disconnected or unknown readings never count as a change."""
        state = slot.get('state')
        if not connected or state in ('disconnected', 'unknown', None):
            return
        identity = '|'.join(str(x) for x in (slot.get('material_code') or '', (slot.get('color') or '').lower(),
                                             'empty' if state == 'empty' else 'loaded'))
        now = time.time()
        obs = json.dumps({k: slot.get(k) for k in ('state', 'material', 'material_code', 'color', 'remaining_mm',
                                                   'length_source', 'presence', 'sensor')})
        prev = (await c.execute(text('SELECT identity FROM pp_slot_state WHERE slot_id = :s'), {'s': slot_id})).first()
        legacy = slot.get('legacy_state')
        if prev is not None and prev[0] != identity and legacy in ('empty', 'loaded'):
            # The occupancy rule changed (dev.10: CFS length 0 no longer means empty). A reading that the old rule
            # gave the stored identity is not a physical change, so it updates silently instead of flagging review.
            old = '|'.join(str(x) for x in (slot.get('material_code') or '', (slot.get('color') or '').lower(), legacy))
            if prev[0] == old:
                prev = (identity,)
        if prev is None:
            await c.execute(text('INSERT INTO pp_slot_state (slot_id, identity, observation, observed_at) '
                                 'VALUES (:s, :i, :o, :t)'), {'s': slot_id, 'i': identity, 'o': obs, 't': now})
            return
        if prev[0] == identity:
            await c.execute(text('UPDATE pp_slot_state SET identity = :i, observation = :o, observed_at = :t '
                                 'WHERE slot_id = :s'), {'s': slot_id, 'i': identity, 'o': obs, 't': now})
            return
        await c.execute(text('UPDATE pp_slot_state SET identity = :i, observation = :o, observed_at = :t, '
                             'changed_at = :t, acknowledged_at = NULL WHERE slot_id = :s'),
                        {'s': slot_id, 'i': identity, 'o': obs, 't': now})
        await c.execute(text('INSERT INTO pp_event (printer_id, kind, slot_label, data, at) VALUES (:p, :k, :l, :d, :t)'),
                        {'p': printer_id, 'k': 'slot.changed', 'l': label,
                         'd': json.dumps({'from': prev[0], 'to': identity}), 't': now})

    async def _record_job(self, c, printer_id: str, job: dict) -> bool:
        try:
            async with c.begin_nested():
                await c.execute(text(
                    'INSERT INTO pp_print_job (printer_id, external_id, filename, status, started_at, finished_at, '
                    'duration_s, filament_used_mm, source, data, created_at) VALUES '
                    '(:p, :e, :f, :s, :st, :fi, :d, :u, :src, :data, :t)'),
                    {'p': printer_id, 'e': job['external_id'], 'f': job.get('filename'), 's': job.get('status'),
                     'st': job.get('started_at'), 'fi': job.get('finished_at'), 'd': job.get('duration_s'),
                     'u': job.get('filament_used_mm'), 'src': 'adapter', 'data': '{}', 't': time.time()})
            return True
        except IntegrityError:
            return False   # already recorded: polling is idempotent

    def fresh(self, printer_id: str) -> bool:
        obs = self.latest.get(printer_id)
        return bool(obs) and self.errors.get(printer_id) is None and time.time() - obs.get('observed_at', 0) <= self.interval * 3

    def environment_readings(self, printer_id: str) -> list[dict]:
        obs = self.latest.get(printer_id) or {}
        return self.environment.readings(printer_id, obs.get('feeders'), obs.get('observed_at'), self.fresh(printer_id))

    def snapshot(self) -> dict:
        return {pid: {'observation': self.latest.get(pid), 'error': self.errors.get(pid),
                      'history_samples': len(self.history.get(pid, ()))} for pid in set(self.latest) | set(self.errors)}
