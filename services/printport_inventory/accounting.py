"""Transactional consumption accounting on the native inventory.

Every change to a spool's used weight is a ``pp_usage_event`` with a durable,
unique ``event_uid``. The event row and the spool update commit in the same
transaction, so a duplicate, a retry after a lost response, a restart or a
concurrent submission can never deduct twice, and an interrupted transaction
leaves neither the event nor the deduction behind.

Automatic deductions (events whose source is a printer adapter) are recorded as
``proposed`` only. They are applied solely by an explicit person action, unless
the separately approved gate ``auto_deductions_enabled`` is passed as True,
which no deployment does today. Manual usage and corrections are explicit actions.

Weight semantics match Spoolman's use_weight_safe: used_weight never drops
below zero, and first_used/last_used are maintained.
"""
from __future__ import annotations

import datetime as dt
import json
import math
import re
import time

from sqlalchemy import text
from sqlalchemy.engine import Connection
from sqlalchemy.exc import IntegrityError

from services.printport_inventory import engine as eng
from services.printport_inventory.core.math import weight_from_length

UID_RE = re.compile(r'^[A-Za-z0-9._:/@#-]{8,128}$')
AUTOMATIC_SOURCES = {'printer', 'adapter'}
KINDS = {'print', 'manual', 'correction'}


class AccountingError(RuntimeError):
    """A refusal meant for the client: ``message`` is written for the person who made the request and never carries
    exception details or internal state."""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


def _event(conn: Connection, uid: str, lock: bool = False) -> dict | None:
    sql = 'SELECT * FROM pp_usage_event WHERE event_uid = :u'
    if lock and conn.dialect.name == 'postgresql':
        sql += ' FOR UPDATE'
    row = conn.execute(text(sql), {'u': uid}).mappings().first()
    if not row:
        return None
    out = dict(row)
    if isinstance(out.get('data'), str):
        out['data'] = json.loads(out['data'])
    return out


def _require_authority(conn: Connection) -> None:
    if eng.get_authority_sync(conn)['mode'] != 'printport':
        raise AccountingError(423, 'Inventory is not the record of authority; usage cannot be applied here')


def _weight(conn: Connection, spool_id: int, weight_g, length_mm) -> float:
    if weight_g is not None:
        return float(weight_g)
    row = conn.execute(text('SELECT f.diameter, f.density FROM spool s JOIN filament f ON f.id = s.filament_id '
                            'WHERE s.id = :s'), {'s': spool_id}).first()
    if not row:
        raise AccountingError(404, 'Spool not found')
    return weight_from_length(length=float(length_mm), diameter=row[0], density=row[1])


def record(conn: Connection, *, event_uid: str, spool_id: int, kind: str, source: str, weight_g=None,
           length_mm=None, job_id=None, actor=None, data=None) -> dict:
    """Record a usage event as proposed (idempotent on event_uid)."""
    if not isinstance(event_uid, str) or not UID_RE.match(event_uid) or event_uid.startswith('reverse:'):
        raise AccountingError(400, 'Invalid event id')      # reverse:<uid> is reserved for reversals
    if kind not in KINDS:
        raise AccountingError(400, 'Invalid usage kind')
    if (weight_g is None) == (length_mm is None):
        raise AccountingError(400, 'Give exactly one of weight or length')
    amount = weight_g if weight_g is not None else length_mm
    if isinstance(amount, bool) or not isinstance(amount, (int, float)) or not math.isfinite(amount) \
            or abs(amount) > 1e6 or (kind != 'correction' and amount <= 0):
        raise AccountingError(400, 'Invalid usage amount')
    payload = {'spool_id': spool_id, 'kind': kind, 'weight_g': weight_g, 'length_mm': length_mm, 'job_id': job_id}
    existing = _event(conn, event_uid)
    if existing:
        if any(existing[k] != v for k, v in payload.items()):
            raise AccountingError(409, 'This event id was already used for a different usage')
        return existing
    if not conn.execute(text('SELECT 1 FROM spool WHERE id = :s'), {'s': spool_id}).first():
        raise AccountingError(404, 'Spool not found')
    try:
        with conn.begin_nested():
            conn.execute(text(
                'INSERT INTO pp_usage_event (event_uid, spool_id, job_id, kind, weight_g, length_mm, state, actor, '
                'source, data, created_at) VALUES (:u, :s, :j, :k, :w, :l, :st, :a, :src, :d, :t)'),
                {'u': event_uid, 's': spool_id, 'j': job_id, 'k': kind, 'w': weight_g, 'l': length_mm,
                 'st': 'proposed', 'a': actor, 'src': source, 'd': json.dumps(data or {}), 't': time.time()})
    except IntegrityError:
        # A concurrent writer inserted the same uid first; return its record.
        existing = _event(conn, event_uid)
        if existing and all(existing[k] == v for k, v in payload.items()):
            return existing
        raise AccountingError(409, 'This event id was already used for a different usage') from None
    return _event(conn, event_uid)


def apply(conn: Connection, event_uid: str, *, actor: str | None, auto_deductions_enabled: bool = False) -> dict:
    """Apply a proposed event: deduct atomically. Applying twice is a no-op."""
    _require_authority(conn)
    event = _event(conn, event_uid, lock=True)
    if not event:
        raise AccountingError(404, 'Usage event not found')
    if event['state'] == 'applied':
        return event
    if event['state'] != 'proposed':
        raise AccountingError(409, f'Usage event is {event["state"]}')
    if event['source'] in AUTOMATIC_SOURCES and actor in (None, 'system') and not auto_deductions_enabled:
        raise AccountingError(403, 'Automatic deductions are disabled; a person must confirm this usage')
    grams = _weight(conn, event['spool_id'], event['weight_g'], event['length_mm'])
    now = dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)
    # Claim the event first: only one transaction can move it from proposed to applied.
    claimed = conn.execute(text("UPDATE pp_usage_event SET state = 'applied', applied_at = :t, actor = COALESCE(:a, actor), "
                                "weight_g = :g WHERE event_uid = :u AND state = 'proposed'"),
                           {'t': time.time(), 'a': actor, 'g': grams, 'u': event_uid}).rowcount
    if claimed != 1:
        return _event(conn, event_uid)
    conn.execute(text('UPDATE spool SET used_weight = CASE WHEN used_weight + :g >= 0 THEN used_weight + :g ELSE 0 END, '
                      'first_used = COALESCE(first_used, :now), last_used = :now WHERE id = :s'),
                 {'g': grams, 'now': now, 's': event['spool_id']})
    _audit(conn, actor, 'usage.apply', event_uid, {'spool_id': event['spool_id'], 'weight_g': grams})
    return _event(conn, event_uid)


def reject(conn: Connection, event_uid: str, *, actor: str | None) -> dict:
    event = _event(conn, event_uid, lock=True)
    if not event:
        raise AccountingError(404, 'Usage event not found')
    if event['state'] == 'proposed':
        conn.execute(text("UPDATE pp_usage_event SET state = 'rejected', actor = :a WHERE event_uid = :u AND state = 'proposed'"),
                     {'a': actor, 'u': event_uid})
        _audit(conn, actor, 'usage.reject', event_uid, {})
    elif event['state'] != 'rejected':
        raise AccountingError(409, f'Usage event is {event["state"]}')
    return _event(conn, event_uid)


def reverse(conn: Connection, event_uid: str, *, actor: str | None) -> dict:
    """Undo an applied event with a linked reversal (at most once)."""
    _require_authority(conn)
    event = _event(conn, event_uid, lock=True)
    if not event or event['state'] not in ('applied', 'reversed'):
        raise AccountingError(409, 'Only applied usage can be reversed')
    # The reversal is found by the event it reverses (retries return it, also reversals named the older way) and
    # named after the event's unique row id: a name derived from the event uid could be truncated, so two long uids
    # would collide. '!' is outside UID_RE, so the name can never equal a client event id or an older reversal name
    # ('reverse:' + an event id), e.g. the reversal of an event whose id is the digits of this row id.
    prior = conn.execute(text('SELECT event_uid FROM pp_usage_event WHERE reverses_id = :r'), {'r': event['id']}).first()
    if prior:
        return _event(conn, prior[0])
    rev_uid = f'reverse!{event["id"]}'
    if _event(conn, rev_uid):
        raise AccountingError(409, 'The reversal id is already used by another event')
    conn.execute(text("UPDATE pp_usage_event SET state = 'reversed' WHERE event_uid = :u AND state = 'applied'"), {'u': event_uid})
    conn.execute(text(
        "INSERT INTO pp_usage_event (event_uid, spool_id, job_id, kind, weight_g, state, reverses_id, applied_at, actor, "
        "source, data, created_at) VALUES (:u, :s, :j, 'correction', :w, 'applied', :r, :t, :a, 'reversal', '{}', :t)"),
        {'u': rev_uid, 's': event['spool_id'], 'j': event['job_id'], 'w': -event['weight_g'], 'r': event['id'],
         't': time.time(), 'a': actor})
    conn.execute(text('UPDATE spool SET used_weight = CASE WHEN used_weight - :g >= 0 THEN used_weight - :g ELSE 0 END '
                      'WHERE id = :s'), {'g': event['weight_g'], 's': event['spool_id']})
    _audit(conn, actor, 'usage.reverse', event_uid, {'weight_g': event['weight_g']})
    return _event(conn, rev_uid)


def _audit(conn, actor, action, target, detail):
    conn.execute(text('INSERT INTO pp_audit (at, actor, action, target, detail) VALUES (:at, :a, :ac, :t, :d)'),
                 {'at': time.time(), 'a': actor, 'ac': action, 't': target, 'd': json.dumps(detail)})
