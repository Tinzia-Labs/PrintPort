"""Sign in with ChatGPT for a self-hosted application (OpenAI's open-source / locally hosted client flow).

Reusable: nothing here imports the host application. The application calls
:func:`configure` once with its own identity (name, credential-file format, helper
template) and passes any store with the small :class:`CredentialStore` interface.
Each application keeps its *own* OpenAI client registration and host ID; credentials
are never shared between applications. Printport's wiring is
``services/printport/chatgpt_auth.py``.

The application registers *its own* client with OpenAI through the documented dynamic
registration (``client_id=dynamic_agent_client`` on first sign-in, then the issued
``oaiapp_...`` ID) and its *own* persistent host identifier (``ext_agent_host_id``).
It never uses the Codex client, Codex credentials or browser cookies.

Sign-in methods are pluggable (``METHODS``); the inference provider in ``ai.py`` only
asks :class:`TokenManager` for a current access token and never knows how the
credential was obtained.

* ``transfer`` (implemented, the documented headless path): OpenAI only allows a
  ``127.0.0.1`` loopback redirect, which cannot reach a remote Docker host. The owner
  downloads a small helper from the application (it carries the host ID and issued
  client ID), runs it on the computer with the browser, completes Authorization Code +
  PKCE there, and uploads the resulting credential file to the application over the
  authenticated HTTPS session ("transfer the protected credential file ... over a
  secure channel", developers.openai.com/siwc/token-sharing-open-source/self-hosted-vms).
* ``device`` (not offered): OpenAI's discovery document advertises only the
  ``authorization_code`` and ``refresh_token`` grants and no device authorization
  endpoint, and the Sign in with ChatGPT docs do not describe a device flow.
  :func:`device_authorization_available` re-checks discovery at runtime so the method
  can be enabled without touching the provider once OpenAI publishes it.

Tokens are stored only as an encrypted secret, never returned to the browser, logged
or put in URLs. Refreshes are serialized (refresh tokens rotate).
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import secrets
import time
import uuid
from urllib.parse import parse_qsl, quote, urlencode, urlsplit
import httpx
import jwt

from dataclasses import dataclass
from pathlib import Path
from typing import Protocol


class CredentialStore(Protocol):
    """What the sign-in needs from the host application: encrypted secrets and plain settings."""
    def has_secret(self, name: str) -> bool: ...
    def reveal_secret(self, name: str) -> str | None: ...
    def set_secret(self, name: str, value: str, actor: str | None) -> None: ...
    def delete_secret(self, name: str, actor: str | None) -> None: ...
    def get_settings(self) -> dict: ...
    def put_settings(self, values: dict, actor: str | None) -> dict: ...


Store = CredentialStore


@dataclass(frozen=True)
class AppIdentity:
    """The host application's own identity at OpenAI and towards its owner."""
    name: str                       # agent_name_hint on first registration, and in messages
    file_format: str                # format tag of the transfer credential file
    public_url_setting: str         # how the owner sets the public address (for the error message)
    helper_template: Path | None    # workstation helper with __HOST_ID__/__CLIENT_ID__/__PRINTPORT_URL__


APP = AppIdentity(name='Printport', file_format='printport-chatgpt-credential', public_url_setting='its public URL',
                  helper_template=None)


def configure(identity: AppIdentity) -> None:
    """Set the host application's identity; call once at import time of the app's wiring module."""
    global APP, AGENT_NAME, FILE_FORMAT
    APP, AGENT_NAME, FILE_FORMAT = identity, identity.name, identity.file_format

ISSUER = 'https://auth.openai.com'
DISCOVERY = ISSUER + '/.well-known/openid-configuration'
RESOURCE = 'https://api.openai.com/v1'
API_BASE = RESOURCE
SCOPES = ('openid', 'profile', 'email', 'offline_access', 'resource.invoke', 'chatgpt.tokens.use.direct')
REQUIRED_SCOPES = {'offline_access', 'resource.invoke', 'chatgpt.tokens.use.direct'}
DYNAMIC_CLIENT = 'dynamic_agent_client'
AGENT_NAME = APP.name
CALLBACK_PORTS = range(1455, 1465)          # loopback only; the docs allow only the port to vary
DEVICE_GRANT = 'urn:ietf:params:oauth:grant-type:device_code'
FILE_FORMAT = APP.file_format
MAX_FILE = 64 * 1024
REFRESH_MARGIN = 120                         # refresh this many seconds before expiry
HOST_SETTING = 'chatgpt_host_id'


class ChatGPTAuthError(RuntimeError):
    def __init__(self, status: int, message: str, needs_sign_in: bool = False, code: str | None = None):
        super().__init__(message)
        self.status, self.needs_sign_in, self.code = status, needs_sign_in, code


# -- personal authorization boundary -----------------------------------------------------------
# A ChatGPT plan belongs to one person. Every stored connection records who authorized it
# (``authorized_by``: {'id', 'name'}, a stable identity supplied by the host application), and a token is
# only ever handed out for a request made by that same person. Connections without an owner (made by an
# earlier version) are not used until their owner connects again.
def authorized_by(rec: dict | None) -> dict | None:
    owner = (rec or {}).get('authorized_by')
    return owner if isinstance(owner, dict) and owner.get('id') else None


def check_person(rec: dict | None, person: dict | None) -> None:
    owner = authorized_by(rec)
    if owner is None:
        raise ChatGPTAuthError(403, 'This ChatGPT plan connection has no confirmed owner. The person whose plan it '
                                    'is must connect it again while signed in as themselves.',
                               needs_sign_in=True, code='no_owner')
    if not person or person.get('id') != owner['id']:
        raise ChatGPTAuthError(403, f"This ChatGPT plan belongs to {owner.get('name') or 'another person'}. Only they "
                                    'can use it, while signed in as themselves.', code='not_owner')
    if owner.get('cred') and person.get('cred') != owner['cred']:
        raise ChatGPTAuthError(403, 'The password of the account that connected this ChatGPT plan has been changed '
                                    'or reset since. Its owner must connect it again.', needs_sign_in=True,
                               code='no_owner')


def _require_person(person: dict | None) -> dict:
    if not person or not person.get('id'):
        raise ChatGPTAuthError(403, 'Sign in as yourself to connect your own ChatGPT plan.', code='person_required')
    owner = {'id': str(person['id']), 'name': str(person.get('name') or '')[:80]}
    if person.get('cred'):
        owner['cred'] = str(person['cred'])
    return owner


def secret_name(provider_id: str) -> str:
    return f'ai.{provider_id}.chatgpt'


# -- identity ----------------------------------------------------------------------------
def host_id(store: Store, actor: str | None = None) -> str:
    """The application's persistent ext_agent_host_id (one per installation, never a credential)."""
    current = store.get_settings().get(HOST_SETTING)
    if isinstance(current, str) and current.startswith('urn:uuid:'):
        return current
    value = f'urn:uuid:{uuid.uuid4()}'
    store.put_settings({HOST_SETTING: value}, actor or 'system')
    return value


# -- discovery -----------------------------------------------------------------------------
_discovery: dict = {}


async def discovery(client: httpx.AsyncClient | None = None, max_age: float = 3600) -> dict:
    if _discovery.get('at', 0) > time.time() - max_age:
        return _discovery['doc']
    own = client is None
    client = client or httpx.AsyncClient(timeout=10, trust_env=False)
    try:
        r = await client.get(DISCOVERY)
        r.raise_for_status()
        doc = r.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise ChatGPTAuthError(502, 'Could not reach OpenAI sign-in discovery') from exc
    finally:
        if own:
            await client.aclose()
    if doc.get('issuer') != ISSUER:
        raise ChatGPTAuthError(502, 'Unexpected OpenAI issuer')
    _discovery.update(doc=doc, at=time.time())
    return doc


def device_authorization_available(doc: dict) -> bool:
    return bool(doc.get('device_authorization_endpoint')) and DEVICE_GRANT in (doc.get('grant_types_supported') or [])


async def methods(client: httpx.AsyncClient | None = None) -> list[dict]:
    try:
        doc = await discovery(client)
        device = device_authorization_available(doc)
        why = None if device else ('OpenAI does not offer device sign-in for this client type: its sign-in service '
                                   'advertises no device authorization grant.')
    except ChatGPTAuthError:
        device, why = False, 'OpenAI sign-in discovery is unreachable right now.'
    return [{'method': 'browser', 'available': True, 'label': 'Continue with ChatGPT',
             'detail': f'Authorization Code with PKCE held by {APP.name}; the browser returns through 127.0.0.1 '
                       f'({APP.name} Sign-in app, or paste the address).'},
            {'method': 'transfer', 'available': True, 'label': 'Advanced: upload a credential file',
             'detail': 'For computers where neither the app nor pasting works.'},
            {'method': 'device', 'available': False, 'label': 'Device code', 'detail': why if not device else
             f'Advertised by OpenAI but not yet enabled in this {APP.name} version.'}]


# -- browser sign-in (preferred) ---------------------------------------------------------
# The application is the OAuth client: it creates the PKCE verifier, state and nonce and never lets
# them leave the server. OpenAI only accepts a loopback redirect, so the browser lands on
# http://127.0.0.1:<port>/auth/callback. The application's Sign-in app (a tiny relay with no
# secrets) sends the browser straight back to the application with the callback parameters in the URL
# fragment; without the app, the owner pastes that address. The authorization code is single
# use and worthless without the verifier held here, and no token ever leaves the server.
RELAY_PORT = 1457                     # Codex CLI uses 1455; keep clear of it
RELAY_REDIRECT = f'http://127.0.0.1:{RELAY_PORT}/auth/callback'
PENDING_TTL = 900
_pending: dict[str, dict] = {}


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b'=').decode()


def encode_state(origin: str) -> str:
    """Random part plus the application origin, so the relay knows where to send the browser back."""
    return _b64url(secrets.token_bytes(24)) + '.' + _b64url(origin.encode())


def _prune() -> None:
    now = time.time()
    for k in [k for k, v in _pending.items() if v['expires'] < now]:
        _pending.pop(k, None)


async def start_sign_in(store: Store, provider_id: str, origin: str, actor: str,
                        client: httpx.AsyncClient | None = None, *, person: dict | None = None) -> dict:
    owner = _require_person(person)
    _check_replace(store, provider_id, owner)
    parts = urlsplit(origin)
    if parts.scheme not in ('https', 'http') or not parts.hostname or parts.path not in ('', '/') or parts.query:
        raise ChatGPTAuthError(400, f'{APP.name} needs its public address ({APP.public_url_setting}) to sign in')
    origin = f'{parts.scheme}://{parts.netloc}'
    doc = await discovery(client)
    _prune()
    for k in [k for k, v in _pending.items() if v['provider_id'] == provider_id]:
        _pending.pop(k, None)                                   # one sign-in at a time per provider
    verifier = _b64url(secrets.token_bytes(48))
    state, nonce = encode_state(origin), _b64url(secrets.token_bytes(24))
    cid = issued_client_id(store, provider_id) or DYNAMIC_CLIENT
    params = {'client_id': cid, 'ext_agent_host_id': host_id(store, actor), 'response_type': 'code',
              'redirect_uri': RELAY_REDIRECT, 'scope': ' '.join(SCOPES), 'resource': RESOURCE, 'state': state,
              'nonce': nonce, 'code_challenge': _b64url(hashlib.sha256(verifier.encode()).digest()),
              'code_challenge_method': 'S256'}
    if cid == DYNAMIC_CLIENT:
        params['agent_name_hint'] = APP.name
    _pending[state] = {'provider_id': provider_id, 'verifier': verifier, 'nonce': nonce, 'client_id': cid,
                       'expires': time.time() + PENDING_TTL, 'actor': actor, 'owner': owner}
    return {'authorize_url': doc['authorization_endpoint'] + '?' + urlencode(params, quote_via=quote),
            'expires_in': PENDING_TTL, 'relay_port': RELAY_PORT}


def parse_callback(raw: str) -> dict:
    """Accept the pasted loopback address, the application's return URL, or a bare query string."""
    raw = (raw or '').strip()
    if len(raw) > 8192:
        raise ChatGPTAuthError(400, 'That address is too long')
    if '://' in raw:
        parts = urlsplit(raw)
        if parts.hostname in ('127.0.0.1', 'localhost'):
            if parts.path != '/auth/callback':
                raise ChatGPTAuthError(400, 'That is not the sign-in address. Copy the full address of the tab ChatGPT sent you to.')
            raw = parts.query
        else:
            raw = parts.fragment.split('?', 1)[1] if '?' in parts.fragment else parts.query
    elif raw.startswith('#'):                                   # the fragment the application page hands over
        raw = raw.split('?', 1)[1] if '?' in raw else ''
    q = dict(parse_qsl(raw.lstrip('?')))
    if not q.get('state') or not (q.get('code') or q.get('error')):
        raise ChatGPTAuthError(400, 'That address does not contain a sign-in result. Copy the full address of the tab ChatGPT sent you to.')
    return q


async def complete_sign_in(store: Store, raw_callback: str, actor: str,
                           client: httpx.AsyncClient | None = None, *, person: dict | None = None) -> dict:
    owner = _require_person(person)
    q = parse_callback(raw_callback)
    _prune()
    pending = None
    for k in list(_pending):
        if hmac.compare_digest(k, q['state']):
            pending = _pending.pop(k)                          # single use, success or not
            break
    if pending is None:
        raise ChatGPTAuthError(400, 'This sign-in expired or was already used. Click Continue with ChatGPT again.')
    if (pending.get('owner') or {}).get('id') != owner['id']:
        raise ChatGPTAuthError(403, 'Finish the sign-in as the same person who started it.', code='not_owner')
    if q.get('error'):
        raise ChatGPTAuthError(400, 'Sign-in was cancelled or denied at ChatGPT.' if q['error'] == 'access_denied'
                               else f'ChatGPT did not complete the sign-in ({q["error"][:60]}).')
    issued = q.get('client_id') or (pending['client_id'] if pending['client_id'] != DYNAMIC_CLIENT else None)
    if not issued or not issued.startswith('oaiapp_') or (
            pending['client_id'] != DYNAMIC_CLIENT and issued != pending['client_id']):
        raise ChatGPTAuthError(400, 'OpenAI returned an unexpected app registration; sign-in stopped.')
    doc = await discovery(client)
    form = {'grant_type': 'authorization_code', 'client_id': issued, 'code': q['code'],
            'code_verifier': pending['verifier'], 'redirect_uri': RELAY_REDIRECT, 'resource': RESOURCE}
    own = client is None
    client = client or httpx.AsyncClient(timeout=20, trust_env=False)
    try:
        r = await client.post(doc['token_endpoint'], data=form)
    except httpx.HTTPError as exc:
        raise ChatGPTAuthError(502, 'Could not reach OpenAI to finish the sign-in') from exc
    finally:
        if own:
            await client.aclose()
    if r.status_code >= 300:
        raise ChatGPTAuthError(400, f'OpenAI refused the sign-in code ({r.status_code}). Click Continue with ChatGPT again.')
    tok = r.json()
    if not all(isinstance(tok.get(k), str) and tok[k] for k in ('access_token', 'id_token')):
        raise ChatGPTAuthError(502, 'OpenAI returned an incomplete sign-in')
    if not tok.get('refresh_token'):
        raise ChatGPTAuthError(400, f'OpenAI did not grant offline access, so {APP.name} could not keep the sign-in.')
    claims = await verify_id_token(tok['id_token'], issued, client if not own else None)
    if not hmac.compare_digest(str(claims.get('nonce') or ''), pending['nonce']):
        raise ChatGPTAuthError(400, 'The sign-in did not match this request; stopped.')
    scopes = sorted(set((tok.get('scope') or ' '.join(SCOPES)).split()))
    if not REQUIRED_SCOPES <= set(scopes):
        raise ChatGPTAuthError(400, 'ChatGPT plan usage was not granted (missing scopes)')
    pid = pending['provider_id']
    old = load(store, pid)
    if old and old.get('subject') and old['subject'] != claims.get('sub'):
        raise ChatGPTAuthError(409, 'This provider is connected to a different ChatGPT account. Disconnect it first.')
    now = time.time()
    rec = {'issuer': ISSUER, 'client_id': issued, 'ext_agent_host_id': host_id(store), 'subject': claims.get('sub'),
           'email': claims.get('email'), 'id_token': tok['id_token'], 'access_token': tok['access_token'],
           'refresh_token': tok['refresh_token'], 'token_type': tok.get('token_type') or 'Bearer', 'scopes': scopes,
           'expires_at': now + int(tok.get('expires_in') or 3600), 'saved_at': now, 'method': 'browser',
           'authorized_by': owner}
    save(store, pid, rec, actor)
    return {'provider_id': pid, **summary(rec, owner)}


# -- credential file (transfer method) ---------------------------------------------------
def _b64json(part: str) -> dict:
    return json.loads(base64.urlsafe_b64decode(part + '=' * (-len(part) % 4)))


async def verify_id_token(id_token: str, client_id: str, client: httpx.AsyncClient | None = None) -> dict:
    """Signature (OpenAI JWKS), issuer and audience. Expiry is not enforced on import:
    the helper validated a fresh token and nonce; an older id_token only names the account."""
    doc = await discovery(client)
    own = client is None
    client = client or httpx.AsyncClient(timeout=10, trust_env=False)
    try:
        jwks = (await client.get(doc['jwks_uri'])).json()
    except (httpx.HTTPError, ValueError, KeyError) as exc:
        raise ChatGPTAuthError(502, 'Could not load OpenAI signing keys') from exc
    finally:
        if own:
            await client.aclose()
    try:
        kid = jwt.get_unverified_header(id_token).get('kid')
        key = next(jwt.PyJWK(k) for k in jwks.get('keys', []) if k.get('kid') == kid)
        return jwt.decode(id_token, key.key, algorithms=['RS256'], audience=client_id, issuer=ISSUER,
                          options={'verify_exp': False})
    except (StopIteration, jwt.PyJWTError) as exc:
        raise ChatGPTAuthError(400, 'The credential\'s ID token is not a valid OpenAI token for this client') from exc


def parse_credential_file(raw: bytes, expected_host: str) -> dict:
    if len(raw) > MAX_FILE:
        raise ChatGPTAuthError(400, 'Credential file too large')
    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise ChatGPTAuthError(400, 'Not a credential file') from exc
    if not isinstance(data, dict) or data.get('format') != APP.file_format:
        raise ChatGPTAuthError(400, f'Not a {APP.name} ChatGPT credential file')
    for k in ('client_id', 'ext_agent_host_id', 'id_token', 'access_token', 'refresh_token'):
        if not isinstance(data.get(k), str) or not data[k] or len(data[k]) > 16000:
            raise ChatGPTAuthError(400, f'Credential file is missing {k}')
    if data.get('issuer') != ISSUER:
        raise ChatGPTAuthError(400, 'Credential was not issued by OpenAI')
    if data['client_id'] == DYNAMIC_CLIENT or not data['client_id'].startswith('oaiapp_'):
        raise ChatGPTAuthError(400, 'Credential has no issued client ID')
    if data['ext_agent_host_id'] != expected_host:
        # Never let another host's registration overwrite this installation's identity.
        raise ChatGPTAuthError(400, f'This credential was created for a different {APP.name} installation')
    scopes = set(data.get('scopes') or [])
    if not REQUIRED_SCOPES <= scopes:
        raise ChatGPTAuthError(400, 'ChatGPT plan usage was not granted (missing scopes)')
    return data


def _record(data: dict, claims: dict) -> dict:
    now = time.time()
    saved = float(data.get('saved_at_epoch') or now)
    return {'issuer': ISSUER, 'client_id': data['client_id'], 'ext_agent_host_id': data['ext_agent_host_id'],
            'subject': claims.get('sub'), 'email': claims.get('email') or data.get('email'),
            'id_token': data['id_token'], 'access_token': data['access_token'], 'refresh_token': data['refresh_token'],
            'token_type': data.get('token_type') or 'Bearer', 'scopes': sorted(set(data.get('scopes') or [])),
            'expires_at': saved + int(data.get('expires_in') or 0), 'saved_at': now}


async def import_credential(store: Store, provider_id: str, raw: bytes, actor: str,
                            client: httpx.AsyncClient | None = None, *, person: dict | None = None) -> dict:
    owner = _require_person(person)
    _check_replace(store, provider_id, owner)
    data = parse_credential_file(raw, host_id(store))
    claims = await verify_id_token(data['id_token'], data['client_id'], client)
    _check_same_account(store, provider_id, claims)
    rec = _record(data, claims)
    rec['authorized_by'] = owner
    # Rotate at once: the refresh token in the uploaded file stops working, so a leftover copy
    # on the owner's computer is useless. Nothing is stored unless the rotation succeeds.
    rec = await TokenManager(store, client).refresh(provider_id, rec, persist_failure=False)
    rec['method'] = 'file'
    # Checked again with no await before the save: a concurrent import by someone else during the
    # verification or rotation above must not be replaced (the later import is refused instead).
    _check_replace(store, provider_id, owner)
    _check_same_account(store, provider_id, claims)
    save(store, provider_id, rec, actor)
    return summary(rec, owner)


def _check_same_account(store: Store, provider_id: str, claims: dict) -> None:
    old = load(store, provider_id)
    if old and old.get('subject') and old['subject'] != claims.get('sub'):
        raise ChatGPTAuthError(409, 'This provider is connected to a different ChatGPT account. Disconnect it first.')


def _check_replace(store: Store, provider_id: str, owner: dict) -> None:
    """Only the person who connected a plan may reconnect over it; anyone else disconnects it first."""
    current = authorized_by(load(store, provider_id))
    if current and current['id'] != owner['id']:
        raise ChatGPTAuthError(409, f"This provider is connected to the ChatGPT plan of {current.get('name') or 'another person'}. "
                                    'Disconnect it first, or add your own ChatGPT provider.', code='not_owner')


def load(store: Store, provider_id: str) -> dict | None:
    if not store.has_secret(secret_name(provider_id)):
        return None
    try:
        return json.loads(store.reveal_secret(secret_name(provider_id)) or 'null')
    except ValueError:
        return None


def save(store: Store, provider_id: str, rec: dict, actor: str | None) -> None:
    store.set_secret(secret_name(provider_id), json.dumps(rec), actor)


def summary(rec: dict | None, person: dict | None = None) -> dict:
    """What the browser may see: never tokens. The ChatGPT account e-mail is shown only to its owner; everyone
    else sees whose plan it is and that they cannot use it."""
    if not rec:
        return {'connected': False}
    owner = authorized_by(rec)
    yours = bool(owner and person and person.get('id') == owner['id'] and person.get('cred') == owner.get('cred'))
    return {'connected': True, 'email': rec.get('email') if yours else None, 'client_id': rec.get('client_id'),
            'expires_at': rec.get('expires_at'), 'needs_sign_in': bool(rec.get('needs_sign_in')) or owner is None,
            'scopes': rec.get('scopes'), 'authorized_by': {'name': owner.get('name')} if owner else None,
            'owner_missing': owner is None, 'yours': yours,
            # the same person may reconnect after their password changed (their credential version no longer
            # matches, so the plan is not usable until they do); the e-mail stays hidden until then
            'can_reconnect': bool(owner and person and person.get('id') == owner['id'])}


# -- tokens -----------------------------------------------------------------------------
class TokenManager:
    """Hands out a current access token; refreshes (serialized) and rotates the refresh token."""

    _locks: dict[str, asyncio.Lock] = {}

    def __init__(self, store: Store, client: httpx.AsyncClient | None = None):
        self.store, self.client = store, client

    async def access_token(self, provider_id: str, person: dict | None = None) -> str:
        """A current access token for a request made by ``person``, who must be the person who authorized the
        plan. Refreshes happen only here, inside such a request; nothing renews a plan in the background."""
        rec = load(self.store, provider_id)
        if not rec:
            raise ChatGPTAuthError(400, 'Not signed in with ChatGPT', needs_sign_in=True)
        check_person(rec, person)
        if rec.get('needs_sign_in'):
            raise ChatGPTAuthError(401, 'ChatGPT sign-in expired or was revoked; sign in again', needs_sign_in=True)
        if rec.get('expires_at', 0) - REFRESH_MARGIN > time.time():
            return rec['access_token']
        lock = self._locks.setdefault(provider_id, asyncio.Lock())
        async with lock:
            rec = load(self.store, provider_id)                 # another task may have refreshed
            if not rec:                                         # ... or it was disconnected meanwhile
                raise ChatGPTAuthError(400, 'Not signed in with ChatGPT', needs_sign_in=True)
            check_person(rec, person)                          # ... or reconnected by someone else
            if rec.get('expires_at', 0) - REFRESH_MARGIN > time.time():
                return rec['access_token']
            return (await self.refresh(provider_id, rec))['access_token']

    def _still_current(self, provider_id: str, refresh_token: str) -> bool:
        """The stored credential is still the one this refresh started from (not disconnected or replaced while
        OpenAI answered). Checked and written without an await in between, so nothing can interleave."""
        current = load(self.store, provider_id)
        return bool(current) and current.get('refresh_token') == refresh_token

    async def refresh(self, provider_id: str, rec: dict, persist_failure: bool = True) -> dict:
        started_from = rec.get('refresh_token')
        doc = await discovery(self.client)
        form = {'grant_type': 'refresh_token', 'client_id': rec['client_id'], 'refresh_token': rec['refresh_token'],
                'resource': RESOURCE}
        own = self.client is None
        client = self.client or httpx.AsyncClient(timeout=15, trust_env=False)
        try:
            r = await client.post(doc['token_endpoint'], data=form)
        except httpx.HTTPError as exc:
            raise ChatGPTAuthError(502, 'Could not reach OpenAI to refresh the sign-in') from exc
        finally:
            if own:
                await client.aclose()
        if r.status_code in (400, 401):
            err = ''
            try:
                err = r.json().get('error', '')
            except ValueError:
                pass
            if err in ('invalid_grant', 'invalid_client', 'unauthorized_client') or r.status_code == 401:
                if persist_failure and self._still_current(provider_id, started_from):
                    rec['needs_sign_in'] = True
                    save(self.store, provider_id, rec, 'system')
                raise ChatGPTAuthError(401, 'ChatGPT sign-in expired or was revoked; sign in again', needs_sign_in=True)
        if r.status_code >= 300:
            raise ChatGPTAuthError(502, f'OpenAI refused the refresh ({r.status_code})')
        tok = r.json()
        if not isinstance(tok.get('access_token'), str):
            raise ChatGPTAuthError(502, 'OpenAI returned no access token')
        rec.update(access_token=tok['access_token'], expires_at=time.time() + int(tok.get('expires_in') or 3600),
                   refresh_token=tok.get('refresh_token') or rec['refresh_token'], saved_at=time.time())
        if tok.get('scope'):
            rec['scopes'] = sorted(set(tok['scope'].split()))
        if tok.get('id_token'):
            rec['id_token'] = tok['id_token']
        rec.pop('needs_sign_in', None)
        if persist_failure:
            if not self._still_current(provider_id, started_from):
                # disconnected (or reconnected) while OpenAI answered: a disconnect is never undone
                raise ChatGPTAuthError(409, 'The ChatGPT plan was disconnected or reconnected meanwhile; sign in again',
                                       needs_sign_in=True)
            save(self.store, provider_id, rec, 'system')        # access, expiry, scopes and refresh token together
        return rec

    async def mark_rejected(self, provider_id: str) -> None:
        """The API rejected a supposedly valid access token: force a refresh next time."""
        rec = load(self.store, provider_id)
        if rec:
            rec['expires_at'] = 0
            save(self.store, provider_id, rec, 'system')


async def revoke(store: Store, provider_id: str, actor: str, client: httpx.AsyncClient | None = None) -> dict:
    """Revoke the refresh token at OpenAI (best effort) and delete the stored credential."""
    rec = load(store, provider_id)
    result = {'revoked': False}
    if rec:
        try:
            doc = await discovery(client)
            own = client is None
            c = client or httpx.AsyncClient(timeout=10, trust_env=False)
            try:
                r = await c.post(doc['revocation_endpoint'], data={'token': rec['refresh_token'],
                                                                   'token_type_hint': 'refresh_token',
                                                                   'client_id': rec['client_id']})
                result['revoked'] = r.status_code == 200
            finally:
                if own:
                    await c.aclose()
        except (ChatGPTAuthError, httpx.HTTPError, KeyError):
            pass
        # Keep the issued client ID for the next sign-in from this host (it is not a credential).
        store.put_settings({f'chatgpt_client_{provider_id}': rec['client_id']}, actor)
        store.delete_secret(secret_name(provider_id), actor)
    return result


def issued_client_id(store: Store, provider_id: str) -> str | None:
    rec = load(store, provider_id)
    if rec:
        return rec.get('client_id')
    v = store.get_settings().get(f'chatgpt_client_{provider_id}')
    return v if isinstance(v, str) and v.startswith('oaiapp_') else None


# -- helper script -------------------------------------------------------------------------
def helper_script(host: str, client_id: str | None, printport_url: str) -> str:
    """The workstation helper, with this installation's identity filled in. Standard library only."""
    if APP.helper_template is None:
        raise ChatGPTAuthError(404, 'This application ships no sign-in helper')
    src = APP.helper_template.read_text()
    return (src.replace('__HOST_ID__', host).replace('__CLIENT_ID__', client_id or DYNAMIC_CLIENT)
               .replace('__PRINTPORT_URL__', printport_url))


__all__ = ['ChatGPTAuthError', 'TokenManager', 'authorized_by', 'check_person', 'host_id', 'discovery', 'methods', 'import_credential', 'revoke',
           'summary', 'load', 'helper_script', 'configure', 'AppIdentity', 'CredentialStore', 'start_sign_in', 'complete_sign_in', 'parse_callback', 'issued_client_id', 'API_BASE', 'device_authorization_available']
