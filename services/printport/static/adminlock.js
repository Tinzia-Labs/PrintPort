// No-login mode with the optional administrator lock: when a sensitive action answers 403
// {admin_unlock_required}, ask for a local administrator's password (and two-factor code), unlock for
// 15 minutes in this browser and retry the action once. No token or password is kept in the page.
// Also the personal sign-in (no-login mode) for a person's own AI connections; see askPersonal below.
(() => {
  const origFetch = window.fetch.bind(window);
  let pending = null;
  const needsUnlock = async r => {
    if (r.status !== 403) return false;
    try { const d = await r.clone().json(); return !!(d.admin_unlock_required || d.detail?.admin_unlock_required); } catch { return false; }
  };
  function ask() {
    if (pending) return pending;
    pending = new Promise(resolve => {
      const dlg = document.createElement('dialog');
      dlg.className = 'card admin-unlock';
      dlg.setAttribute('aria-labelledby', 'au-title');
      dlg.innerHTML = `<form method="dialog" class="stack-sm">
        <h2 id="au-title">Administrator unlock</h2>
        <p class="small muted">This changes credentials, tokens or AI billing, which this installation protects with an administrator account. Unlock lasts 15 minutes in this browser.</p>
        <input class="input" id="au-user" autocomplete="username" placeholder="Administrator" aria-label="Administrator user name">
        <input class="input" id="au-pass" type="password" autocomplete="current-password" placeholder="Password" aria-label="Password">
        <input class="input mono" id="au-code" inputmode="numeric" autocomplete="one-time-code" placeholder="Two-factor code (if set up)" aria-label="Two-factor code">
        <p class="small bad-text" id="au-status" role="alert"></p>
        <div class="row-actions"><button class="btn primary" value="ok" id="au-ok">Unlock</button><button class="btn" value="cancel" formnovalidate>Cancel</button></div>
      </form>`;
      document.body.append(dlg);
      const $ = id => dlg.querySelector('#' + id);
      dlg.querySelector('form').addEventListener('submit', async e => {
        if (e.submitter?.value !== 'ok') return;
        e.preventDefault();
        $('au-status').textContent = '';
        const r = await origFetch('/api/auth/unlock', {method: 'POST', credentials: 'same-origin',
          headers: {'Content-Type': 'application/json', 'X-Printport-Request': '1'},
          body: JSON.stringify({username: $('au-user').value, password: $('au-pass').value, code: $('au-code').value})}).catch(() => null);
        if (r?.ok) { dlg.close('ok'); return; }
        const d = r ? await r.json().catch(() => ({})) : {};
        $('au-status').textContent = typeof d.detail === 'string' ? d.detail : 'Unlock failed';
        $('au-pass').select();
      });
      dlg.addEventListener('close', () => { const ok = dlg.returnValue === 'ok'; dlg.remove(); pending = null; resolve(ok); });
      dlg.showModal();
      $('au-user').focus();
    });
    return pending;
  }
  // Personal sign-in (no-login mode): a ChatGPT plan serves only the person who connected it, so using one
  // needs that person to sign in as themselves. The rest of Printport stays open without signing in.
  let personalPending = null;
  function askPersonal(reason) {
    if (personalPending) return personalPending;
    personalPending = new Promise(resolve => {
      const dlg = document.createElement('dialog');
      dlg.className = 'card admin-unlock';
      dlg.setAttribute('aria-labelledby', 'ps-title');
      dlg.innerHTML = `<form method="dialog" class="stack-sm">
        <h2 id="ps-title">Sign in as yourself</h2>
        <p class="small muted" id="ps-why"></p>
        <p class="small muted">Printport stays open without signing in. This only proves who you are so your own AI connections (like your ChatGPT plan) can be used, for up to 12 hours in this browser. It does not unlock administration.</p>
        <input class="input" id="ps-user" autocomplete="username" placeholder="Your account" aria-label="Your account name">
        <input class="input" id="ps-pass" type="password" autocomplete="current-password" placeholder="Password" aria-label="Password">
        <input class="input mono" id="ps-code" inputmode="numeric" autocomplete="one-time-code" placeholder="Two-factor code (if set up)" aria-label="Two-factor code">
        <p class="small bad-text" id="ps-status" role="alert"></p>
        <div class="row-actions"><button class="btn primary" value="ok" id="ps-ok">Sign in</button><button class="btn" value="cancel" formnovalidate>Cancel</button></div>
      </form>`;
      document.body.append(dlg);
      const $ = id => dlg.querySelector('#' + id);
      $('ps-why').textContent = reason || '';
      dlg.querySelector('form').addEventListener('submit', async e => {
        if (e.submitter?.value !== 'ok') return;
        e.preventDefault();
        $('ps-status').textContent = '';
        const r = await origFetch('/api/auth/personal', {method: 'POST', credentials: 'same-origin',
          headers: {'Content-Type': 'application/json', 'X-Printport-Request': '1'},
          body: JSON.stringify({username: $('ps-user').value, password: $('ps-pass').value, code: $('ps-code').value})}).catch(() => null);
        if (r?.ok) { dlg.close('ok'); window.dispatchEvent(new CustomEvent('printport:person')); return; }
        const d = r ? await r.json().catch(() => ({})) : {};
        $('ps-status').textContent = typeof d.detail === 'string' ? d.detail : 'Sign-in failed';
        $('ps-pass').select();
      });
      dlg.addEventListener('close', () => { const ok = dlg.returnValue === 'ok'; dlg.remove(); personalPending = null; resolve(ok); });
      dlg.showModal();
      $('ps-user').focus();
    });
    return personalPending;
  }
  window.printportPersonalSignIn = askPersonal;
  window.printportPersonalSignOut = async () => {
    const r = await origFetch('/api/auth/personal/end', {method: 'POST', credentials: 'same-origin', headers: {'X-Printport-Request': '1'}});
    if (!r.ok) throw new Error(`Sign-out failed (${r.status}). You are still signed in; try again.`);
    window.dispatchEvent(new CustomEvent('printport:person'));
  };
  let noLogin = null;
  const isNoLogin = async () => {
    if (noLogin !== null) return noLogin;
    // only a successful answer is remembered; after a failure the next challenge asks again
    const d = await origFetch('/api/auth/session').then(r => r.ok ? r.json() : null).catch(() => null);
    if (!d || typeof d !== 'object') return false;
    noLogin = d.mode === 'none' && !!d.personal_sign_in;
    return noLogin;
  };
  window.fetch = async (input, init) => {
    const retry = input instanceof Request ? input.clone() : input;
    const again = input instanceof Request ? input.clone() : input;
    const r = await origFetch(input, init);
    if (await needsUnlock(r)) return (await ask()) ? origFetch(retry, init) : r;
    if (r.headers.get('X-Printport-Personal-Sign-In') === 'required' && await isNoLogin()) {
      const why = await r.clone().json().then(d => typeof d.detail === 'string' ? d.detail : '').catch(() => '');
      return (await askPersonal(why)) ? origFetch(again, init) : r;
    }
    return r;
  };
})();
