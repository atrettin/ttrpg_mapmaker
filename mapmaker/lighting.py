"""Lights and shadows: visibility polygons per light, rendered as a masked darkness layer plus a coloured glow."""

from __future__ import annotations

import itertools
import math
from html import escape

import numpy as np
import shapely

from . import geometry
from .export import _obj_outline
from .model import Area, Light, Line, Map, Obj, edge_ao_side, effective_light
from .render import _f, _pts, _region, edge_of, floor_order, line_widths, merge_groups, shape, wall_segments

ARC_RAYS = 96  # rays around the full circle, so the polygon reaches the radius between wall endpoints
GLOW_OPACITY = 0.35
AO_WIDTH = 0.3  # stroke width (cells) of the dark source along every occluder
AO_SPREAD = 0.4  # blur sigma (cells): how far the darkening reaches into the floor
BOUNCE_PULL = 0.05  # how far each bounce point is pulled off its wall toward the light (cells)
# the other knobs (shadow_soft, bounce, bounce_points, bounce_reach) are <map> attributes


def light_origin(m: Map, p, segments):
    """A light standing on a wall would shine through it to both sides: step it 0.01 off, preferring a spot on a
    room's floor. shortcut: on a wall shared by two rooms the side is arbitrary; upgrade if sconces need a facing."""
    walls = shapely.MultiLineString(segments)
    clear = lambda c: not walls.dwithin(shapely.Point(c), 1e-3)
    if clear(p):
        return p
    cands = [
        c
        for k in range(8)
        if clear(c := (p[0] + 0.01 * math.cos(k * math.pi / 4), p[1] + 0.01 * math.sin(k * math.pi / 4)))
    ]
    return next((c for c in cands if any(f.contains(shapely.Point(c)) for f in floors(m))), cands[0] if cands else p)


def floors(m: Map):
    """Each room's floor as a shapely polygon, holes cut out."""
    holes = lambda r: [shape(h) for h in r.holes if len(h.points) >= 3]
    return [geometry.polygon(shape(r), holes(r)) for r in m.rooms if len(r.points) >= 3]


def visibility(origin, segments, radius):
    """Polygon (list of points, by angle) of what `origin` sees within `radius`, with `segments` [(a, b)] blocking."""
    o = shapely.Point(origin)
    seg = np.asarray(segments, float).reshape(-1, 2, 2)
    # stretch each segment a hair past its ends, so a ray aimed exactly at a corner can't slip between two walls
    grown = seg + (seg - seg[:, ::-1]) * 1e-9
    lines = np.asarray(shapely.linestrings(grown))
    keep = shapely.dwithin(lines, o, radius)  # drop segments out of reach
    near, ends, grown = lines[keep], seg[keep].reshape(-1, 2) - origin, grown[keep] - origin
    ang = np.arctan2(ends[:, 1], ends[:, 0])
    angles = np.sort(
        np.concatenate([2 * np.pi * np.arange(ARC_RAYS) / ARC_RAYS, ang - 1e-4, ang, ang + 1e-4]) % (2 * np.pi)
    )
    d = np.column_stack([np.cos(angles), np.sin(angles)])
    rays = np.asarray(shapely.linestrings(np.stack([np.broadcast_to(origin, d.shape), origin + radius * d], axis=1)))
    ri, si = shapely.STRtree(near).query(rays, predicate="intersects")  # (ray, segment) pairs that cross
    t = np.full(len(rays), float(radius))
    # distance along each ray to its segment: o + t*d = a + u*(b - a), by cross products (shapely's intersection
    # geometries were the slow part); a ray running along a segment hits its nearer end
    a, e, dr = grown[si, 0], grown[si, 1] - grown[si, 0], d[ri]
    den = dr[:, 0] * e[:, 1] - dr[:, 1] * e[:, 0]
    along = np.abs(den) < 1e-12
    hit = (a[:, 0] * e[:, 1] - a[:, 1] * e[:, 0]) / np.where(along, 1, den)
    hit = np.where(along, np.minimum(np.hypot(*a.T), np.hypot(*(a + e).T)), np.maximum(hit, 0))
    np.minimum.at(t, ri, hit)  # nearest hit per ray
    return [tuple(p) for p in (origin + t[:, None] * d).tolist()]


def bounce_sources(origin, radius, poly, points=16, weight=None):
    """The wall points a light's one-bounce fill comes from: up to `points` of its rays' wall hits, each nudged off
    the wall toward the light. Each ray weighs the arc it covers at its hit (distance x its share of angle), and the
    picks sit at evenly spaced positions along the cumulative weight: about equal spacing along the walls, not equal
    angles (systematic sampling with P ~ arc, so no seed and no clumps). weight(hit points) -> a factor per hit
    (a beam's: walls outside it get no points)."""
    o = np.asarray(origin, float)
    pts = np.asarray(poly, float).reshape(-1, 2)
    r = np.hypot(*(pts - o).T)
    hit = np.flatnonzero(r < radius * (1 - 1e-6))
    if not len(hit) or points < 1:
        return []
    ang = np.arctan2(*(pts - o).T[::-1])
    share = ((np.roll(ang, -1) - np.roll(ang, 1)) % (2 * np.pi)) / 2  # half the gap to each neighbouring ray
    cum = np.cumsum(r[hit] * share[hit] * (1 if weight is None else weight(pts[hit])))
    if cum[-1] <= 0:
        return []
    at = (np.arange(min(points, len(hit))) + 0.5) * cum[-1] / min(points, len(hit))
    out = []
    for p in pts[hit[np.unique(np.searchsorted(cum, at))]]:
        d = np.hypot(*(o - p))
        out.append(tuple(p + (o - p) / max(d, 1e-9) * min(BOUNCE_PULL, d)))
    return out


def light_samples(origin, segments, size, n):
    """`n` points spread evenly over a light's disc of diameter `size` (a Vogel spiral), each pulled back from any
    wall between it and the light's centre, so a light on a wall stays on its own side."""
    if size <= 0 or n <= 1:
        return [origin]
    walls, o = shapely.MultiLineString(segments), shapely.Point(origin)
    out = []
    for k in range(n):
        r, a = size / 2 * math.sqrt((k + 0.5) / n), k * math.pi * (3 - math.sqrt(5))
        p = (origin[0] + r * math.cos(a), origin[1] + r * math.sin(a))
        hit = walls.intersection(shapely.LineString([origin, p]))
        t = 1 if hit.is_empty else max(0, o.distance(hit) - 0.01) / r
        out.append((origin[0] + (p[0] - origin[0]) * t, origin[1] + (p[1] - origin[1]) * t))
    return out


def lit_levels(polys):
    """[seen by at least 1 of the polygons, by at least 2, ...]: nested regions, so a mask of them at opacities
    1/n, 1/(n-1), ..., 1 adds up to exactly k/n where k of the n samples see a point."""
    levels = []  # levels[k-1]: seen by at least k of the polygons so far
    for p in (shapely.Polygon(q).buffer(0) for q in polys):
        # with p added, at least k see it where at least k already did, or k-1 did and p does
        levels = [lv.union(levels[k - 1].intersection(p) if k else p) for k, lv in enumerate(levels)] + [
            levels[-1].intersection(p) if levels else p
        ]
    return levels


FALLOFF = ((0, 1), (0.5, 0.7), (1, 0))  # (distance / radius, light): a bare light's radial gradient


def profile(lt: Light):
    """A light's falloff stops: a circle shade lights an even disc, then drops over a band as wide as the light."""
    if lt.shade == "circle":
        e = min(1, max(0.02, lt.size / lt.radius))
        return ((0, 1), (1 - e, 0.9), (1, 0))
    return FALLOFF


def falloff(t, stops=FALLOFF):
    """The primary light's falloff at `t` = distance / radius, as its radial gradient draws it."""
    return float(np.interp(t, [a for a, _ in stops], [b for _, b in stops]))


def beam_factor(lt: Light, rot, origin, pts):
    """How much of a light reaches each of `pts` through its shade: 1 inside a beam's angle, fading to 0 over its
    fade; 1 everywhere for other shades. The angle is measured from the beam's start, `width` wide."""
    pts = np.asarray(pts, float).reshape(-1, 2)
    if lt.shade != "beam":
        return np.ones(len(pts))
    az = math.radians(lt.azimuth + rot)
    d = pts - np.asarray(origin, float)
    u = d[:, 0] * math.cos(az) + d[:, 1] * math.sin(az)
    v = -d[:, 0] * math.sin(az) + d[:, 1] * math.cos(az)
    phi = np.degrees(np.arctan2(np.maximum(np.abs(v) - lt.width / 2, 0), u))
    a = lt.angle / 2
    if lt.fade <= 0:
        return (phi <= a).astype(float)
    return np.clip((a + lt.fade - phi) / lt.fade, 0, 1)


def beam_wedge(lt: Light, rot, origin, half, reach):
    """A beam's outline at `half` degrees either side of its axis: from its start (`width` wide, across the light)
    out to `reach`, closed by an arc."""
    az, w = math.radians(lt.azimuth + rot), lt.width / 2
    dirn = lambda a: (math.cos(a), math.sin(a))
    n = dirn(az + math.pi / 2)
    left, right = (origin[0] + n[0] * w, origin[1] + n[1] * w), (origin[0] - n[0] * w, origin[1] - n[1] * w)
    h = math.radians(min(half, 179.9))
    arc = [az + h - 2 * h * k / 16 for k in range(17)]
    far = [(origin[0] + reach * c, origin[1] + reach * s) for c, s in map(dirn, arc)]
    return [left, *far, right]


BEAM_STEPS = 6  # nested wedges drawing a beam's fade


def beam_levels(lt: Light, rot, origin, reach):
    """A beam's fade as nested wedges, widest first: a mask of them at 1/n, ..., 1 (as lit_levels) ramps linearly
    from the beam's angle out to angle + fade."""
    a, f = lt.angle / 2, lt.fade
    if f <= 0:
        return [beam_wedge(lt, rot, origin, a, reach)]
    return [
        beam_wedge(lt, rot, origin, a + f * (BEAM_STEPS - k + 0.5) / BEAM_STEPS, reach)
        for k in range(1, BEAM_STEPS + 1)
    ]


def bounce_region(origin, segments, radius, poly, points=16, reach=0.6, stops=FALLOFF, beam=None):
    """A light's one-bounce fill, as [(bounce point, what it sees within `radius * reach` clipped to the light's disc,
    the light arriving there)]: each point glows from itself, weighted by the primary falloff (`stops`) at its wall
    and the beam factor there (`beam(points)`, None = no shade)."""
    srcs = bounce_sources(origin, radius, poly, points, beam) if reach > 0 else []
    disc = shapely.Point(origin).buffer(radius)
    out = []
    for p in srcs:
        # buffer(0) repairs the rare self-touching ray polygon, which would make the intersection raise
        seen = shapely.Polygon(visibility(p, segments, radius * reach)).buffer(0).intersection(disc)
        if not seen.is_empty:
            lit = falloff(np.hypot(p[0] - origin[0], p[1] - origin[1]) / radius, stops)
            out.append((p, seen, lit * (1 if beam is None else float(beam([p])[0]))))
    return out


def occluders(m: Map, skip=None, one_sided=None):
    """Light-blocking segments: walls, closed doors (openings let light through), outlines of blocks_sight objects and lines.
    With a list as `one_sided` (for ao_svg), walls whose ao_side is not "both" are left out of the result and appended
    to it as (element, side, a, b) instead, and "none" walls are dropped."""
    segs = []
    for el, a, b, *_, edge in wall_segments(m):
        side = edge_ao_side(el, edge) if one_sided is not None else "both"
        if one_sided is None or side == "both":
            segs.append((a, b))
        elif side != "none":
            one_sided.append((el, side, a, b))
    segs += [(d.a, d.b) for d in m.doors if d.kind == "door"]
    for lay in m.layers:
        for it in lay.items:
            if isinstance(it, Line) and it.blocks_sight:
                src = edge_of(it)
                for k, (a, b) in enumerate(itertools.pairwise(p[:2] for p in line_widths(m, it)[0])):
                    side = edge_ao_side(it, src[k]) if one_sided is not None else "both"
                    if one_sided is None or side == "both":
                        segs.append((a, b))
                    elif side != "none":
                        one_sided.append((it, side, a, b))
            elif isinstance(it, Obj) and it is not skip:
                k = m.classes.get(it.cls)
                if k and k.blocks_sight and (outline := _obj_outline(m, it)):
                    segs += list(itertools.pairwise(outline))
    return segs


def lights(m: Map):
    """(obj, Light) for every object with a light (not on layers whose light is off: a hidden
    layer's, unless it sets light_visible)."""
    return [
        (it, lt)
        for lay in m.layers
        if lay.light_visible
        for it in lay.items
        if isinstance(it, Obj) and (lt := effective_light(m, it))
    ]


def line_outline(m: Map, ln: Line, exact: bool = False):
    """The outline of a line's band: a quad per segment, discs at the joints (round joins; good enough to clip
    light to). exact=True (for AO) has no discs, so the band's square ends stay square, and a wedge at each joint
    instead."""
    pts, ws = line_widths(m, ln)
    parts = [] if exact else [shapely.Point(p[:2]).buffer(w / 2) for p, w in zip(pts, ws) if w > 0]
    quads = []  # (left start, left end, right end, right start) per segment
    for (a, b), (wa, wb) in zip(itertools.pairwise(pts), itertools.pairwise(ws)):
        dx, dy = b[0] - a[0], b[1] - a[1]
        n = math.hypot(dx, dy)
        if n > 0:
            nx, ny = -dy / n / 2, dx / n / 2
            q = [(a[0] + nx * wa, a[1] + ny * wa), (b[0] + nx * wb, b[1] + ny * wb)]
            q += [(b[0] - nx * wb, b[1] - ny * wb), (a[0] - nx * wa, a[1] - ny * wa)]
            quads.append((b, q))
            parts.append(shapely.Polygon(q))
    if exact:
        for (p, q), (_, r) in itertools.pairwise(quads):
            parts += [shapely.Polygon([p[:2], q[1], r[0]]), shapely.Polygon([p[:2], q[2], r[3]])]
    return shapely.union_all([g.buffer(0) for g in parts])


def lit_geometry(m: Map):
    """Everything light falls on, as one union (one clip path: Chromium in VS Code mis-clips a clipPath
    of many overlapping children): room floors, the background when it is ground (`<background lit>`; abyss holes
    (`wall=""`) stay dark, a walled hole is that ground: a courtyard), and the areas and lines of visible layers (a
    bridge over an abyss, a path outside). Walls are centred on the outline, so their inner half is lit."""
    parts = floors(m)
    if m.background_lit:
        holes = [shape(h) for r in m.rooms for h in r.holes if len(h.points) >= 3 and h.wall == ""]
        ground = shapely.box(0, 0, m.width, m.height)
        parts.append(ground.difference(shapely.union_all([geometry.polygon(h) for h in holes])) if holes else ground)
    for lay in m.layers:
        for it in lay.items if lay.visible else ():
            if isinstance(it, Area) and len(it.points) >= 3:
                parts.append(geometry.polygon(shape(it)))
            elif isinstance(it, Line) and len(it.points) >= 2:
                parts.append(line_outline(m, it))
    return shapely.union_all(parts, grid_size=geometry.GRID)


def courtyards(m: Map, r):
    """A room's holes that are outdoors: walled, on lit ground, with no `ambient` of their own (an abyss, or a hole
    with its own level, stays the room's)."""
    return [shape(h) for h in r.holes if m.background_lit and h.wall != "" and h.ambient is None and len(h.points) >= 3]


def ambient_regions(m: Map):
    """{darkness (1 - ambient): region}: each room at its own `ambient` (else the map's), holes included (a bridge
    over an abyss matches the floor around it), the rest of the map at the background's. A room covers the rooms
    painted before it (render.floor_order: nested rooms on top, else map order). The regions only touch, so their
    seams sit on walls."""
    regions, covered = {}, shapely.Polygon()
    add = lambda a, g: regions.__setitem__(1 - a, shapely.union(regions.get(1 - a, shapely.Polygon()), g))
    for r in reversed(floor_order(m)):
        # on lit ground a walled hole (a courtyard) is outdoors, at the background's level; an abyss stays the room's
        # a hole with its own `ambient` has that level, and so does what lies over it
        own = [(h, geometry.polygon(shape(h))) for h in r.holes if h.ambient is not None and len(h.points) >= 3]
        outline = geometry.polygon(shape(r), courtyards(m, r))
        add(r.ambient, outline.difference(shapely.union_all([covered, *(g for _, g in own)])))
        for h, g in own:
            add(h.ambient, g.difference(covered))
        covered = covered.union(outline).union(shapely.union_all([g for _, g in own]))
    add(m.background_ambient, shapely.box(0, 0, m.width, m.height).difference(covered))
    # a line with its own `ambient` overrides whatever lies beneath it; later lines cover earlier ones
    for lay in m.layers:
        for it in lay.items if lay.visible else ():
            if isinstance(it, Line) and it.ambient is not None and len(it.points) >= 2:
                band = line_outline(m, it, exact=True)
                for d in list(regions):
                    regions[d] = regions[d].difference(band)
                add(it.ambient, band)
    return {d: g for d, g in regions.items() if d > 0 and not g.is_empty}


def tint_regions(m: Map):
    """{ambient colour: region} for the colours that are not white: each room at its own (else the map's), the
    rest of the map, and courtyards, at the background's. Covering as ambient_regions."""
    regions, covered = {}, shapely.Polygon()
    add = lambda c, g: regions.__setitem__(c, shapely.union(regions.get(c, shapely.Polygon()), g))
    for r in reversed(floor_order(m)):
        outline = geometry.polygon(shape(r), courtyards(m, r))
        add(r.ambient_color, outline.difference(covered))
        covered = covered.union(outline)
    add(m.background_ambient_color, shapely.box(0, 0, m.width, m.height).difference(covered))
    return {c: g for c, g in regions.items() if c != "#ffffff" and not g.is_empty}


def ao_svg(m: Map) -> list[str]:
    """Ambient occlusion: occluder segments as blurred black strokes, clipped to what is lit, at opacity `ao`.
    Overlapping blurs add up, so corners and narrow gaps come out darker."""
    lit_all = lit_geometry(m)
    # the floor's AO stops at the lines and areas that are drawn: their own AO (ao_use) covers them, once
    lit = " ".join(f"M{_pts(r)}Z" for r in geometry.rings(lit_all.difference(drawn_union(m))))
    sided = []
    both = occluders(m, one_sided=sided)
    if lit_all.is_empty or not (both or sided):
        return []
    w, h = _f(m.width), _f(m.height)
    stroke = lambda segs, f="aoblur": (
        f'<g filter="url(#{f})" opacity="{_f(m.ao)}"><path d="{" ".join(f"M{_pts([p, q])}" for p, q in segs)}" '
        f'fill="none" stroke="#000" stroke-width="{_f(AO_WIDTH)}" stroke-linecap="round"/></g>'
    )
    defs, body = "", stroke(both) if both else ""
    # one-sided walls: one group per (room or merge group or hole, side), clipped to that side of its outline
    groups, merged = {}, merge_groups(m)
    for el, side, a, b in sided:
        key = getattr(el, "merge", None) or id(el)
        groups.setdefault((key, side), (el, side, []))[2].append((a, b))
    pad = 3 * AO_SPREAD + AO_WIDTH
    for n, ((key, _), (el, side, segs)) in enumerate(groups.items()):
        if isinstance(el, Line):  # left of travel is -y in the line's frame (render's side 0): a negative offset
            # a strip per segment on its side, minus their strips on the other side: one buffer of a folded line
            # flips sides, and a strip alone reaches past a nearby arm of the same line
            d = (-1 if side == "left" else 1) * (pad + 1)
            strips = lambda d, segs=segs: shapely.union_all(
                [shapely.LineString(s).buffer(d, single_sided=True) for s in segs]
            )
            region = strips(d).difference(strips(-d))
        else:
            members = merged[key] if isinstance(key, str) else [el]
            poly = shapely.union_all([geometry.polygon(shape(r)) for r in members])
            region = poly if side == "inside" else shapely.box(0, 0, m.width, m.height).difference(poly)
        path = " ".join(f"M{_pts(r)}Z" for r in geometry.rings(region))
        # its own filter region: a full-map blur per group made many platforms very slow
        defs += f'<clipPath id="aoside{n}"><path d="{path}" clip-rule="evenodd"/></clipPath>'
        defs += f'<filter id="aoblur{n}" filterUnits="userSpaceOnUse" {_region([p for s in segs for p in s], pad)}>'
        defs += f'<feGaussianBlur stdDeviation="{_f(AO_SPREAD)}"/></filter>'
        body += f'<g clip-path="url(#aoside{n})">{stroke(segs, f"aoblur{n}")}</g>'
    # the strokes are built once (aosrc) and used per clip: the floor's, then each run of lines and areas (ao_use)
    return [
        (
            f'<defs><clipPath id="aoclip"><path d="{lit}" clip-rule="evenodd"/></clipPath>{defs}'
            f'<filter id="aoblur" filterUnits="userSpaceOnUse" x="0" y="0" width="{w}" height="{h}">'
            f'<feGaussianBlur stdDeviation="{_f(AO_SPREAD)}"/></filter><g id="aosrc">{body}</g></defs>'
            f'<use id="ao" href="#aosrc" clip-path="url(#aoclip)" pointer-events="none"/>'
        )
    ]


def ao_shape(m: Map, it):
    """The outline an area or line is drawn in (AO clips to it)."""
    return geometry.polygon(shape(it)) if isinstance(it, Area) else line_outline(m, it, exact=True)


def drawn_union(m: Map):
    """The union of ao_shape over the areas and lines render actually draws (visible layers; a line or area needs its
    material's image; an area at least 3 points): the same filter as render_svg's AO runs."""
    parts = []
    for lay in m.layers:
        for it in lay.items if lay.visible else ():
            mat = m.materials.get(it.material) if isinstance(it, (Area, Line)) else None
            if mat and mat.src and (len(it.points) >= 3 if isinstance(it, Area) else len(it.points) >= 2):  # type: ignore
                parts.append(ao_shape(m, it))
    return shapely.union_all(parts, grid_size=geometry.GRID)


def obj_shape(m: Map, o: Obj):
    """A conservative hull of an object's sprites, rotated and scaled, plus a margin for its drop shadow."""
    k = m.classes.get(o.cls)
    c, sn, fx = math.cos(math.radians(o.rot)), math.sin(math.radians(o.rot)), -1 if o.flip else 1
    pts = []
    for s in k.sprites if k else ():
        for x, y in ((s.x, s.y), (s.x + s.w, s.y), (s.x + s.w, s.y + s.h), (s.x, s.y + s.h)):
            x, y = x * o.scale * fx, y * o.scale
            pts.append((o.x + x * c - y * sn, o.y + x * sn + y * c))
    return shapely.MultiPoint(pts).convex_hull.buffer(0.3) if pts else shapely.Polygon()


def ao_use(n: int, region) -> str:
    """The AO again, over just `region` (the lines and areas drawn since the last flush; drawn on top of the floor,
    so the floor's AO does not reach them). Objects drawn after stay unshaded."""
    clip = " ".join(f"M{_pts(r)}Z" for r in geometry.rings(region))
    return (
        f'<clipPath id="aoc{n}"><path d="{clip}" clip-rule="evenodd"/></clipPath>'
        f'<use href="#aosrc" clip-path="url(#aoc{n})" pointer-events="none"/>'
    )


def light_geometry(m: Map):
    """(obj, Light, origin, occluder segments, visibility polygon) for every light."""
    every = occluders(m)  # once: smoothing the walls is the slow part; only a blocks_sight light needs its own list
    for o, lt in lights(m):
        k = m.classes.get(o.cls)
        segs = occluders(m, skip=o) if k and k.blocks_sight else every
        origin = light_origin(m, (o.x, o.y), segs)
        if o.flip:  # the sprite is mirrored in its own x before it turns, so the beam is too
            lt = lt._replace(azimuth=180 - lt.azimuth)
        yield o, lt, origin, segs, visibility(origin, segs, lt.radius)


def beam_of(lt: Light, o: Obj, origin):
    """The beam factor of a light as a function of points, for bounce_region; None if it has no beam."""
    return (lambda pts: beam_factor(lt, o.rot, origin, pts)) if lt.shade == "beam" else None


DEBUG_COLORS = {"radius": "#ffd400", "ray": "#ff7a00", "bounce": "#00c8ff", "reach": "#ff3cf0", "size": "#5aff7d"}


def debug_rays_svg(m: Map) -> list[str]:
    """GUI debug overlay: each light's radius and size (circles), its shadow samples (dots), its primary rays, its
    bounce sources (dots) with their rays and reach circles. Stroke widths are in cells (resvg ignores non-scaling strokes).
    """
    c = DEBUG_COLORS
    out = ['<g id="debug-rays" pointer-events="none" fill="none">']
    line = lambda a, b, col: (
        f'<line x1="{_f(a[0])}" y1="{_f(a[1])}" x2="{_f(b[0])}" y2="{_f(b[1])}" stroke="{col}" '
        f'stroke-width="0.01"/>'
    )
    circle = lambda p, r, col, dash="": (
        f'<circle cx="{_f(p[0])}" cy="{_f(p[1])}" r="{_f(r)}" stroke="{col}" stroke-width="0.025"{dash}/>'
    )
    for o, lt, origin, segs, poly in light_geometry(m):
        radius, size = lt.radius, lt.size
        out.append(f'<g opacity="0.6">{"".join(line(origin, p, c["ray"]) for p in poly)}</g>')
        out.append(circle(origin, radius, c["radius"]))
        if size > 0:
            out.append(circle(origin, size / 2, c["size"]))
        if lt.shade == "beam":  # its angle (solid) and where its fade ends (dashed)
            for half, dash in ((lt.angle / 2, ""), (lt.angle / 2 + lt.fade, ' stroke-dasharray="0.1 0.075"')):
                wedge = _pts(beam_wedge(lt, o.rot, origin, half, radius))
                out.append(f'<polygon points="{wedge}" stroke="{c["radius"]}" stroke-width="0.025"{dash}/>')
        elif lt.shade == "circle":  # where its even disc starts to drop
            out.append(circle(origin, radius * profile(lt)[1][0], c["radius"], ' stroke-dasharray="0.1 0.075"'))
        for q in light_samples(origin, segs, size, m.light_samples):
            out.append(f'<circle cx="{_f(q[0])}" cy="{_f(q[1])}" r="0.03" fill="{c["size"]}"/>')
        reach = radius * m.bounce_reach
        beam = beam_of(lt, o, origin)
        srcs = bounce_sources(origin, radius, poly, m.bounce_points, beam) if m.bounce and reach > 0 else []
        for p in srcs:
            rays = "".join(line(p, q, c["bounce"]) for q in visibility(p, segs, reach))
            out.append(f'<g opacity="0.5">{rays}</g>')
            out.append(circle(p, reach, c["reach"], ' stroke-dasharray="0.1 0.075"'))
            out.append(f'<circle cx="{_f(p[0])}" cy="{_f(p[1])}" r="0.06" fill="{c["reach"]}"/>')
    out.append("</g>")
    return out


def _level_paths(levels) -> str:
    """Nested regions (each a list of rings), widest first, as white mask paths at 1/n, 1/(n-1), ..., 1: where k of
    them overlap, the mask is exactly k/n."""
    return "".join(
        f'<path d="{" ".join(f"M{_pts(r)}Z" for r in rings)}" fill="#fff" fill-opacity="{_f(1 / (len(levels) - j))}" '
        f'fill-rule="evenodd"/>'
        for j, rings in enumerate(levels)
    )


def lighting_svg(m: Map, export: bool = False) -> list[str]:
    """Darkness over the whole map, as opaque as 1-ambient in each region (a mask of white at that opacity), cut
    away by each light's falloff inside its visibility polygon, then a faint glow of the light's colour in the same
    clip. A one-bounce fill cuts into the shadows: a faint glow from each bounce point, falling off with distance
    from that point, clipped to what it sees. All cuts (and glows) are blurred together, so shadow edges are soft:
    two blurs per map, not per light. Shadows come from samples spread over the light (lit_levels), so penumbras
    widen away from the occluder. A shade reshapes the falloff (circle) or masks it to a fading cone (beam)."""
    points, nsamples = (
        (m.export_bounce_points, m.export_light_samples) if export else (m.bounce_points, m.light_samples)
    )
    w, h = _f(m.width), _f(m.height)
    defs, cuts, bounces, glows = [], [], [], []
    silhouettes = False
    drawn = {id(it) for lay in m.layers if lay.visible for it in lay.items}  # objects whose sprite is drawn
    for i, (o, lt, origin, segs, poly) in enumerate(light_geometry(m)):
        radius, color, power, stops, beam = (
            lt.radius,
            escape(lt.color),
            lt.intensity,
            profile(lt),
            beam_of(lt, o, origin),
        )
        c = f'cx="{_f(o.x)}" cy="{_f(o.y)}" r="{_f(radius)}"'
        bounce = bounce_region(origin, segs, radius, poly, points, m.bounce_reach, stops, beam) if m.bounce else []
        samples = light_samples(origin, segs, lt.size, nsamples)
        levels = lit_levels([poly if q == origin else visibility(q, segs, radius) for q in samples])
        # the unions pile up near-duplicate vertices (most of the SVG's bytes): 1/100 cell is far below a pixel
        levels = [g.simplify(0.01) for g in levels]
        # shortcut: the falloff stays centred on the light, only shadows come from samples
        lit_mask = _level_paths([geometry.rings(g) for g in levels if not g.is_empty])
        mask = lambda mid, body: (
            f'<mask id="{mid}" maskUnits="userSpaceOnUse" x="0" y="0" width="{w}" height="{h}">{body}</mask>'
        )
        grad = "".join(f'<stop offset="{_f(t)}" stop-color="#000" stop-opacity="{_f(v)}"/>' for t, v in stops)
        defs.append(
            mask(f"lc{i}", lit_mask) + f'<radialGradient id="lg{i}" gradientUnits="userSpaceOnUse" {c}>{grad}'
            f"</radialGradient>"
            f'<radialGradient id="lk{i}" gradientUnits="userSpaceOnUse" {c}>'
            f'<stop offset="0" stop-color="{color}" stop-opacity="{_f(GLOW_OPACITY * power)}"/>'
            f'<stop offset="1" stop-color="{color}" stop-opacity="0"/></radialGradient>'
        )
        cut = f' fill-opacity="{_f(min(1, power))}"' if power != 1 else ""  # intensity > 1 only brightens the glow
        cut = f'<circle {c} fill="url(#lg{i})"{cut} mask="url(#lc{i})"/>'
        glow = f'<circle {c} fill="url(#lk{i})" mask="url(#lc{i})"/>'
        if beam is not None:  # the cone's mask over the shadows' mask: SVG multiplies them
            defs.append(mask(f"lz{i}", _level_paths([[q] for q in beam_levels(lt, o.rot, origin, radius + lt.width)])))
            cut, glow = (f'<g mask="url(#lz{i})">{s}</g>' for s in (cut, glow))
        if not lt.over and id(o) in drawn:  # the sprite over its own light: its silhouette (render's lspr) masked out
            defs.append(
                mask(
                    f"lo{i}",
                    f'<rect width="{w}" height="{h}" fill="#fff"/>'
                    f'<g filter="url(#lblack)"><use href="#lspr{o.idx}"/></g>',
                )
            )
            cut, glow = (f'<g mask="url(#lo{i})">{s}</g>' for s in (cut, glow))
            silhouettes = True
        cuts.append(cut)
        glows.append(glow)
        reach = radius * m.bounce_reach
        for j, (p, seen, incident) in enumerate(bounce):
            rings = " ".join(f"M{_pts(r)}Z" for r in geometry.rings(seen))
            defs.append(f'<clipPath id="lb{i}_{j}"><path d="{rings}" clip-rule="evenodd"/></clipPath>')
            bounces.append(
                f'<circle cx="{_f(p[0])}" cy="{_f(p[1])}" r="{_f(reach)}" fill="url(#lgb)" '
                f'fill-opacity="{_f(m.bounce * min(1, power) * incident)}" clip-path="url(#lb{i}_{j})"/>'
            )
    if bounces:  # one gradient for every bounce glow: objectBoundingBox units fit it to each circle
        defs.append(
            '<radialGradient id="lgb"><stop offset="0" stop-color="#000"/>'
            '<stop offset="0.5" stop-color="#000" stop-opacity="0.7"/>'
            '<stop offset="1" stop-color="#000" stop-opacity="0"/></radialGradient>'
        )
    region = f'filterUnits="userSpaceOnUse" x="0" y="0" width="{w}" height="{h}"'
    if silhouettes:  # a sprite's silhouette: black where it is opaque
        defs.append(
            f'<filter id="lblack" {region}><feColorMatrix values="0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 1 0"/></filter>'
        )
    defs.append(f'<filter id="lsoft" {region}><feGaussianBlur stdDeviation="{_f(m.shadow_soft)}"/></filter>')
    lit = " ".join(f"M{_pts(r)}Z" for r in geometry.rings(lit_geometry(m)))
    floors = f'<path d="{lit}" clip-rule="evenodd"/>' if lit else ""
    on_floor = ' clip-path="url(#lfloor)"' if lit else ""  # nothing to light on: light everything
    dark = "".join(
        f'<path d="{" ".join(f"M{_pts(r)}Z" for r in geometry.rings(g))}" fill="#fff" fill-opacity="{_f(d)}" '
        f'fill-rule="evenodd"/>'
        for d, g in ambient_regions(m).items()
    )
    soft = lambda f, body: f'<g filter="url(#{f})">{"".join(body)}</g>' if body else ""
    lit_cuts = f'<g{on_floor}>{soft("lsoft", bounces + cuts)}</g>'
    # ambient colour: multiply each region by its colour, except where lights cut the darkness away (their own
    # colour shows there): a mask of white minus the same cuts, shared through <use>
    tints = tint_regions(m)
    if tints:
        defs.append(lit_cuts.replace("<g", '<g id="lcuts"', 1))
        lit_cuts = '<use href="#lcuts"/>'
        defs.append(
            f'<mask id="ltint" maskUnits="userSpaceOnUse" x="0" y="0" width="{w}" height="{h}">'
            f'<rect width="{w}" height="{h}" fill="#fff"/>{lit_cuts}</mask>'
        )
    tint = "".join(
        f'<path d="{" ".join(f"M{_pts(r)}Z" for r in geometry.rings(g))}" fill="{c}" fill-rule="evenodd"/>'
        for c, g in tints.items()
    )
    tint = f'<g mask="url(#ltint)" style="mix-blend-mode:multiply">{tint}</g>' if tint else ""
    return [
        (
            f'<g id="lighting" pointer-events="none"><defs>{"".join(defs)}<clipPath id="lfloor">{floors}</clipPath>'
            f'<mask id="ldark" maskUnits="userSpaceOnUse" x="0" y="0" width="{w}" height="{h}">'
            f"{dark}{lit_cuts}</mask></defs>"
            f'<rect width="{w}" height="{h}" fill="#000" mask="url(#ldark)"/>{tint}'
            f'<g style="mix-blend-mode:screen"><g{on_floor}>{soft("lsoft", glows)}</g></g></g>'
        )
    ]
