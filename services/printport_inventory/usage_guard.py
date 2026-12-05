"""Route Spoolman-compatible consumption calls through Printport's accounting.

Spoolman clients change consumption three ways; none may bypass the ledger:

* ``PUT /spool/{id}/use``      {use_weight | use_length}
* ``PUT /spool/{id}/measure``  {weight}   (gross weight on a scale)
* ``PATCH /spool/{id}``        with used_weight / remaining_weight

Who asked decides what happens:

* a signed-in person, or a token with the ``usage:manual`` scope, is an explicitly
  requested manual change: it is recorded as a ``pp_usage_event`` (kind manual or
  correction, unique event id, optional ``Idempotency-Key``) and applied in the same
  transaction as the spool update;
* any other token is treated as an automated printer deduction: it is recorded as a
  *proposed* ``print`` event (source ``printer``) and nothing is deducted. The client
  receives 202 with the proposal. Automatic deductions stay disabled.
"""
from __future__ import annotations

import asyncio
import json
import math
import re
import secrets

from fastapi.responses import JSONResponse

from services.printport_inventory import accounting
from services.printport_inventory.core.exceptions import UpdateRefused

# Any path segment: the router accepts every spelling its integer validation does ('+5', '0005', '1_000', '5.0',
# ten digits ...), so the guard takes the whole segment and parses it the same way (_spool_id).
USE_RE = re.compile(r'^/spool/([^/]+)/(use|measure)/?$')
SPOOL_RE = re.compile(r'^/spool/([^/]+)/?$')
MAX_BODY = 65536


def _spool_id(segment: str) -> int | None:
    """The spool ID exactly as the router's integer path parameter reads it, or None."""
    from pydantic import TypeAdapter, ValidationError
    try:
        return TypeAdapter(int).validate_python(segment)
    except ValidationError:
        return None


def _path(scope) -> str:
    path = scope.get('path', '')
    root = scope.get('root_path', '')
    if root and path.startswith(root):
        path = path[len(root):]
    return path


async def _read(receive) -> bytes:
    body = bytearray()
    while True:
        msg = await receive()
        if msg['type'] != 'http.request':
            break
        body.extend(msg.get('body', b''))
        if len(body) > MAX_BODY:
            raise ValueError('Request too large')
        if not msg.get('more_body'):
            break
    return bytes(body)


def _replay(body: bytes):
    sent = False

    async def receive():
        nonlocal sent
        if not sent:
            sent = True
            return {'type': 'http.request', 'body': body, 'more_body': False}
        return {'type': 'http.disconnect'}
    return receive


def _principal(scope) -> dict:
    return (scope.get('state') or {}).get('user') or {}


def _manual(principal: dict) -> bool:
    sub = principal.get('sub') or ''
    if not sub:
        return False
    if not sub.startswith('token:'):
        return True                     # a signed-in person
    return 'usage:manual' in (principal.get('scopes') or [])


def _uid(scope, prefix: str) -> str:
    headers = {k.decode('latin-1').lower(): v.decode('latin-1') for k, v in scope.get('headers', [])}
    key = headers.get('idempotency-key', '').strip()
    if key and accounting.UID_RE.match(f'{prefix}:{key}'[:128]):
        return f'{prefix}:{key}'[:128]
    return f'{prefix}:{secrets.token_hex(12)}'


def _num(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None                         # 1e309 parses as infinity: never a weight
    return float(value)


def _lax_weight(value) -> float | None:
    """A weight as the spool PATCH model reads it (lax: ``1200`` or ``"1200"``); None stays None."""
    from pydantic import TypeAdapter, ValidationError
    if value is None:
        return None
    try:
        number = None if isinstance(value, bool) else TypeAdapter(float).validate_python(value)
    except ValidationError:
        number = None
    if number is None or not math.isfinite(number) or number < 0:
        raise accounting.AccountingError(400, 'Invalid weight')   # the spool model's weights are all >= 0
    return number


def _int_like(value) -> int | None:
    """An ID as the spool PATCH model reads it (lax: ``7`` or ``"7"``), or None."""
    from pydantic import TypeAdapter, ValidationError
    if isinstance(value, bool):
        return None
    try:
        return TypeAdapter(int).validate_python(value)
    except ValidationError:
        return None


def _spool_numbers(conn, spool_id: int, change: dict | None = None):
    """(used, initial, spool weight) of a spool; with ``change``, as they will be once that PATCH's own
    initial_weight / spool_weight / filament_id are saved (the dry run of a combined edit)."""
    from sqlalchemy import text
    # Take the spool's write lock before reading its balance (a row lock on PostgreSQL, the database write lock
    # on SQLite), so two concurrent corrections cannot both compute their delta from the same used weight.
    conn.execute(text('UPDATE spool SET used_weight = used_weight WHERE id = :s'), {'s': spool_id})
    row = conn.execute(text('SELECT s.used_weight, s.initial_weight, s.spool_weight, f.weight, f.spool_weight '
                            'FROM spool s JOIN filament f ON f.id = s.filament_id WHERE s.id = :s'),
                       {'s': spool_id}).first()
    if not row:
        raise accounting.AccountingError(404, 'Spool not found')
    used, initial, spool_w, f_weight, f_spool_w = row
    change = change or {}
    if 'filament_id' in change:
        fid = _int_like(change['filament_id'])
        other = conn.execute(text('SELECT weight, spool_weight FROM filament WHERE id = :f'),
                             {'f': fid}).first() if fid is not None else None
        if other is None:
            raise accounting.AccountingError(400, 'Unknown filament')
        f_weight, f_spool_w = other
    if 'initial_weight' in change:
        initial = _lax_weight(change['initial_weight'])
    if 'spool_weight' in change:
        spool_w = _lax_weight(change['spool_weight'])
    return float(used or 0), _num(initial) if initial is not None else _num(f_weight), \
        _num(spool_w) if spool_w is not None else _num(f_spool_w)


_SPOOL_LOCKS: dict[int, asyncio.Lock] = {}


def _spool_lock(spool_id: int) -> asyncio.Lock:
    return _SPOOL_LOCKS.setdefault(spool_id, asyncio.Lock())


async def intercept(scope, receive, send, engine, v1_app) -> bool:
    """Handle consumption-changing requests. Returns True when the request was answered."""
    if scope['type'] != 'http' or scope['method'] not in ('PUT', 'PATCH'):
        return False
    path = _path(scope)
    use = USE_RE.match(path) if scope['method'] == 'PUT' else None
    patch = SPOOL_RE.match(path) if scope['method'] == 'PATCH' else None
    if not use and not patch:
        return False
    try:
        raw = await _read(receive)
        body = json.loads(raw or b'{}')
        if not isinstance(body, dict):
            raise ValueError
    except ValueError:
        await JSONResponse({'message': 'Invalid request body'}, status_code=400)(scope, receive, send)
        return True
    spool_id = _spool_id((use or patch).group(1))
    if spool_id is None:
        await JSONResponse({'message': 'Invalid spool ID'}, status_code=422)(scope, receive, send)
        return True
    # Every spool write through this guard (weights, combined edits, ordinary edits, use and measure) runs one at a
    # time per spool, so a combined edit's dry run, saved fields and weight correction see no interleaved change.
    # One Printport process per database is the supported deployment (UPGRADE.md).
    async def locked() -> bool:
        principal = _principal(scope)
        manual = _manual(principal)
        actor = principal.get('sub')

        if patch:
            weight_fields = {k for k in ('used_weight', 'remaining_weight') if k in body}
            if not weight_fields:
                await v1_app(scope, _replay(raw), send)   # ordinary edit: unchanged behaviour
                return True
            # Checked here, before any dry run, correction or ledger entry: the spool model's own limits (one of
            # the two, finite, >= 0), which the inventory app never sees because the guard takes the weight out.
            if len(weight_fields) > 1:
                await JSONResponse({'message': 'Only specify either remaining_weight or used_weight.'},
                                   status_code=400)(scope, receive, send)
                return True
            requested = _num(body[next(iter(weight_fields))])
            if requested is None or requested < 0:
                await JSONResponse({'message': 'Invalid weight'}, status_code=400)(scope, receive, send)
                return True
            if not manual:
                await JSONResponse({'message': 'Weight changes from integrations must use /use and are recorded as '
                                               'proposals; automatic deductions are disabled.'},
                                   status_code=403)(scope, receive, send)
                return True

        def work(conn, change=None):
            if use and use.group(2) == 'use':
                w, length = _num(body.get('use_weight')), _num(body.get('use_length'))
                if (w is None) == (length is None):
                    raise accounting.AccountingError(400, 'Give exactly one of use_weight or use_length')
                if manual:
                    ev = accounting.record(conn, event_uid=_uid(scope, 'manual'), spool_id=spool_id, kind='manual',
                                           source='person' if not actor.startswith('token:') else 'api-manual',
                                           weight_g=w, length_mm=length, actor=actor, data={'via': 'api/v1 use'})
                    return accounting.apply(conn, ev['event_uid'], actor=actor)
                return accounting.record(conn, event_uid=_uid(scope, 'auto'), spool_id=spool_id, kind='print',
                                         source='printer', weight_g=w, length_mm=length, actor=actor,
                                         data={'via': 'api/v1 use'})
            used, initial, spool_w = _spool_numbers(conn, spool_id, change)
            if use:   # measure: gross weight on a scale
                gross = _num(body.get('weight'))
                if gross is None or gross < 0:
                    raise accounting.AccountingError(400, 'Invalid weight')
                if initial is None:
                    raise accounting.AccountingError(400, 'Spool has no initial weight; cannot measure')
                target = initial - (gross - (spool_w or 0))
                via = 'api/v1 measure'
            elif 'used_weight' in body:
                target, via = _num(body['used_weight']), 'api/v1 patch used_weight'
            else:
                remaining = _num(body['remaining_weight'])
                if initial is None or remaining is None:
                    raise accounting.AccountingError(400, 'Spool has no initial weight; cannot set remaining weight')
                target, via = initial - remaining, 'api/v1 patch remaining_weight'
            if target is None:
                raise accounting.AccountingError(400, 'Invalid weight')
            target = max(0.0, target)
            delta = round(target - used, 6)
            if not manual:
                return accounting.record(conn, event_uid=_uid(scope, 'auto'), spool_id=spool_id, kind='correction',
                                         source='printer', weight_g=delta, actor=actor, data={'via': via})
            if delta == 0:
                return None
            ev = accounting.record(conn, event_uid=_uid(scope, 'correction'), spool_id=spool_id, kind='correction',
                                   source='person' if not actor.startswith('token:') else 'api-manual',
                                   weight_g=delta, actor=actor, data={'via': via, 'from': used, 'to': target})
            return accounting.apply(conn, ev['event_uid'], actor=actor)

        rest = {k: v for k, v in body.items() if k not in ('used_weight', 'remaining_weight')} if patch else {}
        if rest:
            # A PATCH with a weight and other fields applies completely or not at all. A dry run (rolled back) answers
            # an impossible weight before the inventory app is called; the real correction then runs in the update's
            # own transaction (below).
            try:
                async with engine.connect() as conn:
                    await conn.run_sync(work, {k: rest[k] for k in ('initial_weight', 'spool_weight', 'filament_id')
                                               if k in rest})
                    await conn.rollback()
            except accounting.AccountingError as exc:
                await JSONResponse({'message': exc.message}, status_code=exc.status)(scope, receive, send)
                return True
            # The weight correction runs inside the inventory's own update transaction, after the other fields
            # (and extra fields) are flushed: they commit together, or a refusal rolls all of it back.
            outcome: dict = {}

            async def before_commit(session):
                def run(sync_session):
                    try:
                        outcome['event'] = work(sync_session.connection())
                    except accounting.AccountingError as exc:
                        raise UpdateRefused(exc.status, exc.message) from exc
                await session.run_sync(run)
            inner = dict(scope, state={**(scope.get('state') or {}), 'printport_spool_before_commit': before_commit})
            answer: list[dict] = []

            async def capture(message):
                answer.append(message)
            await v1_app(inner, _replay(json.dumps(rest).encode()), capture)
            status = next((m.get('status') for m in answer if m['type'] == 'http.response.start'), 500)
            if status >= 300:
                for message in answer:
                    await send(message)
                return True
            event = outcome.get('event')
        else:
            try:
                async with engine.begin() as conn:
                    event = await conn.run_sync(work)
            except accounting.AccountingError as exc:
                await JSONResponse({'message': exc.message}, status_code=exc.status)(scope, receive, send)
                return True

        if event is not None and event.get('state') == 'proposed':
            await JSONResponse({'message': 'Recorded as a proposed automatic deduction. Automatic deductions are disabled; '
                                           'a person must confirm it in Printport.',
                                'event_uid': event['event_uid'], 'state': 'proposed'}, status_code=202)(scope, receive, send)
            return True

        # Answer like Spoolman: the updated spool.
        get_scope = dict(scope, method='GET', path=scope['path'].rsplit('/use', 1)[0].rsplit('/measure', 1)[0],
                         raw_path=None, query_string=b'')
        get_scope['headers'] = [(k, v) for k, v in scope.get('headers', []) if k.lower() not in (b'content-length', b'content-type')]
        await v1_app(get_scope, _replay(b''), send)
        return True

    async with _spool_lock(spool_id):
        return await locked()
