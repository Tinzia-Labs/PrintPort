// Profiles & calibration (reference 12). Product library on the left, the selected product's
// specifications and printer profiles in the middle, calibration workflow on the right.
// Profiles are printer-specific settings kept apart from manufacturer specifications.
// Printport never applies a profile to a printer, runs calibration prints or sends G-code.
import {SPEC_ROWS, specText, flatSpec, SOURCE_LABEL} from '/static/spooldetail.js';
import {initBuilder, SRC as AI_SRC} from '/static/profilebuilder.js';
import {initExport} from '/static/profileexport.js';
import {guidePage} from '/static/profileguide.js';

const PRESET_ACCEPT = '.json,.zip,.orca_printer,.orca_filament,.orca_bundle,.creality_printer,.creality_filament,application/json,application/zip';
const ARCHIVE_RE = /\.(zip|orca_printer|orca_filament|orca_bundle|creality_printer|creality_filament)$/i;

const SETTING_ORDER = ['nozzle_temp', 'nozzle_temp_initial', 'bed_temp', 'bed_temp_initial', 'chamber_temp', 'flow_ratio', 'pressure_advance',
  'max_volumetric_speed', 'fan_min', 'fan_max', 'retraction_length', 'retraction_speed', 'nozzle_temp_low', 'nozzle_temp_high', 'density', 'diameter', 'cost'];
const STATE = {draft: ['', 'Draft'], suggested: ['info', 'Suggested'], calibrated: ['ok', 'Calibrated']};
const PSRC = {...SOURCE_LABEL, ...AI_SRC, 'product-spec': 'Product specs', import: 'Imported', duplicate: 'Copied', calibration: 'Calibration', revert: 'Reverted'};
const KIND_TEXT = {filament: 'Filament', machine: 'Machine', process: 'Process'};
export const CAL_STEPS = [
  {kind: 'temperature', title: 'Temperature tower', short: 'Temp', result: [['nozzle_temp', 'Best nozzle temperature °C', 120, 500, 1]],
    guide: 'Print a temperature tower from your slicer (OrcaSlicer: Calibration → Temperature) across the product\'s range. Pick the section with the best layer bonding, bridges and surface, then enter that temperature.'},
  {kind: 'flow', title: 'Flow rate', short: 'Flow', result: [['flow_ratio', 'New flow ratio', 0.5, 1.5, 0.001]],
    inputs: [['previous', 'Flow ratio used for the test', 0.5, 1.5, 0.001], ['modifier', 'Best block modifier (e.g. -2, +5)', -30, 30, 0.5]],
    calc: v => Number.isFinite(v.previous) && Number.isFinite(v.modifier) ? {flow_ratio: Math.round(v.previous * (100 + v.modifier) / 100 * 1000) / 1000} : null,
    guide: 'Print the flow-rate test (OrcaSlicer: Calibration → Flow rate). Find the smoothest top surface and enter its modifier; Printport computes previous × (100 + modifier) / 100.'},
  {kind: 'pressure_advance', title: 'Pressure advance', short: 'PA', result: [['pressure_advance', 'Pressure advance', 0, 2, 0.001]],
    inputs: [['start', 'Start value', 0, 2, 0.001], ['step', 'Step', 0, 1, 0.001], ['line', 'Best line / layer number', 0, 200, 1]],
    calc: v => Number.isFinite(v.start) && Number.isFinite(v.step) && Number.isFinite(v.line) ? {pressure_advance: Math.round((v.start + v.step * v.line) * 10000) / 10000} : null,
    guide: 'Print the pressure-advance pattern or tower. Count which line (or layer) has the sharpest corners; Printport computes start + step × line.'},
  {kind: 'max_volumetric', title: 'Max volumetric speed', short: 'Max flow', result: [['max_volumetric_speed', 'Max volumetric speed mm³/s', 0.5, 200, 0.1]],
    inputs: [['measured', 'Speed where defects started (mm³/s)', 0.5, 200, 0.1]],
    calc: v => Number.isFinite(v.measured) ? {max_volumetric_speed: Math.round(v.measured * 0.9 * 10) / 10} : null,
    guide: 'Print the max flow test. Note the volumetric speed where under-extrusion starts; Printport suggests 90 % of it as a safe limit (you can change it).'},
  {kind: 'retraction', title: 'Retraction', short: 'Retract', result: [['retraction_length', 'Retraction length mm', 0, 20, 0.05]],
    guide: 'Print a retraction tower. Enter the shortest length with no stringing.'},
  {kind: 'validation', title: 'Validation print', short: 'Validate', result: [],
    guide: 'Print a real part with the finished profile. Record whether it passed; this does not change settings.'},
];

export function initProfiles(ctx) {
  const {$, h, icon, spoolSVG, isNum, dateText} = ctx;
  const st = {products: [], q: '', mat: '', product: null, detail: null, profiles: [], profile: null, profileDetail: null, settingsMeta: [], schemas: null, printers: null, error: null, kind: 'filament', kindProfiles: []};
  const builder = initBuilder({$, h, icon});
  let exporter = null;
  const exp = () => exporter || (exporter = initExport({$, h, icon, json}));
  const root = () => $('profiles-app');
  const json = async (method, url, body) => {
    const r = await fetch(url, {method, credentials: 'same-origin', headers: {'Content-Type': 'application/json', 'X-Printport-Request': '1'}, body: body === undefined ? undefined : JSON.stringify(body)});
    const data = r.status === 204 ? {} : await r.json().catch(() => ({}));
    if (!r.ok) { const d = data.detail; throw Object.assign(new Error(typeof d === 'string' ? d : d?.message || `Request failed (${r.status})`), {status: r.status}); }
    return data;
  };
  const label = k => st.settingsMeta.find(m => m.key === k)?.label || k;
  const chip = src => src ? h('span', {class: 'src-chip', title: [PSRC[src.source] || src.source, src.ref, src.kind, src.at ? new Date(src.at * 1000).toLocaleString() : null].filter(Boolean).join(' · ')}, PSRC[src.source] || src.source) : null;
  const pill = state => { const [cls, text] = STATE[state] || STATE.draft; return h('span', {class: 'pill ' + cls}, text); };

  async function show(rest) {
    if (rest[0] === 'guide') { root().replaceChildren(tabs('guide'), guidePage({h, icon, openSet: () => exp().bundleDialog()})); return; }
    if (rest[0] === 'ai') { root().replaceChildren(tabs('ai'), h('div', {id: 'pb-host'})); await builder.show($('pb-host'), rest.slice(1)); return; }
    if (rest[0] === 'machine' || rest[0] === 'process') { st.kind = rest[0]; await showKind(rest[1] === 'p' ? rest[2] : null); return; }
    if (rest[0] === 'p' && rest[1]) {
      try { const d = await json('GET', `/api/profiles/${encodeURIComponent(rest[1])}`); if ((d.profile.kind || 'filament') !== 'filament') { st.kind = d.profile.kind; await showKind(rest[1], d); return; } }
      catch { /* falls through to the filament view, which reports it */ }
    }
    st.kind = 'filament';
    if (!st.products.length || rest[0] === undefined) await loadLibrary();
    if (!st.printers) json('GET', '/api/printport/v1/printers').then(p => { st.printers = p; }).catch(() => { st.printers = []; });
    let fid = null, pid = null, create = false;
    if (rest[0] === 'p' && rest[1]) pid = rest[1];
    else if (rest[0] === 'new') { create = true; fid = Number(rest[1]) || null; }
    else if (Number(rest[0])) fid = Number(rest[0]);
    let requested = null;
    if (pid) {
      try { requested = await json('GET', `/api/profiles/${encodeURIComponent(pid)}`); fid = requested.profile.filament_id; }
      catch { st.profile = null; }
    }
    if (!fid && !create) fid = st.product?.id || st.products.find(p => p.favorite)?.id || st.products[0]?.id || null;
    if (fid && fid !== st.product?.id) await selectProduct(fid, false);
    // the product is loaded first; the profile named in the link is set afterwards so selecting the product
    // (and its single-profile auto-selection) cannot replace it
    if (requested) { st.profileDetail = requested; st.profile = requested.profile; }
    if (!pid && st.profile && st.profile.filament_id !== fid) { st.profile = null; st.profileDetail = null; }
    st.creating = create;
    render();
    if (st.pendingFilamentImport) { const pending = st.pendingFilamentImport; st.pendingFilamentImport = null; await showFilamentImport(pending).catch(e => alert(`Not imported: ${e.message}`)); }
  }
  async function loadLibrary() {
    try { st.products = (await json('GET', '/api/profiles/library')).products; st.error = null; }
    catch (e) { st.error = e.message; }
  }
  async function selectProduct(fid, rerender = true) {
    st.product = st.products.find(p => p.id === fid) || {id: fid};
    st.profile = null; st.profileDetail = null; st.creating = false;
    const [detail, profs] = await Promise.allSettled([json('GET', `/api/inventory/product/${fid}`), json('GET', `/api/profiles?filament_id=${fid}`)]);
    st.detail = detail.status === 'fulfilled' ? detail.value : null;
    st.profiles = profs.status === 'fulfilled' ? profs.value.profiles : [];
    if (profs.status === 'fulfilled') st.settingsMeta = profs.value.settings;
    if (st.profiles.length === 1) await selectProfile(st.profiles[0].id, false);
    if (rerender) render();
  }
  async function selectProfile(id, rerender = true) {
    try { st.profileDetail = await json('GET', `/api/profiles/${encodeURIComponent(id)}`); st.profile = st.profileDetail.profile; }
    catch (e) { st.profile = null; alert(e.message); }
    if (rerender) render();
  }

  function tabs(active) {
    return h('div', {class: 'prof-tabs'},
      h('nav', {class: 'seg', 'aria-label': 'Profile type'}, [['filament', 'Filament', '#/profiles'], ['machine', 'Machine', '#/profiles/machine'], ['process', 'Process', '#/profiles/process']]
        .map(([k, t, href]) => h('a', {href, class: 'seg-link', 'aria-current': active === k ? 'page' : null}, t))),
      h('span', {class: 'grow'}),
      h('a', {class: 'btn sm ghost', href: '#/profiles/guide', 'aria-current': active === 'guide' ? 'page' : null, html: icon('info') + 'Getting started'}),
      h('button', {class: 'btn sm', type: 'button', onclick: () => exp().bundleDialog(st.profile ? {[st.profile.kind || 'filament']: st.profile.id} : {}), html: icon('layers') + 'Export set'}),
      h('a', {class: 'btn sm' + (active === 'ai' ? '' : ' primary'), href: `#/profiles/ai/${active === 'ai' ? 'filament' : active}${active === 'filament' && st.product?.id ? '/f' + st.product.id : ''}`, html: icon('spark') + 'Create with AI'}));
  }
  async function schemas() {
    if (!st.schemas) { const r = await json('GET', '/api/profiles?kind=machine'); st.schemas = r.schemas; }
    return st.schemas;
  }
  async function showKind(pid, detail = null) {
    const host = root();
    host.replaceChildren(tabs(st.kind), h('p', {class: 'skeleton', role: 'status'}, 'Loading profiles…'));
    try {
      await schemas();
      st.kindProfiles = (await json('GET', `/api/profiles?kind=${st.kind}`)).profiles;
      st.profileDetail = pid ? (detail || await json('GET', `/api/profiles/${encodeURIComponent(pid)}`)) : null;
      st.profile = st.profileDetail?.profile || null;
    } catch (e) { host.replaceChildren(tabs(st.kind), h('div', {class: 'card empty'}, h('strong', {}, 'Profiles unavailable'), h('p', {}, e.message))); return; }
    renderKind();
  }
  function renderKind() {
    const list = h('aside', {class: 'card prof-pane'}, h('div', {class: 'card-head'}, h('h2', {}, `${KIND_TEXT[st.kind]} profiles (${st.kindProfiles.length})`)),
      st.kindProfiles.length ? h('ul', {class: 'pp-list'}, st.kindProfiles.map(pr => h('li', {}, h('button', {type: 'button', class: 'choice' + (st.profile?.id === pr.id ? ' selected' : ''), onclick: () => { location.hash = `#/profiles/${st.kind}/p/${pr.id}`; }},
        h('span', {class: 'grow'}, h('strong', {}, pr.name), h('span', {class: 'small muted', style: 'display:block'}, [pr.printer_model, pr.nozzle ? `${pr.nozzle} mm` : null].filter(Boolean).join(' · '))), pill(pr.state)))))
        : h('p', {class: 'small muted'}, `No ${st.kind} profiles yet. Create one with AI from the official ${st.kind === 'machine' ? 'machine' : 'print'} presets for your printer.`),
      h('div', {class: 'sd-actions'}, h('a', {class: 'btn sm primary', href: `#/profiles/ai/${st.kind}`, html: icon('spark') + 'Create with AI'}),
        h('label', {class: 'btn sm'}, h('span', {html: icon('upload')}).firstChild, 'Import preset', h('input', {type: 'file', accept: PRESET_ACCEPT, hidden: true, onchange: e => importFile(e.target)}))),
      h('p', {class: 'small faint', style: 'margin-top:8px'}, `Import an OrcaSlicer or Creality Print ${st.kind} preset (.json, or the .zip / bundle the slicer exports) to keep, compare and optimize it. Presets for any printer work; ${st.kind === 'machine' ? 'its limits become the checks for that printer' : 'pick its machine profile when optimizing'}.`));
    const center = h('section', {class: 'prof-center'}, st.pendingImport?.preview.kind === st.kind ? importCard(st.pendingImport) : st.profile ? profileEditor() : h('div', {class: 'card empty'}, `Choose a ${st.kind} profile, create one with AI, or import a preset from your slicer.`));
    root().replaceChildren(tabs(st.kind), h('div', {class: 'prof-layout'}, list, center, sidePane()));
  }
  function render() {
    if (st.kind !== 'filament') { renderKind(); return; }
    const host = root();
    if (st.error) { host.replaceChildren(tabs('filament'), h('div', {class: 'card empty'}, h('strong', {}, 'Profiles unavailable'), h('p', {}, st.error))); return; }
    if (!st.products.length) { host.replaceChildren(tabs('filament'), h('div', {class: 'card empty'}, h('strong', {}, 'No products yet'), h('p', {}, 'Add a spool first; every product in your inventory gets its own profiles and calibration records.'))); return; }
    host.replaceChildren(tabs('filament'), h('div', {class: 'prof-layout'}, listPane(), centerPane(), sidePane()));
  }

  /* ---- left: product library ---- */
  function listPane() {
    const mats = [...new Set(st.products.map(p => p.material).filter(Boolean))].sort();
    const q = st.q.toLowerCase();
    const items = st.products.filter(p => (!st.mat || (st.mat === '★' ? p.favorite : p.material === st.mat))
      && (!q || [p.vendor, p.name, p.material].join(' ').toLowerCase().includes(q)))
      .sort((a, b) => (b.favorite - a.favorite) || String(a.vendor).localeCompare(String(b.vendor)) || String(a.name).localeCompare(String(b.name)));
    const search = h('input', {class: 'input', type: 'search', placeholder: 'Search products…', 'aria-label': 'Search products', value: st.q,
      oninput: e => { st.q = e.target.value; const list = root().querySelector('.prof-list'); list.replaceWith(listPane().querySelector('.prof-list')); }});
    const filter = (value, text) => h('button', {type: 'button', class: 'filter-chip', 'aria-pressed': String(st.mat === value), onclick: () => { st.mat = st.mat === value ? '' : value; render(); }}, text);
    return h('aside', {class: 'card prof-pane'},
      h('div', {class: 'search'}, h('span', {html: icon('search')}).firstChild, search),
      h('div', {class: 'filter-row'}, filter('', `All (${st.products.length})`), filter('★', '★ Favorites'), mats.map(m => filter(m, `${m} (${st.products.filter(p => p.material === m).length})`))),
      h('ul', {class: 'prof-list', role: 'list'}, items.map(p => {
        const hex = p.color_hex && /^[0-9a-f]{6}$/i.test(p.color_hex) ? '#' + p.color_hex : null;
        return h('li', {}, h('button', {type: 'button', class: 'prof-item', 'aria-current': st.product?.id === p.id ? 'true' : null, onclick: () => { location.hash = `#/profiles/${p.id}`; }},
          p.photo ? h('img', {src: p.photo, alt: '', loading: 'lazy'}) : h('span', {class: 'mini-spool', html: spoolSVG({colors: hex ? [hex] : [], fill: 1, title: ''})}),
          h('span', {class: 'pi-text'}, h('strong', {}, [p.vendor, p.name].filter(Boolean).join(' ')), h('small', {}, [p.material, p.diameter ? `${p.diameter} mm` : null, `${p.active_spools} spool${p.active_spools === 1 ? '' : 's'}`].filter(Boolean).join(' · '))),
          h('span', {class: 'pi-meta'}, p.favorite ? h('span', {class: 'star', 'aria-label': 'Favorite'}, '★') : null, p.profiles ? h('span', {class: 'count', title: `${p.profiles} profile(s), ${p.calibrated_profiles} calibrated`}, String(p.profiles)) : null)));
      })));
  }

  /* ---- middle: product + profiles ---- */
  function centerPane() {
    const p = st.product, d = st.detail;
    if (!p) return h('section', {class: 'prof-center'}, h('div', {class: 'card empty'}, 'Choose a product.'));
    const f = d?.filament || {};
    const flat = flatSpec(d?.spec);
    const hex = f.color_hex && /^[0-9a-f]{6}$/i.test(f.color_hex) ? '#' + f.color_hex : null;
    const photo = d?.images?.find(i => i.kind !== 'spool_photo');
    const head = h('article', {class: 'card prof-head'},
      photo ? h('img', {class: 'prof-photo', src: photo.url, alt: 'Product photo'}) : h('div', {class: 'prof-photo', html: spoolSVG({colors: hex ? [hex] : [], fill: 1, title: 'Representative spool'})}),
      h('div', {class: 'prof-title'}, h('h2', {}, [p.vendor, p.name].filter(Boolean).join(' ') || 'Product'),
        h('div', {class: 'chips'}, [p.material, p.diameter ? `${p.diameter} mm` : null, p.weight ? `${Math.round(p.weight)} g` : null, p.vendor].filter(Boolean).map((c, i) => h('span', {class: 'tag' + (i === 0 ? ' accent' : '')}, c))),
        flat.color_name ? h('p', {class: 'muted small', style: 'margin-top:8px'}, flat.color_name) : null,
        h('p', {class: 'small faint', style: 'margin-top:8px'}, `${p.active_spools ?? 0} active spool${p.active_spools === 1 ? '' : 's'} · ${p.profiles ?? 0} printer profile${p.profiles === 1 ? '' : 's'}`)),
      h('div', {class: 'prof-actions'},
        h('button', {class: 'btn sm', type: 'button', 'aria-pressed': String(!!p.favorite), onclick: toggleFavorite}, p.favorite ? '★ Favorite' : '☆ Favorite'),
        h('a', {class: 'btn sm', href: `#/inventory`, onclick: () => { setTimeout(() => { const s = $('inv-search'); if (s) { s.value = [p.vendor, p.name].filter(Boolean).join(' '); s.dispatchEvent(new Event('input')); } }, 300); }}, 'Spools'),
        h('a', {class: 'btn primary sm', href: `#/profiles/new/${p.id}`, html: icon('plus') + 'New profile'})));
    const specRows = SPEC_ROWS.map(r => [r, specText(r, flat)]).filter(([, t]) => t);
    const specs = h('article', {class: 'card'}, h('div', {class: 'card-head'}, h('span', {html: icon('thermo', 'class="ico"')}).firstChild, h('h2', {}, 'Manufacturer specifications')),
      specRows.length ? h('dl', {class: 'kv spec-kv'}, specRows.flatMap(([r, t]) => [h('dt', {html: icon(r[3], 'width="16" height="16"')}, r[0]), h('dd', {}, t)]))
        : h('p', {class: 'small muted'}, 'No specifications recorded. Look them up on any spool of this product.'),
      h('p', {class: 'small faint', style: 'margin-top:8px'}, 'Ranges published for the product. Profiles below hold the values you actually print with.'));
    const center = h('section', {class: 'prof-center'}, head, h('div', {class: 'prof-two'}, specs, profileListCard()));
    if (st.creating) center.append(newProfileCard());
    else if (st.profile) center.append(profileEditor());
    return center;
  }
  function profileListCard() {
    return h('article', {class: 'card'}, h('div', {class: 'card-head'}, h('span', {html: icon('printer', 'class="ico"')}).firstChild, h('h2', {}, `Printer profiles (${st.profiles.length})`)),
      st.profiles.length ? h('ul', {class: 'pp-list'}, st.profiles.map(pr => h('li', {}, h('button', {type: 'button', class: 'choice' + (st.profile?.id === pr.id ? ' selected' : ''), onclick: () => { location.hash = `#/profiles/p/${pr.id}`; }},
        h('span', {class: 'grow'}, h('strong', {}, pr.name), h('span', {class: 'small muted', style: 'display:block'}, [pr.printer_model, pr.nozzle ? `${pr.nozzle} mm` : null, pr.plate].filter(Boolean).join(' · ') || 'Any printer')), pill(pr.state)))))
        : h('p', {class: 'small muted'}, 'No profiles yet. A profile holds the settings for one printer, nozzle and plate.'),
      h('a', {class: 'btn sm', href: `#/profiles/new/${st.product.id}`, style: 'margin-top:10px', html: icon('plus') + 'Add printer profile'}));
  }
  async function toggleFavorite() {
    const p = st.product; const next = !p.favorite;
    try { await json('PUT', `/api/profiles/library/${p.id}/favorite`, {favorite: next}); p.favorite = next; const lib = st.products.find(x => x.id === p.id); if (lib) lib.favorite = next; render(); }
    catch (e) { alert(e.message); }
  }

  /* ---- new profile ---- */
  function suggested() {
    const flat = flatSpec(st.detail?.spec), f = st.detail?.filament || {}, mid = (a, b) => isNum(a) && isNum(b) ? Math.round((a + b) / 2 / 5) * 5 : (isNum(a) ? a : isNum(b) ? b : null);
    const s = {nozzle_temp: mid(flat.nozzle_temp_min, flat.nozzle_temp_max) ?? f.settings_extruder_temp ?? null, bed_temp: mid(flat.bed_temp_min, flat.bed_temp_max) ?? f.settings_bed_temp ?? null,
      max_volumetric_speed: flat.max_volumetric_speed ?? null, fan_min: flat.fan_min ?? null, fan_max: flat.fan_max ?? null, chamber_temp: flat.chamber_temp ?? null,
      nozzle_temp_low: flat.nozzle_temp_min ?? null, nozzle_temp_high: flat.nozzle_temp_max ?? null, density: f.density ?? null, diameter: f.diameter ?? null};
    return Object.fromEntries(Object.entries(s).filter(([, v]) => isNum(v)));
  }
  function newProfileCard(prefill = null) {
    const printers = (st.printers || []).filter(p => p.enabled !== false);
    const pr = printers[0];
    const model = pr ? [pr.manufacturer, pr.model].filter(Boolean).join(' ') || pr.name : '';
    const base = prefill?.settings || suggested();
    const nameIn = h('input', {class: 'input', id: 'np-name', maxlength: 120, value: prefill?.name || `${st.product?.name || 'Filament'}${model ? ' @ ' + model : ''} 0.4`});
    const modelIn = h('input', {class: 'input', id: 'np-model', maxlength: 80, value: prefill?.printer_model || model, list: 'np-models'});
    // the printer is linked only while the model field still names it; another model means no linked printer
    const linked = () => (pr && modelIn.value.trim() === model ? pr.id : null);
    const nozzle = h('select', {class: 'input', id: 'np-nozzle'}, ['0.2', '0.4', '0.6', '0.8'].map(n => h('option', {value: n, selected: n === (prefill?.nozzle || '0.4')}, `${n} mm`)));
    const plate = h('input', {class: 'input', id: 'np-plate', maxlength: 40, placeholder: 'e.g. Textured PEI', value: prefill?.plate || ''});
    const grid = settingsGrid(base, {}, 'np');
    const status = h('p', {class: 'status-line', role: 'status'});
    const create = h('button', {class: 'btn primary', type: 'button', onclick: async () => {
      let settings; try { settings = readSettings('np'); } catch (e) { status.textContent = e.message; return; }
      create.disabled = true;
      try {
        const res = prefill?.content
          ? await json('POST', '/api/profiles/import', {content: prefill.content, file_name: prefill.import_name, format: prefill.format, kind: 'filament', name: nameIn.value.trim(),
              filament_id: st.product.id, printer_model: modelIn.value.trim() || null, printer_id: linked(), nozzle: nozzle.value, settings})
          : await json('POST', '/api/profiles', {name: nameIn.value.trim(), filament_id: st.product.id, printer_model: modelIn.value.trim() || null, printer_id: linked(),
          nozzle: nozzle.value, plate: plate.value.trim() || null, settings: Object.fromEntries(Object.entries(settings).filter(([, v]) => v !== null)),
          source: prefill?.source || (Object.keys(base).length ? 'product-spec' : 'manual'), import_name: prefill?.import_name});
        await loadLibrary(); location.hash = `#/profiles/p/${res.id}`;
      } catch (e) { status.textContent = `Not created: ${e.message}`; create.disabled = false; }
    }}, 'Create profile');
    return h('article', {class: 'card prof-editor'}, h('div', {class: 'card-head'}, h('h2', {}, prefill ? 'Import profile' : 'New printer profile'), h('span', {class: 'grow'}), pill('draft')),
      h('div', {class: 'grid-2'}, field('np-name', 'Profile name', nameIn), field('np-model', 'Printer model', modelIn,
        h('datalist', {id: 'np-models'}, ['Creality K2 Combo', 'Creality K2 Plus', 'Creality K1C', 'Bambu Lab X1C', 'Bambu Lab P1S', 'Prusa MK4', 'Voron 2.4'].map(m => h('option', {value: m})))),
        field('np-nozzle', 'Nozzle', nozzle), field('np-plate', 'Build plate', plate)),
      h('p', {class: 'small faint', style: 'margin:10px 0'}, prefill ? `Values read from ${prefill.import_name}. Every other setting in the file, custom G-code included, is kept unchanged for export back to the same slicer.`
        : Object.keys(base).length ? 'Starting values come from the product specifications (middle of each range). Adjust them, then calibrate.' : 'No product specifications to start from; enter what you print with.'),
      grid, h('div', {class: 'edit-actions'}, create, h('a', {class: 'btn ghost', href: `#/profiles/${st.product.id}`}, 'Cancel')), status);
  }
  const field = (id, text, input, ...extra) => h('div', {class: 'field'}, h('label', {for: id}, text), input, ...extra);
  function lockBtn(key, text, locks, onLock) {
    if (!onLock) return null;
    const on = locks.includes(key);
    return h('button', {type: 'button', class: 'icon-btn lock-btn' + (on ? ' on' : ''), 'aria-pressed': String(on), title: on ? 'Locked: the AI never changes this value. Click to unlock.' : 'Lock: keep this value when optimizing with AI',
      'aria-label': `${on ? 'Unlock' : 'Lock'} ${text}`, onclick: () => onLock(key), html: icon(on ? 'lock' : 'unlock')});
  }
  function settingsGrid(values, prov, prefix, kind = 'filament', locks = [], onLock = null) {
    if (kind !== 'filament' && st.schemas?.[kind]) {
      return h('div', {class: 'grid-3 settings-grid-3'}, st.schemas[kind].map(m => {
        const id = `${prefix}-${m.key}`, v = values[m.key];
        const input = m.kind === 'enum' ? h('select', {class: 'input', id, disabled: m.fixed}, h('option', {value: ''}, 'Inherit'), m.choices.map(c => h('option', {value: c, selected: v === c}, c)))
          : m.kind === 'bool' ? h('select', {class: 'input', id}, h('option', {value: ''}, 'Inherit'), h('option', {value: '1', selected: v === true}, 'On'), h('option', {value: '0', selected: v === false}, 'Off'))
            : h('input', {class: 'input', id, type: 'number', min: m.min ?? null, max: m.max ?? null, step: m.kind === 'int' ? 1 : 'any', value: isNum(v) ? String(v) : '', placeholder: 'Inherit', disabled: m.fixed});
        return h('div', {class: 'field'}, h('div', {class: 'lbl-row'}, h('label', {for: id}, m.label, m.unit ? ` (${m.unit})` : '', ' ', chip(prov[m.key])), m.fixed ? null : lockBtn(m.key, m.label, locks, onLock)), input);
      }));
    }
    const meta = st.settingsMeta.length ? st.settingsMeta : SETTING_ORDER.map(k => ({key: k, label: k}));
    const order = SETTING_ORDER.filter(k => meta.some(m => m.key === k));
    return h('div', {class: 'grid-3 settings-grid-3'}, order.map(k => {
      const m = meta.find(x => x.key === k);
      const id = `${prefix}-${k}`;
      return h('div', {class: 'field'}, h('div', {class: 'lbl-row'}, h('label', {for: id}, m.label, ' ', chip(prov[k])), lockBtn(k, m.label, locks, onLock)),
        h('input', {class: 'input', id, type: 'number', min: m.min ?? null, max: m.max ?? null, step: 'any', value: isNum(values[k]) ? String(values[k]) : '', placeholder: 'Inherit'}));
    }));
  }
  function readSettings(prefix, kind = 'filament') {
    const out = {};
    if (kind !== 'filament' && st.schemas?.[kind]) {
      for (const m of st.schemas[kind]) {
        const node = $(`${prefix}-${m.key}`); if (!node || node.disabled) continue;
        const raw = node.value.trim();
        if (raw === '') { out[m.key] = null; continue; }
        if (m.kind === 'enum') out[m.key] = raw;
        else if (m.kind === 'bool') out[m.key] = raw === '1';
        else { const v = Number(raw); if (!Number.isFinite(v)) throw new Error(`Check ${m.label}`); out[m.key] = v; }
      }
      return out;
    }
    for (const k of SETTING_ORDER) {
      const node = $(`${prefix}-${k}`); if (!node) continue;
      const raw = node.value.trim();
      if (raw === '') { out[k] = null; continue; }
      const v = Number(raw); if (!Number.isFinite(v)) throw new Error(`Check ${label(k)}`);
      out[k] = v;
    }
    return out;
  }

  /* ---- profile editor ---- */
  function profileEditor() {
    const pr = st.profile, d = st.profileDetail || {};
    const kind = pr.kind || 'filament';
    const gen = pr.provenance?._generation;
    const nameIn = h('input', {class: 'input', id: 'pe-name', maxlength: 120, value: pr.name});
    const modelIn = h('input', {class: 'input', id: 'pe-model', maxlength: 80, value: pr.printer_model || ''});
    const nozzleIn = h('input', {class: 'input', id: 'pe-nozzle', maxlength: 20, value: pr.nozzle || ''});
    const plateIn = h('input', {class: 'input', id: 'pe-plate', maxlength: 40, value: pr.plate || ''});
    const stateSel = h('select', {class: 'input', id: 'pe-state'}, Object.entries(STATE).map(([k, [, t]]) => h('option', {value: k, selected: pr.state === k}, t)));
    const status = h('p', {class: 'status-line', role: 'status'});
    const save = h('button', {class: 'btn primary sm', type: 'button', onclick: async () => {
      let settings; try { settings = readSettings('pe', kind); } catch (e) { status.textContent = e.message; return; }
      const changed = Object.fromEntries(Object.entries(settings).filter(([k, v]) => String(v ?? '') !== String(pr.settings[k] ?? '')));
      const meta = {};
      for (const [k, input] of [['name', nameIn], ['printer_model', modelIn], ['nozzle', nozzleIn], ['plate', plateIn]]) if (input.value.trim() !== (pr[k] || '')) meta[k] = input.value.trim() || null;
      if (stateSel.value !== pr.state) meta.state = stateSel.value;
      if (!Object.keys(changed).length && !Object.keys(meta).length) { status.textContent = 'No changes to save.'; return; }
      save.disabled = true; status.textContent = 'Saving…';
      try { await json('PATCH', `/api/profiles/${pr.id}`, {...meta, settings: changed, expected_version: pr.version}); await refreshProfile(); }
      catch (e) { status.textContent = `Not saved: ${e.message}`; save.disabled = false; }
    }}, 'Save');
    const exportLink = fmt => h('button', {class: 'btn sm', type: 'button', onclick: () => exp().exportDialog(pr, fmt), html: icon('upload', 'style="transform:rotate(180deg)"') + (fmt === 'orcaslicer' ? 'OrcaSlicer' : 'Creality Print')});
    const versions = (d.versions || []);
    const imp = pr.provenance?._import;
    const fmtName = f => f === 'orcaslicer' ? 'OrcaSlicer' : 'Creality Print';
    const toggleLock = async key => {
      const locks = new Set(pr.locks || []); locks.has(key) ? locks.delete(key) : locks.add(key);
      try { await json('PATCH', `/api/profiles/${pr.id}`, {locks: [...locks], expected_version: pr.version}); await refreshProfile(); } catch (e) { status.textContent = e.message; }
    };
    const importBox = imp ? h('div', {class: 'notice small imp-box'}, h('span', {html: icon('upload')}).firstChild, h('div', {},
      h('p', {}, `Imported from the ${fmtName(imp.format)} preset “${imp.name}”${imp.inherits ? `, based on “${imp.inherits}”` : ''}. ${Object.keys(imp.passthrough || {}).length} other settings`,
        imp.gcode?.length ? `, including custom G-code (${imp.gcode.join(', ')}),` : '', ` are kept exactly as imported and written back unchanged when you export to ${fmtName(imp.format)}. Printport and the AI never edit them.`),
      imp.scripts?.length ? h('p', {class: 'warn-text'}, `This preset runs post-processing programs on the computer that slices (${imp.scripts.join(', ')}). Printport keeps them unchanged and never runs them; check them in your slicer.`) : null,
      imp.gcode?.length || imp.scripts?.length ? h('details', {}, h('summary', {}, 'Show the preserved G-code (read-only)'),
        [...(imp.gcode || []), ...(imp.scripts || [])].map(k => { const v = imp.passthrough?.[k]; return h('div', {class: 'gcode-view'}, h('strong', {}, k), h('pre', {}, Array.isArray(v) ? v.join('\n') : String(v ?? ''))); })) : null)) : null;
    return h('article', {class: 'card prof-editor'},
      h('div', {class: 'card-head'}, h('h2', {}, pr.name), pill(pr.state), h('span', {class: 'small faint'}, `v${pr.version}`), h('span', {class: 'grow'}),
        h('button', {class: 'btn sm ghost', type: 'button', onclick: duplicateProfile}, 'Duplicate'),
        h('button', {class: 'btn sm ghost', type: 'button', onclick: deleteProfile}, 'Delete')),
      h('div', {class: 'grid-2'}, field('pe-name', 'Profile name', nameIn), field('pe-model', 'Printer model', modelIn), field('pe-nozzle', 'Nozzle (mm)', nozzleIn), field('pe-plate', 'Build plate', plateIn)),
      h('div', {class: 'grid-2', style: 'margin-top:12px'}, field('pe-state', 'State', stateSel), h('div', {class: 'field'}, h('span', {class: 'label'}, 'Export for your slicer'), h('div', {class: 'sd-actions', style: 'margin-top:0'}, exportLink('orcaslicer'), exportLink('crealityprint')))),
      gen ? h('p', {class: 'notice small'}, h('span', {html: icon('spark')}).firstChild, h('span', {}, `Created with the AI builder: ${gen.objective || ''}${gen.base_official ? ` from “${gen.base_official}”` : ''}${gen.model ? ` · ${gen.provider || ''} ${gen.model}` : ''}. Values keep their source below; the profile stays "Suggested" until a validation print passes.`)) : null,
      importBox,
      h('h3', {class: 'edit-h'}, 'Settings', (pr.locks || []).length ? h('span', {class: 'small faint'}, ` · ${(pr.locks || []).length} locked`) : null), settingsGrid(pr.settings, pr.provenance, 'pe', kind, pr.locks || [], toggleLock),
      h('div', {class: 'edit-actions'}, save,
        h('button', {class: 'btn sm', type: 'button', onclick: () => openCalibration(kind === 'filament' ? 'temperature' : 'validation')}, kind === 'filament' ? 'Record calibration' : 'Record validation print'),
        h('button', {class: 'btn sm', type: 'button', onclick: () => builder.diagnose(pr, () => refreshProfile()), html: icon('spark') + 'Diagnose a print problem'}),
        h('a', {class: 'btn sm', href: `#/profiles/ai/${kind}/p${pr.id}`, html: icon('spark') + 'Optimize with AI'})), status,
      versions.length ? h('details', {class: 'versions'}, h('summary', {}, `Version history (${versions.length} earlier)`),
        h('ul', {}, versions.map(v => h('li', {}, h('span', {}, `v${v.version} · ${dateText(v.created_at)} · ${v.actor || 'unknown'}`), ' ', diffText(v.snapshot?.settings || {}, pr.settings),
          h('button', {class: 'btn sm ghost', type: 'button', onclick: () => revert(v.version)}, 'Restore'))))) : null,
      h('p', {class: 'small faint', style: 'margin-top:8px'}, 'Lock a value to keep it when optimizing with AI. Empty fields inherit from the parent preset in your slicer. Exported files are imported in the slicer by you; Printport never sends settings to a printer.'));
  }
  function diffText(old, cur) {
    const keys = [...new Set([...Object.keys(old), ...Object.keys(cur)])].filter(k => String(old[k] ?? '') !== String(cur[k] ?? ''));
    return h('span', {class: 'small muted'}, keys.length ? keys.map(k => `${label(k)}: ${old[k] ?? '—'} → ${cur[k] ?? '—'}`).join('; ') : 'no setting changes');
  }
  async function refreshProfile() {
    if (st.kind !== 'filament') { await showKind(st.profile.id); return; }
    await selectProfile(st.profile.id, false); st.profiles = (await json('GET', `/api/profiles?filament_id=${st.product.id}`)).profiles; await loadLibrary(); render(); }
  async function revert(version) {
    if (!confirm(`Restore the settings of version ${version}? This creates a new version; nothing is lost.`)) return;
    try { await json('POST', `/api/profiles/${st.profile.id}/revert/${version}`, {expected_version: st.profile.version}); await refreshProfile(); } catch (e) { alert(e.message); }
  }
  async function duplicateProfile() {
    try { const res = await json('POST', `/api/profiles/${st.profile.id}/duplicate`, {}); if (st.kind === 'filament') await loadLibrary(); location.hash = `#/profiles/p/${res.id}`; } catch (e) { alert(e.message); }
  }
  async function deleteProfile() {
    if (!confirm(`Delete the profile "${st.profile.name}" with its versions and calibration records?`)) return;
    if (st.kind !== 'filament') { try { await json('DELETE', `/api/profiles/${st.profile.id}`); st.profile = null; location.hash = `#/profiles/${st.kind}`; } catch (e) { alert(e.message); } return; }
    try { await json('DELETE', `/api/profiles/${st.profile.id}`); const fid = st.product.id; st.profile = null; await loadLibrary(); await selectProduct(fid); location.hash = `#/profiles/${fid}`; } catch (e) { alert(e.message); }
  }

  /* ---- right: calibration ---- */
  function sidePane() {
    const pr = st.profile, cals = st.profileDetail?.calibrations || [];
    const kind = pr?.kind || 'filament';
    const STEPS = kind === 'filament' ? CAL_STEPS : CAL_STEPS.filter(s => s.kind === 'validation');
    const latest = k => cals.find(c => c.kind === k);
    const steps = h('ol', {class: 'cal-steps'}, STEPS.map(s => { const done = latest(s.kind); return h('li', {class: done ? 'done' : ''},
      h('button', {type: 'button', disabled: !pr, onclick: () => openCalibration(s.kind), title: done ? `Recorded ${dateText(done.created_at)}` : 'Not recorded'}, h('span', {class: 'dot', html: done ? icon('check') : ''}), h('span', {}, s.short))); }));
    const statusRows = STEPS.filter(s => s.kind !== 'validation').map(s => { const c = latest(s.kind); const k = s.result[0]?.[0];
      return [s.title, c ? `${c.result?.[k] ?? '—'} · ${new Date(c.created_at * 1000).toLocaleDateString(undefined, {month: 'short', day: 'numeric'})}` : 'Not recorded']; });
    const val = latest('validation');
    const pending = cals.filter(c => c.kind === 'adjustment' && !cals.some(o => o.kind === 'outcome' && o.result?.adjustment === c.id));
    return h('aside', {class: 'prof-side'},
      h('article', {class: 'card'}, h('div', {class: 'card-head'}, h('span', {html: icon('chamber', 'class="ico"')}).firstChild, h('h2', {}, 'Calibration workflow')),
        pr ? steps : h('p', {class: 'small muted'}, 'Select or create a printer profile to record calibrations.'),
        pr ? h('div', {class: 'sd-actions'}, h('button', {class: 'btn primary sm', type: 'button', onclick: () => openCalibration(STEPS.find(s => !latest(s.kind))?.kind || 'validation')}, 'Record next step'),
          h('button', {class: 'btn sm', type: 'button', onclick: () => builder.diagnose(pr, () => refreshProfile()), html: icon('spark') + 'AI assistant'})) : null,
        h('p', {class: 'small faint', style: 'margin-top:8px'}, 'You print the tests from your slicer and enter what you measured. Printport never starts prints.')),
      pr ? h('article', {class: 'card'}, h('div', {class: 'card-head'}, h('h2', {}, 'Calibration status'), h('span', {class: 'grow'}), pill(pr.state)),
        h('dl', {class: 'kv'}, [...statusRows, ['Validation', val ? (val.result?.passed ? 'Passed' : 'Failed') + ` · ${new Date(val.created_at * 1000).toLocaleDateString(undefined, {month: 'short', day: 'numeric'})}` : 'Not recorded']].flatMap(([k, v]) => [h('dt', {}, k), h('dd', {}, v)])),
        pending.length ? h('div', {class: 'notice small', style: 'margin-top:10px'}, h('span', {}, `${pending.length} applied AI adjustment${pending.length === 1 ? '' : 's'} without a recorded result.`), ' ',
          h('button', {class: 'btn sm', type: 'button', onclick: () => builder.outcome(pr, pending[0], cals.find(x => x.id === pending[0].inputs?.diagnosis), () => refreshProfile())}, 'Record result')) : null,
        cals.length ? h('details', {class: 'versions', open: cals.some(c => c.kind === 'outcome') || null}, h('summary', {}, `All records (${cals.length})`), h('ul', {}, cals.map(c => h('li', {}, calText(c),
          c.kind === 'adjustment' && !cals.some(o => o.kind === 'outcome' && o.result?.adjustment === c.id) ? h('button', {class: 'btn sm ghost', type: 'button', onclick: () => builder.outcome(pr, c, cals.find(x => x.id === c.inputs?.diagnosis), () => refreshProfile())}, 'Record result') : null,
          c.kind === 'outcome' ? builder.compareView(c.result?.before_photos, c.result?.after_photos, c.result?.before_values, c.result?.changes, label) : null)))) : null) : null,
      st.kind !== 'filament' ? null : h('article', {class: 'card'}, h('div', {class: 'card-head'}, h('h2', {}, 'Import a slicer preset')),
        h('p', {class: 'small muted'}, 'An OrcaSlicer or Creality Print preset (.json), or the archive the slicer exports (.zip, .orca_printer, .creality_printer …). Filament presets import here; machine and process presets open on their own tab. You see what will be imported before anything is saved.'),
        h('label', {class: 'btn sm', style: 'margin-top:10px'}, h('span', {html: icon('upload')}).firstChild, 'Choose file', h('input', {type: 'file', accept: PRESET_ACCEPT, hidden: true, onchange: e => importFile(e.target)}))));
  }

  function calText(c) {
    if (c.kind === 'ai_diagnosis') {
      const r = c.result || {};
      return `${dateText(c.created_at)} · AI diagnosis${c.inputs?.photos ? ` (${c.inputs.photos} photo${c.inputs.photos === 1 ? '' : 's'})` : ''} · ${r.summary || c.notes || ''}${r.adjustments?.length ? ` · ${r.adjustments.length} suggested adjustment(s)` : ''}`;
    }
    if (c.kind === 'adjustment') return `${dateText(c.created_at)} · Adjusted from AI diagnosis · ${Object.entries(c.result || {}).map(([k, v]) => `${k.replace(/_/g, ' ')} ${v}`).join(', ')}`;
    if (c.kind === 'outcome') return `${dateText(c.created_at)} · Result of an AI adjustment · ${({improved: 'improved', partly: 'partly improved', no_change: 'no change', worse: 'worse'})[c.result?.outcome] || ''}${c.notes ? ' · ' + c.notes : ''}`;
    if (c.kind === 'validation') return `${dateText(c.created_at)} · Validation print · ${c.result?.passed ? 'passed' : 'failed'}${c.notes ? ' · ' + c.notes : ''}`;
    return `${dateText(c.created_at)} · ${CAL_STEPS.find(s => s.kind === c.kind)?.title || c.kind} · ${Object.entries(c.result || {}).map(([k, v]) => `${k.replace(/_/g, ' ')} ${v}`).join(', ')}${c.notes ? ' · ' + c.notes : ''}`;
  }
  function openCalibration(kind = 'temperature') {
    const pr = st.profile; if (!pr) return;
    const dlg = $('cal-dialog') || document.body.appendChild(h('dialog', {id: 'cal-dialog', class: 'cal-dialog', 'aria-labelledby': 'cal-title'}));
    const STEPS = (pr.kind || 'filament') === 'filament' ? CAL_STEPS : CAL_STEPS.filter(s => s.kind === 'validation');
    const step = STEPS.find(s => s.kind === kind) || STEPS[0];
    const kindSel = h('select', {class: 'input', id: 'cal-kind', onchange: e => openCalibration(e.target.value)}, STEPS.map(s => h('option', {value: s.kind, selected: s.kind === step.kind}, s.title)));
    const inputs = (step.inputs || []).map(([k, t, min, max, stp]) => field('cal-in-' + k, t, h('input', {class: 'input', id: 'cal-in-' + k, type: 'number', min, max, step: stp, value: k === 'previous' && isNum(pr.settings.flow_ratio) ? pr.settings.flow_ratio : ''})));
    const results = step.result.map(([k, t, min, max, stp]) => field('cal-res-' + k, t, h('input', {class: 'input', id: 'cal-res-' + k, type: 'number', min, max, step: stp}),
      h('span', {class: 'small faint'}, `Current: ${pr.settings[k] ?? 'inherits'}`)));
    const passed = step.kind === 'validation' ? h('div', {class: 'seg', role: 'radiogroup', 'aria-label': 'Result'}, ['Passed', 'Failed'].map(t => h('button', {type: 'button', role: 'radio', 'aria-checked': 'false', onclick: e => { for (const b of e.currentTarget.parentNode.children) b.setAttribute('aria-checked', String(b === e.currentTarget)); }}, t))) : null;
    const recalc = () => { if (!step.calc) return; const v = Object.fromEntries((step.inputs || []).map(([k]) => [k, Number($('cal-in-' + k).value === '' ? NaN : $('cal-in-' + k).value)])); const r = step.calc(v);
      // a calculated result is replaced or, when a measurement is cleared or invalid, removed (a value the owner typed stays)
      for (const [k, val] of Object.entries(lastAuto)) { const el = $('cal-res-' + k); if (el && el.value === val) el.value = ''; }
      lastAuto = {};
      if (r) for (const [k, val] of Object.entries(r)) { $('cal-res-' + k).value = String(val); lastAuto[k] = String(val); } };
    let lastAuto = {};
    const apply = h('input', {type: 'checkbox', id: 'cal-apply', checked: step.kind !== 'validation'});
    const notes = h('textarea', {class: 'input', id: 'cal-notes', rows: 2, maxlength: 2000, placeholder: 'Optional: spool, slicer, observations'});
    const spoolSel = h('select', {class: 'input', id: 'cal-spool'}, h('option', {value: ''}, 'Not recorded'), (st.detail?.spool_ids || []).map(id => h('option', {value: id}, `Spool #${id}`)));
    const status = h('p', {class: 'status-line', role: 'status'});
    const save = h('button', {class: 'btn primary', type: 'button', onclick: async () => {
      const result = {};
      for (const [k] of step.result) { const raw = $('cal-res-' + k).value.trim(); if (raw === '') { status.textContent = 'Enter the measured result.'; return; } result[k] = Number(raw); }
      if (passed) { const on = passed.querySelector('[aria-checked=true]'); if (!on) { status.textContent = 'Choose passed or failed.'; return; } result.passed = on.textContent === 'Passed'; }
      const inputVals = Object.fromEntries((step.inputs || []).map(([k]) => [k, $('cal-in-' + k).value === '' ? undefined : Number($('cal-in-' + k).value)]).filter(([, v]) => v !== undefined));
      save.disabled = true;
      try {
        await json('POST', `/api/profiles/${pr.id}/calibrations`, {kind: step.kind, inputs: inputVals, result, notes: notes.value.trim() || undefined,
          spool_id: spoolSel.value ? Number(spoolSel.value) : undefined, apply: apply.checked && step.kind !== 'validation', expected_version: pr.version});
        dlg.close(); await refreshProfile();
      } catch (e) { status.textContent = `Not recorded: ${e.message}`; save.disabled = false; }
    }}, 'Record result');
    dlg.replaceChildren(h('div', {class: 'cal-body'},
      h('div', {class: 'card-head'}, h('h2', {id: 'cal-title'}, 'Record calibration'), h('span', {class: 'grow'}), h('button', {class: 'icon-btn', type: 'button', 'aria-label': 'Close', onclick: () => dlg.close(), html: icon('x')})),
      h('p', {class: 'small muted'}, `Profile: ${pr.name} (v${pr.version})`),
      field('cal-kind', 'Test', kindSel), h('div', {class: 'notice', style: 'margin:12px 0'}, h('span', {html: icon('info')}).firstChild, h('span', {}, step.guide)),
      inputs.length ? h('div', {class: 'grid-3', oninput: recalc}, inputs) : null,
      results.length ? h('div', {class: 'grid-2', style: 'margin-top:12px'}, results) : null, passed,
      h('div', {class: 'grid-2', style: 'margin-top:12px'}, field('cal-spool', 'Spool used', spoolSel), field('cal-notes', 'Notes', notes)),
      step.kind !== 'validation' ? h('label', {class: 'check', style: 'margin-top:12px'}, apply, ' Apply the result to this profile (new version, marked calibrated)') : null,
      h('div', {class: 'edit-actions'}, save, h('button', {class: 'btn ghost', type: 'button', onclick: () => dlg.close()}, 'Cancel')), status));
    if (!dlg.open) dlg.showModal();
    setTimeout(() => (dlg.querySelector('#cal-in-' + (step.inputs?.[0]?.[0])) || dlg.querySelector('[id^=cal-res-]') || kindSel).focus(), 0);
  }

  // Preset archives exactly as the slicers export them (Export Preset Bundle / Export Presets).
  async function archiveDialog(file) {
    if (file.size > 8 * 1024 * 1024) { alert('That archive is larger than 8 MB.'); return; }
    const dlg = $('arch-dialog') || document.body.appendChild(h('dialog', {id: 'arch-dialog', class: 'cal-dialog exp-dialog', 'aria-labelledby': 'arch-title'}));
    const status = h('div', {class: 'status-line', role: 'status', 'aria-live': 'polite'});
    const body = h('div', {}, h('p', {class: 'skeleton', role: 'status'}, `Reading ${file.name}…`));
    dlg.replaceChildren(h('div', {class: 'cal-body'}, h('div', {class: 'card-head'}, h('h2', {id: 'arch-title'}, `Import from ${file.name}`), h('span', {class: 'grow'}),
      h('button', {class: 'icon-btn', type: 'button', 'aria-label': 'Close', onclick: () => dlg.close(), html: icon('x')})), body, status));
    if (!dlg.open) dlg.showModal();
    const session = String(Date.now()) + Math.random(); dlg.dataset.session = session;   // this archive's preview
    let rows, data;   // data: the archive itself, sent again by the import action below
    try {
      data = await new Promise((ok, fail) => { const r = new FileReader(); r.onload = () => ok(String(r.result).split(',')[1] || ''); r.onerror = () => fail(r.error || new Error('The file could not be read')); r.readAsDataURL(file); });
      rows = (await json('POST', '/api/profiles/import/archive/preview', {data, file_name: file.name.slice(0, 120)})).entries;
    }
    catch (e) { body.replaceChildren(h('p', {class: 'bad-text'}, e.message)); return; }
    if (!st.products.length) await loadLibrary();
    const chosen = new Set(rows.filter(r => !r.error && r.kind !== 'filament').map(r => r.index));
    const products = {}, boxes = {}, done = new Set();   // done: imported already, never sent again
    const fmtName = f => f === 'orcaslicer' ? 'OrcaSlicer' : 'Creality Print';
    const productSel = r => h('select', {class: 'input', 'aria-label': `Product for ${r.name}`, onchange: e => { products[r.index] = Number(e.target.value) || null; if (products[r.index] && !done.has(r.index)) { chosen.add(r.index); if (boxes[r.index]) boxes[r.index].checked = true; } }},
      h('option', {value: ''}, 'Choose the product…'), st.products.map(p => h('option', {value: p.id}, [p.vendor, p.name, p.material].filter(Boolean).join(' '))));
    const go = h('button', {class: 'btn primary', type: 'button', onclick: async () => {
      const select = [...chosen].filter(i => !done.has(i));
      if (!select.length) { status.textContent = 'Choose at least one preset.'; return; }
      const missing = rows.filter(r => select.includes(r.index) && r.kind === 'filament' && !products[r.index]);
      if (missing.length) { status.textContent = `Choose the product for ${missing.map(r => r.name || r.file).join(', ')}, or untick it.`; return; }
      go.disabled = true; status.replaceChildren(h('span', {class: 'spinner', 'aria-hidden': 'true'}), ' Importing…');
      try {
        const res = await json('POST', '/api/profiles/import/archive', {data, file_name: file.name.slice(0, 120), select,
          filament_ids: Object.fromEntries(Object.entries(products).filter(([, v]) => v))});
        status.replaceChildren(`${res.imported.length} imported as drafts.`, res.skipped.length ? h('span', {class: 'warn-text', style: 'display:block'}, res.skipped.map(s => `${s.file}: ${s.reason}`).join(' · ')) : '');
        go.disabled = false;
        const skipped = new Set(res.skipped.map(x => x.index));
        for (const i of select) {
          const r = rows.find(x => x.index === i);
          if (skipped.has(i)) continue;
          done.add(i); chosen.delete(i);
          if (boxes[i]) { boxes[i].checked = false; boxes[i].disabled = true; boxes[i].closest('tr')?.classList.add('faint'); boxes[i].setAttribute('aria-label', `${r?.name || ''} imported`); }
        }
        // a newer archive opened in the shared dialog meanwhile: leave it open and stay on this page
        if (res.imported.length && !res.skipped.length && dlg.dataset.session === session) { dlg.close(); const f = res.imported[0]; location.hash = f.kind === 'filament' ? `#/profiles/p/${f.id}` : `#/profiles/${f.kind}/p/${f.id}`; }
      } catch (e) { status.textContent = `Not imported: ${e.message}`; go.disabled = false; }
    }}, 'Import selected as drafts');
    body.replaceChildren(
      h('p', {class: 'small muted'}, 'Presets found in the archive. Each becomes a draft profile; settings Printport does not manage and custom G-code are kept exactly as imported. Filament presets need the product they belong to.'),
      h('div', {class: 'table-wrap'}, h('table', {class: 'spool-table compact stack-sm'},
        h('thead', {}, h('tr', {}, ['', 'Preset', 'Type', 'Kept as imported', ''].map(t => h('th', {scope: 'col'}, t)))),
        h('tbody', {}, rows.map(r => h('tr', {class: r.error ? 'faint' : ''},
          h('td', {}, r.error ? null : (boxes[r.index] = h('input', {type: 'checkbox', 'aria-label': `Import ${r.name}`, checked: chosen.has(r.index), onchange: e => e.target.checked ? chosen.add(r.index) : chosen.delete(r.index)}))),
          h('td', {}, h('strong', {}, r.name || r.file), h('span', {class: 'small faint', style: 'display:block'}, r.error ? r.file : `${fmtName(r.format)}${r.inherits ? ` · based on “${r.inherits}”` : ''}${r.nozzle ? ` · ${r.nozzle} mm` : ''}`)),
          h('td', {'data-label': 'Type'}, r.error ? '—' : r.kind),
          h('td', {class: 'small', 'data-label': 'Kept'}, r.error ? h('span', {class: 'bad-text'}, r.error) : `${r.preserved} settings${r.gcode?.length ? `, G-code: ${r.gcode.join(', ')}` : ''}`),
          h('td', {}, !r.error && r.kind === 'filament' ? productSel(r) : null)))))),
      h('div', {class: 'edit-actions'}, go, h('button', {class: 'btn ghost', type: 'button', onclick: () => dlg.close()}, 'Cancel')));
  }
  function importCard({preview, content, fileName}) {
    const fmtName = preview.format === 'orcaslicer' ? 'OrcaSlicer' : 'Creality Print';
    const nameIn = h('input', {class: 'input', id: 'ip-name', maxlength: 120, value: preview.name});
    const fmtSel = h('select', {class: 'input', id: 'ip-format'}, [['orcaslicer', 'OrcaSlicer'], ['crealityprint', 'Creality Print']].map(([v, t]) => h('option', {value: v, selected: v === preview.format}, t)));
    const status = h('p', {class: 'status-line', role: 'status'});
    const vals = Object.entries(preview.settings || {});
    const go = h('button', {class: 'btn primary', type: 'button', onclick: async () => {
      go.disabled = true; status.textContent = 'Importing…';
      try {
        const res = await json('POST', '/api/profiles/import', {content, file_name: fileName, name: nameIn.value.trim() || null, format: fmtSel.value, kind: preview.kind});
        st.pendingImport = null; location.hash = `#/profiles/${preview.kind}/p/${res.id}`;
      } catch (e) { status.textContent = `Not imported: ${e.message}`; go.disabled = false; }
    }}, 'Import as draft');
    return h('article', {class: 'card prof-editor'}, h('div', {class: 'card-head'}, h('h2', {}, `Import ${preview.kind} preset`), h('span', {class: 'grow'}), pill('draft')),
      h('div', {class: 'grid-2'}, field('ip-name', 'Profile name', nameIn), field('ip-format', preview.format_certain ? 'Slicer (detected)' : 'Slicer (please check)', fmtSel)),
      h('ul', {class: 'small imp-sum'},
        h('li', {}, `${fmtName} preset “${preview.name}”${preview.inherits ? `, based on “${preview.inherits}”` : ''}${preview.printer_model ? ` · ${preview.printer_model}` : ''}${preview.nozzle ? ` · ${preview.nozzle} mm` : ''}`),
        h('li', {}, `${vals.length} values Printport manages and checks: `, vals.slice(0, 12).map(([k, v]) => `${preview.labels?.[k] || k} ${v}`).join(', '), vals.length > 12 ? '…' : ''),
        h('li', {}, `${preview.preserved} other settings kept verbatim${preview.gcode?.length ? `, including custom G-code: ${preview.gcode.join(', ')}` : ''}. They are exported unchanged to ${fmtName} and never edited or shown to the AI.`),
        preview.scripts?.length ? h('li', {class: 'warn-text'}, `Post-processing programs (${preview.scripts.join(', ')}) are kept but never run by Printport.`) : null,
        preview.unknown_limits?.length ? h('li', {class: 'warn-text'}, `Not in this preset (stay unknown, never guessed): ${preview.unknown_limits.join(', ')}.`) : null,
        preview.ignored?.length ? h('li', {}, `Not understood (kept as-is): ${preview.ignored.join(', ')}`) : null,
        preview.compatible_printers?.length ? h('li', {}, `Compatible printers: ${preview.compatible_printers.slice(0, 4).join(', ')}`) : null),
      h('div', {class: 'edit-actions'}, go, h('button', {class: 'btn ghost', type: 'button', onclick: () => { st.pendingImport = null; renderKind(); }}, 'Cancel')), status);
  }

  async function importFile(input) {
    const file = input.files?.[0]; input.value = '';
    if (!file) return;
    if (ARCHIVE_RE.test(file.name)) { await archiveDialog(file); return; }
    if (file.size > 256 * 1024) { alert('That file is too large for a slicer preset.'); return; }
    try {
      const content = await file.text();
      const preview = await json('POST', '/api/profiles/import/preview', {content});
      if (preview.kind !== 'filament') {
        st.pendingImport = {preview, content, fileName: file.name.slice(0, 120)};
        if (st.kind === preview.kind) renderKind(); else location.hash = `#/profiles/${preview.kind}`;
        return;
      }
      const pending = {preview, content, fileName: file.name.slice(0, 120)};
      if (st.kind !== 'filament') { st.pendingFilamentImport = pending; location.hash = '#/profiles'; return; }
      await showFilamentImport(pending);
    } catch (e) { alert(`Not imported: ${e.message}`); }
  }
  /* A filament preset opens on the Filament tab for the product that is open (else the best match); the
     product can be changed in the form without losing the import. */
  async function showFilamentImport({preview, content, fileName}, productId) {
    {
      const match = st.products.find(p => preview.vendor && p.vendor && p.vendor.toLowerCase() === preview.vendor.toLowerCase() && (!preview.material || p.material === preview.material));
      const target = productId ?? st.product?.id ?? match?.id;
      if (target && target !== st.product?.id) await selectProduct(target, false);
      st.creating = true; st.profile = null; render();
      const file = {name: fileName};
      const card = newProfileCard({name: preview.name, settings: preview.settings, source: 'import', import_name: file.name.slice(0, 120), content, format: preview.format,
        printer_model: preview.compatible_printers?.[0]?.replace(/ \d\.\d nozzle$/, '') || null, nozzle: (/(\d\.\d) nozzle$/.exec(preview.compatible_printers?.[0] || '') || [])[1]});
      const host = root().querySelector('.prof-editor'); host?.replaceWith(card);
      const productSel = h('select', {class: 'input sm', 'aria-label': 'Product for this profile', onchange: e => {
        const id = Number(e.target.value); if (id) showFilamentImport({preview, content, fileName}, id).catch(err => alert(`Not imported: ${err.message}`));
      }}, st.products.map(p => h('option', {value: p.id, selected: p.id === st.product?.id}, [p.vendor, p.name, p.material].filter(Boolean).join(' '))));
      card.prepend(h('div', {class: 'notice', style: 'margin-bottom:12px'}, h('span', {html: icon('info')}).firstChild,
        h('span', {}, `${preview.format === 'orcaslicer' ? 'OrcaSlicer' : 'Creality Print'} preset “${preview.name}”${preview.inherits ? `, based on “${preview.inherits}”` : ''}: ${Object.keys(preview.settings).length} values read${preview.ignored?.length ? `, ${preview.ignored.length} not understood` : ''}. Product: `, productSel)));
    }
  }

  return {show};
}
