// Profile export with a slicer preflight, and profile sets (machine + process + filament) for one slicer.
// Corrections are only ever written into the downloaded file, and only the ones the owner ticks.
const SLICERS = [['orcaslicer', 'OrcaSlicer'], ['crealityprint', 'Creality Print']];
const LEVEL = {error: 'bad-text', warning: 'warn-text', info: 'muted'};

export function initExport({$, h, icon, json}) {
  const slicerName = f => (SLICERS.find(s => s[0] === f) || [, f])[1];
  const dialog = id => $(id) || document.body.appendChild(h('dialog', {id, class: 'cal-dialog exp-dialog', 'aria-labelledby': id + '-title'}));
  const head = (dlg, id, title) => h('div', {class: 'card-head'}, h('h2', {id: id + '-title'}, title), h('span', {class: 'grow'}),
    h('button', {class: 'icon-btn', type: 'button', 'aria-label': 'Close', onclick: () => dlg.close(), html: icon('x')}));

  // One table for both dialogs: the setting, its value, where it comes from, what the slicer accepts.
  function issueTable(issues, approved, onToggle) {
    return h('div', {class: 'table-wrap'}, h('table', {class: 'spool-table compact pf-table stack-sm'},
      h('thead', {}, h('tr', {}, ['Setting', 'Value', 'Source', 'Accepted', 'Correction'].map(t => h('th', {scope: 'col'}, t)))),
      h('tbody', {}, issues.map(i => h('tr', {},
        h('td', {'data-label': 'Setting'}, h('strong', {}, i.label), i.label !== i.key ? h('span', {class: 'small faint mono', style: 'display:block'}, i.key) : null),
        h('td', {class: 'mono', 'data-label': 'Value'}, i.display, i.inherited ? h('span', {class: 'small faint', style: 'display:block'}, 'inherited') : null),
        h('td', {class: 'small', 'data-label': 'Source'}, i.origin.url ? h('a', {href: i.origin.url, target: '_blank', rel: 'noopener'}, i.origin.label) : i.origin.label),
        h('td', {class: 'small', 'data-label': 'Accepted'}, `${i.range_text} in ${i.slicer} `, h('a', {href: i.range_source.url, target: '_blank', rel: 'noopener', class: 'faint'}, '(source)')),
        h('td', {class: 'small', 'data-label': 'Correction'}, i.fix
          ? h('label', {class: 'check'}, h('input', {type: 'checkbox', checked: approved.has(i.key), onchange: e => onToggle(i.key, e.target.checked)}),
              h('span', {}, `Write ${i.fix.display} in this file`), h('span', {class: 'faint', style: 'display:block'}, i.fix.explanation))
          : h('span', {class: 'muted'}, 'No safe automatic correction. Change it in the slicer, or pick another parent preset.')))))));
  }
  function issueBlock(pf, approved, onToggle) {
    return h('div', {},
      pf.issues.length
        ? [h('p', {class: 'notice small warn'}, h('span', {html: icon('alert')}).firstChild,
            h('span', {}, `${pf.issues.length} known ${pf.slicer} incompatibilit${pf.issues.length === 1 ? 'y' : 'ies'}. ${pf.issues[0].effect}`)),
          issueTable(pf.issues, approved, onToggle)]
        : h('p', {class: 'notice small ok'}, h('span', {html: icon('check')}).firstChild, h('span', {}, `No known ${pf.slicer} incompatibilities${pf.parent ? ` (parent preset “${pf.parent}”)` : ''}.`)),
      pf.note ? h('p', {class: 'small muted'}, pf.note) : null);
  }
  function download(url) {
    const a = h('a', {href: url, download: ''}); document.body.appendChild(a); a.click(); a.remove();
  }

  async function exportDialog(profile, fmt) {
    const id = 'exp-dialog', dlg = dialog(id);
    const approved = new Set();
    const body = h('div', {}, h('p', {class: 'skeleton', role: 'status'}, 'Checking the file for ' + slicerName(fmt) + '…'));
    dlg.replaceChildren(h('div', {class: 'cal-body'}, head(dlg, id, `Export “${profile.name}” for ${slicerName(fmt)}`), body));
    if (!dlg.open) dlg.showModal();
    let pf;
    try { pf = await json('GET', `/api/profiles/${encodeURIComponent(profile.id)}/export/preflight?format=${fmt}`); }
    catch (e) { body.replaceChildren(h('p', {class: 'bad-text'}, e.message)); return; }
    const go = h('button', {class: 'btn primary', type: 'button', html: icon('upload', 'style="transform:rotate(180deg)"') + 'Download', onclick: () => {
      const q = new URLSearchParams({format: fmt}); for (const k of approved) q.append('fix', k);
      if (approved.size && profile.version !== undefined) q.set('version', String(profile.version));   // the version that was checked
      // fetched first, so a refused export (404, or 409 when the profile changed since this check) is shown here
      // instead of a silent failed download
      fetch(`/api/profiles/${encodeURIComponent(profile.id)}/export?${q}`, {credentials: 'same-origin'}).then(async r => {
        if (!r.ok) { const d = await r.json().catch(() => ({})); throw new Error(typeof d.detail === 'string' ? d.detail : `Export failed (${r.status})`); }
        const name = /filename="?([^";]+)"?/.exec(r.headers.get('Content-Disposition') || '')?.[1] || pf.file_name;
        const url = URL.createObjectURL(await r.blob());
        const a = h('a', {href: url, download: name}); document.body.appendChild(a); a.click(); a.remove();
        setTimeout(() => URL.revokeObjectURL(url), 10000);
        dlg.close();
      }).catch(e => { body.prepend(h('p', {class: 'bad-text', role: 'alert'}, e.message)); });
    }});
    body.replaceChildren(...[
      h('p', {class: 'small muted'}, `File: ${pf.file_name}${pf.parent ? ` · parent preset “${pf.parent}”` : ''}. Printport never changes your stored profile, imported settings or custom G-code; a correction you tick is written into this download only and noted in the file.`),
      issueBlock(pf, approved, (k, on) => on ? approved.add(k) : approved.delete(k)),
      h('p', {class: 'small faint'}, `Import it in ${slicerName(fmt)} with File → Import → Import Configs…`),
      h('div', {class: 'edit-actions'}, go, h('button', {class: 'btn ghost', type: 'button', onclick: () => dlg.close()}, 'Cancel'))].filter(Boolean));
  }

  async function bundleDialog(pre = {}) {
    const id = 'bundle-dialog', dlg = dialog(id);
    const sel = {format: pre.format || 'orcaslicer', machine: pre.machine || '', process: pre.process || '', filament: pre.filament || ''};
    let packaging = null, check = null, seq = 0;   // null: the slicer's own bundle when possible, else the ZIP
    const fixes = {};   // profile id -> Set of approved keys
    const approvedAt = {};   // profile id -> the version those approvals were given for
    const result = h('div', {class: 'bundle-result'});
    const status = h('div', {class: 'status-line', role: 'status', 'aria-live': 'polite'});
    dlg.replaceChildren(h('div', {class: 'cal-body'}, head(dlg, id, 'Export a profile set'), h('p', {class: 'skeleton', role: 'status'}, 'Loading profiles…')));
    if (!dlg.open) dlg.showModal();
    let lists;
    try {
      const [m, p, f] = await Promise.all(['machine', 'process', 'filament'].map(k => json('GET', `/api/profiles?kind=${k}`)));
      lists = {machine: m.profiles, process: p.profiles, filament: f.profiles};
    } catch (e) { dlg.replaceChildren(h('div', {class: 'cal-body'}, head(dlg, id, 'Export a profile set'), h('p', {class: 'bad-text'}, e.message))); return; }
    const pick = (kind, none) => h('select', {class: 'input', id: `bd-${kind}`, onchange: e => { sel[kind] = e.target.value; refresh(); }},
      h('option', {value: ''}, none),
      lists[kind].map(p => h('option', {value: p.id, selected: sel[kind] === p.id}, `${p.name}${p.nozzle ? ` · ${p.nozzle} mm` : ''} · v${p.version}`)));
    const fmtSeg = h('div', {class: 'seg', role: 'radiogroup', 'aria-label': 'Slicer'}, SLICERS.map(([v, t]) => h('button', {type: 'button', role: 'radio', 'aria-pressed': String(sel.format === v), onclick: e => {
      sel.format = v; for (const b of e.currentTarget.parentNode.children) b.setAttribute('aria-pressed', String(b === e.currentTarget)); for (const k in fixes) { delete fixes[k]; delete approvedAt[k]; } refresh();
    }}, t)));
    const fld = (forId, text, control) => h('div', {class: 'field'}, h('label', {class: 'label', for: forId}, text), control);
    let building = false;
    const go = h('button', {class: 'btn primary', type: 'button', disabled: true, html: icon('upload', 'style="transform:rotate(180deg)"') + 'Download', onclick: async () => {
      if (!check || building) return;
      const checked = check;
      building = true; go.disabled = true; status.replaceChildren(h('span', {class: 'spinner', 'aria-hidden': 'true'}), ' Building the set…');
      try {
        const r = await fetch('/api/profiles/bundle', {method: 'POST', credentials: 'same-origin', headers: {'Content-Type': 'application/json', 'X-Printport-Request': '1'},
          // the versions the corrections were approved for: a profile changed since is refused (409), not recalculated
          body: JSON.stringify({...payload(), versions: {...approvedAt},
                                packaging: packaging === 'zip' || !checked.native.supported ? 'zip' : 'native'})});
        if (!r.ok) { const d = await r.json().catch(() => ({})); throw new Error(typeof d.detail === 'string' ? d.detail : `Export failed (${r.status})`); }
        const name = /filename="([^"]+)"/.exec(r.headers.get('content-disposition') || '')?.[1] || 'printport-profiles.zip';
        const url = URL.createObjectURL(await r.blob());
        const a = h('a', {href: url, download: name}); document.body.appendChild(a); a.click(); a.remove(); setTimeout(() => URL.revokeObjectURL(url), 5000);
        status.textContent = `Downloaded ${name}.`;
      } catch (e) { status.textContent = e.message; }
      building = false; go.disabled = !check || check.compatibility.some(c => c.level === 'error');
    }});
    const payload = () => ({format: sel.format, machine: sel.machine || null, process: sel.process || null, filament: sel.filament || null,
      fixes: Object.fromEntries(Object.entries(fixes).map(([k, s]) => [k, [...s]]))});
    async function refresh() {
      const mine = ++seq;
      check = null; go.disabled = true;      // Download waits for the check of exactly this selection
      if (!sel.machine && !sel.process && !sel.filament) { draw(); return; }
      result.replaceChildren(h('p', {class: 'skeleton', role: 'status'}, 'Checking the set…'));
      try {
        const c = await json('POST', '/api/profiles/bundle/check', {...payload(), fixes: {}});
        if (mine !== seq) return;
        // an approval belongs to the version it was given for: a changed profile needs its corrections reviewed again
        for (const id of Object.keys(fixes)) {
          const p = (c.profiles || []).find(x => x.id === id);
          if (!p || p.version !== approvedAt[id]) { delete fixes[id]; delete approvedAt[id]; }
        }
        check = c; draw();
      }
      catch (e) { if (mine === seq) { check = null; result.replaceChildren(h('p', {class: 'bad-text'}, e.message)); go.disabled = true; } }
    }
    function draw() {
      if (!check) { result.replaceChildren(h('p', {class: 'small muted'}, 'Choose the profiles to include.')); go.disabled = true; return; }
      const pack_ = packaging === 'zip' || !check.native.supported ? 'zip' : 'native';
      const errors = check.compatibility.filter(c => c.level === 'error');
      go.disabled = building || !!errors.length;
      const pack = h('div', {class: 'seg wrap', role: 'radiogroup', 'aria-label': 'Packaging'},
        [['native', `${check.slicer} bundle (${check.native.extension})`, !check.native.supported], ['zip', 'ZIP with instructions', false]].map(([v, t, off]) =>
          h('button', {type: 'button', role: 'radio', disabled: off, 'aria-pressed': String(pack_ === v), onclick: () => { packaging = v; draw(); }}, t)));
      result.replaceChildren(...[
        h('div', {class: 'table-wrap'}, h('table', {class: 'spool-table compact stack-sm'},
          h('thead', {}, h('tr', {}, ['Profile', 'Version', 'Calibration', 'Parent preset', 'File'].map(t => h('th', {scope: 'col'}, t)))),
          h('tbody', {}, check.profiles.map(p => h('tr', {},
            h('td', {}, h('span', {class: 'small faint', style: 'display:block'}, p.kind), h('strong', {}, p.name)),
            h('td', {'data-label': 'Version'}, `v${p.version} · ${p.state}`),
            h('td', {class: 'small', 'data-label': 'Calibration'}, p.calibration.summary),
            h('td', {class: 'small', 'data-label': 'Parent preset'}, p.parent || '—'),
            h('td', {class: 'small mono', 'data-label': 'File'}, p.file)))))),
        h('h3', {class: 'edit-h'}, 'Compatibility'),
        check.compatibility.length ? h('ul', {class: 'small compat-list'}, check.compatibility.map(c => h('li', {class: LEVEL[c.level]}, c.message)))
          : h('p', {class: 'small ok-text'}, 'The profiles match: same nozzle and printer.'),
        check.profiles.map(p => p.preflight.issues.length ? h('div', {}, h('h3', {class: 'edit-h'}, `${p.name}: ${check.slicer} preflight`),
          issueBlock(p.preflight, fixes[p.id] || new Set(), (k, on) => { const s = fixes[p.id] || (fixes[p.id] = new Set()); approvedAt[p.id] = p.version; on ? s.add(k) : s.delete(k); })) : null),
        h('h3', {class: 'edit-h'}, 'Packaging'), pack,
        !check.native.supported ? h('p', {class: 'small muted'}, check.native.reason) : null,
        h('h3', {class: 'edit-h'}, `Import in ${check.slicer}`),
        h('ol', {class: 'small guide-steps'}, (pack_ === 'native' ? check.instructions.native : check.instructions.zip).map(t => h('li', {}, t))),
        errors.length ? h('p', {class: 'bad-text small'}, 'Fix the errors above before exporting: these profiles do not belong together.') : null].flat().filter(Boolean));
    }
    dlg.replaceChildren(h('div', {class: 'cal-body'}, head(dlg, id, 'Export a profile set'),
      h('p', {class: 'small muted'}, 'Export a printer (machine), process and filament profile together for one slicer. Printport checks that they belong together and lists versions, calibration status and known slicer issues. Nothing is sent to a printer.'),
      fld('bd-fmt', 'Slicer', fmtSeg),
      h('div', {class: 'grid-3'}, fld('bd-machine', 'Machine', pick('machine', 'None (use the printer preset in the slicer)')),
        fld('bd-process', 'Process', pick('process', 'None')), fld('bd-filament', 'Filament', pick('filament', 'None'))),
      result, h('div', {class: 'edit-actions'}, go, h('button', {class: 'btn ghost', type: 'button', onclick: () => dlg.close()}, 'Close')), status));
    refresh();
  }

  return {exportDialog, bundleDialog};
}
