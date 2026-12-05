// First-run guide (#/welcome): application access, printer, optional AI, inventory. Every step is optional and
// can be skipped; the guide only links to the real settings and changes nothing itself. Shown once after the
// first administrator is created, and any time from Settings → Overview or the Live page.
const DONE = 'printport-welcome-done';
// The guide still works when browser storage is unavailable (private mode, blocked storage): progress is then not kept.
const store = {
  get(k) { try { return localStorage.getItem(k); } catch { return null; } },
  set(k, v) { try { localStorage.setItem(k, v); } catch { /* not kept */ } },
  remove(k) { try { localStorage.removeItem(k); } catch { /* not kept */ } },
};

export function initWelcome({$, h}) {
  const host = $('welcome-steps');
  let step = 0;
  const get = url => fetch(url, {cache: 'no-store', credentials: 'same-origin'}).then(r => r.ok ? r.json() : null).catch(() => null);

  async function facts() {
    const [session, printers, providers, inv, mfa] = await Promise.all([get('/api/auth/session'), get('/api/printport/v1/printers'),
      get('/api/ai/providers'), get('/api/inventory'), get('/api/auth/mfa')]);
    return {session: session || {}, printers: Array.isArray(printers) ? printers : [], providers: providers?.providers || [],
      spools: inv?.spools || [], mfa: mfa || {}};
  }

  const STEPS = [
    {id: 'access', title: 'Application access', render(f) {
      const mode = f.session.mode;
      const done = mode === 'local' ? !!f.mfa.enabled : true;
      const text = mode === 'none'
        ? ['Printport opens without signing in on the networks allowed for this installation (no-login mode).',
           'Keep it for trusted home networks only. Personal AI connections, such as your ChatGPT plan, still need you to sign in as yourself. Credentials and tokens can be protected with an administrator lock.']
        : mode === 'authentik' ? ['Sign-in is handled by your Authentik single sign-on.', 'Manage accounts and two-factor authentication in Authentik.']
        : ['Printport asks everyone to sign in with a Printport account.', f.mfa.enabled ? 'Two-factor authentication is on for your account.'
          : 'Add two-factor authentication now (recommended), and create accounts for other people. Each person then has their own sign-in and their own AI connections.'];
      return {done, status: mode === 'none' ? 'No-login mode' : mode === 'authentik' ? 'Single sign-on' : (f.mfa.enabled ? 'Two-factor on' : 'Two-factor off'),
        body: text, actions: mode === 'local' ? [['Set up two-factor and accounts', '#/settings/users', true]] : [['Access settings', '#/settings/users', false]],
        note: 'The access mode is chosen when Printport is installed (PRINTPORT_AUTH). See the installation guide to change it.'};
    }},
    {id: 'printer', title: 'Printer', render(f) {
      const n = f.printers.filter(p => p.adapter !== 'manual').length;
      return {done: n > 0, status: n ? `${n} printer${n > 1 ? 's' : ''} set up` : 'Not set up',
        body: ['Printport can find printers on your network, or you can enter an address. It only reads printer status; it does not change printer settings or send print jobs.',
          'No printer? Skip this: inventory, labels and profiles work without one.'],
        actions: [['Add a printer', '#/printers/add', true], ['Skip: inventory only', null, false]]};
    }},
    {id: 'ai', title: 'AI (optional)', render(f) {
      const n = f.providers.filter(p => p.enabled).length;
      return {done: n > 0, status: n ? `${n} provider${n > 1 ? 's' : ''} on` : 'Off',
        body: ['AI can identify spools from photos and look up filament specifications. Printport works fully without it.',
          'Options: a local Ollama server (free, stays on your network), an API key (billed by the provider), or your own ChatGPT plan (used only for your own requests).'],
        actions: [['Set up AI', '#/settings/ai-providers', true], ['Skip', null, false]]};
    }},
    {id: 'inventory', title: 'Inventory', render(f) {
      const n = f.spools.length;
      return {done: n > 0, status: n ? `${n} spool${n > 1 ? 's' : ''}` : 'Empty',
        body: ['Add your first spool by scanning its label, taking a photo or entering it by hand.', 'Already use Spoolman? Its inventory can be imported in Settings → Integrations.'],
        actions: [['Add a spool', '#/inventory/add', true], ['Import from Spoolman', '#/settings/integrations', false]]};
    }},
  ];

  async function render() {
    host.replaceChildren(h('p', {class: 'skeleton', role: 'status'}, 'Checking what is set up…'));
    const f = await facts();
    const views = STEPS.map(s => ({...s, ...s.render(f)}));
    const cur = views[step];
    const list = h('ol', {class: 'welcome-list'}, ...views.map((v, i) => h('li', {class: (i === step ? 'current ' : '') + (v.done ? 'done' : '')},
      h('button', {type: 'button', class: 'welcome-step', 'aria-current': i === step ? 'step' : null, onclick: () => { step = i; render(); }},
        h('span', {class: 'welcome-num', 'aria-hidden': 'true'}, v.done ? '✓' : String(i + 1)),
        h('span', {}, h('strong', {}, v.title), h('small', {class: 'muted'}, v.status))))));
    const next = () => { if (step < STEPS.length - 1) { step++; render(); } else finish(f); };
    const actions = cur.actions.map(([label, href, primary]) => href
      ? h('a', {class: 'btn' + (primary ? ' primary' : ''), href, onclick: () => store.set('printport-welcome-step', String(step))}, label)
      : h('button', {class: 'btn ghost', type: 'button', onclick: next}, label));
    const panel = h('section', {class: 'card welcome-panel', 'aria-labelledby': 'welcome-step-title'},
      h('div', {class: 'card-head'}, h('h2', {id: 'welcome-step-title'}, `${step + 1}. ${cur.title}`), h('span', {class: 'grow'}),
        h('span', {class: 'pill ' + (cur.done ? 'ok' : 'plain')}, cur.status)),
      ...cur.body.map(t => h('p', {}, t)),
      cur.note ? h('p', {class: 'small faint'}, cur.note) : null,
      h('div', {class: 'row-actions'}, ...actions),
      h('div', {class: 'welcome-nav'},
        h('button', {class: 'btn ghost', type: 'button', disabled: step === 0, onclick: () => { step--; render(); }}, 'Back'),
        h('span', {class: 'grow'}),
        h('button', {class: 'btn ghost', type: 'button', onclick: () => finish(f)}, 'Skip the guide'),
        h('button', {class: 'btn', type: 'button', onclick: next}, step < STEPS.length - 1 ? 'Next' : 'Finish')));
    host.replaceChildren(list, panel);
  }

  function finish(f) {
    store.set(DONE, '1'); store.remove('printport-welcome-step');
    const printer = f.printers.some(p => p.adapter !== 'manual');
    location.hash = printer ? '#/live' : '#/inventory';
  }

  return {
    show() { step = Number(store.get('printport-welcome-step')) || 0; render(); },
    done: () => store.get(DONE) === '1',
  };
}
