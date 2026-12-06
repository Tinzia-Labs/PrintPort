"""OpenAPI document for the Printport application API: the session-authenticated endpoints the Printport web
app itself uses (inventory, product specifications, barcodes, AI identification and research, profiles,
calibrations, labels, printers, camera, settings and integrations).

The document is generated from the routes the application actually serves. Every /api route must have an
entry in OPS (tests enforce it), so documentation keeps pace as the application grows. These endpoints need
the signed-in administrator session; API tokens apply only to the Printport API (/api/printport/v1) and the
Spoolman-compatible API (/api/v1), which stay unchanged.
"""
from __future__ import annotations

from fastapi.openapi.utils import get_openapi
from fastapi.routing import APIRoute

TITLE = 'Printport application API'

TAGS = [
    ('Inventory', 'Spools and products in the inventory of record: listing, registration, edits with expected '
                  'values (optimistic concurrency) and per-spool history.'),
    ('Product specifications', 'Manufacturer ranges, drying, links and photos shared by every spool of a product. '
                               'Each value keeps its source (manual, label photo, manufacturer page, catalog, '
                               'AI recall) and can be locked.'),
    ('Barcodes and RFID', 'Barcode (GTIN) lookup and barcode association at registration. RFID tag data reported by '
                          'printers appears in the slot data of the Printport API. Storing RFID tag associations is '
                          'not available yet, and RFID programming is disabled.'),
    ('Catalogs', 'Locally loaded product catalogs (Open Filament Database, SpoolmanDB). No network request is made '
                 'to read their status.'),
    ('AI identification', 'Identify a spool from sanitised photos or a product page. The format of an upload is read from '
                          'its bytes; HEIC/HEIF is converted to JPEG with the orientation applied and all metadata '
                          'removed. Results contain the label as printed and exact versus similar catalog products; '
                          'a printed code is a barcode only if it is a valid GTIN. Nothing is registered automatically.'),
    ('AI research', 'Research a product or individual specifications: catalogs and the manufacturer page first, '
                    'then AI recall for what is still missing. AI-recalled values are labelled unverified, never '
                    'supply links, and are saved only after explicit confirmation.'),
    ('AI providers and routing', 'Configured AI providers, per-task routing, usage history and the ChatGPT '
                                 'sign-in. Credentials are encrypted at rest and never returned.'),
    ('Filament profiles', 'Machine, filament and process profiles (kind), with versions, duplication, import preview '
                          'and export to Creality Print and OrcaSlicer.'),
    ('AI profile builder', 'AI-assisted machine, filament and process profiles. Evidence order: calibrated Printport '
                           'values, verified product specifications, official slicer presets (pinned upstream commits), '
                           'calculated values, then AI suggestions; each field keeps its source, reason and confidence. '
                           'Values are checked against slicer ranges, machine limits (never raised), nozzle size and the '
                           'manufacturer range. Proposals are reviewed field by field and saved as new, uncalibrated '
                           '(suggested) profiles or versions; calibrated profiles change only with explicit confirmation. '
                           'The calibration assistant analyses photos and a problem description and records its '
                           'non-definitive diagnosis in the profile history. Nothing is ever sent to a printer.'),
    ('Calibrations', 'Calibration records (flow, pressure advance, temperature, retraction and others) stored with '
                     'a profile version; applying a result creates a new profile version.'),
    ('Labels', 'Label templates and the label print history.'),
    ('Printers and filament systems', 'Printer configuration and the live dashboard (printer, filament systems, '
                                      'slots, assignments). Slot assignments and the full printer API are in the '
                                      'Printport API.'),
    ('Camera and lighting', 'Camera stream and relay health. The chamber light is switched through the Printport '
                            'API (PUT /api/printport/v1/printers/{printer_id}/light); it is the only printer command '
                            'available.'),
    ('Settings and integrations', 'Application settings, personal preferences, API tokens, update channel and the '
                                  'Developer center.'),
    ('Authentication', 'Sign-in, sign-out, first-run setup and the current session.'),
    ('System', 'Version, storage and service status.'),
]

# "METHOD path": (tag, summary, request body example or None)
OPS: dict[str, tuple[str, str, object]] = {
    # Inventory
    'GET /api/inventory': ('Inventory', 'Inventory overview (spools with product and photo)', None),
    'GET /api/inventory/status': ('Inventory', 'Inventory of record and write availability', None),
    'GET /api/inventory/native/status': ('Inventory', 'Native inventory service status', None),
    'GET /api/inventory/filaments': ('Inventory', 'Products (filaments) with their spools', None),
    'GET /api/inventory/spool/{spool_id}': ('Inventory', 'One spool with its product, vendor and derived values', None),
    'GET /api/inventory/spool/{spool_id}/history': ('Inventory', 'Change and usage history of one spool', None),
    'POST /api/inventory/register': ('Inventory', 'Register a product and one or more spools', {
        'filament': {'vendor': 'Polymaker', 'name': 'PolyTerra PLA - Charcoal Black', 'material': 'PLA',
                     'color_hex': '2B2B2B', 'weight': 1000, 'spool_weight': 140, 'diameter': 1.75},
        'spool': {'location': 'Shelf A', 'initial_weight': 1000, 'price': 19.99}, 'quantity': 1,
        'spec': {'values': {'nozzle_temp_min': 190, 'nozzle_temp_max': 220},
                 'sources': {'nozzle_temp_min': {'source': 'product-page', 'url': 'https://example.com/p'}}}}),
    'PATCH /api/inventory/{kind}/{item_id}': ('Inventory', 'Edit a vendor, filament or spool (expected values required)', {
        'changes': {'location': 'Shelf B'}, 'expected': {'location': 'Shelf A'}}),
    'POST /api/register': ('Inventory', 'Register into the temporary demo store (only with PRINTPORT_DEMO_FIXTURES=enabled; 404 otherwise)', {
        'product': {'manufacturer': 'ELEGOO', 'name': 'PLA', 'material': 'PLA'}, 'barcode': '6970000000000',
        'quantity': 1, 'location': 'Shelf A', 'price': 19.99}),
    'GET /api/storage/status': ('System', 'Storage backend status', None),
    # Product specifications
    'GET /api/inventory/product/{filament_id}': ('Product specifications', 'Product with specifications, provenance, locks, photos, barcodes and spools', None),
    'PUT /api/inventory/product/{filament_id}/spec': ('Product specifications', 'Save specifications with per-field sources', {
        'values': {'drying_temp': 55, 'drying_hours': 6}, 'mode': 'manual', 'locks': ['drying_temp']}),
    'POST /api/inventory/product/{filament_id}/images': ('Product specifications', 'Attach an uploaded photo to the product', {
        'image': 'digest returned by POST /api/uploads', 'kind': 'label_photo'}),
    'POST /api/inventory/spool/{spool_id}/images': ('Product specifications', 'Attach an uploaded photo to one spool', {
        'image': 'digest returned by POST /api/uploads'}),
    'DELETE /api/inventory/images/{digest}': ('Product specifications', 'Remove a photo', None),
    'POST /api/catalog/specs': ('Product specifications', 'Catalog specification candidates for a named product', {
        'manufacturer': 'Polymaker', 'name': 'PolyTerra PLA', 'material': 'PLA', 'net_weight': 1000, 'diameter': 1.75}),
    # Barcodes
    'GET /api/lookup': ('Barcodes and RFID', 'Look up a barcode in the inventory, then in the catalogs', None),
    # Catalogs
    'GET /api/catalog': ('Catalogs', 'Search the loaded catalogs', None),
    'GET /api/catalog/status': ('Catalogs', 'Which catalogs are loaded', None),
    # AI identification
    'POST /api/uploads': ('AI identification', 'Upload a photo (JPEG, PNG, WebP, HEIC or HEIF; converted to JPEG, metadata removed)', None),
    'GET /api/uploads/{digest}': ('AI identification', 'A sanitised uploaded photo', None),
    'POST /api/ai/identify/photo': ('AI identification', 'Identify a spool from uploaded photos', {
        'images': ['digest returned by POST /api/uploads'], 'provider_id': None, 'refresh': False}),
    'POST /api/ai/identify/url': ('AI identification', 'Identify a product from its manufacturer page', {
        'url': 'https://example.com/product', 'provider_id': None, 'refresh': False}),
    'POST /api/ai/identify/color': ('AI identification', 'Estimate the filament colour from photos (marked as an estimate)', {
        'images': ['digest returned by POST /api/uploads'], 'provider_id': None, 'refresh': False}),
    'POST /api/ai/results/{result_id}/{decision}': ('AI identification', 'Accept or reject an identification result', None),
    'GET /api/ai/activity': ('AI identification', 'AI Import history by category: identification, research, tests or registration (registered only when a spool was saved)', None),
    'GET /api/ai/results': ('AI identification', 'Recent identification results', None),
    'POST /api/ai/test': ('AI identification', 'Run one identification with a chosen provider (diagnostics)', {
        'provider_id': 'provider id', 'images': ['digest returned by POST /api/uploads']}),
    'POST /api/ai/compare': ('AI identification', 'Compare 2–4 providers on identical input', {
        'providers': ['provider id', 'provider id'], 'images': ['digest returned by POST /api/uploads']}),
    # AI research
    'POST /api/ai/research/specs': ('AI research', 'AI recall of published specifications (unverified)', {
        'manufacturer': 'Polymaker', 'name': 'PolyTerra PLA', 'material': 'PLA', 'provider_id': None, 'refresh': False}),
    'POST /api/ai/research/product': ('AI research', 'Research a whole product or chosen specifications', {
        'manufacturer': 'Polymaker', 'name': 'PolyTerra PLA', 'material': 'PLA', 'color_name': 'Charcoal Black',
        'net_weight': 1000, 'diameter': 1.75, 'product_url': 'https://example.com/polyterra',
        'fields': ['drying_temp', 'drying_hours', 'max_volumetric_speed'], 'use_ai': True, 'refresh': False}),
    'POST /api/inventory/product/{filament_id}/research/apply': ('AI research', 'Save confirmed research values with their sources', {
        'items': [{'key': 'drying_temp', 'value': 55, 'source': {'source': 'product-page', 'url': 'https://example.com/p',
                                                               'evidence': 'Drying: 55°C for 6 hours'}},
                  {'key': 'max_volumetric_speed', 'value': 15, 'source': {'source': 'ai-recall', 'model': 'model name',
                                                                          'confidence': 'medium'}},
                  {'key': 'density', 'value': 1.31, 'edited': True, 'source': {'source': 'manual'}}],
        'expected': {'density': 1.24}, 'overwrite_manual': []}),
    # AI providers and routing
    'GET /api/ai/providers': ('AI providers and routing', 'Configured providers (no credentials)', None),
    'POST /api/ai/providers': ('AI providers and routing', 'Add a provider', {
        'name': 'Local Qwen', 'kind': 'openai_compatible', 'base_url': 'http://192.168.10.50:8080/v1', 'model': 'model name',
        'enabled': True}),
    'PATCH /api/ai/providers/{provider_id}': ('AI providers and routing', 'Edit a provider', {'enabled': True}),
    'DELETE /api/ai/providers/{provider_id}': ('AI providers and routing', 'Remove a provider and its stored credential', None),
    'POST /api/ai/providers/{provider_id}/test': ('AI providers and routing', 'Connection test', None),
    'GET /api/ai/providers/{provider_id}/models': ('AI providers and routing', 'Models the provider offers', None),
    'POST /api/ai/providers/{provider_id}/resume': ('AI providers and routing', 'Lift a pause now', None),
    'GET /api/ai/routing': ('AI providers and routing', 'Per-task routing and fallbacks', None),
    'PUT /api/ai/routing': ('AI providers and routing', 'Save per-task routing. Fallbacks never include a separately billed API: one runs only when chosen for a request', {
        'default_provider': 'provider id', 'tasks': {'photo': 'provider id', 'specs': 'provider id'},
        'fallbacks': ['provider id']}),
    'GET /api/ai/history': ('AI providers and routing', 'Recent AI requests (metadata only)', None),
    'GET /api/ai/stats': ('AI providers and routing', 'Request counts, latency and failures per provider', None),
    'GET /api/ai/chatgpt/methods': ('AI providers and routing', 'Available ChatGPT sign-in methods', None),
    'GET /api/ai/chatgpt/signin-apps': ('AI providers and routing', 'Sign-in helper downloads', None),
    'GET /api/ai/chatgpt/signin-apps/{platform}': ('AI providers and routing', 'Sign-in helper for one platform', None),
    'POST /api/ai/providers/{provider_id}/chatgpt/start': ('AI providers and routing', 'Begin “Continue with ChatGPT”', None),
    'POST /api/ai/chatgpt/complete': ('AI providers and routing', 'Finish the ChatGPT sign-in from the callback address', {
        'callback': 'http://localhost:1455/auth/callback?code=…&state=…'}),
    'GET /api/ai/providers/{provider_id}/chatgpt/helper': ('AI providers and routing', 'Workstation sign-in helper', None),
    'POST /api/ai/providers/{provider_id}/chatgpt/credential': ('AI providers and routing', 'Import the helper’s credential file (encrypted at rest)', None),
    'POST /api/ai/providers/{provider_id}/chatgpt/disconnect': ('AI providers and routing', 'Disconnect the ChatGPT session', None),
    # Filament profiles and calibrations
    'GET /api/profiles/library': ('Filament profiles', 'Every product with its profile and calibration summary', None),
    'PUT /api/profiles/library/{filament_id}/favorite': ('Filament profiles', 'Mark a product as a favourite', {'favorite': True}),
    'GET /api/profiles': ('Filament profiles', 'Profiles', None),
    'GET /api/profiles/{profile_id}': ('Filament profiles', 'One profile with its versions and calibrations', None),
    'POST /api/profiles': ('Filament profiles', 'Create a profile', {
        'filament_id': 1, 'name': 'K2 Plus 0.4 mm', 'printer_model': 'K2 Plus', 'nozzle': '0.4', 'source': 'manual',
        'settings': {'nozzle_temp': 215, 'bed_temp': 60, 'flow_ratio': 0.98}}),
    'PATCH /api/profiles/{profile_id}': ('Filament profiles', 'Save a new profile version', {
        'expected_version': 3, 'settings': {'nozzle_temp': 220}}),
    'POST /api/profiles/{profile_id}/revert/{version}': ('Filament profiles', 'Revert to an earlier version (as a new version)', {
        'expected_version': 4}),
    'POST /api/profiles/{profile_id}/duplicate': ('Filament profiles', 'Duplicate a profile', {'name': 'Copy for 0.6 mm'}),
    'DELETE /api/profiles/{profile_id}': ('Filament profiles', 'Remove a profile', None),
    'POST /api/profiles/import/preview': ('Filament profiles', 'Preview a machine, process or filament preset import (nothing saved)', {
        'content': '{ … OrcaSlicer or Creality Print preset JSON … }'}),
    'POST /api/profiles/import': ('Filament profiles', 'Import a preset as a draft; unmanaged settings and custom G-code are kept verbatim', {
        'content': '{ … preset JSON … }', 'file_name': 'Voron 0.4.json', 'name': 'Voron 2.4 0.4', 'filament_id': None}),
    'POST /api/profiles/import/archive/preview': ('Filament profiles', 'List the presets in a slicer export archive (.zip, .orca_printer, .creality_printer …); nothing saved', {
        'data': '<base64 of the archive>', 'file_name': 'Process presets.zip'}),
    'POST /api/profiles/import/archive': ('Filament profiles', 'Import selected presets from a slicer export archive as drafts', {
        'data': '<base64 of the archive>', 'file_name': 'Process presets.zip', 'select': [0, 2], 'filament_ids': {'2': 16}}),
    'GET /api/profiles/{profile_id}/export': ('Filament profiles', 'Export a profile; repeat fix=<setting> for corrections approved in the preflight (this file only)', None),
    'GET /api/profiles/{profile_id}/export/preflight': ('Filament profiles', 'Known slicer incompatibilities in the export: value, inherited source, accepted range, safe correction', None),
    'POST /api/profiles/bundle/check': ('Filament profiles', 'Check a machine/process/filament set: versions, calibration, compatibility, preflight (nothing saved)', {
        'format': 'orcaslicer', 'machine': '1f67e8962e686000', 'process': '08013dd67adefebe', 'filament': '106a7eceaee77cfd'}),
    'POST /api/profiles/bundle': ('Filament profiles', 'Download the set as the slicer\'s native printer bundle or a ZIP with instructions', {
        'format': 'orcaslicer', 'packaging': 'native', 'machine': '1f67e8962e686000', 'process': '08013dd67adefebe',
        'fixes': {'1f67e8962e686000': ['retraction_distances_when_cut']}}),
    'GET /api/profiles/ai/options': ('AI profile builder', 'Printers, nozzles, plates, slicers, objectives, bases and AI availability', None),
    'POST /api/profiles/ai/generate': ('AI profile builder', 'Generate a reviewable profile proposal (nothing saved)', {
        'kind': 'process', 'slicer': 'crealityprint', 'printer_id': 'd7adfff1012b083f', 'nozzle': '0.4',
        'nozzle_type': 'hardened_steel', 'plate': 'textured', 'filament_id': 3, 'objective': 'strength',
        'requirements': 'Functional bracket, no supports', 'base': {'official': '0.20mm Standard @Creality K2 0.4 nozzle'}}),
    'POST /api/profiles/ai/{proposal_id}/save': ('AI profile builder', 'Save reviewed changes as a new profile or version', {
        'name': 'K2 PETG strength 0.4', 'decisions': {'wall_loops': {'accept': True}, 'outer_wall_speed': {'value': 150},
                                                      'sparse_infill_density': {'accept': False}}}),
    'POST /api/profiles/{profile_id}/ai/diagnose': ('AI profile builder', 'Diagnose a print problem from photos (recorded, not definitive)', {
        'images': ['<upload id>'], 'issues': ['stringing'], 'problem': 'Fine strings between towers'}),
    'POST /api/profiles/{profile_id}/ai/diagnose/{diagnosis_id}/apply': ('AI profile builder', 'Apply accepted adjustments as a new version', {
        'accept': ['retraction_length'], 'values': {'retraction_length': 0.9}, 'expected_version': 2}),
    'POST /api/profiles/{profile_id}/ai/outcome': ('AI profile builder', 'Record whether an applied adjustment helped (before/after photos)', {
        'adjustment_id': '<calibration id>', 'outcome': 'improved', 'photos': ['<upload id>'], 'note': 'Strings gone'}),
    'POST /api/profiles/{profile_id}/calibrations': ('Calibrations', 'Record a calibration (optionally apply its result)', {
        'kind': 'flow', 'spool_id': 7, 'inputs': {'start': 0.95, 'end': 1.05}, 'result': {'flow_ratio': 0.98},
        'notes': 'Cube test', 'apply': True, 'expected_version': 3}),
    # Labels
    'GET /api/labels/templates': ('Labels', 'Label templates', None),
    'POST /api/labels/templates': ('Labels', 'Save a label template', {
        'name': 'Compact label', 'is_default': 1, 'settings': {'size': 'compact'}}),
    'DELETE /api/labels/templates/{template_id}': ('Labels', 'Remove a label template', None),
    'GET /api/labels/history': ('Labels', 'Label print history', None),
    'POST /api/labels/history': ('Labels', 'Record printed labels', {'spool_ids': [1, 2]}),
    # Printers and filament systems
    'GET /api/printers': ('Printers and filament systems', 'Configured printers', None),
    'POST /api/printers': ('Printers and filament systems', 'Add a printer (read-only monitoring)', {
        'name': 'K2 Plus', 'manufacturer': 'Creality', 'model': 'K2 Plus', 'adapter': 'creality-k2', 'address': '192.168.10.80'}),
    'PATCH /api/printers/{printer_id}': ('Printers and filament systems', 'Edit a printer', {'name': 'Workshop K2'}),
    'DELETE /api/printers/{printer_id}': ('Printers and filament systems', 'Remove a printer (history is kept)', None),
    'GET /api/printer/dashboard': ('Printers and filament systems', 'Live dashboard: printer, filament systems, slots and assignments', None),
    'GET /api/hardware/images': ('Printers and filament systems', 'Hardware image library: bundled photos with credits and the picture chosen for each printer and unit', None),
    'PUT /api/hardware/images/{target}': ('Printers and filament systems', 'Choose the picture for a printer or unit (auto, illustration, bundled or uploaded photo) and its slot anchors. For an uploaded photo, optional digest=<photo digest>: refused with 409 if the photo has changed since it was shown', {
        'source': 'upload', 'anchors': [{'x': 0.25, 'y': 0.4, 'r': 0.08}]}),
    'POST /api/hardware/images/{target}/photo': ('Printers and filament systems', 'Upload a photo of your own printer or unit (JPEG, PNG, WebP, HEIC or HEIF; converted to JPEG, metadata removed, kept on this installation)', None),
    'DELETE /api/hardware/images/{target}/photo': ('Printers and filament systems', 'Remove your photo from a printer or unit. A device set to your photo returns to Automatic and frees its place in the hardware image library; a device with a bundled or illustration choice keeps its place until it is set to Automatic. A device set to Automatic keeps its place while the photo is attached. Optional digest=<photo digest> and attached=<time the photo was attached>: refused with 409 if the photo has changed or was attached again. The stored file stays on this installation', None),
    'GET /api/printer/history': ('Printers and filament systems', 'Print history recorded from the printer', None),
    # Camera and lighting
    'GET /api/camera/stream': ('Camera and lighting', 'Camera stream through the local relay', None),
    'GET /api/system/camera-relay': ('Camera and lighting', 'Camera relay health', None),
    # Settings and integrations
    'GET /api/settings': ('Settings and integrations', 'Application settings', None),
    'PUT /api/settings': ('Settings and integrations', 'Save application settings (up to 64 key/value pairs)', {'example_key': 'value'}),
    'GET /api/preferences': ('Settings and integrations', 'Your preferences', None),
    'PUT /api/preferences': ('Settings and integrations', 'Save your preferences (up to 64 key/value pairs)', {'example_key': 'value'}),
    'GET /api/tokens': ('Settings and integrations', 'API tokens (never the secret)', None),
    'POST /api/tokens': ('Settings and integrations', 'Create an API token (the secret is shown once)', {
        'name': 'OrcaSlicer', 'scopes': ['inventory:read'], 'ttl_days': 365}),
    'DELETE /api/tokens/{token_id}': ('Settings and integrations', 'Revoke an API token', None),
    'GET /api/developer/info': ('Settings and integrations', 'Developer center: APIs, endpoints, scopes and activity', None),
    'GET /api/system/updates': ('Settings and integrations', 'Update channel and available versions', None),
    'PUT /api/system/updates/channel': ('Settings and integrations', 'Choose the update channel', {'channel': 'stable'}),
    # Authentication
    'GET /api/auth/session': ('Authentication', 'Current session', None),
    'POST /api/auth/login': ('Authentication', 'Sign in', {'username': 'owner', 'password': '…'}),
    'POST /api/auth/logout': ('Authentication', 'Sign out', None),
    'POST /api/auth/setup': ('Authentication', 'First-run setup with the one-time setup code', {
        'code': 'one-time code', 'username': 'owner', 'password': '…'}),
    'GET /api/auth/users': ('Authentication', 'Local accounts (administrators)', None),
    'POST /api/auth/users': ('Authentication', 'Add an administrator account', {'username': 'helper', 'password': '…'}),
    'POST /api/auth/users/{user_id}/{action}': ('Authentication', 'Disable, enable, reset the password of (password) sign out (sign-out) or remove the two-factor setup of (mfa-reset) another account', {'password': '… (reset only)'}),
    'GET /api/auth/sessions': ('Authentication', 'Your active sessions', None),
    'POST /api/auth/sessions/{handle}/revoke': ('Authentication', 'End one of your sessions (or all others: handle "others")', None),
    'POST /api/auth/password': ('Authentication', 'Change your password (other sessions are signed out; a two-factor code is also required when it is on)', {'current': '…', 'password': '…', 'code': '123456'}),
    'POST /api/auth/login/mfa': ('Authentication', 'Sign-in step 2: a code from the authenticator app, or a recovery code, for the ticket from step 1', {'ticket': '…', 'code': '123456'}),
    'GET /api/auth/mfa': ('Authentication', 'Your two-factor status: enabled, unused recovery codes, whether the policy requires it', None),
    'POST /api/auth/mfa/begin': ('Authentication', 'Start setting up an authenticator app (password required); returns the key and otpauth URI, stored only after confirmation', {'password': '…'}),
    'POST /api/auth/mfa/confirm': ('Authentication', 'Confirm setup with a code from the app; turns two-factor on, returns 10 one-time recovery codes and signs out your other sessions', {'code': '123456'}),
    'POST /api/auth/mfa/disable': ('Authentication', 'Turn two-factor off (password and code; refused while the policy requires it)', {'password': '…', 'code': '123456'}),
    'POST /api/auth/mfa/recovery-codes': ('Authentication', 'Replace all recovery codes (password and code)', {'password': '…', 'code': '123456'}),
    'GET /api/auth/policy': ('Authentication', 'Whether two-factor authentication is required for every account', None),
    'PUT /api/auth/policy': ('Authentication', 'Require two-factor for every account, or make it optional (your own two-factor, password and code required)', {'require_mfa': True, 'password': '…', 'code': '123456'}),
    'POST /api/auth/unlock': ('Authentication', 'No-login mode with the administrator lock: unlock sensitive operations for 15 minutes in this browser (local administrator password, plus a two-factor code if set up)', {'username': '…', 'password': '…', 'code': '123456'}),
    'POST /api/auth/lock': ('Authentication', 'No-login mode: end the administrator unlock in this browser', None),
    'POST /api/auth/personal': ('Authentication', 'No-login mode: sign in as yourself for up to 12 hours so your own AI connections (your ChatGPT plan) can be used; grants no administration', {'username': '…', 'password': '…', 'code': '123456'}),
    'POST /api/auth/personal/end': ('Authentication', 'No-login mode: end the personal sign-in in this browser', None),
    'GET /api/auth/history': ('Authentication', 'Sign-in and security history (no passwords, codes or attempted user names)', None),
    # System
    'GET /api/system/version': ('System', 'Version, commit, image, deployment time and database schema', None),
}
NOT_YET = ['Storing RFID tag associations (RFID data reported by printers is shown read-only)',
           'Barcode association editing after registration']

_cache: dict | None = None


def documented_routes(app) -> list[APIRoute]:
    return [r for r in app.routes if isinstance(r, APIRoute) and r.include_in_schema and r.path.startswith('/api/')]


def build(app, version: str) -> dict:
    global _cache
    from services.printport import auth as pp_auth, config
    mode = config.auth_mode()
    if _cache is not None and _cache['info']['version'] == version and _cache.get('x-auth-mode') == mode:
        return _cache
    access = {
        'local': 'They need the signed-in administrator session (cookie `printport_session`).',
        'none': 'This installation runs without sign-in (no-login mode): they are open to the approved networks; '
                'sensitive operations need the administrator unlock (cookie `printport_admin`) once an account exists.',
        'authentik': 'They need a session of the Authentik outpost in front of Printport; Printport validates it with '
                     'the outpost on every request.'}[mode]
    spec = get_openapi(title=TITLE, version=version, routes=documented_routes(app), description=(
        'The endpoints the Printport web app uses. ' + access + ' Requests that change data must also send '
        '`X-Printport-Request: 1` from the configured origin. API tokens are '
        'not accepted here: use the Printport API or the Spoolman-compatible API for integrations.\n\n'
        'Not available through any API: printer commands other than the chamber light, RFID programming and '
        'automatic filament deductions.\n\nNot implemented yet: ' + '; '.join(NOT_YET) + '.'))
    spec['servers'] = [{'url': '/'}]
    spec['tags'] = [{'name': n, 'description': d} for n, d in TAGS]
    spec['x-auth-mode'] = mode
    spec.setdefault('components', {})['securitySchemes'] = {
        'local': {'session': {'type': 'apiKey', 'in': 'cookie', 'name': 'printport_session',
                              'description': 'Signed-in administrator session'}},
        'none': {'adminUnlock': {'type': 'apiKey', 'in': 'cookie', 'name': 'printport_admin',
                                 'description': 'Administrator unlock (no-login mode, sensitive operations only)'}},
        'authentik': {'proxySession': {'type': 'apiKey', 'in': 'cookie', 'name': 'authentik_proxy',
                                       'description': 'Session of the Authentik outpost; the cookie name follows the '
                                                      'outpost configuration'}}}[mode]
    public = {'GET /api/auth/session', 'POST /api/auth/login', 'POST /api/auth/login/mfa', 'POST /api/auth/setup',
              'POST /api/auth/logout'}
    for path, item in spec['paths'].items():
        for method, op in item.items():
            key = f'{method.upper()} {path}'
            tag, summary, example = OPS.get(key, ('Undocumented', op.get('summary', ''), None))
            op['tags'] = [tag]
            op['summary'] = summary
            # sign-in routes are open only where the runtime opens them: GETs in every mode, the POST steps only in
            # local mode (require_administrator); every change still needs the CSRF header (origin_ok)
            if key in public and (mode == 'local' or method == 'get'):
                pass
            elif mode == 'local':
                op['security'] = [{'session': []}]
            elif mode == 'authentik':
                op['security'] = [{'proxySession': []}]
            else:
                op['security'] = [{'adminUnlock': []}] if pp_auth.is_sensitive(method.upper(), path) else []
            if method in ('post', 'put', 'patch', 'delete'):
                op.setdefault('parameters', []).append({'name': 'X-Printport-Request', 'in': 'header', 'required': True,
                                                        'schema': {'type': 'string', 'enum': ['1']},
                                                        'description': 'CSRF guard for browser sessions'})
            if example is not None and 'requestBody' not in op:
                op['requestBody'] = {'required': True, 'content': {'application/json': {
                    'schema': {'type': 'object'}, 'example': example}}}
            elif key == 'POST /api/uploads':
                op['requestBody'] = {'required': True, 'content': {
                    t: {'schema': {'type': 'string', 'format': 'binary'}}
                    for t in ('image/jpeg', 'image/png', 'image/webp', 'image/heic', 'image/heif')}}
    _cache = spec
    return spec
