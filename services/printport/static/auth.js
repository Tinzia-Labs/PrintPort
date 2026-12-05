// Local sign-in and first-administrator setup (PRINTPORT_AUTH=local).
(async () => {
  const $ = id => document.getElementById(id);
  try { const t = localStorage.getItem('printport-theme') || 'system';
    document.documentElement.dataset.theme = t === 'system' ? (matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light') : t; } catch {}
  let state = {};
  try { state = await (await fetch('/api/auth/session')).json(); } catch {}
  const W = {'Content-Type': 'application/json', 'X-Printport-Request': '1'};
  if (state.signed_in && state.mfa_enroll_required) { enrolScreen(); return; }
  if (state.signed_in) { location.replace('/'); return; }
  const setup = !!state.setup_required;
  if (setup && location.pathname !== '/setup') history.replaceState(null, '', '/setup');
  $('auth-title').textContent = setup ? 'Set up Printport' : 'Sign in';
  document.title = (setup ? 'Set up' : 'Sign in') + ' · Printport';
  $('auth-intro').textContent = setup
    ? 'Create the administrator account. You need the one-time setup code from the server, so only someone with access to it can claim this installation.'
    : 'Sign in with your Printport account.';
  $('code-field').hidden = !setup; $('confirm-field').hidden = !setup;
  const hint = $('password-hint');
  if (hint) hint.hidden = !setup;
  $('password').autocomplete = setup ? 'new-password' : 'current-password';
  $('auth-submit').textContent = setup ? 'Create administrator' : 'Sign in';
  $(setup ? 'code' : 'username').focus();
  $('auth-form').onsubmit = async e => {
    e.preventDefault();
    const status = $('auth-status'); status.textContent = '';
    const body = {username: $('username').value.trim(), password: $('password').value};
    if (setup) {
      if (body.password.length < 12) { status.textContent = 'Use a password of at least 12 characters.'; return; }
      if (body.password !== $('confirm').value) { status.textContent = 'The passwords do not match.'; return; }
      body.code = $('code').value.trim();
    }
    $('auth-submit').disabled = true;
    try {
      const r = await fetch(setup ? '/api/auth/setup' : '/api/auth/login', {method: 'POST',
        headers: {'Content-Type': 'application/json', 'X-Printport-Request': '1'}, body: JSON.stringify(body)});
      const data = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(typeof data.detail === 'string' ? data.detail : 'Sign-in failed');
      if (data.mfa_required) { secondStep(data.ticket); return; }
      if (data.mfa_enroll_required) { enrolScreen(); return; }
      location.replace(setup ? '/#/welcome' : '/');           // a new installation continues with onboarding
    } catch (err) { status.textContent = err.message; $('password').select(); }
    finally { $('auth-submit').disabled = false; }
  };

  function secondStep(ticket) {
    $('auth-form').hidden = true; $('mfa-form').hidden = false;
    $('auth-title').textContent = 'Two-factor check';
    $('auth-intro').textContent = 'Enter the 6-digit code your authenticator app shows for Printport.';
    $('mfa-code').focus();
    $('mfa-recovery').onclick = () => {      // recovery codes contain letters: switch to a text keyboard
      const f = $('mfa-code'); f.setAttribute('inputmode', 'text'); f.setAttribute('autocapitalize', 'characters');
      f.placeholder = 'XXXX-XXXX-XXXX-XXXX'; f.blur(); f.focus();
    };
    $('mfa-form').onsubmit = async e => {
      e.preventDefault();
      const status = $('mfa-status'); status.textContent = ''; $('mfa-submit').disabled = true;
      try {
        const r = await fetch('/api/auth/login/mfa', {method: 'POST', headers: W, body: JSON.stringify({ticket, code: $('mfa-code').value})});
        const data = await r.json().catch(() => ({}));
        if (!r.ok) {
          const msg = typeof data.detail === 'string' ? data.detail : 'Verification failed';
          if (/password again/.test(msg)) { location.replace('/login'); return; }
          throw new Error(msg);
        }
        location.replace('/');
      } catch (err) { status.textContent = err.message; $('mfa-code').select(); }
      finally { $('mfa-submit').disabled = false; }
    };
  }
  function enrolScreen() {
    if (location.pathname !== '/login') history.replaceState(null, '', '/login?enrol=1');
    $('auth-form').hidden = true; $('mfa-form').hidden = true; $('enrol').hidden = false;
    $('auth-title').textContent = 'Set up two-factor authentication';
    document.title = 'Two-factor setup · Printport';
    $('auth-intro').textContent = 'An administrator requires two-factor authentication for every Printport account. Set it up now to continue.';
    $('enrol-password').focus();
    $('enrol-signout').onclick = async () => {
      const r = await fetch('/api/auth/logout', {method: 'POST', headers: W}).catch(() => null);
      if (!r || !r.ok) { $('enrol-status').textContent = 'Sign-out failed; you are still signed in. Try again.'; return; }
      location.replace('/login');
    };
    // one enrolment at a time: a second submit would start another enrolment, replace the pending secret on the
    // server and leave the QR code already shown stale
    let starting = false;
    $('enrol-pw').onsubmit = e => {
      e.preventDefault();
      if (starting) return;
      starting = true; $('enrol-status').textContent = '';
      const submit = $('enrol-pw').querySelector('button[type=submit], button:not([type])'); if (submit) submit.disabled = true;
      const host = $('enrol-host');
      window.PrintportMFA.enrol(host, {password: $('enrol-password').value,
        onDone: () => location.replace('/'),
        onCancel: err => { $('enrol-status').textContent = err?.message || ''; $('enrol-pw').hidden = false; }})
        .then(() => { if (host.querySelector('.mfa-box')) $('enrol-pw').hidden = true; })
        .finally(() => { starting = false; if (submit) submit.disabled = false; });
    };
  }
})();
