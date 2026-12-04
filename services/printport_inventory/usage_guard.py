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

import json
import math
import re
import secrets

from fastapi.responses import JSONResponse

from services.printport_inventory import accounting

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


def _spool_numbers(conn, spool_id: int):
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
    return float(used or 0), _num(initial) if initial is not None else _num(f_weight), \
        _num(spool_w) if spool_w is not None else _num(f_spool_w)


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
    principal = _principal(scope)
    manual = _manual(principal)
    actor = principal.get('sub')

    if patch:
        weight_fields = {k for k in ('used_weight', 'remaining_weight') if k in body}
        if not weight_fields:
            await v1_app(scope, _replay(raw), send)   # ordinary edit: unchanged behaviour
            return True
        if not manual:
            await JSONResponse({'message': 'Weight changes from integrations must use /use and are recorded as '
                                           'proposals; automatic deductions are disabled.'},
                               status_code=403)(scope, receive, send)
            return True

    def work(conn):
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
        used, initial, spool_w = _spool_numbers(conn, spool_id)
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
    basis = sorted(set(rest) & {'initial_weight', 'spool_weight', 'filament_id'})
    if basis:
        # The weight is computed from these values, and the other fields are saved by a separate transaction: a
        # change to both in one request could save the fields and then fail the weight. Refused before anything
        # is written; send the two changes as separate requests.
        await JSONResponse({'message': f'Change {", ".join(basis)} and the used or remaining weight in separate '
                                       'requests.'}, status_code=400)(scope, receive, send)
        return True
    if rest:
        # A PATCH with a weight and other fields applies completely or not at all: the weight is checked first
        # (a dry run, rolled back), then the other fields are saved, and only if they were accepted is the weight
        # recorded. A refused field leaves the used weight untouched.
        try:
            async with engine.connect() as conn:
                await conn.run_sync(work)
                await conn.rollback()
        except accounting.AccountingError as exc:
            await JSONResponse({'message': exc.message}, status_code=exc.status)(scope, receive, send)
            return True
        answer: list[dict] = []

        async def capture(message):
            answer.append(message)
        await v1_app(scope, _replay(json.dumps(rest).encode()), capture)
        status = next((m.get('status') for m in answer if m['type'] == 'http.response.start'), 500)
        if status >= 300:
            for message in answer:
                await send(message)
            return True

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
