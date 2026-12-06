"""AI providers, image uploads and AI-assisted filament identification.

* Providers are integrations rows; API keys are encrypted secrets, never returned.
* Uploads: raw image body (JPEG/PNG/WebP ≤ 12 MB) → verified, re-encoded without
  metadata, stored content-addressed; only the digest is returned.
* Identification results are proposals (pp_ai_result, status ``proposed``) with the
  provider, model and sources recorded; nothing is written to the inventory here.
All mutations need the Authentik session plus the CSRF origin/header check.
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import os
import time
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response

from services.printport import ai, ai_identity, ai_router, config, identify, research, webimport
from services.printport.store import new_id
from services.printport.api_store import actor, write_body
from services.printport.imaging import (FORMAT_NAMES, MAX_UPLOAD, SUPPORTED_TEXT, ImageRejected, UploadStore,
                                            describe, sanitize, sniff)

log = logging.getLogger('printport.ai')
router = APIRouter()
MAX_IMAGES = 6
CACHE_SECONDS = 30 * 86400


def _store(request: Request):
    return request.app.state.store


def _uploads(request: Request) -> UploadStore:
    directory = config.upload_dir()
    if not directory:
        raise HTTPException(503, 'Image uploads are not configured')
    current = getattr(request.app.state, 'uploads', None)
    if current is None or str(current.dir) != str(directory):
        request.app.state.uploads = UploadStore(directory)
    return request.app.state.uploads


PERSONAL_HEADER = 'X-Printport-Personal-Sign-In'


def _raise(exc: ai.AIError):
    # A refusal at the personal authorization boundary: the page can offer "sign in as yourself" (no-login mode).
    headers = {PERSONAL_HEADER: 'required'} if exc.action == 'personal_sign_in' else None
    raise HTTPException(exc.status, str(exc), headers=headers) from exc


def _pid(body: dict) -> str | None:
    """The provider a request names, if any: an ID string, never another JSON type (400)."""
    pid = body.get('provider_id')
    if pid is not None and not isinstance(pid, str):
        raise HTTPException(400, 'provider_id must be a provider ID')
    return pid or None


def _provider_row(request: Request, provider_id: str) -> dict:
    row = _store(request).get('integrations', provider_id)
    if not row or row['kind'] != 'ai_provider':
        raise HTTPException(404, 'Provider not found')
    return row


def _provider(request: Request, provider_id: str) -> dict:
    return ai.public(_store(request), _provider_row(request, provider_id))


# -- providers -----------------------------------------------------------------------
@router.get('/api/ai/providers')
async def list_providers(request: Request):
    store = _store(request)
    client = ai.AIClient(store)
    states = ai_router.states(store)
    now = time.time()
    providers = [{**p, 'paused': states[p['id']] if (states.get(p['id']) or {}).get('until', 0) > now else None}
                 for p in client.providers()]
    return {'providers': providers, 'kinds': [{'kind': k, **v} for k, v in ai.KINDS.items()],
            'unavailable': ai.UNAVAILABLE, 'purposes': list(ai.PURPOSES), 'tasks': ai_router.TASKS,
            'routing': ai_router.routing(store), 'secrets_available': store.secrets_available}


@router.post('/api/ai/providers', status_code=201)
async def create_provider(request: Request):
    body = await write_body(request)
    try:
        cfg, key, _ = ai.validate_provider(body, partial=False)
        cfg['base_url'] = ai.finalize_base(cfg['kind'], cfg.get('base_url'))
    except ai.AIError as exc:
        _raise(exc)
    if ai.KINDS[cfg['kind']]['needs_key'] and not key:
        raise HTTPException(400, 'This provider needs an API key')
    if key and not cfg['base_url'].startswith('https://'):
        raise HTTPException(400, 'A provider with an API key must use https')
    store = _store(request)
    if key and not store.secrets_available:
        raise HTTPException(503, 'Secret storage is not configured; API keys cannot be saved')
    name = cfg.pop('name')
    enabled = cfg.pop('enabled', True)
    cfg.setdefault('purposes', list(ai.PURPOSES))
    row = store.insert('integrations', {'kind': 'ai_provider', 'name': name, 'config': cfg, 'enabled': enabled},
                       actor(request), 'ai.provider.create')
    if key:
        store.set_secret(ai.secret_name(row['id']), key, actor(request))
    return ai.public(store, store.get('integrations', row['id']))


_origin = ai.origin


@router.patch('/api/ai/providers/{provider_id}')
async def update_provider(provider_id: str, request: Request):
    body = await write_body(request)
    row = _provider_row(request, provider_id)
    try:
        cfg, key, clear = ai.validate_provider(body, partial=True)
        merged = {**row['config'], **{k: v for k, v in cfg.items() if k not in ('name', 'enabled')}}
        merged['base_url'] = ai.finalize_base(merged['kind'], merged.get('base_url'))
    except ai.AIError as exc:
        _raise(exc)
    store = _store(request)
    if not key and not clear and _origin(row['config']) != _origin(merged) \
            and store.has_secret(ai.secret_name(provider_id)):
        # a stored key is never carried to another provider or address
        raise HTTPException(400, 'Enter the API key again for the new address, or remove the stored key')
    if (key or (not clear and store.has_secret(ai.secret_name(provider_id)))) \
            and not merged['base_url'].startswith('https://'):
        raise HTTPException(400, 'A provider with an API key must use https')
    if key and not store.secrets_available:          # checked before anything is saved
        raise HTTPException(503, 'Secret storage is not configured')
    values = {'config': merged}
    if 'name' in cfg:
        values['name'] = cfg['name']
    if 'enabled' in cfg:
        values['enabled'] = cfg['enabled']
    # The row and the secret are separate writes (they cannot share one transaction on both stores), so a failure
    # part-way puts back what was there: the request then changes nothing.
    name, who = ai.secret_name(provider_id), actor(request)
    moved = _origin(row['config']) != _origin(merged)
    had = store.has_secret(name)
    previous = store.reveal_secret(name) if had and (key or clear or moved) else None   # kept in memory only
    old_values = {'config': row['config'], 'name': row['name'], 'enabled': row['enabled']}

    def put_back_secret():
        if previous is not None:
            store.set_secret(name, previous, who)
        elif not had:
            store.delete_secret(name, who)

    if moved:
        # A new kind or address: the old key goes first and the new key is saved only after the new address, so
        # no reader ever sees the new key with the old address, or the old key with the new one (ai.AIClient._bound).
        if had:
            store.delete_secret(name, who)
        try:
            store.update('integrations', provider_id, values, who, 'ai.provider.update')
            if key:
                store.set_secret(name, key, who)
        except Exception:
            store.update('integrations', provider_id, old_values, who, 'ai.provider.update.reverted')
            put_back_secret()      # after the old address is back
            raise
    else:
        # Same destination: the key is replaced (or cleared) first; a failed row write then restores it.
        if key:
            store.set_secret(name, key, who)
        elif clear and had:
            store.delete_secret(name, who)
        try:
            store.update('integrations', provider_id, values, who, 'ai.provider.update')
        except Exception:
            if key or clear:
                put_back_secret()
            raise
    return _provider(request, provider_id)


@router.delete('/api/ai/providers/{provider_id}', status_code=204)
async def delete_provider(provider_id: str, request: Request):
    await write_body(request)
    _provider_row(request, provider_id)
    store = _store(request)
    if row_kind(store, provider_id) == 'chatgpt':
        from services.printport import chatgpt_auth
        await chatgpt_auth.revoke(store, provider_id, actor(request))
    store.delete_secret(ai.secret_name(provider_id), actor(request))
    store.delete('integrations', provider_id, actor(request))


def row_kind(store, provider_id: str) -> str | None:
    row = store.get('integrations', provider_id)
    return (row or {}).get('config', {}).get('kind')


@router.post('/api/ai/providers/{provider_id}/test')
async def test_provider(provider_id: str, request: Request):
    await _csrf_only(request)
    provider = _provider(request, provider_id)
    client = ai.AIClient(_store(request))
    if provider.get('kind') in ai.CATALOGUE_KINDS:
        try:   # a ChatGPT plan or Anthropic provider without models gets the account's defaults
            provider = await client.ensure_default_models(provider, actor(request))
        except ai.AIError:
            pass   # the diagnosis below reports the connection problem
    result = await client.diagnose(provider)
    if result['ok']:
        ai_router.clear_pause(_store(request), provider_id, actor(request))
    row = _provider_row(request, provider_id)
    _store(request).update('integrations', provider_id, {'config': {**row['config'], 'last_test': {
        'at': time.time(), 'ok': result['ok']}}}, actor(request), 'ai.provider.test')
    _store(request).audit(actor(request), 'ai.provider.tested', provider_id, {'ok': bool(result['ok'])})   # history: the outcome
    return result


@router.get('/api/ai/providers/{provider_id}/models')
async def provider_models(provider_id: str, request: Request):
    provider = _provider(request, provider_id)
    try:
        models = await ai.AIClient(_store(request)).models(provider)
    except ai.AIError as exc:
        _raise(exc)
    out = {'models': models}
    if provider['kind'] in ai.CATALOGUE_KINDS:
        text, vision = ai.AIClient.default_models(provider['kind'], models)
        out['defaults'] = {'model': text, 'vision_model': vision}
    return out


async def _csrf_only(request: Request):
    if not config.origin_ok(request.headers):
        raise HTTPException(403, 'Invalid origin')


# -- uploads -------------------------------------------------------------------------
@router.post('/api/uploads', status_code=201)
async def upload(request: Request):
    await _csrf_only(request)
    # The declared type is only a hint (iPhones send image/heic, some browsers send nothing for HEIC files);
    # the format is detected from the bytes by sanitize(). Obviously non-image declarations are refused early.
    ctype = (request.headers.get('content-type') or '').split(';')[0].strip().lower()
    if ctype and not (ctype.startswith('image/') or ctype == 'application/octet-stream'):
        raise HTTPException(415, f'Upload a {SUPPORTED_TEXT} image')
    raw = bytearray()
    async for chunk in request.stream():
        raw.extend(chunk)
        if len(raw) > MAX_UPLOAD:
            raise HTTPException(413, 'Image must be at most 12 MB')
    raw = bytes(raw)
    try:
        jpeg, width, height = await asyncio.to_thread(sanitize, raw)
    except ImageRejected as exc:
        raise HTTPException(exc.status, str(exc)) from exc
    original = sniff(raw)
    digest = _uploads(request).save(jpeg)
    store = _store(request)
    if not store.one('SELECT id FROM uploads WHERE sha256=?', (digest,)):
        store.insert('uploads', {'id': digest[:32], 'sha256': digest, 'kind': 'label_photo', 'mime': 'image/jpeg',
                                 'size': len(jpeg), 'width': width, 'height': height, 'source': 'upload',
                                 'actor': actor(request)}, actor(request), 'upload.create')
        if original != 'JPEG':
            info = await asyncio.to_thread(describe, raw)
            store.audit(actor(request), 'upload.convert', digest[:16], {**info, 'to': 'JPEG', 'width_out': width,
                                                                       'height_out': height})
    return {'id': digest, 'width': width, 'height': height, 'size': len(jpeg),
            'original_format': FORMAT_NAMES.get(original or '', original)}


@router.get('/api/uploads/{digest}')
async def get_upload(digest: str, request: Request):
    try:
        data = _uploads(request).read(digest)
    except ImageRejected as exc:
        raise HTTPException(404) from exc
    if data is None:
        raise HTTPException(404)
    # no-store: after a sign-out or a change of person on a shared browser, the access check runs again
    return Response(data, media_type='image/jpeg', headers={'Cache-Control': 'no-store',
                                                           'X-Content-Type-Options': 'nosniff'})


# -- identification --------------------------------------------------------------------
def cache_usable(row: dict, person: dict | None) -> bool:
    """A result produced on someone's ChatGPT plan is reused only for that same person; anyone else gets a fresh
    run on a provider they may use (results from shared providers are reused as before)."""
    meta = ((row.get('result') or {}).get('meta') or {}) if isinstance(row.get('result'), dict) else {}
    if meta.get('kind') != 'chatgpt':
        return True
    return bool(person and meta.get('plan_of') and meta['plan_of'] == person.get('id'))


def _cached(request: Request, kind: str, input_hash: str, provider_id: str | None = None, task: str | None = None):
    """A recent result for the same input. When the request names a provider, only that provider's result is
    reused, and only while that provider may still serve this task for this person."""
    person = ai_identity.peek()
    if provider_id:
        if not isinstance(provider_id, str) or not ai_router.plan(_store(request), task or kind, provider_id)['candidates']:
            return None
    rows = _store(request).query('SELECT * FROM ai_results WHERE kind=? AND input_hash=? ORDER BY created_at DESC LIMIT 20',
                                 (kind, input_hash))
    for row in rows:
        if time.time() - row['created_at'] >= CACHE_SECONDS:
            break
        if row['status'] in ('proposed', 'accepted') and cache_usable(row, person):
            if provider_id and (((row.get('result') or {}).get('meta') or {}).get('provider_id') != provider_id):
                continue
            return row
    return None


async def _matches(request: Request, proposal: dict) -> dict:
    """The one post-identification step shared by Add Spool, AI Import and the provider test: the label record
    (printed code kept apart from verified barcodes) and exact versus similar catalog products."""
    from services.printport import labelmatch
    try:
        return await labelmatch.match(request.app, proposal)
    except Exception as exc:  # noqa: BLE001 - enrichment must never lose the identification itself
        log.warning('catalog matching failed: %s', type(exc).__name__)
        return {'label': labelmatch.label_record(proposal), 'exact': [], 'similar': [],
                'status': {'error': type(exc).__name__}}


def _ai_read(request: Request, digest) -> bytes | None:
    """Read an uploaded image for an AI call. Hardware photos stay on this installation: a digest the hardware library
    keeps (active or retained) is refused here, whatever upload row it shares with other pictures."""
    from services.printport.api_hardware import held_photo_digests
    if str(digest) in held_photo_digests(request):
        raise HTTPException(400, 'This picture is one of your hardware photos and is not sent to AI')
    return _uploads(request).read(str(digest))


def _read_images(request: Request, digests) -> list[bytes]:
    if not isinstance(digests, list) or not 1 <= len(digests) <= MAX_IMAGES:
        raise HTTPException(400, f'Send 1–{MAX_IMAGES} uploaded image ids')
    out = []
    for digest in digests:
        try:
            data = _ai_read(request, digest)
        except ImageRejected as exc:
            raise HTTPException(400, 'Invalid image id') from exc
        if data is None:
            raise HTTPException(404, 'Image not found; upload it again')
        out.append(data)
    return out


def _cache_hit(request: Request, task: str, meta: dict) -> None:
    ai_router.record(_store(request), run_id=new_id(), task=task, provider=None,
                     model=(meta or {}).get('model'), ok=True, cached=True, elapsed_ms=0,
                     meta={k: (meta or {}).get(k) for k in ('provider_id', 'provider', 'kind', 'model')},
                     actor=actor(request))


def _save(request: Request, kind: str, input_hash: str, proposal: dict, meta: dict, sources: list) -> dict:
    row = _store(request).insert('ai_results', {
        'kind': kind, 'input_hash': input_hash, 'provider': (meta or {}).get('provider'), 'model': (meta or {}).get('model'),
        'result': {'proposal': proposal, 'meta': meta}, 'sources': sources, 'status': 'proposed',
        'actor': actor(request)}, actor(request), f'ai.{kind}')
    return row


@router.post('/api/ai/identify/photo')
async def identify_photo(request: Request):
    body = await write_body(request)
    if not isinstance(body, dict) or not isinstance(body.get('images'), list) or not 1 <= len(body['images']) <= MAX_IMAGES:
        raise HTTPException(400, f'Send 1–{MAX_IMAGES} uploaded image ids')
    uploads = _uploads(request)
    images = []
    for digest in body['images']:
        try:
            data = _ai_read(request, digest)
        except ImageRejected as exc:
            raise HTTPException(400, 'Invalid image id') from exc
        if data is None:
            raise HTTPException(404, 'Image not found; upload it again')
        images.append(data)
    input_hash = hashlib.sha256('|'.join(sorted(map(str, body['images']))).encode()).hexdigest()
    cached = None if body.get('refresh') else _cached(request, 'photo', input_hash, _pid(body), 'photo')
    was_cached = cached is not None
    if cached:
        proposal, meta = cached['result']['proposal'], cached['result']['meta']
        _cache_hit(request, 'photo', meta)
    else:
        client = ai.AIClient(_store(request))
        try:
            raw, meta = await ai_router.run(_store(request), 'photo', lambda p: client.complete_json(
                p, identify.SYSTEM, identify.PHOTO_PROMPT, identify.SCHEMA, images=images), actor(request),
                _pid(body))
        except ai.AIError as exc:
            _raise(exc)
        proposal = identify.normalize(raw)
        cached = _save(request, 'photo', input_hash, proposal, meta, [{'kind': 'image', 'id': d} for d in body['images']])
    return {'id': cached['id'], 'proposal': proposal, 'meta': meta, 'cached': was_cached,
            'matches': await _matches(request, proposal), 'images': body['images']}


@router.post('/api/ai/identify/url')
async def identify_url(request: Request):
    body = await write_body(request)
    if not isinstance(body, dict) or not isinstance(body.get('url'), str):
        raise HTTPException(400, 'Enter a product page URL')
    try:
        final_url, html = await webimport.fetch(body['url'])
    except webimport.ImportRejected as exc:
        raise HTTPException(exc.status, str(exc)) from exc
    page = webimport.extract(html)
    input_hash = hashlib.sha256((final_url + '|' + hashlib.sha256(html.encode()).hexdigest()).encode()).hexdigest()
    cached = None if body.get('refresh') else _cached(request, 'url', input_hash, _pid(body), 'url')
    was_cached = cached is not None
    if cached:
        proposal, meta = cached['result']['proposal'], cached['result']['meta']
        _cache_hit(request, 'url', meta)
    else:
        if ai_router.plan(_store(request), 'url', _pid(body))['candidates']:
            client = ai.AIClient(_store(request))
            try:
                raw, meta = await ai_router.run(_store(request), 'url', lambda p: client.complete_json(
                    p, identify.SYSTEM, identify.page_prompt(final_url, page), identify.SCHEMA), actor(request),
                    _pid(body))
                proposal = identify.normalize(raw)
            except ai.AIError as exc:
                _raise(exc)
        else:
            proposal, meta = identify.from_structured(page), {'provider': None, 'model': None,
                                                              'method': 'structured page data (no AI provider)'}
        cached = _save(request, 'url', input_hash, proposal, meta, [{'kind': 'url', 'url': final_url,
                                                                     'retrieved_at': time.time()}])
    return {'id': cached['id'], 'proposal': proposal, 'meta': meta, 'cached': was_cached, 'source_url': final_url,
            'page_title': page.get('title'), 'matches': await _matches(request, proposal)}


@router.post('/api/ai/results/{result_id}/{decision}')
async def decide(result_id: str, decision: str, request: Request):
    await _csrf_only(request)
    if decision not in ('accepted', 'rejected'):
        raise HTTPException(404)
    row = _store(request).get('ai_results', result_id)
    if not row:
        raise HTTPException(404)
    _store(request).update('ai_results', result_id, {'status': decision}, actor(request), f'ai.result.{decision}')
    return {'id': result_id, 'status': decision}


# -- provider test bench ------------------------------------------------------------------
COLOR_SYSTEM = ('You estimate the colour of 3D-printer filament from photos. Look only at the filament strands '
                'themselves (through a spool window or wound on the spool), never at the label, the spool body, '
                'packaging or the background. Answer with JSON only.')
COLOR_PROMPT = ('Estimate the sRGB colour of the visible filament as a 6-digit hex code, as it would look in '
                'neutral daylight. If no filament is visible, set filament_visible to false and color_hex to null.')
COLOR_SCHEMA = {'type': 'object', 'additionalProperties': False,
                'required': ['filament_visible', 'color_hex', 'confidence'],
                'properties': {'filament_visible': {'type': 'boolean'},
                               'color_hex': {'type': ['string', 'null'], 'pattern': '^#?[0-9A-Fa-f]{6}$'},
                               'confidence': {'type': 'string', 'enum': ['high', 'medium', 'low']}}}


@router.post('/api/ai/identify/color')
async def estimate_color(request: Request):
    """Estimate the filament colour from the photos when no authoritative colour code is known. The answer is
    always marked as an estimate (source "photo-estimate"); cached per set of photos."""
    body = await write_body(request)
    if not isinstance(body, dict):
        raise HTTPException(400, 'Send the uploaded image ids')
    images = _read_images(request, body.get('images'))
    input_hash = hashlib.sha256(('color|' + '|'.join(sorted(map(str, body['images'])))).encode()).hexdigest()
    cached = None if body.get('refresh') else _cached(request, 'color', input_hash, _pid(body), 'photo')
    was_cached = cached is not None
    if cached:
        estimate, meta = cached['result']['proposal'], cached['result']['meta']
        _cache_hit(request, 'photo', meta)
    else:
        client = ai.AIClient(_store(request))
        try:
            raw, meta = await ai_router.run(_store(request), 'photo', lambda p: client.complete_json(
                p, COLOR_SYSTEM, COLOR_PROMPT, COLOR_SCHEMA, images=images), actor(request), _pid(body))
        except ai.AIError as exc:
            _raise(exc)
        raw = raw if isinstance(raw, dict) else {}
        hexv = str(raw.get('color_hex') or '').lstrip('#')
        visible = raw.get('filament_visible') is True and re.fullmatch(r'[0-9A-Fa-f]{6}', hexv) is not None
        estimate = {'color_hex': f'#{hexv.lower()}' if visible else None, 'filament_visible': raw.get('filament_visible') is True,
                    'confidence': raw.get('confidence') if raw.get('confidence') in ('high', 'medium', 'low') else 'low'}
        cached = _save(request, 'color', input_hash, estimate, meta, [{'kind': 'image', 'id': d} for d in body['images']])
    return {**estimate, 'source': 'photo-estimate', 'label': 'Estimated from photo', 'model': (meta or {}).get('model'),
            'cached': was_cached}


@router.post('/api/ai/test')
async def provider_test(request: Request):
    """Run one identification with a chosen provider and show everything it returned.

    Nothing is cached, proposed or written to the inventory; only an audit entry records
    that a test ran (provider, model, timing, outcome)."""
    body = await write_body(request)
    if not isinstance(body, dict):
        raise HTTPException(400, 'Invalid test')
    store = _store(request)
    provider = _provider(request, str(body.get('provider_id') or ''))
    client = ai.AIClient(store)
    images, page, source = [], None, None
    if isinstance(body.get('images'), list) and body['images']:
        if len(body['images']) > MAX_IMAGES:
            raise HTTPException(400, f'At most {MAX_IMAGES} images')
        if not provider.get('vision_model'):
            raise HTTPException(400, 'This provider has no vision model set, so it cannot read photos')
        for digest in body['images']:
            try:
                data = _ai_read(request, digest)
            except ImageRejected as exc:
                raise HTTPException(400, 'Invalid image id') from exc
            if data is None:
                raise HTTPException(404, 'Image not found; upload it again')
            images.append(data)
        prompt = identify.PHOTO_PROMPT
    elif isinstance(body.get('url'), str):
        try:
            final_url, html = await webimport.fetch(body['url'])
        except webimport.ImportRejected as exc:
            raise HTTPException(exc.status, str(exc)) from exc
        page = webimport.extract(html)
        prompt, source = identify.page_prompt(final_url, page), final_url
    else:
        raise HTTPException(400, 'Upload a photo or enter a product URL')
    started = time.monotonic()
    run_id = new_id()
    try:
        raw, meta = await client.complete_json(provider, identify.SYSTEM, prompt, identify.SCHEMA, images=images or None)
    except ai.AIError as exc:
        ai_router.record(store, run_id=run_id, task='bench', provider=provider, model=None, ok=False,
                         elapsed_ms=int((time.monotonic() - started) * 1000), exc=exc, actor=actor(request))
        store.audit(actor(request), 'ai.provider.bench', provider['id'], {'ok': False, 'error': str(exc)[:120]})
        return {'ok': False, 'error': str(exc), 'elapsed_ms': int((time.monotonic() - started) * 1000),
                'provider': provider['name'], 'model': provider.get('vision_model') if images else provider.get('model')}
    ai_router.record(store, run_id=run_id, task='bench', provider=provider, model=meta.get('model'), ok=True, meta=meta,
                     actor=actor(request))
    proposal = identify.normalize(raw)
    filled = [k for k in identify.FIELDS if proposal.get(k) is not None]
    specs = None
    if proposal.get('manufacturer'):
        from services.printport.api_products import spec_candidates
        specs = await spec_candidates(request.app, {k: proposal.get(k) for k in ('manufacturer', 'name', 'material', 'color_hex', 'color_name')},
                                      proposal.get('net_weight_g'), proposal.get('diameter_mm'))
        specs['candidates'] = specs['candidates'][:5]
    elapsed = int((time.monotonic() - started) * 1000)
    store.audit(actor(request), 'ai.provider.bench', provider['id'], {'ok': True, 'model': meta.get('model'), 'ms': elapsed,
                                                                      'fields': len(filled)})
    return {'ok': True, 'proposal': proposal, 'raw': raw if len(str(raw)) < 8000 else None, 'meta': meta,
            'filled': filled, 'missing': [k for k in identify.FIELDS if k not in filled], 'source_url': source,
            'page_title': (page or {}).get('title'), 'specs': specs, 'elapsed_ms': elapsed,
            'matches': await _matches(request, proposal) if proposal.get('manufacturer') else None}


async def _spool_labels(request: Request) -> dict | None:
    """Spool id → "Vendor product" for linking history to the inventory; None when it cannot be read."""
    engine = getattr(getattr(request.app.state, 'native', None), 'engine', None)
    if engine is None:
        return None
    from sqlalchemy import text as _t
    try:
        async with engine.connect() as c:
            rows = (await c.execute(_t('SELECT s.id, f.name, v.name FROM spool s JOIN filament f ON f.id = s.filament_id '
                                       'LEFT JOIN vendor v ON v.id = f.vendor_id'))).all()
    except Exception as exc:  # noqa: BLE001 - history stays readable without links
        log.warning('history: inventory unavailable (%s)', type(exc).__name__)
        return None
    return {int(r[0]): ' '.join(x for x in (r[2], r[1]) if x) for r in rows}


@router.get('/api/ai/activity')
async def ai_activity(request: Request, category: str = 'identification', limit: int = 30):
    """AI Import history by category: identification, research, tests (provider tests) or registration."""
    from services.printport import ai_history
    if category not in ai_history.CATEGORIES:
        raise HTTPException(400, 'Unknown category')
    store, limit = _store(request), max(1, min(limit, 100))
    if category == 'identification':
        items = ai_history.identifications(store, limit, await _spool_labels(request))
    elif category == 'research':
        items = ai_history.research(store, limit)
    elif category == 'tests':
        providers = {r['id']: r.get('name') or 'Provider' for r in store.query('SELECT id, name FROM integrations')}
        items = ai_history.tests(store, providers, limit)
    else:
        idents = ai_history.identifications(store, 100)
        # Only recorded or uniquely inferred links are shown, each with its basis; ambiguous ones are not.
        links = {i['registration']['request_id']: (i['id'], i['registration']['basis']) for i in idents
                 if i['registration'] and i['registration']['basis'] in ('recorded', 'inferred')}
        items = ai_history.registrations(store, links, await _spool_labels(request), limit)
    return {'category': category, 'items': items}


@router.get('/api/ai/results')
async def recent_results(request: Request, limit: int = 20):
    rows = _store(request).query('SELECT * FROM ai_results ORDER BY created_at DESC LIMIT ?', (max(1, min(limit, 100)),))
    out = []
    for r in rows:
        prop = (r.get('result') or {}).get('proposal') or {}
        out.append({'id': r['id'], 'kind': r['kind'], 'provider': r.get('provider'), 'model': r.get('model'), 'status': r['status'],
                    'created_at': r['created_at'], 'elapsed_ms': ((r.get('result') or {}).get('meta') or {}).get('elapsed_ms'),
                    'summary': {k: prop.get(k) for k in ('manufacturer', 'name', 'material', 'color_name', 'color_hex')}})
    return {'results': out}


# -- ChatGPT plan sign-in (official Sign in with ChatGPT, open-source client flow) ---------------
def _chatgpt_provider(request: Request, provider_id: str) -> dict:
    p = _provider(request, provider_id)
    if p['kind'] != 'chatgpt':
        raise HTTPException(400, 'Not a ChatGPT plan provider')
    return p


def _session_actor(request: Request) -> str:
    who = actor(request)
    if not who or str(who).startswith('token:'):
        raise HTTPException(403, 'ChatGPT sign-in needs an administrator session')
    return who


@router.get('/api/ai/chatgpt/methods')
async def chatgpt_methods(request: Request):
    from services.printport import chatgpt_auth
    return {'methods': await chatgpt_auth.methods(), 'host_id': chatgpt_auth.host_id(_store(request))}


SIGNIN_APPS = {
    'windows': ('Printport-Signin-Windows.exe', 'Windows 10 and 11', 'application/vnd.microsoft.portable-executable'),
    'macos-arm64': ('Printport-Signin-macOS-AppleSilicon.zip', 'macOS, Apple silicon (M1 and later)', 'application/zip'),
    'macos-x64': ('Printport-Signin-macOS-Intel.zip', 'macOS, Intel', 'application/zip'),
    'linux-x64': ('Printport-Signin-Linux-amd64.tar.gz', 'Linux x86-64', 'application/gzip'),
    'linux-arm64': ('Printport-Signin-Linux-arm64.tar.gz', 'Linux ARM64', 'application/gzip'),
}


def _signin_dir():
    from pathlib import Path
    return Path(__file__).parent / 'helpers' / 'signin-app'


@router.get('/api/ai/chatgpt/signin-apps')
async def chatgpt_signin_apps(request: Request):
    _session_actor(request)
    d = _signin_dir()
    return {'apps': [{'platform': k, 'label': v[1], 'file': v[0], 'size': (d / v[0]).stat().st_size}
                     for k, v in SIGNIN_APPS.items() if (d / v[0]).is_file()]}


@router.get('/api/ai/chatgpt/signin-apps/{platform}')
async def chatgpt_signin_app(platform: str, request: Request):
    from fastapi.responses import FileResponse
    _session_actor(request)
    if platform not in SIGNIN_APPS:
        raise HTTPException(404)
    name, _, mime = SIGNIN_APPS[platform]
    path = _signin_dir() / name
    if not path.is_file():
        raise HTTPException(404, 'The sign-in app is not included in this build')
    return FileResponse(path, media_type=mime, filename=name, headers={'Cache-Control': 'no-store'})


@router.post('/api/ai/providers/{provider_id}/chatgpt/start')
async def chatgpt_start(provider_id: str, request: Request):
    """Begin "Continue with ChatGPT". The PKCE verifier stays on the server."""
    from services.printport import chatgpt_auth
    await _csrf_only(request)
    who = _session_actor(request)
    _chatgpt_provider(request, provider_id)
    store = _store(request)
    if not store.secrets_available:
        raise HTTPException(503, 'Secret storage is not configured; the sign-in cannot be saved')
    try:
        out = await chatgpt_auth.start_sign_in(store, provider_id, config.public_origin() or '', who,
                                               person=await ai_identity.current())
    except chatgpt_auth.ChatGPTAuthError as exc:
        raise HTTPException(exc.status, str(exc)) from exc
    store.audit(who, 'ai.chatgpt.start', provider_id, {})
    return out


@router.post('/api/ai/chatgpt/complete')
async def chatgpt_complete(request: Request):
    """Finish the sign-in from the callback address (returned by the Sign-in app or pasted)."""
    from services.printport import chatgpt_auth
    await _csrf_only(request)
    who = _session_actor(request)
    body = await write_body(request)
    if not isinstance(body, dict) or not isinstance(body.get('callback'), str):
        raise HTTPException(400, 'Paste the address of the page ChatGPT sent you to')
    store = _store(request)
    try:
        result = await chatgpt_auth.complete_sign_in(store, body['callback'], who, person=await ai_identity.current())
    except chatgpt_auth.ChatGPTAuthError as exc:
        store.audit(who, 'ai.chatgpt.sign_in', None, {'ok': False, 'error': str(exc)[:120]})
        raise HTTPException(exc.status, str(exc)) from exc
    store.audit(who, 'ai.chatgpt.sign_in', result['provider_id'], {'ok': True, 'client_id': result.get('client_id'),
                                                                   'authorized_by': (await ai_identity.current() or {}).get('id')})
    ai_router.clear_pause(store, result['provider_id'], who)
    try:   # pick sensible text and photo models right away; never fails the sign-in itself
        await ai.AIClient(store).ensure_default_models(_provider(request, result['provider_id']), who)
    except Exception:   # noqa: BLE001 — model discovery is best effort here; Test reports problems
        log.warning('ChatGPT default model selection failed after sign-in', exc_info=False)
    return {**result, 'provider': _provider(request, result['provider_id'])}


@router.get('/api/ai/providers/{provider_id}/chatgpt/helper')
async def chatgpt_helper(provider_id: str, request: Request):
    """The workstation helper with this installation's host ID and issued client ID (neither is a secret)."""
    from services.printport import chatgpt_auth
    _session_actor(request)
    _chatgpt_provider(request, provider_id)
    store = _store(request)
    script = chatgpt_auth.helper_script(chatgpt_auth.host_id(store, actor(request)),
                                        chatgpt_auth.issued_client_id(store, provider_id),
                                        (config.public_origin() or '').rstrip('/'))
    return Response(script, media_type='text/x-python', headers={
        'Content-Disposition': 'attachment; filename="printport-chatgpt-signin.py"', 'Cache-Control': 'no-store'})


@router.post('/api/ai/providers/{provider_id}/chatgpt/credential')
async def chatgpt_import(provider_id: str, request: Request):
    """Import the credential file the helper wrote. Tokens are encrypted at rest and never returned."""
    from services.printport import chatgpt_auth
    await _csrf_only(request)
    who = _session_actor(request)
    _chatgpt_provider(request, provider_id)
    store = _store(request)
    if not store.secrets_available:
        raise HTTPException(503, 'Secret storage is not configured; the sign-in cannot be saved')
    raw = b''
    async for chunk in request.stream():
        raw += chunk
        if len(raw) > chatgpt_auth.MAX_FILE:
            raise HTTPException(413, 'Credential file too large')
    try:
        result = await chatgpt_auth.import_credential(store, provider_id, raw, who, person=await ai_identity.current())
    except chatgpt_auth.ChatGPTAuthError as exc:
        store.audit(who, 'ai.chatgpt.import', provider_id, {'ok': False, 'error': str(exc)[:120]})
        raise HTTPException(exc.status, str(exc)) from exc
    store.audit(who, 'ai.chatgpt.import', provider_id, {'ok': True, 'client_id': result.get('client_id')})
    return {**result, 'provider': _provider(request, provider_id)}


@router.post('/api/ai/providers/{provider_id}/chatgpt/disconnect')
async def chatgpt_disconnect(provider_id: str, request: Request):
    from services.printport import chatgpt_auth
    await _csrf_only(request)
    who = _session_actor(request)
    _chatgpt_provider(request, provider_id)
    result = await chatgpt_auth.revoke(_store(request), provider_id, who)
    _store(request).audit(who, 'ai.chatgpt.disconnect', provider_id, result)
    return {**result, 'provider': _provider(request, provider_id)}


# -- routing, history, statistics -------------------------------------------------------------------
@router.get('/api/ai/routing')
async def get_routing(request: Request):
    return {'routing': ai_router.routing(_store(request)), 'tasks': ai_router.TASKS}


@router.put('/api/ai/routing')
async def put_routing(request: Request):
    body = await write_body(request)
    store = _store(request)
    try:
        value = ai_router.validate_routing(store, body, actor(request))
    except ai.AIError as exc:
        _raise(exc)
    store.audit(actor(request), 'ai.routing.update', None, {
        'default': value['default_provider'], 'tasks': sorted(value['tasks']), 'fallbacks': value['fallbacks']})
    return {'routing': ai_router.save_routing(store, value, actor(request)), 'tasks': ai_router.TASKS}


@router.post('/api/ai/providers/{provider_id}/resume')
async def resume_provider(provider_id: str, request: Request):
    """Lift a pause (usage limit, rate limit, rejected sign-in) now instead of waiting."""
    await _csrf_only(request)
    _provider_row(request, provider_id)
    return {'resumed': ai_router.clear_pause(_store(request), provider_id, actor(request))}


@router.get('/api/ai/history')
async def ai_history(request: Request, limit: int = 50, provider_id: str | None = None, task: str | None = None):
    return {'requests': ai_router.history(_store(request), limit, provider_id, task)}


@router.get('/api/ai/stats')
async def ai_stats(request: Request, days: int = 30):
    return ai_router.stats(_store(request), days)


# -- comparisons ---------------------------------------------------------------------------------
COMPARE_FIELDS = {'photo': identify.FIELDS, 'url': identify.FIELDS, 'specs': identify.SPEC_FIELDS}


def _product(body: dict) -> dict:
    product = {}
    for k in ('manufacturer', 'name', 'material', 'color_name'):
        v = body.get(k)
        if v not in (None, ''):
            if not isinstance(v, str) or len(v) > 100:
                raise HTTPException(400, f'Invalid {k}')
            product[k] = v.strip()
    if isinstance(body.get('diameter_mm'), (int, float)) and not isinstance(body.get('diameter_mm'), bool):
        product['diameter_mm'] = body['diameter_mm']
    if not (product.get('manufacturer') or product.get('name')):
        raise HTTPException(400, 'Enter at least the manufacturer or the product name')
    return product


async def _task_input(request: Request, body: dict) -> tuple[str, dict]:
    """Identical input for every provider: (task, {system, prompt, schema, images, normalize, source})."""
    if isinstance(body.get('images'), list) and body['images']:
        if len(body['images']) > MAX_IMAGES:
            raise HTTPException(400, f'At most {MAX_IMAGES} images')
        images = []
        for digest in body['images']:
            try:
                data = _ai_read(request, digest)
            except ImageRejected as exc:
                raise HTTPException(400, 'Invalid image id') from exc
            if data is None:
                raise HTTPException(404, 'Image not found; upload it again')
            images.append(data)
        return 'photo', {'system': identify.SYSTEM, 'prompt': identify.PHOTO_PROMPT, 'schema': identify.SCHEMA,
                         'images': images, 'normalize': identify.normalize}
    if isinstance(body.get('url'), str):
        try:
            final_url, html = await webimport.fetch(body['url'])
        except webimport.ImportRejected as exc:
            raise HTTPException(exc.status, str(exc)) from exc
        page = webimport.extract(html)
        return 'url', {'system': identify.SYSTEM, 'prompt': identify.page_prompt(final_url, page),
                       'schema': identify.SCHEMA, 'images': None, 'normalize': identify.normalize,
                       'source': final_url}
    if isinstance(body.get('product'), dict):
        return 'specs', {'system': identify.SPEC_SYSTEM, 'prompt': identify.spec_prompt(_product(body['product'])),
                         'schema': identify.SPEC_SCHEMA, 'images': None, 'normalize': identify.normalize_specs}
    raise HTTPException(400, 'Upload photos, enter a product URL, or describe a product')


@router.post('/api/ai/compare')
async def compare_providers(request: Request):
    """Send identical input to 2–4 chosen providers at once and compare answers, timing and tokens.

    Nothing is cached, proposed or saved; every run is recorded in the request history."""
    body = await write_body(request)
    if not isinstance(body, dict) or not isinstance(body.get('providers'), list) or not 2 <= len(body['providers']) <= 4:
        raise HTTPException(400, 'Choose 2 to 4 providers to compare')
    entries = []
    for e in body['providers']:
        if not isinstance(e, dict) or not isinstance(e.get('provider_id'), str):
            raise HTTPException(400, 'Invalid provider choice')
        if e.get('model') not in (None, '') and (not isinstance(e['model'], str) or not ai.MODEL_RE.match(e['model'])):
            raise HTTPException(400, 'Invalid model')
        _provider_row(request, e['provider_id'])
        entries.append({'provider_id': e['provider_id'], 'model': e.get('model') or None})
    task, inp = await _task_input(request, body)
    client = ai.AIClient(_store(request))

    async def call(p):
        return await client.complete_json(p, inp['system'], inp['prompt'], inp['schema'], images=inp['images'])
    results = await ai_router.compare(_store(request), task, entries, call, actor(request))
    fields = COMPARE_FIELDS[task]
    for r in results:
        if r.get('ok'):
            r['result'] = inp['normalize'](r['result'])
            r['filled'] = sum(1 for k in fields if r['result'].get(k) is not None)
    agreement = {}
    for k in fields:
        values = [r['result'].get(k) for r in results if r.get('ok')]
        present = [v for v in values if v is not None]
        norm = {str(v).strip().lower() for v in present}
        agreement[k] = 'none' if not present else ('agree' if len(norm) == 1 and len(present) == len(values)
                                                    else 'partial' if len(norm) == 1 else 'differ')
    _store(request).audit(actor(request), 'ai.compare', None, {
        'task': task, 'providers': [e['provider_id'] for e in entries],
        'ok': [bool(r.get('ok')) for r in results]})
    return {'task': task, 'fields': list(fields), 'results': results, 'agreement': agreement,
            'source_url': inp.get('source')}


# -- specification research ------------------------------------------------------------------------
@router.post('/api/ai/research/specs')
async def research_specs(request: Request):
    """Published specifications for a named product: AI recall (cached 30 days) beside the catalogue matches.
    Suggestions only; nothing is applied without the owner's confirmation."""
    body = await write_body(request)
    if not isinstance(body, dict):
        raise HTTPException(400, 'Describe the product')
    product = _product(body)
    input_hash = hashlib.sha256(('specs|' + identify.spec_key(product)).encode()).hexdigest()
    cached = None if body.get('refresh') else _cached(request, 'specs', input_hash, _pid(body), 'specs')
    was_cached = cached is not None
    if cached:
        proposal, meta = cached['result']['proposal'], cached['result']['meta']
        _cache_hit(request, 'specs', meta)
    else:
        client = ai.AIClient(_store(request))
        try:
            raw, meta = await ai_router.run(_store(request), 'specs', lambda p: client.complete_json(
                p, identify.SPEC_SYSTEM, identify.spec_prompt(product), identify.SPEC_SCHEMA), actor(request),
                _pid(body))
        except ai.AIError as exc:
            _raise(exc)
        proposal = identify.normalize_specs(raw)
        cached = _save(request, 'specs', input_hash, proposal, meta, [{'kind': 'product', **product}])
    catalog = None
    try:
        from services.printport.api_products import spec_candidates
        catalog = await spec_candidates(request.app, {k: product.get(k) for k in ('manufacturer', 'name', 'material',
                                                                                  'color_name')},
                                        None, product.get('diameter_mm'))
        catalog['candidates'] = catalog['candidates'][:5]
    except Exception:   # noqa: BLE001 — the catalogues are optional here
        catalog = None
    return {'id': cached['id'], 'proposal': proposal, 'meta': meta, 'cached': was_cached, 'product': product,
            'catalog': catalog,
            'note': 'AI-recalled specifications are unverified suggestions. Compare them with the catalogue matches '
                    'and the manufacturer\'s data before applying anything.'}


# -- Ask AI: product research (catalogs → manufacturer page → AI recall) ------------------------------
@router.post('/api/ai/research/product')
async def research_product(request: Request):
    """Research a whole product or only some specifications. Catalogs and the manufacturer page come first;
    the AI provider recalls only what they did not provide, and its answers are marked unverified.
    Returns one editable proposal per field with its source; nothing is saved here."""
    body = await write_body(request)
    if not isinstance(body, dict):
        raise HTTPException(400, 'Describe the product')
    product = _product(body)
    for k in ('net_weight', 'diameter'):
        if isinstance(body.get(k), (int, float)) and not isinstance(body.get(k), bool):
            product[k] = body[k]
    asked = body.get('fields')
    if asked is not None and (not isinstance(asked, list) or not all(isinstance(k, str) for k in asked)):
        raise HTTPException(400, 'Invalid fields')
    wanted = [k for k in research.FIELDS if asked is None or k in asked]
    if not wanted:
        raise HTTPException(400, 'Choose at least one specification to research')
    use_ai = body.get('use_ai', True) is not False
    refresh = bool(body.get('refresh'))
    provider_id = body.get('provider_id') if isinstance(body.get('provider_id'), str) else None
    findings: list = []
    steps: list[dict] = []

    # 1. catalogs
    try:
        from services.printport.api_products import spec_candidates
        cat = await spec_candidates(request.app, {k: product.get(k) for k in ('manufacturer', 'name', 'material', 'color_name')}
                                    | {'color_hex': body.get('color_hex') if isinstance(body.get('color_hex'), str) else None},
                                    product.get('net_weight'), product.get('diameter'))
    except Exception:   # noqa: BLE001 — catalogs are optional
        cat = None
    found, cat_info = research.from_catalog(cat)
    findings += found
    n_cat = len({k for k, _ in found if k in wanted})
    steps.append({'step': 'catalogs', 'status': 'found' if n_cat else 'none', 'fields': n_cat,
                  'detail': (f'Matched {cat_info["match"]}' + (' (several products match; check it is yours)' if cat_info['ambiguous'] else ''))
                  if cat_info.get('match') else 'No catalog match', 'candidates': cat_info['candidates'],
                  'sources': cat_info['status']})

    # 2. manufacturer page
    url = body.get('product_url') if isinstance(body.get('product_url'), str) and body['product_url'].startswith('https://') else None
    if url:
        try:
            final_url, html = await webimport.fetch(url)
            page = webimport.extract(html)
            page_found = research.from_page_text(page.get('text') or '', final_url) + research.page_links(html, final_url)
            findings += page_found
            have = {k for k, _ in findings}
            rest = [k for k in wanted if k not in have and k not in research.LINK_FIELDS]
            ai_read, rejected = [], []
            if use_ai and rest and ai_router.plan(_store(request), 'url', provider_id)['candidates']:
                input_hash = hashlib.sha256(('research-page|' + final_url + '|' + ','.join(rest) + '|'
                                             + hashlib.sha256(html.encode()).hexdigest()).encode()).hexdigest()
                cached = None if refresh else _cached(request, 'research-page', input_hash, provider_id, 'url')
                if cached:
                    raw, meta = cached['result']['proposal'], cached['result']['meta']
                    _cache_hit(request, 'url', meta)
                else:
                    client = ai.AIClient(_store(request))
                    try:
                        raw, meta = await ai_router.run(_store(request), 'url', lambda p: client.complete_json(
                            p, research.PAGE_SYSTEM, research.page_prompt(final_url, page.get('text') or '', rest),
                            research.PAGE_SCHEMA), actor(request), provider_id)
                        _save(request, 'research-page', input_hash, raw, meta, [{'kind': 'url', 'url': final_url,
                                                                                 'retrieved_at': time.time()}])
                    except ai.AIError as exc:
                        raw, meta = None, None
                        steps.append({'step': 'manufacturer-ai', 'status': 'failed', 'detail': str(exc)[:160]})
                if raw is not None:
                    ai_read, rejected = research.verify_page_answer(raw, page.get('text') or '', final_url, rest,
                                                                    (meta or {}).get('model'))
                    findings += ai_read
            n_page = len({k for k, _ in page_found + ai_read if k in wanted})
            steps.append({'step': 'manufacturer', 'status': 'found' if n_page else 'none', 'fields': n_page,
                          'url': final_url, 'detail': f'Read {urlsplit(final_url).hostname}'
                          + (f'; {len(rejected)} AI reading(s) dropped because their quote was not on the page' if rejected else '')})
        except webimport.ImportRejected as exc:
            steps.append({'step': 'manufacturer', 'status': 'failed', 'url': url, 'detail': str(exc)[:160]})
        except Exception as exc:  # noqa: BLE001 — a page failure never stops the research
            steps.append({'step': 'manufacturer', 'status': 'failed', 'url': url, 'detail': f'Page not read ({type(exc).__name__})'})
    else:
        steps.append({'step': 'manufacturer', 'status': 'skipped', 'detail': 'No manufacturer product link on this product'})

    # 3. AI recall, only for fields still missing
    have = {k for k, _ in findings}
    gaps = [k for k in wanted if k not in have and k not in research.LINK_FIELDS]
    recall_info = {}
    if not use_ai:
        steps.append({'step': 'ai', 'status': 'skipped', 'detail': 'AI not requested'})
    elif not gaps:
        steps.append({'step': 'ai', 'status': 'skipped', 'detail': 'Catalogs and the manufacturer page covered every field asked for'})
    elif not ai_router.plan(_store(request), 'specs', provider_id)['candidates']:
        steps.append({'step': 'ai', 'status': 'skipped', 'detail': 'No AI provider is set up for specification research'})
    else:
        key = identify.spec_key({**product, 'diameter_mm': product.get('diameter')})
        input_hash = hashlib.sha256(('research-recall|' + key + '|' + ','.join(gaps)).encode()).hexdigest()
        cached = None if refresh else _cached(request, 'research-recall', input_hash, provider_id, 'specs')
        meta = None
        if cached:
            raw, meta = cached['result']['proposal'], cached['result']['meta']
            _cache_hit(request, 'specs', meta)
        else:
            client = ai.AIClient(_store(request))
            try:
                raw, meta = await ai_router.run(_store(request), 'specs', lambda p: client.complete_json(
                    p, research.RECALL_SYSTEM, research.recall_prompt(product, gaps), research.RECALL_SCHEMA),
                    actor(request), provider_id)
                _save(request, 'research-recall', input_hash, raw, meta, [{'kind': 'product', **product}])
            except ai.AIError as exc:
                raw = None
                steps.append({'step': 'ai', 'status': 'failed', 'detail': str(exc)[:160]})
        if raw is not None:
            got, recall_info = research.from_recall(raw, gaps, (meta or {}).get('model'))
            findings += got
            steps.append({'step': 'ai', 'status': 'found' if got else 'none', 'fields': len(got),
                          'model': (meta or {}).get('model'), 'provider': (meta or {}).get('provider'), 'cached': bool(cached),
                          'detail': 'The AI did not recognise this product' if not recall_info.get('product_known')
                          else f'Recalled {len(got)} value(s); unverified'})
    proposals = research.merge(findings, wanted)
    _store(request).audit(actor(request), 'ai.research.product', None, {
        'fields': len(wanted), 'found': len(proposals), 'sources': sorted({p['source'] for p in proposals.values()})})
    return {'product': product, 'wanted': wanted, 'fields': {k: {'label': research.FIELDS[k][0], 'unit': research.FIELDS[k][1],
                                                                  'kind': research.FIELDS[k][2], 'target': research.FIELDS[k][5]}
                                                              for k in wanted},
            'proposals': proposals, 'not_found': [k for k in wanted if k not in proposals], 'steps': steps,
            'notes': recall_info.get('notes'),
            'note': 'Catalog and manufacturer-page values link to their source. AI-recalled values are unverified '
                    'suggestions, not manufacturer data. Nothing is saved until you confirm.'}
