"""Who is asking, for personal AI authorizations (the ChatGPT plan).

Application access and AI provider authorization are separate:

* Application access follows ``PRINTPORT_AUTH``. In no-login mode the web app stays open on the approved
  networks and nobody has to sign in for ordinary work.
* A ChatGPT plan belongs to one person. Printport only uses it for requests made by that person in a
  securely authenticated context: a signed-in local account (its stable account id), an Authentik user (its
  subject), or, in no-login mode, a person who signed in with their local account for their own AI use
  ("personal sign-in") or unlocked administration.

Anonymous visitors, the shared no-login principal, API tokens and background work have no identity here,
so they can never consume someone's plan.

The middleware installs a resolver per request; :func:`current` evaluates it at most once.
"""
from __future__ import annotations

from contextvars import ContextVar
from typing import Awaitable, Callable

Resolver = Callable[[], Awaitable[dict | None]]
_resolver: ContextVar[Resolver | None] = ContextVar('printport_ai_identity_resolver', default=None)
_resolved: ContextVar[tuple | None] = ContextVar('printport_ai_identity_resolved', default=None)


def identity_for(principal: dict | None) -> dict | None:
    """The stable personal identity of an authenticated principal, or None (shared, anonymous or token)."""
    if not principal:
        return None
    if principal.get('auth') == 'local' and principal.get('uid'):
        return {'id': 'user:' + str(principal['uid']), 'name': principal.get('name') or 'account',
                'cred': principal.get('cred')}
    if principal.get('auth') in (None, 'authentik') and principal.get('sub') and principal.get('sub') != 'nologin' \
            and not str(principal.get('sub')).startswith(('token:', 'local:')):
        return {'id': 'authentik:' + str(principal['sub']), 'name': principal.get('name') or principal['sub']}
    return None


def set_resolver(fn: Resolver | None) -> None:
    _resolver.set(fn)
    _resolved.set(None)


def set_identity(ident: dict | None) -> None:
    async def fixed():
        return ident
    set_resolver(fixed)


async def current() -> dict | None:
    done = _resolved.get()
    if done is not None:
        return done[0]
    fn = _resolver.get()
    ident = await fn() if fn else None
    _resolved.set((ident,))
    return ident


def peek() -> dict | None:
    """The identity if this request already resolved it (the middleware does), else None (the safe default:
    nothing personal is shown and no plan is used)."""
    done = _resolved.get()
    return done[0] if done is not None else None

