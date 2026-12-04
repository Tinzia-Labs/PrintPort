"""Anthropic Claude provider: the native Messages API through the official ``anthropic`` SDK.

* Authentication: an Anthropic API key from the Claude Console, stored encrypted like
  every other provider key (``ai.<id>.api_key``) and passed explicitly to the client, so
  no environment variable or local profile is ever picked up.
* Billing: every request is billed per token to the API key's Console organisation.
  A Claude Free/Pro/Max subscription can **not** be used here: Anthropic does not
  permit third-party applications to offer claude.ai login or route requests through
  subscription credentials (code.claude.com/docs/en/legal-and-compliance). See
  docs/AI-PROVIDERS.md.
* Models come from the Models API (``GET /v1/models``) with their capabilities
  (``image_input``, ``structured_outputs``, ``effort``), so the dropdowns, the vision
  check and the request options follow what the account can actually use.
* Structured output uses ``output_config.format`` (JSON schema). Printport's schemas
  are converted to the supported subset (``strict_schema``); models without
  structured outputs get the schema in the prompt and their JSON is parsed.

Model output is untrusted; callers validate it as for every other provider.
"""
from __future__ import annotations

import base64
import json
from typing import Any

import anthropic

API_BASE = 'https://api.anthropic.com'
PREFERRED_MODEL = 'claude-opus-5-5'          # the default when the account lists it
MAX_TOKENS = 16000                           # non-streaming default; identification answers are small
_DROP = {'minimum', 'maximum', 'exclusiveMinimum', 'exclusiveMaximum', 'multipleOf', 'minLength', 'maxLength',
         'pattern', 'minItems', 'maxItems', 'uniqueItems'}


class ProviderError(RuntimeError):
    """Mapped API failure; ``action`` tells the router what to do (see ai.AIError)."""

    def __init__(self, status: int, message: str, action: str, retry_after: float | None = None,
                 request_id: str | None = None, code: str | None = None):
        super().__init__(message)
        self.status, self.action, self.retry_after, self.request_id, self.code = (
            status, action, retry_after, request_id, code)


def _client(key: str, timeout: float) -> anthropic.AsyncAnthropic:
    return anthropic.AsyncAnthropic(api_key=key, base_url=API_BASE, max_retries=0, timeout=timeout,
                                    http_client=anthropic.DefaultAsyncHttpxClient(trust_env=False))


def _supported(caps: Any, name: str) -> bool | None:
    node = caps.get(name) if isinstance(caps, dict) else getattr(caps, name, None)
    if node is None:
        return None
    sup = node.get('supported') if isinstance(node, dict) else getattr(node, 'supported', None)
    return bool(sup) if sup is not None else None


def _retry_after(exc: anthropic.APIStatusError) -> float | None:
    try:
        return float(exc.response.headers.get('retry-after'))
    except (TypeError, ValueError, AttributeError):
        return None


def _request_id(exc: anthropic.APIStatusError) -> str | None:
    try:
        return exc.response.headers.get('request-id')
    except AttributeError:
        return None


def _map(exc: Exception, key: str) -> ProviderError:
    """Typed SDK errors, most specific first. Messages never contain the key."""
    def clean(text: str) -> str:
        return str(text).replace(key, '[redacted]')[:200] if key else str(text)[:200]
    if isinstance(exc, anthropic.APITimeoutError):
        return ProviderError(504, 'Anthropic timed out', 'retry')
    if isinstance(exc, anthropic.APIConnectionError):
        return ProviderError(502, 'Anthropic is unreachable', 'retry')
    if not isinstance(exc, anthropic.APIStatusError):
        return ProviderError(502, 'Anthropic request failed: ' + type(exc).__name__, 'retry')
    rid = _request_id(exc)
    if isinstance(exc, anthropic.AuthenticationError):
        return ProviderError(401, 'Anthropic rejected the API key', 'auth', request_id=rid)
    if isinstance(exc, (anthropic.EnforcedSpendLimitReachedError, anthropic.PaymentRequiredError)):
        return ProviderError(429, 'The Anthropic account has reached its spend limit or needs credits (Claude Console '
                                  '→ Billing)', 'limit', request_id=rid, code='spend_limit')
    if isinstance(exc, anthropic.PermissionDeniedError):
        return ProviderError(403, 'This API key may not use that model or feature', 'blocked', request_id=rid)
    if isinstance(exc, anthropic.NotFoundError):
        return ProviderError(404, 'Anthropic does not know that model; reload the model list', 'capability',
                             request_id=rid)
    if isinstance(exc, anthropic.RateLimitError):
        return ProviderError(429, 'Anthropic rate limit reached', 'retry', retry_after=_retry_after(exc),
                             request_id=rid, code='rate_limit')
    if isinstance(exc, anthropic.OverloadedError) or exc.status_code == 529:
        return ProviderError(529, 'Anthropic is temporarily overloaded', 'retry', retry_after=_retry_after(exc) or 30,
                             request_id=rid, code='overloaded')
    if exc.status_code >= 500:
        return ProviderError(502, f'Anthropic server error {exc.status_code}', 'retry', request_id=rid)
    if isinstance(exc, anthropic.RequestTooLargeError):
        return ProviderError(413, 'The request is too large for Anthropic (fewer or smaller photos)', 'capability',
                             request_id=rid)
    return ProviderError(400, 'Anthropic refused the request: ' + clean(getattr(exc, 'message', exc)), 'capability',
                         request_id=rid)


async def list_models(key: str) -> list[dict]:
    """The models this API key can use, newest first, with the capabilities Printport needs."""
    out: list[dict] = []
    try:
        async with _client(key, 15) as client:
            async for m in client.models.list(limit=100):
                caps = m.capabilities or {}
                out.append({'id': m.id, 'name': (m.display_name or m.id)[:80], 'vision': _supported(caps, 'image_input'),
                            'structured': _supported(caps, 'structured_outputs'), 'effort': _supported(caps, 'effort'),
                            'context': m.max_input_tokens, 'max_output': m.max_tokens, 'specialty': None})
                if len(out) >= 200:
                    break
    except anthropic.AnthropicError as exc:
        raise _map(exc, key) from exc
    return out


def default_models(models: list[dict]) -> tuple[str | None, str | None]:
    """Claude Opus 5.5 when listed, else the newest listed model; the same rule restricted to vision models."""
    ids = [m['id'] for m in models]
    text = PREFERRED_MODEL if PREFERRED_MODEL in ids else (ids[0] if ids else None)
    vision_ids = [m['id'] for m in models if m.get('vision')]
    vision = PREFERRED_MODEL if PREFERRED_MODEL in vision_ids else (vision_ids[0] if vision_ids else None)
    return text, vision


def strict_schema(schema: Any, scalar_keys: list[str] | None = None) -> Any:
    """Convert a Printport JSON schema to the subset structured outputs accept.

    * ``"type": [X, "null"]`` becomes ``anyOf`` (nullable values stay possible),
    * every object gets ``additionalProperties: false``,
    * a map object (``additionalProperties`` is a schema, no properties: the ``confidence``
      map) becomes an object keyed by its parent's scalar fields, each nullable,
    * numeric, string and array constraints are dropped (validated by Printport afterwards)."""
    if not isinstance(schema, dict):
        return schema
    node = {k: v for k, v in schema.items() if k not in _DROP}
    kind = node.get('type')
    if isinstance(kind, list):
        rest = {k: v for k, v in node.items() if k != 'type'}
        return {'anyOf': [{'type': 'null'} if t == 'null' else strict_schema({**rest, 'type': t}, scalar_keys)
                          for t in kind]}
    if kind == 'object':
        props = node.get('properties') or {}
        scalars = [k for k, v in props.items() if not (isinstance(v, dict) and v.get('type') in ('object', 'array'))
                   and not (isinstance(v, dict) and v.get('type') == 'boolean')]
        conv = {k: strict_schema(v, scalars) for k, v in props.items()}
        extra = node.get('additionalProperties')
        if isinstance(extra, dict) and not props:
            value = strict_schema(extra)
            conv = {k: {'anyOf': [value, {'type': 'null'}]} for k in (scalar_keys or [])}
            node['required'] = list(conv)
        node['properties'] = conv
        node['additionalProperties'] = False
        if 'required' in node:
            node['required'] = [k for k in node['required'] if k in conv]
        return node
    if kind == 'array' and 'items' in node:
        node['items'] = strict_schema(node['items'], scalar_keys)
    return node


def _media_type(data: bytes) -> str:
    if data[:8] == b'\x89PNG\r\n\x1a\n':
        return 'image/png'
    if data[:4] == b'RIFF' and data[8:12] == b'WEBP':
        return 'image/webp'
    if data[:6] in (b'GIF87a', b'GIF89a'):
        return 'image/gif'
    return 'image/jpeg'


async def complete_json(key: str, model: str, system: str, user: str, schema: dict, images: list[bytes] | None,
                        timeout: float, structured: bool | None = True, effort: bool | None = True) -> tuple[str, dict]:
    """One Messages API call. Returns (answer text, usage). Several images go into one user turn,
    before the question (Anthropic's recommended order)."""
    content: list[dict] = [{'type': 'image', 'source': {'type': 'base64', 'media_type': _media_type(i),
                                                         'data': base64.standard_b64encode(i).decode()}}
                           for i in images or []]
    prompt = user if structured is not False else (
        user + '\n\nAnswer with only one JSON object matching this JSON schema:\n' + json.dumps(schema))
    content.append({'type': 'text', 'text': prompt})
    params: dict = {'model': model, 'max_tokens': MAX_TOKENS, 'system': system,
                    'messages': [{'role': 'user', 'content': content}]}
    output_config: dict = {}
    if structured is not False:
        output_config['format'] = {'type': 'json_schema', 'schema': strict_schema(schema)}
    if effort:
        output_config['effort'] = 'low'      # extraction, not open-ended reasoning: answers sooner, fewer tokens
    if output_config:
        params['output_config'] = output_config
    try:
        async with _client(key, timeout) as client:
            msg = await client.messages.create(**params)
    except anthropic.BadRequestError as exc:
        text = str(getattr(exc, 'message', exc))
        if output_config and ('output_config' in text or 'effort' in text or 'format' in text):
            # The model rejects an option the catalogue claimed: retry once with the plain prompt.
            return await complete_json(key, model, system, user, schema, images, timeout, structured=False, effort=False)
        raise _map(exc, key) from exc
    except anthropic.AnthropicError as exc:
        raise _map(exc, key) from exc
    rid = getattr(msg, '_request_id', None)
    if msg.stop_reason == 'refusal':
        raise ProviderError(422, 'Claude declined this request', 'capability', request_id=rid, code='refusal')
    if msg.stop_reason == 'max_tokens':
        raise ProviderError(502, 'Claude\'s answer was cut off', 'retry', request_id=rid)
    text = ''.join(b.text for b in msg.content if getattr(b, 'type', None) == 'text')
    u = msg.usage
    usage = {'input_tokens': u.input_tokens, 'output_tokens': u.output_tokens,
             'cache_read_input_tokens': getattr(u, 'cache_read_input_tokens', None), 'request_id': rid,
             'model': msg.model}
    return text, usage
