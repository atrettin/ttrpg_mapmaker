"""Lights and shadows: visibility polygons per light, rendered as a masked darkness layer plus a coloured glow."""

from __future__ import annotations

import itertools
import math
from html import escape

import numpy as np
import shapely

from . import geometry
from .export import _obj_outline
from .model import Map, Obj
from .render import _f, _pts, floor_d, shape, wall_segments

ARC_RAYS = 96  # rays around the full circle, so the polygon reaches the radius between wall endpoints
GLOW_OPACITY = 0.35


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
    floors = [
        geometry.polygon(shape(r), [shape(h) for h in r.holes if len(h.points) >= 3])
        for r in m.rooms
        if len(r.points) >= 3
    ]
    return next((c for c in cands if any(f.contains(shapely.Point(c)) for f in floors)), cands[0] if cands else p)


def visibility(origin, segments, radius):
    """Polygon (list of points, by angle) of what `origin` sees within `radius`, with `segments` [(a, b)] blocking."""
    o = shapely.Point(origin)
    seg = np.asarray(segments, float).reshape(-1, 2, 2)
    # stretch each segment a hair past its ends, so a ray aimed exactly at a corner can't slip between two walls
    lines = np.asarray(shapely.linestrings(seg + (seg - seg[:, ::-1]) * 1e-9))
    keep = shapely.dwithin(lines, o, radius)  # drop segments out of reach
    near, ends = lines[keep], seg[keep].reshape(-1, 2) - origin
    ang = np.arctan2(ends[:, 1], ends[:, 0])
    angles = np.sort(
        np.concatenate([2 * np.pi * np.arange(ARC_RAYS) / ARC_RAYS, ang - 1e-4, ang, ang + 1e-4]) % (2 * np.pi)
    )
    d = np.column_stack([np.cos(angles), np.sin(angles)])
    rays = np.asarray(shapely.linestrings(np.stack([np.broadcast_to(origin, d.shape), origin + radius * d], axis=1)))
    ri, si = shapely.STRtree(near).query(rays, predicate="intersects")  # (ray, segment) pairs that cross
    t = np.full(len(rays), float(radius))
    np.minimum.at(t, ri, shapely.distance(o, shapely.intersection(rays[ri], near[si])))  # nearest hit per ray
    return [tuple(p) for p in (origin + t[:, None] * d).tolist()]


def occluders(m: Map, skip=None):
    """Light-blocking segments: walls, closed doors (openings let light through), outlines of blocks_sight objects."""
    segs = [(a, b) for _, a, b, *_ in wall_segments(m)]
    segs += [(d.a, d.b) for d in m.doors if d.kind == "door"]
    for lay in m.layers:
        for it in lay.items:
            k = isinstance(it, Obj) and it is not skip and m.classes.get(it.cls)
            if k and k.blocks_sight and (outline := _obj_outline(m, it)):
                segs += list(itertools.pairwise(outline))
    return segs


def lights(m: Map):
    """(obj, radius, color) for every object whose class has a <light> (hidden layers too: the light is the object's
    property, not its picture)."""
    return [
        (it, *k.light)
        for lay in m.layers
        for it in lay.items
        if isinstance(it, Obj) and (k := m.classes.get(it.cls)) and k.light
    ]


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
        defs.append(
            f'<clipPath id="lc{i}"><polygon points="{_pts(poly)}"/></clipPath>'
            f'<radialGradient id="lg{i}" gradientUnits="userSpaceOnUse" {c}>'
            f'<stop offset="0" stop-color="#000"/><stop offset="0.5" stop-color="#000" stop-opacity="0.7"/>'
            f'<stop offset="1" stop-color="#000" stop-opacity="0"/></radialGradient>'
            f'<radialGradient id="lk{i}" gradientUnits="userSpaceOnUse" {c}>'
            f'<stop offset="0" stop-color="{color}" stop-opacity="{GLOW_OPACITY}"/>'
            f'<stop offset="1" stop-color="{color}" stop-opacity="0"/></radialGradient>'
        )
        cuts.append(f'<circle {c} fill="url(#lg{i})" clip-path="url(#lc{i})"/>')
        glows.append(f'<circle {c} fill="url(#lk{i})" clip-path="url(#lc{i})"/>')
    # light falls only on floor: abysses and the space outside the rooms stay at ambient. Walls are centred on the
    # outline, so their inner half is lit.
    # shortcut: lights outside every room and bridges over an abyss stay dark; add a lit-outdoors option when needed.
    floors = "".join(f'<path d="{floor_d(r)}" clip-rule="evenodd"/>' for r in m.rooms if len(r.points) >= 3)
    on_floor = ' clip-path="url(#lfloor)"' if floors else ""  # no rooms: light everything
    return [
        (
            f'<g id="lighting" pointer-events="none"><defs>{"".join(defs)}<clipPath id="lfloor">{floors}</clipPath>'
            f'<mask id="ldark" maskUnits="userSpaceOnUse" x="0" y="0" width="{w}" height="{h}">'
            f'<rect width="{w}" height="{h}" fill="#fff"/><g{on_floor}>{"".join(cuts)}</g></mask></defs>'
            f'<rect width="{w}" height="{h}" fill="#000" opacity="{_f(1 - m.ambient)}" mask="url(#ldark)"/>'
            f'<g style="mix-blend-mode:screen"><g{on_floor}>{"".join(glows)}</g></g></g>'
        )
    ]
