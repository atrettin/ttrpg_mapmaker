// Manipulators: the editing handles a selected element shows. Base classes (Python, model.BASES) and element
// kinds (model.ELEMENT_MANIPULATORS) declare manipulators by name; this file implements them.
// A manipulator only computes new attribute values; the app writes them to the XML and re-renders.
//
//   handles(el, ctx)             -> [{id, x, y}]   handle positions in cells
//   drag(el, ctx, id, p, start)  -> {attr: value}  p/start: pointer in cells; ctx.free: Alt held (no snap)
//   body: true                   -> dragging the element itself (not a handle) uses this manipulator

export const fmt = v => String(+(+v).toFixed(3));
export const parsePts = s => (s || '').trim().split(/\s+/).filter(Boolean).map(p => p.split(',').map(Number));
export const fmtPts = pts => pts.map(([x, y]) => `${fmt(x)},${fmt(y)}`).join(' ');
// Same uniform Catmull-Rom curve as render.smooth: n points per edge, every coordinate interpolated.
export function smooth(pts, closed, n = 8) {
  const m = pts.length;
  if (m < (closed ? 3 : 2)) return pts;
  const at = i => pts[closed ? ((i % m) + m) % m : Math.max(0, Math.min(m - 1, i))], out = [];
  for (let i = 0; i < (closed ? m : m - 1); i++) {
    const [p0, p1, p2, p3] = [at(i - 1), at(i), at(i + 1), at(i + 2)];
    for (let k = 0; k < n; k++) {
      const t = k / n;
      out.push(p1.map((b, j) => { const a = p0[j], c = p2[j], d = p3[j];
        return 0.5 * (2 * b + (c - a) * t + (2 * a - 5 * b + 4 * c - d) * t * t + (3 * b - a - 3 * c + d) * t ** 3); }));
    }
  }
  return closed ? out : [...out, pts[m - 1]];
}
const num = (el, a, d = 0) => (el.hasAttribute(a) ? +el.getAttribute(a) : d);
const snap = (v, free) => (free ? v : Math.round(v));

export const manipulators = {
  move: {
    body: true,
    handles: () => [],
    drag(el, ctx, id, p, start) {
      const dx = snap(p.x - start.x, ctx.free), dy = snap(p.y - start.y, ctx.free);
      if (el.hasAttribute('points')) return { points: fmtPts(parsePts(el.getAttribute('points')).map(([x, y]) => [x + dx, y + dy])) };
      if (el.hasAttribute('from')) {
        const sh = a => fmtPts(parsePts(el.getAttribute(a)).map(([x, y]) => [x + dx, y + dy]));
        return { from: sh('from'), to: sh('to') };
      }
      return { x: fmt(num(el, 'x') + dx), y: fmt(num(el, 'y') + dy) };
    },
  },

  rotate: {
    handles(el, ctx) {
      const r = (ctx.radius || 0.5) + 0.6, a = num(el, 'rot') * Math.PI / 180;
      return [{ id: 'rot', x: num(el, 'x') + r * Math.sin(a), y: num(el, 'y') - r * Math.cos(a) }];
    },
    drag(el, ctx, id, p) {
      let deg = Math.atan2(p.x - num(el, 'x'), -(p.y - num(el, 'y'))) * 180 / Math.PI;
      if (!ctx.free) deg = Math.round(deg / 15) * 15;
      return { rot: fmt(((deg % 360) + 360) % 360) };
    },
  },

  vertices: {
    handles(el) {
      const pts = parsePts(el.getAttribute('points'));
      const closed = el.tagName !== 'line';
      const hs = pts.map(([x, y], i) => ({ id: `v${i}`, x, y }));
      const n = closed ? pts.length : pts.length - 1;
      for (let i = 0; i < n; i++) {  // midpoints: drag to insert a vertex
        const [a, b] = [pts[i], pts[(i + 1) % pts.length]];
        hs.push({ id: `m${i}`, x: (a[0] + b[0]) / 2, y: (a[1] + b[1]) / 2, minor: true });
      }
      return hs;
    },
    drag(el, ctx, id, p) {
      const pts = parsePts(el.getAttribute('points'));
      const q = [snap(p.x, ctx.free), snap(p.y, ctx.free)];
      const i = +id.slice(1);
      if (id[0] === 'v') pts[i] = q; else pts.splice(i + 1, 0, q);
      return { points: fmtPts(pts) };
    },
    // double-click on a vertex removes it
    remove(el, id) {
      const pts = parsePts(el.getAttribute('points'));
      const min = el.tagName === 'line' ? 2 : 3;
      if (id[0] !== 'v' || pts.length <= min) return null;
      pts.splice(+id.slice(1), 1);
      return { points: fmtPts(pts) };
    },
  },

  segment_ends: {
    handles(el) {
      const [[ax, ay]] = parsePts(el.getAttribute('from')), [[bx, by]] = parsePts(el.getAttribute('to'));
      return [{ id: 'from', x: ax, y: ay }, { id: 'to', x: bx, y: by }];
    },
    drag(el, ctx, id, p) {
      // keep the end on its wall line: project onto the door's own direction
      const [[ax, ay]] = parsePts(el.getAttribute('from')), [[bx, by]] = parsePts(el.getAttribute('to'));
      const [ox, oy] = id === 'from' ? [bx, by] : [ax, ay];
      const len = Math.hypot(bx - ax, by - ay) || 1, ux = (bx - ax) / len, uy = (by - ay) / len;
      let t = (p.x - ox) * ux + (p.y - oy) * uy;
      if (!ctx.free) t = Math.round(t * 2) / 2;
      if (Math.abs(t) < 0.5) t = t < 0 ? -0.5 : 0.5;
      return { [id]: fmtPts([[ox + ux * t, oy + uy * t]]) };
    },
  },
};

// Effective manipulators for an XML element, from the server's resolved class info.
export function manipulatorsFor(el, info) {
  const names = el.tagName === 'obj' ? info.classes[el.getAttribute('class')]?.manipulators || ['move']
    : info.elements[el.tagName] || [];
  return names.filter(n => {
    if (!manipulators[n]) console.warn(`unknown manipulator '${n}' (newer file?), skipped`);
    return manipulators[n];
  });
}
