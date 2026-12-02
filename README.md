# Map Maker

A battlemap editor for tabletop RPGs that you share with a coding agent. The map is a plain XML file:
you shape it by hand in a browser GUI, and an agent (Claude Code, opencode, …) edits the same file
directly to do bulk work like filling a hall with rows of chairs. The GUI reloads live when the file
changes. No AI is required: everything works with hand-made images.

## Install
```sh
python3 -m venv .venv && .venv/bin/pip install -e .   # Python 3.11+; deps: Pillow, resvg-py
```

## Use
```sh
mapmaker new mymap                       # mymap/library.xml, mymap/main.map.xml, mymap/assets/
mapmaker serve mymap/main.map.xml        # opens the GUI at http://localhost:8765/
mapmaker check mymap/main.map.xml
mapmaker render mymap/main.map.xml -o map.png --grid
mapmaker export mymap/main.map.xml -o map.dd2vtt
mapmaker asset add chair.png --kind sprite --desc "Wooden chair, front faces +y at rot=0"
```
Try the example: `mapmaker serve examples/cinema/main.map.xml`. Stairs in the lobby lead up to the projection
booth, and a trap door behind the screen leads down to a lit cave grotto (`grotto.map.xml`).

**GUI keys:** V select · W room · H hole (pillar/abyss in a room) · D door · A area · L line · S stamp · R rotate 90° (Shift: −90°) · F flip · C smooth (also while drawing) ·
Cmd/Ctrl+D duplicate · arrows nudge 0.05 cell (Shift: to the next snap grid line; a burst is one undo step) · Delete · Cmd/Ctrl+Z / Shift+Cmd/Ctrl+Z undo/redo ·
G grid · Light toggles lights and shadows (maps with an `ambient` < 1, on the map, a room, a hole, a line or the background) · 0 fit view · snap drop-down = position step (1, 1/2, 1/4, 1/8 cell or off), Alt while drawing/dragging = off-grid. Drag empty space or use the middle mouse button to pan;
pinch or Ctrl/Cmd+wheel to zoom.
A selected line shows a small handle on its edge at every vertex: drag it to set the line's width there
(it tapers; 0.05 steps, Alt = free).
Click an edge of a selected room, hole, area or line (or its midpoint handle) to edit just that edge: straight or
curved (C), its wall/surface/material, or Delete it (a line splits, a closed shape merges the edge's two vertices);
Esc or "← Back" returns to the whole shape. Doors go on straight edges. Every material can be used as floor, wall,
area, line or surface. With nothing selected the Inspector shows the map's settings (name, size, pixels per cell for exports, background, lighting): lighting sets the map's `ambient` (1 = fully lit, no lighting; rooms and the background
can override it) and `ao` (0 = off; lines and areas are shaded too; `ao_side` on a room, hole or edge limits it to the outside or inside, e.g. a raised stage, or turns it off with `none`; on a `blocks_sight` line, to its left or right).
Click a class to edit it (variants, size, flags, drop shadow) in the Inspector and to stamp it. Inspector controls match the attribute type (checkboxes, sliders, dropdowns, colour pickers); an object's Shadow section can override its class's shadow per attribute.
**Light**: the class inspector's Light section ticks a class into a light source (a `<light>` child; unticking removes it) and sets its radius, colour and intensity (0-2; the `.dd2vtt` light intensity). An object's Light section overrides them per instance (`light="false"`, `light_radius`, `light_color`, `light_intensity`); the class values show greyed, ↺ goes back to them. Lights only show where some `ambient` < 1 (on the map, a room, a hole, a line or the background).
The dropdown next to the title switches between the project's maps (floors) and creates new ones; double-click
stairs with a `link` to go to the other floor.

## Agent setup
The skill lives in [skills/mapmaker/SKILL.md](skills/mapmaker/SKILL.md). Link it where your agent looks for skills:
```sh
ln -s "$PWD/skills/mapmaker" ~/.claude/skills/mapmaker               # Claude Code
ln -s "$PWD/skills/mapmaker" ~/.config/opencode/skill/mapmaker       # opencode
```
The `mapmaker` command must be on the agent's PATH (activate the venv, or `pipx install -e .`).

## How it works
- `mapmaker/model.py` parses and validates the XML (the only code that understands the schema).
- `mapmaker/render.py` turns the model into SVG; the GUI shows it, and PNG export rasterises the same SVG.
- `mapmaker/server.py` serves the GUI, writes edits atomically, and rejects stale writes (HTTP 409) so a GUI
  edit never overwrites an agent's change; the GUI then reloads and replays its edit.
- `mapmaker/web/` is the plain-JS GUI; `manipulators.js` implements the editing handles that classes declare.

Design decisions are in [docs/PLAN.md](docs/PLAN.md); what is done and what is deferred is in [docs/STATUS.md](docs/STATUS.md).

## Test
```sh
.venv/bin/pip install pytest && .venv/bin/python -m pytest
```
