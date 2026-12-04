// Reusable representative spool rendering (not a product photo). Inputs are
// validated hex colours and numbers only, so the returned markup is safe to
// insert. One function serves inventory cards, CFS bays and detail views.
let uid = 0;

export function safeHex(value) {
  if (typeof value !== 'string') return null;
  const hex = value.trim().replace(/^#/, '');
  if (/^[0-9a-fA-F]{8}$/.test(hex)) return '#' + hex.slice(0, 6).toLowerCase();
  return /^[0-9a-fA-F]{6}$/.test(hex) ? '#' + hex.toLowerCase() : null;
}

export const SPOOL = {D: 200, W: 56, core: 50, hub: 27, rmax: 95, flange: 4, rx: 17};   // a 1 kg spool, mm (rx: flange in 3/4 view)

const full = hex => (/^#[0-9a-fA-F]{3}$/.test(hex) ? '#' + [...hex.slice(1)].map(c => c + c).join('') : hex);   // #fff → #ffffff
export function mix(hex, target, t) {
  const a = parseInt(full(hex).slice(1), 16), b = parseInt(full(target).slice(1), 16);
  const ch = s => Math.round(((a >> s) & 255) * (1 - t) + ((b >> s) & 255) * t);
  return '#' + [16, 8, 0].map(s => ch(s).toString(16).padStart(2, '0')).join('');
}
export const lum = hex => { const v = parseInt(full(hex).slice(1), 16); return (0.2126 * (v >> 16 & 255) + 0.7152 * (v >> 8 & 255) + 0.0722 * (v & 255)) / 255; };
export const f1 = v => Math.round(v * 10) / 10;

/** Radius of the wound filament for a remaining share (volume ∝ r² − core²). */
export function fillRadius(fill, core = SPOOL.core, rmax = SPOOL.rmax) {
  const f = Math.max(0, Math.min(1, fill));
  return Math.sqrt(core * core + f * (rmax * rmax - core * core));
}

/** Gradients, filters and patterns used by the spool drawings; ids are scoped through {id}. */
export function spoolDefs() {
  return `<filter id="{id}soft" x="-30%" y="-30%" width="160%" height="160%"><feGaussianBlur stdDeviation="4"/></filter>
<filter id="{id}glow" x="-40%" y="-40%" width="180%" height="180%"><feGaussianBlur stdDeviation="3.5" result="b"/><feMerge><feMergeNode in="b"/><feMergeNode in="SourceGraphic"/></feMerge></filter>
<linearGradient id="{id}flange" x1="0" y1="0" x2="1" y2="0"><stop offset="0" stop-color="#0b0f13"/><stop offset=".45" stop-color="#3b454f"/><stop offset=".6" stop-color="#252d35"/><stop offset="1" stop-color="#0d1115"/></linearGradient>
<radialGradient id="{id}disc" cx=".38" cy=".32" r=".8"><stop offset="0" stop-color="#3b4651" stop-opacity=".92"/><stop offset=".7" stop-color="#161c22" stop-opacity=".92"/><stop offset="1" stop-color="#0a0d10" stop-opacity=".95"/></radialGradient>
<linearGradient id="{id}core" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#c9a878"/><stop offset=".5" stop-color="#a98656"/><stop offset="1" stop-color="#6f5533"/></linearGradient>
<pattern id="{id}hatch" width="7" height="7" patternUnits="userSpaceOnUse" patternTransform="rotate(45)"><rect width="3" height="7" fill="#fff" fill-opacity=".2"/></pattern>
<pattern id="{id}strands" width="2.6" height="10" patternUnits="userSpaceOnUse"><rect width="2.6" height="10" fill="none"/><path d="M1.3 0V10" stroke="#000" stroke-opacity=".17" stroke-width=".7"/></pattern>`;
}

// ── spools ──────────────────────────────────────────────────────────────────────────────────────
// lane: {status, colors[], fill (0..1|null), active}. Drawn in mm around the given centre.
function spoolPaint(lane, n) {
  const colors = (lane.colors || []).map(safeHex).filter(Boolean);
  const base = colors[0] || '#8d98a3';
  const id = `{id}s${n}`;
  const multi = colors.length > 1;
  const grad = multi
    ? `<linearGradient id="${id}" x1="0" y1="0" x2="1" y2="0">${colors.map((c, i) => `<stop offset="${i / colors.length}" stop-color="${c}"/><stop offset="${(i + 1) / colors.length}" stop-color="${c}"/>`).join('')}</linearGradient>`
    : `<linearGradient id="${id}" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="${mix(base, '#000', .4)}"/><stop offset=".16" stop-color="${mix(base, '#fff', lum(base) > .8 ? .1 : .32)}"/><stop offset=".42" stop-color="${base}"/><stop offset=".8" stop-color="${mix(base, '#000', .3)}"/><stop offset="1" stop-color="${mix(base, '#000', .62)}"/></linearGradient>`;
  const radial = `<radialGradient id="${id}r" cx=".5" cy=".5" r=".5"><stop offset=".45" stop-color="${mix(base, '#000', .35)}"/><stop offset=".8" stop-color="${base}"/><stop offset="1" stop-color="${mix(base, '#fff', .18)}"/></radialGradient>`;
  return {base, known: colors.length > 0, grad, radial, ref: `url(#${id})`, rref: multi ? `url(#${id})` : `url(#${id}r)`};
}

/** Spool standing with its axis left-right, seen from the front and slightly to the right (CFS, AMS, ACE,
 *  BoxTurtle, racks): the winding faces the viewer and the near flange shows the end of the winding. */
export function bandSpool(lane, cx, cy, n) {
  const {W, D, core, rx} = SPOOL, R = D / 2, x0 = cx - W / 2, x1 = cx + W / 2;
  const st = lane.status;
  const ell = (x, r, attrs) => `<ellipse cx="${f1(x)}" cy="${cy}" rx="${f1(rx * r / R)}" ry="${f1(r)}" ${attrs}/>`;
  if (st === 'unloaded' || st === 'assigned_but_empty') {
    const c = st === 'assigned_but_empty' ? '#f2b632' : '#8b98a5';
    return `<g opacity="${st === 'assigned_but_empty' ? .9 : .55}" fill="none" stroke="${c}" stroke-width="1.5" stroke-dasharray="5 5">
      ${ell(x0, R, '')}${ell(x1, R, '')}<path d="M${x0} ${cy - R}H${x1}M${x0} ${cy + R}H${x1}"/>
      <path d="M${cx - 8} ${cy}h16M${cx} ${cy - 8}v16" stroke-dasharray="none" stroke-linecap="round" opacity=".8"/></g>`;
  }
  const p = spoolPaint(lane, n);
  const depleted = st === 'depleted';
  const unknownFill = lane.fill === null || lane.fill === undefined;
  const rf = depleted ? core + 1.5 : fillRadius(unknownFill ? 1 : lane.fill);
  const dark = mix(p.base, '#000', .45), light = mix(p.base, '#fff', .2);
  const end = `<radialGradient id="{id}e${n}" cx=".5" cy=".5" r=".5"><stop offset=".5" stop-color="${dark}"/><stop offset=".92" stop-color="${p.base}"/><stop offset="1" stop-color="${light}"/></radialGradient>`;
  const rings = Array.from({length: 5}, (_, i) => core + (rf - core) * (i + 1) / 6).map(r => ell(x1, r, 'fill="none" stroke="#000" stroke-opacity=".16" stroke-width=".7"')).join('');
  return `${p.grad}${end}
    ${lane.active ? `<rect x="${x0 - 8}" y="${f1(cy - rf - 8)}" width="${W + 16}" height="${f1(rf * 2 + 16)}" rx="16" fill="${p.base}" opacity=".5" filter="url(#{id}soft)"/>` : ''}
    ${ell(x0, R, 'fill="url(#{id}flange)" stroke="#6f7f8d" stroke-opacity=".45" stroke-width=".8"')}
    <rect x="${x0}" y="${cy - core}" width="${W}" height="${core * 2}" fill="url(#{id}core)"/>
    <rect x="${x0}" y="${f1(cy - rf)}" width="${W}" height="${f1(rf * 2)}" fill="${p.ref}"/>
    <rect x="${x0}" y="${f1(cy - rf)}" width="${W}" height="${f1(rf * 2)}" fill="url(#{id}strands)"/>
    <rect x="${x0}" y="${f1(cy - rf * .8)}" width="${W}" height="${f1(rf * .2)}" fill="#fff" opacity="${lum(p.base) > .85 ? .22 : .15}"/>
    ${p.known ? '' : `<rect x="${x0}" y="${f1(cy - rf)}" width="${W}" height="${f1(rf * 2)}" fill="url(#{id}hatch)"/>`}
    ${unknownFill && !depleted ? `<rect x="${x0 + 2}" y="${f1(cy - rf + 1)}" width="${W - 4}" height="${f1(rf * 2 - 2)}" fill="none" stroke="#fff" stroke-opacity=".6" stroke-width="1.2" stroke-dasharray="4 4"/>` : ''}
    ${ell(x1, R, 'fill="#10161c" fill-opacity=".55"')}
    ${ell(x1, rf, `fill="url(#{id}e${n})"`)}${rings}
    ${ell(x1, core, 'fill="url(#{id}core)"')}
    ${ell(x1, SPOOL.hub, 'fill="#05080b" stroke="#55626e" stroke-width="1"')}
    ${ell(x1, R, 'fill="#0c1116" fill-opacity=".28" stroke="#b5c4d1" stroke-opacity=".55" stroke-width="1.1"')}
    <path d="M${f1(x1 - rx * .55)} ${f1(cy - R * .8)}Q${f1(x1 - rx * .2)} ${cy - R + 2} ${f1(x1 + rx * .3)} ${f1(cy - R * .92)}" fill="none" stroke="#fff" stroke-opacity=".45" stroke-width="1.6" stroke-linecap="round"/>
    ${depleted ? `<rect x="${x0 + 3}" y="${cy - 9}" width="${W - 6}" height="18" rx="4" fill="#1b1306" fill-opacity=".8"/><text x="${cx}" y="${cy + 3.5}" text-anchor="middle" class="hw-txt" fill="#f2b632" font-size="9.5">USED UP</text>` : ''}`;
}

/** Spool facing the viewer (AMS Lite, external spindles seen head-on). */
export function faceSpool(lane, cx, cy, n, R = SPOOL.D / 2) {
  const st = lane.status, k = R / (SPOOL.D / 2);
  if (st === 'unloaded' || st === 'assigned_but_empty') {
    const c = st === 'assigned_but_empty' ? '#f2b632' : '#8b98a5';
    return `<g opacity="${st === 'assigned_but_empty' ? .85 : .5}"><circle cx="${cx}" cy="${cy}" r="${R - 1}" fill="none" stroke="${c}" stroke-width="1.6" stroke-dasharray="6 5"/><circle cx="${cx}" cy="${cy}" r="${SPOOL.hub * k}" fill="none" stroke="${c}" stroke-width="1.4"/></g>`;
  }
  const p = spoolPaint(lane, n);
  const depleted = st === 'depleted';
  const unknownFill = lane.fill === null || lane.fill === undefined;
  const rc = SPOOL.core * k, rf = (depleted ? SPOOL.core + 1.2 : fillRadius(unknownFill ? 1 : lane.fill)) * k;
  const rings = Array.from({length: 6}, (_, i) => rc + (rf - rc) * (i + 1) / 7).map(r => `<circle cx="${cx}" cy="${cy}" r="${f1(r)}" fill="none" stroke="#000" stroke-opacity=".13" stroke-width=".8"/>`).join('');
  const ribs = Array.from({length: 6}, (_, i) => { const a = i * Math.PI / 3 + .3; return `<path d="M${f1(cx + Math.cos(a) * (SPOOL.hub * k + 4))} ${f1(cy + Math.sin(a) * (SPOOL.hub * k + 4))}L${f1(cx + Math.cos(a) * (R - 5))} ${f1(cy + Math.sin(a) * (R - 5))}" stroke="#0a0d10" stroke-opacity=".55" stroke-width="${f1(5 * k)}" stroke-linecap="round"/>`; }).join('');
  return `${p.grad}${p.radial}${lane.active ? `<circle cx="${cx}" cy="${cy}" r="${R + 5}" fill="${p.base}" opacity=".4" filter="url(#{id}soft)"/>` : ''}
    <circle cx="${cx}" cy="${cy}" r="${R}" fill="url(#{id}disc)"/>
    <circle cx="${cx}" cy="${cy}" r="${f1(rf)}" fill="${p.rref}"/>${rings}
    ${p.known ? '' : `<circle cx="${cx}" cy="${cy}" r="${f1(rf)}" fill="url(#{id}hatch)"/>`}
    ${unknownFill && !depleted ? `<circle cx="${cx}" cy="${cy}" r="${f1(rf - 1.5)}" fill="none" stroke="#fff" stroke-opacity=".55" stroke-width="1.2" stroke-dasharray="4 4"/>` : ''}
    <circle cx="${cx}" cy="${cy}" r="${f1(rc)}" fill="url(#{id}core)"/>
    <circle cx="${cx}" cy="${cy}" r="${R}" fill="#0c1116" fill-opacity=".26"/>${ribs}
    <circle cx="${cx}" cy="${cy}" r="${R - .8}" fill="none" stroke="#a9b8c6" stroke-opacity=".45" stroke-width="1.4"/>
    <path d="M${f1(cx - R * .72)} ${f1(cy - R * .5)}A${R * .88} ${R * .88} 0 0 1 ${f1(cx + R * .1)} ${f1(cy - R * .86)}" fill="none" stroke="#fff" stroke-opacity=".32" stroke-width="${f1(3 * k)}" stroke-linecap="round"/>
    <circle cx="${cx}" cy="${cy}" r="${f1(SPOOL.hub * k)}" fill="#05080b" stroke="#4d5966" stroke-width="1.5"/>
    ${depleted ? `<text x="${cx}" y="${cy + R * .62}" text-anchor="middle" class="hw-txt" fill="#f2b632" font-size="${f1(12 * k)}">USED UP</text>` : ''}`;
}


/** Lane view from the legacy inputs: empty = nothing in the position (bay) or a used-up spool (stand-alone). */
function laneFrom({colors = [], fill = null, empty = false, status = null, active = false}, emptyMeans) {
  const cols = (colors || []).map(safeHex).filter(Boolean);
  const st = status || (empty ? emptyMeans : 'loaded');
  return {status: st, colors: cols, fill: st === 'depleted' ? 0 : fill, active};
}
const wrap = (vb, title, body) => {
  const id = 'sp' + (++uid);
  return `<svg viewBox="${vb}" role="img" aria-label="${escapeAttr(title)}" xmlns="http://www.w3.org/2000/svg"><defs>${spoolDefs()}</defs>${body}</svg>`.replaceAll('{id}', id);
};

/**
 * A spool facing the viewer (inventory cards, details, pickers): the same renderer as the Live hardware view.
 * @param o.colors validated hex colours ([] = unknown colour), o.fill 0..1 or null (unknown),
 *        o.empty a used-up spool, o.status optional slot status, o.title accessible label
 */
export function spoolSVG(o = {}) {
  const lane = laneFrom(o, 'depleted');
  return wrap('-4 -4 208 208', o.title || 'Spool', faceSpool(lane, 100, 100, 0));
}

/** A spool standing in a feeder lane, seen from the front (printer slot lists). empty = no spool there. */
export function baySpoolSVG(o = {}) {
  const lane = laneFrom(o, 'unloaded');
  return wrap(`0 0 ${SPOOL.W + SPOOL.rx * 2 + 12} ${SPOOL.D + 8}`, o.title || 'Spool', bandSpool(lane, SPOOL.W / 2 + 6, SPOOL.D / 2 + 4, 0));
}

/**
 * Model-specific printer illustration (original artwork, not a photograph).
 * @param o.adapter creality-k2 | bambu | prusalink | moonraker | manual
 * @param o.name    the printer's display name (picks the variant, e.g. "K2 Plus", "A1", "Core One")
 * @param o.cfs     colours of the CFS lanes when a CFS sits on top (K2 Combo); omit for no CFS
 * @param o.part    colour of the active filament, used for the part on the bed
 */
export function printerSVG(o = {}) {
  const id = 'pr' + (++uid);
  const name = String(o.name || '').toLowerCase();
  const part = safeHex(o.part) || '#16c746';
  const family = o.adapter === 'creality-k2' || /\bk2\b/.test(name) ? 'k2'
    : /\ba1\b|ender|bed ?slinger|neptune/.test(name) ? 'slinger'
    : /mk[34]|mini\b|i3/.test(name) ? 'i3' : 'enclosed';
  const label = {k2: 'Creality K2 series', slinger: 'Open bed-slinger printer', i3: 'Open i3-style printer', enclosed: 'Enclosed CoreXY printer'}[family];
  const D = `<defs>
    <linearGradient id="${id}frame" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#4a525a"/><stop offset=".25" stop-color="#262b30"/><stop offset="1" stop-color="#0c0e10"/></linearGradient>
    <linearGradient id="${id}glass" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#2c3a46" stop-opacity=".9"/><stop offset="1" stop-color="#0b1117" stop-opacity=".95"/></linearGradient>
    <linearGradient id="${id}gloss" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#fff" stop-opacity=".28"/><stop offset=".35" stop-color="#fff" stop-opacity=".03"/><stop offset="1" stop-color="#fff" stop-opacity=".07"/></linearGradient>
    <radialGradient id="${id}light" cx=".5" cy=".05" r=".9"><stop offset="0" stop-color="#e9f1f6" stop-opacity=".35"/><stop offset="1" stop-color="#e9f1f6" stop-opacity="0"/></radialGradient>
    <linearGradient id="${id}alu" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#dfe4e8"/><stop offset="1" stop-color="#7d868d"/></linearGradient>
    <linearGradient id="${id}bed" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#3d3a33"/><stop offset="1" stop-color="#16140f"/></linearGradient>
    <linearGradient id="${id}silver" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#d9dde0"/><stop offset=".5" stop-color="#a9b0b6"/><stop offset="1" stop-color="#7f878e"/></linearGradient>
    <linearGradient id="${id}bezel" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#eef0f2"/><stop offset="1" stop-color="#c3c8cc"/></linearGradient>
    <linearGradient id="${id}side" x1="0" y1="0" x2="1" y2="0"><stop offset="0" stop-color="#5b636a"/><stop offset="1" stop-color="#3b4248"/></linearGradient>
    <filter id="${id}blur"><feGaussianBlur stdDeviation="3"/></filter></defs>`;
  const partEl = (x, y, w, hgt) => `<path d="M${x} ${y + hgt}V${y + 6}l${w * .2} -6h${w * .6}l${w * .2} 6V${y + hgt}Z" fill="${part}"/><path d="M${x} ${y + 6}l${w * .2} -6h${w * .6}l${w * .2} 6Z" fill="#fff" fill-opacity=".25"/>`;
  let body, vb;
  if (family === 'k2') {
    const lanes = Array.isArray(o.cfs) ? o.cfs.slice(0, 4) : null;
    const top = lanes ? 62 : 0;
    vb = `0 0 200 ${210 + top}`;
    const cfs = lanes ? `<g>
      <path d="M8 ${top - 4}V22Q8 6 24 6H176Q192 6 192 22V${top - 4}Z" fill="#14202a"/>
      ${lanes.map((c, i) => { const x = 30 + i * 37; const col = safeHex(c); return col ? `<rect x="${x}" y="16" width="26" height="${top - 18}" rx="3" fill="${col}"/><rect x="${x}" y="16" width="26" height="${top - 18}" rx="3" fill="url(#${id}gloss)"/><rect x="${x - 3}" y="12" width="3" height="${top - 10}" rx="1.5" fill="#20272e"/><rect x="${x + 26}" y="12" width="3" height="${top - 10}" rx="1.5" fill="#20272e"/>` : `<rect x="${x}" y="16" width="26" height="${top - 18}" rx="3" fill="none" stroke="#5d6a76" stroke-dasharray="3 3"/>`; }).join('')}
      <path d="M8 ${top - 4}V22Q8 6 24 6H176Q192 6 192 22V${top - 4}Z" fill="#2a3a48" fill-opacity=".35"/>
      <path d="M8 ${top - 4}V22Q8 6 24 6H176Q192 6 192 22V${top - 4}" fill="none" stroke="#a9bccb" stroke-opacity=".5" stroke-width="1.2"/>
      <path d="M13 ${top - 10}V24Q13 11 26 11H96" fill="none" stroke="#fff" stroke-opacity=".35" stroke-width="1.5" stroke-linecap="round"/>
      <rect x="4" y="${top - 6}" width="192" height="12" rx="3" fill="url(#${id}frame)"/>
      <rect x="88" y="${top - 3}" width="24" height="6" rx="1.5" fill="#cfd5da" opacity=".75"/></g>` : '';
    // K2 series (from Creality's product photos): space-grey aluminium frame, light bezel around a full-height
    // glass door, darker side panel with the large embossed "A", tilted touchscreen on the top right corner.
    body = `${cfs}<g transform="translate(0 ${top})">
      <ellipse cx="100" cy="206" rx="92" ry="5" fill="#000" opacity=".4" filter="url(#${id}blur)"/>
      <path d="M150 6L196 16V194L150 200Z" fill="url(#${id}side)"/>
      <path d="M168 70l9 34h-18z" fill="none" stroke="#fff" stroke-opacity=".16" stroke-width="2"/>
      <rect x="4" y="6" width="150" height="194" rx="6" fill="url(#${id}silver)"/>
      <rect x="12" y="20" width="134" height="168" rx="5" fill="url(#${id}bezel)"/>
      <rect x="16" y="24" width="126" height="160" rx="3" fill="#0a0e12"/>
      <rect x="16" y="24" width="126" height="160" rx="3" fill="url(#${id}light)"/>
      <rect x="22" y="40" width="114" height="6" rx="2" fill="url(#${id}alu)"/>
      <rect x="22" y="40" width="4" height="118" fill="#1b2025"/><rect x="132" y="40" width="4" height="118" fill="#1b2025"/>
      <rect x="64" y="36" width="24" height="24" rx="3" fill="#c8ced3" stroke="#7d868d"/><rect x="68" y="40" width="16" height="4" rx="1" fill="#59636b"/>
      <path d="M72 60h8l-4 6z" fill="#b7c0c7"/>
      <rect x="92" y="96" width="40" height="22" rx="2" fill="#161b20"/>${Array.from({length: 4}, (_, r) => Array.from({length: 6}, (_, c) => `<circle cx="${96 + c * 6}" cy="${100 + r * 5}" r="1.2" fill="#2b333b"/>`).join('')).join('')}
      <rect x="22" y="140" width="114" height="7" rx="2" fill="url(#${id}bed)"/><rect x="22" y="147" width="114" height="4" fill="#0f1215"/>
      ${partEl(64, 118, 24, 22)}
      <rect x="16" y="24" width="126" height="160" rx="3" fill="url(#${id}glass)" fill-opacity=".3"/>
      <rect x="16" y="24" width="126" height="160" rx="3" fill="url(#${id}gloss)"/>
      <path d="M20 28L58 28L22 112Z" fill="#fff" fill-opacity=".05"/>
      <rect x="135" y="98" width="4" height="40" rx="2" fill="#d9dee2" stroke="#8a939a" stroke-width=".6"/>
      <text x="14" y="15" font-family="sans-serif" font-size="6.5" font-weight="800" letter-spacing="1" fill="#2c3237">CREALITY</text>
      <path d="M128 4l24 -2l2 14l-24 3z" fill="#15191d" stroke="#5d666e" stroke-width=".8"/><path d="M131 6l18 -1.5l1.4 9l-18 2z" fill="#1d3346"/>
      <rect x="10" y="200" width="14" height="5" rx="1.5" fill="#1c2024"/><rect x="134" y="200" width="14" height="5" rx="1.5" fill="#1c2024"/><rect x="182" y="194" width="10" height="5" rx="1.5" fill="#1c2024"/></g>`;
  } else if (family === 'slinger') {
    vb = '0 0 200 200';
    body = `<ellipse cx="100" cy="192" rx="88" ry="5" fill="#000" opacity=".4" filter="url(#${id}blur)"/>
      <rect x="22" y="170" width="156" height="20" rx="4" fill="url(#${id}frame)"/><rect x="40" y="18" width="10" height="154" rx="2" fill="url(#${id}alu)"/>
      <rect x="40" y="58" width="124" height="8" rx="2" fill="url(#${id}alu)"/><rect x="104" y="52" width="26" height="30" rx="4" fill="#e9ecef" stroke="#9aa3aa"/>
      <rect x="30" y="152" width="140" height="8" rx="2" fill="url(#${id}bed)"/>${partEl(106, 128, 24, 24)}
      <rect x="36" y="12" width="18" height="10" rx="2" fill="#e9ecef"/>`;
  } else if (family === 'i3') {
    vb = '0 0 200 200';
    body = `<ellipse cx="100" cy="192" rx="88" ry="5" fill="#000" opacity=".4" filter="url(#${id}blur)"/>
      <path d="M30 186V20H170V186H150V40H50V186Z" fill="#f36d21"/><path d="M30 186V20H170V186" fill="none" stroke="#a84711"/>
      <rect x="50" y="70" width="100" height="6" rx="2" fill="url(#${id}alu)"/><rect x="86" y="60" width="28" height="30" rx="3" fill="#202428"/>
      <rect x="40" y="150" width="120" height="8" rx="2" fill="url(#${id}bed)"/>${partEl(88, 126, 24, 24)}
      <rect x="16" y="172" width="168" height="18" rx="3" fill="#1d2125"/>`;
  } else {
    vb = '0 0 200 200';
    body = `<ellipse cx="100" cy="196" rx="90" ry="5" fill="#000" opacity=".4" filter="url(#${id}blur)"/>
      <rect x="6" y="6" width="188" height="186" rx="8" fill="url(#${id}frame)"/>
      <rect x="16" y="16" width="168" height="150" rx="4" fill="#0a0e12"/><rect x="16" y="16" width="168" height="150" rx="4" fill="url(#${id}light)"/>
      <rect x="22" y="36" width="156" height="6" rx="2" fill="url(#${id}alu)"/><rect x="86" y="30" width="28" height="24" rx="4" fill="#1d2227"/>
      <rect x="30" y="128" width="140" height="8" rx="2" fill="url(#${id}bed)"/>${partEl(88, 106, 26, 22)}
      <rect x="16" y="16" width="168" height="150" rx="4" fill="url(#${id}gloss)"/>
      <rect x="6" y="170" width="188" height="22" rx="5" fill="#111417"/>`;
  }
  return `<svg viewBox="${vb}" role="img" aria-label="${escapeAttr(label + ' (illustration)')}" xmlns="http://www.w3.org/2000/svg">${D}${body}</svg>`;
}

export function escapeAttr(text) {
  return String(text).replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
}
