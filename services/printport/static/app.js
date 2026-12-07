// Printport application shell (inventory, live printer data, labels, profiles and settings).
// /api/printer/dashboard (native printer adapter), /api/printer/history, /api/inventory
// (Printport inventory), /api/camera/stream. Untrusted text is always set via textContent.
import {spoolSVG, baySpoolSVG, printerSVG, safeHex} from '/static/spool.js';
import {initLabels, SPOOL_QR_PREFIX} from '/static/labels.js';
import {spoolmanWritesEnabled} from '/static/spooledit.js';
import {initAIProviders} from '/static/settings-ai.js';
import {initPrintersPage} from '/static/printers.js';
import {initSettings} from '/static/settings.js';
import {initAIImport} from '/static/aiimport.js';
import {initSystem} from '/static/settings-system.js';
import {initSpoolDetail} from '/static/spooldetail.js';
import {initProfiles} from '/static/profiles.js';
import {renderUnit, slotMappingReliable, unitWidth} from '/static/hardware.js';
import {loadHardwareImages, pictureFor, renderPhoto, openPictureDialog, creditText} from '/static/hwphoto.js';
import {initWelcome} from '/static/welcome.js';

window.PrintportSpool = {spoolSVG, safeHex};
const $ = id => document.getElementById(id);
const store = {
  get(key, fallback) { try { return localStorage.getItem(key) ?? fallback; } catch { return fallback; } },
  set(key, value) { try { localStorage.setItem(key, value); } catch { /* private mode */ } },
};
function h(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (value === null || value === undefined || value === false) continue;
    if (key === 'class') node.className = value;
    else if (key === 'html') node.innerHTML = value; // trusted, generated markup only
    else if (key.startsWith('on')) node.addEventListener(key.slice(2), value);
    else node.setAttribute(key, value === true ? '' : value);
  }
  for (const child of children.flat()) if (child !== null && child !== undefined && child !== false) node.append(child instanceof Node ? child : String(child));
  return node;
}
const icon = (name, extra = '') => `<svg ${extra} aria-hidden="true"><use href="#i-${name}"/></svg>`;
const isNum = n => typeof n === 'number' && Number.isFinite(n);
const fmtG = n => isNum(n) ? `${Math.round(n).toLocaleString()} g` : 'Unknown';
const fmtKg = n => n >= 1000 ? `${(n / 1000).toFixed(1)} kg` : `${Math.round(n)} g`;
function ago(seconds) {
  if (!isNum(seconds)) return 'unknown';
  if (seconds < 60) return `${Math.round(seconds)} s ago`;
  if (seconds < 3600) return `${Math.round(seconds / 60)} min ago`;
  if (seconds < 86400) return `${Math.round(seconds / 3600)} h ago`;
  return `${Math.round(seconds / 86400)} d ago`;
}
function duration(seconds) {
  if (!isNum(seconds)) return null;
  const h_ = Math.floor(seconds / 3600), m = Math.floor((seconds % 3600) / 60);
  return h_ ? `${h_} h ${m} min` : `${m} min`;
}
function dateText(value) {
  if (!value) return 'Unknown';
  const d = typeof value === 'number' ? new Date(value * 1000) : new Date(value);
  return Number.isNaN(d.valueOf()) ? 'Unknown' : d.toLocaleString();
}
async function getJSON(url) {
  const response = await fetch(url, {cache: 'no-store', credentials: 'same-origin'});
  if (response.status === 401) signedOut();
  if (!response.ok) {
    const err = new Error(String(response.status)); err.status = response.status;
    try { const b = await response.json(); err.detail = typeof b?.detail === 'string' ? b.detail : null; } catch {}
    throw err;
  }
  return response.json();
}
// Local accounts: an expired session returns to the sign-in page (Authentik handles its own).
let signOutChecked = false;
async function signedOut() {
  if (signOutChecked) return;
  signOutChecked = true;
  try { const s = await (await fetch('/api/auth/session')).json(); if (s.mode === 'local' && !s.signed_in) location.replace('/login'); }
  catch {} finally { setTimeout(() => { signOutChecked = false; }, 10000); }
}

/* ---------- Theme, sidebar ---------- */
const media = matchMedia('(prefers-color-scheme: dark)');
function applyTheme() {
  const choice = store.get('printport-theme', store.get('tinzia-theme', 'system'));
  document.documentElement.dataset.theme = choice === 'system' ? (media.matches ? 'dark' : 'light') : choice;
  for (const b of document.querySelectorAll('[data-theme-choice]')) {
    const on = b.dataset.themeChoice === choice;
    b.setAttribute('aria-pressed', String(on)); b.setAttribute('aria-checked', String(on));
  }
  document.querySelector('meta[name=theme-color]')?.setAttribute('content', document.documentElement.dataset.theme === 'light' ? '#ffffff' : '#0c1928');
}
media.addEventListener('change', applyTheme);
for (const b of document.querySelectorAll('[data-theme-choice]')) b.addEventListener('click', () => { store.set('printport-theme', b.dataset.themeChoice); applyTheme(); });
applyTheme();
function applyCollapse(collapsed) {
  $('app').classList.toggle('collapsed', collapsed);
  $('collapse').setAttribute('aria-expanded', String(!collapsed));
  $('collapse').querySelector('span').textContent = collapsed ? 'Expand' : 'Collapse';
  $('collapse').setAttribute('aria-label', collapsed ? 'Expand sidebar' : 'Collapse sidebar');
}
$('collapse').addEventListener('click', () => { const next = !$('app').classList.contains('collapsed'); store.set('printport-sidebar', next ? 'collapsed' : 'open'); applyCollapse(next); });
applyCollapse(store.get('printport-sidebar', 'open') === 'collapsed');
for (const b of document.querySelectorAll('[data-add-spool]')) b.addEventListener('click', () => window.printportWizard?.open());

/* ---------- Router ---------- */
const ROUTES = {welcome: 'Get started', live: 'Live', inventory: 'Inventory', labels: 'Labels', profiles: 'Profiles', printers: 'Printers', ai: 'AI Import', settings: 'Settings'};
let current = null;
function route() {
  if (location.hash.startsWith('#/settings/ai/chatgpt-return')) {
    // Back from "Continue with ChatGPT": take the one-time result out of the address (and history) first.
    const callback = location.hash;
    history.replaceState(null, '', location.pathname + location.search + '#/settings/ai');
    returnFromChatGPT(callback);
  }
  const [name, ...rest] = location.hash.replace(/^#\/?/, '').split('/');
  const page = ROUTES[name] ? name : 'live';
  if (page !== current) {
    if (current === 'live') stopCamera('Camera stopped when you left Live.');
    current = page;
    for (const s of document.querySelectorAll('[data-page]')) s.hidden = s.dataset.page !== page;
    for (const a of document.querySelectorAll('[data-route]')) a.dataset.route === page ? a.setAttribute('aria-current', 'page') : a.removeAttribute('aria-current');
    document.title = `${ROUTES[page]} · Printport`;
    window.scrollTo(0, 0);
    if (document.activeElement && document.activeElement !== document.body && document.activeElement.closest?.('nav')) $('main').focus({preventScroll: true});
  }
  const spoolId = page === 'inventory' && rest[0] === 'spool' && Number(rest[1]) ? Number(rest[1]) : null;
  $('spool-view').hidden = !spoolId; $('inv-list').hidden = !!spoolId;
  if (page === 'live') live.start(); else live.stop();
  if (page === 'welcome') welcome.show();
  if (page === 'inventory' && rest[0] === 'add') { history.replaceState(null, '', '#/inventory'); setTimeout(() => window.printportWizard?.open(), 0); }
  if (page === 'inventory') {
    if (spoolId) {
      document.title = `Spool #${spoolId} · Printport`; window.scrollTo(0, 0);
      if (!spoolsById.get(spoolId)) $('spool-view').replaceChildren(h('p', {class: 'skeleton', role: 'status'}, `Loading spool #${spoolId}…`));
      loadInventory().then(() => spoolDetail.show(spoolId), () => spoolDetail.show(spoolId));
    }
    else inventory.load();
  }
  if (page === 'settings') settingsUI.show(rest, {status: () => loadStatus(), ai: () => aiProviders.load(), system: () => systemUI.load()});
  if (page === 'printers') printersPage.show(rest); else printersPage.stop();
  if (page === 'ai') aiImport.show(rest);
  if (page === 'profiles') profilesUI.show(rest);
  if (page === 'labels') labels.show(rest[0] === 'spool' && Number(rest[1]) ? Number(rest[1]) : null, rest[0]);
}
addEventListener('hashchange', route);
async function returnFromChatGPT(callback) {
  const note = h('div', {class: 'notice', role: 'status', id: 'chatgpt-return'}, 'Finishing the ChatGPT sign-in…');
  document.getElementById('chatgpt-return')?.remove();
  document.querySelector('[data-page="settings"]')?.prepend(note);
  try {
    const r = await fetch('/api/ai/chatgpt/complete', {method: 'POST', headers: {'Content-Type': 'application/json', 'X-Printport-Request': '1'}, body: JSON.stringify({callback})});
    const d = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(typeof d.detail === 'string' ? d.detail : `Sign-in failed (${r.status})`);
    note.className = 'notice ok';
    note.replaceChildren(h('strong', {}, `Connected to ChatGPT as ${d.email || 'your account'}.`), ' Photo identification can now use your ChatGPT plan. You can close any leftover sign-in tab.');
    aiProviders.load();
  } catch (e) { note.className = 'notice warn'; note.textContent = e.message; }
}

/* ---------- Shared data ---------- */
let spoolsById = new Map();
let inventoryState = {status: 'idle', spools: [], error: null, loadedAt: 0};
let dashboard = null;
let spoolmanWrites = false;
async function loadInventory(force = false) {
  if (!force && inventoryState.status === 'ok' && Date.now() - inventoryState.loadedAt < 60000) return inventoryState;
  try {
    const data = await getJSON('/api/inventory');
    const spools = Array.isArray(data.spools) ? data.spools : [];
    inventoryState = {status: 'ok', spools, error: null, loadedAt: Date.now(), readOnly: data.read_only === true};
    spoolsById = new Map(spools.map(s => [s.id, s]));
  } catch (error) {
    inventoryState = {...inventoryState, status: 'error', error};
  }
  return inventoryState;
}
function spoolColors(spool) {
  const f = spool?.filament || {};
  const multi = (f.multi_color_hexes || []).map(safeHex).filter(Boolean);
  if (multi.length) return multi;
  const one = safeHex(f.color);
  return one ? [one] : [];
}
function nominal(spool) { return isNum(spool?.initial_weight) && spool.initial_weight > 0 ? spool.initial_weight : isNum(spool?.filament?.weight) && spool.filament.weight > 0 ? spool.filament.weight : null; }
function nominalSource(spool) { return isNum(spool?.initial_weight) && spool.initial_weight > 0 ? 'spool initial weight' : isNum(spool?.filament?.weight) && spool.filament.weight > 0 ? 'product nominal weight' : null; }
function fillOf(spool) { const n = nominal(spool); return n && isNum(spool?.remaining_weight) ? Math.max(0, Math.min(1, spool.remaining_weight / n)) : null; }
const lowThreshold = () => { const v = Number(store.get('printport-low-stock', '250')); return Number.isFinite(v) && v >= 0 ? v : 250; };
function loadedSlots() {
  const map = new Map();
  for (const slot of dashboard?.slots || []) if (slot.spool_id !== null && slot.spool_id !== undefined) map.set(slot.spool_id, slot.label);
  return map;
}
function spoolStatus(spool, loaded) {
  if (spool.archived === true) return {key: 'archived', text: 'Archived', cls: ''};
  if (loaded.has(spool.id)) return {key: 'loaded', text: `Loaded · ${loaded.get(spool.id)}`, cls: 'info-pill'};
  if (!isNum(spool.remaining_weight)) return {key: 'unknown', text: 'Weight unknown', cls: ''};
  if (spool.remaining_weight <= 0) return {key: 'empty', text: 'Empty', cls: 'bad'};
  if (spool.remaining_weight <= lowThreshold()) return {key: 'low', text: 'Low stock', cls: 'warn'};
  return {key: 'stock', text: 'In stock', cls: 'ok'};
}

/* ---------- Live ---------- */
let selectedSlot = null;
const live = {
  timer: null, historyAt: 0,
  start() {
    if (this.timer) return;
    this.tick();
    this.timer = setInterval(() => { if (!document.hidden) this.tick(); }, 15000);
  },
  stop() { clearInterval(this.timer); this.timer = null; },
  async tick() {
    loadInventory().then(() => dashboard && renderFeeder());
    try { dashboard = await getJSON(dashURL()); dashboard.__error = null; }
    catch (error) { dashboard = {__error: error.message, __detail: error.detail || null}; }
    // Nothing configured (or monitoring paused on purpose) is a state, not a failure: no red "Unavailable".
    const empty = dashboard.configured === false;
    $('live-empty').hidden = !empty;
    for (const el of document.querySelectorAll('.live-when-printer')) el.hidden = empty;
    if (empty) {
      const paused = dashboard.state === 'paused';
      $('live-empty-title').textContent = paused ? 'Monitoring paused' : 'No printer yet';
      $('live-empty-pill').textContent = paused ? 'Paused' : 'Not set up';
      $('live-empty-text').textContent = dashboard.message || '';
      $('live-empty-add').textContent = paused ? 'Open Printers' : 'Add a printer';
      $('live-empty-add').href = paused ? '#/printers' : '#/printers/add';
      return;
    }
    renderPrinter(); renderFeeder(); renderEnvironment(); renderChart(); renderLight();
    if (Date.now() - this.historyAt > 60000) { this.historyAt = Date.now(); renderHistory(); }
  },
};
let livePrinter = store.get('printport-live-printer', '');
const dashURL = () => '/api/printer/dashboard' + (livePrinter ? `?printer_id=${encodeURIComponent(livePrinter)}` : '');
async function loadPrinterChoices() {
  const sel = $('printer-select');
  try {
    const list = (await getJSON('/api/printport/v1/printers')).filter(p => p.enabled);
    sel.hidden = list.length < 2;
    if (list.length < 2) return;
    if (!list.some(p => p.id === livePrinter)) livePrinter = list[0].id;
    sel.replaceChildren(...list.map(p => h('option', {value: p.id, selected: p.id === livePrinter}, p.name)));
  } catch { sel.hidden = true; }
}
$('printer-select').addEventListener('change', e => { livePrinter = e.target.value; store.set('printport-live-printer', livePrinter); selectedSlot = null; envHistoryKey = ''; live.tick(); });
loadPrinterChoices();
const CONN = {online: ['ok', 'Online'], stale: ['warn', 'Stale'], offline: ['bad', 'Offline'], unknown: ['', 'Unknown']};
// The stored record supplies the name. The printer's own "model" field carries its hostname.
function printerDisplayName(p) {
  if (p.display_name) return p.display_name;
  const host = p.hostname || p.id;
  if (p.model && p.model !== host) return `Creality ${String(p.model).replace(/^creality\s*/i, '')}`;
  return 'Creality printer';
}
const printerSafeId = p => String(p.printer_id || p.record_id || p.id || 'default').replace(/[^A-Za-z0-9._-]/g, '_').slice(0, 80);
const printerKey = p => 'printer:' + printerSafeId(p);
loadHardwareImages().then(() => { if (dashboard) { renderPrinter(); renderFeeder(); } });
function renderPrinter() {
  const d = dashboard || {};
  const p = d.printer || {};
  const cfsUnit = (d.units || []).find(u => u.kind === 'creality-cfs');
  const cfsColors = cfsUnit ? (cfsUnit.slots || []).map(l => (d.slots || []).find(s => s.label === l)).map(s => s && s.view?.status !== 'unloaded' ? safeHex(s.color) : null) : null;
  const activeSlot = (d.slots || []).find(s => s.label === d.active_filament_slot);
  const pkey = printerKey(p), ptext = [p.detected_model, `${p.display_name || ''} ${p.model || ''}`];   // the reported model decides first
  const pic = pictureFor(pkey, 'printer', ptext);
  const photoBox = $('printer-photo');
  photoBox.classList.toggle('has-photo', !!pic);
  if (pic) {
    const first = (d.units || [])[0];
    const lanes = first ? (first.slots || []).map(l => (d.slots || []).find(s => s.label === l)).filter(Boolean) : [];
    const dots = pic.anchors?.length ? lanes.map(sl => { const v = slotView(sl); return {el: h('span', {'aria-hidden': 'true'}), lane: {status: v.status, colors: v.colors, fill: v.fill, active: sl.label === d.active_filament_slot}}; }) : [];
    const art = renderPhoto(pic, {lanes: dots.map(x => x.lane), bays: dots.map(x => x.el), h, caption: false});
    art.el.querySelector('.pb-strip')?.remove();                    // the slot list is shown under the filament units
    const t = d.temperatures || {}, nozzle = t.nozzle?.actual, prog = p.progress;
    const tele = [isNum(nozzle) ? `${Math.round(nozzle)}°` : null, p.print_status === 'printing' && isNum(prog) ? `${Math.round(prog)}%` : null].filter(Boolean);
    if (tele.length) art.el.querySelector('.pb-frame').append(h('span', {class: 'pb-tele', 'aria-hidden': 'true'}, tele.join(' · ')));
    photoBox.replaceChildren(art.el);
    photoBox.title = pic.source === 'upload' ? 'Your photo of this printer' : `${pic.title} (photo of the model, not of your printer). ${creditText(pic.credit)}`;
  } else {
    photoBox.innerHTML = printerSVG({adapter: p.adapter || 'creality-k2', name: p.display_name || p.model, cfs: cfsColors, part: p.print_status === 'printing' ? activeSlot?.color : null});
    photoBox.title = 'Illustration of the printer model, not a photo of your printer';
  }
  if (!d.__error) photoBox.append(h('button', {class: 'pb-edit-btn', type: 'button', title: 'Change the picture', 'aria-label': 'Change the printer picture',
    onclick: () => openPictureDialog({target: pkey, kind: 'printer', name: printerDisplayName(p), text: ptext,
      slots: d.units?.[0]?.slots || [], h, onChange: () => { renderPrinter(); renderFeeder(); }}), html: icon('edit')}));
  const [cls, text] = d.__error ? ['bad', 'Unavailable'] : CONN[p.connection] || CONN.unknown;
  $('printer-conn').className = 'pill ' + cls; $('printer-conn').textContent = text;
  $('printer-name').textContent = printerDisplayName(p);
  const sub = [];
  if (d.__error) sub.push(d.__detail || 'Printer status is unavailable right now. Printport keeps trying every 15 seconds.');
  else {
    sub.push(p.hostname || p.id ? `Host ${p.hostname || p.id}` : null, p.firmware ? `Firmware ${p.firmware}` : null,
      `CFS: ${p.cfs_connection || 'unknown'}`, isNum(p.stale_seconds) ? `Updated ${ago(p.stale_seconds)}` : 'Update time unknown');
  }
  $('printer-sub').textContent = sub.filter(Boolean).join(' · ');
  const state = p.print_status;
  const STATE = {printing: 'Printing', paused: 'Paused', complete: 'Complete', cancelled: 'Cancelled', error: 'Error', standby: 'Idle'};
  const printing = state === 'printing';
  $('job-ico').className = 'state-ico' + (printing ? '' : ' idle');
  $('job-ico').innerHTML = icon(printing ? 'play' : 'dot');
  $('job-state').textContent = d.__error ? 'Unknown' : STATE[state] || (state ? String(state) : 'Unknown state');
  $('job-file').textContent = p.filename || (d.__error ? '' : 'No job reported');
  const pct = isNum(p.progress) ? p.progress : null;
  const bar = $('job-bar');
  bar.classList.toggle('unknown', pct === null);
  bar.firstElementChild.style.width = pct === null ? '0' : `${pct}%`;
  pct === null ? bar.removeAttribute('aria-valuenow') : bar.setAttribute('aria-valuenow', String(pct));
  $('job-pct').textContent = pct === null ? '—' : `${Math.round(pct)}%`;
  const elapsed = duration(p.print_duration);
  $('job-times').textContent = [elapsed ? `Elapsed ${elapsed}` : null, d.estimated_completion ? `Done ${dateText(d.estimated_completion)}` : 'Remaining time not reported'].filter(Boolean).join(' · ');
  const temps = $('temps'); temps.replaceChildren();
  for (const [label, key, ico] of [['Nozzle', 'nozzle', 'nozzle'], ['Bed', 'bed', 'bed'], ['Chamber', 'chamber', 'chamber']]) {
    const t = d.temperatures?.[key];
    const actual = isNum(t?.actual) ? t.actual : null, target = isNum(t?.target) ? t.target : null;
    const stale = p.connection !== 'online';
    temps.append(h('div', {class: 'temp'},
      h('div', {class: 't-label', html: icon(ico) + `<span></span>`}),
      h('div', {class: 't-val'}, actual === null ? '—' : actual.toFixed(1), actual === null ? '' : h('small', {}, ' °C')),
      h('div', {class: 't-target'}, actual === null ? 'Unavailable' : target ? `/ ${target.toFixed(0)} °C target` : 'No target', stale && actual !== null ? ' · last known' : '')));
    temps.lastChild.querySelector('span').textContent = label;
  }
}
function slotSpool(slot) { return slot.spool_id !== null && slot.spool_id !== undefined ? spoolsById.get(slot.spool_id) || null : null; }
function slotView(slot) {
  const spool = slotSpool(slot);
  const printerHex = safeHex(slot.color);
  const colors = printerHex ? [printerHex] : spool ? spoolColors(spool) : [];
  // Fill comes from the inventory only. The printer's occupancy claim never zeroes it (dev.10 fix).
  const view = slot.view || {};
  const fill = isNum(view.fill) ? view.fill : spool ? fillOf(spool) : null;
  const status = view.status || (slot.state === 'empty' ? (spool ? 'assigned_but_empty' : 'unloaded') : slot.state === 'disconnected' ? 'disconnected' : spool ? 'loaded' : slot.state === 'loaded' ? 'unassigned' : 'unknown');
  return {spool, colors, fill, status, empty: status === 'unloaded', warnings: view.warnings || [], view,
    colorSource: printerHex ? 'printer' : colors.length ? 'inventory' : null};
}
function renderFeeder() {
  const d = dashboard || {};
  const slots = Array.isArray(d.slots) ? d.slots : [];
  const stage = $('feeder-stage'), tiles = $('slot-tiles');
  stage.replaceChildren(); tiles.replaceChildren();
  const conn = d.__error ? 'unavailable' : d.printer?.cfs_connection || 'unknown';
  $('feeder-conn').className = 'pill ' + (conn === 'connected' ? 'ok' : conn === 'disconnected' || conn === 'unavailable' ? 'bad' : '');
  $('feeder-conn').textContent = conn[0].toUpperCase() + conn.slice(1);
  $('feeder-age').textContent = isNum(d.printer?.stale_seconds) ? `Telemetry ${ago(d.printer.stale_seconds)}` : '';
  if (!slots.length) {
    stage.append(h('p', {class: 'muted'}, d.__error ? 'Filament positions unavailable: the printer service did not respond.' : 'No filament positions reported.'));
    $('slot-detail').replaceChildren(h('p', {class: 'muted'}, 'No slot data.'));
    return;
  }
  // Units come from the adapter's feeder metadata (kind, name, slot list), never from label formats.
  const byLabel = new Map(slots.map(s => [s.label, s]));
  const unitList = Array.isArray(d.units) && d.units.length ? d.units
    : [{kind: 'generic', name: 'Filament', slots: slots.map(s => s.label)}];
  const enclosures = unitList.filter(u => u.kind !== 'external-holder');
  $('feeder-title').textContent = enclosures.length > 1 ? `${enclosures.length} filament units` : enclosures[0]?.name || 'Filament';
  if (!selectedSlot || !slots.some(s => s.label === selectedSlot)) selectedSlot = d.active_filament_slot || slots.find(s => s.state === 'loaded')?.label || slots[0].label;
  const bay = slot => {
    const v = slotView(slot);
    const feeding = d.active_filament_slot === slot.label;
    const what = STATUS_TEXT[v.status] || cap(slot.state);
    const label = `Slot ${slot.label}: ${what}${slot.material ? ', ' + slot.material : ''}${v.spool ? ', ' + (v.spool.filament?.name || 'spool #' + v.spool.id) : ''}${feeding ? ', feeding now' : ''}${slot.tag_reported ? ', RFID tag detected' : ''}${v.warnings.length ? ', ' + v.warnings.length + ' warning' : ''}`;
    const badges = [
      slot.tag_reported ? h('span', {class: 'hb rfid', title: 'RFID tag detected by the printer'}, 'RFID') : null,
      v.status === 'unassigned' ? h('span', {class: 'hb q', title: 'Loaded, but no inventory spool is assigned'}, '?') : null,
      v.warnings.length ? h('span', {class: 'hb warn', title: v.warnings.map(w => w.message).join('\n'), html: icon('alert')}) : null];
    return h('button', {class: 'bay', type: 'button', 'aria-pressed': String(selectedSlot === slot.label), 'aria-label': label, title: label, onclick: () => select(slot.label), 'data-status': v.status},
      h('span', {class: 'hb-row'}, ...badges.filter(Boolean)),
      h('span', {class: 'bay-label' + (feeding ? ' feeding' : '')}, slot.label));
  };
  const KIND_NAME = {'creality-cfs': 'Creality CFS', 'bambu-ams': 'Bambu AMS', 'bambu-ams-2-pro': 'Bambu AMS 2 Pro', 'bambu-ams-lite': 'Bambu AMS Lite',
    'bambu-ams-ht': 'Bambu AMS HT', 'anycubic-ace': 'Anycubic ACE Pro', 'prusa-mmu3': 'Prusa MMU3', 'happy-hare': 'Happy Hare MMU', afc: 'BoxTurtle (AFC)',
    external: 'External spool holder', 'external-holder': 'Spool holder'};
  for (const unit of unitList) {
    const lanes = (unit.slots || []).map(l => byLabel.get(l)).filter(Boolean);
    if (!lanes.length) continue;
    const views = lanes.map(slotView);
    const laneData = lanes.map((sl, i) => ({status: unit.connected === false ? 'disconnected' : views[i].status, colors: views[i].colors, fill: views[i].fill,
      active: sl.label === d.active_filament_slot}));
    const ukey = `unit:${printerSafeId(d.printer || {})}:${unit.unit_index ?? unitList.indexOf(unit)}`;
    const upic = pictureFor(ukey, 'unit', unit.kind);
    // Slot positions pair with the slots in physical order only while the printer reports every slot of a typed unit.
    const complete = unit.connected !== false && lanes.length === (unit.slots || []).length && slotMappingReliable(unit, lanes.length);
    const art = upic ? renderPhoto(upic, {lanes: laneData, bays: lanes.map(bay), h, widthMm: unitWidth(unit, lanes.length), complete})
      : renderUnit(unit, {lanes: laneData, bays: lanes.map(bay), h});
    const pictureBtn = d.__error ? null : h('button', {class: 'btn ghost small pb-unit-btn', type: 'button', 'aria-label': `Change the picture of ${unit.name || 'this unit'}`,
      onclick: () => openPictureDialog({target: ukey, kind: 'unit', name: unit.name || KIND_NAME[unit.kind] || 'Filament unit', text: unit.kind,
        slots: complete ? lanes.map(sl => sl.label) : [], note: complete ? '' : 'Slot positions can be placed while the printer reports every slot of this unit.',
        h, onChange: () => renderFeeder()})}, upic ? 'Picture' : 'Use a photo');
    const ue = unit.environment;
    const envChips = [];
    if (ue && ue.status !== 'unsupported') {
      const dim = ue.status !== 'ok';
      if (isNum(ue.temperature_c)) envChips.push(h('span', {class: 'env-chip' + (dim ? ' dim' : ''), html: icon('thermo')}, `${ue.temperature_c.toFixed(1)} °C`));
      if (isNum(ue.humidity_pct)) envChips.push(h('span', {class: 'env-chip' + (dim ? ' dim' : '') + (ue.alert ? ' warn' : ''), html: icon('drop')}, `${Math.round(ue.humidity_pct)}% RH`));
      if (dim) envChips.push(h('span', {class: 'faint small'}, ue.status === 'stale' ? `stale · ${envAgo(ue.age_seconds)}` : ue.status === 'unavailable' ? 'sensor not reporting' : ue.status));
    }
    stage.append(h('figure', {class: 'hw-unit' + (unit.connected === false ? ' off' : ''), 'data-kind': unit.kind, role: 'group', 'data-w': String(art.width),
      'aria-label': `${unit.name || KIND_NAME[unit.kind] || 'Filament unit'}${unit.connected === false ? ', disconnected' : ''}`},
      art.el, h('figcaption', {}, h('strong', {}, unit.name || KIND_NAME[unit.kind] || 'Filament unit'),
        unit.name && KIND_NAME[unit.kind] && unit.name !== KIND_NAME[unit.kind] ? h('span', {class: 'faint'}, KIND_NAME[unit.kind]) : null,
        unit.connected === false ? h('span', {class: 'pill bad'}, 'Disconnected') : unit.reported === false ? h('span', {class: 'pill plain', title: 'Declared on the printer page; the printer does not report it'}, 'Declared') : null,
        ...envChips, pictureBtn)));
  }
  layoutStage(stage);
  tiles.style.setProperty('--tiles', String(slots.length));
  for (const slot of slots) {
    const v = slotView(slot);
    const pct = v.fill === null ? null : Math.round(v.fill * 100);
    tiles.append(h('button', {class: 'slot-tile', type: 'button', 'aria-pressed': String(selectedSlot === slot.label), onclick: () => select(slot.label), 'aria-label': `Slot ${slot.label} details`},
      h('div', {class: 'row1'}, h('span', {class: 'swatch' + (v.colors.length ? '' : ' unknown'), style: v.colors.length ? `background:${v.colors[0]}` : null}), slot.material || v.spool?.filament?.material || STATUS_TEXT[v.status] || cap(slot.state),
        v.warnings.length ? h('span', {class: 'tile-warn', title: v.warnings.map(w => w.message).join('\n'), html: icon('alert')}) : null),
      h('div', {class: 'row2'}, `${slot.label}${v.spool ? ' · ' + (v.spool.filament?.name || 'Spool #' + v.spool.id) : ''}`),
      h('div', {class: 'row3'}, h('div', {class: 'bar' + (pct === null ? ' unknown' : pct * 1 <= 20 ? ' low' : ''), html: `<i style="width:${pct ?? 0}%"></i>`}), pct === null ? '—' : `${pct}%`)));
  }
  renderSlotDetail();
}
// One scale (px per mm) for every unit on the stage so they stay proportionate to each other; rows wrap.
function layoutStage(stage) {
  const figs = [...stage.querySelectorAll('.hw-unit')];
  if (!figs.length) return;
  const cs = getComputedStyle(stage);
  const avail = stage.clientWidth - parseFloat(cs.paddingLeft) - parseFloat(cs.paddingRight) - 2;
  if (!avail) return;
  const gap = 18, ws = figs.map(f => Number(f.dataset.w) || 300);
  const total = ws.reduce((a, b) => a + b, 0);
  const fitOne = (avail - gap * (figs.length - 1)) / total;
  const maxScale = innerWidth < 640 ? 1.2 : 1.55;
  // One row when the units still read well at that size; otherwise wrap, keeping one shared scale.
  const minRow = innerWidth < 640 ? .5 : .8;
  const scale = fitOne >= minRow ? Math.min(fitOne, maxScale) : Math.min(maxScale, avail / Math.max(...ws), Math.max(fitOne, .8));
  figs.forEach((f, i) => { f.style.width = `${Math.min(avail, ws[i] * scale)}px`; });
}
if (window.ResizeObserver) new ResizeObserver(() => { const st = document.getElementById('feeder-stage'); if (st) layoutStage(st); }).observe(document.getElementById('feeder-stage'));
const cap = s => s ? s[0].toUpperCase() + s.slice(1) : 'Unknown';
const STATUS_TEXT = {loaded: 'Loaded', unassigned: 'Loaded, no spool assigned', unloaded: 'Empty position', assigned_but_empty: 'Check slot', depleted: 'Spool used up', disconnected: 'Disconnected', unknown: 'Unknown'};
const STATUS_PILL = {loaded: 'ok', unassigned: 'plain', unloaded: 'plain', assigned_but_empty: 'warn', depleted: 'warn', disconnected: 'bad', unknown: 'plain'};
const PRINTER_TEXT = {loaded: 'Filament loaded', empty: 'Slot empty', unknown: 'Unknown', disconnected: 'Unit disconnected'};
function select(label) { selectedSlot = label; renderFeeder(); }
function renderSlotDetail() {
  const d = dashboard || {};
  const slot = (d.slots || []).find(s => s.label === selectedSlot);
  const host = $('slot-detail'); host.replaceChildren();
  if (!slot) { host.append(h('p', {class: 'muted'}, 'Select a slot.')); return; }
  const v = slotView(slot);
  const active = d.active_filament_slot === slot.label;
  // Header: a small spool beside the name and status, then one remaining-weight bar. Grams and percentage
  // come from the same server-side classification (inventory net weights), so they always agree.
  const name = v.spool?.filament?.name || (v.status === 'unloaded' ? 'Empty slot' : slot.material ? `${slot.material}` : 'Unidentified filament');
  const sub = v.spool ? [`#${v.spool.id}`, v.spool.filament?.manufacturer, v.spool.filament?.material].filter(Boolean).join(' · ')
    : slot.spool_id ? `Spool #${slot.spool_id} is no longer in the inventory` : v.status === 'unloaded' ? 'No spool assigned' : 'No spool assigned';
  host.append(h('div', {class: 'sd-head'},
    h('div', {class: 'sd-spool', html: spoolSVG({colors: v.colors, fill: v.fill, empty: v.empty, title: `Slot ${slot.label} spool`})}),
    h('div', {class: 'sd-title'},
      h('div', {class: 'sd-pills'}, h('span', {class: 'pill plain'}, slot.label), active ? h('span', {class: 'pill ok'}, 'Active feed') : null,
        h('span', {class: 'pill ' + (STATUS_PILL[v.status] || 'plain')}, STATUS_TEXT[v.status] || cap(v.status))),
      h('h3', {}, h('span', {class: 'swatch' + (v.colors.length ? '' : ' unknown'), style: v.colors.length ? `background:${v.colors[0]}` : null}), name),
      h('div', {class: 'small muted'}, sub))));
  const remaining = isNum(v.view.inventory_remaining_g) ? v.view.inventory_remaining_g : isNum(v.spool?.remaining_weight) ? v.spool.remaining_weight : null;
  const net = isNum(v.view.nominal_g) ? v.view.nominal_g : v.spool ? nominal(v.spool) : null;
  if (v.spool) {
    const pct = v.fill === null ? null : Math.round(v.fill * 100);
    host.append(h('div', {class: 'sd-remain', title: v.view.nominal_source ? `Percentage of the ${v.view.nominal_source}` : ''},
      h('div', {class: 'sd-remain-text'}, h('strong', {}, remaining === null ? 'Remaining unknown' : `${fmtG(remaining)} left`),
        h('span', {class: 'muted'}, net ? ` of ${fmtG(net)} net${pct !== null ? ` · ${pct}%` : ''}` : '')),
      h('div', {class: 'bar' + (pct === null ? ' unknown' : pct <= 20 ? ' low' : ''), html: `<i style="width:${pct ?? 0}%"></i>`})));
    const product = v.spool.filament?.weight;
    if (isNum(product) && isNum(v.spool.initial_weight) && Math.abs(product - v.spool.initial_weight) >= 1)
      host.append(h('p', {class: 'small faint sd-note'}, `This spool started at ${fmtG(v.spool.initial_weight)} net; the product lists ${fmtG(product)}. The percentage uses the spool's own starting weight. Edit the spool if that is wrong.`));
  }
  if (slot.view) for (const w of v.warnings) host.append(h('div', {class: 'notice warn', html: icon('alert')}, w.message));
  else {
    const mismatch = v.spool && slot.material && v.spool.filament?.material && slot.material.toUpperCase() !== v.spool.filament.material.toUpperCase();
    if (slot.reassignment_needed) host.append(h('div', {class: 'notice warn', html: icon('alert')}, 'The printer reports a different filament in this slot since the spool was assigned. Confirm it is still the same spool, or assign another.'));
    if (mismatch) host.append(h('div', {class: 'notice warn', html: icon('alert')}, `Printer reports ${slot.material} but the assigned spool is ${v.spool.filament.material}.`));
  }
  const rows = [
    ['Material', slot.material || 'Not reported'],
    ['Color', v.colorSource === 'printer' ? v.colors[0] : 'Not reported'],
    ['Slot state', PRINTER_TEXT[v.view.printer_state || slot.state] || cap(slot.state)],
    ['Spool sensor', v.view.sensor === 'detected' ? 'Filament detected' : v.view.sensor === 'not_detected' ? 'No filament detected' : 'None reported'],
    ['Tag', slot.rfid ? 'RFID data reported' : 'None'],
  ];
  if (isNum(slot.remaining_length)) rows.push(['Tag length estimate', `${slot.remaining_length} (printer units, unverified)`]);
  host.append(h('details', {class: 'sd-printer'}, h('summary', {}, `Printer data · ${ago(d.printer?.stale_seconds)}`),
    h('dl', {class: 'kv'}, rows.flatMap(([k, val]) => [h('dt', {}, k), h('dd', {}, val)])),
    h('p', {class: 'small faint'}, `Remaining comes from the inventory${v.colorSource ? `; color from the ${v.colorSource}` : ''}. Printer data never changes inventory weights.`)));
  if (v.spool) host.append(h('a', {class: 'btn sm sd-open', href: `#/inventory/spool/${v.spool.id}`}, 'Open spool'));
  if (d.printer?.printer_id) host.append(slotAssignment(d, slot));
  // Compact two-column strip under the hardware: identity and amount | printer data and assignment.
  const left = h('div', {class: 'sd-col'}), right = h('div', {class: 'sd-col'});
  for (const el of [...host.children]) (el.matches('.sd-head, .sd-remain, .sd-note, .notice') ? left : right).append(el);
  host.append(left, right);
}
// Slot → spool assignment (Printport-native).
function slotAssignment(d, slot) {
  const box = h('div', {class: 'assign', style: 'margin-top:10px;display:grid;gap:6px'});
  const url = `/api/printport/v1/printers/${encodeURIComponent(d.printer.printer_id)}/slots/${encodeURIComponent(slot.label)}`;
  const status = h('p', {class: 'small muted', role: 'status'});
  const seen = new Set();
  const options = [h('option', {value: ''}, slot.spool_id ? 'Change spool…' : 'Assign a spool…')];
  const add = (sp, why) => { if (!sp || seen.has(sp.id)) return; seen.add(sp.id);
    options.push(h('option', {value: String(sp.id)}, `#${sp.id} · ${[sp.manufacturer, sp.name, sp.material].filter(Boolean).join(' · ')}${why ? ' — matches ' + why : ''}`)); };
  for (const c of slot.candidates || []) add(c, (c.match_reasons || []).join(', '));
  for (const sp of d.all_spools || []) add(sp, '');
  const pick = h('select', {class: 'input', 'aria-label': `Spool for slot ${slot.label}`}, ...options);
  const call = async (method, path, body) => {
    status.textContent = 'Saving…';
    try {
      const r = await fetch(url + path, {method, headers: {'Content-Type': 'application/json', 'X-Printport-Request': '1'}, body: body ? JSON.stringify(body) : undefined});
      if (!r.ok) { let m = 'Not saved'; try { m = (await r.json()).detail || m; } catch {} throw new Error(m); }
      status.textContent = 'Saved.';
      dashboard = await getJSON(dashURL()); renderFeeder();
    } catch (e) { status.textContent = e.message; }
  };
  const row = h('div', {class: 'assign-row'}, pick,
    h('button', {class: 'btn sm primary', type: 'button', onclick: () => pick.value ? call('PUT', '/assignment', {spool_id: Number(pick.value)}) : status.textContent = 'Choose a spool first.'}, slot.spool_id ? 'Change' : 'Assign'));
  if (slot.spool_id) row.append(h('button', {class: 'btn sm ghost', type: 'button', onclick: () => call('DELETE', '/assignment')}, 'Clear'));
  if (slot.reassignment_needed) row.append(h('button', {class: 'btn sm', type: 'button', onclick: () => call('POST', '/confirm')}, 'Same spool'));
  box.append(row, status, h('p', {class: 'small faint sd-foot'}, 'Assignments are kept in Printport and never change the printer. ',
    h('a', {href: `#/printers/${encodeURIComponent(d.printer.printer_id)}`}, 'Manage all slots')));
  return box;
}
// Filament-unit environment: each unit's own enclosure sensor (CFS, AMS ...), never the printer chamber.
let envHours = 24, envHistory = null, envMaint = null, envHistoryAt = 0, envHistoryKey = '';
const ENV_STATUS = {ok: null, stale: ['warn', 'Stale'], unavailable: ['plain', 'Sensor not reporting'], disconnected: ['bad', 'Disconnected'],
  unsupported: ['plain', 'No sensor'], not_reported: ['plain', 'Not reported']};
const envAgo = s => !isNum(s) ? '' : s < 60 ? `${Math.round(s)} s ago` : s < 3600 ? `${Math.round(s / 60)} min ago` : s < 86400 ? `${Math.round(s / 3600)} h ago` : `${Math.round(s / 86400)} d ago`;
document.addEventListener('click', e => {
  const b = e.target.closest('#env-range button');
  if (!b) return;
  envHours = Number(b.dataset.h);
  for (const x of document.querySelectorAll('#env-range button')) x.setAttribute('aria-pressed', String(x === b));
  loadEnvHistory(true);
});
function renderEnvironment() {
  const units = Array.isArray(dashboard?.environment) ? dashboard.environment : null;
  const grid = $('env-grid'); grid.replaceChildren();
  const alerts = $('env-alerts'); alerts.replaceChildren();
  if (!units) {    // legacy CFS-bridge payload: first CFS unit only
    const env = dashboard?.cfs_environment || {};
    grid.append(envUnit({name: 'CFS', status: isNum(env.temperature_c) || isNum(env.humidity_percent) ? 'ok' : 'unavailable',
      temperature_c: env.temperature_c, humidity_pct: env.humidity_percent, capability: {temperature: true, humidity: 'percent'}}));
    $('env-card-note').textContent = 'Reported by the CFS.';
    return;
  }
  for (const a of dashboard.environment_alerts || [])
    alerts.append(h('div', {class: 'notice warn', role: 'alert', html: icon('alert')},
      `${a.name || 'Filament unit'}: humidity ${Math.round(a.humidity_pct)}% has been at or above ${Math.round(a.threshold)}% since ${new Date(a.since * 1000).toLocaleTimeString([], {hour: '2-digit', minute: '2-digit'})}. Consider drying the filament or replacing the desiccant.`));
  for (const u of units) if (u.desiccant?.reminder) {
    const d = u.desiccant;
    alerts.append(h('div', {class: 'notice ' + (d.state === 'overdue' ? 'warn' : 'info'), role: 'status', html: icon('alert')},
      `${u.name || 'Filament unit'}: desiccant ${d.state === 'overdue' ? `was due ${fmtDays(-d.days_left)} ago` : `is due in ${fmtDays(d.days_left)}`} (every ${d.interval_days} days).`));
  }
  const shown = units.filter(u => u.status !== 'unsupported' || units.length === 1);
  if (!shown.length) grid.append(h('p', {class: 'muted small'}, 'No filament unit with an environment sensor is connected.'));
  for (const u of shown) grid.append(envUnit(u));
  const chamber = dashboard?.temperatures?.chamber?.actual;
  if (isNum(chamber)) grid.append(h('p', {class: 'small faint env-chamber', html: icon('thermo')},
    h('span', {}, `Printer chamber ${chamber.toFixed(1)} °C — the printer's own sensor, shown in Temperature history; not inside the filament unit.`)));
  const caps = [...new Set(shown.map(u => u.capability?.source).filter(Boolean))];
  const unverified = shown.some(u => u.capability && !u.capability.verified && u.status !== 'unsupported');
  $('env-card-note').textContent = (caps.length ? `Source: ${caps.join('; ')}.` : '') + (unverified ? ' Some values come from published protocol notes and are not yet verified on hardware.' : '')
    + ' Read-only: Printport never changes drying or printer settings.';
  loadEnvHistory();
}
function envUnit(u) {
  const st = u.status in ENV_STATUS ? ENV_STATUS[u.status] : ['plain', u.status];
  const high = isNum(u.humidity_pct) && isNum(u.threshold) && u.humidity_pct >= u.threshold;
  const dim = u.status !== 'ok';
  const t = isNum(u.temperature_c) ? `${u.temperature_c.toFixed(1)} °C` : '—';
  const rh = isNum(u.humidity_pct) ? `${Math.round(u.humidity_pct)}%` : isNum(u.humidity_index) ? `level ${u.humidity_index}/5` : '—';
  const when = u.last_updated ? (u.status === 'ok' ? `Updated ${envAgo(u.age_seconds)}` : `Last reading ${envAgo(u.age_seconds)}`) : u.status === 'ok' ? '' : 'No reading yet';
  return h('section', {class: 'env-unit' + (dim ? ' dim' : ''), 'aria-label': `${u.name || 'Filament unit'} environment`},
    h('div', {class: 'env-unit-head'}, h('strong', {}, u.name || 'Filament unit'), st ? h('span', {class: `pill ${st[0]}`}, st[1]) : null,
      u.alert ? h('span', {class: 'pill warn'}, 'High humidity') : null, h('span', {class: 'grow'}), h('span', {class: 'small faint', title: u.last_updated ? new Date(u.last_updated * 1000).toLocaleString() : ''}, when)),
    u.status === 'unsupported' ? h('p', {class: 'small muted'}, u.capability?.note || 'This filament system does not report its environment.') :
    h('div', {class: 'env-grid'},
      u.capability?.temperature === false ? null : h('div', {class: 'env', html: icon('thermo')}, h('div', {}, h('strong', {}, t), h('small', {}, 'Temperature'))),
      u.capability?.humidity ? h('div', {class: 'env' + (high ? ' high' : ''), html: icon('drop')}, h('div', {}, h('strong', {}, rh),
        h('small', {}, isNum(u.threshold) ? `Humidity · alert at ${Math.round(u.threshold)}%${u.threshold_source === 'material' ? ' (material)' : ''}` : 'Relative humidity'))) : null),
    u.status === 'unsupported' ? null : envGuidance(u),
    u.status === 'unsupported' ? null : envDesiccant(u));
}
const fmtDays = d => d < 1 ? 'less than a day' : `${Math.round(d)} day${Math.round(d) === 1 ? '' : 's'}`;
const fmtDate = t => new Date(t * 1000).toLocaleDateString([], {day: 'numeric', month: 'short', year: 'numeric'});
// Recommended storage (guidance) shown apart from the measured values above, never as a moisture reading.
function envGuidance(u) {
  const r = u.recommended;
  if (!r || !r.materials?.length) return h('p', {class: 'env-reco small faint'}, 'Recommended storage: no loaded material reported.');
  const lim = r.max_humidity_pct;
  const mats = r.materials.map(m => `${m.material}${isNum(m.max_humidity_pct) ? ` ≤ ${Math.round(m.max_humidity_pct)}%` : ' (no guidance)'}`).join(' · ');
  const cmp = isNum(lim) && isNum(u.humidity_pct) && u.status === 'ok' ? (u.humidity_pct > lim ? ['warn', 'Above guidance'] : ['ok', 'Within guidance']) : null;
  return h('div', {class: 'env-reco', title: r.note},
    h('div', {class: 'env-reco-head'}, h('span', {class: 'eyebrow'}, 'Recommended · guidance'),
      isNum(lim) ? h('strong', {}, `≤ ${Math.round(lim)}% RH`) : h('span', {class: 'faint'}, 'No guidance for these materials'),
      cmp ? h('span', {class: `pill ${cmp[0]}`}, cmp[1]) : null),
    h('div', {class: 'small faint'}, mats),
    h('div', {class: 'small faint'}, 'Relative humidity is not the moisture in the filament.'));
}
// An open desiccant form survives the 15-second refresh: its draft is kept per printer and unit.
const envDrafts = new Map();
function envDesiccant(u) {
  const d = u.desiccant;
  if (!d) return null;
  const draftKey = `${u.printer_id}:${u.unit}`;
  const txt = d.state === 'no_record' ? 'No replacement logged yet'
    : `${d.last_action === 'regenerated' ? 'Regenerated' : 'Replaced'} ${fmtDate(d.last_at)} · ${d.state === 'overdue' ? `overdue by ${fmtDays(-d.days_left)}` : `next in ${fmtDays(d.days_left)}`}`;
  const pill = {overdue: ['warn', 'Overdue'], due_soon: ['warn', 'Due soon'], ok: ['ok', 'OK'], no_record: ['plain', 'Not tracked']}[d.state] || ['plain', d.state];
  const box = h('div', {class: 'env-desiccant'});
  const status = h('span', {class: 'small muted', role: 'status'});
  const form = h('form', {class: 'env-log-form', hidden: true},
    h('select', {class: 'input', name: 'action', 'aria-label': 'What was done'}, h('option', {value: 'replaced'}, 'Replaced'), h('option', {value: 'regenerated'}, 'Regenerated (dried)'), h('option', {value: 'checked'}, 'Checked only')),
    h('input', {class: 'input', name: 'date', type: 'date', 'aria-label': 'Date', value: new Date().toISOString().slice(0, 10), max: new Date().toISOString().slice(0, 10)}),
    h('input', {class: 'input', name: 'note', maxlength: '300', placeholder: 'Note (optional)', 'aria-label': 'Note'}),
    h('button', {class: 'btn sm primary', type: 'submit'}, 'Save'), status);
  const draft = envDrafts.get(draftKey);
  if (draft) {
    form.hidden = !draft.open;
    for (const k of ['action', 'date', 'note']) if (draft[k] !== undefined) form.elements[k].value = draft[k];
    if (draft.focus && form.elements[draft.focus]) setTimeout(() => form.elements[draft.focus]?.focus(), 0);
  }
  const keep = () => envDrafts.set(draftKey, {...envDrafts.get(draftKey), open: !form.hidden,
    action: form.elements.action.value, date: form.elements.date.value, note: form.elements.note.value});
  form.addEventListener('input', keep); form.addEventListener('change', keep);
  form.addEventListener('focusin', e => { keep(); envDrafts.get(draftKey).focus = e.target.name || null; });
  form.addEventListener('focusout', e => { if (e.relatedTarget && !form.contains(e.relatedTarget) && envDrafts.get(draftKey)) envDrafts.get(draftKey).focus = null; });
  form.addEventListener('submit', async e => {
    e.preventDefault();
    const f = new FormData(form), day = f.get('date'), today = new Date().toISOString().slice(0, 10);
    const at = day === today ? null : Date.parse(day + 'T12:00:00') / 1000;
    status.textContent = 'Saving…';
    try {
      const r = await fetch('/api/printport/v1/environment/maintenance', {method: 'POST', headers: {'Content-Type': 'application/json', 'X-Printport-Request': '1'},
        body: JSON.stringify({printer_id: u.printer_id, unit: u.unit, action: f.get('action'), note: f.get('note') || null, at})});
      if (!r.ok) { let m = 'Not saved'; try { m = (await r.json()).detail || m; } catch {} throw new Error(typeof m === 'string' ? m : 'Not saved'); }
      status.textContent = 'Saved.'; envDrafts.delete(draftKey); envMaint = null; live.tick();
    } catch (err) { status.textContent = err.message; }
  });
  const hist = h('details', {class: 'env-log'}, h('summary', {class: 'small'}, 'Desiccant history'));
  hist.addEventListener('toggle', () => { if (hist.open) renderMaintenance(hist, u); });
  box.append(h('div', {class: 'env-desiccant-head'}, h('span', {class: 'eyebrow'}, 'Desiccant'), h('span', {class: `pill ${pill[0]}`}, pill[1]),
      h('span', {class: 'small', title: d.interval_days ? `Every ${d.interval_days} days` : ''}, txt), h('span', {class: 'grow'}),
      h('button', {class: 'btn sm ghost', type: 'button', onclick: () => { form.hidden = !form.hidden; if (form.hidden) envDrafts.delete(draftKey); else keep(); }}, 'Log')),
    form, hist);
  return box;
}
async function renderMaintenance(host, u) {
  host.querySelector('.env-log-list')?.remove();
  const list = h('div', {class: 'env-log-list small'}, 'Loading…');
  host.append(list);
  let rows;
  try { rows = await getJSON(`/api/printport/v1/environment/maintenance?printer_id=${encodeURIComponent(u.printer_id)}&unit=${encodeURIComponent(u.unit)}&limit=20`); }
  catch { list.textContent = 'History is unavailable.'; return; }
  list.replaceChildren();
  if (!rows.length) { list.append(h('p', {class: 'faint'}, 'Nothing logged yet.')); return; }
  const v = x => isNum(x?.humidity_pct) ? `${Math.round(x.humidity_pct)}%` : '—';
  for (const e of rows) list.append(h('div', {class: 'env-log-row'},
    h('div', {}, h('strong', {}, cap(e.action)), ` · ${fmtDate(e.at)}`, e.note ? h('span', {class: 'faint'}, ` · ${e.note}`) : null),
    h('div', {class: 'faint', title: `Average measured humidity ${e.window_hours} h before and after`},
      `Humidity ${e.window_hours} h before ${v(e.before)} → after ${v(e.after)}${e.after?.complete === false ? ' (still measuring)' : ''}${isNum(e.change_pct) ? ` · ${e.change_pct > 0 ? '+' : ''}${e.change_pct} pts` : ''}`),
    h('button', {class: 'btn sm ghost', type: 'button', 'aria-label': `Delete ${e.action} entry of ${fmtDate(e.at)}`, onclick: async () => {
      if (!confirm('Delete this desiccant log entry?')) return;
      const r = await fetch(`/api/printport/v1/environment/maintenance/${e.id}`, {method: 'DELETE', headers: {'X-Printport-Request': '1'}});
      if (r.ok) { envMaint = null; live.tick(); renderMaintenance(host, u); } else list.prepend(h('p', {class: 'faint'}, 'Not deleted (administrator session needed).'));
    }}, 'Delete')));
}
let envHistoryTicket = 0;
async function loadEnvHistory(force) {
  const pid = dashboard?.printer?.printer_id;
  if (!pid) return;
  const key = `${pid}:${envHours}`;
  if (!force && key === envHistoryKey && Date.now() - envHistoryAt < 60000) { renderEnvChart(); return; }
  const ticket = ++envHistoryTicket;
  let hist = null, maint = null;          // kept local until both answer, published only if still current
  try { hist = await getJSON(`/api/printport/v1/environment/history?printer_id=${encodeURIComponent(pid)}&hours=${envHours}&points=240`); }
  catch { hist = null; }
  try { maint = await getJSON(`/api/printport/v1/environment/maintenance?printer_id=${encodeURIComponent(pid)}&limit=50`); }
  catch { maint = null; }
  if (ticket !== envHistoryTicket || `${dashboard?.printer?.printer_id}:${envHours}` !== key) return;
  envHistory = hist; envMaint = maint; envHistoryKey = key; envHistoryAt = Date.now();
  renderEnvChart();
}
function renderEnvChart() {
  const host = $('env-chart'); host.replaceChildren();
  const series = (envHistory || []).filter(s => s.points.length);
  if (!series.length) { host.append(h('p', {class: 'small muted'}, envHistory ? 'History builds up as readings arrive (one sample every 5 minutes).' : 'History is unavailable.')); return; }
  const W = 360, H = 190, L = 34, R = 30, T = 10, B = 22;
  const all = series.flatMap(s => s.points);
  const thr = (dashboard?.environment || []).map(u => u.threshold).find(isNum);
  const hums = all.map(p => p.humidity_pct).filter(isNum).concat(isNum(thr) ? [thr] : []);
  const hmin = Math.max(0, Math.floor((Math.min(...hums) - 5) / 5) * 5), hmax = Math.min(100, Math.ceil((Math.max(...hums) + 5) / 5) * 5);
  const t1 = Date.now() / 1000, t0 = t1 - envHours * 3600;
  const temps = all.map(p => p.temperature_c).filter(isNum);
  const tmin = temps.length ? Math.floor(Math.min(...temps) / 5) * 5 - 5 : 0, tmax = temps.length ? Math.ceil(Math.max(...temps) / 5) * 5 + 5 : 50;
  const x = t => L + (W - L - R) * ((t - t0) / (t1 - t0));
  const yh = v => T + (H - T - B) * (1 - (v - hmin) / Math.max(1, hmax - hmin));
  const yt = v => T + (H - T - B) * (1 - (v - tmin) / Math.max(1, tmax - tmin));
  const palette = [['#4ea8ff', '#f2b632'], ['#a78bfa', '#fb923c'], ['#34d399', '#f472b6'], ['#22d3ee', '#facc15']];
  let svg = `<svg class="chart" viewBox="0 0 ${W} ${H}" role="img" aria-label="Filament unit humidity and temperature over the last ${envHours >= 48 ? envHours / 24 + ' days' : envHours + ' hours'}">`;
  for (const v of [hmin, Math.round((hmin + hmax) / 2), hmax]) svg += `<line class="grid" x1="${L}" x2="${W - R}" y1="${yh(v)}" y2="${yh(v)}"/><text x="2" y="${yh(v) + 3}">${v}%</text>`;
  for (const v of [tmin, tmax]) svg += `<text x="${W - R + 4}" y="${yt(v) + 3}">${v}°</text>`;
  if (isNum(thr)) svg += `<line x1="${L}" x2="${W - R}" y1="${yh(thr)}" y2="${yh(thr)}" stroke="#f87171" stroke-dasharray="4 3" stroke-width="1"/><text x="${L + 4}" y="${yh(thr) - 3}" fill="#f87171">alert ${Math.round(thr)}%</text>`;
  for (const m of envMaint || []) if (m.at >= t0 && m.action !== 'checked')
    svg += `<line x1="${x(m.at).toFixed(1)}" x2="${x(m.at).toFixed(1)}" y1="${T}" y2="${H - B}" stroke="#34d399" stroke-dasharray="2 3"/><text x="${(x(m.at) + 3).toFixed(1)}" y="${T + 9}" fill="#34d399">${m.action === 'regenerated' ? 'dried' : 'desiccant'}</text>`;
  const gap = Math.max(...series.map(s => s.bucket_seconds)) * 3;
  const path = (pts, k, y) => { let d = '', prev = null; for (const p of pts) { if (!isNum(p[k])) { prev = null; continue; } d += `${prev && p.at - prev <= gap ? 'L' : 'M'}${x(p.at).toFixed(1)} ${y(p[k]).toFixed(1)}`; prev = p.at; } return d; };
  const legend = [];
  series.forEach((s, i) => {
    const [ch, ct] = palette[i % palette.length];
    svg += `<path d="${path(s.points, 'humidity_pct', yh)}" fill="none" stroke="${ch}" stroke-width="2"/><path d="${path(s.points, 'temperature_c', yt)}" fill="none" stroke="${ct}" stroke-width="1.5" stroke-dasharray="5 3"/>`;
    legend.push(h('span', {}, h('i', {style: `background:${ch}`}), `${s.name} humidity`), h('span', {}, h('i', {class: 'dash', style: `border-color:${ct}`}), `${s.name} temperature`));
  });
  const fmt = envHours > 48 ? {month: 'short', day: 'numeric'} : {hour: '2-digit', minute: '2-digit'};
  for (const g of [0, .5, 1]) { const t = t0 + (t1 - t0) * g; svg += `<text x="${Math.min(W - R - 44, Math.max(L, x(t) - 20))}" y="${H - 4}">${new Date(t * 1000).toLocaleString([], fmt)}</text>`; }
  host.innerHTML = svg + '</svg>';
  host.append(h('div', {class: 'legend small'}, ...legend));
}
function renderChart() {
  const samples = Array.isArray(dashboard?.temperature_history) ? dashboard.temperature_history : [];
  const host = $('temp-chart'); host.replaceChildren();
  const series = [['nozzle', 'Nozzle', '#16c746'], ['bed', 'Bed', '#f2b632'], ['chamber', 'Chamber', '#7cc4ff']];
  const points = samples.map(s => ({t: Date.parse(s.observed_at), v: s.temperatures || {}})).filter(p => Number.isFinite(p.t));
  if (points.length < 2) {
    host.append(h('p', {class: 'muted'}, 'Not enough samples yet.'));
    $('temp-source').textContent = 'Source: Printport printer polling (read-only), kept in memory since the service restarted.';
    return;
  }
  const W = 520, H = 150, P = 26;
  const t0 = points[0].t, t1 = points.at(-1).t;
  const values = points.flatMap(p => series.map(([k]) => p.v[k]?.actual)).filter(isNum);
  const max = Math.max(50, Math.ceil(Math.max(...values) / 50) * 50), min = 0;
  const x = t => P + (W - P - 6) * ((t - t0) / Math.max(1, t1 - t0));
  const y = v => H - 18 - (H - 30) * ((v - min) / (max - min));
  let svg = `<svg class="chart" viewBox="0 0 ${W} ${H}" role="img" aria-label="Temperature history chart">`;
  for (const g of [0, .5, 1]) { const v = min + (max - min) * g; svg += `<line class="grid" x1="${P}" x2="${W - 6}" y1="${y(v)}" y2="${y(v)}"/><text x="2" y="${y(v) + 3}">${Math.round(v)}°</text>`; }
  for (const [k, , color] of series) {
    let d = '', pen = false;
    for (const p of points) { const v = p.v[k]?.actual; if (isNum(v)) { d += `${pen ? 'L' : 'M'}${x(p.t).toFixed(1)} ${y(v).toFixed(1)}`; pen = true; } else pen = false; }
    if (d) svg += `<path d="${d}" fill="none" stroke="${color}" stroke-width="2" stroke-linejoin="round"/>`;
  }
  const tt = t => new Date(t).toLocaleTimeString([], {hour: '2-digit', minute: '2-digit'});
  svg += `<text x="${P}" y="${H - 3}">${tt(t0)}</text><text x="${W - 40}" y="${H - 3}">${tt(t1)}</text></svg>`;
  host.innerHTML = svg;
  host.append(h('div', {class: 'legend'}, series.map(([, label, color]) => h('span', {}, h('i', {style: `background:${color}`}), label))));
  $('temp-source').textContent = `Source: Printport printer polling (read-only), ${points.length} samples kept in memory since the service restarted (${tt(t0)} to ${tt(t1)}).`;
}
async function renderHistory() {
  const host = $('usage-list');
  try {
    const data = await getJSON('/api/printer/history');
    host.replaceChildren();
    const events = (data.events || []).slice(0, 4);
    if (!events.length) { host.append(h('p', {class: 'muted'}, 'No printer jobs reported yet.')); return; }
    const now = Date.now() / 1000;
    for (const e of events) {
      const when = e.finished_at || e.started_at;
      const meters = isNum(e.filament_used_mm) ? `${(e.filament_used_mm / 1000).toFixed(1)} m` : 'Length unknown';
      host.append(h('div', {class: 'usage'}, h('span', {html: spoolSVG({colors: [], fill: null, title: 'Spool not attributed'})}).firstChild,
        h('div', {}, h('strong', {title: e.job || ''}, e.job || 'Unknown job'), h('small', {}, `${cap(e.status)} · ${meters}`), h('small', {}, when ? `${e.finished_at ? 'Finished' : 'Started'} ${ago(now - when)}` : 'Time unknown'))));
    }
  } catch { host.replaceChildren(h('p', {class: 'muted'}, 'Printer history unavailable.')); }
}

/* ---------- Camera ---------- */
let cameraOn = false;
function stopCamera(message = 'Camera is hidden.') {
  const img = $('camera-feed');
  if (cameraOn || img.getAttribute('src')) { img.removeAttribute('src'); img.src = ''; img.removeAttribute('src'); }
  cameraOn = false; img.hidden = true;
  $('camera-msg').hidden = false; $('camera-msg').textContent = message;
  $('camera-state').className = 'pill'; $('camera-state').textContent = 'Hidden';
  $('camera-toggle').setAttribute('aria-pressed', 'false'); $('camera-toggle').lastChild.textContent = 'Show camera';
  $('camera-fullscreen').hidden = true;
  if (document.fullscreenElement === $('camera-box')) document.exitFullscreen?.();
}
function startCamera() {
  const img = $('camera-feed');
  cameraOn = true;
  $('camera-state').className = 'pill warn'; $('camera-state').textContent = 'Connecting';
  $('camera-msg').textContent = 'Connecting to camera…';
  $('camera-toggle').setAttribute('aria-pressed', 'true'); $('camera-toggle').lastChild.textContent = 'Hide camera';
  img.src = '/api/camera/stream?ts=' + Date.now();
}
$('camera-feed').addEventListener('load', () => {
  if (!cameraOn) return;
  $('camera-feed').hidden = false; $('camera-msg').hidden = true;
  $('camera-state').className = 'pill ok'; $('camera-state').textContent = 'Live';
  $('camera-fullscreen').hidden = !document.fullscreenEnabled;
});
$('camera-feed').addEventListener('error', () => { if (cameraOn) { stopCamera('Camera unavailable. The relay may be offline or at its viewer limit.'); $('camera-state').className = 'pill bad'; $('camera-state').textContent = 'Unavailable'; } });
$('camera-toggle').addEventListener('click', () => cameraOn ? stopCamera() : startCamera());
// Chamber light: shown only for printers with a validated light command; state is what the printer reports,
// so changes from the printer screen or the manufacturer app appear on the next poll.
let lightBusy = false;
function renderLight() {
  const L = dashboard?.printer?.light, btn = $('light-toggle'), note = $('light-note');
  if (!btn) return;
  const wrap = $('light-wrap');
  if (!L || !L.supported || dashboard.__error) { wrap.hidden = true; note.textContent = ''; return; }
  wrap.hidden = false;
  const on = L.on === true;
  btn.setAttribute('aria-checked', String(on));
  wrap.classList.toggle('is-on', on); wrap.classList.toggle('is-unknown', L.on === null);
  $('light-label').textContent = L.on === null ? '—' : on ? 'On' : 'Off';
  btn.disabled = lightBusy || !L.allowed || L.on === null || dashboard.printer?.connection !== 'online'
    || (!!livePrinter && livePrinter !== dashboard.printer?.printer_id);
  wrap.classList.toggle('is-busy', lightBusy); wrap.classList.toggle('is-disabled', btn.disabled && !lightBusy);
  btn.title = !L.allowed ? 'Turn on chamber light control in Settings → Printers' : on ? 'Switch the chamber light off' : 'Switch the chamber light on';
  if (!lightBusy) note.textContent = !L.allowed ? 'Light control is off for this printer (Settings → Printers).' : L.on === null ? 'Light state not reported yet.' : '';
}
$('light-toggle')?.addEventListener('click', async () => {
  const L = dashboard?.printer?.light, pid = dashboard?.printer?.printer_id;
  // the dashboard can still show the previous printer right after the selector changed: never command that one
  if (!L?.allowed || lightBusy || !pid || (livePrinter && livePrinter !== pid)) return;
  lightBusy = true; $('light-note').textContent = L.on ? 'Switching off…' : 'Switching on…'; renderLight();
  try {
    const r = await fetch(`/api/printport/v1/printers/${encodeURIComponent(pid)}/light`, {method: 'PUT', headers: {'Content-Type': 'application/json', 'X-Printport-Request': '1'}, body: JSON.stringify({on: !L.on})});
    const body = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(typeof body.detail === 'string' ? body.detail : `Request failed (${r.status})`);
    if (dashboard?.printer?.printer_id === pid) { dashboard.printer.light = body; $('light-note').textContent = ''; }
  } catch (e) { $('light-note').textContent = e.message; }
  finally { lightBusy = false; renderLight(); }
});
$('camera-fullscreen').addEventListener('click', () => $('camera-box').requestFullscreen?.());
addEventListener('pagehide', () => stopCamera());
document.addEventListener('visibilitychange', () => { if (document.hidden && cameraOn) stopCamera('Camera stopped while the page was in the background.'); });

/* ---------- Inventory ---------- */
const COLOR_BUCKETS = ['Red', 'Orange', 'Yellow', 'Green', 'Teal', 'Blue', 'Purple', 'Pink', 'Brown', 'Black', 'Gray', 'White', 'Multicolor', 'Unknown'];
function colorBucket(spool) {
  const colors = spoolColors(spool);
  if (colors.length > 1) return 'Multicolor';
  if (!colors.length) return 'Unknown';
  const n = parseInt(colors[0].slice(1), 16), r = (n >> 16) / 255, g = ((n >> 8) & 255) / 255, b = (n & 255) / 255;
  const max = Math.max(r, g, b), min = Math.min(r, g, b), l = (max + min) / 2, s = max === min ? 0 : (max - min) / (1 - Math.abs(2 * l - 1));
  if (l < .15) return 'Black';
  if (s < .15) return l > .85 ? 'White' : 'Gray';
  let hue = max === r ? ((g - b) / (max - min)) % 6 : max === g ? (b - r) / (max - min) + 2 : (r - g) / (max - min) + 4;
  hue = (hue * 60 + 360) % 360;
  if ((hue < 40 && l < .35 && s < .7)) return 'Brown';
  if (hue < 15 || hue >= 345) return 'Red';
  if (hue < 40) return 'Orange';
  if (hue < 66) return 'Yellow';
  if (hue < 160) return 'Green';
  if (hue < 190) return 'Teal';
  if (hue < 255) return 'Blue';
  if (hue < 300) return 'Purple';
  return 'Pink';
}
const STATUS_OPTIONS = [['active', 'Active spools'], ['all', 'All, including archived'], ['stock', 'In stock'], ['low', 'Low stock'], ['loaded', 'Loaded in printer'], ['unknown', 'Weight unknown'], ['archived', 'Archived']];
const SORTS = [['recent', 'Recently added'], ['remaining-asc', 'Remaining: low to high'], ['remaining-desc', 'Remaining: high to low'], ['maker', 'Manufacturer'], ['id', 'Spool ID']];
const inventory = {
  view: store.get('printport-inv-view', 'grid'),
  async load() {
    const host = $('inv-results');
    if (inventoryState.status !== 'ok') host.replaceChildren(h('p', {class: 'skeleton'}, 'Loading inventory…'));
    if (!dashboard) getJSON('/api/printer/dashboard').then(d => { dashboard = d; this.render(); }).catch(() => {});
    const state = await loadInventory();
    if (state.status !== 'ok') {
      $('metrics').replaceChildren();
      host.replaceChildren(h('div', {class: 'card empty'}, h('strong', {}, 'Inventory unavailable'), h('p', {}, 'Printport could not read the inventory. Nothing is shown rather than outdated data.'), h('button', {class: 'btn', type: 'button', style: 'margin-top:10px', onclick: () => loadInventory(true).then(() => this.load())}, 'Retry')));
      return;
    }
    this.populateFilters(); this.render();
  },
  populateFilters() {
    const spools = inventoryState.spools;
    const fill = (id, label, values, labels = null) => {
      const select = $(id), prev = select.value;
      select.replaceChildren(h('option', {value: ''}, label), ...values.map((v, i) => h('option', {value: v}, labels ? labels[i] : v)));
      select.value = values.includes(prev) || (prev === '' ) ? prev : '';
    };
    const uniq = list => [...new Set(list.filter(Boolean))].sort((a, b) => a.localeCompare(b));
    fill('f-material', 'All materials', uniq(spools.map(s => s.filament?.material)));
    fill('f-maker', 'All manufacturers', uniq(spools.map(s => s.filament?.manufacturer)));
    const buckets = COLOR_BUCKETS.filter(b => spools.some(s => colorBucket(s) === b));
    fill('f-color', 'All colors', buckets);
    fill('f-location', 'All locations', uniq(spools.map(s => s.location)));
    if (!$('f-status').options.length) {
      $('f-status').replaceChildren(...STATUS_OPTIONS.map(([v, l]) => h('option', {value: v}, l)));
      $('f-sort').replaceChildren(...SORTS.map(([v, l]) => h('option', {value: v}, l)));
    }
  },
  filtered() {
    const q = $('inv-search').value.trim().toLowerCase();
    const loaded = loadedSlots();
    const [mat, maker, color, status, loc] = ['f-material', 'f-maker', 'f-color', 'f-status', 'f-location'].map(id => $(id).value);
    let list = inventoryState.spools.filter(s => {
      const st = spoolStatus(s, loaded).key;
      if (status === 'active' && s.archived === true) return false;
      if (status === 'stock' && st !== 'stock') return false;
      if (status === 'low' && !(st === 'low' || st === 'empty')) return false;
      if (['loaded', 'unknown', 'archived'].includes(status) && st !== status) return false;
      if (mat && s.filament?.material !== mat) return false;
      if (maker && s.filament?.manufacturer !== maker) return false;
      if (color && colorBucket(s) !== color) return false;
      if (loc && s.location !== loc) return false;
      if (q) {
        const hay = [s.id, s.filament?.name, s.filament?.manufacturer, s.filament?.material, s.location, s.lot_nr, colorBucket(s)].join(' ').toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });
    const sort = $('f-sort').value || 'recent';
    const rem = s => isNum(s.remaining_weight) ? s.remaining_weight : Infinity;
    list.sort({
      recent: (a, b) => String(b.registered || '').localeCompare(String(a.registered || '')) || b.id - a.id,
      'remaining-asc': (a, b) => rem(a) - rem(b),
      'remaining-desc': (a, b) => (isNum(b.remaining_weight) ? b.remaining_weight : -1) - (isNum(a.remaining_weight) ? a.remaining_weight : -1),
      maker: (a, b) => String(a.filament?.manufacturer || '~').localeCompare(String(b.filament?.manufacturer || '~')),
      id: (a, b) => a.id - b.id,
    }[sort]);
    return list;
  },
  renderMetrics() {
    const active = inventoryState.spools.filter(s => s.archived !== true);
    const archived = inventoryState.spools.length - active.length;
    const known = active.filter(s => isNum(s.remaining_weight));
    const total = known.reduce((sum, s) => sum + s.remaining_weight, 0);
    const fills = active.map(fillOf).filter(v => v !== null);
    const avg = fills.length ? fills.reduce((a, b) => a + b, 0) / fills.length : null;
    const low = known.filter(s => s.remaining_weight <= lowThreshold()).length;
    const last = active.map(s => Date.parse(s.last_used)).filter(Number.isFinite).sort((a, b) => b - a)[0];
    const metric = (iconHtml, value, label, title, cls = '') => h('div', {class: 'card metric', title}, h('div', {class: 'm-ico ' + cls, html: iconHtml}), h('div', {}, h('strong', {}, value), h('small', {}, label)));
    $('metrics').replaceChildren(
      metric(icon('inventory'), String(active.length), 'Active spools', archived ? `${archived} archived spools not counted` : 'Spools that are not archived'),
      metric(icon('weight'), fmtKg(total), known.length === active.length ? 'Total remaining' : `Remaining · ${known.length}/${active.length} known`, 'Sum of net filament remaining. Spools with an unknown weight are excluded.'),
      metric(`<div class="ring" style="--p:${avg === null ? 0 : Math.round(avg * 100)}"></div>`, avg === null ? '—' : `${Math.round(avg * 100)}%`, 'Average fill', `Mean of remaining divided by initial net weight (or the product's nominal weight) over ${fills.length} spools. Spools without both values are excluded.`),
      metric(icon('alert'), String(low), `Low stock (≤ ${lowThreshold()} g)`, 'Change the threshold in Settings', low ? 'warn' : ''),
      metric(icon('clock'), last ? ago((Date.now() - last) / 1000) : '—', 'Last used', 'Most recent last-used time. Printport does not estimate grams used.'));
  },
  render() {
    if (inventoryState.status !== 'ok') return;
    this.renderMetrics();
    const list = this.filtered();
    const loaded = loadedSlots();
    $('inv-count').textContent = `${list.length} of ${inventoryState.spools.length} spools · ${spoolmanWrites ? 'editable' : 'read only'}`;
    $('view-grid').setAttribute('aria-pressed', String(this.view === 'grid'));
    $('view-table').setAttribute('aria-pressed', String(this.view === 'table'));
    const host = $('inv-results');
    if (!inventoryState.spools.length) {   // a new inventory, not a filter result
      host.replaceChildren(h('div', {class: 'card empty'}, h('strong', {}, 'No spools yet'),
        h('p', {}, 'Add your first spool by scanning its label, taking a photo or entering it by hand. Already use Spoolman? Import it in Settings → Integrations.'),
        h('div', {class: 'row-actions'}, h('button', {class: 'btn primary', type: 'button', onclick: () => window.printportWizard?.open()}, 'Add a spool'),
          h('a', {class: 'btn', href: '#/settings/integrations'}, 'Import from Spoolman'))));
      return;
    }
    if (!list.length) { host.replaceChildren(h('div', {class: 'card empty'}, 'No spools match these filters.')); return; }
    if (this.view === 'table') {
      const rows = list.map(s => {
        const st = spoolStatus(s, loaded), n = nominal(s), f = fillOf(s), colors = spoolColors(s);
        return h('tr', {tabindex: '0', onclick: () => openDrawer(s.id), onkeydown: e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); openDrawer(s.id); } }},
          h('td', {class: 'mono'}, `#${s.id}`),
          h('td', {}, h('span', {class: 'swatch' + (colors.length ? '' : ' unknown'), style: colors.length ? `background:${colors[0]}` : null}), ' ', s.filament?.name || 'Unnamed'),
          h('td', {}, s.filament?.manufacturer || '—'), h('td', {}, s.filament?.material || '—'),
          h('td', {}, isNum(s.remaining_weight) ? `${fmtG(s.remaining_weight)}${n ? ' / ' + fmtG(n) : ''}` : 'Unknown'),
          h('td', {}, f === null ? '—' : `${Math.round(f * 100)}%`), h('td', {}, s.location || '—'),
          h('td', {}, h('span', {class: 'pill ' + st.cls}, st.text)));
      });
      host.replaceChildren(h('div', {class: 'card table-wrap'}, h('table', {class: 'spool-table'},
        h('thead', {}, h('tr', {}, ['ID', 'Filament', 'Manufacturer', 'Material', 'Remaining', 'Fill', 'Location', 'Status'].map(t => h('th', {scope: 'col'}, t)))), h('tbody', {}, rows))));
      return;
    }
    host.replaceChildren(h('div', {class: 'spool-grid'}, list.map(s => {
      const st = spoolStatus(s, loaded), n = nominal(s), f = fillOf(s), colors = spoolColors(s);
      const pct = f === null ? null : Math.round(f * 100);
      return h('button', {class: 'spool-card' + (s.archived ? ' archived' : ''), type: 'button', onclick: () => openDrawer(s.id), 'aria-label': `Spool ${s.id}: ${s.filament?.manufacturer || ''} ${s.filament?.name || ''}, ${st.text}`},
        h('div', {class: 'status-row'}, h('span', {class: 'small faint mono'}, `#${s.id}`), h('span', {class: 'pill ' + st.cls}, st.text)),
        h('div', {class: 'top'}, s.photo ? h('img', {class: 'card-photo', src: s.photo, alt: '', loading: 'lazy', title: s.photo_kind === 'spool' ? 'Photo of this spool' : 'Product photo'})
          : h('span', {html: spoolSVG({colors, fill: f, empty: isNum(s.remaining_weight) && s.remaining_weight <= 0, title: 'Representative spool'})}).firstChild,
          h('div', {class: 'info'}, h('strong', {}, s.filament?.manufacturer || 'Unknown manufacturer'),
            h('span', {}, h('span', {class: 'tag'}, s.filament?.material || 'Material unknown')),
            h('div', {class: 'color-line'}, h('span', {class: 'swatch' + (colors.length ? '' : ' unknown'), style: colors.length ? (colors.length > 1 ? `background:linear-gradient(90deg,${colors.join(',')})` : `background:${colors[0]}`) : null}), h('span', {}, s.filament?.name || 'Unnamed filament')))),
        h('div', {class: 'weights'}, h('span', {}, isNum(s.remaining_weight) ? `${fmtG(s.remaining_weight)}${n ? ' / ' + fmtG(n) : ''}` : 'Remaining unknown'), h('span', {}, pct === null ? '' : `${pct}%`)),
        h('div', {class: 'bar' + (pct === null ? ' unknown' : st.key === 'low' || st.key === 'empty' ? ' low' : ''), html: `<i style="width:${pct ?? 0}%"></i>`}));
    })));
  },
};
for (const id of ['inv-search', 'f-material', 'f-maker', 'f-color', 'f-status', 'f-location', 'f-sort']) $(id).addEventListener(id === 'inv-search' ? 'input' : 'change', () => inventory.render());
$('view-grid').addEventListener('click', () => { inventory.view = 'grid'; store.set('printport-inv-view', 'grid'); inventory.render(); });
$('view-table').addEventListener('click', () => { inventory.view = 'table'; store.set('printport-inv-view', 'table'); inventory.render(); });

/* ---------- Spool details ---------- */
function openDrawer(id) { location.hash = `#/inventory/spool/${id}`; }

async function refreshInventory(focusId) {
  await loadInventory(true);
  if (inventoryState.status === 'ok') { inventory.populateFilters?.(); inventory.render(); }
  if (spoolDetail.current() && !$('spool-view').hidden) spoolDetail.rerender();
}
addEventListener('printport:inventory-changed', () => refreshInventory());
fetch('/api/inventory/status').then(r => r.ok ? r.json() : Promise.reject(r.status)).then(st => {
  spoolmanWrites = st.writes_enabled === true;
  const banner = $('fixture-banner');
  if (st.demo_fixtures && !spoolmanWrites && banner) {
    // Only an installation started with PRINTPORT_DEMO_FIXTURES=enabled ever uses the throwaway store.
    $('fixture-banner-text').replaceChildren(Object.assign(document.createElement('strong'), {textContent: 'Demonstration mode. '}),
      'Registrations go to a temporary demo store that is cleared on restart; they are not in an inventory.');
    banner.hidden = false;
  }
  $('env-note').textContent = spoolmanWrites ? 'Inventory editable · printer controls off' : st.demo_fixtures ? 'Demonstration mode · printer controls off' : 'Inventory read only · printer controls off';
  if (!spoolmanWrites) return;
  $('inv-mode').textContent = 'Editable'; $('inv-mode').title = 'Registration and edits are saved to the Printport inventory';
  if (inventoryState.status === 'ok') inventory.render();
}).catch(() => {
  spoolmanWrites = false;
  $('env-note').textContent = 'Inventory status unavailable · changes blocked';
});

/* ---------- Settings ---------- */
$('low-threshold').value = String(lowThreshold());
$('low-threshold').addEventListener('change', () => {
  const v = Math.round(Number($('low-threshold').value));
  if (Number.isFinite(v) && v >= 0 && v <= 5000) store.set('printport-low-stock', String(v));
  $('low-threshold').value = String(lowThreshold());
  if (inventoryState.status === 'ok') inventory.render();
});
$('status-refresh').addEventListener('click', () => loadStatus(true));
async function loadStatus(force = false) {
  const rows = [];
  const [ready, inv, dash, invStatus, storage] = await Promise.allSettled([getJSON('/readyz'), loadInventory(force), getJSON('/api/printer/dashboard'), getJSON('/api/inventory/status'), getJSON('/api/storage/status')]);
  const ok = r => r.status === 'fulfilled' ? r.value : null;
  rows.push(['Application', ok(ready)?.ready ? `Ready · ${ready.value.version}` : 'Not ready']);
  const is = ok(invStatus);
  rows.push(['Inventory of record', is ? (is.record === 'printport' ? 'Printport' : 'Spoolman (before cutover)') : 'Unknown']);
  rows.push(['Inventory', ok(inv)?.status === 'ok' ? `Connected · ${inv.value.spools.length} spools` : 'Unavailable']);
  rows.push(['Inventory edits', is ? (is.writes_enabled ? 'Enabled' : 'Read only') : 'Unknown']);
  const st = ok(storage);
  rows.push(['Application data', st ? `${st.backend === 'postgresql' ? 'PostgreSQL' : 'SQLite'} · schema ${st.schema}` : 'Unknown']);
  const raw = ok(dash);
  if (raw) dashboard = raw;
  if (raw?.configured === false) {   // no printer yet (or monitoring paused): say so instead of "Unavailable"
    const msg = raw.state === 'paused' ? 'Monitoring paused' : 'Not set up';
    rows.push(['Printer data', msg], ['Printer writes', 'Disabled'], ['Automatic deductions', 'Disabled']);
    $('system-status').replaceChildren(...rows.flatMap(([k, v]) => [h('dt', {}, k), h('dd', {}, v)]));
    if ($('printer-status')) $('printer-status').replaceChildren(h('dt', {}, 'Printer'), h('dd', {}, msg));
    return;
  }
  const d = raw;
  rows.push(['Printer data', d ? (d.source === 'printport' ? 'Printport adapter · read-only' : `External CFS service · ${d.synchronization_mode || 'monitoring'}`) : 'Unavailable']);
  rows.push(['Printer writes', d ? (d.printer_writes_enabled === false ? 'Disabled' : 'Unknown') : 'Unknown']);
  rows.push(['Automatic deductions', d ? (d.deductions_enabled === false ? 'Disabled' : 'Unknown') : 'Unknown']);
  $('system-status').replaceChildren(...rows.flatMap(([k, v]) => [h('dt', {}, k), h('dd', {}, v)]));
  const p = d?.printer || {};
  if ($('printer-status')) $('printer-status').replaceChildren(...[['Printer', d ? printerDisplayName(p) : 'Unknown'], ['Hostname', p.hostname || p.id || 'Unknown'], ['Connection', d ? cap(p.connection) : 'Unavailable'], ['Firmware', p.firmware || 'Unknown'], ['Filament system', d ? `Creality CFS · ${cap(p.cfs_connection)}` : 'Unknown'], ['Camera', 'Private relay, opened on demand']]
    .flatMap(([k, v]) => [h('dt', {}, k), h('dd', {}, v)]));
}

const aiProviders = initAIProviders({$, h});
const welcome = initWelcome({$, h});
const printersPage = initPrintersPage({$, h, icon, isNum, dateText, ago, inventory: {load: () => loadInventory(), byId: () => spoolsById}});
const settingsUI = initSettings({$, h, icon, dateText});
const aiImport = initAIImport({$, h, icon, isNum, spoolSVG});
const systemUI = initSystem({$, h});
const spoolDetail = initSpoolDetail({$, h, icon, spoolSVG, isNum, fmtG, dateText, getSpool: id => spoolsById.get(id), refresh: refreshInventory,
  spoolColors, nominal, fillOf, spoolStatus, loadedSlots, qrPrefix: SPOOL_QR_PREFIX, writesEnabled: () => spoolmanWrites, getDashboard: () => dashboard});
const profilesUI = initProfiles({$, h, icon, spoolSVG, isNum, dateText});
const labels = initLabels({$, h, icon, store, isNum, fmtG, spoolColors, nominal, loadInventory, getInventory: () => inventoryState});

route();
