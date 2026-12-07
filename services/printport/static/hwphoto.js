// Hardware image library for the Live page: photos of printers and filament units with live overlays.
//
// A device shows, in this order: the photo uploaded on this installation, a bundled photo with a redistributable
// licence (credited on the picture), or Printport's own illustration (hardware.js). Slot anchors place the live
// filament overlay (colour, remaining amount, feeding, RFID, warnings) on the slots in the photo; slots without
// an anchor are listed under the picture, so nothing is ever hidden. Users choose and position this in a dialog.

import {safeHex} from '/static/spool.js';

const HDR = {'X-Printport-Request': '1'};
let lib = {catalog: [], selections: {}}, loaded = null;

export function loadHardwareImages(force = false) {
  if (!loaded || force) {
    loaded = fetch('/api/hardware/images', {credentials: 'same-origin'}).then(r => r.ok ? r.json() : null)
      .then(d => { if (d) lib = d; return lib; }).catch(() => lib);
  }
  return loaded;
}

const fromCatalog = e => e && {source: 'bundled', id: e.id, url: e.url, width: e.width, height: e.height, title: e.title,
  anchors: e.anchors || [], credit: e.credit};
const matches = (e, kind, text) => e.kind === kind && (e.match || []).some(rx => { try { return new RegExp(rx, 'i').test(text); } catch { return false; } });
// text may list candidates in priority order (the model the printer reports before the stored name and model):
// the first candidate that matches a catalogue entry decides, so a stale stored model never overrides the report.
const catalogMatch = (kind, text) => {
  for (const t of (Array.isArray(text) ? text : [text]).map(v => String(v || '').trim()).filter(Boolean)) {
    const e = lib.catalog.find(c => matches(c, kind, t));
    if (e) return e;
  }
  return null;
};

// The owner's own photo for a device, kept whatever picture is chosen (the server sends it as sel.photo).
const ownPhoto = sel => sel.photo?.url ? {source: 'upload', url: sel.photo.url, width: sel.photo.width, height: sel.photo.height,
  anchors: sel.photo.anchors || [], title: 'Your photo'} : null;

/** The picture for a device, or null for the illustration. kind: 'printer' | 'unit'; text: name/model or unit kind, or a list of them in priority order. */
export function pictureFor(target, kind, text) {
  const sel = lib.selections[target] || {source: 'auto'};
  if (sel.source === 'illustration') return null;
  if (sel.source === 'upload' && ownPhoto(sel)) return ownPhoto(sel);
  if (sel.source === 'bundled') {
    const e = lib.catalog.find(c => c.id === sel.image_id);
    if (e) return {...fromCatalog(e), anchors: sel.anchors?.length ? sel.anchors : e.anchors || []};
  }
  if (sel.source === 'auto' && ownPhoto(sel)) return ownPhoto(sel);
  return fromCatalog(catalogMatch(kind, text));
}

const licenceLabel = l => /^AGPL-/.test(l) ? 'AGPL-3.0' : l.replace(/^CC-/, 'CC ').replaceAll('-', ' ');
export const creditText = c => c ? `Photo: ${c.author}, ${licenceLabel(c.license)}` : '';

/** Overlay a lane (status, colors, fill 0..1|null, active, rfid, warn) on a positioned element. */
export function dressBay(el, lane) {
  const c = safeHex(lane.colors?.[0]);
  el.classList.add('pb-bay');
  el.dataset.status = lane.status || 'unknown';
  if (c) el.style.setProperty('--c', c);
  el.style.setProperty('--f', lane.fill === null || lane.fill === undefined ? '1' : String(Math.max(0, Math.min(1, lane.fill))));
  el.classList.toggle('pb-active', !!lane.active);
  el.classList.toggle('pb-unknown-fill', lane.fill === null || lane.fill === undefined);
}

/**
 * Render a photographed unit (or printer with its first unit's slots).
 * Slot positions pair with the bays in physical order. They are used when there is one per bay, or, while the printer
 * reports every slot of the unit (`complete`), for the first bays of a partial placement. Otherwise the pairing is not
 * certain and every slot is listed under the photo instead of being drawn on a possibly wrong position.
 * @returns {{el: HTMLElement, width: number}} width in the same millimetre scale as the illustration (widthMm)
 */
export function renderPhoto(pic, {lanes = [], bays = [], h, widthMm = 400, caption = true, complete = true}) {
  const frame = h('div', {class: 'pb-frame', style: `aspect-ratio:${pic.width || 4}/${pic.height || 3}`},
    h('img', {src: pic.url, alt: '', loading: 'lazy', decoding: 'async', draggable: 'false'}));
  const rest = [];
  const anchors = Array.isArray(pic.anchors) ? pic.anchors : [];
  const placed = anchors.length === bays.length || (complete && anchors.length < bays.length);
  bays.forEach((b, i) => {
    const a = placed ? anchors[i] : null;
    if (lanes[i]) dressBay(b, lanes[i]);
    if (!a) { rest.push(b); return; }
    Object.assign(b.style, {left: `${(a.x * 100).toFixed(3)}%`, top: `${(a.y * 100).toFixed(3)}%`, width: `${(a.r * 200).toFixed(3)}%`});
    b.classList.add('pb-anchored');
    frame.append(b);
  });
  const wrap = h('div', {class: 'pb-photo' + (pic.source === 'upload' ? ' own' : '')}, frame);
  if (rest.length) wrap.append(h('div', {class: 'pb-strip', role: 'group', 'aria-label': 'Slots not placed on the photo'}, ...rest.map(b => { b.classList.add('pb-chip'); return b; })));
  if (caption && pic.credit) wrap.append(h('a', {class: 'pb-credit', href: pic.credit.source, target: '_blank', rel: 'noopener noreferrer', title: `${pic.title}. ${creditText(pic.credit)}. ${pic.credit.changes || ''}`.trim()}, creditText(pic.credit)));
  return {el: wrap, width: widthMm};
}

// ── picture dialog ──────────────────────────────────────────────────────────────────────────────
async function put(target, body) {
  const r = await fetch(`/api/hardware/images/${encodeURIComponent(target)}`, {method: 'PUT', credentials: 'same-origin',
    headers: {...HDR, 'Content-Type': 'application/json'}, body: JSON.stringify(body)});
  const d = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(typeof d.detail === 'string' ? d.detail : `Could not save (${r.status})`);
  return d;
}

// The photo shown in the dialog is named in the request, so a photo replaced in the meantime is not removed.
async function removePhoto(target, digest, attached) {
  // the digest and the attachment time name the photo that was shown, so a stale request cannot remove a re-attached one
  const q = `digest=${encodeURIComponent(digest)}` + (attached != null ? `&attached=${encodeURIComponent(attached)}` : '');
  const r = await fetch(`/api/hardware/images/${encodeURIComponent(target)}/photo?${q}`,
    {method: 'DELETE', credentials: 'same-origin', headers: HDR});
  const d = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(typeof d.detail === 'string' ? d.detail : `Could not remove the photo (${r.status})`);
  return d;
}

/**
 * Choose and position the picture of one device. slots: slot labels in physical order (for anchor placement); empty
 * turns placement off (`note` then says why), keeping any positions already saved.
 */
export async function openPictureDialog({target, kind, name, text, slots = [], note = '', h, onChange}) {
  await loadHardwareImages(true);
  const dlg = h('dialog', {class: 'pb-dialog', 'aria-labelledby': 'pb-title'});
  const status = h('p', {class: 'small faint', role: 'status'});
  const stage = h('div', {class: 'pb-place'});
  const choices = h('div', {class: 'pb-choices', role: 'radiogroup', 'aria-label': 'Picture'});
  const sel = lib.selections[target] || {source: 'auto'};
  let anchors = [], current = null;
  const close = () => { dlg.close(); dlg.remove(); };

  const options = [{source: 'auto', label: 'Automatic', note: ownPhoto(sel) ? 'your photo' : 'a matching bundled photo, else the illustration'},
    {source: 'illustration', label: 'Illustration', note: 'drawn by Printport from live data'},
    ...lib.catalog.filter(e => e.kind === kind).map(e => ({source: 'bundled', image_id: e.id, label: e.title, note: creditText(e.credit)})),
    ...(ownPhoto(sel) ? [{source: 'upload', label: 'Your photo', note: 'stored only on this installation'}] : [])];
  const isChosen = o => o.source === sel.source && (o.source !== 'bundled' || o.image_id === sel.image_id);

  function preview(o) {
    current = o;
    const pic = o.source === 'upload' ? ownPhoto(sel)
      : o.source === 'bundled' ? fromCatalog(lib.catalog.find(e => e.id === o.image_id))
        : o.source === 'auto' ? (ownPhoto(sel) || fromCatalog(catalogMatch(kind, text)))
          : null;
    anchors = pic ? [...(o.source === sel.source && sel.anchors?.length ? sel.anchors : pic.anchors || [])] : [];
    stage.replaceChildren();
    if (!pic || o.source === 'auto') {
      stage.append(h('p', {class: 'faint small'}, pic ? `Automatic shows: ${pic.title}.` : 'Automatic shows the illustration for this device.'));
      return;
    }
    const img = h('img', {src: pic.url, alt: `Picture: ${o.label}`, draggable: 'false'});
    const frame = h('div', {class: 'pb-frame pb-edit', style: `aspect-ratio:${pic.width}/${pic.height};width:min(100%, calc(55vh * ${(pic.width / pic.height).toFixed(4)}))`}, img);
    const draw = () => {
      frame.querySelectorAll('.pb-pin').forEach(p => p.remove());
      anchors.forEach((a, i) => frame.append(h('span', {class: 'pb-pin', style: `left:${a.x * 100}%;top:${a.y * 100}%;width:${a.r * 200}%`}, slots[i] || String(i + 1))));
      status.textContent = !slots.length ? note : anchors.length < slots.length
        ? `Click the centre of slot ${slots[anchors.length]} (${anchors.length + 1} of ${slots.length}).` : 'All slots placed. Save, or reset to place them again.';
    };
    frame.addEventListener('click', e => {
      if (!slots.length || anchors.length >= slots.length) return;
      const b = frame.getBoundingClientRect();
      anchors.push({x: +((e.clientX - b.left) / b.width).toFixed(4), y: +((e.clientY - b.top) / b.height).toFixed(4), r: anchors.at(-1)?.r || 0.07});
      draw();
    });
    const size = h('input', {type: 'range', min: '2', max: '20', value: String(Math.round((anchors[0]?.r || 0.07) * 100)), 'aria-label': 'Slot marker size',
      oninput: e => { anchors = anchors.map(a => ({...a, r: Number(e.target.value) / 100})); draw(); }});
    stage.append(frame, slots.length ? h('div', {class: 'row-actions'},
      h('button', {class: 'btn ghost', type: 'button', onclick: () => { anchors = []; draw(); }}, 'Reset slot positions'),
      h('label', {class: 'small'}, 'Marker size ', size)) : null);
    draw();
  }

  options.forEach((o, i) => choices.append(h('label', {class: 'pb-choice'},
    h('input', {type: 'radio', name: 'pb-src', checked: isChosen(o) || (i === 0 && !options.some(isChosen)), onchange: () => preview(o)}),
    h('span', {}, h('strong', {}, o.label), h('small', {class: 'faint'}, o.note)))));

  const file = h('input', {type: 'file', accept: 'image/jpeg,image/png,image/webp,image/heic,image/heif,.heic,.heif', hidden: true});
  file.addEventListener('change', async () => {
    const f = file.files[0];
    if (!f) return;
    if (f.size > 12 * 1024 * 1024) { status.textContent = 'The photo must be at most 12 MB.'; return; }
    status.textContent = 'Uploading…';
    try {
      const r = await fetch(`/api/hardware/images/${encodeURIComponent(target)}/photo`, {method: 'POST', credentials: 'same-origin',
        headers: {...HDR, 'Content-Type': f.type || 'application/octet-stream'}, body: f});
      const d = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(typeof d.detail === 'string' ? d.detail : `Upload failed (${r.status})`);
      close(); onChange?.(); openPictureDialog({target, kind, name, text, slots, note, h, onChange});
    } catch (e) { status.textContent = e.message; }
  });

  const save = async () => {
    try {
      const body = {source: current.source};
      if (current.source === 'bundled') body.image_id = current.image_id;
      if (current.source === 'bundled' || current.source === 'upload') body.anchors = anchors;
      // slots placed on the photo shown are applied only to that photo (see the 409 in the API)
      if (current.source === 'upload') body.digest = ownPhoto(sel).url.split('/').pop();
      await put(target, body);
      close(); await loadHardwareImages(true); onChange?.();
    } catch (e) { status.textContent = e.message; }
  };
  const removeOwn = async () => {
    if (!confirm('Remove your photo from this device? The file stays on this installation.')) return;
    try {
      await removePhoto(target, ownPhoto(sel).url.split('/').pop(), ownPhoto(sel).attached);
      close(); await loadHardwareImages(true); onChange?.();
    } catch (e) { status.textContent = e.message; }
  };
  dlg.append(h('h2', {id: 'pb-title'}, `Picture: ${name}`),
    h('p', {class: 'small faint'}, 'Photos you upload are converted to JPEG with location and camera data removed, and stay on this Printport installation.'),
    choices, stage, status,
    h('div', {class: 'row-actions'},
      h('button', {class: 'btn', type: 'button', onclick: () => file.click()}, 'Upload a photo…'), file,
      ...(ownPhoto(sel) ? [h('button', {class: 'btn ghost', type: 'button', onclick: removeOwn}, 'Remove your photo')] : []),
      h('span', {class: 'grow'}),
      h('button', {class: 'btn ghost', type: 'button', onclick: close}, 'Cancel'),
      h('button', {class: 'btn primary', type: 'button', onclick: save}, 'Save')));
  document.body.append(dlg);
  dlg.addEventListener('cancel', () => dlg.remove());
  dlg.showModal();
  preview(options.find(isChosen) || options[0]);
}
