"""Map XML -> model, validation, and canonical writing. The only place that understands the schema."""

from __future__ import annotations

import hashlib
import math
import os
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, NamedTuple
from xml.parsers import expat

from . import geometry

VERSION = "1"

# Built-in base classes. New special-rule bases are new entries here (plus their manipulators in web/manipulators.js).
BASES = {"object": {"extends": None, "params": [], "manipulators": ["move", "rotate"]}}
FUTURE_BASES = {"scalable", "polygon"}  # reserved names: "not supported yet" instead of "unknown"
# Manipulators for non-class elements, served to the GUI alongside the classes.
ELEMENT_MANIPULATORS = {
    "room": ["move", "vertices"],
    "hole": ["move", "vertices"],
    "area": ["move", "vertices"],
    "line": ["move", "width", "vertices"],  # vertex handles drawn last, on top of nearby width handles
    "door": ["move", "segment_ends"],
    "label": ["move"],
}
# drop shadow numbers: defaults (cells, degrees) reproduce the original fixed shadow (0.06 down-right)
SHADOW_DEFAULTS = {
    "shadow_opacity": 0.5,
    "shadow_blur": 0.06,
    "shadow_distance": math.hypot(0.06, 0.06),
    "shadow_angle": 45.0,
}
SHADOW_MAX = {"shadow_opacity": 1.0}  # the others only need to be >= 0 (angle: any finite number)
SHADOW_ATTRS = ("shadow", *SHADOW_DEFAULTS)
LIGHT_INTENSITY_MAX = 2.0
LIGHT_SIZE, LIGHT_SIZE_MAX = 0.3, 2.0  # a light's diameter (cells): its penumbras; 0 = a point, hard shadows
LIGHT_SHADES = ("none", "circle", "beam")


class Light(NamedTuple):
    """A <light>'s values. shade: "circle" lights an even disc with a sharp edge (a street lamp's shade), "beam" a
    cone (a headlight): `angle` degrees wide around `azimuth` (degrees, 90 = down, turned with the object's rot),
    fading out over `fade` more degrees, `width` cells wide where it leaves the light. over=False draws the object's
    sprite over its own light (a car under its headlights): its silhouette is kept out of that light."""

    radius: float
    color: str = "#ffffff"
    intensity: float = 1.0
    size: float = LIGHT_SIZE
    shade: str = "none"
    azimuth: float = 0.0
    angle: float = 60.0
    fade: float = 10.0
    width: float = 0.0
    over: bool = True


# per value: (low, high) of a number, or the allowed words; radius > 0, color #rrggbb, azimuth any finite number
LIGHT_RANGES: dict[str, Any] = {
    "intensity": (0, LIGHT_INTENSITY_MAX),
    "size": (0, LIGHT_SIZE_MAX),
    "shade": LIGHT_SHADES,
    "angle": (1, 180),
    "fade": (0, 90),
    "width": (0, 10),
}
LIGHT_ATTRS = ("light", *("light_" + k for k in Light._fields))
OBJ_RESERVED = {"id", "class", "x", "y", "rot", "scale", "flip", "variant", "desc", "link", *SHADOW_ATTRS, *LIGHT_ATTRS}
# Template for a new map (`mapmaker new`, and New map… in the GUI).
NEW_MAP = """<map version="1" name="{name}" width="{width:g}" height="{height:g}" ppc="{ppc}">
  <include src="{include}"/>
  <base>
    <background color="#1b1b1b"/>
  </base>
  <layer id="objects" name="Objects"/>
</map>
"""


# ---------- parsing with line numbers ----------


def parse_xml(text: str | bytes):
    """Parse keeping comments; returns (root, {element: line})."""
    tb = ET.TreeBuilder(insert_comments=True)
    lines = {}
    p = expat.ParserCreate()

    def start(tag, attrs):
        lines[tb.start(tag, attrs)] = p.CurrentLineNumber

    p.StartElementHandler = start
    p.EndElementHandler = tb.end
    p.CharacterDataHandler = tb.data
    p.CommentHandler = tb.comment
    try:
        p.Parse(text, True)
    except expat.ExpatError as e:
        raise ValueError(f"line {e.lineno}: XML syntax error: {expat.ErrorString(e.code)}") from None
    return tb.close(), lines


def canonical(text: str | bytes) -> str:
    """Re-indent one element per line so diffs stay clean and agents get short lines. Raises ValueError."""
    root, _ = parse_xml(text)
    _strip_ws(root)
    ET.indent(root, space="  ")
    return ET.tostring(root, encoding="unicode") + "\n"


def _strip_ws(el):
    for c in el:
        if c.tail is not None and not c.tail.strip():
            c.tail = None
        _strip_ws(c)
    if len(el) and el.text is not None and not el.text.strip():
        el.text = None


def write_atomic(path: Path, text: str):
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def file_hash(path: Path) -> str:
    return hashlib.sha1(path.read_bytes()).hexdigest()


# ---------- model ----------


@dataclass
class Report:
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


@dataclass
class Material:
    id: str
    src: Path | None  # None when the file is missing (reported by check)
    tile: str  # "1d" | "2d"
    size: float | None  # 2d: cells per tile edge; 1d: tile length in cells (None = keep aspect)
    thickness: float
    desc: str
    file: Path
    surface: str | None = None  # default surface when this 1d material is used as a wall


# What a <style> may set, per kind of shape: only materials ('' = none, where the shape allows it).
STYLE_ATTRS = {
    "room": ("floor", "wall", "surface"),
    "hole": ("wall", "surface"),
    "area": ("material", "surface"),
    "line": ("material", "surface"),
}


@dataclass
class Style:
    """A preset for new and restyled shapes: applying it sets these materials and removes the kind's others."""

    kind: str  # a STYLE_ATTRS key
    attrs: dict[str, str]
    id: str
    desc: str
    file: Path
    where: str  # file:line, for messages
    n: int  # its position among the file's <styles>/<style> elements (the GUI edits it by that)


@dataclass
class Sprite:
    x: float
    y: float
    w: float
    h: float
    variants: list[Path]


@dataclass
class Klass:
    id: str
    extends: str
    desc: str
    sprites: list[Sprite]
    props: dict
    blocks_movement: bool
    blocks_sight: bool
    shadow: bool
    shadow_style: dict  # SHADOW_DEFAULTS, overridden by the class's own attributes
    light: Light | None  # the <light> child
    file: Path
    chain: list[str] = field(default_factory=list)
    manipulators: list[str] = field(default_factory=list)


@dataclass
class Edge:
    """Overrides for one edge (point i -> i+1) of a room, hole, area or line. None = inherit from the element."""

    smooth: bool | None = None
    wall: str | None = None  # room/hole; "" = no wall on this edge
    surface: str | None = None  # room/hole/area: the edge strip; line: its side strips on this segment; "" = none
    material: str | None = None  # line
    desc: str = ""
    ao_side: str | None = None  # room/hole: see AO_SIDES


# which side of a room/hole outline its walls cast ambient occlusion on ("none": no AO from them)
AO_SIDES = ("both", "outside", "inside", "none")
LINE_AO_SIDES = ("both", "left", "right", "none")  # the same for a blocks_sight line, by direction of travel


# attributes an <edge> may carry, per parent element
EDGE_ATTRS = {
    "room": {"wall", "surface"},
    "hole": {"wall", "surface"},
    "area": {"surface"},
    "line": {"material", "surface"},
}


@dataclass
class Room:
    idx: int
    id: str
    floor: str | None
    wall: str | None  # None = no wall material: drawn as a thin line
    points: list[tuple[float, float]]
    flip: bool
    desc: str
    surface: str | None = None  # None = the wall material's default, "" = none
    edges: set[int] | None = None  # edges that get the surface (edge i: point i -> i+1); None = all
    smooth: bool = False  # a Catmull-Rom curve through the points (render.shape)
    holes: list[Hole] = field(default_factory=list)
    merge: str | None = None  # rooms sharing a merge group get walls only on the outline of their union
    blend: float = 0.0  # merged rooms: fade this floor into the group's earlier rooms over this many cells
    edge_props: dict[int, Edge] = field(default_factory=dict)
    ambient: float = 1.0  # light level away from lights on this floor (the map's unless set)
    ambient_color: str = "#ffffff"  # colour of that ambient light (the map's unless set)
    ao_side: str = "both"


@dataclass
class Hole:
    """A pillar (walled) or abyss (wall="") cut out of its room's floor. Duck-types as a Room for wall drawing."""

    idx: int
    id: str
    wall: str | None  # the room's wall unless set; "" = no wall (abyss)
    points: list[tuple[float, float]]
    desc: str
    surface: str | None = None
    edges: set[int] | None = None
    smooth: bool = False
    flip: bool = True  # walls face out of the hole, into the room
    ao_side: str = "both"
    ambient: float | None = None  # light level of the hole's area (and what lies over it); None = the room's
    edge_props: dict[int, Edge] = field(default_factory=dict)


@dataclass
class Door:
    idx: int
    kind: str
    a: tuple[float, float]
    b: tuple[float, float]
    desc: str


@dataclass
class Area:
    idx: int
    material: str
    points: list[tuple[float, float]]
    surface: str | None = None  # 1d material along the edges, just outside the polygon
    edges: set[int] | None = None
    blend: float = 0.0  # width of the soft edge, in cells; 0 = hard edge
    smooth: bool = False
    edge_props: dict[int, Edge] = field(default_factory=dict)


@dataclass
class Line:
    idx: int
    material: str
    points: list[tuple[float, ...]]  # (x, y), or (x, y, w): the band's width at that point
    flip: bool
    width: float | None = None  # band width; None = the material's thickness (the image is stretched across)
    surface: str | None = None  # 1d material along the band's sides, inside the band
    edges: set[int] | None = None  # 0 = left side, 1 = right side (of travel); None = both
    smooth: bool = False
    fade: bool = False  # the two end caps fade out softly instead of ending square
    edge_props: dict[int, Edge] = field(default_factory=dict)
    blocks_sight: bool = False  # the centre line casts shadows and exports as line of sight (a curtain)
    ao_side: str = "both"  # see LINE_AO_SIDES
    ambient: float | None = None  # light level over the whole band, whatever lies beneath; None = what lies beneath


@dataclass
class Obj:
    idx: int
    cls: str
    x: float
    y: float
    rot: float
    scale: float
    flip: bool
    variant: int | None
    desc: str
    params: dict
    shadow: dict = field(default_factory=dict)  # only the shadow attributes this instance sets
    light: dict = field(default_factory=dict)  # only the light attributes this instance sets (LIGHT_ATTRS)


@dataclass
class Label:
    idx: int
    x: float
    y: float
    text: str
    size: float


@dataclass
class Layer:
    idx: int
    id: str
    name: str
    visible: bool
    locked: bool
    gm: bool
    items: list
    light_visible: bool = True  # objects on the layer emit light; defaults to `visible`


@dataclass
class Map:
    path: Path
    name: str = ""
    width: float = 20
    height: float = 15
    ppc: int = 70  # Roll20 assumes 70 px per cell
    background_color: str = "#000000"
    ambient: float = 1.0  # light level of unlit areas; 1 = no lighting pass
    background_material: str | None = None
    background_lit: bool = False  # the background is ground (a yard, a street): light falls on it
    ao: float = 0.0  # ambient occlusion strength; 0 = off
    shadow_soft: float = 0.01  # shadow edge blur sigma (cells): hides the steps between light samples
    bounce: float = 0.3  # one-bounce fill light strength inside shadows, relative to the direct light
    bounce_points: int = 16  # wall points that act as secondary lights (GUI preview)
    bounce_reach: float = 0.6  # their reach, as a fraction of the light's radius
    light_samples: int = 3  # points spread over that disc, each casting its own shadows (GUI preview)
    export_bounce_points: int = 32  # bounce_points in exported images
    export_light_samples: int = 10  # light_samples in exported images
    background_ambient: float = 1.0  # light level outside the rooms (the map's unless set)
    ambient_color: str = "#ffffff"  # colour of the ambient light in rooms (lava: orange); rooms may override it
    background_ambient_color: str = "#ffffff"  # ... and outside the rooms (moonlight: blue); not the rooms' default
    materials: dict[str, Material] = field(default_factory=dict)
    classes: dict[str, Klass] = field(default_factory=dict)
    styles: list[Style] = field(default_factory=list)  # in file order: the library's, then the map's
    rooms: list[Room] = field(default_factory=list)
    doors: list[Door] = field(default_factory=list)
    layers: list[Layer] = field(default_factory=list)
    includes: list[Path] = field(default_factory=list)

    @property
    def dark(self) -> bool:
        """Is any part below full light or tinted (then the lighting pass runs)?"""
        tints = {self.ambient_color, self.background_ambient_color, *(r.ambient_color for r in self.rooms)}
        return tints != {"#ffffff"} or (
            min(
                self.ambient,
                self.background_ambient,
                *(r.ambient for r in self.rooms),
                *(h.ambient for r in self.rooms for h in r.holes if h.ambient is not None and len(h.points) >= 3),
                *(  # as lighting.ambient_regions: only what is drawn
                    i.ambient
                    for lay in self.layers
                    if lay.visible
                    for i in lay.items
                    if isinstance(i, Line) and i.ambient is not None and len(i.points) >= 2
                ),
            )
            < 1
        )

    @property
    def root_dir(self) -> Path:
        return self.path.parent


# ---------- loading ----------


class _Ctx:
    def __init__(self, path: Path, lines, report: Report):
        self.path, self.lines, self.r = path, lines, report
        self.root = path.parent  # the project folder; libraries use their map's folder

    def where(self, el):
        return f"{self.path.name}:{self.lines.get(el, '?')} <{el.tag}>"

    def err(self, el, msg):
        self.r.errors.append(f"{self.where(el)}: {msg}")

    def warn(self, el, msg):
        self.r.warnings.append(f"{self.where(el)}: {msg}")

    def num(self, el, attr, default=None):
        v = el.get(attr)
        if v is None:
            if default is None:
                self.err(el, f"missing attribute '{attr}'")
                return 0.0
            return default
        try:
            return float(v)
        except ValueError:
            self.err(el, f"'{attr}' must be a number, got {v!r}")
            return default if default is not None else 0.0

    def bool(self, el, attr, default=False):
        v = el.get(attr)
        if v is None:
            return default
        if v in ("true", "false"):
            return v == "true"
        self.err(el, f"'{attr}' must be true or false, got {v!r}")
        return default

    def shadow(self, el) -> dict:
        """The shadow attributes `el` sets (`shadow` bool, the numbers range-checked)."""
        out = {}
        if "shadow" in el.attrib:
            out["shadow"] = self.bool(el, "shadow")
        for a, default in SHADOW_DEFAULTS.items():
            if a not in el.attrib:
                continue
            v = self.num(el, a, default)
            top = SHADOW_MAX.get(a, math.inf)
            if not math.isfinite(v) or (a != "shadow_angle" and not 0 <= v <= top):
                self.err(
                    el,
                    f"'{a}' must be {f'between 0 and {top:g}' if top < math.inf else 'a non-negative number'}, got {el.get(a)!r}",
                )
                v = default
            out[a] = v
        return out

    def light(self, el, names=Light._fields) -> dict:
        """The light values `el` sets, keyed as Light's fields (`names` = their attribute names), checked."""
        out = {}
        for key, a in zip(Light._fields, names):
            if a not in el.attrib:
                continue
            v, rng = el.get(a), LIGHT_RANGES.get(key)
            if key == "color":
                ok = re.fullmatch(r"#[0-9a-fA-F]{6}", v)
                msg = "a colour like #ffd9a0"
            elif key == "shade":
                ok, msg = v in LIGHT_SHADES, f"one of {', '.join(LIGHT_SHADES)}"
            elif key == "over":
                ok, msg, v = v in ("true", "false"), "true or false", v == "true"
            else:
                v = self.num(el, a, 1.0)
                ok = math.isfinite(v) and (0 < v if key == "radius" else not rng or rng[0] <= v <= rng[1])
                msg = (
                    "a positive number"
                    if key == "radius"
                    else f"between {rng[0]:g} and {rng[1]:g}" if rng else "a number"
                )
            if ok:
                out[key] = v
            else:
                self.err(el, f"'{a}' must be {msg}, got {el.get(a)!r}")
        return out

    def point(self, el, attr):
        pts = self.points(el, attr, minimum=1)
        return pts[0] if pts else (0.0, 0.0)

    def points(self, el, attr="points", minimum=2, widths=False) -> list[Any]:
        """(x, y) tuples; widths=True (lines): a point may carry a third value, its band width."""
        raw = el.get(attr)
        if raw is None:
            self.err(el, f"missing attribute '{attr}'")
            return []
        try:
            pts = [tuple(float(c) for c in p.split(",")) for p in raw.split()]
            if any(not 2 <= len(p) <= (3 if widths else 2) for p in pts):
                raise ValueError
        except ValueError:
            self.err(el, f"'{attr}' must look like 'x,y{',width' if widths else ''} x,y ...', got {raw!r}")
            return []
        if any(len(p) == 3 and not 0 <= p[2] < float("inf") for p in pts):  # also rejects nan
            self.err(el, f"point widths in '{attr}' must be non-negative numbers, got {raw!r}")
            return []
        if len(pts) < minimum:
            self.err(el, f"'{attr}' needs at least {minimum} points")
        return pts

    def src(self, el, attr="src"):
        raw = el.get(attr)
        if not raw:
            self.err(el, f"missing attribute '{attr}'")
            return None
        p = (self.path.parent / raw).resolve()
        if not p.is_relative_to(self.root.resolve()):
            self.err(el, f"'{raw}' points outside the project folder")
            return None
        if not p.is_file():
            self.err(el, f"file not found: {raw}")
            return None
        return p


def _element_index(root):
    """Document-order index over elements (comments excluded); matches the browser's getElementsByTagName('*')."""
    return {el: i for i, el in enumerate(e for e in root.iter() if isinstance(e.tag, str))}


def _parse_defs(root, ctx: _Ctx, m: Map):
    seen = set()
    nstyle = -1
    for sec in root:
        if sec.tag == "materials":
            for el in sec:
                if not isinstance(el.tag, str):
                    continue
                if el.tag != "material":
                    ctx.warn(el, "unknown element, ignored")
                    continue
                mid = el.get("id")
                if not mid:
                    ctx.err(el, "missing attribute 'id'")
                    continue
                if ("m", mid) in seen:
                    ctx.err(el, f"duplicate material id '{mid}'")
                seen.add(("m", mid))
                tile = el.get("tile", "2d")
                if tile not in ("1d", "2d"):
                    ctx.err(el, f"'tile' must be 1d or 2d, got {tile!r}")
                src = ctx.src(el)
                size = ctx.num(el, "size", -1.0)
                m.materials[mid] = Material(
                    mid,
                    src,
                    tile,
                    None if size <= 0 else size,
                    ctx.num(el, "thickness", 0.25),
                    el.get("desc", ""),
                    ctx.path,
                    el.get("surface") or None,
                )
        elif sec.tag == "styles":
            for el in sec:
                if not isinstance(el.tag, str):
                    continue
                if el.tag != "style":
                    ctx.warn(el, "unknown element, ignored")
                    continue
                nstyle += 1
                kind = el.get("kind")
                if kind not in STYLE_ATTRS:
                    ctx.err(el, f"'kind' must be one of {', '.join(STYLE_ATTRS)}, got {kind!r}")
                    continue
                attrs = {a: v for a, v in el.attrib.items() if a not in ("kind", "id", "desc")}
                bad = sorted(set(attrs) - set(STYLE_ATTRS[kind]))
                if bad:
                    ctx.err(
                        el,
                        f"attribute(s) {bad} not allowed on a {kind} style (it sets only {', '.join(STYLE_ATTRS[kind])})",
                    )
                if kind in ("area", "line") and not attrs.get("material"):
                    ctx.err(el, f"a {kind} style needs a material")
                if attrs.get("floor") == "" or (kind == "room" and attrs.get("wall") == ""):
                    ctx.err(el, "floor and a room's wall can't be empty: leave the attribute out instead")
                sid = el.get("id", "")
                if sid and ("s", sid) in seen:
                    ctx.err(el, f"duplicate style id '{sid}'")
                seen.add(("s", sid))
                m.styles.append(
                    Style(
                        kind,
                        {a: v for a, v in attrs.items() if a not in bad},
                        sid,
                        el.get("desc", ""),
                        ctx.path,
                        ctx.where(el),
                        nstyle,
                    )
                )
        elif sec.tag == "classes":
            for el in sec:
                if not isinstance(el.tag, str):
                    continue
                if el.tag != "class":
                    ctx.warn(el, "unknown element, ignored")
                    continue
                k = _parse_class(el, ctx)
                if k:
                    if ("c", k.id) in seen:
                        ctx.err(el, f"duplicate class id '{k.id}'")
                    seen.add(("c", k.id))
                    m.classes[k.id] = k


def _parse_class(el, ctx: _Ctx):
    cid = el.get("id")
    if not cid:
        ctx.err(el, "missing attribute 'id'")
        return None
    ext = el.get("extends", "object")
    if ext in FUTURE_BASES:
        ctx.err(el, f"extends='{ext}' is not supported yet")
    if not el.get("desc"):
        ctx.warn(el, f"class '{cid}' has no desc; agents use it to pick the right class and orientation")
    sprites, props, light = [], {}, None
    for c in el:
        if not isinstance(c.tag, str):
            continue
        if "if" in c.attrib:
            ctx.err(c, "conditional parts (if=...) are not supported yet")
        if c.tag == "sprite":
            w, h = ctx.num(c, "w", 1.0), ctx.num(c, "h", 1.0)
            variants = [ctx.src(v) for v in c if v.tag == "variant"]
            if c.get("src"):  # shorthand: single variant
                variants.insert(0, ctx.src(c))
            if not variants:
                ctx.err(c, "sprite needs a src or at least one <variant src=...>")
            sprites.append(Sprite(ctx.num(c, "x", -w / 2), ctx.num(c, "y", -h / 2), w, h, [v for v in variants if v]))
        elif c.tag == "prop":
            if not c.get("key"):
                ctx.err(c, "missing attribute 'key'")
            props[c.get("key", "")] = (c.text or "").strip()
        elif c.tag == "light":
            if "radius" not in c.attrib:
                ctx.err(c, "missing attribute 'radius'")
            lv = ctx.light(c)
            light = Light(**lv) if "radius" in lv else None
        elif c.tag in ("param", "area", "line"):
            ctx.err(c, f"<{c.tag}> inside a class is not supported yet")
        else:
            ctx.warn(c, "unknown element, ignored")
    bm = ctx.bool(el, "blocks_movement")
    sh = ctx.shadow(el)
    return Klass(
        cid,
        ext,
        el.get("desc", ""),
        sprites,
        props,
        bm,
        ctx.bool(el, "blocks_sight"),
        sh.get("shadow", bm),
        {a: sh.get(a, d) for a, d in SHADOW_DEFAULTS.items()},
        light,
        ctx.path,
    )


def obj_light(ctx, c, k) -> dict:
    """An <obj>'s light overrides, checked: `light` is a bool; light="true" needs a class with a <light>."""
    out = ctx.light(c, LIGHT_ATTRS[1:])
    out = {"light_" + a: v for a, v in out.items()}
    if "light" in c.attrib:
        out["light"] = ctx.bool(c, "light")
        if out["light"] and k and not k.light:
            ctx.err(c, f"light=\"true\": class '{k.id}' has no <light> to turn on; add one to the class")
    return out


def effective_light(m: Map, o: Obj) -> Light | None:
    """An object's light: the class's <light>, each value overridden by the instance's light_* attributes; None if
    the class has none or the instance says light="false"."""
    k = m.classes.get(o.cls)
    if not k or not k.light or o.light.get("light") is False:
        return None
    return k.light._replace(**{a[6:]: v for a, v in o.light.items() if a != "light"})


def _resolve_classes(m: Map, r: Report):
    # MVP: only built-in bases; user-class chains arrive with composite classes.
    for k in m.classes.values():
        chain, b = [], k.extends
        while b in BASES:
            chain.append(b)
            b = BASES[b]["extends"]
        if k.extends not in BASES and k.extends not in FUTURE_BASES:
            r.errors.append(f"{k.file.name}: class '{k.id}' extends unknown base '{k.extends}'")
        k.chain = chain
        k.manipulators = [mp for base in reversed(chain) for mp in BASES[base]["manipulators"]]


def load(path: str | Path, text: str | None = None) -> tuple[Map, Report]:
    """Load the map at `path`; `text` instead of its contents (a preview map that lives at no path)."""
    path = Path(path).resolve()
    r = Report()
    m = Map(path)
    try:
        root, lines = parse_xml(path.read_bytes() if text is None else text)
    except (OSError, ValueError) as e:
        r.errors.append(f"{path.name}: {e}")
        return m, r
    ctx = _Ctx(path, lines, r)
    if root.tag != "map":
        ctx.err(root, "root element must be <map>")
        return m, r
    if root.get("version") != VERSION:
        ctx.err(root, f"version must be '{VERSION}' (got {root.get('version')!r})")
    m.name = root.get("name", path.stem)
    m.width, m.height = ctx.num(root, "width", 20.0), ctx.num(root, "height", 15.0)
    m.ppc = int(ctx.num(root, "ppc", 70.0))

    def ambient(el, default):
        v = ctx.num(el, "ambient", default)
        if not 0 <= v <= 1:
            ctx.err(el, f"'ambient' must be between 0 and 1, got {el.get('ambient')!r}")
            return default
        return v

    def ambient_color(el, default):
        v = el.get("ambient_color")
        if v is None:
            return default
        if not re.fullmatch(r"#[0-9a-fA-F]{6}", v):
            ctx.err(el, f"'ambient_color' must be a colour like #8090ff, got {v!r}")
            return default
        return v.lower()

    m.ambient = ambient(root, 1.0)
    m.ambient_color = ambient_color(root, "#ffffff")
    for a, lo, hi in [
        ("ao", 0, 1),
        ("shadow_soft", 0, 0.05),
        ("bounce", 0, 1),
        ("bounce_points", 0, 16),
        ("bounce_reach", 0, 1),
        ("light_samples", 1, 5),
        ("export_bounce_points", 0, 64),
        ("export_light_samples", 1, 16),
    ]:
        v = ctx.num(root, a, getattr(m, a))
        if lo <= v <= hi:
            setattr(m, a, type(getattr(m, a))(v))
        else:
            ctx.err(root, f"'{a}' must be between {lo} and {hi}, got {root.get(a)!r}")
    m.background_ambient = m.ambient  # no <background>: the map's
    idx = _element_index(root)

    # includes first, so local definitions override library ones
    for inc in root.findall("include"):
        p = ctx.src(inc)
        if not p:
            continue
        m.includes.append(p)
        try:
            lroot, llines = parse_xml(p.read_bytes())
        except ValueError as e:
            r.errors.append(f"{p.name}: {e}")
            continue
        lctx = _Ctx(p, llines, r)
        lctx.root = path.parent
        if lroot.tag != "library":
            lctx.err(lroot, "root element of an included file must be <library>")
            continue
        _parse_defs(lroot, lctx, m)
    _parse_defs(root, ctx, m)
    _resolve_classes(m, r)
    for mt in m.materials.values():
        sm = m.materials.get(mt.surface) if mt.surface else None
        if mt.surface and not sm:
            r.errors.append(f"material '{mt.id}': unknown surface material '{mt.surface}'")
    for st in m.styles:  # a stale style (its material renamed or deleted) still works for the rest: warn only
        for a, v in st.attrs.items():
            if v and v not in m.materials:
                r.warnings.append(f"{st.where}: unknown material '{v}' in {a}")

    ids = {}
    link_ids = {}  # target map path -> set of its element ids (None if unreadable)

    def claim(el):
        i = el.get("id")
        if i:
            if i in ids:
                ctx.err(el, f"duplicate id '{i}' (also used on line {ids[i]})")
            ids[i] = lines.get(el)
        if el.get("link") is not None:
            check_link(el)

    def check_link(el):
        """link="other.map.xml" or "other.map.xml#id": the file must be a map, the id must exist in it."""
        raw = el.get("link")
        file, _, tid = raw.partition("#")
        if not file.endswith(".map.xml"):
            return ctx.err(el, f"'link' must name a .map.xml file (optionally #id), got {raw!r}")
        p = (path.parent / file).resolve()
        if not p.is_file():
            return ctx.err(el, f"link target not found: {file}")
        if p not in link_ids:
            try:
                troot, _ = parse_xml(p.read_bytes())
                link_ids[p] = {e.get("id") for e in troot.iter() if isinstance(e.tag, str) and e.get("id")}
            except (OSError, ValueError):
                link_ids[p] = None
        if link_ids[p] is None:
            ctx.err(el, f"link target {file} can't be read (fix it first)")
        elif tid and tid not in link_ids[p]:
            ctx.err(el, f"no element with id '{tid}' in {file}")

    def need_mat(el, attr, optional=False):
        """A material reference. Any material fits any use: `tile` only says how its image was made."""
        mid = el.get(attr)
        if mid is None:
            if not optional:
                ctx.err(el, f"missing attribute '{attr}'")
            return mid
        mat = m.materials.get(mid)
        if not mat:
            ctx.err(el, f"unknown material '{mid}'")
        return mid

    def edges(el, sides=False):
        raw = el.get("edges")
        if raw is None:
            return None
        n = 2 if sides else len(el.get("points", "").split())
        try:
            out = {int(v) for v in raw.replace(",", " ").split()}
        except ValueError:
            out = None
        if out is None or any(not 0 <= i < n for i in out):
            what = (
                "0 (left side) and/or 1 (right side)"
                if sides
                else f"edge numbers 0..{n - 1} (edge i runs from point i to i+1)"
            )
            ctx.err(el, f"'edges' must list {what}, got {raw!r}")
            return None
        return out

    def surface(el):
        return need_mat(el, "surface", True) if el.get("surface") else el.get("surface")

    def ao_side(el, allowed=AO_SIDES):
        v = el.get("ao_side", "both")
        if v not in allowed:
            ctx.err(el, f"'ao_side' must be one of {', '.join(allowed)}, got {v!r}")
            return "both"
        return v

    def blend(el):
        v = ctx.num(el, "blend", 0.0)
        if not 0 <= v < float("inf"):  # also rejects nan
            ctx.err(el, f"'blend' must be a non-negative number, got {el.get('blend')!r}")
            return 0.0
        return v

    def edge_children(el, others=()):
        """The <edge i=...> children of a room, hole, area or line -> {i: Edge}. Children named in `others` are
        left to the caller; anything else is warned about."""
        out = {}
        n = len(el.get("points", "").split()) - (el.tag == "line")
        for e in el:
            if not isinstance(e.tag, str) or e.tag in others:
                continue
            if e.tag != "edge":
                ctx.warn(e, "unknown element, ignored")
                continue
            claim(e)
            extra = set(e.attrib) - {"i", "smooth", "desc", "id", "ao_side"} - EDGE_ATTRS[el.tag]
            if extra:
                ctx.err(e, f"attribute(s) {sorted(extra)} not allowed on an <edge> of a <{el.tag}>")
            try:
                i = int(e.get("i", ""))
            except ValueError:
                ctx.err(e, f"'i' must be an edge number 0..{n - 1}, got {e.get('i')!r}")
                continue
            if not 0 <= i < n:
                ctx.err(e, f"'i' must be an edge number 0..{n - 1} (edge i runs from point i to i+1), got {i}")
                continue
            if i in out:
                ctx.err(e, f'duplicate <edge i="{i}">')
            if "ao_side" in e.attrib and el.tag not in ("room", "hole", "line"):
                ctx.err(e, f"attribute(s) ['ao_side'] not allowed on an <edge> of a <{el.tag}>")
            mats = {a: (need_mat(e, a) if e.get(a) else "") for a in EDGE_ATTRS[el.tag] if a in e.attrib}
            out[i] = Edge(
                ctx.bool(e, "smooth") if "smooth" in e.attrib else None,
                mats.get("wall"),
                mats.get("surface"),
                mats.get("material") or None,  # a line edge always has a material
                e.get("desc", ""),
                ao_side(e, LINE_AO_SIDES if el.tag == "line" else AO_SIDES) if "ao_side" in e.attrib else None,
            )
        return out

    door_els = []
    for el in root:
        if not isinstance(el.tag, str) or el.tag in ("include", "materials", "classes", "styles"):
            continue
        if el.tag == "base":
            for c in el:
                if not isinstance(c.tag, str):
                    continue
                claim(c)
                if c.tag == "background":
                    m.background_color = c.get("color", "#000000")
                    m.background_material = need_mat(c, "material", optional=True)
                    m.background_lit = ctx.bool(c, "lit")
                    m.background_ambient = ambient(c, m.ambient)
                    m.background_ambient_color = ambient_color(c, "#ffffff")
                elif c.tag == "room":
                    room = Room(
                        idx[c],
                        c.get("id", ""),
                        need_mat(c, "floor", True),
                        need_mat(c, "wall", True),
                        ctx.points(c, minimum=3),
                        ctx.bool(c, "flip"),
                        c.get("desc", ""),
                        surface(c),
                        edges(c),
                        ctx.bool(c, "smooth"),
                        merge=c.get("merge") or None,
                        blend=blend(c),
                        ambient=ambient(c, m.ambient),
                        ambient_color=ambient_color(c, m.ambient_color),
                        ao_side=ao_side(c),
                    )
                    if room.blend and not room.merge:
                        ctx.err(c, "'blend' on a room needs merge= (it fades into the merged rooms beneath it)")
                    m.rooms.append(room)
                    room.edge_props = edge_children(c, others=("hole",))
                    for h in c:
                        if not isinstance(h.tag, str) or h.tag != "hole":
                            continue
                        claim(h)
                        own_wall = h.get("wall") is not None
                        hole = Hole(
                            idx[h],
                            h.get("id", ""),
                            (need_mat(h, "wall") if h.get("wall") else "") if own_wall else room.wall,
                            ctx.points(h, minimum=3),
                            h.get("desc", ""),
                            # an inherited wall keeps the room's surface override too
                            surface(h) if "surface" in h.attrib else None if own_wall else room.surface,
                            edges(h),
                            ctx.bool(h, "smooth"),
                            edge_props=edge_children(h),
                            ao_side=ao_side(h),
                            ambient=ambient(h, room.ambient) if "ambient" in h.attrib else None,
                        )
                        # shortcut: tests the raw room polygon, not its smooth curve; upgrade if curved caves misfire
                        if (
                            len(room.points) >= 3
                            and len(hole.points) >= 3
                            and not geometry.polygon(room.points).covers(geometry.polygon(hole.points))
                        ):
                            ctx.err(h, "the hole must lie inside its room")
                        room.holes.append(hole)
                elif c.tag == "door":
                    kind = c.get("kind", "door")
                    if kind not in ("door", "opening"):
                        ctx.err(c, f"'kind' must be door or opening, got {kind!r}")
                    m.doors.append(Door(idx[c], kind, ctx.point(c, "from"), ctx.point(c, "to"), c.get("desc", "")))
                    door_els.append(c)
                else:
                    ctx.warn(c, "unknown element, ignored")
        elif el.tag == "layer":
            claim(el)
            visible = ctx.bool(el, "visible", True)
            lay = Layer(
                idx[el],
                el.get("id", ""),
                el.get("name", el.get("id", "")),
                visible,
                ctx.bool(el, "locked"),
                ctx.bool(el, "gm"),
                [],
                ctx.bool(el, "light_visible", visible),
            )
            for c in el:
                if not isinstance(c.tag, str):
                    continue
                claim(c)
                if c.tag == "area":
                    lay.items.append(
                        Area(
                            idx[c],
                            need_mat(c, "material") or "",
                            ctx.points(c, minimum=3),
                            surface(c) or None,
                            edges(c),
                            blend(c),
                            ctx.bool(c, "smooth"),
                            edge_children(c),
                        )
                    )
                elif c.tag == "line":
                    if "ao_side" in c.attrib and not ctx.bool(c, "blocks_sight"):
                        ctx.warn(c, "'ao_side' has no effect without blocks_sight=\"true\"")
                    width = ctx.num(c, "width", 0.0) or None
                    if width is not None and width < 0:
                        ctx.err(c, f"'width' must be positive, got {c.get('width')!r}")
                        width = None
                    lay.items.append(
                        Line(
                            idx[c],
                            need_mat(c, "material") or "",
                            ctx.points(c, minimum=2, widths=True),
                            ctx.bool(c, "flip"),
                            width,
                            surface(c) or None,
                            edges(c, sides=True),
                            ctx.bool(c, "smooth"),
                            ctx.bool(c, "fade"),
                            edge_children(c),
                            ctx.bool(c, "blocks_sight"),
                            ao_side(c, LINE_AO_SIDES),
                            ambient(c, 1.0) if "ambient" in c.attrib else None,
                        )
                    )
                elif c.tag == "obj":
                    cid = c.get("class", "")
                    k = m.classes.get(cid)
                    if not k:
                        ctx.err(c, f"unknown class '{cid}'")
                    params = {a: v for a, v in c.attrib.items() if a not in OBJ_RESERVED}
                    if params:
                        ctx.err(c, f"unknown attribute(s) {sorted(params)}; class parameters are not supported yet")
                    variant = c.get("variant")
                    if variant is not None:
                        variant = int(ctx.num(c, "variant"))
                        n = len(k.sprites[0].variants) if k and k.sprites else 0
                        if not 0 <= variant < max(n, 1):
                            ctx.err(c, f"variant {variant} out of range (class has {n})")
                    lay.items.append(
                        Obj(
                            idx[c],
                            cid,
                            ctx.num(c, "x"),
                            ctx.num(c, "y"),
                            ctx.num(c, "rot", 0.0),
                            ctx.num(c, "scale", 1.0),
                            ctx.bool(c, "flip"),
                            variant,
                            c.get("desc", ""),
                            params,
                            ctx.shadow(c),
                            obj_light(ctx, c, k),
                        )
                    )
                elif c.tag == "label":
                    lay.items.append(
                        Label(idx[c], ctx.num(c, "x"), ctx.num(c, "y"), c.get("text", ""), ctx.num(c, "size", 0.5))
                    )
                else:
                    ctx.warn(c, "unknown element, ignored")
            m.layers.append(lay)
        else:
            ctx.warn(el, "unknown element, ignored")
    for c, d in zip(door_els, m.doors):
        for rm in m.rooms + [h for r in m.rooms for h in r.holes]:
            i = _on_edge(d, rm.points)
            if i is not None and curved(rm)[i]:
                ctx.err(c, 'a door must lie on a straight edge; make that edge straight (<edge smooth="false">)')
                break
    return m, r


def _on_edge(d: Door, pts) -> int | None:
    """The edge of the polygon that both door ends lie on, or None."""

    def on(p, a, b):
        dx, dy = b[0] - a[0], b[1] - a[1]
        ln = math.hypot(dx, dy)
        t = ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / ln if ln else -1
        return ln and abs((p[0] - a[0]) * dy - (p[1] - a[1]) * dx) / ln < 1e-3 and -1e-3 <= t <= ln + 1e-3

    return next((i for i, (a, b) in enumerate(zip(pts, pts[1:] + pts[:1])) if on(d.a, a, b) and on(d.b, a, b)), None)


def curved(el) -> list[bool]:
    """Per edge of a room, hole, area or line: is it drawn as a curve (its <edge smooth>, else the element's)."""
    n = len(el.points) - isinstance(el, Line)
    return [el.smooth if (e := el.edge_props.get(i)) is None or e.smooth is None else e.smooth for i in range(n)]


def edge_wall(el: Room | Hole, i: int) -> str | None:
    """The wall material of edge i: its <edge wall>, else the element's (\"\" = no wall, None = a thin line)."""
    e = el.edge_props.get(i)
    return el.wall if e is None or e.wall is None else e.wall


def edge_ao_side(el: Room | Hole | Line, i: int) -> str:
    """Which side of its outline edge i casts ambient occlusion on: its <edge ao_side>, else the element's."""
    e = el.edge_props.get(i)
    return el.ao_side if e is None or e.ao_side is None else e.ao_side


def edge_surface(m: Map, el: Room | Hole | Area, i: int) -> str | None:
    """The surface material on edge i, or None: its <edge surface>, else the element's surface if `edges` has i."""
    e = el.edge_props.get(i)
    if e is not None and e.surface is not None:
        return e.surface or None
    if el.edges is not None and i not in el.edges:
        return None
    if isinstance(el, Area):
        return el.surface
    if el.surface is not None:
        return el.surface or None
    wall = edge_wall(el, i)
    mat = m.materials.get(wall) if wall else None
    return mat.surface if mat else None


def edge_line_surface(ln: Line, i: int) -> str | None:
    """The side-strip material on segment i of a line: its <edge surface>, else the line's (None = none)."""
    e = ln.edge_props.get(i)
    return ln.surface if e is None or e.surface is None else e.surface or None


def edge_material(ln: Line, i: int) -> str:
    e = ln.edge_props.get(i)
    return e.material if e is not None and e.material else ln.material


def classes_json(m: Map, url) -> dict:
    """Resolved class info for the GUI; `url(path)` turns an asset path into a fetchable URL."""
    rel = lambda p: p.relative_to(m.root_dir).as_posix()
    return {
        "bases": BASES,
        "elements": ELEMENT_MANIPULATORS,
        "classes": {
            k.id: {
                "file": rel(k.file),
                "desc": k.desc,
                "extends": k.extends,
                "chain": k.chain,
                "manipulators": k.manipulators,
                "params": [],
                "props": k.props,
                "blocks_movement": k.blocks_movement,
                "blocks_sight": k.blocks_sight,
                "shadow": k.shadow,
                **k.shadow_style,
                "light": k.light and k.light._asdict(),
                "sprites": [
                    {"x": s.x, "y": s.y, "w": s.w, "h": s.h, "variants": [url(v) for v in s.variants]}
                    for s in k.sprites
                ],
            }
            for k in m.classes.values()
        },
        "styles": [
            {"kind": st.kind, "attrs": st.attrs, "id": st.id, "desc": st.desc, "file": rel(st.file), "n": st.n}
            for st in m.styles
        ],
        "library": rel(m.includes[0] if m.includes else m.path),  # where the GUI writes new styles
        "materials": {
            mt.id: {
                "file": rel(mt.file),
                "tile": mt.tile,
                "src": mt.src and url(mt.src),
                "size": mt.size,
                "thickness": mt.thickness,
                "desc": mt.desc,
                "surface": mt.surface,
            }
            for mt in m.materials.values()
        },
    }
