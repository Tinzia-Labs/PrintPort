"""Documented Sign in with ChatGPT inference errors (developers.openai.com/siwc, "Errors and recovery").

Each code maps to an HTTP status, an owner-facing message and an action:
  limit       plan usage limit reached: pause plan requests; no reset time may be inferred
  retry       temporarily unavailable: retry later with bounded backoff
  sign_in     the sign-in is no longer accepted: sign in again
  capability  part of the request is unsupported: change the request, never resend it as is
  blocked     not permitted for this account or route: do not retry
"""
from __future__ import annotations

import json

CODES: dict[str, tuple[int, str, str]] = {
    'subscription_sharing_usage_limit_exceeded': (429, 'Your ChatGPT plan usage limit for apps is reached', 'limit'),
    'subscription_sharing_usage_unavailable': (503, 'ChatGPT plan usage is temporarily unavailable', 'retry'),
    'subscription_sharing_user_unavailable': (503, 'ChatGPT is temporarily unavailable for this account', 'retry'),
    'subscription_sharing_invalid_user': (401, 'ChatGPT no longer accepts this sign-in; sign in again', 'sign_in'),
    'subscription_sharing_unsupported_capability': (400, 'ChatGPT plan usage does not support part of this request',
                                                    'capability'),
    'subscription_sharing_user_not_eligible': (403, 'This ChatGPT account is not eligible to use its plan in apps',
                                               'blocked'),
    'subscription_sharing_route_not_supported': (403, 'ChatGPT plan usage does not support this request route', 'blocked'),
    'chatpass_v2_scope_not_authorized': (403, 'The ChatGPT sign-in lacks the permission for plan usage; sign in again',
                                         'sign_in'),
    'chatpass_v2_invalid_authorization_context': (403, 'The ChatGPT sign-in is not valid for this app; sign in again',
                                                  'sign_in'),
}
# Admission failures before a stream opens may carry only {"detail": "..."}.
STATUS_ACTIONS = {401: 'sign_in', 403: 'blocked', 429: 'limit', 503: 'retry'}


def parse_body(raw: bytes | str) -> tuple[str | None, str | None, str]:
    """(code, param, message) from an error body: ``{"error": {...}}`` or ``{"detail": "..."}``."""
    try:
        data = json.loads(raw)
    except (ValueError, TypeError):
        return None, None, ''
    if not isinstance(data, dict):
        return None, None, ''
    err = data.get('error')
    if isinstance(err, dict):
        return err.get('code'), err.get('param'), str(err.get('message') or '')
    if isinstance(data.get('detail'), str):
        return None, None, data['detail']
    return None, None, str(err or '')


def describe(code: str | None, status: int, param: str | None = None) -> tuple[int, str, str]:
    """(status, message, action) for a documented code, else for the HTTP status."""
    if code in CODES:
        st, msg, action = CODES[code]
        if param and action == 'capability':
            msg += f' ({str(param)[:60]})'
        return st, msg, action
    return status, f'ChatGPT error {status}', STATUS_ACTIONS.get(status, 'retry' if status >= 500 else 'blocked')
