# TTRPG Map Maker — Architecture & MVP Plan

## Context
The goal is a battlemap editor where a person (using a GUI) and a coding agent (Claude Code or opencode, editing XML) work on the same map file. The XML file is the single source of truth. The GUI handles fine adjustments, and the agent does bulk layout cheaply without vision models. The app must work fully without AI and run on macOS, Linux and Windows desktops. The project folder is empty, so this is a greenfield build.

## Decisions (from the Q&A)
| Topic | Decision |
|---|---|
| GUI shell | Local web app: `mapmaker serve` starts a localhost server and the user opens it in a browser |
| Stack | Python 3.11+ backend; vanilla JS ES modules frontend (no build step, no framework) |
| Rendering | SVG; maps stay at a few hundred objects, so WebGL is not needed |
| Sync | The XML file is the truth. The GUI writes after every edit (atomic tmp+rename) and polls the file's mtime every 500 ms to reload external edits. Last write wins. |
| Geometry | Square grid. Vertices snap to the grid by default; holding Alt places them freely. `smooth="true"` turns a room, area or line into a Catmull-Rom curve through its vertices (caves, round bends). |
| Export | PNG + Universal VTT (`.dd2vtt`) |
| Agent API | `mapmaker` CLI + one `SKILL.md` that documents the schema. The agent edits the XML directly. No MCP server. |
| Assets | Project folder: `assets/` + shared `library.xml` + many `*.map.xml` (see Robustness essentials) |
| Diffusion | Deferred past the MVP. Agents can use their own image tools and run `mapmaker asset add`. |
| Seamless | `asset add --seamless 1d|2d` does offset-and-blend (2D) or an end cross-fade (1D) with Pillow |
| Properties | Typed `blocks_movement`, `blocks_sight` and `light` (radius, color) feed the dd2vtt export. Everything else is free-form `<prop>`. |
| MVP extras | Undo/redo, random sprite variants per class |

## Key architectural choice: one renderer
Python turns the map model into SVG (`render.py`), and every consumer uses that SVG:
- GUI: the server returns the SVG and the browser shows it inline, with interaction handles on top. During a drag the client moves the element locally. On drop it edits the XML DOM (native `DOMParser`/`XMLSerializer`, which keeps the agent's comments), PUTs the full text, and gets fresh SVG back.
- CLI PNG: the same SVG is rasterised with `resvg-py`. It ships as a wheel with no native cairo dependency, so it stays portable.

This keeps the GUI and the exports pixel-identical, and the only XML/geometry logic lives in Python.

Dependencies: `Pillow`, `resvg-py`. Everything else uses the stdlib (`http.server`, `xml.etree`, `argparse`, `json`).

## XML schema (draft)
```xml
<map name="Cinema" width="40" height="30" ppc="100">   <!-- grid cells; ppc = pixels per cell for export -->
  <materials>
    <material id="carpet" src="assets/carpet.png" tile="2d" size="2"/>      <!-- one tile spans 2 cells -->
    <material id="brick"  src="assets/brick.png"  tile="1d" thickness="0.3" surface="plaster"/>  <!-- core + default surface -->
    <material id="curtain" src="assets/curtain.png" tile="1d" thickness="0.2"/>
  </materials>
  <classes>
    <class id="chair" extends="object" blocks_movement="true"
           desc="Cinema seat with armrests, one cell. Front (where you sit) faces +y at rot=0.">  <!-- extends defaults to "object" -->
      <sprite x="0" y="0" w="1" h="1">                               <!-- children are in class-local cells -->
        <variant src="assets/chair_a.png"/><variant src="assets/chair_b.png"/>
      </sprite>
      <prop key="note">velvet</prop>
    </class>
    <class id="lamp"><sprite w="1" h="1"><variant src="assets/lamp.png"/></sprite><light radius="4" color="#ffcc88"/></class>
  </classes>
  <base>
    <background color="#1b1b1b"/>                        <!-- or material="grass" (2d tiling); covers the whole map under rooms; default #000 -->
    <room id="hall" floor="carpet" wall="brick" points="0,0 20,0 20,15 0,15"/>
    <room id="lobby" floor="tiles" wall="brick" points="20,5 30,5 30,12 20,12"/>
    <door kind="door|opening" from="20,7" to="20,9"/>   <!-- cut from any wall it lies on -->
  </base>
  <layer id="decor" name="Decor" visible="true" locked="false">
    <area material="rug" points="2,2 6,2 6,5 2,5"/>       <!-- 2D tiling without walls -->
    <line material="curtain" points="1,1 19,1" flip="false"/>   <!-- 1D tiling; flip = swap front/back -->
  </layer>
  <layer id="furniture" name="Furniture">
    <obj class="chair" x="3" y="4" rot="0"/>             <!-- reserved attrs: id class x y rot scale flip variant desc; any other attr = class param value -->
    <obj class="chair" x="9" y="4" rot="0" desc="The cursed seat; whoever sits here sees the ghost film."/>
  </layer>
</map>
```
- Coordinates are in grid cells and may be fractional. Layers render in document order.
- Missing `variant`: pick one deterministically from a hash of (class, x, y), so renders are stable and need no randomness in the file.
- **1D orientation**: by convention the top edge of a 1D image is its "front"/"inside". For `<line>`, the front faces the left of the direction of travel (from the first point to the last), and `flip="true"` turns it to the other side. For walls, the renderer computes the polygon winding and orients every segment so the front faces into the room, whatever order the points were drawn in. `flip="true"` on a `<room>` makes its walls face outward instead. Doors have no flip in the MVP; it comes back with a door-swing manipulator. In the GUI this is one "Flip side" toggle in the inspector, plus the F key.
- The renderer derives walls from room edges minus `door` intervals. One band engine draws every 1D strip: an edge (or polyline segment) becomes a quad in its local frame with mitred ends at corners and square ends at door cuts and line ends. Lines carry the pattern on across segments (each segment's pattern is shifted by the length before it), so a `<line>` with `width` and side `surface` strips doubles as a path or a stairway.
- **Wall = core + surface.** The wall material is the core, centred on the edge. A thin surface material (default: the wall material's `surface=`, override on the room, `""` = none) lies over the core's room-facing side. All cores are drawn before all surfaces, so corners and shared walls show each room's own face. `edges="0,2"` limits the surface to some edges (edge i: point i → i+1). The same engine draws `<area surface="tassel" edges="1,3">` just outside an area's edges (rug fringe). The top edge of a surface image always faces into the polygon.

## Robustness essentials (found in review, cheap, in the MVP)
- **Format version:** `<map version="1">`. `check` refuses versions it doesn't know, and future migrations are keyed on it.
- **Stale-write protection:** a GUI PUT carries the file hash it was based on (`If-Match`). If the agent wrote the file in between, the server returns 409, and the GUI reloads and replays its single pending attribute change on the fresh DOM. Without this, a drag that lands just after an agent write silently erases the agent's work.
- **Canonical formatting:** the server re-indents on every write (`ET.indent`, comments kept), one element per line. Diffs stay clean in git, and agents get short, greppable lines instead of a single XMLSerializer blob.
- **Anchor convention:** an `<obj>`'s x,y is its class's local origin, and rotation is about that origin. A sprite imported by `asset add` is centred on the origin, so a 1×1 chair in cell (3,4) is `x="3.5" y="4.5"`. The GUI snaps objects to cell centres by default; holding Alt places them freely. This has to be fixed now, because changing it later would move every object in every existing map.
- **Rooms vs merging:** each room draws its own walls, and overlapping rooms are not merged unless they share a `merge="<group>"`: then walls run only on the outline of their union (computed with shapely, via `mapmaker/geometry.py`), and `blend` on a merged room fades its floor into the group's earlier rooms.
- **Project layout:** a project folder holds `assets/`, `library.xml` (the `<materials>` and `<classes>`) and any number of `*.map.xml` files. A map pulls in the library with `<include src="library.xml"/>` and may also define local materials/classes; a local id overrides a library id. Multi-floor buildings are just several maps, joined by `link="other.map.xml#id"` on any element (stairs, a trapdoor); the GUI switches between the project's maps and follows links. `mapmaker new` scaffolds `library.xml` + `main.map.xml`, and `asset add` registers into `library.xml` by default (`--map` registers into the map instead). The GUI's file watcher watches the map and its includes.
- **GM content (reserved):** `<layer gm="true">` is left out of player exports later, and a `<label x y text size>` primitive is allowed in layers. In the MVP, `check` accepts both, the renderer draws labels as plain SVG text, and both exports include everything.

## Descriptions (agent-facing semantics)
- A `desc` attribute (one rule everywhere) carries plain-language meaning: what the thing is, where it belongs, and its forward orientation at `rot=0`.
- On **classes**, `desc` is expected: `check` warns if it's missing. It is inherited, and a child class can override it. On **params** it is also expected, with the same warning. On **obj instances** it is optional, for special meaning (plot hooks, traps). It is also allowed (optional) on materials, rooms, doors, layers, areas and lines, e.g. "secret door", "flooded section".
- Orientation convention, documented in SKILL.md: at `rot=0` a sprite is drawn as-is, and its `desc` states which way its front points. The default convention is that the front faces +y (down the screen).
- The GUI has a `desc` text field in the class editor/panel and in the instance inspector. The class panel shows the desc as a tooltip.

## Class model (forward-compatible, MVP implements only the basics)
A class is a **template**: a group of primitives (`sprite`, `area`, `line`, and later more) in class-local coordinates. It can also have a base class, parameters, and parts that are shown only when a parameter is set. An `<obj>` instance renders its class's children, transformed by x/y/rot/scale/flip. A plain sprite class is just a template with one `<sprite>` child, so everything goes through one code path.

Future shape. The schema reserves this now so that adding it later changes nothing:
```xml
<class id="rug" extends="scalable" width="4" height="3">     <!-- reference size of the drawing -->
  <param name="tassels" type="bool" default="false" desc="Fringe along both short ends."/>
  <area material="rug_weave" points="0,0 4,0 4,3 0,3"/>
  <line material="tassel" points="0,0 0,3" if="tassels"/>
  <line material="tassel" points="4,3 4,0" if="tassels"/>
</class>
<class id="persian_rug" extends="rug"> … override material … </class>   <!-- user classes extend user classes -->
<obj class="rug" x="5" y="5" width="6" height="2" tassels="true"/>
```
- **Built-in base classes** are a small Python registry: `name → (params it adds, a function that transforms the children)`. `object` adds nothing. `scalable` adds `width`/`height` and scales child vertices by `width / reference width`. Tiling thickness and tile size stay in world units, so tassels don't get fatter when the rug grows. New special-rule bases (`door_swing`, `stairs`, …) are new registry entries, not schema changes.
- **Inheritance:** a child class inherits its parent's children, params, typed props and free props, and can override them. The chain is resolved once at load time; `check` reports cycles and unknown bases.
- **No expression language.** Params work through base-class rules (scaling) and `if="<bool param>"`. The user never writes code, and in the GUI a class is drawn in a class editor (deferred), on the same canvas tools working in local space.
- **MVP:** only the `object` base, only `<sprite>` children (with variants), no `<param>`/`if`. If `check` finds `extends="scalable"`, `<param>`, `if` or area/line children inside a class, it reports "not supported yet" instead of silently ignoring them. The renderer already takes the path "instance → resolve class → render children with the transform", so turning these on later is additive.

## Editing interface comes from the class (manipulators)
Each base class declares **which manipulators** it shows when an instance is selected. Manipulators are inherited along the base chain, and the inspector fills the gaps.
- **Declared in Python, implemented in JS.** The Python base registry entry gains a manipulator list:
  `object: {params: [], manipulators: ["move", "rotate"]}`
  `scalable: {extends: "object", params: [width, height], manipulators: ["resize_corners"]}` (future)
  The effective list is the union along the chain, so `scalable` ends up with move + rotate + resize_corners.
- **`web/manipulators.js`** is a registry from manipulator name to an implementation with two functions:
  `handles(el, cls) → [{id, x, y, cursor}]` and `drag(el, cls, handleId, pointer) → {attr: value, …}`.
  The result is written straight to the XML DOM element, and the normal save/re-render path runs. A manipulator never touches rendering; it only changes attributes.
- **The server serves resolved classes** (`GET /classes.json`: the base chain, merged params with type and desc, the effective manipulators), so JS never resolves inheritance itself. Python stays the only place that understands the class model.
- **Inspector fallback:** every param or attribute with no manipulator that owns it gets a plain text field, labelled with its `desc`. Adding typed widgets (checkbox, colour, number) later is a lookup by param `type`.
- **Same system for base-layer elements.** Rooms and areas use `vertices` (drag, insert, delete vertex). Lines use `vertices` on a polyline. Doors use `segment_ends`. A future user-facing `polygon` base just declares `vertices`, and no new GUI code is needed.
- **MVP:** implement `move`, `rotate`, `vertices`, `segment_ends` and the text-field inspector. Unknown manipulator names are skipped with a console warning, so a newer file still opens in an older GUI.

## Files
```
pyproject.toml              # console script `mapmaker`
mapmaker/
  cli.py                    # argparse: new, serve, check, render, export, asset
  model.py                  # parse XML -> dataclasses; check() = refs resolve, ids unique, points parse
  render.py                 # model -> SVG string; svg_to_png via resvg_py
  export.py                 # dd2vtt: walls/doors from base, blocks_sight objs, lights, embedded PNG
  assets.py                 # copy into assets/, optional trim + seamless 1d/2d (Pillow)
  server.py                 # ThreadingHTTPServer: GET /map.xml, GET /render.svg, PUT /map.xml, GET /mtime, GET /classes.json, POST /asset, static /assets /web
  web/index.html, app.js, manipulators.js, style.css
skills/mapmaker/SKILL.md    # schema + CLI usage + workflow ("edit XML, run `mapmaker check`, optionally `render`")
examples/cinema/            # library.xml + main.map.xml + assets, used by tests and docs
tests/test_smoke.py         # check + render + export on the example, asserts on output
```

## CLI (agent + human)
- `mapmaker new <dir>`: scaffold a project
- `mapmaker serve <dir> [--port]`: GUI
- `mapmaker check <map.xml>`: validation errors with line hints; the agent's main feedback loop
- `mapmaker render <map.xml> -o out.png [--grid]`
- `mapmaker export <map.xml> -o out.dd2vtt`
- `mapmaker asset add <img> --kind floor|wall|line|sprite [--seamless] [--trim] [--class chair] [--id …]`: copies the image and registers the material/class in the XML

## GUI MVP features
1. Pan/zoom canvas with grid overlay
2. Layers panel: the base layer plus N object layers; add, rename, reorder, hide, lock; pick the active layer
3. Room tool: click vertices (snap, Alt = free) or drag a rectangle; drag vertices to edit; delete
4. Door tool: click a wall segment to place a door or opening, then drag its ends
5. Materials panel: drop an image to import it (with a seamless checkbox); assign floor/wall to the selected room; set the map background (a colour picker or a 2D material); area and line tools
6. Classes panel: drop sprite(s) to create a class (size, variants, typed props + free props); choose a class and click repeatedly to stamp instances
7. Select/move/rotate (R = 90°, Shift-drag = free)/duplicate/delete objects; arrow-key nudge; inspector for the selected item
8. Undo/redo: a client-side stack of XML snapshots, where external reloads also become entries
9. Export PNG / dd2vtt buttons, which call the same code as the CLI
10. Auto-reload when the file changes on disk

## Deferred (add when needed)
Room merging (`merge` group → walls on union outline; needs polygon booleans), room holes/pillars, GM/player export split, terrain blending (soft edges between floor materials), window portals in dd2vtt, composite/parametric classes (`scalable`, params, `if`, area/line children, class editor GUI; the schema is already reserved, see Class model), diffusion `generate` (a command-hook design is the likely fit), hex grid, PDF print, render effects (shadows/AO), multi-select/copy-paste, a global asset library, an MCP wrapper, a native window shell.

## Build order
0. `git init -b main` in `/Users/trettin/not_work/ttrpg_mapmaker`, plus a `.gitignore` (`__pycache__/`, `.venv/`, `*.egg-info/`, `.pytest_cache/`, export outputs). Copy this plan into the repo as `docs/PLAN.md`.
1. `model.py` + `check` + the example XML with hand-made placeholder PNGs
2. `render.py` (floors, walls with door cuts, areas, lines, objects) + `render` CLI → check the PNG visually
3. `export.py` dd2vtt → import into Foundry or a dd2vtt viewer
4. `assets.py` (import, seamless)
5. `server.py` + read-only GUI with live reload → then the editing tools in the order of the GUI list
6. `SKILL.md`; test it with Claude Code and opencode

7. Once the verification below passes, commit the MVP to `main` (commit message ends with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`).

## Verification
- `python -m pytest tests/` (smoke: check passes on the example; a broken ref fails; a class without `desc` gives a warning; a room's walls face inward whether its points run clockwise or counter-clockwise, and `flip` reverses them; render produces a PNG of the expected size; the dd2vtt has the expected wall/portal counts)
- `mapmaker render examples/cinema/main.map.xml -o /tmp/c.png` and look at the result
- `mapmaker serve examples/cinema/main.map.xml`. Edit in the browser and confirm the XML changes and stays indented. Edit the XML (and `library.xml`) in an editor and confirm the browser reloads within about 1 s.
- Stale write: edit the file externally, then immediately drag an object in the GUI. Both changes must survive (the 409 → reload → replay path).
- Agent run: in Claude Code with the skill installed, ask "add 8 rows of 12 chairs facing the screen in the hall". The agent edits the XML and runs `check`, and the GUI updates live.
- Import the `.dd2vtt` into Foundry (Universal Battlemap Importer) and confirm walls and doors line up.
