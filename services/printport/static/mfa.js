// Two-factor setup shared by the sign-in page (required by policy) and Settings → Users.
// Classic script: window.PrintportMFA.enrol(host, {password, code, onDone}) and .showCodes(host, codes, onDone).
(() => {
  const W = {'Content-Type': 'application/json', 'X-Printport-Request': '1'};
  const post = async (url, body) => {
    const r = await fetch(url, {method: 'POST', credentials: 'same-origin', headers: W, body: JSON.stringify(body || {})});
    const d = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(typeof d.detail === 'string' ? d.detail : `Request failed (${r.status})`);
    return d;
  };
  const el = (tag, attrs = {}, ...kids) => {
    const n = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs)) {
      if (v == null || v === false) continue;
      if (k === 'class') n.className = v; else if (k.startsWith('on')) n[k] = v; else n.setAttribute(k, v === true ? '' : v);
    }
    n.append(...kids.flat().filter(k => k != null && k !== false));
    return n;
  };
  function loadZXing() {
    if (window.ZXingBrowser) return Promise.resolve();
    return new Promise((ok, fail) => {
      const s = el('script', {src: '/vendor/zxing-browser-0.1.5.min.js'});
      s.onload = ok; s.onerror = fail; document.head.append(s);
    });
  }
  async function qr(text) {
    try {
      await loadZXing();
      const raw = new window.ZXingBrowser.BrowserQRCodeSvgWriter().write(text, 1, 1);
      const size = Number(raw.getAttribute('width')) || Number(raw.getAttribute('viewBox')?.split(' ')[2]);
      let d = '';
      for (const r of raw.querySelectorAll('rect')) {
        const x = +r.getAttribute('x'), y = +r.getAttribute('y'), w = +r.getAttribute('width'), h = +r.getAttribute('height');
        if (w >= size && h >= size) continue;
        d += `M${x} ${y}h${w}v${h}h${-w}z`;
      }
      const ns = 'http://www.w3.org/2000/svg', svg = document.createElementNS(ns, 'svg');
      svg.setAttribute('viewBox', `-2 -2 ${size + 4} ${size + 4}`); svg.setAttribute('shape-rendering', 'crispEdges');
      svg.setAttribute('role', 'img'); svg.setAttribute('aria-label', 'QR code for your authenticator app');
      const bg = document.createElementNS(ns, 'rect'); bg.setAttribute('x', -2); bg.setAttribute('y', -2);
      bg.setAttribute('width', size + 4); bg.setAttribute('height', size + 4); bg.setAttribute('fill', '#fff');
      const p = document.createElementNS(ns, 'path'); p.setAttribute('d', d); p.setAttribute('fill', '#000');
      svg.append(bg, p);
      return svg;
    } catch { return el('p', {class: 'small bad-text'}, 'The QR code could not be drawn. Enter the key by hand instead.'); }
  }

  function showCodes(host, codes, onDone) {
    const text = codes.join('\n');
    const status = el('p', {class: 'small', role: 'status'});
    const done = el('button', {class: 'btn primary', type: 'button', disabled: true, onclick: () => onDone?.()}, 'Continue');
    const ack = el('input', {type: 'checkbox', id: 'mfa-ack', onchange: e => { done.disabled = !e.target.checked; }});
    host.replaceChildren(el('div', {class: 'mfa-box'},
      el('h3', {}, 'Save your recovery codes'),
      el('p', {class: 'small muted'}, 'Each code signs you in once if your phone is lost. They are shown only now; Printport keeps only a fingerprint of each. Store them somewhere safe, for example in your password manager.'),
      el('pre', {class: 'mono mfa-codes'}, text),
      el('div', {class: 'row-actions'},
        el('button', {class: 'btn sm', type: 'button', onclick: async () => {
          try { await navigator.clipboard.writeText(text); status.textContent = 'Copied.'; } catch { status.textContent = 'Copy is blocked here; select the codes and copy them.'; }
        }}, 'Copy'),
        el('button', {class: 'btn sm', type: 'button', onclick: () => {
          const a = el('a', {href: URL.createObjectURL(new Blob([`Printport recovery codes (${location.host})\n\n${text}\n`], {type: 'text/plain'})), download: 'printport-recovery-codes.txt'});
          document.body.append(a); a.click(); a.remove();
        }}, 'Download')),
      status,
      el('label', {class: 'check'}, ack, ' I have saved these codes'),
      done));
  }

  async function enrol(host, {password, code: current, onDone, onCancel} = {}) {
    const status = el('p', {class: 'small bad-text', role: 'alert'});
    let start;
    try { start = await post('/api/auth/mfa/begin', current ? {password, code: current} : {password}); }
    catch (e) { host.replaceChildren(el('p', {class: 'small bad-text', role: 'alert'}, e.message)); onCancel?.(e); return; }
    const code = el('input', {class: 'input mono mfa-code', id: 'mfa-enrol-code', inputmode: 'numeric', autocomplete: 'one-time-code',
      maxlength: 7, pattern: '[0-9 ]*', placeholder: '123456', 'aria-label': '6-digit code from the app'});
    const form = el('form', {class: 'mfa-confirm', onsubmit: async e => {
      e.preventDefault(); status.textContent = '';
      try { const r = await post('/api/auth/mfa/confirm', {code: code.value}); showCodes(host, r.recovery_codes, onDone); }
      catch (err) { status.textContent = err.message; code.select(); }
    }}, el('label', {for: 'mfa-enrol-code'}, '3. Enter the 6-digit code the app shows'), el('div', {class: 'inline-form'}, code,
      el('button', {class: 'btn primary', type: 'submit'}, 'Turn on'),
      onCancel ? el('button', {class: 'btn', type: 'button', onclick: () => onCancel()}, 'Cancel') : null), status);
    host.replaceChildren(el('div', {class: 'mfa-box'},
      el('p', {class: 'small'}, '1. Open an authenticator app (Google Authenticator, Microsoft Authenticator, 1Password, Bitwarden, Aegis, …) and add an account.'),
      el('div', {class: 'mfa-qr'}, await qr(start.uri),
        el('div', {}, el('p', {class: 'small'}, '2. Scan the QR code, or enter this key by hand (time-based, 6 digits, 30 seconds):'),
          el('p', {class: 'mono mfa-secret'}, start.secret))),
      form));
    code.focus();
  }
  window.PrintportMFA = {enrol, showCodes};
})();
