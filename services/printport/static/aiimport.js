// AI Import page: start an import (photo, label, link) in the Add Spool wizard, see recent
// identifications, and test a provider (#/ai/test) with a sample photo or product page:
// the result, the time it took, the model used and the extracted specifications.
// The test bench never writes to the inventory.
export function initAIImport({$, h, icon, isNum, spoolSVG}) {
  const W = {'Content-Type': 'application/json', 'X-Printport-Request': '1'};
  const root = () => $('ai-app');
  const st = {providers: [], images: [], running: false, result: null, url: '', mode: 'photo', provider: null,
    compare: false, selected: [], product: {manufacturer: '', name: '', material: '', color_name: ''}, aiSpecs: null};
  const SPEC = {nozzle_temp_min: 'Nozzle min', nozzle_temp_max: 'Nozzle max', bed_temp_min: 'Bed min', bed_temp_max: 'Bed max', density_g_cm3: 'Density',
    diameter_mm: 'Diameter', net_weight_g: 'Net weight', spool_weight_g: 'Empty spool', drying_temp_c: 'Drying temp.', drying_hours: 'Drying time', max_volumetric_speed_mm3_s: 'Max. flow'};
  const SUNIT = {nozzle_temp_min: ' °C', nozzle_temp_max: ' °C', bed_temp_min: ' °C', bed_temp_max: ' °C', density_g_cm3: ' g/cm³', diameter_mm: ' mm', net_weight_g: ' g',
    spool_weight_g: ' g', drying_temp_c: ' °C', drying_hours: ' h', max_volumetric_speed_mm3_s: ' mm³/s'};
  const BILL = {local: 'local · free', subscription: 'subscription', api: 'billed per request', unknown: 'billing unknown'};
  const json = async (method, url, body) => {
    const r = await fetch(url, {method, credentials: 'same-origin', headers: W, body: body === undefined ? undefined : JSON.stringify(body)});
    const d = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(typeof d.detail === 'string' ? d.detail : `Request failed (${r.status})`);
    return d;
  };
  const FIELD = {manufacturer: 'Manufacturer', name: 'Product', material: 'Material', color_name: 'Colour', color_hex: 'Colour code', diameter_mm: 'Diameter',
    net_weight_g: 'Net weight', spool_weight_g: 'Empty spool', nozzle_temp_min: 'Nozzle min', nozzle_temp_max: 'Nozzle max', bed_temp_min: 'Bed min', bed_temp_max: 'Bed max', barcode: 'Barcode'};
  const UNIT = {diameter_mm: ' mm', net_weight_g: ' g', spool_weight_g: ' g', nozzle_temp_min: ' °C', nozzle_temp_max: ' °C', bed_temp_min: ' °C', bed_temp_max: ' °C'};

  async function show(rest) {
    try { st.providers = (await json('GET', '/api/ai/providers')).providers.filter(p => p.enabled); } catch { st.providers = []; }
    if (!st.provider || !st.providers.some(p => p.id === st.provider)) st.provider = (st.providers.find(p => p.vision_model) || st.providers[0])?.id || null;
    if (rest[0] === 'test') renderBench(); else renderHome();
  }

  // -- History: identification, research, provider tests and registrations are kept apart -------------
  const HIST = [['identification', 'Identifications'], ['research', 'Research'], ['tests', 'Provider tests'], ['registration', 'Registrations']];
  const when = t => new Date(t * 1000).toLocaleString();
  const secs = ms => isNum(ms) ? `${(ms / 1000).toFixed(1)} s` : null;
  const productLine = p => [p.manufacturer, p.name].filter(Boolean).join(' ');
  const swatch = p => h('span', {class: 'swatch' + (p.color_hex ? '' : ' unknown'), style: p.color_hex ? `background:${p.color_hex}` : null, 'aria-hidden': 'true'});
  const spoolLinks = (ids, existing) => ids.map((id, i) => [i ? ', ' : '', existing && !existing.includes(id)
    ? h('span', {title: 'This spool is no longer in the inventory'}, `Spool #${id} (removed)`)
    : h('a', {href: `#/inventory/spool/${id}`}, `Spool #${id}`)]).flat();
  const IDSTATE = {
    registered: ['ok', 'Registered'], inferred: ['', 'Probably registered (inferred)'], ambiguous: ['', 'Unclear · several possible registrations'],
    accepted_unlinked: ['', 'Accepted · no registration recorded'], not_registered: ['plain', 'Not registered'], rejected: ['plain', 'Rejected']};
  function histRow(cat, it) {
    if (cat === 'identification') {
      const p = it.product, reg = it.registration, [cls, label] = IDSTATE[it.state] || ['plain', it.state];
      return h('li', {},
        swatch(p),
        h('span', {class: 'grow'},
          h('strong', {}, productLine(p) || (it.is_filament === false ? 'Not filament' : 'Not identified')),
          h('small', {class: 'muted'}, [p.material, p.color_name || p.color_hex].filter(Boolean).join(' · ') || null),
          h('small', {class: 'muted'}, [it.kind === 'url' ? 'Product link' : 'Photo', it.model || 'no AI (page data)', secs(it.elapsed_ms), when(it.created_at)].filter(Boolean).join(' · ')),
          reg?.basis === 'recorded' ? h('small', {}, 'Registered as ', ...spoolLinks(reg.spool_ids, reg.existing_spool_ids), reg.product_name ? ` · ${reg.product_name}` : '') : null,
          reg?.basis === 'inferred' ? h('small', {}, 'Probably ', ...spoolLinks(reg.spool_ids, reg.existing_spool_ids), reg.product_name ? ` · ${reg.product_name}` : '',
            h('span', {class: 'faint'}, ` — inferred, not recorded: the same user saved this spool ${reg.gap_s} s before accepting the result, and no other identification matches it.`)) : null,
          reg?.basis === 'ambiguous' ? h('small', {class: 'faint'}, `Not linked: ${reg.candidates.length > 1 ? `${reg.candidates.length} registrations` : 'a registration shared with another identification'} happened just before acceptance (${reg.candidates.map(c => c.spool_ids.map(i => '#' + i).join(', ')).join('; ')}), so which spool came from it is unknown.`) : null),
        h('span', {class: 'pill ' + cls}, label));
    }
    if (cat === 'research') {
      const p = it.product;
      return h('li', {}, swatch(p),
        h('span', {class: 'grow'}, h('strong', {}, productLine(p) || 'Unknown product'),
          h('small', {class: 'muted'}, [p.material, p.color_name].filter(Boolean).join(' · ') || null),
          h('small', {class: 'muted'}, [it.source, it.model, secs(it.elapsed_ms), when(it.created_at)].filter(Boolean).join(' · '))),
        h('span', {class: 'pill ' + (it.fields_found ? 'ok' : 'plain')}, it.fields_found ? `${it.fields_found} values found` : 'Nothing found'));
    }
    if (cat === 'tests') {
      return h('li', {}, h('span', {class: 'grow'}, h('strong', {}, `${it.type}${it.provider ? ': ' + it.provider : ''}`),
          h('small', {class: 'muted'}, [it.detail, when(it.at)].filter(Boolean).join(' · '))),
        h('span', {class: 'pill ' + (it.ok === true ? 'ok' : it.ok === false ? 'bad' : 'plain')}, it.ok === true ? 'Passed' : it.ok === false ? 'Failed' : 'Outcome unknown'));
    }
    const p = it.product, done = it.status === 'complete';
    return h('li', {}, swatch(p),
      h('span', {class: 'grow'}, h('strong', {}, productLine(p) || it.label || (it.existing_product ? 'Existing product' : 'Unnamed product')),
        h('small', {class: 'muted'}, [p.material, `${it.quantity || it.spool_ids.length} spool${(it.quantity || it.spool_ids.length) === 1 ? '' : 's'}`, when(it.created_at)].filter(Boolean).join(' · ')),
        it.spool_ids.length ? h('small', {}, ...spoolLinks(it.spool_ids, it.existing_spool_ids), it.filament_id ? ` · product #${it.filament_id}` : '') : null,
        h('small', {class: 'faint'}, it.ai_link === 'recorded' ? 'From an AI identification (recorded)' : it.ai_link === 'inferred' ? 'Probably from an AI identification (inferred from timing, not recorded)' : 'No AI identification recorded')),
      h('span', {class: 'pill ' + (done ? 'ok' : 'plain')}, done ? 'Saved' : it.status === 'failed' ? 'Failed · nothing saved' : 'Incomplete'));
  }
  function historyCard() {
    const list = h('ul', {class: 'ai-results'}, h('li', {class: 'small muted'}, 'Loading…'));
    const note = h('p', {class: 'small faint'});
    const NOTE = {
      identification: 'What the AI read from a photo or product link. “Registered” only when a spool was actually saved from it.',
      research: 'Specification lookups for a product (manufacturer pages, catalogs or the AI’s own recall).',
      tests: 'Connection tests, photo tests and comparisons from the provider test bench. Nothing is saved to the inventory.',
      registration: 'Spools added through Add Spool, with or without AI.'};
    const tabs = h('div', {class: 'seg hist-seg', role: 'radiogroup', 'aria-label': 'History'});
    async function load(cat) {
      st.histCat = cat;
      tabs.replaceChildren(...HIST.map(([k, t]) => h('button', {type: 'button', role: 'radio', 'aria-pressed': String(k === cat), onclick: () => load(k)}, t)));
      note.textContent = NOTE[cat];
      list.replaceChildren(h('li', {class: 'small muted'}, 'Loading…'));
      try {
        const items = (await json('GET', `/api/ai/activity?category=${cat}&limit=30`)).items;
        if (st.histCat !== cat) return;
        list.replaceChildren(...(items.length ? items.map(it => histRow(cat, it)) : [h('li', {class: 'small muted'}, 'Nothing yet.')]));
      } catch (e) { list.replaceChildren(h('li', {class: 'small bad-text'}, `History unavailable: ${e.message}`)); }
    }
    load(st.histCat || 'identification');
    return h('article', {class: 'card'}, h('div', {class: 'card-head'}, h('h2', {}, 'History')), tabs, note, list);
  }

  async function renderHome() {
    const ready = st.providers.some(p => p.vision_model);
    const method = (ic, title, text, m) => h('button', {type: 'button', class: 'card ai-method', onclick: () => window.printportWizard?.open(m), disabled: m === 'ai' && !ready},
      h('span', {class: 'am-ico', html: icon(ic, 'viewBox="0 0 64 64"')}), h('strong', {}, title), h('span', {class: 'small muted'}, text));
    root().replaceChildren(...[
      !ready ? h('div', {class: 'notice warn'}, h('span', {html: icon('alert')}), h('span', {}, 'No AI provider with a vision model is set up. ', h('a', {href: '#/settings/ai'}, 'Add one in Settings → AI providers'), '. Product links still work without AI (structured page data).')) : null,
      h('div', {class: 'ai-methods'},
        method('ai', 'Photograph a spool', 'Take or upload photos of the spool, box or label. The AI reads the product; you review everything before it is saved.', 'ai'),
        method('scan', 'Scan a code', 'Barcode, QR code or an existing Printport/Spoolman label.', 'scan'),
        method('manual', 'Manual entry', 'Search the catalogs or type the details yourself.', 'manual')),
      h('div', {class: 'ai-two'},
        historyCard(),
        h('article', {class: 'card'}, h('div', {class: 'card-head'}, h('h2', {}, 'Providers')),
          st.providers.length ? h('dl', {class: 'kv'}, st.providers.flatMap(p => [h('dt', {}, p.name), h('dd', {}, `${p.vision_model || 'no vision model'}${p.last_test ? (p.last_test.ok ? ' · test passed' : ' · test failed') : ''}`)])) : h('p', {class: 'small muted'}, 'None configured.'),
          h('div', {class: 'sd-actions'}, h('a', {class: 'btn sm primary', href: '#/ai/test'}, 'Test a provider with a photo'), h('a', {class: 'btn sm', href: '#/settings/ai'}, 'Provider settings')),
          h('p', {class: 'small faint', style: 'margin-top:8px'}, 'Photos are sent only to the provider you choose. AI output is a suggestion: it never overwrites values you entered or calibrated.')))].filter(Boolean));
  }

  function renderBench() {
    const r = st.result;
    const modelOf = p => st.mode === 'photo' ? p.vision_model || 'no vision model' : p.model || p.vision_model || 'no model';
    const provSel = st.compare
      ? h('fieldset', {class: 'bench-compare-pick'}, h('legend', {class: 'small muted'}, 'Compare 2 to 4 providers (same input to each)'),
          ...st.providers.map(p => h('label', {class: 'small', style: 'display:block'}, Object.assign(h('input', {type: 'checkbox', onchange: e => {
            st.selected = e.target.checked ? [...st.selected, p.id].slice(-4) : st.selected.filter(x => x !== p.id); renderBench(); }}), {checked: st.selected.includes(p.id)}),
            ` ${p.name} · ${modelOf(p)} · ${BILL[p.billing] || ''}`)))
      : h('select', {class: 'input', id: 'bench-provider', onchange: e => { st.provider = e.target.value; }},
          st.providers.length ? st.providers.map(p => h('option', {value: p.id, selected: p.id === st.provider}, `${p.name} · ${modelOf(p)}`)) : h('option', {value: ''}, 'No provider configured'));
    const cmpToggle = h('label', {class: 'small', style: 'display:inline-flex;gap:6px;margin-top:6px'}, Object.assign(h('input', {type: 'checkbox', onchange: e => { st.compare = e.target.checked; st.result = null; renderBench(); }}), {checked: st.compare}), 'Compare providers side by side');
    const modeSeg = h('div', {class: 'seg', role: 'radiogroup', 'aria-label': 'Input'}, [['photo', 'Photos'], ['url', 'Product link'], ['specs', 'Specifications']].map(([m, t]) =>
      h('button', {type: 'button', role: 'radio', 'aria-pressed': String(st.mode === m), 'aria-checked': String(st.mode === m), onclick: () => { st.mode = m; renderBench(); }}, t)));
    const file = h('input', {type: 'file', accept: 'image/jpeg,image/png,image/webp,image/heic,image/heif,.heic,.heif,.jpg,.jpeg,.png,.webp', multiple: true, hidden: true, onchange: e => addFiles(e.target)});
    const input = st.mode === 'photo'
      ? h('div', {}, h('div', {class: 'bench-thumbs'}, st.images.map((im, i) => h('figure', {}, h('img', {src: im.preview, alt: `Sample ${i + 1}`}), h('button', {class: 'icon-btn', type: 'button', 'aria-label': 'Remove', html: icon('x'), onclick: () => { st.images.splice(i, 1); renderBench(); }}))),
          h('label', {class: 'bench-add'}, h('span', {html: icon('camera')}), h('span', {}, st.images.length ? 'Add another' : 'Choose photos'), file)),
          h('p', {class: 'small faint'}, 'Up to 6 photos: spool, box, label. Metadata is removed before anything is sent.'))
      : st.mode === 'url' ? h('div', {class: 'field'}, h('label', {for: 'bench-url'}, 'Product page (https)'), h('input', {class: 'input', id: 'bench-url', type: 'url', value: st.url, placeholder: 'https://…', oninput: e => { st.url = e.target.value; }}))
      : h('div', {class: 'grid-2'}, [['manufacturer', 'Manufacturer', 'e.g. ELEGOO'], ['name', 'Product line', 'e.g. PLA+'], ['material', 'Material', 'PLA'], ['color_name', 'Colour', 'optional']].map(([k, label, ph]) =>
          h('div', {class: 'field'}, h('label', {for: `bench-${k}`}, label), h('input', {class: 'input', id: `bench-${k}`, value: st.product[k], placeholder: ph, oninput: e => { st.product[k] = e.target.value; }}))));
    const ready = st.compare ? st.selected.length >= 2 : !!st.provider;
    const run = h('button', {class: 'btn primary', type: 'button', disabled: st.running || !ready, onclick: runTest, html: icon('spark') + (st.running ? 'Running…' : st.compare ? 'Compare' : st.mode === 'specs' ? 'Research specifications' : 'Run test')});
    const left = h('article', {class: 'card bench-input'}, h('div', {class: 'card-head'}, h('h2', {}, 'Provider test')),
      h('p', {class: 'small muted'}, 'Send a sample to one provider and inspect exactly what came back. Nothing is saved to your inventory.'),
      h('div', {class: 'field'}, h('label', {for: 'bench-provider'}, st.compare ? 'Providers' : 'Provider and model'), provSel, cmpToggle),
      st.compare && st.selected.some(id => ['api', 'unknown'].includes(st.providers.find(p => p.id === id)?.billing)) ? h('p', {class: 'small notice warn'}, 'A selected provider is billed per request; this comparison sends one request to it.') : null,
      h('div', {style: 'margin:12px 0'}, modeSeg), input,
      h('div', {class: 'sd-actions'}, run, h('a', {class: 'btn ghost', href: '#/ai'}, 'Back')));
    const right = h('div', {class: 'bench-out'});
    if (!st.running && r?.compare) right.append(compareCard(r));
    else if (!st.running && r?.specsResult) right.append(aiSpecsCard(r), specsCard(r.catalog));
    else if (st.running) right.append(h('article', {class: 'card'}, h('p', {class: 'muted'}, 'Waiting for the model… a large local model can take 20–60 seconds on the first request while it loads.')));
    else if (r && !r.ok) right.append(h('article', {class: 'card'}, h('div', {class: 'card-head'}, h('h2', {}, 'Result'), h('span', {class: 'pill bad'}, 'Failed')),
      h('dl', {class: 'kv'}, [['Provider', r.provider], ['Model', r.model], ['Time', `${(r.elapsed_ms / 1000).toFixed(1)} s`], ['Error', r.error]].flatMap(([k, v]) => [h('dt', {}, k), h('dd', {}, v || '—')]))));
    else if (r) {
      const p = r.proposal || {}, conf = p.confidence || {};
      right.append(
        h('article', {class: 'card'}, h('div', {class: 'card-head'}, h('h2', {}, 'Result'), h('span', {class: 'pill ' + (p.is_filament ? 'ok' : 'warn')}, p.is_filament ? 'Filament identified' : 'Not filament')),
          h('div', {class: 'bench-meta'}, [['Time', `${(r.elapsed_ms / 1000).toFixed(1)} s`], ['Model', r.meta?.model], ['Provider', r.meta?.provider], ['Fields', `${r.filled.length} of ${r.filled.length + r.missing.length}`]].map(([k, v]) =>
            h('div', {}, h('small', {class: 'muted'}, k), h('strong', {}, v || '—')))),
          h('div', {class: 'bench-hero'}, h('span', {html: spoolSVG({colors: p.color_hex ? [p.color_hex] : [], fill: 1, title: ''})}),
            h('div', {}, h('h3', {}, [p.manufacturer, p.name].filter(Boolean).join(' ') || 'Unknown product'), h('p', {class: 'muted'}, [p.material, p.color_name].filter(Boolean).join(' · ')))),
          h('table', {class: 'spool-table compact'}, h('thead', {}, h('tr', {}, h('th', {}, 'Field'), h('th', {}, 'Extracted'), h('th', {}, 'Confidence'))),
            h('tbody', {}, Object.keys(FIELD).map(k => h('tr', {class: p[k] == null ? 'faint' : ''}, h('td', {}, FIELD[k]), h('td', {}, p[k] == null ? 'not found' : `${p[k]}${UNIT[k] || ''}`),
              h('td', {}, p[k] == null ? '' : h('span', {class: 'pill ' + (conf[k] === 'high' ? 'ok' : conf[k] === 'low' ? 'warn' : '')}, conf[k] || 'unstated')))))),
          p.evidence?.length ? h('details', {style: 'margin-top:10px'}, h('summary', {}, 'Evidence the model quoted'), h('ul', {class: 'small'}, p.evidence.map(e => h('li', {}, e)))) : null,
          r.raw ? h('details', {style: 'margin-top:6px'}, h('summary', {}, 'Raw model output'), h('pre', {class: 'small mono raw-out'}, JSON.stringify(r.raw, null, 2))) : null),
        specsCard(r.specs), st.aiSpecs ? aiSpecsCard(st.aiSpecs) : p.manufacturer ? h('article', {class: 'card'}, h('h2', {}, 'Ask AI for published specifications'),
          h('p', {class: 'small muted'}, 'Recalls the manufacturer\'s published values for this product (temperatures, density, drying). Unverified suggestions, cached for 30 days.'),
          h('button', {class: 'btn sm', type: 'button', onclick: async e => { e.target.disabled = true; e.target.textContent = 'Researching…';
            try { st.aiSpecs = await json('POST', '/api/ai/research/specs', {manufacturer: p.manufacturer, name: p.name, material: p.material, color_name: p.color_name}); }
            catch (err) { st.aiSpecs = {error: err.message}; }
            renderBench(); }}, 'Research specifications')) : null);
    } else right.append(h('article', {class: 'card empty'}, h('span', {html: icon('spark')}), h('p', {class: 'muted'}, 'Results appear here: what the model extracted, its confidence, how long it took, and matching published specifications.')));
    root().replaceChildren(h('nav', {class: 'crumb', 'aria-label': 'Breadcrumb'}, h('a', {href: '#/ai', html: icon('left') + 'AI Import'}), h('span', {}, '›'), h('span', {}, 'Provider test')),
      h('div', {class: 'bench'}, left, right));
  }
  function specsCard(specs) {
    if (!specs) return h('article', {class: 'card'}, h('h2', {}, 'Specifications'), h('p', {class: 'small muted'}, 'No manufacturer identified, so no specification lookup ran.'));
    const c = specs.candidates || [];
    return h('article', {class: 'card'}, h('div', {class: 'card-head'}, h('h2', {}, 'Published specifications'), specs.ambiguous ? h('span', {class: 'pill warn'}, 'Ambiguous match') : c.length ? h('span', {class: 'pill ok'}, 'Match found') : h('span', {class: 'pill plain'}, 'No match')),
      c.length ? h('ul', {class: 'spec-cands'}, c.map((x, i) => h('li', {class: i === 0 ? 'top' : ''},
        h('span', {class: 'swatch' + (x.color ? '' : ' unknown'), style: x.color ? `background:#${x.color}` : null}),
        h('span', {class: 'grow'}, h('strong', {}, `${x.manufacturer} ${x.name}`), h('small', {class: 'muted'}, [x.color_name, x.material, x.weight ? `${x.weight} g` : null, `score ${x.score}`].filter(Boolean).join(' · ')),
          h('small', {}, Object.entries(x.specs || {}).slice(0, 6).map(([k, v]) => `${k.replace(/_/g, ' ')} ${v}`).join(' · ') || 'no printing specifications published')))))
        : h('p', {class: 'small muted'}, specs.status?.open_filament_database === 'unavailable' ? 'Open Filament Database unavailable.' : 'No product in the Open Filament Database matches.'),
      specs.ambiguous ? h('p', {class: 'small'}, 'Several products match about equally. In Add Spool you choose the right one; nothing is picked automatically.') : null,
      h('p', {class: 'small faint'}, c[0]?.attribution || ''));
  }
  function aiSpecsCard(r) {
    if (r.error) return h('article', {class: 'card'}, h('h2', {}, 'AI specification research'), h('p', {class: 'small'}, r.error));
    const p = r.proposal || {}, conf = p.confidence || {}, m = r.meta || {};
    return h('article', {class: 'card'}, h('div', {class: 'card-head'}, h('h2', {}, 'AI specification research'),
        h('span', {class: 'pill ' + (p.product_known ? 'ok' : 'warn')}, p.product_known ? 'Product recognised' : 'Not recognised'), r.cached ? h('span', {class: 'pill plain'}, 'from cache') : null),
      h('div', {class: 'bench-meta'}, [['Provider', m.provider], ['Model', m.model], ['Time', r.cached ? 'cached' : m.elapsed_ms != null ? `${(m.elapsed_ms / 1000).toFixed(1)} s` : null],
        ['Tokens', m.input_tokens != null ? `${m.input_tokens} / ${m.output_tokens}` : null], m.fallback ? ['Note', 'answered by a fallback'] : null].filter(Boolean).map(([k, v]) => h('div', {}, h('small', {class: 'muted'}, k), h('strong', {}, v || '—')))),
      h('table', {class: 'spool-table compact'}, h('tbody', {}, Object.keys(SPEC).map(k => h('tr', {class: p[k] == null ? 'faint' : ''}, h('td', {}, SPEC[k]),
        h('td', {}, p[k] == null ? 'unknown' : `${p[k]}${SUNIT[k]}`), h('td', {}, p[k] == null ? '' : h('span', {class: 'pill ' + (conf[k] === 'high' ? 'ok' : conf[k] === 'low' ? 'warn' : '')}, conf[k] || 'unstated')))))),
      p.notes ? h('p', {class: 'small'}, p.notes) : null, h('p', {class: 'small faint'}, r.note || ''));
  }
  function compareCard(r) {
    const ok = r.results.filter(x => x.ok);
    const specs = (r.mode || st.mode) === 'specs';
    const label = specs ? SPEC : FIELD, unit = specs ? SUNIT : UNIT;
    const sec = ms => ms == null ? '—' : `${(ms / 1000).toFixed(1)} s`;
    const fastest = Math.min(...ok.map(x => x.elapsed_ms ?? Infinity));
    return h('article', {class: 'card'}, h('div', {class: 'card-head'}, h('h2', {}, 'Comparison'), h('span', {class: 'pill plain'}, `${ok.length} of ${r.results.length} answered`)),
      h('p', {class: 'small muted'}, 'Same input to every provider at the same time. Green rows agree, amber rows differ.'),
      h('div', {style: 'overflow-x:auto'}, h('table', {class: 'spool-table compact compare-table'},
        h('thead', {}, h('tr', {}, h('th', {}, ''), ...r.results.map(x => h('th', {}, h('strong', {}, x.provider || '?'), h('div', {class: 'small muted'}, x.model || ''), h('div', {class: 'small faint'}, BILL[x.billing] || ''))))),
        h('tbody', {},
          h('tr', {}, h('td', {}, 'Result'), ...r.results.map(x => h('td', {}, x.ok ? h('span', {class: 'pill ok'}, `${x.filled} fields`) : h('span', {class: 'pill bad', title: x.error}, 'failed'), x.ok ? '' : h('div', {class: 'small'}, x.error)))),
          h('tr', {}, h('td', {}, 'Time'), ...r.results.map(x => h('td', {}, h('span', {class: x.ok && x.elapsed_ms === fastest ? 'pill ok' : ''}, sec(x.elapsed_ms))))),
          h('tr', {}, h('td', {}, 'Tokens in / out'), ...r.results.map(x => h('td', {class: 'small'}, x.meta?.input_tokens != null ? `${x.meta.input_tokens} / ${x.meta.output_tokens ?? '—'}` : '—'))),
          ...r.fields.filter(k => label[k]).map(k => h('tr', {class: {agree: 'cmp-agree', differ: 'cmp-differ', partial: 'cmp-partial', none: 'faint'}[r.agreement[k]] || ''},
            h('td', {}, label[k]), ...r.results.map(x => h('td', {}, !x.ok ? '' : x.result?.[k] == null ? '—' : `${x.result[k]}${unit[k] || ''}`))))))));
  }
  async function addFiles(input) {
    for (const f of [...(input.files || [])].slice(0, 6 - st.images.length)) {
      if (f.size > 12 * 1024 * 1024) { alert(`${f.name} is larger than 12 MB.`); continue; }
      try {
        const r = await fetch('/api/uploads', {method: 'POST', headers: {'Content-Type': f.type || 'application/octet-stream', 'X-Printport-Request': '1'}, body: f});
        const d = await r.json();
        if (!r.ok) throw new Error(`${f.name}: ${typeof d.detail === 'string' ? d.detail : 'Upload failed (' + r.status + ')'}`);
        st.images.push({id: d.id, preview: `/api/uploads/${d.id}`});
      } catch (e) { alert(e.message); }
    }
    input.value = ''; renderBench();
  }
  async function runTest() {
    if (st.mode === 'photo' && !st.images.length) { alert('Add at least one photo.'); return; }
    if (st.mode === 'specs' && !st.product.manufacturer.trim() && !st.product.name.trim()) { alert('Enter at least the manufacturer or the product line.'); return; }
    st.running = true; st.result = null; st.aiSpecs = null; renderBench();
    const product = Object.fromEntries(Object.entries(st.product).map(([k, v]) => [k, v.trim()]).filter(([, v]) => v));
    const input = st.mode === 'photo' ? {images: st.images.map(i => i.id)} : st.mode === 'url' ? {url: st.url.trim()} : {product};
    try {
      const mode = st.mode;   // the result is shown with the field map of the input it was made from
      if (st.compare) st.result = {compare: true, mode, ...(await json('POST', '/api/ai/compare', {providers: st.selected.map(id => ({provider_id: id})), ...input}))};
      else if (st.mode === 'specs') st.result = {specsResult: true, ...(await json('POST', '/api/ai/research/specs', {...product, provider_id: st.provider}))};
      else st.result = await json('POST', '/api/ai/test', {provider_id: st.provider, ...input});
    }
    catch (e) { st.result = {ok: false, error: e.message, elapsed_ms: 0}; }
    st.running = false; renderBench();
  }
  return {show};
}
