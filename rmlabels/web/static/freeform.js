// The Freeform editor: artwork placed anywhere on an A4 sheet, front and back.
//
// Lengths are mm from the sheet's top-left, y down; rotation is degrees clockwise about the box centre (CSS), as in
// rmlabels/layout.py. The first half is pure maths (tested in Node: tests/js/freeform.test.cjs); the second half
// is the page and only runs in a browser. The layout is saved as JSON after every change (POST /free/{pid}/layout).
'use strict';

// ── pure ──────────────────────────────────────────────────────────────────────
const SHEET_W = 210, SHEET_H = 297, MIN_MARGIN = 3, MIN_SIZE = 2, MAX_SIZE = 600, MAX_POS = 600, MAX_ITEMS = 200;
const NO_CROP = Object.freeze({l: 0, t: 0, r: 0, b: 0});

const clamp = (v, lo, hi) => Math.min(hi, Math.max(lo, v));
const round = (v, places = 6) => { const f = 10 ** places; return Math.round(v * f) / f + 0; };   // + 0: no -0
const normDeg = d => { const r = ((d % 360) + 360) % 360; return r >= 360 ? 0 : r + 0; };

// cos and sin of a clockwise turn, exact at the right angles like layout.rotated_bbox (no float dust at 90°)
function cosSin(rot) {
  const r = normDeg(rot);
  if (r % 90 === 0) return [[1, 0], [0, 1], [-1, 0], [0, -1]][r / 90];
  const a = r * Math.PI / 180;
  return [Math.cos(a), Math.sin(a)];
}

// The box that holds an item once turned about its own centre (layout.rotated_bbox).
function rotatedBox(it) {
  const [c, s] = cosSin(it.rot || 0);
  const hw = (Math.abs(it.w * c) + Math.abs(it.h * s)) / 2, hh = (Math.abs(it.w * s) + Math.abs(it.h * c)) / 2;
  const cx = it.x + it.w / 2, cy = it.y + it.h / 2;
  return {x0: cx - hw, y0: cy - hh, x1: cx + hw, y1: cy + hh};
}

function snapValue(v, step) {
  return step > 0 ? round(Math.round(v / step) * step) : v;
}

// Lines worth snapping to on one side: the sheet's edges and centre, the margins, and the other items' bounding
// box edges and centres.
function snapTargets(layout, side, skipId) {
  const m = layout.margins, x = [0, SHEET_W / 2, SHEET_W, m.l, SHEET_W - m.r], y = [0, SHEET_H / 2, SHEET_H, m.t, SHEET_H - m.b];
  for (const it of layout.items) {
    if (it.side !== side || it.id === skipId) continue;
    const b = rotatedBox(it);
    x.push(b.x0, (b.x0 + b.x1) / 2, b.x1);
    y.push(b.y0, (b.y0 + b.y1) / 2, b.y1);
  }
  return {x, y};
}

// How far to move a box so its nearest edge or centre lands on a target line (within tol mm), per axis.
function snapMove(box, targets, tol = 2) {
  const out = {dx: 0, dy: 0, guides: []};
  for (const [axis, lo, hi, d] of [['x', box.x0, box.x1, 'dx'], ['y', box.y0, box.y1, 'dy']]) {
    let best = null;
    for (const at of targets[axis] || []) {
      for (const edge of [lo, (lo + hi) / 2, hi]) {
        const gap = at - edge;
        if (Math.abs(gap) <= tol + 1e-9 && (!best || Math.abs(gap) < Math.abs(best.gap))) best = {gap, at};
      }
    }
    if (best) { out[d] = best.gap; out.guides.push({axis, at: best.at}); }
  }
  return out;
}

// Drag corner `corner` by a screen delta (mm). The delta is turned into the item's own frame, and the opposite
// corner stays put on the sheet.
function resizeCorner(it, corner, dxScreen, dyScreen, keepRatio, min = MIN_SIZE) {
  const [c, s] = cosSin(it.rot || 0);
  const u = dxScreen * c + dyScreen * s, v = -dxScreen * s + dyScreen * c;   // R(−rot) · delta
  const sx = corner.includes('e') ? 1 : -1, sy = corner.includes('s') ? 1 : -1;
  let w = it.w + sx * u, h = it.h + sy * v;
  if (keepRatio) {
    let k = Math.abs(w - it.w) / it.w >= Math.abs(h - it.h) / it.h ? w / it.w : h / it.h;
    k = clamp(k, Math.max(min / it.w, min / it.h), Math.min(MAX_SIZE / it.w, MAX_SIZE / it.h));
    w = it.w * k; h = it.h * k;
  } else {
    w = clamp(w, min, MAX_SIZE); h = clamp(h, min, MAX_SIZE);
  }
  // the fixed corner, then the new centre measured back from it
  const fu = -sx * it.w / 2, fv = -sy * it.h / 2;
  const px = it.x + it.w / 2 + fu * c - fv * s, py = it.y + it.h / 2 + fu * s + fv * c;
  const nu = -sx * w / 2, nv = -sy * h / 2;
  const cx = px - (nu * c - nv * s), cy = py - (nu * s + nv * c);
  return {...it, x: cx - w / 2, y: cy - h / 2, w, h};
}

// The clockwise angle of a point seen from a centre; 0 is straight above it.
function angleTo(cx, cy, px, py) {
  return normDeg(Math.atan2(px - cx, -(py - cy)) * 180 / Math.PI);
}

function snapAngle(deg, free) {
  return normDeg(free ? round(deg, 2) : Math.round(deg / 15) * 15);
}

// Where the whole art image goes (relative to the box, same units as the box) so the cropped part cover-fills it:
// layout.crop_clip then render.cover_clip, as the server draws it.
function artFrame(artW, artH, crop, boxW, boxH) {
  const c = crop || NO_CROP;
  let x0 = artW * c.l, y0 = artH * c.t, cw = artW - artW * c.l - artW * c.r, ch = artH - artH * c.t - artH * c.b;
  const want = boxW / boxH;
  if (cw / ch > want) { const w = ch * want; x0 += (cw - w) / 2; cw = w; }
  else { const h = cw / want; y0 += (ch - h) / 2; ch = h; }
  const k = boxW / cw;
  return {w: artW * k, h: artH * k, left: -x0 * k + 0, top: -y0 * k + 0};
}

// Undo/redo of whole layouts. A push with the same tag as the one before replaces it (arrow-key nudges are one step).
class History {
  constructor(limit = 50) { this.limit = limit; this.reset(null); }
  reset(state) { this.states = state === null ? [] : [clone(state)]; this.at = this.states.length - 1; this.tag = null; }
  push(state, tag = null) {
    this.states.length = this.at + 1;
    if (tag && tag === this.tag && this.at > 0) this.states[this.at] = clone(state);
    else this.states.push(clone(state));
    while (this.states.length > this.limit) this.states.shift();
    this.at = this.states.length - 1;
    this.tag = tag;
  }
  undo() { this.tag = null; return this.at > 0 ? clone(this.states[--this.at]) : null; }
  redo() { this.tag = null; return this.at < this.states.length - 1 ? clone(this.states[++this.at]) : null; }
}

// The page's layout token lives in the hidden #free-v, which htmx replaces out of band after uploads, artwork removals
// and prints. Keeping the element would leave us writing to a detached copy, so it is found again on every use.
function tokenField(find) {
  return {get: () => (find() || {}).value || '', set: v => { const el = find(); if (el) el.value = v; }};
}

function clone(v) { return JSON.parse(JSON.stringify(v)); }
function newId() { return 'i' + Math.random().toString(36).slice(2, 12); }

// Art in a box: the box takes the art's shape so all of it shows. Bigger art shrinks to fit inside the old box;
// smaller art keeps its natural size unless grow is on. Centred where the box was; turn, outline and z kept.
function fitInto(design, box, grow) {
  let k = Math.min(box.w / design.w, box.h / design.h);
  if (k > 1 && !grow) k = 1;
  let w = design.w * k, h = design.h * k;
  const fix = Math.max(1, MIN_SIZE / Math.min(w, h));   // very small art: up to the smallest box, same shape
  w = Math.min(w * fix, MAX_SIZE); h = Math.min(h * fix, MAX_SIZE);
  const cx = box.x + box.w / 2, cy = box.y + box.h / 2;
  return {...box, design: design.id, x: cx - w / 2, y: cy - h / 2, w, h, crop: {...NO_CROP}, border: {...box.border}};
}

// The first place, reading rows from the top-left at the snap step, where a w × h box inside the margins doesn't
// overlap the turned box of anything already on that side (touching is fine). null if there is none.
// One absolute tolerance (mm) for rounding up to the grid and for the overlap test: with two different ones, an edge a
// hair past a grid line rounded up onto that same line, still overlapped, and the scan never moved on.
function freeSpot(w, h, layout, side) {
  const m = layout.margins, step = layout.snap > 0 ? layout.snap : 1, eps = 1e-6;
  const up = v => round(Math.ceil((v - eps) / step) * step);
  const boxes = layout.items.filter(it => it.side === side).map(rotatedBox);
  const xMax = SHEET_W - m.r - w, yMax = SHEET_H - m.b - h;
  let guard = 0;
  for (let y = up(m.t); y <= yMax + eps; y = Math.max(round(y + step), up(y + eps))) {
    for (let x = up(m.l); x <= xMax + eps; ) {
      if (++guard > 1e6) throw new Error('freeSpot is not making progress');   // a bug, never a hang
      const hit = boxes.find(b => x < b.x1 - eps && x + w > b.x0 + eps && y < b.y1 - eps && y + h > b.y0 + eps);
      if (!hit) return {x, y};
      x = Math.max(round(x + step), up(hit.x1));   // past what is in the way, and always forward
    }
  }
  return null;
}

// A new item for a piece of art: natural size, made smaller if it doesn't fit inside the margins, in the first free
// spot on that side. With no room left: centred, moved 5 mm down and right for each item already there, and kept
// inside the margins.
function newItem(design, layout, existingCount, side = 'front') {
  const m = layout.margins, aw = SHEET_W - m.l - m.r, ah = SHEET_H - m.t - m.b;
  const k = Math.min(1, aw / design.w, ah / design.h);
  const w = Math.max(MIN_SIZE, design.w * k), h = Math.max(MIN_SIZE, design.h * k);
  const z = layout.items.reduce((top, it) => Math.max(top, it.z), 0) + 1;
  const step = 5 * (existingCount % 10);
  const at = freeSpot(w, h, layout, side) || {
    x: clamp(m.l + (aw - w) / 2 + step, m.l, Math.max(m.l, SHEET_W - m.r - w)),
    y: clamp(m.t + (ah - h) / 2 + step, m.t, Math.max(m.t, SHEET_H - m.b - h))};
  return {id: newId(), design: design.id, side, x: round(at.x), y: round(at.y), w, h, rot: 0,
    crop: {...NO_CROP}, border: {w: 0, color: '#000000'}, z};
}

// What a key press does. where: 'field' (typing in an input, select or textarea), 'editor' (focus is in the editor:
// an item on the sheet, the inspector) or 'page' (anywhere else). Undo and redo work anywhere but a field; keys that
// change the selected item need the focus in the editor, so an arrow key or Backspace elsewhere is never an edit.
function keyAction(e, where, selected) {
  if (where === 'field') return null;
  const mod = !!(e.meta || e.ctrl), key = e.key.length === 1 ? e.key.toLowerCase() : e.key;
  if (mod && key === 'z') return {act: e.shift ? 'redo' : 'undo'};
  if (mod && key === 'y') return {act: 'redo'};
  if (where !== 'editor' || !selected) return null;
  if (mod && key === 'd') return {act: 'duplicate'};
  const step = e.shift ? 1 : 0.1;
  const move = {ArrowLeft: [-step, 0], ArrowRight: [step, 0], ArrowUp: [0, -step], ArrowDown: [0, step]}[key];
  if (move && !mod && !e.alt) return {act: 'nudge', dx: move[0], dy: move[1]};
  if ((key === 'Delete' || key === 'Backspace') && !mod) return {act: 'remove'};
  if (key === 'Escape') return {act: 'deselect'};
  return null;
}

// A layout as one string, keys sorted at every level, so two copies compare equal whatever their key order or number
// spelling (the server stores 5 as 5.0).
function canonical(v) {
  const sort = x => Array.isArray(x) ? x.map(sort)
    : (x && typeof x === 'object') ? Object.fromEntries(Object.keys(x).sort().map(k => [k, sort(x[k])])) : x;
  return JSON.stringify(sort(v));
}

// The server refused a save as stale, or the page has come back into view: what to do, from the stored layout and this
// tab's own (all canonical strings). mine: the layout this tab wants stored (the refused body, or what is on screen);
// known: the last layout the server confirmed to this tab; sent: layouts this tab has sent.
//   current: the server already has it (a lost reply, a repeated save): take its revision.
//   resend: the server has an earlier layout of this tab's, so nobody else's work is there: take its revision, save again.
//   reload: somebody else's layout is stored and nothing here is unsaved: load it.
//   conflict: somebody else's layout is stored and this tab has changes of its own: stop and ask for a reload.
function reconcile(stored, mine, known, sent) {
  if (stored === mine) return 'current';
  if (stored === known || sent.includes(stored)) return 'resend';
  return mine === known ? 'reload' : 'conflict';
}

// htmx requests that read the stored layout (printing, saving a template, removing artwork) or send back a new token
// (uploading): the editor's unsaved changes go first.
function flushesFirst(path) {
  return /\/(print|templates|upload|designs\/\d+\/remove)$/.test(path || '');
}

// One crop edge set as a fraction, kept to 0–0.9 and so that at least 10% of the art shows across and down.
function setCrop(crop, key, value) {
  const other = {l: 'r', r: 'l', t: 'b', b: 't'}[key];
  return {...crop, [key]: round(clamp(Number(value) || 0, 0, round(0.9 - crop[other])))};
}

// An item as the server will accept it: within the limits, rounded to a micrometre, rotation in [0, 360).
function tidy(it) {
  return {...it, x: round(clamp(it.x, -MAX_POS, MAX_POS), 3), y: round(clamp(it.y, -MAX_POS, MAX_POS), 3),
    w: round(clamp(it.w, MIN_SIZE, MAX_SIZE), 3), h: round(clamp(it.h, MIN_SIZE, MAX_SIZE), 3), rot: normDeg(round(it.rot, 2))};
}

if (typeof module === 'object') {
  module.exports = {rotatedBox, snapValue, snapTargets, snapMove, resizeCorner, angleTo, snapAngle, artFrame, History,
    fitInto, freeSpot, newItem, keyAction, flushesFirst, canonical, reconcile, setCrop, tidy, tokenField};
}

// ── page ──────────────────────────────────────────────────────────────────────
if (typeof document === 'object' && document.getElementById('ff-editor')) (() => {
  const $ = id => document.getElementById(id);
  const host = $('ff-editor'), pid = host.dataset.pid, token = tokenField(() => $('free-v'));
  const scroll = host.querySelector('.ff-scroll'), sheet = $('ff-sheet');
  const itemBox = $('ff-item'), hint = $('ff-hint'), settings = $('ff-settings'), noteEl = $('ff-note');
  const toast = (msg, action, kind) => (window.showToast ? window.showToast(msg, action, kind) : console.error(msg));
  // "Can't reach the server" goes again as soon as a save gets through (an automatic resend, say)
  const offline = () => toast("Can't reach the server, so the layout isn't saved. Check your connection.", null, 'offline');
  const online = () => document.querySelector('#toast .flash[data-kind="offline"]')?.remove();
  const note = msg => { noteEl.textContent = msg; };

  let state = JSON.parse($('free-layout').textContent);
  state.grow = !!state.grow;
  const hist = new History();
  hist.reset(state);
  let side = host.dataset.side || 'front', sel = null, keepRatio = false, zoom = 1, k = 2;
  let designs = new Map(), overlay = null, guides = null, drag = null, gesture = null;

  const div = (cls, text) => { const d = document.createElement('div'); d.className = cls; if (text) d.textContent = text; return d; };
  const px = mm => mm * k + 'px';
  const find = id => state.items.find(it => it.id === id);
  const node = id => sheet.querySelector(`.ff-item[data-id="${CSS.escape(id)}"]`);
  const name = it => it.design == null ? 'Empty box' : (designs.get(it.design) || {}).name || `Design ${it.design}`;
  const ordered = s => state.items.map((it, n) => [it, n]).filter(([it]) => it.side === s)
    .sort((a, b) => a[0].z - b[0].z || a[1] - b[1]).map(([it]) => it);

  function readDesigns() {
    const before = JSON.stringify([...designs]);
    designs = new Map([...document.querySelectorAll('#free-designs li[data-design]')].map(li => [Number(li.dataset.design), {
      id: Number(li.dataset.design), name: li.dataset.name, w: parseFloat(li.dataset.w) || 0, h: parseFloat(li.dataset.h) || 0}]));
    return before !== JSON.stringify([...designs]);
  }

  // ── drawing ──
  function fit() {
    const cs = getComputedStyle(scroll);
    const avail = scroll.clientWidth - parseFloat(cs.paddingLeft) - parseFloat(cs.paddingRight);
    k = Math.max(0.5, avail / SHEET_W) * zoom;
  }

  function artUrl(d, it) {
    const f = artFrame(d.w, d.h, it.crop, it.w, it.h);
    const need = k * (window.devicePixelRatio || 1) * 25.4 * f.w / d.w;   // screen pixels per inch of the art
    return `/free/${pid}/art/${d.id}.png?dpi=${need <= 50 ? 50 : need <= 100 ? 100 : 150}`;
  }

  function buildItem(it, ghost) {
    const el = div('ff-item');
    el.dataset.id = it.id;
    if (!ghost) {
      el.tabIndex = 0;
      el.setAttribute('role', 'button');
      el.setAttribute('aria-pressed', 'false');
    }
    const inner = el.appendChild(div('ff-crop'));
    const d = designs.get(it.design);
    if (it.design == null) {
      el.classList.add('ff-empty');
      inner.append(div('ff-text', 'Empty: tap artwork to fill'));
    } else if (d && d.w && d.h) {
      const img = inner.appendChild(document.createElement('img'));
      img.alt = ''; img.draggable = false; img.decoding = 'async'; img.src = artUrl(d, it);
    } else {
      el.classList.add('ff-empty');
      inner.append(div('ff-text', 'Artwork missing'));
    }
    if (it.border.w > 0) el.append(div('ff-outline'));
    place(el, it);
    return el;
  }

  function place(el, it) {
    Object.assign(el.style, {left: px(it.x), top: px(it.y), width: px(it.w), height: px(it.h),
      transform: it.rot ? `rotate(${it.rot}deg)` : ''});
    const img = el.querySelector('img'), d = designs.get(it.design);
    if (img && d) {
      const f = artFrame(d.w, d.h, it.crop, it.w, it.h);
      Object.assign(img.style, {left: px(f.left), top: px(f.top), width: px(f.w), height: px(f.h)});
    }
    const o = el.querySelector('.ff-outline');
    if (o) Object.assign(o.style, {inset: px(-it.border.w / 2), borderWidth: px(it.border.w), borderColor: it.border.color});
    if (el.tabIndex === 0) el.setAttribute('aria-label', `${name(it)}, ${round(it.x, 1)} mm from the left, ${round(it.y, 1)} mm from the top`);
    if (it.id === sel && overlay && el.parentNode === sheet) {
      Object.assign(overlay.style, {left: el.style.left, top: el.style.top, width: el.style.width, height: el.style.height,
        transform: el.style.transform});
      overlay.classList.toggle('ff-small', Math.min(it.w, it.h) * k < 80);   // touch: one handle, so the rest can be dragged
    }
  }

  function rect(cls, x, y, w, h) {
    const r = div(cls);
    Object.assign(r.style, {left: px(x), top: px(y), width: px(w), height: px(h)});
    return r;
  }

  function render() {
    const focused = document.activeElement && document.activeElement.classList.contains('ff-item') ? document.activeElement.dataset.id : null;
    fit();
    sheet.style.width = px(SHEET_W); sheet.style.height = px(SHEET_H);
    sheet.setAttribute('aria-label', `The ${side} of the sheet`);
    sheet.replaceChildren();
    if (side === 'back') {   // what is on the front, seen through the paper once it is turned over
      const ghost = sheet.appendChild(div(`ff-ghost ${state.flip}`));
      ghost.setAttribute('aria-hidden', 'true');
      for (const it of ordered('front')) ghost.append(buildItem(it, true));
    }
    for (const it of ordered(side)) sheet.append(buildItem(it, false));
    const m = state.margins;
    sheet.append(rect('ff-limit', MIN_MARGIN, MIN_MARGIN, SHEET_W - 2 * MIN_MARGIN, SHEET_H - 2 * MIN_MARGIN),
      rect('ff-margin', m.l, m.t, SHEET_W - m.l - m.r, SHEET_H - m.t - m.b));
    guides = sheet.appendChild(div('ff-guides'));
    overlay = sheet.appendChild(div('ff-overlay'));
    for (const c of ['nw', 'ne', 'sw', 'se']) {
      const h = overlay.appendChild(div(`ff-h ff-h-${c}`));
      h.dataset.corner = c;
    }
    overlay.append(div('ff-rot'));
    if (sel && (!find(sel) || find(sel).side !== side)) sel = null;
    select(sel);
    renderSettings();
    if (focused && node(focused)) node(focused).focus({preventScroll: true});
  }

  function select(id) {
    sel = id;
    for (const el of sheet.querySelectorAll('.ff-item[aria-pressed="true"]')) el.setAttribute('aria-pressed', 'false');
    const el = id && node(id);
    overlay.hidden = !el;
    if (el) { el.setAttribute('aria-pressed', 'true'); place(el, find(id)); }
    renderInspector();
  }

  function showGuides(list) {
    guides.replaceChildren(...list.map(g => {
      const l = div(`ff-guide ${g.axis}`);
      l.style[g.axis === 'x' ? 'left' : 'top'] = px(g.at);
      return l;
    }));
  }

  function showWarnings(list) {
    $('ff-warnings').replaceChildren(...list.map(w => { const li = document.createElement('li'); li.textContent = w; return li; }));
  }

  // ── inspector and sheet settings ──
  const field = (box, key) => box.querySelector(`[data-k="${key}"]`);
  const setValue = (input, v) => { if (input) input.value = v; };

  function renderInspector() {
    const it = sel && find(sel);
    itemBox.hidden = !it;
    hint.hidden = !!it;
    if (it) {
      $('ff-item-name').textContent = name(it);
      for (const key of ['x', 'y', 'w', 'h']) setValue(field(itemBox, key), round(it[key], 2));
      setValue(field(itemBox, 'rot'), round(it.rot, 1));
      for (const key of 'ltrb') {
        const input = field(itemBox, 'crop-' + key);
        setValue(input, round(it.crop[key] * 100, 1));
        input.disabled = it.design == null;
      }
      setValue(field(itemBox, 'bw'), round(it.border.w, 2));
      setValue(field(itemBox, 'bc'), it.border.color);
      field(itemBox, 'ratio').checked = keepRatio;
    }
    $('ff-undo').disabled = hist.at <= 0;
    $('ff-redo').disabled = hist.at >= hist.states.length - 1;
  }

  function renderSettings() {
    for (const key of 'trbl') setValue(field(settings, 'm-' + key), state.margins[key]);
    setValue(field(settings, 'snap'), String(state.snap));
    setValue(field(settings, 'flip'), state.flip);
    field(settings, 'marks').checked = state.marks;
    field(settings, 'grow').checked = state.grow;
  }

  // ── changes, undo and saving ──
  // Every change goes through commit: one step of undo, then a save 400 ms later. rebuild=false when the item's
  // element has already been moved into place (dragging), so the element under the pointer isn't replaced.
  function commit(tag = null, rebuild = true) {
    state.items = state.items.map(tidy);
    hist.push(state, tag);
    if (rebuild) render();
    else { const it = sel && find(sel); if (it && node(it.id)) place(node(it.id), it); renderInspector(); }
    scheduleSave();
  }

  function restore(s) {
    if (!s) return;
    state = s;
    render();
    scheduleSave();
  }

  // rev is the stored layout this editor's state is based on; every save says so (If-Match), and the server refuses one
  // based on an older layout. A refusal isn't always another tab's work: it can be this tab's own keepalive, a reply
  // that got lost, or a save sent before the last one's answer. So the stored layout is fetched and compared (reconcile):
  // only somebody else's layout over changes of ours is a conflict. Then nothing more is saved here (stale): the
  // #ff-stale bar stays up, whatever else the page says, until the page is loaded again.
  // known: the last layout the server confirmed (canonical); sent: what this tab has sent lately.
  let timer = null, inflight = null, dirty = false, lastOk = true, rev = host.dataset.rev || '', stale = false;
  let known = canonical(state), sent = [];
  const staleBar = $('ff-stale');
  const reload = () => location.reload();
  staleBar.querySelector('[data-reload]').addEventListener('click', reload);
  function scheduleSave() {
    dirty = true; clearTimeout(timer); timer = stale ? null : setTimeout(flush, 400);
    if (stale) showStale();   // every change made while stale says again that it isn't being kept
  }
  function remember(body) { sent.push(canonical(JSON.parse(body))); if (sent.length > 30) sent.shift(); }

  function showStale(message) {
    stale = true;
    staleBar.hidden = false;
    if (message || !document.querySelector('#toast .flash button.go')) {
      toast(message || 'This layout was changed in another tab or on another device. Tap Reload to see it.',
        {label: 'Reload', run: reload, primary: true});
    }
  }

  async function storedNow() {
    const r = await fetch(`/free/${pid}/layout.json`, {cache: 'no-store'});
    if (!r.ok) throw new Error(String(r.status));
    return r.json();
  }

  // Send whatever hasn't been saved yet and wait for it. Resolves true when the server has the layout on screen.
  async function flush() {
    clearTimeout(timer); timer = null;
    while (inflight) await inflight;
    if (stale) { if (dirty) showStale(); return !dirty; }
    if (!dirty) return lastOk;
    dirty = false;
    inflight = send(JSON.stringify(state));
    lastOk = await inflight;
    inflight = null;
    if (!lastOk) dirty = true;   // try again with the next change, or before printing
    return lastOk;
  }

  async function send(body, again = false) {
    try {
      remember(body);
      const r = await fetch(`/free/${pid}/layout`, {method: 'POST', headers: saveHeaders(), body});
      let reply = null;
      try { reply = await r.json(); } catch (e) { /* not JSON: reported below */ }
      if (reply && reply.stale) return settle(body, reply.error, again);
      if (!r.ok || !reply || typeof reply.token !== 'string') {
        toast(reply && reply.error ? `The layout wasn't saved: ${reply.error}` : `The layout wasn't saved (the server answered ${r.status}).`);
        return false;
      }
      token.set(reply.token);
      rev = reply.rev;
      known = canonical(JSON.parse(body));
      online();
      showWarnings(reply.warnings || []);
      return true;
    } catch (e) {
      offline();
      return false;
    }
  }

  // A save was refused as stale: look at what is stored before calling it a conflict.
  async function settle(body, message, again) {
    let now;
    try { now = await storedNow(); } catch (e) { offline(); return false; }
    const mine = canonical(JSON.parse(body)), v = reconcile(canonical(now.layout), mine, known, sent);
    if (v === 'current') { rev = now.rev; token.set(now.token); known = mine; online(); return true; }
    if (v === 'resend' && !again) { rev = now.rev; return send(body, true); }
    showStale(message);
    return false;
  }

  function saveHeaders() { return {'Content-Type': 'application/json', 'If-Match': rev}; }

  // Leaving the page: send what is left without waiting (keepalive outlives the page). It counts as sent: if the
  // page comes back from the back button's cache, checkCurrent finds out whether it landed.
  addEventListener('pagehide', () => {
    if ((!timer && !dirty) || stale) return;
    clearTimeout(timer); timer = null;
    const body = JSON.stringify(state);
    remember(body);
    fetch(`/free/${pid}/layout`, {method: 'POST', headers: saveHeaders(), body, keepalive: true});
    dirty = false;
  });

  // Coming back to this page (another app, another tab, or the back button's page cache): compare with what is
  // stored. Ours, or an earlier layout of ours: carry on (saving what didn't land). Somebody else's: load it, unless
  // there are changes here, which is a conflict.
  async function checkCurrent() {
    const busy = () => timer || inflight || stale || drag || gesture;
    if (busy()) return;
    let now;
    try { now = await storedNow(); } catch (e) { return; }   // offline: the next save says so
    if (busy()) return;
    const v = reconcile(canonical(now.layout), canonical(state), known, sent);
    if (v === 'current') {
      const ours = canonical(state) !== known;   // a save of ours whose answer never came (a keepalive) explains a new token
      rev = now.rev; known = canonical(now.layout); dirty = false;
      if (ours) token.set(now.token);
      else if (now.token !== token.get()) reload();   // the artwork or the prints changed elsewhere
    } else if (v === 'resend') { rev = now.rev; token.set(now.token); scheduleSave(); }
    else if (v === 'reload') reload();
    else showStale();
  }
  document.addEventListener('visibilitychange', () => {
    if (document.hidden) { if (timer || dirty) flush(); } else checkCurrent();
  });
  addEventListener('pageshow', e => { if (e.persisted) checkCurrent(); });

  // Printing, saving a template and removing artwork all read the stored layout: send ours first, and don't go
  // ahead if that fails (the toast says why).
  document.body.addEventListener('htmx:confirm', e => {
    if (!flushesFirst(e.detail.path)) return;
    if (!timer && !inflight && !dirty) return;
    e.preventDefault();
    flush().then(ok => { if (ok) e.detail.issueRequest(true); });
  });

  // Artwork was removed: the server emptied its boxes and sends the layout as it now is.
  document.body.addEventListener('free-layout', e => {
    clearTimeout(timer); timer = null; dirty = false;
    state = e.detail.layout;
    state.grow = !!state.grow;
    token.set(e.detail.token);
    rev = e.detail.rev || rev;
    known = canonical(state);
    hist.reset(state);
    readDesigns();
    render();
    dirty = true; flush();   // an unchanged save, for the warnings
  });

  document.body.addEventListener('htmx:afterSettle', e => {
    if (e.target.id === 'free-designs' && readDesigns()) render();
  });

  // An upload or a print put a new token in #free-v while a save was on its way: whichever answer came last may
  // describe an older state, so save once more for a token that matches both.
  document.body.addEventListener('htmx:oobAfterSwap', e => {
    if (e.target.id === 'free-v' && inflight) scheduleSave();
  });

  // ── editing ──
  const current = () => sel && find(sel);

  function useDesign(id) {
    const d = designs.get(id);
    if (!d) return;
    if (!d.w || !d.h) { toast(`${d.name} can't be placed: its file can't be read.`); return; }
    const it = current();
    if (it) {
      state.items[state.items.indexOf(it)] = fitInto(d, it, state.grow);
      note(it.design == null ? `Filled the box with ${d.name}.` : `Swapped the artwork for ${d.name}.`);
    } else {
      if (state.items.length >= MAX_ITEMS) { toast(`A layout can have at most ${MAX_ITEMS} items.`); return; }
      const added = newItem(d, state, state.items.filter(i => i.side === side).length, side);
      state.items.push(added);   // not selected, so tapping more artwork adds more rather than swapping this one
      note(`Added ${d.name} to the ${side}. Tap it on the sheet to change it.`);
    }
    commit();
    if (matchMedia('(max-width: 800px)').matches) scroll.scrollIntoView({behavior: 'smooth', block: 'start'});
  }

  function duplicate() {
    const it = current();
    if (!it) return;
    if (state.items.length >= MAX_ITEMS) { toast(`A layout can have at most ${MAX_ITEMS} items.`); return; }
    const copy = {...clone(it), id: newId(), x: it.x + 5, y: it.y + 5, z: state.items.reduce((t, i) => Math.max(t, i.z), 0) + 1};
    state.items.splice(state.items.indexOf(it) + 1, 0, copy);
    sel = copy.id;
    commit();
    node(sel).focus({preventScroll: true});
  }

  function remove() {
    const it = current();
    if (!it) return;
    state.items = state.items.filter(i => i !== it);
    sel = null;
    commit();
    note(`Removed ${name(it)}. Undo brings it back.`);
  }

  // One step up or down the drawing order on this side.
  function restack(dir) {
    const list = ordered(side), at = list.indexOf(current()), to = at + dir;
    if (at < 0 || to < 0 || to >= list.length) return;
    list.forEach((it, n) => { it.z = n + 1; });
    [list[at].z, list[to].z] = [list[to].z, list[at].z];
    commit();
  }

  itemBox.addEventListener('change', e => {
    const key = e.target.dataset.k, it = current();
    if (!key || !it) return;
    if (key === 'ratio') { keepRatio = e.target.checked; return; }
    if (key === 'bc') { it.border = {...it.border, color: e.target.value.toLowerCase()}; commit(); return; }
    const n = parseFloat(e.target.value);
    if (!Number.isFinite(n)) { renderInspector(); return; }
    if (key === 'x' || key === 'y') it[key] = n;
    else if (key === 'w' || key === 'h') {
      const r = it.w / it.h, v = clamp(n, MIN_SIZE, MAX_SIZE);
      it[key] = v;
      if (keepRatio) { if (key === 'w') it.h = clamp(v / r, MIN_SIZE, MAX_SIZE); else it.w = clamp(v * r, MIN_SIZE, MAX_SIZE); }
    } else if (key === 'rot') it.rot = normDeg(n);
    else if (key.startsWith('crop-')) it.crop = setCrop(it.crop, key.slice(5), n / 100);
    else if (key === 'bw') it.border = {...it.border, w: clamp(n, 0, 10)};
    commit();   // the fields are filled in again from the item, tidied
  });

  itemBox.addEventListener('click', e => {
    const act = e.target.closest('[data-act]')?.dataset.act, it = current();
    if (!act || !it) return;
    if (act === 'rot-ccw' || act === 'rot-cw') { it.rot = normDeg(Math.round(it.rot + (act === 'rot-cw' ? 90 : -90))); commit(); }
    else if (act === 'forward') restack(1);
    else if (act === 'backward') restack(-1);
    else if (act === 'duplicate') duplicate();
  });
  $('ff-remove').addEventListener('armed', remove);   // two-step: app.js sends "armed" on the second tap

  settings.addEventListener('change', e => {
    const key = e.target.dataset.k;
    if (!key) return;
    if (key.startsWith('m-')) {
      const n = parseFloat(e.target.value);
      if (Number.isFinite(n)) state.margins = {...state.margins, [key.slice(2)]: clamp(n, MIN_MARGIN, 50)};
    } else if (key === 'snap') state.snap = parseFloat(e.target.value);
    else if (key === 'flip') state.flip = e.target.value;
    else if (key === 'marks' || key === 'grow') state[key] = e.target.checked;
    commit();
  });

  $('ff-undo').addEventListener('click', () => restore(hist.undo()));
  $('ff-redo').addEventListener('click', () => restore(hist.redo()));
  const setZoom = z => { zoom = clamp(z, 0.5, 4); render(); };
  $('ff-zoom-out').addEventListener('click', () => setZoom(zoom / 1.25));
  $('ff-zoom-fit').addEventListener('click', () => setZoom(1));
  $('ff-zoom-in').addEventListener('click', () => setZoom(zoom * 1.25));

  $('ff-preview').addEventListener('click', async () => {
    if (!state.items.some(i => i.side === side && i.design != null)) { note(`Nothing on the ${side} will print yet.`); return; }
    if (!(await flush())) return;
    const dialog = $('zoom'), img = dialog.querySelector('img');
    img.alt = `Print preview of the ${side}`;
    img.src = `/free/${pid}/preview/${side}.png?v=${encodeURIComponent(token.get())}&dpi=150`;
    dialog.showModal();
  });

  for (const tab of document.querySelectorAll('[role="tab"][data-side]')) {
    tab.addEventListener('click', () => {
      side = tab.dataset.side;
      host.dataset.side = side;
      host.setAttribute('aria-labelledby', tab.id);
      for (const t of document.querySelectorAll('[role="tab"][data-side]')) t.setAttribute('aria-selected', String(t === tab));
      sel = null;
      render();
    });
  }

  $('free-designs').addEventListener('click', e => {
    const pick = e.target.closest('[data-pick]');
    if (pick) useDesign(Number(pick.closest('li[data-design]').dataset.design));
  });

  // Selecting: on the pointer going down, so a drag can start in the same movement. The item's element is not
  // replaced, which would lose the pointer.
  sheet.addEventListener('pointerdown', e => {
    if (e.target.closest('.ff-h, .ff-rot')) return;
    const el = e.target.closest('.ff-item');
    if (el && el.parentNode === sheet) {
      e.preventDefault();   // no native focus scroll; focus without scrolling instead
      if (el.dataset.id !== sel) select(el.dataset.id);
      el.focus({preventScroll: true});
    } else if (sel) {
      select(null);
    }
  });
  sheet.addEventListener('focusin', e => {
    const el = e.target.closest('.ff-item');
    if (el && el.dataset.id !== sel) select(el.dataset.id);
  });

  document.addEventListener('keydown', e => {
    if (document.querySelector('dialog[open]')) return;
    const at = document.activeElement, t = e.target.closest ? e.target : at;
    const where = (t && t.closest && t.closest('input, select, textarea, [contenteditable]')) ? 'field'
      : (at && host.contains(at)) ? 'editor' : 'page';
    const a = keyAction({key: e.key, meta: e.metaKey, ctrl: e.ctrlKey, shift: e.shiftKey, alt: e.altKey}, where, !!current());
    if (!a) return;
    if (a.act !== 'deselect') e.preventDefault();
    if (a.act === 'undo') restore(hist.undo());
    else if (a.act === 'redo') restore(hist.redo());
    else if (a.act === 'duplicate') duplicate();
    else if (a.act === 'remove') remove();
    else if (a.act === 'deselect') select(null);
    else if (a.act === 'nudge') { const it = current(); it.x += a.dx; it.y += a.dy; commit('nudge:' + it.id, false); }
  });

  // ── pointer: move, resize, turn, pinch ──
  if (window.interact) {
    const tol = () => Math.max(2, 6 / k);   // at least 2 mm, and never less than 6 screen pixels

    interact('.ff-sheet > .ff-item')
      .draggable({listeners: {
        start(e) {
          select(e.target.dataset.id);
          drag = {id: sel, start: clone(current()), ax: 0, ay: 0, targets: snapTargets(state, side, sel)};
        },
        move(e) {
          if (!drag) return;
          drag.ax += e.dx; drag.ay += e.dy;
          const it = find(drag.id);
          it.x = drag.start.x + drag.ax / k; it.y = drag.start.y + drag.ay / k;
          let lines = [];
          if (!e.altKey) {   // Alt (Option) moves freely
            const s = snapMove(rotatedBox(it), drag.targets, tol());
            it.x = s.guides.some(g => g.axis === 'x') ? it.x + s.dx : snapValue(it.x, state.snap);
            it.y = s.guides.some(g => g.axis === 'y') ? it.y + s.dy : snapValue(it.y, state.snap);
            lines = s.guides;
          }
          showGuides(lines);
          place(e.target, it);
          renderInspector();
        },
        end() { showGuides([]); if (drag) commit(null, false); drag = null; },
      }})
      .gesturable({listeners: {
        start(e) { select(e.target.dataset.id); gesture = {id: sel, start: clone(current()), angle: e.angle}; },
        move(e) {
          if (!gesture) return;
          const s = gesture.start, it = find(gesture.id);
          const f = clamp(e.scale, Math.max(MIN_SIZE / s.w, MIN_SIZE / s.h), Math.min(MAX_SIZE / s.w, MAX_SIZE / s.h));
          const cx = s.x + s.w / 2, cy = s.y + s.h / 2;
          Object.assign(it, {w: s.w * f, h: s.h * f, x: cx - s.w * f / 2, y: cy - s.h * f / 2, rot: normDeg(s.rot + e.angle - gesture.angle)});
          place(e.target, it);
          renderInspector();
        },
        end() { if (gesture) commit(null, false); gesture = null; },
      }});

    interact('.ff-h').draggable({listeners: {
      start(e) { drag = {id: sel, start: clone(current()), ax: 0, ay: 0, corner: e.target.dataset.corner}; },
      move(e) {
        if (!drag) return;
        drag.ax += e.dx; drag.ay += e.dy;
        const it = find(drag.id);
        Object.assign(it, resizeCorner(drag.start, drag.corner, drag.ax / k, drag.ay / k, keepRatio || e.shiftKey));
        place(node(drag.id), it);
        renderInspector();
      },
      end() { if (drag) commit(null, false); drag = null; },
    }});

    interact('.ff-rot').draggable({listeners: {
      start() {
        const r = node(sel).getBoundingClientRect();
        drag = {id: sel, cx: r.left + r.width / 2, cy: r.top + r.height / 2};
      },
      move(e) {
        if (!drag) return;
        const it = find(drag.id);
        it.rot = snapAngle(angleTo(drag.cx, drag.cy, e.clientX, e.clientY), e.shiftKey);   // Shift turns freely
        place(node(drag.id), it);
        renderInspector();
      },
      end() { if (drag) commit(null, false); drag = null; },
    }});
  }

  if (window.ResizeObserver) {
    const bar = $('free-status');   // fixed at the bottom on a phone: the page keeps room to scroll past it
    new ResizeObserver(() => document.documentElement.style.setProperty('--ff-bar', bar.offsetHeight + 'px')).observe(bar);
    let width = 0;
    new ResizeObserver(() => {
      if (scroll.clientWidth !== width && !drag && !gesture) { width = scroll.clientWidth; render(); }
    }).observe(scroll);
  }

  readDesigns();
  render();
})();
