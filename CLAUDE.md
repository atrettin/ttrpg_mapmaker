# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

Battlemap editor for tabletop RPGs: the map is a plain XML file that a browser GUI and a coding agent edit
together. See [README.md](README.md) for usage and GUI keys, [docs/PLAN.md](docs/PLAN.md) for design decisions,
and [skills/mapmaker/SKILL.md](skills/mapmaker/SKILL.md) for the XML schema as agents use it.

## Commands
Use the venv (system python lacks the deps):
```sh
python3 -m venv .venv && .venv/bin/pip install -e '.[dev]'    # pytest, ruff, black, pyright
.venv/bin/ruff check . && .venv/bin/black --check .             # lint + format check (black . to format)
.venv/bin/pyright                                               # basic mode, config in pyproject.toml
.venv/bin/python -m pytest -q                                   # all tests (tests/test_smoke.py)
.venv/bin/python -m pytest -q tests/test_smoke.py::test_door_cuts_both_rooms   # one test
.venv/bin/mapmaker check <map>.map.xml                          # validate; also render / export / serve / new / asset add
.venv/bin/mapmaker serve <map>.map.xml --port 8798 --no-browser
```
Line length is 120 (black and ruff). There is no build step: the server reads `mapmaker/web/*` fresh on every request, so
GUI changes only need a browser reload, not a server restart. Kill servers you start by PID (a `pkill -f` pattern
on the port can miss).

## Example maps: work on scratch copies
The user often has `examples/cinema/*.map.xml` open in the GUI and edits it live to test; the working tree may
hold their uncommitted changes.
- Never edit, revert, reformat or `git add` the example maps in place. Copy the project first
  (`cp -r examples/cinema <scratchpad>/cinema`) and serve, render or edit the copy.
- Tests do the same (`copy_example(tmp_path)`); new tests that mutate a map must too. Note that
  `test_example_is_clean` reads the live examples, so it can fail on the user's in-progress edits.
- Always ask the user before committing changes to any example map. Stage files by name, never `git add -A`.

## Architecture
- **`model.py` is the only code that understands the schema.** It parses `<map>` + included `library.xml`
  (classes, materials), validates, and returns `(model, report)` from `load()`; `report.errors/warnings` is what
  `check` prints. Reserved future features are rejected as "not supported yet", never silently ignored.
  `canonical()` normalises XML text; the server writes every GUI edit through it.
- **One renderer:** `render.py` builds the SVG (walls as mitred core + per-room surfaces, lines with per-vertex
  widths, smoothing, lighting overlay). The GUI displays `/api/render.svg` (with `editor=True`), and PNG export
  rasterises the same SVG via resvg. `export.py` builds `.dd2vtt` (unlit image + walls/portals/lights).
- `geometry.py` wraps shapely (room merging/unions, holes, point-in-polygon); `lighting.py` computes visibility
  polygons for lights.
- **Co-editing protocol** (`server.py` + `web/app.js`): the GUI holds the file text and its hash, applies each
  edit as a text mutation, and PUTs it with `If-Match`. If the file changed on disk (the agent wrote it), the
  server answers 409 and the GUI re-fetches and replays the same mutation. External edits arrive by polling
  `/api/state` every 500 ms. Writes are atomic.
- `web/manipulators.js`: the editing handles a class declares (resize, rotate, line widths, …).
- `assets.py`: `asset add` (seamless tiling, trimming) appends classes/materials to the library.

## Conventions
- [docs/STATUS.md](docs/STATUS.md) tracks done / deferred / shortcuts. When a deferred item lands, or you defer
  something or take a shortcut, update it in the same commit.
- When changing the schema, update `model.py`, `skills/mapmaker/SKILL.md` and (if user-visible) the README together.
- UI fixes: one commit per fix, after the user has tried it in the browser and approved.
