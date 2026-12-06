# Development status

What works, what was deliberately left out, and known shortcuts. Design and reasoning live in
[PLAN.md](PLAN.md).

**Keep this file current:** when you implement a deferred item, move it to "Done" in the same
commit as the feature. When you defer something new, or take a shortcut, add it here.

## Done
- **MVP** (559352a): XML model + `check`, SVG/PNG render, `.dd2vtt` export (Roll20 import tested), `asset add`
  with seamless 1D/2D, `serve` GUI with live reload, stale-write protection (409 + replay), undo/redo,
  sprite variants, agent skill.
- Snap interval drop-down (1, 1/2, 1/4, 1/8 cell, off), remembered in localStorage.
- Creation tools refuse to add to a hidden or locked layer (or a locked base): the tool button greys out, its tooltip
  and the status bar say why; Cmd/Ctrl+D likewise.
- Arrow keys nudge the selection by 0.05 cell, Shift+arrow to the next line of the snap grid (at its first point); a burst of nudges (under 1 s apart) is one undo step.
- Lockable base layer: `<base locked="true">` (1a74310).
- Gentler mouse-wheel zoom, zoom slider, click the zoom % to fit the view (58b82a8).
- Class inspector: click a class to see and edit its variants (add, remove, reorder), size, flags, id and
  desc, or delete it. Instances get a variant picker.
- Walls as core + surface: mitred corners, each room's own face on shared walls, `surface`/`edges` per room, edge
  surfaces on `<area>` (rug fringe), mitred `<line>` joints.
- Material picker: every material field in the inspector (and the background) shows a thumbnail and a Pick
  button; the picker searches, filters All / 2D / 1D (preset from the field) and lists the map's own materials first.
  It replaced the Materials panel. Drawing tools need no picked material: a new shape takes the material last picked
  for that kind, else the last such shape's in the map, else the library's first of the matching tile.
- Styles: `<styles><style kind="room|hole|area|line" …materials/>` in the library, presets (no link from shapes).
  The inspector shows the kind's strip with rendered thumbnails (`/api/style.png`); click applies (or sets what the
  tool draws), right-click / ⋯ redefines from the selection or deletes, + adds one. A style naming an unknown
  material is a warning. Shortcut: thumbnails are cached for an hour by URL, so a re-imported material image shows
  in them only after a reload.
- Starter set: `mapmaker new` copies `mapmaker/starter/` (a library with ten materials and eight styles, one or
  more per kind, plus their images) into the project, so a first-time user can draw rooms at once.
- Paths and stairs as lines: `width` on `<line>`, the texture continues through bends, side `surface`/`edges`
  (railings, step lights). The cinema has tiered rows with three lit stair aisles.
- Multi-level linking: `link="other.map.xml#id"` on any element (checked by `check`), a map switcher with
  "New map…" in the toolbar, double-click or "Go to" follows a link (the browser's back button goes back). The cinema
  lobby has stairs up to a projection booth (booth.map.xml).
- Terrain blending: `blend="0.5"` on `<area>` fades its edge over that many cells (a blurred mask), so it merges
  into the floor beneath. An edge `surface` stays sharp.
- Line end caps: `fade="true"` on `<line>` fades both ends out (blurred centre-line mask; fade length ~ the band's widest width, not configurable). Toggle "Fade ends" in the inspector.
- Curves: `smooth="true"` on `<room>`, `<area>` and `<line>` draws a centripetal Catmull-Rom curve through the vertices (caves,
  round path bends). Smooth button / C key in the GUI (C while drawing makes the new shape smooth).
- Per-edge settings: `<edge i="…">` children of rooms, holes, areas and lines override `smooth` and the edge's
  material (room/hole `wall` and `surface`, area `surface`, line `material` and `surface`); `wall=""` leaves an edge
  open. The edge inspector deletes an edge too (Del): a line loses an end segment or splits in two, a closed shape
  merges the edge's two vertices.
- Any material fits any use (a 2d carpet as a line or wall, a 1d strip tiled on a floor); `tile` only says how the
  image was made. The SVG holds only the patterns a map uses.
  Doors work on straight edges of smooth rooms. GUI: select a shape, click one of its edges (or its midpoint
  handle) for the edge inspector; Esc / the back button / a click inside the shape returns. Vertex insert/remove
  in the GUI renumbers `<edge>` and `edges=`.
- `<line blocks_sight="true">`: the line's centre line (as drawn, smoothing included) casts shadows and exports in
  `objects_line_of_sight` (a stage curtain); GUI checkbox in the line inspector.
- Layer `light_visible` (default: follows `visible`): objects on a hidden layer emit no light unless `light_visible="true"`; 💡 button in the layers panel. A hidden layer's objects still cast shadows and block sight.
- Lights and shadows: `ambient="0.25"` on `<map>` darkens unlit areas in the render and the GUI; every object whose
  class has a `<light>` lights a radial falloff clipped to its visibility polygon (walls, closed doors and
  `blocks_sight` objects cast shadows; openings let light through), plus a faint coloured glow. Shadows are soft: each light has a size (`<light size>`, per object `light_size`) and casts its shadows from several points spread over it, so penumbras widen away from the wall, with a light blur over the steps (shortcut: the falloff, glow and bounce still come from the light's centre). Ambient light has a colour (`ambient_color` on `<map>` for rooms, overridable per `<room>`, and on `<background>` for outside and courtyards): a multiply pass over the ambient regions, masked by the same light cuts, so lights keep their own colour (shortcut: holes and lines have no colour override of their own). Lights take a shade: `circle` (an even disc with an edge as wide as the light) or `beam` (a cone with an angle, a linear angular fade drawn as nested wedges, and a starting width; it turns with the object; only walls inside it bounce; shortcut: `.dd2vtt` exports it as a point light, and a light sits at its object's centre, so a car's beam starts mid-car); `over="false"` on a light (per object `light_over`) draws the sprite over its own light: the sprite's silhouette is masked out of that light's cut and glow (its bounce still reaches it) and a cheap one-bounce fill light (up to 16 wall points re-lighting the shadows at 30%, each glowing from itself, weighted by the light reaching its wall, and spaced evenly along the lit walls rather than by angle; shortcut: a wall hit at a grazing angle gets fewer points than its length deserves) keeps them from going fully dark (all tunable on `<map>`: `shadow_soft`, `bounce`, `bounce_points`, `bounce_reach`, `light_samples`; GUI sliders; PNG export uses its own `export_bounce_points` and `export_light_samples`, so the preview stays fast); neither is in `.dd2vtt`. Light falls on room floors, areas and lines (a bridge over an abyss), and on the background with `<background lit="true">` (outdoor ground; GUI: "lit" checkbox); abyss holes stay dark, a walled hole on lit ground is lit at the background's ambient (a courtyard). `ambient` on a `<hole>` (inspector slider, inherits the room's) overrides that, and applies to everything drawn over the hole (stairs; also a bridge, trade-off); `ambient` on a `<line>` overrides whatever lies beneath its band (slider, "floor's" = beneath). `ambient` on a `<room>` (room inspector) or the `<background>` (Background panel) overrides the
  map's level there; the regions meet under the walls. A line catches light on its band with round joints. Labels
  are drawn on top of the darkness.
  Light editing in the GUI: a Light section (class: on/off, radius, colour, intensity; object: per-instance overrides `light`, `light_*`). Intensity (0-2) scales the cut and glow, and maps to the `.dd2vtt` light `intensity`.
  A "Light" toolbar toggle in the GUI; the `.dd2vtt` image stays unlit and carries the ambient in `environment` instead.
- Map inspector: with nothing selected the right-hand Inspector shows the map's name, width/height (cells),
  background and lighting settings.
- Ambient occlusion: `ao="0.4"` on `<map>` (0 to 1, default 0 = off) darkens room floors (and lit ground) near walls, closed doors and
  `blocks_sight` objects, more in corners and narrow gaps; baked into the PNG and `.dd2vtt` image, independent of `ambient`.
  `ao_side="outside"|"inside"` on a room, hole or `<edge>` casts it on one side of that outline only (`none`: not at all) (a raised stage shades the hall, not itself; a merge group uses its union; GUI: ao_side select). A `blocks_sight` line (or its `<edge>`) takes `ao_side="left|right"` (of travel, as `edges`): its shading is clipped to strips on that side of its segments; per-edge works on smooth lines too.
  Lines and areas are shaded too (rugs, paths, stairs and their side strips, from walls, closed doors, `blocks_sight`
  things and hole/room edges, honouring `ao_side`): the floor AO is drawn under the walls, and the same strokes
  (defined once, `<g id="aosrc">`, reused with `<use>`) are drawn again on top of each run of lines/areas in a layer,
  clipped to their outlines (`lighting.ao_use`), so a later object is not shaded. The floor AO is clipped to the lit ground minus the drawn lines and areas, so semi-transparent
  parts (a `blend` edge, `fade` caps, alpha textures) are shaded once. The run's AO stays pending across objects and layers and is
  flushed (one `<use>`) only when an object's box lands on it, and once before the lighting, so usually one extra `<use>`
  (about +10-25% render time). Shortcuts: objects (sprites) stay unshaded; area rims (`surface` strips outside the polygon)
  stay unshaded; an object's box is its sprites' hull plus 0.3 cells. GUI: the Inspector's Lighting
  section (shown with nothing selected) has sliders for the map's `ao` and `ambient`; the default value removes the attribute.
- Furniture drop shadows: `<class shadow="true|false">` (default `blocks_movement`) plus `shadow_opacity` (0-1, 0.5),
  `shadow_blur` (cells, 0.06), `shadow_distance` (cells, 0.085) and `shadow_angle` (degrees, 45 = down-right); an
  `<obj>` may override any of them. A soft offset shadow in map space (one SVG filter per distinct look), baked into
  the PNG but not into the `.dd2vtt` image. GUI: a Shadow section in the class and object inspectors.
- Typed inspector widgets: one attribute-type table in app.js drives checkbox / slider + number / dropdown /
  colour / text controls in the element and class inspectors; sliders commit on release.
- Stable inspector: each element type has one fixed control order (`SHOWN` in app.js), every control is always shown
  (unset ones greyed, not-applicable ones disabled with a tooltip, never hidden), unlisted attributes sit in a sorted
  "Other attributes" block (the old "add attribute" field is gone). Re-renders keep the scroll offset and the focused
  control (caret too) and skip rebuilding while a focused field holds unsaved typing.

- Room holes: `<hole>` inside `<room>` cuts the floor (evenodd path). By default walled like the room, facing out (a
  pillar, in the dd2vtt walls too); `wall=""` makes an abyss whose `surface` is a rim. Hole tool (H) in the GUI;
  moving a room moves its holes.
- Per-vertex line widths: `points="2,3,1.5 6,3,0.6"` (x,y,width) tapers a line; joints stay continuous, side surfaces
  follow the edges, smooth lines taper along the curve. Width handles on each vertex in the GUI.
- The cinema has a trap door down to a cave grotto (grotto.map.xml) showing curves, holes, tapering paths, blending
  and lights.
- Room merging: rooms with the same `merge="<group>"` get walls only on the outline of their union (holes included;
  each wall piece keeps its own room's wall, surface and `edges`). `blend` on a merged room fades its floor into the
  group's earlier rooms; outer walls stay hard. Booleans come from shapely (new dependency); `mapmaker/geometry.py`
  converts point lists to shapely and maps result edges back to the input edges. The grotto is now four merged halls
  with cavefloor, gravel, slate and moss floors.
- Nested floors: a room lying inside another room (not of its merge group) paints its floor on top of it, whatever
  the document order (`floor_order` in render.py). Otherwise floors follow document order.

## Deferred
Features left out of the MVP on purpose. Items marked *reserved* are already in the schema: `check` rejects them
with "not supported yet", so turning them on later doesn't change existing files.

### Schema and model
- **Composite / parametric classes** (*reserved*): `extends="scalable"` (and `polygon`), `<param>`, `if="…"`,
  `<area>`/`<line>` inside a class, class parameters as `<obj>` attributes. See PLAN.md, "Class model".
- A `<stairs>` element with up/down direction.
- **Texture offsets**: 2D tiles align to the map origin, so moving an area (the cinema rug) leaves the pattern in
  place and the area cuts through the middle of a tile. Needs a per-area (or per-material) pattern offset.
- **Surface thickness**: a thickness setting for surfaces, per path (`<line>`), with a per-edge override (`<edge i>`).
- **Hex grid.**

### Rendering and export
- **Sight and shadows on hidden layers** (open question): objects and `blocks_sight` lines on a hidden layer still
  block sight and cast light shadows (render and `.dd2vtt`). Should they follow the layer's visibility, perhaps via a
  separate layer attribute like `light_visible`? Undecided; behaviour unchanged for now.
- **AO opt-out per line/area**: with `ao` > 0 every line and area is shaded; water or glowing paths may want an
  attribute to stay unshaded.
- **Faster AO on lines/areas**: each extra AO `<use>` re-blurs the whole map; give each run its own blur filter
  limited to its bounding box (+3×AO_SPREAD).
- **GM / player export split**: `<layer gm="true">` and `<label>` are accepted, but both exports still include
  everything.
- **Window portals** in `.dd2vtt`.
- **Per-layer images for Roll20**: `.dd2vtt` holds one flattened image (visible layers only), so layers can't be
  toggled in the VTT. Option: export one transparent, map-sized PNG per layer next to the `.dd2vtt`; in Roll20 place
  them over the map and show/hide them by moving them to/from the GM layer.
- **Drop shadows in `.dd2vtt`** (Roll20): the export image has no drop shadows; options: bake them into the exported image behind an export option, or export them as a separate layer image.
- **PDF print.**
- **Line bands from shapely `buffer`** (cap and join styles) instead of the hand-made mitres in render.py.

### GUI
- **Unset slider display**: a label's `size` and a line's `width` show their slider at the minimum when unset; show
  the real default (or the material's thickness) greyed instead.
- **Class editor for composite classes**: draw them on the canvas in local space (needs composite classes first).
- **Prop editing** in the class inspector (shown read-only; edit them in the XML).
- **Door flip / door-swing manipulator.**
- **Safari performance**: the GUI is much slower in Safari than in Chrome on lit maps (masks, clip paths and
  blend modes of the lighting overlay); profile there, maybe rasterise the lighting layer.
- **Per-vertex corners**: a curved edge next to a straight one keeps a kink (intended, e.g. a bay window); a
  per-vertex tangent mode (`<vertex i>`) would plug into `_tangents` in render.py and `smoothEdges` in manipulators.js.
- **Multi-select, copy/paste.**
- **Z-order buttons** (Forward, Backward, Front, Back) to reorder any element within its layer, rooms in `<base>`
  too. Overlap follows document order only for now, which also decides which merged room lies on top.
- **Native window shell** (it's a browser tab for now).

### Tooling
- **JS/Python smoothing parity test**: a pytest running `smoothEdges` (manipulators.js) under node against
  `render.smooth`, so the two copies can't drift.
- **Diffusion `generate`**: agents use their own image tools plus `mapmaker asset add`; a command-hook design is
  the likely fit.
- **Global asset library** shared across projects.
- **MCP wrapper** around the CLI.

## Known shortcuts
Simplifications that work for now; revisit if they cause trouble.
- Inspector: unsaved typing in a field survives re-renders only while the selection keeps its index; an agent edit that
  inserts or removes an earlier element resets the field to the file's value.
- Mitres are clipped at 4× the offset, so very sharp corners look cut off ([render.py](../mapmaker/render.py)).
- A shared wall's core is drawn once per room (invisible, but the dd2vtt export also lists it twice).
- A T-junction (a room corner touching another room's wall) isn't joined: the corner's mitre just sits on top of the
  other wall's core, which looks right as long as both walls have the same thickness.
- A line's `width` stretches its image across instead of tiling it, so a very wide path distorts its texture.
- A tapered line stretches its image per segment by the segment's wider end, so the texture height jumps a little at
  each joint ([render.py](../mapmaker/render.py)).
- Line side surfaces cover the whole length; to rail only part of a path, split it into two lines.
- Doors must lie on a straight edge (`check` rejects curved ones; make the edge `<edge i smooth="false">`).
- Where two edges with different wall materials meet, both are mitred with their own thickness, so a thick and a
  thin wall leave a small step at the corner. A wall ending next to an open (`wall=""`) edge ends square.
- `<edge i>` indices are positional: an agent that inserts or removes points must renumber them (the GUI does).
- `check` tests hole vertices against the room's raw polygon, not its smooth curve, and doesn't detect holes that
  overlap each other or cross the room's outline between vertices ([model.py](../mapmaker/model.py)).
- Smooth curves are drawn with 8 points per edge, however long the edge ([render.py](../mapmaker/render.py)).
- A line with `ao_side` clips its AO to strips 2.5 cells wide beside each segment; where a line folds back closer than that
  with mixed left/right segments, one side's shading can reach the other arm.
- A hole cuts only its own room's floor: in a merge group, another room's floor still shows through it.
- Nested floors sort by containment depth per room: if a merge group's earlier room lies inside another room and a
  later one doesn't, the two swap where they overlap. Sort whole groups if that ever matters.
- A door on the seam between two merged rooms (no wall there) is not detected by `check`.
- Where a merged room's wall hands over to another room's wall at a convex union corner, both wall surfaces end
  square instead of mitred, leaving a ~2 px wedge of wall core at 80 ppc. Fix: pass one `edges` set for the whole
  ring to `_edge_surfaces` ([render.py](../mapmaker/render.py)).
- Blended merged rooms make the PNG raster noticeably slower (grotto: ~5 s → ~6.3 s); the SVG itself stays fast.
- Maps must sit directly in the project folder (no subfolders) for the switcher and links to find them.
- `.dd2vtt` exports only the map's `ambient`: Universal VTT has one global level, so per-room and background levels
  are lost there.
- Links are GUI/agent-only: Universal VTT has no way to link maps, so exports drop them.
- Undoing an edit made on another map first switches to that map.
- The server uses one global lock; fine for a single local user ([server.py](../mapmaker/server.py)).
- Wheel zoom caps each event's delta, because a macOS pinch and Ctrl+wheel are the same event. A very fast pinch is
  capped a little too ([app.js](../mapmaker/web/app.js)).
- Renaming a class updates only the open map; other maps in the project keep the old name (`check` flags them).
  Renaming a library class takes two undo steps (library, then map).
