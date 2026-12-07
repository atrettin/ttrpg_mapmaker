"""Local GUI server. The map file stays the source of truth; this only reads, renders and writes it."""

from __future__ import annotations

import json
import mimetypes
import re
import tempfile
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlparse
from xml.sax.saxutils import escape

from . import assets
from .model import NEW_MAP, canonical, classes_json, file_hash, load, write_atomic

WEB = Path(__file__).parent / "web"
ALLOWED_HOSTS = {"localhost", "127.0.0.1", "[::1]"}


class App:
    def __init__(self, map_path: Path):
        self.map = map_path.resolve()
        self.root = self.map.parent
        self.lock = threading.Lock()  # ponytail: one global lock; single local user, so contention is a non-issue

    def rel(self, p: Path) -> str:
        return p.relative_to(self.root).as_posix()

    def maps(self) -> list[Path]:
        """Every map of the project (flat in its folder), so the GUI can switch between floors."""
        return sorted({self.map, *self.root.glob("*.map.xml")})

    def map_for(self, rel: str | None) -> Path:
        return next((p for p in self.maps() if self.rel(p) == rel), self.map)

    def files(self, mp: Path) -> list[Path]:
        m, _ = load(mp)
        return [mp] + [p for p in m.includes if p.is_file()]

    def href(self, p: Path) -> str:
        return "/proj/" + quote(self.rel(p)) + f"?v={int(p.stat().st_mtime)}"

    def editable(self, rel: str) -> Path | None:
        """Any project map or a file one of them includes (undo may write to a map that isn't open)."""
        return next((p for mp in self.maps() for p in self.files(mp) if self.rel(p) == rel), None)


def style_query(query: str) -> tuple[str | None, dict[str, str]]:
    """/api/style.png's kind and materials; an empty value stays (wall="": an abyss), unlike the other routes' q."""
    from .model import STYLE_ATTRS

    q = {k: v[0] for k, v in parse_qs(query, keep_blank_values=True).items()}
    kind = q.get("kind", "")
    if kind not in STYLE_ATTRS:
        return None, {}
    return kind, {k: v for k, v in q.items() if k in STYLE_ATTRS[kind]}


class Handler(BaseHTTPRequestHandler):
    app: App

    def log_message(self, fmt, *args):  # quiet; errors still reach stderr via send_error
        pass

    # --- helpers ---
    def _send(self, body: bytes | str, ctype="application/json", status=200, headers=None):
        if isinstance(body, str):
            body = body.encode()
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        headers = {"Cache-Control": "no-store", **(headers or {})}
        for k, v in headers.items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj, status=200):
        self._send(json.dumps(obj), status=status)

    def _guard(self, mutating=False) -> bool:
        """Block DNS rebinding (Host check) and cross-site writes (custom header forces a CORS preflight)."""
        host = (self.headers.get("Host") or "").rsplit(":", 1)[0]
        if host not in ALLOWED_HOSTS or (mutating and self.headers.get("X-Mapmaker") != "1"):
            self._send("forbidden", "text/plain", 403)
            return False
        return True

    def _body(self) -> bytes:
        return self.rfile.read(int(self.headers.get("Content-Length") or 0))

    # --- routes ---
    def do_GET(self):
        if not self._guard():
            return
        url = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(url.query).items()}
        a = self.app
        mp = a.map_for(q.get("map"))
        try:
            if url.path == "/":
                return self._send((WEB / "index.html").read_bytes(), "text/html; charset=utf-8")
            if url.path.startswith("/web/"):
                return self._static(WEB, url.path[5:])
            if url.path.startswith("/proj/"):
                return self._static(a.root, unquote(url.path[6:]))
            if url.path == "/api/state":
                return self._json(
                    {
                        "map": a.rel(mp),
                        "maps": [a.rel(p) for p in a.maps()],
                        "files": {a.rel(p): file_hash(p) for p in a.files(mp)},
                    }
                )
            if url.path == "/api/file":
                p = a.editable(q.get("path", ""))
                if not p:
                    return self._json({"error": "not an editable file"}, 404)
                return self._json({"text": p.read_text(encoding="utf-8"), "hash": file_hash(p)})
            if url.path == "/api/render.svg":
                m, _ = load(mp)
                from .render import render_svg

                debug = frozenset(filter(None, q.get("debug", "").split(",")))
                svg = render_svg(m, a.href, editor=True, lighting=q.get("light") != "0", debug=debug)
                return self._send(svg, "image/svg+xml")
            if url.path == "/api/style.png":  # ?kind=room&floor=tiles&...: a style's thumbnail
                from .render import style_preview

                kind, attrs = style_query(url.query)
                if kind is None:
                    return self._send("unknown kind", "text/plain", 400)
                # cacheable: the URL holds the style; shortcut: an edited material image shows after a reload
                return self._send(
                    style_preview(mp, kind, attrs), "image/png", headers={"Cache-Control": "max-age=3600"}
                )
            if url.path == "/api/classes":
                m, r = load(mp)
                return self._json(
                    {
                        **classes_json(m, a.href),
                        "errors": r.errors,
                        "warnings": r.warnings,
                        "map": {"width": m.width, "height": m.height, "ppc": m.ppc},
                    }
                )
            if url.path == "/api/export.png":
                from .render import render_png

                m, _ = load(mp)
                return self._send(
                    render_png(m),
                    "image/png",
                    headers={"Content-Disposition": f'attachment; filename="{mp.name.split(".")[0]}.png"'},
                )
            if url.path == "/api/export.dd2vtt":
                from .export import export_dd2vtt

                m, _ = load(mp)
                return self._send(
                    export_dd2vtt(m),
                    headers={"Content-Disposition": f'attachment; filename="{mp.name.split(".")[0]}.dd2vtt"'},
                )
            self._send("not found", "text/plain", 404)
        except Exception as e:  # noqa: BLE001 -- report to the GUI instead of dropping the connection
            self._json({"error": f"{type(e).__name__}: {e}"}, 500)

    def _static(self, base: Path, rel: str):
        p = (base / rel).resolve()
        if not p.is_relative_to(base.resolve()) or not p.is_file():
            return self._send("not found", "text/plain", 404)
        self._send(p.read_bytes(), mimetypes.guess_type(p.name)[0] or "application/octet-stream")

    def do_PUT(self):
        if not self._guard(mutating=True):
            return
        url = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(url.query).items()}
        a = self.app
        if url.path != "/api/file":
            return self._send("not found", "text/plain", 404)
        p = a.editable(q.get("path", ""))
        if not p:
            return self._json({"error": "not an editable file"}, 404)
        body = self._body()
        with a.lock:
            current = file_hash(p)
            if self.headers.get("If-Match") != current:  # someone (the agent) wrote it since the GUI read it
                return self._json({"error": "stale", "text": p.read_text(encoding="utf-8"), "hash": current}, 409)
            try:
                text = canonical(body)
            except ValueError as e:
                return self._json({"error": str(e)}, 400)
            write_atomic(p, text)
            self._json({"text": text, "hash": file_hash(p)})

    def do_POST(self):
        if not self._guard(mutating=True):
            return
        url = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(url.query).items()}
        a = self.app
        mp = a.map_for(q.get("map"))
        if url.path == "/api/map":
            return self._new_map(mp, q.get("name", ""))
        if url.path != "/api/asset":
            return self._send("not found", "text/plain", 404)
        m, _ = load(mp)
        target = m.includes[0] if m.includes else mp
        suffix = Path(q.get("filename", "upload.png")).suffix or ".png"
        with tempfile.TemporaryDirectory() as td, a.lock:
            src = Path(td) / (Path(q.get("filename", "upload")).stem + suffix)
            src.write_bytes(self._body())
            try:
                new_id = assets.add(
                    a.root,
                    src,
                    q.get("kind", "sprite"),
                    id=q.get("id") or None,
                    seamless=q.get("seamless") or None,
                    trim=q.get("trim") == "1",
                    cls=q.get("class") or None,
                    target=target,
                    desc=q.get("desc", ""),
                    width=float(q["width"]) if q.get("width") else None,
                )
            except (ValueError, OSError) as e:
                return self._json({"error": str(e)}, 400)
        self._json({"id": new_id, "file": a.rel(target)})

    def _new_map(self, src: Path, name: str):
        """Create <slug>.map.xml with the size and library of the map the user is on."""
        a = self.app
        slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
        if not slug:
            return self._json({"error": "give the map a name"}, 400)
        p = a.root / f"{slug}.map.xml"
        m, _ = load(src)
        inc = m.includes[0].relative_to(a.root).as_posix() if m.includes else "library.xml"
        with a.lock:
            if p.exists():
                return self._json({"error": f"{p.name} already exists"}, 409)
            write_atomic(
                p,
                NEW_MAP.format(
                    name=escape(name.strip(), {'"': "&quot;"}), width=m.width, height=m.height, ppc=m.ppc, include=inc
                ),
            )
        self._json({"map": a.rel(p)})


def serve(map_path: Path, port: int = 8765, open_browser: bool = True):
    if not map_path.is_file():
        raise SystemExit(f"{map_path} not found (create one with `mapmaker new <dir>`)")
    Handler.app = App(map_path)
    httpd = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    url = f"http://localhost:{port}/"
    print(f"Editing {map_path} at {url}  (Ctrl+C to stop)")
    if open_browser:
        threading.Timer(0.5, webbrowser.open, [url]).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
