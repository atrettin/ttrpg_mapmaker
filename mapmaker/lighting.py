"""Lights and shadows: visibility polygons per light, rendered as a masked darkness layer plus a coloured glow."""
from __future__ import annotations

import math
from html import escape

from .export import _obj_outline
from .model import Map, Obj
from .render import _f, _pts, floor_d, wall_segments

ARC_RAYS = 96  # rays around the full circle, so the polygon reaches the radius between wall endpoints
GLOW_OPACITY = 0.35


def _hit(o, d, a, b):
    """Distance t along unit ray o + t*d to segment a-b, or None."""
    ex, ey = b[0] - a[0], b[1] - a[1]
    den = d[0] * ey - d[1] * ex
    if abs(den) < 1e-12:
        return None
    wx, wy = a[0] - o[0], a[1] - o[1]
    t = (wx * ey - wy * ex) / den
    s = (wx * d[1] - wy * d[0]) / den
    return t if t > 1e-9 and -1e-9 <= s <= 1 + 1e-9 else None


def _dist(p, a, b):
    """Distance from point p to segment a-b."""
    ex, ey = b[0] - a[0], b[1] - a[1]
    ll = ex * ex + ey * ey
    t = 0.0 if ll < 1e-12 else max(0.0, min(1.0, ((p[0] - a[0]) * ex + (p[1] - a[1]) * ey) / ll))
    return math.hypot(a[0] + t * ex - p[0], a[1] + t * ey - p[1])


def inside(p, poly):
    """Even-odd point-in-polygon test."""
    x, y, c = p[0], p[1], False
    for (x1, y1), (x2, y2) in zip(poly, poly[1:] + poly[:1]):
        if (y1 > y) != (y2 > y) and x < x1 + (y - y1) * (x2 - x1) / (y2 - y1):
            c = not c
    return c


def light_origin(m: Map, p, segments):
    """A light standing on a wall would shine through it to both sides: step it 0.01 off, preferring a spot inside
    a room. shortcut: on a wall shared by two rooms the side is arbitrary; upgrade if sconces need a facing."""
    clear = lambda c: all(_dist(c, a, b) > 1e-3 for a, b in segments)
    if clear(p):
        return p
    cands = [c for k in range(8) if clear(c := (p[0] + 0.01 * math.cos(k * math.pi / 4),
                                                p[1] + 0.01 * math.sin(k * math.pi / 4)))]
    return next((c for c in cands if any(inside(c, r.points) for r in m.rooms)), cands[0] if cands else p)


def visibility(origin, segments, radius):
    """Polygon (list of points, by angle) of what `origin` sees within `radius`, with `segments` [(a, b)] blocking."""
    ox, oy = origin
    near = [(a, b) for a, b in segments if _dist(origin, a, b) < radius]  # drop segments out of reach
    angles = [2 * math.pi * i / ARC_RAYS for i in range(ARC_RAYS)]
    for a, b in near:
        for p in (a, b):
            ang = math.atan2(p[1] - oy, p[0] - ox)
            angles += [ang - 1e-4, ang, ang + 1e-4]
    pts = []
    for ang in sorted(x % (2 * math.pi) for x in angles):
        d = (math.cos(ang), math.sin(ang))
        t = min([radius] + [h for a, b in near if (h := _hit(origin, d, a, b)) is not None])
        pts.append((ox + d[0] * t, oy + d[1] * t))
    return pts


def occluders(m: Map, skip=None):
    """Light-blocking segments: walls, closed doors (openings let light through), outlines of blocks_sight objects."""
    segs = [(a, b) for _, a, b, *_ in wall_segments(m)]
    segs += [(d.a, d.b) for d in m.doors if d.kind == "door"]
    for lay in m.layers:
        for it in lay.items:
            k = isinstance(it, Obj) and it is not skip and m.classes.get(it.cls)
            if k and k.blocks_sight and (outline := _obj_outline(m, it)):
                segs += list(zip(outline, outline[1:]))
    return segs


def lights(m: Map):
    """(obj, radius, color) for every object whose class has a <light> (hidden layers too: the light is the object's
    property, not its picture)."""
    return [(it, *m.classes[it.cls].light) for lay in m.layers for it in lay.items
            if isinstance(it, Obj) and it.cls in m.classes and m.classes[it.cls].light]


def lighting_svg(m: Map) -> list[str]:
    """Darkness at opacity 1-ambient over the whole map, cut away by each light's falloff inside its visibility
    polygon, then a faint glow of the light's colour in the same clip."""
    w, h = _f(m.width), _f(m.height)
    defs, cuts, glows = [], [], []
    for i, (o, radius, color) in enumerate(lights(m)):
        color = escape(color)
        segs = occluders(m, skip=o)
        poly = visibility(light_origin(m, (o.x, o.y), segs), segs, radius)
        c = f'cx="{_f(o.x)}" cy="{_f(o.y)}" r="{_f(radius)}"'
        defs.append(f'<clipPath id="lc{i}"><polygon points="{_pts(poly)}"/></clipPath>'
                    f'<radialGradient id="lg{i}" gradientUnits="userSpaceOnUse" {c}>'
                    f'<stop offset="0" stop-color="#000"/><stop offset="0.5" stop-color="#000" stop-opacity="0.7"/>'
                    f'<stop offset="1" stop-color="#000" stop-opacity="0"/></radialGradient>'
                    f'<radialGradient id="lk{i}" gradientUnits="userSpaceOnUse" {c}>'
                    f'<stop offset="0" stop-color="{color}" stop-opacity="{GLOW_OPACITY}"/>'
                    f'<stop offset="1" stop-color="{color}" stop-opacity="0"/></radialGradient>')
        cuts.append(f'<circle {c} fill="url(#lg{i})" clip-path="url(#lc{i})"/>')
        glows.append(f'<circle {c} fill="url(#lk{i})" clip-path="url(#lc{i})"/>')
    # light falls only on floor: abysses and the space outside the rooms stay at ambient. Walls are centred on the
    # outline, so their inner half is lit.
    # shortcut: lights outside every room and bridges over an abyss stay dark; add a lit-outdoors option when needed.
    floors = "".join(f'<path d="{floor_d(r)}" clip-rule="evenodd"/>' for r in m.rooms if len(r.points) >= 3)
    on_floor = ' clip-path="url(#lfloor)"' if floors else ""  # no rooms: light everything
    return [f'<g id="lighting" pointer-events="none"><defs>{"".join(defs)}<clipPath id="lfloor">{floors}</clipPath>'
            f'<mask id="ldark" maskUnits="userSpaceOnUse" x="0" y="0" width="{w}" height="{h}">'
            f'<rect width="{w}" height="{h}" fill="#fff"/><g{on_floor}>{"".join(cuts)}</g></mask></defs>'
            f'<rect width="{w}" height="{h}" fill="#000" opacity="{_f(1 - m.ambient)}" mask="url(#ldark)"/>'
            f'<g style="mix-blend-mode:screen"><g{on_floor}>{"".join(glows)}</g></g></g>']
