"""Production Spoolman writes: registration and editing with integrity safeguards.

Spoolman is the inventory of record. Printport only:
  * resolves or creates a vendor and filament, then creates N spools;
  * edits explicit spool/filament fields with optimistic concurrency;
  * archives spools (never deletes).

Integrity rules
  * Every registration carries a client request id. A journal row in the
    Printport store records progress (filament id, created spool ids), so a
    retry resumes instead of duplicating.
  * If a spool POST may have reached Spoolman but no response arrived, the
    journal is marked ``uncertain``. On retry, spools of that filament
    registered since the request began and not claimed by any journal are
    adopted before more are created.
  * Edits name the values the user saw (``expected``); a mismatch with the
    current Spoolman value returns 409 instead of overwriting someone else.
  * No automatic deductions: usage endpoints are never called.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import math
import re
import time
from datetime import datetime, timezone
from typing import Any

import httpx

from services.printport.store import Store

HEX_RE = re.compile(r'^[0-9A-Fa-f]{6}([0-9A-Fa-f]{2})?$')
MAX_QUANTITY = 20


class SpoolmanWriteError(RuntimeError):
    def __init__(self, status: int, message: str, detail: Any = None):
        super().__init__(message)
        self.status = status
        self.detail = detail


MARKER = 'printport_request'     # spool extra field: "<request id>:<item index>"


class Uncertain(SpoolmanWriteError):
    """The request may have been applied; the outcome is unknown."""


# -- validation -------------------------------------------------------------------
def _text(value, field, maximum=120, required=False):
    if value is None or value == '':
        if required:
            raise SpoolmanWriteError(400, f'{field} is required')
        return None
    if not isinstance(value, str) or len(value) > maximum or any(ord(c) < 32 for c in value):
        raise SpoolmanWriteError(400, f'Invalid {field}')
    return value.strip()


def _num(value, field, low, high, required=False):
    if value is None or value == '':
        if required:
            raise SpoolmanWriteError(400, f'{field} is required')
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or not low <= value <= high:
        raise SpoolmanWriteError(400, f'Invalid {field}')
    return value


def _hex(value, field):
    if value in (None, ''):
        return None
    if not isinstance(value, str) or not HEX_RE.match(value.lstrip('#')):
        raise SpoolmanWriteError(400, f'Invalid {field}')
    return value.lstrip('#').upper()


def _bool(value, field):
    if not isinstance(value, bool):
        raise SpoolmanWriteError(400, f'Invalid {field}')
    return value


def _id(value, field):
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise SpoolmanWriteError(400, f'Invalid {field}')
    return value


FILAMENT_RULES = {
    'name': lambda v: _text(v, 'filament name', 120),
    'material': lambda v: _text(v, 'material', 40),
    'color_hex': lambda v: _hex(v, 'color'),
    'diameter': lambda v: _num(v, 'diameter', 0.5, 5),
    'density': lambda v: _num(v, 'density', 0.5, 5),
    'weight': lambda v: _num(v, 'net weight', 1, 20000),
    'spool_weight': lambda v: _num(v, 'empty spool weight', 0, 5000),
    'settings_extruder_temp': lambda v: _num(v, 'nozzle temperature', 100, 500),
    'settings_bed_temp': lambda v: _num(v, 'bed temperature', 0, 200),
    'article_number': lambda v: _text(v, 'article number', 64),
    'comment': lambda v: _text(v, 'comment', 1000),
    'price': lambda v: _num(v, 'price', 0, 100000),
}

SPOOL_RULES = {
    'location': lambda v: _text(v, 'location', 64),
    'lot_nr': lambda v: _text(v, 'lot number', 64),
    'comment': lambda v: _text(v, 'comment', 1000),
    'price': lambda v: _num(v, 'price', 0, 100000),
    'initial_weight': lambda v: _num(v, 'initial weight', 0, 20000),
    'spool_weight': lambda v: _num(v, 'empty spool weight', 0, 5000),
    'remaining_weight': lambda v: _num(v, 'remaining weight', 0, 20000),
    'archived': lambda v: _bool(v, 'archived'),
    'filament_id': lambda v: _id(v, 'filament'),
}


def _clean(values: dict, rules: dict, kind: str) -> dict:
    if not isinstance(values, dict):
        raise SpoolmanWriteError(400, f'Invalid {kind}')
    unknown = set(values) - set(rules)
    if unknown:
        raise SpoolmanWriteError(400, f'Unsupported {kind} fields: {", ".join(sorted(unknown))}')
    return {k: rules[k](v) for k, v in values.items()}


def validate_registration(body: Any) -> dict:
    if not isinstance(body, dict):
        raise SpoolmanWriteError(400, 'Invalid registration')
    request_id = body.get('request_id')
    if not isinstance(request_id, str) or not re.fullmatch(r'[A-Za-z0-9-]{16,64}', request_id):
        raise SpoolmanWriteError(400, 'A request id is required')
    quantity = body.get('quantity', 1)
    if isinstance(quantity, bool) or not isinstance(quantity, int) or not 1 <= quantity <= MAX_QUANTITY:
        raise SpoolmanWriteError(400, f'Quantity must be 1–{MAX_QUANTITY}')
    filament_in = body.get('filament')
    if not isinstance(filament_in, dict):
        raise SpoolmanWriteError(400, 'Filament details are required')
    existing = filament_in.get('existing_id')
    if existing is not None:
        if isinstance(existing, bool) or not isinstance(existing, int) or existing <= 0 or len(filament_in) != 1:
            raise SpoolmanWriteError(400, 'Invalid existing filament')
        filament = {'existing_id': existing}
    else:
        vendor = _text(filament_in.get('vendor'), 'manufacturer', 80, required=True)
        rest = {k: v for k, v in filament_in.items() if k not in ('vendor', 'multi_color_hexes')}
        filament = _clean(rest, FILAMENT_RULES, 'filament')
        if not filament.get('name') or not filament.get('material'):
            raise SpoolmanWriteError(400, 'Filament name and material are required')
        filament.setdefault('diameter', 1.75)
        filament.setdefault('density', 1.24)
        hexes = filament_in.get('multi_color_hexes')
        if hexes:
            if not isinstance(hexes, list) or not 2 <= len(hexes) <= 8 or not all(isinstance(x, str) and x.strip() for x in hexes):
                raise SpoolmanWriteError(400, 'Invalid multi-colour list')
            filament['multi_color_hexes'] = ','.join(_hex(h, 'colour') for h in hexes)
            filament['multi_color_direction'] = 'coaxial'
        filament['vendor'] = vendor
    spool = _clean(body.get('spool') or {}, {k: SPOOL_RULES[k] for k in
                   ('location', 'lot_nr', 'comment', 'price', 'initial_weight', 'spool_weight')}, 'spool')
    barcode = body.get('barcode')
    if barcode not in (None, '') and (not isinstance(barcode, str) or not re.fullmatch(r'[0-9A-Za-z._:/+-]{4,128}', barcode)):
        raise SpoolmanWriteError(400, 'Invalid barcode')
    return {'request_id': request_id, 'quantity': quantity, 'filament': filament, 'spool': spool,
            'barcode': barcode or None, 'product_id': body.get('product_id') if isinstance(body.get('product_id'), str) else None}


def _norm(text):
    return re.sub(r'\s+', ' ', (text or '').strip()).casefold()


def _same(a, b):
    if isinstance(a, (int, float)) and isinstance(b, (int, float)) and not isinstance(a, bool):
        return math.isclose(a, b, rel_tol=1e-9, abs_tol=1e-6)
    if isinstance(a, str) and isinstance(b, str):
        return a.strip().lstrip('#').upper() == b.strip().lstrip('#').upper() if HEX_RE.match(a.lstrip('#')) else a == b
    return a == b if not (a in (None, '') and b in (None, '')) else True


def _hexes(value) -> tuple:
    """Multi-colour variants compared as normalised colour lists."""
    return tuple(h.strip().upper().lstrip('#') for h in str(value or '').split(',') if h.strip())


def _parse_time(value) -> float | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.timestamp()


class SpoolmanWriter:
    def __init__(self, base_url: str, client: httpx.AsyncClient, store: Store):
        self._marker_ok = False
        self.base = base_url.rstrip('/') + '/api/v1'
        self.client = client
        self.store = store
        self.lock = asyncio.Lock()

    # -- HTTP primitives ------------------------------------------------------------
    async def _get(self, path):
        try:
            r = await self.client.get(self.base + path, follow_redirects=False)
        except httpx.HTTPError as exc:
            raise SpoolmanWriteError(503, 'Inventory database unavailable') from exc
        if r.status_code == 404:
            raise SpoolmanWriteError(404, 'Not found in the inventory')
        if r.status_code != 200:
            raise SpoolmanWriteError(502, 'Inventory error')
        try:
            data = r.json()
        except ValueError as exc:
            raise SpoolmanWriteError(502, 'The inventory answered without readable data') from exc
        # A record (/kind/<id>) is an object with its integer id; anything else read here is a list of objects. Any
        # other shape is a malformed reply, refused here and never a TypeError further on.
        if path.split('?', 1)[0].rstrip('/').rsplit('/', 1)[-1].isdigit():
            if not (isinstance(data, dict) and isinstance(data.get('id'), int) and not isinstance(data.get('id'), bool)):
                raise SpoolmanWriteError(502, 'The inventory answered without the record')
        elif not (isinstance(data, list) and all(isinstance(row, dict) for row in data)):
            raise SpoolmanWriteError(502, 'The inventory answered without a list')
        elif '/field/' not in path and not all(isinstance(row.get('id'), int) and not isinstance(row.get('id'), bool)
                                               for row in data):
            # every record in a vendor/filament/spool list carries its integer id (field definitions have keys)
            raise SpoolmanWriteError(502, 'The inventory answered with a record without its id')
        # Nested records (a filament's vendor, a spool's filament and its vendor) are objects or absent.
        for row in (data if isinstance(data, list) else [data]):
            for nested in (row, row.get('filament') if isinstance(row.get('filament'), dict) else {}):
                if any(nested.get(k) is not None and not isinstance(nested.get(k), dict) for k in ('vendor', 'filament')):
                    raise SpoolmanWriteError(502, 'The inventory answered with a malformed nested record')
        return data

    async def _send(self, method, path, body):
        try:
            r = await self.client.request(method, self.base + path, json=body, follow_redirects=False)
        except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
            raise SpoolmanWriteError(503, 'Inventory database unavailable; nothing was changed') from exc
        except httpx.HTTPError as exc:
            # Sent but no reliable answer: the write may have been applied.
            raise Uncertain(504, 'Spoolman did not confirm the change') from exc
        if r.status_code >= 500:
            raise Uncertain(502, 'Spoolman failed while applying the change')
        if r.status_code >= 400:
            detail = None
            try:
                detail = r.json().get('message') or r.json().get('detail')
            except ValueError:
                pass
            raise SpoolmanWriteError(422 if r.status_code == 422 else 400, 'Spoolman rejected the change', str(detail)[:300] if detail else None)
        if r.status_code >= 300:
            raise SpoolmanWriteError(502, 'The inventory redirected the change; nothing is assumed to be saved')
        try:
            data = r.json()
        except ValueError as exc:
            raise Uncertain(502, 'The inventory answered without a readable confirmation') from exc
        if method == 'POST' and not (isinstance(data, dict) and isinstance(data.get('id'), int)) and '/field/' not in path:
            raise Uncertain(502, 'The inventory answered without the new record')
        return data

    # -- registration ---------------------------------------------------------------
    async def resolve_vendor(self, name: str) -> int:
        for vendor in await self._get('/vendor'):
            if _norm(vendor.get('name')) == _norm(name):
                return vendor['id']
        created = await self._send('POST', '/vendor', {'name': name})
        self.store.audit(None, 'spoolman.vendor.create', created['id'], {'name': name})
        return created['id']

    async def resolve_filament(self, filament: dict, actor: str | None) -> tuple[int, bool]:
        if 'existing_id' in filament:
            row = await self._get(f'/filament/{filament["existing_id"]}')
            return row['id'], False
        vendor_id = await self.resolve_vendor(filament['vendor'])
        want = {k: v for k, v in filament.items() if k != 'vendor'}
        for row in await self._get('/filament'):
            if (row.get('vendor') or {}).get('id') == vendor_id and _norm(row.get('name')) == _norm(want['name']) \
                    and _norm(row.get('material')) == _norm(want['material']) \
                    and (row.get('color_hex') or '').upper() == (want.get('color_hex') or '').upper() \
                    and _hexes(row.get('multi_color_hexes')) == _hexes(want.get('multi_color_hexes')) \
                    and (row.get('multi_color_direction') or None) == (want.get('multi_color_direction') or None) \
                    and _same(row.get('diameter'), want['diameter']):
                return row['id'], False
        created = await self._send('POST', '/filament', {**{k: v for k, v in want.items() if v is not None}, 'vendor_id': vendor_id})
        self.store.audit(actor, 'spoolman.filament.create', created['id'], {'name': want['name']})
        return created['id'], True

    async def register(self, body: Any, actor: str | None) -> dict:
        reg = validate_registration(body)
        digest = hashlib.sha256(json.dumps({k: v for k, v in reg.items() if k != 'request_id'},
                                           sort_keys=True).encode()).hexdigest()
        async with self.lock:
            journal = self.store.one('SELECT * FROM registrations WHERE request_id=?', (reg['request_id'],))
            if journal and journal['payload'].get('digest') != digest:
                raise SpoolmanWriteError(409, 'This request id was already used for different details')
            if journal and journal['status'] == 'complete':
                return self._result(journal, replayed=True)
            if not journal:
                with self.store.tx() as db:
                    db.execute('INSERT INTO registrations (request_id, status, quantity, payload, actor, created_at, updated_at) '
                               'VALUES (?,?,?,?,?,?,?)', (reg['request_id'], 'pending', reg['quantity'],
                               json.dumps({'digest': digest, 'registration': reg}), actor, time.time(), time.time()))
                journal = self.store.one('SELECT * FROM registrations WHERE request_id=?', (reg['request_id'],))
            try:
                return await self._advance(journal, reg, actor)
            except SpoolmanWriteError as exc:
                # an earlier attempt whose outcome is still open stays 'uncertain' (so the next retry adopts its
                # spools instead of creating more), even when this attempt failed with a definite error
                unresolved = (journal or {}).get('status') in ('uncertain', 'creating')
                status = 'uncertain' if isinstance(exc, Uncertain) or unresolved else 'failed'
                self._journal(reg['request_id'], status=status, error=str(exc))
                raise

    def _journal(self, request_id, **values):
        values['updated_at'] = time.time()
        if 'spoolman_spool_ids' in values:
            values['spoolman_spool_ids'] = json.dumps(values['spoolman_spool_ids'])
        sets = ','.join(f'{k}=?' for k in values)
        with self.store.tx() as db:
            db.execute(f'UPDATE registrations SET {sets} WHERE request_id=?', [*values.values(), request_id])

    async def _advance(self, journal, reg, actor):
        request_id = reg['request_id']
        filament_id = journal.get('spoolman_filament_id')
        if not filament_id:
            filament_id, _created = await self.resolve_filament(reg['filament'], actor)
            self._journal(request_id, spoolman_filament_id=filament_id, status='filament_resolved', error=None)
        created: list[int] = list(journal.get('spoolman_spool_ids') or [])
        marker = await self._marker_ready()
        if journal['status'] in ('uncertain', 'creating') and len(created) < reg['quantity']:
            if not marker:
                # No durable marker: spools an earlier attempt may have created cannot be told apart from
                # anyone else's, so nothing is guessed and nothing more is created.
                raise Uncertain(409, 'An earlier attempt may already have created these spools. Check the inventory, '
                                     'then register the remaining spools again.')
            created = await self._adopt(filament_id, request_id, created, reg['quantity'])
            self._journal(request_id, spoolman_spool_ids=created)
        spool_body = {k: v for k, v in reg['spool'].items() if v is not None}
        while len(created) < reg['quantity']:
            self._journal(request_id, status='creating')
            item = {**spool_body, 'filament_id': filament_id}
            if marker:
                item['extra'] = {**(item.get('extra') or {}), MARKER: json.dumps(f'{request_id}:{len(created)}')}
            row = await self._send('POST', '/spool', item)
            created.append(row['id'])
            self._journal(request_id, spoolman_spool_ids=created)
        if marker:
            # a POST that timed out may still commit later: more marked spools than requested is reported
            marked = [s for s, _ in await self._marked(filament_id, request_id)]
            extra = sorted(set(marked) - set(created))
            if extra:
                raise Uncertain(409, f'Spools {", ".join(map(str, extra))} were also created by this registration '
                                     '(an attempt whose answer was lost). Remove the duplicates in the inventory.')
        # Verify every spool exists and points to the resolved filament.
        for spool_id in created:
            row = await self._get(f'/spool/{spool_id}')
            if (row.get('filament') or {}).get('id') != filament_id:
                raise SpoolmanWriteError(409, f'Spool {spool_id} does not match the registered filament')
        self._local_product(reg, filament_id, actor)
        self._journal(request_id, status='complete', error=None)
        self.store.audit(actor, 'spoolman.register', request_id, {'filament_id': filament_id, 'spool_ids': created})
        return self._result(self.store.one('SELECT * FROM registrations WHERE request_id=?', (request_id,)))

    async def _marker_ready(self) -> bool:
        """The spool extra field that records which registration item created a spool (added once)."""
        if self._marker_ok:
            return True
        try:
            fields = await self._get('/field/spool')
            if not any(f.get('key') == MARKER for f in fields if isinstance(f, dict)):
                await self._send('POST', f'/field/spool/{MARKER}', {'name': 'Printport registration', 'field_type': 'text'})
        except SpoolmanWriteError:
            return False
        self._marker_ok = True
        return True

    async def _marked(self, filament_id, request_id) -> list[tuple[int, int]]:
        """(spool id, item index) of every spool carrying this registration's marker."""
        out = []
        for r in await self._get(f'/spool?filament.id={filament_id}'):
            try:
                value = json.loads((r.get('extra') or {}).get(MARKER) or 'null')
            except ValueError:
                continue
            if isinstance(value, str) and value.rsplit(':', 1)[0] == request_id:
                try:
                    out.append((r['id'], int(value.rsplit(':', 1)[1])))
                except ValueError:
                    continue
        return out

    async def _adopt(self, filament_id, request_id, claimed, quantity) -> list[int]:
        """Spools an earlier attempt of this registration created (their marker proves it), in item order."""
        by_item = {}
        for spool_id, item in sorted(await self._marked(filament_id, request_id)):
            by_item.setdefault(item, spool_id)
        out = list(claimed)
        for item in range(len(out), quantity):
            if item not in by_item:
                break
            out.append(by_item[item])
        adopted = out[len(claimed):]
        if adopted:
            self.store.audit(None, 'spoolman.register.adopt', request_id, {'spool_ids': adopted})
        return out

    def _local_product(self, reg, filament_id, actor):
        if getattr(self.store, 'filament_barcodes', False):
            # Native store: the filament is the product record; link the barcode to it.
            if reg.get('barcode'):
                try:
                    self.store.associate_filament_barcode(reg['barcode'], filament_id, 'registration', None, actor)
                except Exception:
                    self.store.audit(actor, 'barcode.conflict', reg['barcode'], {'filament_id': filament_id})
            return
        product = self.store.one('SELECT * FROM products WHERE spoolman_filament_id=?', (filament_id,))
        if not product:
            f = reg['filament']
            product = self.store.insert('products', {
                'manufacturer': f.get('vendor'), 'name': f.get('name'), 'material': f.get('material'),
                'color_hex': f.get('color_hex'), 'diameter': f.get('diameter'), 'density': f.get('density'),
                'nominal_weight': f.get('weight'), 'spool_weight': f.get('spool_weight'),
                'spoolman_filament_id': filament_id, 'provenance': {'source': 'registration'}}, actor)
        if reg.get('barcode'):
            try:
                self.store.associate_barcode(reg['barcode'], product['id'], 'registration', None, actor)
            except Exception:  # an existing different association is kept; registration still succeeded
                self.store.audit(actor, 'barcode.conflict', reg['barcode'], {'product_id': product['id']})

    @staticmethod
    def _result(journal, replayed=False):
        return {'request_id': journal['request_id'], 'status': journal['status'],
                'filament_id': journal['spoolman_filament_id'], 'spool_ids': journal['spoolman_spool_ids'] or [],
                'replayed': replayed}

    # -- edits ----------------------------------------------------------------------
    async def edit(self, kind: str, item_id: int, body: Any, actor: str | None) -> dict:
        if kind not in ('spool', 'filament'):
            raise SpoolmanWriteError(404, 'Unknown item')
        if not isinstance(body, dict) or not isinstance(body.get('changes'), dict) or not body['changes'] \
                or not isinstance(body.get('expected'), dict):
            raise SpoolmanWriteError(400, 'Changes and expected values are required')
        rules = SPOOL_RULES if kind == 'spool' else FILAMENT_RULES
        changes = _clean(body['changes'], rules, kind)
        if set(changes) - set(body['expected']):
            raise SpoolmanWriteError(400, 'Every changed field needs the value you started from')
        async with self.lock:
            current = await self._get(f'/{kind}/{item_id}')
            conflicts = {k: current.get(k) for k in changes if not _same(current.get(k), body['expected'][k])}
            if conflicts:
                raise SpoolmanWriteError(409, 'Changed by someone else since you opened it', conflicts)
            if kind == 'spool' and 'filament_id' in changes:
                await self._get(f'/filament/{changes["filament_id"]}')
            payload = {k: v for k, v in changes.items()}
            if kind == 'spool' and 'remaining_weight' in payload and payload['remaining_weight'] is None:
                payload.pop('remaining_weight')
            updated = await self._send('PATCH', f'/{kind}/{item_id}', payload)
            mismatched = [k for k, v in payload.items()
                          if k != 'remaining_weight' and not _same(updated.get(k), v)]
            if mismatched:
                raise SpoolmanWriteError(502, 'The inventory did not store every change', mismatched)
            self.store.audit(actor, f'spoolman.{kind}.edit', item_id,
                             {'fields': sorted(payload), 'before': {k: current.get(k) for k in payload}})
            return updated


__all__ = ['SpoolmanWriter', 'SpoolmanWriteError', 'Uncertain', 'validate_registration']
