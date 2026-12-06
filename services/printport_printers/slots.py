"""Slot → spool assignments (replaces the earlier CFS monitor's mappings), with change acknowledgement.

An assignment says which physical spool sits in a feeder slot. It is set only by a
person. When the printer later reports a different material/colour in that slot, the
assignment is flagged for review until a person confirms or changes it.
"""
from __future__ import annotations

import json
import time

from sqlalchemy import text


class SlotError(RuntimeError):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


SLOTS_SQL = '''
SELECT s.id AS slot_id, s.label, s.position, f.id AS feeder_id, f.kind AS feeder_kind, f.name AS feeder_name,
       f.unit_index AS feeder_index, st.identity, st.observation, st.observed_at, st.changed_at, st.acknowledged_at,
       a.spool_id, a.assigned_at, a.actor AS assigned_by
FROM pp_slot s JOIN pp_feeder f ON f.id = s.feeder_id
LEFT JOIN pp_slot_state st ON st.slot_id = s.id
LEFT JOIN pp_slot_assignment a ON a.slot_id = s.id AND a.unassigned_at IS NULL
WHERE f.printer_id = :p ORDER BY f.unit_index, s.position'''


def needs_review(row: dict) -> bool:
    changed = row.get('changed_at')
    return bool(row.get('spool_id') and changed and changed > (row.get('assigned_at') or 0)
                and (row.get('acknowledged_at') or 0) < changed)


async def list_slots(engine, printer_id: str) -> list[dict]:
    async with engine.connect() as c:
        rows = [dict(r) for r in (await c.execute(text(SLOTS_SQL), {'p': printer_id})).mappings().all()]
    for r in rows:
        if isinstance(r.get('observation'), str):
            r['observation'] = json.loads(r['observation'])
        r['reassignment_needed'] = needs_review(r)
    return rows


async def _slot(c, printer_id: str, label: str) -> str:
    row = (await c.execute(text('SELECT s.id FROM pp_slot s JOIN pp_feeder f ON f.id = s.feeder_id '
                                'WHERE f.printer_id = :p AND s.label = :l'), {'p': printer_id, 'l': label})).first()
    if not row:
        raise SlotError(404, 'Slot not found')
    return row[0]


async def assign(engine, printer_id: str, label: str, spool_id: int, actor: str) -> dict:
    now = time.time()
    async with engine.begin() as c:
        slot_id = await _slot(c, printer_id, label)
        spool = (await c.execute(text('SELECT archived FROM spool WHERE id = :s'), {'s': spool_id})).first()
        if spool is None:
            raise SlotError(404, 'Spool not found')
        if spool[0]:
            raise SlotError(409, 'Archived spools cannot be loaded')
        # A spool is in at most one slot: close any other open assignment of it.
        await c.execute(text('UPDATE pp_slot_assignment SET unassigned_at = :t WHERE unassigned_at IS NULL '
                             'AND (slot_id = :slot OR spool_id = :spool)'), {'t': now, 'slot': slot_id, 'spool': spool_id})
        await c.execute(text('INSERT INTO pp_slot_assignment (slot_id, spool_id, assigned_at, source, actor) '
                             "VALUES (:slot, :spool, :t, 'person', :a)"), {'slot': slot_id, 'spool': spool_id, 't': now, 'a': actor})
        await c.execute(text('UPDATE pp_slot_state SET acknowledged_at = :t WHERE slot_id = :s'), {'t': now, 's': slot_id})
        await c.execute(text('INSERT INTO pp_event (printer_id, kind, slot_label, spool_id, data, actor, at) '
                             "VALUES (:p, 'slot.assigned', :l, :s, '{}', :a, :t)"),
                        {'p': printer_id, 'l': label, 's': spool_id, 'a': actor, 't': now})
    return {'label': label, 'spool_id': spool_id}


async def unassign(engine, printer_id: str, label: str, actor: str) -> dict:
    now = time.time()
    async with engine.begin() as c:
        slot_id = await _slot(c, printer_id, label)
        row = (await c.execute(text('SELECT spool_id FROM pp_slot_assignment WHERE slot_id = :s AND unassigned_at IS NULL'),
                               {'s': slot_id})).first()
        if not row:
            return {'label': label, 'spool_id': None}
        await c.execute(text('UPDATE pp_slot_assignment SET unassigned_at = :t WHERE slot_id = :s AND unassigned_at IS NULL'),
                        {'t': now, 's': slot_id})
        await c.execute(text('INSERT INTO pp_event (printer_id, kind, slot_label, spool_id, data, actor, at) '
                             "VALUES (:p, 'slot.unassigned', :l, :s, '{}', :a, :t)"),
                        {'p': printer_id, 'l': label, 's': row[0], 'a': actor, 't': now})
    return {'label': label, 'spool_id': None}


async def acknowledge(engine, printer_id: str, label: str, actor: str) -> dict:
    now = time.time()
    async with engine.begin() as c:
        slot_id = await _slot(c, printer_id, label)
        await c.execute(text('UPDATE pp_slot_state SET acknowledged_at = :t WHERE slot_id = :s'), {'t': now, 's': slot_id})
        await c.execute(text('INSERT INTO pp_event (printer_id, kind, slot_label, data, actor, at) '
                             "VALUES (:p, 'slot.confirmed', :l, '{}', :a, :t)"),
                        {'p': printer_id, 'l': label, 'a': actor, 't': now})
    return {'label': label, 'acknowledged': True}


async def events(engine, printer_id: str | None = None, limit: int = 200) -> list[dict]:
    sql = 'SELECT * FROM pp_event' + (' WHERE printer_id = :p' if printer_id else '') + ' ORDER BY at DESC LIMIT :l'
    async with engine.connect() as c:
        rows = [dict(r) for r in (await c.execute(text(sql), {'p': printer_id, 'l': limit})).mappings().all()]
    for r in rows:
        if isinstance(r.get('data'), str):
            r['data'] = json.loads(r['data'])
    return rows
