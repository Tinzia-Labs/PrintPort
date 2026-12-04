// Settings workspace: grouped secondary navigation with search, one content area per section
// (#/settings/<section>), and a compact picker on small screens. Every section reuses the cards
// and loaders that existed before; old section addresses still work through ALIASES.
/** Clipboard copy with a fallback for browsers or contexts that block the async Clipboard API. */
async function copyText(text, selectEl) {
  try { await navigator.clipboard.writeText(text); return true; } catch {}
  try {
    const ta = Object.assign(document.createElement('textarea'), {value: text}); ta.setAttribute('readonly', ''); ta.style.cssText = 'position:fixed;opacity:0';
    document.body.append(ta); ta.select(); const ok = document.execCommand('copy'); ta.remove(); if (ok) return true;
  } catch {}
  selectEl?.select?.();
  return false;
}
export const GROUPS = [
  ['application', 'Application'], ['hardware', 'Hardware'], ['intelligence', 'Intelligence'],
  ['inventory', 'Inventory'], ['developer', 'Developer'], ['system', 'System'],
];
export const SECTIONS = [
  {id: 'overview', group: null, icon: 'grid', title: 'Overview', text: 'System status and common settings.'},
  {id: 'general', group: 'application', icon: 'settings', title: 'General', text: 'Low-stock threshold, inventory defaults and your account.',
    keys: ['low stock', 'threshold', 'grams', 'defaults', 'account', 'sign out']},
  {id: 'appearance', group: 'application', icon: 'brush', title: 'Appearance', text: 'Light, dark or system theme.', keys: ['theme', 'dark mode', 'light mode', 'colour']},
  {id: 'notifications', group: 'application', icon: 'bell', title: 'Notifications', text: 'In-app alerts for low stock, high humidity, slot changes, failed polls and pending usage.', keys: ['alerts', 'low stock', 'warnings', 'humidity', 'dry box', 'desiccant', 'cfs environment', 'storage guidance', 'material humidity', 'maintenance', 'reminder']},
  {id: 'printers', group: 'hardware', icon: 'printer', title: 'Printers', text: 'Connected printers, monitoring and printer controls.', keys: ['add printer', 'moonraker', 'klipper', 'creality', 'k2', 'bambu', 'prusa', 'chamber light', 'led', 'monitoring']},
  {id: 'filament-systems', group: 'hardware', icon: 'layers', title: 'Filament systems', text: 'CFS, AMS, MMU, ACE Pro, BoxTurtle and external holders, with their slots.', keys: ['cfs', 'ams', 'mmu', 'ace', 'boxturtle', 'afc', 'slots', 'feeder', 'spool holder']},
  {id: 'cameras', group: 'hardware', icon: 'camera', title: 'Cameras', text: 'Printer cameras and the camera relay.', keys: ['webcam', 'stream', 'relay', 'snapshot']},
  {id: 'ai-providers', group: 'intelligence', icon: 'spark', title: 'AI providers', text: 'ChatGPT plan, Ollama, Anthropic and OpenAI APIs.', keys: ['chatgpt', 'openai', 'claude', 'anthropic', 'ollama', 'api key', 'continue with chatgpt', 'sign in', 'model']},
  {id: 'ai-routing', group: 'intelligence', icon: 'route', title: 'Routing', text: 'Default provider, per-task providers and the fallback order.', keys: ['default provider', 'fallback', 'billed', 'paid', 'task', 'model']},
  {id: 'catalogs', group: 'intelligence', icon: 'db', title: 'Catalogs', text: 'Open Filament Database, SpoolmanDB and your inventory as lookup sources.', keys: ['open filament database', 'spoolmandb', 'lookup', 'specifications']},
  {id: 'ai-usage', group: 'intelligence', icon: 'chart', title: 'Usage', text: 'AI requests, response times, tokens and limits.', keys: ['statistics', 'history', 'response time', 'tokens', 'limits', 'compare']},
  {id: 'labels', group: 'inventory', icon: 'labels', title: 'Labels', text: 'Label sizes, templates and print history.', keys: ['qr', 'template', 'label printer', 'print']},
  {id: 'rfid', group: 'inventory', icon: 'nfc', title: 'RFID and NFC', text: 'Tag reading, association and programming status.', keys: ['nfc', 'rfid', 'tag', 'uid', 'web nfc', 'programming']},
  {id: 'storage-locations', group: 'inventory', icon: 'pin', title: 'Storage locations', text: 'Where your spools are kept.', keys: ['location', 'shelf', 'dry box', 'storage']},
  {id: 'rest-api', group: 'developer', icon: 'code', title: 'REST API', text: 'Interactive documentation, OpenAPI specifications, examples and activity.', keys: ['swagger', 'openapi', 'docs', 'endpoints', 'curl', 'spoolman api', 'activity']},
  {id: 'api-tokens', group: 'developer', icon: 'key', title: 'API tokens', text: 'Scoped tokens for other applications.', keys: ['token', 'bearer', 'scope', 'revoke']},
  {id: 'integrations', group: 'developer', icon: 'link', title: 'Integrations', text: 'Connected applications and how to connect new ones.', keys: ['thingport', 'printventory', 'slicer', 'orcaslicer', 'octoprint', 'spoolman']},
  {id: 'users', group: 'system', icon: 'users', title: 'Users', text: 'Sign-in method and accounts.', keys: ['account', 'password', 'authentik', 'login', 'admin']},
  {id: 'about', group: 'system', icon: 'info', title: 'About', text: 'Exact version, commit, image and database schema of this installation.', keys: ['about', 'version', 'commit', 'build', 'image', 'digest', 'schema', 'deployed']},
  {id: 'updates', group: 'system', icon: 'refresh', title: 'Updates', text: 'Installed version and release channel.', keys: ['version', 'beta', 'stable', 'release']},
  {id: 'backup', group: 'system', icon: 'shield', title: 'Backup and restore', text: 'What to back up and how to restore it.', keys: ['backup', 'restore', 'dump', 'encryption key']},
  {id: 'diagnostics', group: 'system', icon: 'pulse', title: 'Diagnostics', text: 'Database, inventory engine, printers and services.', keys: ['status', 'health', 'database', 'schema']},
];
// Individual settings for search: [section, label].
const ITEMS = [
  ['appearance', 'Theme: System, Light or Dark'], ['general', 'Low-stock threshold'], ['general', 'Sign out'],
  ['printers', 'Add a printer'], ['printers', 'Allow switching the chamber light'], ['printers', 'Pause or resume monitoring'],
  ['filament-systems', 'Declared filament systems'], ['filament-systems', 'Assign spools to slots'],
  ['cameras', 'Camera relay status'], ['ai-providers', 'Continue with ChatGPT'], ['ai-providers', 'Add provider'],
  ['ai-providers', 'Test a provider'], ['ai-routing', 'Default provider'], ['ai-routing', 'Fallback order'],
  ['ai-routing', 'Allow automatic use of a billed provider'], ['ai-usage', 'Compare providers side by side'],
  ['labels', 'Label templates'], ['labels', 'Print history and reprint'], ['rfid', 'Associate a tag with a spool'],
  ['rest-api', 'Printport API documentation (Swagger)'], ['rest-api', 'Spoolman-compatible API documentation'],
  ['rest-api', 'Download OpenAPI specification'], ['api-tokens', 'New API token'], ['api-tokens', 'Revoke a token'],
  ['updates', 'Release channel'], ['updates', 'Check for updates'], ['diagnostics', 'System status'],
];
const ALIASES = {ai: 'ai-providers', administration: 'diagnostics', feeders: 'filament-systems', hub: 'overview'};
const SCOPES = {'inventory:read': 'Read inventory', 'inventory:write': 'Edit inventory', 'usage:manual': 'Record usage', 'printers:read': 'Read printers', 'printers:light': 'Switch the chamber light'};

export function initSettings({$, h, icon, dateText}) {
  const W = {'Content-Type': 'application/json', 'X-Printport-Request': '1'};
  const get = url => fetch(url, {credentials: 'same-origin', cache: 'no-store'}).then(r => r.ok ? r.json() : Promise.reject(new Error(String(r.status))));
  const byId = Object.fromEntries(SECTIONS.map(x => [x.id, x]));
  const groupName = Object.fromEntries(GROUPS);
  let current = 'overview';

  function navLink(sec) {
    return h('a', {href: `#/settings/${sec.id}`, class: 'sws-link', 'data-sec': sec.id, 'aria-current': sec.id === current ? 'page' : null,
      html: icon(sec.icon)}, h('span', {}, sec.title));
  }
  // High-humidity alerts (server-side setting; filament units only, never the printer chamber)
  let envAlert = null;
  async function loadEnvAlerts() {
    const form = $('env-alert-form');
    if (!form) return;
    try {
      const [cfg, now] = await Promise.all([get('/api/printport/v1/environment/settings'), get('/api/printport/v1/environment').catch(() => ({units: []}))]);
      envAlert = cfg;
      $('env-alert-enabled').checked = cfg.enabled; $('env-alert-pct').value = String(cfg.humidity_pct); $('env-alert-min').value = String(cfg.minutes);
      $('env-alert-mode').value = cfg.threshold_mode || 'fixed'; $('env-desiccant-days').value = String(cfg.desiccant_days ?? 30);
      $('env-desiccant-lead').value = String(cfg.reminder_lead_days ?? 3); $('env-desiccant-reminders').checked = cfg.reminders !== false;
      const units = (now.units || []).filter(u => u.capability?.humidity);
      $('env-alert-units').replaceChildren(...(units.length ? [h('p', {class: 'small faint'}, 'Per unit')] : []), ...units.map(u => {
        const o = cfg.units?.[u.unit] || {};
        return h('div', {class: 'field-row env-alert-unit', 'data-unit': u.unit},
          h('label', {class: 'check'}, h('input', {type: 'checkbox', checked: o.enabled !== false, 'aria-label': `Alerts for ${u.name}`}), ` ${u.name}`),
          h('input', {class: 'input', type: 'number', min: 5, max: 95, step: 1, placeholder: `${cfg.humidity_pct} (default)`, value: o.humidity_pct ?? '', 'aria-label': `${u.name} threshold (%)`, title: 'Humidity threshold (%) for this unit'}),
          h('input', {class: 'input', type: 'number', min: 1, max: 365, step: 1, placeholder: `${cfg.desiccant_days ?? 30} d (default)`, value: o.desiccant_days ?? '', 'aria-label': `${u.name} desiccant interval (days)`, title: 'Desiccant interval (days) for this unit'}));
      }));
    } catch (e) { $('env-alert-status').textContent = e.message === '503' ? 'Printer polling is not running.' : 'Could not load the alert settings.'; }
  }
  $('env-alert-form')?.addEventListener('submit', async ev => {
    ev.preventDefault();
    const units = {};
    for (const row of document.querySelectorAll('.env-alert-unit')) {
      const [cb, num, days] = row.querySelectorAll('input');
      units[row.dataset.unit] = {enabled: cb.checked, humidity_pct: num.value === '' ? null : Number(num.value), desiccant_days: days.value === '' ? null : Number(days.value)};
    }
    const body = {...(envAlert || {}), enabled: $('env-alert-enabled').checked, humidity_pct: Number($('env-alert-pct').value), minutes: Number($('env-alert-min').value),
      threshold_mode: $('env-alert-mode').value, desiccant_days: Number($('env-desiccant-days').value), reminder_lead_days: Number($('env-desiccant-lead').value),
      reminders: $('env-desiccant-reminders').checked, units};
    const r = await fetch('/api/printport/v1/environment/settings', {method: 'PUT', credentials: 'same-origin', headers: W, body: JSON.stringify(body)});
    $('env-alert-status').textContent = r.ok ? 'Saved.' : r.status === 403 ? 'Needs an administrator.' : r.status === 422 ? 'Check the values (5–95 %, 0–1440 minutes).' : `Not saved (${r.status}).`;
    if (r.ok) loadEnvAlerts();
  });
  loadEnvAlerts();

  // Storage guidance table (material -> highest recommended RH)
  const guidanceRow = (m = '', v = '') => h('div', {class: 'field-row env-guidance-row'},
    h('input', {class: 'input', maxlength: 20, value: m, placeholder: 'Material, e.g. PETG', 'aria-label': 'Material'}),
    h('input', {class: 'input', type: 'number', min: 5, max: 95, step: 1, value: v, placeholder: '% RH', 'aria-label': `Highest recommended humidity for ${m || 'material'} (%)`}),
    h('button', {class: 'btn sm ghost', type: 'button', 'aria-label': `Remove ${m || 'row'}`, onclick: ev => ev.currentTarget.parentElement.remove()}, 'Remove'));
  let guidanceDefaults = {};
  const fillGuidance = g => $('env-guidance-rows').replaceChildren(...Object.entries(g).sort((a, b) => a[0].localeCompare(b[0])).map(([m, v]) => guidanceRow(m, v)));
  async function loadGuidance() {
    if (!$('env-guidance-form')) return;
    try { const g = await get('/api/printport/v1/environment/guidance'); guidanceDefaults = g.defaults || {}; fillGuidance(g.guidance); }
    catch { $('env-guidance-status').textContent = 'Could not load the guidance.'; }
  }
  $('env-guidance-add')?.addEventListener('click', () => $('env-guidance-rows').append(guidanceRow()));
  $('env-guidance-reset')?.addEventListener('click', () => fillGuidance(guidanceDefaults));
  $('env-guidance-form')?.addEventListener('submit', async ev => {
    ev.preventDefault();
    const guidance = {};
    for (const row of document.querySelectorAll('.env-guidance-row')) {
      const [m, v] = row.querySelectorAll('input');
      if (m.value.trim() && v.value !== '') guidance[m.value.trim().toUpperCase()] = Number(v.value);
    }
    const r = await fetch('/api/printport/v1/environment/guidance', {method: 'PUT', credentials: 'same-origin', headers: W, body: JSON.stringify({guidance})});
    $('env-guidance-status').textContent = r.ok ? 'Saved.' : r.status === 403 ? 'Needs an administrator.' : `Not saved (${r.status}).`;
    if (r.ok) fillGuidance((await r.json()).guidance);
  });
  loadGuidance();

  function renderNav() {
    const list = $('settings-nav-list');
    list.replaceChildren(navLink(byId.overview), ...GROUPS.map(([g, name]) => h('div', {class: 'sws-group'},
      h('h3', {}, name), ...SECTIONS.filter(x => x.group === g).map(navLink))));
    // keep the current section visible inside the independently scrolling navigation
    requestAnimationFrame(() => {
      const nav = $('settings-nav'), link = list.querySelector('[aria-current=page]');
      if (!link || nav.scrollHeight <= nav.clientHeight) return;      // only the nav scrolls, never the page
      const top = link.getBoundingClientRect().top - nav.getBoundingClientRect().top + nav.scrollTop, bottom = top + link.offsetHeight;
      if (top < nav.scrollTop) nav.scrollTop = top - 40;
      else if (bottom > nav.scrollTop + nav.clientHeight) nav.scrollTop = bottom - nav.clientHeight + 40;
    });
  }
  function closePicker() { $('settings-nav').classList.remove('open'); $('settings-picker').setAttribute('aria-expanded', 'false'); }
  $('settings-picker')?.addEventListener('click', () => {
    const open = !$('settings-nav').classList.contains('open');
    $('settings-nav').classList.toggle('open', open); $('settings-picker').setAttribute('aria-expanded', String(open));
    if (open) $('settings-search').focus();
  });
  $('settings-nav-list')?.addEventListener('click', e => { if (e.target.closest('a')) { closePicker(); $('settings-search').value = ''; } });

  // -- search --------------------------------------------------------------------------
  function search(q) {
    q = q.trim().toLowerCase();
    const host = $('settings-results');
    const grid = document.querySelector('#settings-section .settings-grid');
    if (!q) {
      host.hidden = true; grid.hidden = false;
      for (const a of document.querySelectorAll('#settings-nav-list a')) a.hidden = false;   // every link back
      return;
    }
    const terms = q.split(/\s+/);
    const match = text => terms.every(t => text.toLowerCase().includes(t));
    const hits = [];
    for (const x of SECTIONS) if (match([x.title, x.text, ...(x.keys || []), groupName[x.group] || ''].join(' '))) hits.push({sec: x, label: x.title, text: x.text});
    for (const [sec, label] of ITEMS) if (match(label + ' ' + byId[sec].title)) hits.push({sec: byId[sec], label, text: `${groupName[byId[sec].group] || ''} › ${byId[sec].title}`});
    grid.hidden = true; host.hidden = false;
    host.replaceChildren(h('p', {class: 'small muted'}, hits.length ? `${hits.length} result${hits.length === 1 ? '' : 's'} for “${q}”` : `Nothing matches “${q}”.`),
      ...hits.slice(0, 30).map(x => h('a', {class: 'card sws-hit', href: `#/settings/${x.sec.id}`, html: icon(x.sec.icon)},
        h('span', {}, h('strong', {}, x.label), h('small', {class: 'muted'}, x.text)))));
    for (const a of document.querySelectorAll('#settings-nav-list a')) a.hidden = !hits.some(x => x.sec.id === a.dataset.sec);
  }
  $('settings-search')?.addEventListener('input', e => search(e.target.value));
  $('settings-search')?.addEventListener('keydown', e => {
    if (e.key === 'Enter') { const first = document.querySelector('#settings-results a'); if (first) { location.hash = first.getAttribute('href'); e.target.value = ''; search(''); closePicker(); } }
    if (e.key === 'Escape') { e.target.value = ''; search(''); closePicker(); }
  });
  document.addEventListener('keydown', e => {
    if (e.key === '/' && location.hash.startsWith('#/settings') && !e.target.closest('input,textarea,select,[contenteditable]')) { e.preventDefault(); $('settings-search').focus(); }
  });

  function show(rest, loaders) {
    const raw = rest[0] || 'overview';
    const id = byId[raw] ? raw : byId[ALIASES[raw]] ? ALIASES[raw] : 'overview';
    current = id;
    const sec = byId[id];
    renderNav(); search($('settings-search').value || '');
    $('settings-crumb').textContent = sec.title;
    $('settings-crumb-group').textContent = groupName[sec.group] || 'Settings';
    $('settings-crumb-group').parentElement.hidden = id === 'overview';
    $('settings-desc').textContent = sec.text;
    $('settings-picker-group').textContent = groupName[sec.group] ? groupName[sec.group] + ' › ' : '';
    $('settings-picker-title').textContent = sec.title;
    for (const card of document.querySelectorAll('#settings-section [data-section]')) card.hidden = !card.dataset.section.split(' ').includes(id);
    if (id === 'overview') { hubStatus(); quickLinks(); }
    if (id === 'diagnostics') { loaders.status(); hubStatus(); }
    if (['ai-providers', 'ai-routing', 'ai-usage'].includes(id)) loaders.ai();
    if (['about', 'updates', 'users', 'general'].includes(id)) loaders.system();
    if (id === 'catalogs') catalogs();
    if (id === 'api-tokens') tokens();
    if (id === 'integrations') { integrations(); integrationGuide(); }
    if (id === 'printers' || id === 'filament-systems' || id === 'cameras') hardware(id);
    if (id === 'labels') labelsInfo();
    if (id === 'rfid') rfidInfo();
    if (id === 'storage-locations') locations();
    if (id === 'rest-api') developer();
    if (id === 'users') users();
    if (id === 'backup') backup();
    $('settings-section').querySelector('.sws-head')?.scrollIntoView?.({block: 'nearest'});
  }
  function quickLinks() {
    const pick = ['ai-providers', 'ai-routing', 'printers', 'api-tokens', 'rest-api', 'appearance', 'updates', 'backup'];
    $('settings-quick').replaceChildren(...pick.map(id => byId[id]).map(x => h('a', {class: 'quick-link', href: `#/settings/${x.id}`, html: icon(x.icon)},
      h('span', {}, h('strong', {}, x.title), h('small', {class: 'muted'}, x.text)))),
      h('a', {class: 'quick-link', href: '#/welcome', html: icon('spark')},
        h('span', {}, h('strong', {}, 'Setup guide'), h('small', {class: 'muted'}, 'Access, printer, AI and inventory, step by step'))));
  }
  async function hubStatus() {
    const [printers, status, ai, ready] = await Promise.allSettled([get('/api/printport/v1/printers'), get('/api/printport/v1/status'), get('/api/ai/providers'), get('/readyz')]);
    const ok = r => r.status === 'fulfilled' ? r.value : null;
    const ps = ok(printers) || [], snap = ok(status)?.printers || {};
    const online = ps.filter(p => p.enabled && snap[p.id]?.observation && !snap[p.id]?.error).length;
    const feeders = Object.values(snap).reduce((n, s) => n + (s.observation?.feeders || []).length, 0);
    const providers = ok(ai)?.providers || [];
    const prov = providers.find(p => p.enabled);
    const provOk = prov?.last_test?.ok;
    const row = (good, label, value, cls = '') => h('li', {}, h('span', {class: 'st-dot ' + (good === null ? 'unknown' : good ? 'ok' : 'bad'), html: good ? icon('check') : good === null ? '' : icon('x')}), h('span', {class: 'grow'}, label), h('strong', {class: cls}, value));
    $('hub-status').replaceChildren(
      row(ps.length ? online > 0 : null, 'Printers Connected', `${online}/${ps.length}`),
      row(feeders ? true : null, 'Filament Systems', String(feeders)),
      row(prov ? (provOk === undefined ? null : provOk) : null, prov ? `AI Provider (${prov.name})` : 'AI Provider', prov ? (provOk ? 'Online' : provOk === false ? 'Failed test' : 'Not tested') : 'None', provOk ? 'ok-text' : ''),
      row(ok(ready)?.ready ?? null, 'Database', ok(ready)?.ready ? 'Ready' : 'Unavailable'),
      ...(() => { const cam = ok(ready)?.camera_relay; if (!cam || cam === 'off') return [];
        return [row(cam === 'ok' ? true : cam === 'down' ? false : null, 'Camera relay', cam === 'ok' ? 'Running' : cam === 'down' ? 'Unreachable' : 'Checking', cam === 'ok' ? 'ok-text' : '')]; })());
    $('hub-version').textContent = ok(ready)?.version ? `v${ok(ready).version}` : '';
  }
  async function catalogs() {
    try {
      const c = (await get('/api/catalog/status')).catalogs;
      $('catalog-status').replaceChildren(h('dl', {class: 'kv'}, c.flatMap(x => [h('dt', {}, x.name), h('dd', {},
        x.loaded ? h('span', {class: 'pill ok'}, x.records ? `${x.records.toLocaleString()} records` : 'Loaded') : h('span', {class: 'pill plain'}, 'Loaded on first use'),
        ' ', h('span', {class: 'small muted'}, x.used_for + (x.license ? ` · ${x.license} licence` : '')))])),
        h('p', {class: 'small faint', style: 'margin-top:8px'}, 'Lookup order: your own inventory and barcodes, then Open Filament Database, then SpoolmanDB. Catalog data is cached in memory for an hour and never written into your inventory without your review.'));
    } catch { $('catalog-status').replaceChildren(h('p', {class: 'small muted'}, 'Catalog status unavailable.')); }
  }
  async function integrations() {
    const [inv, toks] = await Promise.allSettled([get('/api/inventory/status'), get('/api/tokens')]);
    const is = inv.status === 'fulfilled' ? inv.value : {};
    const used = (toks.status === 'fulfilled' ? toks.value.tokens : []).filter(t => !t.revoked_at && t.last_used_at);
    $('integration-status').replaceChildren(...[
      ['Spoolman-compatible API', is.record === 'printport' ? 'Served by Printport at /api/v1' : 'Spoolman (before cutover)'],
      ['Applications using tokens', used.length ? used.map(t => `${t.name} (${new Date(t.last_used_at * 1000).toLocaleDateString()})`).join(', ') : 'None yet'],
      ['Slicers', 'Profiles export OrcaSlicer and Creality Print filament presets (Profiles page)'],
    ].flatMap(([k, v]) => [h('dt', {}, k), h('dd', {}, v)]));
  }
  async function tokens() {
    const host = $('token-list');
    let list = [];
    try { list = (await get('/api/tokens')).tokens; } catch (e) { host.replaceChildren(h('p', {class: 'small muted'}, 'Tokens unavailable.')); return; }
    host.replaceChildren(list.length ? h('ul', {class: 'token-list'}, list.map(t => h('li', {class: t.revoked_at ? 'revoked' : ''},
      h('span', {class: 'grow'}, h('strong', {}, t.name), h('small', {class: 'muted'}, ` ${(t.scopes || []).map(s => SCOPES[s] || s).join(', ')} · created ${dateText(t.created_at)}${t.last_used_at ? ' · last used ' + dateText(t.last_used_at) : ' · never used'}${t.expires_at ? ' · expires ' + dateText(t.expires_at) : ''}`)),
      t.revoked_at ? h('span', {class: 'pill plain'}, 'Revoked') : h('button', {class: 'btn sm ghost', type: 'button', onclick: async () => {
        if (!confirm(`Revoke "${t.name}"? Applications using it stop working.`)) return;
        await fetch(`/api/tokens/${encodeURIComponent(t.id)}`, {method: 'DELETE', headers: W}); tokens();
      }}, 'Revoke')))) : h('p', {class: 'small muted'}, 'No tokens yet.'));
  }
  function newToken() {
    const dlg = $('token-dialog') || document.body.appendChild(h('dialog', {id: 'token-dialog', class: 'cal-dialog', 'aria-labelledby': 'tok-title'}));
    const name = h('input', {class: 'input', id: 'tok-name', maxlength: 80, placeholder: 'e.g. Thingport'});
    const boxes = Object.entries(SCOPES).map(([k, v]) => h('label', {class: 'check'}, h('input', {type: 'checkbox', value: k, checked: k === 'inventory:read'}), ' ', v));
    const ttl = h('select', {class: 'input', id: 'tok-ttl'}, [['', 'Never expires'], ['30', '30 days'], ['365', '1 year']].map(([v, t]) => h('option', {value: v}, t)));
    const out = h('div', {});
    const status = h('p', {class: 'status-line', role: 'status'});
    const create = h('button', {class: 'btn primary', type: 'button', onclick: async () => {
      const scopes = boxes.map(b => b.querySelector('input')).filter(i => i.checked).map(i => i.value);
      const r = await fetch('/api/tokens', {method: 'POST', headers: W, body: JSON.stringify({name: name.value.trim(), scopes, ttl_days: ttl.value ? Number(ttl.value) : null})});
      const d = await r.json().catch(() => ({}));
      if (!r.ok) { status.textContent = typeof d.detail === 'string' ? d.detail : 'Not created'; return; }
      create.disabled = true;
      const field = h('input', {class: 'input mono', readonly: true, value: d.token, 'aria-label': 'New token'});
      out.replaceChildren(h('div', {class: 'notice warn', style: 'margin-top:10px'}, h('span', {html: icon('alert')}), h('span', {}, 'Copy this token now. It is not shown again.')), field,
        h('button', {class: 'btn sm', type: 'button', style: 'margin-top:8px', onclick: async () => { status.textContent = await copyText(d.token, field) ? 'Copied.' : 'Copy was blocked: the token is selected, press Ctrl+C (or ⌘C).'; }}, 'Copy'));
      field.select(); tokens();
    }}, 'Create token');
    dlg.replaceChildren(h('div', {class: 'cal-body'}, h('div', {class: 'card-head'}, h('h2', {id: 'tok-title'}, 'New API token'), h('span', {class: 'grow'}), h('button', {class: 'icon-btn', type: 'button', 'aria-label': 'Close', onclick: () => dlg.close(), html: icon('x')})),
      h('div', {class: 'field'}, h('label', {for: 'tok-name'}, 'Name'), name), h('fieldset', {class: 'scopes'}, h('legend', {}, 'Allowed'), boxes),
      h('div', {class: 'field'}, h('label', {for: 'tok-ttl'}, 'Expiry'), ttl), out, h('div', {class: 'edit-actions'}, create, h('button', {class: 'btn ghost', type: 'button', onclick: () => dlg.close()}, 'Close')), status));
    dlg.showModal(); name.focus();
  }
  // -- hardware: printers, filament systems and cameras -------------------------------------------
  const KIND = {'creality-cfs': 'Creality CFS', 'bambu-ams': 'Bambu AMS', 'bambu-ams-2-pro': 'AMS 2 Pro', 'bambu-ams-lite': 'AMS Lite', 'bambu-ams-ht': 'AMS HT',
    'anycubic-ace': 'Anycubic ACE Pro', 'prusa-mmu3': 'Prusa MMU3', 'happy-hare': 'Happy Hare MMU', afc: 'BoxTurtle / AFC', external: 'External spool holder', 'external-holder': 'Spool holder'};
  const pill = (cls, text) => h('span', {class: 'pill ' + cls}, text);
  async function hardware(id) {
    const host = $({printers: 'ws-printers', 'filament-systems': 'ws-feeders', cameras: 'ws-cameras'}[id]);
    let printers, snap, adapters, relay;
    try {
      [printers, snap, adapters, relay] = await Promise.all([get('/api/printport/v1/printers'), get('/api/printport/v1/status').then(d => d.printers || {}),
        get('/api/printport/v1/adapters'), get('/api/system/camera-relay').catch(() => null)]);
    } catch (e) { host.replaceChildren(h('p', {class: 'small muted'}, `Printer information unavailable (${e.message}).`)); return; }
    if (!printers.length) { host.replaceChildren(h('div', {class: 'empty-row'}, h('p', {class: 'muted'}, 'No printer yet.'), h('a', {class: 'btn sm primary', href: '#/printers/add'}, 'Add printer'))); return; }
    const support = Object.fromEntries((adapters.adapters || adapters || []).map(a => [a.kind, a.support || {}]));
    const conn = p => { const s = snap[p.id]; return !p.enabled ? pill('plain', 'Paused') : s?.error ? pill('bad', 'Offline') : s?.observation ? pill('ok', 'Online') : pill('plain', 'Waiting'); };
    if (id === 'printers') {
      host.replaceChildren(h('div', {class: 'ws-table'}, ...printers.map(p => {
        const cfg = typeof p.config === 'object' && p.config ? p.config : {};
        const light = support[p.adapter]?.chamber_light;
        const lightOk = light && light !== 'unsupported';
        const status = h('span', {class: 'small muted', role: 'status'});
        const toggle = lightOk ? h('label', {class: 'check-row small'}, h('input', {type: 'checkbox', checked: !!cfg.light_control, onchange: async e => {
          status.textContent = 'Saving…';
          const r = await fetch(`/api/printport/v1/printers/${encodeURIComponent(p.id)}`, {method: 'PATCH', headers: W, body: JSON.stringify({light_control: e.target.checked})});
          status.textContent = r.ok ? 'Saved' : 'Not saved'; if (!r.ok) e.target.checked = !e.target.checked;
        }}), ' Chamber light switch on Live') : h('span', {class: 'small faint'}, 'No supported printer controls');
        return h('div', {class: 'ws-row'}, h('span', {class: 'ws-ico', html: icon('printer')}),
          h('div', {class: 'grow'}, h('strong', {}, p.name), ' ', conn(p), h('div', {class: 'small muted'}, [[p.manufacturer, p.model].filter(Boolean).join(' '), p.adapter, (p.address || '').replace(/^https?:\/\//, '')].filter(Boolean).join(' · '))),
          h('div', {class: 'ws-row-side'}, toggle, status), h('a', {class: 'btn sm ghost', href: `#/printers/${encodeURIComponent(p.id)}`}, 'Open'));
      })), h('p', {class: 'small faint'}, 'Printport reads from printers. The chamber light is the only command it can send, and only where you allow it here. Other printer commands, RFID programming and automatic deductions stay disabled.'));
    } else if (id === 'filament-systems') {
      const rows = [];
      for (const p of printers) for (const u of snap[p.id]?.observation?.feeders || []) rows.push(h('div', {class: 'ws-row'}, h('span', {class: 'ws-ico', html: icon('layers')}),
        h('div', {class: 'grow'}, h('strong', {}, u.name || KIND[u.kind] || u.kind), ' ', u.reported === false ? pill('plain', 'Declared') : u.connected === false ? pill('bad', 'Disconnected') : pill('ok', 'Reported'),
          h('div', {class: 'small muted'}, `${KIND[u.kind] || u.kind} · ${(u.slots || []).length} slot${(u.slots || []).length === 1 ? '' : 's'} · on ${p.name}`)),
        h('a', {class: 'btn sm ghost', href: `#/printers/${encodeURIComponent(p.id)}`}, 'Slots and spools')));
      host.replaceChildren(rows.length ? h('div', {class: 'ws-table'}, ...rows) : h('p', {class: 'small muted'}, 'No filament system reported yet.'),
        h('p', {class: 'small faint'}, 'Systems the printer reports appear automatically. Ones it cannot report (MMU3 on PrusaLink, external holders) can be declared on the printer page.'));
    } else {
      const relayText = {ok: 'Running', down: 'Unreachable', off: 'Not configured'}[relay?.status] || (relay ? 'Checking' : 'Unknown');
      host.replaceChildren(h('dl', {class: 'kv'}, h('dt', {}, 'Camera relay'), h('dd', {}, relayText)),
        h('div', {class: 'ws-table'}, ...printers.map(p => {
          const cam = (p.config && typeof p.config === 'object' ? p.config.camera : null) || {mode: 'none'};
          const text = {none: 'No camera', relay: 'Through the camera relay', snapshot: 'Snapshot URL on the printer', mjpeg: 'MJPEG stream on the printer'}[cam.mode] || cam.mode;
          return h('div', {class: 'ws-row'}, h('span', {class: 'ws-ico', html: icon('camera')}), h('div', {class: 'grow'}, h('strong', {}, p.name), h('div', {class: 'small muted'}, text)),
            h('a', {class: 'btn sm ghost', href: `#/printers/${encodeURIComponent(p.id)}`}, 'Camera settings'));
        })), h('p', {class: 'small faint'}, 'The Live camera stays off until you show it, and nothing is recorded.'));
    }
  }

  function labelsInfo() {
    $('ws-labels').replaceChildren(h('div', {class: 'quick-links'},
      ...[['#/labels', 'brush', 'Label designer', 'Sizes, fields, styles and QR codes'], ['#/labels/batch', 'layers', 'Batch print', 'Labels for several spools at once'],
        ['#/labels/history', 'history', 'Print history', 'Reprint earlier labels'], ['#/labels/tags', 'nfc', 'Tags', 'Identify and associate RFID/NFC tags']]
        .map(([href, ic, t, d]) => h('a', {class: 'quick-link', href, html: icon(ic)}, h('span', {}, h('strong', {}, t), h('small', {class: 'muted'}, d))))),
      h('p', {class: 'small faint'}, 'Labels print through your browser to any printer, including thermal label printers. QR codes link to the spool in Printport.'));
  }
  function rfidInfo() {
    const nfc = 'NDEFReader' in window;
    $('ws-rfid').replaceChildren(h('dl', {class: 'kv'},
      h('dt', {}, 'This browser'), h('dd', {}, nfc ? pill('ok', 'Web NFC available') : pill('plain', 'No Web NFC'), ' ', h('span', {class: 'small muted'}, nfc ? 'Tap a tag on the Tags page to identify it.' : 'Use Android Chrome, or a USB reader that types the UID.')),
      h('dt', {}, 'Reading and association'), h('dd', {}, 'Identify a tag by UID or QR and link it to a spool. A UID already linked to another spool needs your confirmation before it moves.'),
      h('dt', {}, 'Printer tag data'), h('dd', {}, 'Printport shows when a printer reports RFID data for a slot (for example Creality CFS tags) and uses it only as printer information.'),
      h('dt', {}, 'Programming tags'), h('dd', {}, pill('plain', 'Disabled'), ' ', h('span', {class: 'small muted'}, 'Writing to RFID tags stays off until you approve it.'))),
      h('a', {class: 'btn sm', href: '#/labels/tags', style: 'margin-top:10px'}, 'Open tags'));
  }
  async function locations() {
    const host = $('ws-locations');
    try {
      const [locs, spools] = await Promise.all([get('/api/v1/location'), get('/api/v1/spool?allow_archived=false')]);
      const count = new Map();
      for (const sp of spools) { const k = sp.location || ''; count.set(k, (count.get(k) || 0) + 1); }
      const names = [...new Set([...(locs || []), ...[...count.keys()].filter(Boolean)])].sort((a, b) => a.localeCompare(b));
      host.replaceChildren(names.length ? h('div', {class: 'ws-table'}, ...names.map(n => h('div', {class: 'ws-row'}, h('span', {class: 'ws-ico', html: icon('pin')}),
        h('div', {class: 'grow'}, h('strong', {}, n)), h('span', {class: 'small muted'}, `${count.get(n) || 0} spool${count.get(n) === 1 ? '' : 's'}`)))) : h('p', {class: 'small muted'}, 'No storage locations yet.'),
        count.get('') ? h('p', {class: 'small muted'}, `${count.get('')} spool${count.get('') === 1 ? ' has' : 's have'} no location.`) :'',
        h('p', {class: 'small faint'}, 'Set a spool\'s location when you add or edit it. Spools loaded in a printer slot show the slot on Live and Inventory.'));
    } catch (e) { host.replaceChildren(h('p', {class: 'small muted'}, `Locations unavailable (${e.message}).`)); }
  }

  // -- developer center ---------------------------------------------------------------------------
  const METHOD = {GET: 'm-get', POST: 'm-post', PUT: 'm-put', PATCH: 'm-patch', DELETE: 'm-delete'};
  async function developer() {
    let d;
    try { d = await get('/api/developer/info'); } catch (e) { $('ws-apis').replaceChildren(h('p', {class: 'small muted'}, `Developer information unavailable (${e.message}).`)); return; }
    const origin = location.origin;
    $('ws-apis').replaceChildren(h('div', {class: 'api-cards'}, ...Object.entries(d.apis).map(([key, a]) => h('div', {class: 'api-card'},
      h('div', {class: 'api-card-head', html: icon(key === 'native' ? 'printer' : key === 'app' ? 'settings' : 'inventory')}, h('strong', {}, a.title), a.error ? pill('bad', a.error) : pill('ok', `${a.count} endpoints`)),
      h('p', {class: 'small muted'}, a.about),
      h('dl', {class: 'kv'}, h('dt', {}, 'Base URL'), h('dd', {class: 'mono small'}, origin + a.base), h('dt', {}, 'API version'), h('dd', {}, a.version || '—'),
        h('dt', {}, 'OpenAPI'), h('dd', {}, a.openapi || '—')),
      h('div', {class: 'api-actions'}, h('a', {class: 'btn sm primary', href: a.docs, target: '_blank', rel: 'noopener', html: icon('ext')}, 'Interactive docs'),
        h('a', {class: 'btn sm', href: a.spec, download: `${{native: 'printport', app: 'printport-application'}[key] || 'spoolman-compatible'}-openapi.json`, html: icon('save')}, 'OpenAPI JSON'))))),
      h('dl', {class: 'kv', style: 'margin-top:14px'}, h('dt', {}, 'Printport version'), h('dd', {}, d.printport_version || '—'),
        h('dt', {}, 'Browser sessions'), h('dd', {}, d.authentication.browser), h('dt', {}, 'Applications'), h('dd', {}, d.authentication.tokens),
        h('dt', {}, 'Not available through any API'), h('dd', {}, d.gated.join(' · '))),
      h('details', {style: 'margin-top:8px'}, h('summary', {}, 'Token scopes'), h('dl', {class: 'kv'}, ...Object.entries(d.scopes).flatMap(([k, v]) => [h('dt', {class: 'mono small'}, k), h('dd', {}, v)]))));
    const ops = Object.entries(d.apis).flatMap(([key, a]) => (a.operations || []).map(o => ({...o, api: key, base: a.base, docs: a.docs})));
    const draw = q => {
      q = (q || '').toLowerCase();
      const list = ops.filter(o => !q || `${o.method} ${o.base}${o.path} ${o.summary} ${o.tag} ${o.scope || ''}`.toLowerCase().includes(q));
      const row = o => h('a', {class: 'endpoint', href: `${o.docs}#/${encodeURIComponent(o.tag)}/${o.operation_id || ''}`, target: '_blank', rel: 'noopener'},
        h('span', {class: 'method ' + (METHOD[o.method] || '')}, o.method), h('code', {}, o.path), h('span', {class: 'small muted grow'}, o.summary),
        h('span', {class: 'small ' + (o.scope ? 'mono' : 'faint')}, o.scope || 'session only'));
      const groups = [];
      for (const [key, a] of Object.entries(d.apis)) {
        const mine = list.filter(o => o.api === key);
        if (!mine.length) continue;
        const tags = [...new Set(mine.map(o => o.tag))];
        groups.push(h('h3', {class: 'sub'}, `${a.title} `, h('span', {class: 'small muted mono'}, a.base)),
          ...tags.map(t => { const items = mine.filter(o => o.tag === t);
            return h('details', {class: 'endpoint-group', open: q ? true : null}, h('summary', {}, h('strong', {}, t[0].toUpperCase() + t.slice(1)), h('span', {class: 'small muted'}, ` ${items.length} endpoint${items.length === 1 ? '' : 's'}`)),
              h('div', {class: 'endpoint-list'}, ...items.map(row))); }));
      }
      $('ws-endpoints').replaceChildren(h('p', {class: 'small muted'}, `${list.length} of ${ops.length} endpoints, generated from the running server. Open a group, or filter by path, method, scope or description.`), ...groups);
    };
    draw($('ws-endpoint-filter').value);
    $('ws-endpoint-filter').oninput = e => draw(e.target.value);
    const ex = (title, cmd) => h('div', {class: 'example'}, h('div', {class: 'example-head'}, h('strong', {}, title), h('button', {class: 'btn sm ghost', type: 'button', onclick: async e => { const b = e.currentTarget; b.textContent = await copyText(cmd) ? 'Copied' : 'Select and copy'; setTimeout(() => { b.textContent = 'Copy'; }, 2500); }}, 'Copy')), h('pre', {class: 'mono small'}, cmd));
    $('ws-examples').replaceChildren(h('p', {class: 'small muted'}, 'Replace $PRINTPORT_TOKEN with a token from API tokens. Tokens are never shown here.'),
      ex('List spools (Spoolman-compatible, scope inventory:read)', `curl -H "Authorization: Bearer $PRINTPORT_TOKEN" \\\n  ${origin}/api/v1/spool`),
      ex('Printers and their status (scope printers:read)', `curl -H "Authorization: Bearer $PRINTPORT_TOKEN" \\\n  ${origin}/api/printport/v1/printers`),
      ex('Filament systems and slots (scope printers:read)', `curl -H "Authorization: Bearer $PRINTPORT_TOKEN" \\\n  ${origin}/api/printport/v1/feeders`),
      ex('Switch the chamber light on (scope printers:light)', `curl -X PUT -H "Authorization: Bearer $PRINTPORT_TOKEN" \\\n  -H "Content-Type: application/json" -d '{"on": true}' \\\n  ${origin}/api/printport/v1/printers/PRINTER_ID/light`),
      ex('Record manual usage (scope usage:manual; applied only by an administrator)', `curl -X POST -H "Authorization: Bearer $PRINTPORT_TOKEN" \\\n  -H "Content-Type: application/json" -d '{"event_uid": "my-tool-0001", "spool_id": 12, "weight_g": 18.5, "kind": "manual"}' \\\n  ${origin}/api/printport/v1/usage`));
    activity(d.activity);
  }
  function activity(a) {
    const ago = t => { const s = Math.max(0, Date.now() / 1000 - t); return s < 60 ? `${Math.round(s)} s ago` : s < 3600 ? `${Math.round(s / 60)} min ago` : `${Math.round(s / 3600)} h ago`; };
    const totals = Object.entries(a.totals || {}).map(([api, t]) => `${{native: 'Printport API', app: 'Application API'}[api] || 'Spoolman-compatible API'}: ${t.ok} ok, ${t.client_error} refused or invalid, ${t.server_error} failed`);
    $('ws-activity').replaceChildren(h('p', {class: 'small muted'}, `Since ${new Date(a.since * 1000).toLocaleString()} (kept in memory; restarts clear it). ${totals.join(' · ') || 'No API requests yet.'}`),
      a.recent?.length ? h('table', {class: 'spool-table compact'}, h('thead', {}, h('tr', {}, ...['When', 'Request', 'Status', 'Time', 'Client'].map(x => h('th', {}, x)))),
        h('tbody', {}, a.recent.map(r => h('tr', {}, h('td', {class: 'small'}, ago(r.at)), h('td', {}, h('span', {class: 'method ' + (METHOD[r.method] || '')}, r.method), ' ', h('code', {class: 'small'}, r.path)),
          h('td', {}, pill(r.status < 400 ? 'ok' : r.status < 500 ? 'warn' : 'bad', String(r.status))), h('td', {class: 'small'}, `${r.ms} ms`), h('td', {class: 'small'}, r.client))))) : '');
  }
  $('ws-activity-refresh')?.addEventListener('click', async () => { try { activity((await get('/api/developer/info')).activity); } catch {} });
  function integrationGuide() {
    const origin = location.origin;
    $('ws-integration-guide').replaceChildren(h('dl', {class: 'kv'},
      h('dt', {}, 'Spoolman clients'), h('dd', {}, 'Tools that speak Spoolman (Thingport, Printventory, slicer and printer plugins) use ', h('code', {}, origin + '/api/v1'), ' with a token that has inventory:read, plus inventory:write if they edit spools. Clients that cannot send a bearer token cannot connect.'),
      h('dt', {}, 'Printer data'), h('dd', {}, 'Dashboards and home automation read ', h('code', {}, origin + '/api/printport/v1'), ' with printers:read.'),
      h('dt', {}, 'Usage from other tools'), h('dd', {}, 'Tools may propose usage with usage:manual. Proposed usage is applied only by an administrator in Printport; automatic deductions stay disabled.'),
      h('dt', {}, 'Slicers'), h('dd', {}, 'Export OrcaSlicer and Creality Print filament presets from Profiles.')),
      h('a', {class: 'btn sm', href: '#/settings/api-tokens', style: 'margin-top:10px'}, 'Create a token'));
  }
  let st_showAll = false, st_msg = ['', false];
  async function users() {
    const host = $('ws-users');
    const post = async (url, body) => {
      const r = await fetch(url, {method: 'POST', credentials: 'same-origin', headers: {'Content-Type': 'application/json', 'X-Printport-Request': '1'}, body: JSON.stringify(body || {})});
      const d = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(typeof d.detail === 'string' ? d.detail : `Request failed (${r.status})`);
      return d;
    };
    const when = t => t ? new Date(t * 1000).toLocaleString() : 'never';
    // the message survives the re-render that follows most actions
    const msg = h('p', {class: 'small ' + (st_msg[1] ? 'bad-text' : 'muted'), role: 'status'}, st_msg[0]);
    st_msg = ['', false];
    const say = (t, bad) => { st_msg = [t, bad]; msg.textContent = t; msg.className = 'small ' + (bad ? 'bad-text' : 'muted'); };
    let s;
    try { s = await get('/api/auth/session'); } catch (e) { host.replaceChildren(h('p', {class: 'small muted'}, `Account information unavailable (${e.message}).`)); return; }
    const head = h('dl', {class: 'kv'},
      h('dt', {}, 'Sign-in'), h('dd', {}, s.mode === 'local' ? 'Printport accounts (local)' : s.mode === 'authentik' ? 'Authentik single sign-on (optional integration)' : s.mode),
      s.user ? h('dt', {}, 'Signed in as') : null, s.user ? h('dd', {}, s.user.name) : null,
      h('dt', {}, 'Permissions'), h('dd', {}, 'Every account is an administrator. Other applications use API tokens with only the scopes they need (Settings → API tokens).'));
    if (s.mode === 'none') {
      const lockState = s.admin_lock
        ? h('p', {class: 'small'}, h('span', {class: 'pill ok'}, 'Administrator lock on'),
            s.unlocked ? ` Unlocked as ${s.unlocked_as} in this browser for up to 15 minutes. ` : ' API tokens, stored credentials, ChatGPT sign-in, AI routing and the update channel ask for an administrator password first. ',
            s.unlocked ? h('button', {class: 'btn sm', type: 'button', onclick: async () => {
              await fetch('/api/auth/lock', {method: 'POST', credentials: 'same-origin', headers: {'Content-Type': 'application/json', 'X-Printport-Request': '1'}, body: '{}'}); users(); }}, 'Lock now') : null)
        : h('p', {class: 'small'}, h('span', {class: 'pill plain'}, 'Administrator lock off'),
            ' Everyone on the approved networks can also change credentials, tokens and AI billing. To protect those, create an administrator on the server: ', h('code', {}, 'printport-admin create-admin <name>'), '.');
      host.replaceChildren(h('dl', {class: 'kv'},
        h('dt', {}, 'Sign-in'), h('dd', {}, 'None: no-login mode. Printport opens directly, without accounts or passwords.'),
        h('dt', {}, 'Who can open it'), h('dd', {}, 'Only browsers on the approved networks (Settings → System → About). Keep the address off the public internet.'),
        h('dt', {}, 'External tools'), h('dd', {}, 'Use API tokens with only the scopes they need (Settings → API tokens).')),
        lockState);
      return;
    }
    if (s.mode !== 'local') {
      host.replaceChildren(head, h('p', {class: 'small muted'}, 'Accounts and access are managed in Authentik for this installation. Printport’s own accounts take over once the sign-in method is switched to local.'));
      return;
    }
    let list = [], sessions = [], mfaSt = {}, policy = {}, hist = [];
    try { [list, sessions, mfaSt, policy, hist] = await Promise.all([get('/api/auth/users').then(d => d.users), get('/api/auth/sessions').then(d => d.sessions),
      get('/api/auth/mfa'), get('/api/auth/policy'), get('/api/auth/history?limit=30').then(d => d.events)]); }
    catch (e) { host.replaceChildren(head, h('p', {class: 'small bad-text'}, `Accounts unavailable (${e.message}).`)); return; }
    const pw = (id, label, ac) => h('input', {class: 'input', id, type: 'password', autocomplete: ac, minlength: 12, maxlength: 256, 'aria-label': label, placeholder: label});
    const act = (label, fn, cls = 'btn sm') => h('button', {type: 'button', class: cls, onclick: async e => {
      e.target.disabled = true;
      try { await fn(); } catch (err) { say(err.message, true); } finally { e.target.disabled = false; }
    }}, label);
    const table = h('div', {class: 'table-wrap'}, h('table', {class: 'spool-table compact stack-sm'},
      h('thead', {}, h('tr', {}, ['Account', 'Status', 'Two-factor', 'Last sign-in', 'Active sessions', ''].map(t => h('th', {scope: 'col'}, t)))),
      h('tbody', {}, list.map(u => h('tr', {},
        h('td', {'data-label': 'Account'}, h('strong', {}, u.username), u.me ? h('span', {class: 'faint'}, ' (you)') : null),
        h('td', {'data-label': 'Status'}, h('span', {class: 'pill ' + (u.disabled ? 'plain' : 'ok')}, u.disabled ? 'Disabled' : 'Active')),
        h('td', {'data-label': 'Two-factor'}, h('span', {class: 'pill ' + (u.mfa ? 'ok' : policy.require_mfa ? 'warn' : 'plain')}, u.mfa ? 'On' : policy.require_mfa ? 'Required · not set up' : 'Off')),
        h('td', {'data-label': 'Last sign-in', class: 'small'}, when(u.last_login_at)),
        h('td', {'data-label': 'Active sessions'}, String(u.sessions)),
        h('td', {class: 'row-actions'}, u.me ? null : [
          act(u.disabled ? 'Enable' : 'Disable', async () => {
            if (!u.disabled && !confirm(`Disable ${u.username}? Their sessions end now.`)) return;
            await post(`/api/auth/users/${u.id}/${u.disabled ? 'enable' : 'disable'}`); say(`${u.username} ${u.disabled ? 'enabled' : 'disabled'}.`); users();
          }),
          act('Reset password', async () => {
            const p = prompt(`New password for ${u.username} (at least 12 characters). Their sessions end now.`);
            if (!p) return;
            await post(`/api/auth/users/${u.id}/password`, {password: p}); say(`Password for ${u.username} changed; they were signed out.`); users();
          }),
          u.mfa ? act('Reset two-factor', async () => {
            if (!confirm(`Remove two-factor authentication for ${u.username}? Use this when they lost their phone and recovery codes, after confirming who is asking. Their sessions end now${policy.require_mfa ? ' and they must set it up again at the next sign-in' : ''}.`)) return;
            await post(`/api/auth/users/${u.id}/mfa-reset`); say(`Two-factor removed for ${u.username}; they were signed out.`); users();
          }) : null,
          u.sessions ? act('Sign out everywhere', async () => { const d = await post(`/api/auth/users/${u.id}/sign-out`); say(`${d.revoked} session(s) ended.`); users(); }) : null,
        ].filter(Boolean)))))));
    const nu = h('input', {class: 'input', id: 'nu-name', autocomplete: 'off', maxlength: 64, placeholder: 'User name', 'aria-label': 'New user name'});
    const np = pw('nu-pass', 'Password (12+ characters)', 'new-password');
    const addForm = h('form', {class: 'inline-form', onsubmit: async e => {
      e.preventDefault();
      try { await post('/api/auth/users', {username: nu.value, password: np.value}); say(`Administrator ${nu.value.trim()} created.`); users(); }
      catch (err) { say(err.message, true); }
    }}, nu, np, h('button', {class: 'btn sm primary', type: 'submit'}, 'Add administrator'));
    const cpc = s.user?.mfa ? h('input', {class: 'input mono', id: 'cp-code', inputmode: 'numeric', autocomplete: 'one-time-code', maxlength: 24, placeholder: 'Two-factor code', 'aria-label': 'Two-factor code'}) : null;
    const cur = pw('cp-cur', 'Current password', 'current-password'), n1 = pw('cp-new', 'New password', 'new-password'), n2 = pw('cp-rep', 'Repeat new password', 'new-password');
    const pwForm = h('form', {class: 'inline-form', onsubmit: async e => {
      e.preventDefault();
      if (n1.value !== n2.value) { say('The new passwords do not match.', true); return; }
      try { await post('/api/auth/password', {current: cur.value, password: n1.value, code: cpc?.value}); say('Password changed. Your other sessions were signed out.'); users(); }
      catch (err) { say(err.message, true); }
    }}, h('input', {type: 'text', autocomplete: 'username', value: s.user?.name || '', hidden: true, readonly: true}), cur, n1, n2, cpc, h('button', {class: 'btn sm', type: 'submit'}, 'Change password'));
    // two-factor (own account), policy and sign-in history
    // text keyboard: the field also takes recovery codes, which contain letters
    const codeIn = (id, label) => h('input', {class: 'input mono', id, inputmode: 'text', autocapitalize: 'off', spellcheck: 'false', autocomplete: 'one-time-code', maxlength: 24, placeholder: label, 'aria-label': label});
    const mfaHost = h('div', {});
    const stepUp = (title, button, fn) => {
      const p_ = pw('su-pass', 'Password', 'current-password'), c_ = codeIn('su-code', 'Code or recovery code');
      mfaHost.replaceChildren(h('form', {class: 'inline-form', onsubmit: async e => { e.preventDefault(); try { await fn(p_.value, c_.value); } catch (err) { say(err.message, true); } }},
        h('span', {class: 'small'}, title), p_, mfaSt.enabled ? c_ : null, h('button', {class: 'btn sm primary', type: 'submit'}, button),
        h('button', {class: 'btn sm', type: 'button', onclick: () => users()}, 'Cancel')));
      p_.focus();
    };
    const enrolNow = () => {
      // Replacing an active authenticator needs its current code (or a recovery code) as well as the password.
      const p_ = pw('mf-pass', 'Password', 'current-password'), c_ = mfaSt.enabled ? codeIn('mf-code', 'Current code or recovery code') : null;
      mfaHost.replaceChildren(h('form', {class: 'inline-form', onsubmit: e => { e.preventDefault();
        window.PrintportMFA.enrol(mfaHost, {password: p_.value, code: c_?.value, onDone: () => { say('Two-factor authentication is on. Your other sessions were signed out.'); users(); }, onCancel: err => { if (err) say(err.message, true); else users(); }}); }},
        h('span', {class: 'small'}, mfaSt.enabled ? 'Confirm with your password and current code' : 'Confirm your password to start'), p_, c_, h('button', {class: 'btn sm primary', type: 'submit'}, 'Continue'), h('button', {class: 'btn sm', type: 'button', onclick: () => users()}, 'Cancel')));
      p_.focus();
    };
    const mfaBody = mfaSt.enabled
      ? [h('p', {class: 'small'}, h('span', {class: 'pill ok'}, 'On'), ` Authenticator app · ${mfaSt.recovery_codes_left} unused recovery code(s)`,
          mfaSt.recovery_codes_left < 3 ? h('span', {class: 'bad-text'}, ' · create new recovery codes soon') : null),
         h('div', {class: 'row-actions'},
           h('button', {class: 'btn sm', type: 'button', onclick: enrolNow}, 'Set up a new device'),
           h('button', {class: 'btn sm', type: 'button', onclick: () => stepUp('New recovery codes replace all old ones.', 'Create codes', async (p_, c_) => {
             const d = await post('/api/auth/mfa/recovery-codes', {password: p_, code: c_}); window.PrintportMFA.showCodes(mfaHost, d.recovery_codes, () => users()); })}, 'New recovery codes'),
           policy.require_mfa ? null : h('button', {class: 'btn sm', type: 'button', onclick: () => stepUp('Turn off two-factor authentication?', 'Turn off', async (p_, c_) => {
             await post('/api/auth/mfa/disable', {password: p_, code: c_}); say('Two-factor authentication is off. Your other sessions were signed out.'); users(); })}, 'Turn off'))]
      : [h('p', {class: 'small'}, h('span', {class: 'pill ' + (policy.require_mfa ? 'warn' : 'plain')}, 'Off'), ' Protect your account with a 6-digit code from an authenticator app in addition to your password.'),
         h('button', {class: 'btn sm primary', type: 'button', onclick: enrolNow}, 'Set up two-factor authentication')];
    mfaHost.replaceChildren(...mfaBody);
    const policyRow = h('div', {},
      h('p', {class: 'small'}, h('span', {class: 'pill ' + (policy.require_mfa ? 'ok' : 'plain')}, policy.require_mfa ? 'Required' : 'Optional'),
        policy.require_mfa ? ' Every account must use two-factor authentication. Accounts without it are sent to setup after their password.' : ' Each administrator decides. Requiring it sends accounts without it to setup at their next request.'),
      mfaSt.enabled ? h('button', {class: 'btn sm', type: 'button', onclick: () => {
        const box = h('div', {}); policyRow.append(box);
        const p_ = pw('po-pass', 'Password', 'current-password'), c_ = codeIn('po-code', 'Code');
        box.replaceChildren(h('form', {class: 'inline-form', onsubmit: async e => { e.preventDefault();
          try {
            const r = await fetch('/api/auth/policy', {method: 'PUT', credentials: 'same-origin', headers: {'Content-Type': 'application/json', 'X-Printport-Request': '1'},
              body: JSON.stringify({require_mfa: !policy.require_mfa, password: p_.value, code: c_.value})});
            const d = await r.json().catch(() => ({})); if (!r.ok) throw new Error(typeof d.detail === 'string' ? d.detail : 'Failed');
            say(d.require_mfa ? 'Two-factor authentication is now required for every account.' : 'Two-factor authentication is now optional.'); users();
          } catch (err) { say(err.message, true); } }}, p_, c_, h('button', {class: 'btn sm primary', type: 'submit'}, 'Confirm')));
        p_.focus();
      }}, policy.require_mfa ? 'Make optional' : 'Require for every account') : h('p', {class: 'small faint'}, 'Set up two-factor for your own account before you can require it.'));
    const LABEL = {'auth.login': 'Signed in', 'auth.login.failed': 'Wrong password', 'auth.login.throttled': 'Sign-in paused (too many attempts)', 'auth.mfa.failed': 'Wrong two-factor code',
      'auth.stepup.failed': 'Confirmation failed', 'auth.policy': 'Two-factor policy changed', 'mfa.enable': 'Two-factor turned on', 'mfa.replace': 'Two-factor moved to a new device',
      'mfa.disable': 'Two-factor turned off', 'mfa.reset': 'Two-factor reset by an administrator', 'mfa.recovery_used': 'Recovery code used', 'mfa.recovery_codes': 'New recovery codes',
      'mfa.enrol.failed': 'Two-factor setup code wrong', 'user.password': 'Password changed', 'user.sessions.revoke': 'Sessions ended', 'user.create': 'Account created',
      'user.disable': 'Account disabled', 'user.enable': 'Account enabled'};
    const histList = h('ul', {class: 'status-list'}, (hist || []).slice(0, 30).map(x => h('li', {},
      h('span', {class: 'grow'}, h('strong', {}, LABEL[x.action] || x.action), x.account ? ` · ${x.account}` : '',
        x.detail?.factor ? h('span', {class: 'faint'}, ` (${x.detail.factor})`) : null, x.detail?.reason ? h('span', {class: 'faint'}, ` (${x.detail.reason})`) : null,
        h('small', {class: 'muted', style: 'display:block'}, `${when(x.at)}${x.client ? ' · from ' + x.client : ''}${x.actor && !/^(auth|local:)/.test(x.actor) ? ' · by ' + x.actor : ''}`)))));
    const ua = t => /iPhone|Android/.test(t) ? 'Phone' : /iPad/.test(t) ? 'Tablet' : /Windows/.test(t) ? 'Windows' : /Mac OS/.test(t) ? 'Mac' : /Linux/.test(t) ? 'Linux' : 'Other device';
    const browser = t => /Edg\//.test(t) ? 'Edge' : /Firefox\//.test(t) ? 'Firefox' : /Chrome\//.test(t) ? 'Chrome' : /Safari\//.test(t) ? 'Safari' : '';
    sessions.sort((a, b) => (b.current - a.current) || (b.last_seen_at - a.last_seen_at));
    const shown = st_showAll ? sessions : sessions.slice(0, 5);
    const sess = h('ul', {class: 'status-list'}, shown.map(x => h('li', {},
      h('span', {class: 'grow'}, h('strong', {}, [ua(x.user_agent), browser(x.user_agent)].filter(Boolean).join(' · ')), x.current ? h('span', {class: 'faint'}, ' (this browser)') : null,
        h('small', {class: 'muted', style: 'display:block'}, `Signed in ${when(x.created_at)} · last active ${when(x.last_seen_at)} · ends ${when(x.expires_at)} unless used`)),
      x.current ? null : act('Sign out', async () => { await post(`/api/auth/sessions/${x.id}/revoke`); say('Session ended.'); users(); }))));
    host.replaceChildren(head,
      h('h3', {class: 'sub'}, 'Accounts'), table, addForm,
      h('h3', {class: 'sub'}, 'Your password'), pwForm,
      h('h3', {class: 'sub'}, 'Your two-factor authentication'), mfaHost,
      h('h3', {class: 'sub'}, 'Two-factor policy'), policyRow,
      h('h3', {class: 'sub'}, `Your sessions (${sessions.length})`), sess,
      sessions.length > 5 ? h('button', {type: 'button', class: 'btn sm ghost', onclick: () => { st_showAll = !st_showAll; users(); }}, st_showAll ? 'Show fewer' : `Show all ${sessions.length}`) : '',
      sessions.filter(x => !x.current).length ? act('Sign out all other sessions', async () => { const d = await post('/api/auth/sessions/others/revoke'); say(`${d.revoked} session(s) ended.`); users(); }) : '',
      msg,
      h('h3', {class: 'sub'}, 'Sign-in and security history'), hist.length ? histList : h('p', {class: 'small muted'}, 'Nothing recorded yet.'),
      h('p', {class: 'small faint'}, 'Locked out? Another administrator can reset your password or two-factor here. Otherwise, on the server: printport-admin reset-password <user>, printport-admin reset-mfa <user> (or create-admin). Sessions end after 2 days without use and at most 14 days after sign-in. Repeated wrong passwords pause sign-in for 15 minutes.'));
  }
  async function backup() {
    const host = $('ws-backup');
    let v = {};
    try { v = await get('/api/system/version'); } catch {}
    const code = t => h('pre', {class: 'mono small backup-cmd'}, t);
    host.replaceChildren(h('dl', {class: 'kv'},
      h('dt', {}, 'Database'), h('dd', {}, 'PostgreSQL: inventory, printers, slots, profiles, labels, preferences, AI results, accounts, audit history and encrypted credentials', v.printport ? ` (schema ${v.printport})` : ''),
      h('dt', {}, 'Data volume'), h('dd', {}, 'Uploaded photos and the credential encryption key'),
      h('dt', {}, 'Encryption key'), h('dd', {}, 'Back it up together with the database. Without it, stored AI and integration credentials must be entered again. Inventory data does not depend on it.')),
      h('h3', {class: 'sub'}, 'Back up'), code('docker compose exec -T db pg_dump -U printport -Fc printport > printport-$(date +%F).dump\ndocker run --rm -v printport_printport-data:/data:ro -v "$PWD":/out busybox \\\n  tar -C /data -czf /out/printport-data-$(date +%F).tgz .'),
      h('h3', {class: 'sub'}, 'Restore'), code('docker compose stop printport\ndocker compose exec -T db dropdb -U printport --if-exists printport\ndocker compose exec -T db createdb -U printport printport\ndocker compose exec -T db pg_restore -U printport -d printport --no-owner < printport-YYYY-MM-DD.dump\ndocker run --rm -v printport_printport-data:/data -v "$PWD":/in busybox \\\n  sh -c \'rm -rf /data/* && tar -C /data -xzf /in/printport-data-YYYY-MM-DD.tgz\'\ndocker compose up -d printport'),
      h('p', {class: 'small faint'}, 'Both files contain sensitive material: store them with restricted permissions. The full procedure is in docs/BACKUP.md.'));
  }

  $('token-new')?.addEventListener('click', newToken);
  return {show};
}
