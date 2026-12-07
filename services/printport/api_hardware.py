"""Hardware image library: which picture represents each printer and filament unit on the Live page.

Sources, in the order a device uses them:
  1. a photo uploaded on this installation (sanitised like every upload: re-encoded JPEG, no EXIF/GPS/XMP), kept in
     the installation's own data and never sent anywhere;
  2. a bundled photo whose licence allows redistribution (manufacturer photos with written permission or published
     by the manufacturer itself under the AGPL; community photos under CC BY / CC BY-SA / public domain), credited in
     the catalogue and in the UI;
  3. Printport's own illustrations (always available, drawn live from telemetry).

A selection may carry slot anchors (normalised 0..1 positions) so the live filament overlay (colour, remaining
amount, feeding, RFID, warnings) sits on the slots of the photographed unit. Nothing here talks to a printer.
"""
from __future__ import annotations

import asyncio
import json
import re
import time
from functools import lru_cache
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request

from services.printport import config
from services.printport.api_store import actor, write_body
from services.printport.imaging import MAX_UPLOAD, SUPPORTED_TEXT, ImageRejected, UploadStore, sanitize

router = APIRouter()

SETTING = 'hardware_images'
CATALOG_FILE = Path(__file__).parent / 'static' / 'hardware' / 'catalog.json'
# A unit is named by its printer and its persisted feeder index (0-255): enclosures 0-3, declared feeders from 100,
# Bambu AMS HT from 128, the Creality spool holder from 240 and the Bambu external spool at 254. Every spelling
# accepted before 0.9.0-beta.3 (one or two digits, also with a leading zero such as 01) stays valid, so selections
# stored under it can still be changed and removed.
TARGET_RE = re.compile(r'^(printer|unit):[A-Za-z0-9._-]{1,80}(:([0-9]{1,2}|[1-9][0-9]{2}))?$')
MAX_UNIT_INDEX = 255
SOURCES = ('auto', 'illustration', 'bundled', 'upload')
MAX_ANCHORS = 32
MAX_TARGETS = 64
ALLOWED_LICENSES = {'CC0-1.0', 'PDM-1.0', 'CC-BY-2.0', 'CC-BY-3.0', 'CC-BY-4.0', 'CC-BY-SA-2.0', 'CC-BY-SA-3.0',
                    'CC-BY-SA-4.0', 'manufacturer-permission',
                    # A manufacturer's own product image, published by that manufacturer under the AGPL in its
                    # open-source slicer (the source file and commit are recorded in the catalogue and SOURCES.md).
                    'AGPL-3.0-only'}
# Licences accepted only for a manufacturer's own publication: the file sits under manufacturer/ and the credit links
# a file at a pinned commit in one of the manufacturers' own repositories below. Anything else is never offered.
MANUFACTURER_ONLY_LICENSES = {'AGPL-3.0-only'}
MANUFACTURER_REPOSITORIES = {'CrealityOfficial/CrealityPrint',   # Creality's slicer, committed from creality.com
                             'bambulab/BambuStudio'}             # Bambu Lab's slicer, committed from bambulab.com
PINNED_SOURCE = re.compile(r'https://github\.com/([A-Za-z0-9._-]+/[A-Za-z0-9._-]+)/blob/[0-9a-f]{40}/\S+')


def _licensed(e: dict) -> bool:
    credit = e.get('credit') or {}
    if credit.get('license') not in ALLOWED_LICENSES:      # never ship an image without a redistributable licence
        return False
    if credit.get('license') in MANUFACTURER_ONLY_LICENSES:
        pinned = PINNED_SOURCE.fullmatch(str(credit.get('source', '')))
        return str(e.get('file', '')).startswith('manufacturer/') and bool(pinned) and pinned.group(1) in MANUFACTURER_REPOSITORIES
    return True


@lru_cache(maxsize=1)
def catalog() -> tuple[dict, ...]:
    """Bundled images. Each entry: id, kind (printer|unit), title, match (regular expressions tried against the
    printer's name/model or the unit's kind), file (under /static/hardware/), width, height, anchors, credit."""
    try:
        entries = json.loads(CATALOG_FILE.read_text())['images']
    except (OSError, ValueError, KeyError):
        return ()
    out = []
    for e in entries:
        if _licensed(e):
            out.append(e)
    return tuple(out)


def _bundled(image_id: str) -> dict | None:
    return next((e for e in catalog() if e['id'] == image_id), None)


def match(kind: str, text: str) -> dict | None:
    """Best bundled image for a printer (kind='printer', text=name and model) or unit (kind='unit', text=unit kind)."""
    text = (text or '').strip()
    if not text:
        return None
    for e in catalog():
        if e['kind'] == kind and any(re.search(rx, text, re.I) for rx in e.get('match', [])):
            return e
    return None


def _anchors(value) -> list[dict]:
    if value is None:
        return []
    if not isinstance(value, list) or len(value) > MAX_ANCHORS:
        raise HTTPException(400, f'anchors: a list of at most {MAX_ANCHORS} points')
    out = []
    for a in value:
        if not isinstance(a, dict):
            raise HTTPException(400, 'anchors: each point is {x, y, r}')
        try:
            x, y = float(a['x']), float(a['y'])
            r = float(a.get('r', 0.07))
        except (KeyError, TypeError, ValueError, OverflowError) as exc:
            raise HTTPException(400, 'anchors: x and y are numbers between 0 and 1') from exc
        if not (0 <= x <= 1 and 0 <= y <= 1 and 0.01 <= r <= 0.3):
            raise HTTPException(400, 'anchors: x and y between 0 and 1, r between 0.01 and 0.3')
        out.append({'x': round(x, 4), 'y': round(y, 4), 'r': round(r, 4)})
    return out


def _selections(request: Request) -> dict:
    value = request.app.state.store.get_settings().get(SETTING)
    return value if isinstance(value, dict) else {}


def _save(request: Request, selections: dict) -> None:
    store = request.app.state.store
    store.put_settings({**store.get_settings(), SETTING: selections}, actor(request))


def _uploads(request: Request) -> UploadStore:
    directory = config.upload_dir()
    if not directory:
        raise HTTPException(503, 'Image uploads are not configured')
    return UploadStore(directory)


def _target(target: str) -> str:
    m = TARGET_RE.match(target or '')
    if not m or (m.group(3) is not None and int(m.group(3)) > MAX_UNIT_INDEX):
        raise HTTPException(400, 'Invalid device')
    return target


def _photo(sel: dict | None) -> dict | None:
    """The owner's own photo kept for this device, whichever picture is chosen now. Records written before the photo
    was kept separately (a top-level digest) are read too."""
    if not sel:
        return None
    photo = sel.get('photo')
    if isinstance(photo, dict) and photo.get('digest'):
        return photo
    if sel.get('digest'):
        return {'digest': sel['digest'], 'width': sel.get('width'), 'height': sel.get('height'),
                'anchors': sel.get('anchors') or []}
    return None


def _record(source: str, now: int, *, photo: dict | None = None, anchors: list | None = None,
            image_id: str | None = None) -> dict:
    """One device's selection. The owner's photo is written twice: under 'photo' (this release) and as the top-level
    digest, width, height that the previous release reads, so an image-only rollback keeps an uploaded photo usable."""
    if source == 'upload' and photo:
        anchors = photo.get('anchors') or []
    sel: dict = {'source': source, 'anchors': anchors or [], 'updated_at': now}
    if image_id:
        sel['image_id'] = image_id
    if photo:
        sel['photo'] = photo
        sel.update(digest=photo['digest'], width=photo.get('width'), height=photo.get('height'))
    return sel


def held_photo_digests(request: Request) -> set[str]:
    """Every photo the library keeps, whether or not its picture is the one chosen now. Identification and other AI
    calls send only label photos to providers, so these are refused there."""
    out = set()
    for sel in _selections(request).values():
        photo = _photo(sel)
        if photo:
            out.add(photo['digest'])
    return out


def _public(sel: dict | None) -> dict:
    """What the browser gets for one selection. An uploaded photo is referenced by URL, never embedded, and stays
    available as 'photo' whatever picture is chosen, so switching never makes it inaccessible."""
    if not sel:
        return {'source': 'auto', 'anchors': []}
    photo = _photo(sel)
    source = sel.get('source', 'auto')
    out = {'source': source, 'anchors': sel.get('anchors') or []}
    if source == 'bundled':
        out['image_id'] = sel.get('image_id')
    if source == 'upload' and photo:
        out['anchors'] = photo.get('anchors') or []
    if photo:
        out['photo'] = {'url': f'/api/uploads/{photo["digest"]}', 'width': photo.get('width'),
                        'height': photo.get('height'), 'anchors': photo.get('anchors') or [],
                        'attached': photo.get('attached')}
    if source == 'upload' and photo:      # the chosen picture is the photo: its URL and size, as before
        out.update(url=out['photo']['url'], width=photo.get('width'), height=photo.get('height'))
    return out


@router.get('/api/hardware/images')
async def hardware_images(request: Request):
    """Bundled image catalogue (with credits) and this installation's choices per printer and unit."""
    return {'catalog': [{k: e.get(k) for k in ('id', 'kind', 'title', 'match', 'width', 'height', 'anchors', 'credit')}
                        | {'url': '/static/hardware/' + e['file']} for e in catalog()],
            'selections': {t: _public(s) for t, s in _selections(request).items()}}


@router.put('/api/hardware/images/{target}')
async def choose_hardware_image(target: str, request: Request):
    """Choose the picture for one device: auto, illustration, a bundled image, or the owner's photo (with anchors).

    The owner's photo is kept with the device whatever is chosen, so it can always be chosen again. Slot anchors are
    kept per picture: the bundled picture's anchors with the bundled image, the photo's own with the photo."""
    target = _target(target)
    body = await write_body(request)
    if not isinstance(body, dict) or body.get('source') not in SOURCES:
        raise HTTPException(400, f'source: one of {", ".join(SOURCES)}')
    selections = _selections(request)
    photo = _photo(selections.get(target))
    source = body['source']
    now = int(time.time())
    if source == 'auto':
        if photo:
            selections[target] = _record('auto', now, photo=photo)
        else:
            selections.pop(target, None)
    else:
        if source == 'bundled':
            entry = _bundled(str(body.get('image_id') or ''))
            if entry is None or not target.startswith(entry['kind'] + ':'):
                raise HTTPException(400, 'Unknown bundled image for this device')
            sel = _record('bundled', now, photo=photo, anchors=_anchors(body.get('anchors')), image_id=entry['id'])
        elif source == 'upload':
            if not photo:
                raise HTTPException(409, 'Upload a photo for this device first')
            if body.get('digest') is not None and body['digest'] != photo['digest']:
                # the anchors were placed on another photo: refuse rather than apply them to this one
                raise HTTPException(409, 'The photo changed since it was shown; reload the picture and try again')
            # the photo's slot anchors are kept when a request does not send them
            anchors = _anchors(body['anchors']) if 'anchors' in body else (photo.get('anchors') or [])
            sel = _record('upload', now, photo={**photo, 'anchors': anchors})
        else:
            sel = _record(source, now, photo=photo)
        if target not in selections and len(selections) >= MAX_TARGETS:
            raise HTTPException(409, 'Too many devices with their own picture')
        selections[target] = sel
    _save(request, selections)
    return {'target': target, 'selection': _public(selections.get(target))}


@router.delete('/api/hardware/images/{target}/photo')
async def remove_hardware_photo(target: str, request: Request, digest: str | None = None,
                                attached: int | None = None):
    """Remove the owner's photo from one device. A device whose picture was the photo returns to Automatic and frees
    its place in the library. A device with a bundled or illustration choice keeps that choice, and its place, until
    it is set to Automatic; only the photo is removed. The stored file stays on this installation, since other devices
    or the identification history may use the same file. With `digest`, the removal applies only to that photo, so a
    request made for a photo that has since been replaced is refused rather than removing the new one."""
    target = _target(target)
    selections = _selections(request)
    sel = selections.get(target)
    photo = _photo(sel)
    if photo is None:
        raise HTTPException(404, 'This device has no photo')
    if digest is not None and digest != photo['digest']:
        raise HTTPException(409, 'The photo changed since it was shown; reload the picture and try again')
    if attached is not None and attached != photo.get('attached'):
        # the same bytes may have been attached again since: remove only the attachment that was shown
        raise HTTPException(409, 'The photo was attached again since it was shown; reload the picture and try again')
    if sel.get('source') in ('auto', 'upload'):
        selections.pop(target, None)
    else:
        selections[target] = _record(sel['source'], int(time.time()), anchors=sel.get('anchors') or [],
                                     image_id=sel.get('image_id'))
    _save(request, selections)
    return {'target': target, 'selection': _public(selections.get(target))}


@router.post('/api/hardware/images/{target}/photo', status_code=201)
async def upload_hardware_photo(target: str, request: Request):
    """Upload a photo of this installation's own printer or unit. Converted to JPEG with all metadata removed and
    kept only in this installation's data. Slot anchors start empty; place them with PUT."""
    if not config.origin_ok(request.headers):
        raise HTTPException(403, 'Invalid origin')
    target = _target(target)
    ctype = (request.headers.get('content-type') or '').split(';')[0].strip().lower()
    if ctype and not (ctype.startswith('image/') or ctype == 'application/octet-stream'):
        raise HTTPException(415, f'Upload a {SUPPORTED_TEXT} image')
    current = _selections(request)
    if target not in current and len(current) >= MAX_TARGETS:      # refused before anything is stored
        raise HTTPException(409, 'Too many devices with their own picture')
    raw = bytearray()
    async for chunk in request.stream():
        raw.extend(chunk)
        if len(raw) > MAX_UPLOAD:
            raise HTTPException(413, 'Image must be at most 12 MB')
    try:
        jpeg, width, height = await asyncio.to_thread(sanitize, bytes(raw), 1600)
    except ImageRejected as exc:
        raise HTTPException(exc.status, str(exc)) from exc
    digest = _uploads(request).save(jpeg)
    store = request.app.state.store
    if not store.one('SELECT id FROM uploads WHERE sha256=?', (digest,)):
        store.insert('uploads', {'id': digest[:32], 'sha256': digest, 'kind': 'hardware_photo', 'mime': 'image/jpeg',
                                 'size': len(jpeg), 'width': width, 'height': height, 'source': 'upload',
                                 'actor': actor(request)}, actor(request), 'upload.create')
    selections = _selections(request)
    if target not in selections and len(selections) >= MAX_TARGETS:
        raise HTTPException(409, 'Too many devices with their own picture')
    now = int(time.time())
    selections[target] = _record('upload', now,
                                 photo={'digest': digest, 'width': width, 'height': height, 'anchors': [], 'attached': now})
    _save(request, selections)
    return {'target': target, 'selection': _public(selections[target])}


@router.get('/static/hardware/{folder}/{name}')
async def bundled_hardware_image(folder: str, name: str):
    """Only files listed in the catalogue (with an allowed licence) are served; never an arbitrary path."""
    from fastapi.responses import FileResponse
    rel = f'{folder}/{name}'
    entry = next((e for e in catalog() if e['file'] == rel), None)
    if entry is None or not rel.endswith('.webp'):
        raise HTTPException(404)
    path = CATALOG_FILE.parent / entry['file']          # the catalogue's own value, not the request's
    if not path.is_file():
        raise HTTPException(404)
    return FileResponse(path, media_type='image/webp', headers={'Cache-Control': 'public, max-age=86400',
                                                                'X-Content-Type-Options': 'nosniff'})
