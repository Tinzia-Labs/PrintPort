// Printers (reference 13): printer list, the four-step Add Printer wizard, and each
// printer's detail page (filament systems with spool assignment, camera, capabilities,
// sensors, diagnostics, connection settings). Printer requests are read-only, with one owner-authorised
// exception: switching the chamber light where the adapter has a validated command and the owner turned it on.
// Printport never sends other commands, changes printer settings or programs RFID tags.
import {baySpoolSVG, printerSVG, safeHex, spoolSVG} from '/static/spool.js';
import {renderUnit, slotMappingReliable, unitWidth} from '/static/hardware.js';
import {loadHardwareImages, pictureFor, renderPhoto, openPictureDialog} from '/static/hwphoto.js';

const API = '/api/printport/v1';
const LEVEL = {validated: ['ok', 'Physically validated'], fixture: ['info', 'Tested with recorded data'], implemented: ['', 'Implemented'], unsupported: ['plain', 'Unsupported']};
const BRANDS = [
  {id: 'bambu', name: 'Bambu Lab', adapter: 'bambu-lan', models: ['X1 Carbon', 'X1E', 'P1S', 'P1P', 'P2S', 'A1', 'A1 mini', 'H2D', 'H2S'], mark: 'B'},
  {id: 'creality', name: 'Creality', adapter: 'creality-k2', models: ['K2 Combo', 'K2 Plus Combo', 'K2 Pro Combo', 'K1C (Klipper)', 'K1 Max (Klipper)', 'Ender-3 V3 (Klipper)'], mark: 'C'},
  {id: 'prusa', name: 'Prusa', adapter: 'prusalink', models: ['CORE One', 'MK4S', 'MK4', 'MK3.9', 'XL', 'MINI+'], mark: 'P'},
  {id: 'anycubic', name: 'Anycubic', adapter: 'moonraker', models: ['Kobra 3 (Klipper / Rinkhals)', 'Kobra S1 (Klipper / Rinkhals)', 'Kobra 3 (stock firmware)'], mark: 'A'},
  {id: 'elegoo', name: 'Elegoo', adapter: 'moonraker', models: ['Neptune 4', 'Neptune 4 Pro', 'Neptune 4 Max', 'OrangeStorm Giga'], mark: 'E'},
  {id: 'sovol', name: 'Sovol', adapter: 'moonraker', models: ['SV08', 'SV07', 'SV06 Plus ACE'], mark: 'S'},
  {id: 'voron', name: 'Voron', adapter: 'moonraker', models: ['Voron 2.4', 'Trident', 'Voron 0.2', 'Switchwire'], mark: 'V'},
  {id: 'other', name: 'Other', adapter: 'moonraker', models: ['Klipper / Moonraker printer', 'No connection (manual)'], mark: '…'},
];
const FEEDER_NAME = {'external-holder': 'Spool holder', 'creality-cfs': 'Creality CFS','bambu-ams': 'Bambu AMS', 'bambu-ams-ht': 'Bambu AMS HT', 'bambu-ams-2-pro': 'Bambu AMS 2 Pro', 'bambu-ams-lite': 'Bambu AMS Lite', 'prusa-mmu3': 'Prusa MMU3',
  'anycubic-ace': 'Anycubic ACE Pro', 'happy-hare': 'Happy Hare MMU', afc: 'AFC (BoxTurtle)', external: 'External spool holder'};
const DECLARABLE = [['external', 'External spool holder', 1, 4], ['prusa-mmu3', 'Prusa MMU3', 5, 5], ['anycubic-ace', 'Anycubic ACE Pro', 4, 4],
  ['bambu-ams', 'Bambu AMS', 4, 4], ['bambu-ams-2-pro', 'Bambu AMS 2 Pro', 4, 4], ['bambu-ams-lite', 'Bambu AMS Lite', 4, 4], ['bambu-ams-ht', 'Bambu AMS HT', 1, 1],
  ['happy-hare', 'Happy Hare MMU', 8, 16], ['afc', 'BoxTurtle / AFC', 4, 8], ['creality-cfs', 'Creality CFS', 4, 4]];

// Only connections with at least one capability verified on real hardware count as supported;
// everything else is labelled Experimental until the owner validates it with a printer.
const VALIDATED_FEEDERS = new Set(['creality-cfs', 'external']);
const hasCFS = p => (Array.isArray(p.feeders) ? p.feeders : []).some(f => f?.kind === 'creality-cfs') || p.adapter === 'creality-k2' && /combo/i.test(p.name || '');
// Picture keys match the Live dashboard, so one picture chosen on either page shows on both.
const safeId = v => String(v || 'default').replace(/[^A-Za-z0-9._-]/g, '_').slice(0, 80);
export const printerPictureKey = p => 'printer:' + safeId(p.id);
export const unitPictureKey = (p, unit) => `unit:${safeId(p.id)}:${unit.unit_index}`;
// The model the printer reports (live) first, then the stored name and model: printers added before detection match,
// and a stale stored model never overrides what the printer reports.
const printerText = p => [p.detected_model || p.live?.observation?.printer?.detected_model, `${p.name || ''} ${p.model || ''}`];
/** The printer's own build volume names the exact K2 model; the wizard follows it when the brand lists that Combo.
 *  Only a verified model replaces the operator's choice: an unreadable build volume is the family label "K2", not a K2.
 *  `chosen` is the model selected when detection started: a model the operator picked while it ran is kept. */
export function followDetected(w, d, chosen = w.model) { if (d?.adapter === 'creality-k2' && d.model_verified && d.model && w.model === chosen) w.model = (w.brand?.models || []).find(m => m === `${d.model} Combo`) || w.model; }
/** The printer's picture (uploaded or library), else the model illustration. Same selection the dashboard shows. */
export function printerPhoto(p, cls, h) {
  const pic = pictureFor(printerPictureKey(p), 'printer', printerText(p));
  const tag = {'data-printer-photo': p.id, 'data-photo-class': cls};
  if (!pic) return h('div', {class: cls, ...tag, html: printerSVG({adapter: p.adapter, name: p.name, cfs: hasCFS(p) ? [] : null})});
  // a bundled photo keeps its credit (author and licence) wherever it is shown; own photos have none
  const art = renderPhoto(pic, {h, caption: true, widthMm: 400});
  art.el.querySelector('.pb-strip')?.remove();
  art.el.classList.add(...cls.split(' ').filter(Boolean));
  Object.entries(tag).forEach(([k, v]) => art.el.setAttribute(k, v));
  return art.el;
}

/** Slots of one feeder split into internal (in the enclosure) and external (the CFS "SP" spool holder). */
export function slotCounts(feeder) {
  const slots = (Array.isArray(feeder?.slots) ? feeder.slots : []).filter(s => s && typeof s.label === 'string');
  const external = s => s.mount === 'external' || feeder.kind === 'external' || (feeder.kind === 'creality-cfs' && /^SP$/i.test(s.label));
  const outside = slots.filter(external).length;
  return {internal: slots.length - outside, external: outside};
}
/** List badge: "CFS-1 · 4 internal + 1 external", so the four CFS slots are not confused with the SP holder. */
export function feederBadge(feeder) {
  const c = slotCounts(feeder);
  return `${feeder.name} · ${c.internal} internal${c.external ? ` + ${c.external} external` : ''}`;
}

/**
 * Physical slot order, the rule the Live dashboard applies on the server (live.py slot_order): labels compared in
 * runs of digits (by value) and text (case-insensitive), so 1A < 1B, A2 < A10 and G9 < G10.
 */
export function compareSlots(a, b) {
  const key = l => [...String(l).matchAll(/\d+|\D+/g)].map(([r]) => /\d/.test(r[0]) ? [0, Number(r), ''] : [1, 0, r.toLowerCase()]);
  const ka = key(a), kb = key(b);
  for (let i = 0; i < Math.min(ka.length, kb.length); i++) {
    for (let j = 0; j < 3; j++) if (ka[i][j] !== kb[i][j]) return ka[i][j] < kb[i][j] ? -1 : 1;
  }
  return ka.length - kb.length;
}
// A spool holder outside an enclosure (the CFS "SP") is unit HOLDER_BASE + its enclosure's index, as on Live (live.py).
const HOLDER_BASE = 240;
function holderIndex(source, used) {
  let index = Number.isInteger(source) && source >= 0 && source <= 13 ? HOLDER_BASE + source : HOLDER_BASE;
  while (used.has(index) && index < 253) index++;
  return index;
}

/**
 * Filament units of a printer, grouped and numbered as the Live dashboard does: an enclosure's slots form one unit
 * (in physical order), and a slot mounted outside an enclosure (the Creality CFS spool holder, "SP") becomes its own
 * holder unit. Live feeders and stored slots together decide the units; stored slots supply assignments. Returns
 * [{unit, slots}] with unit = {kind, name, unit_index, connected, environment, complete}. `complete` is true only when
 * the printer currently reports every slot of the unit and the unit has its full slot count (slotMappingReliable), so
 * slot positions on a photo can be placed reliably.
 */
export function filamentUnits(p) {
  const stored = Array.isArray(p.slots) ? p.slots : [];
  const byLabel = new Map(stored.map(s => [s.label, s]));
  const live = Array.isArray(p.live?.observation?.feeders) ? p.live.observation.feeders : null;
  // Stored slots the live report does not show (the feeder is absent, or telemetry is unavailable) keep their place
  // under their stored feeder. Without live telemetry they are shown as before; otherwise they are not connected.
  const liveLabels = new Set((live || []).flatMap(f => (Array.isArray(f?.slots) ? f.slots : []).map(s => s?.label)));
  const missing = stored.filter(s => !liveLabels.has(s.label));
  const feeders = (live || []).map(f => {
    const slots = Array.isArray(f?.slots) ? [...f.slots] : [];
    return {...f, slots, seen: new Set(slots.map(s => s?.label))};
  });
  for (const feederId of new Set(missing.map(s => s.feeder_id))) {
    const rows = missing.filter(x => x.feeder_id === feederId);
    const first = rows[0];
    const slots = rows.map(x => ({label: x.label, mount: x.mount}));
    // Same enclosure as a live feeder (a partly reported CFS): its missing slots join that feeder, one unit.
    const twin = feeders.find(f => f && f.kind === first.feeder_kind && f.unit_index === first.feeder_index);
    if (twin) twin.slots.push(...slots);
    else feeders.push({kind: first.feeder_kind, name: first.feeder_name, unit_index: first.feeder_index, connected: !live, slots, seen: new Set()});
  }
  // The Creality CFS "SP" slot is the external spool holder even where the stored row carries no mount flag.
  const isExternal = (f, s) => s.mount === 'external' || (f.kind === 'creality-cfs' && /^SP$/i.test(String(s.label)));
  const units = [], holders = [];
  for (const f of feeders) {
    if (!f || typeof f !== 'object') continue;
    const labels = (Array.isArray(f.slots) ? f.slots : []).filter(s => s && typeof s.label === 'string');
    const inside = labels.filter(s => !isExternal(f, s)).map(s => s.label).sort(compareSlots);
    const connected = f.connected !== false;
    const complete = l => connected && f.seen.has(l);
    if (inside.length) units.push({unit: {kind: f.kind, name: f.name, connected, environment: f.environment,
      unit_index: Number.isInteger(f.unit_index) ? f.unit_index : units.length,
      complete: inside.every(complete) && slotMappingReliable({kind: f.kind, reported: f.reported}, inside.length)}, slots: inside});
    for (const s of labels.filter(s => isExternal(f, s))) holders.push({label: s.label, connected, source: f.unit_index,
      complete: complete(s.label) && slotMappingReliable({kind: 'external-holder'}, 1)});
  }
  for (const hd of holders) {
    const index = holderIndex(hd.source, new Set(units.map(u => u.unit.unit_index)));
    units.push({unit: {kind: 'external-holder', name: 'Spool holder', unit_index: index, connected: hd.connected, complete: hd.complete}, slots: [hd.label]});
  }
  // a reported slot without a stored row yet is not drawn, so the unit is not complete either
  return units.map(({unit, slots}) => ({unit: {...unit, complete: unit.complete && slots.every(l => byLabel.has(l))},
    slots: slots.map(l => byLabel.get(l)).filter(Boolean)})).filter(u => u.slots.length);
}
const PLACEMENT_NOTE = 'Slot positions can be placed while the printer reports every slot of this unit.';
const EXPERIMENTAL_NOTE = 'Experimental: not yet tested with a real printer of this type. Readings may be incomplete or wrong. Printport still only reads from the printer.';

export function initPrintersPage(ctx) {
  const {$, h, icon, isNum, dateText, ago, inventory} = ctx;
  const root = () => $('printers-app');
  const st = {printers: [], adapters: [], detail: null, wizard: null, assignments: [], timer: null};
  const experimental = kind => { if (!kind || kind === 'manual') return false; const a = st.adapters.find(x => x.kind === kind);
    return !a || a.status === 'planned' || !Object.values(a.support || {}).includes('validated'); };
  const expPill = (on, extra = {}) => on ? h('span', {class: 'pill warn exp-pill', title: EXPERIMENTAL_NOTE, ...extra}, 'Experimental') : null;
  const feederExperimental = kind => !VALIDATED_FEEDERS.has(kind);
  const json = async (method, url, body) => {
    const r = await fetch(API + url, {method, credentials: 'same-origin', headers: {'Content-Type': 'application/json', 'X-Printport-Request': '1'},
      body: body === undefined ? undefined : JSON.stringify(body)});
    const data = r.status === 204 ? {} : await r.json().catch(() => ({}));
    if (!r.ok) { const d = data.detail; throw Object.assign(new Error(typeof d === 'string' ? d : Array.isArray(d) ? d.map(x => x.msg).join('; ') : `Request failed (${r.status})`), {status: r.status}); }
    return data;
  };
  const levelPill = lvl => { const [cls, text] = LEVEL[lvl] || LEVEL.unsupported; return h('span', {class: 'pill ' + cls, title: text}, text); };
  const brandOf = p => BRANDS.find(b => b.name === p.manufacturer) || (p.adapter === 'bambu-lan' ? BRANDS[0] : p.adapter === 'prusalink' ? BRANDS[2] : p.adapter === 'creality-k2' ? BRANDS[1] : BRANDS[7]);
  const adapterLabel = kind => st.adapters.find(a => a.kind === kind)?.label || kind;

  async function show(rest) {
    clearInterval(st.timer); st.timer = null;
    // Pictures are optional and never delay the page: wait briefly for the library, else draw the illustrations and
    // replace only the artwork once the library arrives. The page itself (settings being typed, the add-printer
    // wizard, a running connection test, the refresh timer) is never drawn again for it.
    const route = location.hash;
    const library = loadHardwareImages().then(() => true, () => true);
    const ready = await Promise.race([library, new Promise(r => setTimeout(() => r(false), 1500))]);
    if (!ready) library.then(() => { if (location.hash === route) refreshArtwork(); });
    try { [st.printers, st.adapters] = await Promise.all([json('GET', '/printers'), st.adapters.length ? st.adapters : json('GET', '/adapters')]); }
    catch (e) { root().replaceChildren(h('div', {class: 'card empty'}, h('strong', {}, 'Printers unavailable'), h('p', {}, e.message))); return; }
    document.querySelector('[data-page=printers]').classList.toggle('sub', !!rest[0]);
    if (rest[0] === 'add') return wizardPage();
    if (rest[0]) return detailPage(rest[0]);
    listPage();
  }
  function stop() { clearInterval(st.timer); st.timer = null; }

  /* ---------- list ---------- */
  async function listPage() {
    let live = {};
    try { live = (await json('GET', '/status')).printers || {}; } catch { /* status optional */ }
    const cards = st.printers.map(p => {
      const obs = live[p.id]?.observation, err = live[p.id]?.error;
      if (obs?.printer?.detected_model) p.detected_model = obs.printer.detected_model;
      const status = !p.enabled ? ['plain', 'Paused'] : p.adapter === 'manual' ? ['plain', 'Manual'] : err ? ['bad', 'Offline'] : obs ? ['ok', 'Online'] : ['', 'Connecting'];
      const feeders = obs?.feeders || [];
      const temps = obs?.temperatures || {};
      const t = k => isNum(temps[k]?.actual) ? `${Math.round(temps[k].actual)} °C` : '—';
      return h('a', {class: 'card pcard', href: `#/printers/${p.id}`},
        printerPhoto(p, 'pc-photo', h),
        h('div', {class: 'pc-body'},
          h('div', {class: 'pc-title'}, h('strong', {}, p.name), h('span', {class: 'pill ' + status[0]}, status[1]), expPill(experimental(p.adapter))),
          h('div', {class: 'small muted'}, [p.manufacturer, p.model].filter(Boolean).join(' ') || adapterLabel(p.adapter), p.address ? ` · ${p.address.replace(/^https?:\/\//, '')}` : ''),
          h('div', {class: 'pc-feeders'}, feeders.length ? feeders.map(f => h('span', {class: 'tag'}, feederBadge(f))) : h('span', {class: 'small faint'}, 'No filament system reported')),
          p.adapter !== 'manual' ? h('div', {class: 'pc-temps small'}, h('span', {html: icon('nozzle')}), t('nozzle'), h('span', {html: icon('bed')}), t('bed'), obs?.printer?.print_status ? h('span', {class: 'muted'}, ' · ' + obs.printer.print_status) : null) : null),
        h('span', {class: 'pc-go', html: icon('right')}));
    });
    root().replaceChildren(
      h('div', {class: 'printer-grid'}, cards, h('a', {class: 'card pcard add', href: '#/printers/add'}, h('span', {class: 'add-ico', html: icon('plus')}), h('strong', {}, 'Add printer'), h('span', {class: 'small muted'}, 'Discover on your network or enter an address'))),
      capabilityMatrix());
  }
  function capabilityMatrix() {
    const caps = ['telemetry', 'history', 'camera', 'feeder_slots', 'remaining', 'rfid_read', 'sensors', 'chamber_light', 'printer_writes', 'rfid_write', 'auto_deductions'];
    const names = {telemetry: 'Status', history: 'History', camera: 'Camera', feeder_slots: 'Slots', remaining: 'Remaining', rfid_read: 'Tag read', sensors: 'Sensors',
      chamber_light: 'Chamber light', printer_writes: 'Other printer writes', rfid_write: 'RFID write', auto_deductions: 'Auto deduct'};
    const short = {validated: '●', fixture: '◐', implemented: '○', unsupported: '—'};
    return h('details', {class: 'card cap-matrix'}, h('summary', {}, h('strong', {}, 'Supported printers and capabilities'), h('span', {class: 'small muted'}, ' · what each connection can do, and how it was verified')),
      h('div', {class: 'table-scroll'}, h('table', {class: 'cap-table'},
        h('thead', {}, h('tr', {}, h('th', {}, 'Connection'), caps.map(c => h('th', {}, names[c])))),
        h('tbody', {}, st.adapters.map(a => h('tr', {}, h('th', {scope: 'row'}, a.label, a.status === 'planned' ? h('span', {class: 'pill plain', style: 'margin-left:6px'}, 'Planned') : expPill(experimental(a.kind), {style: 'margin-left:6px'})),
          caps.map(c => { const l = a.support?.[c] || 'unsupported'; return h('td', {class: 'lvl-' + l, title: LEVEL[l][1]}, short[l]); })))))),
      h('p', {class: 'small muted'}, '● physically validated on real hardware · ◐ tested against recorded or documented printer data · ○ implemented, not yet tested · — unsupported. Connections without any ● are Experimental. ',
        'The chamber light is the only printer command, off until an administrator turns on Light control for that printer. ',
        'Other printer writes, RFID programming and automatic deductions are gated off for every printer.'),
      h('ul', {class: 'small muted cap-notes'}, st.adapters.filter(a => a.note).map(a => h('li', {}, h('strong', {}, a.label + ': '), a.note))));
  }

  /* ---------- Add Printer wizard ---------- */
  function wizardPage() {
    const w = st.wizard = {step: 1, brand: null, model: '', mode: 'discover', address: '', subnet: '', serial: '', secret: '', username: '', found: [], picked: null,
      detected: null, declared: [], camera: {mode: 'none', url: ''}, name: '', busy: false, error: ''};
    json('GET', '/printers/discover/suggest').then(r => { w.subnet = w.subnet || r.subnets[0]; w.relay = r.camera_relay; renderWizard(); }).catch(() => {});
    renderWizard();
  }
  function adapterFor(w) {
    if (!w.brand) return null;
    if (w.mode === 'manual' || /No connection/.test(w.model)) return 'manual';
    if (w.brand.id === 'anycubic' && /stock/.test(w.model)) return 'anycubic-cloud';
    if (w.brand.id === 'creality' && !/^K2/.test(w.model)) return 'moonraker';
    return w.brand.adapter;
  }
  function renderWizard() {
    const w = st.wizard;
    const adapter = adapterFor(w);
    const steps = ['Select Printer', 'Connection', 'Detect & Configure', 'Review & Add'];
    const head = h('div', {class: 'wz-page-head'},
      h('nav', {class: 'crumb', 'aria-label': 'Breadcrumb'}, h('a', {href: '#/printers', html: icon('left') + 'Printers'}), h('span', {}, '›'), h('span', {}, 'Add Printer')),
      h('div', {class: 'wz-title'}, h('span', {class: 'wz-ico', html: icon('printer')}), h('div', {}, h('h2', {}, 'Add Printer'), h('p', {class: 'muted small'}, 'Connect a printer to Printport, configure it, and detect attached systems.'))),
      h('ol', {class: 'hsteps', 'aria-label': 'Progress'}, steps.map((s, i) => h('li', {class: (i + 1 === w.step ? 'current' : i + 1 < w.step ? 'done' : ''), 'aria-current': i + 1 === w.step ? 'step' : null}, h('b', {}, i + 1 < w.step ? '✓' : String(i + 1)), h('span', {}, s)))));
    const col = (n, title, sub, ...body) => h('section', {class: 'card wz-col' + (n > w.step ? ' later' : '') + (n === w.step ? ' current' : ''), 'aria-label': title},
      h('h3', {}, `${n}. ${title}`), h('p', {class: 'small muted'}, sub), ...body);

    // 1. manufacturer and model
    const brands = h('div', {class: 'mfr-grid', role: 'radiogroup', 'aria-label': 'Manufacturer'}, BRANDS.map(b => h('button', {type: 'button', role: 'radio', class: 'mfr', 'aria-checked': String(w.brand?.id === b.id),
      onclick: () => { w.brand = b; w.model = b.models[0]; w.mode = b.id === 'other' && /manual/i.test(w.model) ? 'manual' : 'discover'; w.detected = null; w.picked = null; w.step = Math.max(w.step, 2); renderWizard(); }},
      h('span', {class: 'mfr-mark mfr-' + b.id}, b.mark), h('span', {}, b.name), experimental(b.adapter) ? h('span', {class: 'mfr-exp', title: EXPERIMENTAL_NOTE, 'aria-label': 'Experimental'}, 'Exp') : null)));
    const brandLegend = h('p', {class: 'small faint', style: 'margin-top:6px'}, h('span', {class: 'mfr-exp inline'}, 'Exp'), ' Experimental: not yet tested with a real printer of that make.');
    const model = h('select', {class: 'input', id: 'wz-model', disabled: !w.brand, onchange: e => { w.model = e.target.value; w.detected = null; if (/No connection/.test(w.model)) w.mode = 'manual'; renderWizard(); }},
      (w.brand?.models || ['Choose a manufacturer']).map(m => h('option', {value: m, selected: m === w.model}, m)));
    const info = adapter ? st.adapters.find(a => a.kind === adapter) : null;
    const c1 = col(1, 'Select Manufacturer & Model', 'Choose your printer brand and model.', brands, brandLegend,
      h('div', {class: 'field', style: 'margin-top:14px'}, h('label', {for: 'wz-model'}, 'Model'), model),
      info ? h('p', {class: 'small muted', style: 'margin-top:10px'}, h('strong', {}, info.label + '. '), info.note) : null);

    // 2. connection
    const modes = [['discover', 'search', 'Auto Discover'], ['ip', 'link', 'IP Address'], ['host', 'live', 'Hostname'], ['manual', 'edit', 'Manual']];
    const seg = h('div', {class: 'conn-modes', role: 'radiogroup', 'aria-label': 'Connection method'}, modes.map(([m, ic, t]) => h('button', {type: 'button', role: 'radio', 'aria-checked': String(w.mode === m), disabled: !w.brand || (m !== 'manual' && adapter === 'manual' && /No connection/.test(w.model)),
      onclick: () => { w.mode = m; w.detected = null; renderWizard(); }, html: icon(ic) + `<span>${t}</span>`})));
    let body2;
    if (!w.brand) body2 = h('p', {class: 'small muted'}, 'Choose a manufacturer first.');
    else if (adapter === 'anycubic-cloud') body2 = h('div', {class: 'notice warn'}, h('span', {html: icon('alert')}), h('span', {}, 'Stock Anycubic firmware only talks to Anycubic Cloud, so Printport cannot read it. Install Klipper (for example Rinkhals) and choose the Klipper model, or add it as "Manual" to track spools in its ACE by hand.'));
    else if (w.mode === 'manual') body2 = h('div', {class: 'notice'}, h('span', {html: icon('info')}), h('span', {}, 'No connection: Printport will not read this printer. You declare its filament systems in the next step and assign spools to slots by hand.'));
    else if (w.mode === 'discover') {
      const subnet = h('input', {class: 'input mono', id: 'wz-subnet', value: w.subnet, placeholder: '192.168.10.0/24', oninput: e => { w.subnet = e.target.value; }});
      const list = w.found.filter(f => !adapter || f.adapter === adapter || (adapter === 'creality-k2' && f.adapter === 'moonraker') || (adapter === 'moonraker' && f.adapter === 'creality-k2'));
      const others = w.found.length - list.length;
      body2 = h('div', {},
        h('div', {class: 'notice info-line'}, h('span', {html: icon('info')}), h('span', {}, 'Auto Discover checks one network for Klipper/Moonraker (Creality, Voron, Sovol, Elegoo…), Bambu Lab LAN mode and PrusaLink printers, using read-only requests.')),
        h('div', {class: 'field', style: 'margin-top:10px'}, h('label', {for: 'wz-subnet'}, 'Printer network'), subnet),
        h('ul', {class: 'found-list'}, list.map(f => h('li', {}, h('button', {type: 'button', class: 'found' + (w.picked === f ? ' selected' : ''), disabled: f.already_added, onclick: () => { w.picked = f; w.address = f.address; w.detected = f.needs_credentials ? null : f; followDetected(w, w.detected); renderWizard(); }},
          h('span', {class: 'found-ico', html: printerSVG({adapter: f.adapter, name: f.hostname})}),
          h('span', {class: 'grow'}, h('strong', {}, f.hostname || f.manufacturer || adapterLabel(f.adapter)), h('small', {class: 'mono'}, f.address.replace(/^https?:\/\//, '').replace(/:(7125|80|8883)$/, ''))),
          h('span', {class: 'pill ' + (f.already_added ? 'plain' : 'ok')}, f.already_added ? 'Added' : 'Found'),
          h('span', {class: 'radio-dot' + (w.picked === f ? ' on' : ''), html: w.picked === f ? icon('check') : ''}))))),
        w.scanned && !list.length ? h('p', {class: 'small muted'}, `No ${w.brand.name} printer found on ${w.subnet}${others ? ` (${others} other printer${others > 1 ? 's' : ''} found)` : ''}. Try the IP address instead.`) : null,
        h('div', {class: 'center', style: 'margin-top:10px'}, h('button', {class: 'btn', type: 'button', disabled: w.busy, onclick: scan, html: icon('history') + (w.scanned ? 'Scan Again' : 'Scan network')})));
    } else {
      const addr = h('input', {class: 'input mono', id: 'wz-address', value: w.address, placeholder: w.mode === 'host' ? 'printer.local' : adapter === 'bambu-lan' ? '192.168.10.60' : adapter === 'prusalink' ? '192.168.10.70' : '192.168.10.50:7125', oninput: e => { w.address = e.target.value; connectionChanged(e); }});
      body2 = h('div', {class: 'field'}, h('label', {for: 'wz-address'}, w.mode === 'host' ? 'Hostname' : 'IP address'), addr);
    }
    const creds = [];
    if (adapter === 'bambu-lan' && w.mode !== 'manual') creds.push(
      h('div', {class: 'grid-2', style: 'margin-top:10px'},
        h('div', {class: 'field'}, h('label', {for: 'wz-serial'}, 'Serial number'), h('input', {class: 'input mono', id: 'wz-serial', value: w.serial, maxlength: 40, autocomplete: 'off', oninput: e => { w.serial = e.target.value.trim(); connectionChanged(e); }})),
        h('div', {class: 'field'}, h('label', {for: 'wz-secret'}, 'LAN access code'), h('input', {class: 'input mono', id: 'wz-secret', type: 'password', value: w.secret, maxlength: 40, autocomplete: 'off', oninput: e => { w.secret = e.target.value.trim(); connectionChanged(e); }}))),
      h('p', {class: 'small faint'}, 'On the printer: Settings → Network (LAN mode on). The access code is stored encrypted and never shown again.'));
    if (adapter === 'prusalink' && w.mode !== 'manual') creds.push(
      h('div', {class: 'grid-2', style: 'margin-top:10px'},
        h('div', {class: 'field'}, h('label', {for: 'wz-user'}, 'PrusaLink user'), h('input', {class: 'input', id: 'wz-user', value: w.username || 'maker', maxlength: 60, autocomplete: 'off', oninput: e => { w.username = e.target.value.trim(); connectionChanged(e); }})),
        h('div', {class: 'field'}, h('label', {for: 'wz-secret'}, 'Password'), h('input', {class: 'input', id: 'wz-secret', type: 'password', value: w.secret, maxlength: 60, autocomplete: 'off', oninput: e => { w.secret = e.target.value; connectionChanged(e); }}))),
      h('p', {class: 'small faint'}, 'Shown on the printer under Settings → Network → PrusaLink. Stored encrypted.'));
    const canDetect = detectable(w);
    const c2 = col(2, 'Connection Details', 'Enter the connection information for your printer.', seg, body2, ...creds,
      w.brand && adapter !== 'anycubic-cloud' ? h('div', {class: 'wz-col-actions'}, h('button', {class: 'btn primary', type: 'button', id: 'wz-detect', disabled: !canDetect || w.busy, onclick: detect}, w.busy === 'detect' ? 'Detecting…' : w.mode === 'manual' ? 'Continue' : 'Detect printer')) : null,
      w.error && w.step < 4 ? h('p', {class: 'status-line bad-text', role: 'alert'}, w.error) : null);

    // 3. detected systems and configuration
    const d = w.detected;
    const units = d?.units || [];
    const declaredRows = w.declared.map((x, i) => h('div', {class: 'declared-row'},
      h('select', {class: 'input', 'aria-label': 'Filament system type', onchange: e => { const def = DECLARABLE.find(k => k[0] === e.target.value); x.kind = def[0]; x.name = def[1]; x.slots = def[2]; renderWizard(); }}, DECLARABLE.map(([k, n]) => h('option', {value: k, selected: k === x.kind}, n))),
      h('input', {class: 'input', type: 'number', min: 1, max: DECLARABLE.find(k => k[0] === x.kind)[3], value: x.slots, 'aria-label': 'Slots', oninput: e => { x.slots = Number(e.target.value) || 1; }}),
      h('button', {class: 'icon-btn', type: 'button', 'aria-label': 'Remove', html: icon('x'), onclick: () => { w.declared.splice(i, 1); renderWizard(); }})));
    const camModes = [['none', 'No camera'], ...(w.relay ? [['relay', 'Camera relay (go2rtc)']] : []), ['snapshot', 'Snapshot URL on the printer'], ['mjpeg', 'MJPEG stream on the printer']];
    const c3 = col(3, 'Detected Systems', d ? 'Printport found the following attached systems.' : 'Detect the printer to see its filament systems.',
      d ? h('div', {class: 'det-list'},
        units.length ? units.map(u => h('div', {class: 'det-card'}, h('span', {class: 'det-ico', html: icon('layers')}),
          h('div', {class: 'grow'}, h('strong', {}, 'Filament System'), h('div', {class: 'small muted'}, `${FEEDER_NAME[u.kind] || u.kind}: ${u.name} (${u.slots} slot${u.slots === 1 ? '' : 's'}${u.loaded ? `, ${u.loaded} loaded` : ''})`)),
          h('span', {class: 'mini-bay', html: unitPreview(u)}), feederExperimental(u.kind) ? expPill(true) : h('span', {class: 'ok-dot', html: icon('check')})))
          : h('div', {class: 'det-card'}, h('span', {class: 'det-ico', html: icon('layers')}), h('div', {class: 'grow'}, h('strong', {}, 'Filament System'), h('div', {class: 'small muted'}, (d.feeders || []).length ? d.feeders.map(k => FEEDER_NAME[k] || k).join(', ') : 'None reported by the printer'))),
        d.hostname || d.firmware ? h('div', {class: 'det-card'}, h('span', {class: 'det-ico', html: icon('printer')}), h('div', {class: 'grow'}, h('strong', {}, d.hostname || 'Printer'), h('div', {class: 'small muted'}, d.firmware ? `Firmware ${d.firmware}` : ''))) : null,
        h('div', {class: 'det-card col'}, h('div', {class: 'row'}, h('span', {class: 'det-ico', html: icon('layers')}), h('strong', {class: 'grow'}, 'Spool holders the printer does not report'),
          h('button', {class: 'btn sm', type: 'button', onclick: () => { w.declared.push({kind: 'external', name: 'External spool holder', slots: 1}); renderWizard(); }, html: icon('plus') + 'Add'})),
          declaredRows.length ? declaredRows : h('p', {class: 'small faint'}, adapter === 'prusalink' ? 'Add the MMU3 here: PrusaLink does not report its slots.' : 'For example an external spool holder or an unreported feeder.')),
        h('div', {class: 'det-card col'}, h('div', {class: 'row'}, h('span', {class: 'det-ico', html: icon('camera')}), h('strong', {class: 'grow'}, 'Camera')),
          h('select', {class: 'input', 'aria-label': 'Camera', onchange: e => { w.camera.mode = e.target.value; renderWizard(); }}, camModes.map(([m, t]) => h('option', {value: m, selected: w.camera.mode === m}, t))),
          ['snapshot', 'mjpeg'].includes(w.camera.mode) ? h('input', {class: 'input mono', placeholder: `http://${hostOf(d.address || w.address) || 'printer'}/webcam/?action=snapshot`, value: w.camera.url, 'aria-label': 'Camera URL', oninput: e => { w.camera.url = e.target.value; }}) : null,
          h('p', {class: 'small faint'}, w.camera.mode === 'relay' ? 'Uses the camera relay configured on this server (set up by the administrator).' : w.camera.mode === 'none' ? 'You can add one later.' : 'Must be on the printer itself. Tested after adding.')))
        : h('div', {class: 'det-empty', html: icon('layers')}));

    // 4. review
    const name = w.name || d?.hostname || [w.brand?.name, w.model].filter(Boolean).join(' ');
    const rows = [['printer', 'Manufacturer', w.brand?.name], ['printer', 'Model', w.model], ['link', 'Connection', adapter === 'manual' ? 'None (manual)' : (d?.address || w.address || '').replace(/^https?:\/\//, '')],
      ['layers', 'Filament System', [...units.map(u => `${u.name} (${u.slots} slots)`), ...w.declared.map(x => `${x.name} (${x.slots})`)].join(', ') || 'None'],
      ['camera', 'Camera', w.camera.mode === 'none' ? 'None' : camModes.find(c => c[0] === w.camera.mode)[1]]];
    const nameIn = h('input', {class: 'input', id: 'wz-name', value: name, maxlength: 120, oninput: e => { w.name = e.target.value; }});
    const c4 = col(4, 'Review & Add', 'Confirm the details and add the printer.',
      adapter && experimental(adapter) ? h('div', {class: 'notice warn small'}, EXPERIMENTAL_NOTE) : null,
      h('dl', {class: 'review-kv'}, rows.flatMap(([ic, k, v]) => [h('dt', {html: icon(ic) + `<span>${k}</span>`}), h('dd', {}, h('span', {}, v || '—'), v && !/^None/.test(v) ? h('span', {class: 'ok-dot', html: icon('check')}) : null)])),
      h('div', {class: 'field', style: 'margin-top:12px'}, h('label', {for: 'wz-name'}, 'Printer name'), nameIn),
      h('p', {class: 'small faint', style: 'margin-top:8px'}, 'Printport only reads status, temperatures, filament slots and print history. It never sends print commands or changes printer settings.'),
      h('div', {class: 'wz-actions'}, h('button', {class: 'btn', type: 'button', onclick: () => { if (w.step > 1) { w.step -= 1; renderWizard(); } else location.hash = '#/printers'; }}, 'Back'),
        h('button', {class: 'btn primary', type: 'button', disabled: !d || w.busy, onclick: add, html: icon('plus') + (w.busy === 'add' ? 'Adding…' : 'Add Printer')})),
      w.step === 4 && w.error ? h('p', {class: 'status-line bad-text', role: 'alert'}, w.error) : null);
    root().replaceChildren(head, h('div', {class: 'wz-cols'}, c1, c2, c3, c4));
  }
  function unitPreview(u) {
    const view = (u.slot_view || []).slice(0, 8);
    return view.map(s => baySpoolSVG({colors: safeHex(s.color) ? [safeHex(s.color)] : [], fill: s.state === 'loaded' ? 0.85 : 0, empty: s.state === 'empty', title: ''})).join('');
  }
  const hostOf = a => (a || '').replace(/^https?:\/\//, '').replace(/[:/].*$/, '');
  async function scan() {
    const w = st.wizard; w.busy = 'scan'; w.error = ''; renderWizard();
    try { const r = await json('POST', '/printers/discover', {subnet: w.subnet}); w.found = r.printers; w.scanned = true; }
    catch (e) { w.error = e.message; }
    w.busy = false; renderWizard();
  }
  // a detection result belongs to the inputs it was made from: any change makes it stale
  function detectable(w) {
    const adapter = adapterFor(w);
    return !!(w.brand && adapter !== 'anycubic-cloud' && (w.mode === 'manual' || (w.mode === 'discover' ? w.picked : w.address.trim())));
  }
  function connectionChanged(e) {
    const w = st.wizard;
    if (!w.detected) {                       // nothing to invalidate: only keep Detect in step with the input
      const btn = document.getElementById('wz-detect');
      if (btn) btn.disabled = !detectable(w) || !!w.busy;
      return;
    }
    w.detected = null; w.step = Math.min(w.step, 2);
    const id = e.target.id, pos = e.target.selectionStart;
    renderWizard();
    const again = id && document.getElementById(id);
    if (again) { again.focus(); try { again.setSelectionRange(pos, pos); } catch { /* number/password */ } }
  }
  async function detect() {
    const w = st.wizard; const adapter = adapterFor(w);
    w.error = ''; w.detected = null;
    if (adapter === 'manual') { w.detected = {adapter: 'manual', address: null, units: [], feeders: []}; w.step = 3; renderWizard(); return; }
    if (adapter === 'bambu-lan' && (!w.serial || !w.secret)) { w.error = 'Enter the serial number and LAN access code.'; renderWizard(); return; }
    w.busy = 'detect'; renderWizard();
    // the answer belongs to the connection inputs that were sent: if they change while detection runs, it is dropped
    const inputs = () => JSON.stringify([w.mode, w.mode === 'discover' ? w.picked?.address : w.address.trim(), adapterFor(w), w.serial || null, w.secret || null, w.username || null]);
    const sent = inputs(), chosen = w.model;
    try {
      const address = w.mode === 'discover' ? w.picked.address : w.address.trim();
      const d = await json('POST', '/printers/detect', {address, adapter: adapter === 'creality-k2' ? null : adapter, serial: w.serial || null, secret: w.secret || null, username: w.username || null});
      if (inputs() !== sent) throw new Error('The connection details changed during detection. Detect again.');
      if (d.needs_credentials) throw new Error(adapter === 'prusalink' ? 'PrusaLink asks for the password.' : 'Enter the printer credentials.');
      if (adapter === 'creality-k2' && d.adapter !== 'creality-k2') d.note = 'No CFS detected: added as a Klipper/Moonraker printer.';
      w.detected = d; w.step = 3; followDetected(w, d, chosen);
      if (adapter === 'prusalink' && !w.declared.length && (d.feeders || []).includes('prusa-mmu3')) w.declared.push({kind: 'prusa-mmu3', name: 'MMU3', slots: 5});
      if (adapter === 'creality-k2' && w.camera.mode === 'none' && w.relay) w.camera.mode = 'relay';
    } catch (e) { w.error = e.message; }
    w.busy = false; renderWizard();
    if (w.detected) setTimeout(() => { st.wizard.step = 4; renderWizard(); }, 0);
  }
  async function add() {
    const w = st.wizard, d = w.detected;
    w.busy = 'add'; w.error = ''; renderWizard();
    try {
      const p = await json('POST', '/printers', {name: ($('wz-name')?.value || '').trim() || 'Printer', adapter: d.adapter, address: d.address, hostname: d.hostname || null,
        manufacturer: w.brand?.name === 'Other' ? null : w.brand?.name, model: /No connection|Klipper \/ Moonraker printer/.test(w.model) ? null : w.model,
        serial: w.serial || null, secret: w.secret || null, username: w.username || null,
        declared_feeders: w.declared.map(x => ({kind: x.kind, name: x.name, slots: x.slots, ...(x.kind === 'external' ? {prefix: 'E'} : {})})),
        camera: w.camera.mode === 'none' ? null : {mode: w.camera.mode, url: w.camera.url || null}});
      st.wizard = null;
      location.hash = `#/printers/${p.id}?test=1`;
    } catch (e) { w.error = e.message; w.busy = false; renderWizard(); }
  }

  /* ---------- detail ---------- */
  async function detailPage(idPart) {
    const [id, query] = idPart.split('?');
    let p;
    try { [p, st.assignments] = await Promise.all([json('GET', `/printers/${encodeURIComponent(id)}`), json('GET', '/assignments')]); await inventory.load(); }
    catch (e) { root().replaceChildren(h('div', {class: 'card empty'}, h('strong', {}, 'Printer not found'), h('p', {}, e.message), h('a', {class: 'btn', href: '#/printers'}, 'All printers'))); return; }
    st.detail = p;
    renderDetail();
    // typing into the page's settings pauses the refresh, so unsaved edits are never replaced (Save or Cancel
    // re-renders and resumes it)
    if (!st.editWatch) {
      st.editWatch = true;
      root().addEventListener('input', e => {
        if (st.detail && e.target.matches?.('input:not([type=checkbox]):not([type=radio]), select, textarea')) st.editing = true;
      });
    }
    if (query === 'test=1') runTest();
    st.timer = setInterval(async () => {
      if (document.hidden || st.editing || !location.hash.startsWith(`#/printers/${id}`)) return;
      try { st.detail = {...await json('GET', `/printers/${encodeURIComponent(id)}`), _test: st.detail?._test}; st.assignments = await json('GET', '/assignments'); renderDetail(true); } catch { /* keep last */ }
    }, 15000);
  }
  function renderDetail(soft = false) {
    const p = st.detail; if (!p) return;
    if (!soft) st.editing = false;
    const obs = p.live?.observation, err = p.live?.error;
    const status = !p.enabled ? ['plain', 'Paused'] : p.adapter === 'manual' ? ['plain', 'Manual'] : err ? ['bad', 'Offline'] : obs ? ['ok', 'Online'] : ['', 'Connecting'];
    const temps = obs?.temperatures || {};
    const metric = (ic, label, t) => h('div', {class: 'pd-metric'}, h('span', {class: 'm-ico', html: icon(ic)}), h('div', {}, h('small', {}, label),
      h('strong', {}, isNum(t?.actual) ? `${t.actual.toFixed(1)} °C` : '—'), h('small', {class: 'faint'}, isNum(t?.target) && t.target > 0 ? `/ ${Math.round(t.target)} °C` : '')));
    const head = h('article', {class: 'card pd-head'},
      h('div', {class: 'pd-photo-wrap'}, printerPhoto(p, 'pd-photo', h),
        h('button', {class: 'pb-edit-btn', type: 'button', title: 'Change the picture', 'aria-label': 'Change the printer picture',
          onclick: () => openPictureDialog({target: printerPictureKey(p), kind: 'printer', name: p.name || 'Printer', text: printerText(p),
            slots: [], h, onChange: () => refreshArtwork()}), html: icon('edit')})),
      h('div', {class: 'pd-title'}, h('nav', {class: 'crumb', 'aria-label': 'Breadcrumb'}, h('a', {href: '#/printers', html: icon('left') + 'Printers'})),
        h('h2', {}, p.name, ' ', h('span', {class: 'pill ' + status[0]}, status[1]), ' ', expPill(experimental(p.adapter))),
        experimental(p.adapter) ? h('p', {class: 'small warn-text'}, EXPERIMENTAL_NOTE) : null,
        h('p', {class: 'small muted'}, [[p.manufacturer, p.model].filter(Boolean).join(' '), p.adapter_label, p.address?.replace(/^https?:\/\//, '')].filter(Boolean).join(' · ')),
        obs?.printer?.print_status ? h('p', {class: 'small'}, `${cap(obs.printer.print_status)}${obs.printer.job ? ' · ' + obs.printer.job : ''}${isNum(obs.printer.progress) ? ` · ${Math.round(obs.printer.progress * 100)}%` : ''}`) : null,
        err ? h('p', {class: 'small bad-text'}, `Last poll failed: ${err}`) : null),
      p.adapter !== 'manual' ? h('div', {class: 'pd-metrics'}, metric('nozzle', 'Nozzle', temps.nozzle), metric('bed', 'Bed', temps.bed), temps.chamber && isNum(temps.chamber.actual) ? metric('chamber', 'Chamber', temps.chamber) : null) : null,
      h('div', {class: 'pd-actions'},
        h('button', {class: 'btn sm', type: 'button', onclick: runTest, html: icon('check') + 'Test connection'}),
        h('button', {class: 'btn sm ghost', type: 'button', onclick: async () => { try { await json('PATCH', `/printers/${p.id}`, {enabled: !p.enabled}); st.detail = await json('GET', `/printers/${p.id}`); renderDetail(); } catch (e) { alert(e.message); } }}, p.enabled ? 'Pause monitoring' : 'Resume monitoring')));
    const grid = h('div', {class: 'pd-grid'}, feederCard(p), h('div', {class: 'pd-side'}, diagnosticsCard(p), cameraCard(p, soft), controlsCard(p)), capabilityCard(p), sensorsCard(p), connectionCard(p));
    root().replaceChildren(head, grid);
  }
  /**
   * Replace only the artwork (printer pictures, and each filament unit's picture with its slot overlay and picture
   * button) after the picture library arrives or a picture is changed. Settings being typed, the add-printer wizard,
   * a connection test and the refresh timer are left as they are.
   */
  function refreshArtwork() {
    const r = root(); if (!r) return;
    for (const el of r.querySelectorAll('[data-printer-photo]')) {
      const id = el.getAttribute('data-printer-photo');
      const p = st.detail?.id === id ? st.detail : st.printers.find(x => x.id === id);
      if (p) el.replaceWith(printerPhoto(p, el.getAttribute('data-photo-class') || '', h));
    }
    const card = r.querySelector('.pd-feeders');
    if (!card || !st.detail) return;
    const fresh = feederCard(st.detail);
    for (const unit of card.querySelectorAll('.unit[data-unit-key]')) {
      const next = fresh.querySelector(`.unit[data-unit-key="${unit.getAttribute('data-unit-key')}"]`);
      if (!next) continue;
      for (const part of ['.feeder-stage', '.pb-unit-btn']) {
        const old = unit.querySelector(part), now = next.querySelector(part);
        if (old && now) old.replaceWith(now);
      }
    }
  }
  const cap = s => s ? s[0].toUpperCase() + s.slice(1) : '';

  function controlsCard(p) {
    const level = p.support?.chamber_light;
    if (!level || level === 'unsupported') return null;
    const status = h('p', {class: 'small muted', role: 'status'});
    const box = h('input', {type: 'checkbox', checked: !!p.config?.light_control, onchange: async e => {
      status.textContent = 'Saving…';
      try { await json('PATCH', `/printers/${p.id}`, {light_control: e.target.checked}); p.config = {...p.config, light_control: e.target.checked};
        status.textContent = e.target.checked ? 'The Live camera card now shows a light switch.' : 'Light control turned off.'; }
      catch (err) { e.target.checked = !e.target.checked; status.textContent = err.message; }
    }});
    return h('article', {class: 'card'}, h('div', {class: 'card-head'}, h('h2', {}, 'Printer controls')),
      h('label', {class: 'check-row'}, box, ' Allow switching the chamber light ', h('span', {class: 'pill ' + (LEVEL[level]?.[0] || '')}, LEVEL[level]?.[1] || level)),
      h('p', {class: 'small faint'}, 'The only printer command Printport sends. It works while printing, and changes made on the printer or in the manufacturer app are shown. Every other printer command, RFID programming and automatic deductions stay disabled.'),
      status);
  }

  function feederCard(p) {
    const inv = inventory.byId();
    const body = filamentUnits(p).map(({unit, slots}) => {
      const u = {...unit, slots};
      // Same artwork as the Live page: one renderer for every filament system.
      const lanes = u.slots.map(s => {
        const spool = s.spool_id ? inv.get(s.spool_id) : null;
        const o = s.observation || {};
        const obsHex = safeHex(o.color);
        const status = o.state === 'empty' ? (spool ? 'assigned_but_empty' : 'unloaded')
          : spool && isNum(spool.remaining_weight) && spool.remaining_weight < 1 ? 'depleted'
          : o.state === 'loaded' ? (spool ? 'loaded' : 'unassigned') : spool ? 'loaded' : 'unknown';
        return {status, colors: obsHex ? [obsHex] : spool ? spoolHex(spool) : [], fill: spool ? fillOf(spool) : null};
      });
      const bays = u.slots.map(s => {
        const spool = s.spool_id ? inv.get(s.spool_id) : null;
        return h('button', {class: 'bay', type: 'button', 'aria-label': `${s.label}: ${spool ? spool.filament?.name || 'Spool #' + spool.id : 'not assigned'}. Change assignment`, onclick: () => assignDialog(p, s)},
          h('span', {class: 'hb-row'}, s.reassignment_needed ? h('span', {class: 'hb warn', title: 'Check slot', html: icon('alert')}) : null),
          h('span', {class: 'bay-label'}, s.label));
      });
      const ukey = unitPictureKey(p, u);
      const upic = pictureFor(ukey, 'unit', u.kind);
      const art = upic ? renderPhoto(upic, {lanes, bays, h, widthMm: unitWidth(u, lanes.length), complete: u.complete}) : renderUnit(u, {lanes, bays, h});
      const pictureBtn = h('button', {class: 'btn ghost small pb-unit-btn', type: 'button', 'aria-label': `Change the picture of ${u.name || 'this filament system'}`,
        onclick: () => openPictureDialog({target: ukey, kind: 'unit', name: u.name || FEEDER_NAME[u.kind] || 'Filament system', text: u.kind,
          // slot positions are placed only while the printer reports every slot of the unit (else the order is not certain)
          slots: u.complete ? u.slots.map(s => s.label) : [], note: u.complete ? '' : PLACEMENT_NOTE, h, onChange: () => refreshArtwork()})}, upic ? 'Picture' : 'Use a photo');
      const tiles = u.slots.map(s => {
        const spool = s.spool_id ? inv.get(s.spool_id) : null;
        const o = s.observation || {};
        const mismatch = spool && o.material && spool.filament?.material && o.material.toUpperCase() !== String(spool.filament.material).toUpperCase();
        return h('button', {class: 'slot-row', type: 'button', onclick: () => assignDialog(p, s)},
          h('span', {class: 'swatch' + (safeHex(o.color) || spool ? '' : ' unknown'), style: (safeHex(o.color) || spoolHex(spool || {})[0]) ? `background:${safeHex(o.color) || spoolHex(spool)[0]}` : null}),
          h('span', {class: 'sr-label'}, s.label),
          h('span', {class: 'grow'}, h('strong', {}, spool ? spoolName(spool) : 'Not assigned'),
            h('small', {class: 'muted'}, [o.state && o.state !== 'unknown' ? `Printer: ${o.state}${o.material ? ' ' + o.material : ''}` : u.kind === 'external' || o.state === undefined ? 'Not reported by the printer' : 'Printer: unknown', spool ? `#${spool.id}` : null].filter(Boolean).join(' · '))),
          s.reassignment_needed ? h('span', {class: 'pill warn'}, 'Check slot') : mismatch ? h('span', {class: 'pill warn'}, 'Material differs')
            : spool && o.state === 'empty' ? h('span', {class: 'pill warn', title: 'The printer reports this slot as empty'}, 'Slot empty') : null,
          h('span', {class: 'pc-go', html: icon('right')}));
      });
      return h('div', {class: 'unit', 'data-unit-key': ukey}, h('div', {class: 'unit-head'}, h('strong', {}, u.name), h('span', {class: 'small muted'}, FEEDER_NAME[u.kind] || u.kind), pictureBtn),
        h('div', {class: 'feeder-stage pd-stage'}, h('figure', {class: 'hw-unit', 'data-kind': u.kind, style: `width:min(100%,${Math.round(art.width * 1.05)}px)`}, art.el)),
        h('div', {class: 'slot-rows'}, tiles));
    });
    return h('article', {class: 'card pd-feeders'}, h('div', {class: 'card-head'}, h('span', {html: icon('layers', 'class="ico"')}).firstChild, h('h2', {}, 'Filament systems'), h('span', {class: 'grow'}),
      h('button', {class: 'btn sm', type: 'button', onclick: () => declaredDialog(p), html: icon('edit') + 'Spool holders'})),
      body.length ? body : h('p', {class: 'muted'}, p.adapter === 'manual' ? 'Declare the filament systems and spool holders of this printer to track which spool is where.' : 'No filament system reported yet. Slots appear after the first successful poll.'),
      h('p', {class: 'small faint', style: 'margin-top:10px'}, 'Assigning a spool to a slot is recorded in Printport only. Nothing is sent to the printer.'));
  }
  const spoolHex = s => { const f = s?.filament || {}; const multi = (Array.isArray(f.multi_color_hexes) ? f.multi_color_hexes : String(f.multi_color_hexes || '').split(',')).map(safeHex).filter(Boolean); const one = safeHex(f.color || f.color_hex); return multi.length ? multi : one ? [one] : []; };
  const spoolName = s => [s.filament?.manufacturer || s.filament?.vendor?.name, s.filament?.name].filter(Boolean).join(' ') || `Spool #${s.id}`;
  const fillOf = s => isNum(s.remaining_weight) && isNum(s.initial_weight || s.filament?.weight) ? Math.max(0, Math.min(1, s.remaining_weight / (s.initial_weight || s.filament.weight))) : null;

  function assignDialog(p, slot) {
    const dlg = $('slot-dialog') || document.body.appendChild(h('dialog', {id: 'slot-dialog', class: 'cal-dialog', 'aria-labelledby': 'slot-title'}));
    const inv = [...inventory.byId().values()].filter(s => !s.archived);
    const where = new Map(st.assignments.map(a => [a.spool_id, a]));
    const current = slot.spool_id ? inventory.byId().get(slot.spool_id) : null;
    const o = slot.observation || {};
    let picked = null;
    const q = h('input', {class: 'input', type: 'search', placeholder: 'Search spools by name, material, colour or #id', 'aria-label': 'Search spools', oninput: () => list()});
    const ul = h('ul', {class: 'pick-list', role: 'listbox', 'aria-label': 'Spools'});
    const warn = h('div', {});
    const status = h('p', {class: 'status-line', role: 'status'});
    const score = s => (o.material && s.filament?.material && o.material.toUpperCase() === s.filament.material.toUpperCase() ? 2 : 0) + (safeHex(o.color) && spoolHex(s)[0] === safeHex(o.color) ? 3 : 0);
    function list() {
      const t = q.value.trim().toLowerCase();
      const items = inv.filter(s => !t || [s.id, s.filament?.name, s.filament?.material, s.filament?.manufacturer, s.filament?.color, s.location].join(' ').toLowerCase().includes(t.replace(/^#/, '')))
        .sort((a, b) => score(b) - score(a) || a.id - b.id).slice(0, 60);
      ul.replaceChildren(...items.map(s => {
        const a = where.get(s.id);
        return h('li', {}, h('button', {type: 'button', role: 'option', class: 'pick' + (picked === s ? ' selected' : ''), 'aria-selected': String(picked === s), onclick: () => { picked = s; list(); warnings(); }},
          h('span', {class: 'mini-spool', html: spoolSVG({colors: spoolHex(s), fill: fillOf(s), title: ''})}),
          h('span', {class: 'grow'}, h('strong', {}, spoolName(s)),
            h('small', {class: 'muted'}, [`#${s.id}`, s.filament?.material, isNum(s.remaining_weight) ? `${Math.round(s.remaining_weight)} g left` : null, a ? `in ${a.printer_name} · ${a.label}` : s.location].filter(Boolean).join(' · '))),
          score(s) >= 3 ? h('span', {class: 'pill ok'}, 'Matches slot') : null));
      }));
      if (!items.length) ul.append(h('li', {class: 'small muted'}, 'No matching spools.'));
    }
    function warnings() {
      const notes = [];
      if (picked) {
        const a = where.get(picked.id);
        if (a && !(a.printer_id === p.id && a.label === slot.label)) notes.push(`This spool is in ${a.printer_name} · ${a.label}. Assigning it here clears that slot.`);
        if (current && current.id !== picked.id) notes.push(`${slot.label} currently holds spool #${current.id}; it will be unassigned (it stays in your inventory).`);
        if (o.material && picked.filament?.material && o.material.toUpperCase() !== picked.filament.material.toUpperCase()) notes.push(`The printer reports ${o.material} in ${slot.label}, but this spool is ${picked.filament.material}.`);
      }
      warn.replaceChildren(...notes.map(n => h('div', {class: 'notice warn', style: 'margin-top:8px'}, h('span', {html: icon('alert')}), h('span', {}, n))));
      save.disabled = !picked || picked.id === current?.id;
      save.textContent = notes.length ? 'Assign anyway' : 'Assign spool';
    }
    const save = h('button', {class: 'btn primary', type: 'button', disabled: true, onclick: async () => {
      save.disabled = true; status.textContent = 'Saving…';
      try { await json('PUT', `/printers/${p.id}/slots/${encodeURIComponent(slot.label)}/assignment`, {spool_id: picked.id}); dlg.close(); await refreshDetail(); }
      catch (e) { status.textContent = e.message; save.disabled = false; }
    }}, 'Assign spool');
    const clear = current ? h('button', {class: 'btn ghost', type: 'button', onclick: async () => {
      if (!confirm(`Unassign spool #${current.id} from ${slot.label}?`)) return;
      try { await json('DELETE', `/printers/${p.id}/slots/${encodeURIComponent(slot.label)}/assignment`); dlg.close(); await refreshDetail(); } catch (e) { status.textContent = e.message; }
    }}, 'Unassign') : null;
    const confirmBtn = slot.reassignment_needed ? h('button', {class: 'btn', type: 'button', onclick: async () => {
      try { await json('POST', `/printers/${p.id}/slots/${encodeURIComponent(slot.label)}/confirm`); dlg.close(); await refreshDetail(); } catch (e) { status.textContent = e.message; }
    }}, 'Still the same spool') : null;
    dlg.replaceChildren(h('div', {class: 'cal-body'},
      h('div', {class: 'card-head'}, h('h2', {id: 'slot-title'}, `${p.name} · ${slot.label}`), h('span', {class: 'grow'}), h('button', {class: 'icon-btn', type: 'button', 'aria-label': 'Close', onclick: () => dlg.close(), html: icon('x')})),
      h('p', {class: 'small muted'}, [slot.feeder_name, o.state ? `printer reports ${o.state}${o.material ? ' · ' + o.material : ''}${safeHex(o.color) ? ' · ' + safeHex(o.color) : ''}` : 'not reported by the printer'].join(' · ')),
      current ? h('p', {}, 'Assigned: ', h('a', {href: `#/inventory/spool/${current.id}`}, `#${current.id} ${current.filament?.name || ''}`)) : null,
      slot.reassignment_needed ? h('div', {class: 'notice warn'}, h('span', {html: icon('alert')}), h('span', {}, 'The printer reported a different filament in this slot since the spool was assigned. Confirm it is the same spool, or assign the one that is loaded now.')) : null,
      h('div', {style: 'margin-top:10px'}, q), ul, warn,
      h('div', {class: 'edit-actions'}, save, confirmBtn, clear, h('button', {class: 'btn ghost', type: 'button', onclick: () => dlg.close()}, 'Cancel')), status));
    list(); warnings();
    if (!dlg.open) dlg.showModal();
    q.focus();
  }
  async function refreshDetail() {
    const id = st.detail.id;
    [st.detail, st.assignments] = [{...await json('GET', `/printers/${id}`), _test: st.detail._test}, await json('GET', '/assignments')];
    renderDetail();
  }
  function declaredDialog(p) {
    const dlg = $('slot-dialog') || document.body.appendChild(h('dialog', {id: 'slot-dialog', class: 'cal-dialog'}));
    const rows = (p.config?.declared_feeders || []).map(x => ({...x}));
    const status = h('p', {class: 'status-line', role: 'status'});
    const host = h('div', {});
    const draw = () => host.replaceChildren(...rows.map((x, i) => h('div', {class: 'declared-row'},
      h('select', {class: 'input', 'aria-label': 'Type', onchange: e => { const d = DECLARABLE.find(k => k[0] === e.target.value); Object.assign(x, {kind: d[0], name: d[1], slots: d[2]}); draw(); }}, DECLARABLE.map(([k, n]) => h('option', {value: k, selected: k === x.kind}, n))),
      h('input', {class: 'input', value: x.name, maxlength: 60, 'aria-label': 'Name', oninput: e => { x.name = e.target.value; }}),
      h('input', {class: 'input', type: 'number', min: 1, max: DECLARABLE.find(k => k[0] === x.kind)[3], value: x.slots, 'aria-label': 'Slots', oninput: e => { x.slots = Number(e.target.value) || 1; }}),
      h('button', {class: 'icon-btn', type: 'button', 'aria-label': 'Remove', html: icon('x'), onclick: () => { rows.splice(i, 1); draw(); }}))));
    draw();
    dlg.replaceChildren(h('div', {class: 'cal-body'},
      h('div', {class: 'card-head'}, h('h2', {}, 'Spool holders and unreported feeders'), h('span', {class: 'grow'}), h('button', {class: 'icon-btn', type: 'button', 'aria-label': 'Close', onclick: () => dlg.close(), html: icon('x')})),
      h('p', {class: 'small muted'}, 'Systems the printer cannot report (external holders, PrusaLink MMU3, a manual printer\'s feeders). Removing one keeps its slot history; assigned spools are unassigned when you remove a printer, not here.'),
      host, h('button', {class: 'btn sm', type: 'button', style: 'margin-top:8px', onclick: () => { rows.push({kind: 'external', name: 'External spool holder', slots: 1}); draw(); }, html: icon('plus') + 'Add'}),
      h('div', {class: 'edit-actions'}, h('button', {class: 'btn primary', type: 'button', onclick: async () => {
        try { await json('PATCH', `/printers/${p.id}`, {declared_feeders: rows.map(x => ({kind: x.kind, name: x.name, slots: x.slots, ...(x.kind === 'external' ? {prefix: 'E'} : {})}))}); dlg.close(); setTimeout(refreshDetail, 1500); }
        catch (e) { status.textContent = e.message; }
      }}, 'Save'), h('button', {class: 'btn ghost', type: 'button', onclick: () => dlg.close()}, 'Cancel')), status));
    if (!dlg.open) dlg.showModal();
  }

  function diagnosticsCard(p) {
    const t = p._test;
    return h('article', {class: 'card'}, h('div', {class: 'card-head'}, h('span', {html: icon('check', 'class="ico"')}).firstChild, h('h2', {}, 'Diagnostics'), h('span', {class: 'grow'}),
      t?.ok !== undefined ? h('span', {class: 'pill ' + (t.ok ? 'ok' : 'bad')}, t.ok ? 'Passed' : 'Failed') : null),
      t?.running ? h('p', {class: 'muted'}, 'Testing the connection (read-only)…') : t?.steps ? h('ol', {class: 'diag'}, t.steps.map(s => h('li', {class: s.ok ? 'ok' : 'bad'},
        h('span', {class: 'd-ico', html: icon(s.ok ? 'check' : 'x')}), h('span', {class: 'grow'}, h('strong', {}, s.name), h('small', {class: 'muted'}, s.detail)), s.ms !== null && s.ms !== undefined ? h('small', {class: 'faint'}, `${s.ms} ms`) : null)))
        : h('p', {class: 'small muted'}, 'Run a connection test to check the address, the printer API, temperatures, filament systems and the camera.'),
      p.live?.error ? h('p', {class: 'small bad-text'}, `Polling: ${p.live.error}`) : p.live?.polling ? h('p', {class: 'small faint'}, 'Polled every 30 s while monitoring is on.') : null,
      h('button', {class: 'btn sm', type: 'button', onclick: runTest, disabled: !!t?.running}, 'Run test'));
  }
  async function runTest() {
    const p = st.detail; p._test = {running: true}; renderDetail();
    try { p._test = await json('POST', `/printers/${p.id}/test`, {}); } catch (e) { p._test = {ok: false, steps: [{name: 'Test', ok: false, detail: e.message}]}; }
    renderDetail();
  }
  function cameraCard(p, soft) {
    const cam = p.config?.camera || {mode: 'none'};
    if (cam.mode === 'none') return h('article', {class: 'card'}, h('div', {class: 'card-head'}, h('span', {html: icon('camera', 'class="ico"')}).firstChild, h('h2', {}, 'Camera')),
      h('p', {class: 'small muted'}, 'No camera configured. Add one under Connection below.'));
    const img = h('img', {class: 'cam-snap', alt: `${p.name} camera`, src: `${API}/printers/${p.id}/camera/snapshot?t=${soft ? Math.floor(Date.now() / 15000) : Date.now()}`,
      onerror: e => { e.target.replaceWith(h('p', {class: 'small bad-text'}, 'Camera did not return a frame.')); }});
    return h('article', {class: 'card'}, h('div', {class: 'card-head'}, h('span', {html: icon('camera', 'class="ico"')}).firstChild, h('h2', {}, 'Camera'), h('span', {class: 'pill ok'}, 'Snapshot')), img,
      h('p', {class: 'small faint'}, cam.mode === 'relay' ? 'Through the camera relay. Live video is on the Live page.' : `From ${cam.url}`));
  }
  function capabilityCard(p) {
    const caps = Object.entries(p.support || {});
    const names = {telemetry: 'Status and temperatures', history: 'Print history', camera: 'Camera', feeder_slots: 'Filament slots', remaining: 'Remaining filament',
      rfid_read: 'Spool tag presence', sensors: 'Sensors', printer_writes: 'Printer commands (none; the chamber light is separate)', rfid_write: 'RFID programming', auto_deductions: 'Automatic deductions'};
    return h('article', {class: 'card'}, h('div', {class: 'card-head'}, h('h2', {}, 'Capabilities')),
      h('dl', {class: 'kv'}, caps.flatMap(([k, v]) => [h('dt', {}, names[k] || k), h('dd', {}, levelPill(v))])),
      h('p', {class: 'small faint', style: 'margin-top:8px'}, p.adapter_note || ''));
  }
  function sensorsCard(p) {
    const obs = p.live?.observation || {};
    const temps = Object.entries(obs.temperatures || {}).filter(([, t]) => t && isNum(t.actual));
    const sensors = obs.sensors || [];
    const envs = (obs.feeders || []).filter(f => f.environment);
    const rows = [...temps.map(([k, t]) => [cap(k), `${t.actual.toFixed(1)} °C${isNum(t.target) && t.target ? ` / ${Math.round(t.target)} °C` : ''}`]),
      ...sensors.map(s => [`${s.name} (${s.kind.replace(/_/g, ' ')})`, isNum(s.temperature) ? `${s.temperature.toFixed(1)} °C` : s.filament_detected !== undefined ? (s.filament_detected ? 'Filament present' : 'No filament') + (s.enabled === false ? ' · disabled' : '') : 'Reported']),
      ...envs.map(f => [`${f.name} enclosure`, [isNum(f.environment.temperature_c) ? `${f.environment.temperature_c} °C` : null, isNum(f.environment.humidity_pct) ? `${Math.round(f.environment.humidity_pct)}% RH` : isNum(f.environment.humidity_index) ? `humidity level ${f.environment.humidity_index}/5` : null].filter(Boolean).join(' · ') || 'Not reporting'])];
    return h('article', {class: 'card'}, h('div', {class: 'card-head'}, h('span', {html: icon('thermo', 'class="ico"')}).firstChild, h('h2', {}, 'Sensors')),
      rows.length ? h('dl', {class: 'kv'}, rows.flatMap(([k, v]) => [h('dt', {}, k), h('dd', {}, v)])) : h('p', {class: 'small muted'}, p.adapter === 'manual' ? 'Manual printers have no sensors.' : 'No sensor data yet.'));
  }
  function connectionCard(p) {
    const name = h('input', {class: 'input', id: 'pe-pname', value: p.name, maxlength: 120});
    const addr = h('input', {class: 'input mono', id: 'pe-addr', value: p.address || '', disabled: p.adapter === 'manual'});
    const model = h('input', {class: 'input', id: 'pe-pmodel', value: p.model || '', maxlength: 80});
    const cam = p.config?.camera || {mode: 'none'};
    const camSel = h('select', {class: 'input', id: 'pe-cam'}, [['none', 'No camera'], ['relay', 'Camera relay (go2rtc)'], ['snapshot', 'Snapshot URL on the printer'], ['mjpeg', 'MJPEG stream on the printer']].map(([m, t]) => h('option', {value: m, selected: cam.mode === m}, t)));
    const camUrl = h('input', {class: 'input mono', id: 'pe-camurl', value: cam.url || '', placeholder: 'http://printer/webcam/?action=snapshot'});
    const secret = p.credentials?.length ? h('input', {class: 'input mono', id: 'pe-secret', type: 'password', autocomplete: 'off', placeholder: p.has_secret ? 'Stored (leave empty to keep)' : 'Not set'}) : null;
    const serial = p.adapter === 'bambu-lan' ? h('input', {class: 'input mono', id: 'pe-serial', value: p.config?.serial || ''}) : null;
    const status = h('p', {class: 'status-line', role: 'status'});
    const save = h('button', {class: 'btn primary sm', type: 'button', onclick: async () => {
      const body = {};
      if (name.value.trim() !== p.name) body.name = name.value.trim();
      if (p.adapter !== 'manual' && addr.value.trim() !== (p.address || '')) body.address = addr.value.trim();
      if (model.value.trim() !== (p.model || '')) body.model = model.value.trim();
      if (camSel.value !== cam.mode || camUrl.value.trim() !== (cam.url || '')) body.camera = {mode: camSel.value, url: camUrl.value.trim() || null};
      if (secret?.value) body.secret = secret.value;
      if (serial && serial.value.trim() !== (p.config?.serial || '')) body.serial = serial.value.trim();
      if (!Object.keys(body).length) { status.textContent = 'No changes.'; st.editing = false; return; }   // polling resumes
      save.disabled = true;
      try { st.detail = {...await json('PATCH', `/printers/${p.id}`, body), live: p.live, slots: p.slots}; status.textContent = 'Saved.'; await refreshDetail(); }
      catch (e) { status.textContent = e.message; save.disabled = false; }
    }}, 'Save');
    const remove = h('button', {class: 'btn sm ghost danger', type: 'button', onclick: async () => {
      if (!confirm(`Remove ${p.name}? Its print history stays; its slot assignments are cleared.`)) return;
      try { await json('DELETE', `/printers/${p.id}?confirm=unassign`); location.hash = '#/printers'; } catch (e) { status.textContent = e.message; }
    }}, 'Remove printer');
    const field = (id, t, el) => el ? h('div', {class: 'field'}, h('label', {for: id}, t), el) : null;
    return h('article', {class: 'card pd-conn'}, h('div', {class: 'card-head'}, h('span', {html: icon('link', 'class="ico"')}).firstChild, h('h2', {}, 'Connection and camera')),
      h('div', {class: 'grid-2'}, field('pe-pname', 'Name', name), field('pe-pmodel', 'Model', model), field('pe-addr', 'Address', addr), field('pe-serial', 'Serial number', serial),
        field('pe-secret', p.adapter === 'bambu-lan' ? 'LAN access code' : 'Password', secret), field('pe-cam', 'Camera', camSel), field('pe-camurl', 'Camera URL (snapshot/MJPEG)', camUrl)),
      h('div', {class: 'edit-actions'}, save, h('button', {class: 'btn sm ghost', type: 'button', onclick: () => renderDetail()}, 'Discard changes'), remove), status,
      h('p', {class: 'small faint'}, `Added ${dateText(p.created_at)}. Credentials are stored encrypted and never displayed.`));
  }

  return {show, stop};
}
