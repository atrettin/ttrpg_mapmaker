# Map Maker

A battlemap editor for tabletop RPGs that you share with a coding agent. The map is a plain XML file: you shape it
by hand in a browser GUI, and an agent (Claude Code, opencode, …) edits the same file directly to do bulk work like
filling a hall with rows of chairs. The GUI reloads live when the file changes. No AI is required: everything works
with hand-made images.

## Install

Python 3.11 or newer. Dependencies (Pillow, resvg-py, shapely) install automatically.

```sh
python3 -m venv .venv && .venv/bin/pip install -e .
```

## Use

```sh
mapmaker new mymap                       # mymap/main.map.xml, plus a starter library.xml and assets/
mapmaker serve mymap/main.map.xml        # opens the GUI at http://localhost:8765/ (--port, --no-browser)
mapmaker check mymap/main.map.xml        # validate; exit code 1 on errors
mapmaker render mymap/main.map.xml -o map.png --grid
mapmaker export mymap/main.map.xml -o map.dd2vtt     # Universal VTT, e.g. for Roll20
mapmaker asset add chair.png --kind sprite --desc "Wooden chair, front faces +y at rot=0"
```

`new` starts the library with a few materials (tiles, carpet, cave stone, concrete, water, brick, plaster, rock,
a dirt path, a cliff rim) and styles that use them, so the drawing tools work at once.

`render` and `export` refuse a map with errors unless you pass `--force`. `asset add --help` lists the import
options (seamless tiling, trimming, sizes).

Try the example: `mapmaker serve examples/cinema/main.map.xml`. Stairs in the lobby lead up to the projection booth,
and a trap door behind the screen leads down to a lit cave grotto (`grotto.map.xml`).

## The GUI

- **Toolbar:** the map switcher, the drawing tools, undo/redo, grid, snap, the Light toggle and zoom.
- **Left panels:** Layers (show/hide, lock, reorder, rename with a double-click), Classes, and Import images (drop
  files to add sprites, floors, walls or lines).
- **Right panels:** the Inspector for the selection, and Check, which lists validation messages.

### Keys

| Key | Action |
| --- | --- |
| V | Select and move |
| W | Room: click vertices or drag a rectangle |
| H | Hole in a room (a pillar or an abyss) |
| D | Door: click a straight wall edge |
| A | Area (a 2D-tiled polygon, e.g. a rug) |
| L | Line (a 1D-tiled path, e.g. stairs or a path) |
| S | Stamp instances of the chosen class |
| C | Smooth the selection; while drawing, the new shape |
| R / Shift+R | Rotate 90° / −90° |
| F | Flip |
| Cmd/Ctrl+D | Duplicate |
| Arrows | Nudge 0.05 cell; Shift: to the next snap grid line (a burst of nudges is one undo step) |
| Delete / Backspace | Delete the selection |
| Cmd/Ctrl+Z, Shift+Cmd/Ctrl+Z | Undo, redo |
| G | Grid |
| 0 | Fit the map to the window |
| Enter | Finish the shape being drawn |
| Esc | Leave edge editing; otherwise cancel drawing and deselect |
| Alt (while drawing or dragging) | Ignore the snap |

Drag empty space or use the middle mouse button to pan. Pinch or Ctrl/Cmd+wheel to zoom. The snap drop-down sets the
position step (1, 1/2, 1/4 or 1/8 cell, or off).

Tools for a hidden or locked layer are greyed out; the tooltip says why.
Each layer row also has a 💡 toggle for its lights (`light_visible` on `<layer>`; by default lights follow the eye, so a hidden layer's lights are off, though it still casts shadows).

### Editing shapes

- A selected line shows a handle on its edge at every vertex: drag it to set the line's width there. The line tapers
  between vertices (0.05 steps, Alt = free).
- Click an edge of a selected room, hole, area or line (or its midpoint handle) to edit just that edge: straight or
  curved (C), its wall, surface or material, or Delete it. Deleting splits a line, and merges the edge's two vertices in
  a closed shape. Esc or "← Back" returns to the whole shape.
- Doors go on straight edges.
- Materials are chosen in the Inspector: each material field has a Pick button that opens a picker with a search,
  an All / 2D / 1D filter and the map's own materials first. Every material can be used as floor, wall, area, line
  or surface.
- **Styles** are presets of materials, shown as thumbnails at the top of the Inspector for the selected room, hole,
  area or line (or, with nothing selected, for the active drawing tool). Click one to apply it, or to draw with it.
  Right-click it (or use its ⋯ button) to redefine it from the selection or delete it; + adds the selection as a
  new style. Styles live in `library.xml`; applying one copies its materials, so changing a style later leaves
  existing shapes alone.
- The Room, Hole, Area and Line tools draw with the style or materials you chose last for that kind of shape, else
  the library's first style of that kind, else what the last such shape in the map uses. A new hole takes its room's
  walls until you choose a hole style. Draw first and change the materials afterwards.

### Inspector

- **Nothing selected:** the map's settings: name, size, pixels per cell for exports, background and lighting.
- **A class** (click it in the Classes panel): variants, size, flags, drop shadow and light. A selected class is also
  what the Stamp tool places.
- **An element:** its attributes. The controls match the attribute type (checkboxes, sliders, dropdowns, colour
  pickers). Unset values show greyed with the inherited value; ↺ resets them. An object's Shadow and Light sections
  override its class per attribute.

### Lighting

- `ambient` on the map sets the light level (1 = fully lit, no lighting). Rooms, holes, lines and the background can
  override it. Lights and shadows only show where some `ambient` is below 1; the Light button toggles them.
- `ambient_color` tints the ambient light (default white): on the map for the rooms (a lava cavern: orange; rooms
  can override it in the room inspector), on the background for outside (moonlight: blue). Where lights shine, their
  own colour shows instead.
- `ao` on the map adds ambient occlusion (0 = off) near walls; lines and areas are shaded too. `ao_side` on a room,
  hole or edge limits it to the outside or inside (e.g. a raised stage), or turns it off with `none`. On a
  `blocks_sight` line it takes `left` or `right`.
- Soft shadows come from each light's size: shadows are cast from several points spread over it, so penumbras widen
  away from the wall. That, a light blur and the bounce fill light (walls re-lighting the shadows) are tuned on the
  map: `shadow_soft`, `bounce`, `bounce_points`, `bounce_reach`, `light_samples` (sliders in the map's Lighting
  section). The preview keeps the counts low; PNG export uses `export_bounce_points` and `export_light_samples`
  (Lighting (export only) section).
- **Debug → Show light rays** (top bar, GUI only, not saved) draws each light's radius (yellow), its size and shadow samples (green), a beam's angle (solid) and fade (dashed), its rays (orange),
  the bounce points (magenta dots) with their rays (cyan) and reach (dashed magenta).
- **Light sources:** a class's Light section makes it a light (a `<light>` child) with a radius, colour, intensity
  (0–2, exported as the `.dd2vtt` light intensity), size (diameter in cells, 0–2: wider penumbras) and shade: `circle`
  (an even disc with a sharp edge, a street lamp) or `beam` (a cone, a headlight: direction, angle, fade, starting
  width; it turns and flips with the object). `over="false"` draws the sprite over its own light, so a car is not lit by its
  own headlights (its bounce off the walls still reaches it). An object can override these per instance (`light="false"`, `light_radius`,
  `light_color`, `light_intensity`, `light_size`, `light_shade`, `light_azimuth`, `light_angle`, `light_fade`,
  `light_width`, `light_over`).

### Multiple floors

The drop-down next to the title switches between the project's maps (floors) and creates new ones. Double-click stairs
with a `link` to go to the other floor.

## Agent setup

The skill lives in [skills/mapmaker/SKILL.md](skills/mapmaker/SKILL.md). Link it where your agent looks for skills:

```sh
ln -s "$PWD/skills/mapmaker" ~/.claude/skills/mapmaker               # Claude Code
ln -s "$PWD/skills/mapmaker" ~/.config/opencode/skill/mapmaker       # opencode
```

The `mapmaker` command must be on the agent's PATH (activate the venv, or `pipx install -e .`).

## How it works

- `mapmaker/model.py` parses and validates the XML. It is the only code that understands the schema.
- `mapmaker/render.py` turns the model into SVG. The GUI shows it, and PNG export rasterises the same SVG with resvg.
  `lighting.py` adds lights, shadows and ambient occlusion; `geometry.py` wraps shapely.
- `mapmaker/export.py` writes `.dd2vtt`: the unlit image plus walls, doors, lights and the ambient level.
- `mapmaker/server.py` serves the GUI, writes edits atomically, and rejects stale writes (HTTP 409), so a GUI edit
  never overwrites an agent's change. The GUI then reloads and replays its edit.
- `mapmaker/web/` is the plain-JS GUI; `manipulators.js` implements the editing handles that classes declare.
- `mapmaker/assets.py` imports images (`asset add`, and the GUI's Import panel).

Design decisions are in [docs/PLAN.md](docs/PLAN.md). What is done and what is deferred is in
[docs/STATUS.md](docs/STATUS.md).

## Development

```sh
.venv/bin/pip install -e '.[dev]'                    # pytest, ruff, black, pyright
.venv/bin/ruff check . && .venv/bin/black --check .
.venv/bin/pyright
.venv/bin/python -m pytest -q
```
