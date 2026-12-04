// Settings → AI providers. API keys are write-only: the server never returns them;
// the form only learns whether one is stored.
const W = {'Content-Type': 'application/json', 'X-Printport-Request': '1'};
const CATALOGUE = ['chatgpt', 'anthropic'];

export function initAIProviders({$, h}) {
  const host = $('ai-providers');
  if (!host) return {load() {}};
  let meta = null, editing = null, session = {};
  addEventListener('printport:person', () => load());

  async function call(method, url, body) {
    const r = await fetch(url, {method, headers: W, body: body ? JSON.stringify(body) : undefined});
    const data = r.status === 204 ? {} : await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(typeof data.detail === 'string' ? data.detail : `Request failed (${r.status})`);
    return data;
  }

  async function load() {
    try { session = await (await fetch('/api/auth/session')).json(); } catch { session = {}; }
    try { meta = await (await fetch('/api/ai/providers')).json(); }
    catch { host.replaceChildren(h('p', {class: 'muted'}, 'AI provider settings are unavailable.')); return; }
    render();
  }

  function render() {
    const list = h('div', {});
    if (!meta.providers.length) list.append(h('p', {class: 'muted'}, 'No AI provider yet. AI is optional: scanning and manual entry work without it.'));
    for (const p of meta.providers) {
      const test = p.last_test ? (p.last_test.ok ? 'Last test passed' : 'Last test failed') : 'Not tested';
      const status = h('p', {class: 'small muted', role: 'status'});
      const row = h('div', {class: 'provider-row'},
        h('div', {}, h('strong', {}, p.name), ' ', h('span', {class: 'pill ' + (p.enabled ? 'ok' : 'plain')}, p.enabled ? 'On' : 'Off'), ' ', billingPill(p.kind),
          h('div', {class: 'small muted'}, `${kindLabel(p.kind)} · ${p.base_url}`),
          h('div', {class: 'small muted'}, `Text: ${p.model || 'not set'} · Vision: ${p.vision_model || 'not set'} · ${p.kind === 'chatgpt' ? signInText(p) : `Key: ${p.has_key ? 'stored' : 'none'}`} · ${test}`),
          p.paused ? h('div', {class: 'notice warn small', style: 'margin-top:6px'}, h('span', {},
            h('strong', {}, `Paused until ${new Date(p.paused.until * 1000).toLocaleTimeString([], {hour: '2-digit', minute: '2-digit'})}. `),
            `${p.paused.reason || ''} Requests go to the next provider in the fallback order meanwhile. `),
            h('button', {class: 'btn sm', type: 'button', onclick: async () => {
              try { await call('POST', `/api/ai/providers/${p.id}/resume`); load(); } catch (e) { status.textContent = e.message; }
            }}, 'Resume now')) : null,
          status),
        h('div', {style: 'display:flex;gap:6px;flex-wrap:wrap;align-items:start'},
          h('button', {class: 'btn sm', type: 'button', onclick: async () => {
            status.textContent = 'Testing…';
            try { const r = await call('POST', `/api/ai/providers/${p.id}/test`);
              status.textContent = r.checks.map(c => `${c.ok ? '✓' : '✗'} ${c.name}: ${c.detail}`).join(' · '); }
            catch (e) { status.textContent = e.message; }
          }}, 'Test'),
          p.kind === 'chatgpt' && canConnect(p) ? h('button', {class: 'btn sm chatgpt-btn', type: 'button', onclick: () => signInDialog(p)},
            p.sign_in?.connected && p.sign_in?.yours && !p.sign_in?.needs_sign_in ? 'Sign in again' : 'Continue with ChatGPT') : null,
          p.kind === 'chatgpt' ? personalControl() : null,
          p.kind === 'chatgpt' && p.sign_in?.connected ? h('button', {class: 'btn sm ghost', type: 'button', onclick: async () => {
            const whose = p.sign_in?.yours ? 'your' : `${p.sign_in?.authorized_by?.name || 'its owner'}'s`;
            if (!confirm(`Disconnect ${whose} ChatGPT plan? Printport revokes its sign-in with OpenAI and deletes the stored tokens.`)) return;
            try { const r = await call('POST', `/api/ai/providers/${p.id}/chatgpt/disconnect`); status.textContent = r.revoked ? 'Disconnected and revoked at OpenAI.' : 'Disconnected; OpenAI did not confirm the revocation, so also remove Printport under ChatGPT Settings → Apps.'; load(); }
            catch (e) { status.textContent = e.message; }
          }}, 'Disconnect') : null,
          h('button', {class: 'btn sm ghost', type: 'button', onclick: () => { editing = p; render(); }}, 'Edit'),
          h('button', {class: 'btn sm ghost', type: 'button', onclick: async () => {
            try { await call('PATCH', `/api/ai/providers/${p.id}`, {enabled: !p.enabled}); load(); } catch (e) { status.textContent = e.message; }
          }}, p.enabled ? 'Turn off' : 'Turn on'),
          h('button', {class: 'btn sm ghost', type: 'button', onclick: async () => {
            if (!confirm(`Remove ${p.name}? Its stored API key is deleted too.`)) return;
            try { await call('DELETE', `/api/ai/providers/${p.id}`); load(); } catch (e) { status.textContent = e.message; }
          }}, 'Remove')));
      list.append(row);
    }
    const unavailable = (meta.unavailable || []).map(u => h('p', {class: 'small faint'}, `${u.label}: ${u.reason}`));
    host.replaceChildren(list, editing !== undefined ? form(editing) : '', ...unavailable);
    const has = meta.providers.length > 0;
    for (const [card, slot, make] of [['ai-routing-card', 'ai-routing', routingCard], ['ai-usage-card', 'ai-usage', usageCard]]) {
      const c = $(card), s = $(slot); if (!c || !s) continue;
      c.classList.toggle('no-providers', !has); s.replaceChildren(has ? make() : '');
    }
  }

  // -- routing: default provider, per-task provider and model, fallback order -----------------------
  function routingCard() {
    const r = JSON.parse(JSON.stringify(meta.routing || {tasks: {}, fallbacks: [], billed_fallback: {}}));
    r.tasks ||= {}; r.fallbacks ||= []; r.billed_fallback ||= {};
    const provs = meta.providers, byId = Object.fromEntries(provs.map(p => [p.id, p]));
    const billed = p => p && ['api', 'unknown'].includes(p.billing);
    const status = h('p', {class: 'small muted', role: 'status'});
    const opt = (sel, none) => [h('option', {value: ''}, none), ...provs.map(p => h('option', {value: p.id, selected: p.id === sel}, `${p.name}${p.enabled ? '' : ' (off)'}`))];
    const def = h('select', {class: 'input', style: 'max-width:420px', 'aria-label': 'Default provider', onchange: e => { r.default_provider = e.target.value || null; }}, ...opt(r.default_provider, 'First suitable provider (by priority)'));
    const taskRows = Object.entries(meta.tasks || {}).map(([task, label]) => {
      const cur = r.tasks[task] || {};
      const list = h('datalist', {id: `route-models-${task}`});
      const modelIn = h('input', {class: 'input', list: list.id, value: cur.model || '', placeholder: 'Provider\'s model', 'aria-label': `${label} model`,
        oninput: e => { (r.tasks[task] ||= {}).model = e.target.value.trim() || null; }});
      const loadModels = async pid => {
        modelIn.disabled = !pid; if (!pid) { modelIn.value = ''; return; }
        try { const d = await call('GET', `/api/ai/providers/${pid}/models`);
          list.replaceChildren(...(d.models || []).filter(m => !['photo', 'label'].includes(task) || m.vision !== false).map(m => h('option', {value: m.id}, m.name || m.id))); } catch {}
      };
      const sel = h('select', {class: 'input', 'aria-label': `${label} provider`, onchange: e => {
        r.tasks[task] = {provider: e.target.value || null, model: null}; modelIn.value = ''; loadModels(e.target.value); }}, ...opt(cur.provider, 'Default provider'));
      loadModels(cur.provider);
      return h('tr', {}, h('td', {}, label), h('td', {}, sel), h('td', {}, modelIn, list));
    });
    const fbList = h('ol', {class: 'fallback-list'});
    const drawFallbacks = () => {
      fbList.replaceChildren(...r.fallbacks.map((pid, i) => {
        const p = byId[pid]; if (!p) return '';
        const allow = billed(p) ? h('label', {class: 'small'}, Object.assign(h('input', {type: 'checkbox', onchange: e => {
          if (e.target.checked && !confirm(`Allow Printport to switch to ${p.name} automatically? Each such request is billed separately (per request), on top of any subscription.`)) { e.target.checked = false; return; }
          r.billed_fallback[pid] = e.target.checked ? {by: 'pending'} : undefined; if (!e.target.checked) delete r.billed_fallback[pid]; }}), {checked: !!r.billed_fallback[pid]}),
          ' allow automatic use (billed per request)') : null;
        return h('li', {}, h('span', {class: 'faint'}, `${i + 1}.`), h('strong', {}, p.name), billingPill(p.kind),
          h('button', {class: 'btn sm ghost', type: 'button', disabled: i === 0, 'aria-label': 'Move up', onclick: () => { [r.fallbacks[i - 1], r.fallbacks[i]] = [r.fallbacks[i], r.fallbacks[i - 1]]; drawFallbacks(); }}, '↑'),
          h('button', {class: 'btn sm ghost', type: 'button', disabled: i === r.fallbacks.length - 1, 'aria-label': 'Move down', onclick: () => { [r.fallbacks[i + 1], r.fallbacks[i]] = [r.fallbacks[i], r.fallbacks[i + 1]]; drawFallbacks(); }}, '↓'),
          h('button', {class: 'btn sm ghost', type: 'button', onclick: () => { r.fallbacks.splice(i, 1); delete r.billed_fallback[pid]; drawFallbacks(); }}, 'Remove'),
          billed(p) && !r.billed_fallback[pid] ? h('div', {class: 'small faint'}, 'Separately billed: skipped as a fallback unless you allow it.') : null, allow);
      }));
      add.replaceChildren(h('option', {value: ''}, 'Add a fallback…'), ...provs.filter(p => !r.fallbacks.includes(p.id)).map(p => h('option', {value: p.id}, `${p.name} · ${({local: 'local, free', subscription: 'subscription', api: 'billed per request', unknown: 'billing unknown'})[p.billing] || ''}`)));
    };
    const add = h('select', {class: 'input', style: 'max-width:420px', 'aria-label': 'Add a fallback provider', onchange: e => { if (e.target.value && r.fallbacks.length < 5) r.fallbacks.push(e.target.value); drawFallbacks(); }});
    drawFallbacks();
    const save = h('button', {class: 'btn primary sm', type: 'button', onclick: async () => {
      status.textContent = 'Saving…';
      const billedFallback = Object.fromEntries(r.fallbacks.filter(pid => billed(byId[pid])).map(pid => [pid, !!r.billed_fallback[pid]]));
      try { const d = await call('PUT', '/api/ai/routing', {default_provider: r.default_provider || null, tasks: r.tasks, fallbacks: r.fallbacks, billed_fallback: billedFallback});
        meta.routing = d.routing; status.textContent = 'Saved.'; }
      catch (e) { status.textContent = e.message; }
    }}, 'Save routing');
    return h('section', {class: 'ai-routing'},
      h('p', {class: 'small muted'}, 'Choose a default provider, optionally a different provider or model per task, and what to try when the first choice is unavailable (for example a ChatGPT usage limit). Printport never switches to a separately billed API on its own unless you allow that provider below.'),
      h('div', {class: 'field'}, h('label', {}, 'Default provider'), def),
      h('table', {class: 'spool-table compact route-table'}, h('thead', {}, h('tr', {}, h('th', {}, 'Task'), h('th', {}, 'Provider'), h('th', {}, 'Model (optional)'))), h('tbody', {}, taskRows)),
      h('div', {class: 'field', style: 'margin-top:10px'}, h('label', {}, 'Fallback order'), fbList, add,
        h('p', {class: 'small faint'}, 'Tried in this order after the task\'s provider. Local Ollama is a good free fallback when ChatGPT is unavailable.')),
      h('div', {style: 'display:flex;gap:8px;align-items:center'}, save, status));
  }

  // -- usage history and response times -------------------------------------------------------------
  function usageCard() {
    const box = h('section', {class: 'ai-usage'}, h('p', {class: 'small muted'}, 'Loading…'));
    (async () => {
      let stats, hist;
      try { [stats, hist] = await Promise.all([call('GET', '/api/ai/stats?days=30'), call('GET', '/api/ai/history?limit=25')]); }
      catch (e) { box.lastChild.textContent = e.message; return; }
      const sec = ms => ms == null ? '—' : `${(ms / 1000).toFixed(1)} s`;
      const t = stats.totals;
      box.replaceChildren(
        h('p', {class: 'small muted'}, `Last ${stats.days} days: ${t.requests} requests, ${t.failures} failed, ${t.fallbacks} answered by a fallback, ${t.cache_hits} served from the cache (no provider call).`),
        stats.providers.length ? h('table', {class: 'spool-table compact'},
          h('thead', {}, h('tr', {}, ...['Provider', 'Model', 'Requests', 'Success', 'Average', 'Median', '95th pct.', 'Tokens in / out', 'Limits hit'].map(x => h('th', {}, x)))),
          h('tbody', {}, stats.providers.map(g => h('tr', {}, h('td', {}, g.provider || '—', ' ', billingPill(g.kind)), h('td', {class: 'mono small'}, g.model || '—'), h('td', {}, g.requests),
            h('td', {}, g.success_rate == null ? '—' : `${Math.round(g.success_rate * 100)} %`), h('td', {}, sec(g.avg_ms)), h('td', {}, sec(g.p50_ms)), h('td', {}, sec(g.p95_ms)),
            h('td', {}, g.input_tokens || g.output_tokens ? `${g.input_tokens.toLocaleString()} / ${g.output_tokens.toLocaleString()}` : '—'), h('td', {}, g.limits || ''))))) : h('p', {class: 'small muted'}, 'No requests yet.'),
        hist.requests.length ? h('details', {style: 'margin-top:8px'}, h('summary', {}, 'Recent requests'),
          h('table', {class: 'spool-table compact'}, h('thead', {}, h('tr', {}, ...['When', 'Task', 'Provider · model', 'Result', 'Time', 'Tokens'].map(x => h('th', {}, x)))),
            h('tbody', {}, hist.requests.map(q => h('tr', {class: q.ok ? '' : 'faint'},
              h('td', {class: 'small'}, new Date(q.at * 1000).toLocaleString()), h('td', {}, (meta.tasks || {})[q.task] || q.task),
              h('td', {class: 'small'}, [q.provider, q.model].filter(Boolean).join(' · ') || '—'),
              h('td', {class: 'small'}, q.cached ? h('span', {class: 'pill plain'}, 'cache') : q.ok ? h('span', {class: 'pill ok'}, q.attempt ? 'fallback' : 'ok') : h('span', {class: 'pill bad', title: q.error || ''}, q.code || 'failed'),
                q.ok ? '' : h('div', {class: 'faint'}, q.error || '')),
              h('td', {}, q.cached ? '—' : sec(q.elapsed_ms)), h('td', {class: 'small'}, q.input_tokens != null ? `${q.input_tokens} / ${q.output_tokens ?? '—'}` : '—')))))) : '',
        h('p', {class: 'small faint'}, 'Only timing, outcome and token counts are recorded: no photos, prompts or answers.'));
    })();
    return box;
  }

  // A ChatGPT plan serves only the person who connected it (OpenAI's terms). Others see whose it is, never the account.
  function signInText(p) {
    const s = p.sign_in || {};
    if (!s.connected) return 'Not connected';
    if (s.owner_missing) return 'Needs reconnecting by the person whose plan it is';
    const who = s.authorized_by?.name || 'another person';
    if (!s.yours) return `${who}'s ChatGPT plan · only ${who} can use it, signed in as themselves`;
    if (s.needs_sign_in) return `Your ChatGPT plan · sign-in expired (${s.email || 'account'})`;
    return `Your ChatGPT plan (${s.email || 'ChatGPT account'})`;
  }

  function canConnect(p) {
    const s = p.sign_in || {};
    return !s.connected || s.yours || s.owner_missing;
  }

  function personalControl() {
    if (session.mode !== 'none' || !session.personal_sign_in) return null;
    if (session.person) return h('button', {class: 'btn sm ghost', type: 'button', title: 'End the personal sign-in in this browser',
      onclick: () => window.printportPersonalSignOut?.()}, `Signed in as ${session.person.name} · Sign out`);
    return h('button', {class: 'btn sm', type: 'button', onclick: () => window.printportPersonalSignIn?.(
      'Your own ChatGPT plan is used only while you are signed in as yourself.')}, 'Sign in as yourself');
  }

  function privacyNotice() {
    return h('details', {class: 'cg-privacy', open: true}, h('summary', {}, 'What Printport does with your ChatGPT plan'),
      h('ul', {class: 'small muted'},
        h('li', {}, 'It is yours alone: only you, signed in as yourself, can use it. Other accounts, visitors without sign-in, API tokens and background tasks never can.'),
        h('li', {}, 'Printport sends the photos, product names and settings you choose to analyse to OpenAI, only when you ask. Nothing runs in the background.'),
        h('li', {}, 'Tokens are stored encrypted on this server and never shown in the browser, logs or exports. OpenAI\'s terms and privacy policy apply to what is sent.'),
        h('li', {}, 'Usage counts toward your plan\'s limits. You can disconnect here at any time (Printport revokes the sign-in), or remove Printport under ChatGPT Settings → Apps.'),
        h('li', {}, 'If your Printport password is reset by someone else, the connection stops working until you connect it again.')),
      h('p', {class: 'small'}, h('a', {href: 'https://chatgpt.com/settings/usage', target: '_blank', rel: 'noopener'}, 'Manage usage')));
  }

  // OpenAI's first-run notice for plan usage.
  function connectedNotice(email) {
    const box = h('div', {class: 'notice small'}, h('span', {},
      h('strong', {}, 'You\'re using your ChatGPT plan. '), `Connected as ${email || 'your ChatGPT account'}. AI requests you make in Printport count toward your plan's limits. `,
      h('a', {href: 'https://chatgpt.com/settings/usage', target: '_blank', rel: 'noopener'}, 'Manage usage'), ' '),
      h('button', {class: 'btn sm', type: 'button', onclick: () => box.remove()}, 'Got it'));
    return box;
  }

  function platformGuess(apps) {
    const ua = navigator.userAgent || '', plat = navigator.userAgentData?.platform || navigator.platform || '';
    if (/Android|iPhone|iPad|iPod|Mobile/i.test(ua) || navigator.userAgentData?.mobile) return 'phone';
    const want = /Win/i.test(plat + ua) ? 'windows' : /Mac/i.test(plat + ua) ? 'macos-arm64' : /Linux/i.test(plat + ua) ? (/aarch64|arm64/i.test(ua) ? 'linux-arm64' : 'linux-x64') : null;
    return apps.find(a => a.platform === want) || null;
  }
  const APP_TIPS = {
    windows: 'Windows may show "Windows protected your PC" because the app is not code-signed yet: choose More info, then Run anyway.',
    'macos-arm64': 'Unzip it and open Printport Sign-in. The first time, macOS may block it because it is not notarized yet: open System Settings → Privacy & Security and choose Open Anyway.',
    'macos-x64': 'Unzip it and open Printport Sign-in. The first time, macOS may block it because it is not notarized yet: open System Settings → Privacy & Security and choose Open Anyway.',
    'linux-x64': 'Extract it and run printport-signin.', 'linux-arm64': 'Extract it and run printport-signin.'};

  async function completeSignIn(callback, status) {
    status.textContent = 'Finishing the sign-in with OpenAI…';
    const r = await call('POST', '/api/ai/chatgpt/complete', {callback});
    status.replaceChildren(connectedNotice(r.email));
    await load();
    return r;
  }

  async function signInDialog(p) {
    if (session.mode === 'none' && !session.person) {
      if (!session.personal_sign_in) { alert('Connecting a ChatGPT plan needs your own Printport account. Create one with: printport-admin create-admin <name>'); return; }
      if (!(await window.printportPersonalSignIn?.('Sign in as yourself first: your ChatGPT plan will be usable only by you.'))) return;
      try { session = await (await fetch('/api/auth/session')).json(); } catch {}
    }
    const dlg = document.getElementById('chatgpt-dialog') || document.body.appendChild(h('dialog', {id: 'chatgpt-dialog', class: 'cal-dialog', 'aria-labelledby': 'cg-title'}));
    let apps = [];
    try { apps = (await call('GET', '/api/ai/chatgpt/signin-apps')).apps || []; } catch {}
    const guess = platformGuess(apps), phone = guess === 'phone', mine = phone ? null : guess;
    const status = h('p', {class: 'status-line', role: 'status', 'aria-live': 'polite'});
    const paste = h('input', {class: 'input mono', id: 'cg-paste', placeholder: 'http://127.0.0.1:1457/auth/callback?code=…', autocomplete: 'off', spellcheck: 'false'});
    let poll = null;
    const stopPoll = () => { if (poll) clearInterval(poll); poll = null; };
    const waiting = h('div', {class: 'cg-waiting', hidden: true},
      h('p', {}, h('strong', {}, 'Approve access in the ChatGPT tab.'), ' With the Printport Sign-in app open, you come back to Printport automatically.'),
      h('details', {class: 'cg-paste', open: phone}, h('summary', {}, phone ? 'Paste the address here' : 'No Sign-in app? Paste the address instead'),
        h('p', {class: 'small muted'}, 'After you approve, that tab shows "This site can\'t be reached". That is expected. Copy the whole address from its address bar and paste it here.'),
        h('label', {class: 'sr-only', for: 'cg-paste'}, 'Address of the page ChatGPT sent you to'), paste,
        h('div', {style: 'margin-top:8px'}, h('button', {class: 'btn primary sm', type: 'button', onclick: async () => {
          if (!paste.value.trim()) { status.textContent = 'Paste the address first.'; return; }
          try { await completeSignIn(paste.value, status); paste.value = ''; stopPoll(); } catch (e) { status.textContent = e.message; }
        }}, 'Connect'))));
    const go = h('button', {class: 'btn chatgpt-btn cg-go', type: 'button', onclick: async () => {
      // Open the tab synchronously (popup blockers), then point it at OpenAI.
      const tab = window.open('about:blank', '_blank');
      status.textContent = 'Opening ChatGPT…';
      try {
        const r = await call('POST', `/api/ai/providers/${p.id}/chatgpt/start`);
        if (tab) { tab.opener = null; tab.location.href = r.authorize_url; } else location.href = r.authorize_url;
        status.textContent = '';
        waiting.hidden = false;
        stopPoll();
        const started = Date.now();
        poll = setInterval(async () => {
          if (!dlg.open || Date.now() - started > 15 * 60e3) { stopPoll(); return; }
          try {
            const cur = (await call('GET', '/api/ai/providers')).providers.find(x => x.id === p.id);
            if (cur?.sign_in?.connected && !cur.sign_in.needs_sign_in && (cur.sign_in.email !== p.sign_in?.email || !p.sign_in?.connected || p.sign_in?.needs_sign_in)) {
              stopPoll(); status.replaceChildren(connectedNotice(cur.sign_in.email)); load();
            }
          } catch {}
        }, 3000);
      } catch (e) { tab?.close(); status.textContent = e.message; }
    }}, h('span', {html: '<svg><use href="#i-spark"/></svg>'}), 'Continue with ChatGPT');
    const consent = h('label', {class: 'check small'}, h('input', {type: 'checkbox', id: 'cg-consent', onchange: e => { go.disabled = !e.target.checked; }}),
      ' I understand: my ChatGPT plan will be used only for my own requests in Printport.');
    go.disabled = true;
    const appBlock = phone ? h('p', {class: 'small muted'}, 'On a phone, click Continue with ChatGPT, approve, then copy the address of the page you land on and paste it here. The Sign-in app is for computers.')
      : apps.length ? h('div', {class: 'cg-app'},
      h('div', {class: 'cg-app-head'}, h('strong', {}, 'Printport Sign-in app'), h('span', {class: 'pill plain'}, 'Recommended, one-time download')),
      h('p', {class: 'small muted'}, 'Brings you back to Printport after you approve, with no copy and paste. Open it, then click Continue with ChatGPT. It closes itself afterwards, has no settings and stores no passwords or tokens.'),
      h('div', {class: 'cg-app-actions'},
        mine ? h('a', {class: 'btn sm', href: `/api/ai/chatgpt/signin-apps/${mine.platform}`, download: mine.file}, `Download for ${mine.label}`) : null,
        h('details', {class: 'cg-other'}, h('summary', {class: 'small'}, mine ? 'Other systems' : 'Choose your system'),
          h('ul', {class: 'small'}, apps.filter(a => a !== mine).map(a => h('li', {}, h('a', {href: `/api/ai/chatgpt/signin-apps/${a.platform}`, download: a.file}, a.label)))))),
      mine ? h('p', {class: 'small faint'}, APP_TIPS[mine.platform] || '') : null) : null;
    const advanced = h('details', {class: 'cg-advanced'}, h('summary', {class: 'small muted'}, 'Advanced: sign in with the Python helper and upload a file'),
      h('p', {class: 'small muted'}, 'For computers where neither the app nor pasting works. Run the helper with Python 3, then upload the file it writes. Printport renews the sign-in right after the upload, so the file stops working; the helper then offers to delete it.'),
      h('a', {class: 'btn sm', href: `/api/ai/providers/${p.id}/chatgpt/helper`, download: 'printport-chatgpt-signin.py'}, 'Download Python helper'), ' ',
      (() => { const f = h('input', {type: 'file', accept: 'application/json,.json', class: 'input', 'aria-label': 'Credential file'});
        return h('span', {}, f, h('button', {class: 'btn sm', type: 'button', onclick: async () => {
          const file = f.files?.[0]; if (!file) { status.textContent = 'Choose the credential file first.'; return; }
          if (file.size > 65536) { status.textContent = 'That file is too large to be a credential file.'; return; }
          status.textContent = 'Checking the sign-in with OpenAI…';
          try {
            const r = await fetch(`/api/ai/providers/${p.id}/chatgpt/credential`, {method: 'POST', headers: W, body: await file.text()});
            const d = await r.json().catch(() => ({}));
            if (!r.ok) throw new Error(typeof d.detail === 'string' ? d.detail : `Not accepted (${r.status})`);
            f.value = '';
            status.replaceChildren(connectedNotice(d.email), h('p', {class: 'small muted'}, 'The uploaded file no longer works; delete it (the helper offers to).'));
            load();
          } catch (e) { status.textContent = e.message; }
        }}, 'Upload')); })());
    dlg.replaceChildren(h('div', {class: 'cal-body cg-body'},
      h('div', {class: 'card-head'}, h('h2', {id: 'cg-title'}, 'Continue with ChatGPT'), h('span', {class: 'grow'}), h('button', {class: 'icon-btn', type: 'button', 'aria-label': 'Close', onclick: () => dlg.close(), html: '&times;'})),
      h('p', {class: 'muted'}, 'Use your ChatGPT plan to identify spools from photos. You approve access on OpenAI\'s own page. Printport uses its own app registration and never sees your password, and it does not use Codex or your browser\'s sign-ins.'),
      billingNote('chatgpt'),
      privacyNotice(), consent,
      appBlock, go, waiting, status, advanced,
      h('div', {class: 'edit-actions'}, h('button', {class: 'btn ghost', type: 'button', onclick: () => dlg.close()}, 'Close'))));
    dlg.addEventListener('close', stopPoll, {once: true});
    dlg.showModal();
  }

  function billingPill(kind) {
    const t = {chatgpt: ['ChatGPT plan · no API bill', 'plan'], openai: ['OpenAI API · billed per request', 'paid'], anthropic: ['Anthropic API · billed per request', 'paid'], ollama: ['Local · free', 'free'], openai_compatible: ['Custom endpoint', 'plain']}[kind];
    return t ? h('span', {class: `pill billing b-${t[1]}`, title: billingNote(kind)?.textContent || ''}, t[0]) : null;
  }

  function billingNote(kind) {
    const notes = {
      chatgpt: ['ChatGPT plan', 'Uses the usage included in your ChatGPT Plus or Pro plan. There is no separate OpenAI API bill. Heavy use counts toward your plan\'s limits and can pause until they reset.', 'plan'],
      openai: ['Billed by OpenAI', 'OpenAI API keys are billed per request to your OpenAI Platform account, separately from any ChatGPT subscription. A ChatGPT Plus or Pro plan does not cover API usage.', 'paid'],
      anthropic: ['Billed by Anthropic', 'Claude API keys are billed per token to your Claude Console account. A Claude Pro or Max subscription does not cover this: Anthropic does not allow other apps to use claude.ai subscriptions, so Printport offers only the API here.', 'paid'],
      openai_compatible: ['Depends on the server', 'Billing is whatever the endpoint you enter charges. Your own server (for example Ollama\'s /v1) costs nothing per request.', 'free'],
      ollama: ['Free, on your own hardware', 'Runs on your own Ollama server. Nothing is billed and photos stay on your network.', 'free'],
    };
    const n = notes[kind]; if (!n) return null;
    return h('div', {class: `billing-note b-${n[2]}`}, h('strong', {}, n[0]), h('span', {}, n[1]));
  }

  function kindLabel(kind) { return (meta.kinds.find(k => k.kind === kind) || {}).label || kind; }

  function form(p) {
    const isNew = !p;
    const f = h('form', {class: 'provider-form', novalidate: true});
    const field = (label, input) => h('div', {class: 'field'}, h('label', {}, label), input);
    const kind = h('select', {class: 'input', disabled: !isNew}, ...meta.kinds.map(k => h('option', {value: k.kind}, k.label)));
    kind.value = p?.kind || 'ollama';
    const name = h('input', {class: 'input', maxlength: 60, value: p?.name || 'Local Ollama'});
    const base = h('input', {class: 'input mono', placeholder: 'http://host:11434', value: p?.base_url || ''});
    const key = h('input', {class: 'input', type: 'password', autocomplete: 'off', placeholder: p?.has_key ? 'Stored · leave empty to keep' : 'Only for providers that need one'});
    // ChatGPT plans and the Anthropic API list their own models: real dropdowns, filled from the account,
    // with sensible defaults (the server picks them; see ai.default_models).
    const chatgpt = !isNew && CATALOGUE.includes(p.kind);
    const model = chatgpt ? h('select', {class: 'input', 'aria-label': 'Text model'}, h('option', {value: p.model || ''}, p.model || 'Loading…'))
      : h('input', {class: 'input mono', list: 'ai-models', value: p?.model || ''});
    const vision = chatgpt ? h('select', {class: 'input', 'aria-label': 'Vision model'}, h('option', {value: p.vision_model || ''}, p.vision_model || 'Loading…'))
      : h('input', {class: 'input mono', list: 'ai-models', value: p?.vision_model || ''});
    const models = h('datalist', {id: 'ai-models'});
    const purposes = ['photo', 'label', 'url', 'profile'];
    const checks = purposes.map(x => h('label', {class: 'small', style: 'display:inline-flex;gap:4px;margin-right:12px'},
      Object.assign(h('input', {type: 'checkbox', value: x}), {checked: !p || (p.purposes || []).includes(x)}), x));
    const status = h('p', {class: 'small muted', role: 'status'});
    const billing = h('div', {class: 'billing-slot'});
    const sync = () => { billing.replaceChildren(...[billingNote(kind.value)].filter(Boolean)); base.closest('.field').hidden = ['openai', 'chatgpt', 'anthropic'].includes(kind.value);
      key.closest('.field').hidden = kind.value === 'chatgpt';
      key.placeholder = kind.value === 'anthropic' ? (p?.has_key ? 'Stored · leave empty to keep' : 'sk-ant-… from the Claude Console (API keys)') : key.placeholder;
      const defaults = ['Local Ollama', 'OpenAI API', 'ChatGPT plan', 'Claude (Anthropic API)'];
      if (isNew && defaults.includes(name.value)) name.value = {chatgpt: 'ChatGPT plan', openai: 'OpenAI API', anthropic: 'Claude (Anthropic API)', ollama: 'Local Ollama'}[kind.value] || name.value;
      if (isNew && kind.value === 'ollama' && !base.value) base.placeholder = 'http://ollama.local:11434'; };
    kind.onchange = sync;
    const loadModels = h('button', {class: 'btn sm', type: 'button', disabled: isNew, title: isNew ? 'Save first, then load models' : '', onclick: async () => {
      status.textContent = 'Loading models…';
      try { const r = await (await fetch(`/api/ai/providers/${p.id}/models`)).json();
        models.replaceChildren(...(r.models || []).map(m => h('option', {value: m.id})));
        status.textContent = `${(r.models || []).length} models available.`; }
      catch { status.textContent = 'Could not list models.'; }
    }}, 'Load models');
    const fillChatGPT = async () => {
      status.textContent = p.kind === 'chatgpt' ? 'Loading the models on your ChatGPT plan…' : 'Loading the models your API key can use…';
      try {
        const r = await fetch(`/api/ai/providers/${p.id}/models`);
        const data = await r.json().catch(() => ({}));
        if (!r.ok) throw new Error(data.detail || `HTTP ${r.status}`);
        const list = data.models || [];
        const general = list.filter(m => !m.specialty);
        const label = m => m.name + (m.specialty ? ` · ${m.specialty}` : '') + (m.vision === false ? ' · text only' : '');
        const fill = (sel, items, current, fallback, none) => {
          const opts = items.map(m => h('option', {value: m.id}, label(m)));
          if (current && !items.some(m => m.id === current)) opts.unshift(h('option', {value: current}, `${current} (no longer listed)`));
          if (none) opts.unshift(h('option', {value: ''}, none));
          sel.replaceChildren(...opts);
          sel.value = current || fallback || '';
        };
        fill(model, list, p.model, data.defaults?.model || general[0]?.id);
        fill(vision, list.filter(m => m.vision !== false), p.vision_model, data.defaults?.vision_model || general.find(m => m.vision)?.id, 'None (photo import off)');
        status.textContent = `${list.length} models available${p.kind === 'chatgpt' ? ' on your plan' : ' to this key'}.` + (!p.model || !p.vision_model ? ' Suggested models are preselected; Save to keep them.' : '');
      } catch (err) { status.textContent = `Could not load the models: ${err.message}`; }
    };
    if (chatgpt) fillChatGPT();
    loadModels.hidden = chatgpt;
    f.append(field('Type', kind), billing, field('Name', name), field('Base URL', base), field('API key', key),
      h('div', {class: 'grid-2'}, field('Text model', model), field('Vision model (photos)', vision)), models,
      h('div', {}, h('span', {class: 'small muted'}, 'Use for: '), ...checks),
      h('p', {class: 'small faint'}, 'Keys are encrypted on the server and never shown again. AI runs only when you ask for it; there is no automatic paid fallback.'),
      h('div', {style: 'display:flex;gap:8px;flex-wrap:wrap'},
        h('button', {class: 'btn primary', type: 'submit'}, isNew ? 'Add provider' : 'Save'),
        loadModels,
        h('button', {class: 'btn ghost', type: 'button', onclick: () => { editing = undefined; render(); }}, 'Cancel')),
      status);
    f.onsubmit = async e => {
      e.preventDefault();
      const body = {name: name.value.trim(), model: model.value.trim() || null, vision_model: vision.value.trim() || null,
        purposes: checks.map(c => c.firstChild).filter(c => c.checked).map(c => c.value)};
      if (isNew) body.kind = kind.value;
      if (!['openai', 'chatgpt', 'anthropic'].includes(kind.value) && base.value.trim()) body.base_url = base.value.trim();
      if (key.value) body.api_key = key.value;
      status.textContent = 'Saving…';
      try {
        const saved = isNew ? await call('POST', '/api/ai/providers', body) : await call('PATCH', `/api/ai/providers/${p.id}`, body);
        key.value = ''; editing = undefined; await load();
        if (isNew && saved.kind === 'chatgpt') signInDialog(saved);
        if (isNew && saved.kind === 'anthropic') { editing = meta.providers.find(x => x.id === saved.id); render(); }   // pick models next
      } catch (err) { status.textContent = err.message; }
    };
    sync();
    return f;
  }

  host.parentElement?.querySelector('[data-add-provider]')?.addEventListener('click', () => { editing = null; render(); });
  editing = undefined;
  return {load, completeSignIn};
}
