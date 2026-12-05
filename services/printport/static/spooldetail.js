// Spool details page (#/inventory/spool/<id>), reference 10.
// Product-level information (shared by every spool of the product) is kept visibly apart
// from this physical spool's own values. Untrusted text is always set via textContent.
import {renderSpoolEditor} from '/static/spooledit.js';

export const SOURCE_LABEL = {manual: 'Manual', 'label-photo': 'Label photo', 'product-page': 'Manufacturer page',
  'open-filament-database': 'Open Filament DB', spoolmandb: 'SpoolmanDB', registration: 'Registration', 'ai-recall': 'AI recall (unverified)', 'photo-estimate': 'Estimated from photo', printport: 'Printport product'};
export const SPEC_ROWS = [
  ['Nozzle temperature', ['nozzle_temp_min', 'nozzle_temp_max'], '°C', 'nozzle'],
  ['Bed temperature', ['bed_temp_min', 'bed_temp_max'], '°C', 'bed'],
  ['Chamber', ['chamber_temp'], '°C', 'chamber'],
  ['Print speed', ['print_speed_min', 'print_speed_max'], 'mm/s', 'clock'],
  ['Max volumetric speed', ['max_volumetric_speed'], 'mm³/s', 'drop'],
  ['Cooling fan', ['fan_min', 'fan_max'], '%', 'leaf'],
  ['Drying', ['drying_temp', 'drying_hours'], null, 'thermo'],
  ['Enclosure', ['enclosure'], null, 'chamber'],
  ['Minimum nozzle', ['min_nozzle_diameter'], 'mm', 'nozzle'],
];
export const SPEC_LABELS = {nozzle_temp_min: 'Nozzle min °C', nozzle_temp_max: 'Nozzle max °C', bed_temp_min: 'Bed min °C',
  bed_temp_max: 'Bed max °C', chamber_temp: 'Chamber °C', print_speed_min: 'Speed min mm/s', print_speed_max: 'Speed max mm/s',
  max_volumetric_speed: 'Max volumetric mm³/s', fan_min: 'Fan min %', fan_max: 'Fan max %', drying_temp: 'Drying °C',
  drying_hours: 'Drying hours', min_nozzle_diameter: 'Min nozzle mm', enclosure: 'Enclosure', shore_hardness: 'Shore hardness',
  data_sheet_url: 'Data sheet link', safety_sheet_url: 'Safety sheet link', color_name: 'Color name', finish: 'Finish',
  product_url: 'Product page link', density: 'Density', diameter: 'Diameter', weight: 'Net filament weight', spool_weight: 'Empty spool weight', color_hex: 'Colour'};
const GROUP = {nozzle_temp_min: 'Nozzle temperature', nozzle_temp_max: 'Nozzle temperature', bed_temp_min: 'Bed temperature',
  bed_temp_max: 'Bed temperature', print_speed_min: 'Print speed', print_speed_max: 'Print speed', fan_min: 'Cooling fan', fan_max: 'Cooling fan',
  drying_temp: 'Drying', drying_hours: 'Drying'};
const fieldNames = keys => [...new Set(keys.map(k => GROUP[k] || SPEC_LABELS[k] || k))].join(', ');
const ENCLOSURE = {required: 'Required', recommended: 'Recommended', not_needed: 'Not needed'};

const json = async (method, url, body) => {
  const r = await fetch(url, {method, credentials: 'same-origin', headers: {'Content-Type': 'application/json', 'X-Printport-Request': '1'},
    body: body === undefined ? undefined : JSON.stringify(body)});
  const data = r.status === 204 ? {} : await r.json().catch(() => ({}));
  if (!r.ok) { const d = data.detail; throw Object.assign(new Error(typeof d === 'string' ? d : d?.message || `Request failed (${r.status})`), {status: r.status}); }
  return data;
};

export function specValue(key, value) {
  if (value === null || value === undefined || value === '') return null;
  if (key === 'enclosure') return ENCLOSURE[value] || value;
  return String(value);
}
/** Text for one SPEC_ROWS row from a flat spec, or null when nothing is recorded. */
export function specText([, keys, unit], flat) {
  const v = keys.map(k => flat[k]);
  if (v.every(x => x === null || x === undefined || x === '')) return null;
  if (keys[0] === 'drying_temp') return [v[0] != null ? `${v[0]} °C` : null, v[1] != null ? `${v[1]} h` : null].filter(Boolean).join(' for ');
  if (keys[0] === 'enclosure') return specValue('enclosure', v[0]);
  const u = unit ? ` ${unit}` : '';
  if (keys.length === 2) return v[0] != null && v[1] != null ? (v[0] === v[1] ? `${v[0]}${u}` : `${v[0]}–${v[1]}${u}`) : `${v[0] ?? v[1]}${u}`;
  return `${v[0]}${u}`;
}
export const flatSpec = spec => ({color_name: spec?.color_name ?? null, finish: spec?.finish ?? null, product_url: spec?.product_url ?? null, ...(spec?.specs || {})});

export function initSpoolDetail(ctx) {
  const {$, h, icon, spoolSVG, isNum, fmtG, dateText, getSpool, refresh, spoolColors, nominal, fillOf, spoolStatus,
    loadedSlots, qrPrefix, writesEnabled} = ctx;
  let state = {id: null, tab: 'overview', product: null, history: null};
  const host = () => $('spool-view');
  const chip = src => src ? h('span', {class: 'src-chip', title: [SOURCE_LABEL[src.source] || src.source, src.model, src.url,
    src.confidence ? `confidence ${src.confidence}` : null, src.at ? `recorded ${new Date(src.at * 1000).toLocaleString()}` : null].filter(Boolean).join(' · ')},
    SOURCE_LABEL[src.source] || src.source) : null;
  const kv = rows => h('dl', {class: 'kv'}, rows.filter(Boolean).flatMap(([k, v]) => [h('dt', {}, k), h('dd', {}, v)]));
  const card = (title, ico, ...body) => h('article', {class: 'card'}, h('div', {class: 'card-head'}, ico ? h('span', {html: icon(ico, 'class="ico"')}).firstChild : null, h('h2', {}, title), h('span', {class: 'grow'})), ...body);

  // Each loader writes into the state of the spool it was started for (owner, captured before any request): a late
  // answer (or failure) for spool A never replaces what is shown for spool B. If A is shown again by then (a new state
  // object), the answer goes to that one. Returns whether the owner's spool is still the one displayed.
  // Only the latest product request per spool is applied: an older answer that arrives after a newer one (for
  // example a reload from before a save, finishing after the post-save reload) is dropped, so it can never put
  // superseded specifications or locks back on screen for the next save to submit.
  const productSeq = new Map();
  async function loadProduct(fid, owner = state) {
    const seq = (productSeq.get(owner.id) || 0) + 1;
    productSeq.set(owner.id, seq);
    let product;
    try { product = await json('GET', `/api/inventory/product/${fid}`); }
    catch (e) { product = {error: e.message}; }
    if (productSeq.get(owner.id) !== seq) return false;
    const target = state.id === owner.id ? state : owner;
    target.product = product;
    return target === state;
  }
  async function loadHistory(id) {
    const mine = state;
    try { mine.history = await json('GET', `/api/inventory/spool/${id}/history`); }
    catch (e) { mine.history = {error: e.message, items: []}; }
  }

  async function show(id) {
    const s = getSpool(id);
    const view = host();
    if (!s) { view.replaceChildren(h('div', {class: 'card empty'}, h('strong', {}, `Spool #${id} was not found`), h('p', {}, 'It may have been removed, or the inventory is unavailable.'), h('a', {class: 'btn', href: '#/inventory', style: 'margin-top:10px'}, 'Back to inventory'))); return; }
    if (state.id !== id) { state = {id, tab: 'overview', product: null, history: null}; }
    render();
    const fid = s.filament?.id;
    await Promise.all([fid ? loadProduct(fid) : null, loadHistory(id)]);
    if (state.id === id) render();
  }

  function render() {
    const s = getSpool(state.id);
    if (!s) return;
    const view = host();
    const loaded = loadedSlots(), st = spoolStatus(s, loaded);
    const title = s.filament?.name || 'Unnamed filament';
    const head = h('div', {class: 'page-head'},
      h('div', {}, h('a', {class: 'crumb', href: '#/inventory', html: icon('left') + '<span>Inventory</span>'}),
        h('h1', {id: 'spool-title'}, title),
        h('p', {}, [`Spool #${s.id}`, s.filament?.manufacturer, s.filament?.material].filter(Boolean).join(' · '), ' ', h('span', {class: 'pill ' + st.cls}, st.text))),
      h('div', {class: 'head-actions'},
        h('button', {class: 'btn', type: 'button', onclick: () => setTab('edit'), html: icon('edit') + 'Edit'}),
        h('button', {class: 'btn', type: 'button', onclick: duplicate, html: icon('layers') + 'Duplicate'}),
        h('a', {class: 'btn primary', href: `#/labels/spool/${s.id}`, html: icon('printer') + 'Print label'})));
    const tabs = [['overview', 'Overview'], ['edit', 'Edit'], ['profiles', 'Profiles'], ['usage', 'Usage history'], ['tags', 'RFID & labels']];
    const tablist = h('div', {class: 'tabs big-tabs', role: 'tablist', 'aria-label': 'Spool details'}, tabs.map(([key, label], i) =>
      h('button', {type: 'button', role: 'tab', id: 'sd-tab-' + key, 'aria-selected': String(state.tab === key), tabindex: state.tab === key ? '0' : '-1',
        'aria-controls': 'sd-panel', onclick: () => setTab(key),
        onkeydown: e => { if (e.key === 'ArrowRight' || e.key === 'ArrowLeft') { e.preventDefault(); const next = tabs[(i + (e.key === 'ArrowRight' ? 1 : tabs.length - 1)) % tabs.length][0]; setTab(next); $('sd-tab-' + next)?.focus(); } }}, label)));
    const panel = h('div', {role: 'tabpanel', id: 'sd-panel', 'aria-labelledby': 'sd-tab-' + state.tab, class: 'sd-panel'});
    view.replaceChildren(head, tablist, panel);
    ({overview, edit, profiles, usage, tags}[state.tab])(panel, s);
  }
  function setTab(key) { state.tab = key; render(); }

  /* ---- overview ---- */
  function overview(panel, s) {
    const p = state.product && !state.product.error ? state.product : null;
    const flat = flatSpec(p?.spec), prov = p?.spec?.provenance || {};
    const colors = spoolColors(s), f = fillOf(s), n = nominal(s), loaded = loadedSlots();
    const grid = h('div', {class: 'detail-grid'});
    const chips = [s.filament?.material, isNum(s.filament?.diameter) ? `${s.filament.diameter} mm` : null,
      isNum(s.filament?.weight) ? fmtG(s.filament.weight) : null, s.filament?.manufacturer].filter(Boolean);
    const summary = h('div', {class: 'sd-product'},
      h('h2', {}, [s.filament?.manufacturer, s.filament?.name].filter(Boolean).join(' ') || 'Unnamed filament'),
      flat.color_name ? h('p', {class: 'muted sd-colorname'}, flat.color_name) : null,
      h('div', {class: 'chips'}, chips.map((c, i) => h('span', {class: 'tag' + (i === 0 ? ' accent' : '')}, c))),
      s.comment ? h('p', {class: 'small', style: 'margin-top:12px'}, s.comment) : null,
      flat.product_url ? h('a', {class: 'small sd-link', href: flat.product_url, target: '_blank', rel: 'noopener noreferrer nofollow', html: icon('ext', 'width="14" height="14"') + '<span>Product page</span>'}) : null,
      h('p', {class: 'small faint', style: 'margin-top:auto;padding-top:14px'}, (p?.spool_ids?.length || 1) > 1 ? `Product shared by ${p.spool_ids.length} spools: ${p.spool_ids.map(i => '#' + i).join(', ')}` : 'The only spool of this product'));
    grid.append(photoCard(s, p, summary));
    // Inventory card
    const pct = f === null ? null : Math.round(f * 100);
    grid.append(card('Inventory', 'inventory',
      h('div', {class: 'sd-remaining'}, h('span', {}, 'Remaining'), h('strong', {}, isNum(s.remaining_weight) ? fmtG(s.remaining_weight) : 'Unknown', pct === null ? '' : h('small', {}, ` (${pct}%)`))),
      h('div', {class: 'bar' + (pct === null ? ' unknown' : pct * (n || 0) / 100 <= 250 ? ' low' : ''), html: `<i style="width:${pct ?? 0}%"></i>`}),
      kv([['Initial net weight', n ? fmtG(n) : 'Unknown'], ['Used', isNum(s.used_weight) ? fmtG(s.used_weight) : 'Unknown'],
        ['Empty spool (tare)', isNum(s.spool_weight) ? fmtG(s.spool_weight) : isNum(s.filament?.spool_weight) ? `${fmtG(s.filament.spool_weight)} (product)` : 'Unknown'],
        ['Price', isNum(s.price) ? s.price.toLocaleString(undefined, {minimumFractionDigits: 2, maximumFractionDigits: 2}) : 'Not set'],
        ['Registered', dateText(s.registered)], ['Location', s.location || 'Not set'], ['Lot', s.lot_nr || 'Not set'],
        ['Loaded', loaded.has(s.id) ? `Slot ${loaded.get(s.id)}` : 'Not loaded']])));
    // Printing specifications
    const specRows = SPEC_ROWS.map(row => [row, specText(row, flat)]).filter(([, t]) => t);
    const legacy = !specRows.length && (isNum(s.filament?.settings_extruder_temp) || isNum(s.filament?.settings_bed_temp));
    grid.append(card('Printing specifications', 'thermo',
      !p ? h('p', {class: 'muted small'}, state.product?.error ? `Specifications unavailable: ${state.product.error}` : 'Loading…')
        : specRows.length ? h('dl', {class: 'kv spec-kv'}, specRows.flatMap(([row, text]) => [h('dt', {html: icon(row[3], 'width="16" height="16"')}, row[0]), h('dd', {}, text, ' ', chip(prov[row[1][0]] || prov[row[1][1]]))]))
          : legacy ? kv([['Nozzle (product setting)', isNum(s.filament.settings_extruder_temp) ? `${s.filament.settings_extruder_temp} °C` : '—'], ['Bed (product setting)', isNum(s.filament.settings_bed_temp) ? `${s.filament.settings_bed_temp} °C` : '—']])
            : h('p', {class: 'muted small'}, 'No specifications recorded for this product yet.'),
      p ? h('div', {class: 'sd-actions'}, h('button', {class: 'btn sm', type: 'button', onclick: e => lookup(e.currentTarget, s), html: icon('search') + 'Look up specifications'}),
        h('button', {class: 'btn sm', type: 'button', onclick: () => askAI(s), html: icon('spark') + 'Ask AI'})) : null,
      h('div', {id: 'sd-lookup'})));
    // Color & material
    grid.append(card('Color & material', 'drop', kv([
      ['Material', s.filament?.material || 'Unknown'],
      ['Color', colors.length ? h('span', {class: 'color-line'}, h('span', {class: 'swatch', style: colors.length > 1 ? `background:linear-gradient(90deg,${colors.join(',')})` : `background:${colors[0]}`}), flat.color_name || colors.join(' ')) : (flat.color_name || 'Unknown')],
      ['Diameter', isNum(s.filament?.diameter) ? `${s.filament.diameter} mm` : 'Unknown'],
      ['Density', isNum(s.filament?.density) ? `${s.filament.density} g/cm³` : 'Unknown'],
      flat.finish ? ['Finish', flat.finish] : null,
      ['Manufacturer', s.filament?.manufacturer || 'Unknown'],
      p?.filament?.article_number ? ['Article number', p.filament.article_number] : null,
      p?.barcodes?.length ? ['Barcode', p.barcodes.join(', ')] : null,
      flat.data_sheet_url ? ['Data sheet', h('a', {href: flat.data_sheet_url, target: '_blank', rel: 'noopener noreferrer nofollow'}, 'Open')] : null])));
    // Sources (what each value is based on)
    grid.append(sourcesCard(p));
    // RFID & label
    const qr = h('div', {class: 'sd-qr', title: `${qrPrefix}${s.id}`});
    try { if (window.printportQR) qr.append(window.printportQR(`${qrPrefix}${s.id}`)); } catch { /* ZXing not loaded */ }
    grid.append(h('article', {class: 'card sd-label'}, h('div', {class: 'card-head'}, h('h2', {}, 'RFID & label')),
      h('div', {class: 'sd-label-row'}, kv([['Spool ID', `#${s.id}`], ['Label code', h('span', {class: 'mono'}, `${qrPrefix}${s.id}`)], ['RFID tag', 'No tag recorded']]), qr,
        h('div', {class: 'sd-actions col'}, h('a', {class: 'btn primary sm', href: `#/labels/spool/${s.id}`, html: icon('printer') + 'Print label'}), h('button', {class: 'btn sm', type: 'button', onclick: () => setTab('tags')}, 'Tags')))));
    // Profiles summary
    grid.append(card('Printer profiles', 'profiles', profileList(p, 3), h('div', {class: 'sd-actions'}, h('a', {class: 'btn sm', href: `#/profiles/new/${s.filament?.id || ''}`, html: icon('plus') + 'Add profile'}),
      h('a', {class: 'btn sm primary', href: `#/profiles/ai/filament/s${s.id}`, html: icon('spark') + 'Create with AI'}))));
    // Usage
    grid.append(h('article', {class: 'card sd-usage'}, h('div', {class: 'card-head'}, h('h2', {}, 'Usage history'), h('span', {class: 'grow'}), h('button', {class: 'btn sm ghost', type: 'button', onclick: () => setTab('usage')}, 'All')), historyList(5)));
    panel.append(grid);
  }

  function photoCard(s, p, summary) {
    const images = p?.images || [];
    const spoolImages = images.filter(i => i.spool_id === s.id && i.kind === 'spool_photo');
    const productImages = images.filter(i => i.kind !== 'spool_photo');
    const all = [...spoolImages, ...productImages];
    let current = 0;
    const stage = h('div', {class: 'sd-stage'});
    const caption = h('p', {class: 'small faint sd-caption'});
    const thumbs = h('div', {class: 'sd-thumbs'});
    const KIND = {spool_photo: 'Photo of this spool', product: 'Product photo', label_photo: 'Label photo'};
    const draw = () => {
      if (!all.length) {
        stage.replaceChildren(h('span', {html: spoolSVG({colors: spoolColors(s), fill: fillOf(s), title: 'Representative spool'})}).firstChild);
        caption.textContent = 'Representative render tinted from the recorded color, not a photo.';
      } else {
        const img = all[current];
        stage.replaceChildren(h('img', {src: img.url, alt: KIND[img.kind] || 'Photo', loading: 'lazy'}));
        caption.textContent = `${KIND[img.kind] || 'Photo'}${img.kind !== 'spool_photo' ? ' · shared by every spool of this product' : ''}`;
      }
      thumbs.replaceChildren(...all.map((img, i) => h('button', {type: 'button', class: 'sd-thumb', 'aria-pressed': String(i === current), 'aria-label': `Show photo ${i + 1}`, onclick: () => { current = i; draw(); }}, h('img', {src: img.url, alt: ''}))));
    };
    draw();
    const status = h('p', {class: 'small status-line', role: 'status'});
    const file = h('input', {type: 'file', accept: 'image/jpeg,image/png,image/webp,image/heic,image/heif,.heic,.heif,.jpg,.jpeg,.png,.webp', hidden: true});
    const target = h('select', {class: 'input sd-target', 'aria-label': 'Photo belongs to'}, h('option', {value: 'spool'}, 'This spool'), h('option', {value: 'product'}, 'The product'));
    file.addEventListener('change', async () => {
      const owner = state;
      const f = file.files?.[0]; file.value = '';
      if (!f) return;
      if (!(/^image\/(png|jpeg|webp|heic|heif)$/i.test(f.type) || /\.(heic|heif|hif|jpe?g|png|webp)$/i.test(f.name || '')) || f.size > 12 * 1024 * 1024) { status.textContent = 'Use a JPEG, PNG, WebP, HEIC or HEIF photo under 12 MB.'; return; }
      status.textContent = 'Uploading…';
      try {
        const up = await fetch('/api/uploads', {method: 'POST', headers: {'Content-Type': f.type || 'application/octet-stream', 'X-Printport-Request': '1'}, body: f});
        const body = await up.json().catch(() => ({}));
        if (!up.ok) throw new Error(body.detail || 'Upload failed');
        const url = target.value === 'spool' ? `/api/inventory/spool/${s.id}/images` : `/api/inventory/product/${s.filament.id}/images`;
        await json('POST', url, {image: body.id});
        status.textContent = 'Photo added. Location data was removed from the file.';
        const shown = await loadProduct(s.filament.id, owner); await refresh(s.id); if (shown) render();
      } catch (e) { status.textContent = `Not added: ${e.message}`; }
    });
    const remove = h('button', {class: 'btn sm ghost', type: 'button', hidden: !all.length, onclick: async () => {
      const img = all[current]; if (!img) return;
      if (!confirm(img.kind === 'spool_photo' ? 'Remove this photo from the spool?' : 'Remove this photo from the product? It is shared by every spool of the product.')) return;
      const owner = state;
      try { await json('DELETE', `/api/inventory/images/${img.id}`); const shown = await loadProduct(s.filament.id, owner); await refresh(s.id); if (shown) render(); }
      catch (e) { status.textContent = `Not removed: ${e.message}`; }
    }}, 'Remove');
    const canEdit = writesEnabled() && s.filament?.id;
    return h('article', {class: 'card sd-hero'}, h('div', {class: 'sd-photo'}, stage, thumbs, caption,
      canEdit ? h('div', {class: 'sd-actions'}, target, h('button', {class: 'btn sm', type: 'button', onclick: () => file.click(), html: icon('camera') + 'Add photo'}), remove, file) : null, status), summary);
  }

  function sourcesCard(p) {
    if (!p) return card('Specification sources', 'info', h('p', {class: 'small muted'}, 'Loading…'));
    const prov = p.spec?.provenance || {}, locks = new Set(p.spec?.locks || []);
    const groups = {};
    for (const [field, src] of Object.entries(prov)) (groups[src.source] ||= {src, fields: []}).fields.push(field);
    const items = Object.values(groups).map(({src, fields}) => h('li', {},
      h('strong', {}, SOURCE_LABEL[src.source] || src.source),
      src.model || src.confidence ? h('span', {class: 'small faint'}, [src.model ? ` · read by ${src.model}` : '', src.confidence ? ` · confidence ${src.confidence}` : ''].join('')) : null,
      h('div', {class: 'small muted'}, fieldNames(fields)),
      src.url ? h('a', {class: 'small', href: src.url, target: '_blank', rel: 'noopener noreferrer nofollow'}, new URL(src.url).hostname) : null));
    return card('Specification sources', 'info',
      items.length ? h('ul', {class: 'src-list'}, items) : h('p', {class: 'small muted'}, 'No sourced specifications yet. Look them up, or enter them under Edit.'),
      locks.size ? h('p', {class: 'small faint', style: 'margin-top:8px'}, `Locked against imports: ${fieldNames([...locks])}`) : null,
      h('p', {class: 'small faint', style: 'margin-top:8px'}, 'Values read by AI are proposals you confirmed; they are not verified by the manufacturer unless the source is a data sheet or catalog.'));
  }

  function profileList(p, max) {
    const list = p?.profiles || [];
    if (!list.length) return h('p', {class: 'small muted'}, 'No printer profiles for this product yet.');
    return h('ul', {class: 'profile-mini'}, list.slice(0, max).map(pr => h('li', {}, h('a', {href: `#/profiles/p/${pr.id}`}, pr.name), h('span', {class: 'small faint'}, ` · ${[pr.printer_model, pr.nozzle].filter(Boolean).join(' · ') || 'any printer'} · ${pr.state}`))));
  }

  function historyList(max) {
    const items = state.history?.items || [];
    if (!state.history) return h('p', {class: 'small muted'}, 'Loading…');
    if (!items.length) return h('p', {class: 'small muted'}, 'No usage or changes recorded for this spool yet. Printport does not deduct filament automatically.');
    return h('table', {class: 'spool-table compact'}, h('thead', {}, h('tr', {}, ['When', 'What', 'Amount', 'By'].map(t => h('th', {scope: 'col'}, t)))),
      h('tbody', {}, items.slice(0, max).map(i => h('tr', {}, h('td', {}, dateText(i.at)), h('td', {}, i.text), h('td', {}, isNum(i.weight_g) ? fmtG(i.weight_g) : '—'), h('td', {class: 'small faint'}, i.actor || '—')))));
  }

  /* ---- Ask AI: catalogs, then the manufacturer page, then AI recall for what is still missing ---- */
  function askAI(s) {
    if (!window.PrintportAskAI) return;
    const spec = state.product?.spec || {}, flat = flatSpec(spec), prov = spec.provenance || {};
    const f = s.filament || {};
    const current = {...flat, density: f.density ?? null, diameter: f.diameter ?? null, weight: f.weight ?? null, spool_weight: f.spool_weight ?? null};
    const shared = state.product?.spool_ids?.length || 1;
    window.PrintportAskAI.open({
      title: `Ask AI about ${[f.manufacturer, f.name].filter(Boolean).join(' ') || 'this product'}`,
      product: {manufacturer: f.manufacturer, name: f.name, material: f.material, color_name: flat.color_name || null,
        color_hex: spoolColors(s)[0] || null, diameter: f.diameter ?? null, net_weight: f.weight ?? null, product_url: flat.product_url || null},
      current, locked: spec.locks || [], manual: Object.keys(prov).filter(k => prov[k]?.source === 'manual'),
      applyLabel: shared > 1 ? `Save to the product (${shared} spools)` : 'Save selected',
      onApply: async items => {
        const owner = state;
        const expected = {};
        for (const it of items) if (['density', 'diameter', 'weight', 'spool_weight'].includes(it.key)) expected[it.key] = f[it.key] ?? null;
        const r = await json('POST', `/api/inventory/product/${f.id}/research/apply`, {
          items: items.map(({key, value, edited, source}) => ({key, value, edited, source: Object.fromEntries(Object.entries(source).filter(([, v]) => v))})),
          expected, overwrite_manual: items.filter(i => i.overwrite).map(i => i.key)});
        if (await loadProduct(f.id, owner)) render();
        if (r.applied.some(k => ['density', 'diameter', 'weight', 'spool_weight'].includes(k))) await refresh(s.id);
        const skipped = Object.entries(r.skipped || {});
        return `Saved ${r.applied.length} value${r.applied.length === 1 ? '' : 's'}${skipped.length ? `; kept ${skipped.length} (${skipped.map(([k, why]) => `${k}: ${why}`).join(', ')})` : ''}.`;
      }});
  }

  /* ---- specification lookup with an explicit diff ---- */
  async function lookup(button, s) {
    const out = $('sd-lookup');
    const flat = flatSpec(state.product?.spec);
    button.disabled = true; out.replaceChildren(h('p', {class: 'small muted'}, 'Searching the Open Filament Database and SpoolmanDB…'));
    try {
      const res = await json('POST', '/api/catalog/specs', {manufacturer: s.filament?.manufacturer, name: s.filament?.name, material: s.filament?.material,
        color_hex: spoolColors(s)[0] || null, color_name: flat.color_name, net_weight: nominal(s), diameter: s.filament?.diameter});
      const cands = res.candidates || [];
      if (!cands.length) { out.replaceChildren(h('p', {class: 'small muted'}, res.status?.open_filament_database === 'unavailable' ? 'The Open Filament Database is unavailable right now. Try again later.' : 'No published specifications found for this product.')); return; }
      out.replaceChildren(res.ambiguous ? h('div', {class: 'notice warn', style: 'margin-top:8px'}, h('span', {}, 'Several products match about equally well. Compare brand, colour and weight with your spool before choosing.')) : h('span'),
        h('p', {class: 'small muted', style: 'margin-top:8px'}, 'Choose the product that matches yours:'),
        h('div', {class: 'choice-list'}, cands.slice(0, 4).map(c => h('button', {type: 'button', class: 'choice', onclick: () => diff(out, s, c)},
          h('span', {class: 'swatch' + (c.color ? '' : ' unknown'), style: c.color ? `background:#${c.color}` : null}),
          h('span', {}, h('strong', {}, `${c.manufacturer} ${c.name}`), h('span', {class: 'small muted'}, ` · ${c.color_name || ''} · ${c.material}`))))),
        h('p', {class: 'small faint', style: 'margin-top:6px'}, res.candidates[0]?.attribution || ''));
    } catch (e) { out.replaceChildren(h('p', {class: 'small muted'}, `Lookup failed: ${e.message}`)); }
    finally { button.disabled = false; }
  }
  function diff(out, s, c) {
    const flat = flatSpec(state.product?.spec), locks = new Set(state.product?.spec?.locks || []);
    const prov = state.product?.spec?.provenance || {};
    const manual = k => prov[k]?.source === 'manual' && flat[k] != null;
    const proposed = {...(c.specs || {})};
    if (c.color_name && !flat.color_name) proposed.color_name = c.color_name;
    const rows = Object.entries(proposed).filter(([k, v]) => k in SPEC_LABELS && v !== null && String(v) !== String(flat[k] ?? ''));
    if (!rows.length) { out.replaceChildren(h('p', {class: 'small muted'}, 'This product already has every value that source publishes.')); return; }
    const table = h('table', {class: 'spool-table compact diff'}, h('thead', {}, h('tr', {}, ['', 'Field', 'Current', 'Proposed'].map(t => h('th', {scope: 'col'}, t)))),
      h('tbody', {}, rows.map(([k, v]) => h('tr', {}, h('td', {}, h('input', {type: 'checkbox', 'data-key': k, checked: !locks.has(k) && (flat[k] == null), disabled: locks.has(k), 'aria-label': `Apply ${SPEC_LABELS[k]}`})),
        h('td', {}, SPEC_LABELS[k], locks.has(k) ? h('span', {class: 'faint small'}, ' (locked)') : manual(k) ? h('span', {class: 'faint small'}, ' (entered by you)') : null), h('td', {}, specValue(k, flat[k]) ?? '—'), h('td', {}, specValue(k, v))))));
    const status = h('p', {class: 'small status-line', role: 'status'});
    const apply = h('button', {class: 'btn primary sm', type: 'button', onclick: async () => {
      const values = {};
      for (const box of table.querySelectorAll('input:checked')) values[box.dataset.key] = proposed[box.dataset.key];
      if (!Object.keys(values).length) { status.textContent = 'Select at least one value.'; return; }
      const shared = state.product?.spool_ids?.length || 1;
      if (shared > 1 && !confirm(`These product specifications apply to all ${shared} spools of this product. Apply?`)) return;
      apply.disabled = true;
      const owner = state;
      try {
        await json('PUT', `/api/inventory/product/${s.filament.id}/spec`, {mode: 'replace', values, overwrite_manual: Object.keys(values).filter(manual), source: {source: c.provenance === 'Open Filament Database' ? 'open-filament-database' : 'spoolmandb', url: c.source_url, ref: String(c.variant_id || c.source_id || '').slice(0, 64)}});
        if (await loadProduct(s.filament.id, owner)) render();
      } catch (e) { status.textContent = `Not applied: ${e.message}`; apply.disabled = false; }
    }}, 'Apply selected');
    out.replaceChildren(h('p', {class: 'small', style: 'margin-top:8px'}, h('strong', {}, `${c.manufacturer} ${c.name} · ${c.color_name || ''}`), h('span', {class: 'faint'}, ` — ${c.attribution || c.provenance}`)), table,
      h('div', {class: 'sd-actions'}, apply, h('button', {class: 'btn sm ghost', type: 'button', onclick: () => out.replaceChildren()}, 'Cancel')), status);
  }

  /* ---- edit ---- */
  function edit(panel, s) {
    const spoolBox = h('div');
    const shared = state.product?.spool_ids?.length || 1;
    renderSpoolEditor(spoolBox, s.id, {sameFilamentCount: shared, onSaved: async () => { await refresh(s.id); }});
    panel.append(h('div', {class: 'detail-edit'}, h('article', {class: 'card'}, spoolBox), specEditor(s, shared)));
  }
  function specEditor(s, shared) {
    const p = state.product;
    if (!p || p.error) return h('article', {class: 'card'}, h('p', {class: 'muted'}, p?.error ? `Specifications unavailable: ${p.error}` : 'Loading…'));
    const flat = flatSpec(p.spec), locks = new Set(p.spec?.locks || []), prov = p.spec?.provenance || {};
    const fields = [...(p.fields || []).map(f => f.key), 'color_name', 'finish', 'product_url'];
    const order = ['color_name', 'finish', 'nozzle_temp_min', 'nozzle_temp_max', 'bed_temp_min', 'bed_temp_max', 'chamber_temp', 'print_speed_min', 'print_speed_max',
      'max_volumetric_speed', 'fan_min', 'fan_max', 'drying_temp', 'drying_hours', 'min_nozzle_diameter', 'enclosure', 'shore_hardness', 'product_url', 'data_sheet_url', 'safety_sheet_url']
      .filter(k => fields.includes(k));
    const meta = Object.fromEntries((p.fields || []).map(f => [f.key, f]));
    const grid = h('div', {class: 'grid-2 edit-grid spec-edit'}, order.map(k => {
      const m = meta[k] || {kind: 'text'};
      const id = 'sp-' + k;
      const input = m.kind === 'enum' ? h('select', {class: 'input', id}, h('option', {value: ''}, 'Not set'), (m.options || []).map(o => h('option', {value: o}, ENCLOSURE[o] || o)))
        : h('input', {class: 'input', id, type: m.kind === 'num' ? 'number' : m.kind === 'url' ? 'url' : 'text', min: m.min ?? null, max: m.max ?? null, step: m.kind === 'num' ? 'any' : null, autocomplete: 'off', placeholder: m.kind === 'url' ? 'https://' : 'Not set'});
      input.value = flat[k] ?? '';
      return h('div', {class: 'field'}, h('label', {for: id}, SPEC_LABELS[k] || k, ' ', chip(prov[k])), input,
        h('label', {class: 'lock small'}, h('input', {type: 'checkbox', 'data-lock': k, checked: locks.has(k)}), ' Lock against imports'));
    }));
    const status = h('p', {class: 'status-line', role: 'status'});
    const save = h('button', {class: 'btn primary sm', type: 'button', onclick: async () => {
      const values = {};
      for (const k of order) {
        const raw = $('sp-' + k).value.trim(); const m = meta[k] || {kind: 'text'};
        const v = raw === '' ? null : m.kind === 'num' ? Number(raw) : raw;
        if (m.kind === 'num' && v !== null && !Number.isFinite(v)) { status.textContent = `Check ${SPEC_LABELS[k]}`; return; }
        if (String(v ?? '') !== String(flat[k] ?? '')) values[k] = v;
      }
      const newLocks = [...grid.querySelectorAll('[data-lock]:checked')].map(b => b.dataset.lock);
      const locksChanged = newLocks.sort().join() !== [...locks].sort().join();
      if (!Object.keys(values).length && !locksChanged) { status.textContent = 'No changes to save.'; return; }
      if (shared > 1 && Object.keys(values).length && !confirm(`Product specifications apply to all ${shared} spools of this product. Save?`)) return;
      save.disabled = true; status.textContent = 'Saving…';
      const owner = state;   // captured before the save: a late answer goes to this spool, not the one shown by then
      try { await json('PUT', `/api/inventory/product/${s.filament.id}/spec`, {values, locks: newLocks}); status.textContent = 'Saved.'; if (await loadProduct(s.filament.id, owner)) render(); }
      catch (e) { status.textContent = `Not saved: ${e.message}`; save.disabled = false; }
    }}, 'Save specifications');
    return h('article', {class: 'card'}, h('h3', {class: 'edit-h'}, 'Product specifications'),
      shared > 1 ? h('p', {class: 'small faint'}, `Shared by ${shared} spools of this product.`) : null,
      h('p', {class: 'small faint'}, 'Manufacturer ranges for the product, not printer-specific settings or calibration results. Your edits are recorded as manual; locked values are never replaced by lookups.'),
      grid, h('div', {class: 'edit-actions'}, save), status);
  }

  /* ---- other tabs ---- */
  function profiles(panel, s) {
    panel.append(h('article', {class: 'card'}, h('div', {class: 'card-head'}, h('h2', {}, 'Printer profiles')), profileList(state.product, 50),
      h('p', {class: 'small faint', style: 'margin-top:8px'}, 'Profiles are printer-specific settings for this product, kept separate from the manufacturer specifications. Printport never applies them to a printer.'),
      h('div', {class: 'sd-actions'}, h('a', {class: 'btn sm', href: `#/profiles/new/${s.filament?.id || ''}`, html: icon('plus') + 'Add profile'}),
      h('a', {class: 'btn sm primary', href: `#/profiles/ai/filament/s${s.id}`, html: icon('spark') + 'Create with AI'}))));
  }
  function usage(panel) {
    panel.append(h('article', {class: 'card'}, h('div', {class: 'card-head'}, h('h2', {}, 'Usage and change history')), historyList(200),
      h('p', {class: 'small faint', style: 'margin-top:8px'}, 'Usage comes from recorded usage events (proposed, applied or reversed) and manual corrections. Event times are when Printport recorded them, not necessarily when a print ran.')));
  }
  function tags(panel, s) {
    const slot = (ctx.getDashboard()?.slots || []).find(x => x.spool_id === s.id);
    panel.append(h('article', {class: 'card'}, h('div', {class: 'card-head'}, h('h2', {}, 'RFID & labels')),
      kv([['Label code', h('span', {class: 'mono'}, `${qrPrefix}${s.id}`)], ['Tag', slot?.rfid ? `Tag data reported in slot ${slot.label}` : 'No tag recorded']]),
      h('a', {class: 'btn sm', style: 'margin-top:10px', href: `#/labels/spool/${s.id}`, html: icon('printer') + 'Print or reprint label'}),
      h('p', {class: 'small faint', style: 'margin-top:8px'}, 'Reprinting never creates a new spool. Associate an existing RFID/NFC tag under Labels → RFID / NFC; writing to tags stays disabled.')));
  }

  /* ---- actions ---- */
  async function duplicate() {
    const s = getSpool(state.id);
    if (!s?.filament?.id) return;
    if (!writesEnabled()) { alert('Inventory editing is not available.'); return; }
    if (!confirm(`Create a new physical spool of "${s.filament.name}"? It gets its own spool ID and label. Location, price and weights are copied; remaining is set to the full initial weight.`)) return;
    const spool = {};
    for (const k of ['location', 'price', 'initial_weight', 'spool_weight']) if (s[k] !== null && s[k] !== undefined && s[k] !== '') spool[k] = s[k];
    const request_id = (crypto.randomUUID ? crypto.randomUUID() : String(Date.now()) + Math.random().toString(16).slice(2)).replace(/[^A-Za-z0-9-]/g, '');
    try {
      const res = await json('POST', '/api/inventory/register', {request_id, quantity: 1, filament: {existing_id: s.filament.id}, spool});
      await refresh();
      location.hash = `#/inventory/spool/${res.spool_ids[0]}`;
    } catch (e) { alert(`Not duplicated: ${e.message}`); }
  }

  return {show, current: () => state.id, rerender: () => state.id && render()};
}
