/* Ask AI: research a whole product or only its missing specifications (Add Spool and Spool details).
   Classic script: exposes window.PrintportAskAI.open(options).

   The server searches the catalogs and the manufacturer page first and asks the configured AI provider only
   for what is still missing. Every proposal shows its source, link, confidence and how it was obtained;
   AI-recalled values are labelled unverified and are not pre-selected. Values can be edited before saving,
   and nothing is saved until the owner presses the confirm button (onApply decides what saving means). */
(function () {
  'use strict';
  const FIELD_GROUPS = [
    ['Temperatures', ['nozzle_temp_min', 'nozzle_temp_max', 'bed_temp_min', 'bed_temp_max', 'chamber_temp']],
    ['Speeds and cooling', ['print_speed_min', 'print_speed_max', 'max_volumetric_speed', 'fan_min', 'fan_max']],
    ['Drying and handling', ['drying_temp', 'drying_hours', 'enclosure', 'min_nozzle_diameter']],
    ['Physical', ['density', 'diameter', 'weight', 'spool_weight']],
    ['Documents', ['data_sheet_url', 'safety_sheet_url']],
  ];
  const LABELS = {nozzle_temp_min: 'Nozzle min', nozzle_temp_max: 'Nozzle max', bed_temp_min: 'Bed min', bed_temp_max: 'Bed max',
    chamber_temp: 'Chamber', print_speed_min: 'Speed min', print_speed_max: 'Speed max', max_volumetric_speed: 'Max volumetric speed',
    fan_min: 'Fan min', fan_max: 'Fan max', drying_temp: 'Drying temperature', drying_hours: 'Drying time', enclosure: 'Enclosure',
    min_nozzle_diameter: 'Minimum nozzle', density: 'Density', diameter: 'Diameter', weight: 'Net filament weight',
    spool_weight: 'Empty spool weight', data_sheet_url: 'Technical data sheet', safety_sheet_url: 'Safety data sheet'};
  const ENCLOSURE = {required: 'Required', recommended: 'Recommended', not_needed: 'Not needed'};
  const STEP = {catalogs: 'Catalogs', manufacturer: 'Manufacturer page', 'manufacturer-ai': 'Manufacturer page (AI reading)', ai: 'AI recall'};
  const KIND_CLASS = {catalog: 'src-catalog', manufacturer: 'src-maker', 'ai-recall': 'src-ai'};

  function h(tag, attrs, ...kids) {
    const n = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs || {})) {
      if (v === null || v === undefined || v === false) continue;
      if (k === 'class') n.className = v;
      else if (k.startsWith('on')) n.addEventListener(k.slice(2), v);
      else n.setAttribute(k, v === true ? '' : v);
    }
    for (const c of kids.flat()) if (c !== null && c !== undefined && c !== '') n.append(c.nodeType ? c : String(c));
    return n;
  }
  const empty = v => v === null || v === undefined || v === '';
  const show = (key, v) => empty(v) ? '—' : key === 'enclosure' ? (ENCLOSURE[v] || v) : /_url$/.test(key) ? hostOf(v) : String(v);
  function hostOf(u) { try { return new URL(u).hostname; } catch { return u; } }
  function safeLink(u, text) { return /^https:\/\//.test(u || '') ? h('a', {href: u, target: '_blank', rel: 'noopener noreferrer nofollow'}, text || hostOf(u)) : null; }

  /** options: {product: {manufacturer, name, material, color_name, color_hex, diameter, net_weight, product_url},
   *  current: {key: value}, locked: [keys], manual: [keys], title, onApply: async items => message } */
  let seq = 0;
  function open(opts) {
    const uid = 'askai' + (++seq);
    const current = opts.current || {}, locked = new Set(opts.locked || []), manual = new Set(opts.manual || []);
    const missing = Object.keys(LABELS).filter(k => empty(current[k]));
    const dlg = h('dialog', {class: 'askai-dialog', 'aria-labelledby': uid + '-title'});
    const body = h('div', {class: 'askai-body'});
    const close = () => { dlg.close(); dlg.remove(); };
    dlg.append(h('div', {class: 'askai-head'}, h('h2', {id: uid + '-title'}, opts.title || 'Ask AI about this product'),
      h('button', {class: 'icon-btn', type: 'button', 'aria-label': 'Close', onclick: close}, '×')), body);
    document.body.append(dlg);
    dlg.addEventListener('cancel', e => { e.preventDefault(); close(); });
    dlg.showModal();
    chooser();

    function chooser() {
      const p = opts.product || {};
      const desc = [p.manufacturer, p.name, p.material, p.color_name].filter(Boolean).join(' · ');
      const boxes = {};
      let scope = missing.length ? 'missing' : 'all';
      const groupEls = FIELD_GROUPS.map(([g, keys]) => h('fieldset', {class: 'askai-group'}, h('legend', {}, g),
        ...keys.map(k => { boxes[k] = h('input', {type: 'checkbox', checked: scope === 'all' || empty(current[k])});
          return h('label', {class: 'askai-check'}, boxes[k], ` ${LABELS[k]}`, empty(current[k]) ? null : h('span', {class: 'faint small'}, ` (${show(k, current[k])})`)); })));
      const setScope = s => { scope = s; for (const [k, b] of Object.entries(boxes)) b.checked = s === 'all' || empty(current[k]); };
      const useAi = h('input', {type: 'checkbox', checked: true});
      const status = h('p', {class: 'small muted', role: 'status'});
      body.replaceChildren(
        h('p', {}, h('strong', {}, desc || 'This product')),
        p.product_url ? h('p', {class: 'small muted'}, 'Manufacturer page: ', safeLink(p.product_url)) : h('p', {class: 'small muted'}, 'No manufacturer product link yet: add one to let Printport read the manufacturer page.'),
        h('div', {class: 'askai-scope', role: 'radiogroup', 'aria-label': 'What to research'},
          h('label', {}, h('input', {type: 'radio', name: uid + '-scope', checked: scope === 'missing', onchange: () => setScope('missing')}), ` Missing specifications only (${missing.length})`),
          h('label', {}, h('input', {type: 'radio', name: uid + '-scope', checked: scope === 'all', onchange: () => setScope('all')}), ' The whole product')),
        h('details', {class: 'askai-fields'}, h('summary', {}, 'Choose individual specifications'), h('div', {class: 'askai-groups'}, groupEls)),
        h('ol', {class: 'askai-order small'},
          h('li', {}, 'Catalogs: Open Filament Database and SpoolmanDB'),
          h('li', {}, 'Manufacturer page, when the product has a link'),
          h('li', {}, h('label', {}, useAi, ' AI recall for anything still missing (uses your AI routing; results are unverified)'))),
        h('div', {class: 'askai-actions'}, h('button', {class: 'btn primary', type: 'button', onclick: () => {
          const fields = Object.entries(boxes).filter(([, b]) => b.checked).map(([k]) => k);
          if (!fields.length) { status.textContent = 'Choose at least one specification.'; return; }
          run(fields, useAi.checked, false);
        }}, 'Research'), h('button', {class: 'btn ghost', type: 'button', onclick: close}, 'Cancel')), status);
    }

    async function run(fields, useAi, refresh) {
      const p = opts.product || {};
      body.replaceChildren(h('div', {class: 'askai-progress', role: 'status'}, h('span', {class: 'spinner', 'aria-hidden': 'true'}),
        ' Searching catalogs', p.product_url ? ', reading the manufacturer page' : '', useAi ? ' and asking the AI for anything missing…' : '…'));
      let d;
      try {
        const r = await fetch('/api/ai/research/product', {method: 'POST', credentials: 'same-origin',
          headers: {'Content-Type': 'application/json', 'X-Printport-Request': '1'},
          body: JSON.stringify({manufacturer: p.manufacturer, name: p.name, material: p.material, color_name: p.color_name,
            color_hex: p.color_hex || null, diameter: p.diameter ?? null, net_weight: p.net_weight ?? null,
            product_url: p.product_url || null, fields, use_ai: useAi, refresh})});
        d = await r.json().catch(() => ({}));
        if (!r.ok) throw new Error(typeof d.detail === 'string' ? d.detail : d.detail?.message || `Research failed (${r.status})`);
      } catch (e) {
        body.replaceChildren(h('div', {class: 'notice warn'}, `Research failed: ${e.message}`),
          h('div', {class: 'askai-actions'}, h('button', {class: 'btn', type: 'button', onclick: chooser}, 'Back')));
        return;
      }
      results(d, fields, useAi);
    }

    function results(d, fields, useAi) {
      const rows = [], state = {};
      const steps = h('ul', {class: 'askai-steps'}, (d.steps || []).map(s => h('li', {class: 'step-' + s.status},
        h('strong', {}, STEP[s.step] || s.step), ' ', h('span', {class: 'pill ' + ({found: 'ok', failed: 'bad'}[s.status] || 'plain')},
          {found: `${s.fields} found`, none: 'Nothing found', skipped: 'Skipped', failed: 'Failed'}[s.status] || s.status),
        h('span', {class: 'small muted'}, ' ', s.detail || ''), s.url ? h('span', {class: 'small'}, ' · ', safeLink(s.url)) : null)));
      const table = h('table', {class: 'spool-table compact askai-table'},
        h('thead', {}, h('tr', {}, ['', 'Specification', 'Current', 'Proposed', 'Source'].map(t => h('th', {scope: 'col'}, t)))));
      const tbody = h('tbody');
      table.append(tbody);
      for (const key of d.wanted || fields) {
        const p = (d.proposals || {})[key];
        if (!p) continue;
        const lock = locked.has(key), mine = manual.has(key) && !empty(current[key]);
        const same = String(current[key] ?? '') === String(p.value);
        const kind = (d.fields[key] || {}).kind;
        const input = kind === 'enum'
          ? h('select', {class: 'input', 'aria-label': `Proposed ${LABELS[key]}`}, Object.entries(ENCLOSURE).map(([v, t]) => h('option', {value: v, selected: v === p.value}, t)))
          : h('input', {class: 'input', 'aria-label': `Proposed ${LABELS[key]}`, type: kind === 'url' ? 'url' : kind === 'num' ? 'number' : 'text', step: kind === 'num' ? 'any' : null, value: String(p.value)});
        const box = h('input', {type: 'checkbox', 'aria-label': `Save ${LABELS[key]}`, disabled: lock || same,
          checked: !lock && !same && empty(current[key]) && p.kind !== 'ai-recall'});
        state[key] = {p, input, box, original: String(p.value)};
        const src = h('div', {class: 'askai-src'},
          h('span', {class: 'src-chip ' + (KIND_CLASS[p.kind] || '')}, p.label),
          p.confidence ? h('span', {class: 'small faint'}, ` · ${p.confidence} confidence`) : null,
          p.model ? h('span', {class: 'small faint'}, ` · ${p.model}`) : null,
          p.url ? h('div', {class: 'small'}, safeLink(p.url)) : null,
          p.match ? h('div', {class: 'small faint'}, `Match: ${p.match}`) : null,
          p.method ? h('div', {class: 'small faint'}, p.method) : null,
          p.evidence ? h('blockquote', {class: 'small'}, `“${p.evidence}”`) : null,
          p.disagree ? h('div', {class: 'small warn-text'}, 'Sources disagree: ',
            (p.alternatives || []).map((a, i) => h('span', {}, i ? '; ' : '', `${a.label} says ${show(key, a.value)}`))) : null);
        input.addEventListener('input', () => { if (!lock) box.checked = true; });
        tbody.append(h('tr', {class: p.kind === 'ai-recall' ? 'row-ai' : null}, h('td', {}, box),
          h('td', {}, LABELS[key], lock ? h('div', {class: 'small faint'}, 'Locked') : mine ? h('div', {class: 'small faint'}, 'Entered by you') : null),
          h('td', {}, show(key, current[key])), h('td', {}, input), h('td', {}, src)));
        rows.push(key);
      }
      const notFound = (d.not_found || []).map(k => LABELS[k] || k);
      const status = h('p', {class: 'small', role: 'status'});
      const confirmBox = h('input', {type: 'checkbox', id: uid + '-confirm', class: 'askai-confirm-box'});
      const save = h('button', {class: 'btn primary', type: 'button', onclick: async () => {
        const chosen = Object.entries(state).filter(([, s]) => s.box.checked && !s.box.disabled);
        if (!chosen.length) { status.textContent = 'Select at least one value to save.'; return; }
        if (chosen.some(([, s]) => s.p.kind === 'ai-recall' && s.input.value === s.original) && !confirmBox.checked) {
          status.textContent = 'Some selected values are unverified AI recall. Tick the confirmation to save them.'; confirmBox.focus(); return;
        }
        const items = chosen.map(([key, s]) => {
          const raw = s.input.value.trim();
          const value = s.input.type === 'number' ? (raw === '' ? NaN : Number(raw)) : raw;   // blank is not 0
          const edited = raw !== s.original;
          const p = s.p;
          return {key, value, edited, overwrite: manual.has(key), source: {source: p.source, url: p.url, model: p.model, confidence: p.confidence,
            evidence: p.evidence, method: p.method, match: p.match}};
        });
        if (items.some(i => i.value === '' || (typeof i.value === 'number' && !Number.isFinite(i.value)))) { status.textContent = 'Check the edited values.'; return; }
        save.disabled = true; status.textContent = 'Saving…';
        try {
          const msg = await opts.onApply(items);
          status.textContent = msg || 'Saved.';
          setTimeout(close, 900);
        } catch (e) { status.textContent = `Not saved: ${e.message}`; save.disabled = false; }
      }}, opts.applyLabel || 'Save selected');
      body.replaceChildren(steps,
        rows.length ? table : h('p', {class: 'muted'}, 'No values were found for the selected specifications.'),
        notFound.length ? h('p', {class: 'small muted'}, `Not found: ${notFound.join(', ')}.`) : null,
        d.notes ? h('p', {class: 'small muted'}, `AI note: ${d.notes}`) : null,
        h('div', {class: 'notice'}, d.note || ''),
        rows.some(k => state[k].p.kind === 'ai-recall') ? h('label', {class: 'askai-confirm small', for: uid + '-confirm'}, confirmBox,
          ' I understand that values marked “AI recall (unverified)” are not manufacturer data and I have checked the ones I selected.') : null,
        h('div', {class: 'askai-actions'}, rows.length ? save : null,
          h('button', {class: 'btn ghost', type: 'button', onclick: () => run(fields, useAi, true)}, 'Research again'),
          h('button', {class: 'btn ghost', type: 'button', onclick: chooser}, 'Back'),
          h('button', {class: 'btn ghost', type: 'button', onclick: close}, 'Close')),
        status);
    }
  }
  window.PrintportAskAI = {open, LABELS};
})();
