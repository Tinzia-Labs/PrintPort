// Settings → Updates (read-only release information; the deployment applies updates)
// and Account (local sign-in only).
const W = {'Content-Type': 'application/json', 'X-Printport-Request': '1'};
const STATUS = {
  update_available: v => `Version ${v.available.version} is available on the ${v.channel} channel.`,
  up_to_date: v => `Up to date on the ${v.channel} channel.`,
  no_release: v => `No ${v.channel} release has been published yet.`,
  unknown: v => `Could not check for updates${v.error ? ` (${v.error})` : ''}.`,
  not_configured: () => 'No release feed is configured (PRINTPORT_RELEASE_FEED_URL), so new versions are not checked.',
};

export function initSystem({$, h}) {
  const info = $('updates-info');
  if (!info) return {load() {}};
  const fmtDate = t => t ? new Date(typeof t === 'number' ? t * 1000 : t).toLocaleString() : 'Unknown';

  async function load(refresh = false) {
    let v;
    try { const r = await fetch('/api/system/updates' + (refresh ? '?refresh=true' : '')); v = await r.json(); if (!r.ok) throw 0; }
    catch { $('updates-status').textContent = 'Update information is unavailable.'; return; }
    const schema = v.schema || {};
    info.replaceChildren(...[
      ['Installed', v.installed], ['Build', (v.commit || 'unknown').slice(0, 12)], ['Built', v.built_at ? fmtDate(v.built_at) : 'Development build'],
      ['Channel', v.channel === 'beta' ? 'Beta' : 'Stable'], ['Available', v.available ? v.available.version : '—'],
      ['Database schema', schema.printport ? `${schema.printport} (rollback to ${schema.compatible_from}) · inventory ${schema.inventory || '?'}` : 'Unknown'],
      ['Last checked', v.checked_at ? fmtDate(v.checked_at) : 'Never'],
    ].flatMap(([k, val]) => [h('dt', {}, k), h('dd', {class: k === 'Build' ? 'mono' : ''}, val)]));
    $('update-channel').value = v.channel;
    $('updates-status').textContent = (STATUS[v.status] || (() => ''))(v) + (v.status === 'update_available' ? ' ' + v.apply : '');
    const notes = v.available?.notes;
    $('updates-notes').hidden = !notes && !v.available?.notes_url;
    $('updates-notes-text').textContent = (notes || '') + (v.available?.notes_url ? `\n\n${v.available.notes_url}` : '');
  }
  $('updates-check').addEventListener('click', () => load(true));

  // About: exact build and deployment identity, for QA reports and rollback.
  let aboutText = '';
  async function about() {
    const host = $('about-info');
    if (!host) return;
    let v;
    try { const r = await fetch('/api/system/version'); v = await r.json(); if (!r.ok) throw 0; }
    catch { host.replaceChildren(h('dt', {}, 'Version'), h('dd', {}, 'Unavailable')); return; }
    const sc = v.schema || {};
    const iso = t => t ? new Date(typeof t === 'number' ? t * 1000 : t).toISOString().replace('.000Z', 'Z') : null;
    const rows = [
      ['Version', v.version],
      ['Git commit', v.commit],
      ['Branch', v.branch],
      ['Built', iso(v.built_at)],
      ['Image', v.image ? v.image + (v.image_tag ? ':' + v.image_tag : '') : null],
      ['Image digest', v.image_digest],
      ['Deployed', iso(v.deployed_at)],
      ['Running since', iso(v.started_at)],
      ['Database schema', sc.printport ? `Printport ${sc.printport} (compatible from ${sc.compatible_from}) · inventory ${sc.inventory || '?'}` : null],
      ['Sign-in', v.auth === 'local' ? 'Printport accounts (local)' : v.auth === 'authentik' ? 'Authentik (forward authentication)'
        : v.auth === 'none' ? 'None: no-login mode (PRINTPORT_AUTH=none)' : v.auth],
      v.auth === 'none' ? ['Open to networks', (v.auth_detail?.allowed_networks || []).join(', ')] : null,
      v.auth === 'none' ? ['Administrator lock', v.auth_detail?.admin_lock ? 'On: tokens, credentials, AI routing and update channel need an administrator unlock'
        : 'Off: sensitive settings are open to the networks above'] : null,
    ].filter(Boolean);
    aboutText = rows.map(([k, val]) => `${k}: ${val || 'not recorded'}`).join('\n');
    host.replaceChildren(...rows.flatMap(([k, val]) => [h('dt', {}, k),
      h('dd', {class: /commit|digest|Image/.test(k) ? 'mono small wrap-any' : ''}, val || h('span', {class: 'faint'}, 'not recorded'))]));
  }
  $('about-copy')?.addEventListener('click', async () => {
    try { await navigator.clipboard.writeText(aboutText); $('about-status').textContent = 'Copied.'; }
    catch { $('about-status').textContent = aboutText; }
  });
  $('update-channel').addEventListener('change', async e => {
    const channel = e.target.value;
    if (channel === 'beta' && !confirm('Beta releases are previews and may contain bugs. Show beta updates?')) { load(); return; }
    try { const r = await fetch('/api/system/updates/channel', {method: 'PUT', headers: W, body: JSON.stringify({channel})}); if (!r.ok) throw 0; }
    catch { $('updates-status').textContent = 'Could not change the channel.'; }
    load(true);
  });

  async function account() {
    let s = {};
    try { s = await (await fetch('/api/auth/session')).json(); } catch {}
    $('account-card').classList.toggle('is-off', s.mode !== 'local');
    if (s.mode !== 'local') return;
    $('account-name').textContent = s.user ? `Signed in as ${s.user.name}.` : '';
  }
  $('sign-out')?.addEventListener('click', async () => {
    await fetch('/api/auth/logout', {method: 'POST', headers: W, body: '{}'}).catch(() => {});
    location.replace('/login');
  });
  return {load() { load(); account(); about(); }};
}
