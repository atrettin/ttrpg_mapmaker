---
name: mapmaker
description: Create and edit tabletop RPG battlemaps stored as Map Maker XML (*.map.xml + library.xml). Use when the user asks to build, fill, rearrange or check a battlemap, add rooms/doors/furniture, import sprites or textures, or export a map to PNG or Universal VTT (.dd2vtt).
---

# Map Maker

A map is plain XML that you edit directly. The user may have the GUI (`mapmaker serve`) open on the same
file; it reloads automatically when you write, so make focused edits, not whole-file rewrites of unrelated parts.

## Workflow
1. Read the map file **and** the `library.xml` it includes. Class and material `desc` attributes tell you what each
   thing is and which way it faces. Pick classes by their desc, not by guessing from the id.
2. Edit the XML. For many repetitive elements (rows of chairs, rocks), writing a short script that prints the
   `<obj>` lines is fine, but paste them into the right `<layer>`.
3. Run `mapmaker check <map.xml>` after every edit and fix all errors. Warnings mean missing descs.
4. Optional: `mapmaker render <map.xml> -o /tmp/preview.png --grid` if you can look at images. Not required:
   the XML is the truth, and reasoning over coordinates is usually enough.

## Coordinates
- Units are **grid cells**. Origin is top-left, x grows right, **y grows down**. Fractions are allowed.
- `<obj x y>` is the object's anchor, which is the **centre** of its sprite by default. A 1×1 object filling cell (3,4) is
  `x="3.5" y="4.5"`. A 2×2 object covering cells 3–4 × 4–5 is `x="4" y="5"`.
- `rot` is in degrees, **clockwise**, around the anchor. Convention: at `rot="0"` an object's front faces **+y (down)**,
  unless its class desc says otherwise. To face up (toward smaller y) use `rot="180"`, right is `270`, left is `90`.
- Room/area/line vertices usually sit on integer grid points.

## File layout
```
project/
  library.xml       <library><materials>…</materials><styles>…</styles><classes>…</classes></library>  (shared by all maps)
  main.map.xml      a map; more *.map.xml for more maps/floors (all directly in the project folder)
  assets/           images
```

## Schema (version 1)
```xml
<map version="1" name="Cinema" width="32" height="18" ppc="70" ambient="1">  <!-- size in cells; ppc = export px per cell (default 70, as Roll20); ambient: see Lights -->
  <include src="library.xml"/>                                       <!-- materials + classes; local ones override -->
  <materials> … </materials>   <styles> … </styles>   <classes> … </classes>   <!-- optional map-local definitions -->
  <base>                                                             <!-- locked="true": GUI can't select it; edit freely anyway -->
    <background color="#1b1b1b"/>                                    <!-- or material="<material>"; lit, ambient, ambient_color: see Lights -->
    <room id="hall" floor="carpet" wall="brick" points="1,1 21,1 21,17 1,17" desc="..."/>
    <room id="cave" floor="stone" wall="rock" smooth="true" points="...">
      <edge i="2" smooth="false" wall="brick"/>                      <!-- per-edge override: edge 2 straight, brick -->
      <hole points="4,4 5,4 5,5 4,5" desc="Pillar"/>                 <!-- cut out of the floor, walled like the room -->
      <hole wall="" surface="cliff" smooth="true" points="..."/>     <!-- wall="": an abyss, the background shows -->
    </room>
    <door kind="door" from="21,8" to="21,10"/>                       <!-- kind: door | opening -->
  </base>
  <layer id="furniture" name="Furniture" visible="true" locked="false">   <!-- drawn in document order; a hidden layer emits no light unless light_visible="true" -->
    <obj class="chair" x="6.5" y="6.5" rot="180"/>
    <area material="rug" points="24,8 28,8 28,12 24,12" surface="tassel" edges="1,3"/>  <!-- 2D-tiled polygon; optional edge strip -->
    <area material="grass" points="2,12 8,12 8,16 2,16" blend="0.5"/>  <!-- soft edge 0.5 cells wide (terrain) -->
    <line material="curtain" points="5,2.8 17,2.8" flip="true"/>   <!-- 1D-tiled polyline -->
    <line material="stairs" points="11,5.5 11,15.5" width="2" surface="aislelight"/>  <!-- path/stairs; optional side strips -->
    <line material="stairs" points="4,5,2 4,9,1.5 6,12,0.8"/>   <!-- x,y,width: per-point width, the path tapers -->
    <line id="up" material="stairs" points="24,6 30,6" link="upper.map.xml#down"/>  <!-- leads to element "down" of another map -->
    <area material="water" smooth="true" points="3,3 7,2 8,6 4,7"/>   <!-- smooth: a curve through the points (also room, line) -->
    <label x="26" y="12" text="Lobby" size="0.6"/>
  </layer>
  <layer id="gm" name="GM notes" gm="true"> … </layer>             <!-- GM-only content (labels, secrets) -->
</map>
```
Library definitions:
```xml
<material id="carpet" src="assets/carpet.png" tile="2d" size="2" desc="..."/>      <!-- size: cells per tile -->
<material id="brick" src="assets/brick.png" tile="1d" thickness="0.3" surface="plaster" desc="..."/>  <!-- 1d: walls, lines, surfaces -->
<material id="plaster" src="assets/plaster.png" tile="1d" thickness="0.05" desc="..."/>
<!-- Any material may be used anywhere. `tile` says how its image was made: 2d tiles both ways (floors, areas),
     1d is a strip (walls, lines, surfaces). Used as a strip, a 2d image is squeezed to `thickness` (default 0.25)
     and `size` long; used on a floor, a 1d image tiles at its own aspect. Pick by the look you want. -->
<styles>                                              <!-- presets of materials, in the order the GUI shows them -->
  <style id="hall" kind="room" floor="tiles" wall="brick" surface="plaster" desc="..."/>
  <style kind="hole" wall="" surface="cliff"/>        <!-- an abyss -->
  <style kind="line" material="dirtpath"/>
</styles>
<!-- A style sets only materials: kind="room" floor/wall/surface, "hole" wall/surface, "area" material/surface,
     "line" material/surface (area and line styles need a material). Applying one sets these on the shape and
     removes the kind's others; per-edge overrides stay. Shapes store plain materials, never a style reference, so
     changing a style changes no existing shape. The first room, area and line style is what the GUI's tool draws by default; a new hole takes its room's walls.
     To build "a room in the hall style", copy its attributes. -->
<class id="chair" blocks_movement="true" blocks_sight="false" shadow="true" desc="What it is; which way its front faces at rot=0.">
  <sprite w="1" h="1">                                <!-- size in cells; centred on the anchor unless x/y given -->
    <variant src="assets/chair_a.png"/>               <!-- several variants: each instance picks one stably -->
    <variant src="assets/chair_b.png"/>
  </sprite>
  <!-- Drop shadow (default: on when blocks_movement): shadow="true|false", shadow_opacity 0-1 (0.5), shadow_blur
       cells (0.06), shadow_distance cells (0.085), shadow_angle degrees (45 = down-right, 90 = down). An <obj> may
       set any of these too and wins over its class. Not in the .dd2vtt image. -->
  <light radius="4" color="#ffcc88" intensity="1" size="0.3"/>   <!-- optional (color white, intensity 0-2 default 1, size = diameter in cells 0-2 default 0.3: bigger = wider penumbras); shade="circle" lights an even disc with a sharp edge (street lamp); shade="beam" a cone (headlight): azimuth = direction in degrees (90 = down, turns with the obj's rot and mirrors with its flip), angle 1-180 (default 60), fade 0-90 degrees beyond it (default 10), width = cells wide at the light (default 0); over="false" draws the sprite over its own light, so the light does not fall on its own object (a car under its headlights, a lamp head), default true (a torch flame glows); lights the render when ambient < 1, exported to .dd2vtt -->
  <prop key="material">velvet</prop>                  <!-- free-form notes -->
</class>
```

### Rules worth knowing
- **Rooms**: each `<room>` polygon gets a floor fill and walls along all of its edges. Walls automatically face
  *into* the room (the top edge of a 1D image is its "front"); `flip="true"` on a room makes them face out. Overlapping
  rooms are **not** merged unless they share a group: draw an L-shape as one polygon. Two rooms sharing an edge both
  draw that wall, and each gets its own surface on its side. Where floors overlap, a room lying entirely inside
  another room paints its floor on top (a dais or stage drawn inside a hall), whatever the order in the file;
  otherwise the later room in the file lies on top.
- **Merged rooms**: rooms with the same `merge="<group>"` (any name) get walls only on the outline of their union,
  so they read as one space with several floors: cave halls, a hall with a carpeted dais. Let them overlap. Each wall
  piece keeps its own room's wall, surface and `edges`; holes (pillars, abysses) work as usual. Later rooms lie on
  top where they overlap. `blend="<cells>"` on a merged room fades its floor into the group's earlier rooms across
  the seam (outer walls stay hard); `blend` without `merge` is an error.
- **Wall = core + surface.** The wall material is the body (e.g. bare brick, centred on the edge). Its `surface`
  attribute names a thin 1d material (plaster, wood panelling) drawn over the core's room-facing side. Corners are
  mitred. A room can override it: `surface="wood"`, or `surface=""` for bare walls.
- **`edges`** (on `<room>` and `<area>`) limits the surface to some edges: edge *i* runs from point *i* to point *i+1*
  (the last one back to point 0), e.g. `edges="0,2"`. Missing = all edges, `edges=""` = none. A wall's core is always on every edge.
- **Area surfaces** sit just outside the polygon, e.g. a rug's fringe: `surface="tassel" edges="1,3"`.
  For every surface, the top edge of its image faces into the polygon.
- **Terrain blending**: `blend="<cells>"` on `<area>` (a non-negative number) fades the area's edge into whatever
  lies beneath (mud on grass, sand on stone) over about that width, centred on the outline. 0 or missing = hard
  edge. The area's edge `surface` is not blended. An area narrower than about 2× its blend never reaches full
  opacity.
- **Holes**: a `<hole points=…>` inside a `<room>` cuts its polygon out of the floor. By default it gets the room's
  wall (and the room's `surface` override), facing out of the hole into the room: a pillar. `wall="<1d>"` picks
  another wall; `wall=""` means none, an abyss where the background shows through; its `surface` is then a rim strip
  on the floor around it (the image's top edge facing the hole). `smooth`, `edges`, `id`, `link` and `desc` work as on
  rooms. `check` requires the whole hole inside the room's (unsmoothed) polygon. Pillar walls block sight in dd2vtt.
- **Doors** must lie exactly on a room edge. They cut that wall (in every room that has the edge). `opening` = gap only.
- **Lines**: the front of the 1D image faces the left of the direction of travel (first point → last). `flip="true"`
  turns it to the other side. Example: a line drawn left-to-right faces up; add flip to face down.
- **Paths and stairs are lines**: a 1d material whose image is the cross-section (x = along the path, one tile = one
  step or stretch of path). The texture runs on through bends, which are mitred. `width` overrides the material's
  thickness (the image is stretched across). `surface` puts a strip inside the band along its sides (railings, edge
  lights, verges); `edges="0"` = left side only, `"1"` = right side only (of travel). Draw stairs from bottom to top.
- **`fade="true"`** on a `<line>` fades both end caps out softly (a trail that peters out, a stream into the ground).
- **Tapered lines**: a line point may carry a third value, the band's width there: `points="2,3,1.5 6,3,0.6"` narrows
  from 1.5 to 0.6 (a path that narrows, a river mouth). Points without one use `width` (or the material's thickness).
  Side surfaces follow the tapered edges; on a smooth line the width tapers along the curve. Only `<line>` takes it.
- **Floors are maps, linked**: each floor is its own `*.map.xml`. `link="upper.map.xml#down"` on any room, door,
  area, line, obj or label says it leads there; `#down` is the `id` of the element you arrive at (give it one), and
  without `#id` it just opens that map. Link stairs both ways, and draw them on the same spot on both floors. `check`
  verifies that the file and the id exist. The GUI follows links on double-click; exports ignore them.
- **`smooth="true"`** (on `<room>`, `<area>`, `<line>`) draws a curve that passes through every vertex instead of
  straight edges: caves, ponds, winding paths. Add vertices where the curve should bend more tightly. `edges` still
  counts the original edges. Doors need a straight edge: in a smooth room, make that edge straight with `<edge>`.
- **`<edge i="N">`** (child of `<room>`, `<hole>`, `<area>`, `<line>`) overrides edge N (point N → N+1, the last one
  of a closed shape back to point 0; on a line, segment N). Write only what differs: `smooth="true|false"` (a curved
  edge in a plain room is a bay window; a straight edge in a cave takes a door), `wall` (room/hole; `wall=""` = no
  wall there, an open side), `surface` (room/hole/area; overrides `edges` for that edge, `""` = none), `material`
  (line: this segment's material, e.g. stairs turning on a carpet platform) and `surface` (line: this segment's side
  strips, `""` = none, e.g. no aisle lights on the platform), `desc`. Curved edges meet each other
  smoothly; a curved edge next to a straight one keeps a corner. **When you insert or remove points, renumber the
  `<edge i>` children and `edges=` so they stay on the same segments.**
- **Lights**: `ambient` on `<map>` (0 to 1, default 1) is the light level away from lights; 1 means no lighting at
  all. A `<room ambient>` sets its own floor's level (a bright lobby on a dark night), `<background ambient>` the
  level outside the rooms and in room holes; both default to the map's. `ambient_color` (`#rrggbb`, default white)
  tints that ambient light: on `<map>` for the rooms (a lava cavern: `#ff8040`), overridable per `<room>`; on
  `<background>` for outside and courtyards (moonlight: `#8090ff`), which is not the rooms' default. Lit areas keep
  their lights' colour; holes and lines take the colour beneath them. A tint alone (ambient 1) still darkens nothing. Below 1, every `<obj>` whose class has a `<light radius color>` lights its surroundings, unless its layer's light is off (`<layer light_visible>`, default = `visible`; a hidden layer still casts shadows). Walls, closed doors,
  `blocks_sight` objects (their first sprite's rectangle) and `<line blocks_sight="true">` (its centre line, e.g. a
  curtain) cast shadows; openings let light through; an object
  never shadows its own light. Light falls on room floors and on every `<area>` and `<line>` (a bridge over an
  abyss, a path outside). The background stays at ambient unless it is ground: `<background lit="true">` (a
  street, a yard: lanterns outside a building); abyss holes (`wall=""`) stay dark either way, while a walled hole on lit ground is outdoors (an inner courtyard: lit, at the background's `ambient`). Shadows have soft edges (penumbras from the light's `size`, widening away from the wall) and a weak fill light bounced off nearby walls, so they are never fully black. Tune them on `<map>`: `shadow_soft` (extra edge blur in cells, 0–0.05, default 0.01), `bounce` (fill strength, 0–1, default 0.3, 0 = off), `bounce_points` (wall points that re-light, 0–16, default 16), `bounce_reach` (their reach as a fraction of the light's radius, 0–1, default 0.6) and `light_samples` (points over each light that cast shadows, 1–5, default 3). Those two counts are for the GUI preview; PNG export uses `export_bounce_points` (0–64, default 32) and `export_light_samples` (1–16, default 10). A torch is a class with a sprite and a light. The `.dd2vtt` image stays unlit (the
  VTT lights it from the exported lights and the map's ambient; per-room, hole, line and background levels are not exported).
  `ambient` on a `<hole>` sets the light level of the hole's area (default: the room's; a stair well down into a
  cellar: `<hole ambient="0.3">`), and everything drawn over the hole gets that level too (stairs, a bridge: the
  darkness works by region). `ambient` on a `<line>` sets its level over its whole band, whatever lies beneath
  (a bright bridge over a dark hole: set `ambient` on the bridge line; later lines cover earlier ones). Lights still
  add on top of all of these.
- **Ambient occlusion**: `ao` on `<map>` (0 to 1, default 0 = off, try 0.4) darkens floors near walls, closed doors
  and `blocks_sight` objects, more in corners and narrow gaps. It works at any `ambient`. `<line>` and `<area>`
  (paths, stairs with their side strips, rugs) are shaded like the floor they lie on; `<obj>` sprites are not. `ao_side` on a `<room>`, `<hole>` or `<edge i>` (`both` default, `outside`, `inside`, `none`; relative to
  the polygon, an `<edge>` overrides its element) limits the shading from those walls to one side: a raised stage in
  a hall is `ao_side="outside"` (shades the hall floor, not its own top); `none` turns it off for those walls. On a
  hole, `inside` only shows where something lit lies inside it (a courtyard on lit ground, an area or line).
  On a `blocks_sight` `<line>` (or its `<edge i>`, a segment) `ao_side` is `both`, `none`, `left` or `right` of the direction
  of travel (the same sides as `edges="0"`/`"1"`); `inside`/`outside` are errors on lines, `left`/`right` on rooms.
- **2D tiles** align to the map origin, so a material meant as one picture (a rug) needs an area on its tile grid.
- **Thickness** of walls and lines is **centred** on the edge/polyline: a wall with `thickness="0.3"` covers 0.15 cells
  on each side, so keep objects at least thickness/2 inside a room's edge.
- `desc` may go on any element. Put it on instances that matter to the story ("trapped chest"). When a bulk edit
  removes elements that carry a `desc` or `id`, carry that information over to their replacements or ask the user.
- `check` validates structure and references only. It does **not** detect overlapping objects, objects inside walls or
  objects outside rooms, so verify layouts by reasoning over coordinates (sprite size = footprint).
- Any element may have an `id`. On `<obj>` everything except `class`, `x`, `y` is optional (`rot` defaults to 0).
- Writing the whole file is fine; the GUI reloads after any change and recovers on its next poll if it caught a half-written file.
- `<obj>` may override its class's light: `light="false"` turns this instance's light off, `light_radius` (> 0), `light_color` (`#rrggbb`), `light_intensity` (0-2), `light_size` (0-2), `light_shade` (`none`, `circle`, `beam`), `light_azimuth`, `light_angle`, `light_fade`, `light_width`, `light_over`. `light="true"` on a class without `<light>` is a `check` error (add the `<light>` to the class). Intensity scales the light's cut into the darkness (above 1 only brightens the glow) and is exported as the `.dd2vtt` light `intensity`.
- `<obj>` may override its class's drop shadow with `shadow`, `shadow_opacity`, `shadow_blur`, `shadow_distance`, `shadow_angle` (ranges: opacity 0-1, the rest >= 0; `check` errors otherwise).
- `variant="N"` on an `<obj>` pins a specific variant (0-based). Optional: `scale`, `flip="true"` (mirror), `id`.
- **Not supported yet** (check rejects them): `extends` other than `object`, `<param>`, `if=`, area/line inside a class,
  unknown `<obj>` attributes. Don't invent attributes. Unknown elements are ignored with a warning.

## CLI
```
mapmaker new <dir>                                  # scaffold a project, with a starter library (10 materials, 8 styles)
mapmaker check <map.xml>                            # validate; exit 1 on errors (file:line in messages)
mapmaker render <map.xml> -o out.png [--grid]
mapmaker export <map.xml> -o out.dd2vtt             # Foundry / Roll20 importers read this
mapmaker asset add <image> --kind floor|wall|line|sprite [--id ID] [--desc "..."] [--seamless 1d|2d]
                   [--trim] [--width CELLS] [--thickness CELLS] [--size CELLS] [--class EXISTING] [--map FILE]
mapmaker serve <map.xml>                            # the GUI, for the human
```
`asset add` copies the image into `assets/` and registers it in `library.xml`. Use `--class X` to add another variant
to class X. If you created an image with your own image tool, import it this way instead of hand-writing paths.
Always give classes a `--desc` that states what the object is and which way its front faces.
