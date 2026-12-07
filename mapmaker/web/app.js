// Map Maker GUI. The XML file on disk is the truth: every edit mutates a parsed copy of it, PUTs the full
// text (with the hash it was based on), and re-renders from the server. External edits arrive via polling.
import { manipulators, manipulatorsFor, fmt, parsePts, fmtPts, smooth, smoothEdges, curvedOf } from './manipulators.js';

const $ = s => document.querySelector(s);
const SVGNS = 'http://www.w3.org/2000/svg';
const BASE = 40; // screen px per cell at zoom 1

const MAP_SLIDERS = [['ambient', '1'], ['ao', '0'], ['shadow_soft', '0.01'], ['bounce', '0.3'], ['bounce_points', '16'], ['bounce_reach', '0.6'], ['light_samples', '3'], ['export_bounce_points', '32'], ['export_light_samples', '10']];  // <map> attributes in the Lighting sections, with defaults
const DIGITS = { shadow_soft: 3, bounce_points: 0, light_samples: 0, export_bounce_points: 0, export_light_samples: 0 };
const S = {
  mapPath: null, maps: [], docs: {}, info: null,  // mapPath: the open map, relative to the project folder
  tool: 'select', sel: null,            // sel = {idx, edge}: element idx in the map file; edge i of it, if picked
  selClass: null,                      // class shown in the Inspector when no element is selected
  activeLayer: null, stampClass: null, stampRot: 0,
  drawWith: {},  // kind -> the materials the next shape of that kind gets (a style's attrs), once one was chosen
  undo: [], redo: [], busy: false, drag: null, draw: null, grid: true, light: true, debug: new Set(), snap: snapPref(),  // debug: GUI-only overlays, never saved
  zoom: 1, panX: 20, panY: 20, mouse: null,
};

// ---------- XML helpers ----------
const parser = new DOMParser(), serializer = new XMLSerializer();
const parse = text => parser.parseFromString(text, 'application/xml');
const ser = doc => serializer.serializeToString(doc);
const allEls = doc => doc.getElementsByTagName('*');
const mapDoc = () => S.docs[S.mapPath]?.dom;
const elAt = idx => allEls(mapDoc())[idx];
const idxOf = el => Array.prototype.indexOf.call(allEls(el.ownerDocument), el);
const outer = el => serializer.serializeToString(el);
const isLocked = el => !!el.closest('layer[locked="true"], base[locked="true"]');

function locator(el) {
  return { tag: el.tagName, id: el.getAttribute('id'), idx: idxOf(el), xml: outer(el) };
}
// Find the element again in a (possibly freshly reloaded) document.
function find(doc, loc) {
  if (loc.id) return doc.querySelector(`${loc.tag}[id="${CSS.escape(loc.id)}"]`);
  if (['map', 'base'].includes(loc.tag)) return doc.getElementsByTagName(loc.tag)[0] || null;
  const els = allEls(doc);
  if (els[loc.idx] && outer(els[loc.idx]) === loc.xml) return els[loc.idx];
  return Array.prototype.find.call(els, e => e.tagName === loc.tag && outer(e) === loc.xml) || null;
}
function uniqueId(doc, prefix) {
  for (let i = 1; ; i++) if (!doc.querySelector(`[id="${prefix}${i}"]`)) return prefix + i;
}
function setAttrs(el, attrs) {
  for (const [k, v] of Object.entries(attrs)) v == null || v === '' ? el.removeAttribute(k) : el.setAttribute(k, v);
}

// ---------- server ----------
async function api(path, opts = {}) {
  const r = await fetch(path, { ...opts, headers: { 'X-Mapmaker': '1', ...(opts.headers || {}) } });
  let body = null;
  try { body = await r.json(); } catch { /* non-JSON */ }
  return { ok: r.ok, status: r.status, body };
}
const put = (path, text, hash) => api(`/api/file?path=${encodeURIComponent(path)}`,
  { method: 'PUT', body: text, headers: { 'If-Match': hash, 'Content-Type': 'application/xml' } });

function setDoc(path, text, hash) {
  S.docs[path] = { text, hash, dom: parse(text) };
}

// Apply mutate(doc) to a file and save. mutate returns false to abort, or an element to select.
// On 409 (the agent wrote the file meanwhile) it reloads and replays the same mutation on the fresh text.
// Edits run one at a time, so rapid clicks never race each other.
let queue = Promise.resolve();
// view: how to show the result; the default re-renders the map, an edit that can't change the picture passes less.
// group: edits with the same group within a second of each other merge into one undo step (a burst of nudges).
const edit = (path, mutate, view = refresh, group = null) =>
  (queue = queue.then(() => editNow(path, mutate, view, group)).catch(e => status(String(e), true)));
async function editNow(path, mutate, view, group) {
  S.busy = true;
  try {
    let d = S.docs[path];
    let doc = parse(d.text), res = mutate(doc);
    if (res === false) return;
    let r = await put(path, ser(doc), d.hash);
    if (r.status === 409) {
      recordExternal(path, r.body.text, r.body.hash);
      d = S.docs[path];
      doc = parse(d.text);
      res = mutate(doc);
      if (res === false) { status('The file changed on disk; your edit no longer applies and was dropped.', true); return refresh(); }
      r = await put(path, ser(doc), d.hash);
    }
    if (!r.ok) { status(r.body?.error || `save failed (${r.status})`, true); return refresh(); }
    const last = S.undo.at(-1), t = Date.now();
    if (group && last?.group === group && last.path === path && t - last.t < 1000) Object.assign(last, { after: r.body.text, t });
    else S.undo.push({ path, before: d.text, after: r.body.text, group, t });
    S.redo = [];
    if (res instanceof Element && path === S.mapPath) S.sel = { idx: idxOf(res), edge: keepEdge.get(res) };
    setDoc(path, r.body.text, r.body.hash);
    await view();
  } finally { S.busy = false; }
}
const editEl = (path, loc, fn, group) =>
  edit(path, doc => {
    const el = find(doc, loc);
    if (!el) { status('That element changed meanwhile; the edit was dropped.', true); return false; }
    return fn(el, doc) ?? el;
  }, refresh, group);
const keepEdge = new WeakMap();  // element -> the edge to keep picked after an edit of it
const editSel = (fn, group) => {
  if (!S.sel) return;
  const edge = S.sel.edge;
  return editEl(S.mapPath, locator(elAt(S.sel.idx)), (el, doc) => {
    const res = fn(el, doc) ?? el;
    if (res === el && edge != null) keepEdge.set(el, edge);
    return res;
  }, group);
};

function recordExternal(path, text, hash) {
  const old = S.docs[path];
  if (old && old.text !== text) S.undo.push({ path, before: old.text, after: text, external: true });
  // keep the selection on the same element if it still exists
  if (path === S.mapPath && S.sel && old) {
    const loc = locator(allEls(old.dom)[S.sel.idx] || old.dom.documentElement);
    setDoc(path, text, hash);
    const el = find(S.docs[path].dom, loc);
    S.sel = el ? { idx: idxOf(el), edge: S.sel.edge } : null;
  } else setDoc(path, text, hash);
}

// undo/redo wait in the edit queue too, so they never race a nudge that is still saving
const hist = (from, to) => (queue = queue.then(() => history(from, to)).catch(e => status(String(e), true)));
async function history(from, to) {
  const e = from[from.length - 1];
  if (!e) return;
  if (S.maps.includes(e.path) && e.path !== S.mapPath) await openMap(e.path);  // undo where the edit happened
  from.pop();
  const d = S.docs[e.path];
  const r = await put(e.path, e.before, d.hash);
  if (!r.ok) { status(r.body?.error || 'undo failed', true); from.push(e); return; }
  to.push({ path: e.path, before: e.after, after: e.before });
  setDoc(e.path, r.body.text, r.body.hash);
  await refresh();
}

const q = () => `map=${encodeURIComponent(S.mapPath || '')}`;  // which map a request is about

async function poll() {
  if (S.busy || S.drag) return;
  const want = S.mapPath;
  const r = await api(`/api/state?${q()}`).catch(() => null);
  if (!r?.ok) return status('Server not reachable', true);
  if (want !== S.mapPath) return;  // the user switched maps meanwhile; the next poll is for the new one
  if (S.mapPath !== r.body.map) { S.mapPath = r.body.map; window.history.replaceState(null, '', '#' + S.mapPath); }
  if (String(S.maps) !== String(r.body.maps)) { S.maps = r.body.maps; renderMapPick(); }
  let changed = false;
  for (const [path, hash] of Object.entries(r.body.files)) {
    if (S.docs[path]?.hash === hash) continue;
    const f = await api(`/api/file?path=${encodeURIComponent(path)}`);
    if (!f.ok) continue;
    if (S.docs[path]) status(`Reloaded ${path} (changed on disk)`);
    recordExternal(path, f.body.text, f.body.hash);
    changed = true;
  }
  if (changed) await refresh();
}

// ---------- view ----------
async function refresh() {
  const [svg, info] = await Promise.all([fetch(`/api/render.svg?${q()}${S.light ? '' : '&light=0'}${S.debug.size ? `&debug=${[...S.debug].join(',')}` : ''}`).then(r => r.text()), api(`/api/classes?${q()}`)]);
  if (!info.ok) return status(info.body?.error || 'render failed', true);
  S.info = info.body;
  const { width: W, height: H } = S.info.map;
  // an edit that doesn't change the picture (a lock, a desc) keeps the old SVG: re-rasterising its filters is slow
  if (svg !== S.svgText) { $('#map').innerHTML = svg; S.svgText = svg; }
  const svgEl = $('#map svg');
  if (svgEl) { svgEl.setAttribute('width', W * BASE); svgEl.setAttribute('height', H * BASE); }
  const ov = $('#overlay');
  ov.setAttribute('viewBox', `0 0 ${W} ${H}`);
  ov.setAttribute('width', W * BASE);
  ov.setAttribute('height', H * BASE);
  if (S.sel && (!elAt(S.sel.idx) || isLocked(elAt(S.sel.idx)))) S.sel = null;
  if (S.sel?.edge != null && !(S.sel.edge < edgeCount(elAt(S.sel.idx)))) S.sel.edge = undefined;
  if (!S.info.classes[S.selClass]) S.selClass = null;
  if (!S.info.classes[S.stampClass]) S.stampClass = null;
  renderPanels();
  drawOverlay();
}

// ---------- maps (floors) ----------
function renderMapPick() {
  const sel = $('#map-pick');
  sel.replaceChildren(...S.maps.map(m => new Option(m.replace(/\.map\.xml$/, ''), m)), new Option('New map…', ''));
  sel.value = S.mapPath;
  $('#export-png').href = `/api/export.png?${q()}`;
  $('#export-vtt').href = `/api/export.dd2vtt?${q()}`;
}

// Open another map of the project; with targetId, select that element and centre the view on it.
async function openMap(path, targetId) {
  if (path !== S.mapPath) {
    await queue;  // let pending edits of the old map finish
    Object.assign(S, { mapPath: path, sel: null, selClass: null, draw: null, activeLayer: null });
    if (decodeURIComponent(location.hash.slice(1)) !== path) location.hash = path;  // back button = previous floor
    renderMapPick();
    await poll();
    if (S.mapPath !== path) return status(`${path} is not a map of this project`, true);
    await refresh();
    fitView();
  }
  if (!targetId) return;
  const el = mapDoc().querySelector(`[id="${CSS.escape(targetId)}"]`);
  if (!el) return status(`No element with id "${targetId}" in ${path}`, true);
  if (!isLocked(el)) { S.sel = { idx: idxOf(el) }; renderInspector(); }
  const [x, y] = linkAnchor(el), r = vp.getBoundingClientRect();
  S.panX = r.width / 2 - x * BASE * S.zoom; S.panY = r.height / 2 - y * BASE * S.zoom;
  applyView();
}

function followLink(el) {
  const [file, id] = el.getAttribute('link').split('#');
  if (!S.maps.includes(file)) return status(`Link target ${file} is not a map of this project`, true);
  openMap(file, id);
}

// Where an element's link badge sits: the top end of a line (stairs are drawn bottom to top), else its middle.
function linkAnchor(el) {
  if (el.hasAttribute('points')) {
    const pts = parsePts(el.getAttribute('points'));
    if (el.tagName === 'line') return pts[pts.length - 1];
    return [0, 1].map(i => pts.reduce((s, p) => s + p[i], 0) / pts.length);
  }
  if (el.tagName === 'door') {
    const [[ax, ay]] = parsePts(el.getAttribute('from')), [[bx, by]] = parsePts(el.getAttribute('to'));
    return [(ax + bx) / 2, (ay + by) / 2];
  }
  return [+el.getAttribute('x') || 0, +el.getAttribute('y') || 0];
}

// Zoom to z, keeping viewport point (mx, my) fixed; defaults to the viewport centre.
function zoomTo(z, mx, my) {
  const r = vp.getBoundingClientRect();
  mx ??= r.width / 2; my ??= r.height / 2;
  z = Math.min(8, Math.max(0.1, z));
  S.panX = mx - (mx - S.panX) * z / S.zoom; S.panY = my - (my - S.panY) * z / S.zoom; S.zoom = z;
  applyView();
}
$('#zoom').oninput = e => zoomTo(2 ** +e.target.value);
$('#zoom-pct').onclick = fitView;

function fitView() {
  const r = vp.getBoundingClientRect(), { width: W, height: H } = S.info.map;
  S.zoom = Math.min(r.width / (W * BASE), r.height / (H * BASE)) * 0.95;
  S.panX = (r.width - W * BASE * S.zoom) / 2;
  S.panY = (r.height - H * BASE * S.zoom) / 2;
  applyView();
}

function applyView() {
  $('#world').style.transform = `translate(${S.panX}px, ${S.panY}px) scale(${S.zoom})`;
  $('#zoom').value = Math.log2(S.zoom);
  $('#zoom-pct').textContent = `${Math.round(S.zoom * 100)}%`;
  drawOverlay();
}

function status(msg, isError = false) {
  const el = $('#status');
  el.textContent = msg;
  el.className = isError ? 'error' : '';
}

function svgEl(tag, attrs, parent) {
  const e = document.createElementNS(SVGNS, tag);
  for (const [k, v] of Object.entries(attrs)) e.setAttribute(k, v);
  parent?.appendChild(e);
  return e;
}

const px = n => n / (BASE * S.zoom); // screen pixels -> cells

function drawOverlay(preview) {
  const ov = $('#overlay');
  if (!S.info) return;
  ov.replaceChildren();
  const { width: W, height: H } = S.info.map;
  if (S.grid) {
    const g = svgEl('g', { stroke: '#fff', 'stroke-opacity': 0.18, 'stroke-width': px(1) }, ov);
    for (let x = 0; x <= W; x++) svgEl('line', { x1: x, y1: 0, x2: x, y2: H }, g);
    for (let y = 0; y <= H; y++) svgEl('line', { x1: 0, y1: y, x2: W, y2: y }, g);
  }
  for (const l of mapDoc()?.querySelectorAll('[link]') ?? []) {  // badge on everything that leads to another map
    const [x, y] = linkAnchor(l), g = svgEl('g', { transform: `translate(${x},${y})`, 'pointer-events': 'none' }, ov);
    svgEl('circle', { r: px(9), fill: '#000a', stroke: '#fc6', 'stroke-width': px(1.5) }, g);
    svgEl('text', { 'font-size': px(12), fill: '#fc6', 'text-anchor': 'middle', 'dominant-baseline': 'central' }, g)
      .textContent = '⇅';
  }
  const outline = { fill: 'none', stroke: '#4af', 'stroke-width': px(2) };
  const el = S.sel && elAt(S.sel.idx);
  if (el) {
    const tmp = el.cloneNode(true);  // preview geometry = element with the dragged attributes applied
    if (preview) setAttrs(tmp, preview);
    drawGeometry(ov, tmp, outline);
    if (SHAPES.includes(el.tagName)) {  // each edge: a wide invisible stroke to pick it, the picked one highlighted
      edgePaths(tmp).forEach((pts, i) => {
        const p = fmtPts(pts.map(q => q.slice(0, 2)));
        if (i === S.sel.edge) svgEl('polyline', { points: p, fill: 'none', stroke: '#fc6', 'stroke-width': px(5) }, ov);
        svgEl('polyline', { points: p, fill: 'none', stroke: 'transparent', 'stroke-width': px(12), 'data-edge': i }, ov);
      });
    }
    const ctx = manipCtx(tmp, false);
    for (const name of manipulatorsFor(el, S.info)) {
      for (const h of manipulators[name].handles(tmp, ctx)) {
        svgEl('circle', {
          cx: h.x, cy: h.y, r: px(h.minor ? 4 : 6), fill: h.minor ? '#4af8' : '#fff', stroke: '#4af',
          'stroke-width': px(2), 'data-handle': `${name}:${h.id}`,
        }, ov);
      }
    }
  }
  if (S.draw) {  // room/area/line being drawn
    const pts = [...S.draw.pts, ...(S.mouse ? [[S.mouse.x, S.mouse.y]] : [])];
    if (S.draw.rect) {
      const [a, b] = S.draw.rect;
      svgEl('rect', { x: Math.min(a[0], b[0]), y: Math.min(a[1], b[1]), width: Math.abs(b[0] - a[0]), height: Math.abs(b[1] - a[1]), ...outline, 'stroke-dasharray': px(6) }, ov);
    } else if (pts.length) {
      const curve = S.draw.smooth ? smooth(pts, S.draw.kind !== 'line') : pts;
      svgEl('polyline', { points: fmtPts(curve), ...outline, 'stroke-dasharray': px(6) }, ov);
      for (const [x, y] of S.draw.pts) svgEl('circle', { cx: x, cy: y, r: px(4), fill: '#4af' }, ov);
    }
  }
  if (S.tool === 'stamp' && S.stampClass && S.mouse) {  // ghost of the next instance
    const k = S.info.classes[S.stampClass], s = k?.sprites[0], p = stampPos(S.mouse);
    if (s?.variants[0]) {
      const g = svgEl('g', { transform: `translate(${p.x},${p.y}) rotate(${S.stampRot})`, opacity: 0.6 }, ov);
      svgEl('image', { href: s.variants[0], x: s.x, y: s.y, width: s.w, height: s.h, preserveAspectRatio: 'none' }, g);
    }
  }
}

function objRadius(el) {
  if (el.tagName !== 'obj') return 0.5;
  const s = S.info.classes[el.getAttribute('class')]?.sprites[0];
  return s ? Math.max(s.w, s.h) / 2 * (+el.getAttribute('scale') || 1) : 0.5;
}

// What a manipulator may need besides the element: Alt held, object radius, a line material's thickness.
const manipCtx = (el, free) => ({ free, step: S.snap, radius: objRadius(el), thickness: S.info.materials[el.getAttribute('material')]?.thickness });

const SHAPES = ['room', 'hole', 'area', 'line'];
const edgeCount = el => (SHAPES.includes(el?.tagName) ? parsePts(el.getAttribute('points')).length - (el.tagName === 'line' ? 1 : 0) : 0);
// The drawn points of each edge (point i -> i+1) of a room, hole, area or line: a curve piece or a straight segment.
function edgePaths(el) {
  const closed = el.tagName !== 'line', { pts, src } = smoothEdges(parsePts(el.getAttribute('points')), closed, curvedOf(el));
  const out = [];
  src.forEach((i, j) => {
    (out[i] ||= [pts[j]]).push(pts[(j + 1) % pts.length]);
  });
  return out;
}

function drawGeometry(ov, el, style) {
  const t = el.tagName;
  if (el.hasAttribute('points')) {
    const pts = parsePts(el.getAttribute('points'));
    const curve = smooth(pts, t !== 'line', curvedOf(el));
    svgEl(t === 'line' ? 'polyline' : 'polygon', { points: fmtPts(curve.map(p => p.slice(0, 2))), ...style }, ov);
  } else if (t === 'door') {
    const [[ax, ay]] = parsePts(el.getAttribute('from')), [[bx, by]] = parsePts(el.getAttribute('to'));
    svgEl('line', { x1: ax, y1: ay, x2: bx, y2: by, ...style, 'stroke-width': px(5) }, ov);
  } else if (t === 'obj') {
    const s = S.info.classes[el.getAttribute('class')]?.sprites[0] || { x: -0.5, y: -0.5, w: 1, h: 1 };
    const sc = +el.getAttribute('scale') || 1;
    svgEl('rect', {
      x: s.x, y: s.y, width: s.w, height: s.h, ...style, 'stroke-width': px(2) / sc,
      transform: `translate(${el.getAttribute('x')},${el.getAttribute('y')}) rotate(${el.getAttribute('rot') || 0}) scale(${sc})`,
    }, ov);
  } else if (t === 'label') {
    svgEl('circle', { cx: el.getAttribute('x'), cy: el.getAttribute('y'), r: px(8), ...style }, ov);
  }
}

// ---------- panels ----------
// Lock toggle for a <layer> or <base> (el may be null when the map has no <base> yet).
const lockBtn = (btn, el) => btn('🔒', 'Lock/unlock: locked elements can\'t be selected or dragged',
  el?.getAttribute('locked') === 'true', () => edit(S.mapPath, doc => {
    const t = el?.tagName === 'layer' ? find(doc, locator(el)) : baseOf(doc);
    if (!t) return false;
    setAttrs(t, { locked: t.getAttribute('locked') === 'true' ? null : 'true' });
    return true;
  }, relock));
// after a lock toggle: the picture is unchanged, only the selection (a locked element can't stay selected) and panels
function relock() {
  if (S.sel && isLocked(elAt(S.sel.idx))) S.sel = null;
  renderPanels();
  drawOverlay();
}
function renderPanels() {
  const doc = mapDoc(), root = doc.documentElement;
  $('#title').textContent = root.getAttribute('name') || S.mapPath;
  const layers = [...doc.getElementsByTagName('layer')];
  if (!S.activeLayer || (S.activeLayer !== 'base' && !layers.some(l => l.getAttribute('id') === S.activeLayer)))
    S.activeLayer = layers.at(-1)?.getAttribute('id') || 'base';

  markBlockedTools();
  // layers, topmost first
  const ul = $('#layers');
  ul.replaceChildren();
  const row = (label, id, el) => {
    const li = document.createElement('li');
    li.className = S.activeLayer === id ? 'active' : '';
    li.innerHTML = `<span class="name"></span>`;
    li.querySelector('.name').textContent = label;
    li.title = el?.getAttribute('desc') || (id === 'base' ? 'Rooms, doors and background' : '');
    li.onclick = () => { S.activeLayer = id; renderPanels(); };
    const btn = (text, title, on, fn) => {
      const b = document.createElement('button');
      b.textContent = text; b.title = title; b.className = on ? '' : 'off';
      b.onclick = e => { e.stopPropagation(); fn(); };
      li.appendChild(b);
    };
    if (id === 'base') lockBtn(btn, doc.getElementsByTagName('base')[0]);
    if (el) {
      const loc = locator(el);
      btn('👁', 'Show/hide', el.getAttribute('visible') !== 'false',
        () => editEl(S.mapPath, loc, l => setAttrs(l, { visible: l.getAttribute('visible') === 'false' ? null : 'false' })));
      btn('💡', 'Lights on/off (default: follow visibility)',
        (el.getAttribute('light_visible') ?? el.getAttribute('visible')) !== 'false',
        () => editEl(S.mapPath, loc, l => {
          const vis = l.getAttribute('visible') !== 'false';
          const on = (l.getAttribute('light_visible') ?? String(vis)) !== 'false';
          setAttrs(l, { light_visible: !on === vis ? null : String(!on) });  // new value !on; drop it when it is the default
        }));
      lockBtn(btn, el);
      btn('↑', 'Move up (drawn later)', true, () => editEl(S.mapPath, loc, l => {
        let n = l.nextElementSibling; while (n && n.tagName !== 'layer') n = n.nextElementSibling;
        if (!n) return false; n.after(l);
      }));
      btn('↓', 'Move down (drawn earlier)', true, () => editEl(S.mapPath, loc, l => {
        let p = l.previousElementSibling; while (p && p.tagName !== 'layer') p = p.previousElementSibling;
        if (!p) return false; p.before(l);
      }));
      btn('✕', 'Delete layer', true, () => {
        if (confirm(`Delete layer "${label}" and everything on it?`)) editEl(S.mapPath, loc, l => { l.remove(); return true; });
      });
      li.ondblclick = () => {
        const name = prompt('Layer name', label);
        if (name) editEl(S.mapPath, loc, l => setAttrs(l, { name }));
      };
    }
    ul.appendChild(li);
  };
  for (const l of layers.reverse()) row(l.getAttribute('name') || l.getAttribute('id') || 'layer', l.getAttribute('id'), l);
  row('Base (rooms & doors)', 'base', null);

  // background; a focused map-settings field keeps what is being typed / dragged (restored after the refill below)
  const fa = document.activeElement, kept = fa?.closest('#map-props') && fa.matches('input[type=text], input[type=number]') ? fa.value : null;
  const bg = doc.querySelector('base > background');
  $('#bg-color').value = /^#[0-9a-f]{6}$/i.test(bg?.getAttribute('color') || '') ? bg.getAttribute('color') : '#000000';
  const bgMat = bg?.getAttribute('material') || '';
  $('#bg-material').replaceChildren();
  matRow($('#bg-material'), bgMat, bgMat || 'no texture',
    { cur: bgMat, tile: '2d', extra: [['no texture', '']], onPick: v => bgEdit({ material: v || null }) });
  $('#bg-lit').checked = bg?.getAttribute('lit') === 'true';
  $('#bg-ambient').value = bg?.getAttribute('ambient') ?? '';
  $('#bg-ambient').placeholder = doc.documentElement.getAttribute('ambient') ?? '1';  // empty: the map's
  $('#bg-ambient_color').value = bg?.getAttribute('ambient_color') ?? '#ffffff';
  $('#map-ambient_color').value = doc.documentElement.getAttribute('ambient_color') ?? '#ffffff';
  $('#map-name').value = doc.documentElement.getAttribute('name') ?? '';
  $('#map-width').value = doc.documentElement.getAttribute('width') ?? '';
  $('#map-width').placeholder = '20';  // the model's default
  $('#map-height').value = doc.documentElement.getAttribute('height') ?? '';
  $('#map-height').placeholder = '15';  // the model's default
  $('#map-ppc').value = doc.documentElement.getAttribute('ppc') ?? '';
  $('#map-ppc').placeholder = '70';  // the model's default
  for (const [a, d] of MAP_SLIDERS) {
    $(`#map-${a}`).value = doc.documentElement.getAttribute(a) ?? d;
    $(`#map-${a}-val`).value = (+$(`#map-${a}`).value).toFixed(DIGITS[a] ?? 2);
  }
  if (kept !== null) fa.value = kept;

  // classes
  const cls = $('#classes'), impCls = $('#imp-class');
  cls.replaceChildren();
  impCls.replaceChildren(new Option('new class', ''));
  for (const [id, k] of Object.entries(S.info.classes)) {
    const li = document.createElement('li');
    li.title = k.desc || '(no description)';
    li.className = S.selClass === id || (S.stampClass === id && S.tool === 'stamp') ? 'active' : '';
    li.innerHTML = `<img alt=""><span class="name"></span>`;
    li.querySelector('img').src = k.sprites[0]?.variants[0] || '';
    li.querySelector('.name').textContent = id;
    li.onclick = () => { S.sel = null; S.selClass = S.stampClass = id; setTool('stamp'); };
    cls.appendChild(li);
    impCls.add(new Option(`add variant to ${id}`, id));
  }

  // messages
  const msgs = $('#messages');
  msgs.replaceChildren();
  for (const [kind, list] of [['error', S.info.errors], ['warning', S.info.warnings]]) {
    for (const m of list) {
      const li = document.createElement('li'); li.className = kind; li.textContent = m; msgs.appendChild(li);
    }
  }
  if (!msgs.children.length) msgs.innerHTML = '<li class="hint">No problems.</li>';

  renderInspector();
  $('#undo').disabled = !S.undo.length;
  $('#redo').disabled = !S.redo.length;
}

// ---------- styles ----------
// What a style sets, per kind of shape (as model.STYLE_ATTRS): only materials.
const STYLE_ATTRS = { room: ['floor', 'wall', 'surface'], hole: ['wall', 'surface'], area: ['material', 'surface'], line: ['material', 'surface'] };
const styleOf = el => Object.fromEntries(STYLE_ATTRS[el.tagName].filter(a => el.hasAttribute(a)).map(a => [a, el.getAttribute(a)]));
const sameStyle = (kind, x, y) => STYLE_ATTRS[kind].every(a => (x[a] ?? null) === (y[a] ?? null));
// Set the kind's materials to `attrs` and remove the others ('' stays: an abyss's wall=""); edges keep theirs.
function applyStyle(el, attrs) {
  for (const a of STYLE_ATTRS[el.tagName]) attrs[a] == null ? el.removeAttribute(a) : el.setAttribute(a, attrs[a]);
}
// The materials a new shape of this kind gets: the style or materials chosen last (S.drawWith), else the library's
// first style of the kind, else what the last such shape in the map uses, else the library's first material of the
// matching tile (2d for floors and areas, 1d for walls and lines). Choices that name a material the library no longer
// has are skipped. A hole gets nothing until a hole style or material is chosen: it takes its room's.
function drawAttrs(kind) {
  if (!S.info) return {};
  const known = attrs => attrs && Object.values(attrs).every(v => !v || S.info.materials[v]);
  if (known(S.drawWith[kind])) return S.drawWith[kind];
  const st = kind !== 'hole' && S.info.styles.find(x => x.kind === kind && known(x.attrs));
  if (st) return st.attrs;
  const out = {}, mats = Object.entries(S.info.materials);
  for (const a of { room: ['floor', 'wall'], area: ['material'], line: ['material'] }[kind] || []) {
    const used = [...mapDoc()?.querySelectorAll(`${kind}[${a}]`) ?? []].pop()?.getAttribute(a);
    const tile = a === 'floor' || kind === 'area' ? '2d' : '1d';
    out[a] = used && S.info.materials[used] ? used : (mats.find(([, m]) => m.tile === tile) || mats[0])?.[0];
  }
  return out;
}
// The strip of a kind's styles at the top of the inspector: a click applies one to `el` (else it is what the tool
// draws next); right-click or ⋯ redefines or deletes it; + adds the selection (or the tool's materials) as a style.
function styleStrip(box, kind, el) {
  sub(box, `${kind[0].toUpperCase()}${kind.slice(1)} styles`);
  const strip = div(box, 'styles'), cur = el ? styleOf(el) : drawAttrs(kind);
  for (const st of S.info.styles.filter(x => x.kind === kind)) {
    const params = new URLSearchParams({ kind, ...st.attrs });
    const what = STYLE_ATTRS[kind].map(a => `${a} ${st.attrs[a] == null ? 'default' : st.attrs[a] || 'none'}`).join(', ');
    const f = thumb(strip, `/api/style.png?${q()}&${params}`, `${st.id ? `${st.id}: ` : ''}${what}${st.desc ? `\n${st.desc}` : ''}`,
      sameStyle(kind, cur, st.attrs), () => {
        S.drawWith[kind] = st.attrs;
        if (el) editSel(e => applyStyle(e, st.attrs)); else renderInspector();
      });
    const menu = () => styleMenu(f, st, el);
    f.oncontextmenu = e => { e.preventDefault(); menu(); };
    button(f, '⋯', e => { e.stopPropagation(); menu(); }).className = 'more';
  }
  const add = button(strip, '+', () => edit(S.info.library, doc => {
    const root = doc.documentElement;
    const sec = root.querySelector(':scope > styles') || root.appendChild(doc.createElement('styles'));
    const x = sec.appendChild(doc.createElement('style'));
    x.setAttribute('kind', kind);
    for (const [a, v] of Object.entries(el ? styleOf(el) : drawAttrs(kind))) if (v != null) x.setAttribute(a, v);
  }));
  add.className = 'add';
  add.title = el ? `New style from this ${kind}` : `New style from the materials the ${kind} tool draws with`;
}
function styleMenu(fig, st, el) {
  const pop = popover(fig, 'picker stylemenu');
  const write = fn => () => {  // by position, so only if the file still holds this style there (an agent may have
    closePicker();             // inserted one): else the edit is dropped with "the file changed on disk"
    edit(st.file, doc => {
      const x = doc.querySelectorAll('styles > style')[st.n];
      const same = x && x.getAttribute('kind') === st.kind && (x.getAttribute('id') ?? '') === st.id
        && sameStyle(st.kind, Object.fromEntries([...x.attributes].map(a => [a.name, a.value])), st.attrs);
      return same ? fn(x) : false;
    });
  };
  const redo = button(pop, 'Redefine from selection', write(x => {
    for (const a of STYLE_ATTRS[st.kind]) el.hasAttribute(a) ? x.setAttribute(a, el.getAttribute(a)) : x.removeAttribute(a);
  }));
  redo.disabled = !el;
  if (!el) redo.title = `Select a ${st.kind} first`;
  button(pop, 'Delete style', write(x => { x.remove(); }));
  place(pop, fig);
}

// Mark an inspector input so renderInspector() can find it again (data-key) and tell unsaved typing from the
// rendered value (data-orig); fn runs on change.
function track(input, key, fn) {
  input.dataset.key = key; input.dataset.orig = input.value;
  input.onchange = () => { input.dataset.orig = input.value; fn(); };
}
function field(parent, label, value, onChange, multiline = false, key = label) {
  const l = document.createElement('label');
  l.innerHTML = '<span></span>';
  l.firstChild.textContent = label;
  const input = document.createElement(multiline ? 'textarea' : 'input');
  input.value = value ?? '';
  track(input, key, () => onChange(input.value));
  l.appendChild(input);
  parent.appendChild(l);
  return l;
}

// ---------- typed inspector controls ----------
// One table: attribute name -> how it is edited. type: bool | num | enum | mat | class | text.
// num with min+max = slider + number field (the field alone has no range); def = the value when the attribute is
// absent (setting a control to it removes the attribute, unless the caller passes `inherit`); `clear` (text) =
// label of a button that removes an attribute whose empty value means "none"; `unset`/`none` (mat, enum) = labels
// of the "remove the attribute" and "empty value" options.
const ATTRS = {
  flip: { type: 'bool', def: 'false', label: 'flip (F)' }, smooth: { type: 'bool', def: 'false', label: 'smooth (C)' },
  fade: { type: 'bool', def: 'false', label: 'fade ends' },
  blocks_sight: { type: 'bool', def: 'false' }, blocks_movement: { type: 'bool', def: 'false' }, shadow: { type: 'bool' },
  ambient: { type: 'num', min: 0, max: 1, step: 0.05 },
  ambient_color: { type: 'color', label: 'ambient colour' },
  blend: { type: 'num', min: 0, max: 3, step: 0.05, def: '0' },
  width: { type: 'num', min: 0.05, max: 4, step: 0.05, positive: true },
  rot: { type: 'num', min: 0, max: 360, step: 5, def: '0' },
  scale: { type: 'num', min: 0.1, max: 4, step: 0.05, def: '1', positive: true },
  size: { type: 'num', min: 0.1, max: 3, step: 0.05, positive: true },
  x: { type: 'num' }, y: { type: 'num' },
  shadow_opacity: { type: 'num', min: 0, max: 1, step: 0.05, def: '0.5' },
  shadow_blur: { type: 'num', min: 0, max: 0.5, step: 0.01, def: '0.06' },
  shadow_distance: { type: 'num', min: 0, max: 0.5, step: 0.005, def: '0.085' },
  shadow_angle: { type: 'num', min: 0, max: 360, step: 5, def: '45', label: 'shadow_angle (°, 90 = down)' },
  light: { type: 'bool' },
  light_radius: { type: 'num', min: 0.5, max: 15, step: 0.5, positive: true, label: 'radius (cells)' },
  light_color: { type: 'color', def: '#ffffff', label: 'color' },
  light_intensity: { type: 'num', min: 0, max: 2, step: 0.05, def: '1', label: 'intensity' },
  light_size: { type: 'num', min: 0, max: 2, step: 0.05, def: '0.3', label: 'size (cells, wider penumbras)' },
  light_shade: { type: 'enum', options: ['none', 'circle', 'beam'], def: 'none', label: 'shade (circle: even disc, beam: cone)' },
  light_azimuth: { type: 'num', min: 0, max: 360, step: 5, def: '0', label: 'beam direction (°, 90 = down, turns with the object)' },
  light_angle: { type: 'num', min: 1, max: 180, step: 1, def: '60', label: 'beam angle (°)' },
  light_fade: { type: 'num', min: 0, max: 90, step: 1, def: '10', label: 'beam fade (° beyond the angle)' },
  light_width: { type: 'num', min: 0, max: 10, step: 0.05, def: '0', label: 'beam width at the light (cells)' },
  light_over: { type: 'bool', def: 'true', label: 'over its sprite (off: the sprite stays out of its own light)' },
  kind: { type: 'enum', options: ['door', 'opening'], def: 'door' },
  ao_side: { type: 'enum', def: 'both' },  // options depend on the element
  floor: { type: 'mat', tile: '2d' }, material: { type: 'mat' }, wall: { type: 'mat', tile: '1d' },
  surface: { type: 'mat', tile: '1d', none: 'none', unset: 'default' },
  class: { type: 'class' },
  desc: { type: 'text', multiline: true },
  edges: { type: 'text', clear: 'all edges' },
  id: { type: 'text', label: 'id (optional)' }, link: { type: 'text', label: 'link (optional)' }, points: { type: 'text' },
  from: { type: 'text' }, to: { type: 'text' }, text: { type: 'text' },
  merge: { type: 'text', label: 'merge (group name)' },
};
// The element inspector's controls, in this fixed order (identity, geometry, materials, appearance, lighting, flags,
// link, desc); every one is always shown, the unset ones greyed. Other present attributes follow, sorted by name.
const SHOWN = {
  room: ['id', 'points', 'floor', 'wall', 'surface', 'edges', 'merge', 'blend', 'smooth', 'flip', 'ambient', 'ambient_color', 'ao_side', 'link', 'desc'],
  hole: ['id', 'points', 'wall', 'surface', 'edges', 'smooth', 'ambient', 'ao_side', 'link', 'desc'],
  area: ['id', 'points', 'material', 'surface', 'edges', 'blend', 'smooth', 'link', 'desc'],
  line: ['id', 'points', 'material', 'width', 'surface', 'edges', 'fade', 'smooth', 'flip', 'blocks_sight', 'ambient', 'ao_side', 'link', 'desc'],
  door: ['id', 'kind', 'from', 'to', 'link', 'desc'],
  obj: ['id', 'class', 'x', 'y', 'rot', 'scale', 'flip', 'link', 'desc'],  // then the variant picker and Shadow
  label: ['id', 'text', 'x', 'y', 'size', 'link', 'desc'],
};
const UNSET = '\u0000unset';
const sameVal = (a, b) => (a === b) || (a !== '' && b !== '' && Math.abs(+a - +b) < 1e-3);

// The widget: control(box, attribute, current value (string or null = absent), onSet(string | null), overrides).
// `inherit` (string) = the value an absent attribute takes from elsewhere (an object's class): the control shows
// it greyed, writes whatever it is set to, and a reset button removes the attribute again.
function control(box, a, cur, onSet, o = {}) {
  const sp = { ...ATTRS[a], ...o }, type = sp.type || 'text', label = sp.label ?? a;
  const def = sp.def ?? null, shown = cur ?? sp.inherit ?? def;
  const commit = v => onSet(sp.inherit == null && !sp.unset && def !== null && sameVal(v, def) ? null : v);  // with an `unset` option, only it removes
  const capable = sp.inherit != null || (def !== null && type !== 'bool');  // can have a reset button (disabled while unset)
  const resettable = capable;
  const head = parent => {  // label text, plus the reset button
    parent.innerHTML = '<span></span>';
    parent.firstChild.append(label);
    if (resettable) {
      const r = button(parent.firstChild, '↺', ev => { ev.preventDefault(); onSet(null); });
      r.disabled = cur === null; r.className = 'inline'; r.title = sp.inherit != null ? `Reset: inherit ${sp.inheritLabel ?? sp.inherit}` : `Reset to the default (${def})`;
    }
    parent.title = sp.tip || '';
    return parent;
  };
  const l = document.createElement('label');
  if (type === 'bool') {
    l.className = 'check';
    const c = document.createElement('input'); c.type = 'checkbox'; c.checked = shown === 'true';
    c.dataset.key = a;
    c.onchange = () => commit(String(c.checked));
    l.append(c, ` ${label}`);
    if (resettable) {
      const r = button(l, '↺', ev => { ev.preventDefault(); onSet(null); });
      r.disabled = cur === null; r.className = 'inline'; r.title = sp.inherit != null ? `Reset: inherit ${sp.inheritLabel ?? sp.inherit}` : 'Reset to the default';
    }
  } else if (type === 'num') {
    head(l);
    const row = div(l, 'ctl'), ranged = sp.min != null && sp.max != null;
    const num = document.createElement('input'); num.type = 'number'; num.step = 'any';
    num.value = shown ?? ''; num.placeholder = shown ?? '';
    track(num, a, () => {
      if (num.value === '') return onSet(null);
      if (!isFinite(+num.value) || (sp.positive && !(+num.value > 0))) { status(`${a} must be a ${sp.positive ? 'positive ' : ''}number.`, true); return renderPanels(); }
      commit(String(+num.value));
    });
    if (ranged) {  // moving it only shows the value; releasing commits (one edit, not one per input event)
      const r = document.createElement('input'); r.type = 'range';
      r.min = sp.min; r.max = sp.max; r.step = sp.step; r.value = shown ?? sp.min;
      r.oninput = () => { num.value = r.value; };
      track(r, `${a}:range`, () => commit(String(+r.value)));
      row.appendChild(r);
    }
    row.appendChild(num);
  } else if (type === 'color') {
    head(l);
    const c = document.createElement('input'); c.type = 'color'; c.value = shown ?? '#ffffff'; c.dataset.key = a;
    c.onchange = () => commit(c.value.toLowerCase());
    l.appendChild(c);
  } else if (type === 'text') {
    head(l);
    const input = document.createElement(sp.multiline ? 'textarea' : 'input');
    input.value = cur ?? '';
    track(input, a, () => onSet(input.value === '' && !sp.clear ? null : input.value));  // `clear`: "" is a value
    l.appendChild(input);
    if (sp.clear) {
      const x = button(l.firstChild, `× ${sp.clear}`, ev => { ev.preventDefault(); onSet(null); });
      x.className = 'inline'; x.title = `Remove ${a}`; x.disabled = cur === null;
    }
  } else if (type === 'mat') {  // thumbnail, name, Pick; `draw`: a kind whose next shape copies the result (drawAttrs);
    head(l);                      // `fallback`: the material an unset value comes to ('' = none)
    const extra = [...(sp.unset ? [[sp.unset, UNSET]] : []), ...(sp.none ? [[sp.none, '']] : [])];
    const unset = cur === null && sp.unset, fb = sp.fallback;
    const text = unset ? (fb != null ? `${sp.unset} (${fb || 'none'})` : sp.unset) : shown === '' ? sp.none ?? 'none' : shown ?? '–';
    matRow(l, unset ? fb : shown, text, {
      cur: cur === null && sp.unset ? UNSET : shown, tile: sp.tile, extra,
      onPick: v => { if (sp.draw) S.drawWith[sp.draw] = { ...sp.drawFrom, [a]: v === UNSET ? undefined : v }; onSet(v === UNSET ? null : v); },
    }).querySelector('button').dataset.key = a;
  } else {  // enum, class: a dropdown
    head(l);
    const opts = type === 'class' ? Object.keys(S.info.classes) : sp.options;
    const sel = document.createElement('select');
    if (sp.unset) sel.add(new Option(sp.unset, UNSET));
    if (sp.none) sel.add(new Option(sp.none, ''));
    for (const v of opts) sel.add(new Option(v, v));
    const cv = cur === null ? (sp.unset ? UNSET : shown ?? '') : cur;
    if (![...sel.options].some(x => x.value === cv)) sel.add(new Option(cv, cv));
    sel.value = cv; sel.dataset.key = a;
    sel.onchange = () => (sel.value === UNSET ? onSet(null) : commit(sel.value));
    l.appendChild(sel);
  }
  l.classList.toggle('unset', cur === null);  // greyed: default / inherited value
  if (sp.disabled) {
    l.classList.add('off');
    l.querySelectorAll('input, select, textarea, button').forEach(x => { x.disabled = !(x.matches('button.inline') && cur !== null); });  // ↺ can still clear a set value
    l.title = sp.disabled;
  }
  box.appendChild(l);
  return l;
}
// Write (null: remove) attribute `a` of the inspected element.
const setter = (loc, a) => v => editEl(S.mapPath, loc, e => { v === null ? e.removeAttribute(a) : e.setAttribute(a, v); });

// The Shadow section. get(a) -> the attribute's value or null; set(a) -> its onSet; inherited: for an object, the
// class's values by attribute (they show greyed until overridden); otherwise `blocksMovement` is the default of `shadow`.
const LIGHT_ATTRS = ['light', 'light_radius', 'light_color', 'light_intensity', 'light_size', 'light_shade', 'light_azimuth', 'light_angle', 'light_fade', 'light_width', 'light_over'];
const BEAM_ATTRS = ['light_azimuth', 'light_angle', 'light_fade', 'light_width'];
const SHADOW_ATTRS = ['shadow', 'shadow_opacity', 'shadow_blur', 'shadow_distance', 'shadow_angle'];
function shadowSection(box, get, set, inherited, blocksMovement, off) {
  sub(box, 'Shadow');
  const on = (get('shadow') ?? (inherited ? inherited.shadow : String(blocksMovement))) === 'true';
  for (const a of SHADOW_ATTRS) {
    const o = inherited ? { inherit: inherited[a] } : a === 'shadow' ? { def: String(blocksMovement) } : {};
    if (off) o.disabled = off;
    else if (a !== 'shadow' && !on) o.disabled = 'Shadow is off';
    control(box, a, get(a), set(a), o);
  }
}

// The Light section. `has`: the class has a <light> (an object can only override one); get(a) -> the value of
// light or a light_* value (LIGHT_ATTRS) or null; set(a) -> its onSet; inherited: for an object, the
// class's light {radius, color, ...} (greyed until overridden). A class sets its own <light> child instead
// (see renderClass), so its `light` checkbox adds or removes it.
const LIGHT_DEFAULT = { radius: '2', color: '#ffd9a0', intensity: '1', size: '0.3', shade: 'none', azimuth: '0', angle: '60', fade: '10', width: '0', over: 'true' };
function lightSection(box, has, get, set, inherited, off) {
  sub(box, 'Light');
  const on = (get('light') ?? 'true') === 'true' && has;
  const o = inherited ? { inherit: has ? 'true' : 'false' } : {};
  if (off || (inherited && !has)) o.disabled = off || 'This class has no light: tick Light in the class inspector';
  control(box, 'light', get('light'), set('light'), o);
  for (const a of LIGHT_ATTRS.slice(1)) {
    const k = a.slice(6), d = (inherited?.[k] ?? LIGHT_DEFAULT[k]);
    const p = { inherit: String(d) };
    if (!on) p.disabled = 'Light is off';
    else if (BEAM_ATTRS.includes(a) && (get('light_shade') ?? inherited?.shade ?? 'none') !== 'beam') p.disabled = 'Only for shade = beam';
    if (!inherited) delete p.inherit;
    control(box, a, get(a) ?? (inherited ? null : String(d)), set(a), inherited ? p : { ...p, def: null });
  }
}

// Rebuild the inspector, keeping the scroll offset and the focused control (by data-key, with its caret). Always
// rebuild, so every control writes through a fresh locator; a focused field's unsaved typing is carried over while
// the same thing stays selected. Only a slider that is mid-drag is left alone (a rebuild would end the drag).
function renderInspector() {
  const right = $('#right'), box = $('#inspector'), ae = document.activeElement;
  const sig = `${S.sel ? S.sel.idx : ''}|${S.sel?.edge ?? ''}|${S.selClass ?? ''}`;
  const inBox = box.contains(ae) && ae.dataset.key;
  const unsaved = inBox && sig === box.dataset.sig && ae.dataset.orig !== undefined && ae.value !== ae.dataset.orig;
  if (unsaved && ae.type === 'range') return;
  const top = right.scrollTop;
  const caret = inBox && typeof ae.selectionStart === 'number' ? [ae.selectionStart, ae.selectionEnd] : null;
  buildInspector(box);
  box.dataset.sig = sig;
  if (S.picker && S.picker.dataset.sig !== (S.sel ? `${S.sel.idx}|${S.sel.edge ?? ''}` : '')) closePicker();
  right.scrollTop = top;
  const again = inBox && [...box.querySelectorAll('[data-key]')].find(x => x.dataset.key === ae.dataset.key);
  if (again && !again.disabled) {
    if (unsaved) again.value = ae.value;  // its data-orig stays the file's value, so blur / Enter still commits
    again.focus({ preventScroll: true });
    if (caret) try { again.setSelectionRange(...caret); } catch {}
  }
}

function buildInspector(box) {
  box.replaceChildren();
  const el = S.sel && elAt(S.sel.idx);
  $('#map-props').hidden = !!(el || S.selClass);
  if (!el && S.selClass) return renderClass(box, S.selClass);
  if (!el) {
    if (STYLE_ATTRS[S.tool]) styleStrip(box, S.tool, null);
    const p = document.createElement('p'); p.className = 'hint';
    p.textContent = 'Map settings. Select an element or a class to inspect it.';
    return box.appendChild(p);
  }
  if (S.sel.edge != null) return renderEdge(box, el, S.sel.edge);
  if (STYLE_ATTRS[el.tagName]) styleStrip(box, el.tagName, el);
  const h = document.createElement('h3');
  h.textContent = `<${el.tagName}>`;
  box.appendChild(h);
  const loc = locator(el);
  const sides = aoSides(el), tag = el.tagName, list = SHOWN[tag] || [];
  for (const a of list) {
    const o = {};
    if (a === 'ao_side') {
      o.options = AO_SIDES[tag];
      o.tip = 'Which side it darkens (ambient occlusion): a raised stage is "outside"; left/right on a line is relative to its direction of travel';
      if (!sides) o.disabled = 'A line casts ambient occlusion only if it blocks sight';
    }
    if (a === 'blend' && tag === 'room' && !el.hasAttribute('merge')) o.disabled = 'blend fades a merged room into its group: set merge first';
    if (a === 'ambient') {  // a hole inherits its room's level; a walled hole on lit ground (a courtyard) the background's
      const root = mapDoc().documentElement, bg = root.querySelector('base > background');
      const yard = tag === 'hole' && bg?.getAttribute('lit') === 'true' && el.getAttribute('wall') !== '';
      const base = yard ? bg : tag === 'hole' ? el.parentElement : null;
      o.inherit = base?.getAttribute('ambient') ?? root.getAttribute('ambient') ?? '1';
      if (tag === 'line') o.inheritLabel = "floor's";  // the level beneath varies along the line: the slider shows the map's
    }
    if (a === 'ambient_color') o.inherit = mapDoc().documentElement.getAttribute('ambient_color') ?? '#ffffff';  // the map's rooms default
    if (a === 'wall' && tag === 'hole') Object.assign(o, { none: 'abyss (no wall)', unset: "room's wall" });
    if (a === 'wall' && tag === 'room') o.unset = 'no wall';  // a room without walls has no wall attribute
    if (a === 'desc') o.label = 'desc (optional)';
    if (a === 'material') o.tile = tag === 'area' ? '2d' : '1d';
    if (a === 'width') {  // unset: the material's thickness; a point's own width (x,y,w) wins over both
      const own = (el.getAttribute('points') || '').trim().split(/\s+/).every(p => p.split(',').length > 2);
      if (own) Object.assign(o, { label: 'width (set per point)', disabled: 'Every point sets its own width: drag the width handles on the line' });
      else o.inherit = String(S.info.materials[el.getAttribute('material')]?.thickness ?? 1);
      o.inheritLabel = 'the material\'s thickness';
    }
    if (a === 'surface') o.fallback = surfaceOf(el, null);
    if (a === 'wall' && tag === 'hole') o.fallback = wallOf(el, null) ?? '';
    if (STYLE_ATTRS[tag]?.includes(a)) Object.assign(o, { draw: tag, drawFrom: styleOf(el) });
    control(box, a, el.getAttribute(a), setter(loc, a), o);
  }
  const handled = new Set([...list, ...(tag === 'obj' ? ['variant', ...SHADOW_ATTRS, ...LIGHT_ATTRS] : [])]);
  const others = el.getAttributeNames().filter(a => !handled.has(a)).sort();
  sub(box, 'Other attributes');
  if (!others.length) { const p = document.createElement('p'); p.className = 'hint'; p.textContent = 'None.'; box.appendChild(p); }
  for (const a of others) control(box, a, el.getAttribute(a), setter(loc, a), { type: 'text' });
  const link = el.getAttribute('link');
  const go = button(box, link ? `Go to ${link} →` : 'Go to link →', () => followLink(el));
  go.disabled = !link;
  go.title = link ? 'Open the linked map (or double-click the element)' : 'Set link to make this a door to another map';
  if (SHAPES.includes(el.tagName)) {
    const p = document.createElement('p');
    p.className = 'hint';
    p.textContent = 'Click an edge (or the middle handle of one) to edit just that edge.';
    box.appendChild(p);
  }
  if (el.tagName === 'obj') {
    const id = el.getAttribute('class'), k = S.info.classes[id];
    const vs = k?.sprites[0]?.variants || [];
    sub(box, 'variant');  // pin this instance to one variant, or let it pick (auto); a fixed slot even for one variant
    const grid = div(box, 'variants'), pin = el.getAttribute('variant');
    const auto = button(grid, 'auto', () => editSel(e => setAttrs(e, { variant: null })));
    auto.title = vs.length > 1 ? 'Pick a variant automatically from the position' : 'This class has a single variant';
    auto.disabled = vs.length < 2 && pin === null;  // a stale pin can still be cleared
    auto.classList.toggle('active', pin === null);
    if (vs.length > 1) vs.forEach((src, i) => thumb(grid, src, `variant ${i}`, String(i) === pin,
      () => editSel(e => setAttrs(e, { variant: String(i) }))));
    const inh = k ? Object.fromEntries(SHADOW_ATTRS.map(a => [a, a === 'shadow' ? String(k.shadow) : String(+(+k[a]).toFixed(3))])) : {};
    shadowSection(box, a => el.getAttribute(a), a => setter(loc, a), inh, false, k ? null : `Unknown class "${id}"`);
    lightSection(box, !!k?.light, a => el.getAttribute(a), a => setter(loc, a), k?.light ?? {}, k ? null : `Unknown class "${id}"`);
    const edit = button(box, `Edit class "${id}" →`, () => { S.sel = null; S.selClass = id; renderPanels(); drawOverlay(); });
    edit.disabled = !k;
    if (!k) edit.title = `Unknown class "${id}"`;
  }
}

// ---------- edges ----------
// What an <edge> may override, per element (as model.EDGE_ATTRS); `none` = the attribute can be "" (none).
const EDGE_MATS = {
  room: [['wall', true], ['surface', true]], hole: [['wall', true], ['surface', true]],
  area: [['surface', true]], line: [['material', false], ['surface', true]],
};
const edgeChildren = el => [...el.children].filter(e => e.tagName === 'edge');
function edgeChild(el, i, create) {
  const kids = edgeChildren(el);
  let e = kids.find(k => +k.getAttribute('i') === i);
  if (!e && create) {
    e = el.ownerDocument.createElement('edge');
    e.setAttribute('i', String(i));
    el.insertBefore(e, kids.find(k => +k.getAttribute('i') > i) || el.querySelector(':scope > hole'));
  }
  return e;
}
// Set attributes of edge i (null removes one, "" sets it empty); an <edge> left with only its i is dropped.
const editEdge = (i, attrs) => editSel(el => {
  const e = edgeChild(el, i, true);
  for (const [k, v] of Object.entries(attrs)) v === null ? e.removeAttribute(k) : e.setAttribute(k, v);
  if (e.attributes.length === 1) e.remove();
});
function toggleEdgeSmooth(el, i) {
  const now = curvedOf(el)[i], own = el.getAttribute('smooth') === 'true';
  editEdge(i, { smooth: !now === own ? null : String(!now) });
}

// The wall and surface material an edge of a room, hole, area or line gets where its own attributes leave them
// unset (as model.edge_wall / edge_surface): `e` is its <edge> (null: the element's own fallback); null = none.
function wallOf(el, e) {
  return e?.getAttribute('wall') ?? el.getAttribute('wall') ?? (el.tagName === 'hole' ? el.parentElement.getAttribute('wall') : null);
}
function surfaceOf(el, e, i) {
  const s = e?.getAttribute('surface') ?? el.getAttribute('surface')
    ?? (el.tagName === 'hole' && !el.hasAttribute('wall') ? el.parentElement.getAttribute('surface') : null);
  if (s !== null || !['room', 'hole'].includes(el.tagName)) return s ?? '';
  const w = i == null ? wallOf(el, null) : wallOf(el, edgeChild(el, i, false));
  return S.info.materials[w]?.surface ?? '';
}

const AO_SIDES = { room: ['both', 'outside', 'inside', 'none'], hole: ['both', 'outside', 'inside', 'none'], line: ['both', 'left', 'right', 'none'] };
const aoSides = el => (el.tagName !== 'line' || el.getAttribute('blocks_sight') === 'true') && AO_SIDES[el.tagName];  // a line casts AO only if it blocks sight
function renderEdge(box, el, i) {
  const n = parsePts(el.getAttribute('points')).length, id = el.getAttribute('id');
  sub(box, `<${el.tagName}${id ? ` id="${id}"` : ''}> · edge ${i}`);
  const p = document.createElement('p');
  p.className = 'hint';
  p.textContent = `From point ${i} to point ${(i + 1) % n}. Settings here override the ${el.tagName}'s for this edge only.`;
  box.appendChild(p);
  button(box, `← Back to <${el.tagName}>`, () => { S.sel.edge = undefined; renderInspector(); drawOverlay(); });
  const e = edgeChild(el, i, false);
  button(box, 'Smooth (C)', () => toggleEdgeSmooth(el, i)).classList.toggle('active', curvedOf(el)[i]);
  for (const [a, none] of EDGE_MATS[el.tagName]) {
    const fallback = a === 'surface' ? surfaceOf(el, null, i) : a === 'wall' ? wallOf(el, null) ?? '' : el.getAttribute(a) ?? '';
    control(box, a, e?.getAttribute(a) ?? null, v => editEdge(i, { [a]: v }),
      { type: 'mat', tile: '1d', unset: 'inherit', fallback, none: none ? 'none' : undefined });
  }
  if (AO_SIDES[el.tagName]) {  // per element type; greyed for a line that doesn't block sight
    control(box, 'ao_side', e?.getAttribute('ao_side') ?? null, v => editEdge(i, { ao_side: v }),
      { options: AO_SIDES[el.tagName], unset: `inherit (${el.getAttribute('ao_side') ?? 'both'})`,
        disabled: aoSides(el) ? undefined : 'A line casts ambient occlusion only if it blocks sight' });
  }
  control(box, 'desc', e?.getAttribute('desc') ?? null, v => editEdge(i, { desc: v }), { label: 'desc (optional)' });
  button(box, 'Reset edge', () => editSel(x => { edgeChild(x, i, false)?.remove(); })).disabled = !e;
  button(box, 'Delete edge (Del)', deleteEdge).className = 'danger';
}

// Remove the selected edge's segment. A line loses an end segment, or splits in two at a middle one; a closed
// shape collapses the edge, its two vertices merging at the midpoint.
function deleteEdge() {
  const i = S.sel.edge, el = elAt(S.sel.idx), n = parsePts(el.getAttribute('points')).length;
  const line = el.tagName === 'line';
  if (n <= (line ? 2 : 3)) return status(`A ${el.tagName} needs at least ${line ? 2 : 3} points; delete the whole ${el.tagName} instead.`, true);
  S.sel.edge = undefined;
  editSel(x => {
    const pts = parsePts(x.getAttribute('points'));
    if (line && i > 0 && i < n - 2) {  // a middle segment: the part after it becomes a new line
      const rest = x.cloneNode(true);
      for (const a of ['id', 'link']) rest.removeAttribute(a);
      for (const e of edgeChildren(rest)) {
        const j = +e.getAttribute('i') - (i + 1);
        if (j < 0) e.remove(); else e.setAttribute('i', String(j));
      }
      rest.setAttribute('points', fmtPts(pts.slice(i + 1)));
      for (const e of edgeChildren(x)) if (+e.getAttribute('i') >= i) e.remove();
      x.setAttribute('points', fmtPts(pts.slice(0, i + 1)));
      x.after(rest);
      return;
    }
    if (line) {  // an end segment: drop the end point
      const v = i === 0 ? 0 : n - 1;
      renumberEdges(x, 'remove', v);
      pts.splice(v, 1);
    } else {  // merge points i and i+1 at the midpoint, at whichever index keeps the other edges' numbers
      const j = (i + 1) % n, mid = pts[i].map((c, k) => (c + pts[j][k]) / 2);
      renumberEdges(x, 'remove', i);
      if (j === 0) { pts[0] = mid; pts.pop(); } else { pts[i] = mid; pts.splice(j, 1); }
    }
    x.setAttribute('points', fmtPts(pts));
  });
}

// Keep <edge i> children and edges= on the same segments when a vertex is inserted or removed. Call before the
// new points are set. op 'insert': a vertex goes into edge i (both halves keep its settings); 'remove': vertex i
// goes (its two edges merge and keep the first one's settings).
function renumberEdges(el, op, i) {
  const closed = el.tagName !== 'line', last = parsePts(el.getAttribute('points')).length - 1;
  const drop = closed ? i : i === 0 ? 0 : i === last ? i - 1 : i;
  const f = op === 'insert' ? j => (j < i ? [j] : j === i ? [j, j + 1] : [j + 1])
    : j => (j === drop ? [] : j > drop ? [j - 1] : [j]);
  for (const e of edgeChildren(el).reverse()) {
    const [a, b] = f(+e.getAttribute('i'));
    if (a === undefined) { e.remove(); continue; }
    e.setAttribute('i', String(a));
    if (b !== undefined) { const c = e.cloneNode(true); c.setAttribute('i', String(b)); e.after(c); }
  }
  if (closed && el.getAttribute('edges')) {  // on a line, edges= means its sides
    const js = el.getAttribute('edges').split(/[\s,]+/).filter(Boolean).flatMap(j => f(+j));
    el.setAttribute('edges', [...new Set(js)].sort((a, b) => a - b).join(','));
  }
}

// ---------- material picker ----------
// A material field: thumbnail, name and a Pick button that opens the picker (opts as openPicker).
function matRow(parent, id, text, opts) {
  const row = div(parent, 'ctl matrow'), m = S.info.materials[id];
  const img = document.createElement('img'); img.alt = ''; img.title = m?.desc || '';
  if (m?.src) img.src = m.src; else img.style.visibility = 'hidden';
  const name = document.createElement('span'); name.className = 'name';
  name.textContent = id && !m ? `${text} (missing)` : text;
  row.append(img, name);
  const b = button(row, 'Pick', ev => {  // a second click on the field closes the picker it opened
    ev.preventDefault(); ev.stopPropagation();
    if (S.picker?.opener === (b.closest('label') ?? row)) closePicker(); else openPicker(b, opts);
  });
  b.title = 'Choose a material';
  if (!row.closest('label')) for (const x of [img, name]) x.onclick = () => b.click();  // a label does this itself
  return row;
}
// Every material the current map refers to, in document order.
function usedMats() {
  const out = new Set();
  for (const e of mapDoc().querySelectorAll('*')) for (const a of ['floor', 'wall', 'surface', 'material']) {
    const v = e.getAttribute(a);
    if (v && S.info.materials[v]) out.add(v);
  }
  return [...out];
}
// A popover by `anchor`: search (Enter picks the first match), All / 2D / 1D (starts at `tile`), the materials this
// map uses first, then the rest. `extra`: [label, value] choices above them (none, default, inherit); `cur` is marked.
// A floating panel (the picker, a style's menu); one at a time, it closes on a click elsewhere, Esc or a new selection.
// `opener`: the element that opened it: clicks on it toggle it instead of closing and reopening it.
function popover(opener, cls = 'picker') {
  closePicker();
  const pop = S.picker = div(document.body, cls);
  pop.dataset.sig = S.sel ? `${S.sel.idx}|${S.sel.edge ?? ''}` : '';
  pop.opener = opener;
  return pop;
}
function place(pop, anchor) {  // below the anchor (above it if there is no room), inside the window
  const r = anchor.getBoundingClientRect(), w = pop.offsetWidth, h = pop.offsetHeight;
  pop.style.left = `${Math.max(4, Math.min(r.right - w, innerWidth - w - 4))}px`;
  pop.style.top = `${r.bottom + h + 4 < innerHeight ? r.bottom + 4 : Math.max(4, r.top - h - 4)}px`;
}
function openPicker(anchor, { cur, tile = 'all', extra = [], onPick }) {
  const pop = popover(anchor.closest('label') ?? anchor.parentElement);
  const head = div(pop, 'row'), q = document.createElement('input');
  q.type = 'search'; q.placeholder = 'Search materials';
  head.appendChild(q);
  const filters = Object.fromEntries(['all', '2d', '1d'].map(t => [t, button(head, t === 'all' ? 'All' : t.toUpperCase(), () => { tile = t; fill(); })]));
  filters['2d'].title = 'Tiles both ways: floors, areas'; filters['1d'].title = 'A strip: walls, surfaces, lines';
  const body = div(pop, 'picker-body');
  const pick = v => { closePicker(); onPick(v); };
  let first = null;
  function fill() {
    for (const [t, b] of Object.entries(filters)) b.classList.toggle('active', t === tile);
    body.replaceChildren();
    if (extra.length) {
      const row = div(body, 'row');
      for (const [label, v] of extra) button(row, label, () => pick(v)).classList.toggle('active', v === cur);
    }
    const s = q.value.trim().toLowerCase();
    const ok = id => {
      const m = S.info.materials[id];
      return (tile === 'all' || m.tile === tile) && (!s || id.toLowerCase().includes(s) || (m.desc || '').toLowerCase().includes(s));
    };
    const used = usedMats().filter(ok), rest = Object.keys(S.info.materials).filter(id => ok(id) && !used.includes(id));
    first = used[0] ?? rest[0] ?? null;
    for (const [title, ids] of [['In this map', used], [used.length ? 'Other materials' : 'Materials', rest]]) {
      if (!ids.length) continue;
      sub(body, title);
      const grid = div(body, 'variants');
      for (const id of ids) {
        const m = S.info.materials[id], f = thumb(grid, m.src, `${id} (${m.tile})${m.desc ? `: ${m.desc}` : ''}`, id === cur, () => pick(id));
        const c = document.createElement('figcaption'); c.textContent = id; f.appendChild(c);
      }
    }
    if (!first) { const p = document.createElement('p'); p.className = 'hint'; p.textContent = 'No material matches.'; body.appendChild(p); }
  }
  q.oninput = fill;
  q.onkeydown = e => {
    if (e.key === 'Escape') closePicker();
    if (e.key === 'Enter' && first) pick(first);
  };
  fill();
  place(pop, anchor);
  q.focus();
}
function closePicker() { S.picker?.remove(); S.picker = null; }
document.addEventListener('pointerdown', e => {
  if (S.picker && !S.picker.contains(e.target) && !S.picker.opener.contains(e.target)) closePicker();
}, true);

// small DOM helpers for the inspector
function button(parent, text, fn) {
  const b = document.createElement('button'); b.textContent = text; b.onclick = fn; parent.appendChild(b); return b;
}
function div(parent, cls) { const d = document.createElement('div'); d.className = cls; parent.appendChild(d); return d; }
function sub(parent, text) { const h = document.createElement('h3'); h.textContent = text; parent.appendChild(h); return h; }
function thumb(parent, src, title, active, onclick) {
  const f = document.createElement('figure');
  f.className = active ? 'active' : '';
  const img = document.createElement('img');
  img.src = src; img.alt = img.title = title;
  if (onclick) { img.onclick = onclick; img.style.cursor = 'pointer'; }
  f.appendChild(img);
  parent.appendChild(f);
  return f;
}

// ---------- class editing ----------
const classSel = id => `class[id="${CSS.escape(id)}"]`;
const objsOf = (doc, id) => [...doc.querySelectorAll(`obj[class="${CSS.escape(id)}"]`)];

// Edit a class in whichever file defines it. fnMap(mapDoc) fixes up instances in the open map and returns whether
// it changed anything; for a library class that is a second edit (and a second undo step).
function editClass(id, fnClass, fnMap) {
  const file = S.info.classes[id].file;
  edit(file, doc => {
    const c = doc.querySelector(classSel(id));
    if (!c || fnClass(c, doc) === false) return false;
    if (fnMap && file === S.mapPath) fnMap(doc);
    return true;
  });
  if (fnMap && file !== S.mapPath) edit(S.mapPath, doc => fnMap(doc) || false);
}
// The <variant> elements of a class's first sprite, in the model's order. The src="…" shorthand becomes a first
// <variant>, so indices stay the same while the list is edited.
function spriteVariants(c) {
  const sp = c.getElementsByTagName('sprite')[0];
  if (!sp) return [];
  if (sp.hasAttribute('src')) {
    const v = c.ownerDocument.createElement('variant');
    v.setAttribute('src', sp.getAttribute('src'));
    sp.removeAttribute('src');
    sp.insertBefore(v, sp.firstChild);
  }
  return [...sp.children].filter(e => e.tagName === 'variant');
}
// Rewrite variant="N" pins in the open map after the class's variant list changed; f(n) -> new pin or null.
const remapPins = (id, f) => doc => {
  let changed = false;
  for (const o of objsOf(doc, id)) {
    const p = o.getAttribute('variant');
    if (p === null) continue;
    const n = f(+p);
    if (n === +p) continue;
    setAttrs(o, { variant: n === null ? null : String(n) });
    changed = true;
  }
  return changed;
};

function renderClass(box, id) {
  const k = S.info.classes[id], cel = S.docs[k.file]?.dom.querySelector(classSel(id));
  sub(box, `Class "${id}" (in ${k.file})`);
  if (!cel) return;
  const set = attrs => editClass(id, c => setAttrs(c, attrs));
  field(box, 'id', id, v => {
    v = v.trim();
    if (!v || v === id) return;
    if (!/^[A-Za-z_][\w.-]*$/.test(v)) return status('Use letters, digits, _ . - (starting with a letter or _).', true);
    if (S.info.classes[v] || S.docs[k.file].dom.querySelector(`[id="${CSS.escape(v)}"]`)) return status(`id "${v}" is already taken`, true);
    editClass(id, c => {
      setAttrs(c, { id: v });
      S.selClass = v;
      if (S.stampClass === id) S.stampClass = v;
    }, doc => { const os = objsOf(doc, id); os.forEach(o => o.setAttribute('class', v)); return os.length > 0; });
  });
  control(box, 'desc', cel.getAttribute('desc'), v => set({ desc: v }));
  for (const a of ['blocks_movement', 'blocks_sight']) control(box, a, cel.getAttribute(a), v => set({ [a]: v }));
  const sp = cel.getElementsByTagName('sprite')[0];
  for (const [a, label] of [['w', 'width (cells)'], ['h', 'height (cells)']]) {  // greyed without a sprite
    control(box, a, sp?.getAttribute(a) ?? null, v => editClass(id, c => setAttrs(c.getElementsByTagName('sprite')[0], { [a]: v })),
      { type: 'num', label, min: 0.1, max: 6, step: 0.05, def: '1', positive: true, disabled: sp ? undefined : 'This class has no sprite' });
  }
  shadowSection(box, a => cel.getAttribute(a), a => v => set({ [a]: v }), null, cel.getAttribute('blocks_movement') === 'true');

  const lel = [...cel.children].find(c => c.tagName === 'light');
  const lightEl = c => [...c.children].find(x => x.tagName === 'light');
  // a missing attribute shows the model's resolved value (e.g. white for no color), not the add-light defaults
  const lget = a => (a === 'light' ? String(!!lel) : lel?.getAttribute(a.slice(6)) ?? (k.light ? String(k.light[a.slice(6)]) : null));
  const lset = a => a === 'light'
    ? v => editClass(id, c => {
      if (v !== 'true') return lightEl(c)?.remove();
      const l = c.ownerDocument.createElement('light');
      setAttrs(l, { radius: LIGHT_DEFAULT.radius, color: LIGHT_DEFAULT.color });
      c.appendChild(l);
    })
    : v => v === null && a === 'light_radius' ? (status('A light needs a radius.', true), renderPanels()) : editClass(id, c => setAttrs(lightEl(c), { [a.slice(6)]: v }));
  lightSection(box, !!lel, lget, lset, null, null);

  const vs = k.sprites[0]?.variants || [];
  sub(box, `Variants (${vs.length})`);
  const grid = div(box, 'variants');
  vs.forEach((src, i) => {
    const f = thumb(grid, src, `variant ${i}`, false);
    const bar = div(f, 'bar');
    const swap = (a, b) => editClass(id, c => { const v = spriteVariants(c); v[a].before(v[b]); },
      remapPins(id, p => (p === a ? b : p === b ? a : p)));
    const left = button(bar, '←', () => swap(i - 1, i)); left.title = 'Move earlier'; left.disabled = i === 0;
    const right = button(bar, '→', () => swap(i, i + 1)); right.title = 'Move later'; right.disabled = i === vs.length - 1;
    const del = button(bar, '✕', () => editClass(id, c => { spriteVariants(c)[i].remove(); },
      remapPins(id, p => (p === i ? null : p > i ? p - 1 : p))));
    del.title = 'Remove this variant (the image file stays in assets/)'; del.disabled = vs.length < 2;
  });
  button(box, '+ Add variant…', () => $('#variant-files').click());
  const hint = document.createElement('p');
  hint.className = 'hint';
  hint.textContent = 'Instances without a variant pin re-pick when the number of variants changes.';
  box.appendChild(hint);

  sub(box, 'Other (edit in the XML)');
  if (!Object.keys(k.props).length) { const p = document.createElement('p'); p.className = 'hint'; p.textContent = 'None.'; box.appendChild(p); }
  for (const [key, val] of Object.entries(k.props)) {
    const p = document.createElement('p'); p.className = 'hint'; p.textContent = `${key}: ${val}`; box.appendChild(p);
  }
  const used = objsOf(mapDoc(), id).length;
  const del = button(box, 'Delete class', () => {
    if (confirm(`Delete class "${id}"? Its image files stay in assets/.`)) editClass(id, c => { c.remove(); });
  });
  del.className = 'danger'; del.disabled = used > 0;
  del.title = used ? `${used} instance(s) on this map use "${id}"; delete them first.` : '';
}

// ---------- tools ----------
function setTool(t) {
  S.tool = t;
  S.draw = null;
  document.querySelectorAll('#tools button').forEach(b => b.classList.toggle('active', b.dataset.tool === t));
  $('#viewport').className = `tool-${t}`;
  $('#door-kind-wrap').style.display = t === 'door' ? '' : 'none';
  const hints = {
    select: 'Click to select, drag to move. Drag empty space to pan; Ctrl/Cmd+wheel or pinch to zoom.',
    room: 'Drag for a rectangle, or click vertices and click the first one (or press Enter) to close. Alt = off-grid.',
    hole: 'Draw a pillar or abyss inside a room, like a room. wall="" on it removes its wall.',
    door: 'Click on a wall to place a door; drag its ends to resize.',
    area: `Click vertices of an area (${drawAttrs('area').material || 'import a material first'}); Enter or click the first vertex to close.`,
    line: `Click points of a line (${drawAttrs('line').material || 'import a material first'}); Enter or double-click to finish.`,
    stamp: `Click to place "${S.stampClass || 'pick a class'}". R rotates the next instance.`,
  };
  const why = S.info && CREATE[t] && createBlock(CREATE[t]);
  status(why || hints[t], !!why);
  if (S.info) renderPanels();
  drawOverlay();
}

function toCell(e) {
  const r = $('#overlay').getBoundingClientRect(), { width: W, height: H } = S.info.map;
  return { x: (e.clientX - r.left) / r.width * W, y: (e.clientY - r.top) / r.height * H };
}
// Grid snap interval in cells (0 = off), remembered in localStorage.
function snapPref() {
  try { const v = localStorage.getItem('mapmaker.snap'); if (['0', '1', '0.5', '0.25', '0.125'].includes(v)) return +v; } catch {}
  return 1;
}
const snapTo = (v, off = 0) => (S.snap ? Math.round((v - off) / S.snap) * S.snap + off : v);
const snapPt = (p, free) => (free ? [p.x, p.y] : [snapTo(p.x), snapTo(p.y)]);

function stampPos(p) {
  const s = S.info.classes[S.stampClass]?.sprites[0] || { w: 1, h: 1 };
  const odd90 = S.stampRot % 180 !== 0;
  const [w, h] = odd90 ? [s.h, s.w] : [s.w, s.h];
  const sn = (v, size) => (S.snap === 1 && Math.round(size) % 2 ? Math.floor(v) + 0.5 : snapTo(v)); // odd sprites centre on a half cell only at step 1
  return { x: sn(p.x, w), y: sn(p.y, h) };
}

// Where each creation tool puts new elements; createBlock says why that container can't take them (hidden or locked).
const CREATE = { room: 'base', hole: 'base', door: 'base', area: 'layer', line: 'layer', stamp: 'layer' };
function createBlock(where) {
  const doc = mapDoc(), want = S.activeLayer !== 'base' && S.activeLayer;
  const lay = where === 'base' ? doc.getElementsByTagName('base')[0]  // the same lookup as targetLayer
    : (want && doc.querySelector(`layer[id="${CSS.escape(want)}"]`)) || doc.getElementsByTagName('layer')[0];
  if (!lay) return null;  // made on demand: visible and unlocked
  const name = lay.tagName === 'base' ? 'Base' : lay.getAttribute('name') || lay.getAttribute('id');
  if (lay.getAttribute('visible') === 'false') return `Layer "${name}" is hidden: show it or pick another layer.`;
  if (lay.getAttribute('locked') === 'true') return `Layer "${name}" is locked: unlock it or pick another layer.`;
  return null;
}
// Grey out the creation tools that can't place anything right now (their tooltip says why).
function markBlockedTools() {
  document.querySelectorAll('#tools button').forEach(b => {
    const why = CREATE[b.dataset.tool] && createBlock(CREATE[b.dataset.tool]);
    b.dataset.title ??= b.title;
    b.classList.toggle('blocked', !!why);
    b.title = why ? `${b.dataset.title} — ${why}` : b.dataset.title;
  });
}

function targetLayer(doc) {
  const want = S.activeLayer !== 'base' ? S.activeLayer : null;
  let lay = want && doc.querySelector(`layer[id="${CSS.escape(want)}"]`);
  lay ||= doc.getElementsByTagName('layer')[0];
  if (!lay) {
    lay = doc.createElement('layer');
    setAttrs(lay, { id: 'objects', name: 'Objects' });
    doc.documentElement.appendChild(lay);
  }
  return lay;
}

function baseOf(doc) {
  let base = doc.getElementsByTagName('base')[0];
  if (!base) {
    base = doc.createElement('base');
    doc.documentElement.insertBefore(base, doc.getElementsByTagName('layer')[0] || null);
  }
  return base;
}

function addElement(tag, attrs, where) {
  return edit(S.mapPath, doc => {
    const el = doc.createElement(tag);
    setAttrs(el, attrs);
    (where === 'base' ? baseOf(doc) : targetLayer(doc)).appendChild(el);
    return el;
  });
}

function finishDrawing() {
  const d = S.draw;
  if (!d) return;
  S.draw = null;
  const why = createBlock(CREATE[d.kind]);  // the layer was hidden or locked while drawing
  if (why) { status(why, true); return drawOverlay(); }
  const pts = d.pts, smooth = d.smooth ? 'true' : null;
  if (d.kind === 'line' ? pts.length < 2 : pts.length < 3) { drawOverlay(); return; }
  if (d.kind === 'room') {
    edit(S.mapPath, doc => {
      const el = doc.createElement('room');
      setAttrs(el, { id: uniqueId(doc, 'room'), points: fmtPts(pts), smooth });
      applyStyle(el, drawAttrs('room'));
      baseOf(doc).appendChild(el);
      return el;
    });
  } else if (d.kind === 'hole') {
    // the topmost room containing the first point; shortcut: tests the raw polygon, not a smooth room's curve
    const room = [...mapDoc().querySelectorAll('base > room')].reverse()
      .find(r => insidePoly(pts[0], parsePts(r.getAttribute('points'))));
    if (!room) { status('Start a hole inside a room.', true); return drawOverlay(); }
    editEl(S.mapPath, locator(room), (r, doc) => {
      const el = doc.createElement('hole');
      setAttrs(el, { points: fmtPts(pts), smooth });
      applyStyle(el, drawAttrs('hole'));
      r.appendChild(el);
      return el;
    });
  } else if (d.kind === 'area') addElement('area', { ...drawAttrs('area'), points: fmtPts(pts), smooth });
  else addElement('line', { ...drawAttrs('line'), points: fmtPts(pts), smooth });
}

function insidePoly([x, y], pts) {  // ray casting
  let ins = false;
  pts.forEach(([x1, y1], i) => {
    const [x2, y2] = pts[(i + 1) % pts.length];
    if ((y1 > y) !== (y2 > y) && x < x1 + (y - y1) * (x2 - x1) / (y2 - y1)) ins = !ins;
  });
  return ins;
}

// Apply a move's new attributes; a room takes its holes along (they shift by the same amount).
function setMoved(el, attrs) {
  const before = parsePts(el.getAttribute('points'))[0];
  setAttrs(el, attrs);
  if (el.tagName !== 'room') return;
  const [x, y] = parsePts(el.getAttribute('points'))[0];
  for (const h of el.getElementsByTagName('hole')) {
    setAttrs(h, { points: fmtPts(parsePts(h.getAttribute('points')).map(([hx, hy]) => [hx + x - before[0], hy + y - before[1]])) });
  }
}

function placeDoor(p) {
  let best = null;
  for (const room of mapDoc().querySelectorAll('base > room')) {
    const pts = parsePts(room.getAttribute('points')), curved = curvedOf(room);
    pts.forEach((a, i) => {
      const b = pts[(i + 1) % pts.length], len = Math.hypot(b[0] - a[0], b[1] - a[1]);
      if (!len || curved[i]) return;  // doors only on straight edges
      const ux = (b[0] - a[0]) / len, uy = (b[1] - a[1]) / len;
      const t = (p.x - a[0]) * ux + (p.y - a[1]) * uy, dist = Math.abs((p.x - a[0]) * uy - (p.y - a[1]) * ux);
      if (t >= 0 && t <= len && dist < 0.6 && (!best || dist < best.dist)) best = { a, ux, uy, len, t, dist };
    });
  }
  if (!best) return status('Click closer to a straight wall to place a door (curved edges can\'t have one).', true);
  const half = Math.min(0.5, best.len / 2);
  const c = Math.min(Math.max(snapTo(best.t, 0.5), half), best.len - half);
  const at = t => [best.a[0] + best.ux * t, best.a[1] + best.uy * t];
  addElement('door', { kind: $('#door-kind').value, from: fmtPts([at(c - half)]), to: fmtPts([at(c + half)]) }, 'base');
}

function smoothSelected() {
  const el = S.sel && elAt(S.sel.idx);
  if (el && S.sel.edge != null) return toggleEdgeSmooth(el, S.sel.edge);
  editSel(e => setAttrs(e, { smooth: e.getAttribute('smooth') === 'true' ? null : 'true' }));
}

function flipSelected() {
  editSel(e => setAttrs(e, { flip: e.getAttribute('flip') === 'true' ? null : 'true' }));
}

// ---------- pointer ----------
const vp = $('#viewport');

vp.addEventListener('pointerdown', e => {
  if (!S.info) return;
  const p = toCell(e);
  vp.setPointerCapture(e.pointerId);
  if (e.button === 1 || e.button === 2) {
    S.drag = { kind: 'pan', sx: e.clientX, sy: e.clientY, px: S.panX, py: S.panY };
    return;
  }
  const handle = e.target.closest?.('[data-handle]');
  if (handle) {
    const [name, id] = handle.dataset.handle.split(':');
    if (e.detail === 2 && manipulators[name].remove) {  // double-click removes a vertex
      const attrs = manipulators[name].remove(elAt(S.sel.idx), id);
      if (attrs) editSel(el => { renumberEdges(el, 'remove', +id.slice(1)); setAttrs(el, attrs); });
      return;
    }
    S.drag = { kind: 'handle', name, id, start: p, moved: false };
    return;
  }
  const edge = e.target.closest?.('[data-edge]');
  if (edge && S.tool === 'select') {  // pick one edge of the selected shape; dragging still moves the shape
    S.sel.edge = +edge.dataset.edge;
    renderInspector();
    drawOverlay();
    S.drag = { kind: 'handle', name: 'move', id: 'body', start: p, moved: false };
    return;
  }
  const blocked = CREATE[S.tool] && createBlock(CREATE[S.tool]);
  if (blocked) return status(blocked, true);  // no invisible or uneditable new elements
  if (S.tool === 'select') {
    // topmost element under the pointer that isn't on a locked layer; locked ones are clicked through
    const hit = document.elementsFromPoint(e.clientX, e.clientY).map(n => n.closest('#map [data-idx]'))
      .find(n => n && !isLocked(elAt(+n.dataset.idx)));
    if (hit) {
      S.sel = { idx: +hit.dataset.idx };
      S.selClass = null;
      renderInspector();
      drawOverlay();
      const el = elAt(S.sel.idx);
      if (manipulatorsFor(el, S.info).includes('move')) S.drag = { kind: 'handle', name: 'move', id: 'body', start: p, moved: false };
    } else {
      S.sel = S.selClass = null;
      renderInspector();
      drawOverlay();
      S.drag = { kind: 'pan', sx: e.clientX, sy: e.clientY, px: S.panX, py: S.panY };
    }
  } else if (['room', 'hole', 'area', 'line'].includes(S.tool)) {
    if (['area', 'line'].includes(S.tool) && !drawAttrs(S.tool).material) return status('The library has no materials yet: add one in the Import images panel.', true);
    const q = snapPt(p, e.altKey);
    S.draw ||= { kind: S.tool, pts: [] };
    const first = S.draw.pts[0], last = S.draw.pts[S.draw.pts.length - 1];
    if (first && S.tool !== 'line' && Math.hypot(q[0] - first[0], q[1] - first[1]) < 0.3) return finishDrawing();
    if (last && Math.hypot(q[0] - last[0], q[1] - last[1]) < 0.01) return S.tool === 'line' ? finishDrawing() : undefined;
    if (['room', 'hole'].includes(S.tool) && !S.draw.pts.length) S.drag = { kind: 'rect', start: q };
    S.draw.pts.push(q);
    drawOverlay();
  } else if (S.tool === 'door') placeDoor(p);
  else if (S.tool === 'stamp') {
    if (!S.stampClass) return status('Pick a class in the Classes panel first.', true);
    const q = e.altKey ? p : stampPos(p);
    addElement('obj', { class: S.stampClass, x: fmt(q.x), y: fmt(q.y), rot: S.stampRot ? String(S.stampRot) : null });
  }
});

vp.addEventListener('pointermove', e => {
  if (!S.info) return;
  const p = toCell(e);
  S.mouse = p;
  const d = S.drag;
  if (!d) { if (S.draw || S.tool === 'stamp') drawOverlay(); return; }
  if (d.kind === 'pan') {
    S.panX = d.px + e.clientX - d.sx; S.panY = d.py + e.clientY - d.sy;
    return applyView();
  }
  if (d.kind === 'rect') {
    const q = snapPt(p, e.altKey);
    const min = S.snap || 0.1;  // snap off: ignore click jitter
    if (Math.abs(q[0] - d.start[0]) >= min || Math.abs(q[1] - d.start[1]) >= min) S.draw.rect = [d.start, q];
    return drawOverlay();
  }
  if (d.kind === 'handle') {
    const el = elAt(S.sel.idx);
    d.attrs = manipulators[d.name].drag(el, manipCtx(el, e.altKey), d.id, p, d.start);
    d.moved ||= Math.hypot(p.x - d.start.x, p.y - d.start.y) > 0.1;
    // live preview: objects move/rotate in place; everything else shows its new outline
    const g = $(`#map [data-idx="${S.sel.idx}"]`);
    S.svgText = null;  // the shown SVG no longer matches its text: the next refresh must replace it
    if (el.tagName === 'obj' && g) {
      const t = el.cloneNode(); setAttrs(t, d.attrs);
      const sc = +t.getAttribute('scale') || 1;
      g.setAttribute('transform', `translate(${t.getAttribute('x')},${t.getAttribute('y')}) rotate(${t.getAttribute('rot') || 0}) scale(${t.getAttribute('flip') === 'true' ? -sc : sc},${sc})`);
    } else {
      document.querySelectorAll(`#map [data-idx="${S.sel.idx}"]`).forEach(n => { n.style.opacity = 0.35; });
    }
    drawOverlay(d.attrs);
  }
});

vp.addEventListener('pointerup', () => {
  const d = S.drag;
  S.drag = null;
  if (!d) return;
  if (d.kind === 'rect') {
    if (S.draw?.rect) {
      const [[ax, ay], [bx, by]] = S.draw.rect;
      S.draw.pts = [[ax, ay], [bx, ay], [bx, by], [ax, by]];
      finishDrawing();
    }
  } else if (d.kind === 'handle') {
    const mid = d.name === 'vertices' && d.id[0] === 'm';  // a midpoint handle: inserts a vertex into edge i
    if (d.moved && d.attrs) {
      editSel(el => {
        if (mid) renumberEdges(el, 'insert', +d.id.slice(1));
        (d.name === 'move' ? setMoved : setAttrs)(el, d.attrs);
      });
    } else if (mid) { S.sel.edge = +d.id.slice(1); renderInspector(); drawOverlay(); }  // a click on it picks the edge
    else drawOverlay();
  }
});

vp.addEventListener('dblclick', e => {
  if (['line', 'area', 'room', 'hole'].includes(S.tool)) return finishDrawing();
  const el = S.sel && elAt(S.sel.idx);
  if (S.tool === 'select' && el?.hasAttribute('link') && !e.target.closest?.('[data-handle]')) followLink(el);
});
vp.addEventListener('contextmenu', e => e.preventDefault());

vp.addEventListener('wheel', e => {
  e.preventDefault();
  if (e.ctrlKey || e.metaKey) {  // pinch or Ctrl/Cmd+wheel: zoom around the cursor
    // A pinch sends many small deltas; a mouse wheel notch sends one big one (~100 px, or 3 lines).
    // Capping each event keeps pinch unchanged and makes one notch ~10%.
    // ponytail: magnitude heuristic; a very fast pinch is capped a little too.
    const dy = e.deltaMode === 1 ? e.deltaY * 33 : e.deltaY;
    const r = vp.getBoundingClientRect();
    zoomTo(S.zoom * Math.exp(-Math.max(-10, Math.min(10, dy)) * 0.01), e.clientX - r.left, e.clientY - r.top);
  } else { S.panX -= e.deltaX; S.panY -= e.deltaY; applyView(); }
}, { passive: false });

// ---------- keyboard ----------
// where an element sits, for Shift+arrow: its first point (rooms, areas, lines), a door's start, else x/y
const anchor = x => parsePts(x.getAttribute('points') || x.getAttribute('from') || '')[0] ?? [+x.getAttribute('x') || 0, +x.getAttribute('y') || 0];
document.addEventListener('keydown', e => {
  if (e.target.closest('input, textarea, select')) return;
  if (e.key === 'Escape' && S.picker) return closePicker();
  const mod = e.metaKey || e.ctrlKey, k = e.key.toLowerCase();
  if (mod && k === 'z') { e.preventDefault(); return e.shiftKey ? hist(S.redo, S.undo) : hist(S.undo, S.redo); }
  if (mod && k === 'y') { e.preventDefault(); return hist(S.redo, S.undo); }
  const el = S.sel && elAt(S.sel.idx);
  if (mod && k === 'd' && el) {
    e.preventDefault();
    if (isLocked(el) || el.closest('layer[visible="false"]')) return status("Its layer is hidden or locked: the copy can't go there.", true);
    return editSel((x, doc) => {
      const c = x.cloneNode(true);
      for (const e of [c, ...c.getElementsByTagName('*')]) e.removeAttribute('id');  // a room's holes too
      x.after(c);
      setMoved(c, manipulators.move.drag(c, { free: false, step: 1 }, 'body', { x: 1, y: 1 }, { x: 0, y: 0 }));
      return c;
    });
  }
  if (mod) return;
  if (k === 'escape') {  // back from an edge to its element, else deselect
    if (S.sel?.edge != null && !S.draw) S.sel.edge = undefined; else { S.draw = null; S.sel = S.selClass = null; }
    renderInspector();
    return drawOverlay();
  }
  if (k === 'enter') return finishDrawing();
  const tools = { v: 'select', w: 'room', h: 'hole', d: 'door', a: 'area', l: 'line', s: 'stamp' };
  if (tools[k]) return setTool(tools[k]);
  if (k === 'g') { S.grid = !S.grid; return drawOverlay(); }
  if (k === '0') return fitView();
  if (k === 'r') {
    const step = e.shiftKey ? -90 : 90;
    if (S.tool === 'stamp') { S.stampRot = (S.stampRot + step + 360) % 360; return drawOverlay(); }
    if (el?.tagName === 'obj') return editSel(x => setAttrs(x, { rot: fmt(((+x.getAttribute('rot') || 0) + step + 360) % 360) }));
  }
  if (k === 'f' && el) return flipSelected();
  if (k === 'c' && ['room', 'hole', 'area', 'line'].includes(S.tool)) {  // also before the first click
    S.draw ||= { kind: S.tool, pts: [] };
    S.draw.smooth = !S.draw.smooth;
    return drawOverlay();
  }
  if (k === 'c' && ['room', 'hole', 'area', 'line'].includes(el?.tagName)) return smoothSelected();
  if ((k === 'delete' || k === 'backspace') && el && S.sel.edge != null) { e.preventDefault(); return deleteEdge(); }
  if ((k === 'delete' || k === 'backspace') && el && el !== el.ownerDocument.documentElement) {
    e.preventDefault();
    return editSel(x => { x.remove(); S.sel = null; return true; });
  }
  const arrows = { arrowleft: [-1, 0], arrowright: [1, 0], arrowup: [0, -1], arrowdown: [0, 1] };
  if (arrows[k] && el && manipulatorsFor(el, S.info).includes('move')) {
    e.preventDefault();
    if (e.repeat && S.busy) return;  // a held key skips repeats while the last nudge is still saving: no backlog
    const [dx, dy] = arrows[k];
    return editSel(x => {
      let d = { x: dx * 0.05, y: dy * 0.05 };
      if (e.shiftKey) {  // to the next line of the snap grid (1 if snap is off), measured at the element's first point
        const s = S.snap || 1, [ax, ay] = anchor(x);
        const next = (v, dir) => (dir > 0 ? Math.floor(v / s + 1e-6) + 1 : Math.ceil(v / s - 1e-6) - 1) * s;
        d = { x: dx ? next(ax, dx) - ax : 0, y: dy ? next(ay, dy) - ay : 0 };
      }
      return setMoved(x, manipulators.move.drag(x, { free: true }, 'body', d, { x: 0, y: 0 }));
    }, `nudge ${S.sel.idx}`);
  }
});

// ---------- toolbar & panels wiring ----------
document.querySelectorAll('#tools button').forEach(b => { b.onclick = () => setTool(b.dataset.tool); });
$('#undo').onclick = () => hist(S.undo, S.redo);
$('#redo').onclick = () => hist(S.redo, S.undo);
$('#snap').value = String(S.snap);
$('#snap').onchange = e => {  // blur: keys go back to the map (arrows would change the snap otherwise)
  S.snap = +e.target.value; e.target.blur(); try { localStorage.setItem('mapmaker.snap', e.target.value); } catch {}
};
$('#grid-toggle').onclick = () => { S.grid = !S.grid; drawOverlay(); };
for (const cb of document.querySelectorAll('[data-debug]')) {
  cb.onchange = () => { S.debug[cb.checked ? 'add' : 'delete'](cb.dataset.debug); refresh(); };
}
document.addEventListener('click', e => { if (!e.target.closest('#debug-menu')) $('#debug-menu').open = false; });
$('#light-toggle').onclick = e => { S.light = !S.light; e.target.classList.toggle('active', S.light); refresh(); };
$('#add-layer').onclick = () => {
  const name = prompt('Layer name', 'New layer');
  if (!name) return;
  edit(S.mapPath, doc => {
    const lay = doc.createElement('layer');
    const id = uniqueId(doc, 'layer');
    setAttrs(lay, { id, name });
    doc.documentElement.appendChild(lay);
    S.activeLayer = id;
    return lay;
  });
};
const bgEdit = attrs => edit(S.mapPath, doc => {
  const base = baseOf(doc);
  let bg = base.getElementsByTagName('background')[0];
  if (!bg) { bg = doc.createElement('background'); base.insertBefore(bg, base.firstElementChild); }
  setAttrs(bg, attrs);
});
$('#bg-color').onchange = e => bgEdit({ color: e.target.value });
$('#bg-lit').onchange = e => bgEdit({ lit: e.target.checked ? 'true' : null });
$('#bg-ambient').onchange = e => bgEdit({ ambient: e.target.value });
const neutral = v => v.toLowerCase() === '#ffffff' ? null : v;  // white ambient light is the default: no attribute
$('#bg-ambient_color').onchange = e => bgEdit({ ambient_color: neutral(e.target.value) });
$('#map-ambient_color').onchange = e => edit(S.mapPath, doc => setAttrs(doc.documentElement, { ambient_color: neutral(e.target.value) }));
$('#map-name').onchange = e => edit(S.mapPath, doc => setAttrs(doc.documentElement, { name: e.target.value || null }));
for (const a of ['width', 'height', 'ppc']) {
  $(`#map-${a}`).onchange = e => {
    const v = +e.target.value, max = a === 'ppc' ? 1000 : Infinity;  // a huge ppc makes the PNG export hang
    if (!(v >= 1 && v <= max)) { renderPanels(); return status(`Must be a number from 1${a === 'ppc' ? ' to 1000' : ''}.`, true); }
    edit(S.mapPath, doc => setAttrs(doc.documentElement, { [a]: String(a === 'ppc' ? Math.round(v) : v) }));
  };
}
for (const [a, d] of MAP_SLIDERS) {  // the default value removes the attribute
  $(`#map-${a}`).oninput = e => { $(`#map-${a}-val`).value = (+e.target.value).toFixed(DIGITS[a] ?? 2); };
  $(`#map-${a}`).onchange = e => edit(S.mapPath, doc => setAttrs(doc.documentElement, { [a]: +e.target.value === +d ? null : e.target.value }));
}

// import
async function uploadAsset(file, params) {  // -> {id, file} or null (error shown)
  const r = await api(`/api/asset?${new URLSearchParams({ ...params, filename: file.name, map: S.mapPath })}`, { method: 'POST', body: file });
  if (!r.ok) { status(r.body?.error || 'import failed', true); return null; }
  status(`Imported ${file.name} as ${r.body.id}`);
  return r.body;
}
$('#variant-files').onchange = async e => {  // "+ Add variant…" in the class inspector
  const inp = e.target, id = S.selClass;
  if (!id) return;
  S.busy = true;
  try { for (const f of inp.files) if (!await uploadAsset(f, { kind: 'sprite', class: id })) break; }
  finally { S.busy = false; inp.value = ''; }
  poll();
};
const drop = $('#drop');
drop.addEventListener('dragover', e => { e.preventDefault(); drop.classList.add('over'); });
drop.addEventListener('dragleave', () => drop.classList.remove('over'));
drop.addEventListener('drop', e => {
  e.preventDefault();
  drop.classList.remove('over');
  $('#files').files = e.dataTransfer.files;
  status(`${e.dataTransfer.files.length} file(s) ready; choose the kind and press Import.`);
});
$('#imp-go').onclick = async () => {
  const files = [...$('#files').files];
  if (!files.length) return status('Choose or drop image files first.', true);
  const kind = $('#imp-kind').value;
  let cls = $('#imp-class').value;
  S.busy = true;
  try {
    for (const [i, f] of files.entries()) {
      const q = { kind, seamless: $('#imp-seamless').value, desc: $('#imp-desc').value };
      if (kind === 'sprite' && cls) q.class = cls;
      else if ($('#imp-id').value) q.id = files.length > 1 && kind !== 'sprite' ? `${$('#imp-id').value}_${i + 1}` : $('#imp-id').value;
      const r = await uploadAsset(f, q);
      if (!r) break;
      if (kind === 'sprite' && !cls) cls = r.id;  // further files become variants of the new class
    }
  } finally { S.busy = false; }
  $('#files').value = '';
  poll();
};

$('#map-pick').onchange = async e => {
  if (e.target.value) return openMap(e.target.value);
  e.target.value = S.mapPath;  // "New map…"
  const name = prompt('Name of the new map (e.g. "Upper floor")');
  if (!name) return;
  const r = await api(`/api/map?${q()}&name=${encodeURIComponent(name)}`, { method: 'POST' });
  if (!r.ok) return status(r.body?.error || 'could not create the map', true);
  await poll();
  openMap(r.body.map);
};
window.addEventListener('hashchange', () => openMap(decodeURIComponent(location.hash.slice(1))));

// ---------- start ----------
(async () => {
  setTool('select');
  S.mapPath = decodeURIComponent(location.hash.slice(1)) || null;
  applyView();
  await poll();
  if (!S.info) await refresh();
  fitView();
  setInterval(poll, 500);
})();
