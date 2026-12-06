// Hardware renderers for the Live dashboard: recognisable, original SVG artwork of filament systems.
//
// * Geometry is in millimetres from the real products' published outer dimensions, so every unit (and an
//   external spool holder) is drawn at the same scale and stays proportionate next to the others.
// * Spools are drawn live from telemetry and inventory: colour, remaining filament (radius from the remaining
//   share of the wound volume), loaded / empty position / used up / unknown, RFID and the active feed.
//   No photographs or fixed filament colours are used.
// * Slots stay HTML buttons laid over the artwork (keyboard and screen-reader accessible); the caller builds
//   them. Layers: body and interior → spools → smoked lid and front panel.
// * The kind always comes from the adapter's feeder metadata, never from slot label formats, and any number
//   of slots is supported.

import {safeHex, SPOOL, mix, f1, fillRadius, spoolDefs, bandSpool, faceSpool} from '/static/spool.js';
export {fillRadius};

let uid = 0;

// ── colour helpers ──────────────────────────────────────────────────────────────────────────────
const LED = {loaded: '#33e06b', unassigned: '#5cb8ff', unloaded: '#2d3742', assigned_but_empty: '#f2b632',
  depleted: '#f2b632', disconnected: '#ff6b6b', unknown: '#56616c'};
const ledOn = st => !['unloaded', 'unknown'].includes(st);

// ── shared definitions (ids are unit-scoped through {id}) ───────────────────────────────────────
function defs(extra = '') {
  return `<defs>${spoolDefs()}
  <linearGradient id="{id}smoke" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#24313c" stop-opacity=".62"/><stop offset=".4" stop-color="#18232d" stop-opacity=".36"/><stop offset="1" stop-color="#0d151c" stop-opacity=".24"/></linearGradient>
  <linearGradient id="{id}gloss" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#fff" stop-opacity=".34"/><stop offset=".28" stop-color="#fff" stop-opacity=".05"/><stop offset=".6" stop-color="#fff" stop-opacity="0"/><stop offset="1" stop-color="#fff" stop-opacity=".08"/></linearGradient>
  <linearGradient id="{id}streak" x1="0" y1="0" x2="1" y2="0"><stop offset="0" stop-color="#fff" stop-opacity="0"/><stop offset=".5" stop-color="#fff" stop-opacity=".2"/><stop offset="1" stop-color="#fff" stop-opacity="0"/></linearGradient>
  <linearGradient id="{id}black" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#3a4148"/><stop offset=".08" stop-color="#22272c"/><stop offset=".7" stop-color="#14181b"/><stop offset="1" stop-color="#08090b"/></linearGradient>
  <linearGradient id="{id}blackside" x1="0" y1="0" x2="1" y2="0"><stop offset="0" stop-color="#000" stop-opacity=".55"/><stop offset=".07" stop-color="#000" stop-opacity="0"/><stop offset=".93" stop-color="#000" stop-opacity="0"/><stop offset="1" stop-color="#000" stop-opacity=".55"/></linearGradient>
  <radialGradient id="{id}cavity" cx=".5" cy=".15" r=".9"><stop offset="0" stop-color="#33414d"/><stop offset=".55" stop-color="#151d25"/><stop offset="1" stop-color="#090d11"/></radialGradient>
  <linearGradient id="{id}alu" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#d5dade"/><stop offset=".5" stop-color="#9aa3aa"/><stop offset="1" stop-color="#6d767d"/></linearGradient>
  ${extra}</defs>`;
}

const lg = (name, stops, vertical = true) => `<linearGradient id="{id}${name}" x1="0" y1="0" x2="${vertical ? 0 : 1}" y2="${vertical ? 1 : 0}">${stops.map(([o, c, a]) => `<stop offset="${o}" stop-color="${c}"${a !== undefined ? ` stop-opacity="${a}"` : ''}/>`).join('')}</linearGradient>`;
const floorShadow = (cx, y, rx, ry = 8) => `<ellipse cx="${cx}" cy="${y}" rx="${rx}" ry="${ry}" fill="#000" opacity=".38" filter="url(#{id}soft)"/>`;

/** Filament strand from a spool to an outlet; animated when the printer reports this lane feeding. */
function strand(d, color, active) {
  if (!d) return '';
  const c = safeHex(color) || '#9aa6b1';
  return `<path d="${d}" fill="none" stroke="#000" stroke-opacity=".35" stroke-width="3.4" stroke-linecap="round"/>
    <path d="${d}" fill="none" stroke="${c}" stroke-width="2" stroke-linecap="round"/>
    ${active ? `<path d="${d}" fill="none" stroke="#fff" stroke-width="2" stroke-linecap="round" class="hw-flow" filter="url(#{id}glow)"/>` : ''}`;
}
const leds = (xs, y, lanes, w = 16) => xs.map((x, i) => {
  const st = lanes[i]?.status, c = LED[st] || LED.unknown;
  return `<rect x="${x - w / 2}" y="${y}" width="${w}" height="3.4" rx="1.7" fill="${c}"${ledOn(st) ? ` filter="url(#{id}glow)"` : ''}${lanes[i]?.active ? ' class="hw-led-active"' : ''}/>`;
}).join('');
// The CFS front display: temperature and humidity as the unit itself shows them (dashes when not reported).
function cfsDisplay(cx, y, env) {
  const ok = env && env.status === 'ok';
  const t = ok && Number.isFinite(env.temperature_c) ? String(Math.round(env.temperature_c)) : '--';
  const rh = ok && Number.isFinite(env.humidity_pct) ? String(Math.round(env.humidity_pct)) : '--';
  return `<rect x="${cx - 36}" y="${y}" width="72" height="26" rx="3" fill="#040608" stroke="#2a3138"/>
    <text x="${cx - 20}" y="${y + 11}" class="hw-lcd" fill="#9ef0c0" font-size="9.5">${t}°C</text>
    <text x="${cx - 20}" y="${y + 22}" class="hw-lcd" fill="#9ed8f0" font-size="9.5">${rh}%</text>
    <circle cx="${cx - 27}" cy="${y + 8}" r="2" fill="#33e06b"/><path d="M${cx - 27} ${y + 15.5}l-2 3a2 2 0 1 0 4 0z" fill="#5cb8ff"/>
    <rect x="${cx + 16}" y="${y + 5}" width="12" height="16" rx="1.5" fill="none" stroke="#9ef0c0" stroke-opacity=".5"/>`;
}
const laneXs = (n, left, pitch) => Array.from({length: n}, (_, i) => left + pitch / 2 + i * pitch);
const PITCH = 84;           // lane pitch for side-by-side 1 kg spools (64 mm wound width plus flanges and gap)

// ── units ───────────────────────────────────────────────────────────────────────────────────────
// Each returns {W, H, lanes: [{cx, cy, face?, r?}], hit: [{x, y, w, h}], back, front, name?}. All mm.
const KINDS = {
  // Creality CFS (≈ 397 × 251 mm front): a low black base with lane wells and a large smoked, rounded lid.
  'creality-cfs'(L, opt = {}) {
    // The CFS has exactly four physical internal spools. A fifth slot ("SP", the external holder) is drawn as its
    // own unit by the caller, never as a lane of this enclosure.
    // Missing slots (not yet reported) are drawn as unknown spools so the enclosure keeps its four spools.
    L = Array.from({length: 4}, (_, i) => L[i] || {status: 'unknown', colors: []});
    const n = 4, W = 397, H = 251, side = (W - n * PITCH) / 2;
    const xs = laneXs(n, side, PITCH), baseY = 150, cy = 128;
    const lid = `M10 ${baseY + 4}V74C10 32 34 9 76 9H${W - 76}C${W - 34} 9 ${W - 10} 32 ${W - 10} 74V${baseY + 4}Z`;
    return {W, H, lanes: xs.map(cx => ({cx, cy})), hit: xs.map(cx => ({x: cx - PITCH / 2 + 2, y: 18, w: PITCH - 4, h: 196})),
      back: `${floorShadow(W / 2, H - 3, W / 2 - 10)}
        <path d="${lid}" fill="url(#{id}cavity)"/>
        <path d="M18 ${baseY - 6}H${W - 18}V${baseY + 40}H18Z" fill="#06090c"/>
        ${xs.map(cx => `<ellipse cx="${cx}" cy="${cy + SPOOL.D / 2 - 4}" rx="44" ry="7" fill="#000" opacity=".7"/>`).join('')}`,
      front: `<path d="${lid}" fill="url(#{id}smoke)"/>
        <path d="${lid}" fill="url(#{id}gloss)"/>
        <path d="M10 ${baseY + 4}V74C10 32 34 9 76 9H${W - 76}C${W - 34} 9 ${W - 10} 32 ${W - 10} 74V${baseY + 4}" fill="none" stroke="#c9d1d7" stroke-opacity=".8" stroke-width="3.2"/>
        <path d="M17 ${baseY - 4}V78C17 40 38 16 78 16H${W * .46}" fill="none" stroke="#fff" stroke-opacity=".38" stroke-width="2.6" stroke-linecap="round"/>
        <rect x="${W * .13}" y="26" width="${W * .09}" height="${baseY - 40}" rx="12" fill="url(#{id}streak)" opacity=".75"/>
        <rect x="${W * .26}" y="30" width="${W * .025}" height="${baseY - 50}" rx="4" fill="url(#{id}streak)" opacity=".5"/>
        <rect x="${W * .8}" y="34" width="${W * .04}" height="${baseY - 58}" rx="6" fill="url(#{id}streak)" opacity=".4"/>
        <rect x="${W / 2 - 30}" y="${baseY - 3}" width="60" height="6" rx="3" fill="#05080b" opacity=".85"/>
        <path d="M0 ${baseY + 14}Q0 ${baseY + 2} 14 ${baseY + 2}H${W - 14}Q${W} ${baseY + 2} ${W} ${baseY + 14}V${H - 18}Q${W} ${H - 6} ${W - 14} ${H - 6}H14Q0 ${H - 6} 0 ${H - 18}Z" fill="url(#{id}black)"/>
        <path d="M0 ${baseY + 14}Q0 ${baseY + 2} 14 ${baseY + 2}H${W - 14}Q${W} ${baseY + 2} ${W} ${baseY + 14}V${H - 18}Q${W} ${H - 6} ${W - 14} ${H - 6}H14Q0 ${H - 6} 0 ${H - 18}Z" fill="url(#{id}blackside)"/>
        <path d="M6 ${baseY + 4.5}H${W - 6}" stroke="#fff" stroke-opacity=".22" stroke-width="1.2"/>
        <rect x="14" y="${baseY + 16}" width="${W - 28}" height="40" rx="7" fill="#0b0e11" stroke="#000" stroke-opacity=".6"/>
        <rect x="14.5" y="${baseY + 16.5}" width="${W - 29}" height="2" rx="1" fill="#fff" opacity=".06"/>
        ${leds(xs, baseY + 48, L, 22)}
        ${cfsDisplay(W / 2, H - 33, opt.env)}
        <text x="${W / 2}" y="${baseY - 18}" text-anchor="middle" class="hw-txt" fill="#e9eef2" fill-opacity=".72" font-size="15" letter-spacing="2">CREALITY CFS</text>
        ${xs.map(x => `<circle cx="${x}" cy="${baseY + 9}" r="1.6" fill="#e9eef2" opacity=".8"/>`).join('')}

        <rect x="22" y="${H - 7}" width="40" height="6" rx="2" fill="#030405"/><rect x="${W - 62}" y="${H - 7}" width="40" height="6" rx="2" fill="#030405"/>
        ${L.map((l, i) => l.active ? strand(`M${xs[i]} ${baseY + 42}V${baseY + 57}H${W - 4}`, l.colors?.[0], true) : '').join('')}`};
  },

  // Bambu Lab AMS (≈ 364 × 237): light grey shell, smoked lid over the top and upper front, a feeder button and
  // LED per slot on the white lower front. AMS 2 Pro: graphite shell with a vent band (heated drying).
  'bambu-ams'(L, opt = {}) {
    const n = L.length, pro = !!opt.pro, W = Math.max(pro ? 372 : 364, n * PITCH + 28), H = pro ? 262 : 237, side = (W - n * PITCH) / 2;
    const xs = laneXs(n, side, PITCH), front = H - 78, cy = front - 22;
    const shell = pro ? [[0, '#5a6168'], [.12, '#40464c'], [1, '#202428']] : [[0, '#fbfbfc'], [.12, '#eceef0'], [.85, '#cfd3d7'], [1, '#aeb4b9']];
    const ink = pro ? '#e6eaee' : '#2f353b';
    return {W, H, lanes: xs.map(cx => ({cx, cy})), hit: xs.map(cx => ({x: cx - PITCH / 2 + 2, y: 14, w: PITCH - 4, h: front + 30})),
      back: `${defs(lg('shell', shell) + lg('shellside', [[0, '#000', .25], [.06, '#000', 0], [.94, '#000', 0], [1, '#000', .25]], false))}
        ${floorShadow(W / 2, H - 2, W / 2 - 8)}
        <rect x="0" y="6" width="${W}" height="${H - 10}" rx="16" fill="url(#{id}shell)"/>
        <rect x="9" y="16" width="${W - 18}" height="${front - 10}" rx="9" fill="url(#{id}cavity)"/>
        ${xs.map(cx => `<ellipse cx="${cx}" cy="${cy + 98}" rx="42" ry="6" fill="#000" opacity=".6"/>`).join('')}`,
      front: `<rect x="9" y="16" width="${W - 18}" height="${front - 10}" rx="9" fill="url(#{id}smoke)"/>
        <rect x="9" y="16" width="${W - 18}" height="${front - 10}" rx="9" fill="url(#{id}gloss)"/>
        <rect x="9" y="16" width="${W - 18}" height="${front - 10}" rx="9" fill="none" stroke="${pro ? '#0c0f12' : '#5d666e'}" stroke-opacity=".6" stroke-width="1.6"/>
        <path d="M16 ${front - 2}V30Q16 22 26 22H${W * .55}" fill="none" stroke="#fff" stroke-opacity=".4" stroke-width="2" stroke-linecap="round"/>
        <rect x="${W * .1}" y="26" width="${W * .1}" height="${front - 36}" rx="10" fill="url(#{id}streak)" opacity=".7"/>
        <rect x="${W * .74}" y="30" width="${W * .035}" height="${front - 50}" rx="5" fill="url(#{id}streak)" opacity=".45"/>
        <path d="M0 22Q0 6 16 6H${W - 16}Q${W} 6 ${W} 22V18H0Z" fill="url(#{id}shell)"/>
        <rect x="${W / 2 - 40}" y="9" width="80" height="4" rx="2" fill="#000" opacity="${pro ? .45 : .14}"/>
        <path d="M0 ${front + 4}H${W}V${H - 18}Q${W} ${H - 4} ${W - 16} ${H - 4}H16Q0 ${H - 4} 0 ${H - 18}Z" fill="url(#{id}shell)"/>
        <rect x="0" y="6" width="${W}" height="${H - 10}" rx="16" fill="url(#{id}shellside)"/>
        <path d="M2 ${front + 4.5}H${W - 2}" stroke="#fff" stroke-opacity="${pro ? .18 : .7}" stroke-width="1.2"/>
        ${xs.map((cx, i) => `<rect x="${cx - 17}" y="${front + 14}" width="34" height="22" rx="6" fill="${pro ? '#191c20' : '#e3e6e9'}" stroke="${pro ? '#0a0c0e' : '#a8afb5'}" stroke-width="1"/>
          <circle cx="${cx}" cy="${front + 25}" r="5.5" fill="${pro ? '#0e1013' : '#2a2f34'}"/><circle cx="${cx}" cy="${front + 25}" r="2.4" fill="#05070a"/>`).join('')}
        ${leds(xs, front + 42, L, 18)}
        ${pro ? Array.from({length: 18}, (_, i) => `<rect x="${W / 2 - 88 + i * 10}" y="${H - 24}" width="5" height="9" rx="2.5" fill="#0d0f12"/>`).join('') : ''}
        <text x="${W - 16}" y="${H - 14}" text-anchor="end" class="hw-logo" fill="${ink}" font-size="11">${pro ? 'AMS 2 Pro' : 'AMS'}</text>
        <text x="16" y="${H - 14}" class="hw-txt" fill="${ink}" opacity=".7" font-size="9">Bambu Lab</text>
        ${L.map((l, i) => l.active ? strand(`M${xs[i]} ${front + 30}V${front + 58}H${W - 3}`, l.colors?.[0], true) : '').join('')}`};
  },
  'bambu-ams-2-pro'(L) { return KINDS['bambu-ams'](L, {pro: true}); },

  // Bambu Lab AMS HT (single spool, ≈ 170 × 265): graphite heated unit with a smoked lid and a vent grille.
  'bambu-ams-ht'(L) {
    const n = L.length, W = Math.max(172, n * PITCH + 70), H = 268, side = (W - n * PITCH) / 2;
    const xs = laneXs(n, side, PITCH), front = H - 70, cy = front - 22;
    return {W, H, lanes: xs.map(cx => ({cx, cy})), hit: xs.map(cx => ({x: cx - PITCH / 2 + 2, y: 14, w: PITCH - 4, h: front + 26})),
      back: `${defs(lg('shell', [[0, '#5b6167'], [.1, '#3d4247'], [1, '#1b1e21']]))}${floorShadow(W / 2, H - 2, W / 2 - 6)}
        <rect x="0" y="6" width="${W}" height="${H - 10}" rx="18" fill="url(#{id}shell)"/>
        <rect x="10" y="16" width="${W - 20}" height="${front - 10}" rx="11" fill="url(#{id}cavity)"/>`,
      front: `<rect x="10" y="16" width="${W - 20}" height="${front - 10}" rx="11" fill="url(#{id}smoke)"/>
        <rect x="10" y="16" width="${W - 20}" height="${front - 10}" rx="11" fill="url(#{id}gloss)"/>
        <rect x="10" y="16" width="${W - 20}" height="${front - 10}" rx="11" fill="none" stroke="#0b0d0f" stroke-width="1.6"/>
        <path d="M17 ${front - 4}V30Q17 23 26 23H${W * .55}" fill="none" stroke="#fff" stroke-opacity=".4" stroke-width="2" stroke-linecap="round"/>
        <path d="M0 ${front + 4}H${W}V${H - 20}Q${W} ${H - 4} ${W - 18} ${H - 4}H18Q0 ${H - 4} 0 ${H - 20}Z" fill="url(#{id}shell)"/>
        ${Array.from({length: 9}, (_, i) => `<rect x="${W / 2 - 44 + i * 10}" y="${front + 12}" width="5" height="14" rx="2.5" fill="#0d0f12"/>`).join('')}
        <circle cx="${W / 2}" cy="${front + 42}" r="7" fill="#15181b" stroke="#0a0b0d"/>
        ${leds(xs, front + 54, L, 22)}
        <text x="${W / 2}" y="${H - 12}" text-anchor="middle" class="hw-logo" fill="#e6eaee" font-size="10">AMS HT</text>
        ${L.map((l, i) => l.active ? strand(`M${xs[i]} ${front + 30}V${front + 34}H${W - 3}`, l.colors?.[0], true) : '').join('')}`};
  },

  // Bambu Lab AMS Lite: open stand, spools face-on on four angled arms around a central hub with PTFE ports.
  'bambu-ams-lite'(L) {
    const n = L.length, cols = 2, rows = Math.ceil(n / cols), R = 100, gx = 238, gy = 222;
    const W = cols * gx + 10, H = rows * gy + 70, hubX = W / 2, hubY = rows * gy / 2 + 6;
    const pos = L.map((_, i) => ({cx: 5 + gx / 2 + (i % cols) * gx, cy: 6 + R + Math.floor(i / cols) * gy, face: true, r: R}));
    return {W, H, lanes: pos, hit: pos.map(p => ({x: p.cx - R, y: p.cy - R, w: R * 2, h: R * 2})),
      back: `${defs(lg('white', [[0, '#fdfdfd'], [.5, '#e7e9eb'], [1, '#b9bfc4']]) + lg('stem', [[0, '#9aa1a7'], [.5, '#e2e5e8'], [1, '#8a9197']], false))}
        ${floorShadow(hubX, H - 6, 150, 9)}
        <rect x="${hubX - 7}" y="${hubY}" width="14" height="${H - hubY - 22}" fill="url(#{id}stem)"/>
        <path d="M${hubX - 140} ${H - 12}Q${hubX} ${H - 34} ${hubX + 140} ${H - 12}" stroke="url(#{id}white)" stroke-width="12" fill="none" stroke-linecap="round"/>
        ${pos.map(p => `<path d="M${hubX} ${hubY}L${p.cx} ${p.cy}" stroke="url(#{id}stem)" stroke-width="13" stroke-linecap="round"/>`).join('')}`,
      front: `${pos.map(p => `<circle cx="${p.cx}" cy="${p.cy}" r="16" fill="url(#{id}white)" stroke="#9aa1a7"/><circle cx="${p.cx}" cy="${p.cy}" r="5" fill="#7c848b"/>`).join('')}
        ${L.map((l, i) => strand(`M${pos[i].cx + (pos[i].cx < hubX ? 70 : -70)} ${pos[i].cy + (pos[i].cy < hubY ? 70 : -70)}Q${hubX} ${hubY} ${hubX} ${hubY}`, l.colors?.[0], l.active)).join('')}
        <rect x="${hubX - 46}" y="${hubY - 30}" width="92" height="60" rx="16" fill="url(#{id}white)" stroke="#a7aeb4"/>
        ${L.map((l, i) => { const x = hubX - 30 + i * (60 / Math.max(1, n - 1)); return `<circle cx="${f1(x)}" cy="${hubY - 12}" r="4.6" fill="#22272c"/><circle cx="${f1(x)}" cy="${hubY + 4}" r="2.4" fill="${LED[l.status] || LED.unknown}"${ledOn(l.status) ? ' filter="url(#{id}glow)"' : ''}${l.active ? ' class="hw-led-active"' : ''}/>`; }).join('')}
        <text x="${hubX}" y="${hubY + 22}" text-anchor="middle" class="hw-logo" fill="#2f353b" font-size="10">AMS lite</text>`};
  },

  // Anycubic ACE Pro (≈ 404 × 285): black body, smoked lid with a front slope, drying vents, per-lane buttons.
  'anycubic-ace'(L) {
    const n = L.length, W = Math.max(404, n * PITCH + 92), H = 285, side = 28;
    const xs = laneXs(n, side, PITCH), front = H - 84, cy = front - 18, panelX = side + n * PITCH + 10;
    return {W, H, lanes: xs.map(cx => ({cx, cy})), hit: xs.map(cx => ({x: cx - PITCH / 2 + 2, y: 16, w: PITCH - 4, h: front + 26})),
      back: `${floorShadow(W / 2, H - 3, W / 2 - 10)}
        <rect x="0" y="8" width="${W}" height="${H - 12}" rx="14" fill="url(#{id}black)"/>
        <path d="M12 ${front}V40Q12 20 32 20H${panelX - 8}V${front}Z" fill="url(#{id}cavity)"/>`,
      front: `<path d="M12 ${front}V40Q12 20 32 20H${panelX - 8}V${front}Z" fill="url(#{id}smoke)"/>
        <path d="M12 ${front}V40Q12 20 32 20H${panelX - 8}V${front}Z" fill="url(#{id}gloss)"/>
        <path d="M12 ${front}V40Q12 20 32 20H${panelX - 8}V${front}" fill="none" stroke="#a9bccb" stroke-opacity=".5" stroke-width="1.8"/>
        <path d="M19 ${front - 6}V44Q19 27 36 27H${W * .45}" fill="none" stroke="#fff" stroke-opacity=".36" stroke-width="2.2" stroke-linecap="round"/>
        <rect x="${W * .12}" y="30" width="${W * .08}" height="${front - 44}" rx="9" fill="url(#{id}streak)" opacity=".7"/>
        <rect x="${panelX}" y="20" width="${W - panelX - 12}" height="${front - 20}" rx="8" fill="#101316" stroke="#000" stroke-opacity=".5"/>
        ${Array.from({length: 11}, (_, i) => `<rect x="${panelX + 10}" y="${34 + i * 12}" width="${W - panelX - 32}" height="5" rx="2.5" fill="#050607"/>`).join('')}
        <path d="M0 ${front + 6}H${W}V${H - 18}Q${W} ${H - 4} ${W - 14} ${H - 4}H14Q0 ${H - 4} 0 ${H - 18}Z" fill="url(#{id}black)"/>
        <path d="M3 ${front + 6.5}H${W - 3}" stroke="#fff" stroke-opacity=".2"/>
        ${xs.map(cx => `<circle cx="${cx}" cy="${front + 30}" r="10" fill="#15191d" stroke="#2d343a" stroke-width="1.4"/><circle cx="${cx}" cy="${front + 30}" r="4" fill="#06080a"/>`).join('')}
        ${leds(xs, front + 48, L, 20)}
        <circle cx="${W - 34}" cy="${front + 30}" r="11" fill="#15191d" stroke="#2d343a" stroke-width="1.4"/><path d="M${W - 38} ${front + 26}q4 4 0 8m4-8q4 4 0 8m4-8q4 4 0 8" fill="none" stroke="#ff8a3d" stroke-width="1.3"/>
        <text x="22" y="${H - 16}" class="hw-logo" fill="#d7dde2" font-size="12">ANYCUBIC</text>
        <text x="${W - 22}" y="${H - 16}" text-anchor="end" class="hw-txt" fill="#9aa4ad" font-size="10">ACE PRO</text>
        ${L.map((l, i) => l.active ? strand(`M${xs[i]} ${front + 40}V${front + 60}H${W - 3}`, l.colors?.[0], true) : '').join('')}`};
  },

  // Prusa MMU3: spools on a rack, PTFE tubes into the MMU3 unit (black body, Prusa-orange idler and selector).
  'prusa-mmu3'(L) { return selector(L, 'mmu3'); },
  // Happy Hare (ERCF and similar): spools on a rack, tubes into a gate rail with a selector carriage and servo.
  'happy-hare'(L) { return selector(L, 'ercf'); },

  // BoxTurtle (AFC): an aluminium-extrusion box, spools on roller trays, a printed lane module per spool.
  afc(L) {
    const n = L.length, W = n * PITCH + 44, H = 330, side = 22, xs = laneXs(n, side, PITCH), top = 210, cy = top - 92;
    return {W, H, lanes: xs.map(cx => ({cx, cy})), hit: xs.map(cx => ({x: cx - PITCH / 2 + 2, y: cy - 102, w: PITCH - 4, h: 216})),
      back: `${defs(lg('print', [[0, '#3b4a46'], [1, '#1c2422']]) + lg('acc', [[0, '#22c39a'], [1, '#119174']]))}${floorShadow(W / 2, H - 3, W / 2 - 6)}
        ${xs.map(cx => `<circle cx="${cx - 26}" cy="${top - 4}" r="7" fill="#59636b"/><circle cx="${cx + 26}" cy="${top - 4}" r="7" fill="#59636b"/>`).join('')}`,
      front: `<rect x="0" y="${top}" width="${W}" height="14" rx="2" fill="url(#{id}alu)"/>
        <rect x="0" y="${H - 20}" width="${W}" height="14" rx="2" fill="url(#{id}alu)"/>
        <rect x="0" y="${top}" width="14" height="${H - top - 6}" fill="url(#{id}alu)"/><rect x="${W - 14}" y="${top}" width="14" height="${H - top - 6}" fill="url(#{id}alu)"/>
        <rect x="14" y="${top + 14}" width="${W - 28}" height="${H - top - 34}" fill="#121716"/>
        ${xs.map((cx, i) => `<path d="M${cx - 34} ${top + 18}h68l-6 54h-56z" fill="url(#{id}print)" stroke="#0b0f0e"/>
          <path d="M${cx - 20} ${top + 24}h40l-3 18h-34z" fill="url(#{id}acc)" opacity=".9"/>
          <circle cx="${cx}" cy="${top + 56}" r="6" fill="#0b0f0e" stroke="#4b5a56"/>`).join('')}
        ${leds(xs, top + 76, L, 22)}
        <path d="M${W / 2 - 26} ${H - 24}l8-9h36l8 9" fill="url(#{id}acc)"/>
        <text x="${W / 2}" y="${H - 9}" text-anchor="middle" class="hw-logo" fill="#1b2422" font-size="9">BOXTURTLE</text>
        ${[0, W - 14].map(x => `<rect x="${x}" y="${top}" width="14" height="14" fill="#2a3035"/><rect x="${x}" y="${H - 20}" width="14" height="14" fill="#2a3035"/>`).join('')}
        ${L.map((l, i) => l.active ? strand(`M${xs[i]} ${top + 60}V${top + 86}H${W - 2}`, l.colors?.[0], true) : '').join('')}`};
  },

  // External spool holder, e.g. the K2's side-mounted holder: bracket, spindle through the hub, runout sensor.
  external(L) {
    const n = L.length, W = 30 + n * PITCH, H = 262, xs = laneXs(n, 26, PITCH), cy = 116;
    return {W, H, lanes: xs.map(cx => ({cx, cy})), hit: xs.map(cx => ({x: cx - PITCH / 2 + 2, y: 10, w: PITCH - 4, h: 214})),
      back: `${floorShadow(W / 2 + 8, H - 4, W / 2 - 6, 6)}
        <rect x="4" y="22" width="16" height="${H - 34}" rx="4" fill="url(#{id}black)"/>
        <rect x="16" y="${cy - 5}" width="${W - 18}" height="10" rx="5" fill="url(#{id}alu)"/>`,
      front: `${xs.map(cx => `<rect x="${cx + SPOOL.W / 2 + 4}" y="${cy - 7}" width="10" height="14" rx="3" fill="#2b3237"/>`).join('')}
        <rect x="${W - 10}" y="${cy - 8}" width="8" height="16" rx="3" fill="#1b2025"/>
        <rect x="2" y="${H - 64}" width="22" height="30" rx="5" fill="#15191c" stroke="#2c3338"/>
        ${leds([13], H - 44, L.slice(0, 1), 12)}
        ${L.map((l, i) => strand(l.status === 'unloaded' ? '' : `M${xs[i]} ${cy + SPOOL.D / 2 - 6}Q${xs[i] - 10} ${H - 28} 14 ${H - 50}`, l.colors?.[0], l.active)).join('')}`};
  },
  generic(L) {
    const n = L.length, W = n * PITCH + 36, H = 250, xs = laneXs(n, 18, PITCH), front = H - 60, cy = front - 20;
    return {W, H, lanes: xs.map(cx => ({cx, cy})), hit: xs.map(cx => ({x: cx - PITCH / 2 + 2, y: 14, w: PITCH - 4, h: front + 20})),
      back: `${floorShadow(W / 2, H - 3, W / 2 - 8)}<rect x="0" y="6" width="${W}" height="${H - 10}" rx="16" fill="url(#{id}black)"/><rect x="10" y="16" width="${W - 20}" height="${front - 10}" rx="10" fill="url(#{id}cavity)"/>`,
      front: `<rect x="10" y="16" width="${W - 20}" height="${front - 10}" rx="10" fill="url(#{id}smoke)"/><rect x="10" y="16" width="${W - 20}" height="${front - 10}" rx="10" fill="url(#{id}gloss)"/>${leds(xs, front + 22, L, 20)}`};
  },
};
KINDS['external-holder'] = KINDS.external;

// Spools on a rack feeding a selector below (MMU3 unit or an ERCF-style gate rail).
function selector(L, style) {
  const n = L.length, rackW = n * PITCH + 24, cy = 112, rackY = cy + SPOOL.D / 2 + 4;
  const unitW = style === 'mmu3' ? 176 : Math.max(150, n * 30 + 96);
  const W = Math.max(rackW, unitW + 20), H = rackY + 168, xs = laneXs(n, (W - n * PITCH) / 2, PITCH);
  const ux = (W - unitW) / 2, uy = rackY + 84;
  const pitch = style === 'mmu3' ? 26 : 30, gate0 = W / 2 - (n - 1) * pitch / 2;
  const gx = i => gate0 + i * pitch;
  const act = L.findIndex(l => l.active);
  const sel = gx(act >= 0 ? act : 0);
  const tubes = L.map((l, i) => `<path d="M${xs[i]} ${rackY + 6}C${xs[i]} ${rackY + 50} ${gx(i)} ${uy - 40} ${gx(i)} ${uy + 4}" fill="none" stroke="#dfe9ef" stroke-opacity=".55" stroke-width="7" stroke-linecap="round"/>
      ${l.status === 'unloaded' ? '' : `<path d="M${xs[i]} ${rackY + 6}C${xs[i]} ${rackY + 50} ${gx(i)} ${uy - 40} ${gx(i)} ${uy + 4}" fill="none" stroke="${safeHex(l.colors?.[0]) || '#9aa6b1'}" stroke-width="2" stroke-linecap="round"/>`}`).join('');
  let unit;
  if (style === 'mmu3') {
    unit = `<rect x="${ux}" y="${uy}" width="${unitW}" height="74" rx="8" fill="url(#{id}black)"/>
      <rect x="${ux + 8}" y="${uy - 8}" width="${unitW - 16}" height="26" rx="6" fill="url(#{id}orange)" stroke="#8a3708"/>
      ${L.map((_, i) => `<circle cx="${gx(i)}" cy="${uy + 5}" r="7" fill="#24292e" stroke="#0d1012"/><circle cx="${gx(i)}" cy="${uy + 5}" r="2.5" fill="#a9b2b9"/>`).join('')}
      <rect x="${ux + 6}" y="${uy + 36}" width="${unitW - 12}" height="4" rx="2" fill="url(#{id}alu)"/><rect x="${ux + 6}" y="${uy + 50}" width="${unitW - 12}" height="4" rx="2" fill="url(#{id}alu)"/>
      <rect x="${sel - 17}" y="${uy + 28}" width="34" height="34" rx="5" fill="url(#{id}orange)" stroke="#8a3708" ${act >= 0 ? 'filter="url(#{id}glow)"' : ''}/>
      <rect x="${sel - 4}" y="${uy + 16}" width="8" height="16" rx="2" fill="#c9d1d6"/>
      <text x="${ux + unitW - 10}" y="${uy + 70}" text-anchor="end" class="hw-logo" fill="#f36d21" font-size="10">MMU3</text>`;
  } else {
    unit = `<rect x="${ux}" y="${uy + 10}" width="${unitW}" height="10" rx="2" fill="url(#{id}alu)"/>
      ${L.map((_, i) => `<rect x="${gx(i) - 12}" y="${uy - 4}" width="24" height="34" rx="3" fill="url(#{id}gate)" stroke="#0a0b0d"/><rect x="${gx(i) - 12}" y="${uy + 22}" width="24" height="5" fill="url(#{id}red)"/>`).join('')}
      <rect x="${ux}" y="${uy + 38}" width="${unitW}" height="4" rx="2" fill="url(#{id}alu)"/><rect x="${ux}" y="${uy + 50}" width="${unitW}" height="4" rx="2" fill="url(#{id}alu)"/>
      <rect x="${ux - 2}" y="${uy + 30}" width="12" height="32" rx="2" fill="#1b1f23"/><rect x="${ux + unitW - 10}" y="${uy + 30}" width="12" height="32" rx="2" fill="#1b1f23"/>
      <rect x="${sel - 18}" y="${uy + 32}" width="36" height="36" rx="4" fill="url(#{id}red)" stroke="#5c0d0d" ${act >= 0 ? 'filter="url(#{id}glow)"' : ''}/>
      <rect x="${sel - 12}" y="${uy + 66}" width="24" height="16" rx="2" fill="#2d5fa8" stroke="#183a6b"/>
      <rect x="${ux + unitW + 4}" y="${uy + 30}" width="22" height="30" rx="4" fill="#1b1f23" stroke="#3a4148"/><circle cx="${ux + unitW + 15}" cy="${uy + 45}" r="6" fill="#0b0d0f" stroke="#6b757d"/>
      <text x="${ux}" y="${uy + 94}" class="hw-logo" fill="#d7dde2" font-size="10">ERCF · Happy Hare</text>`;
  }
  return {W, H: H + 6, lanes: xs.map(cx => ({cx, cy})), hit: xs.map(cx => ({x: cx - PITCH / 2 + 2, y: 8, w: PITCH - 4, h: SPOOL.D + 10})),
    back: `${defs(lg('orange', [[0, '#ff8a3d'], [1, '#d4520c']]) + lg('red', [[0, '#d23a3a'], [1, '#8e1c1c']]) + lg('gate', [[0, '#33393f'], [1, '#15181b']]))}
      ${floorShadow(W / 2, H + 2, unitW / 2 + 20, 7)}
      <rect x="${(W - rackW) / 2}" y="${rackY}" width="${rackW}" height="10" rx="4" fill="url(#{id}alu)"/>
      ${[(W - rackW) / 2 + 6, (W + rackW) / 2 - 14].map(x => `<rect x="${x}" y="${rackY}" width="8" height="26" rx="2" fill="#4a535b"/>`).join('')}
      ${xs.map(cx => `<circle cx="${cx - 24}" cy="${rackY - 2}" r="6" fill="#59636b"/><circle cx="${cx + 24}" cy="${rackY - 2}" r="6" fill="#59636b"/>`).join('')}`,
    front: `${tubes}${unit}${act >= 0 ? strand(`M${sel} ${uy + 62}V${H}`, L[act].colors?.[0], true) : ''}
      ${leds(L.map((_, i) => gx(i)), uy - 16, L, 12)}`};
}

export const RENDERED_KINDS = Object.keys(KINDS).filter(k => k !== 'generic');

// Slots of each fixed-size filament system. A report with fewer has gaps (a Bambu tray or ACE slot missing), so the
// slots shown cannot be paired with positions on a photo. Happy Hare always lists every gate; a declared unit is known.
const FIXED_SLOTS = {'creality-cfs': 4, 'bambu-ams': 4, 'bambu-ams-2-pro': 4, 'bambu-ams-lite': 4, 'bambu-ams-ht': 1,
  'anycubic-ace': 4, 'prusa-mmu3': 5, external: 1, 'external-holder': 1};
/**
 * Whether the `count` slots shown for a unit are certainly all of its slots, in physical order, so slot positions on a
 * photo can be placed for them. Both the Live and Printers pages use this; anything not known is "no".
 * @param unit {kind, reported} (reported === false: declared by the owner, not reported by the printer)
 */
export function slotMappingReliable(unit, count) {
  if (!unit || !(count > 0)) return false;
  if (unit.reported === false) return true;
  if (unit.kind === 'happy-hare') return true;
  return FIXED_SLOTS[unit.kind] === count;
}

/**
 * Render one filament unit.
 * @param unit adapter feeder unit ({kind, name, connected})
 * @param o.lanes [{status, colors, fill, active}] in slot order
 * @param o.bays slot buttons built by the caller (same order); positioned over each spool
 * @returns {{el: HTMLElement, width: number, height: number}} width/height in mm
 */
export function renderUnit(unit, {lanes, bays, h}) {
  const kind = KINDS[unit.kind] ? unit.kind : 'generic';
  const id = 'hw' + (++uid);
  const g = KINDS[kind](lanes, {env: unit.environment});
  const spools = g.lanes.map((p, i) => {
    const lane = lanes[i] || {status: 'unknown', colors: []};   // enclosure positions without a reported slot
    return p.face ? faceSpool(lane, p.cx, p.cy, i, p.r) : bandSpool(lane, p.cx, p.cy, i);
  }).join('');
  const body = (g.back.includes('<defs>') ? '' : defs()) + g.back + `<g class="hw-spools">${spools}</g>` + g.front;
  const svg = `<svg class="hw-svg" viewBox="0 0 ${f1(g.W)} ${f1(g.H)}" preserveAspectRatio="xMidYMid meet" aria-hidden="true" xmlns="http://www.w3.org/2000/svg">${body.replaceAll('{id}', id)}</svg>`;
  const pct = (v, of) => `${(v / of * 100).toFixed(3)}%`;
  const wrap = h('div', {class: 'hw-art', style: `aspect-ratio:${f1(g.W)}/${f1(g.H)}`, html: svg});
  bays.forEach((b, i) => {
    const r = g.hit[i];
    if (!r) return;
    b.classList.add('hw-bay');
    Object.assign(b.style, {left: pct(r.x, g.W), top: pct(r.y, g.H), width: pct(r.w, g.W), height: pct(r.h, g.H)});
    wrap.append(b);
  });
  return {el: wrap, width: g.W, height: g.H};
}

/** Width (mm) the illustration of this unit would have; photos of a unit use it so all units share one scale. */
export function unitWidth(unit, laneCount) {
  const kind = KINDS[unit.kind] ? unit.kind : 'generic';
  return KINDS[kind](Array.from({length: laneCount}, () => ({status: 'unknown', colors: []})), {}).W;
}
