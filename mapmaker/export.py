"""Universal VTT (.dd2vtt) export: image + walls + doors + lights, all in grid units."""

from __future__ import annotations

import base64
import json
import math

from .model import Line, Map, Obj
from .render import line_widths, render_png, wall_segments

xy = lambda p: {"x": round(p[0], 4), "y": round(p[1], 4)}


def _obj_outline(m: Map, o: Obj):
    """Rotated bounding rect of the object's first sprite, as a closed polyline in map coords."""
    k = m.classes.get(o.cls)
    if not k or not k.sprites:
        return None
    s = k.sprites[0]
    c, sn = math.cos(math.radians(o.rot)), math.sin(math.radians(o.rot))
    fx = -1 if o.flip else 1
    pts = []
    for x, y in ((s.x, s.y), (s.x + s.w, s.y), (s.x + s.w, s.y + s.h), (s.x, s.y + s.h)):
        x, y = x * o.scale * fx, y * o.scale
        pts.append((o.x + x * c - y * sn, o.y + x * sn + y * c))
    return pts + pts[:1]


def to_dd2vtt(m: Map) -> dict:
    from .lighting import lights as light_sources  # here: lighting imports _obj_outline from this module

    walls = [[xy(a), xy(b)] for _, a, b, *_ in wall_segments(m)]
    portals = []
    for d in m.doors:
        if d.kind != "door":
            continue
        mid = ((d.a[0] + d.b[0]) / 2, (d.a[1] + d.b[1]) / 2)
        portals.append(
            {
                "position": xy(mid),
                "bounds": [xy(d.a), xy(d.b)],
                "rotation": math.atan2(d.b[1] - d.a[1], d.b[0] - d.a[0]),
                "closed": True,
                "freestanding": False,
            }
        )
    obj_los = []
    for lay in m.layers:
        for it in lay.items:
            if isinstance(it, Line) and it.blocks_sight:
                obj_los.append([xy(p) for p in line_widths(m, it)[0]])
            if not isinstance(it, Obj) or it.cls not in m.classes:
                continue
            k = m.classes[it.cls]
            if k.blocks_sight and (outline := _obj_outline(m, it)):
                obj_los.append([xy(p) for p in outline])
    lights = [
        {
            "position": xy((o.x, o.y)),
            "range": lt.radius,
            "intensity": lt.intensity,
            "color": "ff" + lt.color.lstrip("#").lower(),
            "shadows": True,
        }
        for o, lt in light_sources(m)  # shortcut: .dd2vtt lights have no direction, so a beam exports as a point light
    ]
    return {
        "format": 0.3,
        "resolution": {
            "map_origin": {"x": 0, "y": 0},
            "map_size": {"x": m.width, "y": m.height},
            "pixels_per_grid": m.ppc,
        },
        "line_of_sight": walls,
        "objects_line_of_sight": obj_los,
        "portals": portals,
        "environment": {"baked_lighting": False, "ambient_light": "ff" + f"{round(255 * m.ambient):02x}" * 3},
        "lights": lights,
        "image": base64.b64encode(render_png(m, lighting=False, shadows=False)).decode(),  # the VTT does lighting
    }


def export_dd2vtt(m: Map) -> str:
    return json.dumps(to_dd2vtt(m))
