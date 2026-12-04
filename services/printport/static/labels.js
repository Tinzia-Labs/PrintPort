// Labels & label designer (reference 11): designer, batch print, RFID / NFC tag
// management and print history.
//
// Printing a label never changes inventory. The QR code carries Spoolman's own spool
// URI (web+spoolman:s-<id>), so labels stay readable by Spoolman's scanner and by
// every existing Spoolman-compatible label already on a spool.
//
// Tags: linking a tag UID to a spool goes through the Spoolman-compatible inventory API
// (/api/v1/spool/<id>/tag), which refuses a UID that already identifies something else
// (409). Moving such a tag is a separate, confirmed step. Programming (writing) tags is
// gated and not available.
import {spoolSVG} from '/static/spool.js';

export const SPOOL_QR_PREFIX = 'web+spoolman:s-';
export const spoolQR = id => SPOOL_QR_PREFIX + id;

const SIZES = {
  standard: {label: 'Standard', w: 58, h: 40},
  compact: {label: 'Compact', w: 40, h: 30},
  large: {label: 'Large', w: 70, h: 50},
  sheet: {label: 'Sheet (2×4)', w: 99.1, h: 67.7, sheet: true},     // A4 2×4 stock: 99.1 × 67.7 mm labels
  custom: {label: 'Custom', w: 50, h: 30},
};
const FIELDS = [
  ['qr', 'QR code (inventory / spool ID)', true], ['manufacturer', 'Manufacturer', true], ['material', 'Material', true],
  ['color', 'Color (with swatch)', true], ['spoolId', 'Spool ID', true], ['weight', 'Weight (remaining / total)', true],
  ['diameter', 'Diameter', true], ['temps', 'Nozzle and bed temperature', true],
];
const STYLES = [['clean', 'Clean'], ['bold', 'Bold'], ['minimal', 'Minimal']];
const DEFAULTS = {size: 'standard', w: 58, h: 40, mode: 'thermal', orientation: 'horizontal', text: 'm', style: 'clean', accent: true,
  fields: Object.fromEntries(FIELDS.map(([k, , on]) => [k, on]))};
const TAG_FORMATS = [['', 'Unknown / not sure'], ['ntag', 'NTAG (generic NFC sticker)'], ['openprinttag', 'OpenPrintTag'], ['opentag3d', 'OpenTag3D'],
  ['creality', 'Creality CFS'], ['bambu', 'Bambu Lab'], ['tigertag', 'TigerTag'], ['qidi', 'QIDI'], ['prusa', 'Prusa']];
const W = {'Content-Type': 'application/json', 'X-Printport-Request': '1'};

export function initLabels(ctx) {
  const {$, h, icon, store, isNum, fmtG, spoolColors, nominal, loadInventory, getInventory} = ctx;
  let settings = loadSettings();
  let templates = [], history = [], templateId = store.get('printport-label-template-id', '') || '';
  const selected = new Set();
  let tab = 'designer', previewId = null, material = '', query = '';
  let zoom = Number(store.get('printport-label-zoom', '2')) || 2;
  const tagState = {uid: '', format: '', spoolId: null, result: null, busy: false, conflict: null, tags: {}};

  function loadSettings() {
    try {
      const saved = JSON.parse(store.get('printport-label-template', '{}'));
      const fields = {...DEFAULTS.fields, ...(saved.fields || {})};
      if (saved.fields && 'nominal' in saved.fields && !('weight' in saved.fields)) fields.weight = saved.fields.nominal || saved.fields.remaining;
      return {...DEFAULTS, ...saved, fields};
    } catch { return structuredClone(DEFAULTS); }
  }
  const dims = () => settings.size === 'custom' ? {w: settings.w, h: settings.h} : {w: SIZES[settings.size]?.w || 58, h: SIZES[settings.size]?.h || 40};
  const getJSON = url => fetch(url, {credentials: 'same-origin', cache: 'no-store'}).then(r => r.ok ? r.json() : Promise.reject(new Error(String(r.status))));
  async function send(method, url, body) {
    const r = await fetch(url, {method, credentials: 'same-origin', headers: W, body: body === undefined ? undefined : JSON.stringify(body)});
    const data = r.status === 204 ? {} : await r.json().catch(() => ({}));
    return {ok: r.ok, status: r.status, data};
  }
  const errText = d => typeof d?.detail === 'string' ? d.detail : d?.message || 'Request failed';
  const spoolsList = () => (getInventory().spools || []).filter(s => s.archived !== true);
  const byId = id => (getInventory().spools || []).find(s => s.id === id);
  const spoolName = s => s ? `${s.filament?.manufacturer || 'Unknown'} ${s.filament?.material || ''} · ${s.filament?.name || 'Unnamed'}`.replace(/\s+/g, ' ') : '';

  async function loadServer() {
    const [t, hh] = await Promise.allSettled([getJSON('/api/labels/templates'), getJSON('/api/labels/history')]);
    if (t.status === 'fulfilled') templates = t.value.templates || [];
    if (hh.status === 'fulfilled') history = hh.value.history || [];
  }

  // ---- the label itself --------------------------------------------------------
  function labelNode(spool, {snapshot = new Date()} = {}) {
    const {w, h: hgt} = dims();
    const f = settings.fields, horizontal = settings.orientation === 'horizontal';
    const scale = ({s: .85, m: 1, l: 1.18}[settings.text] || 1) * Math.max(.7, Math.min(1.5, hgt / 40));
    const fil = spool.filament || {};
    const colors = spoolColors(spool);
    const node = h('div', {class: `pl-label pl-${settings.style || 'clean'}` + (horizontal ? '' : ' vertical') + (settings.accent && colors.length ? ' accent' : ''),
      style: `width:${w}mm;height:${hgt}mm;--fs:${scale.toFixed(3)}` + (colors.length ? `;--acc:${colors.length > 1 ? `linear-gradient(180deg,${colors.join(',')})` : colors[0]}` : '')});
    const top = h('div', {class: 'pl-top'});
    if (f.qr) {
      const qrMm = Math.max(11, Math.min(horizontal ? hgt * .52 : w * .42, horizontal ? w * .4 : hgt * .4));
      const svg = window.printportQR(spoolQR(spool.id));
      svg.setAttribute('style', `width:${qrMm.toFixed(1)}mm;height:${qrMm.toFixed(1)}mm`);
      svg.setAttribute('role', 'img'); svg.setAttribute('aria-label', `QR code for spool ${spool.id}`);
      top.append(svg);
    }
    const text = h('div', {class: 'pl-text'});
    if (f.manufacturer) text.append(h('div', {class: 'pl-maker'}, fil.manufacturer || 'Unknown maker'));
    if (f.material) text.append(h('div', {class: 'pl-material'}, fil.material || 'Material unknown'));
    if (f.color) text.append(h('div', {class: 'pl-color'}, colors.length ? h('span', {class: 'pl-swatch', style: `background:${colors.length > 1 ? `linear-gradient(90deg,${colors.join(',')})` : colors[0]}`}) : null, h('span', {}, fil.name || 'Unnamed')));
    top.append(text);
    node.append(top);
    const row1 = [];
    if (f.spoolId) row1.push(['Spool ID', `#${spool.id}`]);
    if (f.weight) {
      const total = isNum(spool.initial_weight) ? spool.initial_weight : nominal(spool);
      row1.push([`Weight · ${snapshot.toLocaleDateString()}`, `${isNum(spool.remaining_weight) ? fmtG(spool.remaining_weight) : '—'} / ${total ? fmtG(total) : '—'}`]);
    }
    if (row1.length) node.append(h('div', {class: 'pl-row'}, row1.map(([k, v]) => h('div', {}, h('small', {}, k), h('b', {}, v)))));
    const row2 = [];
    if (f.diameter) row2.push(['Ø', isNum(fil.diameter) ? `${fil.diameter} mm` : '—']);
    if (f.temps) {
      row2.push(['Nozzle', isNum(fil.settings_extruder_temp) ? `${fil.settings_extruder_temp} °C` : '—']);
      row2.push(['Bed', isNum(fil.settings_bed_temp) ? `${fil.settings_bed_temp} °C` : '—']);
    }
    if (row2.length) node.append(h('div', {class: 'pl-row pl-row-small'}, row2.map(([k, v]) => h('div', {}, h('small', {}, k), h('b', {}, v)))));
    return node;
  }

  // ---- page ----------------------------------------------------------------------
  function render() {
    const host = $('labels-app'); if (!host) return;
    const inv = getInventory();
    host.replaceChildren();
    const tabs = [['designer', 'Label Designer', 'brush'], ['batch', 'Batch Print', 'layers'], ['tags', 'RFID / NFC', 'live'], ['history', 'Print History', 'history']];
    const bar = h('div', {class: 'tabs big-tabs lbl-tabs', role: 'tablist', 'aria-label': 'Labels'});
    for (const [key, label, ico] of tabs) bar.append(h('button', {type: 'button', role: 'tab', 'aria-selected': String(tab === key), tabindex: tab === key ? '0' : '-1', html: icon(ico) + `<span>${label}</span>`,
      onclick: () => { tab = key; location.hash = key === 'designer' ? '#/labels' : `#/labels/${key}`; },
      onkeydown: e => { const i = tabs.findIndex(t => t[0] === key); if (e.key === 'ArrowRight' || e.key === 'ArrowLeft') { e.preventDefault(); const k = tabs[(i + (e.key === 'ArrowRight' ? 1 : tabs.length - 1)) % tabs.length][0]; location.hash = k === 'designer' ? '#/labels' : `#/labels/${k}`; } }}));
    host.append(bar);
    if (inv.status !== 'ok') {
      host.append(h('div', {class: 'card empty'}, inv.status === 'error' ? 'Inventory unavailable; labels need spool records.' : 'Loading spools…'));
      return;
    }
    if (tab === 'history') return host.append(historyPanel());
    if (tab === 'tags') return host.append(h('div', {class: 'labels-grid tags'}, tagPanel(true), tagSpoolPanel()));
    if (tab === 'batch') return host.append(h('div', {class: 'labels-grid batch'}, selectionPanel(), batchPanel()));
    host.append(h('div', {class: 'labels-grid'}, templatePanel(), previewPanel(), h('div', {class: 'lbl-side'}, selectionPanel(), tagPanel(false))));
  }

  function cardHead(ico, title, sub, ...extra) {
    return h('div', {class: 'lbl-head'}, h('span', {class: 'lbl-ico', html: icon(ico)}), h('div', {class: 'grow'}, h('h2', {}, title), sub ? h('p', {}, sub) : null), ...extra);
  }

  function templatePanel() {
    const card = h('article', {class: 'card lbl-card'});
    card.append(cardHead('layers', 'Label Template', 'Choose a template, size, and printer type.'));
    const modeSeg = h('div', {class: 'seg lbl-seg', role: 'group', 'aria-label': 'Printer type'});
    for (const [k, l, ico] of [['thermal', 'Thermal (Label Printer)', 'printer'], ['sheet', 'Label Sheet (Adhesive)', 'labels']])
      modeSeg.append(h('button', {type: 'button', 'aria-pressed': String(settings.mode === k), html: icon(ico) + `<span>${l}</span>`,
        onclick: () => update({mode: k, size: k === 'sheet' ? 'sheet' : settings.size === 'sheet' ? 'standard' : settings.size})}));
    card.append(h('p', {class: 'label'}, 'Printer Type'), modeSeg);
    const sel = h('select', {class: 'input', id: 'lbl-template', onchange: e => applyTemplate(e.target.value)},
      h('option', {value: ''}, `Spool Label – ${SIZES[settings.size]?.label || 'Custom'} (${dims().w} × ${dims().h} mm)`),
      templates.map(t => { const o = h('option', {value: t.id}, `${t.name}${t.is_default ? ' (default)' : ''}`); if (t.id === templateId) o.selected = true; return o; }));
    card.append(h('div', {class: 'field'}, h('label', {for: 'lbl-template'}, 'Template'), h('div', {class: 'lbl-tpl-row'}, sel,
      templateId ? h('button', {class: 'icon-btn', type: 'button', title: 'Delete this saved template', 'aria-label': 'Delete saved template', html: icon('trash'), onclick: deleteTemplate}) : null)));
    const sizes = h('div', {class: 'size-grid', role: 'radiogroup', 'aria-label': 'Label size'});
    for (const [k, s] of Object.entries(SIZES)) sizes.append(h('button', {type: 'button', class: 'size-opt', role: 'radio', 'aria-checked': String(settings.size === k),
      onclick: () => update({size: k, mode: s.sheet ? 'sheet' : settings.mode === 'sheet' && k !== 'custom' ? 'thermal' : settings.mode})},
      h('span', {class: 'size-thumb' + (s.sheet ? ' sheet' : ''), style: `aspect-ratio:${(k === 'custom' ? settings.w : s.w)}/${(k === 'custom' ? settings.h : s.h)}`}, s.sheet ? Array.from({length: 8}, () => h('i')) : [h('i', {class: 'q'}), h('i', {class: 't'})]),
      h('strong', {}, s.label), h('small', {}, k === 'custom' ? `${settings.w} × ${settings.h} mm` : `${s.w} × ${s.h} mm`)));
    card.append(sizes);
    if (settings.size === 'custom') {
      const num = (key, label) => h('div', {class: 'field'}, h('label', {for: 'lbl-' + key}, label), h('input', {class: 'input', id: 'lbl-' + key, type: 'number', min: '20', max: '150', step: '1', value: String(settings[key]),
        onchange: e => { const v = Math.round(Number(e.target.value)); if (v >= 20 && v <= 150) update({[key]: v}); else e.target.value = settings[key]; }}));
      card.append(h('div', {class: 'grid-2'}, num('w', 'Width (mm)'), num('h', 'Height (mm)')));
    }
    card.append(h('div', {class: 'lbl-sub'}, h('span', {class: 'lbl-ico sm', html: icon('scan')}), h('div', {}, h('h3', {}, 'Label Fields'), h('p', {}, 'Choose what to show on the label.'))));
    const fields = h('fieldset', {class: 'field-list lbl-fields'}, h('legend', {class: 'sr-only'}, 'Label fields'));
    for (const [k, l] of FIELDS) {
      const id = 'lbl-f-' + k;
      const box = h('input', {type: 'checkbox', id, onchange: e => update({fields: {...settings.fields, [k]: e.target.checked}})});
      box.checked = !!settings.fields[k];
      fields.append(h('label', {for: id, class: 'check lbl-field'}, h('span', {class: 'grip', 'aria-hidden': 'true'}, '⋮⋮'), box, h('span', {class: 'grow'}, l)));
    }
    card.append(fields);
    card.append(h('div', {class: 'lbl-actions'},
      h('button', {class: 'btn', type: 'button', html: icon('history') + 'Reset to Default', onclick: () => { settings = structuredClone(DEFAULTS); templateId = ''; save(); render(); }}),
      h('button', {class: 'btn', type: 'button', html: icon('save') + 'Save as Template', onclick: saveTemplate})));
    card.append(h('p', {class: 'small faint', id: 'lbl-tpl-status', role: 'status'}));
    return card;
  }

  function previewPanel() {
    const card = h('article', {class: 'card lbl-card'});
    const list = spoolsList();
    if (!previewId || !list.some(s => s.id === previewId)) previewId = [...selected][0] ?? list[0]?.id ?? null;
    const spool = list.find(s => s.id === previewId);
    const zoomSel = h('select', {class: 'input lbl-zoom', id: 'lbl-zoom', onchange: e => { zoom = Number(e.target.value); store.set('printport-label-zoom', String(zoom)); render(); }},
      [[1, '100%'], [1.5, '150%'], [2, '200%'], [3, '300%']].map(([v, l]) => { const o = h('option', {value: String(v)}, l); if (v === zoom) o.selected = true; return o; }));
    card.append(cardHead('eye', 'Live Label Preview', 'This is how your label will look when printed.', h('label', {class: 'sr-only', for: 'lbl-zoom'}, 'Preview zoom'), zoomSel));
    const stage = h('div', {class: 'label-stage'});
    if (spool && window.printportQR) stage.append(h('div', {class: 'lbl-zoomwrap', style: `zoom:${zoom}`}, labelNode(spool)));
    else stage.append(h('p', {class: 'muted'}, spool ? 'QR generator still loading…' : 'No active spools to preview.'));
    card.append(stage);
    requestAnimationFrame(() => {     // never wider than the stage: shrink the zoom on small screens
      const wrap = stage.querySelector('.lbl-zoomwrap'), lbl = wrap?.firstChild;
      if (!wrap || !lbl) return;
      const fit = (stage.clientWidth - 40) / lbl.offsetWidth;
      if (fit < zoom) wrap.style.zoom = String(Math.max(.5, fit));
    });
    if (spool) {
      const pick = h('select', {class: 'input', id: 'lbl-preview-spool', onchange: e => { previewId = Number(e.target.value); render(); }},
        list.map(s => { const o = h('option', {value: String(s.id)}, `#${s.id} · ${spoolName(s)}`); if (s.id === previewId) o.selected = true; return o; }));
      card.append(h('div', {class: 'field'}, h('label', {for: 'lbl-preview-spool'}, 'Preview spool'), pick));
    }
    card.append(h('div', {class: 'lbl-sub'}, h('span', {class: 'lbl-ico sm', html: icon('brush')}), h('div', {}, h('h3', {}, 'Design Options'), h('p', {}, 'Customize the look and layout of your label.'))));
    const opt = (id, label, key, options) => h('div', {class: 'field'}, h('label', {for: id}, label),
      h('select', {class: 'input', id, onchange: e => update({[key]: e.target.value})}, options.map(([v, l]) => { const o = h('option', {value: v}, l); if (settings[key] === v) o.selected = true; return o; })));
    const accent = h('input', {type: 'checkbox', role: 'switch', id: 'lbl-accent', class: 'switch', onchange: e => update({accent: e.target.checked})});
    accent.checked = !!settings.accent;
    card.append(h('div', {class: 'lbl-design'}, opt('lbl-style', 'Style', 'style', STYLES), opt('lbl-text', 'Text Size', 'text', [['s', 'Small'], ['m', 'Medium'], ['l', 'Large']]),
      opt('lbl-orient', 'Layout', 'orientation', [['horizontal', 'Horizontal'], ['vertical', 'Vertical']]),
      h('div', {class: 'field'}, h('label', {for: 'lbl-accent'}, 'Accent / Color Bar'), accent)));
    const last = spool && history.find(r => (r.spool_ids || []).map(Number).includes(spool.id));
    card.append(h('div', {class: 'lbl-print-row'},
      h('button', {class: 'btn lg', type: 'button', disabled: spool && last ? null : true, title: last ? `Last printed ${new Date(last.at * 1000).toLocaleString()}` : 'This spool has no printed label yet',
        html: icon('history') + 'Reprint Label', onclick: () => printLabels([spool], 'reprint')}),
      h('button', {class: 'btn primary lg', type: 'button', disabled: spool ? null : true, html: icon('printer') + 'Print Label', onclick: () => printLabels([spool])})));
    card.append(h('p', {class: 'small faint'}, `Printed black on white at exact size. The QR encodes ${spool ? spoolQR(spool.id) : 'web+spoolman:s-<id>'}, the same spool URI Spoolman uses, so existing Spoolman labels and scanners keep working. Weight is a printed snapshot.`));
    return card;
  }

  function selectionPanel() {
    const card = h('article', {class: 'card lbl-card'});
    const list = spoolsList();
    const materials = [...new Set(list.map(s => s.filament?.material).filter(Boolean))].sort();
    const q = query.toLowerCase();
    const shown = list.filter(s => (!material || s.filament?.material === material) && (!q || [s.id, s.filament?.manufacturer, s.filament?.name, s.filament?.material, s.location].join(' ').toLowerCase().includes(q)));
    card.append(cardHead('layers', `Batch Print (${selected.size} Selected)`, 'Select multiple spools to print labels in one job.',
      h('button', {class: 'btn sm', type: 'button', onclick: () => { selected.clear(); render(); }}, 'Clear'),
      h('button', {class: 'btn sm', type: 'button', onclick: () => { shown.forEach(s => selected.add(s.id)); render(); }}, 'Select All')));
    const search = h('input', {class: 'input', type: 'search', id: 'lbl-search', placeholder: 'Search spools…', value: query, autocomplete: 'off',
      oninput: e => { query = e.target.value; const pos = e.target.selectionStart; render(); const n = $('lbl-search'); n.focus(); n.setSelectionRange(pos, pos); }});
    const matSel = h('select', {class: 'input', id: 'lbl-material', 'aria-label': 'Filter by material', onchange: e => { material = e.target.value; render(); }},
      h('option', {value: ''}, 'All Materials'), materials.map(m => { const o = h('option', {value: m}, m); if (m === material) o.selected = true; return o; }));
    card.append(h('div', {class: 'lbl-filter'}, h('label', {class: 'sr-only', for: 'lbl-search'}, 'Search spools'), search, matSel));
    const ul = h('div', {class: 'pick-list', role: 'group', 'aria-label': 'Spools to print'});
    for (const s of shown) {
      const id = 'lbl-pick-' + s.id;
      const box = h('input', {type: 'checkbox', id, onchange: e => { e.target.checked ? selected.add(s.id) : selected.delete(s.id); previewId = s.id; render(); }});
      box.checked = selected.has(s.id);
      const colors = spoolColors(s);
      const total = isNum(s.initial_weight) ? s.initial_weight : nominal(s);
      ul.append(h('label', {class: 'pick', for: id}, box, h('span', {class: 'pick-spool', html: spoolSVG({colors, fill: isNum(s.remaining_weight) && total ? Math.min(1, s.remaining_weight / total) : .8, title: ''})}),
        h('span', {class: 'pick-main'}, h('strong', {}, `${s.filament?.manufacturer || 'Unknown'} ${s.filament?.material || ''}`), h('small', {}, `${s.filament?.name || 'Unnamed'}${isNum(s.filament?.diameter) ? ` · ${s.filament.diameter} mm` : ''}`)),
        h('span', {class: 'pick-meta'}, h('span', {class: 'mono'}, `#${s.id}`), h('small', {}, `${isNum(s.remaining_weight) ? fmtG(s.remaining_weight) : '—'} / ${total ? fmtG(total) : '—'}`))));
    }
    if (!shown.length) ul.append(h('p', {class: 'muted'}, 'No spools match.'));
    card.append(ul);
    const chosen = list.filter(s => selected.has(s.id));
    card.append(h('div', {class: 'pick-foot'}, h('span', {class: 'muted small'}, `${chosen.length} spools selected | Total labels: ${chosen.length}`),
      h('button', {class: 'btn primary', type: 'button', disabled: chosen.length ? null : true, html: icon('printer') + 'Print Selected', onclick: () => printLabels(chosen)})));
    return card;
  }

  function batchPanel() {
    const card = h('article', {class: 'card lbl-card'});
    const chosen = spoolsList().filter(s => selected.has(s.id));
    const {w, h: hh} = dims();
    card.append(cardHead('printer', 'Labels to Print', `${SIZES[settings.size]?.label || 'Custom'} · ${w} × ${hh} mm · ${settings.mode === 'sheet' ? 'Label sheet' : 'Thermal printer'}. The design comes from the Label Designer tab.`));
    if (!chosen.length) { card.append(h('p', {class: 'muted'}, 'Select spools on the left.')); return card; }
    const sheet = h('div', {class: 'label-stage batch-sheet'});
    if (window.printportQR) for (const s of chosen) sheet.append(labelNode(s));
    card.append(sheet, h('div', {class: 'pick-foot'}, h('span', {class: 'muted small'}, `${chosen.length} labels · printing never changes inventory`),
      h('button', {class: 'btn primary', type: 'button', html: icon('printer') + `Print ${chosen.length} Labels`, onclick: () => printLabels(chosen)})));
    return card;
  }

  async function printLabels(spools, kind = 'print') {
    if (!spools.length || !window.printportQR) return;
    const root = $('print-root'); root.replaceChildren();
    // the fixed 2×4 grid is for the predefined stock only; custom sizes on a sheet flow at their own size
    root.className = settings.mode !== 'sheet' ? 'thermal' : settings.size === 'sheet' ? 'sheet' : 'sheet-custom';
    const snapshot = new Date();
    for (const s of spools) root.append(labelNode(s, {snapshot}));
    const {w, h: hh} = dims();
    let style = $('print-page-style');
    if (!style) { style = document.createElement('style'); style.id = 'print-page-style'; document.head.append(style); }
    // A4 2×4 sheets (99.1 × 67.7 mm labels): 13 mm top/bottom, 4.65 mm sides, 2.5 mm between the two columns
    style.textContent = settings.mode === 'sheet' ? '@page{size:A4;margin:13mm 4.65mm}' : `@page{size:${w}mm ${hh}mm;margin:0}`;
    const tpl = templates.find(t => t.id === templateId);
    // the history is a record, not a precondition: a failed request never blocks printing
    const r = await send('POST', '/api/labels/history', {spool_ids: spools.map(s => s.id), template: (tpl?.name || `${SIZES[settings.size]?.label || 'Custom'}${kind === 'reprint' ? ' (reprint)' : ''}`).slice(0, 80),
      size: `${w}×${hh} mm`, mode: settings.mode}).catch(() => ({ok: false}));
    if (r.ok) history = [r.data, ...history];
    window.print();
    render();
  }

  async function saveTemplate() {
    const name = (prompt('Template name', templates.find(t => t.id === templateId)?.name || `${SIZES[settings.size]?.label || 'Custom'} label`) || '').trim();
    if (!name) return;
    const same = templates.find(t => t.name.toLowerCase() === name.toLowerCase());
    if (same && !confirm(`Replace the saved template “${same.name}” with the current design?`)) return;
    const r = await send('POST', '/api/labels/templates', {name: name.slice(0, 80), settings, is_default: same?.is_default ? 1 : 0});
    if (r.ok && same) { await send('DELETE', `/api/labels/templates/${encodeURIComponent(same.id)}`); templates = templates.filter(t => t.id !== same.id); }
    if (!r.ok) { const st = $('lbl-tpl-status'); if (st) st.textContent = errText(r.data); return; }
    templates = [...templates, r.data].sort((a, b) => a.name.localeCompare(b.name));
    templateId = r.data.id; store.set('printport-label-template-id', templateId);
    render(); const st = $('lbl-tpl-status'); if (st) st.textContent = `Saved “${name}”.`;
  }
  function applyTemplate(id) {
    templateId = id; store.set('printport-label-template-id', id);
    const t = templates.find(x => x.id === id);
    if (t) settings = {...DEFAULTS, ...t.settings, fields: {...DEFAULTS.fields, ...(t.settings.fields || {})}};
    save(); render();
  }
  async function deleteTemplate() {
    const t = templates.find(x => x.id === templateId);
    if (!t || !confirm(`Delete the saved template “${t.name}”? Labels already printed are not affected.`)) return;
    const r = await send('DELETE', `/api/labels/templates/${encodeURIComponent(t.id)}`);
    if (r.ok) { templates = templates.filter(x => x.id !== t.id); templateId = ''; store.set('printport-label-template-id', ''); render(); }
  }

  // ---- RFID / NFC ------------------------------------------------------------------
  function tagPanel(full) {
    const card = h('article', {class: 'card lbl-card lbl-tags'});
    card.append(cardHead('live', 'RFID / NFC Tag Management', 'Identify a tag, or associate a tag with a spool. Programming tags is gated.'));
    const action = (ico, title, sub, onclick, gated) => h('button', {class: 'tag-action', type: 'button', disabled: gated ? true : null, onclick},
      h('span', {class: 'lbl-ico', html: icon(ico)}), h('span', {class: 'grow'}, h('strong', {}, title), h('small', {}, sub)),
      gated ? h('span', {class: 'pill warn'}, 'Gated') : h('span', {html: icon('right')}));
    const actions = h('div', {class: 'tag-actions'},
      action('link', 'Associate Existing Tag', 'Link a tag to the selected spool', () => openTagDialog('associate')),
      action('labels', 'Program New Tag', 'Writing tags needs separate approval and hardware validation', null, true),
      action('scan', 'Read Tag', 'Identify a tag by its UID or a spool QR code', () => openTagDialog('identify')));
    card.append(h('div', {class: 'tag-body'}, actions, h('div', {class: 'tag-art', 'aria-hidden': 'true', html: TAG_ART})));
    if (full) card.append(h('p', {class: 'small faint'}, 'NDEFReader' in window
      ? 'This browser supports Web NFC: Read Tag can take the UID straight from a tag held to the device. Tag payloads are never decoded into inventory automatically.'
      : 'This browser has no Web NFC (most desktop and iOS browsers). Type or paste the tag UID shown by your reader or printer app.'));
    return card;
  }

  function tagSpoolPanel() {
    const card = h('article', {class: 'card lbl-card'});
    const list = spoolsList();
    if (!tagState.spoolId || !byId(tagState.spoolId)) tagState.spoolId = previewId ?? list[0]?.id ?? null;
    const sp = byId(tagState.spoolId);
    card.append(cardHead('labels', 'Tags on a Spool', 'Each tag identifies exactly one spool. A spool can carry more than one tag.'));
    const pick = h('select', {class: 'input', id: 'tag-spool', onchange: e => { tagState.spoolId = Number(e.target.value); render(); }},
      list.map(s => { const o = h('option', {value: String(s.id)}, `#${s.id} · ${spoolName(s)}`); if (s.id === tagState.spoolId) o.selected = true; return o; }));
    card.append(h('div', {class: 'field'}, h('label', {for: 'tag-spool'}, 'Spool'), pick));
    const host = h('div', {class: 'tag-list'}, h('p', {class: 'muted small'}, 'Loading tags…'));
    card.append(host, h('div', {class: 'lbl-actions'}, h('button', {class: 'btn primary', type: 'button', disabled: sp ? null : true, html: icon('link') + 'Associate a tag', onclick: () => openTagDialog('associate')})));
    if (sp) loadTags(sp.id).then(tags => {
      host.replaceChildren(tags.length ? h('ul', {class: 'token-list'}, tags.map(t => h('li', {},
        h('span', {class: 'grow'}, h('strong', {class: 'mono'}, t.uid), h('small', {class: 'muted'}, ` ${t.format || 'format unknown'} · linked ${t.added ? new Date(t.added).toLocaleDateString() : ''}`)),
        h('button', {class: 'btn sm ghost', type: 'button', onclick: async () => {
          if (!confirm(`Unlink tag ${t.uid} from spool #${sp.id}? The tag will no longer identify this spool.`)) return;
          const r = await send('DELETE', `/api/v1/spool/${sp.id}/tag/${encodeURIComponent(t.uid)}`);
          if (!r.ok) alert(errText(r.data)); delete tagState.tags[sp.id]; render();
        }}, 'Unlink')))) : h('p', {class: 'muted small'}, 'No tags linked to this spool.'));
    }).catch(() => host.replaceChildren(h('p', {class: 'small muted'}, 'Tags unavailable.')));
    return card;
  }
  async function loadTags(spoolId) {
    if (tagState.tags[spoolId]) return tagState.tags[spoolId];
    const s = await getJSON(`/api/v1/spool/${spoolId}`);
    return (tagState.tags[spoolId] = s.tags || []);
  }

  function openTagDialog(mode) {
    const dlg = $('tag-dialog') || document.body.appendChild(h('dialog', {id: 'tag-dialog', class: 'cal-dialog', 'aria-labelledby': 'tag-title'}));
    const list = spoolsList();
    let spoolId = mode === 'associate' ? (tab === 'tags' ? tagState.spoolId : [...selected][0] ?? previewId) : null;
    const uid = h('input', {class: 'input mono', id: 'tag-uid', maxlength: 64, autocomplete: 'off', placeholder: mode === 'identify' ? 'Tag UID, e.g. 04:A2:B3:C4:D5:E6:F7, or a spool QR text' : 'Tag UID, e.g. 04A2B3C4D5E6F7'});
    const fmt = h('select', {class: 'input', id: 'tag-format'}, TAG_FORMATS.map(([v, l]) => h('option', {value: v}, l)));
    const spoolSel = h('select', {class: 'input', id: 'tag-target', onchange: e => { spoolId = Number(e.target.value); }},
      list.map(s => { const o = h('option', {value: String(s.id)}, `#${s.id} · ${spoolName(s)}`); if (s.id === spoolId) o.selected = true; return o; }));
    if (!spoolId && list[0]) spoolId = list[0].id;
    const out = h('div', {class: 'tag-out', role: 'status', 'aria-live': 'polite'});
    const nfcBtn = 'NDEFReader' in window ? h('button', {class: 'btn sm', type: 'button', html: icon('live') + 'Hold tag to device', onclick: async () => {
      try {
        const reader = new window.NDEFReader(); const ac = new AbortController();
        out.replaceChildren(h('p', {class: 'muted small'}, 'Waiting for a tag… (30 s)'));
        setTimeout(() => ac.abort(), 30000);
        await reader.scan({signal: ac.signal});
        reader.onreading = ev => { uid.value = ev.serialNumber || ''; ac.abort(); out.replaceChildren(h('p', {class: 'small'}, 'Tag read. The UID is filled in; nothing is written to the tag.')); };
      } catch (e) { out.replaceChildren(h('p', {class: 'bad-text small'}, `Web NFC unavailable: ${e.message || e}`)); }
    }}) : null;

    async function identify() {
      const v = uid.value.trim();
      if (!v) return;
      const qr = v.match(/^web\+spoolman:s-(\d+)$/i) || v.match(/^tinzia-spool:(\d+)$/i);   // labels printed by early versions
      if (qr) return showMatch(Number(qr[1]), null, 'Spool QR code');
      const r = await send('POST', '/api/v1/tag/scan', {uid: v, reader_id: 'printport-ui'});
      if (!r.ok) return out.replaceChildren(h('p', {class: 'bad-text'}, errText(r.data)));
      showMatch(r.data.matched_spool_id, r.data.matched_filament_id, r.data.uid);
    }
    function showMatch(spoolMatch, filamentMatch, what) {
      const s = spoolMatch ? byId(spoolMatch) : null;
      if (s) out.replaceChildren(h('div', {class: 'notice ok'}, h('span', {html: icon('check')}), h('span', {}, h('strong', {}, `${what} identifies spool #${s.id}`), h('br'), spoolName(s),
        h('br'), h('a', {href: `#/inventory/spool/${s.id}`, onclick: () => dlg.close()}, 'Open spool'))));
      else if (spoolMatch) out.replaceChildren(h('p', {}, `${what} identifies spool #${spoolMatch}, which is archived or not loaded.`));
      else if (filamentMatch) out.replaceChildren(h('p', {}, `${what} identifies a filament type (#${filamentMatch}), not one spool.`));
      else out.replaceChildren(h('div', {class: 'notice'}, h('span', {html: icon('info')}), h('span', {}, `${what} is not linked to anything. `,
        h('button', {class: 'btn sm', type: 'button', onclick: () => { mode = 'associate'; build(); uid.value = what; }}, 'Associate it with a spool'))));
    }
    async function associate(move = false) {
      const v = uid.value.trim();
      if (!v || !spoolId) return;
      if (move && tagState.conflict && tagState.conflict.uid !== v) {   // the confirmation was for another UID
        tagState.conflict = null;
        return out.replaceChildren(h('p', {class: 'bad-text'}, 'The UID changed after the conflict was shown. Associate it again to check it.'));
      }
      if (move && tagState.conflict) {
        const c = tagState.conflict;
        const del = await send('DELETE', c.spool_id ? `/api/v1/spool/${c.spool_id}/tag/${encodeURIComponent(v)}` : `/api/v1/filament/${c.filament_id}/tag/${encodeURIComponent(v)}`);
        if (!del.ok) return out.replaceChildren(h('p', {class: 'bad-text'}, `Could not unlink it from the current holder: ${errText(del.data)}`));
        if (c.spool_id) delete tagState.tags[c.spool_id];
      }
      const r = await send('POST', `/api/v1/spool/${spoolId}/tag`, {uid: v, format: fmt.value || null});
      if (r.status === 409) {
        tagState.conflict = {...r.data, uid: v};
        const holder = r.data.spool_id ? byId(r.data.spool_id) : null;
        const ack = h('input', {type: 'checkbox', id: 'tag-move-ack'});
        const moveBtn = h('button', {class: 'btn danger', type: 'button', disabled: true, onclick: () => associate(true)}, 'Move tag');
        ack.onchange = () => { moveBtn.disabled = !ack.checked; };
        return out.replaceChildren(h('div', {class: 'notice warn'}, h('span', {html: icon('alert')}), h('div', {},
          h('strong', {}, r.data.spool_id ? `This tag already identifies spool #${r.data.spool_id}` : `This tag already identifies filament #${r.data.filament_id}`),
          holder ? h('p', {class: 'small'}, spoolName(holder)) : null,
          h('p', {class: 'small'}, 'Moving it unlinks it from that record first. Scanning the tag will then bring up the spool you chose here instead.'),
          h('label', {class: 'check', for: 'tag-move-ack'}, ack, ' I have checked the physical tag and want to move it'), moveBtn)));
      }
      if (!r.ok) return out.replaceChildren(h('p', {class: 'bad-text'}, errText(r.data)));
      tagState.conflict = null; delete tagState.tags[spoolId];
      out.replaceChildren(h('div', {class: 'notice ok'}, h('span', {html: icon('check')}), h('span', {}, `Tag ${r.data.uid} now identifies spool #${spoolId}${move ? ' (moved)' : ''}.`)));
      if (tab === 'tags') { tagState.spoolId = spoolId; render(); }
    }
    function build() {
      tagState.conflict = null;
      const isId = mode === 'identify';
      dlg.replaceChildren(h('div', {class: 'cal-body'},
        h('div', {class: 'card-head'}, h('h2', {id: 'tag-title'}, isId ? 'Read Tag' : 'Associate Existing Tag'), h('span', {class: 'grow'}), h('button', {class: 'icon-btn', type: 'button', 'aria-label': 'Close', onclick: () => dlg.close(), html: icon('x')})),
        h('p', {class: 'small muted'}, isId ? 'Looks the tag up in your inventory. Nothing is created or changed.' : 'Links the tag UID to the spool. Nothing is written to the tag itself.'),
        h('div', {class: 'field'}, h('label', {for: 'tag-uid'}, isId ? 'Tag UID or QR text' : 'Tag UID'), h('div', {class: 'lbl-tpl-row'}, uid, nfcBtn)),
        isId ? null : h('div', {class: 'grid-2'}, h('div', {class: 'field'}, h('label', {for: 'tag-target'}, 'Spool'), spoolSel), h('div', {class: 'field'}, h('label', {for: 'tag-format'}, 'Tag format'), fmt)),
        out,
        h('div', {class: 'edit-actions'}, h('button', {class: 'btn primary', type: 'button', onclick: () => isId ? identify() : associate()}, isId ? 'Identify' : 'Associate tag'),
          h('button', {class: 'btn ghost', type: 'button', onclick: () => dlg.close()}, 'Close'))));
      uid.onkeydown = e => { if (e.key === 'Enter') { e.preventDefault(); isId ? identify() : associate(); } };
    }
    build();
    if (!dlg.open) dlg.showModal();
    uid.focus();
  }

  // ---- history -----------------------------------------------------------------
  function historyPanel() {
    const card = h('article', {class: 'card lbl-card'});
    card.append(cardHead('history', 'Print History', 'Every label print request, stored with the inventory. "Requested" means the print dialog was opened; Printport cannot see whether paper came out.'));
    if (!history.length) { card.append(h('p', {class: 'muted'}, 'No label print requests yet.')); return card; }
    card.append(h('div', {class: 'table-wrap'}, h('table', {class: 'spool-table'},
      h('thead', {}, h('tr', {}, ['When', 'Spools', 'Template', 'Size', 'Type', 'By', ''].map(t => h('th', {scope: 'col'}, t)))),
      h('tbody', {}, history.map(r => {
        const ids = (r.spool_ids || []).map(Number);
        const names = ids.map(i => byId(i)).filter(Boolean);
        return h('tr', {style: 'cursor:default'}, h('td', {}, new Date(r.at * 1000).toLocaleString()),
          h('td', {}, h('span', {class: 'mono'}, ids.map(i => '#' + i).join(' ')), names.length === 1 ? h('small', {class: 'muted', style: 'display:block'}, spoolName(names[0])) : names.length > 1 ? h('small', {class: 'muted', style: 'display:block'}, `${names.length} spools`) : null),
          h('td', {}, r.template || '—'), h('td', {}, r.size || '—'), h('td', {}, r.mode === 'sheet' ? 'Sheet' : 'Thermal'), h('td', {class: 'small muted'}, r.actor || ''),
          h('td', {}, h('button', {class: 'btn sm', type: 'button', disabled: names.length ? null : true, onclick: () => { names.forEach(s => selected.add(s.id)); location.hash = '#/labels/batch'; }}, 'Reprint')));
      })))));
    return card;
  }

  function update(patch) { settings = {...settings, ...patch}; save(); render(); }
  function save() { store.set('printport-label-template', JSON.stringify(settings)); }

  return {
    async show(preselect, sub) {
      if (preselect) { selected.add(preselect); previewId = preselect; }
      tab = ['batch', 'tags', 'history'].includes(sub) ? sub : 'designer';
      render();
      await Promise.all([loadInventory(), loadServer()]);
      render();
      if (!window.printportQR) setTimeout(render, 600);
    },
  };
}

const TAG_ART = `<svg viewBox="0 0 120 150" width="110" height="140"><g fill="none" stroke="currentColor" stroke-width="6" stroke-linecap="round" class="tag-waves"><path d="M30 38a42 42 0 0 1 60 0"/><path d="M42 50a25 25 0 0 1 36 0"/></g><circle cx="60" cy="62" r="5" fill="currentColor" class="tag-waves"/><rect x="30" y="76" width="60" height="66" rx="14" fill="#8a97a3"/><circle cx="60" cy="94" r="7" fill="#2a333c"/></svg>`;
