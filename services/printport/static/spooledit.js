// Spool and filament editing against Printport's native inventory (inventory of record).
// Every save sends the values the form started from; the server refuses with
// 409 if the record changed meanwhile, so nobody's edit is silently overwritten.
// No usage/deduction endpoints exist here: remaining weight is an explicit correction.

const SPOOL_FIELDS = [
  ['location', 'Location', 'text', {maxlength: 64}],
  ['lot_nr', 'Lot / batch', 'text', {maxlength: 64}],
  ['initial_weight', 'Initial net weight (g)', 'number', {min: 0, max: 20000, step: 1}],
  ['remaining_weight', 'Remaining net weight (g)', 'number', {min: 0, max: 20000, step: 1}],
  ['spool_weight', 'Empty spool weight (g)', 'number', {min: 0, max: 5000, step: 1}],
  ['price', 'Price', 'number', {min: 0, max: 100000, step: 0.01}],
  ['comment', 'Notes', 'textarea', {maxlength: 1000}],
];
const FILAMENT_FIELDS = [
  ['name', 'Product name', 'text', {maxlength: 120, required: true}],
  ['material', 'Material', 'text', {maxlength: 40, required: true}],
  ['color_hex', 'Color (hex)', 'color', {}],
  ['diameter', 'Diameter (mm)', 'number', {min: 0.5, max: 5, step: 0.01}],
  ['density', 'Density (g/cm³)', 'number', {min: 0.5, max: 5, step: 0.01}],
  ['weight', 'Nominal net weight (g)', 'number', {min: 1, max: 20000, step: 1}],
  ['spool_weight', 'Nominal empty spool (g)', 'number', {min: 0, max: 5000, step: 1}],
  ['settings_extruder_temp', 'Nozzle °C', 'number', {min: 100, max: 500, step: 1}],
  ['settings_bed_temp', 'Bed °C', 'number', {min: 0, max: 200, step: 1}],
  ['article_number', 'Article number', 'text', {maxlength: 64}],
];

let writesState = null;
export async function spoolmanWritesEnabled() {
  if (writesState !== null) return writesState;
  try { const r = await fetch('/api/inventory/status'); writesState = r.ok && (await r.json()).writes_enabled === true; }
  catch { writesState = false; }
  return writesState;
}

function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v === null || v === undefined || v === false) continue;
    if (k === 'class') node.className = v;
    else if (k.startsWith('on')) node.addEventListener(k.slice(2), v);
    else node.setAttribute(k, v === true ? '' : v);
  }
  for (const c of children.flat()) if (c !== null && c !== undefined && c !== false) node.append(c instanceof Node ? c : String(c));
  return node;
}

function field(prefix, [key, label, type, attrs], value) {
  const id = `${prefix}-${key}`;
  let input;
  if (type === 'textarea') input = el('textarea', {class: 'input', id, rows: 3, ...attrs});
  else if (type === 'color') {
    const text = el('input', {class: 'input mono', id, maxlength: 7, placeholder: '#RRGGBB', autocomplete: 'off'});
    const picker = el('input', {type: 'color', 'aria-label': label + ' picker'});
    text.value = value ? '#' + String(value).replace(/^#/, '').toUpperCase() : '';
    picker.value = /^[0-9a-f]{6}$/i.test(String(value || '').replace(/^#/, '')) ? '#' + String(value).replace(/^#/, '').toLowerCase() : '#808080';
    picker.addEventListener('input', () => { text.value = picker.value.toUpperCase(); });
    text.addEventListener('input', () => { if (/^#?[0-9a-f]{6}$/i.test(text.value)) picker.value = '#' + text.value.replace(/^#/, '').toLowerCase(); });
    return el('div', {class: 'field'}, el('label', {for: id}, label), el('div', {class: 'hex-row'}, picker, text));
  } else input = el('input', {class: 'input', id, type, autocomplete: 'off', ...attrs});
  if (type !== 'color') input.value = value === null || value === undefined ? '' : String(value);
  return el('div', {class: 'field' + (type === 'textarea' ? ' span-2' : '')}, el('label', {for: id}, label), input);
}

function read(prefix, def) {
  const [key, , type] = def;
  const raw = document.getElementById(`${prefix}-${key}`).value.trim();
  if (type === 'number') return raw === '' ? null : Number(raw);
  if (type === 'color') return raw === '' ? null : raw.replace(/^#/, '').toUpperCase();
  return raw === '' ? null : raw;
}

// Whether an edited value equals the stored one. Only colour codes ignore case and a leading '#'; any other text
// must match exactly, so changing "pla" to "PLA" is saved.
export function same(a, b, key = '') {
  if (typeof a === 'number' && typeof b === 'number') return Math.abs(a - b) < 1e-6;
  if ((a === null || a === undefined || a === '') && (b === null || b === undefined || b === '')) return true;
  if (typeof a === 'string' && typeof b === 'string' && /color|colour|hex/.test(key))
    return a.replace(/^#/, '').toUpperCase() === b.replace(/^#/, '').toUpperCase();
  return a === b;
}

async function send(kind, id, changes, expected) {
  const r = await fetch(`/api/inventory/${kind}/${id}`, {method: 'PATCH', headers: {'Content-Type': 'application/json', 'X-Printport-Request': '1'},
    body: JSON.stringify({changes, expected})});
  const body = await r.json().catch(() => ({}));
  if (!r.ok) {
    const d = body.detail || {};
    const err = new Error(typeof d === 'string' ? d : d.message || 'Save failed');
    err.status = r.status; err.conflicts = d.detail;
    throw err;
  }
  return body;
}

/** Render the editor into `panel` for spool `id`. `onSaved()` reloads the inventory. */
export async function renderSpoolEditor(panel, id, {onSaved, sameFilamentCount = 1} = {}) {
  panel.replaceChildren(el('p', {class: 'muted'}, 'Loading current values…'));
  if (!(await spoolmanWritesEnabled())) {
    panel.replaceChildren(el('div', {class: 'notice'}, 'Editing is not available yet: inventory cutover to Printport has not happened.'));
    return;
  }
  let data;
  try {
    const r = await fetch(`/api/inventory/spool/${encodeURIComponent(id)}`);
    if (!r.ok) throw new Error('Inventory unavailable');
    data = await r.json();
  } catch (e) {
    panel.replaceChildren(el('div', {class: 'notice'}, `Could not load spool #${id} from the inventory. ${e.message}.`));
    return;
  }
  const spoolStart = {...data.raw}, filamentStart = {...data.filament_raw};
  const status = el('p', {class: 'status-line', role: 'status'});
  const spoolForm = el('div', {class: 'grid-2 edit-grid'}, SPOOL_FIELDS.map(d => field('es', d, spoolStart[d[0]])));
  const filamentForm = el('div', {class: 'grid-2 edit-grid'}, FILAMENT_FIELDS.map(d => field('ef', d, filamentStart[d[0]])));
  const filamentId = data.spool?.filament?.id;
  const save = el('button', {class: 'btn primary sm', type: 'button'}, 'Save changes');
  const archive = el('button', {class: 'btn sm', type: 'button'}, spoolStart.archived ? 'Restore from archive' : 'Archive spool');

  save.addEventListener('click', async () => {
    const spoolChanges = {}, filamentChanges = {};
    try {
      for (const d of SPOOL_FIELDS) { const v = read('es', d); if (Number.isNaN(v)) throw new Error(`Check ${d[1]}`); if (!same(v, spoolStart[d[0]], d[0])) spoolChanges[d[0]] = v; }
      for (const d of FILAMENT_FIELDS) { const v = read('ef', d); if (Number.isNaN(v)) throw new Error(`Check ${d[1]}`); if (!same(v, filamentStart[d[0]], d[0])) filamentChanges[d[0]] = v; }
      if (filamentChanges.color_hex !== undefined && filamentChanges.color_hex !== null && !/^[0-9A-F]{6}$/.test(filamentChanges.color_hex)) throw new Error('Color must be #RRGGBB');
      if ('remaining_weight' in spoolChanges && spoolChanges.remaining_weight === null) throw new Error('Remaining weight cannot be cleared');
      for (const k of ['name', 'material']) if (k in filamentChanges && !filamentChanges[k]) throw new Error(`${k === 'name' ? 'Product name' : 'Material'} is required`);
    } catch (e) { status.textContent = e.message; return; }
    if (!Object.keys(spoolChanges).length && !Object.keys(filamentChanges).length) { status.textContent = 'No changes to save.'; return; }
    if (Object.keys(filamentChanges).length && sameFilamentCount > 1
        && !confirm(`Product changes apply to all ${sameFilamentCount} spools of this filament. Continue?`)) return;
    save.disabled = true; status.textContent = 'Saving…';
    try {
      if (Object.keys(spoolChanges).length) {
        await send('spool', id, spoolChanges, Object.fromEntries(Object.keys(spoolChanges).map(k => [k, spoolStart[k]])));
        Object.assign(spoolStart, spoolChanges);
      }
      if (Object.keys(filamentChanges).length && filamentId) {
        await send('filament', filamentId, filamentChanges, Object.fromEntries(Object.keys(filamentChanges).map(k => [k, filamentStart[k]])));
        Object.assign(filamentStart, filamentChanges);
      }
      status.textContent = 'Saved.';
      onSaved?.();
    } catch (e) {
      status.textContent = e.status === 409
        ? 'Not saved: this spool changed after you opened it. Reload to see the current values, then reapply your edit.'
        : `Not saved: ${e.message}.`;
      if (e.status === 409) status.append(' ', el('button', {class: 'btn sm', type: 'button', onclick: () => renderSpoolEditor(panel, id, {onSaved, sameFilamentCount})}, 'Reload'));
    } finally { save.disabled = false; }
  });

  archive.addEventListener('click', async () => {
    const next = !spoolStart.archived;
    if (next && !confirm(`Archive spool #${id}? It stays in the inventory and can be restored.`)) return;
    archive.disabled = true;
    try {
      await send('spool', id, {archived: next}, {archived: spoolStart.archived ?? false});
      spoolStart.archived = next; archive.textContent = next ? 'Restore from archive' : 'Archive spool';
      status.textContent = next ? 'Archived.' : 'Restored.';
      onSaved?.();
    } catch (e) { status.textContent = `Not changed: ${e.message}.`; }
    finally { archive.disabled = false; }
  });

  panel.replaceChildren(...[
    el('h3', {class: 'edit-h'}, 'This spool'), spoolForm,
    el('h3', {class: 'edit-h'}, 'Product (filament)'),
    sameFilamentCount > 1 ? el('p', {class: 'small faint'}, `Shared by ${sameFilamentCount} spools. Changes here apply to all of them.`) : null,
    filamentForm,
    el('div', {class: 'edit-actions'}, save, archive),
    status,
    el('p', {class: 'small faint'}, 'Saved to Printport, the inventory of record. Remaining weight is an explicit correction; Printport never deducts filament automatically.')].filter(Boolean));
}
