"""Map model -> SVG (used by the GUI and, rasterised, for PNG export). One renderer for everything."""

from __future__ import annotations

import base64
import itertools
import math
import zlib
from functools import lru_cache
from html import escape
from pathlib import Path

import shapely
from PIL import Image

from . import geometry
from .model import (
    Area,
    Hole,
    Label,
    Line,
    Map,
    Obj,
    curved,
    edge_line_surface,
    edge_material,
    edge_surface,
    edge_wall,
    effective_light,
)

EPS = 1e-6
DOOR_THICKNESS = 0.2
EVENODD_CLIP, BLACK_EVENODD = 'clip-rule="evenodd"', 'fill="#000" fill-rule="evenodd"'
MITRE_LIMIT = 4.0  # shortcut: very sharp corners get their mitre clipped


@lru_cache(maxsize=512)
def image_size(path: Path, mtime: float) -> tuple[int, int]:
    with Image.open(path) as im:
        return im.size


def _size(path: Path):
    return image_size(path, path.stat().st_mtime)


def tile_length(mat) -> float:
    """Length of one 1D tile along the line, in cells."""
    if mat.size:
        return mat.size
    w, h = _size(mat.src)
    return mat.thickness * w / h


def signed_area(pts) -> float:
    """Shoelace in screen coords (y down): positive = clockwise on screen."""
    return sum(x1 * y2 - x2 * y1 for (x1, y1), (x2, y2) in zip(pts, pts[1:] + pts[:1])) / 2


def _tangents(at, i):
    """Centripetal Catmull-Rom (alpha 0.5) tangents at both ends of edge i -> i+1, scaled to that edge's [0, 1]
    parameter, from the neighbouring points (whatever their edges are). Knot gaps are sqrt(distance), so uneven edges
    don't overshoot or loop. A zero-length neighbour edge (an open end repeats its point) borrows this edge's gap.
    A per-vertex corner mode would go here."""
    p0, p1, p2, p3 = at(i - 1), at(i), at(i + 1), at(i + 2)
    gap = lambda a, b: math.hypot(b[0] - a[0], b[1] - a[1]) ** 0.5
    d1 = gap(p1, p2) or 1
    d0, d2 = gap(p0, p1) or d1, gap(p2, p3) or d1
    m1 = tuple(d1 * ((b - a) / d0 - (c - a) / (d0 + d1) + (c - b) / d1) for a, b, c in zip(p0, p1, p2))
    m2 = tuple(d1 * ((c - b) / d1 - (e - b) / (d1 + d2) + (e - c) / d2) for b, c, e in zip(p1, p2, p3))
    return m1, m2


def _smooth(pts, closed, n=8, curved=None):
    """smooth(), plus the source edge of every output edge."""
    out, src = _smooth_cached(tuple(map(tuple, pts)), closed, n, None if curved is None else tuple(curved))
    return list(out), list(src)


@lru_cache(maxsize=1024)  # pure: walls, lighting and AO smooth the same outlines many times per render
def _smooth_cached(pts, closed, n, curved):
    m = len(pts)
    if m < (3 if closed else 2):
        return list(pts), list(range(max(m - (not closed), 0)))
    at = (lambda i: pts[i % m]) if closed else (lambda i: pts[max(0, min(m - 1, i))])
    out, src = [], []
    for i in range(m if closed else m - 1):
        if curved is not None and not curved[i]:  # a straight edge: one exact segment
            out.append(tuple(pts[i]))
            src.append(i)
            continue
        p1, p2, (m1, m2) = at(i), at(i + 1), _tangents(at, i)
        for k in range(n):
            t = k / n
            h00, h10, h01, h11 = 2 * t**3 - 3 * t**2 + 1, t**3 - 2 * t**2 + t, 3 * t**2 - 2 * t**3, t**3 - t**2
            out.append(tuple(h00 * a + h10 * b + h01 * c + h11 * d for a, b, c, d in zip(p1, m1, p2, m2)))
            src.append(i)
    return (out, src) if closed else (out + [tuple(pts[-1])], src)


def smooth(pts, closed, n=8, curved=None):
    """A centripetal Catmull-Rom curve through pts, n points per curved edge; `curved` (per edge, None = all) leaves
    the other edges straight (one segment each). Interpolates every coordinate of each point tuple. Open ends
    repeat their end point."""
    return _smooth(pts, closed, n, curved)[0]


def shape(el, n=8):
    """The points a room, area or line is drawn along: its vertices, with the curve through them on curved edges."""
    c = curved(el)
    return smooth(el.points, not isinstance(el, Line), n, c) if any(c) else el.points


def edge_of(el, n=8) -> list[int]:
    """For every edge of shape(el), the element's edge (point i -> i+1) it belongs to."""
    c = curved(el)
    if any(c):
        return _smooth(el.points, not isinstance(el, Line), n, c)[1]
    return list(range(len(el.points) - isinstance(el, Line)))


def floor_d(r) -> str:
    """Path data of a room's floor: its outline, then its holes (draw with the evenodd rule)."""
    return " ".join(f"M{_pts(shape(x))}Z" for x in [r, *(ho for ho in r.holes if len(ho.points) >= 3)])


def _cut(p, q, doors):
    """Split edge p->q by the door intervals lying on it. Returns [(t0, t1)] parts and edge length."""
    dx, dy = q[0] - p[0], q[1] - p[1]
    length = math.hypot(dx, dy)
    if length < EPS:
        return [], 0.0
    ux, uy = dx / length, dy / length
    cuts = []
    for d in doors:
        ta = (d.a[0] - p[0]) * ux + (d.a[1] - p[1]) * uy
        tb = (d.b[0] - p[0]) * ux + (d.b[1] - p[1]) * uy
        da = abs((d.a[0] - p[0]) * uy - (d.a[1] - p[1]) * ux)
        db = abs((d.b[0] - p[0]) * uy - (d.b[1] - p[1]) * ux)
        lo, hi = sorted((ta, tb))
        if da < 1e-3 and db < 1e-3 and hi > EPS and lo < length - EPS:
            cuts.append((max(lo, 0.0), min(hi, length)))
    parts, t = [], 0.0
    for lo, hi in sorted(cuts):
        if lo > t + EPS:
            parts.append((t, lo))
        t = max(t, hi)
    if t < length - EPS:
        parts.append((t, length))
    return parts, length


def mitres(pts, closed):
    """Per vertex (k_in, k_out): in an edge's local frame (x along it, y to the right of travel), the mitred end of
    a band at offset y lies at x = k*y from the vertex. k_in is for the edge ending there, k_out for the one starting
    there. Open ends get 0 (a square end)."""
    n = len(pts)
    us = []
    for p, q in zip(pts, pts[1:] + pts[:1] if closed else pts[1:]):
        length = math.hypot(q[0] - p[0], q[1] - p[1])
        us.append(((q[0] - p[0]) / length, (q[1] - p[1]) / length) if length > EPS else (1.0, 0.0))
    clamp = lambda k: max(-MITRE_LIMIT, min(MITRE_LIMIT, k))
    out = []
    for i in range(n):
        if not closed and i in (0, n - 1):
            out.append((0.0, 0.0))
            continue
        u0, u1 = us[i - 1], us[i % len(us)]
        n0, n1 = (-u0[1], u0[0]), (-u1[1], u1[0])
        den = max(1 + n0[0] * n1[0] + n0[1] * n1[1], 1e-9)
        mx, my = (n0[0] + n1[0]) / den, (n0[1] + n1[1]) / den
        out.append((clamp(mx * u0[0] + my * u0[1]), clamp(mx * u1[0] + my * u1[1])))
    return out


def walled(m: Map):
    """Rooms, then the holes that have a wall (pillars): everything that gets walls."""
    return m.rooms + [h for r in m.rooms for h in r.holes if any(edge_wall(h, i) != "" for i in range(len(h.points)))]


def merge_groups(m: Map) -> dict[str, list]:
    """merge name -> its drawable rooms, in map order."""
    groups = {}
    for r in m.rooms:
        if r.merge and len(r.points) >= 3:
            groups.setdefault(r.merge, []).append(r)
    return groups


def floor_order(m: Map) -> list:
    """The rooms in the order their floors are painted: document order, but a room lying inside another room (not of
    its merge group) comes after it, so a dais drawn inside a hall keeps its floor whatever the order in the file."""
    rooms = [r for r in m.rooms if len(r.points) >= 3]
    polys = [geometry.polygon(shape(r)) for r in rooms]
    tree = shapely.STRtree(polys)
    depth = {
        id(r): sum(
            1 for j in tree.query(p, "covered_by") if not (rooms[j] is r or (r.merge and rooms[j].merge == r.merge))
        )
        for r, p in zip(rooms, polys)
    }
    return sorted(rooms, key=lambda r: depth[id(r)])  # stable: equal depth keeps document order


@lru_cache(maxsize=64)
def _union_rings(floors):
    """floors: ((outline, (hole, ...)), ...) as point tuples. The union's rings, each edge tagged (floor index,
    ring index (0 = outline, k = hole k-1), edge index)."""
    union = shapely.union_all([geometry.polygon(o, hs) for o, hs in floors], grid_size=geometry.GRID)
    sources = [
        s
        for f, (o, hs) in enumerate(floors)
        for k, ring in enumerate((o, *hs))
        for s in geometry.edges(lambda i, f=f, k=k: (f, k, i), list(ring))
    ]
    return [(ring, geometry.tag_edges(ring, sources)) for ring in geometry.rings(union)]


def wall_rings(m: Map):
    """(pts, srcs, flips) per closed wall ring: srcs[j] = (element, its edge i: point i -> i+1) that ring edge j
    belongs to, or None where there is no wall (an abyss, an edge with wall=""); flips[j] as in wall_segments.
    A merge group is one set of rings: the outline of the union of its floors."""
    for members in merge_groups(m).values():
        holes = [[h for h in rm.holes if len(h.points) >= 3] for rm in members]
        floors = tuple(
            (tuple(map(tuple, shape(rm))), tuple(tuple(map(tuple, shape(h))) for h in hs))
            for rm, hs in zip(members, holes)
        )
        for pts, tags in _union_rings(floors):
            # every ring has the floor on the same side (see geometry.rings): walls face it unless flipped
            els = [members[f] if k == 0 else holes[f][k - 1] for f, k, _ in tags]
            maps = {id(el): edge_of(el) for el in els}
            srcs = [(el, maps[id(el)][i]) for el, (_, _, i) in zip(els, tags)]
            srcs = [None if edge_wall(*src) == "" else src for src in srcs]
            yield pts, srcs, [el.flip == isinstance(el, Hole) for el in els]
    merged = {id(x) for r in m.rooms if r.merge for x in (r, *r.holes)}
    for el in walled(m):
        if id(el) in merged:
            continue
        pts = shape(el)
        if len(pts) >= 3:
            flipped = (signed_area(pts) > 0) != el.flip
            yield pts, [None if edge_wall(el, e) == "" else (el, e) for e in edge_of(el)], [flipped] * len(pts)


def ring_segments(m: Map, pts, srcs, flips):
    """wall_segments for one ring from wall_rings."""
    mit, n = mitres(pts, True), len(pts)
    for i, (p, q) in enumerate(zip(pts, pts[1:] + pts[:1])):
        if srcs[i] is None:
            continue
        parts, length = _cut(p, q, m.doors)
        # next to an edge without a wall the end is square, like at a door
        va, vb = srcs[i - 1] is not None, srcs[(i + 1) % n] is not None
        for t0, t1 in parts:
            a = (p[0] + (q[0] - p[0]) * t0 / length, p[1] + (q[1] - p[1]) * t0 / length)
            b = (p[0] + (q[0] - p[0]) * t1 / length, p[1] + (q[1] - p[1]) * t1 / length)
            yield (
                srcs[i][0],
                a,
                b,
                va and t0 < EPS,
                vb and t1 > length - EPS,
                flips[i],
                i,
                mit[i][1],
                mit[(i + 1) % n][0],
                srcs[i][1],
            )


def wall_segments(m: Map):
    """Yield (room, start, end, at_start_vertex, at_end_vertex, flipped, edge, k_start, k_end, room_edge) for every
    wall piece after door cuts. Edge i of its ring (see wall_rings) runs from point i to point i+1; k_start/k_end are
    the mitre factors (see `mitres`), only meaningful at a real vertex (door cuts get square ends); room_edge is the
    room's own edge (point i -> i+1 of room.points) the piece lies on.

    flipped=False means the image's top edge (its front) faces left of travel; walls are oriented so the
    front faces into the room (or out of it with room flip=true). `room` may be a Hole (a pillar), whose walls face
    out of the hole.
    """
    for ring in wall_rings(m):
        yield from ring_segments(m, *ring)


def _f(v: float) -> str:
    return f"{v:.4f}".rstrip("0").rstrip(".") or "0"


def _pts(pts) -> str:
    return " ".join(f"{_f(x)},{_f(y)}" for x, y in pts)


def _region(pts, pad) -> str:
    """x/y/width/height attributes of the bounding box of pts, grown by pad."""
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    return (
        f'x="{_f(min(xs) - pad)}" y="{_f(min(ys) - pad)}" '
        f'width="{_f(max(xs) - min(xs) + 2 * pad)}" height="{_f(max(ys) - min(ys) + 2 * pad)}"'
    )


def _blur_mask(mid, reg, blend, body) -> str:
    """<defs> with mask `mid` over region `reg` (see _region): the SVG `body`, blurred so edges fade over ~blend."""
    return (
        f'<defs><filter id="{mid}-f" filterUnits="userSpaceOnUse" {reg}>'
        f'<feGaussianBlur stdDeviation="{_f(blend / 2)}"/></filter>'
        f'<mask id="{mid}" maskUnits="userSpaceOnUse" {reg}><g filter="url(#{mid}-f)">{body}</g></mask></defs>'
    )


def _band(a, b, y0, y1, start, end, fill, idx_attr="", offset=0.0, th=None, yb=None):
    """A 1D-tiled quad along a->b covering local y in [y0, y1] (y = right of travel), pattern starting at a.

    start/end are (x at y0, x at y1), relative to a and to b: (0, 0) is a square end, (k*y0, k*y1) a mitre.
    The quad is drawn centred on its own y range, so a material's pattern (centred, height = thickness) fits it.
    `offset` shifts the pattern back along the edge (to continue it from earlier segments); `th` is the pattern's
    height when it differs from y1 - y0, and the image is then stretched across the band.
    `yb` is the (y0, y1) range at b when it differs (a trapezoid): the pattern is skewed to follow the centre line
    and stretched by the wider end.
    """
    yb = yb or (y0, y1)
    length = math.hypot(b[0] - a[0], b[1] - a[1])
    ang = math.degrees(math.atan2(b[1] - a[1], b[0] - a[0]))
    c, cb = (y0 + y1) / 2, (yb[0] + yb[1]) / 2
    slope = (cb - c) / length if length > EPS else 0.0
    sy = max(y1 - y0, yb[1] - yb[0]) / th if th else 1.0
    sy = sy or 1.0  # a zero-width band: nothing to stretch
    pts = [
        (offset + x, (y - c - x * slope) / sy)
        for x, y in ((start[0], y0), (length + end[0], yb[0]), (length + end[1], yb[1]), (start[1], y1))
    ]
    skew = f" skewY({_f(math.degrees(math.atan(slope)))})" if abs(slope) > EPS else ""
    stretch = f" scale(1,{_f(sy)})" if abs(sy - 1) > EPS else ""
    shift = f" translate({_f(-offset)},0)" if offset else ""
    return (
        f'<polygon{idx_attr} points="{_pts(pts)}" fill="{fill}" transform="translate({_f(a[0])},{_f(a[1])}) '
        f'rotate({_f(ang)}) translate(0,{_f(c)}){skew}{stretch}{shift}"/>'
    )


def _edge_surfaces(pts, edges, y0, y1, yref, fill, idx_attr, pieces=None):
    """Surface strips along a closed polygon's edges (only those in `edges`, None = all), between local y0 and y1.

    Where both neighbouring edges have the surface, the strips are mitred; next to an edge without it the strip ends
    square, through the point where the line at y=yref meets that neighbour. `pieces` optionally maps each edge to
    its (a, b, at_start_vertex, at_end_vertex) parts, e.g. after door cuts.
    """
    n = len(pts)
    mit = mitres(pts, True)
    has = lambda i: edges is None or i % n in edges
    out = []
    for i in range(n):
        if not has(i):
            continue
        ka, kb = mit[i][1], mit[(i + 1) % n][0]
        sa = (ka * y0, ka * y1) if has(i - 1) else (ka * yref, ka * yref)
        sb = (kb * y0, kb * y1) if has(i + 1) else (kb * yref, kb * yref)
        parts = pieces.get(i, []) if pieces is not None else [(pts[i], pts[(i + 1) % n], True, True)]
        for a, b, va, vb in parts:
            out.append(_band(a, b, y0, y1, sa if va else (0, 0), sb if vb else (0, 0), fill, idx_attr))
    return out


def _rims(m: Map, el, pts, fill, idx_attr, where=lambda e: True):
    """Surface strips just outside a closed shape (an area's fringe, an abyss rim), on the edges where(edge) holds,
    each edge with its own surface material; the image's top edge faces into the shape."""
    groups = {}  # surface -> shape edges
    for j, e in enumerate(edge_of(el)):
        if where(e) and (sid := edge_surface(m, el, e)):
            groups.setdefault(sid, set()).add(j)
    inward, out = (1 if signed_area(pts) > 0 else -1), []
    for sid, edges in groups.items():
        smat = m.materials.get(sid)
        if smat and smat.src:
            out += _edge_surfaces(pts, edges, -inward * smat.thickness, 0, 0, fill(sid, inward > 0), idx_attr)
    return out


def line_widths(m: Map, ln: Line):
    """The line's drawn points (smoothed if it is) and the band's width at each."""
    w = ln.width or m.materials[ln.material].thickness
    if any(len(p) > 2 for p in ln.points):  # fill in the missing widths before smoothing, so they interpolate
        full = [(p[0], p[1], p[2] if len(p) > 2 else w) for p in ln.points]
        c = curved(ln)
        pts = smooth(full, False, curved=c) if any(c) else full
        return pts, [max(0.0, p[2]) for p in pts]  # the curve can overshoot below 0 between thin points
    pts = shape(ln)
    return pts, [w] * len(pts)


def _line_bands(m: Map, ln: Line, fill, idx_attr):
    """A line's band (mitred joints, square ends, the pattern running on through the joints), then its side
    surfaces: inside the band along its left (edge 0) and right (edge 1) side, the image's top edge facing in.
    A point's third value is the band's width there (a taper); the joints offset each side by half the joint's width
    along the mitre, so both outlines stay continuous."""
    mat = m.materials[ln.material]
    sides = [s for s in (0, 1) if ln.edges is None or s in ln.edges]
    # (y0, y1) of side s of a band of width w, for a strip st thick
    strip = lambda s, w, st: (-w / 2, -w / 2 + st) if s == 0 else (w / 2 - st, w / 2)
    pts, ws = line_widths(m, ln)
    src = edge_of(ln)
    mit = mitres(pts, False)
    out, sfx, run = [], [], 0.0
    # shortcut: each segment stretches the image by its wider end, so a taper shows a small seam at every joint;
    # upgrade to a mesh/per-slice stretch if seams show on strong tapers
    for i, (a, b) in enumerate(itertools.pairwise(pts)):
        ka, kb, wa, wb = mit[i][1], mit[i + 1][0], ws[i], ws[i + 1]
        emat = m.materials.get(edge_material(ln, src[i])) or mat
        sid = edge_line_surface(ln, src[i])  # this segment's side strips
        smat = m.materials.get(sid) if sid else None
        st = smat.thickness if smat and smat.src else None
        out.append(
            _band(
                a,
                b,
                -wa / 2,
                wa / 2,
                (-ka * wa / 2, ka * wa / 2),
                (-kb * wb / 2, kb * wb / 2),
                fill(emat.id, ln.flip),
                idx_attr,
                run,
                emat.thickness,
                (-wb / 2, wb / 2),
            )
        )
        for s in sides if st is not None else ():
            (y0, y1), yb = strip(s, wa, st), strip(s, wb, st)
            sfx.append(
                _band(
                    a,
                    b,
                    y0,
                    y1,
                    (ka * y0, ka * y1),
                    (kb * yb[0], kb * yb[1]),
                    fill(sid, s == 0),
                    idx_attr,
                    run,
                    yb=yb,
                )
            )
        run += math.hypot(b[0] - a[0], b[1] - a[1])
    out += sfx
    if ln.fade and len(pts) >= 2:  # mask: the centre line, shortened at both ends and blurred, so the caps fade out
        wm = max(max(ws), 0.1)
        trim = lambda p, q: (
            (p[0] + (q[0] - p[0]) * t, p[1] + (q[1] - p[1]) * t)
            if (t := min(wm, 0.45 * math.dist(p, q)) / max(math.dist(p, q), EPS))
            else p
        )
        core = [trim(pts[0], pts[1]), *[p[:2] for p in pts[1:-1]], trim(pts[-1], pts[-2])]
        mid, reg = f"fade-{ln.idx}", _region(pts, 2 * wm)
        body = f'<polyline points="{_pts(core)}" fill="none" stroke="#fff" stroke-width="{_f(3 * wm)}" stroke-linejoin="round"/>'
        out = [_blur_mask(mid, reg, wm * 2 / 3, body), f'<g mask="url(#{mid})">', *out, "</g>"]
    return out


def variant_for(o: Obj, n: int) -> int:
    if o.variant is not None:
        return o.variant
    return zlib.crc32(f"{o.cls}:{_f(o.x)}:{_f(o.y)}".encode()) % n if n else 0


def _pattern(pid, mat, kind, href) -> str:
    """A material's <pattern>: kind "plane" = 2D tiles of `size` cells (aspect kept), aligned to the map origin;
    "strip"/"flip" = one row of tiles along x, centred on y=0 and `thickness` high, the image's top edge up/down."""
    url, (iw, ih) = escape(href(mat.src)), _size(mat.src)
    if kind == "plane":
        s = mat.size or (tile_length(mat) if mat.tile == "1d" else 1.0)
        return (
            f'<pattern id="{escape(pid)}" patternUnits="userSpaceOnUse" width="{_f(s)}" height="{_f(s * ih / iw)}">'
            f'<image href="{url}" width="{_f(s)}" height="{_f(s * ih / iw)}" preserveAspectRatio="none"/></pattern>'
        )
    tl, t = tile_length(mat), mat.thickness
    flip = f' transform="translate(0,{_f(t)}) scale(1,-1)"' if kind == "flip" else ""
    return (
        f'<pattern id="{escape(pid)}" patternUnits="userSpaceOnUse" y="{_f(-t / 2)}" width="{_f(tl)}" '
        f'height="{_f(t)}"><image href="{url}" width="{_f(tl)}" height="{_f(t)}" preserveAspectRatio="none"{flip}/>'
        f"</pattern>"
    )


def render_svg(
    m: Map,
    href,
    editor: bool = False,
    grid: bool = False,
    lighting: bool = True,
    shadows: bool = True,
    debug: frozenset[str] = frozenset(),
    export: bool = False,
) -> str:
    """href(path) -> URL used in <image>. editor=True adds data-idx hooks and shows invisible things.
    lighting=False skips the darkness/light pass (it only runs when some ambient < 1); shadows=False the drop shadows.
    debug: GUI debug overlays to draw ("rays": light radii, primary and bounce rays).
    export=True lights with the export_* quality knobs instead of the preview's.
    """
    out = []
    w, h = m.width, m.height
    out.append(
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {_f(w)} {_f(h)}" '
        f'width="{int(w * m.ppc)}" height="{int(h * m.ppc)}">'
    )
    drops = {} if shadows else None  # filter id -> <filter>: one per distinct drop shadow look
    used = {}  # pattern id -> (material, kind): only patterns the map uses go into <defs>
    defs_at = len(out)

    def fill(mid, flipped=False, plane=False):
        """Paint for a material: plane=True tiles it in 2D (floors, areas, background), else as a 1D strip along a
        band (walls, lines, surfaces), its top edge flipped to the other side if `flipped`. Any material works
        either way: its `tile` only says how its image was made."""
        mat = m.materials.get(mid) if mid else None
        if not mat or not mat.src:
            return None
        pid = f"p-{mid}" if plane else f"m-{mid}{'-f' if flipped else ''}"
        used[pid] = (mat, "plane" if plane else "flip" if flipped else "strip")
        return escape(f"url(#{pid})")

    di = (lambda i: f' data-idx="{i}"') if editor else (lambda i: "")

    # background
    out.append(f'<rect width="{_f(w)}" height="{_f(h)}" fill="{escape(m.background_color)}"/>')
    if fill(m.background_material, plane=True):
        out.append(f'<rect width="{_f(w)}" height="{_f(h)}" fill="{fill(m.background_material, plane=True)}"/>')

    # floors, then walls on top, then doors
    groups = merge_groups(m)
    floor_paths = lambda rooms, paint: "".join(f'<path d="{floor_d(x)}" {paint}/>' for x in rooms)
    for r in floor_order(m):
        holes = [ho for ho in r.holes if len(ho.points) >= 3]
        f = fill(r.floor, plane=True) or "#c8c2b4"
        group = groups.get(r.merge, [r]) if r.merge else [r]
        k = group.index(r)
        under = max((x.blend for x in group[k + 1 :]), default=0)
        if under:  # reach a little under later rooms that blend, so their fade never shows the background
            cid = f"under-{r.idx}"
            out.append(
                f'<defs><clipPath id="{cid}">{floor_paths(group[k + 1:], EVENODD_CLIP)}'
                f'</clipPath></defs><path d="{floor_d(r)}" fill="none" stroke="{f}" '
                f'stroke-width="{_f(2 * under)}" stroke-linejoin="round" pointer-events="none" '
                f'clip-path="url(#{cid})"/>'
            )
        if r.blend:  # fade into the earlier rooms of the group only: its outer walls stay hard
            mid, reg = f"rblend-{r.idx}", _region(shape(r), 2 * r.blend)
            body = (
                f'<rect {reg} fill="#fff"/>{floor_paths(group[:k], BLACK_EVENODD)}'
                f'<path d="{floor_d(r)}" fill="#fff" fill-rule="evenodd"/>'
            )
            out.append(
                f'{_blur_mask(mid, reg, r.blend, body)}<defs><clipPath id="{mid}-c">'
                f"{floor_paths(group, EVENODD_CLIP)}</clipPath></defs>"
                f'<path{di(r.idx)} d="{floor_d(r)}" fill-rule="evenodd" fill="{f}" stroke="{f}" '
                f'stroke-width="{_f(2 * r.blend)}" stroke-linejoin="round" pointer-events="visibleFill" '
                f'mask="url(#{mid})" clip-path="url(#{mid}-c)"/>'
            )
        else:
            out.append(f'<path{di(r.idx)} d="{floor_d(r)}" fill-rule="evenodd" fill="{f}"/>')
        for ho in holes:
            pts = shape(ho)
            if editor:  # clickable even without a wall; objects drawn above still get their clicks first
                out.append(f'<polygon{di(ho.idx)} points="{_pts(pts)}" fill="#000" fill-opacity="0"/>')
            # an abyss rim (edges without a wall): on the floor around the hole, the image's top edge facing in
            out += _rims(m, ho, pts, fill, di(ho.idx), lambda e, ho=ho: edge_wall(ho, e) == "")
    ao_out = []
    if m.ao:
        from .lighting import ao_shape, ao_svg, ao_use, obj_shape  # late import: lighting imports render

        out += (ao_out := ao_svg(m))
    # all wall cores first, then all surfaces: a surface is never covered by another wall's core
    rings = list(wall_rings(m))
    ring_segs = [list(ring_segments(m, *ring)) for ring in rings]
    for r, a, b, va, vb, flipped, _, ka, kb, e in (seg for segs in ring_segs for seg in segs):
        wall = edge_wall(r, e)
        mat = m.materials.get(wall) if wall else None
        if mat and mat.src:
            y0, y1 = -mat.thickness / 2, mat.thickness / 2
            out.append(
                _band(
                    a,
                    b,
                    y0,
                    y1,
                    (ka * y0, ka * y1) if va else (0, 0),
                    (kb * y0, kb * y1) if vb else (0, 0),
                    fill(wall, flipped),
                    di(r.idx),
                )
            )
        elif wall is None:
            out.append(
                f'<line{di(r.idx)} x1="{_f(a[0])}" y1="{_f(a[1])}" x2="{_f(b[0])}" y2="{_f(b[1])}" '
                f'stroke="#222" stroke-width="0.15" stroke-linecap="square"/>'
            )
    for (pts, srcs, flips), segs in zip(rings, ring_segs):
        for r in {id(src[0]): src[0] for src in srcs if src}.values():  # each element with edges on this ring
            pieces = {}
            for sr, a, b, va, vb, _, i, *_ in segs:
                if sr is r:
                    pieces.setdefault(i, []).append((a, b, va, vb))
            flipped = flips[next(j for j, src in enumerate(srcs) if src and src[0] is r)]
            groups = {}  # (wall, surface) -> the ring edges of r that have them
            for j, src in enumerate(srcs):
                if src and src[0] is r:
                    groups.setdefault((edge_wall(r, src[1]), edge_surface(m, r, src[1])), set()).add(j)
            for (wid, sid), edges in groups.items():
                wall, smat = m.materials.get(wid) if wid else None, m.materials.get(sid) if sid else None
                if not (wall and wall.src and smat and smat.src):
                    continue
                face = (1 if flipped else -1) * wall.thickness / 2  # the side the wall's front faces (local y)
                back = (
                    face - (1 if flipped else -1) * smat.thickness
                )  # the surface lies over the inner part of the core
                out += _edge_surfaces(pts, edges, back, face, face, fill(sid, flipped), di(r.idx), pieces)
    for d in m.doors:
        if d.kind == "door":
            t = DOOR_THICKNESS
            out.append(
                _band(d.a, d.b, -t / 2, t / 2, (0, 0), (0, 0), "#8b5a2b", di(d.idx)).replace(
                    "/>", ' stroke="#3b2410" stroke-width="0.03"/>'
                )
            )
        elif editor:
            out.append(
                f'<line{di(d.idx)} x1="{_f(d.a[0])}" y1="{_f(d.a[1])}" x2="{_f(d.b[0])}" y2="{_f(d.b[1])}" '
                f'stroke="#4af" stroke-width="0.12" stroke-dasharray="0.15 0.1" opacity="0.8"/>'
            )

    # object layers in document order; labels go on top of everything, lighting included, so they stay readable
    labels, aos = [], 0
    # the drawn lines and areas not yet given their AO: it goes on top of them in one <use>, flushed only when an
    # object lands on them (objects stay unshaded) and before the lighting
    run = []

    def flush():
        nonlocal aos
        if run and ao_out:
            out.append(ao_use(aos, shapely.union_all(run, grid_size=geometry.GRID)))
            aos += 1
        run.clear()

    for lay in m.layers:
        if not lay.visible:
            continue
        out.append(f'<g data-layer="{escape(lay.id)}">' if editor else "<g>")
        for it in lay.items:
            if isinstance(it, Obj) and run:
                run[:] = [shapely.union_all(run)]  # collapsed, so many objects do not re-union every outline
                if run[0].intersects(obj_shape(m, it)):
                    flush()
            if isinstance(it, Area):
                f, pts = fill(it.material, plane=True), shape(it)
                if f and len(pts) >= 3:
                    if it.blend > 0:  # grow the polygon by blend, then fade it out across the edge with a blurred mask
                        mid, reg = f"blend-{it.idx}", _region(pts, 2 * it.blend)
                        out.append(_blur_mask(mid, reg, it.blend, f'<polygon points="{_pts(pts)}" fill="#fff"/>'))
                        out.append(
                            f'<polygon{di(it.idx)} points="{_pts(pts)}" fill="{f}" stroke="{f}" '
                            f'stroke-width="{_f(2 * it.blend)}" stroke-linejoin="round" pointer-events="visibleFill" mask="url(#{mid})"/>'
                        )
                    else:
                        out.append(f'<polygon{di(it.idx)} points="{_pts(pts)}" fill="{f}"/>')
                    out += _rims(m, it, pts, fill, di(it.idx))  # just outside the polygon
                    if ao_out:
                        run.append(ao_shape(m, it))
            elif isinstance(it, Line):
                mat = m.materials.get(it.material)
                if mat and mat.src:
                    out += _line_bands(m, it, fill, di(it.idx))
                    if ao_out:
                        run.append(ao_shape(m, it))
            elif isinstance(it, Obj):
                out.append(_obj(m, it, href, di, drops))
            elif isinstance(it, Label):
                labels.append(
                    f'<text{di(it.idx)} x="{_f(it.x)}" y="{_f(it.y)}" font-size="{_f(it.size)}" '
                    f'text-anchor="middle" dominant-baseline="middle" font-family="sans-serif" '
                    f'fill="#fff" stroke="#000" stroke-width="{_f(it.size / 12)}" paint-order="stroke">'
                    f"{escape(it.text)}</text>"
                )
        out.append("</g>")
    flush()

    drop = "".join(drops.values()) if drops else ""
    out.insert(
        defs_at,
        "<defs>" + "".join(_pattern(pid, mat, kind, href) for pid, (mat, kind) in used.items()) + drop + "</defs>",
    )
    if lighting and m.dark:
        from .lighting import lighting_svg  # late import: lighting imports render

        out += lighting_svg(m, export)
    if "rays" in debug:
        from .lighting import debug_rays_svg

        out += debug_rays_svg(m)
    out += labels
    if grid:
        out.append(grid_svg(w, h))
    out.append("</svg>")
    return "\n".join(out)


DROP_DEFAULT = [0.5, 0.06, 0.06, 0.06]  # opacity, blur, dx, dy: the original fixed look


def _drop_filter(op, blur, dx, dy) -> tuple[str, str]:
    """(id, <filter>) for one shadow look; the id is made of the values so equal looks share one filter. The
    default look keeps the id "drop"."""
    vals = [round(v, 3) for v in (op, blur, dx, dy)]  # 3 places: the GUI's 0.085 distance shares the default filter
    name = "_".join(f"{v:g}".replace("-", "m").replace(".", "p") for v in vals)
    fid = "drop" if vals == DROP_DEFAULT else f"drop_{name}"
    # a long shadow needs room beyond the object's box; a short one doesn't (a bigger region costs resvg per object)
    lo, size = (-100, 300) if math.hypot(dx, dy) + 3 * blur > 0.3 else (-50, 200)
    return fid, (
        f'<filter id="{fid}" x="{lo}%" y="{lo}%" width="{size}%" height="{size}%">'
        f'<feDropShadow dx="{vals[2]:g}" dy="{vals[3]:g}" stdDeviation="{vals[1]:g}" flood-color="#000" '
        f'flood-opacity="{vals[0]:g}"/></filter>'
    )


def _shadow_look(k, o: Obj):
    """(opacity, blur, dx, dy) of an object's drop shadow in map space, or None. The instance overrides the class."""
    if not (k and o.shadow.get("shadow", k.shadow)):
        return None
    st = k.shadow_style | {a: v for a, v in o.shadow.items() if a != "shadow"}
    ang = math.radians(st["shadow_angle"])
    d = st["shadow_distance"]
    return st["shadow_opacity"], st["shadow_blur"], d * math.cos(ang), d * math.sin(ang)


def _obj(m: Map, o: Obj, href, di, drops: dict | None) -> str:
    k = m.classes.get(o.cls)
    tf = (
        f"translate({_f(o.x)},{_f(o.y)}) rotate({_f(o.rot)}) "
        f"scale({_f(-o.scale if o.flip else o.scale)},{_f(o.scale)})"
    )
    body = []
    if k:
        for s in k.sprites:
            if s.variants:
                src = s.variants[variant_for(o, len(s.variants)) % len(s.variants)]
                body.append(
                    f'<image href="{escape(href(src))}" x="{_f(s.x)}" y="{_f(s.y)}" width="{_f(s.w)}" '
                    f'height="{_f(s.h)}" preserveAspectRatio="none"/>'
                )
    if not body:  # unknown class or no sprite: a visible placeholder
        body.append(
            '<rect x="-0.5" y="-0.5" width="1" height="1" fill="#f0f" fill-opacity="0.4" '
            'stroke="#f0f" stroke-width="0.05"/>'
        )
    lt = effective_light(m, o)
    sid = f' id="lspr{o.idx}"' if lt and not lt.over else ""  # the lighting keeps its own light off this silhouette
    g = f'<g{di(o.idx)}{sid} transform="{tf}">{"".join(body)}</g>'
    # the filter wraps the transform group so the offset stays in map space
    look = _shadow_look(k, o) if drops is not None else None
    if not look:
        return g
    fid, filt = _drop_filter(*look)
    if drops is not None:
        drops[fid] = filt
    return f'<g filter="url(#{fid})">{g}</g>'


def grid_svg(w, h) -> str:
    lines = [f'<line x1="{x}" y1="0" x2="{x}" y2="{_f(h)}"/>' for x in range(int(w) + 1)]
    lines += [f'<line x1="0" y1="{y}" x2="{_f(w)}" y2="{y}"/>' for y in range(int(h) + 1)]
    return f'<g stroke="#000" stroke-opacity="0.35" stroke-width="0.02">{"".join(lines)}</g>'


MIME = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".svg": "image/svg+xml",
}


def data_uri(path: Path) -> str:
    return f"data:{MIME.get(path.suffix.lower(), 'image/png')};base64,{base64.b64encode(path.read_bytes()).decode()}"


def render_png(m: Map, grid: bool = False, lighting: bool = True, shadows: bool = True) -> bytes:
    import resvg_py

    cache = {}
    href = lambda p: cache.setdefault(p, data_uri(p))
    return bytes(
        resvg_py.svg_to_bytes(
            svg_string=render_svg(m, href, grid=grid, lighting=lighting, shadows=shadows, export=True)
        )
    )


# A style's thumbnail: one shape on a 2.5-cell map. A room shows a corner, large enough for its wall and surface.
PREVIEW = {
    "room": [("room", {"points": "0.7,0.7 4,0.7 4,4 0.7,4"})],
    "hole": [("room", {"points": "-1,-1 4,-1 4,4 -1,4"}), ("hole", {"points": "0.7,0.7 1.8,0.7 1.8,1.8 0.7,1.8"})],
    "area": [("area", {"points": "0.5,0.5 2,0.5 2,2 0.5,2"})],
    "line": [("line", {"points": "0,1.25 2.5,1.25"})],
}


def style_preview(map_path: Path, kind: str, attrs: dict[str, str]) -> bytes:
    """PNG thumbnail of a style (STYLE_ATTRS), with the materials the map at `map_path` sees."""
    import xml.etree.ElementTree as ET

    from .model import VERSION, load

    src = ET.fromstring(map_path.read_bytes())
    root = ET.Element("map", version=VERSION, width="2.5", height="2.5", ppc="40")
    root.extend(c for c in src if c.tag in ("include", "materials"))
    parent = base = ET.SubElement(root, "base")
    ET.SubElement(base, "background", color="#3a3a3e")
    if kind in ("area", "line"):
        parent = ET.SubElement(root, "layer", id="preview")
    for tag, geo in PREVIEW[kind]:
        parent = ET.SubElement(parent, tag, geo | (attrs if tag == kind else {}))
    m, _ = load(map_path, ET.tostring(root, encoding="unicode"))
    return render_png(m)
