"""Developer center: API documentation pages served from vendored Swagger UI, API version and endpoint
information generated from the live OpenAPI schemas, and recent API activity.

Documentation and "Try it out" requests pass through the same authentication, CSRF and token-scope checks
as every other request; nothing here bypasses printer-write, RFID or deduction safeguards.
"""
from __future__ import annotations

import html
import json
import re
import secrets
import time
from collections import Counter, deque
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse

VENDOR = Path(__file__).with_name('static') / 'vendor' / 'swagger-ui'
ASSETS = {'swagger-ui-bundle.js': 'application/javascript', 'swagger-ui.css': 'text/css'}
ASSET_FILES = {name: VENDOR / name for name in ASSETS}
APIS = {
    'native': {'title': 'Printport API', 'base': '/api/printport/v1', 'spec': '/api/printport/v1/openapi.json',
               'docs': '/api/printport/v1/docs',
               'about': 'Printers, filament systems, telemetry, slots, print history, usage accounting and the '
                        'chamber light.'},
    'app': {'title': 'Printport application API', 'base': '/api', 'spec': '/api/app/openapi.json',
            'docs': '/api/app/docs',
            'about': 'Everything the Printport web app uses: inventory, product specifications, barcodes, AI '
                     'identification and research, profiles, calibrations, labels, printers, camera, settings and '
                     'integrations. Signed-in session only; API tokens are not accepted.'},
    'spoolman': {'title': 'Spoolman-compatible API', 'base': '/api/v1', 'spec': '/api/v1/openapi.json',
                 'docs': '/api/v1/docs',
                 'about': 'Vendors, filaments, spools, locations and settings in the Spoolman 0.27 format, for tools '
                          'that already speak Spoolman (slicer plugins, OctoPrint/Moonraker integrations).'},
}
SCOPE_HELP = {
    'inventory:read': 'Read the inventory (both APIs) and the API documentation.',
    'inventory:write': 'Create and edit vendors, filaments and spools through the Spoolman-compatible API.',
    'usage:manual': 'Record manual filament usage (POST /usage). Applying usage always needs an administrator.',
    'printers:read': 'Read printers, filament systems, slots, events, print history and the light state.',
    'printers:light': 'Switch the chamber light on printers where light control is turned on.',
}
GATED = ['Printer commands other than the chamber light', 'RFID programming', 'Automatic filament deductions']

router = APIRouter()


def swagger_page(key: str) -> HTMLResponse:
    api = APIS[key]
    nonce = secrets.token_urlsafe(16)
    config = json.dumps({'url': api['spec'], 'dom_id': '#swagger-ui', 'deepLinking': True, 'docExpansion': 'list',
                         'defaultModelsExpandDepth': 1, 'displayRequestDuration': True, 'tryItOutEnabled': False,
                         'persistAuthorization': False, 'filter': True})
    body = f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{html.escape(api['title'])} · Printport</title>
<link rel="icon" href="/favicon.svg"><link rel="stylesheet" href="/vendor/swagger-ui/swagger-ui.css">
<style nonce="{nonce}">body{{margin:0;font-family:system-ui,sans-serif}}.pp-bar{{display:flex;gap:16px;align-items:center;
padding:10px 18px;background:#0d1b26;color:#e8f0f5;font-size:14px;flex-wrap:wrap}}.pp-bar a{{color:#4ade80}}
.pp-bar strong{{font-size:15px}}.pp-note{{padding:8px 18px;background:#fff7e0;color:#5b4300;font-size:13px}}</style>
</head><body>
<div class="pp-bar"><strong>{html.escape(api['title'])}</strong><span>Base URL <code>{api['base']}</code></span>
<a href="{api['spec']}" download>Download OpenAPI (JSON)</a><a href="/#/settings/rest-api">Developer center</a>
{''.join(f'<a href="{o["docs"]}">{html.escape(o["title"])}</a>' for k, o in APIS.items() if k != key)}</div>
<div class="pp-note">“Try it out” sends real requests with your session: changes are real. Tokens need the scope shown
for each operation. Printer commands other than the chamber light, RFID programming and automatic deductions are
not available through any API.</div>
<div id="swagger-ui"></div>
<script src="/vendor/swagger-ui/swagger-ui-bundle.js"></script>
<script nonce="{nonce}">
window.ui = SwaggerUIBundle(Object.assign({config}, {{
  requestInterceptor: req => {{ req.headers['X-Printport-Request'] = '1'; req.credentials = 'same-origin'; return req; }}
}}));
</script></body></html>"""
    csp = (f"default-src 'self'; script-src 'self' 'nonce-{nonce}'; style-src 'self' 'nonce-{nonce}' 'unsafe-inline'; "
           "img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
    return HTMLResponse(body, headers={'Content-Security-Policy': csp, 'Cache-Control': 'no-store',
                                       'X-Content-Type-Options': 'nosniff', 'Referrer-Policy': 'same-origin'})


@router.get('/vendor/swagger-ui/{name}', include_in_schema=False)
async def swagger_asset(name: str):
    found = ASSET_FILES.get(name)
    if found is None:
        raise HTTPException(404)
    return FileResponse(found, media_type=ASSETS[name], headers={'Cache-Control': 'public, max-age=86400'})


@router.get('/api/printport/v1/docs', include_in_schema=False)
async def native_docs():
    return swagger_page('native')


@router.get('/api/app/docs', include_in_schema=False)
async def app_docs():
    return swagger_page('app')


@router.get('/api/v1/docs', include_in_schema=False)
async def spoolman_docs():
    return swagger_page('spoolman')


# -- endpoint summary generated from the served OpenAPI documents ---------------------------------
def summarize(spec: dict, scope_for) -> dict:
    ops, tags = [], Counter()
    for path, item in sorted((spec.get('paths') or {}).items()):
        for method, op in item.items():
            if method not in ('get', 'post', 'put', 'patch', 'delete'):
                continue
            tag = (op.get('tags') or [path.strip('/').split('/')[0] or 'root'])[0]
            tags[tag] += 1
            ops.append({'method': method.upper(), 'path': path, 'summary': op.get('summary') or '', 'tag': tag,
                        'operation_id': op.get('operationId'), 'scope': scope_for(method.upper(), path),
                        'deprecated': bool(op.get('deprecated'))})
    info = spec.get('info') or {}
    return {'title': info.get('title'), 'version': info.get('version'), 'openapi': spec.get('openapi'),
            'operations': ops, 'tags': dict(tags), 'count': len(ops)}


# -- recent API activity (memory only; nothing about request bodies is kept) ---------------------
_WORD = re.compile(r'^(?:[a-z][a-z_-]{0,31}|v\d{1,2})$')
_ID = re.compile(r'^(?:\d+|[0-9a-f]{8,64}|[0-9a-f-]{36})$', re.I)


class Activity:
    def __init__(self, size: int = 300):
        self.items: deque = deque(maxlen=size)
        self.since = time.time()
        self.counts: Counter = Counter()

    def learn_routes(self, app) -> None:
        """The literal words of every registered route (also inside mounted applications). Only these are kept
        when a request path is recorded."""
        words: set[str] = set()

        def walk(routes):
            for r in routes or []:
                for part in str(getattr(r, 'path', '') or '').split('/'):
                    if part and '{' not in part:
                        words.add(part)
                inner, target = getattr(r, 'routes', None), getattr(r, 'app', None)
                for _ in range(3):                # a mount can wrap its application (LazyMount -> FastAPI)
                    if inner or target is None:
                        break
                    inner, target = getattr(target, 'routes', None), getattr(target, 'app', None)
                if inner and inner is not routes:
                    walk(inner)
        walk(getattr(app, 'routes', None))
        self.words = frozenset(words)

    def template(self, path: str) -> str:
        """The route shape only: words of registered routes stay, IDs become {id} and any other segment (a name,
        barcode or search text in the path, or an unmatched path) becomes {value}, so nothing a person typed is
        kept."""
        words = getattr(self, 'words', None) or frozenset({'api', 'v1'})

        def seg(p: str) -> str:
            if not p:
                return p
            if _ID.match(p):
                return '{id}'
            return p if p in words and _WORD.match(p) else '{value}'
        return '/'.join(seg(p) for p in path.split('/'))[:200]

    def record(self, method: str, path: str, status: int, ms: float, user: dict | None, app=None) -> None:
        # routes can be added after start (the inventory API is mounted once its database is ready): relearn
        if app is not None and time.time() - getattr(self, 'learned_at', 0) > 60:
            self.learn_routes(app)
            self.learned_at = time.time()
        sub = (user or {}).get('sub') or ''
        who = f'token “{(user or {}).get("token_name")}”' if sub.startswith('token:') else 'session' if sub else 'anonymous'
        api = 'native' if path.startswith('/api/printport/v1') else 'spoolman'
        entry = {'at': time.time(), 'api': api, 'method': method, 'path': self.template(path), 'status': status,
                 'ms': round(ms, 1), 'client': who}
        self.items.append(entry)
        self.counts[(api, 'ok' if status < 400 else 'client_error' if status < 500 else 'server_error')] += 1

    def summary(self, limit: int = 50) -> dict:
        items = list(self.items)[-limit:][::-1]
        slow = sorted(self.items, key=lambda e: -e['ms'])[:5]
        by_api = {}
        for (api, cls), n in self.counts.items():
            by_api.setdefault(api, {'ok': 0, 'client_error': 0, 'server_error': 0})[cls] = n
        return {'since': self.since, 'recent': items, 'slowest': slow, 'totals': by_api}


activity = Activity()
