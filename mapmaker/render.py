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
from .model import Area, Hole, Label, Line, Map, Obj, room_surface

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


def smooth(pts, closed, n=8):
    """A uniform Catmull-Rom curve through pts, n points per edge; vertex i lands at index i*n. Interpolates every
    coordinate of each point tuple. Open ends repeat their end point."""
    # shortcut: uniform (not centripetal) parametrisation can overshoot on very uneven edges; upgrade if caves loop
    m = len(pts)
    if m < (3 if closed else 2):
        return list(pts)
    at = (lambda i: pts[i % m]) if closed else (lambda i: pts[max(0, min(m - 1, i))])
    out = []
    for i in range(m if closed else m - 1):
        p0, p1, p2, p3 = at(i - 1), at(i), at(i + 1), at(i + 2)
        for k in range(n):
            t = k / n
            out.append(
                tuple(
                    0.5 * (2 * b + (c - a) * t + (2 * a - 5 * b + 4 * c - d) * t * t + (3 * b - a - 3 * c + d) * t**3)
                    for a, b, c, d in zip(p0, p1, p2, p3)
                )
            )
    return out if closed else out + [tuple(pts[-1])]


def shape(el, n=8):
    """The points a room, area or line is drawn along: its vertices, or the curve through them when smooth."""
    return smooth(el.points, not isinstance(el, Line), n) if el.smooth else el.points


def floor_d(r) -> str:
    """Path data of a room's floor: its outline, then its holes (draw with the evenodd rule)."""
    return " ".join(f"M{_pts(shape(x))}Z" for x in [r, *(ho for ho in r.holes if len(ho.points) >= 3)])


def shape_edges(el, n=8):
    """`el.edges` re-indexed onto shape(el): a smooth edge i becomes curve edges i*n .. i*n+n-1."""
    if not el.smooth or el.edges is None:
        return el.edges
    return {i * n + k for i in el.edges for k in range(n)}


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
    return m.rooms + [h for r in m.rooms for h in r.holes if h.wall != ""]


def merge_groups(m: Map) -> dict[str, list]:
    """merge name -> its drawable rooms, in map order."""
    groups = {}
    for r in m.rooms:
        if r.merge and len(r.points) >= 3:
            groups.setdefault(r.merge, []).append(r)
    return groups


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
    """(pts, srcs, flips) per closed wall ring: srcs[j] = (element, edge index in shape(element)) that ring edge j
    belongs to, or None where there is no wall (an abyss in a merged room); flips[j] as in wall_segments.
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
            srcs = [None if el.wall == "" else (el, i) for el, (_, _, i) in zip(els, tags)]
            yield pts, srcs, [el.flip == isinstance(el, Hole) for el in els]
    merged = {id(x) for r in m.rooms if r.merge for x in (r, *r.holes)}
    for el in walled(m):
        if id(el) in merged:
            continue
        pts = shape(el)
        if len(pts) >= 3:
            flipped = (signed_area(pts) > 0) != el.flip
            yield pts, [(el, i) for i in range(len(pts))], [flipped] * len(pts)


def ring_segments(m: Map, pts, srcs, flips):
    """wall_segments for one ring from wall_rings."""
    mit = mitres(pts, True)
    for i, (p, q) in enumerate(zip(pts, pts[1:] + pts[:1])):
        if srcs[i] is None:
            continue
        parts, length = _cut(p, q, m.doors)
        for t0, t1 in parts:
            a = (p[0] + (q[0] - p[0]) * t0 / length, p[1] + (q[1] - p[1]) * t0 / length)
            b = (p[0] + (q[0] - p[0]) * t1 / length, p[1] + (q[1] - p[1]) * t1 / length)
            yield (srcs[i][0], a, b, t0 < EPS, t1 > length - EPS, flips[i], i, mit[i][1], mit[(i + 1) % len(pts)][0])


def wall_segments(m: Map):
    """Yield (room, start, end, at_start_vertex, at_end_vertex, flipped, edge, k_start, k_end) for every wall piece
    after door cuts. Edge i of its ring (see wall_rings) runs from point i to point i+1; k_start/k_end are the mitre
    factors (see `mitres`), only meaningful at a real vertex (door cuts get square ends).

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


def _line_bands(m: Map, ln: Line, fill, idx_attr):
    """A line's band (mitred joints, square ends, the pattern running on through the joints), then its side
    surfaces: inside the band along its left (edge 0) and right (edge 1) side, the image's top edge facing in.
    A point's third value is the band's width there (a taper); the joints offset each side by half the joint's width
    along the mitre, so both outlines stay continuous."""
    mat = m.materials[ln.material]
    w = ln.width or mat.thickness
    smat = m.materials.get(ln.surface) if ln.surface else None
    st = smat.thickness if smat and smat.src else None
    sides = [s for s in (0, 1) if st is not None and (ln.edges is None or s in ln.edges)]
    strip = lambda s, w: (-w / 2, -w / 2 + st) if s == 0 else (w / 2 - st, w / 2)  # (y0, y1) of a side at width w
    if any(len(p) > 2 for p in ln.points):  # fill in the missing widths before smoothing, so they interpolate
        full = [(p[0], p[1], p[2] if len(p) > 2 else w) for p in ln.points]
        pts = smooth(full, False) if ln.smooth else full
        ws = [max(0.0, p[2]) for p in pts]  # the curve can overshoot below 0 between thin points
    else:
        pts = shape(ln)
        ws = [w] * len(pts)
    mit = mitres(pts, False)
    out, sfx, run = [], [], 0.0
    # shortcut: each segment stretches the image by its wider end, so a taper shows a small seam at every joint;
    # upgrade to a mesh/per-slice stretch if seams show on strong tapers
    for i, (a, b) in enumerate(itertools.pairwise(pts)):
        ka, kb, wa, wb = mit[i][1], mit[i + 1][0], ws[i], ws[i + 1]
        out.append(
            _band(
                a,
                b,
                -wa / 2,
                wa / 2,
                (-ka * wa / 2, ka * wa / 2),
                (-kb * wb / 2, kb * wb / 2),
                fill(ln.material, ln.flip),
                idx_attr,
                run,
                mat.thickness,
                (-wb / 2, wb / 2),
            )
        )
        for s in sides:
            (y0, y1), yb = strip(s, wa), strip(s, wb)
            sfx.append(
                _band(
                    a,
                    b,
                    y0,
                    y1,
                    (ka * y0, ka * y1),
                    (kb * yb[0], kb * yb[1]),
                    fill(ln.surface, s == 0),
                    idx_attr,
                    run,
                    yb=yb,
                )
            )
        run += math.hypot(b[0] - a[0], b[1] - a[1])
    return out + sfx


def variant_for(o: Obj, n: int) -> int:
    if o.variant is not None:
        return o.variant
    return zlib.crc32(f"{o.cls}:{_f(o.x)}:{_f(o.y)}".encode()) % n if n else 0


def render_svg(m: Map, href, editor: bool = False, grid: bool = False, lighting: bool = True) -> str:
    """href(path) -> URL used in <image>. editor=True adds data-idx hooks and shows invisible things.
    lighting=False skips the darkness/light pass (it only runs when the map's ambient < 1)."""
    out = []
    w, h = m.width, m.height
    out.append(
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {_f(w)} {_f(h)}" '
        f'width="{int(w * m.ppc)}" height="{int(h * m.ppc)}">'
    )
    out.append("<defs>")
    for mat in m.materials.values():
        if not mat.src:
            continue
        url = escape(href(mat.src))
        pid = escape(f"m-{mat.id}")
        iw, ih = _size(mat.src)
        if mat.tile == "2d":
            s = mat.size or 1.0
            th = s * ih / iw
            out.append(
                f'<pattern id="{pid}" patternUnits="userSpaceOnUse" width="{_f(s)}" height="{_f(th)}">'
                f'<image href="{url}" width="{_f(s)}" height="{_f(th)}" preserveAspectRatio="none"/></pattern>'
            )
        else:
            tl, t = tile_length(mat), mat.thickness
            img = f'<image href="{url}" width="{_f(tl)}" height="{_f(t)}" preserveAspectRatio="none"'
            out.append(
                f'<pattern id="{pid}" patternUnits="userSpaceOnUse" y="{_f(-t / 2)}" '
                f'width="{_f(tl)}" height="{_f(t)}">{img}/></pattern>'
            )
            out.append(
                f'<pattern id="{pid}-f" patternUnits="userSpaceOnUse" y="{_f(-t / 2)}" '
                f'width="{_f(tl)}" height="{_f(t)}">{img} transform="translate(0,{_f(t)}) scale(1,-1)"/>'
                f"</pattern>"
            )
    out.append("</defs>")

    def fill(mid, flipped=False):
        mat = m.materials.get(mid) if mid else None
        if not mat or not mat.src:
            return None
        return escape(f"url(#m-{mid}{'-f' if flipped else ''})")

    di = (lambda i: f' data-idx="{i}"') if editor else (lambda i: "")

    # background
    out.append(f'<rect width="{_f(w)}" height="{_f(h)}" fill="{escape(m.background_color)}"/>')
    if fill(m.background_material):
        out.append(f'<rect width="{_f(w)}" height="{_f(h)}" fill="{fill(m.background_material)}"/>')

    # floors, then walls on top, then doors
    groups = merge_groups(m)
    floor_paths = lambda rooms, paint: "".join(f'<path d="{floor_d(x)}" {paint}/>' for x in rooms)
    for r in m.rooms:
        if len(r.points) >= 3:
            holes = [ho for ho in r.holes if len(ho.points) >= 3]
            f = fill(r.floor) or "#c8c2b4"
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
                smat = m.materials.get(ho.surface) if ho.wall == "" and ho.surface else None
                if smat and smat.src:  # an abyss rim: on the floor around the hole, the image's top edge facing in
                    inward = 1 if signed_area(pts) > 0 else -1
                    out += _edge_surfaces(
                        pts, shape_edges(ho), -inward * smat.thickness, 0, 0, fill(ho.surface, inward > 0), di(ho.idx)
                    )
    # all wall cores first, then all surfaces: a surface is never covered by another wall's core
    rings = list(wall_rings(m))
    ring_segs = [list(ring_segments(m, *ring)) for ring in rings]
    for r, a, b, va, vb, flipped, _, ka, kb in (seg for segs in ring_segs for seg in segs):
        mat = m.materials.get(r.wall) if r.wall else None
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
                    fill(r.wall, flipped),
                    di(r.idx),
                )
            )
        elif r.wall is None:
            out.append(
                f'<line{di(r.idx)} x1="{_f(a[0])}" y1="{_f(a[1])}" x2="{_f(b[0])}" y2="{_f(b[1])}" '
                f'stroke="#222" stroke-width="0.15" stroke-linecap="square"/>'
            )
    for (pts, srcs, flips), segs in zip(rings, ring_segs):
        for r in {id(src[0]): src[0] for src in srcs if src}.values():  # each element with edges on this ring
            wall, sid = m.materials.get(r.wall) if r.wall else None, room_surface(m, r)
            smat = m.materials.get(sid) if sid else None
            if not (wall and wall.src and smat and smat.src):
                continue
            pieces = {}
            for sr, a, b, va, vb, _, i, *_ in segs:
                if sr is r:
                    pieces.setdefault(i, []).append((a, b, va, vb))
            own = shape_edges(r)
            edges = {j for j, src in enumerate(srcs) if src and src[0] is r and (own is None or src[1] in own)}
            flipped = flips[next(j for j, src in enumerate(srcs) if src and src[0] is r)]
            face = (1 if flipped else -1) * wall.thickness / 2  # the side the wall's front faces (local y)
            back = face - (1 if flipped else -1) * smat.thickness  # the surface lies over the inner part of the core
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
    labels = []
    for lay in m.layers:
        if not lay.visible:
            continue
        out.append(f'<g data-layer="{escape(lay.id)}">' if editor else "<g>")
        for it in lay.items:
            if isinstance(it, Area):
                f, pts = fill(it.material), shape(it)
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
                    smat = m.materials.get(it.surface) if it.surface else None
                    if smat and smat.src:  # just outside the polygon, the image's top edge facing in
                        inward = 1 if signed_area(pts) > 0 else -1
                        out += _edge_surfaces(
                            pts,
                            shape_edges(it),
                            -inward * smat.thickness,
                            0,
                            0,
                            fill(it.surface, inward > 0),
                            di(it.idx),
                        )
            elif isinstance(it, Line):
                mat = m.materials.get(it.material)
                if mat and mat.src:
                    out += _line_bands(m, it, fill, di(it.idx))
            elif isinstance(it, Obj):
                out.append(_obj(m, it, href, di))
            elif isinstance(it, Label):
                labels.append(
                    f'<text{di(it.idx)} x="{_f(it.x)}" y="{_f(it.y)}" font-size="{_f(it.size)}" '
                    f'text-anchor="middle" dominant-baseline="middle" font-family="sans-serif" '
                    f'fill="#fff" stroke="#000" stroke-width="{_f(it.size / 12)}" paint-order="stroke">'
                    f"{escape(it.text)}</text>"
                )
        out.append("</g>")

    if lighting and m.ambient < 1:
        from .lighting import lighting_svg  # late import: lighting imports render

        out += lighting_svg(m)
    out += labels
    if grid:
        out.append(grid_svg(w, h))
    out.append("</svg>")
    return "\n".join(out)


def _obj(m: Map, o: Obj, href, di) -> str:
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
    return f'<g{di(o.idx)} transform="{tf}">{"".join(body)}</g>'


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


def render_png(m: Map, grid: bool = False, lighting: bool = True) -> bytes:
    import resvg_py

    cache = {}
    href = lambda p: cache.setdefault(p, data_uri(p))
    return bytes(resvg_py.svg_to_bytes(svg_string=render_svg(m, href, grid=grid, lighting=lighting)))
