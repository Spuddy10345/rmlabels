// Pure maths of the Freeform editor (rmlabels/web/static/freeform.js). Run: node --test tests/js/freeform.test.cjs
const test = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');
const F = require(path.join(__dirname, '..', '..', 'rmlabels', 'web', 'static', 'freeform.js'));

const near = (a, b, eps = 1e-9) => assert.ok(Math.abs(a - b) <= eps, `${a} is not ${b}`);
const nearBox = (a, b, eps = 1e-9) => { for (const k of Object.keys(b)) near(a[k], b[k], eps); };
const item = (o = {}) => ({id: 'a1', design: 1, side: 'front', x: 0, y: 0, w: 100, h: 50, rot: 0,
  crop: {l: 0, t: 0, r: 0, b: 0}, border: {w: 0, color: '#000000'}, z: 1, ...o});
const LAYOUT = {v: 1, margins: {t: 5, r: 5, b: 5, l: 5}, snap: 1, flip: 'long', marks: false, grow: false, items: []};

// the corner of a (possibly turned) item, on the sheet: same maths as render._corners
function corner(it, sx, sy) {
  const cx = it.x + it.w / 2, cy = it.y + it.h / 2, a = it.rot * Math.PI / 180;
  const u = sx * it.w / 2, v = sy * it.h / 2;
  return [cx + u * Math.cos(a) - v * Math.sin(a), cy + u * Math.sin(a) + v * Math.cos(a)];
}

test('rotatedBox matches layout.rotated_bbox (the Task 1 cases)', () => {
  assert.deepEqual(F.rotatedBox(item()), {x0: 0, y0: 0, x1: 100, y1: 50});
  assert.deepEqual(F.rotatedBox(item({rot: 90})), {x0: 25, y0: -25, x1: 75, y1: 75});
  const b = F.rotatedBox(item({rot: 45}));
  near(b.x1 - b.x0, 150 / Math.SQRT2);
  near((b.x0 + b.x1) / 2, 50); near((b.y0 + b.y1) / 2, 25);
  assert.deepEqual(F.rotatedBox(item({rot: 180})), {x0: 0, y0: 0, x1: 100, y1: 50});
  assert.deepEqual(F.rotatedBox(item({rot: 270})), {x0: 25, y0: -25, x1: 75, y1: 75});
});

test('snapValue rounds to the step; step 0 leaves it alone', () => {
  assert.equal(F.snapValue(12.26, 0.5), 12.5);
  assert.equal(F.snapValue(12.26, 0), 12.26);
  assert.equal(F.snapValue(7.4, 5), 5);
  assert.equal(F.snapValue(0.3, 0.1), 0.3);   // no float dust
});

test('snapMove snaps an edge within 2 mm of a line, not one 2.6 mm away', () => {
  const targets = {x: [0, 5, 105, 205, 210], y: [0, 5, 148.5, 292, 297]};
  const close = F.snapMove({x0: 6.4, y0: 50, x1: 26.4, y1: 70}, targets);
  near(close.dx, -1.4); assert.equal(close.dy, 0);
  assert.deepEqual(close.guides, [{axis: 'x', at: 5}]);
  const far = F.snapMove({x0: 7.6, y0: 50, x1: 27.6, y1: 70}, targets);
  assert.equal(far.dx, 0); assert.deepEqual(far.guides, []);
});

test('snapMove uses the centre and the nearest line on each axis', () => {
  const s = F.snapMove({x0: 94, y0: 140, x1: 115, y1: 160}, {x: [105], y: [148.5, 160.5]});
  near(s.dx, 0.5);   // centre 104.5 → 105
  near(s.dy, 0.5);   // bottom 160 → 160.5 beats the middle 150 → 148.5
  assert.deepEqual(s.guides, [{axis: 'x', at: 105}, {axis: 'y', at: 160.5}]);
});

test('snapTargets: sheet edges and centre, margins, and the other items on the same side', () => {
  const lay = {...LAYOUT, items: [item({id: 'me'}), item({id: 'o', x: 50, y: 60, w: 20, h: 10}),
    item({id: 'b', side: 'back', x: 33, y: 33})]};
  const t = F.snapTargets(lay, 'front', 'me');
  for (const x of [0, 5, 105, 205, 210, 50, 60, 70]) assert.ok(t.x.includes(x), `x ${x}`);
  for (const y of [0, 5, 148.5, 292, 297, 60, 65, 70]) assert.ok(t.y.includes(y), `y ${y}`);
  assert.ok(!t.x.includes(33) && !t.x.includes(100));   // not the back's item, not itself
});

test('resizeCorner se at 0° grows w and h by the delta', () => {
  const r = F.resizeCorner(item({x: 10, y: 20, w: 40, h: 30}), 'se', 5, 7, false);
  assert.deepEqual([r.x, r.y, r.w, r.h], [10, 20, 45, 37]);
});

test('resizeCorner at 90°: a screen move down grows the width', () => {
  const it = item({x: 10, y: 20, w: 40, h: 30, rot: 90});
  const r = F.resizeCorner(it, 'se', 0, 10, false);
  near(r.w, 50); near(r.h, 30); assert.equal(r.rot, 90);
});

test('resizeCorner keeps the opposite corner where it was, at any angle', () => {
  for (const rot of [0, 30, 90, 137, 270]) {
    for (const [c, sx, sy] of [['se', -1, -1], ['nw', 1, 1], ['ne', -1, 1], ['sw', 1, -1]]) {
      const it = item({x: 40, y: 60, w: 50, h: 30, rot});
      const r = F.resizeCorner(it, c, 8, -3, false);
      const [ax, ay] = corner(it, sx, sy), [bx, by] = corner(r, sx, sy);
      near(ax, bx, 1e-9); near(ay, by, 1e-9);
    }
  }
});

test('resizeCorner with keepRatio keeps the shape; it never goes under the minimum', () => {
  const r = F.resizeCorner(item({w: 40, h: 20}), 'se', 10, 0, true);
  near(r.w / r.h, 2); near(r.w, 50);
  const tiny = F.resizeCorner(item({w: 40, h: 20}), 'se', -100, -100, false);
  assert.equal(tiny.w, 2); assert.equal(tiny.h, 2);
  const tinyRatio = F.resizeCorner(item({w: 40, h: 20}), 'nw', 100, 100, true);
  near(tinyRatio.w / tinyRatio.h, 2); assert.ok(tinyRatio.h >= 2);
});

test('angleTo: 0 straight above the centre, clockwise', () => {
  near(F.angleTo(0, 0, 0, -10), 0);
  near(F.angleTo(0, 0, 10, 0), 90);
  near(F.angleTo(0, 0, 0, 10), 180);
  near(F.angleTo(0, 0, -10, 0), 270);
});

test('snapAngle: 15° steps unless free, always in [0, 360)', () => {
  assert.equal(F.snapAngle(37, false), 30);
  assert.equal(F.snapAngle(37, true), 37);
  assert.equal(F.snapAngle(-10, false), 345);
  assert.equal(F.snapAngle(359, false), 0);
  assert.equal(F.snapAngle(-90, true), 270);
});

test('artFrame: no crop, same shape: the art fills the box', () => {
  assert.deepEqual(F.artFrame(100, 50, {l: 0, t: 0, r: 0, b: 0}, 60, 30), {w: 60, h: 30, left: 0, top: 0});
});

test('artFrame: cropping the left half shows the right half (cover-fit)', () => {
  assert.deepEqual(F.artFrame(200, 100, {l: 0.5, t: 0, r: 0, b: 0}, 50, 50), {w: 100, h: 50, left: -50, top: 0});
});

test('artFrame: a wide art in a square box is centred and cropped at the sides (server cover_clip)', () => {
  // clip = 100×100 centred in 200×100 → starts at x 50; ×0.5 for a 50 mm box
  nearBox(F.artFrame(200, 100, {l: 0, t: 0, r: 0, b: 0}, 50, 50), {w: 100, h: 50, left: -25, top: 0});
  // a tall clip after a top/bottom crop: 100×(100·0.6) region, box 50×20 (wider) → width wins
  nearBox(F.artFrame(100, 100, {l: 0, t: 0.2, r: 0, b: 0.2}, 50, 20), {w: 50, h: 50, left: 0, top: -15});
});

test('History keeps the last 50 states and a push clears redo', () => {
  const h = new F.History();
  for (let n = 0; n < 60; n++) h.push({n});
  let undos = 0, last;
  for (let s; (s = h.undo()); ) { undos++; last = s; }
  assert.equal(undos, 49); assert.equal(last.n, 10);
  assert.equal(h.redo().n, 11);
  h.push({n: 'new'});
  assert.equal(h.redo(), null);
  assert.equal(h.undo().n, 11);
});

test('History hands out copies, and a repeated tag replaces the top (nudges)', () => {
  const h = new F.History();
  const s = {a: [1]};
  h.push(s); s.a.push(2);
  h.push({a: [9]}, 'nudge:i1'); h.push({a: [10]}, 'nudge:i1'); h.push({a: [11]}, 'nudge:i1');
  assert.deepEqual(h.undo(), {a: [1]});
  assert.equal(h.undo(), null);
  assert.deepEqual(h.redo(), {a: [11]});
  h.reset({a: [0]});
  assert.equal(h.undo(), null); assert.equal(h.redo(), null);
});

test('fitInto shrinks big art into the box, centred, keeping the turn and resetting the crop', () => {
  const box = item({design: null, x: 10, y: 20, w: 50, h: 50, rot: 30, crop: {l: 0.2, t: 0, r: 0, b: 0},
    border: {w: 1, color: '#ff0000'}, z: 4});
  const r = F.fitInto({id: 7, w: 200, h: 100}, box, false);
  assert.deepEqual([r.design, r.w, r.h, r.x, r.y], [7, 50, 25, 10, 32.5]);
  assert.equal(r.rot, 30); assert.deepEqual(r.crop, {l: 0, t: 0, r: 0, b: 0});
  assert.deepEqual([r.id, r.side, r.z, r.border], ['a1', 'front', 4, {w: 1, color: '#ff0000'}]);
  assert.equal(box.design, null);   // the original is untouched
});

test('fitInto: smaller art keeps its size unless grow is on', () => {
  const box = item({x: 0, y: 0, w: 50, h: 50});
  const keep = F.fitInto({id: 2, w: 20, h: 10}, box, false);
  assert.deepEqual([keep.w, keep.h, keep.x, keep.y], [20, 10, 15, 20]);
  const grown = F.fitInto({id: 2, w: 20, h: 10}, box, true);
  assert.deepEqual([grown.w, grown.h, grown.x, grown.y], [50, 25, 0, 12.5]);
});

test('newItem: natural size scaled into the margins, in the top-left corner of an empty side', () => {
  const a = F.newItem({id: 3, w: 300, h: 300}, LAYOUT, 0);
  assert.deepEqual([a.design, a.w, a.h, a.x, a.y, a.rot, a.side], [3, 200, 200, 5, 5, 0, 'front']);
  assert.match(a.id, /^i[0-9a-z]+$/);
  assert.deepEqual(a.crop, {l: 0, t: 0, r: 0, b: 0}); assert.deepEqual(a.border, {w: 0, color: '#000000'});
  const b = F.newItem({id: 3, w: 40, h: 20}, LAYOUT, 2, 'back');
  assert.deepEqual([b.w, b.h, b.x, b.y, b.side], [40, 20, 5, 5, 'back']);
  assert.notEqual(a.id, F.newItem({id: 3, w: 300, h: 300}, LAYOUT, 0).id);
});

test('newItem puts the second piece beside the first, not on it; the other side does not count', () => {
  const lay = {...LAYOUT, items: [item({id: 'f', x: 5, y: 5, w: 60, h: 40})]};
  const b = F.newItem({id: 2, w: 60, h: 40}, lay, 1);
  assert.deepEqual([b.x, b.y], [65, 5]);
  const back = F.newItem({id: 2, w: 60, h: 40}, lay, 0, 'back');
  assert.deepEqual([back.x, back.y], [5, 5]);
  // a row that is full moves down to the first row with room
  const row = {...LAYOUT, items: [item({id: 'w', x: 5, y: 5, w: 200, h: 40})]};
  assert.deepEqual([F.newItem({id: 2, w: 60, h: 40}, row, 1).x, F.newItem({id: 2, w: 60, h: 40}, row, 1).y], [5, 45]);
});

test('newItem tests against the turned box of what is there, and lands on the snap grid', () => {
  // 40×20 turned 90° about (25, 15) covers x 15..35, y -5..35: a 10 mm square fits at the corner, left of it
  const lay = {...LAYOUT, items: [item({id: 't', x: 5, y: 5, w: 40, h: 20, rot: 90})]};
  const a = F.newItem({id: 2, w: 10, h: 10}, lay, 1);
  assert.deepEqual([a.x, a.y], [5, 5]);
  const b = F.newItem({id: 2, w: 30, h: 10}, lay, 1);
  assert.deepEqual([b.x, b.y], [35, 5]);
  const grid = F.newItem({id: 2, w: 30, h: 10}, {...lay, snap: 10}, 1);
  assert.deepEqual([grid.x, grid.y], [40, 10]);
});

test('newItem on a full side falls back to the cascade, kept inside the margins', () => {
  const full = {...LAYOUT, items: [item({id: 'all', x: 5, y: 5, w: 200, h: 287})]};
  for (const [w, h, n] of [[300, 300, 1], [40, 20, 9], [150, 30, 9], [10, 280, 7]]) {
    const it = F.newItem({id: 2, w, h}, full, n);
    assert.ok(it.x >= 5 && it.x + it.w <= 205 + 1e-9 && it.y >= 5 && it.y + it.h <= 292 + 1e-9, JSON.stringify([w, h, n, it.x, it.y]));
  }
  const c = F.newItem({id: 2, w: 40, h: 20}, full, 2);
  assert.deepEqual([c.x, c.y], [5 + 80 + 10, 5 + 133.5 + 10]);   // centred, then 5 mm down and right per item
});

test('freeSpot always moves on: an edge a hair past a grid line does not stall it (no endless loop)', () => {
  // a 30×10 item turned 30° whose turned box ends at x = 40.000003: within up()'s old tolerance, outside the overlap test's
  const it = item({id: 't', x: 9.50962194323342, y: 5, w: 30, h: 10, rot: 30});
  const lay = {...LAYOUT, snap: 10, items: [it]};
  const b = F.rotatedBox(it);
  assert.ok(b.x1 > 40.000002 && b.x1 < 40.000004, String(b.x1));
  const spot = F.freeSpot(20, 10, lay, 'front');      // the old code never returned from this call
  assert.ok(spot, 'a spot is found');
  assert.ok(spot.x >= b.x1 - 1e-6 || spot.y >= b.y1 - 1e-6 || spot.y + 10 <= b.y0 + 1e-6, JSON.stringify(spot));
  for (const snap of [0, 0.5, 1, 5, 10]) {            // every grid, an item ending just past a line: still answers
    for (const d of [1e-7, 1e-6, 3e-6, 1e-5, 2e-5]) {
      const busy = {...LAYOUT, snap, items: [item({id: 'e', x: 5, y: 5, w: 35 + d, h: 20})]};
      const s2 = F.freeSpot(20, 10, busy, 'front');
      assert.ok(s2 && (s2.x >= 40 + d - 1e-6 || s2.y >= 25 - 1e-6), JSON.stringify([snap, d, s2]));
    }
  }
});

test('canonical: the same layout whatever the key order or 5 versus 5.0', () => {
  assert.equal(F.canonical({b: 1, a: {d: [1, {y: 2, x: 5.0}], c: 'x'}}), F.canonical(JSON.parse('{"a": {"c": "x", "d": [1, {"x": 5, "y": 2}]}, "b": 1.0}')));
  assert.notEqual(F.canonical({a: 1}), F.canonical({a: 2}));
  assert.notEqual(F.canonical({a: [1, 2]}), F.canonical({a: [2, 1]}));   // order of items matters
});

test('reconcile: what a refused save or a page coming back should do', () => {
  const L0 = 'L0', L1 = 'L1', L2 = 'L2', OTHER = 'X';
  // the server already has exactly this: a lost reply, or a second copy of the same save
  assert.equal(F.reconcile(L1, L1, L0, [L0, L1]), 'current');
  // the server has an earlier layout of this tab's (its own keepalive, or a save whose base it hadn't caught up with)
  assert.equal(F.reconcile(L1, L2, L1, [L0, L1, L2]), 'resend');
  assert.equal(F.reconcile(L0, L2, L1, [L0, L1, L2]), 'resend');
  assert.equal(F.reconcile(L1, L2, L1, []), 'resend');         // what this tab last knew is stored: its change didn't land
  // somebody else's layout is stored and nothing here is unsaved: show theirs
  assert.equal(F.reconcile(OTHER, L1, L1, [L0, L1]), 'reload');
  // somebody else's layout is stored and this tab has changes of its own: a real conflict
  assert.equal(F.reconcile(OTHER, L2, L1, [L0, L1, L2]), 'conflict');
});

test('keyAction: shortcuts never fire while typing in a field', () => {
  for (const e of [{key: 'ArrowLeft'}, {key: 'Backspace'}, {key: 'Delete'}, {key: 'z', meta: true}, {key: 'd', ctrl: true}, {key: 'Escape'}]) {
    assert.equal(F.keyAction(e, 'field', true), null, JSON.stringify(e));
  }
});

test('keyAction: editing keys only act with focus in the editor and something selected', () => {
  for (const e of [{key: 'ArrowLeft'}, {key: 'Backspace'}, {key: 'Delete'}, {key: 'd', meta: true}]) {
    assert.equal(F.keyAction(e, 'page', true), null, JSON.stringify(e));       // focus elsewhere on the page
    assert.equal(F.keyAction(e, 'editor', false), null, JSON.stringify(e));    // nothing selected
  }
  assert.deepEqual(F.keyAction({key: 'ArrowLeft'}, 'editor', true), {act: 'nudge', dx: -0.1, dy: 0});
  assert.deepEqual(F.keyAction({key: 'ArrowDown', shift: true}, 'editor', true), {act: 'nudge', dx: 0, dy: 1});
  assert.equal(F.keyAction({key: 'ArrowLeft', alt: true}, 'editor', true), null);
  assert.deepEqual(F.keyAction({key: 'Backspace'}, 'editor', true), {act: 'remove'});
  assert.deepEqual(F.keyAction({key: 'Delete'}, 'editor', true), {act: 'remove'});
  assert.equal(F.keyAction({key: 'Backspace', meta: true}, 'editor', true), null);
  assert.deepEqual(F.keyAction({key: 'd', meta: true}, 'editor', true), {act: 'duplicate'});
  assert.deepEqual(F.keyAction({key: 'D', ctrl: true}, 'editor', true), {act: 'duplicate'});
  assert.deepEqual(F.keyAction({key: 'Escape'}, 'editor', true), {act: 'deselect'});
  assert.equal(F.keyAction({key: 'x'}, 'editor', true), null);
});

test('keyAction: undo and redo work anywhere but a field', () => {
  for (const where of ['page', 'editor']) {
    assert.deepEqual(F.keyAction({key: 'z', meta: true}, where, false), {act: 'undo'});
    assert.deepEqual(F.keyAction({key: 'Z', meta: true, shift: true}, where, false), {act: 'redo'});
    assert.deepEqual(F.keyAction({key: 'y', ctrl: true}, where, false), {act: 'redo'});
  }
  assert.equal(F.keyAction({key: 'z'}, 'page', false), null);
});

test('flushesFirst: requests that read the stored layout or move the token wait for the save', () => {
  for (const p of ['/free/3/print', '/free/3/templates', '/free/3/upload', '/free/3/designs/12/remove']) assert.ok(F.flushesFirst(p), p);
  for (const p of ['/free/3/rename', '/free/templates/4/delete', '/free/new', '/printer', '', undefined]) assert.ok(!F.flushesFirst(p), String(p));
});

test('newItem goes on top of what is already there', () => {
  const lay = {...LAYOUT, items: [item({z: 3}), item({id: 'b', z: 8})]};
  assert.equal(F.newItem({id: 1, w: 10, h: 10}, lay, 2).z, 9);
});

test('setCrop keeps l + r and t + b at most 0.9', () => {
  assert.deepEqual(F.setCrop({l: 0.5, t: 0, r: 0, b: 0}, 'r', 0.6), {l: 0.5, t: 0, r: 0.4, b: 0});
  assert.deepEqual(F.setCrop({l: 0, t: 0, r: 0, b: 0}, 't', 1.2), {l: 0, t: 0.9, r: 0, b: 0});
  assert.deepEqual(F.setCrop({l: 0, t: 0, r: 0, b: 0}, 'l', -1), {l: 0, t: 0, r: 0, b: 0});
});

test('tidy keeps an item inside the limits the server checks', () => {
  const t = F.tidy(item({x: -700, y: 12.345678, w: 1, h: 900, rot: -30}));
  assert.deepEqual([t.x, t.y, t.w, t.h, t.rot], [-600, 12.346, 2, 600, 330]);
});

test('tokenField finds #free-v each time: htmx swaps the element out of band', () => {
  let el = {value: 'old'};
  const token = F.tokenField(() => el);
  assert.equal(token.get(), 'old');
  const detached = el;
  el = {value: 'from-upload'};            // htmx put a new input in its place
  assert.equal(token.get(), 'from-upload');
  token.set('from-save');
  assert.equal(el.value, 'from-save');
  assert.equal(detached.value, 'old');    // the old node is not written to
  el = null;                              // no field at all: nothing to read or write, no error
  assert.equal(token.get(), '');
  token.set('x');
});
