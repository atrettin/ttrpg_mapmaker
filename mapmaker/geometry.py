"""Glue between our point lists and shapely (the polygon booleans): build polygons, read back oriented rings, and
recover which input edge each output edge came from (shapely doesn't keep that)."""
from __future__ import annotations

import shapely
from shapely.geometry import LineString, Polygon
from shapely.geometry.polygon import orient

GRID = 1e-6  # snap for booleans: float noise on shared edges must not leave slivers


def polygon(outline, holes=()):
    """A shapely polygon from point lists (the outline and its holes). Self-touching input is repaired."""
    p = Polygon([q[:2] for q in outline], [[q[:2] for q in h] for h in holes])
    return p if p.is_valid else shapely.make_valid(p)


def rings(geom) -> list[list[tuple[float, float]]]:
    """Every boundary ring of a (Multi)Polygon, without the repeated end point. Outer rings run clockwise on screen
    (y down) and holes the other way, so the inside is always on the same side of travel."""
    out = []
    for p in getattr(geom, "geoms", [geom]):
        if isinstance(p, Polygon) and not p.is_empty:
            p = orient(p, 1.0)
            out += [list(r.coords)[:-1] for r in (p.exterior, *p.interiors)]
    return out


def tag_edges(ring, sources) -> list:
    """For each edge of `ring` (edge j runs from point j to j+1), the tag of the input edge it lies on.
    sources: [(tag, (a, b))], the input edges. Booleans only ever cut input edges, so the nearest one is it."""
    tree = shapely.STRtree([LineString([a[:2], b[:2]]) for _, (a, b) in sources])
    mids = shapely.points([((p[0] + q[0]) / 2, (p[1] + q[1]) / 2) for p, q in zip(ring, ring[1:] + ring[:1])])
    _, hit = tree.query_nearest(mids, all_matches=False)
    return [sources[i][0] for i in hit]


def edges(tag, pts):
    """[(tag(i), (pts[i], pts[i+1]))] for the edges of a closed polygon: the `sources` for tag_edges."""
    return [(tag(i), (p, q)) for i, (p, q) in enumerate(zip(pts, pts[1:] + pts[:1]))]


if __name__ == "__main__":  # self-check: python -m mapmaker.geometry
    a, b = [(0, 0), (2, 0), (2, 2), (0, 2)], [(2, 0), (4, 0), (4, 2), (2, 2)]
    u = rings(shapely.union_all([polygon(a), polygon(b)], grid_size=GRID))
    assert len(u) == 1 and shapely.area(Polygon(u[0])) == 8  # shared edge: one ring, no seam
    tags = tag_edges(u[0], edges(lambda i: ("a", i), a) + edges(lambda i: ("b", i), b))
    assert sorted(set(t[0] for t in tags)) == ["a", "b"] and ("a", 1) not in tags and ("b", 3) not in tags
    shoelace = lambda r: sum(x1 * y2 - x2 * y1 for (x1, y1), (x2, y2) in zip(r, r[1:] + r[:1]))
    holed = rings(polygon([(0, 0), (6, 0), (6, 6), (0, 6)], [[(2, 2), (4, 2), (4, 4), (2, 4)]]))
    assert len(holed) == 2 and shoelace(holed[0]) > 0 > shoelace(holed[1])
    print("geometry ok")
