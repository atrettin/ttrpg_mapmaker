"""Import images into a project's assets/ and register them as materials or classes."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from pathlib import Path

from PIL import Image, ImageChops

from .model import canonical, parse_xml, write_atomic

LIBRARY_TEMPLATE = "<library>\n  <materials/>\n  <classes/>\n</library>\n"
KINDS = ("floor", "wall", "line", "sprite")


def _tent(n: int) -> list[int]:
    """0 at both ends, 255 in the middle."""
    return [int(255 * (1 - abs(2 * i / max(n - 1, 1) - 1))) for i in range(n)]


def make_seamless(im: Image.Image, axes: str) -> Image.Image:
    """Offset-and-blend, one axis at a time. axes='1d' wraps along x only; '2d' along x and y.

    The half-offset copy wraps cleanly at the borders; its own seam sits in the middle, where the mask
    shows the original. Doing x and y as separate passes keeps the result seamless on both axes.
    """
    im = im.convert("RGBA")
    w, h = im.size
    mx = Image.new("L", (w, 1))
    mx.putdata(_tent(w))
    im = Image.composite(im, ImageChops.offset(im, w // 2, 0), mx.resize((w, h)))
    if axes == "2d":
        my = Image.new("L", (1, h))
        my.putdata(_tent(h))
        im = Image.composite(im, ImageChops.offset(im, 0, h // 2), my.resize((w, h)))
    return im


def _slug(s: str) -> str:
    return re.sub(r"[^a-z0-9_-]+", "_", s.lower()).strip("_") or "asset"


def _section(root, name):
    sec = root.find(name)
    if sec is None:
        sec = ET.SubElement(root, name)
    return sec


def add(
    project: Path,
    image: Path,
    kind: str,
    *,
    id: str | None = None,
    seamless: str | None = None,
    trim: bool = False,
    cls: str | None = None,
    target: Path | None = None,
    desc: str = "",
    width: float | None = None,
    thickness: float | None = None,
    size: float | None = None,
) -> str:
    """Copy `image` into project/assets and register it in `target` (default library.xml). Returns the id."""
    if kind not in KINDS:
        raise ValueError(f"kind must be one of {KINDS}")
    project = Path(project)
    target = Path(target) if target else project / "library.xml"
    if not target.exists():
        if target.name != "library.xml":
            raise ValueError(f"{target} does not exist")
        target.write_text(LIBRARY_TEMPLATE, encoding="utf-8")
    root, _ = parse_xml(target.read_bytes())

    with Image.open(image) as im:
        im.load()
    if trim and im.mode in ("RGBA", "LA", "P"):
        bbox = im.convert("RGBA").getbbox()
        if bbox:
            im = im.crop(bbox)
    if seamless:
        im = make_seamless(im, seamless)

    if cls:  # add a variant to an existing class in the target file
        k = next((c for c in root.iter("class") if c.get("id") == cls), None)
        if k is None:
            raise ValueError(f"class '{cls}' not found in {target.name}")
        sprite = k.find("sprite")
        if sprite is None:
            raise ValueError(f"class '{cls}' has no <sprite>")
        new_id = f"{cls}_{len(sprite.findall('variant')) + 1}"
    else:
        new_id = _slug(id or Path(image).stem)
        taken = {e.get("id") for e in root.iter() if isinstance(e.tag, str)}
        if new_id in taken:
            raise ValueError(f"id '{new_id}' already exists in {target.name}; pass --id")

    assets = project / "assets"
    assets.mkdir(exist_ok=True)
    out, n = assets / f"{new_id}.png", 2
    while out.exists():
        out, n = assets / f"{new_id}_{n}.png", n + 1
    im.save(out)
    rel = out.relative_to(target.parent).as_posix() if out.is_relative_to(target.parent) else out.as_posix()

    if cls:
        ET.SubElement(sprite, "variant", src=rel)
    elif kind == "sprite":
        w = width or 1.0
        attrs = {"id": new_id, "desc": desc}
        k = ET.SubElement(_section(root, "classes"), "class", attrs)
        sp = ET.SubElement(k, "sprite", w=_num(w), h=_num(round(w * im.height / im.width, 3)))
        ET.SubElement(sp, "variant", src=rel)
    else:
        attrs = {"id": new_id, "src": rel, "tile": "2d" if kind == "floor" else "1d"}
        if kind != "floor":
            attrs["thickness"] = _num(thickness or (0.3 if kind == "wall" else 0.15))
        if size:
            attrs["size"] = _num(size)
        if desc:
            attrs["desc"] = desc
        ET.SubElement(_section(root, "materials"), "material", attrs)
    write_atomic(target, canonical(ET.tostring(root, encoding="unicode")))
    return new_id


def _num(v: float) -> str:
    return f"{v:g}"
