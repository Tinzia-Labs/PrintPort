"""Product specifications and photographs in the native inventory.

A product is the inventory's ``filament`` row. Specifications Printport adds beyond the
Spoolman-compatible columns live in ``pp_filament_spec`` with per-field provenance and
locks; photographs live in ``pp_image`` (files in the content-addressed upload store).

Rules:
* imported values only fill empty fields during registration;
* an explicitly confirmed import may replace a value, but never a locked one;
* manual edits are recorded with ``source: manual`` and can be locked;
* a product photo belongs to the product (shared by its spools); a spool photo belongs
  to one physical spool.
"""
from __future__ import annotations

import re
import time
from typing import Any

from sqlalchemy import insert, or_, select, text, update
from sqlalchemy.ext.asyncio import AsyncEngine

from services.printport_inventory.schema import pp_filament_spec, pp_image

SPEC_FIELDS: dict[str, tuple] = {
    # key: (kind, low, high)  kind: num | text | url | enum
    'nozzle_temp_min': ('num', 120, 500), 'nozzle_temp_max': ('num', 120, 500),
    'bed_temp_min': ('num', 0, 200), 'bed_temp_max': ('num', 0, 200),
    'chamber_temp': ('num', 0, 120),
    'print_speed_min': ('num', 1, 2000), 'print_speed_max': ('num', 1, 2000),
    'max_volumetric_speed': ('num', 0.5, 200),
    'fan_min': ('num', 0, 100), 'fan_max': ('num', 0, 100),
    'drying_temp': ('num', 20, 150), 'drying_hours': ('num', 0.25, 72),
    'min_nozzle_diameter': ('num', 0.1, 2),
    'enclosure': ('enum', ('required', 'recommended', 'not_needed'), None),
    'shore_hardness': ('text', 20, None),
    'data_sheet_url': ('url', 500, None), 'safety_sheet_url': ('url', 500, None),
}
COLUMN_FIELDS = {'color_name': 80, 'finish': 40, 'product_url': 500}
ALL_FIELDS = set(SPEC_FIELDS) | set(COLUMN_FIELDS)
SOURCES = ('manual', 'label-photo', 'product-page', 'open-filament-database', 'spoolmandb', 'registration', 'ai-recall',
           'photo-estimate', 'printport')
# Inventory columns (filament row) whose provenance is kept beside the specification provenance.
COLUMN_PROVENANCE = ('density', 'diameter', 'weight', 'spool_weight', 'color_hex')
IMAGE_KINDS = ('product', 'label_photo', 'spool_photo')
DIGEST = re.compile(r'[0-9a-f]{64}')


class ProductError(ValueError):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


def _clean_value(key: str, value: Any):
    if value is None or value == '':
        return None
    if key in COLUMN_FIELDS or SPEC_FIELDS[key][0] in ('text', 'url'):
        limit = COLUMN_FIELDS.get(key) or SPEC_FIELDS[key][1]
        if not isinstance(value, str):
            raise ProductError(400, f'Invalid {key.replace("_", " ")}')
        value = re.sub(r'[\x00-\x1f<>]', '', value).strip()[:limit]
        if (key == 'product_url' or (key in SPEC_FIELDS and SPEC_FIELDS[key][0] == 'url')) and value \
                and not re.fullmatch(r'https://[^\s"\'<>]+', value):
            raise ProductError(400, f'{key.replace("_", " ").capitalize()} must be an https:// link')
        return value or None
    kind, low, high = SPEC_FIELDS[key]
    if kind == 'enum':
        if value not in low:
            raise ProductError(400, f'Invalid {key.replace("_", " ")}')
        return value
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not low <= value <= high:
        raise ProductError(400, f'{key.replace("_", " ").capitalize()} must be between {low} and {high}')
    return round(float(value), 2)


def clean_values(values: Any) -> dict:
    if not isinstance(values, dict):
        raise ProductError(400, 'Invalid specifications')
    unknown = set(values) - ALL_FIELDS
    if unknown:
        raise ProductError(400, f'Unsupported specification fields: {", ".join(sorted(unknown))}')
    out = {k: _clean_value(k, v) for k, v in values.items()}
    check_ranges(out)
    return out


RANGES = (('nozzle_temp_min', 'nozzle_temp_max'), ('bed_temp_min', 'bed_temp_max'),
          ('print_speed_min', 'print_speed_max'), ('fan_min', 'fan_max'))


def check_ranges(values: dict, changed=None) -> None:
    """Each minimum at or below its maximum; with `changed`, only ranges one of those keys belongs to."""
    for low, high in RANGES:
        if changed is not None and low not in changed and high not in changed:
            continue
        if values.get(low) is not None and values.get(high) is not None and values[low] > values[high]:
            raise ProductError(400, f'{low.replace("_", " ")} is above {high.replace("_", " ")}')


def clean_source(meta: Any) -> dict:
    meta = meta if isinstance(meta, dict) else {}
    source = meta.get('source')
    if source not in SOURCES:
        raise ProductError(400, 'Invalid specification source')
    out = {'source': source}
    url = meta.get('url')
    if isinstance(url, str) and re.fullmatch(r'https://[^\s"\'<>]{1,490}', url):
        out['url'] = url
    for key, limit in (('model', 128), ('ref', 64), ('note', 160), ('evidence', 160), ('method', 80), ('match', 120)):
        if isinstance(meta.get(key), str) and meta[key].strip():
            out[key] = re.sub(r'[\x00-\x1f<>]', '', meta[key]).strip()[:limit]
    if meta.get('confidence') in ('high', 'medium', 'low'):
        out['confidence'] = meta['confidence']
    return out


def _row_spec(row) -> dict:
    if row is None:
        return {'color_name': None, 'finish': None, 'product_url': None, 'specs': {}, 'provenance': {}, 'locks': [],
                'updated_at': None}
    d = dict(row._mapping)
    d.pop('filament_id', None)
    for k, default in (('specs', {}), ('provenance', {}), ('locks', [])):
        if not isinstance(d.get(k), type(default)):
            d[k] = default
    return d


async def get_spec(engine: AsyncEngine, filament_id: int) -> dict:
    async with engine.connect() as c:
        row = (await c.execute(select(pp_filament_spec).where(pp_filament_spec.c.filament_id == filament_id))).first()
    return _row_spec(row)


def flat(spec: dict) -> dict:
    """Specification values as one mapping (column fields and the specs JSON together)."""
    return {**{k: spec.get(k) for k in COLUMN_FIELDS}, **(spec.get('specs') or {})}


async def _lock_product(c, filament_id: int) -> None:
    """Serialize writes to one product's specification, also before its first row exists (FOR UPDATE on a missing
    row locks nothing): the filament row is locked instead (a row lock on PostgreSQL, the write lock on SQLite)."""
    await c.execute(text('UPDATE filament SET id = id WHERE id = :f'), {'f': filament_id})


def _merged(spec: dict, values: dict, source: dict, *, mode: str, actor: str | None, now: float,
            overwrite_manual: list[str] | None) -> tuple[dict, dict, list, dict]:
    """The specification values and provenance after applying `values` to `spec` (no I/O): the one place that
    decides which keys apply, so a caller can check several merges in advance exactly as merge_spec will run them.
    Raises ProductError when a resulting range is inverted."""
    current = flat(spec)
    provenance = dict(spec['provenance'])
    lock_list = list(spec['locks'])
    applied, skipped = [], {}
    for key, value in values.items():
        if mode != 'manual' and key in lock_list:
            skipped[key] = 'locked'
            continue
        if mode == 'replace' and (provenance.get(key) or {}).get('source') == 'manual' \
                and current.get(key) not in (None, '') and key not in (overwrite_manual or []):
            if current.get(key) != value:
                skipped[key] = 'kept manually verified value'
            continue
        if mode == 'fill' and current.get(key) not in (None, ''):
            if current.get(key) != value and value is not None:
                skipped[key] = 'kept existing value'
            continue
        if mode != 'manual' and value is None:
            continue
        current[key] = value
        if value is None:
            provenance.pop(key, None)
        else:
            provenance[key] = {**source, 'at': now, **({'by': actor} if actor and mode == 'manual' else {})}
        applied.append(key)
    check_ranges(current, applied)          # the stored row as it would be, locks and kept values included
    return current, provenance, applied, skipped


# inventory columns research may set (the filament table of the native inventory, same database)
RESEARCH_COLUMNS = ('density', 'diameter', 'weight', 'spool_weight')


async def apply_research(engine: AsyncEngine, filament_id: int, *, columns: dict, expected: dict, column_sources: dict,
                         groups: list[tuple[dict, dict]], overwrite_manual: list[str] | None, actor: str | None) -> dict:
    """Save confirmed research in one transaction: the inventory columns (checked against the values the owner
    started from), their provenance and every source group of specification values commit together or not at all.
    The product row is locked first, so concurrent edits of this product wait instead of interleaving.
    Returns {'applied', 'skipped', 'before'} (before: the previous inventory column values)."""
    from services.printport.spoolman_writer import _same
    if set(columns) - set(RESEARCH_COLUMNS) or set(columns) - set(expected):
        raise ProductError(400, 'Every changed inventory value needs the value you started from')
    groups = [(clean_values(values), source) for values, source in groups]
    columns = dict(columns)
    now = time.time()
    applied, skipped, before = [], {}, {}
    async with engine.begin() as c:
        await _lock_product(c, filament_id)
        # The authority is read in this transaction, not taken from startup: once inventory authority has moved away
        # (shadow or retired), research no longer writes the shared filament inventory. The read holds a shared row
        # lock (PostgreSQL), so an authority change waits until this apply has committed or rolled back; on SQLite
        # the write lock taken by _lock_product serializes it the same way.
        if columns:
            share = ' FOR SHARE' if c.dialect.name == 'postgresql' else ''
            mode = (await c.execute(text('SELECT mode FROM pp_authority WHERE id = 1' + share))).scalar()
            if mode != 'printport':
                raise ProductError(423, 'Inventory is not the record of authority here; inventory values cannot be changed')
        exists = (await c.execute(select(pp_filament_spec).where(pp_filament_spec.c.filament_id == filament_id)
                                  .with_for_update())).first()
        spec = _row_spec(exists)
        if columns:
            # a manually entered inventory value is kept unless overwrite_manual names it (as for specification values)
            stored = (await c.execute(text('SELECT ' + ', '.join(sorted(columns)) + ' FROM filament WHERE id = :f'),
                                      {'f': filament_id})).mappings().first() or {}
            for k in sorted(columns):
                manual = (spec['provenance'].get(k) or {}).get('source') == 'manual'
                if manual and stored.get(k) is not None and k not in (overwrite_manual or []):
                    if stored.get(k) != columns[k]:
                        skipped[k] = 'kept manually verified value'
                    del columns[k]
                    column_sources = {x: v for x, v in column_sources.items() if x != k}
        if columns:
            names = sorted(columns)                                  # fixed column names, never user text
            row = (await c.execute(text('SELECT ' + ', '.join(names) + ' FROM filament WHERE id = :f'),
                                   {'f': filament_id})).mappings().first()
            if row is None:
                raise ProductError(404, 'No such product')
            before = {k: row[k] for k in names}
            if any(not _same(before[k], expected[k]) for k in names):
                raise ProductError(409, 'Changed by someone else since you opened it')
            await c.execute(text('UPDATE filament SET ' + ', '.join(f'{k} = :{k}' for k in names) + ' WHERE id = :f'),
                            {**columns, 'f': filament_id})
            applied += names
        spec['provenance'] = {**spec['provenance'], **{k: {**v, 'at': now} for k, v in column_sources.items()
                                                      if k in COLUMN_PROVENANCE and isinstance(v, dict)}}
        for values, source in groups:                              # in order, as separate saves would run
            current, provenance, ok, kept = _merged(spec, values, source, mode='replace', actor=actor, now=now,
                                                    overwrite_manual=overwrite_manual)
            spec = {**{k: current.get(k) for k in COLUMN_FIELDS},
                    'specs': {k: current[k] for k in SPEC_FIELDS if current.get(k) not in (None, '')},
                    'provenance': provenance, 'locks': spec['locks']}
            applied += ok
            skipped.update(kept)
        row = {k: spec.get(k) for k in COLUMN_FIELDS}
        row.update(specs=spec['specs'], provenance=spec['provenance'], locks=list(spec['locks']), updated_at=now)
        if exists is None:
            await c.execute(insert(pp_filament_spec).values(filament_id=filament_id, **row))
        else:
            await c.execute(update(pp_filament_spec).where(pp_filament_spec.c.filament_id == filament_id).values(**row))
    return {'applied': applied, 'skipped': skipped, 'before': before}


async def merge_spec(engine: AsyncEngine, filament_id: int, values: dict, source: dict, *, mode: str,
                     actor: str | None, locks: list[str] | None = None, audit=None,
                     overwrite_manual: list[str] | None = None) -> dict:
    """Apply values to a product's specification.

    mode ``fill``: only empty fields are set (registration, automatic imports).
    mode ``replace``: the given fields are set unless locked (a confirmed import). Values a
    person entered (source ``manual``) are kept unless listed in ``overwrite_manual``: an
    import or AI suggestion never silently replaces a manually verified value.
    mode ``manual``: a person's edit; the given fields are set (``None`` clears), and
    ``locks`` (when given) replaces the lock list.
    Returns ``{'spec', 'applied', 'skipped'}``.
    """
    if mode not in ('fill', 'replace', 'manual'):
        raise ValueError(mode)
    values = clean_values(values)
    if locks is not None and (not isinstance(locks, list) or not all(isinstance(x, str) for x in locks)
                              or set(locks) - ALL_FIELDS):
        raise ProductError(400, 'Invalid locks')
    now = time.time()
    async with engine.begin() as c:
        await _lock_product(c, filament_id)
        exists = (await c.execute(select(pp_filament_spec).where(pp_filament_spec.c.filament_id == filament_id)
                                  .with_for_update())).first()
        spec = _row_spec(exists)
        current, provenance, applied, skipped = _merged(spec, values, source, mode=mode, actor=actor, now=now,
                                                        overwrite_manual=overwrite_manual)
        lock_list = list(spec['locks'])
        if locks is not None:
            lock_list = sorted(set(locks))
        row = {'color_name': current.get('color_name'), 'finish': current.get('finish'),
               'product_url': current.get('product_url'),
               'specs': {k: current[k] for k in SPEC_FIELDS if current.get(k) not in (None, '')},
               'provenance': provenance, 'locks': lock_list, 'updated_at': now}
        if exists is None:
            await c.execute(insert(pp_filament_spec).values(filament_id=filament_id, **row))
        else:
            await c.execute(update(pp_filament_spec).where(pp_filament_spec.c.filament_id == filament_id).values(**row))
    if audit and (applied or locks is not None):
        audit(actor, f'product.spec.{mode}', filament_id, {'fields': applied, 'source': source.get('source'),
                                                           'skipped': skipped})
    return {'spec': {**row}, 'applied': applied, 'skipped': skipped}


# -- photographs ------------------------------------------------------------------------
def _image(row) -> dict:
    d = dict(row._mapping)
    return {'id': d['sha256'], 'kind': d['kind'], 'filament_id': d['filament_id'], 'spool_id': d['spool_id'],
            'width': d['width'], 'height': d['height'], 'source': d['source'], 'license': d['license'],
            'created_at': d['created_at'], 'url': f'/api/uploads/{d["sha256"]}'}


async def attach_image(engine: AsyncEngine, digest: str, *, kind: str, filament_id: int | None = None,
                       spool_id: int | None = None, actor: str | None, source: str | None = None,
                       meta: dict | None = None) -> dict:
    """Link an uploaded image to a product and/or a spool (idempotent)."""
    if not isinstance(digest, str) or not DIGEST.fullmatch(digest):
        raise ProductError(400, 'Invalid image id')
    if kind not in IMAGE_KINDS:
        raise ProductError(400, 'Invalid image kind')
    values = {'kind': kind, 'filament_id': filament_id, 'spool_id': spool_id}
    if source:
        values['source'] = source[:500]
    async with engine.begin() as c:
        row = (await c.execute(select(pp_image).where(pp_image.c.sha256 == digest))).first()
        if row is None:
            meta = meta or {}
            await c.execute(insert(pp_image).values(id=digest[:32], sha256=digest, mime='image/jpeg',
                                                    size=int(meta.get('size') or 0), width=meta.get('width'),
                                                    height=meta.get('height'), actor=actor, created_at=time.time(),
                                                    **{'source': 'upload', **values}))
        else:
            # The same bytes attached again (e.g. a product photo also chosen for a spool): add the new link
            # without taking the image from its first owner. A product photo stays a product photo.
            old = row._mapping
            merged = {'filament_id': filament_id if filament_id is not None else old['filament_id'],
                      'spool_id': spool_id if spool_id is not None else old['spool_id'],
                      'kind': old['kind'] if old['kind'] == 'product' and old['filament_id'] is not None else kind}
            if 'source' in values and old['kind'] == merged['kind']:
                merged['source'] = values['source']
            await c.execute(update(pp_image).where(pp_image.c.sha256 == digest).values(**merged))
        row = (await c.execute(select(pp_image).where(pp_image.c.sha256 == digest))).first()
    return _image(row)


async def detach_image(engine: AsyncEngine, digest: str) -> bool:
    if not isinstance(digest, str) or not DIGEST.fullmatch(digest):
        raise ProductError(400, 'Invalid image id')
    async with engine.begin() as c:
        res = await c.execute(update(pp_image).where(pp_image.c.sha256 == digest)
                              .values(filament_id=None, spool_id=None))
    return res.rowcount > 0


async def images_for(engine: AsyncEngine, filament_id: int | None = None, spool_id: int | None = None) -> list[dict]:
    conds = []
    if filament_id is not None:
        conds.append(pp_image.c.filament_id == filament_id)
    if spool_id is not None:
        conds.append(pp_image.c.spool_id == spool_id)
    if not conds:
        return []
    async with engine.connect() as c:
        rows = (await c.execute(select(pp_image).where(or_(*conds)).order_by(pp_image.c.created_at))).all()
    order = {'spool_photo': 0, 'product': 1, 'label_photo': 2}
    return sorted((_image(r) for r in rows), key=lambda i: (order.get(i['kind'], 3), i['created_at']))


async def cover_photos(engine: AsyncEngine) -> tuple[dict, dict]:
    """Best photo per product and per spool for inventory cards: {filament_id: id}, {spool_id: id}."""
    async with engine.connect() as c:
        rows = (await c.execute(select(pp_image.c.sha256, pp_image.c.kind, pp_image.c.filament_id, pp_image.c.spool_id)
                                .where(or_(pp_image.c.filament_id.isnot(None), pp_image.c.spool_id.isnot(None)))
                                .order_by(pp_image.c.created_at))).all()
    rank = {'product': 0, 'label_photo': 1, 'spool_photo': 2}
    products: dict[int, tuple] = {}
    spools: dict[int, str] = {}
    for digest, kind, fid, sid in rows:
        if sid is not None and kind == 'spool_photo' and sid not in spools:
            spools[sid] = digest
        if fid is not None and kind != 'spool_photo':
            best = products.get(fid)
            if best is None or rank.get(kind, 3) < best[0]:
                products[fid] = (rank.get(kind, 3), digest)
    return {k: v[1] for k, v in products.items()}, spools


async def spool_ids_for(engine: AsyncEngine, filament_id: int) -> list[int]:
    from sqlalchemy import text
    async with engine.connect() as c:
        return [r[0] for r in (await c.execute(text('SELECT id FROM spool WHERE filament_id = :f ORDER BY id'),
                                               {'f': filament_id})).all()]


__all__ = ['SPEC_FIELDS', 'COLUMN_FIELDS', 'ProductError', 'clean_values', 'clean_source', 'get_spec', 'merge_spec',
           'flat', 'attach_image', 'detach_image', 'images_for', 'cover_photos', 'spool_ids_for']


async def note_column_provenance(engine: AsyncEngine, filament_id: int, sources: dict, only_missing: bool = False) -> None:
    """Record where inventory-column values (density, weights, diameter, colour) came from, beside the spec
    provenance. only_missing keeps provenance that is already recorded (registration into an existing product)."""
    sources = {k: v for k, v in sources.items() if k in COLUMN_PROVENANCE and isinstance(v, dict)}
    if not sources:
        return
    now = time.time()
    async with engine.begin() as c:
        await _lock_product(c, filament_id)
        row = (await c.execute(select(pp_filament_spec).where(pp_filament_spec.c.filament_id == filament_id)
                               .with_for_update())).first()
        spec = _row_spec(row)
        if only_missing:
            sources = {k: v for k, v in sources.items() if k not in spec['provenance']}
        provenance = {**spec['provenance'], **{k: {**v, 'at': now} for k, v in sources.items()}}
        if row is None:
            await c.execute(insert(pp_filament_spec).values(filament_id=filament_id, specs={}, provenance=provenance,
                                                             locks=[], updated_at=now))
        else:
            await c.execute(update(pp_filament_spec).where(pp_filament_spec.c.filament_id == filament_id)
                            .values(provenance=provenance, updated_at=now))
