// Manipulators: the editing handles a selected element shows. Base classes (Python, model.BASES) and element
// kinds (model.ELEMENT_MANIPULATORS) declare manipulators by name; this file implements them.
// A manipulator only computes new attribute values; the app writes them to the XML and re-renders.
//
//   handles(el, ctx)             -> [{id, x, y}]   handle positions in cells
//   drag(el, ctx, id, p, start)  -> {attr: value}  p/start: pointer in cells; ctx.free: Alt held (no snap)
//   body: true                   -> dragging the element itself (not a handle) uses this manipulator

export const fmt = v => String(+(+v).toFixed(3));
export const parsePts = s => (s || '').trim().split(/\s+/).filter(Boolean).map(p => p.split(',').map(Number));
export const fmtPts = pts => pts.map(p => p.map(fmt).join(',')).join(' ');  // keeps a line point's width (x,y,w)
// Same as render._smooth: a centripetal Catmull-Rom curve, n points per curved edge; `curved` (per edge, null = all)
// leaves the other edges straight (one segment). Every coordinate is interpolated. Returns {pts, src}: src[j] is
// the element edge (point i -> i+1) that output edge j belongs to.
export function smoothEdges(pts, closed, curved = null, n = 8) {
  const m = pts.length;
  if (m < (closed ? 3 : 2)) return { pts, src: pts.slice(closed ? 0 : 1).map((_, i) => i) };
  const at = i => pts[closed ? ((i % m) + m) % m : Math.max(0, Math.min(m - 1, i))];
  const gap = (a, b) => Math.hypot(b[0] - a[0], b[1] - a[1]) ** 0.5;
  // centripetal tangents at both ends of edge i, as render._tangents; a per-vertex corner mode goes here
  const tangents = i => {
    const [p0, p1, p2, p3] = [at(i - 1), at(i), at(i + 1), at(i + 2)], d1 = gap(p1, p2) || 1;
    const d0 = gap(p0, p1) || d1, d2 = gap(p2, p3) || d1;
    return [p1.map((b, j) => d1 * ((b - p0[j]) / d0 - (p2[j] - p0[j]) / (d0 + d1) + (p2[j] - b) / d1)),
      p2.map((c, j) => d1 * ((c - p1[j]) / d1 - (p3[j] - p1[j]) / (d1 + d2) + (p3[j] - c) / d2))];
  };
  const out = [], src = [];
  for (let i = 0; i < (closed ? m : m - 1); i++) {
    if (curved && !curved[i]) { out.push(pts[i]); src.push(i); continue; }
    const p1 = at(i), p2 = at(i + 1), [m1, m2] = tangents(i);
    for (let k = 0; k < n; k++) {
      const t = k / n, h00 = 2 * t ** 3 - 3 * t ** 2 + 1, h10 = t ** 3 - 2 * t ** 2 + t, h01 = 3 * t ** 2 - 2 * t ** 3, h11 = t ** 3 - t ** 2;
      out.push(p1.map((a, j) => h00 * a + h10 * m1[j] + h01 * p2[j] + h11 * m2[j]));
      src.push(i);
    }
  }
  return { pts: closed ? out : [...out, pts[m - 1]], src };
}
export const smooth = (pts, closed, curved = null, n = 8) => smoothEdges(pts, closed, curved, n).pts;
// Per edge of a room, hole, area or line: drawn curved? Its <edge smooth>, else the element's smooth.
export function curvedOf(el) {
  const n = parsePts(el.getAttribute('points')).length - (el.tagName === 'line' ? 1 : 0);
  const own = el.getAttribute('smooth') === 'true', c = Array.from({ length: Math.max(n, 0) }, () => own);
  for (const e of el.children) {
    const i = +e.getAttribute('i');
    if (e.tagName === 'edge' && e.hasAttribute('smooth') && i >= 0 && i < n) c[i] = e.getAttribute('smooth') === 'true';
  }
  return c;
}
const num = (el, a, d = 0) => (el.hasAttribute(a) ? +el.getAttribute(a) : d);
const snap = (v, ctx, step = ctx.step ?? 1) => (ctx.free || !step ? v : Math.round(v / step) * step); // ctx.step: grid step in cells (default 1), 0 = off
// A line point's band width: its own third value, else width=, else the material's thickness (ctx.thickness).
const widthAt = (el, ctx, p) => p[2] ?? (num(el, 'width') || ctx.thickness || 0.25);
// Unit normal (right of travel) at vertex i of an open polyline; on a smooth line, the curve's own tangent there.
function normalAt(pts, i, smoothed) {
  const u = (a, b) => { const l = Math.hypot(b[0] - a[0], b[1] - a[1]) || 1; return [(b[0] - a[0]) / l, (b[1] - a[1]) / l]; };
  const a = pts[Math.max(0, i - 1)], v = pts[i], b = pts[Math.min(pts.length - 1, i + 1)];
  let t = smoothed ? u(a, b) : [u(a, v), u(v, b)].reduce((s, d) => [s[0] + d[0], s[1] + d[1]]);
  if (Math.hypot(...t) < 1e-9) t = i > 0 ? u(a, v) : u(v, b);  // a doubled-back vertex: use the incoming segment
  const [tx, ty] = u([0, 0], t);
  return [-ty, tx];
}

export const manipulators = {
  move: {
    body: true,
    handles: () => [],
    drag(el, ctx, id, p, start) {
      const dx = snap(p.x - start.x, ctx), dy = snap(p.y - start.y, ctx);
      if (el.hasAttribute('points')) return { points: fmtPts(parsePts(el.getAttribute('points')).map(([x, y, ...w]) => [x + dx, y + dy, ...w])) };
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
      const n = closed ? pts.length : pts.length - 1, c = curvedOf(el);
      const { pts: cv, src } = smoothEdges(pts, closed, c);
      for (let i = 0; i < n; i++) {  // midpoints (on the curve, for a curved edge): drag to insert a vertex
        const [a, b] = [pts[i], pts[(i + 1) % pts.length]];
        const mid = (c[i] && cv[src.indexOf(i) + 4]) || [(a[0] + b[0]) / 2, (a[1] + b[1]) / 2];  // t = 0.5 of n = 8 (a 2-point room isn't smoothed)
        hs.push({ id: `m${i}`, x: mid[0], y: mid[1], minor: true });
      }
      return hs;
    },
    drag(el, ctx, id, p) {
      const pts = parsePts(el.getAttribute('points'));
      const q = [snap(p.x, ctx), snap(p.y, ctx)];
      const i = +id.slice(1);
      if (id[0] === 'v') pts[i] = [...q, ...pts[i].slice(2)];  // keep the vertex's width
      else {
        const [a, b] = [pts[i], pts[(i + 1) % pts.length]];
        if (a.length > 2 || b.length > 2) q.push((widthAt(el, ctx, a) + widthAt(el, ctx, b)) / 2);
        pts.splice(i + 1, 0, q);
      }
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

  // line only: one handle per vertex on the band's right edge; dragging it sets that point's width (x,y,w)
  width: {
    handles(el, ctx) {
      const pts = parsePts(el.getAttribute('points')), c = curvedOf(el);
      return pts.map((p, i) => {
        const [nx, ny] = normalAt(pts, i, c[i - 1] ?? c[i]), h = widthAt(el, ctx, p) / 2;
        return { id: `w${i}`, x: p[0] + nx * h, y: p[1] + ny * h, minor: true };
      });
    },
    drag(el, ctx, id, p) {
      const pts = parsePts(el.getAttribute('points')), i = +id.slice(1);
      const c = curvedOf(el), [nx, ny] = normalAt(pts, i, c[i - 1] ?? c[i]);
      let w = 2 * Math.abs((p.x - pts[i][0]) * nx + (p.y - pts[i][1]) * ny);
      if (!ctx.free) w = Math.round(w / 0.05) * 0.05;
      pts[i] = [pts[i][0], pts[i][1], w];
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
      const s = ctx.free ? 0 : Math.min(ctx.step, 0.5);  // half cells at snap 1, as before; finer steps go finer
      if (s) t = Math.round(t / s) * s;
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
