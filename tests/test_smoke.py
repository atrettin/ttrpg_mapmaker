import base64
import json
import math
import re
import shutil
from io import BytesIO
from pathlib import Path

import pytest
import shapely
from PIL import Image

from mapmaker import assets, geometry
from mapmaker.export import to_dd2vtt
from mapmaker.lighting import ambient_regions
from mapmaker.model import Line, canonical, load
from mapmaker.render import edge_of, floor_order, mitres, render_png, render_svg, shape, smooth, wall_segments

EX = Path(__file__).parent.parent / "examples" / "cinema"


def copy_example(tmp_path):
    shutil.copytree(EX, tmp_path / "p")
    return tmp_path / "p" / "main.map.xml"


def find(pattern, text):
    m = re.search(pattern, text)
    assert m, pattern
    return m


def edit(path, old, new):
    text = path.read_text()
    assert old in text, old  # a stale anchor would otherwise test the unedited map
    path.write_text(text.replace(old, new))


def lobby_end(path):
    """The end of the lobby's self-closing <room> tag, from its last attribute on (the GUI may reorder them)."""
    return find(r'<room id="lobby"[^>]*?(\s\w+="[^"]*"\s*/>)', path.read_text()).group(1)


def close_lobby(end, children):
    """`end` (from lobby_end) with the tag opened and `children` inside."""
    return end.rstrip("/> ").rstrip() + ">" + children + "</room>"


def unlit(path):
    """Strip every ambient= and ambient_color= (map, rooms, background): the map is fully lit, untinted."""
    path.write_text(re.sub(r' ambient(_color)?="[^"]*"', "", path.read_text()))


def test_example_is_clean():
    for name in ("main.map.xml", "booth.map.xml", "grotto.map.xml"):
        _, r = load(EX / name)
        assert r.errors == [] and r.warnings == [], name


def test_link_errors(tmp_path):
    mp = copy_example(tmp_path)
    edit(mp, 'link="booth.map.xml#booth-stairs"', 'link="booth.map.xml#ghost"')
    edit(mp, 'class="lamp" x="1.8"', 'class="lamp" link="nope.map.xml" x="1.8"')
    edit(mp, 'text="Lobby"', 'text="Lobby" link="library.xml"')
    _, r = load(mp)
    msg = "\n".join(r.errors)
    assert "no element with id 'ghost' in booth.map.xml" in msg
    assert "link target not found: nope.map.xml" in msg and "unknown attribute" not in msg
    assert "must name a .map.xml file" in msg


def test_new_map_template_is_clean(tmp_path):
    from mapmaker.cli import main

    main(["new", str(tmp_path / "proj")])
    m, r = load(tmp_path / "proj" / "main.map.xml")
    assert r.errors == [] and r.warnings == []  # the starter set: every material's image is there
    assert all(mt.src and mt.src.is_file() for mt in m.materials.values())
    assert {s.kind for s in m.styles} == {"room", "hole", "area", "line"}  # every tool draws at once


def test_broken_ref_and_missing_desc(tmp_path):
    mp = copy_example(tmp_path)
    edit(mp, 'class="lamp"', 'class="lampp"')
    edit(mp.parent / "library.xml", ' desc="Floor lamp', ' note="Floor lamp')
    _, r = load(mp)
    assert any("unknown class 'lampp'" in e and "main.map.xml:" in e for e in r.errors)
    assert any("class 'lamp' has no desc" in w for w in r.warnings)


def test_future_features_are_rejected_not_ignored(tmp_path):
    mp = copy_example(tmp_path)
    edit(mp, 'class="lamp" x="1.8"', 'class="lamp" width="3" x="1.8"')
    edit(mp, 'version="1"', 'version="2"')
    _, r = load(mp)
    assert any("not supported yet" in e and "width" in e for e in r.errors)
    assert any("version" in e for e in r.errors)


def test_walls_face_inward_regardless_of_winding(tmp_path):
    mp = copy_example(tmp_path)
    m, _ = load(mp)
    cw = {seg[0].id: seg[5] for seg in wall_segments(m)}
    edit(mp, 'points="1,1 21,1 21,17 1,17"', 'points="1,1 1,17 21,17 21,1"')  # reversed winding
    m, _ = load(mp)
    ccw = {seg[0].id: seg[5] for seg in wall_segments(m)}
    assert cw["hall"] is True and ccw["hall"] is False  # same visual result: flip compensates winding
    edit(mp, 'id="hall" ', 'id="hall" flip="true" ')
    m, _ = load(mp)
    assert {seg[0].id: seg[5] for seg in wall_segments(m)}["hall"] is True


def test_door_cuts_both_rooms():
    m, _ = load(EX / "main.map.xml")
    on_y17 = [(a, b) for r, a, b, *_ in wall_segments(m) if a[1] == b[1] == 17]
    assert not any(min(a[0], b[0]) < x < max(a[0], b[0]) for a, b in on_y17 for x in (4.5, 17.5))


def test_mitres_meet_at_the_offset_corner():
    # square, clockwise on screen; local y points right of travel, i.e. into the square
    k = mitres([(0, 0), (4, 0), (4, 4), (0, 4)], closed=True)
    k_end_edge0, k_start_edge1 = k[1]
    assert k_end_edge0 == -1 and k_start_edge1 == 1
    # at y=+0.15 (inside) edge 0 ends 0.15 early, edge 1 starts 0.15 late: both hit (3.85, 0.15)
    assert mitres([(0, 0), (4, 0), (4, 4)], closed=False)[0] == (0.0, 0.0)  # open ends are square


def test_smooth_room_and_door_check(tmp_path):
    mp = copy_example(tmp_path)
    edit(mp, 'id="lobby" ', 'id="lobby" smooth="true" ')
    m, r = load(mp)
    assert sum("door must lie on a straight edge" in e for e in r.errors) == 3  # both hall doors and the entrance
    end = lobby_end(mp)
    straight = close_lobby(end, '<edge i="0" smooth="false"/><edge i="2" smooth="false"/>')
    edit(mp, end, straight)
    m, r = load(mp)
    assert r.errors == []  # doors on straight edges of a smooth room
    lobby = next(rm for rm in m.rooms if rm.id == "lobby")
    assert (12.0, 25.0) in {s[2] for s in wall_segments(m) if s[0] is lobby}  # the entrance cuts the straight wall
    edit(mp, straight, end)
    for door in re.findall(r"<door [^>]*/>", mp.read_text()):
        edit(mp, door, "")
    m, r = load(mp)
    assert r.errors == []
    lobby = next(rm for rm in m.rooms if rm.id == "lobby")
    segs = [s for s in wall_segments(m) if s[0] is lobby]
    assert len(segs) > len(lobby.points)
    starts = {s[1] for s in segs}
    assert all(any(abs(p[0] - x) < 1e-9 and abs(p[1] - y) < 1e-9 for p in starts) for x, y in lobby.points)
    assert render_svg(m, lambda p: p.name)  # floors, surfaces and dd2vtt all go through shape()


def svg(path):
    m, r = load(path)
    return render_svg(m, lambda p: p.name, editor=True), m, r


def surfaces(text, mat, idx):
    return re.findall(rf'<polygon data-idx="{idx}" [^>]*fill="url\(#m-{mat}(?:-f)?\)"[^>]*>', text)


def test_wall_surface_default_override_and_edges(tmp_path):
    mp = copy_example(tmp_path)
    text, m, _ = svg(mp)
    hall = m.rooms[0]
    assert len(surfaces(text, "plaster", hall.idx)) == 6  # material default on all 4 edges; two doors split one
    edit(mp, 'id="hall" ', 'id="hall" surface="" ')
    text, m, r = svg(mp)
    assert r.errors == [] and surfaces(text, "plaster", m.rooms[0].idx) == []
    edit(mp, 'id="hall" surface="" ', 'id="hall" surface="curtain" edges="0 1" ')
    text, m, r = svg(mp)
    assert r.errors == [] and len(surfaces(text, "curtain", m.rooms[0].idx)) == 2
    # surfaces come after all cores, so a neighbour's core never covers them
    assert text.index('fill="url(#m-curtain') > text.rindex('fill="url(#m-brick')


def test_area_edge_surface(tmp_path):
    mp = copy_example(tmp_path)
    edit(
        mp,
        '<area material="rug" points="8,20 12,20 12,24 8,24"',
        '<area material="rug" points="8,20 12,20 12,24 8,24" surface="curtain" edges="1,3"',
    )
    edit(mp, 'surface="tassel" edges="1,3"', "")  # in case the example already has tassels
    text, m, r = svg(mp)
    rug = m.layers[0].items[0]
    assert r.errors == [] and len(surfaces(text, "curtain", rug.idx)) == 2


def test_area_blend(tmp_path):
    mp = copy_example(tmp_path)
    edit(mp, '<area material="rug"', '<area blend="0.5" material="rug"')
    text, m, r = svg(mp)
    rug = m.layers[0].items[0]
    assert r.errors == [] and rug.blend == 0.5
    assert f'<mask id="blend-{rug.idx}" maskUnits="userSpaceOnUse" x="7" y="19"' in text
    assert 'stdDeviation="0.25"' in text and f'mask="url(#blend-{rug.idx})"' in text
    assert len(surfaces(text, "tassel", rug.idx)) == 2  # the edge surface is drawn, unmasked
    px = lambda mm: Image.open(BytesIO(render_png(mm))).convert("RGB").getpixel((800, 2200))  # rug's left outline
    assert px(m) != px(load(EX / "main.map.xml")[0])  # resvg applies the mask: the outline is half faded
    for bad in ("-1", "nan", "soft"):
        edit(mp, find(r'blend="[^"]*"', mp.read_text()).group(0), f'blend="{bad}"')
        _, r = load(mp)
        assert any("'blend'" in e for e in r.errors), bad


def test_line_width_continuity_and_sides(tmp_path):
    mp = copy_example(tmp_path)
    edit(
        mp,
        'points="5,2.8 17,2.8" flip="true"',
        'points="1,1 5,1 5,4" width="0.125" surface="plaster" edges="0" flip="true"',
    )
    text, m, r = svg(mp)
    ln = m.layers[0].items[1]
    assert r.errors == [] and ln.width == 0.125
    bands = surfaces(text, "curtain", ln.idx)
    assert len(bands) == 2 and all("scale(1,0.5)" in b for b in bands)  # curtain is 0.25 thick
    assert "translate(-4,0)" in bands[1]  # the second segment continues the pattern after 4 cells
    left = surfaces(text, "plaster", ln.idx)
    assert len(left) == 2 and all("m-plaster-f" in b for b in left)  # left side only, top edge facing in


def world(poly):
    """The world coordinates of a rendered <polygon>'s points, applying its transform list."""
    import math

    pts = [tuple(map(float, p.split(","))) for p in find(r'points="([^"]*)"', poly).group(1).split()]
    for op, args in reversed(re.findall(r"(\w+)\(([^)]*)\)", find(r'transform="([^"]*)"', poly).group(1))):
        v = [float(a) for a in args.split(",")]
        if op == "translate":
            pts = [(x + v[0], y + v[1]) for x, y in pts]
        elif op == "scale":
            pts = [(x * v[0], y * v[1]) for x, y in pts]
        elif op == "skewY":
            pts = [(x, y + x * math.tan(math.radians(v[0]))) for x, y in pts]
        else:
            c, s = math.cos(math.radians(v[0])), math.sin(math.radians(v[0]))
            pts = [(x * c - y * s, x * s + y * c) for x, y in pts]
    return [(round(x, 3), round(y, 3)) for x, y in pts]


def test_line_per_vertex_widths(tmp_path):
    mp = copy_example(tmp_path)
    before = svg(mp)[0]
    edit(mp, 'points="5,2.8 17,2.8" flip="true"', 'points="1,1,2 5,1 5,4,0.5" width="1" surface="plaster" flip="true"')
    text, m, r = svg(mp)
    ln = m.layers[0].items[1]
    assert r.errors == [] and ln.points == [(1, 1, 2), (5, 1), (5, 4, 0.5)]
    a, b = [world(p) for p in surfaces(text, "curtain", ln.idx)]
    assert set(a[:1] + a[3:]) == {(1, 0), (1, 2)}  # 2 wide at the start (square end)
    assert set(b[1:3]) == {(4.75, 4), (5.25, 4)}  # 0.5 wide at the end
    assert set(a[1:3]) == {b[0], b[3]} == {(4.5, 1.5), (5.5, 0.5)}  # continuous joint; the middle falls back to 1
    sides = [world(p) for p in surfaces(text, "plaster", ln.idx)]
    assert len(sides) == 4 and (1, 0) in sides[0] + sides[1] and (5.25, 4) in sides[2] + sides[3]
    assert "skewY" not in before  # untapered lines render as before (no skew); the other tests pin the rest
    edit(mp, 'points="1,1,2 5,1 5,4,0.5"', 'smooth="true" points="0,0,2 2,0,0 4,0,0 6,0,2"')
    assert not any(
        "scale(1,-" in p for p in surfaces(svg(mp)[0], "curtain", ln.idx)
    )  # the curve overshoots below 0 between the thin points: clamped
    edit(mp, 'smooth="true" points="0,0,2 2,0,0 4,0,0 6,0,2"', 'points="1,1,2 5,1 5,4,0.5"')
    for old, bad, msg in (
        ("1,1,2 5,1 5,4,0.5", "1,1,2,3 5,1", "must look like"),
        ("1,1,2,3", "1,1,-1", "non-negative"),
    ):
        edit(mp, old, bad)
        assert any(msg in e for e in load(mp)[1].errors), bad
    edit(mp, 'points="1,1 21,1', 'points="1,1,1 21,1')  # only lines take widths
    assert any("<room>: 'points' must look like 'x,y x,y" in e for e in load(mp)[1].errors)


def test_line_errors(tmp_path):
    mp = copy_example(tmp_path)
    edit(mp, 'points="5,2.8 17,2.8"', 'points="5,2.8 17,2.8" width="-1" edges="2"')
    _, r = load(mp)
    msg = "\n".join(r.errors)
    assert "'width' must be positive" in msg and "0 (left side)" in msg


def test_surface_errors(tmp_path):
    mp = copy_example(tmp_path)
    edit(mp, 'id="hall" ', 'id="hall" surface="carpet" edges="7" ')
    edit(mp.parent / "library.xml", 'surface="plaster"', 'surface="nope"')
    _, r = load(mp)
    msg = "\n".join(r.errors)
    assert "'edges'" in msg and "surface material 'nope'" in msg and "carpet" not in msg  # any material fits


def test_any_material_anywhere(tmp_path):
    mp = copy_example(tmp_path)
    edit(mp, 'id="lobby" floor="tiles" wall="brick"', 'id="lobby" floor="brick" wall="carpet" surface="tiles"')
    edit(mp, '<line material="curtain"', '<line material="carpet"')
    m, r = load(mp)
    assert r.errors == []
    text = render_svg(m, lambda p: p.name)
    for pid in ("p-brick", "m-carpet", "m-tiles"):  # a 1d image tiled in 2D, 2d images as strips
        assert f'<pattern id="{pid}' in text and f"url(#{pid}" in text
    assert '<pattern id="p-rock"' not in text  # unused patterns are left out


def test_render_png_size():
    m, _ = load(EX / "main.map.xml")
    im = Image.open(BytesIO(render_png(m)))
    assert im.size == (2200, 2800)


def test_dd2vtt():
    m, _ = load(EX / "main.map.xml")
    d = json.loads(json.dumps(to_dd2vtt(m)))
    assert d["resolution"]["pixels_per_grid"] == 100
    assert len(d["portals"]) == 2  # two doors; the opening is not a portal
    from mapmaker.lighting import lights

    assert len(d["lights"]) == len(lights(m)) > 0 and d["lights"][0]["color"] == "ffffcc88"
    # hall: 3 whole edges + bottom split by two doors; lobby: 2 whole edges + top (two doors) and bottom (opening) split
    assert len(d["line_of_sight"]) == (3 + 3) + (2 + 3 + 2)


def test_canonical_keeps_comments_and_indents():
    out = canonical('<map><!-- keep --><base><room id="a"/></base></map>')
    assert "<!-- keep -->" in out and '\n    <room id="a" />' in out


def test_asset_add_and_seamless(tmp_path):
    mp = copy_example(tmp_path)
    src = tmp_path / "grad.png"
    im = Image.new("RGB", (64, 64))
    im.putdata([(x * 4, y * 4, 0) for y in range(64) for x in range(64)])  # strong seam when tiled
    im.save(src)
    assets.add(mp.parent, src, "floor", id="grass", seamless="2d")
    assets.add(mp.parent, src, "sprite", id="crate", desc="Wooden crate.")
    assets.add(mp.parent, src, "sprite", cls="crate")
    m, r = load(mp)
    assert r.errors == []
    assert m.materials["grass"].tile == "2d" and len(m.classes["crate"].sprites[0].variants) == 2
    src = m.materials["grass"].src
    assert src
    out = Image.open(src).convert("RGB")
    left, right = out.getpixel((0, 32)), out.getpixel((63, 32))
    assert isinstance(left, tuple) and isinstance(right, tuple)
    assert max(abs(a - b) for a, b in zip(left, right)) < 20  # edges now match


def test_visibility_shadow_behind_wall():
    from shapely import Point, Polygon

    from mapmaker.lighting import light_origin, visibility

    _inside = lambda p, poly: Polygon(poly).contains(Point(p))
    box = [((0, 0), (10, 0)), ((10, 0), (10, 10)), ((10, 10), (0, 10)), ((0, 10), (0, 0))]
    poly = visibility((2, 5), box + [((5, 3), (5, 7))], 20)
    assert _inside((3, 5), poly) and _inside((8, 0.5), poly)  # in front of the wall, and around it
    assert not _inside((8, 5), poly)  # behind the wall
    assert not _inside((11, 5), poly)  # outside the box
    assert all(
        abs(math.hypot(x - 2, y - 5) - 1.5) < 1e-9 for x, y in visibility((2, 5), [], 1.5)
    )  # bounded by the radius
    m, _ = load(EX / "main.map.xml")  # a light right on the hall's wall (x=1) stays in the hall
    segs = [(a, b) for _, a, b, *_ in wall_segments(m)]
    on_wall = visibility(light_origin(m, (1, 5), segs), segs, 3)
    assert _inside((2, 5), on_wall) and not _inside((0.5, 5), on_wall)


def test_bounce_fills_shadow_but_not_other_rooms():
    from shapely import Point, Polygon, union_all

    from mapmaker.lighting import bounce_region, visibility

    rect = lambda x: [((x, 0), (x + 10, 0)), ((x + 10, 0), (x + 10, 10)), ((x + 10, 10), (x, 10)), ((x, 10), (x, 0))]
    segs = rect(0) + rect(12) + [((5, 3), (5, 7))]  # a room with a pillar, and a walled room beside it
    poly = visibility((2, 5), segs, 20)
    fill = union_all([seen for _p, seen, _w in bounce_region((2, 5), segs, 20, poly)])
    assert not Polygon(poly).contains(Point(8, 5)) and fill.contains(Point(8, 5))  # behind the pillar: bounce only
    assert not Polygon(poly).contains(Point(17, 5)) and not fill.contains(Point(17, 5))  # next room: neither


def test_bounce_glows_from_its_wall_points_weighted_by_the_light_they_get():
    from shapely import Point

    from mapmaker.lighting import bounce_region, falloff, light_geometry, lighting_svg, visibility

    rect = [((0, 0), (10, 0)), ((10, 0), (10, 10)), ((10, 10), (0, 10)), ((0, 10), (0, 0))]
    segs = rect + [((5, 3), (5, 7))]  # a pillar
    o, radius = (2, 5), 10
    parts = bounce_region(o, segs, radius, visibility(o, segs, radius))
    assert parts
    for p, seen, w in parts:
        assert math.isclose(w, falloff(math.hypot(p[0] - o[0], p[1] - o[1]) / radius))  # the light arriving at its wall
        assert seen.distance(Point(p)) < 1e-6  # each glow's area is what its own point sees
    far = max(parts, key=lambda t: math.hypot(t[0][0] - o[0], t[0][1] - o[1]))
    near = min(parts, key=lambda t: math.hypot(t[0][0] - o[0], t[0][1] - o[1]))
    assert far[2] < near[2]  # a far wall bounces less
    behind = Point(8, 5)  # in the pillar's shadow: lit only by the points that see it, not the pillar's own face
    assert all(not seen.contains(behind) for p, seen, _w in parts if abs(p[0] - 5) < 0.1 and 3 <= p[1] <= 7)
    assert any(seen.contains(behind) for _p, seen, _w in parts)
    assert falloff(0) == 1 and falloff(0.5) == 0.7 and falloff(1) == 0  # the primary gradient's stops

    m, _ = load(EX / "main.map.xml")
    m.ambient, m.bounce, m.bounce_reach = 0.25, 0.5, 0.4
    svg = "".join(lighting_svg(m))
    glow = r'<circle cx="([\d.]+)" cy="([\d.]+)" r="([\d.]+)" fill="url\(#lgb\)" fill-opacity="([\d.]+)"'
    glows = [tuple(map(float, g)) for g in re.findall(glow, svg)]
    assert glows and svg.count('radialGradient id="lgb"') == 1  # one gradient, fitted to each glow
    radius = next(light_geometry(m))[1].radius
    assert math.isclose(glows[0][2], radius * 0.4, abs_tol=1e-3)  # each glow reaches bounce_reach of the light's radius
    assert all(0 < op <= 0.5 for *_g, op in glows)  # bounce x the light arriving, never more than bounce
    assert len({(x, y) for x, y, *_ in glows}) == len(glows)  # centred on distinct wall points, not the light


def test_bounce_points_spread_along_walls_not_angles():
    from mapmaker.lighting import bounce_sources, visibility

    rect = [((0, 0), (10, 0)), ((10, 0), (10, 10)), ((10, 10), (0, 10)), ((0, 10), (0, 0))]
    segs = rect + [((3, 4), (3, 6))]  # a pillar right by the light: wide in angle, short in wall length
    poly = visibility((2, 5), segs, 20)
    srcs = bounce_sources((2, 5), 20, poly, 16)
    on_pillar = sum(abs(x - 3) < 0.1 and 4 <= y <= 6 for x, y in srcs)
    assert len(srcs) == 16 and on_pillar <= 2  # ~2 of ~32 wall length; picking by angle put 6 there
    assert len(set(srcs)) == 16 and bounce_sources((2, 5), 20, poly, 16) == srcs  # distinct, deterministic
    # fewer wall hits than points: each hit at most once, never more points than hits
    few = [(0.5, 0), (2.5, 0)] + [(1.5 + 0.5 * math.cos(t), 0.5 * math.sin(t)) for t in (1.0, 2.0)]
    assert 0 < len(bounce_sources((1.5, 0), 1, few, 16)) <= 2


def test_lighting_knobs(tmp_path):
    from mapmaker.lighting import lighting_svg

    mp = copy_example(tmp_path)
    m, r = load(mp)
    assert r.errors == [] and (m.shadow_soft, m.bounce_points, m.light_samples) == (0.01, 16, 3)  # defaults
    knobs = 'shadow_soft="0.03" bounce="0.5" bounce_points="3" bounce_reach="0.4" export_bounce_points="5"'
    edit(mp, "<map ", f"<map {knobs} ")
    m, r = load(mp)
    assert r.errors == [] and (m.bounce, m.bounce_points, m.bounce_reach) == (0.5, 3, 0.4)
    svg = "".join(lighting_svg(m))
    assert 'stdDeviation="0.03"' in svg and "lsoftb" not in svg  # one blur, the bounce shares it
    assert 'clipPath id="lb0_2"' in svg and 'clipPath id="lb0_3"' not in svg  # the preview's 3 bounce points
    assert 'clipPath id="lb0_4"' in "".join(lighting_svg(m, export=True))  # export: its own 5
    edit(mp, 'bounce="0.5"', 'bounce="0"')
    m, _ = load(mp)
    assert 'clipPath id="lb0_0"' not in "".join(lighting_svg(m))  # no bounce: no fill clip
    edit(mp, 'shadow_soft="0.03"', 'shadow_soft="0.06"')
    edit(mp, 'bounce_points="3"', 'bounce_points="17"')
    edit(mp, 'export_bounce_points="5"', 'export_bounce_points="65" light_samples="6" export_light_samples="17"')
    _, r = load(mp)
    bad = ["bounce_points", "export_bounce_points", "export_light_samples", "light_samples", "shadow_soft"]
    assert sorted(e.split("'")[1] for e in r.errors) == bad  # out of range


def test_ambient_per_room_and_background(tmp_path):
    from mapmaker.lighting import ambient_regions

    mp = copy_example(tmp_path)
    unlit(mp)
    edit(mp, 'id="lobby"', 'id="lobby" ambient="0.9"')  # only a room is dim: the lighting pass still runs
    m, r = load(mp)
    assert r.errors == [] and m.dark and 'id="lighting"' in render_svg(m, str)
    edit(mp, 'id="hall"', 'id="hall" ambient="0.5"')
    edit(mp, 'lit="true"', 'lit="true" ambient="0.2"')
    m, _ = load(mp)
    at = lambda m, x, y: [round(1 - d, 6) for d, g in ambient_regions(m).items() if g.contains(shapely.Point(x, y))]
    assert at(m, 11, 21) == [0.9] and at(m, 10, 9) == [0.5] and at(m, 11, 27) == [0.2]
    edit(mp, 'ambient="0.9"', 'ambient="1"')
    assert at(load(mp)[0], 11, 21) == []  # full light: no darkness there
    edit(mp, 'ambient="0.5"', 'ambient="-1"')
    assert any("ambient" in e for e in load(mp)[1].errors)


def test_lighting_only_when_ambient_below_one(tmp_path):
    mp = copy_example(tmp_path)
    unlit(mp)
    m, _ = load(mp)
    assert 'id="lighting"' not in render_svg(m, str)
    edit(mp, 'ppc="100"', 'ppc="100" ambient="0.25"')
    m, r = load(mp)
    assert r.errors == [] and m.ambient == 0.25
    svg = render_svg(m, str)
    assert svg.index('id="lighting"') < svg.index(">Lobby</text>")  # labels stay readable on top
    assert 'id="lighting"' in svg and 'id="lighting"' not in render_svg(m, str, lighting=False)
    assert 'clipPath id="lb0_0"' in svg and 'filter="url(#lsoft)"' in svg  # soft shadows, bounce
    d = to_dd2vtt(m)
    assert d["environment"]["ambient_light"] == "ff404040"
    assert d["image"] == to_dd2vtt(load(EX / "main.map.xml")[0])["image"]  # unlit
    edit(mp, 'ambient="0.25"', 'ambient="2"')
    assert any("ambient" in e for e in load(mp)[1].errors)
    edit(mp.parent / "library.xml", 'radius="4"', 'radius="nan"')
    assert any("radius" in e for e in load(mp)[1].errors)


def test_room_holes(tmp_path):
    mp = copy_example(tmp_path)
    base_walls = len(to_dd2vtt(load(mp)[0])["line_of_sight"])
    edit(
        mp,
        'desc="Main screening hall." />',
        'desc="Main screening hall."><hole id="pillar" points="3,3 4,3 4,4 3,4"/>'
        '<hole wall="" surface="curtain" smooth="true" points="6,6 8,6 8,8"/></room>',
    )
    text, m, r = svg(mp)
    hall = m.rooms[0]
    pillar, abyss = hall.holes
    assert r.errors == [] and pillar.wall == "brick" and abyss.wall == ""
    floor = find(rf'<path data-idx="{hall.idx}" d="([^"]*)" fill-rule="evenodd"', text).group(1)
    assert floor.count("M") == 3  # outer ring + both holes
    segs = [s for s in wall_segments(m) if s[0] is pillar]
    assert len(segs) == 4 and not any(s[0] is abyss for s in wall_segments(m))
    # the pillar's walls face out of it: a clockwise hole is flipped, like a room with flip="true"
    assert all(s[5] is False for s in segs) and len(surfaces(text, "plaster", pillar.idx)) == 4
    assert surfaces(text, "curtain", abyss.idx)  # the abyss rim
    assert f'<polygon data-idx="{abyss.idx}"' in text  # clickable without a wall
    assert len(to_dd2vtt(m)["line_of_sight"]) == base_walls + 4
    edit(mp, 'points="6,6 8,6 8,8"', 'points="6,6 8,6 30,8"')
    _, r = load(mp)
    assert any("the hole must lie inside its room" in e for e in r.errors)
    # a notched hall: every hole vertex is inside, but the hole's bottom edge crosses the notch
    edit(mp, 'points="1,1 21,1 21,17 1,17"', 'points="1,1 21,1 21,17 11,9 1,17"')
    edit(mp, 'points="6,6 8,6 30,8"', 'points="3,14 19,14 11,8"')
    _, r = load(mp)
    assert any("the hole must lie inside its room" in e for e in r.errors)


def test_light_falls_on_floors_lines_and_areas(tmp_path):
    from mapmaker.lighting import ambient_regions, lit_geometry

    mp = copy_example(tmp_path).parent / "grotto.map.xml"
    m, _ = load(mp)
    lit = lit_geometry(m)
    on = lambda x, y: lit.contains(shapely.Point(x, y))
    assert on(5, 5) and on(25.3, 15) and not on(24.5, 15)  # a floor, the bridge, the abyss beside it
    unlit(mp)
    edit(mp, 'id="abyss-hall"', 'id="abyss-hall" ambient="0.7"')
    edit(mp, 'version="1"', 'version="1" ambient="0.2"')
    dim = [round(d, 6) for d, g in ambient_regions(load(mp)[0]).items() if g.contains(shapely.Point(25.3, 15))]
    assert dim == [0.3]  # the bridge over the abyss: its room's level, as on the floor around it
    assert not on(1, 10)  # a void background stays dark
    svg = render_svg(m, str)
    clip = find(r'<clipPath id="lfloor">(.*?)</clipPath>', svg).group(1)
    assert clip.count("<path") == 1 and 'clip-rule="evenodd"' in clip  # one union, holes as inner rings
    assert svg.count('<g clip-path="url(#lfloor)">') == 2  # the mask's light cut-outs and the glow
    edit(mp, '<background color="#000000"', '<background color="#000000" lit="true"')
    m, _ = load(mp)
    lit = lit_geometry(m)
    assert m.background_lit and on(1, 10) and not on(24.5, 15)  # ground lit, the abyss still dark


def test_line_outline_covers_a_bridge():
    from mapmaker.lighting import line_outline

    m, _ = load(EX / "grotto.map.xml")
    ln = next(it for lay in m.layers for it in lay.items if isinstance(it, Line))
    ln.points, ln.smooth, ln.width, ln.edge_props = [(0, 0), (4, 0, 2)], False, 1.0, {}
    o = line_outline(m, ln)
    assert o.contains(shapely.Point(2, 0.7)) and not o.contains(shapely.Point(0.3, 0.6))  # tapers from 1 to 2


def test_grotto_halls_are_merged_rooms():
    m, _ = load(EX / "grotto.map.xml")
    assert [r.merge for r in m.rooms] == ["grotto"] * 4 and len({r.floor for r in m.rooms}) == 4
    pillar = next(h for r in m.rooms for h in r.holes if h.id == "pillar")
    assert any(s[0] is pillar for s in wall_segments(m))  # a pillar in a merged room keeps its wall


MERGED = """<map version="1" name="M" width="12" height="8" ppc="10">
  <include src="library.xml"/>
  <base>
    <room id="a" floor="tiles" wall="brick" merge="g" points="1,1 6,1 6,5 1,5"/>
    <room id="b" floor="carpet" wall="brick" merge="g" blend="0.5" points="4,2 10,2 10,7 4,7"/>
  </base>
</map>
"""


def test_merged_rooms_wall_only_the_union(tmp_path):
    mp = copy_example(tmp_path).with_name("merged.map.xml")
    mp.write_text(MERGED)
    m, r = load(mp)
    assert r.errors == []
    segs = list(wall_segments(m))
    mid = lambda a, b: ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
    strictly_in = lambda p, x0, y0, x1, y1: x0 < p[0] < x1 and y0 < p[1] < y1
    assert not any(strictly_in(mid(a, b), 4, 2, 6, 5) for _, a, b, *_ in segs)  # no wall inside the overlap
    assert len(segs) == 8 and all(s[5] for s in segs)  # the union's 8 edges, all facing the floor like a plain room
    assert {s[0].id for s in segs} == {"a", "b"}  # each piece keeps its own room (wall, surface)
    text = render_svg(m, lambda p: p.name)
    assert 'mask="url(#rblend-' in text and 'clip-path="url(#under-' in text
    edit(mp, 'merge="g" blend', "blend")
    assert any("needs merge" in e for e in load(mp)[1].errors)


def test_room_inside_another_paints_its_floor_on_top(tmp_path):
    mp = copy_example(tmp_path).with_name("nested.map.xml")
    mp.write_text(
        MERGED.replace(' blend="0.5"', "").replace(
            "</base>",
            '<room id="hall" floor="cavefloor" wall="brick" ambient="0.2" points="0,0 12,0 12,8 0,8"/></base>',
        )
    )
    m, r = load(mp)
    assert r.errors == []
    assert [x.id for x in floor_order(m)] == ["hall", "a", "b"]  # inside the later hall; the group keeps its order
    dark = ambient_regions(m)  # the light level follows the floor on top: room a keeps the map's ambient 1
    assert not dark[0.8].contains(shapely.Point(2, 2)) and dark[0.8].contains(shapely.Point(11, 0.5))
    text = render_svg(m, lambda p: p.name)
    assert text.index("url(#p-cavefloor)") < text.index("url(#p-tiles)") < text.index("url(#p-carpet)")


def test_line_fade_masks_end_caps(tmp_path):
    p = copy_example(tmp_path)
    p.write_text(
        p.read_text().replace(
            '<line material="stairs" points="11,5.5', '<line fade="true" material="stairs" points="11,5.5'
        )
    )
    m, r = load(p)
    assert not r.errors and 'mask="url(#fade-' in render_svg(m, lambda q: q.name)


def test_line_fade_with_tapered_points(tmp_path):
    p = copy_example(tmp_path)
    p.write_text(
        p.read_text().replace(
            '<line material="stairs" points="11,5.5 11,15.5"',
            '<line fade="true" material="stairs" points="11,5.5,1 11,10,0.6 11,15.5,1"',
        )
    )
    m, r = load(p)
    assert not r.errors and 'mask="url(#fade-' in render_svg(m, lambda q: q.name)


def test_smooth_per_edge():
    pts = [(0.0, 0.0), (4.0, 0.0), (4.0, 3.0), (0.0, 3.0)]

    def catmull_rom(pts, n=8):  # the textbook uniform formula
        at = lambda i: pts[i % len(pts)]
        out = []
        for i in range(len(pts)):
            p0, p1, p2, p3 = at(i - 1), at(i), at(i + 1), at(i + 2)
            for k in range(n):
                t = k / n
                out.append(
                    tuple(
                        0.5
                        * (2 * b + (c - a) * t + (2 * a - 5 * b + 4 * c - d) * t * t + (3 * b - a - 3 * c + d) * t**3)
                        for a, b, c, d in zip(p0, p1, p2, p3)
                    )
                )
        return out

    sq = [(0.0, 0.0), (3.0, 0.0), (3.0, 3.0), (0.0, 3.0)]  # equal edges: centripetal is the uniform curve
    assert all(math.dist(a, b) < 1e-9 for a, b in zip(smooth(sq, True), catmull_rom(sq), strict=True))
    out = smooth(pts, True, curved=[True, False, True, True])
    assert len(out) == 25  # 8 + 1 + 8 + 8
    assert out[8] == (4.0, 0.0) and out[9] == (4.0, 3.0)  # edge 1 is one exact segment


def test_edge_overrides(tmp_path):
    mp = copy_example(tmp_path)
    end = lobby_end(mp)
    edit(mp, end, close_lobby(end, '<edge i="0" wall="rock"/><edge i="2" wall=""/>'))
    m, r = load(mp)
    assert r.errors == []
    lobby = next(rm for rm in m.rooms if rm.id == "lobby")
    segs = [s for s in wall_segments(m) if s[0] is lobby]
    assert {s[-1] for s in segs} == {0, 1, 3}  # edge 2 has no wall
    assert "url(#m-rock" in render_svg(m, lambda p: p.name)
    # a smooth room: edge_of maps the curve back to the room's edges
    edit(mp, 'id="lobby" ', 'id="lobby" smooth="true" ')
    m, _ = load(mp)
    lobby = next(rm for rm in m.rooms if rm.id == "lobby")
    assert edge_of(lobby) == [i for i in range(4) for _ in range(8)] and len(shape(lobby)) == 32
    edit(mp, 'id="lobby" smooth="true" ', 'id="lobby" ')
    # line segments take their own material
    line = '<line material="curtain" points="5,2.8 17,2.8" flip="true"'
    edit(mp, line, line.replace("5,2.8 17,2.8", "5,2.8 11,2.8 17,2.8"))
    edit(
        mp,
        'desc="Curtain in front of the screen, front faces the audience." />',
        'desc="Curtain."><edge i="1" material="rock"/></line>',
    )
    m, r = load(mp)
    assert r.errors == [] and "url(#m-rock-f)" in render_svg(m, lambda p: p.name)
    # a segment's own side strips: stairs with aisle lights, a platform without
    before = render_svg(m, lambda p: p.name).count("url(#m-aislelight")
    edit(mp, '<edge i="1" material="rock"/>', '<edge i="1" material="rock" surface="aislelight"/>')
    m, r = load(mp)
    assert r.errors == [] and render_svg(m, lambda p: p.name).count("url(#m-aislelight") == before + 2  # 2 sides
    # check errors
    edit(
        mp,
        '<edge i="1" material="rock" surface="aislelight"/>',
        '<edge i="2" material="rock"/><edge i="0" wall="rock"/>',
    )
    errs = load(mp)[1].errors
    assert any("'i' must be an edge number 0..1" in e for e in errs)
    assert any("not allowed on an <edge> of a <line>" in e for e in errs)
    edit(mp, '<edge i="2" material="rock"/><edge i="0" wall="rock"/>', '<edge i="0"/><edge i="0" material="tiles"/>')
    errs = load(mp)[1].errors
    assert any("duplicate <edge" in e for e in errs)


def test_line_blocks_sight(tmp_path):
    from mapmaker.lighting import occluders, visibility

    mp = copy_example(tmp_path)
    edit(mp, ' blocks_sight="true"', "")  # the example's curtain blocks sight: start without
    m, _ = load(mp)
    assert (5, 2.8) not in [s[0] for s in occluders(m)]
    edit(mp, 'points="5,2.8 17,2.8" flip="true"', 'points="5,2.8 17,2.8" flip="true" blocks_sight="true"')
    m, rep = load(mp)
    assert not rep.errors and ((5, 2.8), (17, 2.8)) in occluders(m)
    assert [[5, 2.8], [17, 2.8]] in [[[p["x"], p["y"]] for p in o] for o in to_dd2vtt(m)["objects_line_of_sight"]]
    assert 'blocks_sight="true"' in canonical(mp.read_text())
    vis = shapely.Polygon(visibility((10, 4), occluders(m), 6))  # a light in front of the curtain...
    assert vis.contains(shapely.Point(10, 3)) and not vis.contains(shapely.Point(10, 1.5))  # ...doesn't reach behind


def test_ambient_occlusion(tmp_path):
    mp = copy_example(tmp_path)
    unlit(mp)
    edit(mp, ' ao="0.5"', "")  # the example has AO on: start without
    before = render_svg(load(mp)[0], str)
    edit(mp, 'ppc="100"', 'ppc="100" ao="0"')
    assert render_svg(load(mp)[0], str) == before
    off = render_png(load(mp)[0])
    edit(mp, 'ao="0"', 'ao="0.8"')
    m, r = load(mp)
    assert r.errors == [] and m.ao == 0.8
    on = render_png(m)
    px = lambda png, x, y: int(Image.open(BytesIO(png)).convert("L").load()[int(x * m.ppc), int(y * m.ppc)])  # type: ignore
    assert px(on, 1.5, 5) < px(off, 1.5, 5)  # just inside the hall's west wall
    assert px(on, 8, 5) == px(off, 8, 5)  # mid-room
    edit(mp, 'ao="0.8"', 'ao="2"')
    assert any("'ao'" in e for e in load(mp)[1].errors)


def test_ao_side(tmp_path):
    mp = copy_example(tmp_path).with_name("ao.map.xml")

    def make(rooms, ao="0.8"):
        mp.write_text(
            f'<map version="1" name="t" width="12" height="12" ppc="50" ao="{ao}"><include src="library.xml"/><base>'
            f'<room floor="carpet" wall="brick" points="0,0 12,0 12,12 0,12"/>{rooms}</base></map>'
        )
        m, r = load(mp)
        png = Image.open(BytesIO(render_png(m))).convert("L").load()
        return r, lambda x, y: int(png[int(x * 50), int(y * 50)])  # type: ignore

    stage = '<room floor="carpet" wall="brick" points="4,4 8,4 8,8 4,8"{}>{}</room>'
    _, base = make(stage.format("", ""), ao="0")  # unshaded reference: the carpet texture varies
    r, px = make(stage.format("", ""))
    assert r.errors == [] and px(3.8, 6) < base(3.8, 6) and px(4.2, 6) < base(4.2, 6)  # both sides of the wall
    _, px = make(stage.format(' ao_side="outside"', ""))
    assert px(4.2, 6) == base(4.2, 6) and px(3.8, 6) < base(3.8, 6)  # none on the stage's top
    _, px = make(stage.format(' ao_side="inside"', ""))
    assert px(4.2, 6) < base(4.2, 6) and px(3.8, 6) == base(3.8, 6)
    _, px = make(stage.format(' ao_side="outside"', '<edge i="0" ao_side="both"/>'))  # edge 0 runs along y=4
    assert px(6, 4.2) < base(6, 4.2) and px(4.2, 6) == base(4.2, 6)
    # a stage of two merged rooms: no AO on its top near the seam
    two = (
        '<room floor="carpet" wall="brick" merge="s" ao_side="outside" points="4,4 7,4 7,8 4,8"/>'
        '<room floor="carpet" wall="brick" merge="s" ao_side="outside" points="6,5 9,5 9,8 6,8"/>'
    )
    _, base = make(two, ao="0")
    _, px = make(two)
    assert px(7.2, 5.2) == base(7.2, 5.2) and px(6.8, 4.8) == base(6.8, 4.8)
    _, px = make(stage.format(' ao_side="none"', ""))
    assert px(4.2, 6) == base(4.2, 6) and px(3.8, 6) == base(3.8, 6)
    assert any("ao_side" in e for e in make(stage.format(' ao_side="sideways"', ""))[0].errors)


def test_courtyard_on_lit_ground_gets_ao_and_outdoor_light(tmp_path):
    mp = copy_example(tmp_path).with_name("yard.map.xml")

    def make(ao, hole_wall=""):
        mp.write_text(
            f'<map version="1" name="t" width="12" height="12" ppc="50" ao="{ao}" ambient="0.5">'
            '<include src="library.xml"/><base><background color="#808080" lit="true" ambient="1"/>'
            '<room floor="carpet" wall="brick" ambient="0.2" points="1,1 11,1 11,11 1,11">'
            f'<hole{hole_wall} points="4,4 8,4 8,8 4,8"/></room></base></map>'
        )
        m, r = load(mp)
        assert r.errors == []
        png = Image.open(BytesIO(render_png(m))).convert("L").load()
        return m, lambda x, y: int(png[int(x * 50), int(y * 50)])  # type: ignore

    m, base = make("0")
    assert not any(g.contains(shapely.Point(6, 6)) for g in ambient_regions(m).values())  # outdoors: ambient 1
    _, px = make("0.8")
    assert px(4.3, 6) < base(4.3, 6) and px(6, 6) == base(6, 6)  # shaded along the courtyard's walls only
    m, _ = make("0", ' wall=""')  # an abyss stays dark: the room's level, no light
    assert ambient_regions(m)[0.8].contains(shapely.Point(6, 6))


def test_ao_side_line(tmp_path):
    mp = copy_example(tmp_path).with_name("aol.map.xml")

    def make(attrs, kids="", ao="0.8", pts="2,6 10,6"):
        mp.write_text(
            f'<map version="1" name="t" width="12" height="12" ppc="50" ao="{ao}"><include src="library.xml"/><base>'
            f'<room floor="carpet" wall="brick" points="0,0 12,0 12,12 0,12"/></base>'
            f'<layer id="l"><line material="curtain" width="0.1" blocks_sight="true" points="{pts}"{attrs}>{kids}</line>'
            "</layer></map>"
        )
        m, r = load(mp)
        png = Image.open(BytesIO(render_png(m))).convert("L").load()
        return r, lambda x, y: int(png[int(x * 50), int(y * 50)])  # type: ignore

    _, base = make("", ao="0")
    up, down = (6, 5.8), (6, 6.2)  # travelling east, screen-up is the left side
    r, px = make("")
    assert r.errors == [] and px(*up) < base(*up) and px(*down) < base(*down)
    _, px = make(' ao_side="left"')
    assert px(*up) < base(*up) and px(*down) == base(*down)
    _, px = make(' ao_side="right"')
    assert px(*up) == base(*up) and px(*down) < base(*down)
    assert any("ao_side" in e for e in make(' ao_side="inside"')[0].errors)
    assert any("ao_side" in e for e in make(' ao_side="left"', '<edge i="0" ao_side="outside"/>')[0].errors)
    # folded back 1 cell below itself: "right" shades the gap between the arms, never above the top arm
    fold = "2,6 10,6 10,7 2,7"
    _, base = make("", ao="0", pts=fold)
    _, px = make(' ao_side="right"', pts=fold)
    assert px(6, 6.5) < base(6, 6.5) and px(6, 5.8) == base(6, 5.8)
    _, px = make(' ao_side="right"', '<edge i="0" ao_side="left"/>', pts=fold)  # segment 0's own override
    assert px(6, 5.8) < base(6, 5.8)


def test_drop_shadow(tmp_path):
    mp = copy_example(tmp_path)
    lib = mp.parent / "library.xml"
    svg = lambda: render_svg(load(mp)[0], lambda p: p.name)
    wrap = '<g filter="url(#drop)">'
    s = svg()
    n_chair = len(re.findall(r'<obj [^>]*class="chair"', mp.read_text()))
    n_screen = len(re.findall(r'<obj [^>]*class="screen"', mp.read_text()))
    assert '<filter id="drop"' in s and s.count(wrap) == n_chair + n_screen  # trapdoor and lamp get none
    edit(lib, '<class id="chair" blocks_movement="true"', '<class id="chair" shadow="false" blocks_movement="true"')
    assert svg().count(wrap) == n_screen
    edit(lib, '<class id="screen" blocks_movement="true"', '<class id="screen" shadow="false" blocks_movement="true"')
    assert "#drop" not in svg()


def test_smooth_uneven_edges_do_not_overshoot():
    # uniform Catmull-Rom gave a short edge after a long one a huge tangent: the curve bulged out (centripetal fixes it)
    pts = [
        (2.7, 38.15),
        (3.5, 39.65),
        (9.5, 40.35),
        (15.5, 39.65),
        (16.125, 39.125),
        (16.375, 38.375),
        (16.375, 38.125),
    ]
    curve = smooth(pts, False, curved=[True] * 5 + [False])
    chord = shapely.LineString([pts[3], pts[4]])  # the 0.8-long edge after the 6-long one bulged ~0.26 off its chord
    assert max(chord.distance(shapely.Point(p)) for p in curve[24:32]) < 0.12


def test_drop_shadow_params(tmp_path):
    mp = copy_example(tmp_path)
    lib = mp.parent / "library.xml"
    svg = lambda: render_svg(load(mp)[0], lambda p: p.name)
    filters = lambda s: re.findall(
        r'<filter id="(drop[^"]*)".*?dx="([^"]+)" dy="([^"]+)" stdDeviation="([^"]+)".*?flood-opacity="([^"]+)"', s
    )
    # defaults reproduce the old fixed look
    assert filters(svg()) == [("drop", "0.06", "0.06", "0.06", "0.5")]
    # class params: angle 90 = straight down, distance 0.2
    edit(
        lib,
        '<class id="chair" blocks_movement="true"',
        '<class id="chair" shadow_angle="90" shadow_distance="0.2" shadow_opacity="0.8" shadow_blur="0.1" blocks_movement="true"',
    )
    s = svg()
    ids = {f[0]: f[1:] for f in filters(s)}
    assert len(ids) == 2 and ("0", "0.2", "0.1", "0.8") in ids.values()  # chair look + the screen's default look
    # an obj override wins and gets its own filter; the same override twice shares one
    txt = re.sub(r'(<obj [^>]*class="chair")', r'\1 shadow_angle="0" shadow_opacity="0.3"', mp.read_text(), count=2)
    assert txt.count('shadow_angle="0"') == 2
    mp.write_text(txt)
    s = svg()
    assert len(filters(s)) == 3 and any(f[1:] == ("0.2", "0", "0.1", "0.3") for f in filters(s))
    for fid, *_ in filters(s):
        assert s.count(f'<filter id="{fid}"') == 1
    # instance shadow="false" turns it off
    mp.write_text(mp.read_text().replace('shadow_angle="0"', 'shadow="false" shadow_angle="0"', 1))
    assert svg().count('filter="url(#drop') == s.count('filter="url(#drop') - 1


def test_check_rejects_bad_shadow_values(tmp_path):
    mp = copy_example(tmp_path)
    lib = mp.parent / "library.xml"
    edit(
        lib,
        '<class id="chair" blocks_movement="true"',
        '<class id="chair" shadow_opacity="1.5" shadow_blur="-1" shadow_distance="inf" blocks_movement="true"',
    )
    mp.write_text(mp.read_text().replace("<obj ", '<obj shadow_angle="x" ', 1))
    errs = load(mp)[1].errors
    assert sum("shadow_" in e for e in errs) == 4


def test_dd2vtt_image_has_no_drop_shadow(tmp_path):
    m = load(copy_example(tmp_path))[0]
    assert render_png(m, lighting=False) != render_png(m, lighting=False, shadows=False)
    assert "drop" not in render_svg(m, lambda p: p.name, shadows=False)
    img = Image.open(BytesIO(base64.b64decode(to_dd2vtt(m)["image"])))
    assert img.tobytes() == Image.open(BytesIO(render_png(m, lighting=False, shadows=False))).tobytes()


def _lit_map(tmp_path, name="h"):
    """make(map_attrs, hole_attrs, layer): a 12x12 room (brick walls) with a 4x4 hole, rendered at 50 px per cell;
    returns (model, report, pixel(x, y) in cells)."""
    mp = copy_example(tmp_path).with_name(f"{name}.map.xml")

    def make(attrs="", hole="", layer="", bg=""):
        mp.write_text(
            f'<map version="1" name="t" width="12" height="12" ppc="50"{attrs}><include src="library.xml"/><base>{bg}'
            f'<room floor="carpet" wall="brick" points="0,0 12,0 12,12 0,12"><hole {hole} points="4,4 8,4 8,8 4,8"/></room>'
            f'</base><layer id="l">{layer}</layer></map>'
        )
        m, r = load(mp)
        assert r.errors == [], r.errors
        png = Image.open(BytesIO(render_png(m))).convert("L").load()
        return m, lambda x, y: int(png[int(x * 50), int(y * 50)])  # type: ignore

    return make


def test_hole_ambient(tmp_path):
    make = _lit_map(tmp_path)
    stairs = '<line material="stairs" width="1.4" points="6,3 6,9"/>'
    at = lambda m, x, y: [round(1 - d, 6) for d, g in ambient_regions(m).items() if g.contains(shapely.Point(x, y))]
    m, base = make(' ambient="0.8"', 'wall="brick"', stairs)
    assert at(m, 6, 6) == [0.8]
    m, px = make(' ambient="0.8"', 'wall="brick" ambient="0.2"', stairs)
    assert at(m, 6, 6) == [0.2] and at(m, 2, 2) == [0.8]
    assert px(6, 6) < base(6, 6) and px(6, 3.4) == base(6, 3.4)  # the stairs go dark only over the hole
    # a hole's ambient alone starts the lighting pass; a bad value is an error
    assert make("", 'ambient="0.5"')[0].dark
    (tmp_path / "p" / "h.map.xml").write_text(
        (tmp_path / "p" / "h.map.xml").read_text().replace('ambient="0.5"', 'ambient="3"')
    )
    assert any("ambient" in e for e in load(tmp_path / "p" / "h.map.xml")[1].errors)
    # guard (a): a bridge over an abyss without hole ambient keeps the room's level, and no AO from the abyss edge
    bridge = '<line material="bridge" width="1" points="0.5,6 11.5,6"/>'
    m, off = make(' ambient="0.5"', 'wall=""', bridge)
    assert at(m, 6, 6) == [0.5]
    from mapmaker.lighting import lit_geometry

    assert lit_geometry(m).contains(shapely.Point(6, 6))
    _, on = make(' ambient="0.5" ao="0.9"', 'wall=""', bridge)
    assert on(4.1, 6) == off(4.1, 6) and on(0.6, 6) < off(0.6, 6)  # shaded only near the real wall
    # guard (b): a walled hole on lit ground is the background's level; its own ambient wins
    yard = '<background color="#808080" lit="true" ambient="1"/>'
    m, _ = make(' ambient="0.5"', 'wall="brick"', bg=yard)
    assert at(m, 6, 6) == []  # ambient 1: no darkness
    m, _ = make(' ambient="0.5"', 'wall="brick" ambient="0.3"', bg=yard)
    assert at(m, 6, 6) == [0.3]


def test_light_adds_on_dark_hole_and_ao_shades_lines_not_objects(tmp_path):
    make = _lit_map(tmp_path, "l")
    stairs = '<line material="stairs" width="1.4" points="6,3 6,9"/>'
    lamp = '<obj class="lamp" x="6" y="7.5"/>'
    _, dark = make(' ambient="0.8"', 'wall="brick" ambient="0.1"', stairs)
    _, lit = make(' ambient="0.8"', 'wall="brick" ambient="0.1"', stairs + lamp)
    assert lit(6, 6.4) > dark(6, 6.4) + 20  # guard (c): a lamp still lights the dark stairs
    # AO on a line beside a wall: darker near the wall than without ao; a sprite over the same spot is not shaded
    wall = '<line material="stairs" width="1" points="0.3,3 0.3,9"/>'
    chair = '<obj class="trapdoor" x="0.5" y="5"/>'
    _, off = make("", "", wall + chair)
    _, on = make(' ao="0.9"', "", wall + chair)
    assert on(0.55, 8) < off(0.55, 8)  # the line, shaded by the wall at x=0
    assert on(0.5, 5) == off(0.5, 5)  # the sprite is not
    # an area (a rug) is shaded like the floor it lies on
    rug = '<area material="rug" points="0.3,3 2,3 2,9 0.3,9"/>'
    _, off = make("", "", rug)
    _, on = make(' ao="0.9"', "", rug)
    assert on(0.6, 6) < off(0.6, 6)


def test_line_ambient(tmp_path):
    make = _lit_map(tmp_path, "la")
    at = lambda m, x, y: [round(1 - d, 6) for d, g in ambient_regions(m).items() if g.contains(shapely.Point(x, y))]
    bridge = '<line material="bridge" width="1" points="2,6 10,6"{}/>'
    m, dim = make(' ambient="0.8"', 'wall="" ambient="0.1"', bridge.format(""))
    assert at(m, 6, 6) == [0.1]
    m, bright = make(' ambient="0.8"', 'wall="" ambient="0.1"', bridge.format(' ambient="1"'))
    assert at(m, 6, 6) == [] and at(m, 5, 5) == [0.1] and at(m, 1, 1) == [0.8]  # bright band, dark hole around
    assert bright(6.1, 6) > dim(6.1, 6) and bright(6, 4.5) == dim(6, 4.5)
    m, _ = make("", 'wall=""', bridge.format(' ambient="0.3"'))
    assert m.dark and at(m, 6, 6) == [0.3]  # a line's ambient alone starts the lighting pass
    mp = tmp_path / "p" / "la.map.xml"
    mp.write_text(mp.read_text().replace('ambient="0.3"', 'ambient="2"'))
    assert any("ambient" in e for e in load(mp)[1].errors)


def test_ambient_guards_and_ao_runs(tmp_path):
    make = _lit_map(tmp_path, "g")
    at = lambda m, x, y: [round(1 - d, 6) for d, g in ambient_regions(m).items() if g.contains(shapely.Point(x, y))]
    # a hidden layer's line with ambient changes nothing
    hidden = '</layer><layer id="h" visible="false"><line material="bridge" width="1" points="2,6 10,6" ambient="0.2"/>'
    m, _ = make("", "", hidden)
    assert not m.dark and ambient_regions(m) == {}
    m, _ = make(' ambient="0.8"', "", hidden)
    assert at(m, 6, 6) == [0.8]
    # a room inside a hole that has ambient keeps its own
    inner = '<room floor="carpet" wall="brick" ambient="0.9" points="5,5 7,5 7,7 5,7"/>'
    m, _ = make(' ambient="0.8"', 'wall="brick" ambient="0.2"', bg=inner)
    assert at(m, 6, 6) == [0.9] and at(m, 4.5, 4.5) == [0.2]
    # AO runs: a far-away object does not split the run, one on the line does (a line follows it)
    runs = lambda layer: render_svg(make(' ao="0.8"', "", layer)[0], str).count('href="#aosrc"')
    line = '<line material="stairs" width="1" points="6,1 6,3"/>'
    far = '<obj class="trapdoor" x="1" y="10"/>'
    on = '<obj class="trapdoor" x="6" y="2"/>'
    assert runs(line) == 2 and runs(line + far + line.replace("6,1 6,3", "9,1 9,3")) == 2
    assert runs(line + on + line.replace("6,1 6,3", "9,1 9,3")) == 3
    # the floor's AO stops under a drawn line: it is not counted twice
    svg = render_svg(make(' ao="0.8"', "", line)[0], str)
    assert 'id="ao" href="#aosrc"' in svg


def test_light_overrides(tmp_path):
    from mapmaker.lighting import lighting_svg, lights

    mp = copy_example(tmp_path)
    m, _ = load(mp)
    (o, lt), n = lights(m)[0], len(lights(m))
    power = lt.intensity
    assert power == 1 and len(to_dd2vtt(m)["lights"]) == n
    assert not re.search(
        r'url\(#lg\d+\)" fill-opacity="[^"]*" mask="url\(#lc', "".join(lighting_svg(m))
    )  # intensity 1: the cut as before
    lib = mp.parent / "library.xml"
    lib.write_text(re.sub(r"<light ", '<light intensity="0.5" ', lib.read_text(), count=1))
    assert 0.5 in [lt.intensity for _o, lt in lights(load(mp)[0])]  # a class's own intensity is read
    mid = f'<obj class="{o.cls}" x="{o.x:g}" y="{o.y:g}"'
    assert mid in mp.read_text()
    edit(mp, mid, mid + ' light_radius="9" light_color="#112233" light_intensity="0.5" light_size="1"')
    m, r = load(mp)
    assert r.errors == [] and lights(m)[0][1][:4] == (9, "#112233", 0.5, 1)  # the instance wins over the class
    assert to_dd2vtt(m)["lights"][0]["intensity"] == 0.5 and "fill-opacity" in lighting_svg(m)[0]
    edit(mp, 'light_radius="9"', 'light="false"')
    m, r = load(mp)
    assert r.errors == [] and len(lights(m)) == n - 1 and len(to_dd2vtt(m)["lights"]) == n - 1


def test_light_bad_values(tmp_path):
    mp = copy_example(tmp_path)
    edit(mp, '<obj class="chair"', '<obj class="chair" light="true"')  # the chair has no <light>
    edit(mp.parent / "library.xml", 'radius="4" color="#ffcc88"', 'radius="4" color="red" intensity="3"')
    _, r = load(mp)
    msgs = " ".join(r.errors)
    assert "light=" in msgs and "'color'" in msgs and "'intensity'" in msgs
    edit(mp, 'light="true"', 'light_radius="-1"')
    assert any("'light_radius'" in e for e in load(mp)[1].errors)


def test_layer_light_visible(tmp_path):
    from mapmaker.lighting import lights

    mp = copy_example(tmp_path)
    edit(mp, "</map>", '<layer id="tl" name="TL"><obj class="lamp" x="9" y="9"/></layer></map>')
    base = '<layer id="tl"'
    for attrs, on in [
        ("", 1),
        (' visible="false"', 0),
        (' visible="false" light_visible="true"', 1),
        (' light_visible="false"', 0),
    ]:
        edit(mp, base, base + attrs)
        m, r = load(mp)
        n_tl = sum((it.x, it.y) == (9, 9) for it, _lt in lights(m))
        assert r.errors == [] and n_tl == on and len(to_dd2vtt(m)["lights"]) == len(lights(m)), attrs
        edit(mp, base + attrs, base)
    edit(mp, base, base + ' light_visible="maybe"')
    assert load(mp)[1].errors


def test_debug_rays_overlay(tmp_path):
    m, _ = load(copy_example(tmp_path))
    assert 'id="debug-rays"' not in render_svg(m, str)
    svg = render_svg(m, str, debug=frozenset({"rays"}))
    assert 'id="debug-rays"' in svg and "#00c8ff" in svg  # bounce rays drawn
    m.bounce = 0
    assert "#00c8ff" not in render_svg(m, str, debug=frozenset({"rays"}))  # no bounce, no bounce rays


def test_lit_levels_count_how_many_samples_see_a_point():
    from mapmaker.lighting import lit_levels

    sq = lambda x: [(x, 0), (x + 2, 0), (x + 2, 2), (x, 2)]
    one, two, three = lit_levels([sq(0), sq(1), sq(1.5)])
    assert [round(g.area, 6) for g in (one, two, three)] == [7, 4, 1]  # x in 0-3.5, 1-3, 1.5-2; all 2 high


def test_light_size_per_light(tmp_path):
    from mapmaker.lighting import debug_rays_svg, light_samples
    from mapmaker.model import effective_light

    mp = copy_example(tmp_path)
    lib = mp.parent / "library.xml"
    edit(lib, '<light radius="4" color="#ffcc88"', '<light radius="4" color="#ffcc88" size="0.8"')
    m, r = load(mp)
    assert r.errors == [] and getattr(m.classes["lamp"].light, "size", None) == 0.8
    assert getattr(m.classes["torch"].light, "size", None) == 0.3  # the default
    lamp = next(o for lay in m.layers for o in lay.items if getattr(o, "cls", None) == "lamp")
    assert getattr(effective_light(m, lamp), "size", None) == 0.8
    lamp.light["light_size"] = 0  # an instance's light_size overrides the class's
    assert getattr(effective_light(m, lamp), "size", None) == 0
    assert "#5aff7d" in "".join(debug_rays_svg(m))  # the debug overlay draws the sizes and samples

    rect = [((0, 0), (10, 0)), ((10, 0), (10, 10)), ((10, 10), (0, 10)), ((0, 10), (0, 0))]
    assert light_samples((5, 5), rect, 0, 8) == [(5, 5)]  # a point light: one sample
    pts = light_samples((0.05, 5), rect, 1, 8)  # a light by the wall: no sample behind it
    assert len(set(pts)) == 8 and all(p[0] > 0 and math.dist(p, (0.05, 5)) <= 0.5 for p in pts)

    edit(lib, 'size="0.8"', 'size="3"')
    _, r = load(mp)
    assert any("'size' must be between 0 and 2" in e for e in r.errors)


def test_light_shades():
    from mapmaker.lighting import beam_factor, falloff, profile
    from mapmaker.model import Light

    lamp = Light(4, size=0.4, shade="circle")
    assert falloff(0.8, profile(lamp)) > 0.9 > falloff(0.8)  # an even disc, then a sharp edge as wide as the light
    assert falloff(1, profile(lamp)) == 0
    beam = Light(8, shade="beam", azimuth=0, angle=40, fade=10, width=1)
    f = beam_factor(beam, 90, (0, 0), [(0, 5), (0, -5), (5, 0), (0.4, 0.01)])  # rot 90: the beam points down
    assert f[0] == 1 and f[1] == 0 and f[2] == 0 and f[3] == 1  # ahead, behind, beside; within its width at the start
    edge = [(5 * math.sin(math.radians(a)), 5 * math.cos(math.radians(a))) for a in (20, 25, 30)]
    assert list(beam_factor(beam._replace(width=0), 90, (0, 0), edge)) == pytest.approx([1, 0.5, 0])  # fades linearly


def test_light_shades_in_the_map(tmp_path):
    from mapmaker.lighting import beam_factor, bounce_sources, debug_rays_svg, lighting_svg, lights, visibility

    mp = copy_example(tmp_path)
    lib = mp.parent / "library.xml"
    beam = 'shade="beam" azimuth="90" angle="30" fade="0" width="0.5"'
    edit(lib, '<light radius="4" color="#ffcc88"', f'<light radius="4" color="#ffcc88" {beam}')
    m, r = load(mp)
    lamps = [(o, lt) for o, lt in lights(m) if o.cls == "lamp"]
    assert r.errors == [] and lamps
    o, lt = lamps[0]
    assert (lt.shade, lt.azimuth, lt.angle, lt.fade, lt.width) == ("beam", 90, 30, 0, 0.5)
    svg = "".join(lighting_svg(m))
    n_beams = svg.count('<mask id="lz')
    assert n_beams == len(lamps) and svg.count('mask="url(#lz') == 2 * n_beams  # each masks its cut and its glow
    assert "<polygon" in "".join(debug_rays_svg(m))  # the beam's outline in the debug overlay

    # only walls inside the beam bounce: a room lit from its middle, the beam pointing down
    rect = [((0, 0), (10, 0)), ((10, 0), (10, 10)), ((10, 10), (0, 10)), ((0, 10), (0, 0))]
    poly = visibility((5, 5), rect, 20)
    pts = bounce_sources((5, 5), 20, poly, 16, lambda p: beam_factor(lt, 0, (5, 5), p))
    assert pts and all(y > 9 for _x, y in pts)  # all on the bottom wall

    # an object overrides the shade; a circle reshapes the falloff instead of masking
    mid = f'<obj class="lamp" x="{o.x:g}" y="{o.y:g}"'
    assert mid in mp.read_text()
    edit(mp, mid, mid + ' light_shade="circle"')
    m, r = load(mp)
    lt = next(lt for p, lt in lights(m) if (p.x, p.y) == (o.x, o.y))
    assert r.errors == [] and lt.shade == "circle"
    assert 'stop-opacity="0.9"' in "".join(lighting_svg(m))  # the even disc's plateau

    edit(mp, 'light_shade="circle"', 'light_shade="cone" light_angle="200"')
    _, r = load(mp)
    assert sorted(e.split("'")[1] for e in r.errors) == ["light_angle", "light_shade"]


def test_ambient_color(tmp_path):
    from mapmaker.lighting import lighting_svg, tint_regions

    mp = copy_example(tmp_path)
    mp.write_text(re.sub(r' ambient_color="[^"]*"', "", mp.read_text()))  # from white, whatever the live example sets
    m, _ = load(mp)
    assert tint_regions(m) == {} and "ltint" not in "".join(lighting_svg(m))  # white: no tint pass
    edit(mp, "<map ", '<map ambient_color="#FF8020" ')
    edit(mp, "<background ", '<background ambient_color="#4060ff" ')
    m, r = load(mp)
    tints = tint_regions(m)
    assert r.errors == [] and set(tints) == {"#ff8020", "#4060ff"}  # rooms take the map's, outside the background's
    assert tints["#ff8020"].area + tints["#4060ff"].area == pytest.approx(m.width * m.height)
    lobby = next(r for r in m.rooms if r.id == "lobby")
    assert tints["#ff8020"].contains(shapely.Point(geometry.polygon(lobby.points).representative_point()))
    svg = "".join(lighting_svg(m))
    assert 'mask="url(#ltint)" style="mix-blend-mode:multiply"' in svg and '<use href="#lcuts"/>' in svg
    assert svg.count('id="lcuts"') == 1  # the light cuts are shared by the darkness and the tint masks

    # a room overrides the map's colour; white rooms are left alone
    edit(mp, '<room id="lobby"', '<room id="lobby" ambient_color="#ffffff"')
    m, _ = load(mp)
    lobby = next(r for r in m.rooms if r.id == "lobby")
    inside = shapely.Point(geometry.polygon(lobby.points).representative_point())
    assert lobby.ambient_color == "#ffffff" and not any(g.contains(inside) for g in tint_regions(m).values())

    # a tint alone (everything at ambient 1) still runs the lighting pass
    mp.write_text(re.sub(r' ambient="[^"]*"', "", mp.read_text()))
    m, _ = load(mp)
    assert m.dark and 'id="lighting"' in render_svg(m, str)

    edit(mp, 'ambient_color="#4060ff"', 'ambient_color="blue"')
    _, r = load(mp)
    assert any("'ambient_color' must be a colour" in e for e in r.errors)


def test_sprite_over_its_own_light(tmp_path):
    from mapmaker.lighting import lighting_svg, lights

    mp = copy_example(tmp_path)
    lib = mp.parent / "library.xml"
    lamp = '<light radius="4" color="#ffcc88"'
    unlit(mp)
    edit(mp, "<map ", '<map ambient="0.2" bounce="0" ')  # dark, so its own light is all that lights the lamp
    assert lights(load(mp)[0])[0][1].over  # by default the light is drawn over its sprite

    def shade(mm) -> int:  # the brightness at the first lamp's centre
        px = Image.open(BytesIO(render_png(mm))).convert("L").load()
        return int(px[int(1.8 * mm.ppc), int(17.8 * mm.ppc)])  # type: ignore

    m = load(mp)[0]
    m.ppc = 20
    before = shade(m)
    edit(lib, lamp, lamp + ' over="false"')  # the class sets it
    m, r = load(mp)
    m.ppc = 20
    assert r.errors == [] and not any(lt.over for o, lt in lights(m) if o.cls == "lamp")
    svg = render_svg(m, lambda p: str(p))
    lamps = [o for o, _ in lights(m) if o.cls == "lamp"]
    assert all(f'id="lspr{o.idx}"' in svg for o in lamps)  # the sprite's silhouette, kept out of its own light
    assert svg.count('<mask id="lo') == len(lamps) and svg.count('mask="url(#lo') == 2 * len(lamps)  # cut, glow
    assert shade(m) < before - 50  # the lamp's sprite (at its centre) is no longer lit by its own light

    mid = '<obj class="lamp" x="1.8" y="17.8"'
    edit(mp, mid, mid + ' light_over="true"')  # an instance overrides its class
    m, r = load(mp)
    assert r.errors == [] and "".join(lighting_svg(m)).count('<mask id="lo') == len(lamps) - 1
    edit(mp, 'light_over="true"', 'light_over="maybe"')
    assert any("'light_over' must be true or false" in e for e in load(mp)[1].errors)


def test_courtyard_tint_follows_its_ambient(tmp_path):
    from mapmaker.lighting import ambient_regions, tint_regions

    mp = copy_example(tmp_path).with_name("yard.map.xml")
    inside = shapely.Point(6, 6)
    for hole, outdoors in (("", True), (' ambient="0.5"', False)):  # a hole with its own level stays the room's
        mp.write_text(
            '<map version="1" name="t" width="12" height="12" ambient="0.5" ambient_color="#ff8020">'
            '<include src="library.xml"/><base><background lit="true" ambient="1" ambient_color="#4060ff"/>'
            '<room floor="carpet" wall="brick" ambient="0.2" points="1,1 11,1 11,11 1,11">'
            f'<hole wall="brick"{hole} points="4,4 8,4 8,8 4,8"/></room></base></map>'
        )
        m, r = load(mp)
        assert r.errors == []
        dark = next(d for d, g in ambient_regions(m).items() if g.contains(inside)) if not outdoors else None
        tint = next(c for c, g in tint_regions(m).items() if g.contains(inside))
        assert tint == ("#4060ff" if outdoors else "#ff8020") and dark in (None, 0.5)


def test_flipped_beam_is_mirrored(tmp_path):
    from mapmaker.lighting import beam_factor, light_geometry

    mp = copy_example(tmp_path)
    lib = mp.parent / "library.xml"
    edit(lib, '<light radius="4" color="#ffcc88"', '<light radius="4" color="#ffcc88" shade="beam" azimuth="0"')
    mid = '<obj class="lamp" x="1.8" y="17.8"'
    # along the sprite's own x, turned by rot 90: down; flipped (mirrored in its own x first): up
    for flip, ahead in (("", (0, 3)), (' flip="true"', (0, -3))):
        mp.write_text(mp.read_text().replace(mid, mid + ' rot="90"' + flip, 1))
        o, lt, origin, _, _ = next(g for g in light_geometry(load(mp)[0]) if (g[0].x, g[0].y) == (1.8, 17.8))
        pts = [(origin[0] + dx, origin[1] + dy) for dx, dy in (ahead, (0, -ahead[1]))]
        assert list(beam_factor(lt, o.rot, origin, pts)) == [1, 0]
        mp.write_text(mp.read_text().replace(mid + ' rot="90"' + flip, mid))


def test_styles(tmp_path):
    from mapmaker.model import classes_json
    from mapmaker.render import style_preview

    mp = copy_example(tmp_path)
    lib = mp.parent / "library.xml"
    # the live example may have styles of its own
    lib.write_text(re.sub(r"\s*<styles>.*?</styles>", "", lib.read_text(), flags=re.DOTALL))
    styles = (
        '<styles><style id="hall" kind="room" floor="tiles" wall="brick" surface="plaster"/>'
        '<style kind="hole" wall="" surface="cliff"/><style kind="line" material="dirtpath"/></styles>'
    )
    edit(lib, "<classes>", styles + "<classes>")
    m, r = load(mp)
    assert r.errors == [] and [(s.kind, s.n) for s in m.styles] == [("room", 0), ("hole", 1), ("line", 2)]
    assert m.styles[1].attrs == {"wall": "", "surface": "cliff"}
    info = classes_json(m, str)
    assert info["styles"][0]["attrs"]["floor"] == "tiles" and info["library"] == "library.xml"
    # the route keeps an empty value: an abyss (wall="") is not a hole with its room's wall
    from mapmaker.server import style_query

    assert style_query("map=main.map.xml&kind=hole&wall=&surface=cliff") == ("hole", {"wall": "", "surface": "cliff"})
    assert style_query("kind=door") == (None, {})
    for st in m.styles:  # a thumbnail draws something besides the grey background
        im = Image.open(BytesIO(style_preview(mp, st.kind, st.attrs))).convert("RGB")
        assert len(im.getcolors(1 << 20) or []) > 10, st.kind
    # a renamed material only warns; a wrong attribute, a missing line material or a bad kind are errors
    edit(lib, 'floor="tiles" wall', 'floor="gone" wall')
    _, r = load(mp)
    assert r.errors == [] and any("unknown material 'gone' in floor" in w for w in r.warnings)
    for bad, msg in (
        ('<style kind="area" material="water" floor="x"/>', "not allowed"),
        ('<style kind="line"/>', "needs a material"),
        ('<style kind="door"/>', "'kind' must be"),
    ):
        edit(lib, "<styles>", "<styles>" + bad)
        _, r = load(mp)
        assert any(msg in e for e in r.errors), bad
        edit(lib, "<styles>" + bad, "<styles>")
