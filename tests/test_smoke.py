import json
import shutil
from io import BytesIO
from pathlib import Path

from PIL import Image

from mapmaker import assets
from mapmaker.export import to_dd2vtt
from mapmaker.model import canonical, load
from mapmaker.render import render_png, wall_segments

EX = Path(__file__).parent.parent / "examples" / "cinema"


def copy_example(tmp_path):
    shutil.copytree(EX, tmp_path / "p")
    return tmp_path / "p" / "main.map.xml"


def edit(path, old, new):
    path.write_text(path.read_text().replace(old, new))


def test_example_is_clean():
    _, r = load(EX / "main.map.xml")
    assert r.errors == [] and r.warnings == []


def test_broken_ref_and_missing_desc(tmp_path):
    mp = copy_example(tmp_path)
    edit(mp, 'class="lamp"', 'class="lampp"')
    edit(mp.parent / "library.xml", ' desc="Floor lamp', ' note="Floor lamp')
    _, r = load(mp)
    assert any("unknown class 'lampp'" in e and "main.map.xml:" in e for e in r.errors)
    assert any("class 'lamp' has no desc" in w for w in r.warnings)


def test_future_features_are_rejected_not_ignored(tmp_path):
    mp = copy_example(tmp_path)
    edit(mp, 'id="hall" ', 'id="hall" merge="a" ')
    edit(mp, 'class="lamp" x="22.5"', 'class="lamp" width="3" x="22.5"')
    edit(mp, 'version="1"', 'version="2"')
    _, r = load(mp)
    assert any("merge" in e for e in r.errors)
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
    on_x21 = [(a, b) for r, a, b, *_ in wall_segments(m) if a[0] == b[0] == 21]
    assert not any(min(a[1], b[1]) < 9 < max(a[1], b[1]) for a, b in on_x21)


def test_render_png_size():
    m, _ = load(EX / "main.map.xml")
    im = Image.open(BytesIO(render_png(m)))
    assert im.size == (3200, 1800)


def test_dd2vtt():
    m, _ = load(EX / "main.map.xml")
    d = json.loads(json.dumps(to_dd2vtt(m)))
    assert d["resolution"]["pixels_per_grid"] == 100
    assert len(d["portals"]) == 1  # the opening is not a portal
    assert len(d["lights"]) == 2 and d["lights"][0]["color"] == "ffffcc88"
    # hall: 3 whole edges + right edge split by the door; lobby: 2 whole edges + left (door) and right (opening) split
    assert len(d["line_of_sight"]) == (3 + 2) + (2 + 2 + 2)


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
    out = Image.open(m.materials["grass"].src).convert("RGB")
    left, right = out.getpixel((0, 32)), out.getpixel((63, 32))
    assert max(abs(a - b) for a, b in zip(left, right)) < 20  # edges now match
