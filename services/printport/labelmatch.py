"""What a spool label says, and which known products match it exactly.

After identification (photo or product page) the extracted label is the primary record. Catalog products are
ranked against it by:

1. manufacturer product identifier or verified barcode (GTIN with a valid check digit)
2. manufacturer
3. exact product line
4. material
5. exact manufacturer colour name (or a spelling alias such as grey/gray)
6. diameter and nominal weight

A candidate is an *exact* match only when its identifier matches, or when manufacturer, product line, material
and colour name all match and diameter/weight do not conflict. Everything else from the same manufacturer is a
*similar* product: an optional source for missing specifications, never a required choice. Generic colour
entries (for example SpoolmanDB's "CR Blue") are never exact. A printed code is not treated as a barcode
unless it is a valid GTIN; otherwise it is kept as a printed code whose meaning is not verified.

Sources, in order: Printport's own products (confirmed earlier, the native catalog), the Open Filament
Database and SpoolmanDB. Nothing here writes anything.
"""
from __future__ import annotations

import asyncio
import re
import sqlite3

_ALIASES = [(r'\bgrey\b', 'gray'), (r'\bcolour\b', 'color'), (r'\bclear\b', 'transparent'),
            (r'\btrans\b', 'transparent'), (r'\bsilver\s*grey\b', 'silver gray')]


def key(text) -> str:
    return ''.join(ch for ch in str(text or '').casefold() if ch.isalnum())


def color_key(text) -> str:
    t = str(text or '').casefold()
    for pat, rep in _ALIASES:
        t = re.sub(pat, rep, t)
    return key(t)


def valid_gtin(code) -> bool:
    """GTIN-8/12/13/14 with a correct check digit; anything else is not evidence of a barcode."""
    if not isinstance(code, str) or not code.isdigit() or len(code) not in (8, 12, 13, 14):
        return False
    digits = [int(c) for c in code]
    body, check = digits[:-1], digits[-1]
    total = sum(d * (3 if i % 2 == 0 else 1) for i, d in enumerate(reversed(body)))
    return (10 - total % 10) % 10 == check


def label_record(proposal: dict) -> dict:
    """The label as extracted, with the printed code separated from any verified barcode."""
    p = proposal or {}
    code = (p.get('barcode') or '').strip() or None
    gtin = code if code and valid_gtin(code) else None
    return {
        'manufacturer': p.get('manufacturer'), 'product_line': p.get('name'), 'material': p.get('material'),
        'color_name': p.get('color_name'), 'color_hex': p.get('color_hex'), 'diameter_mm': p.get('diameter_mm'),
        'net_weight_g': p.get('net_weight_g'), 'spool_weight_g': p.get('spool_weight_g'),
        'nozzle_temp_min': p.get('nozzle_temp_min'), 'nozzle_temp_max': p.get('nozzle_temp_max'),
        'bed_temp_min': p.get('bed_temp_min'), 'bed_temp_max': p.get('bed_temp_max'),
        'printed_code': code, 'gtin': gtin,
        'printed_code_note': None if not code else (
            'Valid GTIN check digit: treated as a barcode' if gtin else
            'Printed on the label; not a valid barcode, so its meaning (batch, lot or article number) is not verified'),
        'confidence': p.get('confidence') or {}, 'evidence': p.get('evidence') or [],
    }


def _split_native_name(name: str) -> tuple[str, str | None]:
    if ' - ' in (name or ''):
        line, color = name.rsplit(' - ', 1)
        return line.strip(), color.strip()
    return (name or '').strip(), None


def _same_size(a, b, absolute: float = 0.0, relative: float = 0.0) -> bool | None:
    """None when either side is unknown; otherwise whether they agree within the tolerance."""
    if a in (None, '') or b in (None, ''):
        return None
    try:
        a, b = float(a), float(b)
    except (TypeError, ValueError):
        return None
    return abs(a - b) <= max(absolute, relative * abs(b))


def assess(label: dict, cand: dict) -> dict:
    """Per-criterion match of one candidate against the label, and whether it is exact."""
    lk, ck = key(label.get('manufacturer')), key(cand.get('manufacturer'))
    maker = bool(lk and ck and (lk == ck or (min(len(lk), len(ck)) >= 4 and (lk in ck or ck in lk))))
    line_l, color_l = key(label.get('product_line')), color_key(label.get('color_name'))
    line_c, color_c = key(cand.get('product_line')), color_key(cand.get('color_name'))
    line = bool(line_l and line_c == line_l)
    color = bool(color_l and color_c and color_c == color_l)
    if not line and line_l and color_l and line_c == line_l + color_l:          # "CR-PETG Technology Blue" as one name
        line = color = True
    material = bool(key(label.get('material')) and key(cand.get('material')) == key(label.get('material')))
    ident = False
    code = label.get('printed_code')
    # an article number is only unique within its manufacturer; a GTIN only against the label's verified GTIN
    if code and maker and key(cand.get('article_number')) and key(code) == key(cand.get('article_number')):
        ident = True
    if label.get('gtin') and cand.get('gtin') and str(cand['gtin']) == str(label['gtin']):
        ident = True
    dia = _same_size(cand.get('diameter'), label.get('diameter_mm'), absolute=0.15)
    weight = _same_size(cand.get('weight'), label.get('net_weight_g'), relative=0.05)
    size_ok = dia is not False and weight is not False
    exact = ident or (maker and line and material and color and size_ok)
    differences = []
    if maker and not color and label.get('color_name'):
        differences.append(f"colour {cand.get('color_name') or 'not named'} (label: {label['color_name']})")
    if maker and not line and label.get('product_line'):
        differences.append(f"product {cand.get('product_line') or '?'} (label: {label['product_line']})")
    if not material and label.get('material') and cand.get('material'):
        differences.append(f"material {cand['material']} (label: {label['material']})")
    if dia is False:
        differences.append(f"diameter {cand.get('diameter')} mm")
    if weight is False:
        differences.append(f"net weight {cand.get('weight')} g")
    return {'identifier': ident, 'manufacturer': maker, 'product_line': line, 'material': material,
            'color_name': color, 'size': size_ok, 'exact': exact, 'differences': differences,
            'rank': (ident, maker, line, material, color, size_ok, dia is True, weight is True)}


def _ofd_rows(rows):
    for r in rows:
        yield {'source': 'open-filament-database', 'source_label': 'Open Filament Database',
               'manufacturer': r.get('manufacturer'), 'product_line': r.get('name'), 'material': r.get('material'),
               'color_name': r.get('color_name'), 'color_hex': r.get('color'), 'diameter': r.get('diameter'),
               'weight': r.get('weight'), 'spool_weight': r.get('spool_weight'), 'density': r.get('density'),
               'gtin': r.get('gtin'), 'article_number': r.get('article_number'), 'specs': r.get('specs') or {},
               'url': r.get('source_url') or 'https://openfilamentdatabase.org',
               # the size is part of the identity: a variant's 500 g and 1000 g spools are different products
               'ref': {'filament_id': r.get('filament_id'), 'variant_id': r.get('variant_id'),
                       'size': r.get('gtin') or (f"{r.get('weight')}g" if r.get('weight') is not None else None)}}


def _spoolmandb_rows(rows):
    for r in rows:
        yield {'source': 'spoolmandb', 'source_label': 'SpoolmanDB', 'generic_color': True,
               'manufacturer': r.get('manufacturer'), 'product_line': r.get('name'), 'material': r.get('material'),
               'color_name': None, 'color_hex': r.get('color'), 'diameter': r.get('diameter'),
               'density': r.get('density'), 'weight': None,
               'specs': {k: v for k, v in (('nozzle_temp', r.get('extruder_temp')), ('bed_temp', r.get('bed_temp'))) if v},
               'url': 'https://github.com/Donkie/SpoolmanDB', 'ref': {'id': r.get('source_id')}}


async def _native_rows(app, label) -> list[dict]:
    writer = getattr(app.state, 'spoolman_writer', None)
    if writer is None:
        return []
    rows = await writer._get('/filament')
    out = []
    lk = key(label.get('manufacturer'))
    for r in rows:
        vendor = (r.get('vendor') or {}).get('name')
        if not lk or key(vendor) != lk:
            continue
        line, color = _split_native_name(r.get('name') or '')
        out.append({'source': 'printport', 'source_label': 'Your Printport products', 'manufacturer': vendor,
                    'product_line': line, 'material': r.get('material'), 'color_name': color,
                    'color_hex': r.get('color_hex'), 'diameter': r.get('diameter'), 'weight': r.get('weight'),
                    'spool_weight': r.get('spool_weight'), 'density': r.get('density'),
                    'article_number': r.get('article_number'), 'specs': {}, 'url': None,
                    'ref': {'filament_id': r.get('id')}, 'name': r.get('name')})
    return out


async def match(app, proposal: dict) -> dict:
    """Exact and similar products for an identified label, best first, with per-criterion match details."""
    label = label_record(proposal)
    status = {'printport': 'available', 'open_filament_database': 'available', 'spoolmandb': 'available'}
    cands: list[dict] = []
    if not label.get('manufacturer'):
        return {'label': label, 'exact': [], 'similar': [], 'status': status}
    try:
        cands += await _native_rows(app, label)
    except Exception:  # noqa: BLE001 - the inventory being unavailable must not block identification
        status['printport'] = 'unavailable'
    loop = asyncio.get_running_loop()
    try:
        rows = await loop.run_in_executor(app.state.catalog_executor, lambda: app.state.ofd.search(
            label['manufacturer'], label['product_line'], label['material'], label.get('color_hex'),
            label.get('color_name'), label.get('net_weight_g'), label.get('diameter_mm'), 40))
        if label.get('gtin'):
            rows += await loop.run_in_executor(app.state.catalog_executor, app.state.ofd.barcode, label['gtin'])
        cands += list(_ofd_rows(rows))
    except (OSError, ValueError, sqlite3.DatabaseError):
        status['open_filament_database'] = 'unavailable'
    try:
        q = ' '.join(x for x in (label['manufacturer'], label.get('material')) if x)
        rows = await loop.run_in_executor(app.state.catalog_executor, app.state.catalog.search, q)
        cands += list(_spoolmandb_rows(rows[:12]))
    except (OSError, ValueError):
        status['spoolmandb'] = 'unavailable'
    exact, similar = [], []
    source_order = {'printport': 0, 'open-filament-database': 1, 'spoolmandb': 2}
    # One row per catalogue variant (its own identity, so a 1000 g sibling is not taken for the 500 g one);
    # when a variant is found twice (text search and barcode), the stronger match is kept.
    best: dict = {}
    for c in cands:
        m = assess(label, c)
        ref = c.get('ref') or {}
        ident = tuple(sorted((k, str(v)) for k, v in ref.items() if v is not None))
        sig = (c['source'],) + (ident or (key(c.get('manufacturer')), key(c.get('product_line')),
                                          color_key(c.get('color_name')), key(c.get('color_hex')), str(c.get('weight'))))
        if sig not in best or m['rank'] > best[sig][0]['rank']:
            best[sig] = (m, c)
    for m, c in best.values():
        c = {**c, 'match': {k: v for k, v in m.items() if k != 'rank'}}
        if m['exact'] and not c.get('generic_color'):
            exact.append((m['rank'], c))
        elif m['manufacturer'] and (m['product_line'] or m['material']):
            similar.append((m['rank'], c))
    order = lambda item: tuple(not x for x in item[0]) + (source_order.get(item[1]['source'], 9),)  # noqa: E731
    exact.sort(key=order)
    similar.sort(key=order)
    # One entry per product line and source: colour variants of a line share their specifications, and a
    # similar product never supplies a colour, so the best-ranked variant represents the line.
    grouped, lines = [], {}
    for _, c in similar:
        g = (c['source'], key(c.get('manufacturer')), 'generic' if c.get('generic_color') else key(c.get('product_line')))
        if g in lines:
            name = c.get('color_name') or c.get('product_line')
            if name and name not in lines[g]['other_colors']:
                lines[g]['other_colors'].append(name)
            continue
        lines[g] = {**c, 'other_colors': []}
        grouped.append(lines[g])
    return {'label': label, 'exact': [c for _, c in exact][:5], 'similar': grouped[:6],
            'status': status,
            'note': 'The printed label is the primary record. Exact matches agree on manufacturer, product line, '
                    'material and colour name (or an identifier); similar products are optional sources for '
                    'missing specifications and never replace label values.'}
