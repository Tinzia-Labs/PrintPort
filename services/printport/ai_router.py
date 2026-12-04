"""Which AI provider answers which task, what happens when it cannot, and what it cost in time.

Provider implementations (``ai.py`` for Ollama / OpenAI-style / ChatGPT plan, ``ai_anthropic.py``
for Claude) only know how to call one provider. This module is the shared layer above them:

* **Routing** (setting ``ai_routing``): a default provider, an optional provider and model per
  task, and an ordered fallback list. Without a routing setting the earlier behaviour applies
  (enabled providers for the purpose, by priority).
* **Billing guard**: a fallback never moves to a separately billed provider (``api`` or
  ``unknown`` billing, see ``ai.billing``) unless the owner explicitly authorised that provider
  for automatic use (``billed_fallback``, recorded with who and when). A billed provider the owner
  picked as the default or for a task is used as chosen; only *automatic switching* is guarded.
* **Pauses** (setting ``ai_provider_state``): a usage or spend limit pauses the provider for
  ``LIMIT_PAUSE`` (OpenAI documents no reset time for ChatGPT plan limits, so none is guessed);
  temporary unavailability pauses it for the server's ``retry-after`` or ``RETRY_PAUSE``; a
  rejected sign-in or key pauses it until fixed or resumed. Paused providers are skipped (the next
  one in the chain answers) and a success clears the pause. The owner can resume at any time.
* **History** (``ai_requests``): one row per attempt, cache hit or comparison, with timing,
  outcome, error code, tokens and the provider's request ID. No prompts, images or answers.
"""
from __future__ import annotations

import asyncio
import time
from typing import Awaitable, Callable

from services.printport import ai, ai_identity
from services.printport.store import new_id

ROUTING = 'ai_routing'
STATE = 'ai_provider_state'
TASKS = {'photo': 'Photo identification', 'url': 'Product page identification', 'specs': 'Specification research',
         'label': 'Label reading', 'profile': 'Print profiles', 'diagnose': 'Print problem diagnosis (photos)'}
VISION_TASKS = {'photo', 'label', 'diagnose'}
MAX_FALLBACKS = 5
LIMIT_PAUSE = 30 * 60
RETRY_PAUSE = 60
MAX_RETRY_PAUSE = 15 * 60
CREDENTIAL_PAUSE = 24 * 3600


# -- settings ----------------------------------------------------------------------------------
def routing(store) -> dict:
    raw = store.get_settings().get(ROUTING)
    raw = raw if isinstance(raw, dict) else {}
    tasks = raw.get('tasks') if isinstance(raw.get('tasks'), dict) else {}
    return {'default_provider': raw.get('default_provider'),
            'tasks': {t: {'provider': (v or {}).get('provider'), 'model': (v or {}).get('model')}
                      for t, v in tasks.items() if t in TASKS and isinstance(v, dict)},
            'fallbacks': [x for x in raw.get('fallbacks') or [] if isinstance(x, str)][:MAX_FALLBACKS],
            'billed_fallback': {k: v for k, v in (raw.get('billed_fallback') or {}).items() if isinstance(v, dict)}}


def validate_routing(store, body, actor: str) -> dict:
    """Check a routing update against the configured providers; record billed authorisations."""
    if not isinstance(body, dict) or set(body) - {'default_provider', 'tasks', 'fallbacks', 'billed_fallback'}:
        raise ai.AIError(400, 'Unsupported routing fields')
    ids = {p['id']: p for p in ai.AIClient(store).providers()}
    current = routing(store)

    def provider(v, what):
        if v in (None, ''):
            return None
        if v not in ids:
            raise ai.AIError(400, f'Unknown provider for {what}')
        return v
    out = dict(current)
    if 'default_provider' in body:
        out['default_provider'] = provider(body['default_provider'], 'the default')
    if 'tasks' in body:
        if not isinstance(body['tasks'], dict) or set(body['tasks']) - set(TASKS):
            raise ai.AIError(400, 'Unknown task')
        tasks = {}
        for task, v in body['tasks'].items():
            v = v if isinstance(v, dict) else {}
            model = v.get('model') or None
            if model is not None and (not isinstance(model, str) or not ai.MODEL_RE.match(model)):
                raise ai.AIError(400, f'Invalid model for {TASKS[task]}')
            pid = provider(v.get('provider'), TASKS[task])
            if pid or model:
                tasks[task] = {'provider': pid, 'model': model if pid else None}
        out['tasks'] = tasks
    if 'fallbacks' in body:
        fb = body['fallbacks']
        if not isinstance(fb, list) or len(fb) > MAX_FALLBACKS or len(set(fb)) != len(fb):
            raise ai.AIError(400, f'Up to {MAX_FALLBACKS} different fallback providers')
        out['fallbacks'] = [provider(x, 'a fallback') for x in fb]
    if 'billed_fallback' in body:
        # {provider_id: true} authorises automatic use of a separately billed provider; false withdraws it.
        if not isinstance(body['billed_fallback'], dict):
            raise ai.AIError(400, 'Invalid billing authorisation')
        auth = dict(current['billed_fallback'])
        for pid, allowed in body['billed_fallback'].items():
            provider(pid, 'a billing authorisation')
            if allowed is True and ai.separately_billed(ids[pid]['kind']):
                auth.setdefault(pid, {'by': actor, 'at': time.time()})
            else:
                auth.pop(pid, None)
        out['billed_fallback'] = auth
    out['billed_fallback'] = {k: v for k, v in out['billed_fallback'].items() if k in ids}
    return out


def save_routing(store, value: dict, actor: str) -> dict:
    store.put_settings({ROUTING: value}, actor)
    return routing(store)


def states(store) -> dict:
    raw = store.get_settings().get(STATE)
    return raw if isinstance(raw, dict) else {}


def paused(store, provider_id: str, now: float | None = None) -> dict | None:
    st = states(store).get(provider_id)
    if isinstance(st, dict) and (st.get('until') or 0) > (now or time.time()):
        return st
    return None


def pause_for(exc: ai.AIError) -> float | None:
    if exc.action == 'limit':
        return max(LIMIT_PAUSE, exc.retry_after or 0)
    if exc.action == 'retry' and exc.status in (429, 503, 529):
        return min(max(exc.retry_after or RETRY_PAUSE, 5), MAX_RETRY_PAUSE)
    if exc.action in ('sign_in', 'auth'):
        return CREDENTIAL_PAUSE
    return None


def note_failure(store, provider: dict, exc: ai.AIError, actor: str) -> dict | None:
    seconds = pause_for(exc)
    if not seconds:
        return None
    all_states = states(store)
    entry = {'until': time.time() + seconds, 'since': time.time(), 'action': exc.action, 'code': exc.code,
             'reason': str(exc)[:200]}
    all_states[provider['id']] = entry
    store.put_settings({STATE: all_states}, actor)
    return entry


def clear_pause(store, provider_id: str, actor: str) -> bool:
    all_states = states(store)
    if provider_id in all_states:
        all_states.pop(provider_id)
        store.put_settings({STATE: all_states}, actor)
        return True
    return False


# -- planning ------------------------------------------------------------------------------------
def _eligible(p: dict, task: str) -> bool:
    if not p['enabled']:
        return False
    if task in VISION_TASKS and not (p.get('vision_model') or p['kind'] in ai.CATALOGUE_KINDS):
        return False
    return True


def plan(store, task: str, provider_id: str | None = None) -> dict:
    """The ordered candidates for a task, and the providers skipped with the reason."""
    client = ai.AIClient(store)
    providers = {p['id']: p for p in client.providers()}
    cfg = routing(store)
    skipped: list[dict] = []
    person = ai_identity.peek()

    def personal(p: dict) -> str | None:     # a ChatGPT plan serves only the person who authorized it
        return ai.chatgpt_refusal(store, p['id'], person) if p['kind'] == 'chatgpt' else None
    if provider_id:                                          # explicitly chosen for this request: no fallback
        p = providers.get(provider_id)
        chain = [(p, None)] if p and _eligible(p, task) and not personal(p) else []
        if not chain:
            why = personal(p) if p else None
            skipped.append({'provider': (p or {}).get('name') or provider_id,
                            'reason': why or 'not available for this task', **({'personal': True} if why else {})})
        return {'candidates': [{'provider': p, 'model': m, 'automatic': False} for p, m in chain], 'skipped': skipped}
    route = cfg['tasks'].get(task) or {}
    primary_id = route.get('provider') or cfg['default_provider']
    order: list[tuple[str, str | None]] = []
    if primary_id:
        order.append((primary_id, route.get('model') if route.get('provider') else None))
    else:                                                     # no routing: the earlier per-purpose behaviour
        purposes = {task, 'url'} if task == 'specs' else {'photo', 'profile'} if task == 'diagnose' else {task}
        legacy = [p for p in client.providers() if p['enabled'] and purposes & set(p['purposes'])]
        order += [(p['id'], None) for p in legacy[:1]]
    order += [(pid, None) for pid in cfg['fallbacks']]
    seen, out = set(), []
    now = time.time()
    for pos, (pid, model) in enumerate(order):
        if pid in seen:
            continue
        seen.add(pid)
        p = providers.get(pid)
        if not p or not _eligible(p, task):
            if p:
                skipped.append({'provider': p['name'], 'reason': 'off or no suitable model'})
            continue
        why = personal(p)
        if why:
            skipped.append({'provider': p['name'], 'reason': why, 'personal': True})
            continue
        automatic = bool(out) or pos > 0
        if automatic and ai.separately_billed(p['kind']) and pid not in cfg['billed_fallback']:
            skipped.append({'provider': p['name'], 'reason': 'separately billed; not authorised as a fallback'})
            continue
        st = paused(store, pid, now)
        if st:
            skipped.append({'provider': p['name'], 'reason': f'paused: {st.get("reason")}', 'until': st.get('until')})
            continue
        out.append({'provider': p, 'model': model, 'automatic': automatic})
    return {'candidates': out, 'skipped': skipped}


# -- history ---------------------------------------------------------------------------------------
def record(store, *, run_id: str, task: str, provider: dict | None, model: str | None, ok: bool, attempt: int = 0,
           cached: bool = False, elapsed_ms: int | None = None, exc: ai.AIError | None = None, meta: dict | None = None,
           actor: str | None = None) -> None:
    meta = meta or {}
    provider = provider or {}
    row = (new_id(), time.time(), run_id, task, provider.get('id') or meta.get('provider_id'),
           (provider.get('name') or meta.get('provider') or '')[:80] or None, provider.get('kind') or meta.get('kind'),
           ai.billing(provider.get('kind') or meta.get('kind')) if (provider or meta.get('kind')) else None,
           (model or meta.get('model') or '')[:128] or None, attempt, bool(ok), bool(cached),
           None if exc is None else exc.status, None if exc is None else (exc.code or exc.action),
           None if exc is None else str(exc)[:300], elapsed_ms if elapsed_ms is not None else meta.get('elapsed_ms'),
           meta.get('input_tokens'), meta.get('output_tokens'),
           (exc.request_id if exc is not None else meta.get('request_id')), actor)
    try:
        with store.tx() as db:
            db.execute('INSERT INTO ai_requests (id, at, run_id, task, provider_id, provider, kind, billing, model, '
                       'attempt, ok, cached, status, code, error, elapsed_ms, input_tokens, output_tokens, request_id, '
                       'actor) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)', row)
    except Exception:   # noqa: BLE001 — history must never break the request it describes
        pass


def history(store, limit: int = 50, provider_id: str | None = None, task: str | None = None) -> list[dict]:
    where, params = [], []
    if provider_id:
        where.append('provider_id=?')
        params.append(provider_id)
    if task:
        where.append('task=?')
        params.append(task)
    sql = 'SELECT * FROM ai_requests' + (' WHERE ' + ' AND '.join(where) if where else '') + ' ORDER BY at DESC LIMIT ?'
    rows = store.query(sql, params + [max(1, min(int(limit), 500))])
    for r in rows:
        r['ok'], r['cached'] = bool(r['ok']), bool(r['cached'])
    return rows


def _pct(values: list[int], q: float) -> int | None:
    if not values:
        return None
    values = sorted(values)
    return values[min(len(values) - 1, int(round(q * (len(values) - 1))))]


def stats(store, days: int = 30) -> dict:
    """Per provider and model: requests, success rate, response times, tokens, cache hits, fallbacks."""
    since = time.time() - max(1, min(days, 365)) * 86400
    rows = store.query('SELECT provider_id, provider, kind, billing, model, task, ok, cached, attempt, elapsed_ms, '
                       'input_tokens, output_tokens, code FROM ai_requests WHERE at >= ? ORDER BY at DESC LIMIT 20000',
                       (since,))
    groups: dict[tuple, dict] = {}
    totals = {'requests': 0, 'cache_hits': 0, 'fallbacks': 0, 'failures': 0}
    for r in rows:
        if r['cached']:
            totals['cache_hits'] += 1
            continue
        totals['requests'] += 1
        totals['fallbacks'] += 1 if (r['attempt'] or 0) > 0 and r['ok'] else 0
        totals['failures'] += 0 if r['ok'] else 1
        g = groups.setdefault((r['provider_id'], r['model']), {
            'provider_id': r['provider_id'], 'provider': r['provider'], 'kind': r['kind'], 'billing': r['billing'],
            'model': r['model'], 'requests': 0, 'ok': 0, 'times': [], 'input_tokens': 0, 'output_tokens': 0,
            'limits': 0, 'tasks': {}})
        g['requests'] += 1
        g['tasks'][r['task']] = g['tasks'].get(r['task'], 0) + 1
        if r['ok']:
            g['ok'] += 1
            if r['elapsed_ms'] is not None:
                g['times'].append(int(r['elapsed_ms']))
        g['input_tokens'] += r['input_tokens'] or 0
        g['output_tokens'] += r['output_tokens'] or 0
        g['limits'] += 1 if r['code'] in ('limit', 'subscription_sharing_usage_limit_exceeded', 'spend_limit',
                                          'rate_limit') else 0
    out = []
    for g in groups.values():
        times = g.pop('times')
        g.update(success_rate=round(g['ok'] / g['requests'], 3) if g['requests'] else None,
                 avg_ms=int(sum(times) / len(times)) if times else None, p50_ms=_pct(times, 0.5),
                 p95_ms=_pct(times, 0.95), fastest_ms=min(times) if times else None)
        out.append(g)
    out.sort(key=lambda g: -g['requests'])
    return {'days': days, 'totals': totals, 'providers': out}


# -- running --------------------------------------------------------------------------------------
Call = Callable[[dict], Awaitable[tuple[dict, dict]]]


def with_model(provider: dict, model: str | None, task: str) -> dict:
    if not model:
        return provider
    return {**provider, ('vision_model' if task in VISION_TASKS else 'model'): model}


async def run(store, task: str, call: Call, actor: str, provider_id: str | None = None) -> tuple[dict, dict]:
    """Try the task's providers in order until one answers. Returns (parsed, meta); meta lists every
    attempt and every skipped provider so the UI can say exactly what happened."""
    p = plan(store, task, provider_id)
    if not p['candidates']:
        why = '; '.join(f"{s['provider']}: {s['reason']}" for s in p['skipped'])
        personal = any(s.get('personal') for s in p['skipped'])
        raise ai.AIError(409, 'No AI provider is available for this. ' + (why or 'Add one in Settings → AI providers.'),
                         action='personal_sign_in' if personal else 'blocked')
    run_id, attempts, last = new_id(), [], None
    for i, cand in enumerate(p['candidates']):
        provider = with_model(cand['provider'], cand['model'], task)
        started = time.monotonic()
        try:
            parsed, meta = await call(provider)
        except ai.AIError as exc:
            elapsed = int((time.monotonic() - started) * 1000)
            record(store, run_id=run_id, task=task, provider=provider, model=None, ok=False, attempt=i,
                   elapsed_ms=elapsed, exc=exc, actor=actor)
            pause = note_failure(store, provider, exc, actor)
            attempts.append({'provider': provider['name'], 'kind': provider['kind'], 'ok': False, 'error': str(exc),
                             'action': exc.action, 'elapsed_ms': elapsed, 'paused_until': (pause or {}).get('until')})
            last = exc
            continue
        record(store, run_id=run_id, task=task, provider=provider, model=meta.get('model'), ok=True, attempt=i,
               meta=meta, actor=actor)
        if paused(store, provider['id']) or provider['id'] in states(store):
            clear_pause(store, provider['id'], actor)
        attempts.append({'provider': provider['name'], 'kind': provider['kind'], 'ok': True,
                         'elapsed_ms': meta.get('elapsed_ms')})
        meta = {**meta, 'task': task, 'run_id': run_id, 'fallback': i > 0, 'attempts': attempts,
                'skipped': p['skipped']}
        if provider['kind'] == 'chatgpt':        # produced on a person's plan: cached results stay theirs
            meta['plan_of'] = (ai_identity.peek() or {}).get('id')
        return parsed, meta
    err = ai.AIError(last.status, str(last) + (f' (tried {len(attempts)} providers)' if len(attempts) > 1 else ''),
                     action=last.action, code=last.code, retry_after=last.retry_after, request_id=last.request_id)
    err.attempts, err.skipped = attempts, p['skipped']
    raise err


async def compare(store, task: str, entries: list[dict], call: Call, actor: str) -> list[dict]:
    """Run identical input on several providers at once (explicitly chosen, so billing is the owner's
    choice). Every run is recorded under task ``compare:<task>``; results are not cached."""
    providers = {p['id']: p for p in ai.AIClient(store).providers()}
    run_id = new_id()

    async def one(i: int, entry: dict) -> dict:
        p = providers.get(entry.get('provider_id'))
        if not p:
            return {'provider_id': entry.get('provider_id'), 'ok': False, 'error': 'Unknown provider'}
        provider = with_model(p, entry.get('model'), task)
        started = time.monotonic()
        try:
            parsed, meta = await call(provider)
        except ai.AIError as exc:
            elapsed = int((time.monotonic() - started) * 1000)
            record(store, run_id=run_id, task='compare', provider=provider, model=entry.get('model'), ok=False,
                   attempt=i, elapsed_ms=elapsed, exc=exc, actor=actor)
            return {'provider_id': p['id'], 'provider': p['name'], 'kind': p['kind'], 'billing': ai.billing(p['kind']),
                    'model': entry.get('model') or provider.get('vision_model' if task in VISION_TASKS else 'model'),
                    'ok': False, 'error': str(exc), 'elapsed_ms': elapsed}
        record(store, run_id=run_id, task='compare', provider=provider, model=meta.get('model'), ok=True, attempt=i,
               meta=meta, actor=actor)
        return {'provider_id': p['id'], 'provider': p['name'], 'kind': p['kind'], 'billing': ai.billing(p['kind']),
                'model': meta.get('model'), 'ok': True, 'result': parsed, 'meta': meta,
                'elapsed_ms': meta.get('elapsed_ms')}
    return list(await asyncio.gather(*(one(i, e) for i, e in enumerate(entries))))
