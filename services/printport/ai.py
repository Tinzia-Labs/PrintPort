"""AI provider configuration and a minimal, safe client.

Providers live in the Printport store (``integrations`` rows, kind ``ai_provider``).
API keys are stored only as encrypted secrets (``ai.<id>.api_key``) and are never
returned, logged or echoed in errors.

Supported kinds
  * ``ollama``             a local or LAN Ollama server (LAN allowed).
  * ``openai``             OpenAI API (fixed base URL, API key required).
  * ``openai_compatible``  Any endpoint implementing /v1/chat/completions.
  * ``anthropic``          Anthropic API (Claude), native Messages API (``ai_anthropic``),
                           billed per request to the API key's Console account.
  * ``chatgpt``            ChatGPT plan usage through OpenAI's official Sign in with
                           ChatGPT flow for open-source, self-hosted tools. The sign-in
                           itself lives in ``chatgpt_auth``; this module only asks it for
                           a current access token and calls the Responses API.

Model output is untrusted: callers validate it against their own schema and
present it for review; nothing is saved automatically.
"""
from __future__ import annotations

import base64
import ipaddress
import json
import re
import socket
import time
from typing import Any
from urllib.parse import urlsplit

import httpx

from services.printport_chatgpt import errors as chatgpt_errors
from services.printport_chatgpt.models import default_models as default_chatgpt_models
from services.printport_chatgpt.models import parse_models as chatgpt_models
from services.printport import ai_anthropic
from services.printport.store import Store

KINDS = {
    'ollama': {'label': 'Ollama', 'needs_key': False, 'default_base': '', 'billing': 'local'},
    'openai': {'label': 'OpenAI API', 'needs_key': True, 'default_base': 'https://api.openai.com/v1', 'billing': 'api'},
    'anthropic': {'label': 'Anthropic API (Claude)', 'needs_key': True, 'default_base': 'https://api.anthropic.com',
                  'billing': 'api'},
    'openai_compatible': {'label': 'OpenAI-compatible endpoint', 'needs_key': False, 'default_base': '',
                          'billing': 'unknown'},
    'chatgpt': {'label': 'ChatGPT plan (Continue with ChatGPT)', 'needs_key': False, 'default_base': 'https://api.openai.com/v1',
                'sign_in': True, 'billing': 'subscription'},
}
# Kinds whose models come from a catalogue with names and capabilities (real dropdowns, defaults).
CATALOGUE_KINDS = ('chatgpt', 'anthropic')
UNAVAILABLE: list[dict] = []
PURPOSES = ('photo', 'label', 'url', 'profile', 'specs')
MAX_RESPONSE = 4 * 1024 * 1024
MODEL_RE = re.compile(r'^[A-Za-z0-9._:/@+-]{1,128}$')


class AIError(RuntimeError):
    """A provider failure. ``action`` tells the router what it means:
    limit (usage or spend limit: pause), retry (temporary: short pause), sign_in / auth (credentials),
    capability (this request or model is unsupported), blocked (not permitted), None (other)."""

    def __init__(self, status: int, message: str, action: str | None = None, code: str | None = None,
                 retry_after: float | None = None, request_id: str | None = None):
        super().__init__(message)
        self.status, self.action, self.code, self.retry_after, self.request_id = (
            status, action, code, retry_after, request_id)


def _float(v) -> float | None:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def billing(kind: str | None) -> str:
    """local | subscription | api | unknown. ``api`` and ``unknown`` are separately billed."""
    return KINDS.get(kind or '', {}).get('billing', 'unknown')


def separately_billed(kind: str | None) -> bool:
    return billing(kind) in ('api', 'unknown')


# -- endpoint safety ------------------------------------------------------------------
BLOCKED_NETS = [ipaddress.ip_network(n) for n in (
    '127.0.0.0/8', '::1/128', '0.0.0.0/8', '169.254.0.0/16', 'fe80::/10', '224.0.0.0/4', 'ff00::/8',
    '100.64.0.0/10', '::ffff:127.0.0.0/104', '172.16.48.0/24')]  # last: the Printport app network itself


def check_base_url(url: str, allow_private: bool) -> str:
    parts = urlsplit(url or '')
    if parts.scheme not in ('http', 'https') or not parts.hostname or parts.username or parts.password \
            or parts.query or parts.fragment or len(url) > 300:
        raise AIError(400, 'Enter a plain http(s) base URL without credentials or query')
    try:
        parts.port                                     # 0–65535, else ValueError
    except ValueError:
        raise AIError(400, 'Enter a valid port in the base URL') from None
    if not allow_private and parts.scheme != 'https':
        raise AIError(400, 'Public endpoints must use https')
    return url.rstrip('/')


def check_resolved(host: str, allow_private: bool) -> None:
    try:
        infos = socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)
    except socket.gaierror as exc:
        raise AIError(502, 'Endpoint host does not resolve') from exc
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if any(ip in net for net in BLOCKED_NETS):
            raise AIError(400, 'Endpoint address is not allowed')
        if not allow_private and (ip.is_private or ip.is_reserved):
            raise AIError(400, 'Endpoint address is not allowed')


def scrub(text: str, secret: str | None) -> str:
    text = str(text)[:300]
    if secret:
        text = text.replace(secret, '[redacted]')
    return re.sub(r'(sk-|Bearer\s+)[A-Za-z0-9_\-]{8,}', r'\1[redacted]', text)


# -- provider records -----------------------------------------------------------------
def secret_name(provider_id: str) -> str:
    return f'ai.{provider_id}.api_key'


def origin(cfg: dict) -> tuple:
    """Where a provider's credentials go: its kind and the scheme, host and port of its address."""
    parts = urlsplit(cfg.get('base_url') or '')
    return cfg.get('kind'), parts.scheme, (parts.hostname or '').lower(), parts.port


def public(store: Store, row: dict) -> dict:
    cfg = row['config']
    return {'id': row['id'], 'name': row['name'], 'kind': cfg.get('kind'), 'base_url': cfg.get('base_url'),
            'model': cfg.get('model'), 'vision_model': cfg.get('vision_model'), 'purposes': cfg.get('purposes', []),
            'timeout': cfg.get('timeout', 90), 'priority': cfg.get('priority', 100), 'enabled': bool(row['enabled']),
            'has_key': store.has_secret(secret_name(row['id'])), 'last_test': cfg.get('last_test'),
            'billing': billing(cfg.get('kind')),
            **({'sign_in': _chatgpt_summary(store, row['id'])} if cfg.get('kind') == 'chatgpt' else {})}


def chatgpt_refusal(store: Store, provider_id: str, person: dict | None) -> str | None:
    """Why ``person`` cannot use this ChatGPT plan provider now, or None when they can (it is theirs)."""
    from services.printport import chatgpt_auth
    try:
        chatgpt_auth.check_person(chatgpt_auth.load(store, provider_id), person)
    except chatgpt_auth.ChatGPTAuthError as exc:
        return str(exc)
    return None


def rebind_person(store: Store, person_id: str, old_cred: str | None, new_cred: str, actor: str) -> int:
    """After a person changed their OWN password (proving the old one), keep their ChatGPT connections bound to
    them. A reset by anyone else never comes through here, so it leaves those connections unusable."""
    from services.printport import chatgpt_auth
    n = 0
    for row in store.query("SELECT id, config FROM integrations WHERE kind='ai_provider'"):
        rec = chatgpt_auth.load(store, row['id'])
        owner = chatgpt_auth.authorized_by(rec)
        if owner and owner['id'] == person_id and old_cred and owner.get('cred') == old_cred:
            rec['authorized_by'] = {**owner, 'cred': new_cred}
            chatgpt_auth.save(store, row['id'], rec, actor)
            n += 1
    return n


def _chatgpt_summary(store: Store, provider_id: str) -> dict:
    from services.printport import chatgpt_auth
    try:
        from services.printport import ai_identity
        return chatgpt_auth.summary(chatgpt_auth.load(store, provider_id), ai_identity.peek())
    except Exception:
        return {'connected': False}


def validate_provider(body: Any, partial: bool) -> tuple[dict, str | None, bool]:
    """Return (config, api_key or None, clear_key)."""
    if not isinstance(body, dict):
        raise AIError(400, 'Expected an object')
    allowed = {'name', 'kind', 'base_url', 'model', 'vision_model', 'purposes', 'timeout', 'priority', 'enabled',
               'api_key', 'clear_key'}
    if set(body) - allowed:
        raise AIError(400, 'Unsupported provider fields')
    cfg: dict = {}
    if 'kind' in body or not partial:
        if body.get('kind') not in KINDS:
            raise AIError(400, 'Choose a supported provider type')
        cfg['kind'] = body['kind']
    if 'name' in body or not partial:
        name = body.get('name')
        if not isinstance(name, str) or not name.strip() or len(name) > 60:
            raise AIError(400, 'Name is required (max 60 characters)')
        cfg['name'] = name.strip()
    for key in ('model', 'vision_model'):
        if key in body and body[key] not in (None, ''):
            if not isinstance(body[key], str) or not MODEL_RE.match(body[key]):
                raise AIError(400, f'Invalid {key.replace("_", " ")}')
            cfg[key] = body[key]
        elif key in body:
            cfg[key] = None
    if 'base_url' in body:
        cfg['base_url'] = body['base_url']
    if 'purposes' in body:
        if (not isinstance(body['purposes'], list) or not all(isinstance(x, str) for x in body['purposes'])
                or set(body['purposes']) - set(PURPOSES)):
            raise AIError(400, 'Invalid purposes')
        cfg['purposes'] = sorted(set(body['purposes']))
    if 'timeout' in body:
        if isinstance(body['timeout'], bool) or not isinstance(body['timeout'], int) or not 5 <= body['timeout'] <= 300:
            raise AIError(400, 'Timeout must be 5–300 seconds')
        cfg['timeout'] = body['timeout']
    if 'priority' in body:
        if isinstance(body['priority'], bool) or not isinstance(body['priority'], int) or not 0 <= body['priority'] <= 1000:
            raise AIError(400, 'Invalid priority')
        cfg['priority'] = body['priority']
    if 'enabled' in body:
        cfg['enabled'] = bool(body['enabled'])
    key = body.get('api_key')
    if key not in (None, ''):
        if not isinstance(key, str) or len(key) > 400 or any(c.isspace() for c in key):
            raise AIError(400, 'Invalid API key')
    return cfg, (key or None), bool(body.get('clear_key'))


def finalize_base(kind: str, base_url: str | None) -> str:
    if kind in ('openai', 'chatgpt', 'anthropic'):
        return KINDS[kind]['default_base']
    base = base_url or KINDS[kind]['default_base']
    if not base:
        raise AIError(400, 'Base URL is required for this provider type')
    return check_base_url(base, allow_private=True)


# -- client ---------------------------------------------------------------------------
class AIClient:
    def __init__(self, store: Store):
        self.store = store

    def providers(self, purpose: str | None = None) -> list[dict]:
        rows = [r for r in self.store.query("SELECT * FROM integrations WHERE kind='ai_provider'")]
        out = []
        for row in rows:
            p = public(self.store, row)
            if purpose and (not p['enabled'] or purpose not in p['purposes']):
                continue
            out.append(p)
        return sorted(out, key=lambda p: (p['priority'], p['name']))

    def _key(self, provider: dict) -> str | None:
        if not provider.get('has_key'):
            return None
        key = self.store.reveal_secret(secret_name(provider['id']))
        if key:
            self._bound(provider)
        return key

    def _bound(self, provider: dict) -> None:
        """Refuse a credential for a provider snapshot whose stored kind or address has since changed.

        Called after the credential is read. A provider edit that moves the address removes the old key before it
        saves the new address and stores the new key only after that, so a key read here that belongs to the new
        address is always seen with the new address below; a request still holding the previous provider then
        stops instead of sending that key to the previous destination."""
        row = self.store.get('integrations', provider['id'])
        if not row or origin(row.get('config') or {}) != origin(provider):
            raise AIError(409, 'The provider settings changed during this request; try again', action='retry')

    async def _chatgpt_token(self, provider: dict) -> str:
        """The only place a ChatGPT plan token is released: for the person who authorized it, in this request."""
        from services.printport import ai_identity, chatgpt_auth
        try:
            return await chatgpt_auth.TokenManager(self.store).access_token(provider['id'], await ai_identity.current())
        except chatgpt_auth.ChatGPTAuthError as exc:
            # Personal-boundary refusals are about who is asking, not the provider: they never pause it.
            action = {'not_owner': 'personal_sign_in', 'person_required': 'personal_sign_in',
                      'no_owner': 'reconnect'}.get(exc.code, 'sign_in' if exc.needs_sign_in else 'retry')
            raise AIError(exc.status if exc.status < 500 else 502, str(exc), action=action, code=exc.code) from exc

    async def _request(self, provider: dict, method: str, path: str, body: dict | None, timeout: float) -> dict:
        base = provider['base_url']
        host = urlsplit(base).hostname
        check_resolved(host, allow_private=provider['kind'] not in ('openai', 'chatgpt'))
        if provider['kind'] == 'chatgpt':
            key = await self._chatgpt_token(provider)
            if key:
                self._bound(provider)
        else:
            key = self._key(provider)
        if KINDS[provider['kind']]['needs_key'] and not key:
            raise AIError(400, 'This provider needs an API key')
        if key and urlsplit(base).scheme != 'https':
            raise AIError(400, 'A provider with an API key must use https')    # never a key in clear text
        headers = {'Content-Type': 'application/json'}
        if key:
            headers['Authorization'] = f'Bearer {key}'
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(timeout, connect=5), trust_env=False,
                                         follow_redirects=False) as client:
                async with client.stream(method, base + path, json=body, headers=headers) as resp:
                    raw = bytearray()
                    async for chunk in resp.aiter_bytes():
                        raw.extend(chunk)
                        if len(raw) > MAX_RESPONSE:
                            raise AIError(502, 'Provider response too large')
                    status = resp.status_code
        except httpx.TimeoutException as exc:
            raise AIError(504, 'Provider timed out') from exc
        except httpx.HTTPError as exc:
            raise AIError(502, 'Provider unreachable: ' + scrub(type(exc).__name__, key)) from exc
        if status in (401, 403):
            raise AIError(502, 'Provider rejected the credentials', action='auth')
        if status == 429:
            raise AIError(429, 'Provider rate limit or usage limit reached', action='retry')
        if status in (502, 503, 529):
            raise AIError(502, f'Provider temporarily unavailable ({status})', action='retry')
        if status == 404:
            raise AIError(502, 'Provider endpoint or model not found')
        if status >= 300:
            msg = ''
            try:
                err = json.loads(raw)
                msg = (err.get('error') or {}).get('message') if isinstance(err.get('error'), dict) else err.get('error')
            except ValueError:
                pass
            raise AIError(502, 'Provider error ' + str(status) + (': ' + scrub(msg, key) if msg else ''))
        try:
            return json.loads(raw)
        except ValueError as exc:
            raise AIError(502, 'Provider returned invalid JSON') from exc

    async def models(self, provider: dict) -> list[dict]:
        if provider['kind'] == 'ollama':
            data = await self._request(provider, 'GET', '/api/tags', None, 10)
            listed = data.get('models') if isinstance(data, dict) else None
            if not isinstance(listed, list):
                raise AIError(502, 'The provider returned no model list')
            return [{'id': m.get('name'), 'size': (m['details'] if isinstance(m.get('details'), dict) else {}).get('parameter_size')}
                    for m in listed if isinstance(m, dict) and isinstance(m.get('name'), str)]
        if provider['kind'] == 'anthropic':
            return await self._anthropic(provider, lambda key: ai_anthropic.list_models(key))
        data = await self._request(provider, 'GET', '/models', None, 15)
        if provider['kind'] == 'chatgpt':
            return chatgpt_models(data)
        listed = data.get('data') if isinstance(data, dict) else None
        if not isinstance(listed, list):
            raise AIError(502, 'The provider returned no model list')
        rows = [m for m in listed if isinstance(m, dict) and isinstance(m.get('id'), str)]
        return [{'id': m.get('id')} for m in rows][:500]

    async def _anthropic(self, provider: dict, call):
        key = self._key(provider)
        if not key:
            raise AIError(400, 'Enter the Anthropic API key first', action='auth')
        check_resolved(urlsplit(ai_anthropic.API_BASE).hostname, allow_private=False)
        try:
            return await call(key)
        except ai_anthropic.ProviderError as exc:
            raise AIError(exc.status, str(exc), action=exc.action, code=exc.code, retry_after=exc.retry_after,
                          request_id=exc.request_id) from exc

    @staticmethod
    def default_models(kind: str, models: list[dict]) -> tuple[str | None, str | None]:
        if kind == 'anthropic':
            return ai_anthropic.default_models(models)
        return default_chatgpt_models(models)

    async def ensure_default_models(self, provider: dict, actor: str) -> dict:
        """Fill an unset text or vision model of a catalogue provider (ChatGPT plan, Anthropic API) with
        the account's defaults. Choices the owner made are never replaced. Returns the provider."""
        if provider.get('kind') not in CATALOGUE_KINDS or (provider.get('model') and provider.get('vision_model')):
            return provider
        text, vision = self.default_models(provider['kind'], await self.models(provider))
        # Decided against the row as it is now: the owner may have chosen a model, or changed the provider,
        # while the catalogue was loading. Only fields still unset on an unchanged provider are filled.
        row = self.store.get('integrations', provider['id'])
        cfg = (row or {}).get('config') or {}
        if not row or cfg.get('kind') != provider['kind'] or cfg.get('base_url') != provider.get('base_url'):
            return provider
        changes = {}
        if not cfg.get('model') and text:
            changes['model'] = text
        if not cfg.get('vision_model') and vision:
            changes['vision_model'] = vision
        if changes:
            self.store.update('integrations', provider['id'], {'config': {**cfg, **changes}}, actor,
                              'ai.provider.default_models')
        return {**provider, 'model': cfg.get('model') or changes.get('model'),
                'vision_model': cfg.get('vision_model') or changes.get('vision_model')}

    ensure_chatgpt_defaults = ensure_default_models      # earlier name

    async def capabilities(self, provider: dict, model: str) -> list[str] | None:
        if provider['kind'] in CATALOGUE_KINDS:
            listed = {m['id']: m for m in await self.models(provider)}
            vision = (listed.get(model) or {}).get('vision')
            return None if vision is None else (['completion', 'vision'] if vision else ['completion'])
        if provider['kind'] != 'ollama':
            return None
        data = await self._request(provider, 'POST', '/api/show', {'model': model}, 15)
        caps = data.get('capabilities')
        return [c for c in caps if isinstance(c, str)] if isinstance(caps, list) else None

    async def diagnose(self, provider: dict) -> dict:
        started = time.monotonic()
        result = {'ok': False, 'checks': []}

        def add(name, ok, detail=''):
            result['checks'].append({'name': name, 'ok': ok, 'detail': detail})
        try:
            models = await self.models(provider)
            add('Connect and list models', True, f'{len(models)} models available')
        except AIError as exc:
            add('Connect and list models', False, str(exc))
            result['elapsed_ms'] = int((time.monotonic() - started) * 1000)
            return result
        ids = {m['id'] for m in models}
        for key, label in (('model', 'Text model'), ('vision_model', 'Vision model')):
            name = provider.get(key)
            if not name:
                add(label, key == 'vision_model', 'Not set' + (' (photo import disabled)' if key == 'vision_model' else ''))
                continue
            present = name in ids or (provider['kind'] == 'ollama' and f'{name}:latest' in ids)
            detail = 'Available' if present else 'Not found on this provider'
            if present and key == 'vision_model':
                try:
                    caps = await self.capabilities(provider, name)
                    if caps is not None and 'vision' not in caps:
                        present, detail = False, 'Model does not report vision support'
                except AIError:
                    pass
            add(label, present, f'{name}: {detail}')
            if present and key == 'vision_model' and provider['kind'] != 'ollama':
                ok, detail = await self.probe_vision(provider)
                add('Vision (test image)', ok, detail)
        result['ok'] = all(c['ok'] for c in result['checks'])
        result['elapsed_ms'] = int((time.monotonic() - started) * 1000)
        return result

    async def probe_vision(self, provider: dict) -> tuple[bool, str]:
        """OpenAI-style APIs do not list model capabilities: send one tiny red image and ask its colour."""
        import io
        from PIL import Image
        buf = io.BytesIO()
        Image.new('RGB', (32, 32), (220, 20, 20)).save(buf, 'JPEG')
        try:
            out, meta = await self.complete_json(provider, 'Answer with JSON only.', 'What is the main colour of this image? '
                                                 'Reply as {"color": "<one english word>"}.',
                                                 {'type': 'object', 'properties': {'color': {'type': 'string'}}, 'required': ['color']},
                                                 images=[buf.getvalue()])
        except AIError as exc:
            msg = str(exc).lower()
            if any(w in msg for w in ('image', 'vision', 'multimodal', 'content type', 'image_url')):
                return False, 'The model does not accept images'
            return False, str(exc)
        colour = str(out.get('color', '')).lower()
        if 'red' in colour:
            return True, f'Read the test image correctly ({meta["elapsed_ms"]} ms)'
        return False, f'Answered "{colour[:20]}" for a red test image; it may not see images'

    async def complete_json(self, provider: dict, system: str, user: str, schema: dict,
                            images: list[bytes] | None = None) -> tuple[dict, dict]:
        """Ask for JSON matching `schema`. Returns (parsed, meta). Output is untrusted."""
        model = provider.get('vision_model') if images else provider.get('model')
        model = model or provider.get('model')
        if not model and provider['kind'] in CATALOGUE_KINDS:
            text, vision = self.default_models(provider['kind'], await self.models(provider))
            model = (vision if images else text) or text
        if not model:
            raise AIError(400, 'No model configured for this provider')
        timeout = provider.get('timeout', 90)
        started = time.monotonic()
        if provider['kind'] == 'ollama':
            message = {'role': 'user', 'content': user}
            if images:
                message['images'] = [base64.b64encode(i).decode() for i in images]
            data = await self._request(provider, 'POST', '/api/chat', {
                'model': model, 'stream': False, 'format': schema, 'think': False,
                'options': {'temperature': 0, 'num_ctx': 8192},
                'messages': [{'role': 'system', 'content': system}, message]}, timeout)
            text = (data.get('message') or {}).get('content') or ''
            usage = {'input_tokens': data.get('prompt_eval_count'), 'output_tokens': data.get('eval_count')}
        elif provider['kind'] == 'chatgpt':
            text, usage = await self._responses(provider, model, system, user, schema, images, timeout)
        elif provider['kind'] == 'anthropic':
            listed = {}
            try:
                listed = {m['id']: m for m in await self.models(provider)}
            except AIError:
                pass
            info = listed.get(model) or {}
            text, usage = await self._anthropic(provider, lambda key: ai_anthropic.complete_json(
                key, model, system, user, schema, images, timeout,
                structured=info.get('structured', True), effort=info.get('effort', True)))
        else:
            content: Any = user
            if images:
                content = [{'type': 'text', 'text': user}] + [
                    {'type': 'image_url', 'image_url': {'url': 'data:image/jpeg;base64,' + base64.b64encode(i).decode()}}
                    for i in images]
            body = {'model': model, 'temperature': 0,
                    'messages': [{'role': 'system', 'content': system}, {'role': 'user', 'content': content}]}
            if provider['kind'] == 'openai':
                body['response_format'] = {'type': 'json_schema', 'json_schema': {'name': 'result', 'schema': schema}}
            else:
                body['response_format'] = {'type': 'json_object'}
            data = await self._request(provider, 'POST', '/chat/completions', body, timeout)
            choices = data.get('choices') or [{}]
            text = ((choices[0] or {}).get('message') or {}).get('content') or ''
            u = data.get('usage') if isinstance(data.get('usage'), dict) else {}
            usage = {'input_tokens': u.get('prompt_tokens'), 'output_tokens': u.get('completion_tokens')}
        text = re.sub(r'^```(?:json)?\s*|\s*```$', '', text.strip())
        if provider['kind'] in CATALOGUE_KINDS and not text.startswith('{'):
            m = re.search(r'\{.*\}', text, re.S)
            text = m.group() if m else text
        try:
            parsed = json.loads(text)
        except ValueError as exc:
            raise AIError(502, 'Model did not return valid JSON') from exc
        if not isinstance(parsed, dict):
            raise AIError(502, 'Model returned an unexpected shape')
        usage = {k: v for k, v in (usage or {}).items() if isinstance(v, (int, str)) and not isinstance(v, bool)}
        meta = {'provider_id': provider['id'], 'provider': provider['name'], 'kind': provider['kind'], 'model': model,
                'billing': billing(provider['kind']), 'elapsed_ms': int((time.monotonic() - started) * 1000),
                'input_tokens': usage.get('input_tokens'), 'output_tokens': usage.get('output_tokens'),
                'request_id': usage.get('request_id')}
        return parsed, meta

    async def _responses(self, provider: dict, model: str, system: str, user: str, schema: dict,
                         images: list[bytes] | None, timeout: float) -> tuple[str, dict]:
        """ChatGPT plan route: POST /v1/responses with store=false and stream=true (both required).

        System context goes in `instructions` (system-role input items are rejected). Structured
        output is requested with text.format json_schema (non-strict, so our nullable schema is
        accepted); if the route rejects that field the call is retried once without it and the
        JSON is parsed from the text. The answer counts only after `response.completed`."""
        content: list = [{'type': 'input_text', 'text': user}]
        for i in images or []:
            content.append({'type': 'input_image', 'image_url': 'data:image/jpeg;base64,' + base64.b64encode(i).decode()})
        body = {'model': model, 'store': False, 'stream': True, 'instructions': system,
                'input': [{'type': 'message', 'role': 'user', 'content': content}],
                'text': {'format': {'type': 'json_schema', 'name': 'result', 'schema': schema, 'strict': False}}}
        try:
            return await self._responses_stream(provider, body, timeout)
        except AIError as exc:
            if 'text.format' in str(exc) or 'json_schema' in str(exc) or 'Unsupported parameter' in str(exc):
                body.pop('text')
                return await self._responses_stream(provider, body, timeout)
            raise

    async def _responses_stream(self, provider: dict, body: dict, timeout: float,
                                retried: bool = False) -> tuple[str, dict]:
        from services.printport import chatgpt_auth
        token = await self._chatgpt_token(provider)
        check_resolved(urlsplit(provider['base_url']).hostname, allow_private=False)
        headers = {'Content-Type': 'application/json', 'Accept': 'text/event-stream', 'Authorization': f'Bearer {token}'}
        parts: list[str] = []
        final, failure, request_id = None, None, None
        size = 0
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(timeout, connect=5), trust_env=False,
                                         follow_redirects=False) as client:
                async with client.stream('POST', provider['base_url'] + '/responses', json=body, headers=headers) as resp:
                    if resp.status_code == 401 and not retried:
                        await chatgpt_auth.TokenManager(self.store).mark_rejected(provider['id'])
                        return await self._responses_stream(provider, body, timeout, retried=True)
                    request_id = resp.headers.get('x-oai-request-id') or resp.headers.get('x-request-id')
                    if resp.status_code >= 300:
                        raw = (await resp.aread())[:4000]
                        code, param, msg = chatgpt_errors.parse_body(raw)
                        status, text, action = chatgpt_errors.describe(code, resp.status_code, param)
                        detail = scrub(msg, token)[:300] if msg else ''
                        raise AIError(status if status in (400, 401, 403, 429, 503) else 502,
                                      text + (': ' + detail if detail and code not in chatgpt_errors.CODES else '')
                                      + (f' [{param}]' if param and code in chatgpt_errors.CODES and 'text' in str(param)
                                         else ''),
                                      action=action, code=code, request_id=request_id,
                                      retry_after=_float(resp.headers.get('retry-after')))
                    async for line in resp.aiter_lines():
                        size += len(line)
                        if size > MAX_RESPONSE:
                            raise AIError(502, 'Provider response too large')
                        if not line.startswith('data:'):
                            continue
                        data = line[5:].strip()
                        if not data or data == '[DONE]':
                            continue
                        try:
                            ev = json.loads(data)
                        except ValueError:
                            continue
                        kind = ev.get('type')
                        if kind == 'response.output_text.delta':
                            parts.append(ev.get('delta') or '')
                        elif kind == 'response.completed':
                            final = ev.get('response') or {}
                        elif kind in ('response.failed', 'response.incomplete', 'error'):
                            failure = ev
        except httpx.TimeoutException as exc:
            raise AIError(504, 'Provider timed out', action='retry') from exc
        except httpx.HTTPError as exc:
            raise AIError(502, 'Provider unreachable: ' + type(exc).__name__, action='retry') from exc
        if failure is not None:
            err = (failure.get('response') or {}).get('error') or failure.get('error') or {}
            code = err.get('code') if isinstance(err, dict) else None
            param = err.get('param') if isinstance(err, dict) else None
            if code in chatgpt_errors.CODES:
                status, text, action = chatgpt_errors.describe(code, 502, param)
                raise AIError(status, text, action=action, code=code, request_id=request_id)
            if failure.get('type') == 'response.incomplete':
                raise AIError(502, 'ChatGPT stopped before the answer was complete', action='retry',
                              request_id=request_id)
            raise AIError(502, 'ChatGPT did not complete the answer' + (f' ({code})' if code else ''), action='retry',
                          code=code, request_id=request_id)
        if final is None:
            raise AIError(502, 'ChatGPT stream ended before the answer completed', action='retry', request_id=request_id)
        text = ''.join(parts)
        if not text:
            for item in final.get('output') or []:
                for c in item.get('content') or [] if isinstance(item, dict) else []:
                    if isinstance(c, dict) and c.get('type') == 'output_text':
                        text += c.get('text') or ''
        u = final.get('usage') if isinstance(final.get('usage'), dict) else {}
        return text, {'input_tokens': u.get('input_tokens'), 'output_tokens': u.get('output_tokens'),
                      'request_id': request_id}
