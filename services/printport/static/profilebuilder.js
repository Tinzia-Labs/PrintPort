// AI profile builder and calibration assistant.
// Proposals are reviewed field by field (base vs AI) and saved as new, uncalibrated ("suggested") profiles or
// versions. Calibrated values are never replaced without an explicit choice. Nothing is sent to a printer.

export const SRC = {calibrated: 'Calibrated', printport: 'Your profile', imported: 'Imported preset', verified: 'Verified spec', official: 'Official preset',
  calculated: 'Calculated', ai: 'AI suggestion', manual: 'Edited by you', 'ai-builder': 'AI builder', 'ai-diagnosis': 'AI diagnosis'};
const SRC_CLS = {calibrated: 'ok', verified: 'ok', official: 'info', printport: 'info', imported: 'info', calculated: '', ai: 'warn', manual: ''};
const STATUS = {changed: ['warn', 'AI change'], warning: ['warn', 'Check'], conflict: ['bad', 'Calibrated conflict'], rejected: ['bad', 'Not applied'], unchanged: ['', 'Unchanged']};
const TYPE_TEXT = {machine: 'Machine / printer', filament: 'Filament', process: 'Process / print'};

export function initBuilder(ctx) {
  const {$, h, icon} = ctx;
  const st = {opts: null, form: null, proposal: null, busy: false, error: null, products: null, showAll: false, decisions: {}};
  const json = async (method, url, body, signal) => {
    const r = await fetch(url, {method, credentials: 'same-origin', signal, headers: {'Content-Type': 'application/json', 'X-Printport-Request': '1'}, body: body === undefined ? undefined : JSON.stringify(body)});
    const data = r.status === 204 ? {} : await r.json().catch(() => ({}));
    if (!r.ok) { const d = data.detail; throw Object.assign(new Error(typeof d === 'string' ? d : d?.message || `Request failed (${r.status})`), {status: r.status}); }
    return data;
  };
  const field = (id, text, input, ...extra) => h('div', {class: 'field'}, h('label', {for: id}, text), input, ...extra);
  const chip = (src, extra = '') => src ? h('span', {class: `src-chip ${SRC_CLS[src] || ''} ${extra}`.trim()}, SRC[src] || src) : null;
  const fmtVal = (row, v) => v === null || v === undefined ? '—' : row.kind === 'bool' ? (v ? 'On' : 'Off') : `${v}${row.unit && row.kind !== 'enum' ? ' ' + row.unit : ''}`;

  async function options() {
    if (!st.opts) st.opts = await json('GET', '/api/profiles/ai/options');
    return st.opts;
  }

  /* ---------- builder page: #/profiles/ai/<kind>[/f<filament>|/s<spool>|/p<profile>] ---------- */
  async function show(host, rest) {
    host.replaceChildren(h('p', {class: 'skeleton', role: 'status'}, 'Loading the profile builder…'));
    try {
      await options();
      if (!st.products) st.products = (await json('GET', '/api/profiles/library')).products;
    } catch (e) { host.replaceChildren(h('div', {class: 'card empty'}, h('strong', {}, 'Profile builder unavailable'), h('p', {}, e.message))); return; }
    const kind = ['machine', 'filament', 'process'].includes(rest[0]) ? rest[0] : 'filament';
    const ref = rest[1] || '';
    const pr = st.opts.printers.find(p => p.supported) || st.opts.printers[0];
    st.form = {kind, slicer: 'crealityprint', printer_id: pr?.id || '', nozzle: '0.4', nozzle_type: 'hardened_steel', plate: 'textured',
      filament_id: /^f\d+$/.test(ref) ? Number(ref.slice(1)) : null, spool_id: /^s\d+$/.test(ref) ? Number(ref.slice(1)) : null,
      base_profile: /^p[0-9a-f]+$/.test(ref) ? ref.slice(1) : '', base_official: '', objective: /^p[0-9a-f]+$/.test(ref) ? 'custom' : 'balanced', requirements: '', machine_profile: ''};
    st.optimize = !!st.form.base_profile;
    if (st.form.base_profile) {
      const b = Object.values(st.opts.bases).flat().find(x => x.id === st.form.base_profile);
      if (b) { st.form.kind = Object.entries(st.opts.bases).find(([, l]) => l.includes(b))[0]; st.form.nozzle = b.nozzle || '0.4'; st.form.filament_id = b.filament_id ?? st.form.filament_id; if (b.printer_id) st.form.printer_id = b.printer_id;
        if (b.import_format) st.form.slicer = b.import_format;
        const fam = t => /\bK2\b/i.test(t || '') ? (/plus/i.test(t) ? 'Creality K2 Plus' : /\bpro\b/i.test(t) ? 'Creality K2 Pro' : 'Creality K2') : null;
        if (st.form.kind !== 'filament' && b.printer_model && !b.printer_id) {
          const match = st.opts.printers.find(p => p.model && p.model === fam(b.printer_model));
          st.form.printer_id = match ? match.id : '';
        }
        const mp = (st.opts.bases.machine || []).find(m => m.id === (st.form.kind === 'machine' ? b.id : '') || (st.form.kind === 'process' && b.printer_model && m.printer_model === b.printer_model && (m.nozzle || '0.4') === st.form.nozzle));
        if (mp && st.form.kind === 'process') st.form.machine_profile = mp.id; }
    }
    if (!st.form.filament_id && !st.form.spool_id && st.form.kind === 'filament') st.form.filament_id = st.products[0]?.id ?? null;
    st.proposal = null; st.error = null; st.decisions = {};
    render(host);
  }

  function render(host) {
    host.replaceChildren(h('div', {class: 'pb-layout'}, formCard(host), st.proposal ? reviewCard(host) : introCard()));
  }

  function introCard() {
    return h('article', {class: 'card pb-intro'},
      h('div', {class: 'card-head'}, h('span', {html: icon('info', 'class="ico"')}).firstChild, h('h2', {}, 'How the builder decides')),
      h('ol', {class: 'pb-order'},
        h('li', {}, chip('calibrated'), ' values measured on your printer are kept unless you replace them.'),
        h('li', {}, chip('verified'), ' manufacturer specifications set the safe ranges.'),
        h('li', {}, chip('official'), ' Creality Print / OrcaSlicer presets give machine limits and defaults.'),
        h('li', {}, chip('calculated'), ' values derived from those (for example flow-limited speeds).'),
        h('li', {}, chip('ai'), ' the AI suggests changes for your objective, each with a reason and confidence.')),
      h('p', {class: 'small muted'}, 'Every value is checked against the slicer schema, the machine limits, the nozzle and the manufacturer range before you see it. You accept, reject or edit each change. Saved profiles stay "Suggested" until a validation print passes. Printport never sends settings to the printer or starts a print.'));
  }

  function formCard(host) {
    const f = st.form, o = st.opts;
    const printer = o.printers.find(p => p.id === f.printer_id);
    const set = (k, rerender = false) => e => { f[k] = e.target.type === 'checkbox' ? e.target.checked : e.target.value; if (rerender) render(host); };
    const typeSeg = h('div', {class: 'seg', role: 'radiogroup', 'aria-label': 'Profile type'}, o.types.map(t => h('button', {type: 'button', role: 'radio', 'aria-pressed': String(f.kind === t), onclick: () => { f.kind = t; f.base_profile = ''; f.base_official = ''; st.proposal = null; render(host); }}, TYPE_TEXT[t])));
    const printerSel = h('select', {class: 'input', id: 'pb-printer', onchange: e => { f.printer_id = e.target.value; render(host); }},
      o.printers.map(p => h('option', {value: p.id, selected: p.id === f.printer_id}, `${p.name}${p.model ? '' : ' (no official presets)'}`)),
      h('option', {value: '', selected: !f.printer_id}, o.printers.length ? 'Not a registered printer' : 'No printers registered'));
    const nozzles = printer?.nozzles?.length ? printer.nozzles : ['0.2', '0.4', '0.6', '0.8'];
    const nozzleSel = h('select', {class: 'input', id: 'pb-nozzle', onchange: set('nozzle', true)}, nozzles.map(n => h('option', {value: n, selected: n === f.nozzle}, `${n} mm`)));
    const ntype = h('select', {class: 'input', id: 'pb-ntype', onchange: set('nozzle_type')}, o.nozzle_types.map(n => h('option', {value: n, selected: n === f.nozzle_type}, n.replace(/_/g, ' '))));
    const plate = h('select', {class: 'input', id: 'pb-plate', onchange: set('plate')}, o.plates.map(p => h('option', {value: p.id, selected: p.id === f.plate}, p.label)));
    const slicerSel = h('select', {class: 'input', id: 'pb-slicer', onchange: set('slicer', true)}, o.slicers.map(s => h('option', {value: s.id, selected: s.id === f.slicer}, s.label)));
    const prodSel = h('select', {class: 'input', id: 'pb-product', onchange: e => { f.filament_id = e.target.value ? Number(e.target.value) : null; f.spool_id = null; }},
      f.kind !== 'filament' ? h('option', {value: ''}, 'Any filament (optional)') : null,
      f.spool_id ? h('option', {value: '', selected: true}, `Spool #${f.spool_id}`) : null,
      st.products.map(p => h('option', {value: p.id, selected: !f.spool_id && p.id === f.filament_id}, [p.vendor, p.name, p.material ? `(${p.material})` : ''].filter(Boolean).join(' '))));
    const bases = (o.bases[f.kind] || []).filter(b => f.kind !== 'filament' || !f.filament_id || b.filament_id === f.filament_id);
    const official = f.kind === 'process' ? (o.official[f.slicer]?.process || []).filter(n => printer?.model && n.endsWith(`@${printer.model} ${f.nozzle} nozzle`)) : [];
    const baseSel = h('select', {class: 'input', id: 'pb-base', onchange: e => { const v = e.target.value; f.base_profile = v.startsWith('p:') ? v.slice(2) : ''; f.base_official = v.startsWith('o:') ? v.slice(2) : ''; }},
      h('option', {value: ''}, f.kind === 'process' ? 'Best official preset for the objective' : f.kind === 'machine' ? 'Official machine preset' : 'Best matching profile, else specifications'),
      bases.length ? h('optgroup', {label: 'Your Printport profiles'}, bases.map(b => h('option', {value: 'p:' + b.id, selected: b.id === f.base_profile}, `${b.name} · v${b.version} · ${b.state}`))) : null,
      official.length ? h('optgroup', {label: `Official ${o.slicers.find(s => s.id === f.slicer).label} presets`}, official.map(n => h('option', {value: 'o:' + n, selected: n === f.base_official}, n))) : null);
    const machines = (o.bases.machine || []).filter(m => !m.nozzle || m.nozzle === f.nozzle);
    const needMachine = f.kind === 'process' && !printer?.model;
    const machineSel = f.kind === 'process' ? h('select', {class: 'input', id: 'pb-machine', onchange: set('machine_profile')},
      h('option', {value: ''}, printer?.model ? `Official ${printer.model} limits` : 'No machine profile (limits unknown)'),
      machines.map(m => h('option', {value: m.id, selected: m.id === f.machine_profile}, `${m.name}${m.printer_model ? ' · ' + m.printer_model : ''} · ${m.state}`))) : null;
    const objSel = h('div', {class: 'seg wrap', role: 'radiogroup', 'aria-label': 'Objective'}, o.objectives.map(x => h('button', {type: 'button', role: 'radio', 'aria-pressed': String(f.objective === x.id), onclick: e => { f.objective = x.id; for (const b of e.currentTarget.parentNode.children) b.setAttribute('aria-pressed', String(b === e.currentTarget)); }}, x.label)));
    const req = h('textarea', {class: 'input', id: 'pb-req', rows: 3, maxlength: 1000, placeholder: 'Optional, e.g. "outdoor bracket, no supports, quiet printing"', oninput: set('requirements')}, f.requirements);
    const status = h('div', {class: 'status-line', role: 'status', 'aria-live': 'polite'}, st.error ? h('span', {class: 'err'}, st.error) : null);
    const aiNote = o.ai.available ? `AI: ${o.ai.providers.join(' → ')} (your routing for "Print profiles")` : 'No AI provider is available for profiles; you can still build from the evidence without AI.';
    const go = (useAI) => async () => {
      if (f.kind === 'filament' && !f.filament_id && !f.spool_id) { st.error = 'Choose a filament product or spool.'; render(host); return; }
      if (f.objective === 'custom' && !f.requirements.trim()) { st.error = 'Describe your custom requirements.'; render(host); return; }
      st.busy = true; st.error = null;
      const ticket = st.requestTicket = (st.requestTicket || 0) + 1, sent = JSON.stringify(f), route = location.hash, btns = host.querySelectorAll('.pb-go'); btns.forEach(b => { b.disabled = true; });
      status.replaceChildren(h('span', {class: 'spinner', 'aria-hidden': 'true'}), ' ', useAI ? 'Collecting evidence and asking the AI… this can take up to a minute.' : 'Collecting evidence…');
      try {
        const proposal = await json('POST', '/api/profiles/ai/generate', {kind: f.kind, slicer: f.slicer, printer_id: f.printer_id || null, nozzle: f.nozzle,
          nozzle_type: f.nozzle_type, plate: f.plate, filament_id: f.spool_id ? null : f.filament_id, spool_id: f.spool_id, objective: f.objective,
          requirements: f.requirements.trim() || null, use_ai: useAI, machine_profile_id: f.kind === 'process' && f.machine_profile ? f.machine_profile : null, base: f.base_profile ? {profile_id: f.base_profile} : f.base_official ? {official: f.base_official} : null});
        // a late answer for a form that has since changed (another type, product or page) is dropped
        // dropped when the form changed, the page was left (a hidden section stays connected) or a newer request runs
        if (ticket !== st.requestTicket || st.form !== f || JSON.stringify(f) !== sent || !host.isConnected || location.hash !== route) {
          if (ticket === st.requestTicket) { st.busy = false; if (host.isConnected) render(host); }
          return;
        }
        st.proposal = proposal; st.decisions = {}; st.showAll = false;
      } catch (e) { if (ticket !== st.requestTicket) return; st.error = e.message; if (!host.isConnected) { st.busy = false; return; } }
      st.busy = false; render(host);
      host.querySelector('.pb-review')?.scrollIntoView({behavior: 'smooth', block: 'start'});
    };
    return h('article', {class: 'card pb-form'},
      h('div', {class: 'card-head'}, h('span', {html: icon('spark', 'class="ico"')}).firstChild, h('h2', {}, st.optimize ? 'Optimize a profile with AI' : 'Create a profile with AI'), h('span', {class: 'grow'}),
        h('a', {class: 'btn sm ghost', href: '#/profiles'}, 'Back to profiles')),
      field('pb-type', 'Profile type', typeSeg),
      h('div', {class: 'grid-3'}, field('pb-printer', 'Printer', printerSel), field('pb-nozzle', 'Nozzle', nozzleSel), field('pb-ntype', 'Nozzle type', ntype),
        field('pb-plate', 'Build plate', plate), field('pb-slicer', 'Target slicer', slicerSel), field('pb-product', f.kind === 'filament' ? 'Filament' : 'Filament (for speed limits)', prodSel)),
      printer && !printer.model && f.kind !== 'filament' ? h('p', {class: 'notice warn small'}, 'This printer has no official presets in Printport. Import its machine and process presets from your slicer (Profiles → Machine / Process → Import preset) and start from them; limits that are missing stay unknown and are never guessed.') : null,
      field('pb-base', 'Start from', baseSel),
      machineSel ? field('pb-machine', needMachine ? 'Printer limits from (machine profile)' : 'Printer limits from', machineSel) : null,
      field('pb-obj', 'Objective', objSel),
      field('pb-req', st.optimize ? 'What should improve?' : 'Additional requirements', req),
      h('p', {class: 'small faint'}, aiNote),
      h('div', {class: 'edit-actions'},
        h('button', {class: 'btn primary pb-go', type: 'button', disabled: st.busy || !o.ai.available, onclick: go(true), html: icon('spark') + 'Generate proposal'}),
        h('button', {class: 'btn pb-go', type: 'button', disabled: st.busy, onclick: go(false)}, 'Evidence only (no AI)')),
      status);
  }

  /* ---------- review ---------- */
  function decisionFor(row) {
    const d = st.decisions[row.key] || (st.decisions[row.key] = {});
    return d;
  }
  function editor(row, d, onchange) {
    const id = `pb-edit-${row.key}`;
    if (row.kind === 'enum') return h('select', {class: 'input sm', id, 'aria-label': `Edit ${row.label}`, onchange: e => { d.value = e.target.value || undefined; onchange(); }},
      h('option', {value: ''}, 'Edit…'), row.choices.map(c => h('option', {value: c, selected: d.value === c}, c)));
    if (row.kind === 'bool') return h('select', {class: 'input sm', id, 'aria-label': `Edit ${row.label}`, onchange: e => { d.value = e.target.value === '' ? undefined : e.target.value === '1'; onchange(); }},
      h('option', {value: ''}, 'Edit…'), h('option', {value: '1', selected: d.value === true}, 'On'), h('option', {value: '0', selected: d.value === false}, 'Off'));
    return h('input', {class: 'input sm', id, type: 'number', step: 'any', min: row.min ?? null, max: row.max ?? null, inputmode: 'decimal', placeholder: 'Edit…', 'aria-label': `Edit ${row.label}`,
      value: d.value ?? '', oninput: e => { d.value = e.target.value === '' ? undefined : Number(e.target.value); onchange(); }});
  }
  function finalValue(row) {
    const d = st.decisions[row.key] || {};
    if (d.value !== undefined) return [d.value, 'manual'];
    if (d.use_calculated && row.calculated) return [row.calculated.value, 'calculated'];
    const accept = d.accept ?? row.accept;
    if (accept && (row.status === 'changed' || row.status === 'warning')) return [row.value, 'ai'];
    if (accept && row.status === 'conflict' && d.override_calibrated) return [row.suggested, 'ai'];
    return [row.base, row.base_source];
  }
  function rowView(row) {
    const d = decisionFor(row);
    const [cls, text] = STATUS[row.status] || STATUS.unchanged;
    const result = h('span', {class: 'pb-final'});
    const refresh = () => { const [v, s] = finalValue(row); result.replaceChildren(h('strong', {}, fmtVal(row, v)), ' ', chip(s)); };
    const acceptBox = (row.status === 'changed' || row.status === 'warning' || row.status === 'conflict')
      ? h('label', {class: 'check small'}, h('input', {type: 'checkbox', checked: row.status === 'conflict' ? !!d.override_calibrated : (d.accept ?? row.accept),
          onchange: e => { if (row.status === 'conflict') { d.override_calibrated = e.target.checked; d.accept = e.target.checked; } else d.accept = e.target.checked; if (e.target.checked && d.use_calculated) { d.use_calculated = false; calc?.setAttribute('aria-pressed', 'false'); } refresh(); }}),
          row.status === 'conflict' ? ' Replace calibrated value' : ' Accept')
      : null;
    const calc = row.calculated ? h('button', {class: 'btn sm ghost', type: 'button', title: row.calculated.reason, onclick: e => { d.use_calculated = !d.use_calculated; e.currentTarget.setAttribute('aria-pressed', String(!!d.use_calculated)); if (d.use_calculated && acceptBox) { d.accept = false; d.override_calibrated = false; const box = acceptBox.querySelector('input'); if (box) box.checked = false; } refresh(); }, 'aria-pressed': String(!!d.use_calculated)}, `Use ${row.calculated.value}${row.unit ? ' ' + row.unit : ''}`) : null;
    const proposed = row.status === 'unchanged' ? h('span', {class: 'faint small'}, 'No change')
      : h('div', {}, h('strong', {}, fmtVal(row, row.status === 'changed' || row.status === 'warning' ? row.value : row.suggested)), ' ',
          row.status === 'changed' || row.status === 'warning' ? chip('ai') : null,
          row.confidence ? h('span', {class: 'small faint'}, ` · ${row.confidence} confidence`) : null,
          (row.reason || row.ai_reason) && row.status !== 'unchanged' ? h('p', {class: 'small muted pb-why'}, row.status === 'conflict' || row.status === 'rejected' ? row.ai_reason : row.reason) : null);
    refresh();
    return h('div', {class: `pb-row st-${row.status}`, role: 'row'},
      h('div', {class: 'pb-c pb-name', role: 'rowheader'}, h('strong', {}, row.label), h('span', {class: `pill ${cls}`}, text)),
      h('div', {class: 'pb-c', role: 'cell', 'data-label': 'Base'}, h('strong', {}, fmtVal(row, row.base)), ' ', chip(row.base_source),
        row.base_source && row.status === 'unchanged' && row.reason ? h('p', {class: 'small faint pb-why'}, row.reason) : null,
        row.url && (row.base_source === 'official' || row.base_source === 'verified') ? h('a', {class: 'small', href: row.url, target: '_blank', rel: 'noopener noreferrer'}, 'Source') : null),
      h('div', {class: 'pb-c', role: 'cell', 'data-label': 'Proposal'}, proposed,
        row.issues?.length ? h('ul', {class: 'pb-issues small'}, row.issues.map(i => h('li', {}, i))) : null),
      h('div', {class: 'pb-c pb-decide', role: 'cell', 'data-label': 'Decision'}, acceptBox, row.lock === 'owner' ? h('span', {class: 'small faint lock-note', html: icon('lock') + ' Locked by you'}) : editor(row, d, refresh), calc, h('div', {class: 'small'}, 'Saved: ', result)));
  }

  function reviewCard(host) {
    const p = st.proposal;
    const rows = p.fields;
    const interesting = rows.filter(r => r.status !== 'unchanged' || r.calculated || r.issues?.length);
    const visible = st.showAll ? rows.filter(r => r.base !== null || r.status !== 'unchanged') : interesting;
    const counts = Object.fromEntries(['changed', 'warning', 'conflict', 'rejected'].map(s => [s, rows.filter(r => r.status === s).length]));
    const ai = p.ai || {};
    const head = h('div', {class: 'pb-summary'},
      h('p', {}, h('strong', {}, `${TYPE_TEXT[p.kind]} profile`), ' for ', p.context?.printer_label || 'any printer', ` · ${p.request?.nozzle} mm`, p.context?.material_label ? ` · ${p.context.material_label}` : '', ` · ${st.opts.objectives.find(o => o.id === p.objective)?.label}`),
      p.base?.official ? h('p', {class: 'small muted'}, 'Base: ', p.base.official_url ? h('a', {href: p.base.official_url, target: '_blank', rel: 'noopener noreferrer'}, p.base.official) : p.base.official, ' (official preset)') : null,
      p.base?.printport ? h('p', {class: 'small muted'}, `Base: your profile "${p.base.printport.name}" v${p.base.printport.version} (${p.base.printport.state})`) : null,
      ai.ok ? h('p', {class: 'small muted'}, `AI: ${ai.provider || 'provider'}${ai.model ? ' · ' + ai.model : ''}${ai.cached ? ' · from cache' : ''}${ai.fallback ? ' · fallback provider' : ''}`)
        : ai.used ? h('p', {class: 'notice warn small'}, `The AI did not answer (${ai.error || 'unavailable'}). The proposal below uses the evidence only.`)
          : h('p', {class: 'small muted'}, 'Built from the evidence only (no AI).'),
      p.summary ? h('p', {class: 'pb-ai-summary'}, p.summary) : null,
      p.notes?.length ? h('ul', {class: 'small'}, p.notes.map(n => h('li', {}, n))) : null,
      p.context?.unverified?.length ? h('p', {class: 'notice warn small'}, `Not known for this printer: ${p.context.unverified.join(', ')}. Printport never guesses these; speeds and accelerations are not raised above your current values.`) : null,
      (p.compatibility || []).map(c => h('p', {class: 'notice warn small'}, c)),
      p.preserved ? h('p', {class: 'notice small'}, `${p.preserved.count} other settings from the ${p.preserved.format === 'orcaslicer' ? 'OrcaSlicer' : 'Creality Print'} preset “${p.preserved.name}”${p.preserved.gcode.length ? ', including custom G-code (' + p.preserved.gcode.join(', ') + ')' : ''}, are kept exactly as imported. They are not shown to the AI and are not changed.`) : null,
      p.ignored?.length ? h('details', {class: 'small'}, h('summary', {}, `${p.ignored.length} AI suggestion(s) ignored`), h('ul', {}, p.ignored.map(i => h('li', {}, i)))) : null,
      h('div', {class: 'chips'}, [['changed', 'AI changes'], ['warning', 'need a check'], ['conflict', 'calibrated conflicts'], ['rejected', 'not applied']].filter(([k]) => counts[k]).map(([k, t]) => h('span', {class: 'tag'}, `${counts[k]} ${t}`))));
    const evidence = h('details', {class: 'pb-evidence'}, h('summary', {}, `Evidence (${(p.evidence || []).length} source${(p.evidence || []).length === 1 ? "" : "s"})`),
      h('ul', {}, (p.evidence || []).map(e => h('li', {}, chip(e.source), ' ', e.url ? h('a', {href: e.url, target: '_blank', rel: 'noopener noreferrer'}, e.label) : e.label, h('span', {class: 'small faint'}, ` · ${e.fields} field${e.fields === 1 ? '' : 's'}`)))),
      p.context?.limits && Object.keys(p.context.limits).length ? h('p', {class: 'small muted'}, 'Machine limits used: ' + Object.entries(p.context.limits).map(([k, v]) => `${k.replace(/_/g, ' ')} ${v}`).join(', ')) : null);
    const table = h('div', {class: 'pb-table', role: 'table', 'aria-label': 'Proposed settings'},
      h('div', {class: 'pb-row pb-headrow', role: 'row'}, ['Setting', p.base?.printport ? 'Current' : 'Base', 'AI proposal', 'Your decision'].map(t => h('div', {class: 'pb-c', role: 'columnheader'}, t))),
      visible.length ? visible.map(rowView) : h('p', {class: 'small muted', style: 'padding:12px'}, 'No changes proposed. Show all settings to review or edit the base values.'));
    const toggle = h('button', {class: 'btn sm ghost', type: 'button', onclick: () => { st.showAll = !st.showAll; render(host); }}, st.showAll ? 'Show only changes' : `Show all settings (${rows.filter(r => r.base !== null || r.status !== 'unchanged').length})`);
    return h('article', {class: 'card pb-review'},
      h('div', {class: 'card-head'}, h('h2', {}, 'Review the proposal'), h('span', {class: 'grow'}), toggle),
      head, evidence, table, saveBox(host));
  }

  function saveBox(host) {
    const p = st.proposal, f = st.form;
    const obj = st.opts.objectives.find(o => o.id === p.objective)?.label || '';
    const model = p.request?.printer_model?.replace(/^Creality /, '') || '';
    const prod = p.product ? [p.product.vendor, p.product.name].filter(Boolean).join(' ') : '';
    const defName = p.base?.printport ? `${p.base.printport.name} (optimized)` : p.kind === 'filament' ? `${prod} @ ${model} ${p.request.nozzle} · ${obj}` : `${model} ${p.request.nozzle} ${p.kind === 'machine' ? 'machine' : obj}`;
    const name = h('input', {class: 'input', id: 'pb-name', maxlength: 120, value: defName.trim()});
    const base = p.base?.printport;
    const target = h('select', {class: 'input', id: 'pb-target', onchange: () => { conf.hidden = !(target.value === 'version' && base?.state === 'calibrated'); }},
      h('option', {value: 'new'}, 'Save as a new profile'), base ? h('option', {value: 'version'}, `New version of "${base.name}"`) : null);
    const confBox = h('input', {type: 'checkbox', id: 'pb-confirm'});
    const conf = h('label', {class: 'check small', hidden: true}, confBox, ' I understand this calibrated profile becomes uncalibrated ("Suggested") until I validate it again.');
    const status = h('p', {class: 'status-line', role: 'status', 'aria-live': 'polite'});
    const btn = h('button', {class: 'btn primary', type: 'button', onclick: async () => {
      const decisions = Object.fromEntries(Object.entries(st.decisions).filter(([, d]) => Object.keys(d).length));
      const body = {decisions};
      if (target.value === 'version') { body.profile_id = base.id; body.expected_version = base.version; body.confirm_calibrated = confBox.checked; }
      else { body.name = name.value.trim(); if (!body.name) { status.textContent = 'Enter a profile name.'; return; } }
      btn.disabled = true; status.replaceChildren(h('span', {class: 'spinner', 'aria-hidden': 'true'}), ' Saving…');
      try {
        const out = await json('POST', `/api/profiles/ai/${encodeURIComponent(p.id)}/save`, body);
        st.opts = null;
        location.hash = `#/profiles/p/${out.id}`;
      } catch (e) { status.textContent = `Not saved: ${e.message}`; btn.disabled = false; }
    }}, 'Save as suggested profile');
    return h('div', {class: 'pb-save'},
      h('div', {class: 'grid-2'}, field('pb-target', 'Save', target), field('pb-name', 'Profile name', name)), conf,
      h('p', {class: 'small faint'}, 'Saving creates a profile marked "Suggested" (uncalibrated). Export it for your slicer from the profile page, print a test, then record a validation result. Nothing is sent to the printer.'),
      h('div', {class: 'edit-actions'}, btn), status);
  }

  /* ---------- calibration assistant ---------- */
  async function diagnose(profile, onDone) {
    const dlg = $('diag-dialog') || document.body.appendChild(h('dialog', {id: 'diag-dialog', class: 'cal-dialog diag-dialog', 'aria-labelledby': 'diag-title'}));
    let o;
    try { o = await options(); } catch (e) { alert(e.message); return; }
    const photos = [];
    const thumbs = h('div', {class: 'diag-thumbs'});
    const status = h('div', {class: 'status-line', role: 'status', 'aria-live': 'polite'});
    const drawThumbs = () => thumbs.replaceChildren(...photos.map((p, i) => h('figure', {}, h('img', {src: `/api/uploads/${p}`, alt: `Photo ${i + 1}`}),
      h('button', {class: 'icon-btn', type: 'button', 'aria-label': `Remove photo ${i + 1}`, onclick: () => { photos.splice(i, 1); drawThumbs(); }, html: icon('x')}))));
    const uploads = photoPicker(photos, status, () => drawThumbs(), busy => { run.disabled = busy || !(o.ai.available || o.ai.vision_available); }), fileIn = uploads.input;
    const issues = new Set();
    const issueChips = h('div', {class: 'filter-row'}, o.issues.map(i => h('button', {type: 'button', class: 'filter-chip', 'aria-pressed': 'false', onclick: e => { issues.has(i.id) ? issues.delete(i.id) : issues.add(i.id); e.currentTarget.setAttribute('aria-pressed', String(issues.has(i.id))); }}, i.label)));
    const problem = h('textarea', {class: 'input', id: 'diag-problem', rows: 3, maxlength: 1500, placeholder: 'What do you see? Which model, which part of the print, what changed recently?'});
    const result = h('div', {class: 'diag-result'});
    const run = h('button', {class: 'btn primary', type: 'button', disabled: !(o.ai.available || o.ai.vision_available), html: icon('spark') + 'Analyse', onclick: async () => {
      if (uploads.pending()) { status.textContent = 'Wait until the photos have uploaded.'; return; }
      if (!photos.length && !problem.value.trim()) { status.textContent = 'Add a photo or describe the problem.'; return; }
      if (photos.length && !o.ai.vision_available) { status.textContent = 'No AI provider with image support is available for diagnosis. Remove the photos or add a vision model in Settings → AI providers.'; return; }
      run.disabled = true; status.replaceChildren(h('span', {class: 'spinner', 'aria-hidden': 'true'}), ' Analysing… this can take up to a minute.');
      try {
        const out = await json('POST', `/api/profiles/${encodeURIComponent(profile.id)}/ai/diagnose`, {images: photos, issues: [...issues], problem: problem.value.trim() || null});
        status.textContent = '';
        result.replaceChildren(diagnosisView(profile, out.id, out.diagnosis, out.ai, dlg, onDone));
        result.scrollIntoView({behavior: 'smooth', block: 'start'});
      } catch (e) { status.textContent = `Not analysed: ${e.message}`; }
      run.disabled = false;
    }});
    dlg.replaceChildren(h('div', {class: 'cal-body'},
      h('div', {class: 'card-head'}, h('h2', {id: 'diag-title'}, 'AI calibration assistant'), h('span', {class: 'grow'}), h('button', {class: 'icon-btn', type: 'button', 'aria-label': 'Close', onclick: () => dlg.close(), html: icon('x')})),
      h('p', {class: 'small muted'}, `Profile: ${profile.name} (v${profile.version}, ${profile.state}). The assistant sees this profile, the printer and filament, earlier calibrations and recent prints.`),
      h('div', {class: 'field'}, h('span', {class: 'label'}, 'Photos (up to 4; iPhone HEIC works)'), thumbs,
        h('label', {class: 'btn sm', style: 'margin-top:6px'}, h('span', {html: icon('camera')}).firstChild, 'Add photos', fileIn)),
      h('div', {class: 'field'}, h('span', {class: 'label'}, 'Problem'), issueChips),
      field('diag-problem', 'Description', problem),
      h('p', {class: 'small faint'}, o.ai.vision_available ? `Photos go to: ${o.ai.vision_providers.join(' → ')} (your routing for "Print problem diagnosis").` : 'No AI provider with image support is configured; a text-only description still works.'),
      h('div', {class: 'edit-actions'}, run, h('button', {class: 'btn ghost', type: 'button', onclick: () => dlg.close()}, 'Close')), status, result));
    if (!dlg.open) dlg.showModal();
  }

  function diagnosisView(profile, cid, d, ai, dlg, onDone) {
    const LIKE = {high: 'bad', medium: 'warn', low: ''};
    const chosen = new Map();
    const status = h('p', {class: 'status-line', role: 'status', 'aria-live': 'polite'});
    const calibrated = profile.state === 'calibrated' || d.adjustments.some(a => a.calibrated);
    const confBox = h('input', {type: 'checkbox'});
    const mode = h('select', {class: 'input sm', 'aria-label': 'Apply as'}, h('option', {value: 'version'}, 'New version of this profile'), h('option', {value: 'new'}, 'New profile (copy)'));
    const adj = d.adjustments.length ? h('ul', {class: 'diag-adj'}, d.adjustments.map(a => {
      const ok = a.status !== 'rejected';
      // the control follows the setting's type, so booleans and choices show (and send) their real value
      const val = a.kind === 'bool'
        ? h('select', {class: 'input sm', disabled: !ok, 'aria-label': `Value for ${a.label}`}, h('option', {value: '1', selected: a.value === true}, 'On'), h('option', {value: '0', selected: a.value === false}, 'Off'))
        : a.kind === 'enum'
          ? h('select', {class: 'input sm', disabled: !ok, 'aria-label': `Value for ${a.label}`}, (a.choices || []).map(c => h('option', {value: c, selected: a.value === c}, c)))
          : h('input', {class: 'input sm', type: a.kind === 'text' ? 'text' : 'number', step: 'any', value: a.value ?? '', disabled: !ok, 'aria-label': `Value for ${a.label}`});
      val.dataset.kind = a.kind || 'number';
      const box = h('input', {type: 'checkbox', disabled: !ok, onchange: e => { e.target.checked ? chosen.set(a.key, val) : chosen.delete(a.key); }});
      return h('li', {class: ok ? '' : 'rejected'},
        h('label', {class: 'check'}, box, h('strong', {}, ` ${a.label}`), h('span', {class: 'small muted'}, ` ${a.current ?? 'unset'} → `)), val, a.unit ? h('span', {class: 'small faint'}, ` ${a.unit}`) : null,
        h('span', {class: 'small faint'}, ` · ${a.confidence} confidence`),
        a.reason ? h('p', {class: 'small muted'}, a.reason) : null,
        a.issues?.length ? h('ul', {class: 'pb-issues small'}, a.issues.map(i => h('li', {}, i))) : null);
    })) : h('p', {class: 'small muted'}, 'No setting changes suggested.');
    const apply = h('button', {class: 'btn primary sm', type: 'button', disabled: !d.adjustments.some(a => a.status !== 'rejected'), onclick: async () => {
      if (!chosen.size) { status.textContent = 'Tick the adjustments to apply.'; return; }
      const values = {};
      for (const [k, input] of chosen) {
        const kind = input.dataset.kind, raw = input.value.trim();
        if (raw === '') { status.textContent = 'Enter a value for every ticked adjustment.'; return; }
        values[k] = kind === 'bool' ? raw === '1' : kind === 'enum' || kind === 'text' ? raw : Number(raw);
        if (typeof values[k] === 'number' && !Number.isFinite(values[k])) { status.textContent = 'Check the edited values.'; return; }
      }
      if (calibrated && mode.value === 'version' && !confBox.checked) { status.textContent = 'Confirm that the calibrated profile becomes uncalibrated, or apply as a new profile.'; return; }
      apply.disabled = true; status.textContent = 'Applying…';
      try {
        const out = await json('POST', `/api/profiles/${encodeURIComponent(profile.id)}/ai/diagnose/${encodeURIComponent(cid)}/apply`,
          {accept: [...chosen.keys()], values, expected_version: profile.version, as_new: mode.value === 'new', confirm_calibrated: confBox.checked});
        dlg.close(); onDone?.(out);
      } catch (e) { status.textContent = `Not applied: ${e.message}`; apply.disabled = false; }
    }}, 'Apply selected');
    return h('div', {},
      h('div', {class: 'notice warn small'}, h('span', {html: icon('info')}).firstChild, h('span', {}, 'Possible causes, not a definitive diagnosis. Confirm with a calibration test before relying on a change.')),
      d.summary ? h('p', {}, d.summary) : null,
      d.observations?.length ? h('div', {}, h('h3', {class: 'edit-h'}, 'What the assistant sees'), h('ul', {class: 'small'}, d.observations.map(x => h('li', {}, x)))) : null,
      d.causes?.length ? h('div', {}, h('h3', {class: 'edit-h'}, 'Possible causes'), h('ul', {class: 'diag-causes'}, d.causes.map(c => h('li', {}, h('span', {class: 'pill ' + (LIKE[c.likelihood] || '')}, `${c.likelihood} likelihood`), ' ', h('strong', {}, c.issue), ': ', c.cause, c.evidence ? h('p', {class: 'small faint'}, c.evidence) : null)))) : null,
      h('h3', {class: 'edit-h'}, 'Suggested adjustments'), adj,
      d.adjustments.some(a => a.status !== 'rejected') ? h('div', {class: 'edit-actions'}, mode, apply) : null,
      calibrated ? h('label', {class: 'check small'}, confBox, ' This changes a calibrated profile; it becomes "Suggested" until validated again.') : null, status,
      d.tests?.length ? h('div', {}, h('h3', {class: 'edit-h'}, 'Tests to confirm'), h('ul', {class: 'small'}, d.tests.map(t => h('li', {}, h('strong', {}, t.name), ` — ${t.why}`, t.how ? h('p', {class: 'faint'}, t.how) : null)))) : null,
      d.caveats?.length ? h('ul', {class: 'small faint'}, d.caveats.map(c => h('li', {}, c))) : null,
      h('p', {class: 'small faint'}, `${ai?.provider || 'AI'}${ai?.model ? ' · ' + ai.model : ''}${ai?.cached ? ' · from cache' : ''}. Recorded in this profile's calibration history.`));
  }

  /* ---------- before / after: did an applied adjustment help? ---------- */
  const OUTCOMES = [['improved', 'Improved'], ['partly', 'Partly improved'], ['no_change', 'No change'], ['worse', 'Worse']];
  function compareView(before, after, beforeValues, changes, unit = k => k.replace(/_/g, ' ')) {
    const col = (title, ids) => h('div', {class: 'ba-col'}, h('strong', {class: 'small'}, title),
      ids?.length ? h('div', {class: 'diag-thumbs'}, ids.map((id, i) => h('a', {href: `/api/uploads/${id}`, target: '_blank', rel: 'noopener'}, h('img', {src: `/api/uploads/${id}`, alt: `${title} photo ${i + 1}`, loading: 'lazy'}))))
        : h('p', {class: 'small faint'}, 'No photos'));
    return h('div', {class: 'ba'},
      h('div', {class: 'ba-grid'}, col('Before', before), col('After', after)),
      changes && Object.keys(changes).length ? h('p', {class: 'small muted'}, 'Changed: ', Object.entries(changes).map(([k, v]) => `${unit(k)} ${beforeValues?.[k] ?? '—'} → ${v}`).join(', ')) : null);
  }
  /* Up to four photos. Selected files reserve their slots until uploaded, and submitting waits for them; a
     failed upload frees its slot so the file can be chosen again. */
  function photoPicker(photos, status, redraw, setBusy) {
    let pending = 0;
    const input = h('input', {type: 'file', accept: 'image/*,.heic,.heif', multiple: true, hidden: true, onchange: async e => {
      const files = [...e.target.files].slice(0, Math.max(0, 4 - photos.length - pending));
      e.target.value = '';
      if (!files.length) { status.textContent = 'Up to 4 photos.'; return; }
      pending += files.length; setBusy(true);
      for (const file of files) {
        status.replaceChildren(h('span', {class: 'spinner', 'aria-hidden': 'true'}), ` Uploading ${file.name}…`);
        try {
          const r = await fetch('/api/uploads', {method: 'POST', credentials: 'same-origin', headers: {'Content-Type': file.type || 'application/octet-stream', 'X-Printport-Request': '1'}, body: file});
          const d = await r.json().catch(() => ({}));
          if (!r.ok) throw new Error(typeof d.detail === 'string' ? d.detail : `Upload failed (${r.status})`);
          photos.push(d.id); redraw(); status.textContent = '';
        } catch (err) { status.textContent = `${file.name}: ${err.message} (choose it again to retry)`; }
        finally { pending -= 1; }
      }
      setBusy(pending > 0);
    }});
    return {input, pending: () => pending};
  }
  function outcome(profile, adjustment, diagnosis, onDone) {
    const dlg = $('ba-dialog') || document.body.appendChild(h('dialog', {id: 'ba-dialog', class: 'cal-dialog diag-dialog', 'aria-labelledby': 'ba-title'}));
    const photos = [];
    const status = h('div', {class: 'status-line', role: 'status', 'aria-live': 'polite'});
    const before = diagnosis?.result?.photos || [];
    const preview = h('div', {});
    const draw = () => preview.replaceChildren(compareView(before, photos, adjustment.inputs?.before, adjustment.result));
    const uploads = photoPicker(photos, status, () => draw(), busy => { save.disabled = busy; }), fileIn = uploads.input;
    let choice = null;
    const seg = h('div', {class: 'seg wrap', role: 'radiogroup', 'aria-label': 'Result'}, OUTCOMES.map(([v, t]) => h('button', {type: 'button', role: 'radio', 'aria-pressed': 'false', onclick: e => { choice = v; for (const b of e.currentTarget.parentNode.children) b.setAttribute('aria-pressed', String(b === e.currentTarget)); }}, t)));
    const note = h('textarea', {class: 'input', id: 'ba-note', rows: 2, maxlength: 500, placeholder: 'Optional: what changed in the print'});
    const save = h('button', {class: 'btn primary', type: 'button', onclick: async () => {
      if (uploads.pending()) { status.textContent = 'Wait until the photos have uploaded.'; return; }
      if (!choice) { status.textContent = 'Choose how the print turned out.'; return; }
      save.disabled = true;
      try {
        await json('POST', `/api/profiles/${encodeURIComponent(profile.id)}/ai/outcome`, {adjustment_id: adjustment.id, outcome: choice, photos, note: note.value.trim() || null});
        dlg.close(); onDone?.();
      } catch (e) { status.textContent = `Not saved: ${e.message}`; save.disabled = false; }
    }}, 'Save result');
    draw();
    dlg.replaceChildren(h('div', {class: 'cal-body'},
      h('div', {class: 'card-head'}, h('h2', {id: 'ba-title'}, 'Did the adjustment help?'), h('span', {class: 'grow'}), h('button', {class: 'icon-btn', type: 'button', 'aria-label': 'Close', onclick: () => dlg.close(), html: icon('x')})),
      h('p', {class: 'small muted'}, 'Print the same model with the adjusted profile, add photos of the result, and compare them with the photos from the diagnosis. Your answer is kept in the profile history; it does not change settings or mark the profile calibrated.'),
      preview,
      h('label', {class: 'btn sm', style: 'margin:8px 0'}, h('span', {html: icon('camera')}).firstChild, 'Add after photos', fileIn),
      h('div', {class: 'field'}, h('span', {class: 'label'}, 'Result'), seg),
      field('ba-note', 'Note', note),
      h('div', {class: 'edit-actions'}, save, h('button', {class: 'btn ghost', type: 'button', onclick: () => dlg.close()}, 'Cancel')), status));
    if (!dlg.open) dlg.showModal();
  }

  return {show, diagnose, outcome, compareView, OUTCOMES};
}
