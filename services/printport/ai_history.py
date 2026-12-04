"""AI Import history: what was identified, researched, tested and registered, kept apart.

Every list is built from what is stored; nothing here writes. An AI identification counts as
registered only when the registration link was recorded when the spool was added (``result.registration``,
written by the registration endpoint since dev.26). For older entries a link can only be inferred from the
audit trail (acceptance by the same user within a few seconds after a completed registration, which is what
Add Spool did). Such links are reported separately as *inferred* (exactly one candidate that no other
identification could also claim) or *ambiguous* (several candidates, or a shared candidate), never as
confirmed registrations.
"""
from __future__ import annotations

import json
import re
import time

CATEGORIES = ('identification', 'research', 'tests', 'registration')
IDENTIFY = ('photo', 'url')
RESEARCH = ('specs', 'research-recall')
LINK_WINDOW_S = 30
PRODUCT_KEYS = ('manufacturer', 'name', 'material', 'color_name', 'color_hex')


def _json(v):
    if isinstance(v, (dict, list)) or v is None:
        return v
    try:
        return json.loads(v)
    except (TypeError, ValueError):
        return None


def _product(src: dict | None) -> dict:
    src = src or {}
    out = {k: src.get(k) for k in PRODUCT_KEYS if isinstance(src.get(k), (str, int, float))}
    hexv = str(out.get('color_hex') or '').lstrip('#')
    out['color_hex'] = '#' + hexv.upper() if re.fullmatch(r'[0-9A-Fa-f]{6}', hexv) else None
    return out


def _ids(v) -> list[int]:
    v = _json(v)
    return [int(x) for x in v if isinstance(x, int) or (isinstance(x, str) and x.isdigit())] if isinstance(v, list) else []


def _audit(store, actions: tuple[str, ...], since: float | None = None, limit: int = 500) -> list[dict]:
    marks = ','.join('?' for _ in actions)
    sql = f'SELECT at, actor, action, target, detail FROM audit WHERE action IN ({marks})'
    params: list = list(actions)
    if since is not None:
        sql += ' AND at >= ?'
        params.append(since)
    rows = store.query(sql + ' ORDER BY at DESC LIMIT ?', params + [limit])
    for r in rows:
        r['detail'] = _json(r.get('detail')) or {}
    return rows


def _registrations(store) -> dict[str, dict]:
    out = {}
    for r in store.query("SELECT request_id, status, quantity, payload, spoolman_filament_id, spoolman_spool_ids, actor, created_at, "
                         "updated_at FROM registrations ORDER BY created_at DESC LIMIT 500"):
        out[r['request_id']] = r
    return out


def _existing(engine_rows: dict | None, spool_ids: list[int]) -> list[int] | None:
    if engine_rows is None:
        return None
    return [i for i in spool_ids if i in engine_rows]


def link_for(row: dict, accepted_audit: list[dict], register_audit: list[dict]) -> dict | None:
    """The registration linked to an AI identification, with how the link is known."""
    res = _json(row.get('result')) or {}
    reg = res.get('registration')
    if isinstance(reg, dict) and _ids(reg.get('spool_ids')):
        return {'filament_id': reg.get('filament_id'), 'spool_ids': _ids(reg.get('spool_ids')),
                'request_id': reg.get('request_id'), 'at': reg.get('at'), 'basis': 'recorded'}
    if row.get('status') != 'accepted':
        return None
    acc = next((a for a in accepted_audit if a.get('target') == row['id']), None)
    if not acc:
        return None
    cands = _candidates(acc, register_audit)
    if not cands:
        return None
    # Attributable only if no other acceptance could claim the same registration.
    mine = {id(c['row']) for c in cands}
    shared = any(a is not acc and any(id(c['row']) in mine for c in _candidates(a, register_audit)) for a in accepted_audit)
    r, gap = cands[0]['row'], cands[0]['gap']
    d = r['detail']
    return {'filament_id': d.get('filament_id'), 'spool_ids': _ids(d.get('spool_ids')), 'request_id': r.get('target'),
            'at': r['at'], 'basis': 'inferred' if len(cands) == 1 and not shared else 'ambiguous', 'gap_s': round(gap, 1),
            'candidates': [{'spool_ids': _ids(c['row']['detail'].get('spool_ids')), 'gap_s': round(c['gap'], 1)} for c in cands]}


def _candidates(acc: dict, register_audit: list[dict]) -> list[dict]:
    out = []
    for r in register_audit:     # newest first
        gap = acc['at'] - r['at']
        if 0 <= gap <= LINK_WINDOW_S and r.get('actor') == acc.get('actor'):
            out.append({'row': r, 'gap': gap})
    return out


def identifications(store, limit: int = 30, spools: dict | None = None) -> list[dict]:
    rows = store.query('SELECT * FROM ai_results WHERE kind IN (?, ?) ORDER BY created_at DESC LIMIT ?',
                       (*IDENTIFY, max(1, min(limit, 100))))
    oldest = min((r['created_at'] for r in rows), default=time.time())
    accepted = _audit(store, ('ai.result.accepted',), oldest - 60)
    registered = _audit(store, ('spoolman.register', 'inventory.register'), oldest - 60)
    out = []
    for r in rows:
        res = _json(r.get('result')) or {}
        prop, meta = res.get('proposal') or {}, res.get('meta') or {}
        link = link_for(r, accepted, registered)
        if link is not None and spools is not None:
            link['existing_spool_ids'] = _existing(spools, link['spool_ids'])
            link['product_name'] = next((spools[i] for i in link['spool_ids'] if i in spools), None)
        identified = bool(prop.get('manufacturer') or prop.get('name'))
        if link and link['basis'] == 'recorded':
            state = 'registered'
        elif link:
            state = link['basis']            # 'inferred' or 'ambiguous': never shown as confirmed
        elif r['status'] == 'accepted':
            state = 'accepted_unlinked'
        elif r['status'] == 'rejected':
            state = 'rejected'
        else:
            state = 'not_registered'
        out.append({'id': r['id'], 'kind': r['kind'], 'created_at': r['created_at'], 'provider': r.get('provider'),
                    'model': r.get('model'), 'elapsed_ms': meta.get('elapsed_ms'), 'status': r['status'],
                    'identified': identified, 'is_filament': prop.get('is_filament'),
                    'confidence': prop.get('confidence') if isinstance(prop.get('confidence'), (int, float)) else None,
                    'product': _product(prop), 'state': state, 'registration': link})
    return out


def research(store, limit: int = 30) -> list[dict]:
    rows = store.query('SELECT id, kind, provider, model, result, sources, status, created_at FROM ai_results '
                       'WHERE kind IN (?, ?) ORDER BY created_at DESC LIMIT ?', (*RESEARCH, max(1, min(limit, 100))))
    out = []
    for r in rows:
        res, src = _json(r.get('result')) or {}, _json(r.get('sources')) or []
        prod = next((s for s in src if isinstance(s, dict) and s.get('kind') == 'product'), None)
        prop = res.get('proposal') or {}
        found = sorted(k for k, v in prop.items() if v not in (None, '', [], {}) and k not in ('confidence', 'notes', 'evidence'))
        out.append({'id': r['id'], 'kind': r['kind'], 'created_at': r['created_at'], 'provider': r.get('provider'),
                    'model': r.get('model'), 'elapsed_ms': (res.get('meta') or {}).get('elapsed_ms'),
                    'product': _product(prod), 'fields_found': len(found),
                    'source': 'Specification research' if r['kind'] == 'specs' else 'AI recall (no web source)'})
    return out


def tests(store, providers: dict[str, str], limit: int = 30) -> list[dict]:
    out = []
    rows = _audit(store, ('ai.provider.test', 'ai.provider.tested', 'ai.provider.bench', 'ai.compare'), limit=limit * 2)
    outcomes = [(a['at'], a.get('target')) for a in rows if a['action'] == 'ai.provider.tested']
    for a in rows:
        d = a['detail']
        if a['action'] == 'ai.provider.tested':
            out.append({'at': a['at'], 'type': 'Connection test', 'provider': providers.get(a.get('target') or '', 'Removed provider'),
                        'ok': d.get('ok'), 'detail': None})
        elif a['action'] == 'ai.provider.test':
            # Before dev.26 only the provider update was audited; its outcome was not kept.
            if any(t == a.get('target') and abs(at - a['at']) < 5 for at, t in outcomes):
                continue
            out.append({'at': a['at'], 'type': 'Connection test', 'provider': providers.get(a.get('target') or '', 'Removed provider'),
                        'ok': None, 'detail': 'result not recorded (before dev.26)'})
        elif a['action'] == 'ai.provider.bench':
            out.append({'at': a['at'], 'type': 'Photo test', 'provider': providers.get(a.get('target') or '', 'Removed provider'),
                        'ok': d.get('ok'), 'detail': ' · '.join(x for x in (d.get('model'), f"{d['ms'] / 1000:.1f} s" if isinstance(d.get('ms'), (int, float)) else None,
                                                                            f"{d['fields']} fields read" if isinstance(d.get('fields'), int) else None) if x)})
        else:
            names = [providers.get(p, 'Removed provider') for p in d.get('providers') or [] if isinstance(p, str)]
            oks = d.get('ok') if isinstance(d.get('ok'), list) else []
            out.append({'at': a['at'], 'type': 'Provider comparison', 'provider': ' vs '.join(names) or None,
                        'ok': all(bool(x) for x in oks) if oks else None,
                        'detail': ('photo' if d.get('task') == 'photo' else str(d.get('task') or ''))})
    return out[:limit]


def registrations(store, ai_links: dict[str, tuple], spools: dict | None = None, limit: int = 30) -> list[dict]:
    out = []
    for r in list(_registrations(store).values())[:limit]:
        payload = _json(r.get('payload')) or {}
        reg = payload.get('registration') or {}
        fil = reg.get('filament') or {}
        ids = _ids(r.get('spoolman_spool_ids'))
        out.append({'request_id': r['request_id'], 'status': r['status'], 'created_at': r['created_at'],
                    'filament_id': r.get('spoolman_filament_id'), 'spool_ids': ids,
                    'existing_spool_ids': _existing(spools, ids),
                    'product': _product({'manufacturer': fil.get('vendor'), 'name': fil.get('name'), 'material': fil.get('material'),
                                         'color_hex': fil.get('color_hex')}),
                    'existing_product': bool(fil.get('existing_id')),
                    'label': next((spools[i] for i in ids if spools and i in spools), None), 'quantity': r.get('quantity') or reg.get('quantity'),
                    'ai_result_id': (ai_links.get(r['request_id']) or (None, None))[0],
                    'ai_link': (ai_links.get(r['request_id']) or (None, None))[1]})
    return out
