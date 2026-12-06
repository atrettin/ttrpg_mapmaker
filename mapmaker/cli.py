"""`mapmaker` command line: the interface for both humans and agents."""

from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path

from . import assets
from .model import NEW_MAP, load

STARTER = Path(__file__).parent / "starter"


def _load_ok(path):
    m, r = load(path)
    for w in r.warnings:
        print(f"warning: {w}", file=sys.stderr)
    for e in r.errors:
        print(f"error: {e}", file=sys.stderr)
    return m, r


def cmd_new(a):
    d = Path(a.dir)
    d.mkdir(parents=True, exist_ok=True)
    mp = d / "main.map.xml"
    if mp.exists():
        sys.exit(f"{mp} already exists")
    (d / "assets").mkdir(exist_ok=True)
    if not (d / "library.xml").exists():  # a starter set: a few materials and styles, so the tools draw at once
        shutil.copy(STARTER / "library.xml", d / "library.xml")
        for f in (STARTER / "assets").iterdir():
            if not (d / "assets" / f.name).exists():
                shutil.copy(f, d / "assets" / f.name)
    mp.write_text(
        NEW_MAP.format(name=d.resolve().name, width=30, height=20, ppc=70, include="library.xml"), encoding="utf-8"
    )
    print(mp)


def cmd_check(a):
    _, r = _load_ok(a.map)
    print(f"{len(r.errors)} error(s), {len(r.warnings)} warning(s)")
    return 1 if r.errors else 0


def cmd_render(a):
    from .render import render_png

    m, r = _load_ok(a.map)
    if r.errors and not a.force:
        sys.exit("not rendering: fix the errors above (or pass --force)")
    Path(a.out).write_bytes(render_png(m, grid=a.grid))
    print(a.out)


def cmd_export(a):
    from .export import export_dd2vtt

    m, r = _load_ok(a.map)
    if r.errors and not a.force:
        sys.exit("not exporting: fix the errors above (or pass --force)")
    Path(a.out).write_text(export_dd2vtt(m), encoding="utf-8")
    print(a.out)


def cmd_asset_add(a):
    target = Path(a.map) if a.map else None
    project = Path(a.project) if a.project else (target.parent if target else Path.cwd())
    try:
        new_id = assets.add(
            project,
            Path(a.image),
            a.kind,
            id=a.id,
            seamless=a.seamless,
            trim=a.trim,
            cls=a.cls,
            target=target,
            desc=a.desc,
            width=a.width,
            thickness=a.thickness,
            size=a.size,
        )
    except (ValueError, OSError) as e:
        sys.exit(f"error: {e}")
    print(new_id)


def cmd_serve(a):
    from .server import serve

    serve(Path(a.map), a.port, open_browser=not a.no_browser)


def main(argv=None):
    p = argparse.ArgumentParser(prog="mapmaker", description=__doc__)
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("new", help="scaffold a project folder (library.xml + main.map.xml + assets/)")
    s.add_argument("dir")
    s.set_defaults(fn=cmd_new)

    s = sub.add_parser("check", help="validate a map (exit 1 on errors)")
    s.add_argument("map")
    s.set_defaults(fn=cmd_check)

    s = sub.add_parser("render", help="render a map to PNG")
    s.add_argument("map")
    s.add_argument("-o", "--out", required=True)
    s.add_argument("--grid", action="store_true")
    s.add_argument("--force", action="store_true")
    s.set_defaults(fn=cmd_render)

    s = sub.add_parser("export", help="export a map to Universal VTT (.dd2vtt)")
    s.add_argument("map")
    s.add_argument("-o", "--out", required=True)
    s.add_argument("--force", action="store_true")
    s.set_defaults(fn=cmd_export)

    s = sub.add_parser("serve", help="open the map in the GUI")
    s.add_argument("map")
    s.add_argument("--port", type=int, default=8765)
    s.add_argument("--no-browser", action="store_true")
    s.set_defaults(fn=cmd_serve)

    s = sub.add_parser("asset", help="manage assets")
    asub = s.add_subparsers(dest="asset_cmd", required=True)
    s = asub.add_parser("add", help="import an image as a material (floor/wall/line) or a class (sprite)")
    s.add_argument("image")
    s.add_argument("--kind", required=True, choices=assets.KINDS)
    s.add_argument("--id", help="id for the new material/class (default: from the file name)")
    s.add_argument("--class", dest="cls", help="add the image as another variant of this existing class")
    s.add_argument("--desc", default="", help="description (strongly recommended for classes)")
    s.add_argument("--seamless", choices=("1d", "2d"), help="make the image tile without visible seams")
    s.add_argument("--trim", action="store_true", help="crop transparent borders")
    s.add_argument("--width", type=float, help="sprite width in cells (height follows the aspect ratio)")
    s.add_argument("--thickness", type=float, help="1D material thickness in cells")
    s.add_argument("--size", type=float, help="tile size in cells (2D: edge length, 1D: tile length)")
    s.add_argument("--map", help="register in this map file instead of the project's library.xml")
    s.add_argument("--project", help="project folder (default: the --map's folder, else the current folder)")
    s.set_defaults(fn=cmd_asset_add)

    a = p.parse_args(argv)
    return a.fn(a) or 0


if __name__ == "__main__":
    sys.exit(main())
